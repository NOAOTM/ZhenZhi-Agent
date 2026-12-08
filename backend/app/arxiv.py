"""arXiv 追踪：让「知识前沿」有真实可核对的目次，而不是让模型凭记忆报标题。

为什么必须走接口而不是让模型「列一下最近的新论文」：模型说不出上周的 arXiv 编号，
强行让它列就会得到看似规范、实际不存在的条目——这正是任务书里「禁止无数据编造」的位置。

三条硬口径：
1. 只用标准库 + httpx，解析用 ``xml.etree``（arXiv 返回 Atom XML，没有 JSON 接口）；
2. 任何网络失败都不抛异常、不返回 500：回落到库里已抓过的条目，并把「这是缓存」写进响应；
3. 被引数来自 OpenAlex 而不是模型自报，查不到就留 -1（未查），绝不写 0 冒充「零引用」。
"""
from __future__ import annotations

import asyncio
import logging
import re
import time
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

import httpx

from . import db

logger = logging.getLogger("keyan.arxiv")

ARXIV_API = "https://export.arxiv.org/api/query"
OPENALEX_API = "https://api.openalex.org/works"
ATOM = "{http://www.w3.org/2005/Atom}"
ARXIV_NS = "{http://arxiv.org/schemas/atom}"

# 栏目录入按「一个课题组真正会每天翻的区」来选，键就是 arXiv 的 category id
CATEGORIES: tuple[dict[str, str], ...] = (
    {"key": "cond-mat.mes-hall", "label": "介观与量子输运"},
    {"key": "cond-mat.mtrl-sci", "label": "功能材料"},
    {"key": "quant-ph", "label": "量子物理"},
    {"key": "physics.optics", "label": "光学与光子学"},
    {"key": "physics.chem-ph", "label": "化学物理"},
    {"key": "physics.app-ph", "label": "应用物理"},
    {"key": "cs.LG", "label": "机器学习"},
    {"key": "cs.CV", "label": "计算机视觉"},
)
CAT_LABELS = {c["key"]: c["label"] for c in CATEGORIES}

# arXiv 官方要求程序访问间隔不小于 3s；同一栏目 30s 内的重复点击直接复用库里的结果
MIN_FETCH_GAP = 30.0
_last_fetch: dict[str, float] = {}


def is_known_cat(cat: str) -> bool:
    return cat in CAT_LABELS


def base_id(arxiv_id: str) -> str:
    """`1706.03762v5` -> `1706.03762`：OpenAlex 的 arXiv DOI 不带版本号。"""
    return re.sub(r"v\d+$", "", (arxiv_id or "").strip())


def _text(el: ET.Element | None) -> str:
    return re.sub(r"\s+", " ", (el.text or "").strip()) if el is not None and el.text else ""


def _stamp(ts: str) -> float:
    """Atom 的时间是 `2026-12-05T17:59:59Z`，解析失败就回 0（0 表示「没有可靠日期」）。"""
    if not ts:
        return 0.0
    for fmt in ("%Y-%m-%dT%H:%M:%SZ", "%Y-%m-%dT%H:%M:%S%z"):
        try:
            t = time.strptime(ts, fmt)
            return calendar_utc(t)
        except ValueError:
            continue
    try:
        return time.mktime(time.strptime(ts[:19], "%Y-%m-%dT%H:%M:%S"))
    except ValueError:
        logger.warning("arXiv 时间字段无法解析：%r", ts)
        return 0.0


def calendar_utc(t: time.struct_time) -> float:
    """把 UTC 的 struct_time 变成时间戳，避开本机时区把「今天的新论文」错算成昨天。"""
    import calendar
    return float(calendar.timegm(t))


def parse_feed(xml_text: str) -> list[dict[str, Any]]:
    """Atom -> 条目列表。字段全部来自原文，一条都不要让模型补。"""
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        logger.warning("arXiv 响应不是合法 XML：%s", exc)
        return []
    out: list[dict[str, Any]] = []
    for e in root.findall(f"{ATOM}entry"):
        raw_id = _text(e.find(f"{ATOM}id"))
        aid = re.sub(r"^https?://arxiv\.org/abs/", "", raw_id)
        if not aid:
            continue
        pdf = ""
        abs_url = raw_id
        for ln in e.findall(f"{ATOM}link"):
            href = ln.get("href") or ""
            if ln.get("title") == "pdf":
                pdf = href
            elif ln.get("rel") == "alternate":
                abs_url = href or abs_url
        authors = [_text(a.find(f"{ATOM}name")) for a in e.findall(f"{ATOM}author")]
        cats = [c.get("term") or "" for c in e.findall(f"{ARXIV_NS}primary_category")] + \
               [c.get("term") or "" for c in e.findall(f"{ATOM}category")]
        cats = [c for c in dict.fromkeys(cats) if c]
        comment = _text(e.find(f"{ARXIV_NS}comment"))
        out.append({
            "id": aid,
            "base": base_id(aid),
            "cat": cats[0] if cats else "",
            "title": _text(e.find(f"{ATOM}title")),
            "authors": ", ".join([a for a in authors if a][:8]),
            "author_count": len([a for a in authors if a]),
            "abstract": _text(e.find(f"{ATOM}summary")),
            "link": abs_url,
            "pdf": pdf or abs_url.replace("/abs/", "/pdf/"),
            "published": _stamp(_text(e.find(f"{ATOM}published"))),
            "updated": _stamp(_text(e.find(f"{ATOM}updated"))),
            "tags": ",".join(cats[:6]),
            "comment": comment,
            "doi": _text(e.find(f"{ARXIV_NS}doi")),
            "journal_ref": _text(e.find(f"{ARXIV_NS}journal_ref")),
        })
    return out


def cite_gbt7714(item: dict[str, Any]) -> str:
    """GB/T 7714 预印本条目：作者. 题名[OL/OL]. 出版地: 出版者, 年 [引用日期]. 获取路径。
    作者超过 3 人按规范写前三位加「等」——这是「引用本文」按钮要给出的东西，不能是模型即兴编的。
    """
    authors = [a.strip() for a in str(item.get("authors") or "").split(",") if a.strip()]
    head = ", ".join(authors[:3]) + ("等" if len(authors) > 3 else "")
    ts = float(item.get("published") or 0)
    year = time.strftime("%Y", time.gmtime(ts)) if ts else ""
    aid = str(item.get("id") or "")
    url = str(item.get("link") or f"https://arxiv.org/abs/{aid}")
    today = time.strftime("%Y-%m-%d")
    parts = [f"{head}. {item.get('title', '')}[OL]", f"arXiv:{aid}", year,
             f"[{today}]", url]
    return ". ".join([p for p in parts if p]) + "."


def _query_url(cat: str, max_results: int, days: int) -> str:
    q = f"cat:{cat}"
    if days > 0:
        now = time.gmtime()
        since = time.strftime("%Y%m%d%H%M", time.gmtime(time.time() - days * 86400))
        until = time.strftime("%Y%m%d%H%M", now)
        q = f"{q} AND submittedDate:[{since} TO {until}]"
    params = {"search_query": q, "start": 0, "max_results": max(1, min(max_results, 100)),
              "sortBy": "submittedDate", "sortOrder": "descending"}
    return f"{ARXIV_API}?{urllib.parse.urlencode(params)}"


async def sync(cat: str, *, days: int = 0, max_results: int = 40,
               timeout: float = 20.0, force: bool = False) -> dict[str, Any]:
    """抓一栏最新条目并入库。返回 {ok, source, count, error}，任何失败都不抛。

    source 三态：`live`（刚抓到）、`recent`（30s 内抓过，直接复用库）、`cache`（抓失败，用旧库）。
    前端必须把这个区分显示出来，否则网络断了用户看到的还是一片整齐的目次，无从判断新旧。
    """
    if not is_known_cat(cat):
        return {"ok": False, "source": "none", "count": 0,
                "error": f"未知栏目：{cat}（可用：{', '.join(CAT_LABELS)}）"}
    gap = time.time() - _last_fetch.get(cat, 0.0)
    if not force and gap < MIN_FETCH_GAP:
        ov = db.arxiv_overview(cat)
        return {"ok": True, "source": "recent", "count": ov["count"],
                "wait": round(MIN_FETCH_GAP - gap, 1), "error": ""}
    url = _query_url(cat, max_results, days)
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=8.0),
                                     follow_redirects=True) as client:
            r = await client.get(url, headers={"User-Agent": "keyan-agent/1.0 (research digest)"})
    except httpx.TimeoutException:
        _last_fetch[cat] = time.time()
        return {"ok": False, "source": "cache", "count": db.arxiv_overview(cat)["count"],
                "error": f"arXiv 接口 {timeout:.0f}s 内未响应，已回落到库内缓存"}
    except Exception as exc:                                  # noqa: BLE001 —— 断网/DNS/TLS 都要能回落
        _last_fetch[cat] = time.time()
        logger.warning("arXiv 抓取异常：%s: %s", type(exc).__name__, exc)
        return {"ok": False, "source": "cache", "count": db.arxiv_overview(cat)["count"],
                "error": f"arXiv 接口不可达（{type(exc).__name__}），已回落到库内缓存"}
    _last_fetch[cat] = time.time()
    if r.status_code != 200:
        return {"ok": False, "source": "cache", "count": db.arxiv_overview(cat)["count"],
                "error": f"arXiv 返回 HTTP {r.status_code}，已回落到库内缓存"}
    items = parse_feed(r.text)
    if not items:
        return {"ok": False, "source": "cache", "count": db.arxiv_overview(cat)["count"],
                "error": "arXiv 返回里没有可用条目（可能该栏目近段时间没有新投稿）"}
    db.upsert_arxiv_items(items)
    return {"ok": True, "source": "live", "count": len(items), "error": ""}


def _select(items: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
    return items[:max(1, n)]


def digest_payload(cat: str, items: list[dict[str, Any]], limit: int = 6) -> str:
    """把真实条目拼成给模型的素材块——摘要截断，避免整段正文塞进提示词。"""
    lines = [f"栏目：{cat}（{CAT_LABELS.get(cat, cat)}）", "以下是 arXiv 接口返回的真实条目："]
    for i, it in enumerate(_select(items, limit), 1):
        lines.append(
            f"[{i}] arXiv:{it['id']} | {it['title']} | 投稿日期 "
            f"{time.strftime('%Y-%m-%d', time.gmtime(float(it.get('published') or 0)))} | "
            f"作者：{it['authors'] or '（接口未给出）'}\n摘要：{str(it.get('abstract') or '')[:1200]}"
        )
    return "\n".join(lines)


async def refresh_citations(ids: list[str], *, timeout: float = 15.0) -> dict[str, Any]:
    """OpenAlex 批量查被引数。一次最多 20 篇，查不到就保持 -1（未查），不写 0。"""
    want = [base_id(i) for i in ids if i][:20]
    if not want:
        return {"ok": False, "asked": 0, "updated": 0, "error": "没有需要刷新被引的条目"}
    # OpenAlex 的多个值用 | 分隔，逗号是「另一个 filter」的分隔符，写错会直接 400
    dois = "|".join(f"10.48550/arXiv.{b}" for b in want)
    url = f"{OPENALEX_API}?{urllib.parse.urlencode({'filter': f'doi:{dois}', 'per-page': 50, 'select': 'doi,cited_by_count'})}"
    try:
        async with httpx.AsyncClient(timeout=httpx.Timeout(timeout, connect=8.0),
                                     follow_redirects=True) as client:
            r = await client.get(url)
    except httpx.TimeoutException:
        return {"ok": False, "asked": len(want), "updated": 0,
                "error": f"OpenAlex {timeout:.0f}s 内未响应，被引数保持未查"}
    except Exception as exc:                                  # noqa: BLE001
        logger.warning("OpenAlex 查询异常：%s: %s", type(exc).__name__, exc)
        return {"ok": False, "asked": len(want), "updated": 0,
                "error": f"OpenAlex 不可达（{type(exc).__name__}），被引数保持未查"}
    if r.status_code != 200:
        return {"ok": False, "asked": len(want), "updated": 0,
                "error": f"OpenAlex 返回 HTTP {r.status_code}（免费额度按 IP 共享，稍后再试）"}
    pairs: dict[str, int] = {}
    try:
        data = r.json()
    except ValueError:
        return {"ok": False, "asked": len(want), "updated": 0, "error": "OpenAlex 响应不是合法 JSON"}
    for w in data.get("results") or []:
        doi = str(w.get("doi") or "").lower()
        m = re.search(r"10\.48550/arxiv\.([0-9.]+)", doi)
        if m:
            pairs[m.group(1)] = int(w.get("cited_by_count") or 0)
    # 一个 DOI 可能对应库里多个版本（v1/v2），逐个补齐
    filled: dict[str, int] = {}
    for b, c in pairs.items():
        for aid in ids:
            if base_id(aid) == b:
                filled[aid] = c
    updated = db.set_arxiv_citations(filled)
    return {"ok": True, "asked": len(want), "updated": updated, "found": len(pairs), "error": ""}
