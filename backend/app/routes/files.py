import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse

from .. import db, storage
from ..auth import current_user

logger = logging.getLogger("keyan.routes.files")
router = APIRouter()


def _own_file(fid: str, u: dict) -> dict:
    f = db.get_file(fid)
    if not f or f["user_id"] != u["id"]:
        raise HTTPException(404, "文件不存在")
    return f


@router.post("/api/files")
async def upload(request: Request, file: UploadFile):
    u = current_user(request)
    data = await file.read()
    try:
        meta = storage.save_upload(file.filename or "unnamed", data, u["id"])
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return meta


@router.get("/api/files")
def list_files(request: Request):
    u = current_user(request)
    return db.list_files(u["id"])


@router.get("/api/files/{fid}/download")
def download(fid: str, request: Request):
    u = current_user(request)
    f = _own_file(fid, u)
    return FileResponse(f["path"], filename=f["name"])


@router.post("/api/files/{fid}/extract")
def extract(fid: str, request: Request):
    u = current_user(request)
    f = _own_file(fid, u)
    try:
        text = storage.extract_text(f["path"], f["ext"])
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except Exception as exc:
        logger.warning("解析失败 %s: %s", fid, exc)
        raise HTTPException(422, f"文件解析失败：{exc}")
    return {"id": fid, "name": f["name"], "chars": len(text), "text": text}


@router.delete("/api/files/{fid}")
def delete(fid: str, request: Request):
    u = current_user(request)
    f = _own_file(fid, u)
    db.delete_file(fid)
    Path(f["path"]).unlink(missing_ok=True)
    return {"ok": True}


@router.get("/api/artifacts/{jid}/{name}")
def artifact(jid: str, name: str, request: Request):
    u = current_user(request)
    job = db.get_job(jid)
    if not job or job["user_id"] != u["id"]:
        raise HTTPException(404, "产物不存在")
    try:
        p = storage.artifact_path(jid, name)
    except ValueError:
        raise HTTPException(422, "非法产物路径")
    if not p.is_file():
        raise HTTPException(404, "产物不存在")
    return FileResponse(p, filename=name)