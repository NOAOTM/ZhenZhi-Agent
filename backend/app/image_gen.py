"""模块十一：本地文生图（sd.cpp 容器）客户端与接口。

⚠️ Header 伪造不能删：sd.cpp 只监听自己的 1234 端口并按 Host 校验来源，
容器名互访时 Host 会变成 `sd-cpp:1234`，服务直接回 403。所以显式把
`Host` / `Origin` 钉成 127.0.0.1:1234（这是 A1111 兼容服务的既有行为，不是本项目 invention）。

红线：纯 CPU 出图一次 1~2 分钟，全局并发 1、超时 180s；
任何失败都返回中文 message，不抛 500 给前端。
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

# sd-cpp 是单进程 CPU 推理，并发请求只会互相拖慢，一律排队
_gen_sem = asyncio.Semaphore(1)
_client: httpx.AsyncClient | None = None
_cfg: dict[str, Any] = {"base": "", "configured": False, "timeout": 180.0,
                        "steps": 20, "width": 768, "height": 768}


def configure(settings: Settings) -> None:
    """lifespan 里调用一次；换地址时重建连接池。留空 = 功能关闭。"""
    global _client, _cfg
    base = (settings.image_backend_url or "").strip().rstrip("/")
    _cfg = {
        "base": base,
        "configured": bool(base),
        "timeout": max(30, settings.image_timeout),
        "steps": min(60, max(4, settings.image_steps)),
        "width": min(1024, max(256, settings.image_width)),
        "height": min(1024, max(256, settings.image_height)),
    }
    old, _client = _client, None
    if base:
        # 伪造头必须放在客户端默认 headers 上，httpx 才会真的发出去
        _client = httpx.AsyncClient(
            base_url=base,
            timeout=httpx.Timeout(_cfg["timeout"], connect=10.0),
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
    logger.info("文生图已配置 enabled=%s base=%s timeout=%ds",
                _cfg["configured"], base or "-", int(_cfg["timeout"]))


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
    return {"backend": "sd-cpp", "configured": _cfg["configured"],
            "timeout_seconds": int(_cfg["timeout"]),
            "size": f"{_cfg['width']}x{_cfg['height']}", "steps": _cfg["steps"]}


class ImageRequest(BaseModel):
    prompt: str = Field(min_length=2, max_length=800, description="画面描述，中英文均可")
    negative_prompt: str = Field(default="", max_length=400)
    steps: int | None = Field(default=None, ge=4, le=60, description="留空用 IMAGE_STEPS")
    width: int | None = Field(default=None, ge=256, le=1024)
    height: int | None = Field(default=None, ge=256, le=1024)
    seed: int | None = Field(default=None, ge=-1, le=2 ** 31 - 1)


class ImageResponse(BaseModel):
    url: str = Field(default="", description="成功时为 /api/images/{name}.png，失败时为空串")
    message: str = Field(description="中文提示，失败原因也写在这里")
    ok: bool = False
    id: str = ""
    elapsed_seconds: float = 0.0


def _params(req: ImageRequest) -> dict:
    return {
        "prompt": req.prompt.strip()[:800],
        "negative_prompt": (req.negative_prompt or "").strip()[:400],
        "steps": req.steps or _cfg["steps"],
        "width": req.width or _cfg["width"],
        "height": req.height or _cfg["height"],
        "cfg_scale": 7.0,
        "sampler_name": "Euler a",
        "batch_size": 1, "n_iter": 1,
        "seed": req.seed if req.seed is not None else -1,
    }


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


async def _call(params: dict) -> bytes:
    assert _client is not None
    r = await _client.post("/sdapi/v1/txt2img", json=params)
    if r.status_code == 403:
        raise RuntimeError("生图服务拒绝了请求（403），请确认 sd-cpp 的 Host/Origin 校验配置")
    if r.status_code >= 500:
        raise RuntimeError(f"生图服务内部错误（{r.status_code}）")
    if not r.is_success:
        raise RuntimeError(f"生图请求被拒绝（{r.status_code}）")
    data = r.json() if "json" in r.headers.get("content-type", "") else {}
    imgs = (data or {}).get("images") if isinstance(data, dict) else None
    if not imgs:
        raise RuntimeError("生图服务没有返回图片（可能显存/内存不足或参数越界）")
    return _decode(imgs[0])


async def generate(uid: str, req: ImageRequest) -> ImageResponse:
    """出图核心：路由与任务执行器共用同一个入口，错误一律翻译成中文 message。

    这里只做「排队 → 调用 sd-cpp → 落盘 → 记历史」，HTTP 请求逻辑仍留在 `_call`，
    伪造头仍留在 `configure`，任何一处都不允许复制粘贴出第二份实现。
    """
    if not _cfg["configured"] or _client is None:
        return ImageResponse(ok=False, url="", message=(
            "未配置 IMAGE_BACKEND_URL，本地文生图服务未启用。"
            "请在 .env 中填写 sd-cpp 容器地址（如 http://sd-cpp:1234）后重启后端。"))
    t0 = time.monotonic()
    if _gen_sem.locked():
        logger.info("文生图排队 user=%s", uid)
    try:
        async with _gen_sem:
            png = await _call(_params(req))
    except httpx.TimeoutException:
        cost = time.monotonic() - t0
        return ImageResponse(ok=False, url="", elapsed_seconds=round(cost, 1), message=(
            f"生成超时（超过 {int(_cfg['timeout'])} 秒），纯 CPU 出图较慢或队列过长，"
            "请稍后在「历史记录」中查看是否已成功"))
    except httpx.HTTPError as exc:
        return ImageResponse(ok=False, elapsed_seconds=round(time.monotonic() - t0, 1), message=(
            f"无法连接生图服务：{type(exc).__name__}。请确认 sd-cpp 容器已启动"
            "（docker ps | grep sd-cpp）"))
    except (RuntimeError, ValueError) as exc:
        return ImageResponse(ok=False, elapsed_seconds=round(time.monotonic() - t0, 1),
                             message=str(exc))
    name = f"{int(time.time())}-{uid[:8]}-{uuid.uuid4().hex[:6]}.png"
    try:
        path = await asyncio.to_thread(storage.write_image, name, png)
    except OSError as exc:
        logger.error("图片落盘失败: %s", exc)
        return ImageResponse(ok=False, message=f"图片保存失败：{exc}")
    rec = db.add_image(uid, req.prompt.strip(), name, len(png))
    cost = time.monotonic() - t0
    logger.info("文生图完成 user=%s size=%s cost=%.1fs", uid, storage.human_size(len(png)), cost)
    return ImageResponse(ok=True, url=f"/api/images/{name}", message="生成成功",
                         id=rec["id"], elapsed_seconds=round(cost, 1))


@router.post("/api/generate-image", summary="本地 sd-cpp 文生图（纯 CPU，约 1~2 分钟）",
             response_model=ImageResponse)
async def generate_image(req: ImageRequest, request: Request):
    u = current_user(request)
    return await generate(u["id"], req)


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
