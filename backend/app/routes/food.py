"""美食推荐的 UGC 接口：瀑布流、发布、点赞/收藏、评论、排行榜。

这一板块原来是「模型说什么就显示什么」：点赞数写死 `liked ? 1 : 0`、只存 localStorage，
换台设备就归零。现在所有反应都落库，计数由 SQL 数真实行得到——排行榜数的也是真实反应，
不是模型随口报的「人气」。

内容按账户隔离：列表、排行、评论可见性都以 current_user 为界，A 的笔记不会进 B 的瀑布流。
"""
from __future__ import annotations

import re
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import db
from ..auth import current_user

router = APIRouter()

# 封面只允许站内两类来源：随包发布的 /food/*.jpg 静态图，或本人生成/渲染出来的 /api/images/xxx。
# 放开成任意 URL 等于把瀑布流变成第三方追踪与混合内容的入口，也守不住「刷新还在」。
_COVER = re.compile(r"^(/food/[A-Za-z0-9._-]+\.jpg|/api/images/[a-z0-9._-]+)$")


class FoodPostIn(BaseModel):
    title: str = Field(default="", max_length=120)
    body: str = Field(default="", max_length=8000)
    cover: str = Field(default="", max_length=200)
    tags: str = Field(default="", max_length=200)
    source: str = Field(default="user", description="user=自己发布，ai=把 AI 推荐存进瀑布流")
    job_id: str = Field(default="", max_length=64)


class ReactionIn(BaseModel):
    kind: str = Field(description="like | fav")
    on: bool = True


class CommentIn(BaseModel):
    content: str = Field(min_length=1, max_length=2000)


def _own_post(pid: str, u: dict) -> dict:
    p = db.get_food_post(pid)
    if not p or p["user_id"] != u["id"]:
        raise HTTPException(404, "笔记不存在")
    return p


def _clean_cover(cover: str) -> str:
    cover = (cover or "").strip()
    if not cover:
        return ""
    if not _COVER.match(cover):
        raise HTTPException(422, "封面只能是站内图片（/food/xxx.jpg 或 /api/images/xxx）")
    return cover


def _clean_tags(tags: str) -> str:
    parts = [t.strip().lstrip("#") for t in re.split(r"[,，\s]+", tags or "")]
    parts = [p for p in parts if p][:8]
    if any(len(p) > 20 for p in parts):
        raise HTTPException(422, "单个标签不超过 20 字")
    return ",".join(parts)


@router.get("/api/food/posts", summary="我的美食瀑布流")
def list_posts(request: Request, tag: str = "", q: str = "", limit: int = 30, offset: int = 0):
    u = current_user(request)
    return db.list_food_posts(u["id"], tag=tag.strip().lstrip("#"), q=q.strip(),
                              limit=limit, offset=offset)


@router.get("/api/food/rankings", summary="按真实反应排序的排行榜")
def rankings(request: Request, kind: str = "likes", limit: int = 8):
    u = current_user(request)
    try:
        return db.food_rankings(u["id"], kind=kind, limit=limit)
    except ValueError as exc:
        raise HTTPException(422, str(exc))


@router.post("/api/food/posts", summary="发布/存一条笔记", status_code=201)
def create_post(post: FoodPostIn, request: Request):
    u = current_user(request)
    title = post.title.strip()
    if not title:
        raise HTTPException(422, "标题不能为空")
    if post.source not in ("user", "ai"):
        raise HTTPException(422, "source 只能是 user 或 ai")
    rec = db.add_food_post(u["id"], title=title, body=post.body.strip(),
                           cover=_clean_cover(post.cover), tags=_clean_tags(post.tags),
                           source=post.source, job_id=post.job_id)
    return {**rec, "like_count": 0, "fav_count": 0, "comment_count": 0,
            "i_liked": False, "i_faved": False, "author": u["username"]}


@router.delete("/api/food/posts/{pid}", summary="删除笔记（连带反应与评论）")
def delete_post(pid: str, request: Request):
    u = current_user(request)
    _own_post(pid, u)
    return {"ok": db.delete_food_post(pid, u["id"])}


@router.put("/api/food/posts/{pid}/reaction", summary="点赞/收藏（幂等开关）")
def react(pid: str, body: ReactionIn, request: Request):
    u = current_user(request)
    _own_post(pid, u)
    if body.kind not in db.FOOD_REACTION_KINDS:
        raise HTTPException(422, f"kind 只能是 {list(db.FOOD_REACTION_KINDS)} 之一")
    out = db.set_food_reaction(pid, u["id"], body.kind, body.on)
    if out is None:
        raise HTTPException(404, "笔记不存在")
    return out


@router.get("/api/food/posts/{pid}/comments", summary="笔记评论")
def get_comments(pid: str, request: Request):
    u = current_user(request)
    _own_post(pid, u)
    return db.list_food_comments(pid)


@router.post("/api/food/posts/{pid}/comments", summary="发表评论", status_code=201)
def add_comment(pid: str, body: CommentIn, request: Request):
    u = current_user(request)
    _own_post(pid, u)
    text = body.content.strip()
    if not text:
        raise HTTPException(422, "评论内容不能为空")
    rec = db.add_food_comment(pid, u["id"], text)
    if rec is None:
        raise HTTPException(404, "笔记不存在")
    return rec


@router.delete("/api/food/comments/{cid}", summary="删除自己的评论")
def delete_comment(cid: str, request: Request):
    u = current_user(request)
    c = db.get_food_comment(cid)
    if not c:
        raise HTTPException(404, "评论不存在")
    _own_post(c["post_id"], u)
    return {"ok": db.delete_food_comment(cid, u["id"])}
