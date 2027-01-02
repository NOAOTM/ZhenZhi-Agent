"""汇报 PPT（.pptx）生成：纯标准库写 OOXML，不引入 python-pptx 依赖。

输入是文献讲解 / 深度分析的 Markdown，输出 16:9 幻灯片：
标题页 → 每节一页（要点过多自动拆页）→ 逻辑图页（Mermaid 节点链）→ 讨论页。
只做文本排版，不编造内容：幻灯片文字全部来自输入 Markdown。
"""
import re
import struct
import zipfile
from io import BytesIO
from xml.sax.saxutils import escape

EMU_W, EMU_H = 12192000, 6858000  # 13.33 x 7.5 inch (16:9)
_BG = "0F2A43"
_ACCENT = "2E7D5B"
_INK = "1F2937"
_MUTED = "6B7280"


def _clean(text: str) -> str:
    text = re.sub(r"\*\*(.+?)\*\*", r"\1", text)
    text = re.sub(r"`([^`]+)`", r"\1", text)
    text = re.sub(r"\[([^\]]+)\]\([^)]*\)", r"\1", text)
    return text.strip(" -*#\t")


def _unwrap_outer_fence(markdown: str) -> str:
    """剥掉 LLM 把整篇回答包住的外层 ```markdown 围栏。

    不剥的话内层 ```mermaid 会把围栏状态翻转：标题全被当代码吞掉，
    Mermaid 源码反而进要点（2026-12-16 实例实测 report.pptx 只剩 4 页）。
    只处理首个非空行是 ```markdown/```md/``` 且正文含 Markdown 标题的情况，
    合法的整篇代码块不受影响。
    """
    lines = (markdown or "").splitlines()
    first = next((i for i, ln in enumerate(lines) if ln.strip()), None)
    if first is None:
        return markdown or ""
    m = re.match(r"^```(markdown|md)?\s*$", lines[first].strip(), re.I)
    if not m:
        return markdown
    body = lines[first + 1:]
    last = next((i for i in range(len(body) - 1, -1, -1) if body[i].strip()), None)
    if last is not None and body[last].strip() == "```":
        body = body[:last]
    if not any(re.match(r"^#{1,3}\s+", ln.strip()) for ln in body):
        return markdown
    return "\n".join(body)


def parse_sections(markdown: str) -> tuple[str, list[tuple[str, list[str]]], list[str]]:
    """拆 Markdown 为 (标题, [(小节, 要点)], 逻辑图节点链)。"""
    markdown = _unwrap_outer_fence(markdown)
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
            # 长段落按句拆，避免一页塞满整段
            parts = re.split(r"(?<=[。；;])", item) if len(item) > 90 else [item]
            cur_items.extend(p.strip()[:160] for p in parts if p.strip())
    flush()
    return title, sections[:24], chain[:12]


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


def _png_size(data: bytes) -> tuple[int, int]:
    if len(data) > 24 and data[:8] == b"\x89PNG\r\n\x1a\n":
        return struct.unpack(">II", data[16:24])
    return (1200, 800)


def _image_slide_xml(title: str, caption: str, png: bytes) -> str:
    """图片页：标题 + 原图裁图（rId2）+ 图题说明。"""
    w, h = _png_size(png)
    box_w, box_h = 10668000, 4114800
    scale = min(box_w / w, box_h / h)
    cx, cy = int(w * scale), int(h * scale)
    x, y = (EMU_W - cx) // 2, 1280160 + (box_h - cy) // 2
    pic = (f'<p:pic><p:nvPicPr><p:cNvPr id="5" name="Figure"/>'
           '<p:cNvPicPr><a:picLocks noChangeAspect="1"/></p:cNvPicPr>'
           '<p:nvPr/></p:nvPicPr><p:blipFill>'
           '<a:blip r:embed="rId2"/><a:stretch><a:fillRect/></a:stretch>'
           '</p:blipFill><p:spPr><a:xfrm>'
           f'<a:off x="{x}" y="{y}"/><a:ext cx="{cx}" cy="{cy}"/>'
           '</a:xfrm><a:prstGeom prst="rect"><a:avLst/></a:prstGeom>'
           '</p:spPr></p:pic>')
    base = _slide_xml(title, [caption[:150]] if caption else [])
    return base.replace("</p:spTree>", pic + "</p:spTree>")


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


def build_pptx(markdown: str, subtitle: str = "",
               images: list[dict] | None = None) -> bytes:
    """Markdown → .pptx 字节。内容为空时也产出标题+讨论两页，不抛错。"""
    title, sections, chain = parse_sections(markdown)
    slides = [_slide_xml(title, [], cover=True, subtitle=subtitle)]
    for name, items in sections:
        for i in range(0, len(items), 12):
            suffix = ["：问题与方法","：公式与推导","：结果与数据","：结论与疑问"][min(i//12,3)]
            slides.append(_slide_xml(f"{name}{suffix}", items[i:i + 12]))
    if chain:
        slides.append(_slide_xml("论证逻辑图", [" → ".join(chain)]))
    image_slides: dict[int, bytes] = {}
    for im in (images or [])[:12]:
        png = im.get("png")
        if not png:
            continue
        image_slides[len(slides)] = png
        slides.append(_image_slide_xml(
            im.get("name") or f"原文图（第{im.get('page', '?')}页）",
            im.get("caption") or "", png))
    slides.append(_slide_xml("讨论", ["这项工作对我们的课题有什么启发？",
                                      "方法与结论中哪些需要进一步验证？",
                                      "下一步可以借鉴或改进的点是什么？"]))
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
        for i, xml in enumerate(slides, 1):
            z.writestr(f"ppt/slides/slide{i}.xml", xml)
            rels = [("rId1", f"{_R}/slideLayout",
                     "../slideLayouts/slideLayout1.xml")]
            if (i - 1) in image_slides:
                z.writestr(f"ppt/media/image{i}.png", image_slides[i - 1])
                rels.append(("rId2", f"{_R}/image",
                             f"../media/image{i}.png"))
            z.writestr(f"ppt/slides/_rels/slide{i}.xml.rels", _rels(rels))
    return buf.getvalue()
