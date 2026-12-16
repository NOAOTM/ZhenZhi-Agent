"""报告 PDF 渲染：WeasyPrint（排版好）优先，缺系统库时自动降级到 matplotlib 纯文本分页。

4 核 8G 的机器上 PDF 渲染是 CPU 活，所以对外只暴露异步入口：
全局并发 1，MemAvailable 低于阈值时排队等待，不在请求线程里同步阻塞。
"""
import asyncio
import io
import logging
import re
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("keyan.pdf_report")

A4 = (595.28, 841.89)          # pt
MARGIN = (56, 62)             # 左右 / 上下
CJK = re.compile("[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff"
                 "\u3040-\u30ff\uac00-\ud7af\uff00-\uffef]")
# 注意：fonts-noto-cjk 是 TTC 集合，matplotlib 只注册其中一个字面
# （通常是 JP），所以 SC 找不到时必须能退到 JP，字形仍覆盖常用汉字。
_CJK_FONTS = ["Noto Sans CJK SC", "Noto Sans CJK JP", "Noto Sans SC",
              "Source Han Sans SC", "Source Han Sans CN",
              "Microsoft YaHei", "SimHei", "WenQuanYi Micro Hei",
              "WenQuanYi Zen Hei", "PingFang SC"]

_pdf_sem = asyncio.Semaphore(1)


class PdfError(Exception):
    """中文提示，前端折叠面板直接展示。"""


# ------------------------------------------------------------------ 资源护栏

def available_mem_mb() -> float | None:
    """读 /proc/meminfo（Linux）；Windows/macOS 返回 None，表示无法判定。"""
    p = Path("/proc/meminfo")
    if not p.is_file():
        return None
    try:
        for line in p.read_text(encoding="utf-8", errors="replace").splitlines():
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / 1024.0
    except Exception as exc:
        logger.debug("MemAvailable 读取失败: %s", exc)
    return None


async def wait_for_memory(limit_mb: int, wait_seconds: float = 90.0) -> str:
    """内存不足时排队而不是并发跑；返回要透给前端的提示（可能为空串）。"""
    notice = ""
    deadline = time.monotonic() + wait_seconds
    while True:
        mem = available_mem_mb()
        if mem is None or mem >= limit_mb:
            return notice
        if not notice:
            notice = f"服务器可用内存 {int(mem)}MB 低于 {limit_mb}MB，PDF 渲染排队等待中……"
            logger.warning("PDF 渲染排队：MemAvailable=%.0fMB", mem)
        if time.monotonic() >= deadline:
            raise PdfError(f"服务器可用内存持续低于 {limit_mb}MB，已跳过 PDF 导出"
                           "（报告正文与逻辑图仍然可用，可稍后重试导出）。")
        await asyncio.sleep(4.0)


def pdf_lock() -> asyncio.Semaphore:
    """全局同一时刻只允许 1 个 PDF 渲染任务。"""
    return _pdf_sem


_weasy_ready: bool | None = None


def weasyprint_ready() -> bool:
    """首次探测后缓存：告诉 /health 本机到底能不能走 WeasyPrint 排版链路。"""
    global _weasy_ready
    if _weasy_ready is None:
        try:
            import weasyprint  # noqa: F401
            _weasy_ready = True
        except Exception as exc:
            logger.info("WeasyPrint 不可用（将使用 matplotlib 排版）：%s", exc)
            _weasy_ready = False
    return _weasy_ready


# ------------------------------------------------------------------ Markdown 拆分

fs_of = lambda kind: {"h1": 13.0, "h2": 11.4, "h3": 10.6}.get(kind, 10.2)  # noqa: E731
_BOLD = re.compile(r"\*\*([^*]+)\*\*")
_EM = re.compile(r"(?<![\w*])[*_]([^*_\n]+)[*_](?![\w*])")
_INLINE_CODE = re.compile(r"`([^`]+)`")
_LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)[^)]*\)")
_IMG = re.compile(r"!\[[^\]]*\]\([^)]*\)")


def text_width(s: str, fs: float) -> float:
    """粗略行宽：CJK 按 1em，ASCII 按 0.55em，其它按 0.62em。"""
    w = 0.0
    for ch in s:
        if CJK.match(ch):
            w += fs
        elif ch.isascii():
            w += fs * 0.55
        else:
            w += fs * 0.62
    return w


def wrap(s: str, fs: float, max_w: float) -> list[str]:
    """按显示宽度折行；英文优先在空格处断，中文可任意断。"""
    if not s:
        return [""]
    lines: list[str] = []
    cur = ""
    for ch in s:
        if ch == "\n":
            lines.append(cur)
            cur = ""
            continue
        if cur and text_width(cur + ch, fs) > max_w:
            if not CJK.match(ch) and " " in cur:
                head, _, tail = cur.rpartition(" ")
                lines.append(head.rstrip())
                cur = (tail + ch).lstrip()
            else:
                lines.append(cur)
                cur = ch
        else:
            cur += ch
    lines.append(cur)
    return lines


def plain(s: str) -> str:
    """去掉行内标记：matplotlib 分支只需要纯文本。"""
    s = _IMG.sub("", s)
    s = _LINK.sub(r"\1（\2）", s)
    s = _BOLD.sub(r"\1", s)
    s = _INLINE_CODE.sub(r"\1", s)
    s = _EM.sub(r"\1", s)
    return s.replace("\r", "").strip()


def to_blocks(markdown_text: str) -> list[tuple[str, str]]:
    """把 Markdown 拆成 (类型, 文本)：h1/h2/h3/p/bullet/ol/code/table/hr。"""
    blocks: list[tuple[str, str]] = []
    in_code = False
    fence: list[str] = []
    for raw in (markdown_text or "").replace("\r\n", "\n").split("\n"):
        t = raw.strip()
        if t.startswith("```"):
            if in_code:
                blocks.append(("code", "\n".join(fence)))
                fence = []
                in_code = False
            else:
                in_code = True
            continue
        if in_code:
            fence.append(raw)
            continue
        if not t:
            continue
        if t.startswith("#"):
            level = len(t) - len(t.lstrip("#"))
            head = plain(t.lstrip("#").strip())
            blocks.append(("h1" if level <= 2 else "h2" if level == 3 else "h3", head))
        elif t in ("---", "***", "___"):
            blocks.append(("hr", ""))
        elif t.startswith("|") and t.count("|") >= 2:
            cells = [plain(c.strip()) for c in t.strip("|").split("|")]
            if all(set(c) <= set("-: ") for c in cells):
                continue
            blocks.append(("table", "  |  ".join(cells)))
        elif re.match(r"^[-*+]\s+", t):
            blocks.append(("bullet", plain(re.sub(r"^[-*+]\s+", "", t))))
        elif re.match(r"^\d+[.)]\s+", t):
            blocks.append(("ol", re.sub(r"^(\d+)[.)]\s+", r"\1. ", t)))
        else:
            blocks.append(("p", plain(t)))
    if in_code and fence:
        blocks.append(("code", "\n".join(fence)))
    return blocks


_ID = re.compile(r"^[A-Za-z_][\w-]*")
_LABEL = re.compile(r"[\[\(\{]\"?([^\"\]\)\{]*?)\"?[\]\)\}\]]")


def mermaid_to_text(code: str) -> list[str]:
    """把 flowchart 的边读成「A → B」文字版：矢量图渲染不了时 PDF 里仍有可读链路。"""
    labels: dict[str, str] = {}

    def name(tok: str) -> str:
        tok = tok.strip()
        ident = _ID.match(tok)
        if not ident:
            return tok[:24]
        key = ident.group()
        lbl = _LABEL.search(tok[len(key):])
        if lbl and lbl.group(1).strip():
            labels[key] = lbl.group(1).strip()[:24]
        return labels.get(key, key)

    edges: list[str] = []
    for line in (code or "").splitlines():
        t = line.strip().rstrip(";")
        if not t or t.lower().startswith(("flowchart", "graph ", "subgraph", "end", "classdef",
                                          "style", "linkstyle", "%%")):
            continue
        m = re.match(r"^(.*?)\s*-{1,3}>?\s*(\|[^|]*\|)?\s*(.+)$", t)
        if not m:
            continue
        src, lbl, dst = name(m.group(1)), (m.group(2) or "").strip("|").strip(), name(m.group(3))
        if not src or not dst:
            continue
        edges.append(f"{src} →{' [' + lbl + ']' if lbl else ''} {dst}")
        if len(edges) >= 40:
            break
    return edges


# ------------------------------------------------------------------ HTML / WeasyPrint

_RAW_TAG = re.compile(r"<(?=[A-Za-z/!?])")


def _escape_raw_html(md: str) -> str:
    """围栏外转义裸标签：报告正文来自模型输出，不给它注入 HTML 的机会。"""
    out: list[str] = []
    in_fence = False
    for line in (md or "").split("\n"):
        if line.strip().startswith("```"):
            in_fence = not in_fence
        elif not in_fence:
            line = _RAW_TAG.sub("&lt;", line)
        out.append(line)
    return "\n".join(out)


_CSS = """
@page { size: A4; margin: 20mm 16mm 18mm 16mm;
        @bottom-center { content: "第 " counter(page) " 页 / 共 " counter(pages) " 页";
                         font-size: 9pt; color: #6b7280; }
        @top-right { content: "真知 Agent · 深度文献分析报告"; font-size: 8.5pt; color: #9ca3af; } }
body { font-family: "Noto Sans CJK SC", "Source Han Sans SC", sans-serif;
       font-size: 10.5pt; line-height: 1.72; color: #1f2937; }
h1.doc { font-size: 19pt; margin: 0 0 4pt; color: #123a68; }
.meta { font-size: 9pt; color: #6b7280; border-bottom: 1.2pt solid #d8e0ea;
        padding-bottom: 8pt; margin-bottom: 14pt; }
h2 { font-size: 13.5pt; margin: 16pt 0 6pt; color: #123a68;
     border-left: 3.5pt solid #2e7d5b; padding-left: 7pt; }
h3 { font-size: 11.5pt; margin: 11pt 0 4pt; color: #1f2937; }
p { margin: 0 0 7pt; text-align: justify; }
ul, ol { margin: 0 0 8pt 16pt; padding: 0; }
li { margin-bottom: 3pt; }
code, pre { font-family: "DejaVu Sans Mono", monospace; }
pre { background: #f5f7fa; border: 0.6pt solid #dfe5ec; border-radius: 4pt;
      padding: 8pt; font-size: 8.6pt; white-space: pre-wrap; word-break: break-all; }
table { width: 100%; border-collapse: collapse; margin: 6pt 0 10pt; font-size: 9.2pt; }
th, td { border: 0.6pt solid #d8e0ea; padding: 4pt 6pt; text-align: left; }
th { background: #eef2f7; }
a { color: #1d4ed8; word-break: break-all; }
.mermaid-note { background: #f7f4fb; border: 0.6pt solid #e2d9f0; border-radius: 4pt;
                padding: 8pt 10pt; font-size: 9.2pt; }
"""

_TMPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>{{ title }}</title>
<style>{{ css }}</style></head>
<body>
<h1 class="doc">{{ title }}</h1>
<div class="meta">
  生成时间：{{ generated_at }}<br/>
  分析请求：{{ query }}<br/>
  {% if model %}模型：{{ model }}{% endif %}
  {% if sources %} · 联网检索 {{ sources|length }} 条来源{% endif %}
  {% if files %} · 文献：{{ files|join('、') }}{% endif %}
</div>
{{ body }}
{% if mermaid %}
<h2>附录 · 论证逻辑图</h2>
{% if svg %}{{ svg }}
{% else %}<div class="mermaid-note">下图为 Mermaid 源码（未启用服务器矢量渲染时以代码块给出），
报告页会把它渲染成流程图。文字版链路：<br/>
{% for e in mermaid_edges %}· {{ e }}<br/>{% endfor %}
</div>
<pre>{{ mermaid }}</pre>
{% endif %}{% endif %}
{% if refs %}<h2>参考来源</h2><ol class="refs">
{% for r in refs %}<li>{{ r.title }} — <a href="{{ r.url }}">{{ r.url }}</a></li>{% endfor %}
</ol>{% endif %}
</body></html>
"""


def build_html(markdown_text: str, meta: dict[str, Any]) -> str:
    from jinja2 import Template
    from markdown import markdown as md_to_html
    body = md_to_html(_escape_raw_html(markdown_text),
                      extensions=["extra", "sane_lists", "fenced_code"])
    return Template(_TMPL).render(
        css=_CSS,
        title=meta.get("title") or "深度文献分析报告",
        generated_at=meta.get("generated_at") or "",
        query=(meta.get("query") or "")[:300],
        model=meta.get("model") or "",
        sources=meta.get("sources") or [],
        files=meta.get("files") or [],
        refs=meta.get("sources") or [],
        body=body,
        mermaid=meta.get("mermaid") or "",
        mermaid_edges=mermaid_to_text(meta.get("mermaid") or ""),
        svg=meta.get("svg") or "",
    )


def _pdf_via_weasyprint(html: str) -> bytes:
    from weasyprint import HTML
    return HTML(string=html).write_pdf()


def pick_cjk_font() -> str:
    """返回第一个可用的中文字体名，找不到回空串（PDF 会出现豆腐块，需如实提示）。"""
    try:
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib import font_manager
    except Exception:
        return ""
    for cand in _CJK_FONTS:
        try:
            if font_manager.findfont(cand, fallback_to_default=False):
                return cand
        except Exception:
            continue
    return ""


def _pdf_via_matplotlib(blocks: list[tuple[str, str]], meta: dict[str, Any]) -> bytes:
    """纯 matplotlib 文本分页：不依赖 Pango/GTK，Windows 与精简容器都能跑。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages
    from matplotlib.patches import Rectangle

    font = pick_cjk_font()
    if font:
        matplotlib.rcParams["font.family"] = "sans-serif"
        matplotlib.rcParams["font.sans-serif"] = [font, "DejaVu Sans"]
    matplotlib.rcParams["axes.unicode_minus"] = False

    fs, blue, ink, mute, accent = 10.2, "#123a68", "#1f2937", "#6b7280", "#2e7d5b"
    max_w = A4[0] - 2 * MARGIN[0]
    top, bottom = MARGIN[1] + 18, A4[1] - MARGIN[1] - 10
    buf = io.BytesIO()
    pages = PdfPages(buf)          # 一个 figure 只能出一页，分页必须靠 PdfPages
    state = {"fig": None, "ax": None, "page": 0, "y": top}

    def new_page() -> None:
        if state["fig"] is not None:
            pages.savefig(state["fig"])
            plt.close(state["fig"])
        state["page"] += 1
        fig = plt.figure(figsize=(A4[0] / 72, A4[1] / 72), dpi=72)
        ax = fig.add_axes([0, 0, 1, 1])
        ax.set_xlim(0, A4[0])
        ax.set_ylim(A4[1], 0)
        ax.axis("off")
        state["fig"], state["ax"], state["y"] = fig, ax, top
        stamp(ax, state["page"])

    def stamp(ax, page: int) -> None:
        ax.text(A4[0] / 2, A4[1] - MARGIN[1] / 2, f"第 {page} 页", ha="center",
                va="center", fontsize=8, color=mute)
        ax.text(A4[0] - MARGIN[0], MARGIN[1] / 2, "真知 Agent · 深度文献分析报告",
                ha="right", va="center", fontsize=7.5, color="#9ca3af")

    def ensure(h: float) -> None:
        if state["y"] + h > bottom:
            new_page()
            state["y"] = top

    def draw(txt: str, size: float, color: str, weight: str = "normal",
             indent: float = 0.0, gap: float = 2.0) -> None:
        for ln in wrap(txt, size, max_w - indent):
            ensure(size * 1.5)
            state["ax"].text(MARGIN[0] + indent, state["y"] + size, ln, fontsize=size,
                             color=color, fontweight=weight, ha="left", va="baseline")
            state["y"] += size * 1.5
        state["y"] += gap

    new_page()
    title = meta.get("title") or "深度文献分析报告"
    draw(title, 17, blue, "bold", gap=1)
    stamp_line = f"生成时间 {meta.get('generated_at', '')}"
    if meta.get("model"):
        stamp_line += f" · 模型 {meta['model']}"
    if meta.get("sources"):
        stamp_line += f" · 联网检索 {len(meta['sources'])} 条来源"
    draw(stamp_line, 8.4, mute, gap=1)
    ensure(12)
    state["ax"].plot([MARGIN[0], A4[0] - MARGIN[0]], [state["y"], state["y"]],
                     color="#d8e0ea", lw=1.1)
    state["y"] += 14

    for kind, txt in blocks:
        ax = state["ax"]
        if kind in ("h1", "h2", "h3"):
            ensure(24)
            if kind == "h1":
                ax.add_patch(Rectangle((MARGIN[0], state["y"] + 1), 3, 14,
                                       facecolor=accent, edgecolor="none"))
                draw(txt, fs_of(kind), blue, "bold", indent=8, gap=4)
            else:
                draw(txt, fs_of(kind), blue if kind == "h2" else ink, "bold", gap=3)
        elif kind == "bullet":
            ensure(fs * 1.5)
            ax.text(MARGIN[0] + 1, state["y"] + fs, "•", fontsize=fs, color=accent)
            draw(txt, fs, ink, indent=13, gap=1)
        elif kind == "ol":
            draw(txt, fs, ink, indent=13, gap=1)
        elif kind == "table":
            for ln in wrap(txt, 9.0, max_w - 8):
                ensure(14)
                ax.add_patch(Rectangle((MARGIN[0], state["y"]), max_w, 13,
                                       facecolor="#f5f7fa", edgecolor="#dfe5ec", lw=0.5))
                ax.text(MARGIN[0] + 4, state["y"] + 9.6, ln, fontsize=9, color=ink)
                state["y"] += 14
            state["y"] += 3
        elif kind == "code":
            for ln in txt.split("\n"):
                for piece in wrap(ln, 8.4, max_w - 16) or [""]:
                    ensure(12.5)
                    ax.add_patch(Rectangle((MARGIN[0], state["y"]), max_w, 12,
                                           facecolor="#f5f7fa", edgecolor="none"))
                    ax.text(MARGIN[0] + 8, state["y"] + 9, piece, fontsize=8.4,
                            family="DejaVu Sans Mono", color="#374151")
                    state["y"] += 12.5
            state["y"] += 6
        elif kind == "hr":
            ensure(12)
            ax.plot([MARGIN[0], A4[0] - MARGIN[0]], [state["y"] + 4, state["y"] + 4],
                    color="#e5e7eb", lw=0.8)
            state["y"] += 12
        else:
            draw(txt, fs, ink, gap=2)

    if state["fig"] is not None:
        pages.savefig(state["fig"])
        plt.close(state["fig"])
    pages.close()
    if not font:
        meta["font_warning"] = "服务器未安装中文字体（fonts-noto-cjk），PDF 里的中文可能出现方块"
    return buf.getvalue()


# ------------------------------------------------------------------ 对外入口

def generate_pdf(markdown_text: str, meta: dict[str, Any],
                 engine: str = "auto") -> tuple[bytes, str]:
    """返回 (PDF 字节, 实际引擎)。两条链路都失败时抛 PdfError（中文提示）。"""
    want_weasy = engine in ("auto", "weasyprint")
    if want_weasy:
        html = build_html(markdown_text, meta)
        try:
            return _pdf_via_weasyprint(html), "weasyprint"
        except Exception as exc:
            if engine == "weasyprint":
                raise PdfError(
                    "PDF 渲染环境未就绪，请检查 fonts-noto-cjk 与 pango 依赖"
                    "（容器内需 apt 安装 libpango-1.0-0 / libpangocairo-1.0-0 / "
                    f"libgdk-pixbuf-2.0-0 / libharfbuzz0b）。原始错误："
                    f"{type(exc).__name__}: {exc}") from exc
            logger.warning("WeasyPrint 渲染失败，降级 matplotlib：%s", exc)
    if engine in ("auto", "matplotlib"):
        try:
            return _pdf_via_matplotlib(to_blocks(markdown_text), meta), "matplotlib"
        except Exception as exc:
            logger.exception("matplotlib PDF 渲染失败")
            raise PdfError(f"PDF 渲染失败：{type(exc).__name__}: {exc}") from exc
    raise PdfError(f"未知的 PDF_ENGINE 配置：{engine}")
