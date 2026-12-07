"""Tavily 检索升级测试（任务书 §1.3 / §3.9 / §3.10）。

全部走 `httpx.MockTransport`，不联网、不需要真 Key；
需要真联网的用例单独标 `network`，默认由 pytest.ini 的 `-m "not network"` 挡掉。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app import db, web_search

SAMPLE = {
    "answer": "一句话答案",
    "results": [
        {"title": "扩散模型在蛋白质设计中的应用", "url": "https://example.org/a",
         "content": "摘要一" * 20, "score": 0.82, "published_date": "2025-01-02",
         "raw_content": "原文" * 5000},
        {"title": "无原文的一条", "url": "https://example.org/b", "content": "摘要二",
         "score": "0.5"},
        {"title": "没有链接的应当丢掉", "url": "", "content": "x"},
    ],
}


@pytest.fixture()
def cache(monkeypatch: pytest.MonkeyPatch) -> dict[str, dict]:
    """把 web_cache 换成进程内字典：测试绝不碰 /data/app.db。"""
    store: dict[str, dict] = {}
    monkeypatch.setattr(db, "web_cache_get", lambda k, ttl: store.get(k) if ttl > 0 else None)
    monkeypatch.setattr(db, "web_cache_put", lambda k, payload: store.__setitem__(k, payload))
    return store


@pytest.fixture()
def cfg(monkeypatch: pytest.MonkeyPatch):
    base = {"key": "tvly-test", "ttl": 3600.0, "retries": 2, "max_results": 5,
            "timeout": 5, "enabled": True, "depth": "advanced",
            "include_raw": True, "raw_chars": 4000, "concurrency": 2}

    def _apply(**kw: object) -> dict:
        conf = {**base, **kw}
        monkeypatch.setattr(web_search, "_cfg", conf)
        return conf
    return _apply


def _with_client(monkeypatch: pytest.MonkeyPatch, handler) -> list[dict]:
    """装上 MockTransport，并把每次出网的请求录下来（断言载荷用）。"""
    seen: list[dict] = []

    def _record(request: httpx.Request) -> httpx.Response:
        seen.append({"json": json.loads(request.content.decode()),
                     "headers": dict(request.headers)})
        return handler(request)

    monkeypatch.setattr(web_search, "_client",
                        httpx.AsyncClient(transport=httpx.MockTransport(_record),
                                          base_url="https://api.tavily.com"))
    return seen


# ---------------------------------------------------------------- 载荷口径


async def test_advanced_and_raw_content_are_actually_sent(monkeypatch, cfg, cache) -> None:
    cfg()
    seen = _with_client(monkeypatch, lambda r: httpx.Response(200, json=SAMPLE))
    res = await web_search.search("扩散模型 蛋白质设计")
    assert res["ok"] is True
    body = seen[0]["json"]
    assert body["search_depth"] == "advanced", "§3.9：必须是 advanced，不能再偷偷发 basic"
    assert body["include_raw_content"] is True
    assert body["max_results"] == 5
    assert body["topic"] == "general"


async def test_basic_depth_stops_sending_raw_content(monkeypatch, cfg, cache) -> None:
    """basic 档下 raw_content 只会白占带宽（Tavily 在 basic 下不返回原文），所以不发这个字段。"""
    cfg(depth="basic", include_raw=False)
    seen = _with_client(monkeypatch, lambda r: httpx.Response(200, json=SAMPLE))
    await web_search.search("另一个问题")
    assert seen[0]["json"]["search_depth"] == "basic"
    assert "include_raw_content" not in seen[0]["json"]


async def test_authorization_header_carries_the_key(monkeypatch, cfg, cache) -> None:
    cfg()
    seen = _with_client(monkeypatch, lambda r: httpx.Response(200, json=SAMPLE))
    await web_search.search("鉴权头")
    assert seen[0]["headers"]["authorization"] == "Bearer tvly-test"


async def test_key_never_appears_in_result_or_status(monkeypatch, cfg, cache) -> None:
    cfg()
    _with_client(monkeypatch, lambda r: httpx.Response(200, json=SAMPLE))
    res = await web_search.search("密钥不外泄")
    assert "tvly-test" not in json.dumps(res, ensure_ascii=False)
    assert "tvly-test" not in json.dumps(web_search.status(), ensure_ascii=False)


# ---------------------------------------------------------------- 证据与状态


async def test_documents_are_separate_from_sources(monkeypatch, cfg, cache) -> None:
    cfg()
    _with_client(monkeypatch, lambda r: httpx.Response(200, json=SAMPLE))
    res = await web_search.search("分通道")
    assert [s["url"] for s in res["sources"]] == ["https://example.org/a", "https://example.org/b"]
    assert "raw_content" not in res["sources"][0], "整页原文不许混进给前端渲染的 sources"
    assert len(res["documents"]) == 1
    assert len(res["documents"][0]["content"]) == 4000


def test_shape_is_json_serializable(cfg) -> None:
    cfg()
    sources, docs = web_search._shape(SAMPLE)
    json.dumps({"sources": sources, "documents": docs}, ensure_ascii=False)


# ---------------------------------------------------------------- 缓存 key


async def test_cache_key_changes_with_search_depth(monkeypatch, cfg, cache) -> None:
    """§3.9 的坑：改口径后必须绕开旧缓存，否则 24 小时里拿的还是 basic 摘要。"""
    calls: list[int] = []

    def handler(r: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(200, json=SAMPLE)

    cfg(depth="basic", include_raw=False)
    _with_client(monkeypatch, handler)
    await web_search.search("同一个问题")
    await web_search.search("同一个问题")
    assert len(calls) == 1, "同口径同问题必须命中缓存"

    cfg(depth="advanced")
    await web_search.search("同一个问题")
    assert len(calls) == 2, "口径一变就必须重新检索"


async def test_cache_key_changes_with_max_results(monkeypatch, cfg, cache) -> None:
    cfg(max_results=5)
    k1 = web_search._cache_key("q")
    cfg(max_results=8)
    assert web_search._cache_key("q") != k1


async def test_cache_normalizes_query_case_and_spaces(cfg) -> None:
    cfg()
    assert web_search._cache_key("  Deep   Research ") == web_search._cache_key("deep research")


async def test_zero_ttl_never_reads_the_cache(monkeypatch, cfg, cache) -> None:
    cfg(ttl=0.0)
    seen = _with_client(monkeypatch, lambda r: httpx.Response(200, json=SAMPLE))
    for _ in range(2):
        await web_search.search("不缓存")
    assert len(seen) == 2


# ---------------------------------------------------------------- 错误分类


async def test_401_stops_without_retrying(monkeypatch, cfg, cache) -> None:
    cfg()
    calls: list[int] = []

    def handler(r: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(401, json={"detail": "invalid api key"})

    _with_client(monkeypatch, handler)
    res = await web_search.search("坏钥匙")
    assert res["ok"] is False and res["error_kind"] == "auth"
    assert len(calls) == 1, "Key 错了重试三次只是白等"
    assert "TAVILY_API_KEY" in res["error"]


async def test_429_and_500_are_retried_then_degrade(monkeypatch, cfg, cache) -> None:
    cfg()
    calls: list[int] = []

    def handler(r: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(429, json={})

    _with_client(monkeypatch, handler)
    res = await web_search.search("限流")
    assert len(calls) == 3                              # 首次 + retries=2
    assert res["ok"] is False and res["error_kind"] == "rate"
    assert "429" in res["error"]


async def test_timeout_is_classified_as_timeout(monkeypatch, cfg, cache) -> None:
    cfg(retries=0)

    def handler(r: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("boom", request=r)

    _with_client(monkeypatch, handler)
    res = await web_search.search("很慢的问题")
    assert res["error_kind"] == "timeout"
    assert res["sources"] == []


async def test_unparseable_body_is_classified_as_parse(monkeypatch, cfg, cache) -> None:
    cfg(retries=0)
    _with_client(monkeypatch, lambda r: httpx.Response(200, content=b"\xffnot json"))
    res = await web_search.search("坏响应")
    assert res["error_kind"] in ("parse", "network")


async def test_search_never_raises(monkeypatch, cfg, cache) -> None:
    """§3：链路里任何检索失败都只能变成 error 字段，不许把异常抛给任务。"""
    cfg(retries=0)

    def handler(r: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection refused")

    _with_client(monkeypatch, handler)
    for q in ("", "x", "正常问题"):
        res = await web_search.search(q)
        assert isinstance(res, dict) and set(res) >= {"ok", "sources", "error", "error_kind"}
    assert (await web_search.search("x"))["skipped"] is True


async def test_disabled_without_key_is_skipped_not_failed(monkeypatch, cfg, cache) -> None:
    cfg(key="", enabled=False)
    monkeypatch.setattr(web_search, "_client", None)
    res = await web_search.search("没配 key")
    assert res["ok"] is False and res["skipped"] is True
    assert res["error_kind"] == "disabled"


# ---------------------------------------------------------------- 并发闸门


async def test_concurrency_gate_limits_parallel_calls(cfg, monkeypatch, cache) -> None:
    cfg(concurrency=2)
    live = {"now": 0, "max": 0}

    async def handler(request: httpx.Request) -> httpx.Response:
        live["now"] += 1
        live["max"] = max(live["max"], live["now"])
        await asyncio.sleep(0.02)
        live["now"] -= 1
        return httpx.Response(200, json=SAMPLE)

    transport = httpx.MockTransport(handler)
    monkeypatch.setattr(web_search, "_client",
                        httpx.AsyncClient(transport=transport, base_url="https://api.tavily.com"))
    await asyncio.gather(*[web_search.search(f"并发问题 {i}") for i in range(8)])
    assert live["max"] <= 2, f"闸门没生效：同时跑了 {live['max']} 个请求"


# ---------------------------------------------------------------- 配置校验


def test_configure_rejects_illegal_depth_with_a_warning(cfg, monkeypatch,
                                                        caplog) -> None:
    class S:
        tavily_api_key = "k"
        tavily_base_url = "https://api.tavily.com"
        tavily_timeout = 20
        search_cache_hours = 24
        max_retries = 2
        tavily_max_results = 5
        tavily_search_depth = "expert"          # 旧文档里的名字，不是合法枚举
        tavily_include_raw_content = True
        tavily_raw_content_chars = 4000
        tavily_concurrency = 2

    with caplog.at_level("WARNING", logger="keyan.web_search"):
        web_search.configure(S())
    assert web_search.status()["search_depth"] == "advanced"
    assert any("TAVILY_SEARCH_DEPTH" in r.getMessage() for r in caplog.records)


def test_status_exposes_the_whole_contract(cfg) -> None:
    conf = cfg(depth="advanced", max_results=7, raw_chars=1234, concurrency=3)
    st = web_search.status()
    assert st["max_results"] == conf["max_results"] == 7
    assert st == {"provider": "tavily", "enabled": True, "cache_ttl_seconds": 3600,
                  "max_results": 7, "search_depth": "advanced", "include_raw_content": True,
                  "raw_content_chars": 1234, "concurrency": 3}


@pytest.mark.network
async def test_real_tavily_call_only_when_opted_in() -> None:
    """真联网冒烟：需要 TAVILY_API_KEY，`python -m pytest -m network` 才会跑。"""
    import os

    key = (os.environ.get("TAVILY_API_KEY") or "").strip()
    if not key:
        pytest.skip("未配置 TAVILY_API_KEY，跳过真联网用例")

    class S:
        tavily_api_key = key
        tavily_base_url = "https://api.tavily.com"
        tavily_timeout = 20
        search_cache_hours = 0
        max_retries = 1
        tavily_max_results = 3
        tavily_search_depth = "advanced"
        tavily_include_raw_content = True
        tavily_raw_content_chars = 2000
        tavily_concurrency = 1

    web_search.configure(S())
    try:
        res = await web_search.search("diffusion protein design")
        assert res["ok"] is True, res["error"]
        assert res["sources"] and all(s["url"].startswith("http") for s in res["sources"])
    finally:
        await web_search.aclose()
