"""模块十对外接口：深度联网文献分析任务 + 报告 PDF 下载。

传输层直接复用模块六的 jobs/SSE，所以这里只做三件事：
把 /api/advanced-research 映射成 research 任务、给出结构化的 /result、
以及带鉴权的报告文件下载（不用静态挂载，避免任何人拿到 job_id 就能下别人的报告）。
"""
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from .. import db, jobs, storage
from ..auth import current_user

router = APIRouter()


class ResearchRequest(BaseModel):
    query: str = Field(min_length=4, max_length=2000,
                       description="要分析的研究问题/主题")
    file_ids: list[str] = Field(default_factory=list, max_length=5,
                                description="已上传文献 id，最多 5 个（可不传，仅联网检索）")
    level: str = Field(default="deep", description="推理档位：instant/light/standard/deep/research/ultra")
    model_override: str | None = Field(default=None, description="fast/big，留空按策略自动选")
    conversation_id: str | None = Field(default=None, description="续写到已有会话，留空则新建")


class ResearchResult(BaseModel):
    task_id: str
    status: str = Field(description="running / done / error / timeout / cancelled")
    title: str = ""
    markdown: str = ""
    mermaid: str = ""
    pdf_url: str | None = Field(default=None,
                                description="PDF 访问路径；导出失败时为 null，原因见 pdf_error")
    pdf_error: str = Field(default="", description="PDF 导出失败原因（正文与逻辑图不受影响）")
    diagram_error: str = Field(default="", description="逻辑图未生成/自检未通过的原因")
    error: str = ""
    sources: list[dict] = Field(default_factory=list)
    model: str = ""
    llm_status: str = ""
    elapsed_seconds: float = 0.0
    progress: dict | None = None
    steps: list[dict] = Field(default_factory=list)


def _own_job(jid: str, uid: str) -> dict:
    job = db.get_job(jid)
    if not job or job["user_id"] != uid:
        raise HTTPException(404, "任务不存在")
    return job


@router.post("/api/advanced-research", summary="提交深度联网文献分析任务",
             response_model=dict, status_code=202)
async def start_research(req: ResearchRequest, request: Request):
    u = current_user(request)
    if req.model_override not in jobs.OVERRIDES:
        raise HTTPException(422, "model_override 须为 fast/big 或省略")
    if req.level not in jobs.LEVELS:
        raise HTTPException(422, "level 非法")
    payload = req.model_dump()
    jid = jobs.start_job("research", payload, u["id"], request.app.state.llm)
    return {"task_id": jid, "status": "running",
            "events_url": f"/api/jobs/{jid}/events",
            "message": "任务已提交：联网检索 → 文献要点 → 深度分析 → 逻辑图 → 导出 PDF"}


@router.get("/api/advanced-research", summary="按会话回看深度分析任务", response_model=dict)
def list_research(request: Request, conversation_id: str | None = None, limit: int = 5):
    """前端重新打开历史会话时用它在对话里找回报告面板（PDF 已过期则 pdf_url 为空）。"""
    u = current_user(request)
    rows = db.list_jobs(kind="research", user_id=u["id"], conversation_id=conversation_id,
                        limit=limit)
    items = []
    for r in rows:
        res = db.job_result(r["id"])
        items.append({
            "task_id": r["id"],
            "status": r["status"],
            "query": res.get("query") or (r.get("payload") or {}).get("query") or "",
            "title": res.get("title") or "",
            "pdf_url": res.get("pdf_url") or "",
            "has_result": bool(res.get("markdown")),
            "created_at": r.get("created_at") or 0,
        })
    return {"items": items}


@router.get("/api/advanced-research/{task_id}", summary="查询任务进度",
            response_model=dict)
def research_progress(task_id: str, request: Request):
    u = current_user(request)
    job = _own_job(task_id, u["id"])
    snap = jobs.job_status(task_id, request)
    return {"task_id": task_id, "status": job["status"],
            "steps": snap["steps"], "progress": snap["progress"],
            "artifacts": snap["artifacts"], "error": snap["error"] or "",
            "elapsed_seconds": snap["elapsed_seconds"]}


@router.get("/api/advanced-research/{task_id}/result", summary="获取分析报告结果",
            response_model=ResearchResult)
def research_result(task_id: str, request: Request):
    u = current_user(request)
    job = _own_job(task_id, u["id"])
    res = db.job_result(task_id)
    error = res.get("error") or ""
    if job["status"] in ("error", "cancelled", "timeout") and not res.get("error"):
        # 任务在写出 result 之前就中断（致命节点超时/看门狗回收）：从事件流里找回那句中文提示
        for ev in reversed(db.job_events_from(task_id, 1)):
            if ev.get("type") in ("error", "cancelled"):
                error = ev.get("message") or ("任务已取消" if ev.get("type") == "cancelled" else "")
                break
    return ResearchResult(
        task_id=task_id, status=job["status"],
        title=res.get("title") or "",
        markdown=res.get("markdown") or "",
        mermaid=res.get("mermaid") or "",
        pdf_url=res.get("pdf_url") or None,
        pdf_error=res.get("pdf_error") or "",
        diagram_error=res.get("diagram_error") or "",
        error=error or "",
        sources=res.get("sources") or [],
        model=res.get("model") or "",
        llm_status=res.get("llm_status") or "",
        elapsed_seconds=float(job["updated_at"] - job["created_at"]),
    )


@router.get("/api/reports/{jid}/{name}", summary="下载分析报告 PDF")
def download_report(jid: str, name: str, request: Request, inline: bool = False):
    """鉴权 + 归属校验 + 路径穿越防护；报告默认按附件下载，inline=1 时浏览器内预览。"""
    u = current_user(request)
    _own_job(jid, u["id"])
    if name != "report.pdf":
        raise HTTPException(404, "报告不存在")
    try:
        path = storage.report_path(jid, name)
    except ValueError:
        raise HTTPException(400, "非法的报告路径")
    if not path.is_file():
        raise HTTPException(410, "报告已过期或尚未生成，请重新发起分析")
    headers = {"Cache-Control": "private, max-age=3600"}
    if inline:
        return FileResponse(path, media_type="application/pdf", headers=headers)
    return FileResponse(path, media_type="application/pdf", filename=name, headers=headers)
