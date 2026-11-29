import asyncio
import csv
import io
import json
import logging

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import db, storage
from .auth import current_user
from .llm.base import LLMError
from .routes.prompts import build_system_prompt

logger = logging.getLogger("keyan.jobs")
router = APIRouter()

KINDS = {"chat", "lit-guide", "chart", "knowledge-front", "food", "inspiration"}
LEVELS = {"instant", "light", "standard", "deep", "research", "ultra"}
OVERRIDES = {None, "fast", "big"}

SKILL_SYSTEM = {
    "lit-guide": (
        "你是文献导读专家。仅依据用户提供的文献文本输出 Markdown 导读，结构为："
        "一句话总结、研究背景、方法、关键技术、结果、展望、与相关研究的关联性。"
        "不得编造文本中不存在的数据或结论；文本信息不足的项写明「原文未提及」。"),
    "knowledge-front": (
        "你是学科前沿博客专栏作者。基于你的模型知识（非实时检索）围绕用户的研究方向撰写 3-4 篇前沿随笔。"
        "输出格式：先一行说明「基于模型知识，非实时文献检索」，随后输出一个 ```json 代码块，内容为 "
        '{"posts":[{"title":"文章标题","tags":["1-3个短标签"],"summary":"60-120字摘要",'
        '"body":"300-600字 Markdown 正文，含二三级小节、方法对比与开放问题"}]}。'
        "JSON 必须合法且可被 json.loads 解析；不得编造具体论文的作者/年份/DOI。"),
    "food": (
        "你是校园美食推荐助手。基于你的模型知识（非实时 POI 数据）按用户给出的城市/校区、预算与口味"
        "生成小红书风格美食攻略。输出分两部分：第一部分为攻略摘要散文（150-300 字，博主口吻），"
        "开头注明「模型推荐，非实时商户数据，请以实际营业情况为准」；第二部分另起一行输出 ```json 代码块，内容为 "
        '{"notes":[6-9条笔记]}，每条笔记字段：title(不超过20字的笔记标题)、body(80-160字正文，含店名或菜系、'
        "人均、推荐理由)、tags(1-3个，取自：二人食/小吃城/平价/双人餐/测评/老字号/食堂/辣/甜/夜宵)、"
        "price(人均数字，单位元)、rating(1-5 整数性价比星级)、cover(取自：noodles/roast/hotpot/dumplings/"
        "snacks/rice/dessert/bbq/text 之一，text 表示纯文字笔记)。"
        "JSON 必须合法且可被 json.loads 解析；不得编造真实商户的地址/电话。"),
    "inspiration": (
        "你是科研灵感伙伴。围绕用户给出的方向输出 5 个研究灵感，每个包含：动机、方法 sketch、"
        "可行性、风险与替代方案。Markdown 格式，克制、可执行、不空泛。"),
}

_COVERS = ["noodles", "roast", "hotpot", "dumplings", "snacks", "rice", "dessert", "bbq", "text"]

STRUCTURED = {
    "food": (
        "notes",
        {"type": "object", "required": ["notes"], "properties": {
            "notes": {"type": "array", "minItems": 1, "maxItems": 12, "items": {
                "type": "object",
                "required": ["title", "body", "tags", "price", "rating", "cover"],
                "properties": {
                    "title": {"type": "string"}, "body": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "price": {"type": "number"},
                    "rating": {"type": "integer", "minimum": 1, "maximum": 5},
                    "cover": {"type": "string", "enum": _COVERS}}}}}},
        "你是格式转换器。把用户给出的美食攻略散文转换为 JSON：notes 数组，每条含 "
        "title(≤20字)、body(80-160字，保留原文店名/菜系/人均/推荐理由)、tags(1-3个，取自："
        "二人食/小吃城/平价/双人餐/测评/老字号/食堂/辣/甜/夜宵)、price(人均数字)、"
        "rating(1-5 整数)、cover(按菜系取自 noodles/roast/hotpot/dumplings/snacks/rice/"
        "dessert/bbq/text)。只依据散文已有内容拆分整理，不得新增散文未提及的商户或数据。"),
    "knowledge-front": (
        "posts",
        {"type": "object", "required": ["posts"], "properties": {
            "posts": {"type": "array", "minItems": 1, "maxItems": 6, "items": {
                "type": "object",
                "required": ["title", "tags", "summary", "body"],
                "properties": {
                    "title": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "summary": {"type": "string"}, "body": {"type": "string"}}}}}},
        "你是格式转换器。把用户给出的前沿随笔散文整理为 JSON：posts 数组（3-4 篇），每篇含 "
        "title、tags(1-3个短标签)、summary(60-120字)、body(300-600字 Markdown，含二三级小节)。"
        "保留原文观点与结构，可按主题拆分段落；不得编造具体论文的作者/年份/DOI。"),
}


def _fence_obj(content: str, key: str):
    idx = content.find("```json")
    if idx < 0:
        return None
    after = content[idx + 7:]
    close = after.find("```")
    raw = after if close < 0 else after[:close]
    try:
        obj = json.loads(raw)
    except Exception:
        return None
    if isinstance(obj, dict) and isinstance(obj.get(key), list) and obj[key]:
        return obj
    return None


class JobRequest(BaseModel):
    kind: str = Field(pattern="^(chat|lit-guide|chart|knowledge-front|food|inspiration)$")
    payload: dict = Field(default_factory=dict)


def _sse(data: dict) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def emit(jid: str, ev: dict) -> None:
    db.add_job_event(jid, ev)


async def _stream_llm(jid: str, service, task: str, messages: list[dict],
                      level: str, override: str | None,
                      collect_reasoning: bool = True) -> tuple[str, str, str, str]:
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    model, status = "", "ok"
    async for ev in service.stream(task, messages, level, override):
        if db.cancel_requested(jid):
            emit(jid, {"type": "cancelled"})
            break
        t = ev.get("type")
        if t == "reasoning":
            reasoning_parts.append(ev["delta"])
            if collect_reasoning:
                emit(jid, ev)
        elif t == "content":
            content_parts.append(ev["delta"])
            emit(jid, ev)
        elif t in ("notice", "done"):
            if t == "done":
                model = ev.get("model", "")
                status = ev.get("status", "ok")
            emit(jid, ev)
    return "".join(content_parts), "".join(reasoning_parts), model, status


async def run_chat(jid: str, p: dict, service) -> None:
    uid = db.get_job(jid)["user_id"]
    module = p.get("module", "agent")
    message = (p.get("message") or "").strip()
    if not message:
        raise ValueError("消息不能为空")
    level = p.get("reasoning_level", "standard")
    override = p.get("model_override")
    prefs = db.get_prefs(uid)
    cid = p.get("conversation_id")
    if cid:
        conv = db.get_conversation(cid)
        if not conv or conv["module"] != module or conv["user_id"] != uid:
            cid = None
    if not cid:
        cid = db.create_conversation(module, message.splitlines()[0], uid)
    history = db.history_for_llm(cid) if p.get("conversation_id") else []
    messages = [{"role": "system", "content": build_system_prompt(module, uid)}]
    messages += history
    messages.append({"role": "user", "content": message})
    db.add_message(cid, "user", message)
    emit(jid, {"type": "meta", "conversation_id": cid})
    content, reasoning, model, status = await _stream_llm(
        jid, service, "chat", messages, level, override,
        collect_reasoning=bool(prefs.get("show_process", True)))
    if content:
        db.add_message(cid, "assistant", content, reasoning, model, status)
    if db.cancel_requested(jid):
        return
    emit(jid, {"type": "done", "conversation_id": cid, "model": model, "status": status})


async def run_doc(jid: str, p: dict, service, kind: str) -> None:
    if kind == "lit-guide":
        if p.get("file_id"):
            f = db.get_file(p["file_id"])
            if not f:
                raise ValueError("文件不存在或已被删除")
            text = storage.extract_text(f["path"], f["ext"])
        else:
            text = (p.get("text") or "").strip()
        if len(text) < 40:
            raise ValueError("文献文本过短（<40 字），无法导读；请上传文字版 PDF 或粘贴全文")
        user = f"文献文本：\n{text[:12000]}"
        task = "reason"
    else:
        topic = (p.get("topic") or "").strip()
        if not topic:
            raise ValueError("请先输入主题/方向")
        extra = (p.get("extra") or "").strip()
        user = topic + (f"\n补充要求：{extra}" if extra else "")
        task = "reason"
    level = p.get("level", "deep")
    messages = [{"role": "system", "content": SKILL_SYSTEM[kind]},
                {"role": "user", "content": user}]
    content, reasoning, model, status = await _stream_llm(
        jid, service, task, messages, level, p.get("model_override"))
    if db.cancel_requested(jid):
        return
    if not content:
        raise ValueError("模型未返回内容")
    spec = STRUCTURED.get(kind)
    if spec and _fence_obj(content, spec[0]) is None:
        key, schema, extract = spec
        emit(jid, {"type": "notice",
                   "message": "模型未输出结构化列表，正在用格式化模型按 schema 补全 JSON"})
        res = await service.chat(
            "format",
            [{"role": "system", "content": extract},
             {"role": "user", "content": content[:8000]}],
            schema=schema, level="instant")
        obj = res.get("data")
        if not isinstance(obj, dict) or not isinstance(obj.get(key), list) or not obj[key]:
            raise ValueError("模型返回格式异常：结构化补全后仍无合法列表，请重试或换模型")
        add = "\n```json\n" + json.dumps(obj, ensure_ascii=False) + "\n```"
        content += add
        emit(jid, {"type": "content", "delta": add})
    url = storage.write_artifact(jid, f"{kind}.md", content)
    emit(jid, {"type": "artifact", "kind": "md", "name": f"{kind}.md", "url": url})
    emit(jid, {"type": "done", "model": model, "status": status})


def _num(v: str) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


async def run_chart(jid: str, p: dict, service) -> None:
    f = db.get_file(p.get("file_id", ""))
    if not f:
        raise ValueError("请先上传 CSV 数据文件")
    if f["ext"] != "csv":
        raise ValueError("数据图表仅支持 CSV 文件")
    text = storage.extract_text(f["path"], "csv")
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows:
        raise ValueError("CSV 无数据行")
    cols = list(rows[0].keys())
    x_col = p.get("x_col") or cols[0]
    y_col = p.get("y_col") or (cols[1] if len(cols) > 1 else cols[0])
    for c in (x_col, y_col):
        if c not in cols:
            raise ValueError(f"列不存在：{c}；可用列：{', '.join(cols)}")
    kind = p.get("chart_type", "line")
    if kind not in {"line", "bar", "scatter", "pie"}:
        raise ValueError(f"未知图表类型：{kind}")
    ys = [_num(r[y_col]) for r in rows]
    if any(v is None for v in ys):
        raise ValueError(f"列「{y_col}」含非数值，无法绘图")
    xs_raw = [r[x_col] for r in rows]
    xs_num = [_num(v) for v in xs_raw]
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams["font.family"] = ["Noto Sans CJK SC", "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    palette = ["#3b82f6", "#2e7d5b", "#b85c79", "#2a9d8f", "#b45309", "#6b7280"]
    fig, ax = plt.subplots(figsize=(7, 4.5), dpi=150)
    title = p.get("title") or f["name"]
    if kind == "pie":
        ax.pie(ys, labels=xs_raw, autopct="%1.1f%%",
               colors=palette[:len(ys)], wedgeprops={"linewidth": 1, "edgecolor": "white"})
        ax.set_title(title)
    else:
        xs = xs_num if all(v is not None for v in xs_num) else list(range(len(rows)))
        if kind == "line":
            ax.plot(xs, ys, marker="o", ms=4, lw=1.6, color=palette[0])
        elif kind == "bar":
            ax.bar([str(v) for v in xs_raw], ys, color=palette[1], width=0.62)
        else:
            ax.scatter(xs, ys, s=28, color=palette[2], alpha=0.85)
        ax.set_xlabel(x_col)
        ax.set_ylabel(y_col)
        ax.set_title(title)
        ax.spines[["top", "right"]].set_visible(False)
        ax.grid(alpha=0.3, lw=0.6)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    url = storage.write_artifact(jid, "chart.png", buf.getvalue())
    emit(jid, {"type": "artifact", "kind": "png", "name": "chart.png", "url": url})
    emit(jid, {"type": "done", "model": "matplotlib", "status": "ok"})


RUNNERS = {
    "chat": run_chat,
    "lit-guide": lambda j, p, s: run_doc(j, p, s, "lit-guide"),
    "knowledge-front": lambda j, p, s: run_doc(j, p, s, "knowledge-front"),
    "food": lambda j, p, s: run_doc(j, p, s, "food"),
    "inspiration": lambda j, p, s: run_doc(j, p, s, "inspiration"),
    "chart": run_chart,
}

_tasks: set[asyncio.Task] = set()


async def _run(jid: str, kind: str, payload: dict, service) -> None:
    try:
        await RUNNERS[kind](jid, payload, service)
        db.set_job_status(jid, "cancelled" if db.cancel_requested(jid) else "done")
    except (ValueError, LLMError) as exc:
        if db.cancel_requested(jid):
            emit(jid, {"type": "cancelled"})
            db.set_job_status(jid, "cancelled")
            return
        logger.warning("任务 %s 失败: %s", jid, exc)
        emit(jid, {"type": "error", "message": str(exc)})
        db.set_job_status(jid, "error")
    except Exception as exc:
        if db.cancel_requested(jid):
            emit(jid, {"type": "cancelled"})
            db.set_job_status(jid, "cancelled")
            return
        logger.exception("任务 %s 异常", jid)
        emit(jid, {"type": "error", "message": f"任务执行失败：{exc}；详情见 scripts\\logs.bat"})
        db.set_job_status(jid, "error")


@router.post("/api/jobs")
async def create_job(req: JobRequest, request: Request):
    u = current_user(request)
    p = req.payload
    if req.kind == "chat":
        if p.get("module") not in {"agent", "figure", "polish", "translate"}:
            raise ValueError("module 非法")
        if p.get("reasoning_level", "standard") not in LEVELS:
            raise ValueError("reasoning_level 非法")
    if p.get("model_override") not in OVERRIDES:
        raise ValueError("model_override 须为 fast/big 或省略")
    jid = db.create_job(req.kind, p, u["id"])
    task = asyncio.create_task(_run(jid, req.kind, p, request.app.state.llm))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return {"id": jid}


@router.get("/api/jobs")
def list_jobs(request: Request, status: str | None = None, kind: str | None = None, limit: int = 50):
    u = current_user(request)
    return db.list_jobs(status, kind, limit, u["id"])


def _own_job(jid: str, request: Request) -> dict:
    u = current_user(request)
    job = db.get_job(jid)
    if not job or job["user_id"] != u["id"]:
        from fastapi import HTTPException
        raise HTTPException(404, "任务不存在")
    return job


@router.get("/api/jobs/{jid}")
def get_job(jid: str, request: Request):
    return _own_job(jid, request)


@router.post("/api/jobs/{jid}/cancel")
def cancel_job(jid: str, request: Request):
    _own_job(jid, request)
    return {"ok": db.request_cancel(jid)}


@router.get("/api/jobs/{jid}/events")
async def job_events(jid: str, request: Request, from_seq: int = 1):
    _own_job(jid, request)

    async def gen():
        seq = from_seq
        while True:
            evs = db.job_events_from(jid, seq)
            for ev in evs:
                seq = ev["seq"] + 1
                yield _sse(ev)
            job = db.get_job(jid)
            if job is None or (job["status"] != "running" and not evs):
                return
            await asyncio.sleep(0.25)

    return StreamingResponse(gen(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache", "X-Accel-Buffering": "no"})