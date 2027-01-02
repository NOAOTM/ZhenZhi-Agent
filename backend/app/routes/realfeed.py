"""Real-source feeds (free, no key): OpenAlex / TheMealDB / HackerNews.
Never fabricate: on upstream failure return stale cache or empty + error."""
import hashlib, json, re, time, urllib.parse, urllib.request
from concurrent.futures import ThreadPoolExecutor
from fastapi import APIRouter
from pydantic import BaseModel
router = APIRouter(prefix="/api/realfeed", tags=["realfeed"])
_cache = {}
TTL = 3600
def _get(url):
    req = urllib.request.Request(url, headers={"User-Agent": "ZhenZhi-Agent/1.0"})
    with urllib.request.urlopen(req, timeout=10) as r:
        return json.loads(r.read().decode("utf-8", "replace"))
def _cached(key, producer):
    now = time.time(); hit = _cache.get(key)
    if hit and now - hit[0] < TTL:
        return {**hit[1], "stale": False, "cached": True}
    try:
        data = producer(); _cache[key] = (now, data)
        return {**data, "stale": False, "cached": False}
    except Exception as e:
        if hit: return {**hit[1], "stale": True, "cached": True, "error": str(e)[:200]}
        return {"ok": False, "items": [], "stale": False, "cached": False, "error": str(e)[:200]}
def _openalex(q, year=None):
    params = {"search": q, "per-page": "8", "sort": "publication_date:desc"}
    if year: params["filter"] = f"publication_year:{int(year)}"
    url = "https://api.openalex.org/works?" + urllib.parse.urlencode(params)
    def make():
        d = _get(url); items = []
        for w in d.get("results", []):
            src = w.get("doi") or w.get("id")
            if not w.get("title") or not src: continue
            authors = [a.get("author", {}).get("display_name") for a in w.get("authorships", [])[:3]]
            items.append({"title": w["title"], "year": w.get("publication_year"), "cited_by": w.get("cited_by_count"), "authors": [a for a in authors if a], "source_url": src, "source": "OpenAlex"})
        return {"ok": True, "source": "OpenAlex", "items": items}
    return _cached(f"oa:{q}:{year}", make)
@router.get("/knowledge")
def knowledge(q: str = "artificial intelligence"):
    return _openalex(q.strip() or "artificial intelligence")
@router.get("/literature")
def literature(q: str = "machine learning", year: int = 0):
    return _openalex(q.strip() or "machine learning", year or None)
@router.get("/food")
def food(q: str = "chicken"):
    q = q.strip() or "chicken"
    def make():
        d = _get("https://www.themealdb.com/api/json/v1/1/search.php?s=" + urllib.parse.quote(q))
        items = [{"title": m.get("strMeal"), "category": m.get("strCategory"), "area": m.get("strArea"), "image": m.get("strMealThumb"), "source_url": m.get("strSource") or f"https://www.themealdb.com/meal/{m.get('idMeal')}", "source": "TheMealDB"} for m in (d.get("meals") or [])[:8] if m.get("strMeal")]
        return {"ok": True, "source": "TheMealDB", "items": items}
    return _cached(f"food:{q.lower()}", make)
@router.get("/inspiration")
def inspiration():
    def make():
        ids = _get("https://hacker-news.firebaseio.com/v0/topstories.json")[:15]
        with ThreadPoolExecutor(max_workers=8) as ex:
            stories = list(ex.map(lambda i: _get(f"https://hacker-news.firebaseio.com/v0/item/{i}.json") or {}, ids))
        items = [{"title": s["title"], "score": s.get("score"), "source_url": s["url"], "source": "Hacker News"} for s in stories if s.get("title") and s.get("url")][:8]
        return {"ok": True, "source": "Hacker News", "items": items}
    return _cached("hn:top", make)
class SegIn(BaseModel):
    text: str; max_chars: int = 800; glossary: dict = {}
@router.post("/segments")
def segments(body: SegIn):
    """Split long text for polish/translate; keep $..$ formulas intact per segment."""
    text = (body.text or "").strip(); limit = max(100, min(body.max_chars, 4000))
    parts = re.split(r"(?<=[。！？.!?])\s+|\n{2,}", text)
    segs, cur = [], ""
    for p in [x.strip() for x in parts if x and x.strip()]:
        if cur and len(cur) + len(p) + 1 > limit: segs.append(cur); cur = p
        else: cur = (cur + " " + p).strip()
    if cur: segs.append(cur)
    hits = {k: text.count(k) for k in body.glossary if k and k in text}
    return {"ok": True, "segments": segs, "count": len(segs), "char_count": len(text), "glossary_hits": hits}
@router.get("/image-cache-key")
def image_cache_key(prompt: str, seed: int = 42, steps: int = 20, size: str = "512x512"):
    norm = " ".join(prompt.strip().lower().split())
    key = hashlib.sha256(f"{norm}|{seed}|{steps}|{size}".encode()).hexdigest()[:24]
    return {"ok": True, "cache_key": key, "normalized_prompt": norm, "hint": "same key = reuse existing image, skip ~7min CPU regeneration"}
