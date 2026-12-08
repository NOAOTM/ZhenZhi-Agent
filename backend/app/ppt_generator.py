"""文献结构 → 组会汇报大纲 → 可编辑 .pptx。

链路分工（与 docs/api.yaml 的 /api/generate-ppt 一字对应）：

- `generate_ppt_outline(paper_structure)`：把 dataflow 抽好的论文结构编排成 10~15 页大纲。
  大模型只做「改写与分页」，语料是已经接地过的结构体，不再喂一次全文，也不允许它新增数据。
- `build_pptx_from_outline(outline, output_path)`：python-pptx 逐页落形状，写完立刻反读自检。

三条硬口径：

1. **产物必须可编辑**。只用 python-pptx 的原生占位符与文本框：不贴图、不做「整页一张图」、
   不塞自定义 XML。每个标题、每条要点、每根装饰色条在 PowerPoint / WPS 里都是能单独点选
   改动的形状。中文字体名要同时写进 a:latin / a:ea / a:cs——只写 latin 的话 PowerPoint
   会把中文回退成宋体，这是「改了字体没生效」最常见的真实原因。
2. **模板在代码里，不在仓库里**。直接用 python-pptx 自带母版的 11 个版式改字号、配色与
   位置，不额外提交 .pptx 二进制模板，免得「仓库里的模板」和「代码里的版式索引」各自漂。
3. **失败就降级，不打 500**。大纲环节任何异常（模型超时、JSON 修不好、页数对不上）都退到
   确定性模板大纲，并通过 `on_notice` 把人话送回前端；渲染环节失败必须让任务失败——
   .pptx 是本链路唯一交付物，交出一份空文件比报错更糟。
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import zipfile
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger("keyan.ppt")

PAGE_TYPES = ("cover", "toc", "section", "content", "end")
MIN_PAGES = 10
MAX_PAGES = 15
MAX_TITLE_CHARS = 90
MAX_BULLET_CHARS = 170
MAX_NOTES_CHARS = 100
BULLETS_PER_PAGE = 5
CN_NUM = ("一", "二", "三", "四", "五", "六", "七", "八", "九", "十")

# 字体名在「打开文件的那台机器」上解析，不在服务端解析。服务端容器里装的是 Noto，
# 用户 Windows 上装的是微软雅黑——这里必须按读者的机器选，否则打开全是宋体。
FONT_ZH = "微软雅黑"

NAVY = (0x1F, 0x3B, 0x63)
INK = (0x22, 0x26, 0x2B)
GRAY = (0x6B, 0x72, 0x80)

OUTLINE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "pages": {
            "type": "array",
            "minItems": 6,
            "maxItems": 20,
            "items": {
                "type": "object",
                "properties": {
                    "page_type": {"type": "string", "enum": list(PAGE_TYPES)},
                    "title": {"type": "string"},
                    "bullet_points": {"type": "array", "items": {"type": "string"}},
                    "speaker_notes": {"type": "string"},
                },
                "required": ["page_type", "title", "bullet_points", "speaker_notes"],
            },
        }
    },
    "required": ["pages"],
}

OUTLINE_SYSTEM = (
    "你是研究生组会的汇报编排者。只依据用户给出的「论文结构」把内容拆成 10~15 页 PPT 大纲。\n"
    "硬性要求：\n"
    "1) page_type 只能是 cover/toc/section/content/end：封面 1 页（cover）、目录 1 页（toc）、"
    "每个大章节前 1 页 section 过渡页、正文用 content、结尾 1 页 end；\n"
    "2) bullet_points 每页 2~5 条、每条不超过 40 字；需要展开的次级说明，在句首写「- 」表示二级；\n"
    "3) speaker_notes 是这一页的口头讲稿，100 字以内，讲「为什么讲这个」，不要复读要点；\n"
    "4) 严禁新增论文结构里没有的数字、方法、数据集、结论或引用。结构里写「原文未提及」的，"
    "大纲里也写「原文未提及」，不要用你的知识补齐；\n"
    "5) 只输出一个 ```json 代码块，形如 "
    '{"pages":[{"page_type":"content","title":"...","bullet_points":["..."],'
    '"speaker_notes":"..."}]}。'
)

_SUB_MARK = re.compile(r"^\s*(?:[-·•>‒–]|二级|子项)[:：]?\s*")
_SENT_SPLIT = re.compile(r"(?<=[。；;！？!?\n])\s*")


# ---------------------------------------------------------------- 清洗

def _text(v: Any, limit: int = MAX_BULLET_CHARS) -> str:
    """压成一行、剥掉 Markdown 记号并限长。

    限长不是防崩溃，是防「一条要点占满整页」：文本框会自动缩字，但缩到十来磅投出去
    就是一页马赛克，不如在服务端截断并留省略号。
    """
    s = re.sub(r"\s+", " ", str(v or "").replace("\r", "\n"))
    s = re.sub(r"[`*#]", "", s).strip()
    if len(s) > limit:
        s = s[:limit].rstrip(" ，,、；;") + "…"
    return s


def _level_and_text(raw: Any) -> tuple[int, str]:
    """要点可以是字符串，也可以是 {"text","level"}；句首「- / · / >」一律降为二级。"""
    if isinstance(raw, dict):
        body = _text(raw.get("text") or raw.get("content") or raw.get("title"))
        try:
            lvl = int(raw.get("level") or 0)
        except (TypeError, ValueError):
            lvl = 0
        return (1 if lvl >= 1 else 0), body
    body = _text(raw)
    m = _SUB_MARK.match(body)
    return (1, body[m.end():].strip()) if m else (0, body)


def _bullets(raw: Any, limit: int = BULLETS_PER_PAGE) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for one in (raw or []):
        lvl, body = _level_and_text(one)
        if body:
            out.append({"text": body, "level": lvl})
        if len(out) >= limit:
            break
    return out


def _sentences(value: Any, per: int = 4, limit: int = 46) -> list[str]:
    """把一段散文切成能当要点用的短句——降级路径的骨架全靠它。"""
    if isinstance(value, (list, tuple)):
        return [x for x in (_text(v, limit) for v in value) if x][:per]
    s = _text(value, 4000)
    if not s:
        return []
    parts = [p.strip(" \t-·•") for p in _SENT_SPLIT.split(s)]
    parts = [p for p in parts if len(p) >= 4] or [s[:limit]]
    merged: list[str] = []
    buf = ""
    for p in parts:
        if buf and len(buf) + len(p) > limit:
            merged.append(buf)
            buf = p
        else:
            buf = f"{buf} {p}".strip() if buf else p
        if len(merged) >= per:
            break
    if buf and len(merged) < per:
        merged.append(buf)
    return [m[:limit] for m in merged][:per]


def _page(page_type: str, title: str, bullets: Any, notes: Any) -> dict[str, Any]:
    return {
        "page_type": page_type if page_type in PAGE_TYPES else "content",
        "title": _text(title, MAX_TITLE_CHARS) or "（未命名页）",
        "bullet_points": _bullets(bullets, limit=BULLETS_PER_PAGE * 2),
        "speaker_notes": _text(notes, MAX_NOTES_CHARS),
    }


# ---------------------------------------------------------------- 大纲

def rule_outline(structure: dict) -> list[dict[str, Any]]:
    """确定性大纲：模型不可用时的兜底，也是「不许编造」这条红线的底线实现。

    它一个字都不新增——标题取自论文标题，作者取自作者表，正文取自 dataflow 抽好的字段。
    """
    structure = structure if isinstance(structure, dict) else {}
    title = _text(structure.get("title"), MAX_TITLE_CHARS) or "文献汇报"
    authors = structure.get("authors")
    who = "、".join(_text(a, 60) for a in (authors or []) if _text(a))[:180] or "作者信息见原文"
    pages = [
        _page("cover", title, [who],
              "开场 30 秒：报题目、说作者与出处，交代为什么挑这篇。"),
        _page("toc", "目录", ["研究背景", "研究问题与动机", "方法与实现",
                             "实验结果", "结论与局限"],
              "一句话串起主线，别逐条念目录。"),
    ]
    plan = [("研究背景", structure.get("background")),
            ("研究问题与动机", structure.get("problem")),
            ("方法与实现", structure.get("methods")),
            ("实验结果", structure.get("results"))]
    for i, (label, value) in enumerate(plan):
        raw = value if isinstance(value, (list, tuple)) else [value]
        items = [x for x in (_text(v) for v in raw) if x] or ["原文未提及"]
        pages.append(_page("section", f"{CN_NUM[i]}、{label}", [],
                           f"过渡页：说明「{label}」这一节要回答什么问题。"))
        for n, chunk in enumerate([items[k:k + BULLETS_PER_PAGE]
                                   for k in range(0, len(items), BULLETS_PER_PAGE)]):
            pages.append(_page("content", f"{label}（{'要点' if n == 0 else '续'}）", chunk,
                               f"讲完{label}第 {n + 1} 组要点后停一下，确认听众跟上了再继续。"))
    concl = _sentences(structure.get("conclusion"), per=BULLETS_PER_PAGE, limit=60) or ["原文未提及"]
    pages.append(_page("content", "结论与局限", concl,
                       "收尾：先说结论，再说局限与下一步，不引入新数据。"))
    pages.append(_page("end", "谢谢，欢迎讨论",
                       ["内容依据：本 PPT 全部要点来自所读文献原文节选",
                        "数值与图表请以原文为准"],
                       "结束语：欢迎提问，并说明自己尚未验证的部分。"))
    return pages


def fit_page_count(pages: list[dict[str, Any]], structure: dict | None = None) -> list[dict[str, Any]]:
    """把页数逼进 [MIN_PAGES, MAX_PAGES]：超了并页，少了按「拆页 → 补小节页 → 再拆」补。

    拆页拆的是「要点最多」的正文页（内容一字不少，只是排得松），补页补的是规则版里还没
    用上的小节页，两头都比「再让模型跑一次」便宜且可复现。榨干这三招仍然凑不够 10 页，
    说明这篇文献能抽出的内容就这么点——此时如实交更短的片子，也不拿空页去凑数。
    """
    base = rule_outline(structure or {})
    pages = [dict(p) for p in pages if isinstance(p, dict)]
    for p in pages:
        p["page_type"] = p.get("page_type") if p.get("page_type") in PAGE_TYPES else "content"
        p["bullet_points"] = _bullets(p.get("bullet_points"), limit=BULLETS_PER_PAGE * 2)
    if not pages:
        return base
    if pages[0]["page_type"] != "cover":
        pages.insert(0, base[0])
    if pages[-1]["page_type"] != "end":
        pages.append(_page("end", "谢谢，欢迎讨论",
                           ["内容依据：本 PPT 全部要点来自所读文献原文节选"],
                           "结束语：欢迎提问。"))
    def split(i: int, keep: int) -> None:
        items = pages[i]["bullet_points"]
        root = str(pages[i]["title"]).split("（续")[0]
        n = sum(1 for q in pages if str(q["title"]).split("（续")[0] == root)
        pages.insert(i + 1, _page("content", f"{root}（续 {n}）",
                                  [b["text"] for b in items[keep:]], "承接上一页继续展开。"))
        pages[i]["bullet_points"] = items[:keep]

    while len(pages) < MIN_PAGES:
        body = [i for i in range(1, len(pages) - 1) if pages[i]["page_type"] == "content"]
        fat = [i for i in body if len(pages[i]["bullet_points"]) > BULLETS_PER_PAGE]
        if fat:
            # ① 拆「要点最多」的那页：内容一字不少，只是排得松
            split(max(fat, key=lambda i: len(pages[i]["bullet_points"])), BULLETS_PER_PAGE)
            continue
        spare = next((p for p in base
                      if p["page_type"] == "content"
                      and p["title"] not in {q["title"] for q in pages}), None)
        if spare is not None:
            pages.insert(len(pages) - 1, dict(spare))          # ② 回灌规则版里没用上的小节页
            continue
        thin = max(body, key=lambda i: len(pages[i]["bullet_points"])) if body else None
        if thin is None or len(pages[thin]["bullet_points"]) < 4:
            break   # ③ 只剩三四条要点的页再拆就是凑数，宁可少一页也不交一片空页
        split(thin, len(pages[thin]["bullet_points"]) // 2)
    while len(pages) > MAX_PAGES:
        body = [i for i in range(1, len(pages) - 1) if pages[i]["page_type"] == "content"]
        victim = max(body, key=lambda i: len(pages[i]["bullet_points"])) if body else 1
        prev = victim - 1 if victim > 1 and pages[victim - 1]["page_type"] == "content" else None
        if prev is not None:
            pages[prev]["bullet_points"] = (pages[prev]["bullet_points"]
                                            + pages[victim]["bullet_points"])
            pages.pop(victim)
        else:
            pages.pop(victim)
    return pages[:MAX_PAGES]


def normalize_outline(raw: Any, structure: dict) -> list[dict[str, Any]]:
    """模型输出 → 合法大纲。整批不可用（空、类型错、有页没标题也没要点）就退回规则版。"""
    pages = raw
    if isinstance(raw, dict):
        pages = raw.get("pages") or raw.get("slides") or raw.get("outline")
    if not isinstance(pages, list) or not pages:
        return []
    out: list[dict[str, Any]] = []
    for one in pages[:MAX_PAGES * 2]:
        if isinstance(one, str):
            one = {"page_type": "content", "title": one}
        if not isinstance(one, dict):
            continue
        title = _text(one.get("title"), MAX_TITLE_CHARS)
        bullets = _bullets(one.get("bullet_points") or one.get("bullets")
                           or one.get("points") or [], limit=BULLETS_PER_PAGE * 2)
        if not title and not bullets:
            continue
        out.append(_page(str(one.get("page_type") or "content").strip().lower(),
                         title, bullets,
                         one.get("speaker_notes") or one.get("notes") or ""))
    return fit_page_count(out, structure)


async def generate_ppt_outline(paper_structure: dict, *, service: Any = None,
                               level: str = "standard", model_override: str | None = None,
                               timeout: float = 240.0,
                               on_notice: Callable[[str], None] | None = None
                               ) -> list[dict[str, Any]]:
    """编排 10~15 页大纲。返回值恒为合法大纲：拿不到模型结果就用规则版，并在前端说清楚。"""
    say = on_notice or (lambda m: logger.info("[PPT] %s", m))
    structure = paper_structure if isinstance(paper_structure, dict) else {}
    if not any(structure.get(k) for k in ("title", "background", "methods", "results", "conclusion")):
        raise ValueError("论文结构为空，无法编排汇报大纲；请先完成文献解析")
    if service is None:
        say("本次未接入大模型，大纲由服务端按原文结构自动编排（标题与要点均来自抽取结果）。")
        return fit_page_count(rule_outline(structure), structure)

    brief = json.dumps(structure, ensure_ascii=False)[:9000]
    messages = [{"role": "system", "content": OUTLINE_SYSTEM},
                {"role": "user", "content": f"论文结构（已按原文节选抽取，请只依据它编排）：\n{brief}"}]
    pages: list[dict[str, Any]] = []
    reason = ""
    for attempt in (1, 2):
        try:
            res = await asyncio.wait_for(
                service.chat("reason", messages, schema=OUTLINE_SCHEMA, level=level,
                             override=model_override, timeout=timeout),
                timeout=timeout + 15)
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            reason = f"大纲模型超过 {int(timeout)} 秒未返回"
            continue
        except Exception as exc:
            reason = f"大纲模型调用失败：{type(exc).__name__}: {exc}"
            continue
        if str(res.get("status") or "") == "mock":
            reason = "大模型当前处于占位（mock）兜底模式，未产生真实大纲"
            break
        pages = normalize_outline(res.get("data") or _fence(res.get("content") or ""), structure)
        if pages:
            break
        reason = reason or "模型返回的大纲无法解析成合法页"
    if not pages:
        say(f"{reason}；已改用规则模板编排，内容仍全部取自原文抽取结果，未做任何补充。")
        return fit_page_count(rule_outline(structure), structure)
    say(f"大纲共 {len(pages)} 页（已按 {MIN_PAGES}~{MAX_PAGES} 页版式约束校验）。")
    return pages


def _fence(content: str) -> Any:
    idx = content.find("```json")
    if idx < 0:
        return None
    after = content[idx + 7:]
    close = after.find("```")
    try:
        return json.loads(after if close < 0 else after[:close])
    except Exception:
        return None


# ---------------------------------------------------------------- 渲染

def _pick(prs: Any, name: str, fallback: int) -> Any:
    """先按版式名找、找不到再按索引——默认母版的版式名会随 python-pptx 版本漂。"""
    want = name.lower()
    for lay in prs.slide_layouts:
        if (lay.name or "").strip().lower() == want:
            return lay
    try:
        return prs.slide_layouts[fallback]
    except (IndexError, KeyError):
        return prs.slide_layouts[0]


def _ph(slide: Any, idx: int):
    for ph in slide.placeholders:
        if ph.placeholder_format.idx == idx:
            return ph
    return None


def _style(run: Any, size: float, *, bold: bool = False,
           color: tuple[int, int, int] = INK, font: str = FONT_ZH) -> None:
    from pptx.dml.color import RGBColor
    from pptx.oxml.ns import qn
    from pptx.util import Pt

    run.font.size = Pt(round(size, 1))
    run.font.bold = bold
    run.font.color.rgb = RGBColor(*color)
    run.font.name = font
    rPr = run._r.get_or_add_rPr()
    latin = rPr.find(qn("a:latin"))
    if latin is None:
        return
    for tag in ("a:cs", "a:ea"):        # 逆序插入，最终顺序即 schema 要求的 latin→ea→cs
        el = rPr.makeelement(qn(tag), {})
        el.set("typeface", font)
        latin.addnext(el)


def _para(tf: Any, text: str, size: float, *, bold=False, color=INK, level: int = 0,
          first: bool = False, space_before: float | None = 8.0):
    from pptx.util import Pt

    p = tf.paragraphs[0] if (first or not tf.paragraphs[0].runs) else tf.add_paragraph()
    p.level = max(0, min(4, int(level)))
    if space_before is not None and p is not tf.paragraphs[0]:
        p.space_before = Pt(space_before)
    run = p.add_run()
    run.text = text
    _style(run, size, bold=bold, color=color)
    return p


def _fill(tf: Any, items: list[dict[str, Any]], *, size: float | None = None,
          color=INK, bullet: bool = True) -> float:
    """写要点列表：自动分级缩进 + 按内容量选字号，越挤字越小但有下限。"""
    from pptx.enum.text import MSO_AUTO_SIZE
    from pptx.util import Inches, Pt

    tf.word_wrap = True
    try:
        tf.auto_size = MSO_AUTO_SIZE.TEXT_TO_FIT_SHAPE
    except Exception:
        pass
    n = max(1, len(items))
    avg = sum(len(b["text"]) for b in items) / n
    px = size or max(14.0, min(22.0, 30.0 - n * 1.6 - max(0.0, avg - 20.0) * 0.22))
    for i, b in enumerate(items):
        lead = ("•  " if not b["level"] else "–  ") if bullet else ""
        _para(tf, lead + b["text"], px if not b["level"] else max(12.5, px - 1.5),
              color=color, level=b["level"], first=(i == 0),
              space_before=None if i == 0 else 9.0)
    tf.margin_left = Inches(0.04)
    tf.margin_right = Inches(0.3)
    tf.margin_top = Pt(4)
    return px


def _body_box(slide: Any, prs: Any, *, top: float = 1.7, bottom: float = 1.0) -> Any:
    """正文用显式文本框，不复用版式里的 Content Placeholder。

    默认母版的正文占位符自带项目符号模板和主版字号，改一处就要跟版式打架；换成显式
    文本框后，字号、缩进、颜色全在本模块说清楚，PowerPoint 与 WPS 看到的尺寸才一致。
    文本框本身仍是可单独编辑的形状，不影响「完全可编辑」这条要求。
    """
    from pptx.util import Inches

    box = slide.shapes.add_textbox(Inches(0.66), Inches(top),
                                   prs.slide_width - Inches(1.32),
                                   prs.slide_height - Inches(top + bottom))
    box.name = "正文要点"
    box.text_frame.word_wrap = True
    return box.text_frame


def _accent(slide: Any, prs: Any) -> None:
    from pptx.dml.color import RGBColor
    from pptx.enum.shapes import MSO_SHAPE
    from pptx.util import Emu, Pt

    bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Emu(0), Emu(0), prs.slide_width, Pt(6))
    bar.name = "装饰色条"
    bar.fill.solid()
    bar.fill.fore_color.rgb = RGBColor(*NAVY)
    bar.line.fill.background()
    bar.shadow.inherit = False


def _footer(slide: Any, prs: Any, text: str) -> None:
    from pptx.util import Inches

    box = slide.shapes.add_textbox(Inches(0.66), prs.slide_height - Inches(0.62),
                                   Inches(11.6), Inches(0.34))
    box.name = "页脚"
    box.text_frame.word_wrap = False
    _para(box.text_frame, text, 10.5, color=GRAY, first=True, space_before=None)


def _drop_empty(slide: Any, keep: tuple[int, ...] = ()) -> None:
    """没填内容的占位符会在 PowerPoint 里显示成「单击此处添加文本」，删掉才干净。"""
    for ph in list(slide.placeholders):
        if ph.placeholder_format.idx in keep:
            continue
        if not (ph.has_text_frame and ph.text_frame.text.strip()):
            ph._element.getparent().remove(ph._element)


def _title(slide: Any, text: str, size: float) -> None:
    ph = _ph(slide, 0)
    if ph is None or not text:
        return
    ph.text_frame.word_wrap = True
    _para(ph.text_frame, text, size, bold=True, color=NAVY, first=True, space_before=None)


def build_pptx_from_outline(outline: list[dict], output_path: str, *,
                            meta: dict | None = None) -> dict:
    """逐页渲染并落盘，返回 {"pages","bytes","warnings","verify"}。写坏会抛异常，不静默。

    `meta` 只影响页脚与文档属性（论文标题、作者），不参与版式决策。
    """
    from pptx import Presentation
    from pptx.util import Inches

    if not outline:
        raise ValueError("大纲为空，无法生成 PPT")
    meta = meta or {}
    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)
    lay = {k: _pick(prs, k, i) for k, i in (("Title Slide", 0), ("Title and Content", 1),
                                            ("Section Header", 2), ("Title Only", 5),
                                            ("Blank", 6))}
    deck = _text(meta.get("title"), 60) or _text(
        next((p.get("title") for p in outline if p.get("page_type") == "cover"), ""), 60)
    warnings: list[str] = []

    for num, page in enumerate(outline, start=1):
        kind = page.get("page_type") if page.get("page_type") in PAGE_TYPES else "content"
        title = _text(page.get("title"), MAX_TITLE_CHARS) or "（未命名页）"
        items = _bullets(page.get("bullet_points"), limit=BULLETS_PER_PAGE * 2)
        if kind == "cover":
            slide = prs.slides.add_slide(lay["Title Slide"])
            _title(slide, title, 34)
            sub = _ph(slide, 1)
            if sub is not None and items:
                _fill(sub.text_frame, items, size=15, color=GRAY, bullet=False)
            _drop_empty(slide, (0, 1))
        elif kind == "toc":
            slide = prs.slides.add_slide(lay["Title and Content"])
            _title(slide, title or "目录", 28)
            entries = items or _bullets(_toc_from(outline), limit=8)
            _fill(_body_box(slide, prs, top=1.85, bottom=1.2), entries, size=19, bullet=False)
            _accent(slide, prs)
            _drop_empty(slide, (0,))
        elif kind == "section":
            slide = prs.slides.add_slide(lay["Section Header"])
            _title(slide, title, 32)
            _accent(slide, prs)
            _drop_empty(slide, (0,))
        elif kind == "end":
            slide = prs.slides.add_slide(lay["Title Only"])
            _title(slide, title, 32)
            if items:
                _fill(_body_box(slide, prs, top=3.7, bottom=1.1), items, size=15, color=GRAY)
            _accent(slide, prs)
            _drop_empty(slide, (0,))
        else:
            slide = prs.slides.add_slide(lay["Title and Content"])
            _title(slide, title, 28)
            if items:
                _fill(_body_box(slide, prs), items)
            else:
                _fill(_body_box(slide, prs),
                      [{"text": "本页要点见备注栏（原文该节信息不足）", "level": 0}],
                      size=17, color=GRAY)
                warnings.append(f"第 {num} 页没有可用要点")
            _accent(slide, prs)
            _footer(slide, prs, f"{deck} · 第 {num}/{len(outline)} 页" if deck
                    else f"第 {num}/{len(outline)} 页")
            _drop_empty(slide, (0,))
        notes = _text(page.get("speaker_notes"), MAX_NOTES_CHARS)
        if notes:
            slide.notes_slide.notes_text_frame.text = notes
        else:
            warnings.append(f"第 {num} 页没有备注讲稿")

    cp = prs.core_properties
    cp.title = deck or "文献组会汇报"
    cp.author = _text(meta.get("authors"), 200) or "文献导读自动生成"
    cp.subject = "组会汇报幻灯片（内容依据文献原文节选）"
    cp.comments = ("由 backend/app/ppt_generator.py（python-pptx）生成。要点均取自文献原文节选，"
                   "标注「原文未提及」处表示节选里没有对应信息；数值与图表请以原文为准。")
    cp.category = "literature-deck"

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".part")
    prs.save(str(tmp))
    os.replace(tmp, out)
    verify = verify_pptx(out, expect_pages=len(outline))
    if not verify["ok"]:
        raise ValueError("生成的 PPTX 自检未通过：" + "；".join(verify["problems"][:3]))
    return {"pages": len(outline), "bytes": out.stat().st_size,
            "warnings": warnings[:8], "verify": verify}


def _toc_from(outline: list[dict]) -> list[str]:
    seen: list[str] = []
    for p in outline:
        if p.get("page_type") == "section":
            t = _text(p.get("title"), 60).lstrip("0123456789.、 ").replace("、", "　")
            if t and t not in seen:
                seen.append(t)
    if not seen:
        seen = ["研究背景", "方法与实现", "实验结果", "结论"]
    return seen[:8]


_EA_RE = re.compile(rb'<a:ea[^>]*typeface="([^"]+)"')


def verify_pptx(path: str | Path, *, expect_pages: int = 0) -> dict:
    """反读刚写出的文件：zip 完整性、页数、每页是否含可编辑文字、备注是否落位。

    这是「能在 PowerPoint / WPS 里打开」这条要求里可自动化的那一半；另一半（渲染观感）
    只能在真机上肉眼验，服务端判据到此为止——但绝不能省，省了就等于没验。
    `ea_font` 盯的是另一半里最容易静默失败的那件：中文字体只写进 a:latin 时 PowerPoint
    照样能打开，但正文会全部回退成宋体——文件"没问题"、看着全不对，且日志零异常。
    """
    p = Path(path)
    out: dict[str, Any] = {"ok": False, "pages": 0, "with_notes": 0, "text_shapes": 0,
                           "ea_font": "", "problems": []}
    try:
        with zipfile.ZipFile(p) as zf:
            bad = zf.testzip()
            if bad:
                out["problems"].append(f"zip 内部条目损坏：{bad}")
                return out
            if "[Content_Types].xml" not in zf.namelist():
                out["problems"].append("缺少 [Content_Types].xml，不是合法 OOXML 包")
                return out
            for n in [x for x in zf.namelist() if x.startswith("ppt/slides/slide")][:8]:
                m = _EA_RE.search(zf.read(n))
                if m:
                    out["ea_font"] = m.group(1).decode("utf-8", "replace")
                    break
            if not out["ea_font"]:
                out["problems"].append("没有任何 a:ea 中文字体声明，PowerPoint 会把正文回退成默认字体")
    except (zipfile.BadZipFile, OSError) as exc:
        out["problems"].append(f"文件无法作为 pptx 打开：{type(exc).__name__}: {exc}")
        return out
    try:
        from pptx import Presentation

        prs = Presentation(str(p))
    except Exception as exc:
        out["problems"].append(f"python-pptx 反读失败：{type(exc).__name__}: {exc}")
        return out
    for i, slide in enumerate(prs.slides, start=1):
        texts = 0
        for shp in slide.shapes:
            if getattr(shp, "has_text_frame", False) and shp.text_frame.text.strip():
                texts += 1
            out["text_shapes"] += 1
        if not texts:
            out["problems"].append(f"第 {i} 页没有任何含文字的文本框")
        try:
            if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
                out["with_notes"] += 1
        except Exception:
            pass
    out["pages"] = len(prs.slides)
    if expect_pages and out["pages"] != expect_pages:
        out["problems"].append(f"页数不符：写入 {expect_pages} 页，读出 {out['pages']} 页")
    out["ok"] = not out["problems"]
    return out
