"""前沿论文：理论物理专业分类，免费公开 API（arXiv + Crossref 期刊），无 key。"""
from __future__ import annotations
import asyncio, re, time
import xml.etree.ElementTree as ET
import httpx
from fastapi import APIRouter, Depends, Query
from ..auth import current_user

router = APIRouter(tags=["frontier"])
CATEGORIES = {
    "hep-th": "高能理论", "hep-ph": "高能唯象", "gr-qc": "引力与宇宙学",
    "quant-ph": "量子物理", "cond-mat": "凝聚态理论", "astro-ph": "天体物理",
}
JOURNALS = [("0031-9007", "Physical Review Letters"), ("2470-0010", "Physical Review D"),
            ("0028-0836", "Nature"), ("0036-8075", "Science")]
_cache: dict = {}

def _clean(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t or "")).strip()

async def _arxiv(cat: str, n: int) -> list[dict]:
    q = f"cat:{cat}" if cat != "cond-mat" else "cat:cond-mat.str-el OR cat:cond-mat.mes-hall OR cat:cond-mat.supr-con"
    url = "https://export.arxiv.org/api/query"
    params = {"search_query": q, "start": 0, "max_results": n, "sortBy": "submittedDate", "sortOrder": "descending"}
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(url, params=params, headers={"User-Agent": "ZhenZhi-Agent/1.0"}); r.raise_for_status()
    ns = {"a": "http://www.w3.org/2005/Atom"}; out = []
    for e in ET.fromstring(r.text).findall("a:entry", ns):
        link = e.findtext("a:id", "", ns)
        out.append({"title": _clean(e.findtext("a:title", "", ns)), "abstract": _clean(e.findtext("a:summary", "", ns))[:600],
                    "authors": [a.findtext("a:name", "", ns) for a in e.findall("a:author", ns)][:6],
                    "published": (e.findtext("a:published", "", ns) or "")[:10], "source": "arXiv " + cat, "url": link})
    return out

async def _crossref(issn: str, name: str, n: int) -> list[dict]:
    url = "https://api.crossref.org/works"
    params = {"filter": f"issn:{issn},type:journal-article", "sort": "published", "order": "desc", "rows": n,
              "mailto": "zhenzhi@example.org", "select": "title,abstract,URL,published,author,container-title"}
    async with httpx.AsyncClient(timeout=20) as c:
        r = await c.get(url, params=params, headers={"User-Agent": "ZhenZhi-Agent/1.0 (mailto:zhenzhi@example.org)"}); r.raise_for_status()
    out = []
    for it in r.json().get("message", {}).get("items", []):
        title = _clean((it.get("title") or [""])[0])
        if not title: continue
        dp = ((it.get("published") or {}).get("date-parts") or [[""]])[0]
        out.append({"title": title, "abstract": _clean(it.get("abstract", ""))[:600],
                    "authors": [((a.get("given","")+" "+a.get("family","")).strip()) for a in it.get("author", [])][:6],
                    "published": "-".join(str(x) for x in dp), "source": name, "url": it.get("URL", "")})
    return out

@router.get("/frontier")
async def frontier(category: str = Query("hep-th"), user: dict = Depends(current_user)):
    cat = category if category in CATEGORIES else "hep-th"
    hit = _cache.get(cat)
    if hit and time.time() - hit[0] < 1800:
        return hit[1]
    results = []
    try:
        results.append(await _arxiv(cat, 12))
    except Exception as e:
        results.append(e)
    for issn, name in JOURNALS:
        await asyncio.sleep(1.2)
        try:
            results.append(await _crossref(issn, name, 4))
        except Exception as e:
            results.append(e)
    papers, errors = [], []
    for r in results:
        if isinstance(r, Exception): errors.append(str(r)[:120])
        else: papers.extend(r)
    papers.sort(key=lambda x: x.get("published", ""), reverse=True)
    data = {"major": "理论物理", "category": cat, "categories": CATEGORIES, "papers": papers[:30], "errors": errors}
    _cache[cat] = (time.time(), data)
    return data
