"""深度联网文献分析工作流：检索 → 文献要点 → 深度分析 → 逻辑图 → 导出 PDF。

编排方式：按全局约束第 3 条，不引入 LangGraph（4 核 8G 上它的传递依赖容易和现有
pydantic/fastapi 打架），改用四个 async 节点顺序 await；节点之间只通过 ResearchState
传递数据，将来要换成 StateGraph 只需重接边，不改节点内部。

红线：
- 大模型调用一律走注入进来的现有 LLMService（ctx.stream / ctx.service.chat），不新建客户端；
- 文献只喂分块检索到的要点片段，绝不塞全文；
- 任一节点失败只写 error/skip，除非分析本身拿不到内容，否则不中断整条链。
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
SECTION_HINT = (
    "## 一、文献核心结论\n"
    "## 二、方法与论证链路\n"
    "## 三、与相关工作的关系\n"
    "## 四、局限与可拓展方向\n"
    "## 参考文献"
)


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
    "1) 报告口吻、克制、具体；每节必须落到材料里出现过的对象、方法名、数值、公式或结论，"
    "禁止「具有重要意义」「为后续研究提供了参考」这类空话。\n"
    "2) 只依据给定材料（联网检索摘要 + 文献摘录）。材料没有的信息一律写"
    "「原文与检索结果未提供」，不得编造作者、年份、DOI、数值或实验条件。\n"
    "3) 第二章要写出论证链路：前提假设 → 方法/模型 → 关键公式（用 $...$ 行内 LaTeX）"
    "→ 证据 → 结论，缺项就说明缺在哪一步。\n"
    "4) 第三章必须结合联网检索结果说明该文在该领域的定位，引用检索来源时用 [1][2] 方括号编号，"
    "且每个编号都要在「## 参考文献」里出现。\n"
    "5) 参考文献章节列出全部联网检索来源（标题 + URL），文献自身的引用如原文可见则一并保留。\n"
    "6) 篇幅：正文 900-1600 字，宁短而实，不长而空。")

DIAGRAM_SYSTEM = (
    "你是流程图生成器。阅读给定的科研分析报告，把它的论证链路画成一张 Mermaid 流程图。\n"
    "规则：\n"
    "1) 第一行必须是 flowchart TD，节点数 6-11 个，只允许 --> 有向边与 %% 注释。\n"
    "2) 节点写法为 A[中文短语]，标签不超过 10 字，只能使用报告里已出现的名词；"
    "标签内禁止出现圆括号、方括号、花括号、竖线、引号和尖括号。\n"
    "3) 分支用 B{条件?} 形式，出边可写 -->|是|。\n"
    "4) 需要换行时用 <br/>。禁止 style/classDef/subgraph 与任何 CSS。\n"
    "5) 只输出 Mermaid 正文，不要 ``` 围栏、不要解释文字。")


# ------------------------------------------------------------------ 节点 1：联网检索

async def search_node(ctx: RunCtx) -> None:
    st = ctx.state
    ctx.tr.start("search", "正在联网检索相关工作…")
    if not db.get_prefs(ctx.uid).get("allow_web", True):
        # 尊重研究偏好：关掉联网后只做文献分析，不静默调用第三方检索接口
        st["sources"] = []
        msg = "研究偏好已关闭「允许联网检索」，本次仅基于已上传文献分析"
        st["error"] = (st.get("error") + "；" + msg) if st.get("error") else msg
        ctx.tr.skip("search", msg)
        ctx.emit({"type": "notice", "message": msg})
        return
    res = await web_search.search(st.get("query", ""))
    st["sources"] = res.get("sources") or []
    if res.get("cached"):
        ctx.tr.finish("search", f"命中检索缓存，{len(st['sources'])} 条来源")
    elif res.get("ok"):
        ctx.tr.finish("search", f"检索到 {len(st['sources'])} 条来源")
    else:
        err = res.get("error") or "联网检索暂不可用，已基于原文分析"
        st["error"] = (st.get("error") + "；" + err) if st.get("error") else err
        ctx.tr.skip("search", err)
        ctx.emit({"type": "notice", "message": err})
        return
    answer = (res.get("answer") or "").strip()
    if answer:
        st["sources"] = st["sources"] + [{"title": "Tavily 直接回答", "url": "",
                                          "snippet": answer[:600], "score": 1.0}]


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
    for fid in file_ids:
        f = db.get_file(fid)
        if not f or f["user_id"] != ctx.uid:
            notes.append("有附件已被删除，已跳过")
            continue
        try:
            text = await asyncio.to_thread(storage.excerpts, f, st.get("query", ""), 2400)
        except Exception as exc:
            notes.append(f"「{f['name']}」未能检索：{exc}")
            continue
        blocks.append(text)
        names.append(f["name"])
    st["literature_text"] = ("\n\n".join(blocks))[:12000]
    st["file_names"] = names
    for n in notes:
        ctx.emit({"type": "notice", "message": n})
    if not blocks:
        ctx.tr.skip("retrieve", "没有可用的文献片段")
        return
    ctx.tr.finish("retrieve", f"取用 {len(blocks)} 份文献的相关片段（非全文）")


# ------------------------------------------------------------------ 节点 3：深度分析

def _sources_block(sources: list[dict]) -> str:
    if not sources:
        return ""
    lines = [f"[{i}] {s.get('title', '')} | {s.get('url', '')}\n     {s.get('snippet', '')}"
             for i, s in enumerate(sources, 1)]
    return "联网检索结果（按相关性排序）：\n" + "\n".join(lines)


async def analyze_node(ctx: RunCtx) -> None:
    st = ctx.state
    parts = [_sources_block(st.get("sources") or [])]
    if st.get("literature_text"):
        parts.append("用户上传文献的相关摘录（节选，非全文）：\n\n" + st["literature_text"])
    else:
        parts.append("（本次没有可用文献摘录，请仅基于联网检索结果与模型知识分析，"
                     "并明确说明哪些结论缺少原文支撑。）")
    parts.append("用户的分析请求：" + (st.get("query") or ""))
    messages = [{"role": "system", "content": ANALYZE_SYSTEM},
                {"role": "user", "content": "\n\n".join(p for p in parts if p)[:14000]}]
    ctx.tr.start("reason", "撰写结构化分析报告…")
    content, _reasoning, model, status = await ctx.stream(
        "reason", messages, ctx.level, ctx.override, ctx.tr)
    if not content.strip():
        ctx.tr.fail("reason", "模型未返回分析内容")
        raise ValueError("深度分析失败：模型未返回内容，请重试或换用轻量模型")
    st["markdown"] = content.strip()
    st["model"] = model
    st["llm_status"] = status
    ctx.tr.finish("reason", f"{len(content)} 字 · {model or '模型'}")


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


async def _ask_mermaid(ctx: RunCtx, markdown: str, hint: str = "") -> str:
    messages = [
        {"role": "system", "content": DIAGRAM_SYSTEM},
        {"role": "user", "content": f"报告内容：\n{markdown[:5000]}"
         + (f"\n\n上一次输出不合格（{hint}），请修正后重新输出。" if hint else "")},
    ]
    try:
        res = await asyncio.wait_for(
            ctx.service.chat("classify", messages, level="instant", override="fast"), timeout=90)
    except Exception as exc:
        logger.info("逻辑图生成跳过：%s", exc)
        return ""
    raw = str((res or {}).get("content") or "")
    return clean_mermaid(raw)


async def diagram_node(ctx: RunCtx) -> None:
    st = ctx.state
    ctx.tr.start("diagram", "生成论证逻辑图…")
    code = ""
    hint = ""
    for _ in range(2):                      # 首次 + 不合格重试 1 次
        candidate = await _ask_mermaid(ctx, st.get("markdown", ""), hint)
        if candidate and _mermaid_ok(candidate):
            code = candidate
            break
        hint = "图头缺失、括号不配平或节点标签含非法符号"
    if not code:
        st["mermaid"] = ""
        ctx.tr.skip("diagram", "逻辑图未通过语法自检，已跳过（不影响正文与 PDF）")
        return
    st["mermaid"] = code
    ctx.tr.finish("diagram", f"{len(code.splitlines())} 行 Mermaid")
    url = storage.write_artifact(ctx.jid, "logic-graph.mmd", code)
    ctx.emit({"type": "artifact", "kind": "mmd", "name": "logic-graph.mmd", "url": url})


# ------------------------------------------------------------------ 节点 5：导出 PDF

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
    try:
        notice = await pdf_report.wait_for_memory(ctx.settings.min_free_mem_mb)
        if notice:
            ctx.emit({"type": "notice", "message": notice})
        async with pdf_report.pdf_lock():
            pdf, engine = await asyncio.to_thread(
                pdf_report.generate_pdf, markdown, meta, ctx.settings.pdf_engine)
    except pdf_report.PdfError as exc:
        st["error"] = (st.get("error") + "；" if st.get("error") else "") + str(exc)
        ctx.tr.fail("export", str(exc)[:180])
        url = storage.write_artifact(ctx.jid, "report.md", markdown)
        ctx.emit({"type": "artifact", "kind": "md", "name": "report.md", "url": url})
        return
    url = storage.write_report(ctx.jid, "report.pdf", pdf)
    st["pdf_rel_path"] = url
    ctx.emit({"type": "artifact", "kind": "pdf", "name": "report.pdf", "url": url})
    msg = f"report.pdf · {storage.human_size(len(pdf))} · 引擎 {engine}"
    if meta.get("font_warning"):
        msg += "（中文字体缺失）"
        ctx.emit({"type": "notice", "message": meta["font_warning"]})
    ctx.tr.finish("export", msg)
    logger.info("报告导出 jid=%s size=%d engine=%s", ctx.jid, len(pdf), engine)


def _report_title(query: str) -> str:
    q = " ".join((query or "").split())
    if not q:
        return DEFAULT_TITLE
    return (q[:28] + "…") if len(q) > 29 else q


# ------------------------------------------------------------------ 编排入口

async def run_research(ctx: RunCtx) -> ResearchState:
    """search → literature → analyze → diagram → export，逐节点容错。"""
    for node in (search_node, literature_node, analyze_node, diagram_node, export_node):
        if db.cancel_requested(ctx.jid):
            ctx.tr.close()
            return ctx.state
        try:
            await node(ctx)
        except (ValueError, pdf_report.PdfError) as exc:
            ctx.state["error"] = str(exc)
            if node is analyze_node:
                raise
            logger.warning("节点 %s 降级：%s", node.__name__, exc)
            ctx.emit({"type": "notice", "message": f"{node.__name__} 未完成：{exc}"})
        except Exception as exc:
            ctx.state["error"] = f"{node.__name__} 异常：{exc}"
            logger.exception("节点 %s 异常", node.__name__)
            if node is analyze_node:
                raise ValueError(f"深度分析执行失败：{exc}") from exc
            ctx.emit({"type": "notice", "message": f"{node.__name__} 异常，已跳过"})
    return ctx.state
