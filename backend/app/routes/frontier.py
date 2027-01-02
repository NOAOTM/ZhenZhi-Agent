"""前沿论文：理论物理专业分类，免费公开 API（arXiv + Crossref 期刊），无 key。"""
from __future__ import annotations
import asyncio, hashlib, re, time
import xml.etree.ElementTree as ET
import httpx
from fastapi import APIRouter, Depends, Query, Request
from ..auth import current_user

router = APIRouter(tags=["frontier"])

_SUMMARY_CACHE={}
def _first_sentence(text):
    t=re.sub(r"\s+"," ",(text or "").strip())
    m=re.split(r"(?<=[.!?。！？])\s+",t)
    return (m[0] if m else t)[:220]
async def _summary_zh(llm,paper,sem):
    abstract=(paper.get("abstract") or "").strip()
    fallback=_first_sentence(abstract)
    if not abstract:
        return {"summary_zh":"","summary_source":"none","summary_label":"无摘要原文"}
    key=hashlib.sha256((paper.get("title","")+abstract).encode()).hexdigest()
    if key in _SUMMARY_CACHE: return _SUMMARY_CACHE[key]
    result={"summary_zh":fallback,"summary_source":"fallback_first_sentence","summary_label":"模型不可用，已回退为摘要首句节选"}
    if llm is not None:
        async with sem:
            try:
                schema={"type":"object","properties":{"summary_zh":{"type":"string"}},"required":["summary_zh"]}
                msgs=[{"role":"system","content":"你只根据给定的论文摘要原文写一句中文摘要。严格只概括原文明确写出的内容，不添加原文没有的结论、数据、方法或评价；不确定就少写。只输出一句中文，不超过90字。"},{"role":"user","content":"摘要原文：\n"+abstract[:3500]}]
                out=await asyncio.wait_for(llm.chat("literature_summary_zh",msgs),timeout=60)
                data=out.get("data") if isinstance(out,dict) else None
                txt=((data.get("summary_zh") if isinstance(data,dict) else "") or (out.get("content","") if isinstance(out,dict) else ""))
                txt=re.sub(r"\s+"," ",txt).strip().strip('"')
                if txt and len(re.findall(r"[\u4e00-\u9fff]",txt))>=8:
                    txt=re.split(r"(?<=[。！？])",txt)[0][:180]
                    result={"summary_zh":txt,"summary_source":"model","summary_label":"中文一句话摘要（基于摘要原文生成）","summary_model":out.get("model","")}
            except Exception:
                pass
    _SUMMARY_CACHE[key]=result
    return result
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
        out.append({"title": _clean(e.findtext("a:title", "", ns)), "abstract": _clean(e.findtext("a:summary", "", ns))[:2500],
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
        out.append({"title": title, "abstract": _clean(it.get("abstract", ""))[:2500],
                    "authors": [((a.get("given","")+" "+a.get("family","")).strip()) for a in it.get("author", [])][:6],
                    "published": "-".join(str(x) for x in dp), "source": name, "url": it.get("URL", "")})
    return out

@router.get("/frontier")
async def frontier(request: Request, category: str = Query("hep-th"), user: dict = Depends(current_user)):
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
    papers=papers[:30]
    _llm=getattr(request.app.state,"llm",None); _sem=asyncio.Semaphore(4)
    _sums=await asyncio.gather(*[_summary_zh(_llm,p,_sem) for p in papers[:8]],return_exceptions=True)
    for _p,_r in zip(papers[:8],_sums):
        _p.update(_r if isinstance(_r,dict) else {"summary_zh":_first_sentence(_p.get("abstract","")),"summary_source":"fallback_first_sentence","summary_label":"模型不可用，已回退为摘要首句节选"})
    for _p in papers[8:]:
        _p.update({"summary_zh":_first_sentence(_p.get("abstract","")),"summary_source":"fallback_first_sentence","summary_label":"摘要首句节选（未生成中文摘要）"})
    data = {"major": "理论物理", "category": cat, "categories": CATEGORIES, "papers": papers, "errors": errors}
    _cache[cat] = (time.time(), data)
    return data
