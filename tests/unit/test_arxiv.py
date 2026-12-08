"""知识前沿的 arXiv 追踪：目次必须来自接口，缓存回落必须说实话。

这一层存在的唯一理由，是模型说不出上周的 arXiv 编号。所以用例盯着三件事：
① 条目字段全部来自 Atom 原文（parse_feed 不许自己补字段）；
② 抓取失败一律降级成 `source:"cache"` + 中文原因，绝不 500，也绝不清空已有目次；
③ 被引数只来自 OpenAlex，查不到保持 -1（未查），不能和「0 引用」混为一谈。
"""
from __future__ import annotations

import asyncio
import json
import time
import types

import httpx
import pytest

from app import arxiv, db


FEED = """<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom"
      xmlns:arxiv="http://arxiv.org/schemas/atom">
  <title>ArXiv Query</title>
  <entry>
    <id>http://arxiv.org/abs/2612.08645v1</id>
    <updated>2026-12-06T01:12:33Z</updated>
    <published>2026-12-05T17:59:59Z</published>
    <title>Automated   analysis of
      nanoparticle heating performance</title>
    <summary>摘要正文：磁热损耗的自动化评估流程。</summary>
    <author><name>Iago Lopez-Vazquez</name></author>
    <author><name>David Serantes</name></author>
    <author><name>Oscar Iglesias</name></author>
    <author><name>Fourth Author</name></author>
    <link rel="alternate" href="http://arxiv.org/abs/2612.08645v1"/>
    <link title="pdf" href="http://arxiv.org/pdf/2612.08645v1"/>
    <category term="cond-mat.mes-hall"/>
    <category term="cond-mat.other"/>
    <arxiv:comment>12 pages, 5 figures</arxiv:comment>
    <arxiv:doi>10.48550/arXiv.2612.08645</arxiv:doi>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/1706.03762v5</id>
    <updated>2023-08-01T00:00:00Z</updated>
    <published>2017-06-15T00:00:00Z</published>
    <title>Attention Is All You Need</title>
    <summary>Vaswani et al.</summary>
    <author><name>Ashish Vaswani</name></author>
    <author><name>Noam Shazeer</name></author>
    <link rel="alternate" href="http://arxiv.org/abs/1706.03762v5"/>
    <category term="cs.LG"/>
  </entry>
  <entry><id></id><title>空 id 必须丢掉</title></entry>
</feed>
"""


@pytest.fixture()
def store(tmp_path, monkeypatch: pytest.MonkeyPatch):
    """独立库 + 清空 30s 抓取节流的状态：否则用例之间会互相吃掉对方的「live」。"""
    db.init_db(str(tmp_path / "k.db"))
    monkeypatch.setattr(arxiv, "_last_fetch", {})
    uid = db.create_user("reader", "hash-r")["id"]
    return uid


class _FakeClient:
    def __init__(self, resp, exc, seen):
        self.resp, self.exc, self.seen = resp, exc, seen

    async def __aenter__(self):
        return self

    async def __aexit__(self, *a):
        return False

    async def get(self, url, **kw):
        self.seen.append(url)
        if self.exc:
            raise self.exc
        return self.resp


def _patch_network(monkeypatch: pytest.MonkeyPatch, *, resp=None, exc=None) -> list[str]:
    """替换掉 arxiv 模块里的 AsyncClient：整条链路离线可测，断言的是「发了什么 URL」。"""
    seen: list[str] = []
    monkeypatch.setattr(arxiv, "httpx", types.SimpleNamespace(
        AsyncClient=lambda **kw: _FakeClient(resp, exc, seen),
        Timeout=httpx.Timeout, TimeoutException=httpx.TimeoutException,
        HTTPError=httpx.HTTPError,
    ))
    return seen


# ------------------------------------------------------------------------ Atom 解析

def test_parse_feed_keeps_only_interface_fields() -> None:
    items = arxiv.parse_feed(FEED)
    assert [i["id"] for i in items] == ["2612.08645v1", "1706.03762v5"], "空 id 的 entry 直接丢弃"
    a, b = items
    assert a["title"] == "Automated analysis of nanoparticle heating performance", \
        "标题里的换行和多余空格要压平，否则目次列表一行高一行低"
    assert a["base"] == "2612.08645" and a["cat"] == "cond-mat.mes-hall"
    assert a["authors"] == "Iago Lopez-Vazquez, David Serantes, Oscar Iglesias, Fourth Author"
    assert a["author_count"] == 4 and a["pdf"] == "http://arxiv.org/pdf/2612.08645v1"
    assert a["doi"] == "10.48550/arXiv.2612.08645"
    assert a["published"] == arxiv.calendar_utc(
        time.strptime("2026-12-05T17:59:59Z", "%Y-%m-%dT%H:%M:%SZ")), "UTC 解析不能掺进本机时区"
    assert a["updated"] > a["published"]
    assert "cond-mat.other" in a["tags"]
    # 第二条没有 pdf link：由 abs 链接推导，不能留空，否则前端「PDF」按钮是死的
    assert b["pdf"] == "http://arxiv.org/pdf/1706.03762v5"
    assert b["doi"] == "" and b["comment"] == ""


def test_parse_feed_survives_garbage() -> None:
    assert arxiv.parse_feed("<html>网关劫持</html>") == []
    assert arxiv.parse_feed("") == []


def test_base_id_strips_version_suffix() -> None:
    assert arxiv.base_id("1706.03762v5") == "1706.03762"
    assert arxiv.base_id(" 2612.08645v1 ") == "2612.08645"
    assert arxiv.base_id("") == ""


def test_stamp_falls_back_without_inventing_a_date() -> None:
    assert arxiv._stamp("") == 0.0
    assert arxiv._stamp("不是时间") == 0.0
    assert arxiv._stamp("2026-12-05T17:59:59Z") > 0


def test_cite_gbt7714_cuts_authors_after_three() -> None:
    items = arxiv.parse_feed(FEED)
    cite = arxiv.cite_gbt7714(items[0])
    assert "Fourth Author" not in cite, "GB/T 7714：超过 3 人只列前三位加「等」"
    assert "Iago Lopez-Vazquez, David Serantes, Oscar Iglesias等" in cite
    assert "[OL]" in cite and "arXiv:2612.08645v1" in cite and "2026." in cite
    assert cite.rstrip().endswith("http://arxiv.org/abs/2612.08645v1.")
    two = arxiv.cite_gbt7714(items[1])
    assert "等" not in two and "Ashish Vaswani, Noam Shazeer" in two


# ------------------------------------------------------------------------ 抓取与回落

async def test_unknown_category_never_touches_network(store, monkeypatch) -> None:
    seen = _patch_network(monkeypatch, resp=httpx.Response(200, text=FEED))
    res = await arxiv.sync("nope.nope", force=True)
    assert res["ok"] is False and res["source"] == "none" and res["count"] == 0
    assert "未知栏目" in res["error"]
    assert seen == [], "未知栏目连请求都不该发，别把 400 留给 arXiv"


async def test_sync_live_writes_items_and_asks_for_newest_first(store, monkeypatch) -> None:
    seen = _patch_network(monkeypatch, resp=httpx.Response(200, text=FEED))
    res = await arxiv.sync("cond-mat.mes-hall", max_results=10, force=True)
    assert res == {"ok": True, "source": "live", "count": 2, "error": ""}
    url = seen[0]
    assert "sortBy=submittedDate" in url and "sortOrder=descending" in url
    assert "max_results=10" in url and "cat%3Acond-mat.mes-hall" in url
    rows = db.arxiv_items(cat="cond-mat.mes-hall")
    assert [r["id"] for r in rows] == ["2612.08645v1"]
    assert rows[0]["citations"] == -1, "新入库的被引数必须是未查，不是 0"


async def test_sync_days_window_adds_submitted_date_range(store, monkeypatch) -> None:
    seen = _patch_network(monkeypatch, resp=httpx.Response(200, text=FEED))
    await arxiv.sync("quant-ph", days=7, max_results=5, force=True)
    assert "submittedDate%3A%5B" in seen[0], "「网络首发」靠 submittedDate 区间，不是靠前端切片"


async def test_sync_second_click_inside_guard_window_reuses_db(store, monkeypatch) -> None:
    _patch_network(monkeypatch, resp=httpx.Response(200, text=FEED))
    await arxiv.sync("cs.LG", force=True)
    res = await arxiv.sync("cs.LG")          # 用户手快点了两次
    assert res["source"] == "recent" and res["ok"] is True
    # cs.LG 命中 1 篇（另一篇属 cond-mat.mes-hall）：recent 的数量取自库里，不是接口条数
    assert res["count"] == 1 and res["wait"] > 0
    assert "arxiv.org" not in json.dumps(res)


async def test_sync_timeout_degrades_to_cache_without_emptying_the_page(store, monkeypatch) -> None:
    _patch_network(monkeypatch, resp=httpx.Response(200, text=FEED))
    await arxiv.sync("cs.LG", force=True)
    seen = _patch_network(monkeypatch, exc=httpx.TimeoutException("boom"))
    res = await arxiv.sync("cs.LG", force=True)
    assert res["ok"] is False and res["source"] == "cache"
    assert res["count"] == 1, "断网时页面还得看得见旧目次，数量要说实话"
    assert "未响应" in res["error"]
    assert len(seen) == 1


async def test_sync_http_error_and_os_failure_both_report_cache(store, monkeypatch) -> None:
    _patch_network(monkeypatch, resp=httpx.Response(503, text="unavailable"))
    res = await arxiv.sync("physics.optics", force=True)
    assert res["source"] == "cache" and "HTTP 503" in res["error"]
    _patch_network(monkeypatch, exc=OSError("getaddrinfo failed"))
    res = await arxiv.sync("physics.app-ph", force=True)
    assert res["source"] == "cache" and "OSError" in res["error"]


async def test_sync_empty_feed_is_not_reported_as_success(store, monkeypatch) -> None:
    _patch_network(monkeypatch, resp=httpx.Response(200, text=FEED))
    await arxiv.sync("cs.LG", force=True)
    _patch_network(monkeypatch, resp=httpx.Response(200, text="<feed></feed>"))
    res = await arxiv.sync("physics.chem-ph", force=True)
    assert res["ok"] is False and res["source"] == "cache"
    assert "没有可用条目" in res["error"], "空手而归要说「没抓到」，不能摆出一副抓完了的样子"


# ------------------------------------------------------------------------ 被引数

async def test_refresh_citations_uses_pipe_filter_and_keeps_unknown(store, monkeypatch) -> None:
    db.upsert_arxiv_items([
        {"id": "1706.03762v5", "cat": "cs.LG", "title": "Attention Is All You Need",
         "published": time.time(), "link": "http://arxiv.org/abs/1706.03762v5"},
        {"id": "2612.08645v1", "cat": "cond-mat.mes-hall", "title": "没被 OpenAlex 收录的新稿",
         "published": time.time(), "link": "http://arxiv.org/abs/2612.08645v1"},
    ])
    body = {"results": [{"doi": "https://doi.org/10.48550/arXiv.1706.03762",
                         "cited_by_count": 130611}]}
    seen = _patch_network(monkeypatch, resp=httpx.Response(200, json=body))
    res = await arxiv.refresh_citations(["1706.03762v5", "2612.08645v1"])
    assert res == {"ok": True, "asked": 2, "updated": 1, "found": 1, "error": ""}
    assert "doi%3A10.48550%2FarXiv.1706.03762%7C10.48550%2FarXiv.2612.08645" in seen[0], \
        "OpenAlex 多值用 | 分隔（URL 编码成 %7C），写成逗号会被当成另一个 filter 直接 400"
    assert db.arxiv_get("1706.03762v5")["citations"] == 130611
    assert db.arxiv_get("2612.08645v1")["citations"] == -1, "查不到就保持未查，别写 0 冒充零引用"


async def test_refresh_citations_failures_keep_minus_one(store, monkeypatch) -> None:
    db.upsert_arxiv_items([{"id": "1706.03762v5", "cat": "cs.LG", "title": "T",
                            "published": time.time()}])
    _patch_network(monkeypatch, resp=httpx.Response(429, text="rate limited"))
    res = await arxiv.refresh_citations(["1706.03762v5"])
    assert res["ok"] is False and "429" in res["error"]
    _patch_network(monkeypatch, exc=httpx.TimeoutException("slow"))
    assert (await arxiv.refresh_citations(["1706.03762v5"]))["ok"] is False
    assert db.arxiv_get("1706.03762v5")["citations"] == -1
    assert (await arxiv.refresh_citations([]))["ok"] is False, "空清单不发请求"


def test_regrab_keeps_citations_and_never_downgrades(store) -> None:
    db.upsert_arxiv_items([{"id": "x1v1", "cat": "cs.LG", "title": "旧标题", "published": 1.0}])
    db.set_arxiv_citations({"x1v1": 40})
    db.upsert_arxiv_items([{"id": "x1v1", "cat": "cs.LG", "title": "新标题", "published": 1.0}])
    row = db.arxiv_get("x1v1")
    assert row["title"] == "新标题" and row["citations"] == 40, \
        "重抓摘要不能把被引数抹回 -1：那是另一条链路的成果"
    assert db.set_arxiv_citations({"x1v1": 10}) == 0, \
        "接口只会给更低的数时不覆盖（并发/脏数据不让榜倒退）"
    assert db.set_arxiv_citations({"x1v1": -1}) == 0, "-1 是「未查」哨兵，不能当数据写库"


# ------------------------------------------------------------------------ 库层口径

def test_month_filter_and_search_share_the_same_truth(store) -> None:
    now = time.time()
    db.upsert_arxiv_items([
        {"id": "a", "cat": "cs.LG", "title": "扩散模型的采样加速", "abstract": "score based",
         "authors": "张三", "published": now, "updated": now},
        {"id": "b", "cat": "cs.CV", "title": "旧论文", "abstract": "很久以前",
         "authors": "李四", "published": now - 40 * 86400, "updated": now - 40 * 86400},
    ])
    months = db.arxiv_months()
    assert [m["month"] for m in months] == sorted(
        {time.strftime("%Y-%m", time.gmtime(now)),
         time.strftime("%Y-%m", time.gmtime(now - 40 * 86400))}, reverse=True)
    assert [m["count"] for m in months] == [1, 1], "过刊只列库里真存在的期号"
    this_month = db.arxiv_items(month=months[0]["month"])
    assert [r["id"] for r in this_month] == ["a"], "按期筛必须用 UTC 月份，否则跨时区会错一天"
    assert [r["id"] for r in db.arxiv_items(q="扩散")] == ["a"]
    assert [r["id"] for r in db.arxiv_items(q="李四")] == ["b"], "作者也要能搜到"
    assert [r["id"] for r in db.arxiv_items(since=now - 7 * 86400)] == ["a"], \
        "「网络首发」的窗口在 SQL 里截，不能靠前端切片"
    assert db.arxiv_overview("cs.LG")["count"] == 1


def test_track_is_idempotent_per_account(store) -> None:
    db.upsert_arxiv_items([{"id": "a", "cat": "cs.LG", "title": "T", "published": time.time()}])
    other = db.create_user("second", "hash-s")["id"]
    first = db.track_arxiv(store, "a", "view")
    again = db.track_arxiv(store, "a", "view")
    assert first == {"ok": True, "added": True, "count": 1}
    assert again["added"] is False and again["count"] == 1, "同一人反复刷新不能把阅读榜刷成 999+"
    assert db.track_arxiv(other, "a", "view")["count"] == 2
    assert db.arxiv_get("a")["read_count"] == 2
    assert db.track_arxiv(store, "missing", "view") == {"ok": False, "reason": "文献尚未入库"}
    with pytest.raises(ValueError):
        db.track_arxiv(store, "a", "spam")


def test_rankings_only_count_real_behaviour(store) -> None:
    now = time.time()
    db.upsert_arxiv_items([
        {"id": "hot", "cat": "cs.LG", "title": "大家都下", "published": now},
        {"id": "cold", "cat": "cs.LG", "title": "没人理", "published": now - 10},
        {"id": "cited", "cat": "cs.LG", "title": "高被引", "published": now - 20},
    ])
    u2 = db.create_user("other", "hash-o")["id"]
    for uid in (store, u2):
        db.track_arxiv(uid, "hot", "pdf")
    db.track_arxiv(store, "cold", "pdf")
    db.set_arxiv_citations({"cited": 77})
    assert [r["id"] for r in db.arxiv_ranking("pdf")] == ["hot", "cold"]
    assert db.arxiv_ranking("pdf")[0]["count"] == 2
    assert [r["id"] for r in db.arxiv_ranking("citations")] == ["cited"], \
        "未查（-1）的条目不得进入被引榜"
    assert db.arxiv_ranking("reads") == []
    with pytest.raises(ValueError):
        db.arxiv_ranking("views")
    assert db.arxiv_uncited("cs.LG") == ["hot", "cold"], "只列还没查被引的"


def test_by_ids_keeps_caller_order_and_drops_unknown(store) -> None:
    db.upsert_arxiv_items([{"id": "p1", "cat": "cs.LG", "title": "一", "published": 3},
                           {"id": "p2", "cat": "cs.LG", "title": "二", "published": 2},
                           {"id": "p3", "cat": "cs.LG", "title": "三", "published": 1}])
    assert [r["id"] for r in db.arxiv_by_ids(["p3", "ghost", "p1"])] == ["p3", "p1"], \
        "AI 追踪按用户勾选顺序解读，不能被 SQL 的 IN 顺序打乱"
    assert db.arxiv_by_ids([]) == []


def test_digest_payload_only_uses_stored_records(store) -> None:
    db.upsert_arxiv_items([{"id": "d1v1", "cat": "cs.LG", "title": "真实标题",
                            "abstract": "A" * 2000, "authors": "王五",
                            "published": time.time(), "link": "https://arxiv.org/abs/d1v1"}])
    recs = db.arxiv_by_ids(["d1v1"])
    text = arxiv.digest_payload("cs.LG", recs, 6)
    assert "arXiv:d1v1" in text and "真实标题" in text and "栏目：cs.LG（机器学习）" in text
    assert "A" * 1300 not in text, "摘要要截断，整段塞进提示词只是烧 token"
    assert "以下是 arXiv 接口返回的真实条目" in text


def test_delete_user_removes_reads_but_keeps_public_metadata(store) -> None:
    db.upsert_arxiv_items([{"id": "keep", "cat": "cs.LG", "title": "公共元数据",
                            "published": time.time()}])
    db.track_arxiv(store, "keep", "view")
    db.delete_user(store)
    assert db.arxiv_get("keep")["read_count"] == 0, "删号要清掉自己的点击，否则计数永远虚高"
    assert db.arxiv_get("keep") is not None, "文献元数据是公共的，不该跟着账户一起消失"


# ------------------------------------------------------------------------ jobs 追踪分支

class _Boom(Exception):
    pass


def _capture_stream(monkeypatch: pytest.MonkeyPatch, jobs, box: dict):
    async def fake_stream(jid, service, task, messages, level, override, *, tr=None, deadline=None):
        box["task"] = task
        box["messages"] = messages
        raise _Boom()
    # 测试里没人调 jobs.configure(settings)，_settings 这个全局因此不存在，先补成「未配置」
    monkeypatch.setattr(jobs, "_settings", None, raising=False)
    monkeypatch.setattr(jobs, "_stream_llm", fake_stream)


def test_track_mode_pulls_abstracts_server_side(store, monkeypatch) -> None:
    """前端只传编号，摘要在服务端从库里取——否则任何人改请求体就能给模型喂假论文。"""
    from app import jobs
    db.upsert_arxiv_items([{"id": "2612.08645v1", "cat": "cond-mat.mes-hall",
                            "title": "接口来的标题", "abstract": "接口来的摘要",
                            "authors": "作者甲", "published": time.time(),
                            "link": "http://arxiv.org/abs/2612.08645v1"}])
    captured: dict = {}
    _capture_stream(monkeypatch, jobs, captured)
    payload = {"track": {"cat": "cond-mat.mes-hall", "ids": ["2612.08645v1"]}}
    jid = db.create_job("knowledge-front", payload, store)
    with pytest.raises(_Boom):
        _run(jobs.run_doc(jid, payload, None, "knowledge-front"))
    user = captured["messages"][1]["content"]
    assert captured["messages"][0]["content"] == jobs.SKILL_TRACK["knowledge-front"], \
        "追踪模式要用「只许依据素材」的提示词"
    assert "2612.08645v1" in user and "接口来的摘要" in user
    assert captured["task"] == "reason"


def test_track_mode_refuses_when_nothing_is_stored(store, monkeypatch) -> None:
    """没抓过就让 AI 解读 = 让模型凭记忆编，这里必须直接失败并给出下一步动作。"""
    from app import jobs

    async def never(*a, **kw):
        raise AssertionError("条目没入库就不该走到模型")

    monkeypatch.setattr(jobs, "_settings", None, raising=False)
    monkeypatch.setattr(jobs, "_stream_llm", never)
    payload = {"track": {"ids": ["ghost"]}}
    jid = db.create_job("knowledge-front", payload, store)
    with pytest.raises(ValueError) as exc:
        _run(jobs.run_doc(jid, payload, None, "knowledge-front"))
    assert "请先点「抓取最新」" in str(exc.value)


def test_plain_topic_mode_still_works(store, monkeypatch) -> None:
    """无 track 字段时保持原有主题模式，老 job 不受这次改造影响。"""
    from app import jobs
    captured: dict = {}
    _capture_stream(monkeypatch, jobs, captured)
    payload = {"topic": "钙钛矿界面钝化", "extra": "面向研究生"}
    jid = db.create_job("knowledge-front", payload, store)
    with pytest.raises(_Boom):
        _run(jobs.run_doc(jid, payload, None, "knowledge-front"))
    assert captured["messages"][0]["content"] == jobs.SKILL_SYSTEM["knowledge-front"]
    assert "钙钛矿界面钝化" in captured["messages"][1]["content"]


def _run(coro):
    """run_doc 内部会同步 raise（未入库就失败），所以要跑完整条协程再断言异常。"""
    return asyncio.run(coro)
