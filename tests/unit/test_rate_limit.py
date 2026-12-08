"""限流分桶：只读 GET 与写请求各算各的额度。

盯防两件事：
1. 期刊门户一次浏览要发 3–5 个只读接口，和写请求共用一个小额度会让正常点击吃到 429，
   页面只能显示空列表——用户看到的是「没有数据」，真相是「被自己限流挡了」。
2. 读接口放宽不等于放行：超过 rate_limit_read_per_min 仍然必须 429。
"""
from __future__ import annotations

import pytest


@pytest.fixture()
def main(monkeypatch):
    from app import main as m
    # 不改全局默认值，只把这一条用例的额度调小，免得测限流要发几百个请求
    monkeypatch.setattr(m.settings, "rate_limit_per_min", 3)
    monkeypatch.setattr(m.settings, "rate_limit_read_per_min", 5)
    monkeypatch.setattr(m.settings, "rate_limit_llm_per_min", 2)
    for bucket in (m._hits, m._read_hits, m._llm_hits):
        bucket.clear()
    return m


def _client(main):
    from fastapi.testclient import TestClient
    # 不进 context manager：跳过 lifespan，纯测中间件，不碰数据库
    return TestClient(main.app)


def test_reads_do_not_burn_the_write_budget(main):
    c = _client(main)
    for _ in range(3):
        assert c.post("/api/arxiv/track", json={"id": "x", "kind": "view"}).status_code != 429
    assert c.post("/api/arxiv/track", json={"id": "x", "kind": "view"}).status_code == 429, \
        "写桶仍然生效"
    codes = [c.get("/api/arxiv/cats").status_code for _ in range(5)]
    assert codes == [200] * 5, "写请求打满之后，只读接口不该跟着一起被挡"


def test_reads_are_still_limited(main):
    c = _client(main)
    got = [c.get("/api/arxiv/cats").status_code for _ in range(6)]
    assert got[:5] == [200] * 5 and got[5] == 429, "读桶放宽到 5 就得在第 6 个拦住"


def test_llm_paths_keep_their_own_tighter_bucket(main):
    c = _client(main)
    assert c.post("/api/jobs", json={}).status_code != 429
    assert c.post("/api/jobs", json={}).status_code != 429
    assert c.post("/api/jobs", json={}).status_code == 429, "LLM 提交走独立小额度"
