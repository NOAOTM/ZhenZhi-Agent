"""模块十二：OpenUI（wandb/openui）界面生成 sidecar 接入。

OpenUI 本身无强鉴权，只绑回环/内网；对外一律经本后端代理：
先过科研助手的登录校验，再转发到 compose 网络内的 openui 服务。
这样公网只暴露已有的前端/后端入口，不裸暴露 7878。
"""
import logging
import re

import httpx
from fastapi import APIRouter, HTTPException, Request, Response
from pydantic import BaseModel, Field

from ..auth import current_user
from ..config import load_settings

logger = logging.getLogger("keyan.openui")
router = APIRouter()
settings = load_settings()

_HOP = {"host", "content-length", "connection", "keep-alive",
        "transfer-encoding", "upgrade", "cookie", "authorization"}
_PROXY_PREFIX = "/api/openui/proxy"


def _base() -> str:
    return (settings.openui_url or "").rstrip("/")


def status() -> dict:
    return {"configured": bool(_base()), "url": _base() or None}


@router.get("/api/openui/status")
async def openui_status(request: Request):
    current_user(request)
    if not _base():
        return {"configured": False, "ok": False,
                "detail": "未配置 OPENUI_URL，界面生成功能未启用"}
    # 原生生成不依赖 sidecar，恒可用；sidecar 仅作可选增强
    return {"configured": True, "ok": True, "native": True}


def _rewrite_html(html: str) -> str:
    """把 OpenUI 页面的根绝对路径改写到代理前缀下，避免资源 404。"""
    html = re.sub(r'((?:src|href)=["\'])/(?!api/openui/proxy/)',
                  r"\1" + _PROXY_PREFIX + "/", html)
    html = html.replace('fetch("/', f'fetch("{_PROXY_PREFIX}/')
    html = html.replace("fetch('/", f"fetch('{_PROXY_PREFIX}/")
    return html


@router.api_route("/api/openui/proxy", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
@router.api_route("/api/openui/proxy/{path:path}",
                  methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def openui_proxy(request: Request, path: str = ""):
    current_user(request)
    if not _base():
        raise HTTPException(503, "未配置 OPENUI_URL，界面生成功能未启用")
    url = _base() + "/" + path
    headers = {k: v for k, v in request.headers.items()
               if k.lower() not in _HOP}
    body = await request.body()
    try:
        async with httpx.AsyncClient(
                timeout=httpx.Timeout(settings.openui_timeout, connect=10.0),
                follow_redirects=False) as client:
            upstream = await client.request(
                request.method, url, params=dict(request.query_params),
                headers=headers, content=body or None)
    except httpx.TimeoutException:
        raise HTTPException(504, "OpenUI 生成超时，请稍后重试或简化描述")
    except httpx.HTTPError as exc:
        logger.warning("OpenUI 代理失败: %s", exc)
        raise HTTPException(502, "OpenUI 服务不可达，请确认 openui 容器已启动")
    out_headers = {k: v for k, v in upstream.headers.items()
                   if k.lower() not in _HOP and k.lower() != "content-encoding"}
    content = upstream.content
    if "text/html" in upstream.headers.get("content-type", ""):
        content = _rewrite_html(content.decode("utf-8", "replace")).encode()
    return Response(content=content, status_code=upstream.status_code,
                    headers=out_headers,
                    media_type=upstream.headers.get("content-type"))


class GenerateIn(BaseModel):
    prompt: str = Field(min_length=2, max_length=2000)


@router.post("/api/openui/generate")
async def openui_generate(body: GenerateIn, request: Request):
    """原生界面生成：不再依赖 sidecar 子路径代理（其前端路由在
    /api/openui/proxy/ 下匹配不到路由而 404）。由项目自身模型生成
    单文件 HTML，前端以 sandbox iframe 预览，可导出代码。"""
    current_user(request)
    service = request.app.state.llm
    messages = [
        {"role": "system", "content":
         "你是界面生成器。只输出一个完整的单文件 HTML 文档，不要解释、"
         "不要 markdown 围栏。内联 CSS，禁止外部资源与网络请求，"
         "中文界面，布局专业清晰，含标题、卡片、表格或图表占位。"},
        {"role": "user", "content": body.prompt},
    ]
    try:
        res = await service.chat("format", messages, level="instant")
    except Exception as exc:
        logger.warning("界面生成失败: %s", exc)
        raise HTTPException(502, "界面生成失败，请稍后重试或简化描述")
    html = (res.get("text") or res.get("content") or "").strip()
    html = re.sub(r"^```(?:html)?\s*|\s*```$", "", html)
    if "<html" not in html.lower():
        html = ("<!DOCTYPE html><html lang='zh-CN'><head><meta charset='utf-8'>"
                "<style>body{font-family:sans-serif;padding:24px}</style></head>"
                f"<body>{html}</body></html>")
    return {"html": html, "model": res.get("model")}
