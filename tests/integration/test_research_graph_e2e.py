"""端到端跑一遍科研链路：全程 mock，不联网、不出模型、不写真磁盘。

这一层要证明的是「链路本身没被打断」：deep 多出来的两步不改变交付物形状，
fast 档与升级前的五节点行为逐字一致，任何非致命节点失败都还能把报告交出去。
"""
from __future__ import annotations

from typing import Any

import pytest

from app import pdf_report, storage
from app.agent import research_graph as rg


class Settings:
    research_mode = "deep"
    # 这份替身报告写的是四段文献总结的标题，所以整条链路钉在 classic 骨架上；
    # 默认的 reviewer 三段骨架由 test_reviewer_style_... 单独覆盖。
    research_report_style = "classic"
    research_max_subquestions = 3
    research_reflect_rounds = 1
    max_tokens_report = 1200
    max_tokens_diagram = 600
    max_tokens_summary = 1200
    llm_first_token_seconds = 60
    llm_load_allowance = 150
    llm_stall_seconds = 90
    min_free_mem_mb = 0
    pdf_engine = "matplotlib"
    job_timeout_seconds = 900

    def llm_first_budget(self) -> float:
        return 210.0

    # 替身全部瞬时返回，预算给足只为绕过「剩余时间不足就跳过」那道闸，不产生真实等待。
    def node_timeouts(self) -> dict[str, float]:
        return {"plan": 30.0, "search": 30.0, "retrieve": 30.0, "reason": 60.0,
                "reflect": 60.0, "diagram": 30.0, "export": 30.0}


REPORT = (
    "## 一、文献核心结论\n\n该文提出 X 方法 [1]。\n\n"
    "## 二、方法与论证链路\n\n前提 → 模型 → 证据。\n\n"
    "## 三、与相关工作的关系\n\n与 Y 相比更省算力 [2]。\n\n"
    "## 四、局限与可拓展方向\n\n原文与检索结果未提供。\n\n"
    "## 参考文献\n\n- [1] https://a.dev\n"
)
MERMAID = "flowchart TD\n  A[输入] --> B[模型]\n  B --> C[结论]\n  C --> D[输出]\n"


@pytest.fixture()
def env(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """把图的外部依赖全部换成可控替身。"""
    box: dict[str, Any] = {"search": [], "chat": [], "stream": [], "emitted": [],
                           "artifacts": [], "cancel": False, "pdf_raises": None,
                           "streamed": []}

    async def fake_search(q: str) -> dict:
        box["search"].append(q)
        return {"ok": True, "skipped": False, "cached": False, "answer": "一句话答案" if q == "主问题" else "",
                "sources": [{"title": f"来源 {q}", "url": f"https://{'a' if q == '主问题' else 'b'}.dev",
                             "snippet": "摘要", "score": 0.9}],
                "documents": [{"url": "https://a.dev", "title": q, "content": "原文" * 300}],
                "error": "", "error_kind": "", "search_depth": "advanced"}

    class Service:
        async def chat(self, task: str, messages: list, schema=None, level="standard",
                       override=None, **kw: Any) -> dict:
            box["chat"].append(task)
            if task == "plan":
                return {"content": '{"subquestions": ["子问题一", "子问题二"]}'}
            if task == "reflect":
                return {"content": '{"section": "二、方法与论证链路", '
                                   '"weakness": "缺关键公式", "need_rewrite": true}'}
            return {"content": MERMAID}

    async def fake_stream(task: str, messages: list, level: str, override: Any,
                          tr: Any, **kw: Any) -> tuple[str, str, str, str]:
        box["stream"].append(task)
        box["streamed"].append((task, messages))
        if task == "reflect":
            return "前提 → $E = mc^2$ → 证据 [1]。", "", "fake", "ok"
        return REPORT, "", "fake-model", "ok"

    monkeypatch.setattr(rg.web_search, "search", fake_search)
    monkeypatch.setattr(rg.db, "get_prefs", lambda uid: {"allow_web": True})
    monkeypatch.setattr(rg.db, "get_file", lambda fid: None)
    monkeypatch.setattr(rg.db, "cancel_requested", lambda jid: box["cancel"])
    monkeypatch.setattr(rg.storage, "write_artifact",
                        lambda jid, name, data: box["artifacts"].append(name) or f"/f/{name}")
    monkeypatch.setattr(rg.storage, "human_size", lambda n: f"{n}B")
    monkeypatch.setattr(rg.storage, "reports_probe", lambda: "")

    def fake_write_report(jid: str, name: str, pdf: bytes) -> str:
        box["artifacts"].append(name)
        return f"/reports/{name}"

    monkeypatch.setattr(rg.storage, "write_report", fake_write_report)
    monkeypatch.setattr(pdf_report, "wait_for_memory",
                        lambda mb, wait_seconds=0: _empty_coro())
    monkeypatch.setattr(pdf_report, "pdf_lock", lambda: _NullLock())

    def generate_pdf(markdown: str, meta: dict, engine: str) -> tuple[bytes, str]:
        if box["pdf_raises"]:
            raise box["pdf_raises"]
        box.setdefault("meta", meta)
        return b"%PDF-1.4 fake", "matplotlib"

    monkeypatch.setattr(pdf_report, "generate_pdf", generate_pdf)
    box["service"] = Service()
    box["stream_fn"] = fake_stream
    return box


class _NullLock:
    async def __aenter__(self) -> None:
        return None

    async def __aexit__(self, *a: Any) -> None:
        return None


async def _empty_coro() -> str:
    return ""


def ctx_of(box: dict, mode: str = "deep", state: dict | None = None,
           style: str | None = None) -> rg.RunCtx:
    s = Settings()
    s.research_mode = mode
    if style:
        s.research_report_style = style
    return rg.RunCtx(jid="j-1", tr=_Tracker(), service=box["service"], settings=s, uid="u-1",
                     stream=box["stream_fn"], emit=lambda ev: box["emitted"].append(ev),
                     state=dict({"query": "主问题", "file_ids": ["f-1"]}, **(state or {})))


class _Tracker:
    def __init__(self) -> None:
        self.order: list[str] = []

    def start(self, sid: str, msg: str = "") -> None:
        self.order.append(sid)

    def finish(self, sid: str, msg: str = "") -> None:
        pass

    def skip(self, sid: str, msg: str = "") -> None:
        pass

    def fail(self, sid: str, msg: str = "") -> None:
        self.order.append(f"{sid}!")

    def close(self, terminal: bool = False) -> None:
        pass


# ---------------------------------------------------------------- 两条链路


async def test_deep_chain_produces_a_full_deliverable(env) -> None:
    st = await rg.run_research(ctx_of(env, "deep"))
    assert st["pdf_rel_path"] == "/reports/report.pdf"
    assert st["model"] == "fake-model"
    assert env["search"] == ["主问题", "子问题一", "子问题二"]
    assert [n for n in env["stream"]] == ["reason", "reflect"]
    assert st["subquestions"] == ["子问题一", "子问题二"]
    # a.dev（主问题）+ b.dev（子问题，两条重复只留一次）+ Tavily 直接回答占位
    assert [x["url"] for x in st["sources"]] == ["https://a.dev", "https://b.dev", ""]
    assert st["citations"]["ok"] is True
    assert st["evidence"][0]["id"] == "E1"
    assert "$E = mc^2$" in st["markdown"], "deep 档应当真的把弱节补写进去"


async def test_reviewer_skeleton_reaches_the_model(env) -> None:
    """默认档（reviewer）必须真的把三段审稿骨架发给模型——只改常量不改调用点是假升级。"""
    await rg.run_research(ctx_of(env, "deep", style="reviewer"))
    reason = [(t, m) for t, m in env["streamed"] if t == "reason"]
    assert reason, "reason 节点没被调用"
    system, user = reason[0][1][0]["content"], reason[0][1][1]["content"]
    assert "## 一、核心痛点与流派对立" in system and "## 二、方法论批判" in system
    assert "## 三、未来演进" in system and "## 一、文献核心结论" not in system
    assert "交叉对比" in system, "审稿人版要求拿检索来源与材料对撞"
    assert "联网检索结果" in user, "喂给模型的材料一个字都不能少"


async def test_classic_style_still_sends_the_pre_upgrade_skeleton(env) -> None:
    await rg.run_research(ctx_of(env, "fast", style="classic"))
    system = [m for t, m in env["streamed"] if t == "reason"][0][0]["content"]
    assert "## 四、局限与可拓展方向" in system and "核心痛点" not in system


async def test_fast_chain_is_the_pre_upgrade_five_nodes(env) -> None:
    st = await rg.run_research(ctx_of(env, "fast"))
    assert [n for n, _ in rg.NODES] == ["search", "retrieve", "reason", "diagram", "export"]
    assert st["pdf_rel_path"] == "/reports/report.pdf"
    assert "subquestions" not in st, "fast 档不该出现 deep 才写的字段"
    assert "reflect" not in st and "evidence" not in st
    assert "$E = mc^2$" not in st["markdown"], "fast 档必须一个字节都不多写"


async def test_fast_and_deep_agree_on_the_deliverable_shape(env) -> None:
    fast = await rg.run_research(ctx_of(env, "fast"))
    deep = await rg.run_research(ctx_of(env, "deep"))
    shared = {"query", "sources", "markdown", "mermaid", "pdf_rel_path", "model", "llm_status"}
    assert shared <= set(fast) and shared <= set(deep)
    fast_urls = {s["url"] for s in fast["sources"] if s["url"]}
    deep_urls = {s["url"] for s in deep["sources"] if s["url"]}
    assert fast_urls <= deep_urls, "deep 只会多取证，不该丢掉 fast 拿到的来源"


# ---------------------------------------------------------------- 降级路径


async def test_pdf_failure_still_delivers_markdown(env) -> None:
    env["pdf_raises"] = pdf_report.PdfError("缺字体")
    st = await rg.run_research(ctx_of(env, "fast"))
    assert st["pdf_rel_path"] == ""
    assert "缺字体" in st["pdf_error"]
    assert "report.md" in env["artifacts"], "导出失败也要留下能下载的正文"
    assert st["markdown"], "正文不能因为排版失败一起丢掉"


async def test_reason_failure_is_fatal(env, monkeypatch: pytest.MonkeyPatch) -> None:
    async def empty(task: str, messages: list, level: str, override: Any,
                    tr: Any, **kw: Any) -> tuple[str, str, str, str]:
        return "   ", "", "", "ok"

    ctx = ctx_of(env, "fast")
    ctx.stream = empty
    with pytest.raises(rg.FatalNodeError):
        await rg.run_research(ctx)


async def test_diagram_failure_does_not_kill_the_report(env,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:
    async def garbage(task: str, messages: list, schema=None, level="standard",
                      override=None, **kw: Any) -> dict:
        return {"content": "抱歉，我不会画流程图"}

    ctx = ctx_of(env, "fast")
    ctx.service = type("S", (), {"chat": garbage})()
    st = await rg.run_research(ctx)
    assert st["mermaid"] == ""
    assert "逻辑图未生成" in st["diagram_error"]
    assert st["pdf_rel_path"] == "/reports/report.pdf"


async def test_cancel_stops_before_the_next_node(env) -> None:
    ctx = ctx_of(env, "fast")
    env["cancel"] = True
    st = await rg.run_research(ctx)
    assert st.get("markdown", "") == ""
    assert env["search"] == [], "取消后一个外部调用都不该再发"


async def test_web_disabled_still_writes_a_report(env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(rg.db, "get_prefs", lambda uid: {"allow_web": False})
    st = await rg.run_research(ctx_of(env, "deep"))
    assert st["sources"] == []
    assert "研究偏好" in st["error"]
    assert st["pdf_rel_path"] == "/reports/report.pdf", "不让联网不等于不能出报告"
