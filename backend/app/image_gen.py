"""模块十一：本地文生图（sd.cpp 容器）客户端与接口。

⚠️ Header 伪造不能删：sd.cpp 只监听自己的 1234 端口并按 Host 校验来源，
容器名互访时 Host 会变成 `sd-cpp:1234`，服务直接回 403。所以显式把
`Host` / `Origin` 钉成 127.0.0.1:1234（这是 A1111 兼容服务的既有行为，不是本项目 invention）。

红线：纯 CPU 出图，全局并发 1、超时 300s；任何失败都返回中文 message，不抛 500 给前端。

为什么参数被写死成 256×256 / 10 步：上层（前端、聊天里的意图判定、.env）都可能传来
512×512 或 20 步，而这套机器跑一次 512 要 3~5 分钟，一定超过 HTTP 超时——连接一断，
sd-cpp 直接丢弃这次生成，用户左等右等什么也等不到。所以「出得来图」比「参数自由」重要，
最终请求体在本文件 `_enforce_cpu()` 一处统一收口，任何入口都绕不过去。
"""
import asyncio
import base64
import binascii
import logging
import time
import uuid
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import db, storage
from .auth import current_user
from .config import Settings

logger = logging.getLogger("keyan.image_gen")
router = APIRouter()

# CPU 出图红线：请求体最终一定是这三个值，改这里等于改产品承诺
CPU_SAFE_WIDTH = 256
CPU_SAFE_HEIGHT = 256
CPU_SAFE_STEPS = 10
# 必须 ≥ sd-cpp 单张最坏耗时，否则后端先断开、sd-cpp 跟着丢任务（历史里永远不会有这张图）
MIN_TIMEOUT = 300.0
# 超时/断连统一话术：任务没有「失败」，只是 CPU 还在排队，别把用户引到「重试」上反复堵队列
QUEUE_MESSAGE = "CPU 算力正在排队，请稍后在历史记录中查看"

# sd-cpp 是单进程 CPU 推理，并发请求只会互相拖慢，一律排队
_gen_sem = asyncio.Semaphore(1)
_client: httpx.AsyncClient | None = None
_cfg: dict[str, Any] = {"base": "", "configured": False, "timeout": MIN_TIMEOUT,
                        "steps": CPU_SAFE_STEPS, "width": CPU_SAFE_WIDTH,
                        "height": CPU_SAFE_HEIGHT}
_stats = {"queued_now": 0, "done": 0, "timeout": 0, "error": 0}


def configure(settings: Settings) -> None:
    """lifespan 里调用一次；换地址时重建连接池。留空 = 功能关闭。"""
    global _client, _cfg
    base = (settings.image_backend_url or "").strip().rstrip("/")
    # 配置只能往「更保守」的方向调：timeout 不得低于 300s，尺寸/步长一律按 CPU 红线夹紧
    _cfg = {
        "base": base,
        "configured": bool(base),
        "timeout": max(MIN_TIMEOUT, float(settings.image_timeout)),
        "steps": min(CPU_SAFE_STEPS, max(4, settings.image_steps)),
        "width": min(CPU_SAFE_WIDTH, max(64, settings.image_width)),
        "height": min(CPU_SAFE_HEIGHT, max(64, settings.image_height)),
    }
    old, _client = _client, None
    if base:
        # 伪造头必须放在客户端默认 headers 上，httpx 才会真的发出去
        _client = httpx.AsyncClient(
            base_url=base,
            timeout=httpx.Timeout(_cfg["timeout"], connect=10.0, read=_cfg["timeout"],
                                  write=_cfg["timeout"], pool=30.0),
            headers={
                "Content-Type": "application/json",
                "Host": "127.0.0.1:1234",
                "Origin": "http://127.0.0.1:1234",
            },
        )
    if old is not None:
        try:
            asyncio.get_running_loop().create_task(old.aclose())
        except RuntimeError as exc:
            logger.debug("旧文生图客户端未能异步关闭（无运行循环）：%s", exc)
    logger.info("文生图已配置 enabled=%s base=%s timeout=%ds size=%dx%d steps=%d",
                _cfg["configured"], base or "-", int(_cfg["timeout"]),
                _cfg["width"], _cfg["height"], _cfg["steps"])


async def aclose() -> None:
    global _client
    client, _client = _client, None
    if client is not None:
        try:
            await client.aclose()
        except Exception as exc:
            logger.warning("文生图客户端关闭异常（进程正在退出）：%s: %s",
                           type(exc).__name__, exc)


def status() -> dict:
    """/health 用：报的是「真正会发出去的参数」，不是配置表里的原始值。"""
    return {"backend": "sd-cpp", "configured": _cfg["configured"],
            "timeout_seconds": int(_cfg["timeout"]),
            "size": f"{_cfg['width']}x{_cfg['height']}", "steps": _cfg["steps"],
            "cpu_capped": True, **_stats}


class ImageRequest(BaseModel):
    prompt: str = Field(min_length=2, max_length=800, description="画面描述，中英文均可")
    negative_prompt: str = Field(default="", max_length=400)
    steps: int | None = Field(default=None, ge=4, le=60,
                              description="仅为兼容旧客户端保留；实际按 CPU 红线覆盖为 10")
    width: int | None = Field(default=None, ge=256, le=1024,
                              description="同上，实际覆盖为 256")
    height: int | None = Field(default=None, ge=256, le=1024,
                               description="同上，实际覆盖为 256")
    seed: int | None = Field(default=None, ge=-1, le=2 ** 31 - 1)


class ImageResponse(BaseModel):
    url: str = Field(default="", description="成功时为 /api/images/{name}.png，失败时为空串")
    message: str = Field(description="中文提示，失败原因也写在这里")
    ok: bool = False
    id: str = ""
    elapsed_seconds: float = 0.0
    state: str = Field(default="", description="成功/排队中/超时/连接中断/失败/未配置")


def _params(req: ImageRequest, tid: str) -> dict:
    """把上层传来的参数收口到 CPU 红线，并留下被覆盖的痕迹。"""
    want_steps = int(req.steps if req.steps is not None else _cfg["steps"])
    want_width = int(req.width if req.width is not None else _cfg["width"])
    want_height = int(req.height if req.height is not None else _cfg["height"])
    if (want_width, want_height, want_steps) != (CPU_SAFE_WIDTH, CPU_SAFE_HEIGHT, CPU_SAFE_STEPS):
        logger.warning("[IMG %s] 参数按 CPU 红线覆盖：%dx%d/%d 步 -> %dx%d/%d 步",
                       tid, want_width, want_height, want_steps,
                       CPU_SAFE_WIDTH, CPU_SAFE_HEIGHT, CPU_SAFE_STEPS)
    return {
        "prompt": req.prompt.strip()[:800],
        "negative_prompt": (req.negative_prompt or "").strip()[:400],
        "steps": CPU_SAFE_STEPS,
        "width": CPU_SAFE_WIDTH,
        "height": CPU_SAFE_HEIGHT,
        "cfg_scale": 7.0,
        "sampler_name": "Euler a",
        "batch_size": 1, "n_iter": 1,
        "seed": req.seed if req.seed is not None else -1,
    }


def _enforce_cpu(params: dict, tid: str) -> dict:
    """发送前的最后一道闸：宁可再夹一次并记 error，也不让 512×512/20 步漏出去。"""
    ceiling = {"width": CPU_SAFE_WIDTH, "height": CPU_SAFE_HEIGHT, "steps": CPU_SAFE_STEPS}
    bad = {k: params.get(k) for k, v in ceiling.items() if params.get(k) != v}
    if bad:
        logger.error("[IMG %s] 参数收口失效，已在发送前强制回正：%s", tid, bad)
        params.update({k: ceiling[k] for k in bad})
    logger.info("[IMG %s] 送 sd-cpp width=%s height=%s steps=%s",
                tid, params["width"], params["height"], params["steps"])
    return params


def _decode(image: Any) -> bytes:
    """A1111 返回的 base64 可能带 data URL 前缀，这里统一剥掉再解码。"""
    raw = str(image or "")
    if raw.startswith("data:"):
        raw = raw.split(",", 1)[-1]
    try:
        data = base64.b64decode(raw, validate=False)
    except (binascii.Error, ValueError) as exc:
        raise ValueError(f"图片数据解码失败：{type(exc).__name__}") from exc
    if not data.startswith(b"\x89PNG") or len(data) < 1024:
        raise ValueError("返回内容不是有效 PNG")
    return data


async def _call(params: dict, tid: str) -> bytes:
    assert _client is not None
    # 再设一次请求级超时：连接池可能被别处复用，不能只依赖客户端默认值
    r = await _client.post("/sdapi/v1/txt2img", json=params,
                           timeout=httpx.Timeout(_cfg["timeout"], connect=10.0,
                                                 read=_cfg["timeout"], write=_cfg["timeout"]))
    if r.status_code == 403:
        raise RuntimeError("生图服务拒绝了请求（403），请确认 sd-cpp 的 Host/Origin 校验配置")
    if r.status_code >= 500:
        raise RuntimeError(f"生图服务内部错误（{r.status_code}）：{_brief(r.text)}")
    if not r.is_success:
        raise RuntimeError(f"生图请求被拒绝（{r.status_code}）：{_brief(r.text)}")
    data = r.json() if "json" in r.headers.get("content-type", "") else {}
    imgs = (data or {}).get("images") if isinstance(data, dict) else None
    if not imgs:
        raise RuntimeError("生图服务没有返回图片（可能显存/内存不足或参数越界）")
    return _decode(imgs[0])


def _brief(text: Any) -> str:
    """业务错误只透传一行可读摘要，堆栈与 HTML 错误页一律不进响应体。"""
    s = " ".join(str(text or "").split())
    return s[:160]


async def generate(uid: str, req: ImageRequest, *, task_id: str = "") -> ImageResponse:
    """出图核心：路由与任务执行器共用同一个入口，错误一律翻译成中文 message。

    这里只做「排队 → 调用 sd-cpp → 落盘 → 记历史」，HTTP 请求逻辑仍留在 `_call`，
    伪造头仍留在 `configure`，任何一处都不允许复制粘贴出第二份实现。

    `task_id` 只用于日志串联（HTTP 路由没有任务号，留空并用请求号顶替）。
    """
    tid = (task_id or uuid.uuid4().hex)[:8]
    if not _cfg["configured"] or _client is None:
        return ImageResponse(ok=False, url="", state="未配置", message=(
            "未配置 IMAGE_BACKEND_URL，本地文生图服务未启用。"
            "请在 .env 中填写 sd-cpp 容器地址（如 http://sd-cpp:1234）后重启后端。"))
    params = _enforce_cpu(_params(req, tid), tid)
    t0 = time.monotonic()
    started_at = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime())
    queued = _gen_sem.locked()
    if queued:
        _stats["queued_now"] += 1
        logger.info("[IMG %s] 排队等待 CPU user=%s steps=%d size=%dx%d",
                    tid, uid, params["steps"], params["width"], params["height"])
    try:
        async with _gen_sem:
            logger.info("[IMG %s] 开始生成 user=%s started_at=%s params=%s",
                        tid, uid, started_at,
                        {k: params[k] for k in ("width", "height", "steps", "seed")})
            png = await _call(params, tid)
    except asyncio.CancelledError:
        # 不能吞掉取消：任务被回收/用户取消时要把 CancelledError 交回上层，
        # 否则 _gen_sem 永远处在被持有状态，后续所有出图请求一起卡死。
        cost = time.monotonic() - t0
        _stats["timeout"] += 1
        logger.warning("[IMG %s] 生成被取消 cost=%.1fs（任务已回收或用户取消）sd-cpp 可能仍在跑：%s",
                       tid, cost, QUEUE_MESSAGE)
        raise
    except (httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ReadError) as exc:
        # 超时 / 半路断连：sd-cpp 那边可能还在算，也可能已经丢弃这次生成。
        # 对用户不说「失败」，只说排队——重试只会把唯一的 CPU 队列堵得更久。
        cost = time.monotonic() - t0
        _stats["timeout"] += 1
        logger.error("[IMG %s] 生图未完成 type=%s msg=%s cost=%.1fs started_at=%s "
                     "size=%dx%d steps=%d → %s", tid, type(exc).__name__, exc, cost,
                     started_at, params["width"], params["height"], params["steps"],
                     QUEUE_MESSAGE)
        return ImageResponse(ok=False, url="", state="排队中",
                             elapsed_seconds=round(cost, 1), message=QUEUE_MESSAGE)
    except httpx.HTTPError as exc:
        cost = time.monotonic() - t0
        _stats["error"] += 1
        logger.error("[IMG %s] 连不上生图服务 type=%s msg=%s cost=%.1fs",
                     tid, type(exc).__name__, exc, cost)
        return ImageResponse(ok=False, url="", state="失败", elapsed_seconds=round(cost, 1),
                             message=(f"无法连接生图服务：{type(exc).__name__}。"
                                      "请确认 sd-cpp 容器已启动（docker ps | grep sd-cpp）"))
    except (RuntimeError, ValueError) as exc:
        cost = time.monotonic() - t0
        _stats["error"] += 1
        logger.error("[IMG %s] 生图业务失败 type=%s msg=%s cost=%.1fs size=%dx%d steps=%d",
                     tid, type(exc).__name__, exc, cost,
                     params["width"], params["height"], params["steps"])
        return ImageResponse(ok=False, url="", state="失败",
                             elapsed_seconds=round(cost, 1), message=str(exc)[:300])
    finally:
        # 排队计数必须归零，否则 /health 会一直谎报「还有人在排队」
        if queued:
            _stats["queued_now"] = max(0, _stats["queued_now"] - 1)
    name = f"{int(time.time())}-{uid[:8]}-{uuid.uuid4().hex[:6]}.png"
    try:
        path = await asyncio.to_thread(storage.write_image, name, png)
    except OSError as exc:
        _stats["error"] += 1
        logger.error("[IMG %s] 图片落盘失败 %s: %s", tid, type(exc).__name__, exc)
        return ImageResponse(ok=False, url="", state="失败",
                             message=f"图片保存失败：{exc}")
    rec = db.add_image(uid, req.prompt.strip(), name, len(png))
    cost = time.monotonic() - t0
    _stats["done"] += 1
    logger.info("[IMG %s] 文生图完成 user=%s cost=%.1fs size=%s file=%s",
                tid, uid, cost, storage.human_size(len(png)), path.name)
    return ImageResponse(ok=True, url=f"/api/images/{name}", message="生成成功", state="成功",
                         id=rec["id"], elapsed_seconds=round(cost, 1))


@router.post("/api/generate-image", summary="本地 sd-cpp 文生图（纯 CPU，256×256 / 10 步）",
             response_model=ImageResponse)
async def generate_image(req: ImageRequest, request: Request):
    u = current_user(request)
    return await generate(u["id"], req, task_id=request.headers.get("x-request-id", ""))


@router.get("/api/images", summary="我的生图历史", response_model=list[dict])
def list_my_images(request: Request, limit: int = 24):
    u = current_user(request)
    rows = db.list_images(u["id"], max(1, min(limit, 100)))
    for r in rows:
        r["url"] = f"/api/images/{r['name']}"
        r["size_text"] = storage.human_size(int(r.get("size") or 0))
    return rows


@router.get("/api/images/{name}", summary="读取生成的图片")
def get_image_file(name: str, request: Request):
    """鉴权读取，不做静态挂载：图片名带时间戳但不该被枚举下载。"""
    current_user(request)
    try:
        path = storage.image_path(name)
    except ValueError:
        raise HTTPException(400, "非法的图片名")
    if not path.is_file():
        raise HTTPException(404, "图片不存在或已被清理")
    return FileResponse(path, media_type="image/png",
                        headers={"Cache-Control": "private, max-age=86400"})


@router.delete("/api/images/{iid}", summary="删除一张生图记录")
def delete_my_image(iid: str, request: Request):
    u = current_user(request)
    rec = db.get_image(iid)
    if not rec or rec["user_id"] != u["id"]:
        raise HTTPException(404, "图片不存在")
    db.delete_image(iid, u["id"])
    try:
        storage.image_path(rec["name"]).unlink(missing_ok=True)
    except (ValueError, OSError) as exc:
        logger.warning("图片文件删除失败 %s: %s", rec["name"], exc)
    return {"ok": True}
