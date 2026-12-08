"""知识前沿（期刊门户）的 arXiv 接口：本期目次、过刊、点击行为、排行、被引回填。

接口一律返回 200 + 明确字段，不抛 500：抓不到就回缓存并把 `source` 标成 cache，
让页面能说清「这是几点的快照」而不是假装数据是新的。
"""
from __future__ import annotations

import time

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import arxiv, db
from ..auth import current_user

router = APIRouter()


def _since(days: int) -> float:
    """days>0 就是「网络首发」窗口；0 表示整栏最新，不做时间过滤。"""
    return time.time() - days * 86400.0 if days > 0 else 0.0


class TrackIn(BaseModel):
    id: str = Field(min_length=1, max_length=40)
    kind: str = Field(default="view", description="view=在线阅读，pdf=下载 PDF")


class CitationsIn(BaseModel):
    cat: str = Field(default="", max_length=60)
    ids: list[str] = Field(default_factory=list, max_length=20)


@router.get("/api/arxiv/cats", summary="可追踪的 arXiv 栏目")
def cats():
    return {"categories": [{"key": c["key"], "label": c["label"]} for c in arxiv.CATEGORIES],
            "min_fetch_gap_seconds": arxiv.MIN_FETCH_GAP}


@router.post("/api/arxiv/sync", summary="抓取一栏最新条目并入库")
async def sync(request: Request, cat: str = "cond-mat.mes-hall", days: int = 0,
               max_results: int = 40, force: bool = False):
    """`days>0` 只收近 N 天投稿（网络首发），`days=0` 收该栏最新一批（本期目次）。"""
    u = current_user(request)
    res = await arxiv.sync(cat, days=days, max_results=max_results, force=force)
    items = db.arxiv_items(cat=cat, limit=max(1, min(max_results, 100)),
                           user_id=u["id"], since=_since(days))
    return {**res, "cat": cat, "items": items, "overview": db.arxiv_overview(cat),
            "months": db.arxiv_months(cat)}


@router.get("/api/arxiv/items", summary="本期目次 / 网络首发 / 过刊浏览 / 站内搜索")
def items(request: Request, cat: str = "", month: str = "", q: str = "",
          order: str = "latest", limit: int = 30, offset: int = 0, days: int = 0):
    u = current_user(request)
    return db.arxiv_items(cat=cat, month=month, q=q.strip(), order=order,
                          limit=limit, offset=offset, user_id=u["id"], since=_since(days))


@router.get("/api/arxiv/ranking", summary="阅读榜 / 下载榜 / 被引榜")
def ranking(request: Request, kind: str = "pdf", cat: str = "", limit: int = 8):
    current_user(request)
    try:
        return {"kind": kind, "rows": db.arxiv_ranking(kind=kind, cat=cat, limit=limit)}
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@router.post("/api/arxiv/track", summary="记一次真实点击（阅读/下载）")
def track(body: TrackIn, request: Request):
    u = current_user(request)
    try:
        return db.track_arxiv(u["id"], body.id, body.kind)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@router.get("/api/arxiv/overview", summary="刊头元信息：库内条数、最新投稿、上次抓取时间")
def overview(request: Request, cat: str = ""):
    """页面一进来先问这个：读库是毫秒级的，目次能秒开，抓取交给用户点按钮。"""
    current_user(request)
    return {"overview": db.arxiv_overview(cat), "months": db.arxiv_months(cat),
            "cat": cat, "label": arxiv.CAT_LABELS.get(cat, cat)}


@router.get("/api/arxiv/item/{item_id}", summary="单条条目（榜单点进去时用）")
def item(item_id: str, request: Request):
    u = current_user(request)
    it = db.arxiv_get(item_id, u["id"])
    if not it:
        raise HTTPException(404, "该条目尚未入库，请先抓取本期目次")
    return it


@router.get("/api/arxiv/cite/{item_id}", summary="GB/T 7714 引用条目")
def cite(item_id: str, request: Request):
    current_user(request)
    it = db.arxiv_get(item_id)
    if not it:
        raise HTTPException(404, "该条目尚未入库，请先抓取本期目次")
    return {"id": item_id, "cite": arxiv.cite_gbt7714(it)}


@router.post("/api/arxiv/citations", summary="用 OpenAlex 回填被引数")
async def citations(body: CitationsIn, request: Request):
    current_user(request)
    ids = body.ids or db.arxiv_uncited(body.cat, limit=20)
    return await arxiv.refresh_citations(ids)
