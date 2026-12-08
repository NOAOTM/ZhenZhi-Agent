import logging

from fastapi import APIRouter, HTTPException, Request, UploadFile
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import FileResponse

from .. import db, excel_tool, storage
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


@router.get("/api/files/{fid}/download")
def download(fid: str, request: Request):
    u = current_user(request)
    f = _own_file(fid, u)
    return FileResponse(f["path"], filename=f["name"])


@router.get("/api/files/{fid}/text", summary="沉浸式阅读的正文（仅属主）")
async def reading(request: Request, fid: str):
    """把已解析出的正文交给前端阅读面板。

    列表、上传、解析详情一律还是不返回正文——只有这里，且必须先过 `_own_file`。
    没解析过的文件（扫描件/加密）返回空 text + 如实 notice，让前端提示改用 PDF 预览，
    而不是渲染一片空白让人以为文件是空的。
    """
    u = current_user(request)
    f = _own_file(fid, u)
    res = await run_in_threadpool(storage.reading_text, f)
    return {"id": fid, "name": f["name"], "ext": f["ext"], **res}


@router.get("/api/files/{fid}/view", summary="在浏览器里原样打开（Content-Disposition: inline）")
def view(fid: str, request: Request):
    """和 /download 同一个文件、同一道属主校验，只差响应头。

    没有这条路由，iframe 里的 PDF 会变成「点开就下载」——沉浸式阅读左侧那块就废了。
    """
    u = current_user(request)
    f = _own_file(fid, u)
    return FileResponse(f["path"], filename=f["name"], content_disposition_type="inline")


@router.post("/api/files/{fid}/extract")
async def extract(fid: str, request: Request):
    """重新解析并索引，返回元信息（页数/字数/分块数），不含正文。"""
    u = current_user(request)
    f = _own_file(fid, u)
    meta = await run_in_threadpool(storage.index_file, f, True)
    if meta["index_status"] == "error":
        raise HTTPException(422, meta["index_error"] or "文件解析失败")
    return meta


@router.get("/api/files/{fid}/table", summary="读取表格文件的列名与行数（供绘图选列）")
def table_columns(fid: str, request: Request, preview: int = 3):
    """列名由后端解析：XLSX 是 zip+xml，浏览器拆不动，前端自己读只会拿到乱码。"""
    u = current_user(request)
    f = _own_file(fid, u)
    try:
        rows, cut = storage.table_rows(str(f["path"]), f["ext"])
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    except Exception as exc:
        logger.warning("表格解析失败 %s: %s", f["name"], exc)
        raise HTTPException(422, f"表格解析失败：{type(exc).__name__}")
    cols = [c for c in (rows[0].keys() if rows else []) if c]
    n = max(0, min(int(preview), 20))
    # numeric_cols 是绘图真正会用的那几列：把它随预览一起回给前端，用户就能自己看出
    # 「文件里有这一列」和「后端把这列判成了文本列」的差别，而不是只看到一句报错。
    # 明细只给比例与**形状指纹**（`5字[999_A]`），不给单元格原值。
    report = excel_tool.brute_report(rows, cols)
    return {
        "name": f["name"], "ext": f["ext"], "rows": len(rows), "columns": cols,
        "numeric_cols": report["numeric_cols"],
        "numeric_detail": [{"column": r["column"], "numeric": r["numeric"],
                            "probed": r["probed"], "share": r["share"],
                            "blank": r["blank"]} for r in excel_tool.column_report(rows, cols)],
        "min_numeric_share": excel_tool.MIN_NUMERIC_SHARE,
        "truncated": bool(cut), "preview": [{k: r.get(k) for k in cols} for r in rows[:n]],
    }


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
