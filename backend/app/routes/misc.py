from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import db
from ..auth import current_user

router = APIRouter()


@router.get("/api/stats")
def stats(request: Request):
    u = current_user(request)
    data = db.usage_stats(u["id"])
    scheduler = getattr(request.app.state.llm, "scheduler", None)
    data["scheduler"] = scheduler.metrics if scheduler else None
    return data


class Profile(BaseModel):
    nickname: str = Field(min_length=1, max_length=24)


@router.get("/api/profile")
def get_profile(request: Request):
    u = current_user(request)
    return {"nickname": db.get_prefs(u["id"]).get("nickname", u["username"])}


@router.put("/api/profile")
def put_profile(p: Profile, request: Request):
    u = current_user(request)
    db.save_prefs({"nickname": p.nickname.strip()}, u["id"])
    return {"nickname": p.nickname.strip()}


class ScheduleItem(BaseModel):
    title: str = Field(min_length=1, max_length=60)
    weekday: int = Field(ge=1, le=7)
    start_min: int = Field(ge=0, le=1439)
    end_min: int = Field(ge=1, le=1440)
    weeks: str = Field(default="", max_length=40)
    location: str = Field(default="", max_length=60)


@router.get("/api/schedule")
def list_schedule(request: Request):
    return db.list_schedule(current_user(request)["id"])


@router.post("/api/schedule")
def add_schedule(item: ScheduleItem, request: Request):
    u = current_user(request)
    if item.end_min <= item.start_min:
        raise HTTPException(422, "结束时间必须晚于开始时间")
    return db.add_schedule(item.model_dump(), u["id"])


def _own_schedule(sid: str, u: dict) -> None:
    s = db.get_schedule(sid)
    if not s or s["user_id"] != u["id"]:
        raise HTTPException(404, "课程不存在")


@router.put("/api/schedule/{sid}")
def update_schedule(sid: str, item: ScheduleItem, request: Request):
    u = current_user(request)
    _own_schedule(sid, u)
    if item.end_min <= item.start_min:
        raise HTTPException(422, "结束时间必须晚于开始时间")
    db.update_schedule(sid, item.model_dump())
    return {"ok": True}


@router.delete("/api/schedule/{sid}")
def delete_schedule(sid: str, request: Request):
    u = current_user(request)
    _own_schedule(sid, u)
    db.delete_schedule(sid)
    return {"ok": True}