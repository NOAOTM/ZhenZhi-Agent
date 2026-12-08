import asyncio
import csv
import io
import json
import logging
import time
import traceback
from typing import Callable

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from . import dataflow, db, diagrams, excel_tool, formula_executor, image_gen, local_plot, plot_3d, storage
from . import ppt_generator
from .agent.prompts import formula_code_messages
from .agent.research_graph import RunCtx, run_research
from .auth import current_user
from .config import Settings
from .llm.base import LLMError
from .routes.prompts import FIGURE_INTENT_SCHEMA, build_system_prompt

logger = logging.getLogger("keyan.jobs")
router = APIRouter()

KINDS = {"chat", "lit-guide", "chart", "image", "surface3d", "knowledge-front", "food",
         "inspiration", "research", "dataflow", "ppt"}
LEVELS = {"instant", "light", "standard", "deep", "research", "ultra"}
OVERRIDES = {None, "fast", "big"}

SKILL_SYSTEM = {
    "lit-guide": (
        "你是文献导读专家。仅依据用户提供的文献摘录输出 Markdown 导读，结构为："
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
    # 灵感前沿：任务是「野路子嫁接」，最忌讳五个方向其实都是「深度学习 + X」。
    # 所以把母学科互不相同写成硬约束，并要求每条自带证伪方式——否则输出只是漂亮废话。
    "inspiration": (
        "你是跨学科灵感引擎。用户给出一个词或一个方向，你要把它与五个互不相同的学科强行联姻，"
        "产出别人没写过的选题。硬约束：五条 direction 的 discipline 必须来自五个不同领域"
        "（生物/材料/控制/经济/语言/艺术/天文/农学/法律/体育/心理/地质……），"
        "禁止两条落在同一母学科，禁止「用深度学习做 X」这类万能模板充当方向。"
        "输出分两部分：第一部分先一行说明依据——有附件摘录时写「依据：用户附件节选」，"
        "无附件时写「以下方向基于模型知识，未经文献核实」；"
        "第二部分另起一行输出 ```json 代码块，内容为 "
        '{"directions":[5条，每条字段：discipline(嫁接的母学科)、'
        'hook(≤25字一句话卖点，外行也看得懂)、motivation(60-120字：为什么现在做得动)、'
        'method(80-160字：方法骨架，写清数据从哪来、第一步动作是什么)、'
        'validation(60-120字：怎么证伪、看什么指标)、risk(40-80字：最可能死在哪、退路是什么)、'
        'odds(1-5整数可行性，5=这学期就能出初步结果)}]}。'
        "JSON 必须合法且可被 json.loads 解析；不得编造论文作者/年份/DOI/实验数值；"
        "附件里没有的东西不得写成既成事实。"),
}

# 深挖：把一条方向压成「本周就能开工」的实验设计。与 SKILL_SYSTEM 分开是因为口径相反——
# 前者鼓励发散，这里必须收敛到可判定的止损条件。
SKILL_DRILL = {
    "inspiration": (
        "你是课题可行性评审。用户给出一个跨学科选题（含母学科、卖点、方法骨架），"
        "把它压成一份本周就能开工的实验设计。Markdown 输出，依次七个二级小节："
        "研究问题（一句话）、最小可验证假设、数据与材料（手上没有的写「需自行采集」，"
        "不得假造已有数据集或引用不存在的文献）、三步走路线（每步给判定标准与「失败即停」的止损条件）、"
        "对照组与基线、最可能卡住的一环及绕法、若此路不通的退选题目。"
        "克制、可执行、不写空话，总字数 ≤700。有附件摘录时以附件里的条件与数据为准。"),
}

# 「实时追踪」用的系统提示词：素材由 arXiv 接口给出，模型只做解读，不允许再凭记忆补论文。
# 与 SKILL_SYSTEM 分开是因为两者口径相反——前者明说「基于模型知识，非实时检索」，这里必须排除素材外内容。
SKILL_TRACK = {
    "knowledge-front": (
        "你是学科前沿速报编辑。用户给出的是 arXiv 接口刚刚返回的真实条目（编号、投稿日期、作者、原文摘要）。"
        "只依据这些素材写 3-4 篇「本期目次解读」：禁止引入素材之外的论文、作者、年份、数值或 DOI，"
        "素材里没写的就写「摘要未提及」，每篇正文必须点明它依据的 arXiv 编号。"
        "输出格式：先一行说明「数据来源：arXiv 接口，共 N 条」，随后另起一行输出 ```json 代码块，内容为 "
        '{"posts":[{"title":"≤40字标题","tags":["1-3个短标签"],"summary":"60-120字摘要",'
        '"body":"300-600字 Markdown，含二三级小节与方法对比"}]}。'
        "JSON 必须合法且可被 json.loads 解析。"),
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
    "inspiration": (
        "directions",
        {"type": "object", "required": ["directions"], "properties": {
            "directions": {"type": "array", "minItems": 1, "maxItems": 8, "items": {
                "type": "object",
                "required": ["discipline", "hook", "motivation", "method",
                             "validation", "risk", "odds"],
                "properties": {
                    "discipline": {"type": "string"}, "hook": {"type": "string"},
                    "motivation": {"type": "string"}, "method": {"type": "string"},
                    "validation": {"type": "string"}, "risk": {"type": "string"},
                    "odds": {"type": "integer", "minimum": 1, "maximum": 5}}}}}},
        "你是格式转换器。把用户给出的跨学科灵感散文整理为 JSON：directions 数组（5 条），每条含 "
        "discipline(母学科)、hook(≤25字卖点)、motivation、method、validation、risk、"
        "odds(1-5整数)。只按原文拆分归位，不得新增原文没有的学科、数据集或数值；"
        "原文没给可行性判断的写 3。"),
}

STEP_PLANS = {
    "chat": [("attach", "检索附件"), ("reason", "模型推理"), ("audit", "按需配图")],
    # 科研绘图（kind=chat、module=figure）专用：先判定动作，再把图真正落到本地 sd-cpp，
    # 不挂 audit 的 mermaid 兜底配图，否则又变成「用代码冒充出图」。
    "figure": [("attach", "检索附件"), ("intent", "判定出图意图"),
               ("reason", "模型说明"), ("image", "本地产图")],
    "lit-guide": [("index", "解析文献"), ("retrieve", "按需检索"),
                  ("reason", "生成导读"), ("audit", "按需配图"), ("export", "导出产物")],
    # 文献转组会 PPT：解析与检索合并在一步里说（dataflow 内部一次做完），
    # 拆成两个步骤名反而会让面板出现「一直 pending 的假进度」。
    "ppt": [("gather", "解析文献并按小节检索"), ("structure", "提炼论文结构"),
            ("outline", "编排汇报大纲"), ("render", "生成可编辑 PPTX"),
            ("export", "归档产物")],
    "knowledge-front": [("attach", "检索附件"), ("reason", "模型推理"),
                        ("format", "结构化补全"), ("audit", "按需配图"),
                        ("export", "导出产物")],
    "food": [("attach", "检索附件"), ("reason", "模型推理"),
             ("format", "结构化补全"), ("export", "导出产物")],
    "inspiration": [("attach", "检索附件"), ("reason", "模型推理"),
                    ("format", "结构化补全"), ("audit", "按需配图"), ("export", "导出产物")],
    "chart": [("load", "读取数据"), ("plot", "绘制图表"), ("export", "导出产物")],
    # ImageStudio 专用：一次 sd-cpp 调用就是一件产物，进度必须走 task_id 而不是同步等待
    "image": [("image", "本地生图")],
    # 模块十二链路 B：离散点 -> scipy 插值 -> matplotlib 3D 曲面（确定性，绝不走 sd-cpp）
    "surface3d": [("load", "读取数据"), ("render3d", "插值渲染 3D 曲面"),
                  ("save", "保存图片")],
    "research": [("search", "联网检索"), ("retrieve", "文献要点"), ("reason", "深度分析"),
                 ("diagram", "论证逻辑图"), ("export", "导出 PDF")],
    # DataFlow 五阶段：步骤 id 必须与 dataflow.PHASE_IDS 逐字相同，
    # 老的 step/progress 事件和新的 step.start/step.end 才会落在同一个骨架上。
    "dataflow": [("intake", "文件准入检查"), ("parse", "解析为统一中间表示"),
                 ("recommend", "图表类型推荐"), ("build", "构建图表规格"),
                 ("verify", "五项校验与导出")],
}

# 灵感前沿「深挖这一条」：只要一份可执行实验设计，不补 JSON、也不配图——
# 两张卡叠在窄栏里只会互相挤，而深挖的价值全在正文。
DRILL_PLAN = {"inspiration": [("attach", "检索附件"), ("reason", "模型推理"),
                              ("export", "导出产物")]}


# RESEARCH_MODE=deep 时在五节点前后各挂一步。fast 档继续用上面那张表，
# 前端拿到的步骤序列与升级前逐字相同。
RESEARCH_DEEP_PLAN = [("plan", "拆解问题"), ("search", "联网检索"), ("retrieve", "文献要点"),
                      ("reason", "深度分析"), ("reflect", "自查补写"),
                      ("diagram", "论证逻辑图"), ("export", "导出 PDF")]


def research_step_plan(mode: str) -> list[tuple[str, str]]:
    """科研链路的步骤表：deep 多两步，其它一律是升级前的五步。"""
    return RESEARCH_DEEP_PLAN if mode == "deep" else STEP_PLANS["research"]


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
        pattern="^(chat|lit-guide|chart|image|surface3d|knowledge-front|food|inspiration|research"
                "|dataflow|ppt)$")
    payload: dict = Field(default_factory=dict)


class QueuedTimeout(ValueError):
    """sd-cpp 还没回图、连接已经超时或被掐断。

    这不是任务失败也不是用户的错：CPU 只有一条队列，重试只会把它堵得更久，
    所以任务状态落 timeout（而不是 error），话术固定为「排队中，请稍后看历史」。
    """

    def __init__(self, message: str = "") -> None:
        super().__init__(message or image_gen.QUEUE_MESSAGE)


def _sse(data: dict) -> str:
    return f"data: {json.dumps(data, ensure_ascii=False)}\n\n"


def emit(jid: str, ev: dict) -> None:
    db.add_job_event(jid, ev)


class StepTracker:
    """把任务拆成有序步骤，向前端推 step / progress 事件（折叠面板的数据源）。"""

    GUESS = {"reason": 45.0, "format": 18.0, "audit": 8.0, "retrieve": 2.0,
             "index": 6.0, "attach": 3.0, "export": 1.0, "load": 2.0, "plot": 4.0,
             "search": 8.0, "diagram": 16.0, "intent": 6.0, "image": 40.0,
             "render3d": 3.0, "save": 1.0,
             # DataFlow 五阶段：解析是唯一可能慢的一步（大表 + 公式二次读），其余都是纯 CPU 秒级
             "intake": 0.6, "parse": 6.0, "recommend": 0.4, "build": 1.2, "verify": 4.0,
             # deep 科研链路多出的两步：拆题用小模型，自查 + 定向补写共享 reflect 预算
             "plan": 6.0, "reflect": 12.0,
             # 文献转 PPT：结构抽取与大纲编排各一次小/大模型调用，渲染是纯 CPU 秒级
             "gather": 9.0, "structure": 30.0, "outline": 40.0, "render": 3.0}

    def __init__(self, jid: str, kind: str,
                 plan: list[tuple[str, str]] | None = None):
        self.jid = jid
        # plan 显式传入时覆盖默认表：research 的 deep 档要在五节点前后各挂一步，
        # 但 STEP_PLANS 是按 kind 索引的静态表，不该为模式分叉出第二个 kind。
        self.plan = plan or STEP_PLANS.get(kind, [("reason", "模型推理")])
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
        for sid, name in self.plan:
            emit(jid, self._step(sid, "pending"))

    def _step(self, sid: str, status: str, elapsed: float | None = None,
              message: str = "") -> dict:
        return {"type": "step", "stepId": sid, "stepName": self.names.get(sid, sid),
                "status": status, "stepIndex": [s for s, _ in self.plan].index(sid) + 1,
                "stepTotal": self.total,
                "elapsed": round(elapsed, 1) if elapsed is not None else None,
                "message": message}

    def _estimate(self, sid: str) -> float:
        return self.costs.get(sid) or self.hist.get(sid) or self.GUESS.get(sid, 3.0)

    def _snapshot(self, terminal: bool = False) -> dict:
        finished = sum(1 for st in self.state.values() if st in ("done", "skipped", "error"))
        frac = 0.0
        if self.cur and self.state.get(self.cur) == "running":
            frac = min(0.9, (time.monotonic() - self.tc) / max(1.0, self._estimate(self.cur)))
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

    def beat(self) -> None:
        if time.monotonic() - self.last_beat < 4:
            return
        self.last_beat = time.monotonic()
        self._push()

    def close(self, terminal: bool = False) -> None:
        # 取消时正在跑的那一步不能留在 running，否则折叠面板任务已终态、步骤还在转圈
        if self.cur and self.state.get(self.cur) == "running":
            self.skip(self.cur, "已取消")
        for sid, st in list(self.state.items()):
            if st == "pending":
                self.skip(sid, "未执行")
        self._push(terminal)


async def _iter_guarded(agen, *, first_idle: float, idle: float, deadline: float,
                        label: str, on_tick: Callable[[], None] | None = None):
    """逐块消费异步生成器，同时给「首字等待 / 中途停顿 / 总时长」三条独立红线。

    用 asyncio.wait 而不是 wait_for：wait_for 超时会把 CancelledError 抛进生成器
    直接终结它，而模型「慢但在推进」时我们只想计时、不想打断输出。
    on_tick 每拍调用一次，用来推心跳事件，前端就不会看到「永远进行中」。
    """
    pending: asyncio.Future | None = None
    started = time.monotonic()
    last = started
    got_any = False
    try:
        while True:
            if pending is None:
                pending = asyncio.ensure_future(agen.__anext__())
            now = time.monotonic()
            if now > deadline:
                limit = deadline - started
                break_msg = f"{label} 超过 {int(limit)} 秒仍未完成"
                pending.cancel()
                raise asyncio.TimeoutError(break_msg)
            slice_t = max(0.2, min(2.0, deadline - now))
            done, _ = await asyncio.wait({pending}, timeout=slice_t)
            if done:
                task, pending = pending, None
                try:
                    ev = task.result()
                except StopAsyncIteration:
                    return
                last = time.monotonic()
                got_any = True
                yield ev
                continue
            limit = (first_idle if not got_any else idle)
            if time.monotonic() - last > limit:
                silent = int(time.monotonic() - last)
                pending.cancel()
                raise asyncio.TimeoutError(
                    f"{label} 连续 {silent} 秒没有输出（阈值 {int(limit)} 秒）")
            if on_tick:
                on_tick()
    finally:
        if pending is not None and not pending.done():
            pending.cancel()


def _node_budget(node: str, default: float) -> float:
    """统一从 Settings 取节点硬超时，环境变量可调；没配置时用代码内默认值。"""
    s = _settings
    if s is None:
        return default
    return float(s.node_timeouts().get(node, default))


async def _await_thread(fn, *args, node: str, default: float, **kw):
    """线程池调用也带超时：解析/检索卡住时任务必须能收口，不能拖成永久 running。

    wait_for 只能放弃等待、杀不掉已经在跑的线程，所以这里超时后如实记日志：
    线程会自己跑完或被 Python 退出时回收，但任务状态已经不再等它。
    """
    budget = _node_budget(node, default)
    try:
        return await asyncio.wait_for(run_in_threadpool(fn, *args, **kw), timeout=budget)
    except asyncio.TimeoutError as exc:
        logger.error("[NODE %s] 本地处理超过 %.0fs 未返回，任务不再等待", node, budget)
        raise asyncio.TimeoutError(
            f"文件解析超过 {int(budget)} 秒未返回（疑似 PDF 过大或扫描件过重），已中止") from exc


async def _stream_llm(jid: str, service, task: str, messages: list[dict],
                      level: str, override: str | None,
                      collect_reasoning: bool = True,
                      tr: StepTracker | None = None, *,
                      num_predict: int | None = None,
                      first_idle: float | None = None,
                      idle: float | None = None,
                      deadline: float | None = None,
                      partial_ok: bool = False) -> tuple[str, str, str, str]:
    """流式取模型输出：任何一次停顿都有上限，绝不无界 await。

    partial_ok=True 时，超时不再整段作废——把已生成的正文交回上层并挂一条可见提示，
    比丢掉几分钟的 CPU 推理结果更划算；但一个字都没有时仍然上抛，绝不伪装成功。
    """
    s = _settings
    idle_lim = idle or (s.llm_stall_seconds if s else 90)
    first_lim = first_idle or (s.llm_first_budget() if s else 210)
    hard = deadline or max(idle_lim, first_lim)
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    model, status = "", "ok"
    agen = service.stream(task, messages, level, override,
                          num_predict=num_predict, stall_seconds=idle_lim)
    truncated = ""
    try:
        async for ev in _iter_guarded(
                agen, first_idle=first_lim, idle=idle_lim,
                deadline=time.monotonic() + hard, label=f"模型 {task}",
                on_tick=(tr.beat if tr else None)):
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
    except asyncio.TimeoutError as exc:
        if not (partial_ok and len("".join(content_parts)) >= 200):
            raise
        truncated = str(exc)
    if truncated:
        msg = f"{truncated}，已保留模型此前生成的 {len(''.join(content_parts))} 字正文继续出报告"
        logger.warning("[JOB %s] %s", jid, msg)
        emit(jid, {"type": "notice", "message": msg})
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
            text = await _await_thread(storage.excerpts, f, query, budget,
                                       node="attach", default=120)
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


# ------------------------------------------------------------------ 问题 A：科研绘图强制出图
#
# 层 1 在 routes/prompts.py（禁止绘图代码的系统提示），层 2 是下面的结构化意图判定，
# 层 3 是 _figure_image()：拿到动作后由后端亲自调 image_gen / matplotlib，
# 模型只负责描述词与说明文字，出不出图不靠「劝」。

_TABLE_EXT = storage.TABLE_EXT


def _pick_table(files: list[dict]) -> dict | None:
    """附件里挑一张能绘数的表：CSV/TSV/JSON/XLSX 都算，旧 .xls 由解析层如实拒绝。"""
    return next((f for f in files if str(f.get("ext") or "").lower() in _TABLE_EXT), None)


async def _table_rows(f: dict, *, node: str = "load") -> tuple[list[dict], bool]:
    """表格文件 -> [{列名: 值}]，走 storage 的统一解析口径（浏览器拆不动 XLSX）。"""
    rows, cut = await _await_thread(storage.table_rows, str(f["path"]), f["ext"],
                                   node=node, default=60)
    return rows, cut
_IMAGE_WORDS = ("生成图", "生成一张", "生图", "画一张", "画个", "画出", "画张", "做张图",
                "做图", "出图", "绘图", "配图", "示意图", "插图", "可视化", "来张图",
                # 「画一只猫」这类口语诉求原先一个都不命中，直接被降级成 advise（等于不出图）
                "画一只", "画一幅", "画幅", "帮我画", "给我画",
                "generate image", "draw a figure", "make a figure", "plot a figure",
                "draw a", "picture of")
_PLOT_WORDS = ("折线图", "柱状图", "条形图", "散点图", "饼图", "曲线图", "画成图",
               "数据图", "统计图", "line chart", "bar chart", "scatter", "pie chart")
# 模块十二链路 B 的触发词：只要出现这些词且有数值表，就绝不能再交给 sd-cpp 画示意图
_SURFACE_WORDS = ("3d", "三维", "曲面", "网格面", "mesh", "surface", "热力面", "立体图",
                  "响应面", "平滑曲面", "3D")
# 无附件时判断「这句话能不能算出数据」的依据：命中任意一条就允许走公式沙箱。
# 名单宁宽勿窄——误判的代价是多跑一次沙箱（失败会如实说明），漏判的代价是把能算的图挡回去。
_FORMULA_WORDS = ("公式", "方程", "模型", "函数", "表达式", "算出", "计算", "生成数据",
                  "模拟", "理论值", "拟合", "用代码", "执行 python", "python 代码", "numpy",
                  "scipy", "linspace", "arange", "爱因斯坦", "德拜", "玻尔兹曼", "普朗克",
                  "牛顿冷却", "阿伦尼乌斯", "能斯特", "衰变", "单摆", "热容", "内能",
                  "随温度", "随时间", "随浓度", "变化趋势", "分布", "代入")

_INTENT_EXTRACT = (
    "你是「科研绘图」模块的动作判定器，只做选择，不写正文，不写代码。\n"
    "规则：\n"
    "1) 用户想要一张示意图/机制图/封面配图，且没有可读取的数值表 -> "
    "action=generate_image，并在 prompt 给 12-30 个英文关键词（逗号分隔，按"
    "「主体与动作 + 关键外观/材质 + 构图/镜头/环境 + 光线/色彩/风格」四段排列）。"
    "CLIP 文本编码器只吃约 75 个 token，长句会被静默截断，所以不要写整句、"
    "不要堆 best quality/masterpiece/amazing 这类空泛词，也不要把否定写成 no xxx 塞进正面——"
    "需要排除的东西一律写进 negative_prompt（如 blurry, watermark, text）。"
    "若某个元素必须突出，最多给 1-2 个 (词:1.2) 权重，别超过 1.3。"
    "描述词里不得出现代码、文件名或用户未提供的实验数值。\n"
    "2) 用户要折线图/柱状图/散点图/饼图，且**要么上传了数值表、要么在描述里给了可计算的"
    "公式/物理模型**（如「用 numpy 生成 20-1200K 温度算爱因斯坦固体 Cv」）-> action=plot_data。"
    "没有附件绝不构成降级理由：后端会把公式写成代码在沙箱里算出数据再绘图。\n"
    "3) 用户要求「3D/三维/曲面/响应面/mesh/平滑曲面/热力面」，且**要么有数值表、"
    "要么描述里是能对两个自变量求值的模型** -> "
    "action=plot_surface_3d（后端用 scipy 插值 + matplotlib 渲染，绝不走文生图）。\n"
    "4) 用户要的是流程图/架构图/时序图/逻辑图/框图/技术路线这类**逻辑结构图** -> "
    "action=diagram（后端输出 Mermaid，由前端渲染成矢量图；绝不发往 sd-cpp）。\n"
    "5) 只是在咨询图型、版式、期刊规范 -> action=advise。\n"
    "caption 用一句不超过 40 字的中文说明画面内容。任何情况下都不得输出绘图代码。"
)


# 链路 B 的另一半：逻辑结构图属于「文字+连线」，Mermaid 能画准，扩散模型画不准。
# 这些词必须在 generate_image 之前判，否则「画一张流程图」又被塞进 sd-cpp。
_DIAGRAM_WORDS = ("流程图", "时序图", "架构图", "逻辑图", "框图", "组织图", "结构图",
                  "拓扑图", "技术路线", "步骤图", "类图", "状态图", "数据流图",
                  "flowchart", "sequence diagram", "block diagram",
                  "architecture diagram", "er diagram", "mermaid")


def _wants_formula(message: str) -> bool:
    """用户是不是在描述「一个能算出数据的模型」——有公式/物理量/数值扫描的口气即可。

    这是无附件时放行绘图动作的前提：没有数值表不要紧，只要能确定数据可以现算，
    就该走沙箱而不是让用户去上传一个他手上根本没有的文件。
    """
    low = (message or "").lower()
    return any(w in low for w in _FORMULA_WORDS)


def _keyword_action(message: str, has_csv: bool) -> str:
    """模型不守规矩时的确定性兜底：出图意图由后端判定，不指望 prompt 一定生效。

    这也是 mock 模式下唯一可用的路径——本地 qwen3:4b 经常把 action 写成自由文本，
    若只信模型输出，用户就会再次看到「只吐代码不出图」的老毛病。
    """
    low = (message or "").lower()
    # 模块十二的边界：带数值的 3D/曲面请求必须走 scipy+matplotlib，扩散模型画不出可信坐标
    # 没有附件时不再一律判成「只能给文字建议」：描述里有可计算的模型，就交给公式沙箱现算数据
    computable = has_csv or _wants_formula(message or "")
    if computable and any(w in low for w in _SURFACE_WORDS):
        return "plot_surface_3d"
    if computable and any(w in low for w in _PLOT_WORDS):
        return "plot_data"
    # 逻辑图优先于示意图：连线与框里的文字必须由 Mermaid 精确渲染，不能交给扩散模型猜
    if any(w in low for w in _DIAGRAM_WORDS):
        return "diagram"
    if any(w in low for w in _IMAGE_WORDS) or any(w in message for w in _IMAGE_WORDS):
        return "generate_image"
    if any(w in low for w in _PLOT_WORDS):
        return "advise"
    return "advise"


async def _with_beat(tr: StepTracker, coro):
    """纯 CPU 出图 1~2 分钟全程无事件，不补心跳就会被看门狗按「静默」误杀。"""
    async def _tick():
        while True:
            await asyncio.sleep(5)
            tr.beat()

    t = asyncio.create_task(_tick(), name=f"beat-{tr.jid[:8]}")
    try:
        return await coro
    finally:
        t.cancel()


async def _figure_intent(jid: str, service, message: str, has_csv: bool,
                         tr: StepTracker) -> dict:
    """层 2：强制结构化输出 {"action": ..., "prompt": ..., "caption": ...}。

    用 JSON schema 而不是 function calling：本项目适配器只提供
    chat(messages, schema=...)，没有 tools= 通道（llm/base.py），
    本地小模型也扛不住 tool_choice=required。提示词允许「两种方案至少实现其一」。
    任何失败都降级为关键词判定，绝不让这一步把回答打死。
    """
    tr.start("intent")
    budget = _node_budget("intent", 30.0)
    obj: dict = {}
    try:
        res = await asyncio.wait_for(service.chat(
            "format",
            [{"role": "system", "content": _INTENT_EXTRACT},
             {"role": "user", "content": f"用户需求：{(message or '')[:1500]}\n"
                                         f"附件：{'含 CSV 数据表' if has_csv else '无数值表'}"}],
            schema=FIGURE_INTENT_SCHEMA, level="instant",
            num_predict=_settings.max_tokens_summary if _settings else None,
            timeout=budget), timeout=budget + 15)
        if isinstance(res, dict) and isinstance(res.get("data"), dict):
            obj = res["data"]
    except asyncio.TimeoutError:
        logger.warning("[JOB %s] 绘图意图判定超过 %.0fs 未返回，改用关键词兜底", jid, budget)
    except Exception as exc:
        logger.warning("[JOB %s] 绘图意图判定异常，改用关键词兜底：%s: %s",
                       jid, type(exc).__name__, exc)
    action = str(obj.get("action") or "").strip()
    if action not in ("generate_image", "diagram", "plot_data", "plot_surface_3d", "advise"):
        action = _keyword_action(message, has_csv)
        obj = {**obj, "action": action}
        if action != "advise":
            emit(jid, {"type": "notice",
                       "message": "模型未按约定返回动作 JSON，后端已按关键词判定为需要出图"})
    if action == "generate_image" and any(w in (message or "").lower() for w in _DIAGRAM_WORDS):
        # 小模型常把「画一张流程图」也归到生图，而 sd-cpp 画出来的框图全是糊的字
        logger.info("[JOB %s] 逻辑图被判成 generate_image，按关键词改判 diagram", jid)
        emit(jid, {"type": "notice", "message": "流程图/架构图改用 Mermaid 渲染，不占用 CPU 生图队列"})
        action = "diagram"
    source = "csv" if has_csv else "none"
    if action in ("plot_data", "plot_surface_3d") and not has_csv:
        # 这里曾经是硬闸门：没有附件就一律降级成 advise 并让用户「先上传 CSV」。
        # 但「用 linspace 生成温度算 Cv 再画折线图」这类需求根本不需要附件——数据是算出来的。
        # 现在只有两种走向：描述里能认出可计算的模型就走沙箱；确实两样都没有才降级说明。
        if _wants_formula(message):
            source = "formula"
            emit(jid, {"type": "notice",
                       "message": "本次没有数值表附件，改走公式沙箱：后端把描述里的模型写成 "
                                  "numpy 代码、在受限子进程里算出数据，再交给绘图引擎渲染。"
                                  "曲线由计算得到，不是从表里读的。"})
        else:
            emit(jid, {"type": "notice",
                       "message": ("这次既没有可读取的数值表，描述里也没认出可计算的公式或模型，"
                                   "因此只给文字建议。两种补救方式任选其一："
                                   "① 上传含数值列的 CSV/XLSX；"
                                   "② 把模型写清楚，例如「用 np.linspace 生成 20-1200K，"
                                   "按爱因斯坦固体 Cv = 3R(θ/T)²e^(θ/T)/(e^(θ/T)−1)² 计算，θ=300K」。")})
            action = "advise"
    obj["source"] = source
    prompt = str(obj.get("prompt") or "").strip()
    if action == "generate_image" and not prompt:
        # 描述词缺失就用用户原话顶上，宁可画面糙一点，也不能「说生成了却没调引擎」
        prompt = (message or "").strip()[:800]
        obj = {**obj, "prompt": prompt}
    obj["action"] = action
    label = {"generate_image": "需要本地生图",
             "diagram": "用 Mermaid 画逻辑图",
             "plot_data": "用真实数据绘图",
             "plot_surface_3d": "用真实数据渲染 3D 曲面",
             "advise": "仅文字建议"}[action]
    if source == "formula":
        # 步骤摘要必须写清数据从哪来：说「用真实数据绘图」会让人以为读到了附件
        label = ("公式沙箱算出数据后绘图" if action == "plot_data"
                 else "公式沙箱算出网格后渲染 3D")
    tr.finish("intent", label)
    return obj


def _auto_cols(rows: list[dict]) -> tuple[str, str] | None:
    """给「把这份数据画成折线图」自动选列：优先文本列当 X，第一个数值列当 Y。

    数值列的判据是「非空格子里 ≥ `excel_tool.MIN_NUMERIC_SHARE`（当前 30%）能转成数字」，
    不是整列干净：真实表格里的脚注行、零星空缺、`290 K` 这类带单位写法太常见，逐格全过会把
    明明有数据的列判成文本，用户侧的症状就是「大模型提取到了数值，底层说没找到可用的数值列」。
    """
    cols = [c for c in (rows[0].keys() if rows else []) if c]
    if not cols:
        return None

    num = excel_tool.numeric_columns(rows, cols)
    # 判定过程必须能从日志复原：列名与比例是结构信息，原值只在 debug 级给（用户数据默认不落日志）
    report = excel_tool.column_report(rows, cols)
    logger.info("[TABLE] 解析出的真实数值列: %s ｜ 各列可转数比例: %s",
                num or "无",
                "；".join(f"{r['column']}={r['numeric']}/{r['probed']}"
                          f"（首个文本格 {r['first_text_cell'] or '无'}）" for r in report))
    if logger.isEnabledFor(logging.DEBUG):
        for i, r in enumerate(rows[:3]):
            logger.debug("[TABLE] DataFrame 前 %d 行原值: %s", i + 1,
                         {c: str(r.get(c))[:24] for c in cols})
    if not num:
        return None
    # `序号 1,2,3…` 也是数值列，自动选轴时拿它当 Y 会画一条纯等距直线。
    # 只在没有任何显式指定时绕开，且只在还有别的数值列可选时绕开。
    pick = [c for c in num if not excel_tool.is_row_index(c, excel_tool.column_series(rows, c))] or num
    if pick != num:
        logger.info("[TABLE] 自动选列绕开行号列：%s", "、".join(c for c in num if c not in pick))
    txt = [c for c in cols if c not in num]
    if txt:
        return txt[0], pick[0]
    x = pick[0] if len(pick) > 1 else cols[0]
    y = next((c for c in pick if c != x), None)
    return (x, y) if y else None


def _match_col(name: str, cols: list[str]) -> str:
    """前端/模型给的列名 → 实际列名；判据与 3D 选列共用 `excel_tool.match_column`。"""
    return excel_tool.match_column(name, cols)


def _chart_kind_of(message: str) -> str:
    low = (message or "").lower()
    if any(w in low for w in ("柱状", "条形", "bar")):
        return "bar"
    if any(w in low for w in ("散点", "scatter")):
        return "scatter"
    if any(w in low for w in ("饼图", "占比", "pie")):
        return "pie"
    return "line"


# 沙箱**自身**没跑起来的那几类原因：临时目录被占、numpy 装坏了、被信号杀掉……
# 这些和用户/模型写的代码无关，此时叫用户「检查变量名与数组形状」是把锅甩错地方。
_SANDBOX_SIDE_REASONS = ("worker_error", "no_numpy", "killed", "crash")


def _formula_failure_note(res: dict) -> str:
    """把沙箱的失败分类说人话：代码错→给改法的方向；沙箱错→让用户重试或改走数据表。"""
    reason = str(res.get("reason") or "")
    detail = str(res.get("error") or "沙箱没有返回结果")[:400]
    if reason in _SANDBOX_SIDE_REASONS:
        return (f"公式没能算出数据：{detail}\n\n"
                "这条是服务端沙箱自身的问题（不是你的公式写错），换掉沙箱内部也帮不上忙。"
                "可稍后重试一次，或直接上传数值表改用数据绘图。")
    return (f"公式没能算出数据：{detail}\n\n"
            "照上面那句 Python 报错调整描述即可（自变量范围、代入的常数、把结果赋给独立变量），"
            "或直接上传数值表改用数据绘图。")


async def _figure_formula(jid: str, uid: str, intent: dict, message: str,
                          tr: StepTracker, service, p: dict) -> tuple[str, str]:
    """无附件的绘图通道：公式/模型 → 沙箱算数据 → 与数据表通道同一套渲染出口。

    与 run_chart_formula 共用 _formula_code / pick_series / _formula_png / surface_points，
    差别只在产物要贴在对话正文里。这里任何一步失败都只返回中文说明，
    绝不把异常冒出去——正文已经流式给用户了，出图失败不该把整条回答打死。
    """
    action = intent.get("action")
    want_surface = action == "plot_surface_3d"
    caption = (str(intent.get("caption") or "").strip()
               or ("公式计算结果的 3D 曲面" if want_surface else "公式计算结果曲线"))[:40]
    title = caption
    tr.start("image", "正在把公式写成 numpy 代码并在沙箱里算数据…" if not want_surface
             else "正在用沙箱算出二维网格并渲染 3D 曲面…")
    if service is None:
        tr.fail("image", "模型服务未就绪")
        return "", "本轮模型服务未就绪，公式没能算成数据。可稍后重试，或直接上传数值表走数据绘图。"
    try:
        code, provenance = await _formula_code(jid, p, service, message, tr)
        res = await _with_beat(tr, formula_executor.execute_formula_code(code))
    except (formula_executor.FormulaError, ValueError) as exc:
        reason = str(exc).strip() or "沙箱未给出原因"
        tr.fail("image", reason[:180])
        return "", (f"公式没能算出数据：{reason[:400]}\n\n"
                    "可以补一句更明确的模型描述（自变量范围、代入的常数），"
                    "或直接上传数值表改用数据绘图。")
    except Exception as exc:                    # noqa: BLE001 - CancelledError 不在此列
        # 沙箱之外的漏网异常（临时目录被占、模型服务内部错）同样要说人话，
        # 冒出去只会得到一条没有原因的失败
        reason = f"{type(exc).__name__}: {str(exc).strip() or '未给出原因'}"
        logger.exception("[JOB %s] 公式沙箱阶段出现未预期异常", jid)
        tr.fail("image", reason[:180])
        return "", (f"公式没能算出数据：{reason[:400]}\n\n"
                    "文字建议不受影响；可换一种描述重试，或上传数值表改用数据绘图。")
    if not res.get("ok"):
        tr.fail("image", str(res.get("error") or "沙箱没有返回结果")[:180])
        return "", _formula_failure_note(res)
    sel = formula_executor.pick_series(res)
    x_name, xs, series = formula_executor.series_rows(sel)
    surf = sel.get("surface")
    notes = _formula_notices(jid, tr, sel, res)
    if not series and not surf:
        tr.fail("image", "沙箱结果里没有可画的数值序列")
        return "", ("代码跑通了但没有可画的数值序列：请把结果赋给独立变量"
                    "（例如 T = np.linspace(20, 1200, 100) 与 Cv = ...）。"
                    f"沙箱原始返回：{str(res.get('error') or res.get('skipped') or '')[:200]}")
    if want_surface and not surf:
        # 单自变量算不出曲面：与其报错，不如把能给的二维曲线画出来，并说清为什么没有 3D
        emit(jid, {"type": "notice",
                   "message": "描述里只有一个自变量（如温度 T），沙箱算出来的是一维曲线，"
                              "不构成 X/Y/Z 网格，因此本轮交付二维折线图。"
                              "要 3D 曲面，请给出含两个自变量的模型（如 Cv(T, θ)）。"})
        want_surface = False
    if want_surface:
        pts = formula_executor.surface_points(surf)
        if pts["count"] < 4:
            tr.fail("image", f"曲面只有 {pts['count']} 个有限点")
            return "", (f"沙箱算出的二维网格可用点太少（{pts['count']} 个"
                        + (f"，{pts['note']}" if pts["note"] else "") + "），渲染不出可信曲面。")
        try:
            req = plot_3d.Surface3DRequest(
                x=pts["x"], y=pts["y"], z=pts["z"], title=title[:60],
                xlabel=pts["labels"]["x"][:40] or "X", ylabel=pts["labels"]["y"][:40] or "Y",
                zlabel=pts["labels"]["z"][:40] or "Z", views="single")
            info = await _with_beat(tr, plot_3d.render_surface(uid, req))
        except Exception as exc:                # noqa: BLE001 - 渲染失败只是少一张图
            reason = str(exc).strip() or f"{type(exc).__name__} 未能给出原因"
            logger.warning("[JOB %s] 公式曲面渲染失败：%s", jid, reason)
            tr.fail("image", reason[:180])
            return "", (f"3D 曲面未能渲染：{reason[:300]}。"
                        "二维曲线与数据不受影响，可改要求「画成折线图」。")
        charts = plot_3d.chart_rows(info)
        for c in charts:
            emit(jid, {"type": "artifact", "kind": "png", "name": c["file_name"],
                       "url": c["url"], "title": c["title"] or "3D 曲面"})
        tr.finish("image", f"沙箱 {provenance} · {pts['count']} 点 · {info['method_used']}"
                           f" · {len(charts)} 张")
        note = (f"已用公式沙箱算出的数据渲染 3D 曲面（代码来源：{provenance}）："
                f"网格 {surf['z']['shape'][0]}×{surf['z']['shape'][1]}，"
                f"有效点 {pts['count']} 个，插值 {info['method_used']}，"
                f"引擎 {info.get('engine_used') or 'matplotlib'}，耗时 {info['elapsed_seconds']} 秒。"
                + (f"补充：{pts['note']}。" if pts["note"] else "")
                + (f"{info['note']}。" if info.get("note") else "")
                + "数据由代码计算得到，不是来自上传的表格。")
        md = "\n\n".join(f"![{caption} · {c['title'] or '3D 曲面'}]({c['url']})" for c in charts)
        links = "　".join(f"[📥 保存{c['title'] or '原图'}]({c['url']})" for c in charts)
        return f"\n\n{md}\n\n{links}", note
    try:
        png = await run_in_threadpool(
            _formula_png, title, x_name, xs,
            [{"name": s["name"], "label": s["name"], "values": s["values"]} for s in series],
            _chart_kind_of(message))
    except Exception as exc:                    # noqa: BLE001 - 绘图库翻车也要说清是谁的错
        reason = f"{type(exc).__name__}: {str(exc).strip() or 'matplotlib 未给出原因'}"
        logger.exception("[JOB %s] 公式曲线渲染失败", jid)
        tr.fail("image", reason[:180])
        return "", f"数据算出来了但曲线没能画出来：{reason[:300]}。可下载数据自行绘图。"
    url = storage.write_artifact(jid, "chart.png", png)
    emit(jid, {"type": "artifact", "kind": "png", "name": "chart.png", "url": url, "title": title})
    csv_text = _formula_csv(x_name, xs, [{"name": s["name"], "values": s["values"]} for s in series])
    csv_url = storage.write_artifact(jid, "formula_data.csv", csv_text)
    emit(jid, {"type": "artifact", "kind": "csv", "name": "formula_data.csv", "url": csv_url,
               "title": "沙箱生成的数据"})
    script_url = _emit_local_script(jid, lambda: local_plot.formula_script(
        code=code, title=title, x_name=x_name,
        series=[{"name": s["name"], "values": s["values"]} for s in series],
        constants=sel.get("constants") or [], seed=int(formula_executor.settings_snapshot()["seed"]),
        chart_type=_chart_kind_of(message), provenance=provenance,
        note="；".join(notes)[:400],
        surface=None if not surf else {
            "x": surf["x"]["name"], "y": surf["y"]["name"], "z": surf["z"]["name"]}))
    tr.finish("image", f"沙箱 {provenance} · {len(xs)} 点 · {len(series)} 条系列")
    note = (f"已用公式沙箱算出的数据绘图（代码来源：{provenance}）："
            f"X={x_name}、系列 {'、'.join(s['name'] for s in series) or '—'}，共 {len(xs)} 个点。"
            "数据由代码计算得到，不是来自上传的表格。"
            + ("另检出二维网格，可同时渲染 3D 曲面。" if surf else ""))
    links = f"[📥 保存曲线图]({url})　[📥 下载 formula_data.csv]({csv_url})"
    if script_url:
        links += f"　[📥 本地绘图脚本]({script_url})"
    return f"\n\n![{caption}]({url})\n\n{links}", note


async def _figure_image(jid: str, uid: str, intent: dict, files: list[dict],
                        message: str, tr: StepTracker, service=None,
                        p: dict | None = None) -> tuple[str, str]:
    """层 3：真正调引擎。返回 (要追加到正文的 Markdown, 给用户的诚实说明)。

    三轨：有真实数值表 + 要 3D -> scipy 插值渲染曲面（链路 B）；
    有真实数值表 + 要 2D -> matplotlib 画精确坐标图；
    没有数据、只要示意画面 -> 本地 sd-cpp 文生图（链路 A）。绝不把示意图冒充真实数据。
    """
    action = intent.get("action")
    if action not in ("generate_image", "plot_data", "plot_surface_3d"):
        tr.skip("image", "本次不需要产图")
        return "", ""
    # 意图判定已经把「数据从哪来」定下来了：没附件但描述了可计算模型时走沙箱，
    # 绝不再让用户为了画一张本来能算出来的图去上传一个不存在的表格
    if intent.get("source") == "formula":
        return await _figure_formula(jid, uid, intent, message, tr, service, p or {})
    tr.start("image", {"plot_data": "正在用真实数据绘制坐标图",
                       "plot_surface_3d": "正在插值平滑并渲染 3D 曲面…"}
             .get(action, "AI 正在努力作画中，纯 CPU 运行约需 1~2 分钟，请耐心等待…"))
    caption = (str(intent.get("caption") or "").strip()
               or ("AI 生成的科研示意图" if action == "generate_image" else "真实数据 3D 曲面"))[:40]
    if action == "plot_surface_3d":
        table = _pick_table(files)
        if not table:
            tr.fail("image", "附件中没有可解析的数据表")
            return "", ("3D 曲面必须由真实数值插值而来，扩散模型画不出可信坐标轴。"
                        "请先上传含 X/Y/Z 三列的 CSV/XLSX 再要求「画成 3D 曲面」。")
        try:
            rows, cut = await _table_rows(table)
        except asyncio.TimeoutError:
            tr.fail("image", "数据表读取超时")
            return "", "数据表读取超时，已只给文字建议；请把数据另存为较小的 CSV/XLSX 再试。"
        except ValueError as exc:
            tr.fail("image", str(exc)[:160])
            return "", f"没能从「{table['name']}」读出数据：{exc}"
        try:
            picked = plot_3d.xyz_from_rows(rows)
            req = plot_3d.Surface3DRequest(
                x=picked["x"], y=picked["y"], z=picked["z"],
                title=(str(intent.get("caption") or "").strip()
                       or f"{table['name']} 3D 曲面")[:80],
                xlabel=picked["columns"]["x"], ylabel=picked["columns"]["y"],
                zlabel=picked["columns"]["z"])
            info = await _with_beat(tr, plot_3d.render_surface(uid, req))
        except (plot_3d.SurfaceError, asyncio.TimeoutError) as exc:
            reason = str(exc) or "数据不足以插值成曲面"
            logger.error("[JOB %s] 聊天内 3D 曲面未产出：%s", jid, reason)
            tr.fail("image", reason[:160])
            return "", f"3D 曲面未能生成：{reason}。文字建议仍然有效，可调整数据后重试。"
        # 一次渲染到底出了几张，只看 charts：聊天里也并排贴出这三张真实图，
        # 只贴第一张等于把另外两张的存在藏起来（用户会以为只生成了一张）。
        charts = plot_3d.chart_rows(info)
        for c in charts:
            emit(jid, {"type": "artifact", "kind": "png", "name": c["file_name"],
                       "url": c["url"], "title": c["title"] or "3D 曲面"})
        tr.finish("image", f"{info['method_used']} · {info['points_used']} 点 · {len(charts)} 张")
        note = (f"已用真实数值渲染 3D 曲面：{picked['note']}；实际插值方法 "
                f"{info['method_used']}（渲染引擎 {info.get('engine_used') or 'matplotlib'}），"
                f"网格 {info['grid_shape'][0]}×{info['grid_shape'][1]}，"
                f"耗时 {info['elapsed_seconds']} 秒。"
                + (f"补充说明：{info['note']}。" if info.get("note") else ""))
        md = "\n\n".join(f"![{caption} · {c['title'] or '3D 曲面'}]({c['url']})" for c in charts)
        links = "　".join(f"[📥 保存{c['title'] or '原图'}]({c['url']})" for c in charts)
        return f"\n\n{md}\n\n{links}", note
    if action == "plot_data":
        table = _pick_table(files)
        if not table:
            tr.fail("image", "附件中没有可解析的数据表")
            return "", "没有找到可解析的数据表（CSV/TSV/JSON/XLSX），已只给文字建议；请上传后重试。"
        try:
            rows, cut = await _table_rows(table)
        except asyncio.TimeoutError:
            tr.fail("image", "数据表读取超时")
            return "", "数据表读取超时，已只给文字建议；请把数据另存为较小的 CSV/XLSX 再试。"
        except ValueError as exc:
            tr.fail("image", str(exc)[:160])
            return "", f"没能从「{table['name']}」读出数据：{exc}"
        picked = _auto_cols(rows)
        if not rows or not picked:
            tr.fail("image", "数据表里没有可用的数值列")
            seen = "、".join(list(rows[0].keys())[:6]) if rows else "无"
            return "", (f"「{table['name']}」里没找到可用的数值列"
                        + ("（文件过大已截断）" if cut else "")
                        + f"。后端读到的列名是：{seen}；"
                          f"判定标准是非空格里 ≥{int(excel_tool.MIN_NUMERIC_SHARE * 100)}% 能转成数字。"
                          "若数据其实在另一张工作表，请把存放数据的那张表另存为一个文件再上传。")
        x_col, y_col = picked
        # 逐行配对再筛，避免「跳过空值」把 X/Y 拉错位画出不存在的趋势
        pairs = [(r.get(x_col), _num(r.get(y_col))) for r in rows]
        pairs = [(a, b) for a, b in pairs if b is not None]
        if len(pairs) < 2:
            tr.fail("image", "有效数值行不足 2 行")
            return "", f"「{table['name']}」的「{y_col}」列有效数值不足 2 行，无法绘图。"
        xs_raw = [a for a, _ in pairs]
        ys = [float(b) for _, b in pairs]
        xs_num = [_num(v) for v in xs_raw]
        png = await run_in_threadpool(
            _chart_png, _chart_kind_of(message), table["name"], x_col, y_col,
            xs_raw, xs_num, ys)
        url = storage.write_artifact(jid, "chart.png", png)
        emit(jid, {"type": "artifact", "kind": "png", "name": "chart.png", "url": url})
        tr.finish("image", f"{len(ys)} 个点 · 真实数据")
        note = (f"已用真实数值绘制：X={x_col}、Y={y_col}，共 {len(ys)} 个点"
                f"{'（超大文件只取前 8MB）' if cut else ''}。")
        return f"\n\n![{caption}]({url})\n\n[📥 保存到本地]({url})", note
    raw_prompt = str(intent.get("prompt") or "").strip() or (message or "").strip()
    # 意图里的 negative_prompt 必须带下去：模型按红线把「要排除的东西」写在这格，
    # 丢掉就等于让负面词回到正面，正负条件又打起来
    req = image_gen.ImageRequest(
        prompt=(raw_prompt or "scientific figure illustration")[:image_gen.MAX_PROMPT],
        negative_prompt=str(intent.get("negative_prompt") or "")[:image_gen.MAX_NEGATIVE])
    try:
        resp = await _with_beat(tr, image_gen.generate(uid, req, task_id=jid))
    except Exception as exc:
        logger.error("[JOB %s] sd-cpp 生图异常：%s: %s", jid, type(exc).__name__, exc)
        tr.fail("image", f"生图异常：{type(exc).__name__}")
        return "", f"本地生图过程中出现异常（{type(exc).__name__}），文字建议仍已给出。"
    if not resp.ok or not resp.url:
        if resp.state in ("排队中", "超时"):
            # 出图只是回答的补充，正文已经给出；这里不判死任务，只如实说明排队状态
            tr.fail("image", image_gen.QUEUE_MESSAGE[:120])
            return "", f"示意图尚未生成：{image_gen.QUEUE_MESSAGE}。文字建议不受影响。"
        tr.fail("image", resp.message[:120])
        return "", f"本地生图未完成：{resp.message}"
    emit(jid, {"type": "artifact", "kind": "png", "name": resp.url.rsplit("/", 1)[-1],
               "url": resp.url})
    tr.finish("image", f"耗时 {resp.elapsed_seconds:.0f}s")
    note = (f"图已由本地 sd-cpp 生成（耗时 {resp.elapsed_seconds:.0f} 秒）。"
            "这是按描述词画出的**示意图**，不是真实数据的精确图表。")
    return f"\n\n![{caption}]({resp.url})\n\n[📥 保存到本地]({resp.url})", note


async def _figure_diagram(jid: str, service, message: str, content: str,
                          tr: StepTracker) -> tuple[str, str]:
    """链路 B 的另一条分支：逻辑图由 Mermaid 源码 + 前端渲染，一次 sd-cpp 都不碰。

    与 _figure_image 分开写是因为两者的失败语义不同：生图失败可以「稍后看历史」，
    Mermaid 失败只能当场说明原因——它不排队，也没有第二份产物。
    """
    tr.start("image", "正在生成 Mermaid 逻辑图…")
    block, code, reason = await diagrams.force_mermaid(service, question=message, answer=content)
    if not block:
        tr.fail("image", (reason or "未能生成逻辑图")[:160])
        return "", reason
    if code:
        # 源码同时落成可下载的 .mmd：与深度研究报告同一口径，前端不用为这条链路特判
        url = storage.write_artifact(jid, "diagram.mmd", code)
        emit(jid, {"type": "artifact", "kind": "mmd", "name": "diagram.mmd", "url": url})
    tr.finish("image", "Mermaid 矢量图（不占用 CPU 生图队列）")
    return block, ""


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
    is_figure = module == "figure"
    tr = StepTracker(jid, "figure" if is_figure else "chat")

    file_ids = [x for x in (p.get("file_ids") or []) if isinstance(x, str)]
    files = [f for f in (db.get_file(x) for x in file_ids[:5])
             if f and f.get("user_id") == uid]
    excerpt, notes, names = await _attach_block(uid, file_ids, message, 1400, tr)

    user_text = message + (f"\n\n{excerpt}" if excerpt else "")
    system = build_system_prompt(module, uid)
    intent: dict = {}
    if is_figure:
        # 层 2：先拿到动作对象，再由后端决定要不要调本地引擎
        intent = await _figure_intent(jid, service, message,
                                      any(str(f.get("ext") or "").lower() in _TABLE_EXT
                                          for f in files), tr)
        if intent["action"] == "generate_image":
            system += ("\n\n后端本轮已判定为「需要示意图」，将由系统调用本地 sd-cpp 出图。"
                       "你的正文只写：这张图要表达什么、建议的图型与版式、以及它是示意图而非"
                       "真实数据图这一事实；不得输出任何绘图代码。")
        elif intent["action"] == "diagram":
            system += ("\n\n后端本轮已判定为「逻辑结构图」，将由系统输出 Mermaid 源码并在页面渲染成"
                       "矢量流程图，不会调用文生图引擎。你的正文只写：这张图表达的链路与各节点含义、"
                       "读图要点；不得自己输出 mermaid 或任何绘图代码。")
        elif intent["action"] == "plot_data":
            system += ("\n\n后端本轮已判定为「用真实数据绘图」，将由系统"
                       + ("按你描述里的公式生成 numpy 代码、在受限沙箱里算出数据再画坐标图"
                          if intent.get("source") == "formula" else "读取 CSV 用真实数值画坐标图")
                       + "。你的正文只写：坐标轴与图型建议、读图要点；不得输出任何绘图代码。")
        elif intent["action"] == "plot_surface_3d":
            system += ("\n\n后端本轮已判定为「渲染 3D 曲面」，将由系统"
                       + ("按你描述里的模型生成 numpy 代码、在受限沙箱里算出二维网格，"
                          "再用 scipy 插值 + matplotlib 渲染出平滑曲面 PNG"
                          if intent.get("source") == "formula"
                          else "读取数值表用 scipy 插值、matplotlib 渲染出平滑曲面 PNG")
                       + "。你的正文只写：该曲面的坐标轴含义、"
                       "插值方法选择（cubic/linear/nearest）与读图要点、边界外是外推这一限制；"
                       "不得输出任何 Python/matplotlib 代码，也不要让用户自己去画。")
        else:
            system += "\n\n本轮判定为「仅需文字建议」，不要声称已经生成图片，也不得输出绘图代码。"
    messages = [{"role": "system", "content": system}]
    messages += history
    messages.append({"role": "user", "content": user_text})
    shown = message + (f"\n\n📎 已按问题检索附件片段：{'、'.join(names)}" if names else "")
    db.add_message(cid, "user", shown)
    emit(jid, {"type": "meta", "conversation_id": cid})
    for n in notes:
        emit(jid, {"type": "notice", "message": n})

    tr.start("reason")
    # 对话不设输出上限（长回答是正常需求），只设总时长红线；结构化技能才用 MAX_TOKENS_*
    content, reasoning, model, status = await _stream_llm(
        jid, service, "chat", messages, level, override,
        collect_reasoning=bool(prefs.get("show_process", True)), tr=tr,
        deadline=_node_budget("reason", 300.0))
    tr.finish("reason", f"{len(content)} 字")
    if is_figure and content and not db.cancel_requested(jid):
        # 层 3：正文先流式给用户看，随后由后端亲自产图（纯 CPU 慢，放在最后不阻塞阅读）
        if intent.get("action") == "diagram":
            block, note = await _figure_diagram(jid, service, message, content, tr)
        else:
            # 出图阶段是「回答之外的加分项」：它翻车不能把已经流式完的正文一起拖死。
            # 兜住之后把原始异常名与文本如实说出去——一条没有原因的失败比报错更难查。
            try:
                block, note = await _figure_image(jid, uid, intent, files, message, tr,
                                                  service=service, p=p)
            except Exception as exc:            # noqa: BLE001 - 只兜出图，不兜控制流
                logger.exception("[JOB %s] 绘图阶段异常", jid)
                tr.fail("image", f"{type(exc).__name__}: {str(exc)[:120]}")
                block, note = "", (f"绘图阶段出错：{type(exc).__name__}: {str(exc).strip()[:300]}"
                                   "。文字建议不受影响；可换一种描述或上传数值表后重试。")
        if block:
            content += block
            emit(jid, {"type": "content", "delta": block})
        if note:
            emit(jid, {"type": "notice", "message": note})
            content += f"\n\n{note}"
    elif content and not db.cancel_requested(jid):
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
            meta = await _await_thread(storage.index_file, f, True,
                                       node="index", default=120)
        except asyncio.TimeoutError as exc:
            tr.fail("index", str(exc))
            raise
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
        picked = await _await_thread(storage.retrieve, f, query, 2600,
                                     node="retrieve", default=45)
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
        raise ValueError("文献文本过短（<40 字），无法导读；请上传文字版 PDF 或粘贴全文")
    tr.skip("index", "使用粘贴文本")
    tr.start("retrieve")
    picked = await _await_thread(
        storage.select_from_text, text, (p.get("question") or "研究背景 方法 结果 结论"), 2600,
        node="retrieve", default=45)
    tr.finish("retrieve", f"取用 {len(picked)} 段")
    return "用户粘贴的文献原文（按相关性节选）：\n\n" + "\n\n".join(
        f"〔片段 {i + 1}〕\n{c['text']}" for i, c in enumerate(picked))


async def run_doc(jid: str, p: dict, service, kind: str) -> None:
    uid = db.get_job(jid)["user_id"]
    # 深挖档走另一张步骤表（不补 JSON、不配图），但 job.kind 仍是 inspiration，
    # 前端的任务恢复与徽标才不会裂成两套。
    drill = isinstance(p.get("drill"), dict) and bool(p.get("drill"))
    plan = (DRILL_PLAN.get(kind) or STEP_PLANS.get(kind)) if drill else None
    tr = StepTracker(jid, kind, plan=plan)
    if kind == "lit-guide":
        context = await _lit_context(jid, uid, p, tr)
        question = (p.get("question") or "").strip()
        user = context + (f"\n\n请重点回答：{question}" if question else "")
        # 这条分支自己拼 user，不经过下面的 else，所以 system 必须在这里赋值，
        # 否则统一构造 messages 时会抛 UnboundLocalError。
        system = SKILL_SYSTEM[kind]
        task = "reason"
    else:
        topic = (p.get("topic") or "").strip()
        track = p.get("track") or None
        if drill and kind in SKILL_DRILL:
            d = p["drill"]
            # 只取评审需要的三样，别把整张卡片（含 odds）灌进去诱导模型复读
            lines = [f"母学科：{str(d.get('discipline') or '').strip()}",
                     f"选题卖点：{str(d.get('hook') or '').strip()}"]
            for key, label in (("motivation", "动机"), ("method", "方法骨架"),
                               ("validation", "验证方式"), ("risk", "风险")):
                v = str(d.get(key) or "").strip()
                if v:
                    lines.append(f"{label}：{v}")
            ask = (p.get("extra") or "").strip()
            user = "\n".join(lines) + (f"\n\n用户补充：{ask}" if ask else "")
            system = SKILL_DRILL[kind]
        elif isinstance(track, dict) and track.get("ids"):
            # 知识前沿「AI 实时追踪」：素材从库里已抓到的 arXiv 条目取，前端只传编号。
            # 摘要因此在服务端落地，客户端改不动，模型也就没有凭记忆编论文的空间。
            from . import arxiv as arxiv_mod
            recs = db.arxiv_by_ids([str(i) for i in track["ids"]][:8])
            if not recs:
                raise ValueError("追踪失败：这些条目还没入库，请先点「抓取最新」再让 AI 解读")
            cat = str(track.get("cat") or recs[0].get("cat") or "")
            user = ("下列是 arXiv 接口返回的真实条目，请只依据它们撰写本期目次解读：\n\n"
                    + arxiv_mod.digest_payload(cat, recs, len(recs))
                    + (f"\n\n补充要求：{topic}" if topic else ""))
            system = SKILL_TRACK[kind]
        else:
            if not topic:
                raise ValueError("请先输入主题/方向")
            extra = (p.get("extra") or "").strip()
            user = topic + (f"\n补充要求：{extra}" if extra else "")
            system = SKILL_SYSTEM[kind]
        if not user.strip():
            raise ValueError("请先输入主题/方向")
        # 三个主题型模块（知识前沿/美食/灵感）与 Agent 对话共用同一条附件通道：
        # 前端传 id，服务端自己抽相关片段，正文永不出服务端，客户端也就改不动依据。
        file_ids = [x for x in (p.get("file_ids") or []) if isinstance(x, str)][:5]
        if file_ids:
            query = " ".join(x for x in (topic, (p.get("extra") or "").strip()) if x)[:200] \
                or "研究背景 方法 数据 结果 结论"
            excerpt, notes, names = await _attach_block(uid, file_ids, query, 2000, tr)
            for n in notes:
                emit(jid, {"type": "notice", "message": n})
            if excerpt:
                user = user + "\n\n" + excerpt
                system += ("\n\n上面是用户上传文档中与本次主题相关的摘录（节选，非全文）。"
                           "凡涉及其中的数据、条件、店名、结论，一律以摘录为准；"
                           "摘录未提供的写「附件未提供」，不得用记忆补。")
            else:
                emit(jid, {"type": "notice",
                           "message": "所选附件没有抽出可引用正文（扫描件或后端不支持的格式），"
                                      "本次回答不含文档依据。"})
        task = "reason"
    level = p.get("level", "deep")
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": user}]
    tr.start("reason")
    content, reasoning, model, status = await _stream_llm(
        jid, service, task, messages, level, p.get("model_override"), tr=tr,
        deadline=_node_budget("reason", 300.0))
    tr.finish("reason", f"{len(content)} 字")
    if db.cancel_requested(jid):
        tr.close()
        return
    if not content:
        tr.fail("reason", "模型未返回内容")
        raise ValueError("模型未返回内容")

    # 深挖档要的是能直接照着做的实验设计：补成 JSON 会把正文拆成字段，配图更是挤占窄栏
    spec = None if drill else STRUCTURED.get(kind)
    if spec:
        key, schema, extract = spec
        tr.start("format")
        if _fence_obj(content, spec[0]) is None:
            emit(jid, {"type": "notice",
                       "message": "模型未输出结构化列表，正在用格式化模型按 schema 补全 JSON"})
            fmt_budget = _node_budget("format", 90.0)
            try:
                res = await asyncio.wait_for(service.chat(
                    "format",
                    [{"role": "system", "content": extract},
                     {"role": "user", "content": content[:8000]}],
                    schema=schema, level="instant",
                    num_predict=_settings.max_tokens_summary if _settings else None,
                    timeout=fmt_budget), timeout=fmt_budget + 15)
            except asyncio.TimeoutError:
                tr.fail("format", f"结构化补全超过 {int(fmt_budget)} 秒未返回")
                raise asyncio.TimeoutError(
                    f"结构化补全超时（超过 {int(fmt_budget)} 秒），"
                    "多为模型排队，请稍后重试或改用「轻量模型」")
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
        fname = f"{kind}-drill.md" if drill else f"{kind}.md"
        url = storage.write_artifact(jid, fname, content)
        emit(jid, {"type": "artifact", "kind": "md", "name": fname, "url": url})
        tr.finish("export", fname)
    tr.close(terminal=True)
    emit(jid, {"type": "done", "model": model, "status": status})


# ---------------------------------------------------------------- 文献 → 组会 PPT

PPT_NAME = "group-meeting-deck.pptx"        # storage.SAFE_NAME 只收 ASCII，中文名走 title 字段
PPT_TITLE = "组会汇报.pptx"


async def run_ppt(jid: str, p: dict, service) -> None:
    """文献转组会 PPT 的编排：检索证据 → 提炼结构 → 编排大纲 → python-pptx 渲染 → 归档。

    和 run_doc 一样，正文不出服务端：证据由 storage 按小节检索得到，大模型只看节选，
    数值还要回查节选（dataflow.numeric_audit）。任何一环拿不到结果都降级继续，
    但**渲染失败必须让任务失败**——这份 .pptx 是本链路唯一交付物，静默交空文件更糟。
    """
    uid = db.get_job(jid)["user_id"]
    tr = StepTracker(jid, "ppt")

    def say(msg: str) -> None:
        emit(jid, {"type": "notice", "message": msg})

    async def _wait(fn, *args, **kw):
        return await run_in_threadpool(fn, *args, **kw)

    async def _bounded(coro, node: str, default: float):
        budget = _node_budget(node, default)
        try:
            return await asyncio.wait_for(coro, timeout=budget)
        except asyncio.TimeoutError as exc:
            logger.error("[NODE %s] PPT 链路超过 %.0fs 未返回", node, budget)
            raise asyncio.TimeoutError(
                f"{node} 环节超过 {int(budget)} 秒未返回，任务已中止。"
                "多为文献过长或模型排队：请缩短文献、改用轻量模型或稍后重试。") from exc

    file_id = str(p.get("file_id") or "").strip()
    paste = str(p.get("text") or "").strip()
    level = p.get("level") or "standard"
    if level not in LEVELS:
        level = "standard"
    llm_kwargs = {"service": service, "level": level,
                  "model_override": p.get("model_override"), "on_notice": say}

    tr.start("gather")
    bundle = None
    if file_id:
        f = db.get_file(file_id)
        if not f or f["user_id"] != uid:
            tr.fail("gather", "文件不存在或不属于当前账号")
            raise ValueError("文献不存在或已被删除，请重新选择文件")
        bundle = await _bounded(dataflow.gather_paper_evidence(file_id, uid=uid, wait_thread=_wait),
                                "gather", 150.0)
        tr.finish("gather", f"共 {bundle['provenance']['pages']} 页 / "
                            f"{bundle['provenance']['chunks']} 段，节选 "
                            f"{bundle['provenance']['evidence_chars']} 字")
    elif paste:
        tr.finish("gather", f"使用粘贴正文 {len(paste)} 字")
    else:
        tr.fail("gather", "既没有文献库文件，也没有粘贴正文")
        raise ValueError("请先在文献库选择一份文件（或粘贴文献全文），再生成组会 PPT")
    if db.cancel_requested(jid):
        tr.close()
        return

    tr.start("structure")
    if bundle is not None:
        structure = await _bounded(dataflow.structure_from_evidence(
            bundle, timeout=_node_budget("structure", 200.0), **llm_kwargs), "structure", 240.0)
    else:
        structure = await _bounded(dataflow.extract_structure_from_text(
            paste, name="粘贴正文", timeout=_node_budget("structure", 200.0), **llm_kwargs),
            "structure", 240.0)
    tr.finish("structure",
              f"{'大模型归纳' if structure.get('extracted_by') == 'llm' else '原文逐句节录'} · "
              f"{len(structure.get('methods') or [])} 条方法 / "
              f"{len(structure.get('results') or [])} 条结果")
    if db.cancel_requested(jid):
        tr.close()
        return

    tr.start("outline")
    outline = await _bounded(ppt_generator.generate_ppt_outline(
        structure, timeout=_node_budget("outline", 240.0), **llm_kwargs), "outline", 280.0)
    tr.finish("outline", f"{len(outline)} 页（封面 / 目录 / 正文 / 结尾）")
    if db.cancel_requested(jid):
        tr.close()
        return

    tr.start("render")
    target = storage.artifact_path(jid, PPT_NAME)
    try:
        built = await _bounded(
            asyncio.to_thread(ppt_generator.build_pptx_from_outline, outline, str(target),
                              meta={"title": structure.get("title") or "",
                                    "authors": "、".join(structure.get("authors") or [])}),
            "render", 90.0)
    except ValueError as exc:
        tr.fail("render", str(exc))
        raise
    tr.finish("render", f"{built['pages']} 页 · {built['bytes']} 字节 · 自检通过")
    for w in (built.get("warnings") or [])[:2]:
        say(f"版式提示：{w}")

    tr.start("export")
    url = f"/api/artifacts/{jid}/{PPT_NAME}"
    emit(jid, {"type": "artifact", "kind": "pptx", "name": PPT_NAME, "url": url,
               "title": PPT_TITLE})
    tr.finish("export", PPT_TITLE)

    gaps = sum(1 for pg in outline for b in pg.get("bullet_points") or []
               if "原文未提及" in str(b.get("text", "")))
    notes = [f"已生成 {built['pages']} 页组会汇报 PPT（16:9，含封面、自动目录、"
             f"分节过渡页与每页备注讲稿）。"]
    notes.append(f"论文结构来源：{'大模型按原文节选归纳' if structure.get('extracted_by') == 'llm' else '服务端按原文逐句节录（未使用模型归纳）'}。")
    if structure.get("suspect_numbers"):
        notes.append(f"有 {structure['suspect_numbers']} 处数值在节选里查无实据，已在要点后就地标注，汇报前请核对原文。")
    if gaps:
        notes.append(f"{gaps} 处写着「原文未提及」——那只表示本次节选没覆盖到，不代表论文没写。")
    notes.append("所有要点均取自文献原文节选，未引入外部知识；文件可直接在 PowerPoint / WPS 中编辑。")
    summary = "\n".join(notes)
    emit(jid, {"type": "content", "delta": summary})
    db.set_job_result(jid, {
        "task_id": jid, "status": "done", "file_id": file_id,
        "file_name": structure.get("file_name") or "",
        "ppt_url": url, "ppt_name": PPT_TITLE, "pages": built["pages"],
        "bytes": built["bytes"], "extracted_by": structure.get("extracted_by"),
        "llm_status": structure.get("llm_status") or "",
        "suspect_numbers": structure.get("suspect_numbers") or 0,
        "verify": built.get("verify") or {},
    })
    tr.close(terminal=True)
    emit(jid, {"type": "done", "model": f"ppt/{structure.get('extracted_by', 'rules')}",
               "status": structure.get("llm_status") or "ok", "ppt_url": url})


def _num(v: str) -> float | None:
    """单元格 → float，收不了返回 None。判据与 3D 曲面、数据编排共用 `excel_tool.to_number`：
    千分位、全角数字、`290 K` 这类单位尾巴都算数——各处各写一套 float() 迟早漂，
    漂出来的症状是「同一个文件折线图能画、3D 说没有数值列」。
    """
    return excel_tool.to_number(v)


_FONT_STACK: list[str] | None = None

# 与服务端唯一的两套出图实现共用一份配色：网页上的曲线和本机脚本画出来的必须同色，
# 两处各写各的迟早漂成不同颜色（local_plot._PALETTE 就是它）。
_PALETTE = ["#3b82f6", "#2e7d5b", "#b85c79", "#2a9d8f", "#b45309", "#6b7280"]


def _png_font_stack() -> list[str]:
    """只写 matplotlib 真能解析到的字体名。

    原先直接把 ["Noto Sans CJK SC", "DejaVu Sans"] 塞进 rcParams：本机没有 Noto，
    每画一张图就刷几十行 findfont 警告，日志里根本看不清发生了什么。探测结果交给
    pdf_report.cjk_font()——容器里是 Noto，Windows 上是微软雅黑。
    """
    global _FONT_STACK
    if _FONT_STACK is not None:
        return _FONT_STACK
    from matplotlib.font_manager import fontManager

    from .pdf_report import cjk_font
    probed, _ = cjk_font()
    have = {f.name for f in fontManager.ttflist}
    wanted = [n for n in ([probed] if probed else [])
              + ["Noto Sans CJK SC", "Source Han Sans SC", "Microsoft YaHei", "SimHei"] if n in have]
    _FONT_STACK = list(dict.fromkeys(wanted)) + ["DejaVu Sans"]
    return _FONT_STACK


def _chart_png(kind: str, title: str, x_col: str, y_col: str,
               xs_raw: list[str], xs_num: list[float | None], ys: list[float]) -> bytes:
    """唯一的真实数据绘图实现：/api/jobs(chart) 与科研绘图的 plot_data 共用同一套坐标逻辑。"""
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams["font.family"] = _png_font_stack()
    plt.rcParams["axes.unicode_minus"] = False
    palette = _PALETTE
    fig, ax = plt.subplots(figsize=(7, 4.5), dpi=150)
    if kind == "pie":
        ax.pie(ys, labels=xs_raw, autopct="%1.1f%%",
               colors=palette[:len(ys)], wedgeprops={"linewidth": 1, "edgecolor": "white"})
        ax.set_title(title)
    else:
        numeric_x = all(v is not None for v in xs_num)
        xs = xs_num if numeric_x else list(range(len(ys)))
        if kind == "line":
            ax.plot(xs, ys, marker="o", ms=4, lw=1.6, color=palette[0])
        elif kind == "bar":
            ax.bar([str(v) for v in xs_raw], ys, color=palette[1], width=0.62)
        else:
            ax.scatter(xs, ys, s=28, color=palette[2], alpha=0.85)
        if not numeric_x and kind != "bar":
            # 横轴是文本/日期时，位置只能用序号；不把真实标签贴回去，读者看到的就是一串 0.0/0.5/1.0
            ax.set_xticks(list(range(len(ys))))
            ax.set_xticklabels([str(v) for v in xs_raw], rotation=30, ha="right", fontsize=8)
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


# 名字里带这些词的系列按「模拟实验点」画（只画散点不连线）：爱因斯坦模型这种
# 「理论曲线 + 3% 噪声测量值」的图，把实验值也连成线就是在暗示它是一条确定的函数。
_EXP_HINTS = ("exp", "sim", "meas", "sample", "noise", "obs", "data",
              "实验", "测量", "模拟", "采样", "观测")


def _is_experimental(name: str) -> bool:
    low = str(name or "").lower()
    return any(h in low for h in _EXP_HINTS)


def _formula_png(title: str, x_name: str, xs: list[float | None],
                 series: list[dict], kind: str = "line") -> bytes:
    """公式链路的真实出图：一条横轴 + 多条系列，理论走曲线、带噪声的按散点。

    与 _chart_png 同源（同一套配色/尺寸/字体栈），差别只在多系列与图例：
    公式生成的数据天然是「理论 + 模拟测量」两三条曲线，单系列实现画不下。
    缺失值（0 除、溢出）转成 NaN 让 matplotlib 自己断线，不按 0 补——补零会把曲线
    拽出一个假的尖峰。
    """
    import numpy as np
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    plt.rcParams["font.family"] = _png_font_stack()
    plt.rcParams["axes.unicode_minus"] = False
    fig, ax = plt.subplots(figsize=(7, 4.5), dpi=150)
    xs_arr = np.array([np.nan if v is None else float(v) for v in xs], dtype=float)
    numeric_x = bool(np.isfinite(xs_arr).any())
    for i, s in enumerate(series):
        color = _PALETTE[i % len(_PALETTE)]
        ys = np.array([np.nan if v is None else float(v) for v in s["values"]], dtype=float)
        label = str(s.get("label") or s.get("name") or f"系列{i + 1}")
        if kind == "bar":
            ax.bar(np.arange(len(ys)) + i * 0.8 / max(1, len(series)), ys, width=0.8 / max(1, len(series)),
                   color=color, label=label)
        elif _is_experimental(label):
            ax.scatter(xs_arr if numeric_x else np.arange(len(ys)), ys, s=26, color=color,
                       alpha=0.85, label=label, zorder=3)
        else:
            ax.plot(xs_arr if numeric_x else np.arange(len(ys)), ys, marker="o", ms=3.2,
                    lw=1.7, color=color, label=label)
    if not numeric_x:
        ax.set_xlabel("点序号")
    else:
        ax.set_xlabel(x_name)
    ax.set_title(title)
    ax.spines[["top", "right"]].set_visible(False)
    ax.grid(alpha=0.3, lw=0.6)
    if len(series) > 1:
        ax.legend(fontsize=8, frameon=False, ncol=min(2, len(series)))
    elif series:
        ax.set_ylabel(str(series[0].get("label") or series[0].get("name") or ""))
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png")
    plt.close(fig)
    return buf.getvalue()


def _formula_csv(x_name: str, xs: list[float | None], series: list[dict]) -> str:
    """把沙箱算出来的表写成 CSV：pandas / Origin / Excel 都能直接打开。

    第一列是横轴，其余按系列顺序；缺失写成空单元格而不是 0（与 PNG 的断线口径一致）。
    用到的常数不进 CSV——CSV 没有元数据位，加注释行会让 pandas 多出半行 NaN，
    它们写在本机绘图脚本与步骤摘要里。
    """
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    names = [x_name] + [str(s.get("name") or f"series_{i + 1}") for i, s in enumerate(series)]
    w.writerow(names)
    for i in range(len(xs)):
        row = ["" if xs[i] is None else repr(float(xs[i]))]
        for s in series:
            vals = s["values"]
            v = vals[i] if i < len(vals) else None
            row.append("" if v is None else repr(float(v)))
        w.writerow(row)
    return buf.getvalue()


async def run_image(jid: str, p: dict, service) -> None:
    """问题 A 层 3：文生图走任务队列，返回 task_id 对接折叠进度面板。

    出图实现仍然只有 image_gen.generate() 这一份——排队、Host/Origin 伪造头、
    落盘、记历史都在里面，这里只负责把它挂到 jobs 的生命周期上。
    """
    uid = db.get_job(jid)["user_id"]
    prompt = str(p.get("prompt") or "").strip()
    if len(prompt) < 2:
        raise ValueError("请先填写画面描述（至少 2 个字）")
    tr = StepTracker(jid, "image")
    if db.cancel_requested(jid):
        tr.close()
        return
    tr.start("image", "AI 正在努力作画中，纯 CPU 运行约需 1~2 分钟，请耐心等待…")
    # 尺寸与步长由 image_gen 统一收口成 CPU 红线（256×256 / 10 步），这里不传也不允许覆写；
    # 负面词上限跟 image_gen 用同一个常量，别在前端与后端各留一张表
    req = image_gen.ImageRequest(
        prompt=prompt[:image_gen.MAX_PROMPT],
        negative_prompt=str(p.get("negative_prompt") or "")[:image_gen.MAX_NEGATIVE])
    resp = await _with_beat(tr, image_gen.generate(uid, req, task_id=jid))
    if db.cancel_requested(jid):
        tr.close()
        return
    if not resp.ok or not resp.url:
        tr.fail("image", resp.message[:120])
        if resp.state in ("排队中", "超时"):
            raise QueuedTimeout(resp.message or image_gen.QUEUE_MESSAGE)
        raise ValueError(resp.message)
    emit(jid, {"type": "artifact", "kind": "png", "name": resp.url.rsplit("/", 1)[-1],
               "url": resp.url})
    tr.finish("image", "耗时 " + format(resp.elapsed_seconds, ".0f") + "s")
    tr.close(terminal=True)
    emit(jid, {"type": "done", "model": "sd-cpp", "status": "ok", "url": resp.url,
               "elapsed_seconds": resp.elapsed_seconds})


def _surface_rows(text: str) -> list[dict]:
    """把粘贴的表格文本切成 [{列名: 值}]：自动嗅探分隔符，首行非全数值就当表头。

    只认 CSV/TSV 这类二维文本，Excel 二进制不在这里处理（那是文件解析层的事）。
    """
    lines = [ln for ln in (text or "").replace("\r\n", "\n").split("\n") if ln.strip()]
    if not lines:
        raise plot_3d.SurfaceError("没有可解析的数据行")
    head = lines[0]
    delim = ","
    for cand in ("\t", ";", "|"):
        if head.count(cand) > head.count(delim):
            delim = cand
    if delim == "," and head.count("\t") >= 2:      # 制表符分隔最常见，优先于逗号
        delim = "\t"

    def split(line: str) -> list[str]:
        try:
            return [c.strip() for c in next(csv.reader([line], delimiter=delim), [])]
        except Exception:
            return [c.strip() for c in line.split(delim)]

    cells = split(head)

    def is_num(s: str) -> bool:
        # 用同一个宽松口径：首行写成 1,200 这类千分位时，严格 float() 会把数据当成表头，
        # 列名就成了「1,200」，整张表还少一行数据。
        return _num(s) is not None

    if len(cells) >= 3 and all(is_num(c) for c in cells):
        header = [f"列{i + 1}" for i in range(len(cells))]
        body = lines
    else:
        header = cells
        body = lines[1:]
    if len(header) < 3:
        raise plot_3d.SurfaceError(f"数据只有 {len(header)} 列（{', '.join(header) or '空'}），"
                                   f"3D 曲面至少需要 X/Y/Z 三列")
    rows = []
    for line in body:
        vals = split(line)
        if not vals:
            continue
        vals = (vals + [""] * len(header))[:len(header)]
        rows.append(dict(zip(header, vals)))
    if not rows:
        raise plot_3d.SurfaceError("只有表头没有数据行，请在表头下面粘贴数值")
    return rows


def _surface_common(p: dict) -> dict:
    """渲染档位（插值方法、网格密度、视图、配色、矢量导出）从 payload 归一化成一组 kwargs。

    数据表和公式两条来源共用它：否则「同样是画曲面，读表的能选 cubic、算出来的只能吃默认档」
    这种差异迟早漂出来。
    """
    method = str(p.get("method") or "cubic").strip().lower()
    if method not in ("cubic", "linear", "nearest"):
        method = "cubic"
    try:
        grid = int(p.get("grid_resolution") or plot_3d.DEFAULT_GRID)
    except (TypeError, ValueError):
        grid = plot_3d.DEFAULT_GRID
    try:
        elev = float(p.get("view_elev", 28.0))
        azim = float(p.get("view_azim", -60.0))
    except (TypeError, ValueError):
        elev, azim = 28.0, -60.0
    return dict(method=method, grid_resolution=grid,
                title=str(p.get("title") or "")[:80],
                xlabel=str(p.get("xlabel") or "X")[:40],
                ylabel=str(p.get("ylabel") or "Y")[:40],
                zlabel=str(p.get("zlabel") or "Z")[:40],
                cmap=str(p.get("cmap") or "viridis")[:40],
                view_elev=max(-90.0, min(90.0, elev)),
                view_azim=max(-360.0, min(360.0, azim)),
                # 三联图与矢量导出：非法值在归一化时就丢掉，不跟用户计较拼写（主图必须出）
                views=plot_3d._norm_views(p.get("views")),
                exports=plot_3d._norm_exports(p.get("exports")))


def _has_surface_input(p: dict) -> bool:
    """payload 里是否已经带了能直接当成曲面的数据（表 / 粘贴文本 / 点列 / 三列数组）。"""
    if p.get("file_id") or str(p.get("text") or "").strip():
        return True
    if isinstance(p.get("points"), list) and p["points"]:
        return True
    return all(isinstance(p.get(k), list) and p.get(k) for k in ("x", "y", "z"))


async def _surface_request_from_formula(jid: str, p: dict, service,
                                        tr: StepTracker) -> tuple[plot_3d.Surface3DRequest, str, dict]:
    """没有数据时的 3D 通道：模型写码 → 沙箱算出 Z=f(X,Y) → 交给同一个渲染入口。

    返回与 `_surface_request` 完全同形的三元组，所以 run_surface3d 的渲染、组图、矢量导出、
    本机脚本这段逻辑一行都不用分叉——两条数据来源在真正画图之前就已经合成一条。
    """
    text = str(p.get("formula") or p.get("message") or p.get("query") or "").strip()[:2000]
    code, provenance = await _formula_code(jid, p, service, text, tr)
    res = await _with_beat(tr, formula_executor.execute_formula_code(code))
    if not res.get("ok"):
        # 与另两条通道同一句分类说明：沙箱自身出错时别把责任写成「你的公式不对」
        raise ValueError(_formula_failure_note(res))
    sel = formula_executor.pick_series(res)
    surf = sel.get("surface")
    if not surf:
        formula_executor.series_rows(sel)
        raise ValueError("这个模型只有一个自变量，算出来的是曲线而不是 X/Y/Z 网格，画不成曲面。"
                         "请给出含两个自变量的模型（如 Cv(T, θ)），或改用折线图。")
    pts = formula_executor.surface_points(surf)
    if pts["count"] < 4:
        raise ValueError(f"沙箱算出的网格只有 {pts['count']} 个有限点"
                         + (f"（{pts['note']}）" if pts["note"] else "") + "，渲染不出可信曲面。")
    common = _surface_common(p)
    # 前端没指定轴名时用模型自己的变量名：标 "X/Y/Z" 的曲面图等于把物理量丢了
    for axis in ("x", "y", "z"):
        if not str(p.get(axis + "label") or "").strip():
            common[axis + "label"] = pts["labels"][axis][:40]
    cols = {"x": pts["labels"]["x"], "y": pts["labels"]["y"], "z": pts["labels"]["z"]}
    return (plot_3d.Surface3DRequest(x=pts["x"], y=pts["y"], z=pts["z"], **common),
            f"数据源：公式沙箱（{provenance}）算出的 "
            f"{surf['z']['shape'][0]}×{surf['z']['shape'][1]} 网格 · {pts['count']} 个有限点", cols)


def _surface_request(p: dict) -> tuple[plot_3d.Surface3DRequest, str, dict]:
    """把三种入参形态（file_id / text / x,y,z 数组）统一成 Surface3DRequest。

    渲染层只认一个数据结构，接口、聊天、技能页才能共用同一套护栏与同一张图。
    第三个返回值是**真实列名**：xlabel 可能是前端缺省出来的 "X"，本地脚本要读用户自己的
    CSV，就必须知道当初到底是哪三列被挑中（自动选列时用户根本没见过列名）。
    """
    common = _surface_common(p)

    def lists_from_rows(rows: list[dict], note_prefix: str) -> tuple[list, str]:
        picked = plot_3d.xyz_from_rows(rows, str(p.get("x_col") or ""),
                                       str(p.get("y_col") or ""),
                                       str(p.get("z_col") or ""))
        return picked, f"{note_prefix}，{picked['note']}"

    if p.get("file_id"):
        f = db.get_file(str(p["file_id"]))
        if not f:
            raise plot_3d.SurfaceError("未找到数据文件，请重新上传 CSV/XLSX")
        if str(f["ext"]).lower() not in _TABLE_EXT:
            raise plot_3d.SurfaceError(f"「{f['name']}」不是可解析的表格；"
                                       "3D 曲面支持 CSV/TSV/JSON/XLSX，其它格式请先另存为其中之一")
        rows, cut = storage.table_rows(str(f["path"]), f["ext"])
        picked, note = lists_from_rows(rows, f"数据源：{f['name']} · {str(f['ext']).upper()}"
                                       + ("（超大文件已截断）" if cut else ""))
        return plot_3d.Surface3DRequest(x=picked["x"], y=picked["y"], z=picked["z"],
                                        **common), f"{note} · {picked['rows']} 行", \
            dict(picked.get("columns") or {})

    if p.get("text"):
        rows = _surface_rows(str(p["text"]))
        picked, note = lists_from_rows(rows, "数据源：粘贴的表格")
        return plot_3d.Surface3DRequest(x=picked["x"], y=picked["y"], z=picked["z"],
                                        **common), f"{note} · {picked['rows']} 行", \
            dict(picked.get("columns") or {})

    pts = p.get("points")
    if isinstance(pts, list) and pts:
        xs: list[float] = []
        ys: list[float] = []
        zs: list[float] = []
        for i, row in enumerate(pts[:plot_3d.MAX_POINTS + 1], 1):
            if isinstance(row, dict):
                vals = [row.get("x"), row.get("y"), row.get("z")]
            elif isinstance(row, (list, tuple)):
                vals = list(row[:3]) + [None] * max(0, 3 - len(row))
            else:
                vals = [None, None, None]
            num = [_num(v) for v in vals]
            if any(v is None for v in num):
                raise plot_3d.SurfaceError(f"第 {i} 个点不是三个数值：{vals}")
            xs.append(float(num[0]))
            ys.append(float(num[1]))
            zs.append(float(num[2]))
        return plot_3d.Surface3DRequest(x=xs, y=ys, z=zs, **common), \
            f"数据源：{len(xs)} 个 (x,y,z) 点", {}

    raw = {"x": p.get("x"), "y": p.get("y"), "z": p.get("z")}
    if all(isinstance(v, list) and v for v in raw.values()):
        out = {}
        for axis, arr in raw.items():
            nums = [_num(v) for v in arr]
            if any(v is None for v in nums):
                raise plot_3d.SurfaceError(f"{axis.upper()} 数组里含非数值元素")
            out[axis] = [float(v) for v in nums]
        return plot_3d.Surface3DRequest(x=out["x"], y=out["y"], z=out["z"], **common), \
            f"数据源：前端传入的 {len(out['z'])} 个点", {}

    raise plot_3d.SurfaceError("没有收到数据：请上传 CSV、粘贴表格文本、直接提供 x/y/z 三列数值，"
                               "或者写清 Z=f(X,Y) 的公式/模型交给沙箱计算")


async def run_surface3d(jid: str, p: dict, service) -> None:
    """模块十二链路 B 的任务化入口：离散点 -> scipy 插值 -> matplotlib 3D 曲面。

    为什么秒级任务也要走 jobs：折叠面板、取消、断线恢复、看门狗全部自动生效，
    而且渲染排队可能远超 90 秒（并发闸门只有 2），同步 await 会把前端连接占死。
    任何异常都必须落 error/timeout 终态，绝不允许永远 running。
    """
    uid = db.get_job(jid)["user_id"]
    tr = StepTracker(jid, "surface3d")
    tr.start("load")
    try:
        if _has_surface_input(p):
            req, src_note, src_cols = _surface_request(p)
        elif str(p.get("formula") or p.get("message") or p.get("query") or "").strip():
            # 只给了模型没给表：先让沙箱把网格算出来，而不是回一句「请先上传数据文件」
            req, src_note, src_cols = await _surface_request_from_formula(jid, p, service, tr)
        else:
            raise plot_3d.SurfaceError("既没有数据表，也没有可计算的公式/模型："
                                       "请上传 CSV、粘贴表格文本、给出 x/y/z 三列，"
                                       "或用一句话写清 Z=f(X,Y)（例如「Cv 随温度 T 与特征温度 θ 变化」）")
    except (plot_3d.SurfaceError, formula_executor.FormulaError, ValueError) as exc:
        # 公式那条路还会抛 FormulaError/ValueError：只接 SurfaceError 的话，
        # 沙箱失败会一路冒到任务调度层，用户拿到的是一条没有原因的失败
        tr.fail("load", str(exc)[:160])
        raise ValueError(str(exc))
    tr.finish("load", src_note)
    if db.cancel_requested(jid):
        tr.close()
        return
    tr.start("render3d", "正在插值平滑并渲染 3D 曲面…")
    try:
        info = await _with_beat(tr, plot_3d.render_surface(uid, req))
    except plot_3d.SurfaceError as exc:
        logger.error("[JOB %s] 3D 曲面渲染失败：%s", jid, exc)
        tr.fail("render3d", str(exc)[:160])
        raise ValueError(str(exc))
    if db.cancel_requested(jid):
        tr.close()
        return
    url = str(info["image_url"])
    # 组图是三张独立 PNG，每张都要单独 emit：任务面板与历史折叠面板都按 artifact 列表挂下载按钮，
    # 只发第一张等于把另外两张藏进磁盘，用户根本不知道它们存在。
    charts = plot_3d.chart_rows(info)
    for c in charts:
        emit(jid, {"type": "artifact", "kind": "png", "name": c["file_name"], "url": c["url"],
                   "title": c["title"] or "3D 曲面"})
    # 矢量件（SVG/PDF）与 PNG 同一次渲染产出：kind 直接用格式名，前端按它渲染下载按钮
    exports = dict(info.get("exports") or {})
    for fmt in plot_3d._EXPORT_FMT:
        eurl = exports.get(fmt)
        if eurl:
            emit(jid, {"type": "artifact", "kind": fmt, "name": eurl.rsplit("/", 1)[-1],
                       "url": eurl})
    filled = int(info.get("extrapolated_cells") or 0)
    panels = int(info.get("panels") or 1)
    # 本地脚本与网页上的三张图同源：同一批点、同一个插值档位、同一组视图。
    # 粘贴/数组入参没有对应文件，就把真实点集写进脚本，用户不需要再准备 CSV。
    src_file = db.get_file(str(p["file_id"])) if p.get("file_id") else None
    script_url = _emit_local_script(jid, lambda: local_plot.surface_script(
        method=req.method, grid=req.grid_resolution, cmap=req.cmap, title=req.title,
        # 列名优先取解析时真正选中的那三列：xlabel 可能是前端缺省的 "X"，
        # 拿它去读用户的 CSV 就会 KeyError
        x_label=str(src_cols.get("x") or req.xlabel or "X"),
        y_label=str(src_cols.get("y") or req.ylabel or "Y"),
        z_label=str(src_cols.get("z") or req.zlabel or "Z"),
        views=req.views, elev=req.view_elev, azim=req.view_azim,
        file_name=str(src_file["name"]) if src_file else "",
        ext=str(src_file["ext"]) if src_file else "",
        points=None if src_file else list(zip(req.x, req.y, req.z))))
    # note 里是「cubic 补了多少格 / 哪些格是外推 / 矢量件有没有失败」这类必须让人看见的实话。
    # 写进步骤摘要而不是只塞 done 事件：/status 会回steps，刷新后这段话才不会丢。
    detail = str(info.get("note") or "").strip()
    diag = dict(info.get("diagnostics") or {})
    tr.finish("render3d", f"{info['method_used']} · {info['grid_shape'][0]}² 网格 · "
                          f"{info['points_used']} 点 · {panels} 视图"
                          + (f" · 凸包内 {diag.get('interior_cells', 0)} 格 / 外 {diag.get('exterior_cells', 0)} 格"
                             if diag.get("grid_cells") else "")
                          + (f" · 矢量已导出 {'/'.join(sorted(exports))}" if exports else "")
                          # note 自己会说「凸包外 N 格由 nearest 外推填充，不可作科学解读」，
                          # 摘要里再抄一遍同样的话只是把 400 字的额度吃光。
                          + (f" · {detail[:420]}" if detail else ""))
    tr.start("save")
    tr.finish("save", "已写入历史记录" + (" · 附本机绘图脚本" if script_url else ""))
    tr.close(terminal=True)
    emit(jid, {"type": "done", "model": f"scipy+{info.get('engine_used') or 'matplotlib'}",
               "status": "ok", "url": url,
               "method_used": info["method_used"], "grid_shape": list(info["grid_shape"]),
               "points_used": info["points_used"], "extrapolated_cells": filled,
               "views": info.get("views", "single"), "panels": panels,
               # 组图到底出了几张，以 charts 为准；刷新后 /status 快照还要能恢复出三张缩略图
               "charts": charts,
               "method_bands": dict(info.get("method_bands") or {}),
               # 诊断/自检/版本快照同样进终态：刷新后 /status 快照还能把这段话原样恢复
               "diagnostics": diag, "holdout": dict(info.get("holdout") or {}),
               "provenance": dict(info.get("provenance") or {}),
               "exports": exports, "export_errors": list(info.get("export_errors") or []),
               "note": info.get("note", ""),
               "elapsed_seconds": info["elapsed_seconds"]})


def _emit_local_script(jid: str, make: Callable[[], str]) -> str | None:
    """把生成的本机脚本落成产物并 emit；拼装、语法闸门、写文件任何一步失败都只发一条 notice。

    入参是工厂而不是成品字符串：列名/文件名不合模板的校验发生在拼装当场，而那时图已经画完了。
    服务端从头到尾没有执行过这段代码——compile 只产出代码对象，不 import、不画图、不碰磁盘；
    脚本跑不跑得起来是用户本机的事，所以它也不能把一个已经成功的出图任务判成失败（任务书硬约束）。
    """
    name = "local_plot_script.py"
    try:
        src = make()
        local_plot.assert_runnable(src)
        url = storage.write_artifact(jid, name, src)
    except Exception as exc:                       # noqa: BLE001 - 降级路径，任何失败都要报出来
        logger.error("[JOB %s] 本地绘图脚本生成失败：%s", jid, exc)
        emit(jid, {"type": "notice",
                   "message": f"本地绘图脚本没能生成（{str(exc)[:80]}），图片不受影响。"})
        return None
    emit(jid, {"type": "artifact", "kind": "code", "name": name, "url": url,
               "title": "本机绘图脚本"})
    return url


def local_plot_chart_script(jid: str, **kw) -> str | None:
    """dataflow 用的门面：拼二维图脚本 → 落盘 → emit；失败返回 None，图片与 chart.json 不受影响。

    dataflow 只能延迟导入 jobs（反向会成环），所以这条通道由 jobs 提供入口，
    免得那边再攒一份只在自己那儿用的降级逻辑，两处口径迟早分家。
    """
    return _emit_local_script(jid, lambda: local_plot.chart_script(**kw))


#: 公式分支仍复用 load/plot/export 三个节点 id（STEP_PLANS / node_timeouts 不用改表），
#: 只把显示名换成这一链路真正在做的事——折叠面板要说人话，不能写「读取数据」却在做模型推理。
FORMULA_PLAN = [("load", "公式转代码"), ("plot", "沙箱求解与绘图"), ("export", "导出产物")]


async def _formula_code(jid: str, p: dict, service, text: str,
                        tr: StepTracker) -> tuple[str, str]:
    """需求 → 可执行代码。返回 (代码, 来源说明)；三条路都不通就抛 ValueError 让任务落 error。

    顺序：模型写码（不过闸门就带着原因重试一次）→ 内置模型库 → 报错。
    第二档不是「凑数」：库里的公式是教科书口径，来源会明写在步骤摘要与提示里；
    两档都命不中时宁可让用户补公式，也绝不返回一组编出来的数字（交付红线 R1）。
    """
    override = p.get("model_override")
    budget = max(20.0, _node_budget("formula", 110.0) - 30.0)
    hint = str(p.get("formula_hint") or "")[:400]
    llm_error = ""
    for _attempt in (1, 2):
        messages = formula_code_messages(text, hint=hint)
        content = ""
        try:
            res = await _with_beat(tr, asyncio.wait_for(
                service.chat("format", messages, level="standard", override=override,
                             num_predict=_settings.max_tokens_summary if _settings else None,
                             timeout=budget), timeout=budget + 15))
            content = str(res.get("content") or "")
            if str(res.get("status") or "") == "mock":
                llm_error = "当前为 mock 兜底模式，模型没有产出真实代码"
                break
        except asyncio.TimeoutError:
            llm_error = f"模型写代码超过 {budget:.0f} 秒未返回"
            logger.warning("[JOB %s] 公式代码生成超时：%s", jid, llm_error)
            break
        except Exception as exc:                       # noqa: BLE001 - 任何模型故障都要降级
            llm_error = f"{type(exc).__name__}: {exc}"
            logger.warning("[JOB %s] 公式代码生成失败，改用内置模型库：%s", jid, exc)
            break
        try:
            return formula_executor.guard(formula_executor.extract_code(content)), \
                f"模型生成（{res.get('model') or '本地模型'}）"
        except formula_executor.FormulaError as exc:
            # 常见翻车是顺手 import matplotlib 或写了 def；把闸门原话回灌一次，比直接放弃划算
            llm_error = str(exc)
            hint = f"上一版代码未通过安全检查：{exc}。请只保留 numpy/math 的向量化计算。"
            continue
    code, why = formula_executor.fallback_code(text)
    if code:
        try:
            guarded = formula_executor.guard(code)
        except formula_executor.FormulaError as exc:
            raise ValueError(f"内置模型库的代码也没过安全闸门：{exc}") from exc
        emit(jid, {"type": "notice",
                   "message": f"{llm_error or '模型未按约定返回代码'}；已改用{why}。"
                              "内置库用的是教科书常数（如 θ=300K、k=0.03），"
                              "不保证等于你描述里写的数值——要按你的参数算，请把公式本身写进描述，"
                              "例如「U = 3R(θ/2 + θ/(e^(θ/T)−1))，θ=250K」。"})
        return guarded, why
    raise ValueError("没能识别出可用的公式或模型。请用一句话写清代算量与常数，"
                     "例如「爱因斯坦固体内能随温度的变化，特征温度 300K」。")


def _formula_notices(jid: str, tr: StepTracker, sel: dict, res: dict) -> list[str]:
    """把沙箱回传的实话（抽样、非有限值、被丢掉的变量）转成用户看得见的提示。

    这些都是「图为什么长这样」的根据，只写进日志等于没说。
    """
    notes: list[str] = []
    for v in list(sel.get("series") or []) + ([sel["x"]] if sel.get("x") else []):
        if int(v.get("stride") or 1) > 1:
            notes.append(f"{v['name']}：原 {v.get('points')} 点，等间隔抽样成 {len(v['values'])} 点"
                         f"（每 {v['stride']} 点取 1 个）")
        if int(v.get("non_finite") or 0):
            notes.append(f"{v['name']}：{v['non_finite']} 个点是 inf/nan（多为除零或溢出），"
                         "图中按缺失断开，未补 0")
    for s in (res.get("skipped") or [])[:6]:
        notes.append(f"变量 {s.get('name')} 未画：{s.get('why')}")
    if sel.get("note"):
        notes.append(sel["note"])
    applied = list((res.get("limits") or {}).get("applied") or [])
    limit_note = str((res.get("limits") or {}).get("note") or "")
    notes.append("沙箱资源上限：" + ("、".join(applied) if applied else "未生效")
                 + (f"（{limit_note}）" if limit_note else ""))
    for line in notes:
        emit(jid, {"type": "notice", "message": str(line)[:300]})
    return [str(n)[:300] for n in notes]


async def run_chart_formula(jid: str, p: dict, service, formula: str) -> None:
    """公式/物理模型 → 数据 → 图：不读表，数据是沙箱算出来的。

    与读表通道同一个 kind=chart、同一套产物形状（png + code），只多一个 csv：
    用户要的「把生成的数据也给我」就是这张表。任何一步失败都落中文提示，不打 500。
    """
    uid = db.get_job(jid)["user_id"]
    tr = StepTracker(jid, "chart", plan=FORMULA_PLAN)
    tr.start("load", "正在把公式翻译成 numpy 代码…")
    if db.cancel_requested(jid):
        tr.close()
        return
    title = str(p.get("title") or "").strip()[:60] or formula.strip()[:40]
    kind = str(p.get("chart_type") or "line")
    if kind not in {"line", "scatter", "bar"}:
        kind = "line"
    code, provenance = await _formula_code(jid, p, service, formula, tr)
    tr.finish("load", f"{provenance} · {len(code)} 字")
    if db.cancel_requested(jid):
        tr.close()
        return
    tr.start("plot", "沙箱执行中…")
    try:
        res = await _with_beat(tr, formula_executor.execute_formula_code(code))
    except formula_executor.FormulaError as exc:
        tr.fail("plot", str(exc)[:160])
        raise ValueError(str(exc)) from exc
    if not res.get("ok"):
        reason = str(res.get("error") or "沙箱没有返回结果")
        tr.fail("plot", reason[:160])
        # 分类口径与聊天通道一致：沙箱自身出错时不许叫用户去检查变量名
        raise ValueError(_formula_failure_note(res))
    sel = formula_executor.pick_series(res)
    series, x, surf = sel["series"], sel["x"], sel.get("surface")
    if not series and not surf:
        tr.fail("plot", "没有可画的数值序列")
        raise ValueError("代码跑通了但没有可画的数值序列：请把结果赋给独立变量"
                         "（例如 T = np.linspace(...) 与 U = ...）")
    notes = _formula_notices(jid, tr, sel, res)
    xs = x["values"] if x else list(range(max((len(s["values"]) for s in series), default=0)))
    x_name = x["name"] if x else "序号"
    png = await run_in_threadpool(
        _formula_png, title, x_name, xs,
        [{"name": s["name"], "label": s["name"], "values": s["values"]} for s in series], kind)
    tr.finish("plot", f"{len(xs)} 个点 · {len(series)} 条系列"
                      + (" · 另检出二维网格" if surf else ""))
    if db.cancel_requested(jid):
        tr.close()
        return
    tr.start("export")
    url = storage.write_artifact(jid, "chart.png", png)
    emit(jid, {"type": "artifact", "kind": "png", "name": "chart.png", "url": url, "title": title})
    csv_url = ""
    if series:
        csv_url = storage.write_artifact(
            jid, "formula_data.csv",
            _formula_csv(x_name, xs, [{"name": s["name"], "values": s["values"]} for s in series]))
        emit(jid, {"type": "artifact", "kind": "csv", "name": "formula_data.csv", "url": csv_url,
                   "title": "公式生成的数据"})
    # 3D 是加分项：二维网格能被识别就顺手渲染一张，渲染失败只留提示，二维图照常交付
    surface_url = ""
    if surf:
        surface_url = await _formula_surface(jid, uid, surf, title, tr)
    script_url = _emit_local_script(jid, lambda: local_plot.formula_script(
        code=code, title=title, x_name=x_name,
        series=[{"name": s["name"], "values": s["values"]} for s in series],
        constants=sel.get("constants") or [], seed=int(formula_executor.settings_snapshot()["seed"]),
        chart_type=kind, provenance=provenance, note="；".join(notes)[:400],
        surface=None if not surf else {
            "x": surf["x"]["name"], "y": surf["y"]["name"], "z": surf["z"]["name"]}))
    tr.finish("export", "chart.png" + (" + formula_data.csv" if csv_url else "")
                      + (" + surface3d.png" if surface_url else "")
                      + (" + local_plot_script.py" if script_url else ""))
    tr.close(terminal=True)
    # 产物列表只由上面的 artifact 事件给出（/status 的终态快照也从事件里恢复），
    # done 里再抄一份等于两个真相源，漂了就会出现「面板有下载按钮但快照没有」。
    emit(jid, {"type": "done", "model": "sandbox+numpy", "status": "ok",
               "formula": {"code": code, "source": provenance, "x": x_name,
                           "series": [s["name"] for s in series],
                           "points": len(xs), "constants": sel.get("constants") or [],
                           "sandbox": res.get("numpy") or "", "notes": notes}})


async def _formula_surface(jid: str, uid: str, surf: dict, title: str,
                           tr: StepTracker) -> str:
    """二维结果 -> 3D 曲面：复用 kind=surface3d 的同一份渲染实现，不再攒第二条出图链。

    摊平成 X/Y/Z 三列这一步交给 formula_executor.surface_points——聊天通道与图表通道
    必须走同一个数据接口，否则同一个模型在两个入口会得到两套口径。
    """
    pts = formula_executor.surface_points(surf)
    if pts["count"] < 4 or pts["count"] > pts["limit"]:
        emit(jid, {"type": "notice",
                   "message": f"检测到二维结果 {surf['z']['shape'][0]}×{surf['z']['shape'][1]}，"
                              f"但可用有限点是 {pts['count']} 个{('（' + pts['note'] + '）') if pts['note'] else ''}，"
                              "本次只交付二维图。"})
        return ""
    try:
        req = plot_3d.Surface3DRequest(
            x=pts["x"], y=pts["y"], z=pts["z"], title=title[:60],
            xlabel=pts["labels"]["x"][:40] or "X", ylabel=pts["labels"]["y"][:40] or "Y",
            zlabel=pts["labels"]["z"][:40] or "Z", views="single")
        info = await _with_beat(tr, plot_3d.render_surface(uid, req))
    except Exception as exc:                       # noqa: BLE001 - 3D 是附加产物，不打死主链路
        logger.warning("[JOB %s] 公式的 3D 曲面渲染失败：%s", jid, exc)
        emit(jid, {"type": "notice",
                   "message": f"检测到二维结果，但 3D 曲面没能渲染（{str(exc)[:100]}），"
                              "二维图与数据不受影响。"})
        return ""
    url = str(info.get("image_url") or "")
    if url:
        emit(jid, {"type": "artifact", "kind": "png", "name": "surface3d.png", "url": url,
                   "title": f"3D 曲面：{surf['z']['name']}"})
    detail = str(info.get("note") or "").strip()
    if detail:
        emit(jid, {"type": "notice", "message": f"3D 曲面：{detail[:260]}"})
    return url


async def run_chart(jid: str, p: dict, service) -> None:
    formula = str(p.get("formula") or "").strip()
    if formula:
        # 公式模式不读表：payload 里可以没有 file_id，走的是「模型写码 -> 沙箱 -> 出图」那条链
        await run_chart_formula(jid, p, service, formula)
        return
    tr = StepTracker(jid, "chart")
    tr.start("load")
    f = db.get_file(p.get("file_id", ""))
    if not f:
        tr.fail("load", "未找到数据文件")
        raise ValueError("请先上传数据文件（CSV/TSV/JSON/XLSX），"
                         "或在描述里写清公式/物理模型改走公式模式")
    if str(f["ext"]).lower() not in _TABLE_EXT:
        tr.fail("load", f"「.{f['ext']}」不是表格文件")
        raise ValueError(f"「{f['name']}」不是可绘图的表格；"
                         "请上传 CSV/TSV/JSON/XLSX，或先在原文件里「另存为」CSV")
    try:
        rows, cut = await _table_rows(f)
    except asyncio.TimeoutError:
        tr.fail("load", "数据表读取超时")
        raise ValueError("数据表读取超时，请把文件拆小或另存为 CSV 后重试")
    except ValueError as exc:
        tr.fail("load", str(exc)[:160])
        raise
    if not rows:
        tr.fail("load", "数据表无有效行")
        raise ValueError("数据表没有可绘制的数据行")
    tr.finish("load", f"{len(rows)} 行 · {f['ext'].upper()}"
                      + ("（超大文件已截断）" if cut else ""))
    cols = list(rows[0].keys())
    x_want = p.get("x_col") or cols[0]
    y_want = p.get("y_col") or (cols[1] if len(cols) > 1 else cols[0])
    x_col, y_col = _match_col(x_want, cols), _match_col(y_want, cols)
    for want, got in ((x_want, x_col), (y_want, y_col)):
        if not got:
            raise ValueError(f"列不存在：{want}；可用列：{', '.join(cols)}")
        if got != want:
            logger.info("[CHART] 传入列名「%s」按空白归一对到实际列「%s」", want, got)
    kind = p.get("chart_type", "line")
    if kind not in {"line", "bar", "scatter", "pie"}:
        raise ValueError(f"未知图表类型：{kind}")
    ys_all = [_num(r[y_col]) for r in rows]
    # 逐行配对再筛：含单位、脚注、空缺的行整行不参与，而不是让「跳过空值」把 X/Y 拉错位
    pairs = [(r[x_col], v) for r, v in zip(rows, ys_all) if v is not None]
    skipped = len(rows) - len(pairs)
    if len(pairs) < 2:
        raise ValueError(f"列「{y_col}」{len(rows)} 行里只有 {len(pairs)} 行是数字，"
                         f"至少需要 2 行才能成图；请确认该列没有整列混入单位或文字，"
                         f"或改选其它 Y 列（可用列：{', '.join(cols)}）")
    xs_raw = [a for a, _ in pairs]
    xs_num = [_num(v) for v in xs_raw]
    if skipped:
        emit(jid, {"type": "notice",
                   "message": f"「{y_col}」有 {skipped} 行不是数字（单位、脚注或空缺），"
                              f"这些行未参与绘图，实际用了 {len(pairs)} 行。"})
    tr.start("plot")
    png = await run_in_threadpool(
        _chart_png, kind, p.get("title") or f["name"], x_col, y_col, xs_raw, xs_num,
        [float(v) for _, v in pairs])
    tr.finish("plot", f"{len(pairs)} 个点" + (f"（跳过 {skipped} 行）" if skipped else ""))
    tr.start("export")
    url = storage.write_artifact(jid, "chart.png", png)
    emit(jid, {"type": "artifact", "kind": "png", "name": "chart.png", "url": url})
    # 本地脚本与服务端渲染同源（同一份行、同一套配色），但生成失败绝不能反过来吃掉已经画好的图
    note = _emit_local_script(jid, lambda: local_plot.chart_script(
        file_name=str(f["name"]), ext=str(f["ext"]), x_field=x_col, y_field=y_col,
        x_label=x_col, y_label=y_col, chart_type=kind,
        title=str(p.get("title") or f["name"]), rows_total=len(rows), rows_used=len(pairs)))
    tr.finish("export", "chart.png" + (" + local_plot_script.py" if note else ""))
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
                "pdf_error": st.get("pdf_error", ""),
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
    tr = StepTracker(jid, "research",
                     plan=research_step_plan(getattr(_settings, "research_mode", "fast")))
    ctx = RunCtx(
        jid=jid, tr=tr, service=service, settings=_settings, uid=uid, level=level,
        override=p.get("model_override"),
        stream=lambda task, msgs, lvl, ovr, tracker, **kw: _stream_llm(
            jid, service, task, msgs, lvl, ovr,
            collect_reasoning=bool(prefs.get("show_process", True)), tr=tracker, **kw),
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
        "pdf_error": state.get("pdf_error", ""),
        "sources": [s for s in (state.get("sources") or []) if s.get("url")],
        # deep 档的证据台账；fast 档恒为空数组/空对象，前端按空值不渲染即可
        "evidence": state.get("evidence") or [],
        "citations": state.get("citations") or {},
        "reflect": state.get("reflect") or {},
        "subquestions": state.get("subquestions") or [],
        "model": state.get("model", ""), "llm_status": state.get("llm_status", "ok"),
        "error": state.get("error", ""),
    })
    tr.close(terminal=True)
    emit(jid, {"type": "done", "conversation_id": cid, "model": state.get("model", ""),
               "status": state.get("llm_status", "ok"),
               "pdf_url": state.get("pdf_rel_path", ""),
               "pdf_error": state.get("pdf_error", "")})


def research_title(query: str) -> str:
    q = " ".join((query or "").split())
    return (q[:28] + "…") if len(q) > 29 else (q or "深度文献分析报告")


RUNNERS = {
    "chat": run_chat,
    "lit-guide": lambda j, p, s: run_doc(j, p, s, "lit-guide"),
    "knowledge-front": lambda j, p, s: run_doc(j, p, s, "knowledge-front"),
    "food": lambda j, p, s: run_doc(j, p, s, "food"),
    "inspiration": lambda j, p, s: run_doc(j, p, s, "inspiration"),
    "chart": run_chart,
    "image": run_image,
    "surface3d": run_surface3d,
    "research": run_research_job,
    # DataFlow 编排的实现在 dataflow.py：那里是协议与 IR 的归属地，这里只负责挂进生命周期
    "dataflow": dataflow.run_dataflow,
    # 文献转组会 PPT：编排与渲染都在 ppt_generator，这里只管生命周期与产物归档
    "ppt": run_ppt,
}

_tasks: set[asyncio.Task] = set()
_job_tasks: dict[str, asyncio.Task] = {}          # jid -> 协程，看门狗据此真正取消僵尸任务
_job_timeout = 900.0
_settings: Settings | None = None
# ^ 必须是「有值的 None」而不是光一条注解：`_node_budget`、`budget_for`、看门狗
# 全都写了 `if s is None` 的兜底分支，但光注解不会绑定名字，configure() 之前
# 读一次就 NameError —— 那些兜底等于没写过。
# 终态白名单：任务离开 running 只能落到这四个之一（pending 只存在于建号的极短窗口）
TERMINAL = {"done", "error", "timeout", "cancelled"}


def configure(*, job_timeout_seconds: int, settings: Settings) -> None:
    global _job_timeout, _settings
    _settings = settings
    if job_timeout_seconds > 0:
        _job_timeout = float(job_timeout_seconds)
    # DataFlow 的扫描政策/行数是进程级事实，随主配置一起下发，避免两处读数打架
    dataflow.configure(settings)
    # 公式沙箱的超时/内存上限同理：jobs 与 /health 必须报同一个数
    formula_executor.configure(settings)


# 不是合法 kind、但确实占一档预算的子桶：由 budget_kind 换出来，健康检查要一起列出来，
# 否则排障时对着 /health 找不到 inspiration-drill，会以为深挖档走的是整档预算。
SUB_BUCKETS = ("figure", "inspiration-drill", "chart-formula")


def budget_kind(kind: str, payload: dict | None) -> str:
    """科研绘图复用 kind=chat，但要多等一次意图判定 + 一张纯 CPU 慢图，预算必须换档。

    不换的话：sd-cpp 正常排队 3 分钟，看门狗会按 chat 的 435s 把它判成僵尸回收，
    前端也会先弹「任务超时」——这正是上一轮死锁修复要避免的误杀。
    """
    if kind == "chat" and isinstance(payload, dict) and payload.get("module") == "figure":
        return "figure"
    # 灵感前沿的深挖档少一次结构化补全和一次配图，预算档位也不同（同 figure 的思路）
    if kind == "inspiration" and isinstance(payload, dict) \
            and isinstance(payload.get("drill"), dict) and payload["drill"]:
        return "inspiration-drill"
    # 公式模式仍是 kind=chart（任务中心不该裂出第三栏），但多一次模型写码 + 一次子进程求解
    if kind == "chart" and isinstance(payload, dict) and str(payload.get("formula") or "").strip():
        return "chart-formula"
    return kind


def budget_for(kind: str, payload: dict | None = None) -> float:
    """该 kind 的墙上时间预算，前端熔断与看门狗共用同一个数，避免「后端还在跑前端先判死」。"""
    key = budget_kind(kind, payload)
    return _settings.job_budget(key) if _settings else float(_job_timeout)


def _finish(jid: str, status: str) -> str:
    """只有还没落终态的任务才允许被写状态，返回是否真的写了。"""
    job = db.get_job(jid)
    if not job or job["status"] in TERMINAL:
        return ""
    db.set_job_status(jid, status)
    return status


def _fail(jid: str, status: str, message: str) -> None:
    """失败收口：事件流 + 状态一起写，前端和 /status 快照看到的是同一句话。"""
    job = db.get_job(jid)
    if job and job["status"] in TERMINAL:
        return
    emit(jid, {"type": "error", "message": message, "terminal_status": status})
    _finish(jid, status)


async def _run(jid: str, kind: str, payload: dict, service) -> None:
    """任务执行外壳：任何路径都必须落到终态，绝不允许留在 running。

    顺序很重要：先写事件再写状态。反过来的话，前端在两步之间断开 SSE，
    就只能靠 /status 兜底看到 running + 无错误，等于回到原来的死锁表现。
    """
    t0 = time.monotonic()
    try:
        await asyncio.wait_for(RUNNERS[kind](jid, payload, service), timeout=_job_timeout)
    except asyncio.TimeoutError as exc:
        span = (f"{_job_timeout:g} 秒" if _job_timeout < 60
                else f"{max(1, int(round(_job_timeout / 60)))} 分钟")
        logger.error("[JOB %s] TIMEOUT kind=%s 运行 %.1fs :: %s: %s",
                     jid, kind, time.monotonic() - t0, type(exc).__name__, exc or "总超时")
        detail = str(exc).strip()
        if not detail:
            detail = (f"任务超时（疑似文献过长或模型无响应），已运行超过 {span}。"
                      "请缩短文献篇幅或减少联网内容后重试；"
                      "也可把模型策略改为「轻量模型」或降低推理档位。")
        _fail(jid, "timeout", detail)
    except asyncio.CancelledError:
        logger.error("[JOB %s] CANCELED kind=%s 运行 %.1fs", jid, kind, time.monotonic() - t0)
        if db.cancel_requested(jid):
            _fail(jid, "cancelled", "任务已取消")
        else:
            _fail(jid, "timeout",
                  "任务超时（疑似文献过长或模型无响应），服务端已熔断该任务。"
                  "请缩短文献篇幅或减少联网内容后重试。")
        raise
    except QueuedTimeout as exc:
        logger.warning("[JOB %s] 排队超时（非任务失败）kind=%s 运行 %.1fs :: %s",
                       jid, kind, time.monotonic() - t0, exc)
        _fail(jid, "timeout", str(exc))
        return
    except (ValueError, LLMError) as exc:
        if db.cancel_requested(jid):
            _fail(jid, "cancelled", "任务已取消")
            return
        logger.error("[JOB %s] FAILED kind=%s :: %s: %s",
                     jid, kind, type(exc).__name__, exc, exc_info=True)
        # ValueError 是这条链路「已经说过人话」的约定异常类型（沙箱失败、数据不够、渲染不出），
        # 再套一层 ValueError: 只是把类名摆在用户面前，一点信息都没多
        _fail(jid, "error", f"任务没能完成：{exc}")
    except Exception as exc:
        if db.cancel_requested(jid):
            _fail(jid, "cancelled", "任务已取消")
            return
        logger.error("[JOB %s] CRASHED kind=%s\n%s",
                     jid, kind, traceback.format_exc(), exc_info=True)
        _fail(jid, "error", f"任务执行失败：{type(exc).__name__}: {exc}；详情见 scripts\\logs.bat")
    else:
        if db.cancel_requested(jid):
            _finish(jid, "cancelled")
        else:
            _finish(jid, "done")
    finally:
        _job_tasks.pop(jid, None)
        _ensure_terminal(jid, time.monotonic() - t0)


def _ensure_terminal(jid: str, spent: float = 0.0) -> None:
    """兜底中的兜底：协程已经退出但状态还是 running，就强制写 error。"""
    job = db.get_job(jid)
    if not job or job["status"] in TERMINAL:
        return
    logger.error("[JOB %s] 状态残留 running（协程已退出 %.1fs），强制置为 error", jid, spent)
    emit(jid, {"type": "error", "message": "任务异常结束且未落终态，已自动标记失败，请重试",
               "terminal_status": "error"})
    db.set_job_status(jid, "error")


def start_job(kind: str, payload: dict, uid: str, service) -> str:
    """创建任务并挂到后台，供 /api/jobs 与 /api/advanced-research 共用同一条执行路径。"""
    jid = db.create_job(kind, payload, uid)
    task = asyncio.create_task(_run(jid, kind, payload, service), name=f"job-{kind}-{jid[:8]}")
    _tasks.add(task)
    _job_tasks[jid] = task
    task.add_done_callback(_tasks.discard)
    logger.info("任务启动 jid=%s kind=%s 预算=%.0fs", jid, kind, budget_for(kind, payload))
    return jid


# ------------------------------------------------------------------ 看门狗

def reap_stale_jobs() -> int:
    """把僵尸 running 任务收口为 timeout：协程还活着就顺手取消。

    两条独立判据（谁先命中算谁）：
    - 静默：连续 job_idle_seconds 没有任何事件写入（updated_at 由 add_job_event 刷新）；
    - 超龄：从创建起就超过该 kind 的墙上时间预算。
    没有这一段的话，任何「finally 都没跑到」的卡死都会让任务永远 running。
    """
    if not _settings:
        return 0
    now = time.time()
    idle_lim = float(_settings.job_idle_seconds)
    reaped = 0
    for job in db.list_jobs("running", None, 500):
        budget = budget_for(job["kind"], job.get("payload"))
        age = now - (job.get("created_at") or now)
        quiet = now - (job.get("updated_at") or job.get("created_at") or now)
        if age < budget and quiet < idle_lim:
            continue
        why = (f"连续 {int(quiet)} 秒无任何进度" if quiet >= idle_lim
               else f"已运行 {int(age)} 秒，超过 {int(budget)} 秒预算")
        logger.error("[WATCHDOG] 回收僵尸任务 jid=%s kind=%s :: %s",
                     job["id"], job["kind"], why)
        _fail(job["id"], "timeout",
              f"任务超时：{why}，已自动结束（疑似文献过长或模型无响应）。"
              "请缩短文献篇幅、降低推理档位后重试。")
        task = _job_tasks.pop(job["id"], None)
        if task is not None and not task.done():
            task.cancel()
        reaped += 1
    return reaped


async def watchdog_loop() -> None:
    """每 WATCHDOG_PERIOD_SECONDS 扫一次；任何异常都不能让这个循环死掉。"""
    period = float(_settings.watchdog_period_seconds) if _settings else 30.0
    logger.info("看门狗已启动：周期 %.0fs，静默阈值 %.0fs", period,
                float(_settings.job_idle_seconds) if _settings else 150.0)
    while True:
        await asyncio.sleep(period)
        try:
            n = reap_stale_jobs()
            if n:
                logger.warning("看门狗回收僵尸任务 %d 个", n)
        except Exception:
            logger.exception("看门狗扫描失败（下一轮继续）")



@router.post("/api/jobs")
async def create_job(req: JobRequest, request: Request):
    u = current_user(request)
    p = req.payload
    ids = p.get("file_ids")
    # 六个输入框都走同一条附件通道，校验也就得一起管：
    # 只挡 chat/research 的话，其它模块传错类型会被 run_doc 静默丢掉，用户以为「已经喂过了」。
    if req.kind in ("chat", "research", "knowledge-front", "food", "inspiration") \
            and ids is not None and (
            not isinstance(ids, list) or len(ids) > 5
            or any(not isinstance(x, str) for x in ids)):
        raise HTTPException(422, "file_ids 最多 5 个字符串")
    if req.kind == "inspiration" and p.get("drill") is not None and not isinstance(p["drill"], dict):
        raise HTTPException(422, "drill 须为方向对象")
    if req.kind == "image" and len(str(p.get("prompt") or "").strip()) < 2:
        raise HTTPException(422, "prompt 至少 2 个字")
    if req.kind == "chat":
        # library = 文献库沉浸式阅读右侧的问答：会话独立于 Agent，别把精读记录混进主对话列表
        if p.get("module") not in {"agent", "figure", "polish", "translate", "library"}:
            raise HTTPException(422, "module 非法")
        if p.get("reasoning_level", "standard") not in LEVELS:
            raise HTTPException(422, "reasoning_level 非法")
    if req.kind == "research":
        if not isinstance(p.get("query") or p.get("message"), str) \
                or len((p.get("query") or p.get("message") or "").strip()) < 4:
            raise HTTPException(422, "query 至少 4 个字")
        if p.get("level", "deep") not in LEVELS:
            raise HTTPException(422, "level 非法")
    if req.kind == "chart":
        fm = p.get("formula")
        if fm is not None and not isinstance(fm, str):
            raise HTTPException(422, "formula 须为一段中文描述或公式文本")
        if isinstance(fm, str) and fm.strip() and len(fm.strip()) > 2000:
            raise HTTPException(422, "formula 过长（最多 2000 字），请只写模型与关键参数")
    if req.kind == "dataflow":
        if not str(p.get("file_id") or "").strip():
            raise HTTPException(422, "dataflow 需要 file_id，请先上传数据文件")
        ct = str(p.get("chart_type") or "").strip()
        if ct and ct not in dataflow.SUPPORTED_CHARTS:
            raise HTTPException(422, f"chart_type 仅支持 {'/'.join(dataflow.SUPPORTED_CHARTS)}")
    if p.get("model_override") not in OVERRIDES:
        raise HTTPException(422, "model_override 须为 fast/big 或省略")
    jid = start_job(req.kind, p, u["id"], request.app.state.llm)
    # 把后端真正采用的墙上预算回给前端：科研绘图多出一次意图判定 + 一张纯 CPU 慢图，
    # 前端若还按通用 chat 的秒数熔断，就会出现「后端在正常出图、前端先判死」。
    return {"id": jid, "budget_seconds": round(budget_for(req.kind, p))}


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


# 终态快照里最多回传多少字的正文。报告级任务能写到几万字，不设上限的话
# 每次刷新都要搬运整篇；超出部分用户仍可从 .md 产物下载，那里是全文。
CONTENT_SNAPSHOT_CAP = 60000


@router.get("/api/jobs/{jid}/status")
def job_status(jid: str, request: Request):
    """把事件流折叠成一份进度快照：SSE 断开或刷新页面时用它兜底。"""
    job = _own_job(jid, request)
    steps: dict[str, dict] = {}
    progress: dict | None = None
    artifacts: list[dict] = []
    notices: list[str] = []
    error: str | None = None
    content_chars = 0
    content_buf: list[str] = []
    content_kept = 0
    events = db.job_events_from(jid, 1)
    for ev in events:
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
            # 组图一次出三张 png，中文名（平滑曲面/等高线投影/线框）只挂在事件上，
            # 这里不带过去的话，刷新页面后任务中心就只剩一串 -2-contour.png 这种机器名
            artifacts.append({"kind": ev.get("kind"), "name": ev.get("name"),
                              "url": ev.get("url"), "title": ev.get("title")})
        elif t == "notice":
            # 降级原因只活在 SSE 里 = 刷新一次就没人知道这张图是兜底出来的。
            # 留 8 条、每条 300 字：轮询每 2 秒一次，快照不该搬一篇说明文。
            msg = str(ev.get("message") or "").strip()
            if msg and len(notices) < 8:
                notices.append(msg[:300])
        elif t == "content":
            delta = ev.get("delta") or ""
            content_chars += len(delta)
            # 攒够上限就停：终态快照要能还原本地被 stop() 掐断的重放正文，但不能无限搬
            if content_kept < CONTENT_SNAPSHOT_CAP:
                content_buf.append(delta)
                content_kept += len(delta)
        elif t == "error":
            # recoverable 的 error 是思考协议里的「这一步没成，还能继续」，不是任务失败
            if not ev.get("recoverable"):
                error = ev.get("message")
    thinking = dataflow.fold_thinking(events)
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
        "budget_seconds": round(budget_for(job["kind"], job.get("payload"))),
        "content_chars": content_chars,
        "notices": notices,
        # 只在终态回正文：运行中每 2 秒一次的轮询不该反复搬运整篇报告。
        # 前端 attach 对终态任务会 stop() 掐掉 SSE 重放，没有这个字段刷新后正文就没了。
        **({"content": "".join(content_buf)[:CONTENT_SNAPSHOT_CAP]} if terminal else {}),
        **({"thinking": thinking} if dataflow.has_thinking(thinking) else {}),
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
