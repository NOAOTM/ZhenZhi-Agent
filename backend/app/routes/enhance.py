"""2026-12-27 定版增强接口：真实数据源 + 本地文件处理，不编造数据。
数据源：OpenAlex / arXiv（文献）、Google News RSS + Nature/Science RSS（新闻）、
OpenStreetMap Overpass/Nominatim（美食地点）、Bing RSS（联网搜索）。
"""
import asyncio, csv, io, json, math, re, zipfile
import xml.etree.ElementTree as ET
from datetime import date, timedelta
from email.utils import parsedate_to_datetime
from urllib.parse import quote_plus
import httpx
from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from pydantic import BaseModel
from ..auth import current_user
from fastapi.responses import JSONResponse, Response
router = APIRouter(prefix="/api/enhance", tags=["enhance"])
UA = {"User-Agent": "ZhenZhi-Agent/1.0 (free campus research assistant)"}

def topics_list(s):
    t = [x.strip() for x in re.split(r"[,，;；]", s or "") if x.strip()]
    return t[:5] or ["artificial intelligence"]

def abstract_text(inv):
    if not inv: return ""
    words = {}
    for w, pos in inv.items():
        for p in pos: words[p] = w
    return " ".join(words[i] for i in sorted(words))

@router.get("/literature")
async def literature(topics: str = "", days: int = 30):
    """按研究方向拉取最新文献：OpenAlex + arXiv 双源，含来源链接。"""
    out, errors = [], []
    since = (date.today() - timedelta(days=max(1, min(days, 180)))).isoformat()
    today = date.today().isoformat()
    async with httpx.AsyncClient(timeout=25, headers=UA, follow_redirects=True) as c:
        for topic in topics_list(topics):
            try:
                r = await c.get("https://api.openalex.org/works", params={
                    "search": topic, "per-page": 8, "sort": "publication_date:desc",
                    "filter": f"from_publication_date:{since},to_publication_date:{today}"})
                for w in r.json().get("results", []):
                    ab = abstract_text(w.get("abstract_inverted_index"))
                    first = re.split(r"(?<=[.!?])\s+", ab)[0][:280] if ab else ""
                    src = ((w.get("primary_location") or {}).get("source") or {}).get("display_name") or "OpenAlex"
                    out.append({"title": w.get("display_name") or "(无标题)",
                        "authors": [a["author"]["display_name"] for a in w.get("authorships", [])[:6] if a.get("author")],
                        "journal": src, "date": w.get("publication_date") or "",
                        "summary": first, "summary_note": "摘要首句原文节选，点击来源查看全文",
                        "url": w.get("doi") or w.get("id") or "", "source": "OpenAlex", "topic": topic})
            except Exception as e: errors.append(f"OpenAlex:{type(e).__name__}")
            try:
                q = quote_plus(f'all:"{topic}"')
                r = await c.get(f"https://export.arxiv.org/api/query?search_query={q}&sortBy=submittedDate&sortOrder=descending&max_results=5")
                ns = {"a": "http://www.w3.org/2005/Atom"}
                for e in ET.fromstring(r.text).findall("a:entry", ns):
                    g = lambda tag: (e.findtext(f"a:{tag}", "", ns) or "").strip()
                    ab = re.sub(r"\s+", " ", g("summary"))
                    out.append({"title": re.sub(r"\s+", " ", g("title")),
                        "authors": [a.findtext("a:name", "", ns) for a in e.findall("a:author", ns)][:6],
                        "journal": "arXiv 预印本", "date": g("published")[:10],
                        "summary": re.split(r"(?<=[.!?])\s+", ab)[0][:280],
                        "summary_note": "摘要首句原文节选，点击来源查看全文",
                        "url": g("id"), "source": "arXiv", "topic": topic})
            except Exception as e: errors.append(f"arXiv:{type(e).__name__}")
    seen, items = set(), []
    for it in sorted(out, key=lambda x: x["date"], reverse=True):
        k = it["title"].lower()[:80]
        if k not in seen and it["date"] <= today:
            seen.add(k); items.append(it)
    return {"items": items[:30], "since": since, "errors": errors,
            "note": "真实数据源 OpenAlex + arXiv，按发表日期倒序；每日打开即拉取最新"}

@router.get("/news")
async def news(topics: str = ""):
    """灵感前沿：真实新闻 RSS，带来源链接，不由模型编造。"""
    feeds = []
    for t in topics_list(topics):
        feeds.append((f"Bing News · {t}", f"https://www.bing.com/news/search?q={quote_plus(t)}&format=rss"))
    feeds += [("BBC Science", "https://feeds.bbci.co.uk/news/science_and_environment/rss.xml"), ("Nature", "https://www.nature.com/nature.rss"),
              ("Science", "https://www.science.org/rss/news_current.xml")]
    items, errors = [], []
    async with httpx.AsyncClient(timeout=20, headers=UA, follow_redirects=True) as c:
        for name, url in feeds:
            try:
                root = ET.fromstring((await c.get(url)).content)
                for it in [e for e in root.iter() if e.tag.endswith("item")]:
                    def g(tag, it=it):
                        for ch in it:
                            if ch.tag.endswith("}"+tag) or ch.tag == tag:
                                return (ch.text or "").strip()
                        return ""
                    d = ""
                    try: d = parsedate_to_datetime(g("pubDate")).date().isoformat()
                    except Exception: pass
                    items.append({"title": g("title"), "url": g("link"), "date": d,
                                  "source": name, "summary": re.sub(r"<[^>]+>", "", g("description"))[:220]})
                    if len(items) > 60: break
            except Exception as e: errors.append(f"{name}:{type(e).__name__}")
    seen, uniq = set(), []
    for it in sorted(items, key=lambda x: x["date"], reverse=True):
        if it["title"] and it["title"] not in seen:
            seen.add(it["title"]); uniq.append(it)
    return {"items": uniq[:30], "errors": errors, "note": "真实 RSS 数据源，每条可点来源核验"}

@router.get("/food")
async def food(lat: float = 0, lon: float = 0, q: str = "", radius: int = 3000):
    """附近美食：OpenStreetMap 合规地点数据（非抓取小红书帖子）。"""
    items, errors = [], []
    async with httpx.AsyncClient(timeout=25, headers=UA, follow_redirects=True) as c:
        if lat and lon:
            kw = q.strip()
            name_filter = f'[name~"{re.escape(kw)}",i]' if kw else ""
            query = (f"[out:json][timeout:20];(node[amenity~'restaurant|cafe|fast_food|food_court']"
                     f"{name_filter}(around:{radius},{lat},{lon}););out body 40;")
            try:
                r = await c.post("https://overpass-api.de/api/interpreter", data={"data": query})
                for el in r.json().get("elements", []):
                    t = el.get("tags", {})
                    if not t.get("name"): continue
                    dlat, dlon = math.radians(el["lat"]-lat), math.radians(el["lon"]-lon)
                    dist = int(6371000*2*math.asin(math.sqrt(math.sin(dlat/2)**2+math.cos(math.radians(lat))*math.cos(math.radians(el["lat"]))*math.sin(dlon/2)**2)))
                    items.append({"name": t["name"], "kind": t.get("amenity",""), "cuisine": t.get("cuisine",""),
                        "address": " ".join(x for x in [t.get("addr:street",""), t.get("addr:housenumber","")] if x),
                        "distance_m": dist, "lat": el["lat"], "lon": el["lon"],
                        "url": f"https://www.openstreetmap.org/node/{el['id']}", "source": "OpenStreetMap"})
            except Exception as e: errors.append(f"Overpass:{type(e).__name__}")
        elif q.strip():
            try:
                r = await c.get("https://photon.komoot.io/api/", params={"q": q.split()[0] if q.split() else q, "limit": 20})
                for f in r.json().get("features", []):
                    pr = f.get("properties", {}); co = f.get("geometry", {}).get("coordinates", [0,0])
                    items.append({"name": pr.get("name") or q, "kind": pr.get("osm_value",""),
                        "cuisine": "", "address": " ".join(str(pr.get(k,"")) for k in ("street","city","state","country") if pr.get(k)),
                        "distance_m": None, "lat": co[1], "lon": co[0],
                        "url": "https://www.openstreetmap.org/" + str(pr.get("osm_type","node")).lower() + "/" + str(pr.get("osm_id","")),
                        "source": "OpenStreetMap Photon"})
            except Exception as e: errors.append(f"Photon:{type(e).__name__}")
            try:
                if items: raise RuntimeError("skip")
                r = await c.get("https://nominatim.openstreetmap.org/search",
                                params={"q": q+" 餐厅", "format": "json", "limit": 20})
                for el in r.json():
                    items.append({"name": el.get("display_name","").split(",")[0], "kind": el.get("type",""),
                        "cuisine": "", "address": el.get("display_name",""), "distance_m": None,
                        "lat": float(el["lat"]), "lon": float(el["lon"]),
                        "url": f"https://www.openstreetmap.org/{el.get('osm_type','node')}/{el.get('osm_id','')}",
                        "source": "OpenStreetMap Nominatim"})
            except Exception as e: errors.append(f"Nominatim:{type(e).__name__}")
    items.sort(key=lambda x: x["distance_m"] if x["distance_m"] is not None else 10**9)
    return {"items": items[:30], "errors": errors,
            "note": "合规数据源 OpenStreetMap；卡片式体验，未抓取小红书帖子内容"}

@router.get("/websearch")
async def websearch(q: str = ""):
    """联网搜索：Bing RSS 真实结果带链接。"""
    if not q.strip(): return {"items": []}
    async with httpx.AsyncClient(timeout=20, headers=UA, follow_redirects=True) as c:
        r = await c.get("https://www.bing.com/search", params={"q": q, "format": "rss"})
    items = []
    try:
        for it in ET.fromstring(r.content).iter("item"):
            g = lambda tag: (it.findtext(tag) or "").strip()
            items.append({"title": g("title"), "url": g("link"), "summary": g("description")[:240]})
    except Exception:
        pass
    return {"items": items[:8], "source": "Bing"}

def parse_table(name, data):
    """解析 xlsx（标准库 zip+xml）/csv/tsv，返回二维字符串表。"""
    if name.lower().endswith((".csv", ".tsv", ".txt")):
        text = data.decode("utf-8-sig", errors="ignore")
        delim = "\t" if "\t" in text.splitlines()[0] else ","
        return [r for r in csv.reader(io.StringIO(text), delimiter=delim) if any(c.strip() for c in r)]
    z = zipfile.ZipFile(io.BytesIO(data))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        root = ET.fromstring(z.read("xl/sharedStrings.xml"))
        for si in root:
            shared.append("".join(t.text or "" for t in si.iter() if t.tag.endswith("}t")))
    sheet = sorted(n for n in z.namelist() if re.match(r"xl/worksheets/sheet\d+\.xml", n))[0]
    root = ET.fromstring(z.read(sheet))
    rows = []
    for row in root.iter():
        if not row.tag.endswith("}row"): continue
        cells = {}
        for c in row:
            if not c.tag.endswith("}c"): continue
            ref = c.get("r", "A1")
            col = 0
            for ch in re.match(r"[A-Z]+", ref).group(): col = col*26 + ord(ch)-64
            v = c.find("{*}v"); inline = c.find("{*}is")
            if c.get("t") == "s" and v is not None: val = shared[int(v.text)]
            elif inline is not None: val = "".join(t.text or "" for t in inline.iter() if t.tag.endswith("}t"))
            elif v is not None: val = v.text or ""
            else: val = ""
            cells[col-1] = val
        if cells: rows.append([cells.get(i, "") for i in range(max(cells)+1)])
    return rows

@router.post("/chart2d")
async def chart2d(file: UploadFile = File(...), chart: str = Form("line"), style: str = Form("python"), title: str = Form("")):
    """Excel/CSV 直接导入出 2D 图（折线/柱状/散点/饼图/面积），三种渲染风格。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    rows = parse_table(file.filename or "data.csv", await file.read())
    if len(rows) < 2: return JSONResponse({"error": "表格至少需要表头+1行数据"}, status_code=400)
    header, body = rows[0], rows[1:]
    labels = [r[0] if r else "" for r in body]
    series = []
    for ci in range(1, max(len(r) for r in rows)):
        vals = []
        for r in body:
            try: vals.append(float(r[ci]))
            except Exception: vals.append(0.0)
        series.append((header[ci] if ci < len(header) and header[ci] else f"系列{ci}", vals))
    if not series: return JSONResponse({"error": "未找到数值列"}, status_code=400)
    styles = {"origin": dict(facecolor="white", grid=False, lw=1.6, font="serif", colors=["#000000","#e41a1c","#377eb8","#4daf4a"]),
              "matlab": dict(facecolor="white", grid=True, lw=1.8, font="sans-serif", colors=["#0072BD","#D95319","#EDB120","#7E2F8E"]),
              "python": dict(facecolor="#f7f9fc", grid=True, lw=2.2, font="sans-serif", colors=["#1f77b4","#ff7f0e","#2ca02c","#9467bd"])}
    st = styles.get(style, styles["python"])
    plt.rcParams["font.family"] = st["font"]
    plt.rcParams["axes.unicode_minus"] = False
    try:
        from matplotlib import font_manager
        for f in font_manager.fontManager.ttflist:
            if "Noto Sans CJK" in f.name or "WenQuanYi" in f.name:
                plt.rcParams["font.family"] = f.name; break
    except Exception: pass
    fig, ax = plt.subplots(figsize=(9, 5.2), dpi=160)
    fig.patch.set_facecolor(st["facecolor"]); ax.set_facecolor(st["facecolor"])
    x = list(range(len(labels)))
    if chart == "pie":
        ax.pie(series[0][1], labels=labels, autopct="%1.1f%%", colors=st["colors"]*4)
    elif chart == "bar":
        w = 0.8/max(len(series),1)
        for i,(name,vals) in enumerate(series):
            ax.bar([v+i*w for v in x], vals, width=w, label=name, color=st["colors"][i%4])
        ax.set_xticks(x); ax.set_xticklabels(labels, rotation=30, ha="right")
    elif chart == "scatter":
        for i,(name,vals) in enumerate(series):
            ax.scatter(x, vals, label=name, color=st["colors"][i%4], s=55)
        ax.set_xticks(x); ax.set_xticklabels(labels, rotation=30, ha="right")
    elif chart == "area":
        for i,(name,vals) in enumerate(series):
            ax.plot(x, vals, label=name, color=st["colors"][i%4], lw=st["lw"])
            ax.fill_between(x, vals, alpha=0.25, color=st["colors"][i%4])
        ax.set_xticks(x); ax.set_xticklabels(labels, rotation=30, ha="right")
    else:
        for i,(name,vals) in enumerate(series):
            ax.plot(x, vals, marker="o", label=name, color=st["colors"][i%4], lw=st["lw"])
        ax.set_xticks(x); ax.set_xticklabels(labels, rotation=30, ha="right")
    if chart != "pie":
        ax.grid(st["grid"], alpha=0.35); ax.legend()
        ax.set_xlabel(header[0] if header else "")
    ax.set_title(title or f"{chart} · {style} 风格")
    buf = io.BytesIO(); fig.tight_layout(); fig.savefig(buf, format="png"); plt.close(fig)
    return Response(buf.getvalue(), media_type="image/png",
                    headers={"Content-Disposition": "attachment; filename=chart2d.png"})

WEEK = {"一":1,"二":2,"三":3,"四":4,"五":5,"六":6,"日":7,"天":7,"1":1,"2":2,"3":3,"4":4,"5":5,"6":6,"7":7}
def rows_to_courses(rows):
    # OCR 课表解析：支持逐行(星期+时间+课程)、星期表头上下文、节次时间、网格多列
    wd_map={"一":0,"二":1,"三":2,"四":3,"五":4,"六":5,"日":6,"天":6,"1":0,"2":1,"3":2,"4":3,"5":4,"6":5,"7":6}
    sec_time={1:"08:00",2:"09:00",3:"10:00",4:"11:00",5:"13:30",6:"14:30",7:"15:30",8:"16:30",9:"18:30",10:"19:30",11:"20:30",12:"21:30"}
    def norm(t):
        t=str(t).replace("：",":").replace("－","-").replace("—","-").replace("~","-").replace("～","-")
        t=re.sub(r"(?<=\d)\s*:\s*(?=\d)",":",t); return t.strip()
    def find_wd(t):
        m=re.search(r"(?:周|星期|礼拜)([一二三四五六日天1-7])",t)
        return wd_map[m.group(1)] if m else None
    def find_time(t):
        m=re.search(r"(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})",t)
        if m: return f"{int(m.group(1)):02d}:{m.group(2)}",f"{int(m.group(3)):02d}:{m.group(4)}"
        m=re.search(r"(\d{1,2}):(\d{2})",t)
        if m: return f"{int(m.group(1)):02d}:{m.group(2)}",""
        m=re.search(r"第?\s*(\d{1,2})\s*-\s*(\d{1,2})\s*节",t)
        if m and int(m.group(1)) in sec_time:
            end_sec=min(12,int(m.group(2))); eh,em=map(int,sec_time[end_sec].split(":")); em+=45; eh+=em//60; em%=60
            return sec_time[int(m.group(1))],f"{eh:02d}:{em:02d}"
        m=re.search(r"第\s*(\d{1,2})\s*节",t)
        if m and int(m.group(1)) in sec_time: return sec_time[int(m.group(1))],""
        return "",""
    def clean_name(t):
        t=re.sub(r"(?:周|星期|礼拜)[一二三四五六日天1-7]"," ",t)
        t=re.sub(r"\d{1,2}:\d{2}(\s*-\s*\d{1,2}:\d{2})?"," ",t)
        t=re.sub(r"第?\s*\d{1,2}(\s*-\s*\d{1,2})?\s*节"," ",t)
        t=re.sub(r"[|｜/\\\[\]【】()（）]"," ",t)
        t=re.sub(r"\s+"," ",t).strip(" -:：,，;；")
        return t
    courses=[]; seen=set(); ctx_wd=None; header_wds=[]
    lines=[norm(r) for r in rows if str(r).strip()]
    for line in lines:
        wds=[wd_map[x] for x in re.findall(r"(?:周|星期|礼拜)([一二三四五六日天1-7])",line)]
        if len(wds)>=3 and not find_time(line)[0]:
            header_wds=wds; continue
        wd=find_wd(line)
        if wd is not None and len(clean_name(line))<=2:
            ctx_wd=wd; continue
        start,end=find_time(line)
        if not start: 
            if wd is not None: ctx_wd=wd
            continue
        # 网格行：时间后多列课程（两个以上空格或 | 分隔）按表头星期顺序对应
        body=re.sub(r"^.*?\d{1,2}:\d{2}(\s*-\s*\d{1,2}:\d{2})?","",line).strip()
        chunks=[clean_name(c) for c in re.split(r"\s{2,}|[|｜]",body) if clean_name(c)]
        if header_wds and len(chunks)>=2 and wd is None:
            pairs=list(zip(header_wds,chunks))
        else:
            name=clean_name(line)
            pairs=[(wd if wd is not None else ctx_wd,name)] if name else []
        for w,name in pairs:
            if w is None or not name or len(name)<2: continue
            if re.fullmatch(r"[\d\s:.-]+",name): continue
            key=(w,start,name)
            if key in seen: continue
            seen.add(key); courses.append({"weekday":w,"start":start,"end":end,"name":name[:60]})
    return courses

@router.post("/course-import")
async def course_import(file: UploadFile = File(...)):
    """Excel/CSV 课表识别为日程条目（图片 OCR 在浏览器端 Tesseract 完成后再解析文本）。"""
    data = await file.read()
    try:
        rows = parse_table(file.filename or "", data)
    except Exception as e:
        return JSONResponse({"error": f"无法解析该文件：{type(e).__name__}，请用 .xlsx/.csv"}, status_code=400)
    courses = rows_to_courses(rows)
    return {"courses": courses, "rows": len(rows),
            "note": "已按星期/时间/课程名识别；识别不准的可在日程里手动改" if courses else "未识别到课程行，请确认表含星期、时间与课程名列"}

@router.post("/course-ocr-text")
async def course_ocr_text(payload: dict):
    text = str(payload.get("text", ""))[:8000]
    rows = [re.split(r"\s{2,}|\t", line.strip()) for line in text.splitlines() if line.strip()]
    flat = [[line] for line in text.splitlines() if line.strip()]
    courses = rows_to_courses(rows) or rows_to_courses(flat)
    return {"courses": courses, "ocr_chars": len(text)}

@router.post("/diagram")
async def diagram(payload: dict):
    """科研示意图：流程图/实验装置示意，生成可下载 SVG。"""
    kind = payload.get("kind", "flow")
    title = str(payload.get("title", "示意图"))[:60]
    steps = [str(s)[:24] for s in payload.get("steps", []) if str(s).strip()][:8]
    if not steps:
        steps = ["样品制备","反应/测量","数据采集","分析处理","结果输出"] if kind=="flow" else ["光源","样品池","探测器","信号放大","计算机"]
    import html as h
    w = max(760, len(steps)*170); parts = []
    parts.append(f'<svg xmlns="http://www.w3.org/2000/svg" width="{w}" height="300" viewBox="0 0 {w} 300">')
    parts.append(f'<rect width="{w}" height="300" fill="white"/><text x="{w/2}" y="42" font-size="22" text-anchor="middle" font-family="sans-serif">{h.escape(title)}</text>')
    parts.append('<defs><marker id="a" markerWidth="8" markerHeight="8" refX="7" refY="3" orient="auto"><path d="M0,0 L7,3 L0,6 Z" fill="#2563eb"/></marker></defs>')
    for i, s in enumerate(steps):
        x = 30 + i*170
        if kind == "apparatus":
            parts.append(f'<rect x="{x}" y="120" width="130" height="90" rx="10" fill="#eef4ff" stroke="#2563eb" stroke-width="2"/><circle cx="{x+65}" cy="150" r="18" fill="none" stroke="#2563eb" stroke-width="2"/><text x="{x+65}" y="195" font-size="15" text-anchor="middle" font-family="sans-serif">{h.escape(s)}</text>')
        else:
            parts.append(f'<rect x="{x}" y="125" width="130" height="70" rx="14" fill="#eef4ff" stroke="#2563eb" stroke-width="2"/><text x="{x+65}" y="165" font-size="15" text-anchor="middle" font-family="sans-serif">{h.escape(s)}</text>')
        if i < len(steps)-1:
            parts.append(f'<line x1="{x+130}" y1="160" x2="{x+168}" y2="160" stroke="#2563eb" stroke-width="2.5" marker-end="url(#a)"/>')
    parts.append(f'<text x="{w/2}" y="265" font-size="12" fill="#666" text-anchor="middle" font-family="sans-serif">ZhenZhi-Agent 生成 · 可下载后在论文/报告中继ZhenZhi-Agent</text></svg>')
    return Response("".join(parts), media_type="image/svg+xml",
                    headers={"Content-Disposition": "attachment; filename=diagram.svg"})

# --- auto-linked polish / translate (added) ---
class TextTransformIn(BaseModel):
    kind: str
    text: str
    target_lang: str = "中文"
    style: str = "学术"

@router.post("/text-transform")
async def text_transform(request: Request, body: TextTransformIn, user: dict = Depends(current_user)):
    text=(body.text or "").strip()
    if not text:
        raise HTTPException(400,"文本不能为空")
    if len(text)>12000:
        raise HTTPException(400,"文本过长（上限12000字）")
    llm=getattr(request.app.state,"llm",None)
    if llm is None:
        raise HTTPException(503,"模型服务未配置")
    if body.kind=="polish":
        sys_p=f"你是学术写作润色助手。按{body.style}风格润色用户文本：保留原意、事实、数字、引用标记与段落结构，不添加新结论。只输出润色后的全文，不要解释、不要标题。"
    elif body.kind=="translate":
        sys_p=f"你是学术翻译。把用户文本翻译为{body.target_lang}：忠实原文，保留段落划分（段与段之间空一行，段数与原文一致）、数字、公式、引用标记与专有名词。只输出译文，不要解释。"
    else:
        raise HTTPException(400,"kind 必须是 polish 或 translate")
    schema={"type":"object","properties":{"result":{"type":"string"}},"required":["result"]}
    try:
        out=await asyncio.wait_for(llm.chat("text_"+body.kind,[{"role":"system","content":sys_p},{"role":"user","content":text}]),timeout=120)
    except Exception as e:
        raise HTTPException(502,f"模型调用失败：{type(e).__name__}")
    data=out.get("data") if isinstance(out,dict) else None
    result=((data.get("result") if isinstance(data,dict) else "") or (out.get("content","") if isinstance(out,dict) else ""))
    if not result.strip():
        raise HTTPException(502,"模型未返回结果")
    return {"kind":body.kind,"original":text,"result":result.strip(),"model":out.get("model","") if isinstance(out,dict) else ""}
