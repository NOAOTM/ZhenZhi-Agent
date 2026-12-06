"""深度联网文献分析工作流：检索 → 文献要点 → 深度分析 → 逻辑图 → 导出 PDF。

编排方式：按全局约束第 3 条，不引入 LangGraph（4 核 8G 上它的传递依赖容易和现有
pydantic/fastapi 打架），改用五个 async 节点顺序 await；节点之间只通过 ResearchState
传递数据，将来要换成 StateGraph 只需重接边，不改节点内部。

红线：
- 大模型调用一律走注入进来的现有 LLMService（ctx.stream / ctx.service.chat），不新建客户端；
- 文献只喂分块检索到的要点片段，绝不塞全文；
- **每个节点都有硬超时**：任何一步都不允许无限 await（详见 with_timeout）；
- 超时/异常的处理分级：分析节点（reason）失败 = 整个任务失败（没有正文就没意义），
  检索/文献/逻辑图/PDF 失败 = 记 error + 红色日志 + 如实降级，不拖垮已产出的报告。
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

logger = logging.getLogger("keyan.agent.research")

DEFAULT_TITLE = "深度文献分析报告"
# 提示词里的字数上限，与 MAX_TOKENS_* 保持一致：改一处必须同步改另一处，
# 否则模型写到一半被 num_predict 截断，PDF 就会拿到半句话。
REPORT_WORDS = 1000
SECTION_HINT = (
    "## 一、文献核心结论\n"
    "## 二、方法与论证链路\n"
    "## 三、与相关工作的关系\n"
    "## 四、局限与可拓展方向\n"
    "## 参考文献"
)

# 节点级硬超时（秒）。真实取值以 .env / Settings 为准，这里只是兜底默认，
# 保留常量是为了让「有哪些节点、各节点预算多少」在一处可读。
NODE_TIMEOUT = {
    "search": 30.0,      # Tavily 联网搜索（单次 20s，含一次重试）
    "retrieve": 45.0,    # 附件分块检索（线程池）
    "reason": 300.0,     # 大模型长文分析（CPU 上的 7B，千字报告实测 2~4 分钟）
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


ANALYZE_SYSTEM = (
    "你是资深科研文献分析师。基于给定材料撰写一份可直接交付的中文科研报告，"
    "严格使用如下五个二级标题、顺序与措辞不得更改：\n"
    f"{SECTION_HINT}\n"
    "硬性要求：\n"
    f"1) 全文正文不超过 {REPORT_WORDS} 字（不含标题与参考文献）：只输出结构化要点摘要，"
    "不要长篇大论，不要逐段复述原文，每节 2-4 句。\n"
    "2) 口吻克制、具体；每节必须落到材料里出现过的对象、方法名、数值、公式或结论，"
    "禁止「具有重要意义」「为后续研究提供了参考」这类空话。\n"
    "3) 只依据给定材料（联网检索摘要 + 文献摘录）。材料没有的信息一律写"
    "「原文与检索结果未提供」，不得编造作者、年份、DOI、数值或实验条件。\n"
    "4) 第二章要写出论证链路：前提假设 → 方法/模型 → 关键公式（用 $...$ 行内 LaTeX）"
    "→ 证据 → 结论，缺项就说明缺在哪一步。\n"
    "5) 第三章必须结合联网检索结果说明该文在该领域的定位，引用检索来源时用 [1][2] 方括号编号，"
    "且每个编号都要在「## 参考文献」里出现。\n"
    "6) 参考文献章节列出全部联网检索来源（标题 + URL），文献自身的引用如原文可见则一并保留。\n"
    "7) 一次性写完，不要输出「由于篇幅限制…」之类的中断说明。")

DIAGRAM_SYSTEM = (
    "你是流程图生成器。阅读给定的科研分析报告，把它的论证链路画成一张**简单** Mermaid 流程图。\n"
    "规则：\n"
    "1) 第一行必须是 flowchart TD，节点数 6-10 个，整图不超过 14 行；"
    "只允许 --> 有向边与 %% 注释。\n"
    "2) 节点写法为 A[中文短语]，标签不超过 10 字，只能使用报告里已出现的名词；"
    "标签内禁止出现圆括号、方括号、花括号、竖线、引号和尖括号。\n"
    "3) 分支用 B{条件?} 形式，出边可写 -->|是|。\n"
    "4) 禁止 subgraph、style、classDef、linkStyle 与任何 CSS；需要换行时用 <br/>。\n"
    "5) 只输出 Mermaid 正文，不要 ``` 围栏、不要解释文字。")


# ------------------------------------------------------------------ 节点 1：联网检索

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
    try:
        res = await with_timeout(web_search.search(st.get("query", "")), "search", budget)
    except asyncio.TimeoutError:
        # 非致命：检索拿不到就只用文献原文，但必须留痕，不能装作检索过
        msg = f"联网检索超过 {budget:g} 秒未返回，已跳过（仅基于文献原文分析）"
        logger.error("[NODE search] TIMEOUT jid=%s >%.0fs", ctx.jid, budget)
        _note_error(st, msg)
        st["sources"] = []
        ctx.tr.fail("search", msg)
        ctx.emit({"type": "notice", "message": msg})
        return
    st["sources"] = res.get("sources") or []
    if res.get("cached"):
        ctx.tr.finish("search", f"命中检索缓存，{len(st['sources'])} 条来源")
    elif res.get("ok"):
        ctx.tr.finish("search", f"检索到 {len(st['sources'])} 条来源")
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
    if not sources:
        return ""
    lines = [f"[{i}] {s.get('title', '')} | {s.get('url', '')}\n     {s.get('snippet', '')}"
             for i, s in enumerate(sources, 1)]
    return "联网检索结果（按相关性排序）：\n" + "\n".join(lines)


async def analyze_node(ctx: RunCtx) -> None:
    """唯一的致命节点：拿不到正文就没有可交付的报告，超时/空响应都必须落终态。"""
    st = ctx.state
    parts = [_sources_block(st.get("sources") or [])]
    if st.get("literature_text"):
        parts.append("用户上传文献的相关摘录（节选，非全文）：\n\n" + st["literature_text"])
    else:
        parts.append("（本次没有可用文献摘录，请仅基于联网检索结果与模型知识分析，"
                     "并明确说明哪些结论缺少原文支撑。）")
    parts.append("用户的分析请求：" + (st.get("query") or ""))
    messages = [{"role": "system", "content": ANALYZE_SYSTEM},
                {"role": "user", "content": "\n\n".join(p for p in parts if p)[:9000]}]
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
    ctx.tr.finish("reason", f"{len(content)} 字 · {cost:.1f}s · {model or '模型'}")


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
        "sources": [s for s in (st.get("sources") or []) if s.get("url")],
        "files": st.get("file_names") or [],
        "mermaid": st.get("mermaid", ""),
        "svg": "",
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

# reason 是唯一致命节点：没有正文就没有可交付的报告，失败必须让整任务落终态。
FATAL_NODES = {"reason"}


async def run_research(ctx: RunCtx) -> ResearchState:
    """search → retrieve → reason → diagram → export，逐节点限时、逐节点留痕。"""
    for name, node in NODES:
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

