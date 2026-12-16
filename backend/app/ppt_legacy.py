"""汇报 PPT（.pptx）生成：纯标准库写 OOXML，不引入 python-pptx 依赖。

输入是文献讲解 / 深度分析的 Markdown，输出 16:9 幻灯片：
标题页 → 每节一页（要点过多自动拆页）→ 逻辑图页（Mermaid 节点链）→ 讨论页。
只做文本排版，不编造内容：幻灯片文字全部来自输入 Markdown。
"""
import re
import zipfile
from io import BytesIO
from xml.sax.saxutils import escape

EMU_W, EMU_H = 12192000, 6858000  # 13.33 x 7.5 inch (16:9)
_BG = "0F2A43"
_ACCENT = "2E7D5B"
_INK = "1F2937"
_MUTED = "6B7280"


_GREEK = {
    "alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ",
    "epsilon": "ε", "zeta": "ζ", "eta": "η", "theta": "θ",
    "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ", "pi": "π",
    "rho": "ρ", "sigma": "σ", "tau": "τ", "phi": "φ", "chi": "χ",
    "psi": "ψ", "omega": "ω", "Gamma": "Γ", "Delta": "Δ",
    "Theta": "Θ", "Lambda": "Λ", "Xi": "Ξ", "Pi": "Π", "Sigma": "Σ",
    "Phi": "Φ", "Psi": "Ψ", "Omega": "Ω", "dagger": "†",
    "supset": "⊃", "approx": "≈", "simeq": "≃", "leq": "≤",
    "geq": "≥", "neq": "≠", "times": "×", "cdot": "·",
    "infty": "∞", "partial": "∂", "nabla": "∇", "sum": "Σ",
    "prod": "Π", "int": "∫", "rightarrow": "→", "to": "→",
    "leftarrow": "←", "Rightarrow": "⇒", "propto": "∝",
    "sim": "∼", "pm": "±", "mp": "∓", "ell": "ℓ",
}
_SUB = str.maketrans("0123456789+-=()aehijklmnoprstuvx",
                     "₀₁₂₃₄₅₆₇₈₉₊₋₌₍₎ₐₑₕᵢⱼₖₗₘₙₒₚᵣₛₜᵤᵥₓ")
_SUP = str.maketrans("0123456789+-=()in",
                     "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁼⁽⁾ⁱⁿ")


def latex_to_text(text: str) -> str:
    """把正文里的 LaTeX 转成可读 Unicode，杜绝页面出现 $$/\\Phi 乱码。

    块公式 $$...$$ 本身由公式页渲染成图，正文只保留其前后的解释文字；
    行内 $...$ 转符号（如 $\\lambda_{13}$ → λ₁₃）。
    """
    text = re.sub(r"\$\$.+?\$\$", " ", text or "", flags=re.S)

    def _inline(m):
        s = m.group(1)
        s = re.sub(r"\\(?:d?frac|tfrac)\{([^{}]+)\}\{([^{}]+)\}",
                   r"(\1)/(\2)", s)
        s = re.sub(r"\\(?:mathrm|text|operatorname)\{([^{}]*)\}", r"\1", s)
        s = re.sub(r"\\([A-Za-z]+)",
                   lambda mm: _GREEK.get(mm.group(1), mm.group(1)), s)
        s = re.sub(r"_\{([^{}]+)\}",
                   lambda mm: mm.group(1).translate(_SUB)
                   if all(c in "0123456789+-=()aehijklmnoprstuvx"
                          for c in mm.group(1)) else "_" + mm.group(1), s)
        s = re.sub(r"\^\{([^{}]+)\}",
                   lambda mm: mm.group(1).translate(_SUP)
                   if all(c in "0123456789+-=()in" for c in mm.group(1))
                   else "^" + mm.group(1), s)
        s = re.sub(r"_([0-9A-Za-z])", lambda mm: mm.group(1).translate(_SUB), s)
        s = re.sub(r"\^([0-9A-Za-z])", lambda mm: mm.group(1).translate(_SUP), s)
        return s.replace("{", "").replace("}", "").replace("\\", "")

    text = re.sub(r"\$([^$\n]+)\$", _inline, text)
    # 残留的裸命令（如未加 $ 的 \Phi）同样转符号
    text = re.sub(r"\\([A-Za-z]+)",
                  lambda mm: _GREEK.get(mm.group(1), mm.group(1)), text)
    return re.sub(r"\s+", " ", text).strip()


def _clean(text: str) -> str:
    text = latex_to_text(text)
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = text.replace("**", "").replace("__", "")
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    return text.strip(" -*#\t：:")


def _unwrap_outer_markdown_fence(markdown: str) -> str:
    """剥掉整篇外层的 ```markdown / ```md 围栏。

    模型常把整份讲解包进一个 markdown 代码块；不剥的话解析器会把正文
    当代码跳过，PPT 只剩空标题页，内层 mermaid 围栏还会把开关状态搅乱。
    只剥首尾两行，内层 mermaid 等围栏原样保留。
    """
    lines = (markdown or "").splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    if len(lines) < 2:
        return markdown or ""
    if not re.match(r"^(?:`{3,}|~{3,})\s*(?:markdown|md)\s*$",
                    lines[0].strip(), re.IGNORECASE):
        return markdown or ""
    if re.match(r"^(?:`{3,}|~{3,})\s*$", lines[-1].strip()):
        lines = lines[1:-1]
    else:
        # 外层围栏未闭合（输出被截断）：只剥开头，正文照常解析
        lines = lines[1:]
    return "\n".join(lines)


def parse_sections(markdown: str) -> tuple[str, list[tuple[str, list[str]]], list[str]]:
    """拆 Markdown 为 (标题, [(小节, 要点)], 逻辑图节点链)。"""
    markdown = _unwrap_outer_markdown_fence(markdown)
    title = "文献汇报"
    sections: list[tuple[str, list[str]]] = []
    chain: list[str] = []
    cur_title, cur_items = "要点", []
    in_fence, fence_lang = False, ""

    def flush():
        nonlocal cur_items
        items = [i for i in cur_items if i]
        if items:
            sections.append((cur_title, items))
        cur_items = []

    for raw in (markdown or "").splitlines():
        line = raw.strip()
        fence = re.match(r"^```([A-Za-z0-9_-]*)", line)
        if fence:
            if in_fence:
                in_fence, fence_lang = False, ""
            else:
                in_fence, fence_lang = True, fence.group(1).lower()
            continue
        if in_fence:
            if fence_lang == "mermaid":
                for label in re.findall(r'[\[({]"?([^"\])}]{2,30})"?[\])}]', line):
                    label = _clean(label)
                    if label and label not in chain:
                        chain.append(label)
            continue
        if not line:
            continue
        h1 = re.match(r"^#\s+(.+)$", line)
        h2 = re.match(r"^#{2,3}\s+(.+)$", line)
        if h1 and title == "文献汇报":
            title = _clean(h1.group(1))[:60] or title
            continue
        if h2:
            flush()
            cur_title = _clean(h2.group(1))[:40] or "要点"
            continue
        item = re.sub(r"^(?:[-*+]|\d+[.、)])\s*", "", line)
        item = _clean(item)
        if item:
            # 长段落按句拆但保留完整解释（页面信息量优先，不再截成短句）
            parts = re.split(r"(?<=[。；;])", item) if len(item) > 240 else [item]
            cur_items.extend(p.strip()[:260] for p in parts if p.strip())
    flush()
    return title, sections[:16], chain[:12]


def _slide_xml(title: str, bullets: list[str], *, cover: bool = False,
               subtitle: str = "") -> str:
    def txbox(x, y, w, h, paras, size, color, bold=False):
        ps = "".join(
            f'<a:p><a:pPr><a:lnSpc><a:spcPct val="130000"/></a:lnSpc></a:pPr>'
            f'<a:r><a:rPr lang="zh-CN" sz="{size}" b="{1 if bold else 0}">'
            f'<a:solidFill><a:srgbClr val="{color}"/></a:solidFill>'
            f'<a:latin typeface="Microsoft YaHei"/><a:ea typeface="Microsoft YaHei"/>'
            f'</a:rPr><a:t>{escape(p)}</a:t></a:r></a:p>' for p in paras)
        return (f'<p:sp><p:nvSpPr><p:cNvPr id="{abs(hash((x, y, title))) % 90000 + 2}" '
                f'name="TextBox"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
                f'<p:spPr><a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{w}" cy="{h}"/></a:xfrm>'
                f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
                f'<p:txBody><a:bodyPr wrap="square"><a:normAutofit/></a:bodyPr>'
                f'<a:lstStyle/>{ps}</p:txBody></p:sp>')

    if cover:
        shapes = [
            txbox(685800, 2286000, 10820400, 1371600, [title], 3600, "FFFFFF", True),
            txbox(685800, 3886200, 10820400, 685800,
                  [subtitle or "文献讲解 · 组会汇报"], 1800, "C7D8E8"),
        ]
        bg = _BG
    else:
        shapes = [
            txbox(685800, 457200, 10820400, 685800, [title], 2800, _BG, True),
            txbox(685800, 1371600, 10820400, 4572000,
                  [f"• {b}" for b in bullets] or ["（本节无要点）"], 1800, _INK),
            txbox(685800, 6309360, 10820400, 274320,
                  ["科研助手 · 文献讲解自动生成，请核对原文"], 1100, _MUTED),
        ]
        bg = "FFFFFF"
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<p:sld xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        f'<p:bg><p:bgPr><a:solidFill><a:srgbClr val="{bg}"/></a:solidFill>'
        '<a:effectLst/></p:bgPr></p:bg>'
        f'<p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/>'
        '<p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/>'
        + "".join(shapes) + '</p:spTree></p:cSld></p:sld>')


_LAYOUT = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<p:sldLayout xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" type="blank">'
    '<p:cSld name="Blank"><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/>'
    '<p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr><p:grpSpPr/></p:spTree></p:cSld>'
    '<p:clrMapOvr><a:masterClrMapping/></p:clrMapOvr></p:sldLayout>')

_MASTER = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<p:sldMaster xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
    'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
    '<p:cSld><p:spTree><p:nvGrpSpPr><p:cNvPr id="1" name=""/><p:cNvGrpSpPr/><p:nvPr/>'
    '</p:nvGrpSpPr><p:grpSpPr/></p:spTree></p:cSld>'
    '<p:clrMap bg1="lt1" tx1="dk1" bg2="lt2" tx2="dk2" accent1="accent1" '
    'accent2="accent2" accent3="accent3" accent4="accent4" accent5="accent5" '
    'accent6="accent6" hlink="hlink" folHlink="folHlink"/>'
    '<p:sldLayoutIdLst><p:sldLayoutId id="2147483649" r:id="rId1"/></p:sldLayoutIdLst>'
    '<p:txStyles><p:titleStyle/><p:bodyStyle/><p:otherStyle/></p:txStyles></p:sldMaster>')

_THEME = (
    '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
    '<a:theme xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" name="ZhenZhi">'
    '<a:themeElements><a:clrScheme name="ZhenZhi">'
    '<a:dk1><a:sysClr val="windowText" lastClr="000000"/></a:dk1>'
    '<a:lt1><a:sysClr val="window" lastClr="FFFFFF"/></a:lt1>'
    '<a:dk2><a:srgbClr val="0F2A43"/></a:dk2><a:lt2><a:srgbClr val="EEF3F8"/></a:lt2>'
    '<a:accent1><a:srgbClr val="2E7D5B"/></a:accent1>'
    '<a:accent2><a:srgbClr val="3B82F6"/></a:accent2>'
    '<a:accent3><a:srgbClr val="B85C79"/></a:accent3>'
    '<a:accent4><a:srgbClr val="B45309"/></a:accent4>'
    '<a:accent5><a:srgbClr val="2A9D8F"/></a:accent5>'
    '<a:accent6><a:srgbClr val="6B7280"/></a:accent6>'
    '<a:hlink><a:srgbClr val="0563C1"/></a:hlink>'
    '<a:folHlink><a:srgbClr val="954F72"/></a:folHlink></a:clrScheme>'
    '<a:fontScheme name="ZhenZhi"><a:majorFont><a:latin typeface="Microsoft YaHei"/>'
    '<a:ea typeface="Microsoft YaHei"/></a:majorFont>'
    '<a:minorFont><a:latin typeface="Microsoft YaHei"/>'
    '<a:ea typeface="Microsoft YaHei"/></a:minorFont></a:fontScheme>'
    '<a:fmtScheme name="ZhenZhi"><a:fillStyleLst>'
    '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:fillStyleLst>'
    '<a:lnStyleLst><a:ln><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
    '<a:ln><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln>'
    '<a:ln><a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:ln></a:lnStyleLst>'
    '<a:effectStyleLst><a:effectStyle><a:effectLst/></a:effectStyle>'
    '<a:effectStyle><a:effectLst/></a:effectStyle>'
    '<a:effectStyle><a:effectLst/></a:effectStyle></a:effectStyleLst>'
    '<a:bgFillStyleLst><a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill>'
    '<a:solidFill><a:schemeClr val="phClr"/></a:solidFill></a:bgFillStyleLst>'
    '</a:fmtScheme></a:themeElements></a:theme>')


def _rels(pairs: list[tuple[str, str, str]]) -> str:
    body = "".join(f'<Relationship Id="{i}" Type="{t}" Target="{g}"/>'
                   for i, t, g in pairs)
    return ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            + body + '</Relationships>')


_R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"


def extract_formulas(markdown: str) -> list[str]:
    """抽 $$...$$ 块公式与含等号的行内公式，供公式页大字展示。"""
    md = _unwrap_outer_markdown_fence(markdown or "")
    out = [re.sub(r"\s+", " ", f).strip()[:220]
           for f in re.findall(r"\$\$(.+?)\$\$", md, re.S)]
    if not out:
        out = [f.strip()[:220] for f in re.findall(r"\$([^$\n]*=[^$\n]*)\$", md)]
    return [f for f in out if f][:6]


def _pic_slide_xml(title: str, caption: str, rid: str) -> str:
    pic = (f'<p:pic><p:nvPicPr><p:cNvPr id="10" name="Figure"/>'
           f'<p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr><p:nvPr/>'
           f'</p:nvPicPr><p:blipFill><a:blip r:embed="{rid}"/>'
           f'<a:stretch><a:fillRect/></a:stretch></p:blipFill>'
           f'<p:spPr><a:xfrm><a:off x="1371600" y="1188720"/>'
           f'<a:ext cx="9448800" cy="4389120"/></a:xfrm>'
           f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr></p:pic>')
    head = _slide_xml(title, [])
    # 复用普通页骨架：去掉默认要点框，插入图片与图注
    head = re.sub(r'<p:sp>(?:(?!</p:sp>).)*（本节无要点）.*?</p:sp>', '', head, flags=re.S)
    cap = (f'<p:sp><p:nvSpPr><p:cNvPr id="11" name="Caption"/>'
           f'<p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr><p:spPr>'
           f'<a:xfrm><a:off x="685800" y="5669280"/><a:ext cx="10820400" cy="685800"/></a:xfrm>'
           f'<a:prstGeom prst="rect"><a:avLst/></a:prstGeom></p:spPr>'
           f'<p:txBody><a:bodyPr wrap="square"><a:normAutofit/></a:bodyPr><a:lstStyle/>'
           f'<a:p><a:r><a:rPr lang="zh-CN" sz="1400">'
           f'<a:solidFill><a:srgbClr val="{_MUTED}"/></a:solidFill>'
           f'<a:latin typeface="Microsoft YaHei"/><a:ea typeface="Microsoft YaHei"/></a:rPr>'
           f'<a:t>{escape(caption)}</a:t></a:r></a:p></p:txBody></p:sp>')
    return head.replace('</p:spTree>', pic + cap + '</p:spTree>')


def _chain_slide_xml(chain: list[str]) -> str:
    """原理解释图：节点画成圆角框+箭头，两行蛇形排布，小白一眼看懂因果链。"""
    nodes = chain[:10]
    per = 5
    shapes = []
    bw, bh, gap, x0, y0 = 2011680, 914400, 228600, 457200, 1828800
    for i, label in enumerate(nodes):
        row, col = divmod(i, per)
        if row % 2 == 1:
            col = per - 1 - col
        x, y = x0 + col * (bw + gap), y0 + row * (bh + 685800)
        fill = _ACCENT if i in (0, len(nodes) - 1) else _BG
        shapes.append(
            f'<p:sp><p:nvSpPr><p:cNvPr id="{20 + i}" name="Node{i}"/>'
            f'<p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr>'
            f'<a:xfrm><a:off x="{x}" y="{y}"/><a:ext cx="{bw}" cy="{bh}"/></a:xfrm>'
            f'<a:prstGeom prst="roundRect"><a:avLst/></a:prstGeom>'
            f'<a:solidFill><a:srgbClr val="{fill}"/></a:solidFill></p:spPr>'
            f'<p:txBody><a:bodyPr wrap="square" anchor="ctr"><a:normAutofit/></a:bodyPr>'
            f'<a:lstStyle/><a:p><a:pPr algn="ctr"/><a:r>'
            f'<a:rPr lang="zh-CN" sz="1500" b="1">'
            f'<a:solidFill><a:srgbClr val="FFFFFF"/></a:solidFill>'
            f'<a:latin typeface="Microsoft YaHei"/><a:ea typeface="Microsoft YaHei"/></a:rPr>'
            f'<a:t>{escape(label[:24])}</a:t></a:r></a:p></p:txBody></p:sp>')
        if i < len(nodes) - 1:
            nrow, ncol = divmod(i + 1, per)
            if nrow % 2 == 1:
                ncol = per - 1 - ncol
            nx, ny = x0 + ncol * (bw + gap), y0 + nrow * (bh + 685800)
            if ny == y:  # 同行箭头
                ax = min(x, nx) + bw
                shapes.append(
                    f'<p:sp><p:nvSpPr><p:cNvPr id="{40 + i}" name="Arrow{i}"/>'
                    f'<p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr>'
                    f'<a:xfrm rot="{0 if nx > x else 10800000}">'
                    f'<a:off x="{ax}" y="{y + bh // 2 - 91440}"/>'
                    f'<a:ext cx="{gap}" cy="182880"/></a:xfrm>'
                    f'<a:prstGeom prst="rightArrow"><a:avLst/></a:prstGeom>'
                    f'<a:solidFill><a:srgbClr val="{_ACCENT}"/></a:solidFill>'
                    f'</p:spPr></p:sp>')
            else:  # 换行下箭头
                shapes.append(
                    f'<p:sp><p:nvSpPr><p:cNvPr id="{40 + i}" name="Arrow{i}"/>'
                    f'<p:cNvSpPr/><p:nvPr/></p:nvSpPr><p:spPr>'
                    f'<a:xfrm><a:off x="{x + bw // 2 - 91440}" y="{y + bh}"/>'
                    f'<a:ext cx="182880" cy="685800"/></a:xfrm>'
                    f'<a:prstGeom prst="downArrow"><a:avLst/></a:prstGeom>'
                    f'<a:solidFill><a:srgbClr val="{_ACCENT}"/></a:solidFill>'
                    f'</p:spPr></p:sp>')
    head = _slide_xml("原理解释图：一步步看懂", [])
    head = re.sub(r'<p:sp>(?:(?!</p:sp>).)*（本节无要点）.*?</p:sp>', '', head, flags=re.S)
    return head.replace('</p:spTree>', "".join(shapes) + '</p:spTree>')


def build_pptx(markdown: str, subtitle: str = "",
               images: list[dict] | None = None) -> bytes:
    """Markdown → .pptx。images=[{data,ext,caption}] 为文献原图，逐张成页。"""
    title, sections, chain = parse_sections(markdown)
    formulas = extract_formulas(markdown)
    figs = [im for im in (images or [])
            if im.get("data") and im.get("ext") in ("png", "jpg", "jpeg")][:6]
    # slides: (xml, [media下标])；图片页的 rId2 指向对应 media
    slides: list[tuple[str, int | None]] = [
        (_slide_xml(title, [], cover=True, subtitle=subtitle), None)]
    fig_i = 0
    for name, items in sections:
        for i in range(0, len(items), 6):
            suffix = "" if i == 0 else "（续）"
            slides.append((_slide_xml(f"{name}{suffix}", items[i:i + 6]), None))
        # 方法/证据/结果节后紧跟一张原图，图与讲解对照看
        if fig_i < len(figs) and any(k in name for k in ("方法", "证据", "结果", "原理")):
            cap = figs[fig_i].get("caption") or "文献原图，请对照原文图注理解"
            slides.append((_pic_slide_xml(f"文献原图 {fig_i + 1}", cap, "rId2"), fig_i))
            fig_i += 1
    while fig_i < len(figs):
        cap = figs[fig_i].get("caption") or "文献原图，请对照原文图注理解"
        slides.append((_pic_slide_xml(f"文献原图 {fig_i + 1}", cap, "rId2"), fig_i))
        fig_i += 1
    if formulas:
        slides.append((_slide_xml("关键公式（先看懂每个符号）",
                                   [f"公式：{latex_to_text('$' + f + '$')}"
                                    for f in formulas]), None))
    if chain:
        slides.append((_chain_slide_xml(chain), None))
    slides.append((_slide_xml("讨论", ["这项工作对我们的课题有什么启发？",
                                      "方法与结论中哪些需要进一步验证？",
                                      "下一步可以借鉴或改进的点是什么？"]), None))
    n = len(slides)
    overrides = "".join(
        f'<Override PartName="/ppt/slides/slide{i}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slide+xml"/>'
        for i in range(1, n + 1))
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Default Extension="png" ContentType="image/png"/>'
        '<Default Extension="jpg" ContentType="image/jpeg"/>'
        '<Default Extension="jpeg" ContentType="image/jpeg"/>'
        '<Override PartName="/ppt/presentation.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml"/>'
        '<Override PartName="/ppt/slideMasters/slideMaster1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideMaster+xml"/>'
        '<Override PartName="/ppt/slideLayouts/slideLayout1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.presentationml.slideLayout+xml"/>'
        '<Override PartName="/ppt/theme/theme1.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.theme+xml"/>'
        + overrides + '</Types>')
    sld_ids = "".join(f'<p:sldId id="{256 + i}" r:id="rId{i + 2}"/>'
                      for i in range(n))
    presentation = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<p:presentation xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" '
        'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main">'
        '<p:sldMasterIdLst><p:sldMasterId id="2147483648" r:id="rId1"/></p:sldMasterIdLst>'
        f'<p:sldIdLst>{sld_ids}</p:sldIdLst>'
        f'<p:sldSz cx="{EMU_W}" cy="{EMU_H}"/><p:notesSz cx="6858000" cy="9144000"/>'
        '</p:presentation>')
    pres_rels = [("rId1", f"{_R}/slideMaster", "slideMasters/slideMaster1.xml")]
    pres_rels += [(f"rId{i + 2}", f"{_R}/slide", f"slides/slide{i + 1}.xml")
                  for i in range(n)]
    buf = BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", content_types)
        z.writestr("_rels/.rels", _rels([("rId1", f"{_R}/officeDocument",
                                          "ppt/presentation.xml")]))
        z.writestr("ppt/presentation.xml", presentation)
        z.writestr("ppt/_rels/presentation.xml.rels", _rels(pres_rels))
        z.writestr("ppt/slideMasters/slideMaster1.xml", _MASTER)
        z.writestr("ppt/slideMasters/_rels/slideMaster1.xml.rels", _rels([
            ("rId1", f"{_R}/slideLayout", "../slideLayouts/slideLayout1.xml"),
            ("rId2", f"{_R}/theme", "../theme/theme1.xml")]))
        z.writestr("ppt/slideLayouts/slideLayout1.xml", _LAYOUT)
        z.writestr("ppt/slideLayouts/_rels/slideLayout1.xml.rels", _rels([
            ("rId1", f"{_R}/slideMaster", "../slideMasters/slideMaster1.xml")]))
        z.writestr("ppt/theme/theme1.xml", _THEME)
        for j, im in enumerate(figs):
            ext = "jpg" if im["ext"] in ("jpg", "jpeg") else "png"
            z.writestr(f"ppt/media/image{j + 1}.{ext}", im["data"])
        for i, (xml, media_i) in enumerate(slides, 1):
            z.writestr(f"ppt/slides/slide{i}.xml", xml)
            rels = [("rId1", f"{_R}/slideLayout",
                     "../slideLayouts/slideLayout1.xml")]
            if media_i is not None:
                ext = "jpg" if figs[media_i]["ext"] in ("jpg", "jpeg") else "png"
                rels.append(("rId2", f"{_R}/image",
                             f"../media/image{media_i + 1}.{ext}"))
            z.writestr(f"ppt/slides/_rels/slide{i}.xml.rels", _rels(rels))
    return buf.getvalue()
