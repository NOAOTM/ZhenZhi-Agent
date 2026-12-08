"""深度联网文献分析工作流：拆题 → 检索 → 文献要点 → 深度分析 → 自查 → 逻辑图 → 导出 PDF。

编排方式：按全局约束第 3 条，不引入 LangGraph（4 核 8G 上它的传递依赖容易和现有
pydantic/fastapi 打架），改用 async 节点顺序 await；节点之间只通过 ResearchState
传递数据，将来要换成 StateGraph 只需重接边，不改节点内部。

两条链路（`RESEARCH_MODE`）：
- `fast`  = search → retrieve → reason → diagram → export，与升级前**逐行为等价**；
- `deep`  = plan → search → retrieve → reason → reflect → diagram → export，
            多一次小模型拆题、按子问题分别检索、一轮有界自查与定向补写。

红线：
- 大模型调用一律走注入进来的现有 LLMService（ctx.stream / ctx.service.chat），不新建客户端；
- 文献只喂分块检索到的要点片段，联网原文只喂 `evidence.documents_block` 摘出的节选；
- **每个节点都有硬超时**：任何一步都不允许无限 await（详见 with_timeout）；
- 超时/异常的处理分级：分析节点（reason）失败 = 整个任务失败（没有正文就没意义），
  拆题/检索/文献/自查/逻辑图/PDF 失败 = 记 error + 红色日志 + 如实降级，不拖垮已产出的报告。
"""
import asyncio
import logging
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, TypedDict

from .. import db, pdf_report, storage, web_search
from ..config import Settings
from ..diagrams import clean_mermaid
from . import evidence, prompts

logger = logging.getLogger("keyan.agent.research")

DEFAULT_TITLE = "深度文献分析报告"
# 提示词里的字数上限，与 MAX_TOKENS_* 保持一致：改一处必须同步改另一处，
# 否则模型写到一半被 num_predict 截断，PDF 就会拿到半句话。
REPORT_WORDS = prompts.REPORT_WORDS
SECTION_HINT = prompts.SECTION_HINT
# 兼容别名：升级前这两个常量定义在本文件里，外部脚本可能直接 import。
ANALYZE_SYSTEM = prompts.ANALYZE_SYSTEM
DIAGRAM_SYSTEM = prompts.DIAGRAM_SYSTEM

# 节点级硬超时（秒）。真实取值以 .env / Settings 为准，这里只是兜底默认，
# 保留常量是为了让「有哪些节点、各节点预算多少」在一处可读。
NODE_TIMEOUT = {
    "plan": 45.0,        # 拆题（小模型一次结构化输出）
    "search": 30.0,      # Tavily 联网搜索（单次 20s，含一次重试）
    "retrieve": 45.0,    # 附件分块检索（线程池）
    "reason": 300.0,     # 大模型长文分析（CPU 上的 7B，千字报告实测 2~4 分钟）
    "reflect": 60.0,     # 一轮自查 + 最多一次定向补写
    "diagram": 90.0,     # 生成 Mermaid（轻量模型，含 1 次重采样）
    "export": 150.0,     # 内存排队 + PDF 渲染
}


# 喂给模型的文献摘录总字数上限：单次请求绝不塞全文（也避免 num_ctx 被输入吃光）
INPUT_CHAR_CAP = 6000


class NodeTimeout(asyncio.TimeoutError):
    """节点超时。继承 TimeoutError，jobs.py 的 except asyncio.TimeoutError 能直接接住。"""


class FatalNodeError(RuntimeError):
    """不可恢复的节点失败（目前只有 reason 空响应）。"""


def _budget(ctx: "RunCtx", node: str) -> float:
    table = ctx.settings.node_timeouts() if ctx and ctx.settings else {}
    return float(table.get(node) or NODE_TIMEOUT.get(node, 90.0))


def with_timeout(coro, node: str, seconds: float):
    """对任意协程施加节点级超时；超时抛 NodeTimeout，绝不无限 await。"""
    return asyncio.wait_for(_tagged(coro, node), timeout=seconds)


async def _tagged(coro, node: str):
    """把内层 CancelledError/TimeoutError 统一成 NodeTimeout，带上节点名便于日志定位。"""
    try:
        return await coro
    except asyncio.TimeoutError as exc:
        raise NodeTimeout(f"{node} 节点超时") from exc



class ResearchState(TypedDict, total=False):
    """节点间的数据契约（串行版与 LangGraph 版共用同一套字段）。"""

    query: str                 # 用户输入
    file_ids: list[str]        # 关联的已上传文献 id（可选）
    sources: list[dict]        # [{title,url,snippet,score}] 检索结果
    literature_text: str       # 分块提取后的文献要点（非全文）
    markdown: str              # 深度分析 Markdown 报告
    mermaid: str               # 逻辑图 Mermaid 代码（不含围栏）
    pdf_rel_path: str          # 报告 PDF 的相对访问路径
    error: str                 # 任一节点失败的中文提示
    pdf_error: str             # PDF 导出失败的中文原因（正文与逻辑图照常返回）
    diagram_error: str         # 逻辑图生成失败/未通过自检的原因
    # 以下为编排过程附带信息（导出与前端展示用）
    model: str                 # 实际使用的模型名
    llm_status: str            # ok / degraded / mock
    file_names: list[str]      # 参与分析的文献名
    # ===== deep 模式新增（只增字段，不改上面任何字段的语义）=====
    subquestions: list[str]    # plan 拆出的子问题（fast 档恒为空）
    subquestion_map: dict      # {子问题: [来源编号]}，正文与证据的对应关系
    documents: list[dict]      # [{url,title,content}] 联网原文节选，只在内存里活着
    evidence: list[dict]       # 证据台账 [{id,url,title,sub_question,has_raw}]
    citations: dict            # 引用自检结果，见 evidence.audit
    reflect: dict              # 自查结论与是否真的补写过


@dataclass
class RunCtx:
    """由 jobs 注入的执行上下文：任务号、步骤跟踪器、模型服务与流式回调。"""

    jid: str
    tr: Any
    service: Any
    settings: Settings
    uid: str
    level: str = "deep"
    override: str | None = None
    stream: Callable[..., Awaitable[tuple[str, str, str, str]]] = None  # type: ignore[assignment]
    emit: Callable[[dict], None] = field(default=lambda ev: None)
    state: ResearchState = field(default_factory=dict)  # type: ignore[assignment]


# ------------------------------------------------------------------ 节点 0：拆题（deep）

def _deep(ctx: RunCtx) -> bool:
    """当前这次运行走不走深度链路。fast 档必须与升级前逐行为等价，所以处处以它为准。"""
    return bool(ctx.settings) and getattr(ctx.settings, "research_mode", "fast") == "deep"


def _clean_questions(raw: Any, limit: int) -> list[str]:
    """模型给的子问题清单：去空、去重、截断、夹数量——多一条就是多一次检索与扣费。

    只收字符串项：小模型高兴起来会吐 `[{"q": "..."}]`，那种东西 `str()` 之后
    会变成一条「{'q': '...'}」的检索词，白白烧一次 Tavily 额度。
    """
    out: list[str] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, str):
            continue
        q = " ".join(item.split())[:80]
        if len(q) >= 4 and q not in out:
            out.append(q)
        if len(out) >= max(1, min(5, limit)):
            break
    return out


async def plan_node(ctx: RunCtx) -> None:
    """把研究问题拆成可分别检索的子问题（小模型，非致命）。

    拆不出来不算失败：降级成「只按原问题搜一次」，与 fast 档同形。
    """
    st = ctx.state
    limit = max(1, min(5, int(getattr(ctx.settings, "research_max_subquestions", 3) or 3)))
    ctx.tr.start("plan", "拆解研究问题…")
    budget = _budget(ctx, "plan")
    try:
        res = await with_timeout(
            ctx.service.chat("plan", prompts.plan_messages(st.get("query", ""),
                                                           st.get("file_names") or [], limit),
                             level="instant", override="fast", num_predict=320),
            "plan", budget)
    except asyncio.TimeoutError:
        msg = f"拆题超过 {budget:g} 秒未返回，按原问题单次检索"
        logger.error("[NODE plan] TIMEOUT jid=%s >%.0fs", ctx.jid, budget)
        ctx.tr.skip("plan", msg)
        return
    except Exception as exc:
        logger.exception("[NODE plan] 拆题调用异常 jid=%s", ctx.jid)
        ctx.tr.skip("plan", f"拆题失败（{type(exc).__name__}），按原问题单次检索")
        return
    data = prompts.parse_json_object(str((res or {}).get("content") or ""))
    subs = _clean_questions((data or {}).get("subquestions"), limit)
    main = " ".join((st.get("query") or "").split())
    subs = [s for s in subs if s != main]
    st["subquestions"] = subs
    if not subs:
        ctx.tr.finish("plan", "问题已足够聚焦，按原问题单次检索")
        return
    ctx.tr.finish("plan", f"拆出 {len(subs)} 个子问题：" + " / ".join(s[:16] for s in subs))


# ------------------------------------------------------------------ 节点 1：联网检索

async def _search_bounded(ctx: RunCtx, query: str, budget: float) -> dict:
    """一次联网检索，带节点级超时；超时抛 NodeTimeout 由调用方分级处理。"""
    return await with_timeout(web_search.search(query), "search", budget)


async def search_node(ctx: RunCtx) -> None:
    st = ctx.state
    ctx.tr.start("search", "正在联网检索相关工作…")
    if not db.get_prefs(ctx.uid).get("allow_web", True):
        # 尊重研究偏好：关掉联网后只做文献分析，不静默调用第三方检索接口
        st["sources"] = []
        msg = "研究偏好已关闭「允许联网检索」，本次仅基于已上传文献分析"
        _note_error(st, msg)
        ctx.tr.skip("search", msg)
        ctx.emit({"type": "notice", "message": msg})
        return
    budget = _budget(ctx, "search")
    subs = [q for q in (st.get("subquestions") or []) if q] if _deep(ctx) else []
    try:
        res = await _search_bounded(ctx, st.get("query", ""), budget)
    except asyncio.TimeoutError:
        # 非致命：检索拿不到就只用文献原文，但必须留痕，不能装作检索过
        msg = f"联网检索超过 {budget:g} 秒未返回，已跳过（仅基于文献原文分析）"
        logger.error("[NODE search] TIMEOUT jid=%s >%.0fs", ctx.jid, budget)
        _note_error(st, msg)
        st["sources"] = []
        ctx.tr.fail("search", msg)
        ctx.emit({"type": "notice", "message": msg})
        return
    # (归属子问题, 来源) 有序表：主问题的结果排前面，子问题的新来源按发现顺序追加，
    # 编号 [n] 就是这个列表的下标 +1，evidence.register 与正文引用共用它，不做二次映射。
    ordered: list[tuple[str, dict]] = [("", s) for s in (res.get("sources") or [])]
    documents: dict[str, dict] = {str(d.get("url") or ""): d
                                  for d in (res.get("documents") or [])}
    for q in subs:
        try:
            extra = await _search_bounded(ctx, q, budget)
        except asyncio.TimeoutError:
            logger.error("[NODE search] 子问题超时 jid=%s q=%.40s >%.0fs", ctx.jid, q, budget)
            ctx.emit({"type": "notice", "message": f"子问题「{q[:24]}」检索超时，已跳过"})
            continue
        if not extra.get("ok"):
            ctx.emit({"type": "notice",
                      "message": f"子问题「{q[:24]}」检索未成功：{extra.get('error') or '未知原因'}"})
            continue
        ordered += [(q, s) for s in (extra.get("sources") or [])]
        for d in extra.get("documents") or []:
            documents.setdefault(str(d.get("url") or ""), d)
    seen: set[str] = set()
    merged: list[tuple[str, dict]] = []
    for owner, s in ordered:
        url = str(s.get("url") or "")
        if url and url in seen:
            continue            # 同一篇文献被两个子问题各命中一次，只留先出现的那条
        if url:
            seen.add(url)
        merged.append((owner, s))
    st["sources"] = [s for _, s in merged]
    st["documents"] = [d for u, d in documents.items() if u]
    subq_map: dict[str, list[int]] = {q: [] for q in subs}
    for i, (owner, _s) in enumerate(merged, 1):
        if owner in subq_map:
            subq_map[owner].append(i)
    st["subquestion_map"] = subq_map
    if res.get("cached") and not subs:
        ctx.tr.finish("search", f"命中检索缓存，{len(st['sources'])} 条来源")
    elif res.get("ok"):
        tail = f"（含 {len(subs)} 个子问题补检）" if subs else ""
        ctx.tr.finish("search", f"检索到 {len(st['sources'])} 条来源{tail}")
    else:
        err = res.get("error") or "联网检索暂不可用，已基于原文分析"
        _note_error(st, err)
        ctx.tr.skip("search", err)
        ctx.emit({"type": "notice", "message": err})
        return
    answer = (res.get("answer") or "").strip()
    if answer:
        st["sources"] = st["sources"] + [{"title": "Tavily 直接回答", "url": "",
                                          "snippet": answer[:600], "score": 1.0}]


def _note_error(st: ResearchState, msg: str) -> None:
    """把降级原因累积进 state.error，最终随 /result 与报告一起给前端。"""
    st["error"] = (f"{st['error']}；{msg}") if st.get("error") else msg



# ------------------------------------------------------------------ 节点 2：文献要点

async def literature_node(ctx: RunCtx) -> None:
    """复用模块五的分块索引，只取与 query 相关的片段，禁止塞全文。"""
    st = ctx.state
    file_ids = [x for x in (st.get("file_ids") or []) if isinstance(x, str)][:5]
    if not file_ids:
        st["literature_text"] = ""
        ctx.tr.skip("retrieve", "未附文献，仅基于联网检索")
        return
    ctx.tr.start("retrieve", f"从 {len(file_ids)} 份文献中检索要点…")
    blocks: list[str] = []
    names: list[str] = []
    notes: list[str] = []
    budget = _budget(ctx, "retrieve")
    per_file = max(1200, INPUT_CHAR_CAP // max(1, len(file_ids)))
    for fid in file_ids:
        f = db.get_file(fid)
        if not f or f["user_id"] != ctx.uid:
            notes.append("有附件已被删除，已跳过")
            continue
        try:
            text = await with_timeout(
                asyncio.to_thread(storage.excerpts, f, st.get("query", ""), 2400),
                "retrieve", budget)
        except asyncio.TimeoutError:
            notes.append(f"「{f['name']}」检索超过 {budget:g} 秒，已跳过该附件")
            logger.error("[NODE retrieve] TIMEOUT jid=%s file=%s >%.0fs",
                         ctx.jid, f["id"], budget)
            continue
        except Exception as exc:
            notes.append(f"「{f['name']}」未能检索：{exc}")
            logger.exception("[NODE retrieve] 附件解析异常 jid=%s", ctx.jid)
            continue
        blocks.append(text[:per_file])
        names.append(f["name"])
    st["literature_text"] = ("\n\n".join(blocks))[:INPUT_CHAR_CAP]
    st["file_names"] = names
    for n in notes:
        ctx.emit({"type": "notice", "message": n})
    if not blocks:
        if notes:
            _note_error(st, "文献片段全部不可用（超时或解析失败）")
        ctx.tr.skip("retrieve", "没有可用的文献片段")
        return
    ctx.tr.finish("retrieve",
                  f"取用 {len(blocks)} 份文献的相关片段（共 {len(st['literature_text'])} 字，非全文）")



# ------------------------------------------------------------------ 节点 3：深度分析

def _sources_block(sources: list[dict]) -> str:
    """兼容别名：升级前它是本文件的私有函数，外部脚本可能已经在用。"""
    return evidence.sources_block(sources)


def _report_style(ctx: RunCtx) -> str:
    """报告骨架：默认审稿人三段式，classic 用于逐字回滚。ctx.settings 可能为 None（离线复现）。"""
    return getattr(ctx.settings, "research_report_style", "reviewer") or "reviewer"


def _reason_messages(ctx: RunCtx) -> list[dict]:
    """拼装主调用的消息。fast 档与升级前逐字一致，deep 档才追加原文与子问题映射。"""
    st = ctx.state
    block = evidence.sources_block(st.get("sources") or [])
    style = _report_style(ctx)
    if not _deep(ctx):
        return prompts.analyze_messages(st.get("query", ""), block,
                                        st.get("literature_text", ""), style)
    return prompts.deep_analyze_messages(
        st.get("query", ""), block, st.get("literature_text", ""),
        prompts.subquestion_block(st.get("subquestion_map") or {})
        + ("\n\n" + evidence.documents_block(st.get("documents") or [])
           if st.get("documents") else ""),
        style)


async def analyze_node(ctx: RunCtx) -> None:
    """唯一的致命节点：拿不到正文就没有可交付的报告，超时/空响应都必须落终态。"""
    st = ctx.state
    messages = _reason_messages(ctx)
    ctx.tr.start("reason", "撰写结构化分析报告…")
    budget = _budget(ctx, "reason")
    s = ctx.settings
    t0 = time.monotonic()
    try:
        # 内部红线比节点天花板早 8 秒：让"保留部分正文"的分支有机会先跑，而不是被 wait_for 抢先掐死
        content, _reasoning, model, status = await with_timeout(
            ctx.stream("reason", messages, ctx.level, ctx.override, ctx.tr,
                       num_predict=s.max_tokens_report,
                       first_idle=s.llm_first_budget(),
                       idle=s.llm_stall_seconds,
                       deadline=max(30.0, budget - 8.0),
                       partial_ok=True),
            "reason", budget)
    except asyncio.TimeoutError as exc:
        spent = time.monotonic() - t0
        logger.error("[NODE reason] TIMEOUT jid=%s 已等待 %.1fs（预算 %.0fs，首字上限 %ds，"
                     "停顿上限 %ds）：%s", ctx.jid, spent, budget, s.llm_first_token_seconds,
                     s.llm_stall_seconds, exc)
        ctx.tr.fail("reason", f"模型超过 {budget:g} 秒仍未完成分析，已中止")
        raise NodeTimeout(
            f"深度分析超时（已等待 {int(spent)} 秒，上限 {budget:g} 秒）："
            "多为文献过长或模型仍在排队/无响应。请缩短文献篇幅、把推理档位降为「轻量/标准」，"
            "或在「更多技能 → 研究偏好」里关闭联网后重试") from exc
    cost = time.monotonic() - t0
    if not content.strip():
        ctx.tr.fail("reason", "模型未返回分析内容")
        logger.error("[NODE reason] 空响应 jid=%s 用时 %.1fs status=%s", ctx.jid, cost, status)
        raise FatalNodeError("深度分析失败：模型未返回任何内容，请重试或换用轻量模型")
    st["markdown"] = content.strip()
    st["model"] = model
    st["llm_status"] = status
    if _deep(ctx):
        # §3.10：结论必须落在证据上。补全参考文献 + 机器核对编号，
        # 有问题只如实记进 state 并提示，绝不悄悄改写正文的句子。
        st["markdown"] = evidence.normalize_references(
            st["markdown"], [s for s in (st.get("sources") or []) if s.get("url")])
        st["citations"] = evidence.audit(st["markdown"], st.get("sources") or [])
        st["evidence"] = evidence.register(st.get("sources") or [],
                                           st.get("documents") or [],
                                           st.get("subquestion_map") or {})
        if not st["citations"]["ok"] or st["citations"]["uncited"]:
            note = st["citations"]["note"] or "部分检索来源未在正文中被引用"
            ctx.emit({"type": "notice", "message": "引用自检：" + note})
    ctx.tr.finish("reason", f"{len(content)} 字 · {cost:.1f}s · {model or '模型'}")


# ------------------------------------------------------------------ 节点 3.5：自查与定向补写

_HEAD_RE = re.compile(r"(?m)^##[^\n]*$")


def _section_span(markdown: str, title: str) -> tuple[int, int] | None:
    """定位某个二级小节在全文里的区间（含标题行）。匹配不到返回 None。"""
    heads = [(m.start(), m.group(0).lstrip("#").strip()) for m in _HEAD_RE.finditer(markdown)]
    for i, (pos, name) in enumerate(heads):
        if name == title or name.endswith(title) or title.endswith(name):
            end = heads[i + 1][0] if i + 1 < len(heads) else len(markdown)
            return pos, end
    return None


def _replace_section(markdown: str, title: str, body: str) -> str:
    """只替换指定小节的正文，标题行与其余章节一字不动。

    定位失败就原样返回并留下日志：补写是「锦上添花」，
    拼错了宁可什么都不改，也不能把整份报告覆盖成半句话。
    """
    span = _section_span(markdown, title)
    if not span:
        logger.warning("补写未落位：报告里找不到小节「%s」", title)
        return markdown
    head = _HEAD_RE.match(markdown[span[0]:])
    header = head.group(0) + "\n" if head else markdown[span[0]:span[1]]
    return markdown[:span[0]] + header + "\n" + body.strip() + "\n\n" + markdown[span[1]:].lstrip("\n")


async def reflect_node(ctx: RunCtx) -> None:
    """一轮有界自查：先看机器检查够不够，再决定是否值得花一次小模型补写。

    刻意不做「每个子问题各写一节」的 N 次串行长调用：4 核 CPU 上
    `OLLAMA_NUM_PARALLEL=1`，三次千字生成就足以把任务顶穿 JOB_TIMEOUT_SECONDS。
    """
    st = ctx.state
    if not st.get("markdown"):
        ctx.tr.skip("reflect", "没有正文可自查")
        return
    rounds = int(getattr(ctx.settings, "research_reflect_rounds", 1) or 0)
    budget = _budget(ctx, "reflect")
    ctx.tr.start("reflect", "自查报告完整性…")
    if rounds <= 0:
        st["reflect"] = {"rounds": 0, "action": "disabled"}
        ctx.tr.finish("reflect", "已关闭反思（RESEARCH_REFLECT_ROUNDS=0）")
        return
    t0 = time.monotonic()
    cited = st.get("citations") or {}
    if cited.get("unknown"):
        # 编号越界是纯机械问题，不该花一次模型调用去修
        st["reflect"] = {"rounds": 1, "action": "citation_only", "unknown": cited["unknown"]}
        ctx.tr.finish("reflect", f"引用编号越界 {cited['unknown']}，已在参考文献里如实标注")
        return
    try:
        res = await with_timeout(
            ctx.service.chat("reflect",
                             prompts.reflect_messages(st.get("query", ""), st["markdown"],
                                                      len(st.get("sources") or []),
                                                      _report_style(ctx)),
                             level="instant", override="fast", num_predict=240),
            "reflect", budget)
    except asyncio.TimeoutError:
        st["reflect"] = {"rounds": 1, "action": "timeout"}
        ctx.tr.skip("reflect", f"自查超过 {budget:g} 秒，保留原报告")
        return
    except Exception as exc:
        logger.exception("[NODE reflect] 自查调用异常 jid=%s", ctx.jid)
        st["reflect"] = {"rounds": 1, "action": "error"}
        ctx.tr.skip("reflect", f"自查失败（{type(exc).__name__}），保留原报告")
        return
    data = prompts.parse_json_object(str((res or {}).get("content") or "")) or {}
    section = str(data.get("section") or "").strip()
    matched = next((t for t in prompts.section_titles(_report_style(ctx))
                    if t and (t in section or section in t)), "")
    if not data.get("need_rewrite") or not matched or not _section_span(st["markdown"], matched):
        st["reflect"] = {"rounds": 1, "action": "none", "section": matched,
                         "weakness": str(data.get("weakness") or "")[:200]}
        ctx.tr.finish("reflect", "自查通过，无需补写")
        return
    left = budget - (time.monotonic() - t0)
    if left < 20.0:
        # 补写一次也要几十秒，预算不够就如实说「没补」，而不是留下半截句子
        st["reflect"] = {"rounds": 1, "action": "skipped", "section": matched,
                         "reason": f"自查后剩余预算仅 {left:.0f}s，不足以完成补写"}
        ctx.tr.skip("reflect", f"「{matched}」仍偏弱，但剩余预算不足，未补写")
        return
    messages = prompts.section_messages(
        st.get("query", ""), matched,
        evidence.sources_block(st.get("sources") or []),
        evidence.documents_block(st.get("documents") or []),
        str(data.get("weakness") or ""), _report_style(ctx))
    s = ctx.settings
    try:
        content, _r, _m, _st = await with_timeout(
            ctx.stream("reflect", messages, "light", ctx.override, ctx.tr,
                       num_predict=max(200, int(s.max_tokens_summary / 3)),
                       first_idle=s.llm_first_budget(), idle=s.llm_stall_seconds,
                       deadline=max(15.0, left - 5.0), partial_ok=True),
            "reflect", left)
    except asyncio.TimeoutError:
        content = ""
    if not content.strip():
        st["reflect"] = {"rounds": 1, "action": "failed", "section": matched}
        ctx.tr.skip("reflect", f"「{matched}」补写未拿到内容，保留原报告")
        return
    before = st["markdown"]
    st["markdown"] = _replace_section(before, matched, content.strip())
    st["reflect"] = {"rounds": 1, "action": "rewrote", "section": matched,
                     "weakness": str(data.get("weakness") or "")[:200],
                     "chars": len(st["markdown"]) - len(before)}
    st["citations"] = evidence.audit(st["markdown"], st.get("sources") or [])
    ctx.tr.finish("reflect", f"重写「{matched}」+{st['reflect']['chars']} 字 · "
                             f"{time.monotonic() - t0:.1f}s")



# ------------------------------------------------------------------ 节点 4：逻辑图

_UNSAFE = re.compile(r"[(){}\[\]<>\"'|]")


def _mermaid_ok(code: str) -> bool:
    """粗校验：括号配平、无非法字符、图头合法。真正的渲染在前端做。"""
    if not (20 <= len(code) <= 2500):
        return False
    if not re.match(r"^\s*(flowchart\s+(TD|TB|LR|RL|BT)|graph\s+(TD|TB|LR|RL))", code, re.I):
        return False
    for pair in ("()", "[]", "{}"):
        if code.count(pair[0]) != code.count(pair[1]):
            return False
    if code.count('"') % 2:
        return False
    lines = [l.strip() for l in code.splitlines() if l.strip() and not l.strip().startswith("%%")]
    if len(lines) < 3 or len(lines) > 40:
        return False
    for ln in lines[1:]:
        label = re.search(r"\[([^\]]*)\]", ln)
        if label and _UNSAFE.search(label.group(1).replace("<br/>", "")):
            return False
    return True


async def _ask_mermaid(ctx: RunCtx, markdown: str, hint: str, per_call: float) -> tuple[str, str]:
    """返回 (mermaid 源码, 失败原因)。失败必须带原因回传，不能只 return \"\" 装没事。"""
    messages = [
        {"role": "system", "content": DIAGRAM_SYSTEM},
        {"role": "user", "content": f"报告内容：\n{markdown[:4000]}"
         + (f"\n\n上一次输出不合格（{hint}），请修正后重新输出。" if hint else "")},
    ]
    try:
        res = await with_timeout(
            ctx.service.chat("classify", messages, level="instant", override="fast",
                             num_predict=ctx.settings.max_tokens_diagram),
            "diagram", per_call)
    except asyncio.TimeoutError:
        return "", f"模型 {per_call:g} 秒未返回"
    except Exception as exc:
        logger.exception("[NODE diagram] 调用异常 jid=%s", ctx.jid)
        return "", f"{type(exc).__name__}: {exc}"
    raw = str((res or {}).get("content") or "")
    code = clean_mermaid(raw)
    if not code:
        return "", "输出不是带合法图头的 Mermaid（已去围栏）"
    return code, ""


async def diagram_node(ctx: RunCtx) -> None:
    st = ctx.state
    ctx.tr.start("diagram", "生成论证逻辑图…")
    budget = _budget(ctx, "diagram")
    per_call = max(10.0, budget / 2 - 1.0)   # 两次尝试共用同一个节点预算
    code = ""
    hint = ""
    t0 = time.monotonic()
    for _ in range(2):                        # 首次 + 不合格重试 1 次
        left = budget - (time.monotonic() - t0)
        if left <= 5:
            hint = hint or f"节点预算 {budget:g}s 用尽"
            break
        candidate, why = await _ask_mermaid(ctx, st.get("markdown", ""), hint,
                                            min(per_call, left))
        if candidate and _mermaid_ok(candidate):
            code = candidate
            break
        hint = why or "图头缺失、括号不配平或节点标签含非法符号"
    cost = time.monotonic() - t0
    if not code:
        # 逻辑图缺失不影响正文与 PDF，但必须留下原因：静默跳过等于骗用户
        msg = f"逻辑图未生成（{hint}，用时 {cost:.1f}s），正文与 PDF 不受影响"
        st["mermaid"] = ""
        st["diagram_error"] = msg
        logger.error("[NODE diagram] 跳过 jid=%s 原因=%s", ctx.jid, hint)
        ctx.tr.skip("diagram", msg)
        ctx.emit({"type": "notice", "message": msg})
        return
    st["mermaid"] = code
    ctx.tr.finish("diagram", f"{len(code.splitlines())} 行 Mermaid · {cost:.1f}s")
    url = storage.write_artifact(ctx.jid, "logic-graph.mmd", code)
    ctx.emit({"type": "artifact", "kind": "mmd", "name": "logic-graph.mmd", "url": url})



# ------------------------------------------------------------------ 节点 5：导出 PDF

async def _render_pdf(ctx: RunCtx, markdown: str, meta: dict) -> tuple[bytes, str]:
    """内存护栏 + 串行锁 + 渲染，整段受 export 预算约束。失败一律抛出让上层记录并降级。"""
    # 内存排队最多占预算的 1/3，剩下 2/3 才是真正给渲染的时间，
    # 否则「一直在等内存」会把整个 export 静默吃光。
    wait_cap = max(5.0, _budget(ctx, "export") / 3.0)
    notice = await pdf_report.wait_for_memory(ctx.settings.min_free_mem_mb,
                                              wait_seconds=wait_cap)
    if notice:
        ctx.emit({"type": "notice", "message": notice})
    async with pdf_report.pdf_lock():
        return await asyncio.to_thread(pdf_report.generate_pdf,
                                       markdown, meta, ctx.settings.pdf_engine)


def _export_failed(ctx: RunCtx, reason: str, markdown: str) -> None:
    """PDF 导出失败的统一收口：红色日志 + pdf_error + 仍然交付 Markdown。

    刻意不把整条链判死：报告和逻辑图是有价值的产物，只因为排版环节失败就全丢掉，
    用户什么都拿不到，这正是「任务死锁」之外第二种最糟的体验。
    """
    st = ctx.state
    logger.error("[NODE export] FAILED jid=%s :: %s", ctx.jid, reason)
    st["pdf_rel_path"] = ""
    st["pdf_error"] = reason
    _note_error(st, reason)
    ctx.tr.fail("export", reason[:180])
    url = storage.write_artifact(ctx.jid, "report.md", markdown)
    ctx.emit({"type": "artifact", "kind": "md", "name": "report.md", "url": url})
    ctx.emit({"type": "notice",
              "message": reason + "（报告正文与逻辑图已生成，可先下载 Markdown，稍后重试导出）"})


async def export_node(ctx: RunCtx) -> None:
    st = ctx.state
    ctx.tr.start("export", "渲染 PDF 报告…")
    meta = {
        "title": _report_title(st.get("query", "")),
        "generated_at": time.strftime("%Y-%m-%d %H:%M", time.localtime()),
        "query": st.get("query", ""),
        "model": st.get("model", ""),
        # 不做 url 过滤：编号 = 提示词里的 [n]，删掉任何一条都会让后面的引用整体错位
        "sources": st.get("sources") or [],
        "files": st.get("file_names") or [],
        "mermaid": st.get("mermaid", ""),
        "svg": "",
        # deep 档才有值：封面信息行、参考文献的「正文未引用」标记与证据台账附录都靠它们
        "subquestions": st.get("subquestions") or [],
        "citations": st.get("citations") or {},
        "evidence": st.get("evidence") or [],
        "preface": bool(getattr(ctx.settings, "report_preface", True)) if ctx.settings else True,
    }
    markdown = st.get("markdown", "")
    budget = _budget(ctx, "export")
    t0 = time.monotonic()
    probe = storage.reports_probe()
    if probe:
        # 目录都写不了就别再花几十秒渲染了：直接降级，把 CPU 留给正文
        _export_failed(ctx, f"报告目录不可写：{probe}（检查 /data 挂载权限或磁盘空间）", markdown)
        return
    try:
        pdf, engine = await with_timeout(_render_pdf(ctx, markdown, meta), "export", budget)
    except asyncio.CancelledError:
        # 外层（看门狗 / 任务总超时）取消：如实记一笔，然后继续往上抛，绝不吞取消信号
        _export_failed(ctx, "任务被取消或触发总超时，PDF 导出中止", markdown)
        raise
    except Exception as exc:
        spent = time.monotonic() - t0
        if isinstance(exc, (asyncio.TimeoutError, NodeTimeout)):
            reason = (f"PDF 渲染超过 {budget:g} 秒未完成（已等待 {int(spent)} 秒），已跳过导出"
                      f"：多为字体缺失或可用内存不足")
        else:
            reason = f"PDF 渲染失败：{type(exc).__name__}: {exc}"
        if not isinstance(exc, (asyncio.TimeoutError, pdf_report.PdfError)):
            logger.exception("[NODE export] 未预期异常 jid=%s", ctx.jid)
        _export_failed(ctx, reason, markdown)
        return
    try:
        url = storage.write_report(ctx.jid, "report.pdf", pdf)
    except OSError as exc:
        logger.exception("[NODE export] 写盘失败 jid=%s", ctx.jid)
        _export_failed(ctx, f"PDF 落盘失败（报告目录不可写）：{type(exc).__name__}: {exc}",
                       markdown)
        return
    st["pdf_rel_path"] = url
    ctx.emit({"type": "artifact", "kind": "pdf", "name": "report.pdf", "url": url})
    msg = f"report.pdf · {storage.human_size(len(pdf))} · 引擎 {engine}"
    if meta.get("font_warning"):
        msg += "（中文字体缺失）"
        ctx.emit({"type": "notice", "message": meta["font_warning"]})
    ctx.tr.finish("export", msg)
    logger.info("报告导出 jid=%s size=%d engine=%s cost=%.1fs",
                ctx.jid, len(pdf), engine, time.monotonic() - t0)




def _report_title(query: str) -> str:
    q = " ".join((query or "").split())
    if not q:
        return DEFAULT_TITLE
    return (q[:28] + "…") if len(q) > 29 else q


# ------------------------------------------------------------------ 编排入口

NODES: tuple[tuple[str, Callable[[RunCtx], Awaitable[None]]], ...] = (
    ("search", search_node),
    ("retrieve", literature_node),
    ("reason", analyze_node),
    ("diagram", diagram_node),
    ("export", export_node),
)

# deep 档只是在同一批节点前后各挂一个：拆题在前（决定搜什么），自查在后（决定要不要补写）。
# 中间三个节点与 fast 档共用同一份实现，两条链路的行为差异全部由 _deep() 这个开关控制。
DEEP_NODES: tuple[tuple[str, Callable[[RunCtx], Awaitable[None]]], ...] = (
    ("plan", plan_node),
    ("search", search_node),
    ("retrieve", literature_node),
    ("reason", analyze_node),
    ("reflect", reflect_node),
    ("diagram", diagram_node),
    ("export", export_node),
)

# reason 是唯一致命节点：没有正文就没有可交付的报告，失败必须让整任务落终态。
FATAL_NODES = {"reason"}


def nodes_for(mode: str) -> tuple[tuple[str, Callable[[RunCtx], Awaitable[None]]], ...]:
    """按 RESEARCH_MODE 选链路。未知值一律退回 fast——升级前的五节点，最保守的一条。"""
    return DEEP_NODES if (mode or "fast") == "deep" else NODES


async def run_research(ctx: RunCtx) -> ResearchState:
    """fast：search → retrieve → reason → diagram → export；deep 再多两步，逐节点限时留痕。"""
    plan = nodes_for(getattr(ctx.settings, "research_mode", "fast") if ctx.settings else "fast")
    for name, node in plan:
        if db.cancel_requested(ctx.jid):
            logger.info("任务 %s 已请求取消，停在 %s 之前", ctx.jid, name)
            ctx.tr.close()
            return ctx.state
        t0 = time.monotonic()
        try:
            await node(ctx)
        except asyncio.CancelledError:
            raise
        except (NodeTimeout, FatalNodeError):
            if name in FATAL_NODES:
                raise                      # 交给 jobs.py 落 timeout / error 终态
            logger.exception("节点 %s 超时/失败（非致命）", name)
        except Exception as exc:
            if name in FATAL_NODES:
                logger.error("[NODE %s] 致命失败 jid=%s :: %s", name, ctx.jid, exc,
                             exc_info=True)
                raise
            # 非致命节点：写 error + 红色日志 + 通知前端，链路继续
            _note_error(ctx.state, f"{name} 节点异常：{type(exc).__name__}: {exc}")
            logger.exception("节点 %s 异常（已跳过，不影响已产出内容）", name)
            ctx.emit({"type": "notice",
                      "message": f"{name} 节点异常（{type(exc).__name__}），已跳过"})
        finally:
            logger.info("节点 %s 结束 jid=%s 用时 %.1fs", name, ctx.jid, time.monotonic() - t0)
    return ctx.state

