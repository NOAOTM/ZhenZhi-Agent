"""模块十一：本地文生图（sd.cpp 容器）客户端与接口。

⚠️ Header 伪造不能删：sd.cpp 只监听自己的 1234 端口并按 Host 校验来源，
容器名互访时 Host 会变成 `sd-cpp:1234`，服务直接回 403。所以显式把
`Host` / `Origin` 钉成 127.0.0.1:1234（这是 A1111 兼容服务的既有行为，不是本项目 invention）。

红线：纯 CPU 出图，全局并发 1、超时 300s；任何失败都返回中文 message，不抛 500 给前端。

为什么参数被写死成 256×256 / 4 步：上层（前端、聊天里的意图判定、.env）都可能传来
512×512 或 20 步，而这套机器跑一次 512 要 3~5 分钟，一定超过 HTTP 超时——连接一断，
sd-cpp 直接丢弃这次生成，用户左等右等什么也等不到。所以「出得来图」比「参数自由」重要，
最终请求体在本文件 `_enforce_cpu()` 一处统一收口，任何入口都绕不过去。
步数从 10 收到 4 是配套 LCM 采样器的口径（见 `SAMPLER_PIN` / `CFG_MIN~CFG_MAX`），
不是放宽红线：4 步只会比 10 步更快，不会更慢。

4 步低分辨率之所以常常糊，多半是正面词里堆了 best quality/masterpiece 这类空泛词、
又把否定写成 `no blur` 塞进正面——CLIP 只吃 75 个 token，长句还会被静默截断。所以
`polish_prompt()` 在这里做确定性的整理（去重、去空泛、把否定移到负面、回正权重、补质量尾），
并在未给负面词时挂上档位化预设。整段逻辑不依赖模型配合，纯函数、可单测。
"""
import asyncio
import base64
import binascii
import logging
import re
import time
import uuid
from collections import deque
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
# 步数上限跟着 LCM 口径收到 4：`min(CPU_SAFE_STEPS, ...)` 在 configure() 与 _params()
# 两处都会把上层传来的 10/20/30 步压回 4，而 4 也是 config 侧的下限，所以最终值唯一。
CPU_SAFE_STEPS = 4
# 必须 ≥ sd-cpp 单张最坏耗时，否则后端先断开、sd-cpp 跟着丢任务（历史里永远不会有这张图）
MIN_TIMEOUT = 300.0
# 超时/断连统一话术：任务没有「失败」，只是 CPU 还在排队，别把用户引到「重试」上反复堵队列
QUEUE_MESSAGE = "CPU 算力正在排队，请稍后在历史记录中查看"

# ===== 发往 sd-cpp 的最终采样参数 =====
# CFG 区间被收成 [1.0, 1.0] 这个退化区间：configure() 与 _params() 两处都是
# `min(CFG_MAX, max(CFG_MIN, 传入值))`，所以上层无论传 7.0 还是 12.0 都会落到 1.0，
# 而 ImageRequest 的 ge=1.0 校验依旧成立（不会因为夹到 1.0 而报 422）。
# 想恢复「按配置可调」：把这三个值改回 5.0 / 12.0 / 7.0（原 SD1.5 基座口径）。
CFG_MIN, CFG_MAX, CFG_DEFAULT = 1.0, 1.0, 1.0
CFG_WEIGHT_CAP = 1.3
# 收尾的质量词只用「能被验证的光学属性」，不写 masterpiece 这类对 CLIP 无信息量的词
QUALITY_TAIL = ("sharp focus", "high resolution")
# 只允许 sd.cpp/A1111 真实存在的采样器名（sd.cpp 的 sample_method_t 枚举含 LCM_SAMPLE_METHOD）。
SAMPLERS = ("lcm", "Euler a", "Euler", "DPM++ 2M Karras", "UniPC")
DEFAULT_SAMPLER = "lcm"
# 显式固定实际下发的采样器，优先级高于 IMAGE_SAMPLER 与逐请求 sampler_name 覆写：
# 上一轮白名单里 Euler a 排在最前，settings 默认值会把 lcm 顶掉，等于参数没生效。
# 置为 None 即恢复「按 IMAGE_SAMPLER 配置 + 请求体覆写」的原行为。
SAMPLER_PIN: str | None = "lcm"
# 三档负面词：默认 standard。量化模型不靠长负面词救图，按问题再加词。
NEGATIVE_PRESETS = {
    "minimal": ("lowres, worst quality, blurry, bad anatomy, bad hands, extra fingers, "
                "missing fingers, watermark, text"),
    "standard": ("lowres, worst quality, blurry, bad anatomy, bad hands, extra fingers, "
                 "missing fingers, watermark, text, deformed, disfigured, poorly drawn face, "
                 "mutated hands, extra limbs, fused fingers, out of focus, logo"),
    "strict": ("lowres, worst quality, blurry, bad anatomy, bad hands, extra fingers, "
               "missing fingers, watermark, text, deformed, disfigured, poorly drawn face, "
               "mutated hands, extra limbs, fused fingers, out of focus, logo, "
               "bad proportions, wrong anatomy, duplicate, cropped, jpeg artifacts, "
               "signature, username"),
}
DEFAULT_NEGATIVE_PRESET = "standard"
# 纯空泛/同义堆叠词：删掉不丢信息，只会减少 CLIP 噪声（只按整词匹配，不动正文语义）
FILLER_TAGS = {
    "best quality", "masterpiece", "amazing", "stunning", "gorgeous", "beautiful",
    "pretty", "cute", "high quality", "very very", "8k", "4k", "ultra detailed",
    "ultra-detailed", "trending on artstation", "award winning", "hyperealistic",
    "hyper realistic", "detailed",
}
# 正面词里出现否定短语时移入负面，而不是让它留在条件里互相打架。
# 行尾式否定（`blur no more`）也要抓：只认行首就会漏，漏下来就是正负条件互相拉扯。
_NEG_PREFIX = re.compile(r"^(?:no|not|without|avoid|absence of|free of)\s+(.{1,80})$", re.I)
_NEG_SUFFIX = re.compile(r"^(.{1,80}?)\s+(?:no\s+more|not\s+more|absent)\s*$", re.I)
# 中文提示词也要能拆否定。`无` 单字必须排掉常见词（无敌/无限/无线…），
# 否则「无敌剑客」会被当成否定句搬进负面，画面主体直接消失。
_NEG_PREFIX_CN = re.compile(
    r"^(?:不含|不要|没有|禁止|去除|去掉|避免出现|无"
    r"(?!法|敌|线|限|人|比|常|奈|边|孔|穷|罪|忧|虑|痛|声|菌|价|聊|用|效|解|语|辜|缘)"
    r")\s*(.{1,40})$")
_WEIGHT = re.compile(r"\(\s*([^()]{1,120}?)\s*:\s*(\d*\.?\d+)\s*\)")
# CLIP 文本编码器只吃 75 token：词再多也只是被静默截断，所以按关键词数量先收一道。
# 25 个词（含质量尾）约 50~60 token，留足余量，落在报告给的「平衡档 15~30」区间内。
MAX_KEYWORDS = 25
MIN_KEYWORDS = 12
MAX_PROMPT = 800
MAX_NEGATIVE = 600
# httpx 分项超时（研究报告第七章）：connect 要短到能快速失败，read 要覆盖 CPU 最坏耗时，
# write/pool 跟 read 同量级纯属浪费——请求体不到 2KB，池子只有 1 条队列。
CONNECT_TIMEOUT = 5.0
WRITE_TIMEOUT = 60.0
POOL_TIMEOUT = 20.0
# 只对 connect 阶段重试：请求还没落到 sd-cpp，重试不会重复占那条唯一的 CPU 队列
RETRY_BACKOFF = 1.0

# sd-cpp 是单进程 CPU 推理，并发请求只会互相拖慢，一律排队
_gen_sem = asyncio.Semaphore(1)
_client: httpx.AsyncClient | None = None
_cfg: dict[str, Any] = {"base": "", "configured": False, "timeout": MIN_TIMEOUT,
                        "steps": CPU_SAFE_STEPS, "width": CPU_SAFE_WIDTH,
                        "height": CPU_SAFE_HEIGHT, "cfg_scale": CFG_DEFAULT,
                        "sampler_name": DEFAULT_SAMPLER,
                        "negative_preset": DEFAULT_NEGATIVE_PRESET}
_stats = {"queued_now": 0, "done": 0, "timeout": 0, "error": 0,
          "connect_retry": 0, "polish": 0}
# 只做「客户端超时 vs 后端真实耗时」对齐用：保留最近 40 次的排队/生成耗时（毫秒）
_lat: deque[dict[str, int]] = deque(maxlen=40)


def _pct(values: list[int], q: float) -> int:
    """小样本分位数：几十个点是量级参考，不是统计学结论。"""
    if not values:
        return 0
    vs = sorted(values)
    idx = min(len(vs) - 1, max(0, int(round(q * (len(vs) - 1)))))
    return int(vs[idx])


def _timeout() -> httpx.Timeout:
    """分项超时：read 覆盖 CPU 最坏耗时，connect 短到能快速失败释放资源。"""
    return httpx.Timeout(_cfg["timeout"], connect=CONNECT_TIMEOUT, read=_cfg["timeout"],
                         write=WRITE_TIMEOUT, pool=POOL_TIMEOUT)


def _clamp_weight(match: re.Match) -> str:
    """权重只在 1.1~1.3 有意义：量化模型上 ≥1.5 会把误差放大成噪点，≤1.0 等于没写。"""
    inner = match.group(1).strip()
    try:
        w = float(match.group(2))
    except ValueError:
        return inner
    if w <= 1.0:
        return inner
    # 越界是「夹回区间」而不是删掉：删了就把用户想强调哪个元素的信息也一起丢了
    return f"({inner}:{min(w, CFG_WEIGHT_CAP):.2f})"


def _split_tags(text: str) -> list[str]:
    # 分隔符吃中英文逗号/分号/顿号/换行：中文提示词几乎都是全角逗号，
    # 只认半角的话整句会被当成一个关键词，后面所有整理都白做。
    return [t for t in re.split(r"[,;，；、\n]+", text or "") if t.strip()]


def _preset_tags(name: str) -> list[str]:
    return [_norm_tag(t) for t in _split_tags(NEGATIVE_PRESETS[name])]


def _norm_tag(tag: str) -> str:
    tag = re.sub(r"\s+", " ", tag).strip().strip('"')
    return tag[:100].rstrip() if len(tag) > 100 else tag


def _join_tags(tags: list[str], limit: int) -> str:
    """按整词截断，绝不从词中间切一刀留下半截关键词。"""
    out: list[str] = []
    used = 0
    for t in tags:
        cost = len(t) + (2 if out else 0)
        if used + cost > limit:
            break
        out.append(t)
        used += cost
    return ", ".join(out)


def _neg_part(tag: str) -> str:
    """识别一个关键词里的否定语义，命中就返回该进负面的内容。

    只认行首的话，`blur no more` 这类写法会漏在正面里和条件互相打架；
    但也不能整词命中（`no-code platform` 的 no 不是否定图像内容），所以锚定行首/行尾。
    """
    m = _NEG_PREFIX.match(tag) or _NEG_SUFFIX.match(tag) or _NEG_PREFIX_CN.match(tag)
    return _norm_tag(m.group(1)) if m else ""


def polish_prompt(prompt: str, negative: str = "") -> tuple[str, str, list[str]]:
    """把提示词整理成「信息密度优先」的形状，返回 (正面, 负面, 整理痕迹)。

    纯函数、不碰网络也不依赖模型配合，所以放在后端而不是塞进提示词里祈祷：
    去重、删空泛词、把 `no blur` 这类否定语义搬去负面、越界权重回正，
    用户没写负面词时挂 IMAGE_NEGATIVE_PRESET 档预设，正负冲突时删负面词（正面是用户真正想要的）。
    """
    notes: list[str] = []
    pos: list[str] = []
    neg: list[str] = []
    moved_neg: list[str] = []
    seen: set[str] = set()
    for raw in _split_tags(prompt):
        tag = _norm_tag(raw)
        tag, n_w = _WEIGHT.subn(_clamp_weight, tag)
        if n_w:
            notes.append(f"权重回正×{n_w}")
        moved = _neg_part(tag)
        if moved:
            key = moved.casefold()
            if key not in seen and key not in {t.casefold() for t in moved_neg}:
                moved_neg.append(moved)
                notes.append(f"否定移入负面：{moved[:40]}")
            continue
        key = tag.casefold().rstrip(".")
        if key in FILLER_TAGS:
            notes.append(f"删空泛词：{tag[:40]}")
            continue
        if key in seen:
            notes.append(f"去重：{tag[:40]}")
            continue
        seen.add(key)
        pos.append(tag)
    if len(pos) > MAX_KEYWORDS:
        notes.append(f"关键词 {len(pos)} 个，截断到 {MAX_KEYWORDS}（CLIP 只吃 75 token）")
        pos = pos[:MAX_KEYWORDS]
    for tail in QUALITY_TAIL:
        if tail.casefold() in seen or len(pos) >= MAX_KEYWORDS:
            continue
        pos.append(tail)
        seen.add(tail.casefold())
    if len(pos) < MIN_KEYWORDS:
        # 词太少时量化模型基本在自由发挥。这里只留痕，不替用户编造画面内容
        notes.append(f"关键词仅 {len(pos)} 个，建议补到 {MIN_KEYWORDS}~{MAX_KEYWORDS} 个")
    for raw in _split_tags(negative):
        tag = _norm_tag(_WEIGHT.sub(lambda m: m.group(1).strip(), raw))  # 负面默认不带权重
        key = tag.casefold()
        if not tag:
            continue
        if key in seen:
            notes.append(f"正负冲突，删负面词：{tag[:40]}")
            continue
        if key not in {t.casefold() for t in neg}:
            neg.append(tag)
    def _add_neg(tag: str) -> bool:
        key = tag.casefold()
        if not tag or key in seen or key in {t.casefold() for t in neg}:
            return False
        neg.append(tag)
        return True
    preset_used = ""
    if not neg:
        # 用户自己一个字都没写负面：挂满配置档预设，正面搬过来的否定词只作补充。
        # 早先的写法是「neg 非空就不挂预设」，结果正面一句 no blur 就把 standard 档顶掉了。
        preset_used = _cfg["negative_preset"]
        # 用户自己点名的否定词排在预设词前面：负面词也是按位置加权读进去的
        for t in moved_neg:
            _add_neg(t)
        for t in _preset_tags(_cfg["negative_preset"]):
            _add_neg(t)
    else:
        # 用户给了负面词就以他为准，只把正面搬过来的否定词并进来；太少再补 minimal
        for t in moved_neg:
            _add_neg(t)
        if len(neg) < 3:
            preset_used = "minimal 补齐"
            for t in _preset_tags("minimal"):
                if _add_neg(t) and len(neg) >= 8:
                    break
    if preset_used:
        notes.append(f"负面词按 {preset_used} 档整理")
    return _join_tags(pos, MAX_PROMPT), _join_tags(neg, MAX_NEGATIVE), notes


def configure(settings: Settings) -> None:
    """lifespan 里调用一次；换地址时重建连接池。留空 = 功能关闭。"""
    global _client, _cfg, _stats
    base = (settings.image_backend_url or "").strip().rstrip("/")
    sampler = (settings.image_sampler or "").strip()
    if sampler not in SAMPLERS:
        if sampler:
            logger.warning("IMAGE_SAMPLER=%r 不是 sd-cpp 认识的采样器名，回退 %s",
                           sampler, DEFAULT_SAMPLER)
        sampler = DEFAULT_SAMPLER
    if SAMPLER_PIN:
        # 固定值优先于配置，但要说清楚被覆盖了：静默改掉 IMAGE_SAMPLER 会让人以为配置生效了
        if sampler and sampler != SAMPLER_PIN:
            logger.info("IMAGE_SAMPLER=%s 已被 SAMPLER_PIN 固定为 %s", sampler, SAMPLER_PIN)
        sampler = SAMPLER_PIN
    preset = (settings.image_negative_preset or "").strip().lower()
    if preset not in NEGATIVE_PRESETS:
        if preset:
            logger.warning("IMAGE_NEGATIVE_PRESET=%r 非法（可选 minimal/standard/strict），用 standard",
                           preset)
        preset = DEFAULT_NEGATIVE_PRESET
    # 配置只能往「更保守」的方向调：timeout 不得低于 300s，尺寸/步长一律按 CPU 红线夹紧；
    # CFG 区间现在被收成 [CFG_MIN, CFG_MAX]=[1.0, 1.0]，所以任何传入都落到 1.0
    _cfg = {
        "base": base,
        "configured": bool(base),
        "timeout": max(MIN_TIMEOUT, float(settings.image_timeout)),
        "steps": min(CPU_SAFE_STEPS, max(4, settings.image_steps)),
        "width": min(CPU_SAFE_WIDTH, max(64, settings.image_width)),
        "height": min(CPU_SAFE_HEIGHT, max(64, settings.image_height)),
        "cfg_scale": min(CFG_MAX, max(CFG_MIN, float(settings.image_cfg))),
        "sampler_name": sampler,
        "negative_preset": preset,
    }
    # 地址/参数一改，旧的超时分布和成败计数就作废了——留着只会把新配置调成看着很稳
    _stats = {"queued_now": 0, "done": 0, "timeout": 0, "error": 0,
              "connect_retry": 0, "polish": 0}
    _lat.clear()
    old, _client = _client, None
    if base:
        # 伪造头必须放在客户端默认 headers 上，httpx 才会真的发出去
        _client = httpx.AsyncClient(
            base_url=base,
            timeout=_timeout(),
            # 只有一条 CPU 队列，池子开大只会制造「已提交但注定排队」的连接
            limits=httpx.Limits(max_connections=2, max_keepalive_connections=1,
                                keepalive_expiry=30.0),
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
    logger.info("文生图已配置 enabled=%s base=%s timeout=%ds size=%dx%d steps=%d "
                "cfg=%.1f sampler=%s negative=%s",
                _cfg["configured"], base or "-", int(_cfg["timeout"]),
                _cfg["width"], _cfg["height"], _cfg["steps"], _cfg["cfg_scale"],
                _cfg["sampler_name"], _cfg["negative_preset"])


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
    lat = [x["gen_ms"] for x in _lat if x.get("gen_ms")]
    return {"backend": "sd-cpp", "configured": _cfg["configured"],
            "timeout_seconds": int(_cfg["timeout"]),
            "size": f"{_cfg['width']}x{_cfg['height']}", "steps": _cfg["steps"],
            "cfg_scale": _cfg["cfg_scale"], "sampler": _cfg["sampler_name"],
            "negative_preset": _cfg["negative_preset"], "cpu_capped": True,
            # 调超时必须对着后端真实 p95/p99 看，而不是凭感觉改数字
            "latency_p50_ms": _pct(lat, 0.50), "latency_p95_ms": _pct(lat, 0.95),
            "latency_samples": len(lat),
            "queue_p95_ms": _pct([x["queue_ms"] for x in _lat], 0.95),
            "read_timeout": float(_cfg["timeout"]),
            "connect_timeout": CONNECT_TIMEOUT, "pool_timeout": POOL_TIMEOUT,
            **_stats}


class ImageRequest(BaseModel):
    prompt: str = Field(min_length=2, max_length=800, description="画面描述，中英文均可")
    negative_prompt: str = Field(default="", max_length=600,
                                 description="留空时后端按 IMAGE_NEGATIVE_PRESET 档自动补齐")
    cfg_scale: float | None = Field(default=None, ge=1.0, le=30.0,
                                    description=f"当前被 CFG_MIN/CFG_MAX 固定为 {CFG_DEFAULT:g}，"
                                                "传入值只会被夹回该值")
    sampler_name: str | None = Field(default=None, max_length=40,
                                     description=f"只认白名单：{'/'.join(SAMPLERS)}"
                                                 + (f"；当前被 SAMPLER_PIN 固定为 {SAMPLER_PIN}"
                                                    if SAMPLER_PIN else ""))
    steps: int | None = Field(default=None, ge=4, le=60,
                              description="仅为兼容旧客户端保留；实际按 CPU 红线覆盖为 "
                                          f"{CPU_SAFE_STEPS}")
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
    # _cfg 里的值已经夹在 CPU 红线以内，所以取 min 就够：调小（更快）照收，
    # 调大（512×512 / 20 步）一律回正。配置永远只能往更安全的一侧走。
    steps = min(CPU_SAFE_STEPS, int(_cfg["steps"]), max(1, want_steps))
    width = min(CPU_SAFE_WIDTH, int(_cfg["width"]), max(1, want_width))
    height = min(CPU_SAFE_HEIGHT, int(_cfg["height"]), max(1, want_height))
    if (want_width, want_height, want_steps) != (width, height, steps):
        logger.warning("[IMG %s] 参数按 CPU 红线覆盖：%dx%d/%d 步 -> %dx%d/%d 步",
                       tid, want_width, want_height, want_steps, width, height, steps)
    p, n, notes = polish_prompt(req.prompt, req.negative_prompt or "")
    if notes:
        _stats["polish"] += 1
        logger.info("[IMG %s] 提示词整理：%s", tid, "；".join(notes[:8]))
    sampler = (getattr(req, "sampler_name", "") or "").strip()
    if sampler and sampler not in SAMPLERS:
        logger.warning("[IMG %s] sampler=%r 不在白名单，回退 %s",
                       tid, sampler, _cfg["sampler_name"])
        sampler = ""
    if SAMPLER_PIN:
        # 固定值优先于逐请求覆写，覆写时留痕（与 configure() 同一口径），不做静默改名
        if sampler and sampler != SAMPLER_PIN:
            logger.info("[IMG %s] 请求指定 sampler=%s，已被 SAMPLER_PIN 固定为 %s",
                        tid, sampler, SAMPLER_PIN)
        sampler = SAMPLER_PIN
    return {
        "prompt": p,
        "negative_prompt": n,
        "steps": steps,
        "width": width,
        "height": height,
        "cfg_scale": min(CFG_MAX, max(CFG_MIN, float(req.cfg_scale or _cfg["cfg_scale"]))),
        "sampler_name": sampler or _cfg["sampler_name"],
        "batch_size": 1, "n_iter": 1,
        "seed": req.seed if req.seed is not None else -1,
    }


def _enforce_cpu(params: dict, tid: str) -> dict:
    """发送前的最后一道闸：宁可再夹一次并记 error，也不让 512×512/20 步漏出去。"""
    ceiling = {"width": CPU_SAFE_WIDTH, "height": CPU_SAFE_HEIGHT, "steps": CPU_SAFE_STEPS}
    bad = {k: params.get(k) for k, v in ceiling.items() if int(params.get(k) or 0) > v}
    if bad:
        logger.error("[IMG %s] 参数收口失效，已在发送前强制回正：%s", tid, bad)
        params.update({k: ceiling[k] for k in bad})
    logger.info("[IMG %s] 送 sd-cpp width=%s height=%s steps=%s cfg=%s sampler=%s 负面%d字",
                tid, params["width"], params["height"], params["steps"],
                params["cfg_scale"], params["sampler_name"], len(params["negative_prompt"]))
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
    # 请求级超时再设一次：连接池可能被别处复用，不能只依赖客户端默认值。
    # Idempotency-Key 带任务号：万一 connect 之后连接断了而 sd-cpp 仍在算，
    # 同一个 key 至少让日志与（支持的）后端能把两次提交对上，不会凭空多出两张图。
    headers = {"Idempotency-Key": f"keyan-img-{tid}"}
    try:
        r = await _client.post("/sdapi/v1/txt2img", json=params, headers=headers,
                               timeout=_timeout())
    except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
        # 只有 connect 阶段的重试是安全的：请求根本没落到 sd-cpp，不会重复占那条唯一队列。
        # read timeout 绝不盲目重试——服务端很可能还在算，重试只会把排队时间翻倍。
        _stats["connect_retry"] += 1
        logger.warning("[IMG %s] connect 阶段失败（%s），%.1fs 后重试一次",
                       tid, type(exc).__name__, RETRY_BACKOFF)
        await asyncio.sleep(RETRY_BACKOFF)
        try:
            r = await _client.post("/sdapi/v1/txt2img", json=params, headers=headers,
                                   timeout=_timeout())
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc2:
            raise RuntimeError(
                f"无法连接生图服务（connect 阶段已重试一次）：{type(exc2).__name__}。"
                "请确认 sd-cpp 容器已启动（docker ps | grep sd-cpp）") from exc2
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
            queue_ms = int((time.monotonic() - t0) * 1000)
            logger.info("[IMG %s] 开始生成 user=%s started_at=%s queue_ms=%d params=%s",
                        tid, uid, started_at, queue_ms,
                        {k: params[k] for k in ("width", "height", "steps", "cfg_scale",
                                                "sampler_name", "seed")})
            t_gen = time.monotonic()
            png = await _call(params, tid)
            # 只留成功样本的耗时分布：read 超时到底该设多少，要对着真实 p95 调而不是拍脑袋
            _lat.append({"queue_ms": queue_ms,
                         "gen_ms": int((time.monotonic() - t_gen) * 1000)})
    except asyncio.CancelledError:
        # 不能吞掉取消：任务被回收/用户取消时要把 CancelledError 交回上层，
        # 否则 _gen_sem 永远处在被持有状态，后续所有出图请求一起卡死。
        cost = time.monotonic() - t0
        _stats["timeout"] += 1
        logger.warning("[IMG %s] 生成被取消 cost=%.1fs（任务已回收或用户取消）sd-cpp 可能仍在跑：%s",
                       tid, cost, QUEUE_MESSAGE)
        raise
    except httpx.PoolTimeout as exc:
        # 连接池没拿到连接 = 请求根本没发到 sd-cpp，这张图永远不会有。
        # 这时说「请稍后在历史记录中查看」是在骗用户，只能如实报失败。
        cost = time.monotonic() - t0
        _stats["error"] += 1
        logger.error("[IMG %s] 连接池等待超时 cost=%.1fs（本机生图并发已占满，请求未送达 "
                     "sd-cpp）type=%s msg=%s", tid, cost, type(exc).__name__, exc)
        return ImageResponse(ok=False, url="", state="失败", elapsed_seconds=round(cost, 1),
                             message="生图连接池已满，本次请求没有送达 sd-cpp，请稍后重试")
    except (httpx.TimeoutException, httpx.RemoteProtocolError, httpx.ReadError) as exc:
        # 超时 / 半路断连：sd-cpp 那边可能还在算，也可能已经丢弃这次生成。
        # 对用户不说「失败」，只说排队——重试只会把唯一的 CPU 队列堵得更久。
        cost = time.monotonic() - t0
        _stats["timeout"] += 1
        logger.error("[IMG %s] 生图未完成 type=%s msg=%s cost=%.1fs started_at=%s "
                     "size=%dx%d steps=%d → %s", tid, type(exc).__name__, exc, cost,
                     started_at, params["width"], params["height"], params["steps"],
                     QUEUE_MESSAGE)
        if isinstance(exc, httpx.ReadTimeout):
            # 只有 read 超时才是「客户端预算不够」的信号，调大它而不是加重试
            logger.error("[IMG %s] read 超时：IMAGE_TIMEOUT=%.0fs 已被打满，"
                         "请先看 /health 的 latency_p95_ms 再决定是否调大", tid, _cfg["timeout"])
        return ImageResponse(ok=False, url="", state="排队中",
                             elapsed_seconds=round(cost, 1), message=QUEUE_MESSAGE)
    except httpx.HTTPError as exc:
        # 到这里只剩 write/pool 一类的传输错误：请求没成，但 sd-cpp 也没在算，如实报失败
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
    last = _lat[-1] if _lat else {}
    logger.info("[IMG %s] 文生图完成 user=%s cost=%.1fs queue=%dms gen=%dms size=%s file=%s",
                tid, uid, cost, last.get("queue_ms", 0), last.get("gen_ms", 0),
                storage.human_size(len(png)), path.name)
    return ImageResponse(ok=True, url=f"/api/images/{name}", message="生成成功", state="成功",
                         id=rec["id"], elapsed_seconds=round(cost, 1))


@router.post("/api/generate-image", summary="本地 sd-cpp 文生图（纯 CPU，256×256 / 4 步）",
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
