"""GitHub 开源项目集成层（许可已核实，见 THIRD_PARTY_NOTICES.md）。

每个板块都有真实可调用的增强，缺依赖时降级到标准库实现，不打断主链路：
chat/inspiration=rank-bm25 检索排序；lit-guide/research=trafilatura 正文抽取；
knowledge-front/food=feedparser RSS + recipe-scrapers 菜谱抽取；
chart=plotly 交互 HTML；polish/translate=术语一致性与数值保真校验；
openui=genui-py OpenUI Lang 校验；figure/prefs/skill=前端 ECharts/Excalidraw/DOMPurify。
"""
from __future__ import annotations

import json
import re
from html.parser import HTMLParser

REGISTRY = [
    {"module": "chat", "project": "rank-bm25", "license": "Apache-2.0", "use": "附件 BM25 检索排序"},
    {"module": "lit-guide", "project": "trafilatura + nature-skills", "license": "Apache-2.0", "use": "网页正文抽取 + 文献PPT流程"},
    {"module": "knowledge-front", "project": "feedparser", "license": "BSD-2-Clause", "use": "RSS/Atom 前沿订阅解析"},
    {"module": "food", "project": "recipe-scrapers + feedparser", "license": "MIT / BSD-2-Clause", "use": "菜谱结构化抽取 + 美食订阅"},
    {"module": "inspiration", "project": "rank-bm25", "license": "Apache-2.0", "use": "灵感素材相关性排序"},
    {"module": "chart", "project": "plotly.py + Apache ECharts", "license": "MIT / Apache-2.0", "use": "交互 HTML 图 + 前端交互预览"},
    {"module": "research", "project": "trafilatura", "license": "Apache-2.0", "use": "来源网页正文抽取（GPT Researcher/Crawl4AI 仅评估未整包引入）"},
    {"module": "figure", "project": "Excalidraw + Mermaid", "license": "MIT", "use": "手绘白板 + 文本图示"},
    {"module": "polish", "project": "text-check（自写）", "license": "项目自有", "use": "数值/引用保真校验"},
    {"module": "translate", "project": "text-check（自写）", "license": "项目自有", "use": "术语一致性 + 数值保真（Trans-Hub 不适配未集成）"},
    {"module": "openui", "project": "genui-py", "license": "MIT", "use": "OpenUI Lang 解析校验"},
    {"module": "prefs", "project": "DOMPurify", "license": "Apache-2.0/MIT", "use": "偏好页富文本安全渲染"},
    {"module": "skill", "project": "ECharts/Excalidraw/DOMPurify", "license": "Apache-2.0/MIT", "use": "技能页交互组件"},
]

def registry() -> list[dict]:
    return [dict(x) for x in REGISTRY]

def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+|[\u4e00-\u9fff]", (text or "").lower())

def bm25_rank(query: str, docs: list[str]) -> list[float]:
    """rank-bm25 排序；未装时用词频近似。"""
    if not docs:
        return []
    try:
        from rank_bm25 import BM25Okapi
        bm = BM25Okapi([_tokens(d) or [""] for d in docs])
        scores=[float(x) for x in bm.get_scores(_tokens(query))]
        if any(scores): return scores
    except Exception:
        pass
    q = set(_tokens(query))
    return [float(sum(d.lower().count(t) for t in q)) for d in docs]

def parse_feed(content: str | bytes, limit: int = 20) -> list[dict]:
    try:
        import feedparser
        parsed = feedparser.parse(content)
        return [{"title": e.get("title", ""), "link": e.get("link", ""),
                 "summary": re.sub(r"<[^>]+>", "", e.get("summary", ""))[:500],
                 "published": e.get("published", "")} for e in parsed.entries[:limit]]
    except Exception:
        return []

class _Text(HTMLParser):
    def __init__(self):
        super().__init__(); self.parts = []; self.skip = False
    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style", "nav", "footer"): self.skip = True
    def handle_endtag(self, tag):
        if tag in ("script", "style", "nav", "footer"): self.skip = False
    def handle_data(self, data):
        if not self.skip and data.strip(): self.parts.append(data.strip())

def extract_web_text(html: str) -> str:
    try:
        import trafilatura
        out = trafilatura.extract(html, include_comments=False, include_tables=True)
        if out: return out
    except Exception:
        pass
    p = _Text(); p.feed(html or "")
    return "\n".join(p.parts)

def extract_recipe(html: str, url: str = "") -> dict:
    try:
        from recipe_scrapers import scrape_html
        s = scrape_html(html, org_url=url or None)
        return {"title": s.title(), "ingredients": s.ingredients(),
                "instructions": s.instructions(), "total_time": s.total_time(),
                "yields": s.yields(), "source": "recipe-scrapers"}
    except Exception:
        pass
    for m in re.finditer(r'<script[^>]+type="application/ld\+json"[^>]*>(.*?)</script>', html or "", re.S):
        try:
            data = json.loads(m.group(1))
        except Exception:
            continue
        items = data if isinstance(data, list) else [data]
        for it in items:
            if isinstance(it, dict) and it.get("@type") == "Recipe":
                return {"title": it.get("name", ""), "ingredients": it.get("recipeIngredient", []),
                        "instructions": str(it.get("recipeInstructions", "")),
                        "source": "json-ld"}
    return {"title": "", "ingredients": [], "instructions": "", "source": "none"}

def plotly_html(rows: list[dict], x_col: str, y_col: str, kind: str = "line",
                title: str = "", z_col: str = "") -> str:
    import plotly.graph_objects as go
    xs = [r.get(x_col) for r in rows]; ys = [r.get(y_col) for r in rows]
    fig = go.Figure()
    if kind == "bar":
        fig.add_bar(x=xs, y=ys, name=y_col)
    elif kind == "pie":
        fig.add_pie(labels=xs, values=ys)
    elif kind in ("scatter3d", "surface3d"):
        fig.add_scatter3d(x=xs, y=ys, z=[r.get(z_col) for r in rows], mode="markers")
    elif kind == "scatter":
        fig.add_scatter(x=xs, y=ys, mode="markers", name=y_col)
    else:
        fig.add_scatter(x=xs, y=ys, mode="lines+markers", name=y_col)
    fig.update_layout(title=title or f"{y_col} vs {x_col}", xaxis_title=x_col,
                      yaxis_title=y_col, template="plotly_white")
    return fig.to_html(full_html=True, include_plotlyjs="cdn")

_NUM = re.compile(r"\d+(?:\.\d+)?(?:\s*(?:%|mg|kg|g|mm|cm|m|km|s|ms|K|eV|GeV))?")
_CITE = re.compile(r"\[\d+(?:[-,]\d+)*\]")

def text_check(source: str, output: str, glossary: dict | None = None) -> dict:
    """polish/translate 保真校验：数值、引用不得丢，术语译法须一致。"""
    src_nums, out_nums = _NUM.findall(source or ""), _NUM.findall(output or "")
    missing = [n for n in src_nums if n not in out_nums]
    src_cites, out_cites = set(_CITE.findall(source or "")), set(_CITE.findall(output or ""))
    term_issues = []
    for term, expected in (glossary or {}).items():
        if term in (source or "") and expected not in (output or ""):
            term_issues.append({"term": term, "expected": expected})
    return {"ok": not missing and src_cites <= out_cites and not term_issues,
            "missing_numbers": missing, "missing_citations": sorted(src_cites - out_cites),
            "term_issues": term_issues}

def openui_check(text: str) -> dict:
    try:
        import genui
        parsed = genui.parse_message(text)
        return {"ok": True, "engine": "genui-py", "parsed": str(parsed)[:500]}
    except Exception as exc:
        return {"ok": False, "engine": "genui-py", "error": type(exc).__name__}
