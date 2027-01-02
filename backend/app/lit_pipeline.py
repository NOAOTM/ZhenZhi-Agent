"""文献分析流水线（轻量落地版，2026-12-20 按小诺 2026-12-17 诊断方案）。

方案原定 Docling + GROBID + instructor + WeasyPrint + python-pptx。
实例磁盘仅剩约 5.5G，Docling/GROBID（模型+Java 服务，数 GB）装不下，
故用等价轻量替代，接口与校验口径不变：
  解析   PyMuPDF get_text("dict") 带 bbox 分栏排序为主路径（DeepSeek
         2026-12-20 方案：MinerU/Docling 不适合主路径，GROBID 只补元数据），
         pypdf 坐标版回退；栏检测/通栏识别、去页眉页脚页码、去连字符断词。
         段落切块，每块带 block_id / page / kind（标题/公式/图题/表题/正文），
         分组 section 优先、组间重叠一块。图表/公式外观优先：按图题与
         get_drawings/图片 bbox 以 2.5 倍分辨率裁 PNG 嵌入讲义与 PPT，
         未经渲染验证的 LaTeX 不进讲义。
  Map    全文分块逐块送 LLM 结构化抽取，claim 必须是中文小白讲解，
         每条强制带 page + quote + block_id，quote 做原文子串校验。
  Reduce 按九维度聚合 + critique 复核覆盖率（页覆盖、维度缺失）。
         缺维度如实标「原文未提及」，不用抽取式句子冒充补漏。
  讲义   LLM 按维度写中文讲解（先讲清再附引用）、公式逐条中文读法与
         物理意义、图表清单嵌入可抽取的原图、论证逻辑链中文；
         WeasyPrint 出 PDF（缺失时 matplotlib 降级，见 pdf_report）。
  PPT    由讲义大纲映射生成（现有纯标准库 OOXML 写入器替代 python-pptx）。
  校验   verify_artifacts 强制校验（DeepSeek 阈值）：PDF ≥10 页 >50KB、
         PPT ≥8 页 >30KB、引用可追溯 ≥95%、逐页 chunk 覆盖率 =1.0、
         中文覆盖率 ≥45%、连续英文片段率 ≤30%、断词拼接率 ≤5%、
         重复 5-gram ≤15%、公式乱码率 =0，任一失败抛错并如实汇报。

LLM 是正式路径唯一路径，失败分级 SUCCESS/PARTIAL/DEGRADED/FAILED
写入 summary/任务结果：service 为空/mock/全部失败 = FAILED 报错；
部分组失败 = PARTIAL（标注缺失页）；合成环节降级 = DEGRADED。
绝不生成英文原文碎片讲义报成功（抽取式兜底已退出交付链路，
extractive_claims 仅保留给解析/校验单元测试）。
"""
from __future__ import annotations

import asyncio
import os
import base64
import json
import logging
import re
import shutil
import subprocess
import zipfile
from collections import Counter
from io import BytesIO
from pathlib import Path
LLM_CONCURRENCY = max(1, int(os.getenv("LIT_LLM_CONCURRENCY", "3")))
MAX_GROUP_CHARS = int(os.getenv("LIT_GROUP_MAX_CHARS", "1800"))
MAX_GROUP_PAGES = int(os.getenv("LIT_GROUP_MAX_PAGES", "1"))
REQUEST_INTERVAL_SECONDS = float(os.getenv("LIT_REQUEST_INTERVAL_SECONDS", "1.5"))

logger = logging.getLogger("keyan.lit_pipeline")

DIMENSIONS = ["研究问题", "方法", "数据", "结果", "图表", "主张与证据",
              "局限", "复现性", "与 ZhenZhi 的关系"]
_DIM_KEYS = {
    "研究问题": ("question", "problem", "aim", "motivat", "研究", "问题", "目的"),
    "方法": ("method", "approach", "model", "algorithm", "framework", "方法", "模型"),
    "数据": ("data", "dataset", "sample", "experiment", "数据", "样本", "实验"),
    "结果": ("result", "show", "found", "achiev", "improv", "结果", "表明", "发现"),
    "图表": ("figure", "fig.", "table", "图", "表"),
    "主张与证据": ("conclude", "demonstrat", "evidence", "suggest", "结论", "证据"),
    "局限": ("limitation", "however", "caveat", "future work", "局限", "不足", "然而"),
    "复现性": ("code", "github", "parameter", "setting", "开源", "参数", "复现"),
    "与 ZhenZhi 的关系": ("agent", "retrieval", "generation", "智能体", "检索"),
}
_HEADING = re.compile(
    r"^(\d+(\.\d+)*\.?\s+)?(abstract|introduction|background|method|methods|"
    r"experiment|experiments|results?|discussion|conclusion|references|"
    r"acknowledg|appendix|摘要|引言|方法|实验|结果|讨论|结论|参考文献)\b",
    re.I)
_ROMAN_HEADING = re.compile(r"^(I{1,3}|IV|V|VI{1,3}|IX|X)\.\s+[A-Z][A-Z ]{3,}$")
_FIGCAP = re.compile(r"^(figure|fig\.|table|图|表)\s*\d+", re.I)
_FORMULA_HINT = re.compile(r"[=∑∫√≤≥≈∝∂∇]|\\(frac|sum|int|alpha|beta|gamma|theta|lambda)")
_SENT = re.compile(r"[^。！？.!?\n]{12,220}[。！？.!?]")
_CJK = re.compile(r"[\u4e00-\u9fff]")
_LIGATURES = {"ﬁ": "fi", "ﬂ": "fl", "ﬀ": "ff", "ﬃ": "ffi", "ﬄ": "ffl",
              "\u00ad": "", "\u200b": ""}


class PipelineError(Exception):
    """中文提示，前端折叠面板直接展示。status 为 LLM 失败分级。"""

    def __init__(self, message: str, status: str = "FAILED",
                 artifacts: dict | None = None, report: dict | None = None):
        super().__init__(message)
        self.status = status
        # 校验失败时已生成的产物挂在这里，调用方落盘供排查，不冒充成功
        self.artifacts = artifacts
        self.report = report


# ------------------------------------------------------------------ 文本清理
def clean_text(s: str) -> str:
    """连字、软连字符、断词连字符、多余空白的统一清理。"""
    for k, v in _LIGATURES.items():
        s = s.replace(k, v)
    # 行尾断词：apply-\ning / elec-\ntroweak -> applying / electroweak
    s = re.sub(r"([a-z]{2,})-\s*\n\s*([a-z]{2,})", r"\1\2", s)
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r" *\n *", "\n", s)
    return s.strip()


def _est_width(text: str, fs: float) -> float:
    """估算片段显示宽度（pt），用于判断是否通栏跨过栏间空白。"""
    w = 0.0
    for ch in text:
        if _CJK.match(ch):
            w += fs
        elif ch == " ":
            w += fs * 0.25
        elif ch.isascii():
            w += fs * 0.45
        else:
            w += fs * 0.55
    return w


# ------------------------------------------------------------------ 分栏解析
def lines_from_fragments(frags: list[dict], page_w: float,
                         page_h: float) -> list[dict]:
    """坐标片段 -> 阅读顺序行。frags: {x, y, fs, t}（y 向上为正）。

    分类：通栏 S（标题/摘要/宽图题，跨过中线）、左栏 L、右栏 R。
    排序：通栏行作分隔带，带内先左栏自上而下、再右栏自上而下，
    避免双栏论文左右行交错串成碎片句。
    """
    gut = page_w / 2
    kept = []
    for f in frags:
        t = f["t"].replace("\n", " ")
        if not t.strip():
            continue
        # 页眉/页脚/页码：上下边缘的短行
        if (f["y"] > page_h - 55 or f["y"] < 45) and len(t.strip()) < 60:
            continue
        if re.fullmatch(r"\d{1,4}", t.strip()) and (f["y"] > page_h - 70
                                                    or f["y"] < 60):
            continue
        end = f["x"] + _est_width(t.strip(), f["fs"])
        cls = ("S" if (f["x"] < gut - 15 and end > gut + 15
                       and len(t.strip()) > 35)
               else ("L" if f["x"] < gut else "R"))
        kept.append({**f, "t": t, "end": end, "cls": cls})
    lines: list[dict] = []
    for f in sorted(kept, key=lambda z: -z["y"]):
        for ln in lines:
            if ln["cls"] == f["cls"] and abs(ln["y"] - f["y"]) <= 4.5:
                ln["frags"].append(f)
                break
        else:
            lines.append({"cls": f["cls"], "y": f["y"], "frags": [f]})
    for ln in lines:
        ln["frags"].sort(key=lambda z: z["x"])
        s, prev = "", None
        for f in ln["frags"]:
            if (prev is not None and not s.endswith((" ", "-"))
                    and not f["t"].startswith(" ")
                    and f["x"] - prev["end"] > 1.8):
                s += " "
            s += f["t"]
            prev = f
        ln["text"] = clean_text(re.sub(r"\s+", " ", s))
        ln["x"] = min(f["x"] for f in ln["frags"])
        ln["end"] = max(f["end"] for f in ln["frags"])
        del ln["frags"]
    lines = [ln for ln in lines if ln["text"]]
    lines.sort(key=lambda z: -z["y"])
    out: list[dict] = []
    band: list[dict] = []

    def flush():
        for cls in "LR":
            out.extend(ln for ln in band if ln["cls"] == cls)
        band.clear()

    for ln in lines:
        if ln["cls"] == "S":
            flush()
            out.append(ln)
        else:
            band.append(ln)
    flush()
    return out


def page_text_from_lines(lines: list[dict]) -> str:
    """阅读顺序行 -> 段落文本：断词拼接、首行缩进/行距判段。"""
    if not lines:
        return ""
    margins: dict[str, float] = {}
    for cls in "LRS":
        xs = [round(ln["x"]) for ln in lines if ln["cls"] == cls]
        if xs:
            margins[cls] = Counter(xs).most_common(1)[0][0]
    paras: list[str] = []
    cur = ""
    prev = None
    for ln in lines:
        t = ln["text"]
        if prev is None:
            cur = t
        elif cur.endswith("-") and t[:1].islower():
            cur = cur[:-1] + t                      # 断词去连字符直接拼
        else:
            gap = prev["y"] - ln["y"]
            indented = ln["cls"] in "LR" and ln["x"] > margins[ln["cls"]] + 7
            heading = bool(_HEADING.match(t) or _ROMAN_HEADING.match(t))
            if heading or gap > 19 or (indented and gap > 8) \
                    or (ln["cls"] != prev["cls"] and gap > 14):
                paras.append(cur)
                cur = t
            else:
                cur = cur + " " + t if not cur.endswith(" ") else cur + t
        prev = ln
    if cur:
        paras.append(cur)
    return clean_text("\n\n".join(p for p in paras if p.strip()))


def _pdf_page_text(page) -> str:
    frags: list[dict] = []

    def vis(text, cm, tm, font_dict, font_size):
        if text and text.strip():
            frags.append({"x": float(tm[4]), "y": float(tm[5]),
                          "fs": float(font_size or 10), "t": text})

    page.extract_text(visitor_text=vis)
    if len(frags) < 3:      # 坐标抽取异常时回退纯文本并清理断词
        return clean_text(page.extract_text() or "")
    lines = lines_from_fragments(frags, float(page.mediabox.width),
                                 float(page.mediabox.height))
    return page_text_from_lines(lines)


def _pymupdf_pages(path: str) -> list[str] | None:
    """PyMuPDF 主路径：get_text dict 的 span bbox 转坐标片段后分栏排序。"""
    try:
        import pymupdf
    except ImportError:
        try:
            import fitz as pymupdf  # 旧版别名
        except ImportError:
            return None
    doc = pymupdf.open(path)
    pages = []
    for page in doc:
        frags = []
        for block in page.get_text("dict")["blocks"]:
            if block.get("type") != 0:
                continue
            for line in block.get("lines", []):
                for span in line.get("spans", []):
                    if span.get("text", "").strip():
                        frags.append({
                            "x": float(span["bbox"][0]),
                            "y": float(page.rect.height - span["bbox"][1]),
                            "fs": float(span.get("size") or 10),
                            "t": span["text"]})
        if len(frags) < 3:
            pages.append(clean_text(page.get_text() or ""))
            continue
        lines = lines_from_fragments(frags, float(page.rect.width),
                                     float(page.rect.height))
        pages.append(page_text_from_lines(lines))
    return pages


def read_pages(path: str, ext: str) -> list[str]:
    """逐页文本（不截断页数；PyMuPDF 分栏优先，pypdf 坐标版回退）。"""
    if ext == "pdf":
        pages = _pymupdf_pages(path)
        if pages is not None:
            return pages
        try:
            from pypdf import PdfReader
            reader = PdfReader(path)
            return [_pdf_page_text(p) for p in reader.pages]
        except ImportError:
            exe = shutil.which("pdftotext")
            if not exe:
                raise PipelineError("服务器缺 pypdf 且无 pdftotext，无法解析 PDF")
            out = subprocess.run([exe, "-layout", path, "-"],
                                 capture_output=True, timeout=300)
            if out.returncode != 0:
                raise PipelineError("pdftotext 解析 PDF 失败")
            return [clean_text(p) for p in
                    out.stdout.decode("utf-8", "replace").split("\f")]
    if ext == "docx":
        from .storage import _docx_text, _split_plain
        return _split_plain(_docx_text(path))
    from .storage import _split_plain
    raw = Path(path).read_text(encoding="utf-8", errors="replace")
    if not raw.strip():
        raise PipelineError("文件内容为空，无法解析")
    return _split_plain(clean_text(raw))


def _extract_images_pypdf(path: str, *, max_images: int = 8,
                   min_kb: int = 8, max_kb: int = 900) -> list[dict]:
    """抽 PDF 内嵌位图原图（矢量图抽不到，如实返回空并在讲义标注）。"""
    out: list[dict] = []
    try:
        from pypdf import PdfReader
        reader = PdfReader(path)
        for page_no, page in enumerate(reader.pages, 1):
            try:
                images = list(page.images)
            except Exception:
                continue
            for im in images:
                data = im.data or b""
                if not (min_kb * 1024 <= len(data) <= max_kb * 1024):
                    continue
                ext = Path(im.name).suffix.lower().lstrip(".") or "png"
                mime = {"jpg": "jpeg", "jpeg": "jpeg", "png": "png",
                        "gif": "gif"}.get(ext)
                if not mime:
                    continue
                out.append({"page": page_no, "name": im.name,
                            "kb": round(len(data) / 1024, 1),
                            "data_uri": f"data:image/{mime};base64,"
                                        + base64.b64encode(data).decode()})
                if len(out) >= max_images:
                    return out
    except Exception as exc:
        logger.warning("抽取 PDF 原图失败（讲义将标注）: %s", exc)
    return out


_CAPTION = re.compile(r"^(figure|fig\.|table)\s*(\d+|[IVX]+)\b", re.I)
_MATH_FONT = ("CMMI", "CMSY", "CMEX", "Math", "STIX")


def _crop_png(page, rect, zoom: float = 2.5) -> bytes:
    import pymupdf
    pix = page.get_pixmap(clip=rect, matrix=pymupdf.Matrix(zoom, zoom))
    data = pix.tobytes("png")
    if len(data) > 900 * 1024:      # 过大降分辨率重裁，控制讲义体积
        pix = page.get_pixmap(clip=rect, matrix=pymupdf.Matrix(1.5, 1.5))
        data = pix.tobytes("png")
    return data


def _img_entry(page_no, kind, name, caption, png):
    return {"page": page_no, "kind": kind, "name": name,
            "caption": caption[:300], "kb": round(len(png) / 1024, 1),
            "png": png,
            "data_uri": "data:image/png;base64,"
                        + base64.b64encode(png).decode()}


def extract_images(path: str, *, max_images: int = 12) -> list[dict]:
    """PyMuPDF 按 bbox 裁图：图题上方/下方图形区（矢量+位图）与独立公式行。

    图形区判定：与图题同栏宽、位于图题上方（表在下方优先），区内有
    get_drawings 矢量元素或内嵌图片 bbox 相交；2.5 倍分辨率裁 PNG。
    公式：数学字体、含等号、缩进的短行聚类成区裁图，外观优先于文本。
    PyMuPDF 不可用时回退 pypdf 内嵌位图抽取。
    """
    try:
        import pymupdf
    except ImportError:
        try:
            import fitz as pymupdf
        except ImportError:
            return _extract_images_pypdf(path, max_images=max_images)
    out: list[dict] = []          # 图/表优先
    formula_out: list[dict] = []  # 公式裁图补位，上限 6
    try:
        doc = pymupdf.open(path)
    except Exception as exc:
        logger.warning("PyMuPDF 打开失败，回退 pypdf 抽图: %s", exc)
        return _extract_images_pypdf(path, max_images=max_images)
    for page_no, page in enumerate(doc, 1):
        if len(out) >= max_images:
            break
        blocks = [b for b in page.get_text("dict")["blocks"]
                  if b.get("type") == 0]
        drawings = page.get_drawings()
        img_rects = []
        for im in page.get_images(full=True):
            try:
                img_rects.extend(page.get_image_rects(im[0]))
            except Exception:
                pass

        def has_graphics(rect) -> bool:
            if any(rect.intersects(r) for r in img_rects):
                return True
            return sum(1 for d in drawings
                       if rect.intersects(d["rect"])) >= 3

        for b in blocks:
            if len(out) >= max_images:
                break
            text = " ".join(s["text"] for ln in b.get("lines", [])
                            for s in ln.get("spans", []))
            text = re.sub(r"\s+", " ", text).strip()
            if not _CAPTION.match(text):
                continue
            x0, y0, x1, y1 = b["bbox"]
            kind = "table" if text.lower().startswith("table") else "figure"
            # 图形区边界：同栏内相邻正文块之间，图在题上方、表在题下方优先
            # 边界只看正文块（宽且长），坐标轴刻度/图例小块在图形区内不算
            def _body(bb):
                t = " ".join(sp["text"] for ln in bb.get("lines", [])
                             for sp in ln.get("spans", []))
                return (bb["bbox"][2] - bb["bbox"][0] >= 0.7 * (x1 - x0)
                        and len(t) > 80 and not _CAPTION.match(t.strip()))
            above_top = max([bb["bbox"][3] for bb in blocks
                             if _body(bb) and bb["bbox"][3] <= y0 - 4
                             and bb["bbox"][0] < x1 and bb["bbox"][2] > x0]
                            or [40])
            below_bot = min([bb["bbox"][1] for bb in blocks
                             if _body(bb) and bb["bbox"][1] >= y1 + 4
                             and bb["bbox"][0] < x1 and bb["bbox"][2] > x0]
                            or [page.rect.height - 40])
            cands = []
            if y0 - above_top >= 45:
                cands.append(pymupdf.Rect(x0 - 4, above_top + 2, x1 + 4, y0 - 2))
            if below_bot - y1 >= 45:
                cands.append(pymupdf.Rect(x0 - 4, y1 + 2, x1 + 4, below_bot - 2))
            if kind == "table":
                cands.reverse()
            rect = next((r for r in cands if has_graphics(r)), None)
            if rect is None and cands and kind == "table":
                rect = cands[0]          # 表格多为文字排版，无矢量也裁
            if rect is None:
                continue
            png = _crop_png(page, rect)
            if len(png) < 4 * 1024:
                continue
            label = _CAPTION.match(text).group()
            out.append(_img_entry(page_no, kind,
                                  f"{label}（第{page_no}页裁图）", text, png))
        # 独立公式行聚类裁图（每页最多 2 区，全文上限内）
        eq_rects = []
        for b in blocks:
            for ln in b.get("lines", []):
                t = "".join(s["text"] for s in ln.get("spans", [])).strip()
                if not t or len(t) > 110 or "=" not in t:
                    continue
                math = sum(len(s["text"]) for s in ln["spans"]
                           if any(k in s["font"] for k in _MATH_FONT))
                x0, y0, x1, y1 = ln["bbox"]
                col = (54, 306) if x0 < page.rect.width / 2 else \
                    (page.rect.width / 2 + 11, page.rect.width - 50)
                if math >= 3 and x0 > col[0] + 16 \
                        and (x1 - x0) < 0.82 * (col[1] - col[0]):
                    eq_rects.append(pymupdf.Rect(x0, y0, x1, y1))
        eq_rects.sort(key=lambda r: (r.y0, r.x0))
        clusters: list = []
        for r in eq_rects:
            if clusters and r.y0 - clusters[-1].y1 < 30 \
                    and r.x0 < clusters[-1].x1 + 60 \
                    and clusters[-1].x0 < r.x1 + 60:
                clusters[-1] |= r
            else:
                clusters.append(pymupdf.Rect(r))
        for rect in clusters[:2]:
            if len(formula_out) >= 6:
                break
            rect = pymupdf.Rect(rect.x0 - 6, rect.y0 - 4,
                                rect.x1 + 6, rect.y1 + 4)
            png = _crop_png(page, rect)
            if len(png) >= 2 * 1024:
                formula_out.append(_img_entry(
                    page_no, "formula", f"公式裁图（第{page_no}页）",
                    "原文独立公式行裁图，讲解见关键公式一节", png))
    return (out + formula_out)[:max_images]


def _kind(text: str) -> str:
    head = text.strip().splitlines()[0][:120] if text.strip() else ""
    if _FIGCAP.match(head):
        return "figure_caption" if head.lower().startswith(("figure", "fig", "图")) \
            else "table_caption"
    if len(head) < 90 and (_HEADING.match(head) or _ROMAN_HEADING.match(head)):
        return "heading"
    if _FORMULA_HINT.search(text) and len(text) < 400:
        return "formula"
    return "text"


def build_blocks(pages: list[str]) -> list[dict]:
    """段落级块：block_id=p{页}-b{序}，保留页码供引用校验。"""
    blocks: list[dict] = []
    for page_no, page in enumerate(pages, 1):
        paras = [re.sub(r"\s+", " ", p).strip()
                 for p in re.split(r"\n\s*\n", page) if p.strip()]
        if not paras and page.strip():
            paras = [re.sub(r"\s+", " ", page).strip()]
        for i, para in enumerate(paras, 1):
            if len(para) < 8:
                continue
            blocks.append({"block_id": f"p{page_no}-b{i}", "page": page_no,
                           "kind": _kind(para), "text": para})
    return blocks


def group_blocks(blocks: list[dict], max_chars: int = MAX_GROUP_CHARS) -> list[list[dict]]:
    """Map 分组：section 优先（标题处优先断组）、整块不拆、组间重叠一块。

    重叠块保证跨组结论不丢上下文，重复结论在 verify 后按
    block_id+quote 去重；quote 始终能在块内子串校验。
    """
    groups, cur, size = [], [], 0
    for b in blocks:
        n = len(b["text"])
        section_break = (b["kind"] == "heading" and cur and size > 1500)
        pages_in_cur = {x["page"] for x in cur}
        page_overflow = b["page"] not in pages_in_cur and len(pages_in_cur) >= MAX_GROUP_PAGES
        if cur and (size + n > max_chars or section_break or page_overflow):
            groups.append(cur)
            overlap = [x for x in cur if x["kind"] != "heading"][-1:]
            cur = [x for x in overlap if len(x["text"]) < 700]
            size = sum(len(x["text"]) for x in cur)
        if b not in cur:
            cur.append(b)
            size += n
    if cur:
        groups.append(cur)
    return groups


# ------------------------------------------------------------------ 引用校验
def _norm(s: str) -> str:
    return re.sub(r"[^0-9a-z\u4e00-\u9fff]+", "", (s or "").lower())


def quote_matches(quote: str, block_text: str) -> bool:
    q, t = _norm(quote), _norm(block_text)
    if q and len(q) >= 10 and q in t:
        return True
    qw={w for w in re.findall(r"[a-z0-9]+", (quote or "").lower()) if len(w)>3}
    tw=set(re.findall(r"[a-z0-9]+", (block_text or "").lower()))
    return len(qw)>=4 and len(qw & tw)/len(qw) >= 0.6


def verify_claims(claims: list[dict], blocks: list[dict]) -> tuple[list[dict], dict]:
    """逐条校验 page+quote+block_id；quote 对不上就尝试在同页块里修复归属。"""
    by_id = {b["block_id"]: b for b in blocks}
    kept, dropped, repaired = [], 0, 0
    for c in claims:
        quote = (c.get("quote") or "").strip()
        blk = by_id.get(c.get("block_id") or "")
        if blk and quote_matches(quote, blk["text"]):
            kept.append({**c, "page": blk["page"]})
            continue
        hit = next((b for b in blocks if quote_matches(quote, b["text"])), None)
        if hit:
            kept.append({**c, "block_id": hit["block_id"], "page": hit["page"]})
            repaired += 1
        else:
            dropped += 1
    total = len(claims)
    stats = {"claims_total": total, "claims_kept": len(kept),
             "claims_dropped": dropped, "claims_repaired": repaired,
             "citation_match_rate": round(len(kept) / total, 4) if total else 0.0}
    return kept, stats


# ------------------------------------------------------------------ 语义接地
# 2026-12-20 事故：指标全过但讲义整篇跑题（电弱相变论文讲成信息瓶颈）。
# 根因：title 只进讲义标题、从未进任何提示词；verify_claims 只验 quote
# 子串、不验 claim 语义；质量门只查形式。修复=接地锚注入 + 术语覆盖门。
_STOP_TERMS = {
    "the", "and", "for", "with", "from", "that", "this", "these", "those",
    "are", "were", "was", "been", "being", "have", "has", "had", "will",
    "would", "can", "could", "may", "might", "must", "should", "than",
    "then", "when", "where", "which", "while", "into", "onto", "over",
    "under", "between", "through", "during", "before", "after", "about",
    "against", "within", "without", "upon", "per", "via", "also", "both",
    "each", "other", "more", "most", "such", "only", "very", "just",
    "paper", "papers", "study", "studies", "work", "works", "result",
    "results", "method", "methods", "approach", "model", "models",
    "data", "dataset", "datasets", "experiment", "experiments", "figure",
    "figures", "table", "tables", "section", "sections", "introduction",
    "conclusion", "conclusions", "abstract", "references", "appendix",
    "however", "therefore", "thus", "hence", "although", "because",
    "using", "used", "use", "uses", "based", "given", "shown", "show",
    "shows", "found", "find", "provide", "provides", "propose",
    "proposed", "present", "presents", "consider", "considered",
    "different", "general", "specific", "particular", "important",
    "first", "second", "third", "one", "two", "three", "new", "large",
    "small", "high", "low", "well", "respectively", "particular",
    "arxiv", "preprint", "journal", "volume", "pages", "university",
    "number", "step", "steps", "case", "cases", "value", "values",
    "shanghai", "beijing", "tsung", "hebei", "baoding", "physics",
    "department", "institute", "laboratory", "china", "author", "authors",
}
_WORD = re.compile(r"[A-Za-z][A-Za-z]{3,}(?:-[A-Za-z]{2,})?")


def _term_counts(text: str) -> Counter:
    return Counter(w.lower() for w in _WORD.findall(text or "")
                   if w.lower() not in _STOP_TERMS)


def extract_anchor(title: str, pages: list[str],
                   blocks: list[dict]) -> dict:
    """接地锚：第一页标题候选 + 摘要开头 + 全文核心术语。

    title 参数常是文件名（如 2307.02187v3），不可靠；标题从第一页
    摘要之前最长的非作者行提取，摘要取含 Abstract 的块或第一页前段。
    """
    first = pages[0] if pages else ""
    lines = [re.sub(r"\s+", " ", ln).strip() for ln in first.splitlines()]
    lines = [ln for ln in lines if len(ln) >= 12]
    abs_idx = next((i for i, ln in enumerate(lines)
                    if ln.lower().startswith("abstract")), None)
    head_lines = lines[:abs_idx] if abs_idx else lines[:6]
    # 标题行：摘要前最长的 1-2 行（作者/单位行通常含逗号与机构词）
    cands = [ln for ln in head_lines
             if not re.search(r"university|department|institute|@|"
                              r"^\d|arxiv", ln, re.I)]
    paper_title = max(cands, key=len) if cands else (title or "文献")
    abstract = ""
    flat = re.sub(r"\s+", " ", first)
    m_abs = re.search(r"\babstract\b[:.]?\s*", flat, re.I)
    if m_abs:
        abstract = flat[m_abs.end():m_abs.end() + 900]
    if len(abstract) < 120:
        for b in blocks:
            if b["page"] == 1 and len(b["text"]) > 200:
                abstract = b["text"][:900]
                break
    if not abstract:
        abstract = flat[:900]
    # 核心术语：全文词频 + 标题/摘要/小节标题加权，过滤通用学术词
    body = _term_counts(" ".join(b["text"] for b in blocks))
    boost = _term_counts(paper_title + " " + abstract + " " + " ".join(
        b["text"] for b in blocks if b["kind"] == "heading"))
    scored = []
    for term, n in body.items():
        if n < 3 and not boost.get(term):
            continue
        if len(term) < 5 and term not in boost:
            continue
        scored.append((min(n, 25) + 15 * boost.get(term, 0), term))
    scored.sort(reverse=True)
    core_terms = [t for _, t in scored[:12]]
    anchor_text = (
        f"【接地锚·只能讲这篇论文】论文标题：{paper_title}\n"
        f"摘要开头：{abstract[:600]}\n"
        f"核心术语（讲义必须围绕并保留英文原词）："
        f"{'、'.join(core_terms) if core_terms else '见摘要'}\n"
        "禁止引入上述标题/摘要/给定结论之外的主题、数据集、方法或结论；"
        "与核心术语无关的内容一律不要写，宁可写原文未提及。")
    return {"paper_title": paper_title, "abstract": abstract,
            "core_terms": core_terms, "anchor_text": anchor_text}


def grounding_check(sections_text: str, claims: list[dict],
                    anchor: dict, *, min_term_coverage: float = 0.5,
                    max_foreign_term_rate: float = 0.45) -> dict:
    """语义接地门：合成正文必须覆盖核心术语，且外来术语占比受限。

    只查 LLM 合成的正文（维度讲解+逻辑链+公式解释），不查原文引用/
    证据表等结构性复述——否则引文里的真术语会掩盖正文跑题。
    外来术语=正文中长度≥5 的英文词里、原文核心词表外的新词占比，
    跑题讲义（自带另一领域整套术语）会被抬高；不硬编码任何跑题词。
    """
    terms = anchor.get("core_terms") or []
    text_low = (sections_text or "").lower()
    if len(terms) < 4:
        return {"core_terms": terms, "term_coverage": None,
                "covered_terms": [], "missing_terms": terms,
                "foreign_term_rate": None, "ok": True,
                "note": "核心术语不足4个（疑似中文文献），跳过术语门"}
    covered = [t for t in terms
               if t in text_low or t.split("-")[0] in text_low]
    coverage = len(covered) / len(terms)
    source_vocab = set(terms) | set(_term_counts(
        anchor.get("abstract", "") + " " + anchor.get("paper_title", "")))
    # claims 里出现过的英文词也算原文内（claim 由原文块抽取）
    for c in claims:
        source_vocab |= set(_term_counts(c.get("quote", "")))
    section_words = {w for w in _term_counts(sections_text)
                     if len(w) >= 5}
    foreign = {w for w in section_words
               if w not in source_vocab
               and not any(w.startswith(t[:6]) or t.startswith(w[:6])
                           for t in source_vocab if len(t) >= 6)}
    foreign_rate = len(foreign) / len(section_words) if section_words else 0.0
    ok = coverage >= min_term_coverage and \
        foreign_rate <= max_foreign_term_rate
    return {"core_terms": terms, "term_coverage": round(coverage, 4),
            "covered_terms": covered,
            "missing_terms": [t for t in terms if t not in covered],
            "foreign_term_rate": round(foreign_rate, 4),
            "foreign_terms_sample": sorted(foreign)[:15], "ok": ok}


def _dim_of(text: str) -> str:
    low = text.lower()
    best, score = "主张与证据", 0
    for dim, keys in _DIM_KEYS.items():
        s = sum(1 for k in keys if k in low)
        if s > score:
            best, score = dim, s
    return best


def extractive_claims(group: list[dict], per_group: int = 6) -> list[dict]:
    """抽取式句子挑选。仅供解析/校验单元测试，禁止用于交付讲义。"""
    scored = []
    for b in group:
        if b["kind"] in ("heading",):
            continue
        for sent in _SENT.findall(b["text"]):
            s = sent.strip()
            if re.search(r"[\x00-\x1f\ufffd]", s):
                continue
            score = (2 if re.search(r"\d", s) else 0) \
                + sum(1 for keys in _DIM_KEYS.values() for k in keys if k in s.lower()) \
                + (2 if b["kind"] in ("figure_caption", "table_caption", "formula") else 0)
            scored.append((score, s, b))
    scored.sort(key=lambda x: -x[0])
    out, seen = [], set()
    for _, s, b in scored:
        key = _norm(s)[:60]
        if key in seen:
            continue
        seen.add(key)
        out.append({"dimension": _dim_of(s), "claim": s, "quote": s,
                    "block_id": b["block_id"], "page": b["page"],
                    "source": "extractive"})
        if len(out) >= per_group:
            break
    return out



# ------------------------------------------------------------------ LaTeX 清理
_GREEK = {"alpha": "α", "beta": "β", "gamma": "γ", "delta": "δ",
          "epsilon": "ε", "zeta": "ζ", "eta": "η", "theta": "θ",
          "lambda": "λ", "mu": "μ", "nu": "ν", "xi": "ξ", "pi": "π",
          "rho": "ρ", "sigma": "σ", "tau": "τ", "phi": "φ", "chi": "χ",
          "psi": "ψ", "omega": "ω", "Gamma": "Γ", "Delta": "Δ",
          "Theta": "Θ", "Lambda": "Λ", "Pi": "Π", "Sigma": "Σ",
          "Phi": "Φ", "Omega": "Ω"}
_LATEX_SYMBOLS = {**_GREEK,
                  "partial": "∂", "nabla": "∇", "infty": "∞",
                  "leq": "≤", "geq": "≥", "neq": "≠", "approx": "≈",
                  "propto": "∝", "times": "×", "cdot": "·", "pm": "±",
                  "mp": "∓", "rightarrow": "→", "leftarrow": "←",
                  "Rightarrow": "⇒", "leftrightarrow": "↔", "sim": "∼",
                  "equiv": "≡", "in": "∈", "notin": "∉", "subset": "⊂",
                  "cup": "∪", "cap": "∩", "forall": "∀", "exists": "∃",
                  "ell": "ℓ", "hbar": "ℏ", "dagger": "†", "star": "*", "prime": "′", "degree": "°",
                  "langle": "〈", "rangle": "〉", "perp": "⊥",
                  "parallel": "∥", "angle": "∠", "triangle": "△",
                  "ldots": "…", "cdots": "⋯", "vdots": "⋮", "ddots": "⋱",
                  "exp": "exp", "log": "log", "ln": "ln", "sin": "sin",
                  "cos": "cos", "tan": "tan", "min": "min", "max": "max",
                  "det": "det", "lim": "lim", "sup": "sup", "inf": "inf",
                  "left": "", "right": "", "big": "", "Big": "",
                  "bigg": "", "Bigg": "", "displaystyle": "",
                  "textstyle": "", "limits": "", "nolimits": "",
                  "quad": " ", "qquad": "  ", " ": " ", ",": " ",
                  ";": " ", ":": " ", "!": "", "%": "%", "&": "&",
                  "#": "#", "_": "_", "{": "{", "}": "}"}
_UNWRAP_CMDS = ("mathrm", "mathbf", "mathit", "mathbb", "mathcal",
                "mathfrak", "boldsymbol", "text", "textbf", "textit",
                "operatorname", "hat", "bar", "vec", "tilde", "dot",
                "ddot", "overline", "underline", "boxed", "color",
                "boldsymbol", "bm", "boldsymbol")


def _brace_arg(text: str, i: int) -> tuple[str, int] | None:
    """text[i]=='{' 时返回 (括号内内容, 右括号后下标)，支持嵌套。"""
    depth = 0
    for j in range(i, len(text)):
        if text[j] == "{":
            depth += 1
        elif text[j] == "}":
            depth -= 1
            if depth == 0:
                return text[i + 1:j], j + 1
    return None


def _clean_latex_span(text: str) -> str:
    """确定性清理一段文本里的 LaTeX 残留：转中文读法或保留符号。"""
    # 反复处理带参数命令（嵌套 frac/sqrt 逐层展开）
    for _ in range(12):
        m = re.search(r"\\(frac|dfrac|tfrac|sqrt)\s*\{", text)
        if not m:
            break
        cmd = m.group(1)
        first = _brace_arg(text, m.end() - 1)
        if first is None:
            break
        arg1, nxt = first
        if cmd == "sqrt":
            rep = f"根号（{_clean_latex_span(arg1)}）"
            text = text[:m.start()] + rep + text[nxt:]
        else:
            if nxt < len(text) and text[nxt] == "{":
                second = _brace_arg(text, nxt)
                if second is None:
                    break
                arg2, nxt = second
            else:
                arg2 = ""
            rep = (f"（{_clean_latex_span(arg1)}）除以"
                   f"（{_clean_latex_span(arg2)}）")
            text = text[:m.start()] + rep + text[nxt:]
    # sum/int 带上下限：\sum_{i=1}^{N} -> 对 i=1 到 N 求和
    def _sum_int(m):
        word = "求和" if m.group(1) == "sum" else "积分"
        lo = m.group(2) or m.group(4) or ""
        hi = m.group(3) or m.group(5) or ""
        lo = _clean_latex_span(lo.strip("{}"))
        hi = _clean_latex_span(hi.strip("{}"))
        if lo and hi:
            return f"对 {lo} 到 {hi} {word}"
        if lo:
            return f"在 {lo} 上{word}"
        return word
    text = re.sub(r"\\(sum|int|prod|oint)"
                  r"(?:_\{([^{}]*)\}|_([A-Za-z0-9]+|\\[A-Za-z]+))?"
                  r"(?:\^\{([^{}]*)\}|\^([A-Za-z0-9]+|\\[A-Za-z]+))?",
                  lambda m: _sum_int(type("M", (), {"group": lambda self, i, m=m: (
                      "sum" if m.group(1) in ("sum", "prod") else "int",
                      m.group(2), m.group(4), m.group(3), m.group(5))[i - 1]})()),
                  text)
    # unwrap 类命令 \mathrm{...} -> ...
    for _ in range(6):
        m = re.search(r"\\(?:" + "|".join(_UNWRAP_CMDS) + r")\s*\{", text)
        if not m:
            break
        got = _brace_arg(text, m.end() - 1)
        if got is None:
            break
        arg, nxt = got
        text = text[:m.start()] + _clean_latex_span(arg) + text[nxt:]
    # 上下标花括号：x^{2} -> x^2，x_{i} -> x_i（保留可读符号）
    text = re.sub(r"([_^])\{([^{}]{1,24})\}", r"\1\2", text)
    # 其余 \command：符号表替换，未知命令删除保留后续符号/文字
    def _cmd(m):
        name = m.group(1)
        return _LATEX_SYMBOLS.get(name, "")
    text = re.sub(r"\\([A-Za-z]+)", _cmd, text)
    text = re.sub(r"\\([^A-Za-z])", lambda m: _LATEX_SYMBOLS.get(m.group(1), m.group(1)), text)
    text = text.replace("{", "").replace("}", "")
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffd]", "", text)
    return text


def clean_latex(text: str) -> str:
    """讲义合成后确定性清理 LaTeX 残留，清理后再过质量门。

    $...$ / $$...$$ / \\(...\\) / \\[...\\] 去定界符后清理内部；
    代码块（mermaid）、原文引用行（>）、图片 data URI 行原样保留，
    不破坏引用逐字性与裁图。"""
    if not text:
        return text
    out, in_code = [], False
    for ln in text.splitlines():
        t = ln.strip()
        if t.startswith("```"):
            in_code = not in_code
            out.append(ln)
            continue
        if in_code or t.startswith(">") or t.startswith("!["):
            out.append(ln)
            continue
        ln = re.sub(r"\$\$(.+?)\$\$", lambda m: _clean_latex_span(m.group(1)), ln)
        ln = re.sub(r"\$(.+?)\$", lambda m: _clean_latex_span(m.group(1)), ln)
        ln = re.sub(r"\\\[(.+?)\\\]", lambda m: _clean_latex_span(m.group(1)), ln)
        ln = re.sub(r"\\\((.+?)\\\)", lambda m: _clean_latex_span(m.group(1)), ln)
        out.append(_clean_latex_span(ln))
    return "\n".join(out) + ("\n" if text.endswith("\n") else "")


# ------------------------------------------------------------------ LLM 正式路径
def _check_llm_result(res) -> dict:
    """mock/占位/降级结果一律视为 LLM 不可用，明确报错不冒充。"""
    if not isinstance(res, dict):
        raise PipelineError("LLM 未返回可用结果，文献讲义未完成，请检查模型配置后重试")
    status = str(res.get("status") or "")
    model = str(res.get("model") or "")
    content = str(res.get("content") or "")
    if status == "mock" or model == "mock" or content.startswith("【模拟响应】"):
        reason = res.get("degraded_reason") or "LLM_MODE=mock"
        raise PipelineError(
            f"LLM 不可用（{reason}），文献讲义未完成：已停止生成，"
            "不会用英文原文碎片冒充讲义。请配置可用模型（实例 .env）后重试。")
    return res


_LLM_CONCURRENCY = max(1, int(os.getenv("LIT_LLM_CONCURRENCY", "3")))
RATE_LIMIT = re.compile(r"\b(429|500|502|503|504)\b|rate.?limit|too many requests|timeout|timed out|temporarily|overloaded|unavailable|gateway", re.I)


_LLM_GATE = None
_LLM_LAST_END = 0.0


async def _serial_chat(service, task, messages, **kwargs):
    global _LLM_GATE, _LLM_LAST_END
    if _LLM_GATE is None:
        _LLM_GATE = asyncio.Semaphore(LLM_CONCURRENCY)
    async with _LLM_GATE:
        loop = asyncio.get_running_loop()
        wait = REQUEST_INTERVAL_SECONDS - (loop.time() - _LLM_LAST_END)
        if _LLM_LAST_END and wait > 0:
            await asyncio.sleep(wait)
        try:
            return await service.chat(task, messages, **kwargs)
        finally:
            _LLM_LAST_END = loop.time()


async def _chat_with_retry(service, task, messages, **kwargs):
    # Retry recoverable gateway errors (free NIM often returns 504 under
    # concurrent long requests); retrying only 429 lost the whole pipeline.
    delays = (8.0, 20.0, 45.0, 90.0, 150.0)
    kwargs.setdefault("max_tokens", 6500 if task=="reason" else 2600)
    for attempt in range(len(delays) + 1):
        try:
            res = await _serial_chat(service, task, messages, **kwargs)
            # LLMService degrades gateway errors (e.g. NIM 504) to a mock
            # result instead of raising; treat that as retryable too.
            if attempt < len(delays) and isinstance(res, dict) and res.get("status") == "mock":
                await asyncio.sleep(delays[attempt])
                continue
            return res
        except Exception as exc:
            if attempt >= len(delays) or not RATE_LIMIT.search(str(exc)):
                raise
            await asyncio.sleep(delays[attempt])


_MAP_SYSTEM = (
    "你是文献精读老师，读者是没读过这篇论文的普通研究生。"
    "只依据给定的带 block_id 的原文块抽取结论，输出 JSON："
    "{\"claims\":[{\"dimension\":\"九维度之一\","
    "\"claim\":\"中文小白讲解：先用中文讲清这条结论是什么意思、为什么重要，"
    "术语第一次出现要顺手解释，50-100 字；禁止只翻译或只抄英文原句\","
    "\"quote\":\"原文逐字摘录（必须能在对应块中找到）\",\"block_id\":\"p页-b序\"}]}。"
    "九维度：研究问题/方法/数据/结果/图表/主张与证据/局限/复现性/与 ZhenZhi 的关系。"
    "每组抽 3-5 条，claim 必须以中文为主，quote 必须逐字复制原文、不得改写编造。"
    "claim 只能讲解它所引 quote 的内容，核心术语保留英文原词（如 sphaleron），"
    "禁止把原文讲成其他领域主题。只输出 JSON。")
_CLAIM_SCHEMA = {
    "type": "object", "required": ["claims"],
    "properties": {"claims": {"type": "array", "items": {
        "type": "object", "required": ["dimension", "claim", "quote", "block_id"],
        "properties": {k: {"type": "string"} for k in
                       ("dimension", "claim", "quote", "block_id")}}}}}


async def _llm_claims(service, group: list[dict], level: str,
                      anchor_text: str = "") -> list[dict]:
    body = "\n\n".join(f"[{b['block_id']} 第{b['page']}页 {b['kind']}]\n{b['text'][:2600]}"
                       for b in group)
    res = _check_llm_result(await _chat_with_retry(service,
        "format",
        [{"role": "system", "content": _MAP_SYSTEM},
         {"role": "user",
          "content": (anchor_text + "\n\n" if anchor_text else "") + body}],
        schema=_CLAIM_SCHEMA, level="standard"))
    obj = res.get("data")
    if not isinstance(obj, dict) or not isinstance(obj.get("claims"), list):
        m = re.search(r"\{.*\}", res.get("content", ""), re.S)
        obj = json.loads(m.group()) if m else {}
    claims = []
    for c in obj.get("claims", []):
        if isinstance(c, dict) and c.get("quote") and c.get("claim"):
            claims.append({"dimension": c.get("dimension") or _dim_of(c["claim"]),
                           "claim": clean_latex(str(c["claim"]))[:500],
                           "quote": str(c["quote"])[:400],
                           "block_id": str(c.get("block_id") or ""),
                           "source": "llm"})
    return claims


async def map_extract(service, groups: list[list[dict]], *, level: str = "deep",
                      emit=None, cancelled=None, anchor: dict | None = None) -> tuple[list[dict], dict]:
    """逐组 Map，LLM 唯一路径，失败分级：全部失败/mock=FAILED 报错；
    部分组失败=PARTIAL 继续并标注缺失页，禁止抽取兜底冒充。"""
    if service is None:
        raise PipelineError(
            "LLM 未配置，文献讲义未完成：已停止生成，不会用英文原文碎片冒充讲义。"
            "请配置可用模型（实例 .env）后重试。", status="FAILED")
    claims: list[dict] = []
    failed: list[dict] = []
    sem = asyncio.Semaphore(_LLM_CONCURRENCY)
    done_count = 0

    async def _one(i: int, group: list[dict]):
        nonlocal done_count
        pages = sorted({b["page"] for b in group})
        async with sem:
            err = None
            if cancelled and cancelled():
                raise PipelineError("任务已取消，文献讲义未完成",
                                    status="FAILED")
            try:
                got = await _llm_claims(service, group, level,
                                        (anchor or {}).get("anchor_text", ""))
                if not got:
                    raise RuntimeError("未返回结论")
            except Exception as exc:
                got, err = [], (type(exc).__name__ + chr(58) + chr(32) + str(exc))[:500]
        done_count += 1
        if emit:
            emit({"type": "progress", "step": "retrieve", "done": done_count, "total": len(groups), "error": err, "message": f"精读进度 {done_count}/{len(groups)} 组"
                             f"（第 {pages[0]}–{pages[-1]} 页），"
                             f"本组抽取 {len(got)} 条带引用中文结论"})
        return i, pages, got, err

    results = await asyncio.gather(
        *(_one(i, g) for i, g in enumerate(groups, 1)),
        return_exceptions=True)
    for r in results:                  # 按组序合并，保持确定性
        if isinstance(r, PipelineError):
            raise r
        if isinstance(r, BaseException):
            raise r
        i, pages, got, err = r
        if err is not None:
            failed.append({"group": i, "pages": pages, "error": err})
            if emit:
                emit({"type": "notice",
                      "message": f"精读第 {i}/{len(groups)} 组"
                                 f"（第 {pages[0]}–{pages[-1]} 页）"
                                 "失败，已标记 PARTIAL 并继续其余组"})
        else:
            claims.extend(got)
    if not claims:
        raise PipelineError(
            f"LLM 精读全部 {len(groups)} 组失败，文献讲义未完成：已停止生成，"
            "不产出碎片讲义，请检查模型后重试。失败原因：" + "; ".join(str(x.get("error")) for x in failed), status="FAILED")
    zh = sum(1 for c in claims if len(_CJK.findall(c["claim"])) >= 10)
    if zh / len(claims) < 0.8:
        raise PipelineError(
            f"LLM 结论中文讲解占比仅 {zh}/{len(claims)}，不符合中文讲义要求，"
            "已停止生成，请换可用模型重试。", status="FAILED")
    status = "PARTIAL" if failed else "SUCCESS"
    return claims, {"groups": len(groups),
                    "llm_groups": len(groups) - len(failed),
                    "fallback_groups": 0, "failed_groups": failed,
                    "status": status}


# ------------------------------------------------------------------ Reduce + critique
def reduce_critique(claims: list[dict], blocks: list[dict],
                    pages_total: int) -> dict:
    by_dim: dict[str, list[dict]] = {d: [] for d in DIMENSIONS}
    for c in claims:
        by_dim.setdefault(c.get("dimension") or "主张与证据", []).append(c)
    covered_pages = sorted({c["page"] for c in claims if c.get("page")})
    missing_dims = [d for d in DIMENSIONS if not by_dim.get(d)]
    # 缺维度如实标注，不再用抽取式英文句补漏冒充精读结论
    return {"by_dimension": by_dim, "covered_pages": covered_pages,
            "pages_total": pages_total,
            "page_coverage": round(len(covered_pages) / pages_total, 4)
            if pages_total else 0.0,
            "missing_dimensions": missing_dims}


def _formula_lines(blocks: list[dict]) -> list[dict]:
    out = []
    for b in blocks:
        if b["kind"] == "formula" or _FORMULA_HINT.search(b["text"]):
            for line in re.split(r"(?<=[。.;；])\s+", b["text"]):
                if _FORMULA_HINT.search(line) and 8 < len(line) < 260:
                    out.append({"page": b["page"], "block_id": b["block_id"],
                                "text": line.strip()})
    seen, uniq = set(), []
    for f in out:
        k = _norm(f["text"])[:80]
        if k not in seen:
            seen.add(k)
            uniq.append(f)
    return uniq[:16]


# ------------------------------------------------------------------ 讲义合成（LLM）
async def _llm_text(service, system: str, user: str, what: str) -> str:
    try:
        res = _check_llm_result(await _chat_with_retry(service,
            "reason",
            [{"role": "system", "content": system},
             {"role": "user", "content": user}],
            level="standard"))
    except Exception as exc:
        raise PipelineError(f"LLM 生成{what}失败，文献讲义未完成：{exc}") from exc
    text = (res.get("content") or "").strip()
    if len(_CJK.findall(text)) < 30:
        raise PipelineError(f"LLM 生成{what}不是中文讲解，文献讲义未完成，已停止生成")
    return text


_DIM_SYSTEM = (
    "你是文献精读老师，给没读过原文的普通研究生写中文讲义的一节。"
    "只依据给定的带页码结论与原文引用写作，不得编造原文没有的内容；"
    "结构固定为四小节：小白先懂（生活化类比加一句话结论）、逐条拆解（每条结论讲清因果与证据）、物理图像与边界（图像、适用条件、常见误解）、自测问题（2题，附答题提示）。涉及原图或表格时逐项解读：坐标轴与单位、曲线或行列含义、关键数值、趋势与异常点、能得出与不能得出的结论。先讲清这一维度在说什么、为什么重要，再逐条展开，术语顺手解释，"
    "关键数字和页码要保留（写成「第X页」）。输出 Markdown 正文，不要重复标题，"
    "不要输出英文原文段落，引用只用页码标注。1500-2300 字。"
    "只能讲接地锚里这篇论文，核心术语保留英文原词，"
    "禁止引入给定结论之外的主题、数据集或方法。")
_FORMULA_SYSTEM = (
    "你是物理/理工科老师。逐条解释给定公式：中文读法、逐符号拆解（符号、含义、量纲或单位、变大变小的影响）、"
    "公式在讲什么物理/数学关系、推导链条、极限情形与量纲检查、物理图像、常见误读、汇报时怎么讲。每条公式至少300字。只依据公式本身与页码，"
    "符号含义不确定就明说需对照原文定义，不要编造。输出 Markdown 列表，"
    "每条以「- 第X页」开头，中文为主，禁止输出 LaTeX 命令，公式外观以裁图为准。")
_LOGIC_SYSTEM = (
    "你是文献精读老师。依据给定的九维度中文结论，用中文写清这篇文献的"
    "论证逻辑链：研究问题如何引出方法、方法如何产生证据、证据如何支撑"
    "主张、局限在哪里。先写一段 600-900 字中文讲解，含物理图像、证据强弱与自测问题2题，再输出一个 mermaid "
    "flowchart 代码块，节点用简短中文。不得编造原文没有的环节，"
    "缺失环节在讲解里明说原文未提及。只能讲接地锚里这篇论文，"
    "核心术语保留英文原词，禁止引入给定结论之外的主题。")


async def synthesize_sections(service, review: dict, formulas: list[dict],
                              *, emit=None, anchor: dict | None = None) -> dict:
    """LLM 写讲义正文：九维度讲解 + 公式解释 + 逻辑链。失败即报错。"""
    if service is None:
        raise PipelineError("LLM 未配置，文献讲义未完成，已停止生成")
    sections: dict[str, str] = {}
    degraded: list[str] = []

    async def _safe(system, user, what, fallback):
        try:
            return await _llm_text(service, system, user, what)
        except PipelineError as exc:
            if "LLM未配置" in str(exc):
                raise
            degraded.append(f"{what}: {type(exc).__name__}: {exc}"[:500])
            return fallback + "\n\n（本节 LLM 合成失败，已降级为带引用中文结论清单，状态 DEGRADED。）"

    sem = asyncio.Semaphore(_LLM_CONCURRENCY)

    async def _guarded(system, user, what, fallback):
        async with sem:
            return await _safe(system, user, what, fallback)

    async def _dim_task(dim):
        items = review["by_dimension"].get(dim) or []
        if not items:
            return dim, ("原文未提及这一维度。汇报时如实说明作者没有交代，"
                         "不要替作者补结论；如果被追问，就说需要查原文或"
                         "作者的后续工作。")
        body = "\n".join(
            f"- 结论（第{c['page']}页）：{c['claim']}\n  原文引用：{c['quote']}"
            for c in items[:6])
        fallback = "\n".join(f"- {c['claim']}（第 {c['page']} 页）"
                               for c in items[:6])
        text = await _guarded(
            _DIM_SYSTEM,
            f"{(anchor or {}).get('anchor_text', '')}\n\n维度：{dim}\n{body}",
            f"「{dim}」讲解", fallback)
        if emit:
            emit({"type": "notice", "message": f"讲义合成：{dim} 已写完"})
        return dim, text

    async def _formula_task():
        if not formulas:
            return ""
        body = "\n".join(f"- 第{f['page']}页：{f['text']}" for f in formulas)
        return await _guarded(
            _FORMULA_SYSTEM, body, "公式解释",
            "公式外观见下方裁图，逐条读法需对照原文符号定义表。")

    async def _logic_task():
        logic_body = "\n".join(
            f"## {dim}\n" + "\n".join(
                f"- {c['claim']}（第{c['page']}页）"
                for c in (review["by_dimension"].get(dim) or [])[:4])
            for dim in DIMENSIONS)
        return await _guarded(
            _LOGIC_SYSTEM,
            f"{(anchor or {}).get('anchor_text', '')}\n\n{logic_body}",
            "论证逻辑链",
            "论证链条按研究问题、方法、数据、结果、主张与局限的顺序展开，"
            "每一步的证据页码见各维度一节与证据表。")

    # 九维度 + 公式 + 逻辑链并行（信号量限并发，429 已在 _llm_text 内重试）
    gathered = await asyncio.gather(
        *(_dim_task(d) for d in DIMENSIONS),
        _formula_task(), _logic_task(), return_exceptions=True)
    for r in gathered:
        if isinstance(r, BaseException):
            raise r
    for dim, text in gathered[:len(DIMENSIONS)]:
        sections[dim] = clean_latex(text)
    formula_text = clean_latex(gathered[len(DIMENSIONS)])
    logic_text = clean_latex(gathered[len(DIMENSIONS) + 1])
    return {"dimensions": sections, "formulas": formula_text,
            "logic": logic_text, "degraded_sections": degraded}


# ------------------------------------------------------------------ 讲义组装
def build_lecture(title: str, blocks: list[dict], claims: list[dict],
                  review: dict, stats: dict, *, llm_used: bool = True,
                  sections: dict | None = None,
                  images: list[dict] | None = None) -> str:
    """详细讲义 Markdown：中文讲解为主，引用附后，公式/图表/逻辑链齐全。

    sections 来自 synthesize_sections（正式路径必填）；为 None 时仅作
    结构测试的模板组装，run_pipeline 不会走这条。
    """
    by_dim = review["by_dimension"]
    formulas = _formula_lines(blocks)
    captions = [b for b in blocks
                if b["kind"] in ("figure_caption", "table_caption")][:30]
    images = images or []
    L: list[str] = [f"# {title} · 文献详细讲义", ""]
    L.append("## 这份讲义怎么读")
    L.append(f"- 全文共 {review['pages_total']} 页、{len(blocks)} 个原文块，"
             f"已逐块精读；抽取 {stats.get('claims_kept', len(claims))} 条结论，"
             f"每条都带页码与原文引用，引用校验匹配率 "
             f"{stats.get('citation_match_rate', 0):.0%}，"
             f"页覆盖 {review['page_coverage']:.0%}。")
    L.append("- 读法：每节先读中文讲解讲清意思，再看节末的原文引用核对出处；"
             "术语第一次出现时讲解里会顺手解释，看不懂先回到研究问题一节。")
    L.append("")
    L.append("## 一句话讲清")
    early = sorted((c for c in claims if c["page"] <= 2),
                   key=lambda c: c["page"])
    top = (early[:1] or by_dim.get("研究问题")
           or by_dim.get("主张与证据") or claims[:1])
    L.append(top[0]["claim"] if top else "原文未提及明确的研究问题。")
    if top:
        L.append(f"> 原文（第 {top[0]['page']} 页）：{top[0]['quote']}")
    L.append("")
    for dim in DIMENSIONS:
        L.append(f"## {dim}")
        items = by_dim.get(dim) or []
        if sections and sections.get("dimensions", {}).get(dim):
            L.append(sections["dimensions"][dim])
        elif not items:
            L.append("原文未提及这一维度，汇报时如实说明，不要替作者补结论。")
        else:
            for c in items[:10]:
                L.append(f"- {c['claim']}（第 {c['page']} 页）")
        if items:
            L.append("")
            L.append("本节依据（原文引用）：")
            for c in items[:10]:
                L.append(f"> 原文引用（第 {c['page']} 页）：{c['quote']}")
        L.append("")
    L.append("## 关键公式逐条看")
    if sections and sections.get("formulas"):
        L.append(sections["formulas"])
        L.append("")
        L.append("公式原文清单：")
        for f in formulas:
            L.append(f"- 第 {f['page']} 页：`{f['text']}`")
    elif not formulas:
        L.append("- 全文未检出独立公式行；若原文公式为图片或矢量排版，"
                 "抽取文本里不会出现，汇报时请对照原图。")
    else:
        for f in formulas:
            L.append(f"- 第 {f['page']} 页：`{f['text']}`")
    L.append("")
    L.append("## 图表清单（对照原图讲）")
    if images:
        L.append(f"已按原文 bbox 裁出 {len(images)} 张图（矢量图/表格/公式"
                 "外观裁图，2.5 倍分辨率），嵌入如下。")
        for im in images:
            L.append(f"![{im['name']}]"
                     f"({im['data_uri']})")
            L.append(f"- 上图为{im['name']}（{im['kb']}KB），"
                     f"{im.get('caption', '')[:160]}"
                     "讲解时先说坐标轴/图例，再说趋势与结论。")
    else:
        L.append("- 未能裁出图表（无图题或图形区判定失败），"
                 "请按下面图题的页码对照原文看图，不要凭图题编造图中数据。")
    if not captions:
        L.append("- 全文未检出图题/表题文本；图表可能以图片形式存在，请对照原文图片。")
    for b in captions:
        L.append(f"- 第 {b['page']} 页：{b['text'][:300]}")
    L.append("")
    L.append("## 论证逻辑图")
    if sections and sections.get("logic"):
        L.append(sections["logic"])
    else:
        chain = ["研究问题", "方法", "数据", "结果", "结论与局限"]
        L.append("```mermaid")
        L.append("flowchart TD")
        for i in range(len(chain) - 1):
            L.append(f'  N{i}["{chain[i]}"] --> N{i + 1}["{chain[i + 1]}"]')
        L.append("```")
    L.append("")
    L.append("## 逐页精读（全文覆盖）")
    by_page: dict[int, list[dict]] = {}
    for b in blocks:
        by_page.setdefault(b["page"], []).append(b)
    claims_by_page: dict[int, list[dict]] = {}
    for c in claims:
        claims_by_page.setdefault(c["page"], []).append(c)
    for page in sorted(by_page):
        heads = [b["text"][:80] for b in by_page[page] if b["kind"] == "heading"]
        L.append(f"### 第 {page} 页")
        if heads:
            L.append(f"- 本页小节：{'；'.join(heads[:3])}")
        page_claims = claims_by_page.get(page) or []
        if page_claims:
            for c in page_claims[:4]:
                L.append(f"- {c['claim']}")
        else:
            L.append("- 本页未抽取到带引用结论（多为公式推导/图表/参考文献页），"
                     "汇报被问到时请回原文该页核对。")
    L.append("")
    L.append("## 证据表（结论 → 页码 → 原文）")
    for c in claims[:60]:
        L.append(f"- [{c.get('dimension', '')}] {c['claim']} —— 第 {c['page']} 页，"
                 f"块 {c['block_id']}")
        L.append(f"> 原文引用：{c['quote'][:180]}")
    L.append("")
    L.append("## 组会可讲要点与可能追问")
    L.append("- 先讲研究问题为什么重要，再讲方法与已有工作的区别，最后用结果数字收尾。")
    L.append("- 追问「证据够吗」：回到证据表，逐条报页码；原文未提及的维度直接承认。")
    L.append("- 追问「能复现吗」：看复现性一节，缺参数/代码就如实说缺什么。")
    return "\n".join(L) + "\n"


# ------------------------------------------------------------------ 产物校验
def _pdf_pages(data: bytes) -> int:
    try:
        from pypdf import PdfReader
        return len(PdfReader(BytesIO(data)).pages)
    except Exception:
        return len(re.findall(rb"/Type\s*/Page[^s]", data))


def _pptx_slides(data: bytes) -> int:
    try:
        with zipfile.ZipFile(BytesIO(data)) as z:
            return sum(1 for n in z.namelist()
                       if re.match(r"ppt/slides/slide\d+\.xml$", n))
    except zipfile.BadZipFile:
        return 0


def lecture_quality(lecture_md: str) -> dict:
    """讲义质量指标（DeepSeek 阈值口径；引用行/代码块/图片行不计）。"""
    # 逐页精读/证据表是结构性复述，不计入重复率口径
    lecture_md = (lecture_md or "").split("## 逐页精读")[0]
    body_lines = []
    in_code = False
    for ln in lecture_md.splitlines():
        t = ln.strip()
        if t.startswith("```"):
            in_code = not in_code
            continue
        if in_code or t.startswith(">") or t.startswith("!["):
            continue
        body_lines.append(re.sub(r"data:image/[^)]+", "", t))
    body = "\n".join(body_lines)
    cjk = len(_CJK.findall(body))
    latin = len(re.findall(r"[A-Za-z]", body))
    hyphen_residue = len(re.findall(r"[a-z]{2,}-\s+[a-z]{2,}", body))
    sentences = [x.strip() for x in re.split(r"[。！？.!?\n]", body)
                 if len(x.strip()) >= 12]
    fragments = [x for x in sentences
                 if re.match(r"^[a-z]{1,4}\s", x) and not _CJK.search(x[:20])]
    english = [x for x in sentences
               if len(re.findall(r"[A-Za-z]", x)) >= 20
               and len(re.findall(r"[A-Za-z]", x)) > 2 * len(_CJK.findall(x))]
    # 重复 5-gram：以句为单位的连续 5 句序列重复率（抓整段复制灌水；
    # 字符级 5-gram 对中文自然文本误杀过高，不采用）
    norm_sents = [_norm(x) for x in sentences]
    grams = [tuple(norm_sents[i:i + 5])
             for i in range(max(0, len(norm_sents) - 4))]
    repeated = (1 - len(set(grams)) / len(grams)) if grams else 0.0
    garble = len(re.findall(
        r"\\(frac|sum|int|alpha|beta|gamma|theta|lambda|sqrt|partial)"
        r"|[\x00-\x08\x0b\x0c\x0e-\x1f\ufffd]", body))
    n = len(sentences) or 1
    return {"chinese_chars": cjk, "latin_chars": latin,
            "chinese_ratio": round(cjk / (cjk + latin), 4) if cjk + latin else 0.0,
            "english_fragment_rate": round(len(english) / n, 4),
            "hyphen_residue": hyphen_residue,
            "broken_join_rate": round(hyphen_residue / n, 4),
            "fragment_sentences": len(fragments),
            "sentences": len(sentences),
            "fragment_ratio": round(len(fragments) / n, 4),
            "repeated_5gram_rate": round(repeated, 4),
            "formula_garble_count": garble,
            "formula_garble_rate": round(garble / n, 4)}


def verify_artifacts(pdf: bytes, pptx: bytes, citation_match_rate: float,
                     *, lecture_md: str | None = None,
                     page_coverage: float | None = None,
                     uncovered_pages: list[int] | None = None,
                     min_pdf_pages: int = 10, min_pdf_kb: int = 50,
                     min_ppt_pages: int = 8, min_ppt_kb: int = 30,
                     min_citation: float = 0.95,
                     grounding: dict | None = None,
                     min_chinese_ratio: float = 0.45,
                     max_english_fragment_rate: float = 0.30,
                     max_broken_join_rate: float = 0.05,
                     max_repeated_5gram_rate: float = 0.15,
                     max_fragment_ratio: float = 0.05) -> dict:
    """方案强制校验 + DeepSeek 质量门；失败抛 PipelineError 并带全部指标。"""
    report = {"pdf_pages": _pdf_pages(pdf), "pdf_kb": round(len(pdf) / 1024, 1),
              "ppt_pages": _pptx_slides(pptx),
              "ppt_kb": round(len(pptx) / 1024, 1),
              "citation_match_rate": citation_match_rate,
              "page_coverage": page_coverage,
              "uncovered_pages": uncovered_pages or []}
    fails = []
    if report["pdf_pages"] < min_pdf_pages:
        fails.append(f"讲义 PDF 仅 {report['pdf_pages']} 页（需 ≥{min_pdf_pages}）")
    if report["pdf_kb"] < min_pdf_kb:
        fails.append(f"讲义 PDF 仅 {report['pdf_kb']}KB（需 >{min_pdf_kb}KB）")
    if report["ppt_pages"] < min_ppt_pages:
        fails.append(f"PPT 仅 {report['ppt_pages']} 页（需 ≥{min_ppt_pages}）")
    if report["ppt_kb"] < min_ppt_kb:
        fails.append(f"PPT 仅 {report['ppt_kb']}KB（需 >{min_ppt_kb}KB）")
    if citation_match_rate < min_citation:
        fails.append(f"引用可追溯率 {citation_match_rate:.0%}（需 ≥{min_citation:.0%}）")
    if page_coverage is not None and page_coverage < 1.0:
        fails.append(f"逐页覆盖率 {page_coverage:.0%}（需 =100%），"
                     f"UNCOVERED 页：{uncovered_pages}")
    if lecture_md is not None:
        q = lecture_quality(lecture_md)
        report.update(q)
        if q["chinese_ratio"] < min_chinese_ratio:
            fails.append(f"中文覆盖率仅 {q['chinese_ratio']:.0%}"
                         f"（需 ≥{min_chinese_ratio:.0%}，疑似英文碎片冒充讲义）")
        if q["english_fragment_rate"] > max_english_fragment_rate:
            fails.append(f"连续英文片段率 {q['english_fragment_rate']:.0%}"
                         f"（需 ≤{max_english_fragment_rate:.0%}）")
        if q["broken_join_rate"] > max_broken_join_rate:
            fails.append(f"断词拼接率 {q['broken_join_rate']:.0%}"
                         f"（需 ≤{max_broken_join_rate:.0%}，疑似双栏串行）")
        if q["repeated_5gram_rate"] > max_repeated_5gram_rate:
            fails.append(f"重复 5-gram 率 {q['repeated_5gram_rate']:.0%}"
                         f"（需 ≤{max_repeated_5gram_rate:.0%}，疑似灌水重复）")
        if q["formula_garble_count"] > 0:
            fails.append(f"公式乱码 {q['formula_garble_count']} 处（需 =0，"
                         "未经渲染验证的 LaTeX 不进讲义）")
        if q["fragment_ratio"] > max_fragment_ratio:
            fails.append(f"残句比例 {q['fragment_ratio']:.0%}"
                         f"（需 ≤{max_fragment_ratio:.0%}）")
    if grounding is not None:
        report["grounding"] = grounding
        if not grounding.get("ok", True):
            fails.append(
                f"语义接地失败：核心术语覆盖率 "
                f"{(grounding.get('term_coverage') or 0):.0%}"
                f"（缺 {grounding.get('missing_terms')}），"
                f"外来术语率 {(grounding.get('foreign_term_rate') or 0):.0%}，"
                "讲义疑似跑题/幻觉，已判 FAILED 并保留产物排查")
    report["ok"] = not fails
    report["fails"] = fails
    if fails:
        raise PipelineError("产物校验未通过：" + "；".join(fails)
                            + f"（指标 {report}）", status="FAILED",
                            report=report)
    return report


# ------------------------------------------------------------------ 全程
async def run_pipeline(*, title: str, path: str | None = None, ext: str = "pdf",
                       text: str | None = None, service=None,
                       level: str = "deep", emit=None, cancelled=None,
                       pdf_engine: str = "auto", **verify_kwargs) -> dict:
    """读完 → Map → Reduce/critique → 中文讲义合成 → PDF → PPT → 校验。

    LLM 不可用直接报错（见 map_extract），不产出抽取式碎片讲义。
    """
    from . import pdf_report, ppt_report

    def note(msg: str):
        if emit:
            emit({"type": "notice", "message": msg})

    if service is None:
        raise PipelineError(
            "LLM 未配置，文献讲义未完成：已停止生成，不会用英文原文碎片冒充讲义。"
            "请配置可用模型（实例 .env）后重试。")
    if text is not None:
        from .storage import _split_plain
        pages = _split_plain(clean_text(text))
    else:
        pages = await asyncio.to_thread(read_pages, path, ext)
    blocks = build_blocks(pages)
    covered = {b["page"] for b in blocks}
    uncovered = [i for i in range(1, len(pages) + 1) if i not in covered]
    chunk_coverage = round(len(covered) / len(pages), 4) if pages else 0.0
    if uncovered:
        raise PipelineError(
            f"逐页覆盖率 {chunk_coverage:.0%}（需 =100%），UNCOVERED 页："
            f"{uncovered}（疑似扫描/纯图页），已停止生成避免漏读。",
            status="FAILED")
    if not blocks or sum(len(b["text"]) for b in blocks) < 40:
        raise PipelineError("文献没有可读正文（疑似扫描件），请改用文字版 PDF 或粘贴全文")
    anchor = extract_anchor(title, pages, blocks)
    note(f"接地锚：{anchor['paper_title'][:60]}，核心术语 "
         f"{'、'.join(anchor['core_terms'][:8])}")
    groups = group_blocks(blocks)
    note(f"已解析全文 {len(pages)} 页 / {len(blocks)} 块，分 {len(groups)} 组逐块精读")
    raw_claims, map_stats = await map_extract(
        service, groups, level=level, emit=emit, cancelled=cancelled,
        anchor=anchor)
    claims, cite_stats = verify_claims(raw_claims, blocks)
    seen_claims, deduped = set(), []
    for c in claims:                     # 组间重叠块的重复结论去重
        key = (c["block_id"], _norm(c["quote"])[:80])
        if key not in seen_claims:
            seen_claims.add(key)
            deduped.append(c)
    claims = deduped
    if not claims:
        raise PipelineError("抽取结论全部未通过引用校验，已停止生成，避免无据讲义")
    review = reduce_critique(claims, blocks, len(pages))
    note(f"Reduce 完成：页覆盖 {review['page_coverage']:.0%}，"
         f"缺失维度 {review['missing_dimensions'] or '无'}，"
         f"引用匹配率 {cite_stats['citation_match_rate']:.0%}")
    formulas = _formula_lines(blocks)
    note("正在合成中文讲义（九维度讲解 + 公式解释 + 论证逻辑链）…")
    sections = await synthesize_sections(service, review, formulas,
                                         emit=emit, anchor=anchor)
    sections_text = "\n".join(
        list(sections.get("dimensions", {}).values())
        + [sections.get("logic", ""), sections.get("formulas", "")])
    grounding = grounding_check(sections_text, claims, anchor)
    note(f"语义接地：核心术语覆盖率 "
         f"{(grounding.get('term_coverage') or 0):.0%}，"
         f"外来术语率 {(grounding.get('foreign_term_rate') or 0):.0%}")
    images = await asyncio.to_thread(extract_images, path) \
        if path and ext == "pdf" else []
    lecture = clean_latex(build_lecture(
        title, blocks, claims, review, cite_stats,
        llm_used=True, sections=sections, images=images))
    if emit:
        emit({"type": "content", "delta": lecture})
    note("讲义已生成，正在渲染 PDF 并由讲义大纲生成 PPT…")
    pdf, engine = await asyncio.to_thread(
        pdf_report.generate_pdf, lecture,
        {"title": f"{title} · 文献详细讲义", "subtitle": "ZhenZhi-Agent 文献流水线"},
        pdf_engine)
    ppt_source = lecture.split("## 逐页精读")[0]
    ppt_source = "\n".join(
        ln for ln in ppt_source.splitlines()
        if "原文引用" not in ln and not ln.startswith(">")
        and not ln.startswith("!["))
    ppt_images = [im for im in images if im.get("kind") in ("figure", "table")][:12] \
        or images[:4]
    pptx = await asyncio.to_thread(
        ppt_report.build_pptx, ppt_source, "由详细讲义自动映射生成 · 请核对原文",
        ppt_images)
    status = map_stats.get("status", "SUCCESS")
    if sections.get("degraded_sections") and status == "SUCCESS":
        status = "DEGRADED"
    summary = {"status": status, "pages_total": len(pages),
               "blocks_total": len(blocks), "chunk_page_coverage": chunk_coverage,
               "uncovered_pages": uncovered,
               "claim_page_coverage": review["page_coverage"],
               "missing_dimensions": review["missing_dimensions"],
               "failed_groups": map_stats.get("failed_groups", []),
               "degraded_sections": sections.get("degraded_sections", []),
               "images_cropped": len(images),
               "paper_title": anchor["paper_title"],
               "core_terms": anchor["core_terms"],
               "grounding": grounding,
               "cite_stats": cite_stats, "verify": None}
    result = {"lecture_md": lecture, "pdf": pdf, "pdf_engine": engine,
              "pptx": pptx, "claims": claims, "review": review,
              "map_stats": map_stats, "cite_stats": cite_stats,
              "verify": None, "pages_total": len(pages),
              "blocks_total": len(blocks), "images_extracted": len(images),
              "status": status, "summary": summary}
    try:
        report = verify_artifacts(pdf, pptx, cite_stats["citation_match_rate"],
                                  lecture_md=lecture,
                                  page_coverage=chunk_coverage,
                                  uncovered_pages=uncovered,
                                  grounding=grounding, **verify_kwargs)
    except PipelineError as exc:
        # 校验失败也保留产物供排查（状态如实 FAILED/PARTIAL，不冒充成功）
        fail_status = "PARTIAL" if status in ("PARTIAL", "DEGRADED") \
            else "FAILED"
        summary["status"] = fail_status
        summary["verify"] = exc.report
        summary["verify_fails"] = (exc.report or {}).get("fails", [])
        result["status"] = fail_status
        result["verify"] = exc.report
        note(f"产物校验未通过（状态 {fail_status}），讲义/PDF/PPT 已保留"
             "供排查：" + "；".join(summary["verify_fails"]))
        raise PipelineError(str(exc), status=fail_status,
                            artifacts=result, report=exc.report) from exc
    summary["verify"] = report
    result["verify"] = report
    note(f"产物校验通过：讲义 PDF {report['pdf_pages']} 页/{report['pdf_kb']}KB，"
         f"PPT {report['ppt_pages']} 页/{report['ppt_kb']}KB，"
         f"引用匹配率 {report['citation_match_rate']:.0%}，"
         f"中文覆盖率 {report.get('chinese_ratio', 0):.0%}，状态 {status}")
    return result


def mineru_parse(path: str):
    # MinerU-compatible entry: no MinerU installed, use PyMuPDF column-aware pages; None on failure so storage falls back to pypdf.
    return _pymupdf_pages(path)
