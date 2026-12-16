"""按需自动配图的兜底审计：模型自己没画图时，用轻量模型补一张。"""
import asyncio
import logging
import re

logger = logging.getLogger("keyan.diagrams")

TRIGGER = re.compile(
    r"(流程|步骤|技术路线|架构|框架|体系结构|原理|机制|推导|公式|对比|差异|拓扑|框图|示意|"
    r"pipeline|workflow|architecture|diagram)", re.I)
SKIP_MODULES = {"polish", "translate"}
_FENCE = re.compile(r"```\s*(mermaid|tikz|latex|dot|graphviz)", re.I)
_BOX = re.compile(r"[┌└┐┘├┤═║►▼◆↑↓←→⇄]{2}")
_LATEX = re.compile(r"\$\$|\\begin\{(align|tikzpicture|figure|split|cases)\}")
_MERMAID_HEAD = re.compile(
    r"^\s*(graph\s+(TB|BT|LR|RL|TD|BU)|flowchart|sequenceDiagram|classDiagram|stateDiagram"
    r"(?:-v2)?|erDiagram|journey|gantt|pie|quadrantChart|xychart|mindmap|timeline)\b", re.I)

SCHEMA = {
    "type": "object",
    "required": ["needs_diagram", "format", "caption", "code"],
    "properties": {
        "needs_diagram": {"type": "boolean"},
        "format": {"type": "string", "enum": ["mermaid", "ascii"]},
        "caption": {"type": "string"},
        "code": {"type": "string"},
    },
}

_PROMPT = (
    "你是科研配图助手。判断给定的回答是否已经在文字里描述了一件适合画图的东西"
    "（流程、架构、机制因果链、多方案对比、不少于 2 步的推导）。\n"
    "规则：\n"
    "1) 纯代码、纯数值、一句话可答的内容 → needs_diagram=false。\n"
    "2) 回答里已经有图、表格或 ASCII 框图 → needs_diagram=false。\n"
    "3) 需要画图时优先 format=mermaid（flowchart TD 或 sequenceDiagram）；"
    "只有当内容不适合 mermaid 时用 ascii。\n"
    "4) code 只写图本身：mermaid 节点标签不超过 12 个、每个不超过 12 字，"
    "只能使用回答里已经出现的名词，不得新增结论或数据；ascii 用 │─┌┐└┘→ 绘制。\n"
    "5) caption 是不超过 16 字的图名。"
)


def has_diagram(answer: str) -> bool:
    return bool(_FENCE.search(answer) or _BOX.search(answer) or _LATEX.search(answer))


def _clean_code(raw: str, fmt: str) -> str:
    code = (raw or "").strip()
    code = re.sub(r"^```[a-zA-Z]*\s*", "", code)
    code = re.sub(r"\s*```$", "", code)
    if fmt == "mermaid":
        code = "\n".join(line.rstrip() for line in code.splitlines()
                         if not re.match(r"^\s*%%", line)
                         and not re.match(r"^\s*click\s", line))
        code = (code.replace("；", ";").replace("：", ":")
                .replace("【", "[").replace("】", "]")
                .replace("—>", "-->").replace("→", "-->"))
        # 节点标签含括号/冒号等特殊字符时加引号，修模型最常见的语法错误
        def _quote(m):
            label = m.group(2).strip().strip('"')
            label = label.replace('"', "'").replace(";", "，")
            return f'{m.group(1)}["{label}"]'
        code = re.sub(r'(\b[A-Za-z][\w-]*)\[([^\[\]]+)\]', _quote, code)
        if not _MERMAID_HEAD.search(code):
            return ""
    return code.strip()


def clean_mermaid(raw: str) -> str:
    """对外复用入口：去掉围栏与注释、校验首行是合法图类型，不合格返回空串。"""
    return _clean_code(raw or "", "mermaid")


async def audit(service, *, module: str, question: str, answer: str) -> str:
    """命中触发条件但模型没给图时补一张；任何失败都静默跳过，不影响正文。"""
    if module in SKIP_MODULES or len(answer) < 400:
        return ""
    if has_diagram(answer):
        return ""
    probe = f"{question}\n{answer[:1500]}"
    if not TRIGGER.search(probe):
        return ""
    messages = [
        {"role": "system", "content": _PROMPT},
        {"role": "user", "content": f"问题：{question[:400]}\n\n回答：{answer[:4000]}"},
    ]
    try:
        res = await asyncio.wait_for(
            service.chat("classify", messages, schema=SCHEMA, level="instant"), timeout=30)
    except Exception as exc:
        logger.info("配图审计跳过：%s", exc)
        return ""
    data = res.get("data") if isinstance(res, dict) else None
    if not isinstance(data, dict) or not data.get("needs_diagram"):
        return ""
    fmt = data.get("format") if data.get("format") in ("mermaid", "ascii") else "mermaid"
    code = _clean_code(str(data.get("code") or ""), fmt)
    if not (20 <= len(code) <= 2000) or len(code) > len(answer):
        return ""
    caption = re.sub(r"[`#*]", "", str(data.get("caption") or "示意图")).strip()[:24] or "示意图"
    logger.info("补发示意图（%s）：%s", fmt, caption)
    return f"\n\n### 示意图 · {caption}\n\n```{fmt}\n{code}\n```\n"
