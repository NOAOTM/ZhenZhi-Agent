import asyncio
import csv
import io
import json
import logging
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import db, diagrams, lit_pipeline, ppt_report, storage
from .agent.research_graph import RunCtx, run_research
from .auth import current_user
from .config import Settings
from .llm.base import LLMError
from .routes.prompts import build_system_prompt

logger = logging.getLogger("keyan.jobs")
router = APIRouter()

KINDS = {"chat", "lit-guide", "chart", "knowledge-front", "food", "inspiration", "research"}
LEVELS = {"instant", "light", "standard", "deep", "research", "ultra"}
OVERRIDES = {None, "fast", "big"}

SKILL_SYSTEM = {
    "lit-guide": (
        "你是文献讲解专家，像组会汇报人一样讲清这篇文献。仅依据用户提供的文献摘录输出 Markdown，"
        "依次用二级标题分节：一句话讲清、研究背景与问题、方法拆解（按步骤编号）、关键证据与结果、"
        "结论与贡献、局限与存疑、组会可讲要点、听众可能追问（附基于原文的回答要点）、论证逻辑图。"
        "最后一节只放一个 ```mermaid 代码块：flowchart TD，节点不超过 10 个，标签不超过 12 字且"
        "用双引号包裹（如 A[\"研究问题\"] --> B[\"核心方法\"]），标签内禁用括号、冒号、分号。"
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

STEP_PLANS = {
    "chat": [("attach", "检索附件"), ("reason", "模型推理"), ("audit", "按需配图")],
    "lit-guide": [("index", "解析全文"), ("retrieve", "逐块精读抽取"),
                  ("reason", "聚合复核写讲义"), ("audit", "引用校验"),
                  ("export", "讲义PDF+PPT校验")],
    "knowledge-front": [("reason", "模型推理"), ("format", "结构化补全"), ("audit", "按需配图"),
                        ("export", "导出产物")],
    "food": [("reason", "模型推理"), ("format", "结构化补全"), ("export", "导出产物")],
    "inspiration": [("reason", "模型推理"), ("audit", "按需配图"), ("export", "导出产物")],
    "chart": [("load", "读取数据"), ("plot", "绘制图表"), ("export", "导出产物")],
    "research": [("search", "联网检索"), ("retrieve", "文献要点"), ("reason", "深度分析"),
                 ("diagram", "论证逻辑图"), ("export", "导出 PDF")],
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
    kind: str = Field(
        pattern="^(chat|lit-guide|chart|knowledge-front|food|inspiration|research)$")
    payload: dict = Field(default_factory=dict)


def _sse(data: dict) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def emit(jid: str, ev: dict) -> None:
    db.add_job_event(jid, ev)


class StepTracker:
    """把任务拆成有序步骤，向前端推 step / progress 事件（折叠面板的数据源）。"""

    GUESS = {"reason": 45.0, "format": 18.0, "audit": 8.0, "retrieve": 2.0,
             "index": 6.0, "attach": 3.0, "export": 1.0, "load": 2.0, "plot": 4.0,
             "search": 8.0, "diagram": 16.0}

    def __init__(self, jid: str, kind: str):
        self.jid = jid
        self.plan = STEP_PLANS.get(kind, [("reason", "模型推理")])
        self.total = len(self.plan)
        self.state = {sid: "pending" for sid, _ in self.plan}
        self.names = dict(self.plan)
        self.cur: str | None = None
        self.t0 = time.monotonic()
        self.tc = 0.0
        self.costs: dict[str, float] = {}
        # 历史平均耗时（指数平滑，样本≥3 才采信），优先于写死的 GUESS
        self.hist = db.step_stats()
        self.last_beat = 0.0
        self.sub: dict[str, dict] = {}
        for sid, name in self.plan:
            emit(jid, self._step(sid, "pending"))

    def _step(self, sid: str, status: str, elapsed: float | None = None,
              message: str = "") -> dict:
        return {"type": "step", "stepId": sid, "stepName": self.names.get(sid, sid),
                "status": status, "stepIndex": [s for s, _ in self.plan].index(sid) + 1,
                "stepTotal": self.total,
                "elapsed": round(elapsed, 1) if elapsed is not None else None,
                "message": message, "done": (self.sub.get(sid) or {}).get("done"), "total": (self.sub.get(sid) or {}).get("total"), "error": (self.sub.get(sid) or {}).get("error")}

    def _estimate(self, sid: str) -> float:
        return self.costs.get(sid) or self.hist.get(sid) or self.GUESS.get(sid, 3.0)

    def _snapshot(self, terminal: bool = False) -> dict:
        finished = sum(1 for st in self.state.values() if st in ("done", "skipped", "error"))
        frac = 0.0
        if self.cur and self.state.get(self.cur) == "running":
            sub = self.sub.get(self.cur)
            frac = (min(sub["done"] / sub["total"], 1.0) if sub and sub["total"] else min(0.9, (time.monotonic() - self.tc) / max(1.0, self._estimate(self.cur))))
        idx = next((i for i, (sid, _) in enumerate(self.plan)
                    if self.state[sid] == "running"), finished)
        eta = sum(self._estimate(sid) for sid, st in self.state.items() if st == "pending")
        if self.cur and self.state.get(self.cur) == "running":
            eta = max(0.0, eta + self._estimate(self.cur) - (time.monotonic() - self.tc))
        percent = 100 if terminal else int(min(99, round(100 * (finished + frac) / self.total)))
        return {"type": "progress", "currentStep": min(self.total, idx + 1),
                "totalSteps": self.total, "percent": percent,
                "etaSeconds": 0 if terminal else max(0, int(round(eta)))}

    def _push(self, terminal: bool = False) -> None:
        emit(self.jid, self._snapshot(terminal))

    def start(self, sid: str, message: str = "") -> None:
        if sid not in self.state:
            return
        if self.cur and self.state.get(self.cur) == "running":
            self.finish(self.cur)
        self.cur = sid
        self.tc = time.monotonic()
        self.state[sid] = "running"
        emit(self.jid, self._step(sid, "running", message=message))
        self._push()

    def finish(self, sid: str, message: str = "") -> None:
        if sid not in self.state or self.state[sid] in ("done", "skipped", "error"):
            return
        cost = max(0.0, time.monotonic() - self.tc) if self.cur == sid else 0.0
        self.costs[sid] = cost
        self.state[sid] = "done"
        if self.cur == sid:
            self.cur = None
        if cost > 0:
            try:
                db.record_step_cost(sid, cost)
                self.hist[sid] = (self.hist.get(sid) or cost) * 0.7 + cost * 0.3
            except Exception:
                logger.debug("步骤耗时写入失败: %s", sid)
        emit(self.jid, self._step(sid, "done", cost, message))
        self._push()

    def skip(self, sid: str, message: str = "") -> None:
        if sid not in self.state or self.state[sid] in ("done", "skipped", "error"):
            return
        cost = max(0.0, time.monotonic() - self.tc) if self.cur == sid else 0.0
        self.state[sid] = "skipped"
        self.costs.setdefault(sid, 0.0)
        if self.cur == sid:
            self.cur = None
        emit(self.jid, self._step(sid, "skipped", cost, message))
        self._push()

    def fail(self, sid: str, message: str = "") -> None:
        if sid not in self.state:
            return
        cost = max(0.0, time.monotonic() - self.tc) if self.cur == sid else 0.0
        self.state[sid] = "error"
        if self.cur == sid:
            self.cur = None
        emit(self.jid, self._step(sid, "error", cost, message))
        self._push()

    def subprogress(self, sid: str, done: int, total: int, message: str = "", error: str | None = None) -> None:
        if sid not in self.state:
            return
        self.sub[sid] = {"done": done, "total": total, "message": message, "error": error}
        if self.cur != sid:
            self.cur = sid
            self.tc = time.monotonic()
        self.state[sid] = "running"
        emit(self.jid, self._step(sid, "running", 0.0, message))
        self._push()

    def beat(self) -> None:
        if time.monotonic() - self.last_beat < 4:
            return
        self.last_beat = time.monotonic()
        self._push()

    def close(self, terminal: bool = False) -> None:
        for sid, st in list(self.state.items()):
            if st == "pending":
                self.skip(sid, "未执行")
        self._push(terminal)


async def _stream_llm(jid: str, service, task: str, messages: list[dict],
                      level: str, override: str | None,
                      collect_reasoning: bool = True,
                      tr: StepTracker | None = None) -> tuple[str, str, str, str]:
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    model, status = "", "ok"
    async for ev in service.stream(task, messages, level, override):
        if db.cancel_requested(jid):
            emit(jid, {"type": "cancelled"})
            break
        if tr:
            tr.beat()
        t = ev.get("type")
        if t == "reasoning":
            reasoning_parts.append(ev["delta"])
            if collect_reasoning:
                emit(jid, ev)
        elif t == "content":
            content_parts.append(ev["delta"])
            emit(jid, ev)
        elif t == "notice":
            emit(jid, ev)
        elif t == "done":
            # 只记模型与状态，不转发给前端：type=done 是「任务结束」的保留事件，
            # 过早转发会让折叠面板在后续 format/audit/export 步骤完成前就停止跟踪。
            model = ev.get("model", "")
            status = ev.get("status", "ok")
    return "".join(content_parts), "".join(reasoning_parts), model, status


async def _attach_block(uid: str, file_ids: list[str], query: str,
                        budget: int, tr: StepTracker) -> tuple[str, list[str], list[str]]:
    """只取与问题相关的片段：正文不进前端，也不整篇塞进 prompt。"""
    tr.start("attach")
    blocks: list[str] = []
    names: list[str] = []
    notes: list[str] = []
    for fid in file_ids[:5]:
        f = db.get_file(fid)
        if not f or f["user_id"] != uid:
            notes.append("有附件已被删除，已跳过")
            continue
        try:
            text = await run_in_threadpool(storage.excerpts, f, query, budget)
        except ValueError as exc:
            notes.append(f"「{f['name']}」未能检索：{exc}")
            continue
        blocks.append(text)
        names.append(f"{f['name']}（{f.get('pages') or 1} 页）")
    if not blocks:
        tr.skip("attach", "无可用附件")
        return "", notes, []
    tr.finish("attach", f"已检索 {len(blocks)} 个附件的相关片段")
    head = "以下是用户上传文档中与本次问题相关的摘录（节选，非全文）："
    return head + "\n\n" + "\n\n".join(blocks), notes, names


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
    tr = StepTracker(jid, "chat")

    file_ids = [x for x in (p.get("file_ids") or []) if isinstance(x, str)]
    excerpt, notes, names = await _attach_block(uid, file_ids, message, 6000, tr)

    # 文献deep流水线分流: Agent上传文献+生成PPT/讲义/详细解析意图 -> 走文献流水线返回下载文件
    _intent_kw = ("ppt","PPT","幻灯","课件","讲义","详细解析","详细讲解","深度解析","生成报告","汇报")
    if file_ids and any(k in message for k in _intent_kw):
        shown = message + ("\\n" + "\\n".join(f"[附件: {n}]" for n in names) if names else "")
        db.add_message(cid, "user", shown)
        emit(jid, {"type": "meta", "conversation_id": cid, "notes": ["已识别为文献深度解析请求，正在读取全文生成讲义PDF与PPT，进度见下方步骤…"]})
        await run_lit_guide(jid, {"file_id": file_ids[0], "level": "deep", "module": module}, service)
        reply = ("✅ 文献深度解析完成，已生成详细讲义与PPT（右侧产物区也可下载）：\\n\\n"
                 f"- 📄 详细讲义PDF：[lecture.pdf](/api/artifacts/{jid}/lecture.pdf)\\n"
                 f"- 📊 汇报PPT：[report.pptx](/api/artifacts/{jid}/report.pptx)\\n"
                 f"- 📝 讲义Markdown：[lecture.md](/api/artifacts/{jid}/lecture.md)\\n"
                 f"- 🧾 自审摘要：[summary.json](/api/artifacts/{jid}/summary.json)")
        db.add_message(cid, "assistant", reply)
        emit(jid, {"type": "content", "delta": reply})
        return
    user_text = message + (f"\n\n【附件文献内容已随本消息提供，以下为系统从上传PDF检索注入的正文摘录，请直接基于它回答，不要声称未收到附件】\n{excerpt}" if excerpt else "")
    messages = [{"role": "system", "content": build_system_prompt(module, uid)}]
    messages += history
    messages.append({"role": "user", "content": user_text})
    shown = message + (f"\n\n📎 已按问题检索附件片段：{'、'.join(names)}" if names else "")
    db.add_message(cid, "user", shown)
    emit(jid, {"type": "meta", "conversation_id": cid})
    for n in notes:
        emit(jid, {"type": "notice", "message": n})

    tr.start("reason")
    content, reasoning, model, status = await _stream_llm(
        jid, service, "chat", messages, level, override,
        collect_reasoning=bool(prefs.get("show_process", True)), tr=tr)
    tr.finish("reason", f"{len(content)} 字")
    if content and not db.cancel_requested(jid):
        extra = await diagrams.audit(service, module=module, question=message, answer=content)
        if extra:
            tr.start("audit", "已补充示意图")
            content += extra
            emit(jid, {"type": "content", "delta": extra})
        else:
            tr.start("audit", "无需配图")
        tr.finish("audit")
    else:
        tr.skip("audit", "无内容")
    if content:
        db.add_message(cid, "assistant", content, reasoning, model, status)
    if db.cancel_requested(jid):
        tr.close()
        return
    tr.close(terminal=True)
    emit(jid, {"type": "done", "conversation_id": cid, "model": model, "status": status})


async def _lit_context(jid: str, uid: str, p: dict, tr: StepTracker) -> str:
    if p.get("file_id"):
        f = db.get_file(p["file_id"])
        if not f or f["user_id"] != uid:
            raise ValueError("文件不存在或已被删除")
        tr.start("index")
        try:
            meta = await run_in_threadpool(storage.index_file, f, True)
        except Exception as exc:
            tr.fail("index", str(exc))
            raise ValueError(f"文件解析失败：{exc}")
        if meta["index_status"] != "ok":
            tr.fail("index", meta["index_error"] or "解析失败")
            raise ValueError(meta["index_error"] or "文件解析失败，请改用文字版 PDF 或粘贴文本")
        tr.finish("index", meta["notice"].replace("✅ ", ""))
        tr.start("retrieve")
        query = (p.get("question") or p.get("topic") or
                 "研究背景 方法 关键技术 实验结果 结论 局限性").strip()
        picked = await run_in_threadpool(storage.retrieve, f, query, 2600)
        if not picked:
            tr.fail("retrieve", "没有检索到可用片段")
            raise ValueError("文献没有可检索到的正文片段")
        loc = "页" if f["ext"] == "pdf" else "块"
        tr.finish("retrieve", f"取用 {len(picked)} 段（共 {meta['chunks']} 段）")
        head = (f"文献《{f['name']}》共 {meta['pages']} {loc}，本次按问题节选 "
                f"{len(picked)} 段相关原文（非全文）：")
        body = "\n\n".join(f"〔第 {c.get('page', '?')} {loc}〕\n{c.get('text', '')}" for c in picked)
        return head + "\n\n" + body
    text = (p.get("text") or "").strip()
    if len(text) < 40:
        raise ValueError("文献文本过短（<40 字），无法讲解；请上传文字版 PDF 或粘贴全文")
    tr.skip("index", "使用粘贴文本")
    tr.start("retrieve")
    picked = await run_in_threadpool(
        storage.select_from_text, text, (p.get("question") or "研究背景 方法 结果 结论"), 2600)
    tr.finish("retrieve", f"取用 {len(picked)} 段")
    return "用户粘贴的文献原文（按相关性节选）：\n\n" + "\n\n".join(
        f"〔片段 {i + 1}〕\n{c['text']}" for i, c in enumerate(picked))


async def run_doc(jid: str, p: dict, service, kind: str) -> None:
    uid = db.get_job(jid)["user_id"]
    tr = StepTracker(jid, kind)
    if kind == "lit-guide":
        context = await _lit_context(jid, uid, p, tr)
        question = (p.get("question") or "").strip()
        user = context + (f"\n\n请重点回答：{question}" if question else "")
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
    tr.start("reason")
    content, reasoning, model, status = await _stream_llm(
        jid, service, task, messages, level, p.get("model_override"), tr=tr)
    tr.finish("reason", f"{len(content)} 字")
    if db.cancel_requested(jid):
        tr.close()
        return
    if not content:
        tr.fail("reason", "模型未返回内容")
        raise ValueError("模型未返回内容")

    spec = STRUCTURED.get(kind)
    if spec:
        key, schema, extract = spec
        tr.start("format")
        if _fence_obj(content, spec[0]) is None:
            emit(jid, {"type": "notice",
                       "message": "模型未输出结构化列表，正在用格式化模型按 schema 补全 JSON"})
            res = await service.chat(
                "format",
                [{"role": "system", "content": extract},
                 {"role": "user", "content": content[:8000]}],
                schema=schema, level="instant")
            obj = res.get("data")
            if not isinstance(obj, dict) or not isinstance(obj.get(key), list) or not obj[key]:
                tr.fail("format", "结构化补全失败")
                raise ValueError("模型返回格式异常：结构化补全后仍无合法列表，请重试或换模型")
            add = "\n```json\n" + json.dumps(obj, ensure_ascii=False) + "\n```"
            content += add
            emit(jid, {"type": "content", "delta": add})
            tr.finish("format", "已按 schema 补全")
        else:
            tr.finish("format", "模型已直接输出结构化 JSON")
    if "audit" in tr.state and kind != "food":
        tr.start("audit")
        extra_block = await diagrams.audit(service, module="agent", question=user, answer=content)
        if extra_block:
            content += extra_block
            emit(jid, {"type": "content", "delta": extra_block})
            tr.finish("audit", "已补充示意图")
        else:
            tr.finish("audit", "模型已自带图示，无需补充")
    if "export" in tr.state:
        tr.start("export")
        url = storage.write_artifact(jid, f"{kind}.md", content)
        emit(jid, {"type": "artifact", "kind": "md", "name": f"{kind}.md", "url": url})
        done = f"{kind}.md"
        if kind == "lit-guide":
            try:
                pptx = await run_in_threadpool(ppt_report.build_pptx, content)
                purl = storage.write_artifact(jid, "report.pptx", pptx)
                emit(jid, {"type": "artifact", "kind": "pptx",
                           "name": "report.pptx", "url": purl})
                done += " + report.pptx"
            except Exception as exc:  # PPT 失败不拖垮讲解正文
                logger.warning("汇报 PPT 生成失败: %s", exc)
                emit(jid, {"type": "notice", "message": "汇报 PPT 生成失败，讲解正文不受影响"})
        tr.finish("export", done)
    tr.close(terminal=True)
    emit(jid, {"type": "done", "model": model, "status": status})


def _num(v: str) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


async def run_lit_guide(jid: str, p: dict, service) -> None:
    """文献流水线：全文逐块精读 → 带引用抽取 → 详细讲义 PDF → PPT → 强制校验。

    2026-12-20 改造（小诺方案）：旧版只按问题节选 2600 字、单次生成，
    PPT 失败还被吞成一条通知；新版全程流式报进度，产物校验不过直接报错。
    """
    uid = db.get_job(jid)["user_id"]
    tr = StepTracker(jid, "lit-guide")
    title, path, ext, text = "文献", None, "pdf", None
    if p.get("file_id"):
        f = db.get_file(p["file_id"])
        if not f or f["user_id"] != uid:
            raise ValueError("文件不存在或已被删除")
        title = Path(f["name"]).stem or "文献"
        path, ext = str(f["path"]), f["ext"]
    else:
        text = (p.get("text") or p.get("topic") or "").strip()
        if len(text) < 40:
            raise ValueError("文献文本过短（<40 字），无法讲解；请上传文字版 PDF 或粘贴全文")
        title = (p.get("title") or text.splitlines()[0][:40] or "文献").strip()
    tr.start("index")
    tr.start("retrieve")

    def _emit(ev: dict) -> None:
        emit(jid, ev)
        if ev.get("type") == "progress":
            tr.subprogress(ev.get("step") or "retrieve", int(ev.get("done") or 0), int(ev.get("total") or 0), ev.get("message") or "", ev.get("error"))
        elif ev.get("type") == "notice":
            tr.beat()

    try:
        result = await lit_pipeline.run_pipeline(
            title=title, path=path, ext=ext, text=text, service=service,
            level=p.get("level", "deep"), emit=_emit,
            cancelled=lambda: db.cancel_requested(jid))
    except lit_pipeline.PipelineError as exc:
        # 校验失败也保留已生成产物供排查，任务仍如实报失败不冒充成功
        if exc.artifacts:
            result = exc.artifacts
            for kind, name, data in (
                    ("md", "lecture.md", result["lecture_md"]),
                    ("pdf", "lecture.pdf", result["pdf"]),
                    ("pptx", "report.pptx", result["pptx"]),
                    ("json", "summary.json",
                     json.dumps(result.get("summary", {}),
                                ensure_ascii=False, indent=2))):
                url = storage.write_artifact(jid, name, data)
                emit(jid, {"type": "artifact", "kind": kind,
                           "name": name, "url": url})
        tr.fail("export", str(exc)[:120])
        raise ValueError(str(exc)) from exc
    if db.cancel_requested(jid):
        tr.close()
        return
    tr.finish("index", f"{result['pages_total']} 页 / {result['blocks_total']} 块")
    tr.finish("retrieve", f"{result['map_stats']['groups']} 组精读")
    tr.finish("reason", f"讲义 {len(result['lecture_md'])} 字")
    tr.finish("audit", f"引用匹配率 {result['cite_stats']['citation_match_rate']:.0%}")
    tr.start("export")
    for kind, name, data in (
            ("md", "lecture.md", result["lecture_md"]),
            ("pdf", "lecture.pdf", result["pdf"]),
            ("pptx", "report.pptx", result["pptx"]),
            ("json", "summary.json",
             json.dumps(result.get("summary", {}), ensure_ascii=False, indent=2))):
        url = storage.write_artifact(jid, name, data)
        emit(jid, {"type": "artifact", "kind": kind, "name": name, "url": url})
    v = result["verify"]
    tr.finish("export", f"讲义PDF {v['pdf_pages']}页 + PPT {v['ppt_pages']}页，"
                        f"校验通过，状态 {result.get('status', 'SUCCESS')}")
    tr.close(terminal=True)
    emit(jid, {"type": "done", "model": "", "status": "ok",
               "pipeline_status": result.get("status", "SUCCESS")})


def num(v):
    try:
        return float(str(v).strip())
    except (TypeError, ValueError):
        return None


async def run_chart(jid: str, p: dict, service) -> None:
    tr = StepTracker(jid, "chart")
    tr.start("load")
    f = db.get_file(p.get("file_id", ""))
    if not f:
        tr.fail("load", "未找到数据文件")
        raise ValueError("请先上传 CSV 数据文件")
    if f["ext"] != "csv":
        tr.fail("load", "仅支持 CSV")
        raise ValueError("数据图表仅支持 CSV 文件")
    text, cut = storage.read_head(str(f["path"]), 8 * 1024 * 1024)
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows:
        tr.fail("load", "CSV 无数据行")
        raise ValueError("CSV 无数据行")
    tr.finish("load", f"{len(rows)} 行" + ("（超大文件已截断前 8MB）" if cut else ""))
    cols = list(rows[0].keys())
    x_col = p.get("x_col") or cols[0]
    y_col = p.get("y_col") or (cols[1] if len(cols) > 1 else cols[0])
    for c in (x_col, y_col):
        if c not in cols:
            raise ValueError(f"列不存在：{c}；可用列：{', '.join(cols)}")
    kind = p.get("chart_type", "line")
    if kind not in {"line", "bar", "scatter", "pie", "scatter3d","surface3d","bar3d","line3d","contour3d"}:
        raise ValueError(f"未知图表类型：{kind}")
    ys = [_num(r[y_col]) for r in rows]
    if any(v is None for v in ys):
        raise ValueError(f"列「{y_col}」含非数值，无法绘图")
    z_col = p.get("z_col") or ""
    zs: list[float] = []
    if kind in ("scatter3d","surface3d","bar3d","line3d","contour3d"):
        if z_col not in cols:
            raise ValueError(f"3D 散点需要 Z 列，可用列：{', '.join(cols)}")
        zs = [_num(r[z_col]) for r in rows]
        if any(v is None for v in zs):
            raise ValueError(f"列「{z_col}」含非数值，无法绘图")
    xs_raw = [r[x_col] for r in rows]
    xs_num = [_num(v) for v in xs_raw]
    tr.start("plot")

    def _draw() -> bytes:
        import matplotlib
        matplotlib.use("Agg")
        import matplotlib.pyplot as plt
        # 容器里可能只有 Noto Sans CJK JP（无 SC），写死 SC 会丢中文字形；
        # 按候选顺序挑第一个实际装了的 CJK 字体（2026-12-16 实例实测）。
        from matplotlib import font_manager
        _available = {f.name for f in font_manager.fontManager.ttflist}
        _cjk = next((n for n in ("Noto Sans CJK SC", "Noto Sans CJK JP",
                                 "Source Han Sans SC", "Source Han Sans CN",
                                 "WenQuanYi Micro Hei", "WenQuanYi Zen Hei",
                                 "Microsoft YaHei", "SimHei")
                     if n in _available), None)
        plt.rcParams["font.family"] = ([_cjk] if _cjk else []) + ["DejaVu Sans"]
        plt.rcParams["axes.unicode_minus"] = False
        palette = ["#3b82f6", "#2e7d5b", "#b85c79", "#2a9d8f", "#b45309", "#6b7280"]
        title = p.get("title") or f["name"]
        if kind in ("scatter3d","surface3d","bar3d","line3d","contour3d"):
            from .chart_render import render_3d
            xs3=list(xs_num); xs3=xs3 if all(v is not None for v in xs3) else list(range(len(rows)))
            return render_3d(kind, xs3, ys, zs, title, x_col, y_col, z_col)
        if kind == "scatter3d":
            fig = plt.figure(figsize=(7, 5.5), dpi=150)
            ax = fig.add_subplot(111, projection="3d")
            xs3 = [_num(v) for v in xs_raw]
            xs3 = xs3 if all(v is not None for v in xs3) else list(range(len(rows)))
            sc = ax.scatter(xs3, ys, zs, s=26, c=zs, cmap="viridis", alpha=0.85)
            ax.set_xlabel(x_col); ax.set_ylabel(y_col); ax.set_zlabel(z_col)
            ax.set_title(title)
            ax.view_init(elev=22, azim=-55)
            fig.colorbar(sc, shrink=0.6, label=z_col)
            fig.tight_layout()
            buf = io.BytesIO()
            fig.savefig(buf, format="png")
            plt.close(fig)
            return buf.getvalue()
        fig, ax = plt.subplots(figsize=(7, 4.5), dpi=150)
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
        return buf.getvalue()

    png = await run_in_threadpool(_draw)
    tr.finish("plot", f"{len(rows)} 个点")
    tr.start("export")
    url = storage.write_artifact(jid, "chart.png", png)
    emit(jid, {"type": "artifact", "kind": "png", "name": "chart.png", "url": url})
    tr.finish("export", "chart.png")
    tr.close(terminal=True)
    emit(jid, {"type": "done", "model": "matplotlib", "status": "ok"})


async def _run_research_nodes(ctx: RunCtx) -> dict:
    """失败也把已产出的正文写进 result，前端仍能拿到半份报告，而不是空响应。"""
    try:
        return await run_research(ctx)
    except Exception as exc:
        st = ctx.state
        if st.get("markdown"):
            db.set_job_result(ctx.jid, {
                "task_id": ctx.jid, "status": "error",
                "query": st.get("query", ""), "title": research_title(st.get("query", "")),
                "markdown": st["markdown"], "mermaid": st.get("mermaid", ""),
                "pdf_url": st.get("pdf_rel_path", ""),
                "sources": [s for s in (st.get("sources") or []) if s.get("url")],
                "model": st.get("model", ""), "llm_status": st.get("llm_status", "ok"),
                "error": str(exc),
            })
        ctx.tr.close()
        raise


async def run_research_job(jid: str, p: dict, service) -> None:
    """模块十：深度联网文献分析。复用 jobs/SSE，所以折叠面板、取消、重连全部自动生效。"""
    job = db.get_job(jid)
    uid = job["user_id"]
    query = (p.get("query") or p.get("message") or "").strip()
    if len(query) < 4:
        raise ValueError("请先描述要分析的研究问题（至少 4 个字）")
    file_ids = [x for x in (p.get("file_ids") or []) if isinstance(x, str)][:5]
    level = p.get("level", "deep")
    if level not in LEVELS:
        level = "deep"
    prefs = db.get_prefs(uid)
    tr = StepTracker(jid, "research")
    ctx = RunCtx(
        jid=jid, tr=tr, service=service, settings=_settings, uid=uid, level=level,
        override=p.get("model_override"),
        stream=lambda task, msgs, lvl, ovr, tracker: _stream_llm(
            jid, service, task, msgs, lvl, ovr,
            collect_reasoning=bool(prefs.get("show_process", True)), tr=tracker),
        emit=lambda ev: emit(jid, ev),
        state={"query": query, "file_ids": file_ids},
    )
    cid = p.get("conversation_id")
    if cid:
        conv = db.get_conversation(cid)
        if not conv or conv["user_id"] != uid:
            cid = None
    if not cid:
        cid = db.create_conversation("agent", f"深度分析：{query}", uid)
    emit(jid, {"type": "meta", "conversation_id": cid})
    # 回填进 payload：前端刷新页面后靠 conversation_id 反查这份报告（GET /api/advanced-research）
    db.set_job_conversation(jid, cid)
    db.add_message(cid, "user", "🔬 深度联网文献分析：" + query[:2000]
                   + (f"\n\n附件：{'、'.join(file_ids)}" if file_ids else ""))

    state = await _run_research_nodes(ctx)
    markdown = state.get("markdown", "")
    mermaid = state.get("mermaid", "")
    if db.cancel_requested(jid):
        tr.close()
        if markdown:
            db.add_message(cid, "assistant", markdown, model=state.get("model", ""),
                           status=state.get("llm_status", "ok"))
        return
    body = markdown + (f"\n\n## 论证逻辑图\n\n```mermaid\n{mermaid}\n```\n" if mermaid else "")
    db.add_message(cid, "assistant", body, model=state.get("model", ""),
                   status=state.get("llm_status", "ok"))
    db.set_job_result(jid, {
        "task_id": jid, "status": "done", "conversation_id": cid,
        "query": query, "title": research_title(query),
        "markdown": markdown, "mermaid": mermaid,
        "pdf_url": state.get("pdf_rel_path", ""),
        "sources": [s for s in (state.get("sources") or []) if s.get("url")],
        "model": state.get("model", ""), "llm_status": state.get("llm_status", "ok"),
        "error": state.get("error", ""),
    })
    tr.close(terminal=True)
    emit(jid, {"type": "done", "conversation_id": cid, "model": state.get("model", ""),
               "status": state.get("llm_status", "ok"),
               "pdf_url": state.get("pdf_rel_path", "")})


def research_title(query: str) -> str:
    q = " ".join((query or "").split())
    return (q[:28] + "…") if len(q) > 29 else (q or "深度文献分析报告")


RUNNERS = {
    "chat": run_chat,
    "lit-guide": run_lit_guide,
    "knowledge-front": lambda j, p, s: run_doc(j, p, s, "knowledge-front"),
    "food": lambda j, p, s: run_doc(j, p, s, "food"),
    "inspiration": lambda j, p, s: run_doc(j, p, s, "inspiration"),
    "chart": run_chart,
    "research": run_research_job,
}

_tasks: set[asyncio.Task] = set()
_job_timeout = 900.0
_settings: Settings


def configure(*, job_timeout_seconds: int, settings: Settings) -> None:
    global _job_timeout, _settings
    _settings = settings
    if job_timeout_seconds > 0:
        _job_timeout = float(job_timeout_seconds)


async def _run(jid: str, kind: str, payload: dict, service) -> None:
    try:
        await asyncio.wait_for(RUNNERS[kind](jid, payload, service), timeout=_job_timeout)
        db.set_job_status(jid, "cancelled" if db.cancel_requested(jid) else "done")
    except asyncio.TimeoutError:
        span = (f"{_job_timeout:g} 秒" if _job_timeout < 60
                else f"{max(1, int(round(_job_timeout / 60)))} 分钟")
        logger.warning("任务 %s 超过 %s 秒未完成，已自动终止", jid, int(_job_timeout))
        emit(jid, {"type": "error",
                   "message": f"任务超过 {span}仍未完成，已自动终止（模型可能在排队或响应过慢）。"
                              f"建议把模型策略改为「轻量模型」或降低推理档位后重试。"})
        db.set_job_status(jid, "error")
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


def start_job(kind: str, payload: dict, uid: str, service) -> str:
    """创建任务并挂到后台，供 /api/jobs 与 /api/advanced-research 共用同一条执行路径。"""
    jid = db.create_job(kind, payload, uid)
    task = asyncio.create_task(_run(jid, kind, payload, service))
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return jid


@router.post("/api/jobs")
async def create_job(req: JobRequest, request: Request):
    u = current_user(request)
    p = req.payload
    ids = p.get("file_ids")
    if req.kind in ("chat", "research") and ids is not None and (
            not isinstance(ids, list) or len(ids) > 5
            or any(not isinstance(x, str) for x in ids)):
        raise HTTPException(422, "file_ids 最多 5 个字符串")
    if req.kind == "chat":
        if p.get("module") not in {"agent", "figure", "polish", "translate"}:
            raise HTTPException(422, "module 非法")
        if p.get("reasoning_level", "standard") not in LEVELS:
            raise HTTPException(422, "reasoning_level 非法")
    if req.kind == "research":
        if not isinstance(p.get("query") or p.get("message"), str) \
                or len((p.get("query") or p.get("message") or "").strip()) < 4:
            raise HTTPException(422, "query 至少 4 个字")
        if p.get("level", "deep") not in LEVELS:
            raise HTTPException(422, "level 非法")
    if p.get("model_override") not in OVERRIDES:
        raise HTTPException(422, "model_override 须为 fast/big 或省略")
    return {"id": start_job(req.kind, p, u["id"], request.app.state.llm)}


@router.get("/api/jobs")
def list_jobs(request: Request, status: str | None = None, kind: str | None = None, limit: int = 50):
    u = current_user(request)
    return db.list_jobs(status, kind, limit, u["id"])


def _own_job(jid: str, request: Request) -> dict:
    u = current_user(request)
    job = db.get_job(jid)
    if not job or job["user_id"] != u["id"]:
        raise HTTPException(404, "任务不存在")
    return job


@router.get("/api/jobs/{jid}")
def get_job(jid: str, request: Request):
    return _own_job(jid, request)


@router.get("/api/jobs/{jid}/status")
def job_status(jid: str, request: Request):
    """把事件流折叠成一份进度快照：SSE 断开或刷新页面时用它兜底。"""
    job = _own_job(jid, request)
    steps: dict[str, dict] = {}
    progress: dict | None = None
    artifacts: list[dict] = []
    error: str | None = None
    content_chars = 0
    for ev in db.job_events_from(jid, 1):
        t = ev.get("type")
        if t == "step":
            steps[ev["stepId"]] = {
                "id": ev["stepId"], "name": ev.get("stepName", ev["stepId"]),
                "status": ev.get("status"), "stepIndex": ev.get("stepIndex"),
                "stepTotal": ev.get("stepTotal"), "elapsed": ev.get("elapsed"),
                "message": ev.get("message") or ""}
        elif t == "progress":
            progress = {"currentStep": ev.get("currentStep"), "totalSteps": ev.get("totalSteps"),
                        "percent": ev.get("percent"), "etaSeconds": ev.get("etaSeconds")}
        elif t == "artifact":
            artifacts.append({"kind": ev.get("kind"), "name": ev.get("name"), "url": ev.get("url")})
        elif t == "content":
            content_chars += len(ev.get("delta") or "")
        elif t == "error":
            error = ev.get("message")
    terminal = job["status"] != "running"
    ended = job["updated_at"] if terminal else time.time()
    if not progress:
        total = max(1, len(steps))
        done_n = sum(1 for s in steps.values() if s["status"] in ("done", "skipped", "error"))
        progress = {"currentStep": min(total, done_n + (0 if terminal else 1)),
                    "totalSteps": total,
                    "percent": 100 if terminal else int(100 * done_n / total),
                    "etaSeconds": 0 if terminal else None}
    return {
        "id": job["id"], "kind": job["kind"], "status": job["status"],
        "steps": list(steps.values()), "progress": progress, "artifacts": artifacts,
        "error": error, "elapsed_seconds": round(max(0.0, ended - job["created_at"]), 1),
        "content_chars": content_chars,
    }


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
