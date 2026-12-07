"""证据登记：给每条检索来源与每份文献片段一个稳定 ID，并校验报告里的引用。

为什么需要它（任务书 §3.10）：报告里出现 `[7]` 但只检索到 5 条来源、或者正文粘了一个
检索结果里没有的 URL，都属于「模型编造」。这类问题不能靠提示词祈祷，只能在拿到正文后
机器校验一遍，并把结论如实写进 `state.citations` 交给前端与 PDF。

红线：本模块**只校验、只补全参考文献清单**，绝不改写用户报告的正文——
静默改字比留一条警告危险得多。所有返回值必须 JSON 可序列化。
"""
from __future__ import annotations

import re
from typing import Any

# 参考文献章节标题（与 prompts.SECTION_HINT 的第 5 节一致）
REF_HEADING = "## 参考文献"
_REF_TOKEN = re.compile(r"\[(\d{1,3})\]")
_URL_TOKEN = re.compile(r"https?://[^\s)>\]\"'，。；]+", re.I)


def evidence_id(index: int) -> str:
    """证据 ID：从 1 开始，与报告里的 [n] 编号一一对应，不做二次映射。"""
    return f"E{index}"


def sources_block(sources: list[dict]) -> str:
    """来源清单（提示词用）。

    格式与升级前 `research_graph._sources_block` 逐字相同——fast 档要求输出一致，
    这里只是把拼装规则从图里挪出来复用。
    """
    if not sources:
        return ""
    lines = [f"[{i}] {s.get('title', '')} | {s.get('url', '')}\n     {s.get('snippet', '')}"
             for i, s in enumerate(sources, 1)]
    return "联网检索结果（按相关性排序）：\n" + "\n".join(lines)


def documents_block(documents: list[dict], *, per_doc: int = 900,
                    total: int = 2400) -> str:
    """整页原文摘录（deep 档取证用）：每条只取前 `per_doc` 字，总量再夹一道。

    这是 `include_raw_content` 唯一的出口。原文绝不整页进提示词——
    num_ctx 只有 4096，塞两页就把推理空间吃光了。
    """
    out: list[str] = []
    used = 0
    for i, d in enumerate(documents, 1):
        text = re.sub(r"\s+", " ", str(d.get("content") or "")).strip()
        if not text:
            continue
        chunk = text[:per_doc]
        if used + len(chunk) > total:
            break
        used += len(chunk)
        out.append(f"[{i}] 原文摘录：{chunk}")
    if not out:
        return ""
    return "检索来源原文摘录（节选，仅用于取证）：\n" + "\n".join(out)


def citations(markdown: str) -> list[int]:
    """正文里用过的方括号编号，去重并升序。"""
    return sorted({int(n) for n in _REF_TOKEN.findall(markdown or "")})


def urls_in(markdown: str) -> list[str]:
    return [u.rstrip(".,;:") for u in _URL_TOKEN.findall(markdown or "")]


def known_urls(sources: list[dict]) -> set[str]:
    return {str(s.get("url") or "").rstrip("/") for s in sources if s.get("url")}


def audit(markdown: str, sources: list[dict]) -> dict[str, Any]:
    """报告 ↔ 证据的一致性检查。

    返回 {cited, unknown, uncited, fabricated_urls, ok, note}：
      unknown        —— 正文引用了不存在的来源编号（模型编号越界）
      uncited        —— 检索到了却一次都没被引用的来源
      fabricated_urls—— 正文出现但来源清单里没有的链接（§3.10 禁止编造 URL）
    """
    cited = citations(markdown)
    count = len(sources)
    unknown = [n for n in cited if n < 1 or n > count]
    uncited = [n for n in range(1, count + 1) if n not in cited]
    known = known_urls(sources)
    fabricated = [u for u in urls_in(markdown) if u.rstrip("/") not in known]
    note = ""
    if unknown:
        note = f"正文引用了不存在的来源编号 {unknown}（本次只检索到 {count} 条）"
    elif fabricated:
        note = f"正文出现 {len(fabricated)} 个检索结果里没有的链接，已按未取证处理"
    elif uncited and count:
        note = f"{len(uncited)}/{count} 条检索来源未在正文中被引用"
    return {"cited": cited, "unknown": unknown, "uncited": uncited,
            "fabricated_urls": fabricated[:10], "ok": not unknown and not fabricated,
            "note": note}


def normalize_references(markdown: str, sources: list[dict]) -> str:
    """把「## 参考文献」补全成与来源清单一致，只追加、不改写已有行。

    模型经常漏列第 5 条来源；PDF 的参考文献区是按 `meta.sources` 渲染的，
    正文这一段补齐后两边才对得上，用户按 [3] 去找链接才找得到。
    """
    if not sources:
        return markdown
    listed = {str(s.get("url") or "").rstrip("/") for s in _already_listed(markdown)}
    missing = [s for s in sources
               if s.get("url") and str(s["url"]).rstrip("/") not in listed]
    if not missing:
        return markdown
    lines = [f"- {s.get('title') or s['url']} — {s['url']}" for s in missing]
    if REF_HEADING in markdown:
        return markdown.rstrip() + "\n" + "\n".join(lines) + "\n"
    return markdown.rstrip() + "\n\n" + REF_HEADING + "\n" + "\n".join(lines) + "\n"


def _already_listed(markdown: str) -> list[dict]:
    """参考文献小节里已经出现过的来源（按 URL 匹配，返回占位 dict 供调用方过滤）。"""
    tail = markdown.split(REF_HEADING, 1)[1] if REF_HEADING in markdown else ""
    return [{"url": u} for u in urls_in(tail)]


def register(sources: list[dict], documents: list[dict] | None = None,
             subq_map: dict[str, list[int]] | None = None) -> list[dict]:
    """证据台账：`[{id, url, title, sub_question, has_raw}]`，进图状态与历史用。"""
    raw_urls = {str(d.get("url") or "") for d in (documents or [])}
    owner: dict[int, str] = {}
    for q, ids in (subq_map or {}).items():
        for i in ids:
            owner.setdefault(i, q)
    return [{"id": evidence_id(i),
             "url": str(s.get("url") or "")[:400],
             "title": str(s.get("title") or "")[:180],
             "sub_question": owner.get(i, ""),
             "has_raw": str(s.get("url") or "") in raw_urls}
            for i, s in enumerate(sources, 1)]
