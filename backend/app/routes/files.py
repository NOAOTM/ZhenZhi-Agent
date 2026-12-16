import logging

from fastapi import APIRouter, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from .. import db, storage
from ..chart_data import read_table
from ..auth import current_user

logger = logging.getLogger("keyan.routes.files")
router = APIRouter()
CHUNK = 1024 * 1024


def _own_file(fid: str, u: dict) -> dict:
    f = db.get_file(fid)
    if not f or f["user_id"] != u["id"]:
        raise HTTPException(404, "文件不存在")
    return f


@router.post("/api/files")
async def upload(request: Request, file: UploadFile):
    """流式落盘 + 后台分块索引，响应只有元信息，绝不返回正文。"""
    u = current_user(request)
    try:
        spool = storage.new_spool(file.filename or "unnamed")
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    try:
        while True:
            piece = await file.read(CHUNK)
            if not piece:
                break
            spool.write(piece)
        if spool.size == 0:
            raise ValueError("空文件")
        path = spool.commit()
    except storage.TooLarge as exc:
        spool.abort()
        raise HTTPException(413, str(exc))
    except ValueError as exc:
        spool.abort()
        raise HTTPException(422, str(exc))
    except Exception as exc:
        spool.abort()
        logger.warning("上传失败 %s: %s", file.filename, exc)
        raise HTTPException(422, f"上传失败：{exc}")

    rec = db.add_file(spool.name, spool.size, spool.ext, str(path), u["id"])
    meta = await run_in_threadpool(storage.index_file, rec, True)
    logger.info("上传 %s (%d bytes, %s)", meta["name"], meta["size"], meta["index_status"])
    return meta


@router.get("/api/files")
def list_files(request: Request):
    u = current_user(request)
    return [storage.meta_from_record(f) for f in db.list_files(u["id"])]


@router.get("/api/files/{fid}/table")
def table(fid: str, request: Request):
    u=current_user(request); f=_own_file(fid,u)
    try: rows=read_table(f["path"],f["ext"])
    except Exception as exc: raise HTTPException(422,str(exc))
    return {"columns":list(rows[0]) if rows else [],"rows":rows[:2000]}

@router.get("/api/files/{fid}/download")
def download(fid: str, request: Request):
    u = current_user(request)
    f = _own_file(fid, u)
    return FileResponse(f["path"], filename=f["name"])


@router.post("/api/files/{fid}/extract")
async def extract(fid: str, request: Request):
    """重新解析并索引，返回元信息（页数/字数/分块数），不含正文。"""
    u = current_user(request)
    f = _own_file(fid, u)
    meta = await run_in_threadpool(storage.index_file, f, True)
    if meta["index_status"] == "error":
        raise HTTPException(422, meta["index_error"] or "文件解析失败")
    return meta


@router.delete("/api/files/{fid}")
def delete(fid: str, request: Request):
    u = current_user(request)
    _own_file(fid, u)
    db.delete_file(fid)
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
