import asyncio
import logging
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from starlette.middleware.gzip import GZipMiddleware

from . import db, storage
from .config import load_settings
from .llm import make_service
from . import jobs
from .auth import admin_router, router as auth_router, hash_password
from .routes import conversations, files, misc, prefs, structured

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s: %(message)s",
)
logger = logging.getLogger("keyan.main")

settings = load_settings()


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db(settings.sqlite_path)
    storage.init(Path(settings.sqlite_path).parent)
    storage.configure(max_upload_bytes=int(settings.max_upload_gb * 1024 ** 3))
    jobs.configure(job_timeout_seconds=settings.job_timeout_seconds)
    admin_id = db.ensure_admin(settings.admin_username, hash_password(settings.admin_password))
    logger.info("管理员账号就绪: %s", settings.admin_username)
    orphans = db.list_jobs("running", None, 1000)
    for j in orphans:
        db.add_job_event(j["id"], {"type": "error",
                                   "message": "后端重启导致该任务中断，请在页面上重试。"})
        db.set_job_status(j["id"], "error")
    if orphans:
        logger.warning("回收重启前遗留的运行中任务 %d 个", len(orphans))
    app.state.llm = make_service(settings)
    warmup_task = asyncio.create_task(app.state.llm.warmup())
    app.state.warmup_task = warmup_task
    logger.info("后端已启动 (runtime=%s llm=%s db=%s)",
                settings.backend_runtime, settings.llm_mode, settings.db_mode)
    yield
    warmup_task.cancel()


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
_llm_hits: dict[str, deque] = defaultdict(deque)
LLM_PATHS = {"/api/structured"}


@app.middleware("http")
async def rate_limit(request: Request, call_next):
    ip = request.client.host if request.client else "unknown"
    now = time.monotonic()
    path = request.url.path
    for bucket, limit in ((_hits, settings.rate_limit_per_min),
                          *([( _llm_hits, settings.rate_limit_llm_per_min)]
                            if path in LLM_PATHS or (path == "/api/jobs" and request.method == "POST")
                            else [])):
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
    logger.exception("未处理异常: %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "服务内部错误，请稍后重试"})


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
                   "job_timeout_seconds": settings.job_timeout_seconds},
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