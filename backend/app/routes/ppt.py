"""文献转组会 PPT 的对外入口。

传输层全部复用模块六的 jobs/SSE：本文件只做参数校验、属主校验和建号，
进度走 /api/jobs/{id}/status（或 /events），下载走带鉴权的 /api/artifacts/{jid}/{name}。
不再另开一套轮询与静态目录——产物落进 jobs 的 artifacts 目录才能沿用「只有属主能下」这条
既有校验，换成公共目录就等于把别人的文献汇报挂在了公网上。
"""
from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from .. import db, jobs
from ..auth import current_user

router = APIRouter()


class PptRequest(BaseModel):
    file_id: str | None = Field(default=None, max_length=64,
                                description="文献库中的文件 id（与 text 二选一，优先按 file_id）")
    text: str | None = Field(default=None, max_length=200000,
                             description="没入库时可直接粘贴文献全文（≥40 字）")
    level: str = Field(default="standard",
                       description="推理档位：instant/light/standard/deep/research/ultra")
    model_override: str | None = Field(default=None, description="fast/big，留空按策略自动选")


class PptAccepted(BaseModel):
    task_id: str
    status: str = "running"
    events_url: str = Field(description="SSE 事件流；断线可用 /api/jobs/{task_id}/status 兜底")
    message: str = ""


@router.post("/api/generate-ppt", summary="提交「文献转组会 PPT」任务",
             response_model=PptAccepted, status_code=202)
async def start_ppt(req: PptRequest, request: Request):
    u = current_user(request)
    if req.model_override not in jobs.OVERRIDES:
        raise HTTPException(422, "model_override 须为 fast/big 或省略")
    if req.level not in jobs.LEVELS:
        raise HTTPException(422, f"level 非法，可选 {'/'.join(sorted(jobs.LEVELS))}")
    fid = (req.file_id or "").strip()
    body = (req.text or "").strip()
    if not fid and len(body) < 40:
        raise HTTPException(422, "请提供 file_id，或粘贴不少于 40 字的文献全文")
    if fid:
        f = db.get_file(fid)
        if not f or f["user_id"] != u["id"]:
            raise HTTPException(404, "文件不存在或无权访问")
    payload: dict = {"level": req.level, "model_override": req.model_override}
    if fid:
        payload["file_id"] = fid
    else:
        payload["text"] = body
    jid = jobs.start_job("ppt", payload, u["id"], request.app.state.llm)
    return {"task_id": jid, "status": "running", "events_url": f"/api/jobs/{jid}/events",
            "message": "任务已提交：解析检索 → 提炼结构 → 编排大纲 → 生成可编辑 PPTX"}


@router.get("/api/generate-ppt/{task_id}", summary="回看某次 PPT 任务的产物与依据",
            response_model=dict)
def ppt_result(task_id: str, request: Request):
    """给「刷新页面后还想拿到下载链接」用的窄接口，数据源仍是任务事件与结果。

    只回属主：jobs 的产物目录按 job_id 隔离，这里再查一次 user_id 才不会串号。
    """
    u = current_user(request)
    job = db.get_job(task_id)
    if not job or job["user_id"] != u["id"] or job["kind"] != "ppt":
        raise HTTPException(404, "任务不存在")
    res = db.job_result(task_id) or {}
    return {"task_id": task_id, "status": job["status"],
            "pages": res.get("pages") or 0, "bytes": res.get("bytes") or 0,
            "ppt_url": res.get("ppt_url") or "", "file_name": res.get("file_name") or "",
            "extracted_by": res.get("extracted_by") or "",
            "suspect_numbers": res.get("suspect_numbers") or 0,
            "error": res.get("error") or "", "verify": res.get("verify") or {}}
