import asyncio
import logging
import time
import uuid
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.gzip import GZipMiddleware

from . import dataflow, db, formula_executor, image_gen, pdf_report, plot_3d, storage, web_search
from .config import load_settings
from .llm import make_service
from . import jobs
from .auth import admin_router, router as auth_router, hash_password
from .routes import (advanced_research, arxiv, conversations, files, food, misc, prefs,
                        ppt, structured)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("keyan.main")

settings = load_settings()


def sweep() -> None:
    """启动即清一次过期产物：报告 PDF 默认只留 24 小时，别让磁盘无限涨。"""
    try:
        files_removed = storage.cleanup_reports(settings.report_retain_hours)
        cache_removed = db.web_cache_purge(settings.search_cache_hours)
        stale = db.prune_jobs_result(settings.report_retain_hours)
        if files_removed or cache_removed or stale:
            logger.info("清理：报告 %d 个、检索缓存 %d 条、失效 pdf_url %d 条",
                        files_removed, cache_removed, stale)
    except Exception as exc:                       # 清理失败绝不能挡住启动
        logger.warning("过期产物清理失败: %s", exc)


async def _cleanup_loop(period_seconds: float = 6 * 3600.0) -> None:
    """长跑进程里也要定期清，否则一周不重启就把 /data 写满了。"""
    while True:
        await asyncio.sleep(period_seconds)
        await asyncio.to_thread(sweep)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db(settings.sqlite_path)
    storage.init(Path(settings.sqlite_path).parent)
    storage.configure(max_upload_bytes=int(settings.max_upload_gb * 1024 ** 3),
                      report_dir=settings.report_dir,
                      excel_parser=settings.excel_parser,
                      excel_formula_policy=settings.excel_formula_policy,
                      excel_native_types=settings.excel_native_types)
    jobs.configure(job_timeout_seconds=settings.job_timeout_seconds, settings=settings)
    web_search.configure(settings)
    image_gen.configure(settings)
    plot_3d.configure(settings)
    admin_id = db.ensure_admin(settings.admin_username, hash_password(settings.admin_password))
    logger.info("管理员账号就绪: %s", settings.admin_username)
    orphans = db.list_jobs("running", None, 1000)
    for j in orphans:
        db.add_job_event(j["id"], {"type": "error",
                                   "message": "后端重启导致该任务中断，请在页面上重试。"})
        db.set_job_status(j["id"], "error")
    if orphans:
        logger.warning("回收重启前遗留的运行中任务 %d 个", len(orphans))
    sweep()
    app.state.llm = make_service(settings)
    warmup_task = asyncio.create_task(app.state.llm.warmup())
    app.state.warmup_task = warmup_task
    cleaner = asyncio.create_task(_cleanup_loop())
    # 看门狗必须比任何任务先起：进程重启后库里可能还留着上一世代的 running 僵尸
    watchdog = asyncio.create_task(jobs.watchdog_loop())
    app.state.watchdog_task = watchdog
    writable = storage.reports_probe()
    app.state.reports_error = writable
    if writable:
        logger.error("报告目录不可写，PDF 导出将自动降级为 Markdown：%s", writable)
    logger.info("后端已启动 (runtime=%s llm=%s db=%s)",
                settings.backend_runtime, settings.llm_mode, settings.db_mode)
    logger.info("熔断预算：静默 %.0fs / 看门狗周期 %.0fs / 节点超时 %s",
                settings.job_idle_seconds, settings.watchdog_period_seconds,
                settings.node_timeouts())
    s3 = plot_3d.status()
    if not s3["available"]:
        logger.error("3D 曲面渲染依赖缺失（%s），/api/generate-3d-surface 将返回中文错误",
                     s3["error"])
    yield
    cleaner.cancel()
    watchdog.cancel()
    warmup_task.cancel()
    await web_search.aclose()
    await image_gen.aclose()


app = FastAPI(title="科研助手 API", lifespan=lifespan)


class GZipExceptSSE:
    """压缩 JSON 响应，但事件流必须绕过：gzip 会攒块，首字延迟就废了。"""

    def __init__(self, app, minimum_size: int = 1024) -> None:
        self.plain_app = app
        self.gzip_app = GZipMiddleware(app, minimum_size=minimum_size)

    async def __call__(self, scope, receive, send) -> None:
        path = scope.get("path", "") if scope["type"] == "http" else ""
        if path.startswith("/api/jobs/") and path.endswith("/events"):
            await self.plain_app(scope, receive, send)
        else:
            await self.gzip_app(scope, receive, send)


app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.cors_origins.split(",") if o.strip()],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PUT", "DELETE"],
    allow_headers=["Content-Type"],
)
app.add_middleware(GZipExceptSSE, minimum_size=1024)

_hits: dict[str, deque] = defaultdict(deque)
_read_hits: dict[str, deque] = defaultdict(deque)
_llm_hits: dict[str, deque] = defaultdict(deque)
LLM_PATHS = {"/api/structured", "/api/advanced-research", "/api/generate-image",
             "/api/generate-ppt"}


@app.middleware("http")
async def rate_limit(request: Request, call_next):
    """GET 走独立的读桶：门户一次进来要并发好几个只读接口（栏目/刊头/目次），
    和写请求共用 60/分 会让正常浏览被 429 挡掉。读仍限流，只是额度更宽。"""
    ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    path = request.url.path
    is_get = request.method == "GET"
    buckets = [((_read_hits, settings.rate_limit_read_per_min) if is_get
                else (_hits, settings.rate_limit_per_min))]
    if path in LLM_PATHS or (path == "/api/jobs" and request.method == "POST"):
        buckets.append((_llm_hits, settings.rate_limit_llm_per_min))
    for bucket, limit in buckets:
        key = f"{ip}:{id(bucket)}"
        q = bucket[key]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= limit:
            return JSONResponse(status_code=429,
                                content={"detail": "请求过于频繁，请稍后再试"})
        q.append(now)
    return await call_next(request)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    """未捕获异常也要说清是「什么错了」，绝不回一条没有原因的 500。

    原来只回「服务内部错误，请稍后重试」：用户看不到名堂，我们也只能靠猜——
    公式/绘图这类链路一旦冒出一个漏网异常，前端就只剩一条红色空错误。
    这里带上异常类型与首 200 字文本，再加一个能对上服务端日志的追踪号。
    """
    trace = uuid.uuid4().hex[:8]
    logger.exception("[TRACE %s] 未处理异常: %s %s", trace, request.method, request.url.path)
    detail = str(exc).strip().replace("\n", " ")[:200] or "未给出原因"
    return JSONResponse(status_code=500, content={
        "detail": f"服务内部错误：{type(exc).__name__}: {detail}（追踪号 {trace}，请把这句发给开发者）",
        "trace": trace})


@app.get("/ready")
def ready():
    return {"ok": True}


@app.get("/health")
async def health():
    llm_health = await app.state.llm.health()
    db_ok = db.ping()
    ok = llm_health["ok"] and db_ok
    payload = {
        "status": "ok" if ok else "degraded",
        "llm": llm_health["llm"],
        "db": {"ok": db_ok},
        "config": {"llm_mode": settings.llm_mode, "db_mode": settings.db_mode,
                   "max_upload_mb": round(settings.max_upload_gb * 1024),
                   "job_timeout_seconds": settings.job_timeout_seconds,
                   "search": web_search.status(),
                   "pdf": {"engine": settings.pdf_engine,
                           "retain_hours": settings.report_retain_hours,
                           "min_free_mem_mb": settings.min_free_mem_mb,
                           "weasyprint_ready": pdf_report.weasyprint_ready(),
                           "preface": settings.report_preface,
                           "cjk_font": pdf_report.cjk_font()[0],
                           "font_probe": pdf_report.cjk_font()[1],
                           "reports_writable": getattr(app.state, "reports_error", "") == "",
                           "reports_error": getattr(app.state, "reports_error", "")},
                   "limits": {"watchdog_period_seconds": settings.watchdog_period_seconds,
                              "job_idle_seconds": settings.job_idle_seconds,
                              "job_timeout_seconds": settings.job_timeout_seconds,
                              "node_timeouts": settings.node_timeouts(),
                              # 直接从 KINDS + SUB_BUCKETS 取，不再手抄一遍名单：
                              # 上一版抄漏过 inspiration-drill，排障时对着 /health 以为深挖档走整档预算
                              "job_budget": {k: round(settings.job_budget(k)) for k in
                                             sorted(jobs.KINDS | set(jobs.SUB_BUCKETS))}},
                   "image": image_gen.status(),
                   "excel": storage.excel_settings(),
                   "research": {"mode": settings.research_mode,
                                "report_style": settings.research_report_style,
                                "subquestions": settings.research_max_subquestions,
                                "reflect_rounds": settings.research_reflect_rounds},
                   "surface3d": plot_3d.status(),
                   "dataflow": dataflow.status(),
                   # 沙箱在健康检查里只报口径与上一次执行的事实，绝不现场跑用户代码
                   "formula": formula_executor.status()},
    }
    return JSONResponse(status_code=200 if ok else 503, content=payload)


app.include_router(jobs.router)
app.include_router(auth_router)
app.include_router(admin_router)
app.include_router(files.router)
app.include_router(misc.router)
app.include_router(structured.router)
app.include_router(conversations.router)
app.include_router(prefs.router)
app.include_router(advanced_research.router)
app.include_router(food.router)
app.include_router(arxiv.router)
app.include_router(ppt.router)
app.include_router(image_gen.router)
app.include_router(plot_3d.router)