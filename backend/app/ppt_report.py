"""汇报 PPT：借鉴 nature-paper2ppt 流程（Apache-2.0，Yuan1z0825/nature-skills）。

结论式标题、每页 2-3 短要点、解释进讲者备注；版式随图走
（figure-dominant 大图+窄解读栏 / claim-led / process 链图轮换）；
公式 mathtext 渲染成图；生成后 audit 自查（页数/媒体/备注/越界/文字预算）。
python-pptx 缺失时回退纯标准库 OOXML（旧实现保留在 _legacy_build）。
"""
import io
import re
import zipfile

# 复用旧解析（围栏剥离/小节/公式抽取逻辑不变）
from . import lit_logic, ppt_engines
from .ppt_legacy import (  # noqa: F401
    _unwrap_outer_markdown_fence, build_pptx as _legacy_build,
    extract_formulas, parse_sections)

_BG, _ACCENT, _INK, _MUTED = "0F2A43", "2E7D5B", "1F2937", "6B7280"
_FONT = "Microsoft YaHei"


def _shorten(text: str, limit: int = 42) -> str:
    text = re.sub(r"\s+", " ", text).strip()
    return text if len(text) <= limit else text[:limit - 1] + "…"


def _sanitize_mathtext(formula: str) -> str:
    """把常见 LaTeX 转成 matplotlib mathtext 能渲染的形式。"""
    s = (formula or "").strip().strip("$").strip()
    s = re.sub(r"\\\\(?=[A-Za-z])", r"\\", s)  # 双反斜杠命令折叠
    s = re.sub(r"\\begin\{(?:aligned|align\*?|equation\*?|split)\}", "", s)
    s = re.sub(r"\\end\{(?:aligned|align\*?|equation\*?|split)\}", "", s)
    s = s.replace("\\\\", r"\quad ").replace("&", " ")
    s = re.sub(r"\\[dt]frac", r"\\frac", s)
    s = re.sub(r"\\(?:operatorname|text|textbf|textit)\{([^{}]*)\}",
               lambda m: r"\mathrm{" + m.group(1).replace(" ", r"\ ") + "}", s)
    s = re.sub(r"\\(?:left|right|big|Big|bigg|Bigg)(?=[()\[\]{}|.])", "", s)
    s = s.replace(r"\dfrac", r"\frac").replace(r"\limits", "")
    for uni, cmd in (("Φ", r"\Phi"), ("φ", r"\phi"), ("λ", r"\lambda"),
                     ("μ", r"\mu"), ("†", r"^{\dagger}"), ("≈", r"\approx"),
                     ("≤", r"\leq"), ("≥", r"\geq"), ("×", r"\times"),
                     ("·", r"\cdot"), ("∞", r"\infty"), ("∂", r"\partial"),
                     ("→", r"\rightarrow"), ("∝", r"\propto")):
        s = s.replace(uni, cmd)
    return re.sub(r"\s+", " ", s).strip()


def _formula_png(formula: str) -> bytes | None:
    """LaTeX 公式 → mathtext 渲染 PNG；失败返回 None（页面退回可读文本）。"""
    try:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        fig = plt.figure(figsize=(12, 2.2))
        fig.text(0.5, 0.5, f"${_sanitize_mathtext(formula)}$",
                 fontsize=30, ha="center", va="center", color="#0F2A43")
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=220, bbox_inches="tight",
                    pad_inches=0.12, transparent=True)
        plt.close(fig)
        return buf.getvalue()
    except Exception:
        return None


def _fit_picture(slide, data: bytes, x, y, w, h):
    """按原始宽高比把图片放进框内居中，绝不拉伸变形（公式乱码主因）。"""
    from pptx.util import Inches
    try:
        from PIL import Image
        iw, ih = Image.open(io.BytesIO(data)).size
    except Exception:
        iw, ih = 16, 9
    scale = min(w / iw, h / ih)
    pw, ph = iw * scale, ih * scale
    return slide.shapes.add_picture(
        io.BytesIO(data), Inches(x + (w - pw) / 2), Inches(y + (h - ph) / 2),
        width=Inches(pw), height=Inches(ph))


def audit_pptx(data: bytes) -> dict:
    """生成后审计：重开查页数/媒体/备注/越界/单页文字预算。"""
    issues = []
    try:
        from pptx import Presentation
        prs = Presentation(io.BytesIO(data))
    except Exception as exc:
        return {"ok": False, "slides": 0, "media": 0, "notes": 0,
                "issues": [{"level": "high", "msg": f"PPTX 无法重开: {exc}"}]}
    W, H = prs.slide_width, prs.slide_height
    notes = 0
    for i, slide in enumerate(prs.slides, 1):
        chars = 0
        for shape in slide.shapes:
            if shape.left is not None and (
                    shape.left < 0 or shape.top < 0
                    or shape.left + (shape.width or 0) > W + 9144
                    or shape.top + (shape.height or 0) > H + 9144):
                issues.append({"level": "medium",
                               "msg": f"第{i}页形状越界: {shape.shape_type}"})
            if shape.has_text_frame:
                chars += len(shape.text_frame.text)
                if re.search(r"\$\$|\\[A-Za-z]{2,}", shape.text_frame.text):
                    issues.append({"level": "high",
                                   "msg": f"第{i}页残留裸 LaTeX（公式乱码）"})
        if chars > 950:
            issues.append({"level": "medium",
                           "msg": f"第{i}页文字 {chars} 字超预算，宜拆页"})
        if slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip():
            notes += 1
    media = len([n for n in zipfile.ZipFile(io.BytesIO(data)).namelist()
                 if n.startswith("ppt/media/")])
    if len(prs.slides.__iter__.__self__._sldIdLst) < 3:
        issues.append({"level": "high", "msg": "页数过少"})
    return {"ok": not any(i["level"] == "high" for i in issues),
            "slides": len(prs.slides._sldIdLst), "media": media,
            "notes": notes, "issues": issues}


def build_slide_spec(markdown, subtitle="", images=None):
    title, sections, chain = parse_sections(markdown)
    return ppt_engines.spec_json(title, subtitle, sections, chain,
                                 extract_formulas(markdown), images)


def build_marp_markdown(markdown, subtitle=""):
    title, sections, chain = parse_sections(markdown)
    return ppt_engines.marp_markdown(title, subtitle, sections, chain,
                                     extract_formulas(markdown))


def _add_transition(slide):
    """ppt-master 式原生转场：淡入（OOXML p:transition）。"""
    from pptx.oxml.ns import qn
    from lxml import etree
    el = etree.SubElement(slide._element, qn("p:transition"))
    el.set("spd", "med")
    etree.SubElement(el, qn("p:fade"))


def build_pptx(markdown: str, subtitle: str = "",
               images: list[dict] | None = None) -> bytes:
    data, _audit = build_pptx_with_audit(markdown, subtitle, images)
    return data


def build_pptx_with_audit(markdown, subtitle="", images=None):
    try:
        from pptx import Presentation
        from pptx.dml.color import RGBColor
        from pptx.enum.shapes import MSO_SHAPE
        from pptx.enum.text import PP_ALIGN
        from pptx.util import Inches, Pt
    except ImportError:
        data = _legacy_build(markdown, subtitle, images)
        return data, {"ok": True, "slides": 0, "media": 0, "notes": 0,
                      "issues": [{"level": "low",
                                  "msg": "python-pptx 未装，回退旧 OOXML"}]}

    title, sections, chain = parse_sections(markdown)
    formulas = extract_formulas(markdown)
    _design = ppt_engines.design_spec(title, sections)
    _pal = _design["palette"]
    figs = [im for im in (images or [])
            if im.get("data") and im.get("ext") in ("png", "jpg", "jpeg")][:6]
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.33), Inches(7.5)
    blank = prs.slide_layouts[6]
    C = lambda h: RGBColor.from_string(h)

    def bg(slide, color):
        fill = slide.background.fill
        fill.solid()
        fill.fore_color.rgb = C(color)

    def box(slide, x, y, w, h, text, size, color=_INK, bold=False,
            align=PP_ALIGN.LEFT):
        tb = slide.shapes.add_textbox(Inches(x), Inches(y), Inches(w), Inches(h))
        tf = tb.text_frame
        tf.word_wrap = True
        for j, line in enumerate(text.split("\n")):
            p = tf.paragraphs[0] if j == 0 else tf.add_paragraph()
            p.alignment = align
            p.space_after = Pt(10)
            run = p.add_run()
            run.text = line
            run.font.size, run.font.bold = Pt(size), bold
            run.font.name = _FONT
            run.font.color.rgb = C(color)
        return tb

    def notes(slide, text):
        slide.notes_slide.notes_text_frame.text = text

    def header(slide, text, kicker=""):
        bg(slide, "FFFFFF")
        box(slide, 0.7, 0.35, 11.9, 0.9, text, 30, _BG, True)
        bar = slide.shapes.add_shape(MSO_SHAPE.RECTANGLE, Inches(0.7),
                                     Inches(1.25), Inches(1.2), Inches(0.06))
        bar.fill.solid(); bar.fill.fore_color.rgb = C(_ACCENT)
        bar.line.fill.background()
        if kicker:
            box(slide, 10.6, 0.45, 2.0, 0.4, kicker, 12, _MUTED,
                align=PP_ALIGN.RIGHT)
        box(slide, 0.7, 7.05, 11.9, 0.3,
            "科研助手 · 文献讲解自动生成，请核对原文", 10, _MUTED)

    # 封面
    s = prs.slides.add_slide(blank); bg(s, _BG)
    box(s, 0.9, 2.2, 11.5, 1.8, title, 40, "FFFFFF", True)
    box(s, 0.9, 4.3, 11.5, 0.8, subtitle or "文献讲解 · 组会汇报", 20, "C7D8E8")
    notes(s, f"开场：这篇文献讲《{title}》。先用一句话说清它解决什么问题，"
             "再按 问题→方法→证据→结论 展开，图都是原文证据。")

    # 论证链地图页：节点与正文章节同名同序，箭头带因果词（不是装饰）
    stage_secs = [(lit_logic.stage_of(n), n) for n, _ in sections
                  if lit_logic.stage_of(n)]
    chain_nodes = [st for st, _n in stage_secs] or chain[:9]
    arrows = {a: c for a, _q, c in lit_logic.STAGES}
    if len(chain_nodes) >= 2:
        s = prs.slides.add_slide(blank)
        header(s, "论证链地图：这篇论文如何一步步推出结论", "逻辑")
        for i, label in enumerate(chain_nodes[:9]):
            row, col = divmod(i, 3)
            if row % 2:
                col = 2 - col
            x, y = 0.7 + col * 4.25, 1.75 + row * 1.72
            chip = s.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE,
                                      Inches(x), Inches(y),
                                      Inches(3.55), Inches(0.95))
            chip.fill.solid()
            chip.fill.fore_color.rgb = C(_ACCENT if i in (0, len(chain_nodes) - 1) else _BG)
            chip.line.fill.background()
            tf = chip.text_frame; tf.word_wrap = True
            par = tf.paragraphs[0]; par.alignment = PP_ALIGN.CENTER
            r = par.add_run(); r.text = f"{i + 1}. {label}"
            r.font.size, r.font.bold, r.font.name = Pt(19), True, _FONT
            r.font.color.rgb = C("FFFFFF")
            if i < len(chain_nodes) - 1:
                cause = arrows.get(label, "推出下一步")
                nrow, ncol = divmod(i + 1, 3)
                if nrow % 2:
                    ncol = 2 - ncol
                nx, ny = 0.7 + ncol * 4.25, 1.75 + nrow * 1.72
                if ny == y:
                    ar = s.shapes.add_shape(
                        MSO_SHAPE.RIGHT_ARROW if nx > x else MSO_SHAPE.LEFT_ARROW,
                        Inches(min(x, nx) + 3.55), Inches(y + 0.38),
                        Inches(0.7), Inches(0.2))
                    box(s, min(x, nx) + 3.35, y - 0.32, 1.1, 0.3, cause,
                        10, _ACCENT, True, PP_ALIGN.CENTER)
                else:
                    ar = s.shapes.add_shape(MSO_SHAPE.DOWN_ARROW,
                                            Inches(x + 1.65), Inches(y + 0.95),
                                            Inches(0.25), Inches(0.72))
                    box(s, x + 1.95, y + 1.05, 1.6, 0.3, cause, 10, _ACCENT, True)
                ar.fill.solid(); ar.fill.fore_color.rgb = C(_ACCENT)
                ar.line.fill.background()
        notes(s, "论证链：" + " → ".join(chain_nodes)
              + "。每一步先讲承接句：为什么需要这一步、推出什么。")

    fig_i = 0
    for sec_idx, (name, items) in enumerate(sections):
        if "逻辑图" in name:
            continue
        # 信息丰富版：每页 4 张编号卡，完整解释上页（不再只放短句）
        for i in range(0, len(items), 4):
            chunk = items[i:i + 4]
            s = prs.slides.add_slide(blank)
            header(s, name + ("（续）" if i else ""), lit_logic.stage_of(name) or "讲解")
            for ci, b in enumerate(chunk):
                col, row = ci % 2, ci // 2
                x, y = 0.7 + col * 6.05, 1.65 + row * 2.55
                card = s.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE,
                                          Inches(x), Inches(y),
                                          Inches(5.85), Inches(2.3))
                card.fill.solid()
                card.fill.fore_color.rgb = C("EEF4F1" if ci % 2 == 0 else "F3F6FA")
                card.line.color.rgb = C(_pal["accent"])
                box(s, x + 0.25, y + 0.15, 0.75, 0.45, f"{i + ci + 1:02d}",
                    20, _ACCENT, True)
                box(s, x + 0.95, y + 0.18, 4.65, 1.95,
                    _shorten(b, 190), 17 if len(b) > 105 else 19)
            notes(s, "讲者备注（完整解释）：\n" + "\n".join(f"- {b}" for b in chunk)
                  + "\n讲法：先说结论，再用生活类比解释术语，最后指回原文证据。")
        # figure-dominant：大图保比例 + 本节要点解读栏，来源贴图
        if fig_i < len(figs) and any(
                k in name for k in ("方法", "证据", "结果", "原理")):
            im = figs[fig_i]; fig_i += 1
            s = prs.slides.add_slide(blank)
            header(s, f"原文证据图 {fig_i}：对照本节结论看", "证据")
            _fit_picture(s, im["data"], 0.5, 1.55, 8.7, 5.25)
            cap = im.get("caption") or "文献原图，请对照原文图注理解"
            ev_items = [b for n, it in sections
                        if lit_logic.stage_of(n) == "证据对应" for b in it]
            lab = (im.get("label") or "").replace(" ", "")
            matched = [b for b in ev_items
                       if lab and lab.lower() in b.replace(" ", "").lower()]
            side = "证据→结论\n" + "\n".join(
                f"• {_shorten(b, 150)}" for b in (matched or items[:2]))
            side += "\n\n怎么看：坐标轴/图例 → 趋势或分组 → 对回结论\n\n" + _shorten(cap, 130)
            box(s, 9.45, 1.6, 3.25, 5.2, side, 14, _INK)
            notes(s, f"来源：{cap}。讲解时逐项指认面板、坐标轴、图例，"
                     "说明这张图支撑哪条结论；不要把图当装饰。")
    while fig_i < len(figs):
        im = figs[fig_i]; fig_i += 1
        s = prs.slides.add_slide(blank)
        header(s, f"原文证据图 {fig_i}", "证据")
        _fit_picture(s, im["data"], 0.9, 1.5, 11.5, 5.15)
        cap = im.get("caption") or "文献原图"
        box(s, 0.9, 6.75, 11.5, 0.35, _shorten(cap, 110), 12, _MUTED)
        notes(s, f"来源：{cap}")

    if formulas:
        from .ppt_legacy import latex_to_text
        explain = [b for n, it in sections if "公式" in n for b in it if len(b) > 14]
        for fi, f in enumerate(formulas[:4]):
            s = prs.slides.add_slide(blank)
            header(s, f"关键公式 {fi + 1}：先看懂每个符号", "公式")
            panel = s.shapes.add_shape(MSO_SHAPE.ROUNDED_RECTANGLE,
                                       Inches(0.9), Inches(1.65),
                                       Inches(11.5), Inches(1.9))
            panel.fill.solid(); panel.fill.fore_color.rgb = C("F3F6FA")
            panel.line.color.rgb = C(_pal["accent"])
            png = _formula_png(f)
            if png:
                _fit_picture(s, png, 1.2, 1.8, 10.9, 1.6)
            else:
                box(s, 1.2, 2.15, 10.9, 1.0, latex_to_text("$" + f + "$"),
                    28, _BG, True, PP_ALIGN.CENTER)
            chunk = explain[fi * 3:(fi + 1) * 3] or explain[:3]
            body = "\n".join(f"• {_shorten(b, 170)}" for b in chunk) or \
                "• 先认左边被求的量，再看右边每一项的来源\n• 参数变大/变小时，观察结果往哪边走"
            box(s, 1.0, 3.9, 11.3, 2.8, "符号与直觉\n" + body, 19)
            notes(s, f"公式原文（LaTeX）：{f}\n讲法：逐个符号解释代表什么，"
                     "再说公式的直觉含义与参数变化方向。")

    # 证据—结论对应表（原生表格，可编辑）；无对应条目则不生成填充页
    ev_rows = []
    for n, it in sections:
        if lit_logic.stage_of(n) != "证据对应":
            continue
        for b in it:
            if "→" in b and "承接" not in b:
                left, right = b.split("→", 1)
                ev_rows.append((_shorten(left, 42), _shorten(right, 90)))
    if ev_rows:
        s = prs.slides.add_slide(blank)
        header(s, "证据—结论对应表：每条结论由什么支撑", "证据")
        rows = ev_rows[:7]
        tbl_shape = s.shapes.add_table(len(rows) + 1, 2, Inches(0.8),
                                       Inches(1.7), Inches(11.7), Inches(4.9))
        tbl = tbl_shape.table
        tbl.columns[0].width, tbl.columns[1].width = Inches(4.2), Inches(7.5)
        for j, htxt in enumerate(("证据（图/表/公式·页码）", "支撑的结论")):
            tbl.cell(0, j).text = htxt
        for i, (a, b) in enumerate(rows, 1):
            tbl.cell(i, 0).text, tbl.cell(i, 1).text = a, b
        notes(s, "逐行核对：证据是否真的能支撑结论；无证据的结论已在正文标注。")

    s = prs.slides.add_slide(blank)
    header(s, "讨论", "讨论")
    box(s, 0.9, 1.9, 11.5, 4.0,
        "• 这项工作对我们的课题有什么启发？\n• 方法与结论中哪些需要进一步验证？\n"
        "• 下一步可以借鉴或改进的点是什么？", 24)
    notes(s, "收尾：复述一句话结论，抛出讨论问题，邀请听众质疑证据强度。")

    for slide in prs.slides:
        _add_transition(slide)
    buf = io.BytesIO(); prs.save(buf)
    data = buf.getvalue()
    audit = audit_pptx(data)
    audit["design"] = _design
    audit["evaluation"] = ppt_engines.evaluate_design(audit, _design)
    audit["engines"] = ppt_engines.ENGINES
    audit["logic"] = lit_logic.audit_logic(markdown)
    return data, audit
