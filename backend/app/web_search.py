"""Tavily 联网检索：全局连接池 + 超时 + 重试≤2 + 结果缓存 + 失败降级。

红线：任何检索失败都只写进 error 字段，不抛异常打断分析链路；
API Key 只从服务端环境变量读取，绝不出现在前端响应或日志里。
"""
import asyncio
import hashlib
import logging
import time
from typing import Any

import httpx

from . import db
from .config import Settings

logger = logging.getLogger("keyan.web_search")

_client: httpx.AsyncClient | None = None
_cfg: dict[str, Any] = {"key": "", "ttl": 24 * 3600.0, "retries": 2, "max_results": 5,
                        "timeout": 20, "enabled": False}


def configure(settings: Settings) -> None:
    """lifespan 里调用一次；换 Key / 改地址时重建客户端。"""
    global _cfg
    _cfg = {
        "key": (settings.tavily_api_key or "").strip(),
        "ttl": max(0, settings.search_cache_hours) * 3600.0,
        "retries": max(0, min(2, settings.max_retries)),
        "max_results": 5,
        "timeout": max(5, settings.tavily_timeout),
        "enabled": bool((settings.tavily_api_key or "").strip()),
    }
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
    """给 /health 用：只暴露是否可用，不回显 Key。"""
    return {"provider": "tavily", "enabled": _cfg["enabled"],
            "cache_ttl_seconds": int(_cfg["ttl"]), "max_results": _cfg["max_results"]}


def _cache_key(query: str) -> str:
    norm = " ".join((query or "").lower().split())[:1200]
    return hashlib.sha256(f"tavily|general|{_cfg['max_results']}|{norm}".encode()).hexdigest()


def _shape(data: dict) -> list[dict]:
    out: list[dict] = []
    for it in (data.get("results") or [])[:_cfg["max_results"]]:
        if not isinstance(it, dict):
            continue
        url = str(it.get("url") or "").strip()
        if not url:
            continue
        out.append({
            "title": str(it.get("title") or url)[:180],
            "url": url[:400],
            "snippet": str(it.get("content") or "")[:700],
            "score": round(float(it.get("score") or 0.0), 4),
            "published": str(it.get("published_date") or "")[:32],
        })
    return out


async def search(query: str) -> dict:
    """返回 {ok, skipped, cached, sources, answer, error}，永不抛异常。"""
    q = (query or "").strip()
    if len(q) < 2:
        return {"ok": False, "skipped": True, "cached": False, "sources": [], "answer": "",
                "error": "检索词过短，已跳过联网检索"}
    if not _cfg["enabled"] or _client is None:
        return {"ok": False, "skipped": True, "cached": False, "sources": [], "answer": "",
                "error": "未配置 TAVILY_API_KEY，跳过联网检索，仅基于文献原文分析"}

    ckey = _cache_key(q)
    hit = db.web_cache_get(ckey, _cfg["ttl"])
    if isinstance(hit, dict):
        logger.info("tavily 缓存命中 q=%.60s sources=%d", q, len(hit.get("sources") or []))
        return {"ok": True, "skipped": False, "cached": True,
                "sources": hit.get("sources") or [], "answer": hit.get("answer") or "",
                "error": ""}

    body = {"query": q[:500], "topic": "general", "search_depth": "basic",
            "max_results": _cfg["max_results"], "include_answer": True}
    headers = {"Authorization": f"Bearer {_cfg['key']}"}
    last = ""
    t0 = time.monotonic()
    for attempt in range(_cfg["retries"] + 1):
        try:
            r = await _client.post("/search", json=body, headers=headers)
            if r.status_code in (401, 403):
                last = f"鉴权失败（{r.status_code}），请检查 TAVILY_API_KEY"
                break                       # Key 错，重试没有意义
            if r.status_code == 429:
                last = "触发限流或额度用尽（429）"
            elif r.status_code >= 500:
                last = f"Tavily 服务异常（{r.status_code}）"
            elif not r.is_success:
                last = f"检索请求被拒绝（{r.status_code}）"
                break
            else:
                data = r.json()
                sources = _shape(data if isinstance(data, dict) else {})
                payload = {"sources": sources,
                           "answer": str((data or {}).get("answer") or "")[:2000]}
                if sources:
                    db.web_cache_put(ckey, payload)
                logger.info("tavily ok q=%.60s sources=%d cost=%.2fs",
                            q, len(sources), time.monotonic() - t0)
                return {"ok": True, "skipped": False, "cached": False,
                        "sources": sources, "answer": payload["answer"], "error": ""}
        except httpx.TimeoutException:
            last = f"联网检索超时（{_cfg['timeout']}s）"
        except httpx.HTTPError as exc:
            last = f"联网检索网络异常：{type(exc).__name__}"
        except Exception as exc:                       # JSON 解析等意外也不许冒泡到前端
            last = f"联网检索响应解析失败：{type(exc).__name__}"
            logger.warning("tavily 解析失败: %s", exc)
        if attempt < _cfg["retries"]:
            await asyncio.sleep(1.2 * (attempt + 1))
    cost = time.monotonic() - t0
    logger.warning("tavily 降级 q=%.60s cost=%.2fs err=%s", q, cost, last)
    return {"ok": False, "skipped": False, "cached": False, "sources": [], "answer": "",
            "error": f"联网检索暂不可用（{last}），已基于文献原文继续分析"}
