"""Tavily 联网检索：全局连接池 + 超时 + 重试≤2 + 并发闸门 + 结果缓存 + 失败降级。

红线：任何检索失败都只写进 error 字段，不抛异常打断分析链路；
API Key 只从服务端环境变量读取，绝不出现在前端响应或日志里。

深度科研分析升级（任务书 §1.3）：`search_depth` 与 `include_raw_content` 改为可配并默认
advanced + 原文；整页原文只走 `documents` 这一条通道，绝不混进 `sources`——
`sources` 会进前端响应与 PDF，`documents` 只在图状态里活着，用来摘证据。
"""
import asyncio
import hashlib
import logging
import time
from enum import Enum
from typing import Any

import httpx

from . import db
from .config import Settings

logger = logging.getLogger("keyan.web_search")

_client: httpx.AsyncClient | None = None
_cfg: dict[str, Any] = {"key": "", "ttl": 24 * 3600.0, "retries": 2, "max_results": 5,
                        "timeout": 20, "enabled": False, "depth": "advanced",
                        "include_raw": True, "raw_chars": 4000, "concurrency": 2}
_gate: asyncio.Semaphore | None = None
_gate_size = 0


class SearchError(str, Enum):
    """失败分类：前端与日志靠它决定「该让用户重试」还是「该找运维」。"""

    SHORT = "short"            # 检索词过短，没发请求
    DISABLED = "disabled"      # 没配 Key，功能未启用
    AUTH = "auth"              # 401/403：Key 失效，重试无意义
    RATE = "rate"              # 429：限流或额度用尽
    SERVER = "server"          # 5xx：Tavily 自己挂了
    HTTP = "http"              # 其它 4xx：请求被拒绝
    TIMEOUT = "timeout"        # 超时
    NETWORK = "network"        # 连不上 / DNS / 连接重置
    PARSE = "parse"            # 响应不是预期 JSON


#: 分类 -> 给用户看的中文（保留旧句式的关键词，避免升级把提示语换得认不出来）
ERROR_TEXT: dict[SearchError, str] = {
    SearchError.SHORT: "检索词过短，已跳过联网检索",
    SearchError.DISABLED: "未配置 TAVILY_API_KEY，跳过联网检索，仅基于文献原文分析",
    SearchError.AUTH: "鉴权失败（{code}），请检查 TAVILY_API_KEY",
    SearchError.RATE: "触发限流或额度用尽（429）",
    SearchError.SERVER: "Tavily 服务异常（{code}）",
    SearchError.HTTP: "检索请求被拒绝（{code}）",
    SearchError.TIMEOUT: "联网检索超时（{timeout}s）",
    SearchError.NETWORK: "联网检索网络异常：{exc}",
    SearchError.PARSE: "联网检索响应解析失败：{exc}",
}


def _classify_status(code: int) -> SearchError:
    if code in (401, 403):
        return SearchError.AUTH
    if code == 429:
        return SearchError.RATE
    if code >= 500:
        return SearchError.SERVER
    return SearchError.HTTP


def _fatal(kind: SearchError) -> bool:
    """重试解决不了的问题：Key 错了、请求本身不合法。限流和 5xx 反而值得再试一次。"""
    return kind in (SearchError.AUTH, SearchError.HTTP)


def _gate_for(size: int) -> asyncio.Semaphore:
    """并发闸门。Semaphore 在 3.10+ 不与事件循环绑定，所以可以按需重建而不踩 loop 坑。"""
    global _gate, _gate_size
    if _gate is None or _gate_size != size:
        _gate, _gate_size = asyncio.Semaphore(max(1, size)), max(1, size)
    return _gate


def configure(settings: Settings) -> None:
    """lifespan 里调用一次；换 Key / 改地址时重建客户端。"""
    global _cfg
    depth = (settings.tavily_search_depth or "advanced").strip().lower()
    if depth not in ("advanced", "basic"):
        logger.warning("TAVILY_SEARCH_DEPTH=%r 非法，按 advanced 处理", settings.tavily_search_depth)
        depth = "advanced"
    _cfg = {
        "key": (settings.tavily_api_key or "").strip(),
        "ttl": max(0, settings.search_cache_hours) * 3600.0,
        "retries": max(0, min(2, settings.max_retries)),
        "max_results": max(1, min(20, settings.tavily_max_results)),
        "timeout": max(5, settings.tavily_timeout),
        "enabled": bool((settings.tavily_api_key or "").strip()),
        "depth": depth,
        "include_raw": bool(settings.tavily_include_raw_content),
        "raw_chars": max(0, settings.tavily_raw_content_chars),
        "concurrency": max(1, min(4, settings.tavily_concurrency)),
    }
    # advanced + 原文每次扣 2 credits，口径必须在日志里留下痕，出事时才知道是不是被调过。
    logger.info("联网检索口径 depth=%s raw=%s raw_chars=%d max_results=%d concurrency=%d",
                _cfg["depth"], _cfg["include_raw"], _cfg["raw_chars"],
                _cfg["max_results"], _cfg["concurrency"])
    global _client
    old, _client = _client, None
    base = (settings.tavily_base_url or "https://api.tavily.com").rstrip("/")
    _client = httpx.AsyncClient(
        base_url=base,
        timeout=httpx.Timeout(_cfg["timeout"], connect=8.0),
        headers={"Content-Type": "application/json"},
    )
    if old is not None:
        try:
            asyncio.get_running_loop().create_task(old.aclose())
        except RuntimeError as exc:
            # 无运行中循环（重载发生在停机阶段）：连接交给 GC，记一笔而不是静默
            logger.debug("旧检索客户端未能异步关闭（无运行循环）：%s", exc)
    logger.info("联网检索已配置 enabled=%s base=%s cache_ttl=%ds",
                _cfg["enabled"], base, int(_cfg["ttl"]))


async def aclose() -> None:
    global _client
    client, _client = _client, None
    if client is not None:
        try:
            await client.aclose()
        except Exception as exc:
            logger.warning("检索客户端关闭异常（进程正在退出）：%s: %s",
                           type(exc).__name__, exc)


def status() -> dict:
    """给 /health 用：只暴露口径，不回显 Key。"""
    return {"provider": "tavily", "enabled": _cfg["enabled"],
            "cache_ttl_seconds": int(_cfg["ttl"]), "max_results": _cfg["max_results"],
            "search_depth": _cfg["depth"], "include_raw_content": _cfg["include_raw"],
            "raw_content_chars": _cfg["raw_chars"], "concurrency": _cfg["concurrency"]}


def _cache_key(query: str) -> str:
    """缓存 key 必须把「检索口径」一起编码。

    只按 query 建 key 的话，改了 depth/raw 开关后 24 小时内还会命中旧口径的结果，
    用户以为开了高级检索，实际拿到的还是 basic 摘要——比直接报错更难查。
    """
    norm = " ".join((query or "").lower().split())[:1200]
    raw = f"r{_cfg['raw_chars']}" if _cfg["include_raw"] else "r0"
    tag = f"{_cfg['depth']}|{raw}|{_cfg['max_results']}"
    return hashlib.sha256(f"tavily|general|{tag}|{norm}".encode()).hexdigest()


def _shape(data: dict) -> tuple[list[dict], list[dict]]:
    """Tavily 响应 -> (sources, documents)。

    `sources` 保持升级前的字段与截断长度，前端、PDF、历史都按它渲染；
    `documents` 只有内部图状态用，正文按 `raw_content_chars` 截断，绝不整页进提示词。
    """
    sources: list[dict] = []
    docs: list[dict] = []
    for it in (data.get("results") or [])[:_cfg["max_results"]]:
        if not isinstance(it, dict):
            continue
        url = str(it.get("url") or "").strip()
        if not url:
            continue
        sources.append({
            "title": str(it.get("title") or url)[:180],
            "url": url[:400],
            "snippet": str(it.get("content") or "")[:700],
            "score": round(float(it.get("score") or 0.0), 4),
            "published": str(it.get("published_date") or "")[:32],
        })
        raw = it.get("raw_content")
        if _cfg["include_raw"] and isinstance(raw, str) and raw.strip():
            docs.append({"url": url[:400],
                         "title": str(it.get("title") or url)[:180],
                         "content": raw[:_cfg["raw_chars"]]})
    return sources, docs


def _result(ok: bool, *, skipped: bool = False, cached: bool = False,
            sources: list[dict] | None = None, documents: list[dict] | None = None,
            answer: str = "", error: str = "",
            kind: SearchError | None = None) -> dict:
    return {"ok": ok, "skipped": skipped, "cached": cached,
            "sources": sources or [], "documents": documents or [], "answer": answer,
            "error": error, "error_kind": kind.value if kind else "",
            "search_depth": _cfg["depth"]}


async def search(query: str) -> dict:
    """返回 {ok, skipped, cached, sources, documents, answer, error, error_kind}，永不抛异常。"""
    q = (query or "").strip()
    if len(q) < 2:
        return _result(False, skipped=True, error=ERROR_TEXT[SearchError.SHORT],
                       kind=SearchError.SHORT)
    if not _cfg["enabled"] or _client is None:
        return _result(False, skipped=True, error=ERROR_TEXT[SearchError.DISABLED],
                       kind=SearchError.DISABLED)

    ckey = _cache_key(q)
    hit = db.web_cache_get(ckey, _cfg["ttl"])
    if isinstance(hit, dict):
        logger.info("tavily 缓存命中 q=%.60s sources=%d", q, len(hit.get("sources") or []))
        return _result(True, cached=True, sources=hit.get("sources") or [],
                       documents=hit.get("documents") or [], answer=hit.get("answer") or "")

    body: dict[str, Any] = {"query": q[:500], "topic": "general",
                            "search_depth": _cfg["depth"],
                            "max_results": _cfg["max_results"], "include_answer": True}
    if _cfg["include_raw"]:
        # raw_content 只有 advanced（旧版叫 pro/expert）才会真的带回来，basic 下这个字段是空的
        body["include_raw_content"] = True
    headers = {"Authorization": f"Bearer {_cfg['key']}"}
    last, kind = "", SearchError.SERVER
    t0 = time.monotonic()
    async with _gate_for(_cfg["concurrency"]):
        for attempt in range(_cfg["retries"] + 1):
            try:
                r = await _client.post("/search", json=body, headers=headers)
                if r.status_code in (401, 403):
                    kind = SearchError.AUTH
                    last = ERROR_TEXT[kind].format(code=r.status_code)
                    break                       # Key 错，重试没有意义
                if r.status_code == 429:
                    kind = SearchError.RATE
                    last = ERROR_TEXT[kind]
                elif r.status_code >= 500:
                    kind = SearchError.SERVER
                    last = ERROR_TEXT[kind].format(code=r.status_code)
                elif not r.is_success:
                    kind = SearchError.HTTP
                    last = ERROR_TEXT[kind].format(code=r.status_code)
                    break
                else:
                    data = r.json()
                    sources, docs = _shape(data if isinstance(data, dict) else {})
                    payload = {"sources": sources, "documents": docs,
                               "answer": str((data or {}).get("answer") or "")[:2000]}
                    if sources:
                        db.web_cache_put(ckey, payload)
                    logger.info("tavily ok q=%.60s sources=%d raw=%d cost=%.2fs",
                                q, len(sources), len(docs), time.monotonic() - t0)
                    return _result(True, sources=sources, documents=docs,
                                   answer=payload["answer"])
            except httpx.TimeoutException:
                kind = SearchError.TIMEOUT
                last = ERROR_TEXT[kind].format(timeout=_cfg["timeout"])
            except httpx.HTTPError as exc:
                kind = SearchError.NETWORK
                last = ERROR_TEXT[kind].format(exc=type(exc).__name__)
            except Exception as exc:                       # JSON 解析等意外也不许冒泡到前端
                kind = SearchError.PARSE
                last = ERROR_TEXT[kind].format(exc=type(exc).__name__)
                logger.warning("tavily 解析失败: %s", exc)
            if _fatal(kind):
                break
            if attempt < _cfg["retries"]:
                await asyncio.sleep(1.2 * (attempt + 1))
    cost = time.monotonic() - t0
    logger.warning("tavily 降级 q=%.60s cost=%.2fs kind=%s err=%s", q, cost, kind.value, last)
    return _result(False, error=f"联网检索暂不可用（{last}），已基于文献原文继续分析", kind=kind)
