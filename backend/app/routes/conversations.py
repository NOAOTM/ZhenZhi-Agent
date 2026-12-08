from fastapi import APIRouter, HTTPException, Request

from .. import db
from ..auth import current_user

router = APIRouter()


@router.get("/api/conversations")
def list_conversations(request: Request, module: str | None = None):
    u = current_user(request)
    if module is not None and module not in ("agent", "figure", "polish", "translate", "library"):
        raise HTTPException(status_code=422, detail="module 取值不合法")
    return db.list_conversations(module, u["id"])


@router.get("/api/conversations/{cid}")
def get_conversation(cid: str, request: Request):
    u = current_user(request)
    conv = db.get_conversation(cid)
    if not conv or conv["user_id"] != u["id"]:
        raise HTTPException(status_code=404, detail="对话不存在")
    return conv


@router.delete("/api/conversations/{cid}")
def delete_conversation(cid: str, request: Request):
    u = current_user(request)
    conv = db.get_conversation(cid)
    if not conv or conv["user_id"] != u["id"]:
        raise HTTPException(status_code=404, detail="对话不存在")
    db.delete_conversation(cid)
    return {"ok": True}