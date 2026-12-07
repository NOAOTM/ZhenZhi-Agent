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
_CJK_FONTS = ["Noto Sans CJK SC", "Noto Sans CJK JP", "Source Han Sans SC",
              "Microsoft YaHei", "SimHei", "WenQuanYi Zen Hei", "PingFang SC"]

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


_cjk_font_cache: tuple[str, str] | None = None


def cjk_font() -> tuple[str, str]:
    """(可用中文字体名, 探测说明)。找不到返回 ("", 原因)——绝不假装找到了。

    基线 §6-C2 的问题在这里：`font_warning` 原先只有 matplotlib 分支会写，
    WeasyPrint 那条路根本没探测过字体。所以字体状态统一由本函数出，
    两条链路都能引用；但**真正的判据是渲染后的文本层自检**（见 verify_chinese），
    字体名匹配只代表「大概率能渲染」。
    """
    global _cjk_font_cache
    if _cjk_font_cache is not None:
        return _cjk_font_cache
    try:
        import matplotlib
        matplotlib.use("Agg")
        from matplotlib import font_manager
    except Exception as exc:
        _cjk_font_cache = ("", f"字体探测不可用（matplotlib 未就绪：{type(exc).__name__}）")
        return _cjk_font_cache
    try:
        installed = {(f.name or "").strip() for f in font_manager.fontManager.ttflist}
    except Exception as exc:
        _cjk_font_cache = ("", f"字体列表读取失败：{type(exc).__name__}")
        return _cjk_font_cache
    alias = {"microsoft yahei": "Microsoft YaHei", "simhei": "SimHei",
             "pingfang sc": "PingFang SC", "wenquanyi micro hei": "WenQuanYi Micro Hei"}
    for cand in _CJK_FONTS:
        named = alias.get(cand.lower(), cand)
        try:
            if font_manager.findfont(named, fallback_to_default=False) or named in installed:
                _cjk_font_cache = (named, "命中已安装 CJK 字体")
                return _cjk_font_cache
        except Exception:
            if named in installed:
                _cjk_font_cache = (named, "命中已安装 CJK 字体")
                return _cjk_font_cache
    _cjk_font_cache = ("", "系统字体列表里没有已知的 CJK 字体")
    logger.warning("未探测到中文字体，PDF 中文可能渲染为方块：%s", sorted(installed)[:8])
    return _cjk_font_cache


def pick_cjk_font() -> str:
    """返回第一个可用的中文字体名，找不到回空串（PDF 会出现豆腐块，需如实提示）。"""
    return cjk_font()[0]


# ---------------------------------------------------------- 中文可提取性自检

def extract_text(pdf: bytes) -> tuple[str, str]:
    """把 PDF 的文本层读回来，返回 (文本, 失败原因)。

    任务书 §3.10 要求「用 pdftotext 或等价工具」验证中文可提取。这里用 pypdf 在进程内
    读，原因有二：服务器镜像里不保证有 poppler 可执行文件，而且子进程多一条攻击面。
    pypdf 读的是同一层文本，判据等价；这条差异在 docs/PDF_REPORT.md 里如实写明。
    """
    try:
        from pypdf import PdfReader
    except Exception as exc:
        return "", f"缺少 pypdf，无法自检（{type(exc).__name__}）"
    try:
        reader = PdfReader(io.BytesIO(pdf))
        return "\n".join((pg.extract_text() or "") for pg in reader.pages), ""
    except Exception as exc:
        return "", f"PDF 文本层读取失败：{type(exc).__name__}: {exc}"


def verify_chinese(pdf: bytes, meta: dict[str, Any]) -> dict[str, Any]:
    """渲染后自检：中文是否真的能从 PDF 里读出来（结果写进 meta，供日志与 /health 追溯）。

    三种「读不到」必须分开：没装 pypdf（未检）、文本层为空（字体缺或整页是图）、
    有文本但没中文（字体把 CJK 全丢了）。第三种最阴——文件看着正常，打开全是豆腐块。
    """
    sample = " ".join(str(meta.get(k) or "") for k in ("title", "query")) or "深度文献分析报告"
    want = [ch for ch in sample if CJK.match(ch)][:8]
    text, why = extract_text(pdf)
    found = len(CJK.findall(text))
    if why:
        status, note = "unchecked", why
    elif not text.strip():
        status, note = "no_text", "PDF 没有可读文本层，中文无法提取（多为缺 CJK 字体）"
    elif found == 0:
        status, note = "no_cjk", f"提取到 {len(text)} 字符但没有一个中文字符，疑似缺 CJK 字体"
    elif want and not any(ch in text for ch in want):
        status, note = "partial", "标题/正文里的中文字符未出现在文本层，建议抽查 PDF"
    else:
        status, note = "ok", f"提取到 {found} 个中文字符"
    out = {"status": status, "cjk_chars": found, "text_chars": len(text), "note": note}
    logger.info("PDF 中文自检 status=%s detail=%s", status, note)
    if status in ("no_text", "no_cjk"):
        base = str(meta.get("font_warning") or "")
        meta["font_warning"] = (base + "；" if base else "") + \
            f"{note}。请安装 fonts-noto-cjk（Debian/Ubuntu：apt install fonts-noto-cjk）"
    meta["extract"] = out
    return out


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
@page :first { margin: 26mm 18mm;
        @bottom-center { content: ""; } @top-right { content: ""; } }
body { font-family: "Noto Sans CJK SC", "Source Han Sans SC", sans-serif;
       font-size: 10.5pt; line-height: 1.72; color: #1f2937; }
h1.doc { font-size: 19pt; margin: 0 0 4pt; color: #123a68; }
.meta { font-size: 9pt; color: #6b7280; border-bottom: 1.2pt solid #d8e0ea;
        padding-bottom: 8pt; margin-bottom: 14pt; }
h2 { font-size: 13.5pt; margin: 16pt 0 6pt; color: #123a68;
     border-left: 3.5pt solid #2e7d5b; padding-left: 7pt; bookmark-level: 1;
     bookmark-label: content(); break-after: avoid; }
h3 { font-size: 11.5pt; margin: 11pt 0 4pt; color: #1f2937; bookmark-level: 2;
     bookmark-label: content(); break-after: avoid; }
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
/* 封面：占满第一页，页眉页脚由 @page :first 关掉 */
.cover { break-after: page; padding-top: 60mm; }
.cover-kicker { font-size: 10pt; letter-spacing: 2pt; color: #2e7d5b; }
.cover-title { font-size: 25pt; line-height: 1.35; color: #123a68; margin: 10pt 0 0;
               border: none; page-break-after: avoid; }
.cover-rule { height: 3pt; width: 46mm; background: #2e7d5b; margin: 12pt 0 20pt; }
table.cover-meta { width: auto; font-size: 10pt; margin: 0; }
table.cover-meta th { background: none; border: none; color: #6b7280; font-weight: normal;
                      padding: 2.5pt 14pt 2.5pt 0; white-space: nowrap; text-align: left; }
table.cover-meta td { border: none; padding: 2.5pt 0; color: #1f2937; word-break: break-all; }
.cover-note { margin-top: 34mm; font-size: 8.8pt; color: #6b7280;
              border-top: 0.6pt solid #d8e0ea; padding-top: 8pt; }
/* 目录：右列靠 target-counter 拿到真实页码 */
.toc { break-after: page; }
.toc-title { font-size: 16pt; border: none; padding-left: 0; bookmark-level: none; }
table.toc-list { font-size: 10.2pt; width: 100%; }
table.toc-list th, table.toc-list td { border: none; background: none; padding: 3pt 0; }
table.toc-list td.l2 { padding-left: 12pt; color: #374151; font-size: 9.6pt; }
table.toc-list td.l3 { padding-left: 24pt; color: #6b7280; font-size: 9.2pt; }
table.toc-list td.pg, table.toc-list a.pg { text-align: right; color: #6b7280;
                                            text-decoration: none; }
table.toc-list a.pg::after { content: target-counter(attr(href), page); }
table.toc-list a.t { color: inherit; text-decoration: none; }
.cite { text-decoration: none; color: #1d4ed8; font-weight: bold; }
ol.refs { margin-left: 0; list-style: none; font-size: 9.4pt; }
ol.refs li { margin-bottom: 4pt; padding-left: 22pt; text-indent: -22pt; }
ol.refs .rn { font-weight: bold; color: #123a68; display: inline-block; width: 22pt; }
.ledger { font-size: 8.8pt; }
.flag { background: #fff7ed; border: 0.6pt solid #fdba74; border-radius: 4pt;
        padding: 7pt 9pt; font-size: 9.2pt; color: #7c2d12; }
"""

_TMPL = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>{{ title | e }}</title>
<style>{{ css }}</style></head>
<body>
<section class="cover">
  <div class="cover-kicker">真知 Agent · 深度文献分析</div>
  <div class="cover-title">{{ title | e }}</div>
  <div class="cover-rule"></div>
  <table class="cover-meta">
    {% for k, v in cover %}<tr><th>{{ k | e }}</th><td>{{ v | e }}</td></tr>{% endfor %}
  </table>
  <div class="cover-note">{{ note | e }}</div>
</section>
{% if toc %}<nav class="toc">
<h2 class="toc-title">目录</h2>
<table class="toc-list">
  {% for lvl, txt, sid in toc %}<tr><td class="l{{ lvl }}"><a class="t" href="#{{ sid }}">{{ txt | e }}</a></td>
  <td class="pg"><a class="pg" href="#{{ sid }}"></a></td></tr>{% endfor %}
</table>
</nav>{% endif %}
{% if flag %}<div class="flag">{{ flag | e }}</div>{% endif %}
{{ body }}
{% if refs %}<h2 id="refs-sec">参考文献</h2><ol class="refs">
{% for r in refs %}<li id="ref-{{ r.n }}"><span class="rn">[{{ r.n }}]</span>{% if r.title %}{{ r.title | e }}{% if r.url %} — {% endif %}{% endif %}{% if r.url %}<a href="{{ r.url | e }}">{{ r.url | e }}</a>{% else %}<i>（检索摘要，无独立链接）</i>{% endif %}{% if r.sub %} · 源自子问题「{{ r.sub | e }}」{% endif %}{% if r.extra %}<i>（未在检索结果中，按原文粘出）</i>{% elif not r.cited %}<i>（正文未引用）</i>{% endif %}</li>{% endfor %}
</ol>{% endif %}
{% if mermaid %}
<h2 id="appendix-graph">附录 · 论证逻辑图</h2>
{% if svg %}{{ svg }}
{% else %}<div class="mermaid-note">下图为 Mermaid 源码（未启用服务器矢量渲染时以代码块给出），
报告页会把它渲染成流程图。文字版链路：<br/>
{% for e in mermaid_edges %}· {{ e | e }}<br/>{% endfor %}
</div>
<pre>{{ mermaid }}</pre>
{% endif %}{% endif %}
{% if ledger %}
<h2 id="appendix-evidence">附录 · 证据台账</h2>
<table class="ledger"><tr><th>编号</th><th>标题</th><th>链接</th><th>子问题</th><th>原文</th></tr>
{% for e in ledger %}<tr><td>{{ e.id | e }}</td><td>{{ e.title | e }}</td>
<td>{{ e.url | e }}</td><td>{{ e.sub_question | e }}</td>
<td>{{ '有' if e.has_raw else '无' }}</td></tr>{% endfor %}
</table>{% endif %}
</body></html>
"""


def cover_note(has_sources: bool) -> str:
    """封面底部的口径说明：两条链路共用一句，免得换个引擎就少一句实话。

    「没来源」必须按有没有可点链接判断——只有「Tavily 直接回答」这种占位项时，
    封面写着「联网来源 0 条」却又说「有来源」，用户会以为报告引用了东西。
    """
    base = ("正文中的 [n] 对应文末「参考文献」第 n 条。报告结论仅基于所列来源与上传文献；"
            "标注「原文与检索结果未提供」的小节表示证据不足，不是模型给出的结论。")
    return base if has_sources else base + "本次检索未产出可用来源。"


def has_citable_sources(meta: dict[str, Any]) -> bool:
    return any(s.get("url") for s in (meta.get("sources") or []) if isinstance(s, dict))


def cover_lines(meta: dict[str, Any]) -> list[tuple[str, str]]:
    """封面信息行：两条渲染链路共用一份，避免 PDF 的两个版本各说各话。"""
    src = [s for s in (meta.get("sources") or []) if s.get("url")]
    rows = [("生成时间", str(meta.get("generated_at") or "")),
            ("分析请求", (str(meta.get("query") or ""))[:220])]
    if meta.get("model"):
        rows.append(("生成模型", str(meta["model"])))
    rows.append(("联网来源", f"{len(src)} 条"))
    if meta.get("files"):
        rows.append(("上传文献", "、".join(str(f) for f in meta["files"])[:220]))
    if meta.get("subquestions"):
        rows.append(("拆解子问题", "、".join(str(q) for q in meta["subquestions"])[:220]))
    cit = meta.get("citations") or {}
    if cit:
        rows.append(("引用自检", "一致" if cit.get("ok") else (cit.get("note") or "存在偏差")))
    return [(k, v) for k, v in rows if v]


_HEAD_TAG = re.compile(r"<(h[1-3])(\s[^>]*)?>(.*?)</\1>", re.S | re.I)


def anchor_headings(html: str) -> tuple[str, list[tuple[int, str, str]]]:
    """给正文标题补 id，并顺手抽出目录条目 [(层级, 纯文本, id)]。

    不靠 markdown 的 toc 扩展生成 slug：中文标题经它一处理容易变成空串或重复 id，
    目录链接就跳到错的章节去了。这里用递增序号，稳且可测。
    """
    toc: list[tuple[int, str, str]] = []
    out: list[str] = []
    pos = 0
    for m in _HEAD_TAG.finditer(html):
        lvl, attrs, inner = int(m.group(1)[1]), m.group(2) or "", m.group(3)
        sid = f"sec-{len(toc) + 1}"
        toc.append((lvl, plain(re.sub(r"<[^>]+>", "", inner)), sid))
        out.append(html[pos:m.start()])
        out.append(f'<{m.group(1)} id="{sid}"{attrs}>{inner}</{m.group(1)}>')
        pos = m.end()
    out.append(html[pos:])
    return "".join(out), toc


_REF_SPLIT = re.compile(r"(<pre\b.*?</pre>|<code\b.*?</code>)", re.S | re.I)
_CIT = re.compile(r"(?<![A-Za-z0-9])\[(\d{1,3})\](?!\()")


def _map_text(html: str, fn) -> str:
    """只在标签之间的可见文本上动手：属性、代码块里的方括号一律不碰。"""
    out: list[str] = []
    for part in _REF_SPLIT.split(html):
        if not part or part.lower().startswith(("<pre", "<code")):
            out.append(part)
            continue
        buf, last = [], 0
        for m in re.finditer(r"<[^>]+>", part):
            buf.append(fn(part[last:m.start()]))
            buf.append(m.group())
            last = m.end()
        buf.append(fn(part[last:]))
        out.append("".join(buf))
    return "".join(out)


def linkify_citations(html: str, count: int) -> str:
    """正文 [n] → 指向参考文献的锚点链接；越界编号保持纯文本（宁可不可点，不可点错）。"""
    if count <= 0:
        return html

    def sub(text: str) -> str:
        return _CIT.sub(
            lambda m: f'<a class="cite" href="#ref-{m.group(1)}">[{m.group(1)}]</a>'
            if 1 <= int(m.group(1)) <= count else m.group(0), text)

    return _map_text(html, sub)


def strip_reference_section(markdown_text: str) -> tuple[str, list[str]]:
    """把模型自己写的「## 参考文献」小节从正文摘出来，返回 (正文, 该节里的 URL)。

    渲染器会按 `meta.sources` 重新编号输出规范的参考文献清单；留着原文就会出现
    两份编号不同的参考文献表。摘出来的 URL 不丢弃——见 reference_entries 的合并。
    """
    head = re.search(r"(?m)^(#{1,3})\s*(参考文献|References)\s*$", markdown_text or "")
    if not head:
        return markdown_text or "", []
    # 只切这一节本身：下一个标题之后仍属正文。整段截到文末会把写在参考文献后面的章节一起吞掉
    rest = markdown_text[head.end():]
    nxt = re.search(r"(?m)^#{1,3}\s", rest)
    tail_from = head.end() + (nxt.start() if nxt else len(rest))
    section = markdown_text[head.start():tail_from]
    body = (markdown_text[:head.start()].rstrip() + "\n"
            + markdown_text[tail_from:].lstrip("\n"))
    urls = [u.rstrip(".,;:") for u in re.findall(r"https?://[^\s)>\]\"'，。；]+", section, re.I)]
    return body.rstrip() + "\n", urls


def reference_entries(sources: list[dict], markdown_text: str = "",
                      cited: list[int] | None = None) -> list[dict]:
    """规范化的参考文献条目：编号 = 来源下标 + 1，与提示词里 [n] 的口径完全一致。

    模型自己列的 URL 若不在检索来源里（比如正文里粘了个别的链接），追加到清单末尾：
    宁可多列，也不能让报告里出现的链接在 PDF 里凭空消失。
    """
    body, listed = strip_reference_section(markdown_text)
    known = {str(s.get("url") or "").rstrip("/") for s in sources if s.get("url")}
    out: list[dict] = []
    used = cited if cited is not None else []
    for i, s in enumerate(sources, 1):
        url = str(s.get("url") or "")
        # n 就是提示词里的 [n]：占位来源（如「Tavily 直接回答」）没有链接也必须占号，
        # 否则它之后的每一条都会少一号，读者按 [3] 找到的是别的文献。
        out.append({"n": i, "title": str(s.get("title") or url or "检索摘要")[:180],
                    "url": url[:400], "sub": str(s.get("sub_question") or ""),
                    "cited": (i in used) if cited is not None else True, "extra": False})
    base = len(sources)
    for k, u in enumerate([u for u in listed if u.rstrip("/") not in known], 1):
        known.add(u.rstrip("/"))
        # 编号排在所有真实来源之后：它们不参与正文 [n] 映射（见 citable_refs），
        # 只是保证报告里出现过的链接不会在 PDF 里凭空消失。
        out.append({"n": base + k, "title": "", "url": u[:400], "sub": "",
                    "cited": True, "extra": True})
    return out


def citable_refs(refs: list[dict]) -> int:
    """正文 [n] 可以安全跳转的条数：只数「来自检索来源」的那些。

    模型自己粘的链接排在清单末尾但不占编号——把它算进可点范围，等于给编造的 URL
    盖一个「已核实」的章，这正是 §3.10 要防的事。
    """
    return sum(1 for r in refs if not r.get("extra"))


def build_html(markdown_text: str, meta: dict[str, Any]) -> str:
    from jinja2 import Template
    from markdown import markdown as md_to_html
    refs = meta.get("refs") or reference_entries(meta.get("sources") or [], markdown_text,
                                                (meta.get("citations") or {}).get("cited"))
    body_src, _ = strip_reference_section(markdown_text)
    body = md_to_html(_escape_raw_html(body_src),
                      extensions=["extra", "sane_lists", "fenced_code"])
    body, toc = anchor_headings(body)
    body = linkify_citations(body, citable_refs(refs))
    cit = meta.get("citations") or {}
    ledger = [e for e in (meta.get("evidence") or []) if isinstance(e, dict)]
    return Template(_TMPL).render(
        css=_CSS,
        title=meta.get("title") or "深度文献分析报告",
        cover=cover_lines(meta),
        toc=toc,
        flag=str(cit.get("note") or "") if not cit.get("ok", True) else "",
        refs=refs,
        note=cover_note(has_citable_sources(meta)),
        body=body,
        mermaid=meta.get("mermaid") or "",
        mermaid_edges=mermaid_to_text(meta.get("mermaid") or ""),
        svg=meta.get("svg") or "",
        ledger=ledger,
    )


def _pdf_via_weasyprint(html: str) -> bytes:
    from weasyprint import HTML
    return HTML(string=html).write_pdf()



# ------------------------------------------------------------ matplotlib 排版
#
# A4 正文区：升级前这三个量是 `_pdf_via_matplotlib` 里的局部变量，提出来是为了让
# 「布局」与「渲染」两步共用同一套算式——目录要印真实页码，就必须先算清分页。
TOP = MARGIN[1] + 18
BOTTOM = A4[1] - MARGIN[1] - 10
MAX_W = A4[0] - 2 * MARGIN[0]
BODY_FS = 10.2
BLUE, INK, MUTE, ACCENT = "#123a68", "#1f2937", "#6b7280", "#2e7d5b"
_HEAD_LEVEL = {"h1": 1, "h2": 2, "h3": 3}
_TOC_LINE = BODY_FS * 1.5 + 1.5        # 目录单行高度（pt）：恒定，否则页数会飘
_TOC_TITLE_H = 40.0                    # 「目录」标题占掉的高度


class _Layout:
    """把「每页要画什么」先算成指令表，再统一落图。

    拆成两步的原因只有一个：目录需要正文的真实页码，而正文页码又取决于目录占了几页。
    折行只依赖 `wrap`（字号 + 我自己的宽度估算），不看字体度量，所以布局阶段算出的
    分页与渲染阶段画出来的必然一致——这是目录页码不会错的前提。
    """

    def __init__(self) -> None:
        self.pages: list[list[tuple]] = []
        self.ops: list[tuple] = []
        self.heads: list[tuple[int, int, str]] = []   # (页序号 0 起, 层级, 标题)
        self.y = float(TOP)

    # ------------------------------------------------------------------ 分页
    def flip(self) -> None:
        if self.ops:
            self.pages.append(self.ops)
            self.ops = []
        self.y = float(TOP)

    def ensure(self, h: float) -> None:
        if self.y + h > BOTTOM:
            self.flip()

    @property
    def page(self) -> int:
        return len(self.pages)

    # ------------------------------------------------------------------ 图元
    def text(self, txt: str, size: float, color: str, weight: str = "normal",
             indent: float = 0.0, gap: float = 2.0, right: bool = False) -> None:
        for ln in wrap(txt, size, MAX_W - indent):
            self.ensure(size * 1.5)
            x = A4[0] - MARGIN[0] if right else MARGIN[0] + indent
            self.ops.append(("text", x, self.y + size, ln, size, color, weight,
                             "right" if right else "left"))
            self.y += size * 1.5
        self.y += gap

    def rect(self, x: float, y: float, w: float, h: float, face: str,
             edge: str = "none", lw: float = 0.5) -> None:
        self.ops.append(("rect", x, y, w, h, face, edge, lw))

    def rule(self, y: float, color: str = "#d8e0ea", lw: float = 1.1,
             x0: float = MARGIN[0], x1: float | None = None) -> None:
        self.ops.append(("line", x0, A4[0] - MARGIN[0] if x1 is None else x1, y, color, lw))

    def space(self, h: float) -> None:
        self.y += h

    # ------------------------------------------------------------------ 语义块
    def head(self, kind: str, txt: str) -> None:
        """小节标题：先记下落在第几页（目录用），再按升级前的样式画出来。"""
        self.ensure(24)
        self.heads.append((self.page, _HEAD_LEVEL.get(kind, 2), txt))
        if kind == "h1":
            self.rect(MARGIN[0], self.y + 1, 3, 14, ACCENT)
            self.text(txt, fs_of(kind), BLUE, "bold", indent=8, gap=4)
        else:
            self.text(txt, fs_of(kind), BLUE if kind == "h2" else INK, "bold", gap=3)

    def bullet(self, txt: str) -> None:
        self.ensure(BODY_FS * 1.5)
        self.ops.append(("text", MARGIN[0] + 1, self.y + BODY_FS, "•", BODY_FS, ACCENT,
                         "normal", "left"))
        self.text(txt, BODY_FS, INK, indent=13, gap=1)


def _layout_blocks(L: _Layout, blocks: list[tuple[str, str]]) -> None:
    """正文块的布局，逐条对应升级前的绘制分支，只是不再直接碰 pyplot。"""
    for kind, txt in blocks:
        if kind in ("h1", "h2", "h3"):
            L.head(kind, txt)
        elif kind == "bullet":
            L.bullet(txt)
        elif kind == "ol":
            L.text(txt, BODY_FS, INK, indent=13, gap=1)
        elif kind == "table":
            for ln in wrap(txt, 9.0, MAX_W - 8):
                L.ensure(14)
                L.rect(MARGIN[0], L.y, MAX_W, 13, "#f5f7fa", "#dfe5ec")
                L.ops.append(("text", MARGIN[0] + 4, L.y + 9.6, ln, 9, INK, "normal", "left"))
                L.y += 14
            L.space(3)
        elif kind == "code":
            for ln in txt.split("\n"):
                for piece in wrap(ln, 8.4, MAX_W - 16) or [""]:
                    L.ensure(12.5)
                    L.rect(MARGIN[0], L.y, MAX_W, 12, "#f5f7fa")
                    L.ops.append(("mono", MARGIN[0] + 8, L.y + 9, piece))
                    L.y += 12.5
            L.space(6)
        elif kind == "hr":
            L.ensure(12)
            L.rule(L.y + 4, "#e5e7eb", 0.8)
            L.space(12)
        else:
            L.text(txt, BODY_FS, INK, gap=2)


def _tail_blocks(meta: dict[str, Any], markdown_text: str) -> list[tuple[str, str]]:
    """参考文献 + 附录（逻辑图、证据台账）在 matplotlib 分支里的块序列。

    WeasyPrint 分支由模板渲染同一批 meta 字段；两条链路的内容必须一致，
    否则用户换个 PDF_ENGINE 就少一份附录。
    """
    refs = meta.get("refs") or reference_entries(meta.get("sources") or [], markdown_text,
                                                (meta.get("citations") or {}).get("cited"))
    out: list[tuple[str, str]] = []
    if refs:
        out.append(("h1", "参考文献"))
        out.extend(("ol" if r.get("cited", True) else "bullet",
                    f"[{r['n']}] " + (f"{r['title']} — " if r.get("title") else "")
                    + (str(r.get("url") or "") or "（检索摘要，无独立链接）")
                    + ("（未在检索结果中，按原文粘出）" if r.get("extra")
                       else "" if r.get("cited", True) else "（正文未引用）")) for r in refs)
    mermaid = str(meta.get("mermaid") or "")
    if mermaid:
        out.append(("h1", "附录 · 论证逻辑图"))
        edges = mermaid_to_text(mermaid)
        out.append(("p", "文字版链路：" if edges else "Mermaid 源码（未启用服务器矢量渲染）："))
        out.extend(("bullet", e) for e in edges)
        out.append(("code", mermaid))
    ledger = [e for e in (meta.get("evidence") or []) if isinstance(e, dict)]
    if ledger:
        out.append(("h1", "附录 · 证据台账"))
        out.append(("table", "编号 | 标题 | 子问题 | 原文节选"))
        for e in ledger:
            out.append(("table", f"{e.get('id', '')} | {str(e.get('title') or '')[:40]} | "
                                 f"{e.get('sub_question') or '—'} | {'有' if e.get('has_raw') else '无'}"))
    return out


def _cover_ops(meta: dict[str, Any]) -> list[tuple]:
    """封面页：大标题 + 信息表 + 引用口径说明。不印页眉页脚。"""
    L = _Layout()
    L.space(120)
    L.text("真知 Agent · 深度文献分析", 10.5, ACCENT, "bold", gap=1)
    L.space(14)
    L.text(str(meta.get("title") or "深度文献分析报告"), 22, BLUE, "bold", gap=2)
    L.space(10)
    L.rect(MARGIN[0], L.y, 130, 3.2, ACCENT)
    L.space(30)
    col = 92.0
    for k, v in cover_lines(meta):
        L.ensure(BODY_FS * 1.5)
        base = L.y + BODY_FS
        L.ops.append(("text", MARGIN[0], base, str(k), 9.6, MUTE, "normal", "left"))
        for i, ln in enumerate(wrap(str(v), 9.8, MAX_W - col)):
            L.ensure(BODY_FS * 1.5)
            L.ops.append(("text", MARGIN[0] + col, L.y + BODY_FS, ln, 9.8, INK,
                          "normal", "left"))
            L.y += BODY_FS * 1.5
        L.space(1.5)
    L.space(70)
    L.rule(L.y, "#e5e7eb", 0.8)
    L.space(10)
    L.text(cover_note(has_citable_sources(meta)), 8.8, MUTE, gap=1)
    L.flip()
    return L.pages[0] if L.pages else []


def _toc_pages(n: int) -> int:
    """目录要占几页。行高恒定（标题在 _toc_rows 里压成一行），所以能纯算式推出。"""
    if n <= 0:
        return 0
    first = max(1, int((BOTTOM - TOP - _TOC_TITLE_H) // _TOC_LINE))
    rest = max(1, int((BOTTOM - TOP) // _TOC_LINE))
    return 1 if n <= first else 1 + -(-(n - first) // rest)


def _toc_rows(heads: list[tuple[int, int, str]], offset: int) -> list[tuple[int, str, int]]:
    """(缩进层级, 单行标题, 绝对页码)。截断而非折行：目录行高必须恒定。"""
    rows: list[tuple[int, str, int]] = []
    seen: set[tuple[int, str]] = set()
    for rel, lvl, txt in heads:
        t = " ".join(str(txt).split())
        if not t or (lvl, t) in seen:
            continue
        seen.add((lvl, t))
        rows.append((lvl, (t[:44] + "…") if len(t) > 45 else t, offset + rel + 1))
    return rows


def _toc_ops(rows: list[tuple[int, str, int]]) -> list[list[tuple]]:
    """目录页指令表。行数→页数的换算必须与 `_toc_pages` 完全一致，
    否则正文的绝对页码会整体错位——续页不再重复「目录」标题就是为了守住这一点。
    """
    if not rows:
        # 没标题可列就别占一页：占页了 `_toc_pages(0)=0` 与实际的 1 页对不上，
        # 正文所有绝对页码会整体偏移一位，而目录上又没有任何一行能暴露它。
        return []
    pages: list[list[tuple]] = []
    ops: list[tuple] = [("text", MARGIN[0], TOP + 15, "目录", 15, BLUE, "bold", "left")]
    y = float(TOP + _TOC_TITLE_H)

    def flush() -> None:
        nonlocal ops, y
        if ops:
            pages.append(ops)
        ops, y = [], float(TOP)

    for lvl, txt, page_no in rows:
        if y + _TOC_LINE > BOTTOM:
            flush()
        indent = MARGIN[0] + (lvl - 1) * 12
        size = 10.2 if lvl <= 1 else 9.4
        color = INK if lvl <= 2 else MUTE
        label = txt if lvl <= 2 else "– " + txt
        ops.append(("text", indent, y + size, label, size, color, "normal", "left"))
        ops.append(("text", A4[0] - MARGIN[0], y + size, str(page_no), size, MUTE,
                    "normal", "right"))
        y += _TOC_LINE
    flush()
    if pages and len(pages) != _toc_pages(len(rows)):
        logger.warning("目录页数与预估不一致：%d vs %d（正文页码以实际渲染为准）",
                       len(pages), _toc_pages(len(rows)))
    return pages


def _render(pages: list[list[tuple]], meta: dict[str, Any], font: str,
            *, stamp_first: bool = False) -> bytes:
    """把指令表逐页落成 PDF。`stamp_first=False` 时第一页（封面）不印页眉页脚。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages
    from matplotlib.patches import Rectangle

    if font:
        matplotlib.rcParams["font.family"] = "sans-serif"
        matplotlib.rcParams["font.sans-serif"] = [font, "DejaVu Sans"]
    matplotlib.rcParams["axes.unicode_minus"] = False
    buf = io.BytesIO()
    total = len(pages)
    with PdfPages(buf) as out:
        for idx, ops in enumerate(pages, 1):
            fig = plt.figure(figsize=(A4[0] / 72, A4[1] / 72), dpi=72)
            ax = fig.add_axes([0, 0, 1, 1])
            ax.set_xlim(0, A4[0])
            ax.set_ylim(A4[1], 0)
            ax.axis("off")
            for op in ops:
                kind = op[0]
                if kind == "text":
                    _, x, y, s, size, color, weight, ha = op
                    ax.text(x, y, s, fontsize=size, color=color, fontweight=weight,
                            ha=ha, va="baseline")
                elif kind == "mono":
                    _, x, y, s = op
                    # 等宽字体没有 CJK 字形时中文会被静默丢掉：这类行退回正文字体
                    fam = "DejaVu Sans Mono" if not CJK.search(s) else (font or "sans-serif")
                    ax.text(x, y, s, fontsize=8.4, family=fam, color="#374151")
                elif kind == "rect":
                    _, x, y, w, h, face, edge, lw = op
                    ax.add_patch(Rectangle((x, y), w, h, facecolor=face,
                                           edgecolor=edge, lw=lw))
                elif kind == "line":
                    _, x0, x1, y, color, lw = op
                    ax.plot([x0, x1], [y, y], color=color, lw=lw)
            if idx > 1 or stamp_first:
                ax.text(A4[0] / 2, A4[1] - MARGIN[1] / 2, f"第 {idx} 页 / 共 {total} 页",
                        ha="center", va="center", fontsize=8, color=MUTE)
                ax.text(A4[0] - MARGIN[0], MARGIN[1] / 2, "真知 Agent · 深度文献分析报告",
                        ha="right", va="center", fontsize=7.5, color="#9ca3af")
            out.savefig(fig)
            plt.close(fig)
    return buf.getvalue()


def _pdf_via_matplotlib(blocks: list[tuple[str, str]], meta: dict[str, Any],
                        *, preface: bool = True,
                        markdown_text: str = "") -> bytes:
    """纯 matplotlib 文本分页：不依赖 Pango/GTK，Windows 与精简容器都能跑。

    `preface=True` 加封面页与目录页；`False` 完整退回升级前的首页版式（连附录都不加），
    留这条退路是因为线上排版一旦错位，需要一个不用回滚代码就能关掉的手段。
    """
    font = pick_cjk_font()
    tail = _tail_blocks(meta, markdown_text) if preface else []
    L = _Layout()
    if not preface:
        title = meta.get("title") or "深度文献分析报告"
        L.text(title, 17, BLUE, "bold", gap=1)
        stamp_line = f"生成时间 {meta.get('generated_at', '')}"
        if meta.get("model"):
            stamp_line += f" · 模型 {meta['model']}"
        if meta.get("sources"):
            stamp_line += f" · 联网检索 {len(meta['sources'])} 条来源"
        L.text(stamp_line, 8.4, MUTE, gap=1)
        L.ensure(12)
        L.rule(L.y)
        L.space(14)
        _layout_blocks(L, blocks)
        L.flip()
        if not font:
            meta["font_warning"] = ("服务器未安装中文字体（fonts-noto-cjk），"
                                    "PDF 里的中文可能出现方块")
        return _render(L.pages, meta, font, stamp_first=True)
    _layout_blocks(L, blocks)
    _layout_blocks(L, tail)
    L.flip()
    body = L.pages
    # 页数要按「目录实际能列几行」算：_toc_rows 会去重、丢空标题，用 L.heads 的原始条数会
    # 多占一页，正文页码整体偏移。偏移量只改页码数字、不改行数，所以先用 0 探一次行数。
    offset = 1 + _toc_pages(len(_toc_rows(L.heads, 0)))     # 封面 + 目录占掉的页数
    pages = [_cover_ops(meta)] + _toc_ops(_toc_rows(L.heads, offset)) + body
    if not font:
        meta["font_warning"] = ("服务器未安装中文字体（fonts-noto-cjk），"
                                "PDF 里的中文可能出现方块")
    return _render(pages, meta, font)


# ------------------------------------------------------------------ 对外入口

def generate_pdf(markdown_text: str, meta: dict[str, Any],
                 engine: str = "auto") -> tuple[bytes, str]:
    """返回 (PDF 字节, 实际引擎)。两条链路都失败时抛 PdfError（中文提示）。

    渲染完必须再过一遍中文自检：`pdf_rel_path` 有值不等于报告能看——缺 CJK 字体时
    matplotlib 照样吐得出一个「看起来正常」的文件，打开全是方块。
    """
    preface = bool(meta.get("preface", True))
    # 参考文献只由渲染器编号一次：正文里模型自己写的那一节挪到文末规范清单，
    # 两个引擎共用同一份 refs，否则换 PDF_ENGINE 就换一套编号。
    meta["refs"] = reference_entries(meta.get("sources") or [], markdown_text,
                                     (meta.get("citations") or {}).get("cited"))
    body_md, _ = strip_reference_section(markdown_text)
    pdf: bytes | None = None
    used = ""
    if engine in ("auto", "weasyprint"):
        html = build_html(markdown_text, meta)
        try:
            pdf, used = _pdf_via_weasyprint(html), "weasyprint"
        except Exception as exc:
            if engine == "weasyprint":
                raise PdfError(
                    "PDF 渲染环境未就绪，请检查 fonts-noto-cjk 与 pango 依赖"
                    "（容器内需 apt 安装 libpango-1.0-0 / libpangocairo-1.0-0 / "
                    f"libgdk-pixbuf-2.0-0 / libharfbuzz0b）。原始错误："
                    f"{type(exc).__name__}: {exc}") from exc
            logger.warning("WeasyPrint 渲染失败，降级 matplotlib：%s", exc)
    if pdf is None:
        if engine not in ("auto", "matplotlib"):
            raise PdfError(f"未知的 PDF_ENGINE 配置：{engine}")
        try:
            pdf = _pdf_via_matplotlib(to_blocks(body_md), meta, preface=preface,
                                      markdown_text=markdown_text)
            used = "matplotlib"
        except Exception as exc:
            logger.exception("matplotlib PDF 渲染失败")
            raise PdfError(f"PDF 渲染失败：{type(exc).__name__}: {exc}") from exc
    check = verify_chinese(pdf, meta)
    if check["status"] != "ok":
        logger.warning("PDF 中文自检未通过 engine=%s status=%s :: %s",
                       used, check["status"], check["note"])
    return pdf, used
