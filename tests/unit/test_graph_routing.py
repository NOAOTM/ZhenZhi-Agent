"""图编排与提示词的兼容性测试（任务书 §1.2 / §3.1 / §3.10）。

重点不是「deep 能跑」，而是「fast 与升级前逐行为等价」：
五节点顺序、提示词拼装、来源清单格式，都拿升级前的代码原文当基线比。
"""
from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest

from app.agent import evidence, prompts
from app.agent import research_graph as rg


class FakeSettings:
    """只放图会用到的字段；缺一个就是测试该改，而不是让产品代码去 getattr 兜底。"""

    def __init__(self, mode: str = "fast", subquestions: int = 3, reflect: int = 1,
                 style: str = "classic") -> None:
        # 这批老用例是围绕四段文献总结骨架写的，所以显式钉 classic；
        # 生产默认已经是 reviewer（三段审稿人），由下面的用例专门覆盖。
        self.research_mode = mode
        self.research_report_style = style
        self.research_max_subquestions = subquestions
        self.research_reflect_rounds = reflect
        self.max_tokens_report = 1200
        self.max_tokens_summary = 1200
        self.llm_first_token_seconds = 60
        self.llm_load_allowance = 150
        self.llm_stall_seconds = 90
        self.min_free_mem_mb = 0
        self.pdf_engine = "matplotlib"

    def llm_first_budget(self) -> float:
        return float(self.llm_first_token_seconds + self.llm_load_allowance)

    def node_timeouts(self) -> dict[str, float]:
        return {"plan": 45.0, "search": 30.0, "retrieve": 45.0, "reason": 300.0,
                "reflect": 60.0, "diagram": 90.0, "export": 150.0}


class FakeTracker:
    def __init__(self) -> None:
        self.events: list[tuple[str, str, str]] = []
        self.emits: list[dict] = []      # ctx.emit 的落地处，测试靠它断言通知文案

    def start(self, sid: str, msg: str = "") -> None:
        self.events.append(("start", sid, msg))

    def finish(self, sid: str, msg: str = "") -> None:
        self.events.append(("finish", sid, msg))

    def skip(self, sid: str, msg: str = "") -> None:
        self.events.append(("skip", sid, msg))

    def fail(self, sid: str, msg: str = "") -> None:
        self.events.append(("fail", sid, msg))

    def close(self, terminal: bool = False) -> None:
        self.events.append(("close", "", ""))

    def names(self) -> list[str]:
        return [s for _, s, _ in self.events if s]


class FakeService:
    def __init__(self, replies: dict[str, str] | None = None) -> None:
        self.replies = replies or {}
        self.calls: list[tuple[str, list[dict]]] = []

    async def chat(self, task: str, messages: list[dict], schema: Any = None,
                   level: str = "standard", override: Any = None, **kw: Any) -> dict:
        self.calls.append((task, messages))
        return {"content": self.replies.get(task, ""), "model": "fake", "status": "ok"}


class FakeStream:
    """替掉 jobs._stream_llm：记录调用、按脚本返回正文。"""

    def __init__(self, content: str = "补写出来的段落 [1]。") -> None:
        self.content = content
        self.calls: list[tuple[str, list[dict]]] = []

    async def __call__(self, task: str, messages: list[dict], level: str, override: Any,
                       tr: Any, **kw: Any) -> tuple[str, str, str, str]:
        self.calls.append((task, messages))
        return self.content, "", "fake", "ok"


def make_ctx(state: dict | None = None, mode: str = "deep", service: Any = None,
             stream: Any = None, settings: FakeSettings | None = None,
             style: str = "classic") -> rg.RunCtx:
    tr = FakeTracker()
    return rg.RunCtx(jid="j-1", tr=tr, service=service or FakeService(),
                     settings=settings or FakeSettings(mode, style=style), uid="u-1", level="deep",
                     stream=stream or FakeStream(), emit=lambda ev: tr.emits.append(ev),
                     state=dict(state or {}))


# ---------------------------------------------------------------- 链路选择


def test_fast_plan_is_the_pre_upgrade_five_nodes() -> None:
    assert [n for n, _ in rg.nodes_for("fast")] == \
        ["search", "retrieve", "reason", "diagram", "export"]


def test_deep_plan_inserts_plan_and_reflect_only() -> None:
    assert [n for n, _ in rg.nodes_for("deep")] == \
        ["plan", "search", "retrieve", "reason", "reflect", "diagram", "export"]
    assert set(rg.FATAL_NODES) == {"reason"}, "只有 reason 失败才算任务失败"


def test_unknown_mode_falls_back_to_conservative_plan() -> None:
    assert rg.nodes_for("expert") == rg.nodes_for("fast")
    assert rg.nodes_for("") == rg.nodes_for("fast")


def test_jobs_step_plan_matches_graph_nodes() -> None:
    """jobs 的步骤表和图的节点表必须一致，否则前端进度条永远卡在最后一步。"""
    from app import jobs
    assert [s for s, _ in jobs.research_step_plan("fast")] == [n for n, _ in rg.NODES]
    assert [s for s, _ in jobs.research_step_plan("deep")] == [n for n, _ in rg.DEEP_NODES]


def test_every_node_has_a_budget() -> None:
    from app.config import Settings
    table = Settings().node_timeouts()
    for name, _fn in rg.DEEP_NODES:
        assert name in table, f"节点 {name} 没有超时预算，等于允许无限 await"


def test_deep_job_budget_covers_extra_searches() -> None:
    from app.config import Settings
    deep = Settings(research_mode="deep", research_max_subquestions=3)
    fast = Settings(research_mode="fast")
    assert deep.job_budget("research") > fast.job_budget("research")
    expect = fast.job_budget("research") + deep.node_timeouts()["search"] * 2 \
        + deep.node_timeouts()["plan"] + deep.node_timeouts()["reflect"]
    assert deep.job_budget("research") == min(900.0, expect)


# ---------------------------------------------------------------- 提示词兼容


def test_fast_messages_are_byte_identical_to_pre_upgrade() -> None:
    """把升级前 analyze_node 的拼装代码原样留在这里当基线，逐字比对。"""
    query = "扩散模型在蛋白质设计中的应用"
    sources = [{"title": "A", "url": "https://a.dev", "snippet": "摘要"}]
    lit = "摘录正文"

    # --- 升级前的实现（复制自 git 里的旧版本，不做任何美化）---
    parts = [f"联网检索结果（按相关性排序）：\n"
             + "\n".join(f"[{i}] {s.get('title', '')} | {s.get('url', '')}\n     {s.get('snippet', '')}"
                         for i, s in enumerate(sources, 1))]
    parts.append("用户上传文献的相关摘录（节选，非全文）：\n\n" + lit)
    parts.append("用户的分析请求：" + query)
    old = [{"role": "system", "content": rg.ANALYZE_SYSTEM},
           {"role": "user", "content": "\n\n".join(p for p in parts if p)[:9000]}]

    assert prompts.analyze_messages(query, evidence.sources_block(sources), lit) == old


def test_fast_messages_without_literature_match_old_wording() -> None:
    msgs = prompts.analyze_messages("q", "", "")
    assert "本次没有可用文献摘录" in msgs[1]["content"]
    assert msgs[1]["content"].endswith("用户的分析请求：q")


def test_analyze_system_still_lists_the_five_headings() -> None:
    for h in ["## 一、文献核心结论", "## 二、方法与论证链路", "## 三、与相关工作的关系",
              "## 四、局限与可拓展方向", "## 参考文献"]:
        assert h in rg.ANALYZE_SYSTEM
    assert rg.ANALYZE_SYSTEM is prompts.ANALYZE_SYSTEM


def test_diagram_system_unchanged() -> None:
    assert rg.DIAGRAM_SYSTEM.startswith("你是流程图生成器")
    assert "flowchart TD" in rg.DIAGRAM_SYSTEM


def test_plan_prompt_caps_subquestions() -> None:
    msgs = prompts.plan_messages("大模型在蛋白质设计中的作用", ["a.pdf"], 2)
    assert "最多 2 个" in msgs[0]["content"]
    assert "a.pdf" in msgs[1]["content"]
    assert json.dumps(msgs, ensure_ascii=False)


def test_parse_json_object_tolerates_fences_and_noise() -> None:
    assert prompts.parse_json_object('{"subquestions":["x"]}') == {"subquestions": ["x"]}
    assert prompts.parse_json_object('好的：\n```json\n{"a": 1}\n```') == {"a": 1}
    assert prompts.parse_json_object('前缀 {"a": 1} 后缀') == {"a": 1}
    assert prompts.parse_json_object("完全不是 JSON") is None
    assert prompts.parse_json_object("") is None


# ---------------------------------------------------------------- 子问题清洗


def test_clean_questions_dedupe_cap_and_length() -> None:
    raw = ["第一个问题", "第一个问题", "  第二个   问题  ", "短", "第四个问题", "第五个问题"]
    out = rg._clean_questions(raw, 3)
    assert out == ["第一个问题", "第二个 问题", "第四个问题"]


def test_clean_questions_survives_garbage() -> None:
    assert rg._clean_questions("不是列表", 3) == []
    assert rg._clean_questions([None, 1, {"a": 1}], 2) == []


def test_subquestion_block_maps_ids() -> None:
    block = prompts.subquestion_block({"问题一": [1, 3], "问题二": []})
    assert "[1]" in block and "[3]" in block
    assert "无命中" in block
    assert prompts.subquestion_block({}) == ""


# ---------------------------------------------------------------- 证据与引用


def test_audit_flags_out_of_range_and_uncited() -> None:
    sources = [{"url": f"https://e{i}.dev", "title": str(i)} for i in range(1, 4)]
    md = "结论见 [1] 与 [2]。\n\n## 参考文献\n- [1] https://e1.dev\n- [2] https://e2.dev\n"
    out = evidence.audit(md, sources)
    assert out["cited"] == [1, 2]
    assert out["uncited"] == [3]
    assert out["ok"] is True and out["fabricated_urls"] == []
    bad = evidence.audit("结论见 [7]。", sources)
    assert bad["unknown"] == [7] and bad["ok"] is False


def test_audit_detects_fabricated_url() -> None:
    sources = [{"url": "https://known.dev", "title": "已知"}]
    out = evidence.audit("参考 https://made-up.dev/paper 的结论 [1]。", sources)
    assert out["fabricated_urls"] == ["https://made-up.dev/paper"]
    assert "链接" in out["note"]


def test_normalize_references_appends_only_missing_rows() -> None:
    sources = [{"url": "https://a.dev", "title": "A"}, {"url": "https://b.dev", "title": "B"}]
    md = "正文 [1]。\n\n## 参考文献\n- A — https://a.dev\n"
    out = evidence.normalize_references(md, sources)
    assert out.startswith(md)                      # 已有行一个字都不动
    assert "https://b.dev" in out
    assert out.count("## 参考文献") == 1
    assert evidence.normalize_references("正文", []) == "正文"


def test_normalize_references_creates_the_heading_when_absent() -> None:
    out = evidence.normalize_references("只有正文", [{"url": "https://a.dev", "title": "A"}])
    assert "## 参考文献" in out and "https://a.dev" in out


def test_register_is_json_serializable_and_tags_owner() -> None:
    rows = evidence.register([{"url": "https://a.dev", "title": "A"},
                              {"url": "https://b.dev", "title": "B"}],
                             [{"url": "https://b.dev", "content": "原文"}],
                             {"子问题一": [2]})
    json.dumps(rows, ensure_ascii=False)
    assert rows[0]["id"] == "E1" and rows[1]["sub_question"] == "子问题一"
    assert rows[1]["has_raw"] is True and rows[0]["has_raw"] is False


def test_documents_block_is_bounded() -> None:
    docs = [{"url": f"https://x{i}.dev", "content": "字" * 900} for i in range(10)]
    block = evidence.documents_block(docs, per_doc=100, total=300)
    assert block.count("] 原文摘录") <= 3
    assert len(block) < 1000
    assert evidence.documents_block([]) == ""


# ---------------------------------------------------------------- 小节定位


MD = ("# 报告\n\n## 一、文献核心结论\n\n结论。\n\n"
      "## 二、方法与论证链路\n\n方法。\n\n## 参考文献\n\n- https://a.dev\n")


def test_section_span_and_replacement_touch_only_one_section() -> None:
    span = rg._section_span(MD, "二、方法与论证链路")
    assert span and MD[span[0]:span[1]].startswith("## 二")
    out = rg._replace_section(MD, "二、方法与论证链路", "新方法：X 模型 + $y=mx$。")
    assert "新方法" in out
    assert "结论。" in out and "## 参考文献" in out
    assert out.count("## 二、方法与论证链路") == 1
    assert rg._replace_section(MD, "不存在的章节", "x") == MD


# ---------------------------------------------------------------- 节点行为


async def test_plan_node_stores_cleaned_subquestions(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = FakeService({"plan": '```json\n{"subquestions": ["怎么评估蛋白质结构？", '
                               '"和 AlphaFold 差在哪？", "怎么评估蛋白质结构？"]}\n```'})
    ctx = make_ctx({"query": "扩散模型在蛋白质设计中的应用", "file_names": ["a.pdf"]},
                   service=svc)
    await rg.plan_node(ctx)
    assert ctx.state["subquestions"] == ["怎么评估蛋白质结构？", "和 AlphaFold 差在哪？"]
    assert svc.calls[0][0] == "plan"


async def test_plan_node_degrades_to_single_search(monkeypatch: pytest.MonkeyPatch) -> None:
    svc = FakeService({"plan": "抱歉，我无法输出 JSON"})
    ctx = make_ctx({"query": "一个已经很窄的问题"}, service=svc)
    await rg.plan_node(ctx)
    assert ctx.state["subquestions"] == []
    assert ("finish", "plan") in [(a, b) for a, b, _ in ctx.tr.events]


async def test_plan_node_drops_the_main_query_from_subquestions() -> None:
    q = "已经聚焦到不能再聚焦的问题"
    svc = FakeService({"plan": json.dumps({"subquestions": [q, "补充一问"]})})
    ctx = make_ctx({"query": q}, service=svc)
    await rg.plan_node(ctx)
    assert ctx.state["subquestions"] == ["补充一问"], "原问题已经搜过，重复搜是白烧额度"


async def test_search_node_merges_and_dedupes_subquestion_hits(
        monkeypatch: pytest.MonkeyPatch) -> None:
    hits = {
        "主问题": ["u1"],
        "子一": ["u2", "u1"],          # u1 与主问题重复，必须只占一个编号
        "子二": ["u3"],
    }
    calls: list[str] = []

    async def fake_search(q: str) -> dict:
        calls.append(q)
        return {"ok": True, "cached": False, "answer": "",
                "sources": [{"title": f"{q}/{u}", "url": f"https://site/{u}",
                             "snippet": "s", "score": 0.9} for u in hits[q]],
                "documents": [{"url": f"https://site/{u}", "title": q,
                               "content": "原文" * 50} for u in hits[q]]}

    monkeypatch.setattr(rg.web_search, "search", fake_search)
    monkeypatch.setattr(rg.db, "get_prefs", lambda uid: {"allow_web": True})
    ctx = make_ctx({"query": "主问题", "subquestions": ["子一", "子二"]})
    await rg.search_node(ctx)
    assert calls == ["主问题", "子一", "子二"]
    assert [s["url"] for s in ctx.state["sources"]] == ["https://site/u1", "https://site/u2",
                                                        "https://site/u3"]
    assert ctx.state["subquestion_map"] == {"子一": [2], "子二": [3]}
    assert len(ctx.state["documents"]) == 3


async def test_search_node_survives_a_subquestion_timeout(
        monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_search(q: str) -> dict:
        if q == "慢子问题":
            await asyncio.sleep(5)
        return {"ok": True, "cached": False, "answer": "",
                "sources": [{"title": q, "url": f"https://s/{q}", "snippet": ""}],
                "documents": []}

    monkeypatch.setattr(rg.web_search, "search", fake_search)
    monkeypatch.setattr(rg.db, "get_prefs", lambda uid: {"allow_web": True})
    ctx = make_ctx({"query": "主问题", "subquestions": ["慢子问题"]})
    ctx.settings.node_timeouts = lambda: {"search": 0.05}      # 人为把预算压到 50ms
    await rg.search_node(ctx)
    assert [s["url"] for s in ctx.state["sources"]] == ["https://s/主问题"], "主问题结果不能丢"
    assert any("超时" in str(ev.get("message", "")) for ev in ctx.tr.emits)


async def test_search_node_respects_web_preference(
        monkeypatch: pytest.MonkeyPatch) -> None:
    async def never(q: str) -> dict:                                    # pragma: no cover
        raise AssertionError("关掉联网后不该再发检索")

    monkeypatch.setattr(rg.web_search, "search", never)
    monkeypatch.setattr(rg.db, "get_prefs", lambda uid: {"allow_web": False})
    ctx = make_ctx({"query": "主问题", "subquestions": ["子一"]})
    await rg.search_node(ctx)
    assert ctx.state["sources"] == []
    assert "研究偏好" in ctx.state["error"]


REVIEW_MD = "\n\n".join([
    "# 审稿意见",
    "## 一、核心痛点与流派对立",
    "站在扩散派一边 [1]。",
    "## 二、方法论批判",
    "只有结论没有对照。",
    "## 参考文献",
    "- https://a.dev",
])


def test_reviewer_is_the_default_skeleton_and_classic_stays_untouched() -> None:
    """默认档换骨架，但 classic 的对象与文字必须一个字节都没动——那是逐字回滚的依据。"""
    classic = prompts.analyze_messages("q", "SOURCES", "LIT")
    reviewer = prompts.analyze_messages("q", "SOURCES", "LIT", "reviewer")
    assert reviewer[0]["content"] is prompts.REVIEW_SYSTEM
    assert classic[0]["content"] is prompts.ANALYZE_SYSTEM
    assert reviewer[1]["content"] == classic[1]["content"], "只该换骨架，不该动喂给模型的材料"
    for h in ["## 一、核心痛点与流派对立", "## 二、方法论批判", "## 三、未来演进", "## 参考文献"]:
        assert h in prompts.REVIEW_SYSTEM
    assert "交叉对比" in prompts.REVIEW_SYSTEM, "审稿人版必须逼它拿检索来源对撞材料"
    assert prompts.section_titles("reviewer") == prompts.REVIEW_TITLES
    assert prompts.section_titles("classic") == prompts.SECTION_TITLES
    assert prompts.section_titles("随便写的") == prompts.REVIEW_TITLES, "未知值回落默认档而不是没标题"
    assert "不是文献综述" in prompts.REVIEW_SYSTEM, "口径是审稿意见，不是内容摘要"


async def test_reflect_node_matches_reviewer_headings() -> None:
    """骨架换成三段后，reflect 必须拿三段的标题去找弱节；沿用老列表会永远定位不到。"""
    svc = FakeService({"reflect": json.dumps({"section": "二、方法论批判",
                                              "weakness": "缺公平对照",
                                              "need_rewrite": True})})
    stream = FakeStream("补写：对照组用了弱基线，结论会被推翻。")
    ctx = make_ctx({"query": "q", "markdown": REVIEW_MD, "sources": [{"url": "https://a.dev"}]},
                   service=svc, stream=stream, style="reviewer")
    await rg.reflect_node(ctx)
    assert ctx.state["reflect"]["action"] == "rewrote"
    assert "对照组用了弱基线" in ctx.state["markdown"]
    assert "站在扩散派一边" in ctx.state["markdown"], "其它章节必须原样保留"
    system = stream.calls[0][1][0]["content"]
    assert "337 字" in system, "三段骨架下每段的字数预算要跟着段数走"


async def test_reflect_node_rewrites_only_the_weak_section() -> None:
    svc = FakeService({"reflect": json.dumps({"section": "二、方法与论证链路",
                                              "weakness": "缺论证链路",
                                              "need_rewrite": True})})
    stream = FakeStream("新方法链路：前提 → $y=mx$ → 证据 [1]。")
    ctx = make_ctx({"query": "q", "markdown": MD, "sources": [{"url": "https://a.dev"}]},
                   service=svc, stream=stream)
    await rg.reflect_node(ctx)
    assert ctx.state["reflect"]["action"] == "rewrote"
    assert "新方法链路" in ctx.state["markdown"]
    assert "结论。" in ctx.state["markdown"], "其它章节必须原样保留"
    assert stream.calls[0][0] == "reflect"


async def test_reflect_node_does_not_rewrite_when_not_needed() -> None:
    svc = FakeService({"reflect": json.dumps({"section": "四、局限与可拓展方向",
                                              "need_rewrite": False})})
    stream = FakeStream("绝不该出现的一段")
    ctx = make_ctx({"query": "q", "markdown": MD}, service=svc, stream=stream)
    await rg.reflect_node(ctx)
    assert ctx.state["markdown"] == MD
    assert ctx.state["reflect"]["action"] == "none"
    assert stream.calls == [], "模型说不值得补写，就一次调用都别发"


async def test_reflect_node_skips_when_rounds_is_zero() -> None:
    svc = FakeService({"reflect": json.dumps({"need_rewrite": True})})
    ctx = make_ctx({"query": "q", "markdown": MD}, service=svc,
                   settings=FakeSettings("deep", reflect=0))
    await rg.reflect_node(ctx)
    assert ctx.state["reflect"] == {"rounds": 0, "action": "disabled"}
    assert svc.calls == []


async def test_reflect_node_reports_garbage_without_breaking_the_report() -> None:
    ctx = make_ctx({"query": "q", "markdown": MD},
                   service=FakeService({"reflect": "这一版写得很好，无需修改。"}))
    await rg.reflect_node(ctx)
    assert ctx.state["markdown"] == MD
    assert ctx.state["reflect"]["action"] == "none"


def test_state_is_json_serializable_after_deep_reason(monkeypatch: pytest.MonkeyPatch) -> None:
    """§3.5：图状态里不许出现 DataFrame / 连接对象——这条对整个链路都成立才算过。"""
    st: rg.ResearchState = {"query": "q", "sources": [{"url": "https://a.dev", "title": "A"}],
                            "documents": [{"url": "https://a.dev", "content": "原文"}],
                            "subquestion_map": {"子一": [1]}, "markdown": "正文 [1]"}
    st["evidence"] = evidence.register(st["sources"], st["documents"], st["subquestion_map"])
    st["citations"] = evidence.audit(st["markdown"], st["sources"])
    json.dumps(st, ensure_ascii=False)

