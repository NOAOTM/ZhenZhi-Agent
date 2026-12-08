"""深度科研分析链路的提示词模板（任务书 §1.2 / §1.5）。

为什么单独成模块：`research_graph.py` 里散着的三段长 prompt 既难核对又难复用，
deep 模式还要再加拆题、分节补写、自查三段。集中在这里，模板与编排分离，
改措辞不用碰图，改图不用读 prompt。

红线：`RESEARCH_REPORT_STYLE=classic` 档的输出必须与升级前**逐字一致**。所以 `ANALYZE_SYSTEM` /
`DIAGRAM_SYSTEM` / `SECTION_HINT` 是从 `research_graph.py` 原样搬来的，连标点与换行都没动。
默认档是 `reviewer`（顶刊审稿人三段式）：它只替换系统提示词与分节标题，用户消息的拼装顺序、
截断长度与 classic 逐字相同，两套骨架共用同一批调用函数，不存在"另一条链路"。
"""
from __future__ import annotations

from typing import Any

# 正文字数上限：与 MAX_TOKENS_REPORT 同源，改一处必须同步改另一处，
# 否则模型写到一半被 num_predict 截断，PDF 就会拿到半句话。
REPORT_WORDS = 1000

#: 单次主调用喂给模型的用户消息上限（与升级前 analyze_node 的 [:9000] 同源）
INPUT_CHAR_BUDGET = 9000

# 报告固定骨架（顺序与措辞都参与下游解析，别改）
SECTION_HINT = (
    "## 一、文献核心结论\n"
    "## 二、方法与论证链路\n"
    "## 三、与相关工作的关系\n"
    "## 四、局限与可拓展方向\n"
    "## 参考文献"
)

#: 分节标题，reflect 靠它定位「哪一节最弱」。顺序必须与 SECTION_HINT 一致。
SECTION_TITLES = (
    "一、文献核心结论",
    "二、方法与论证链路",
    "三、与相关工作的关系",
    "四、局限与可拓展方向",
)

# ── 顶刊审稿人口径（RESEARCH_REPORT_STYLE=reviewer，默认）─────────────────────
# 原来的四段是「文献总结」：读完只知道别人做了什么。审稿人口径逼它回答三个
# 更能拿去写 proposal 的问题——这个领域在争什么、这套方法的要害在哪、接下来三年
# 谁会怎么做。三段是硬约束，缺一即判不合格重写。
REVIEW_HINT = (
    "## 一、核心痛点与流派对立\n"
    "## 二、方法论批判\n"
    "## 三、未来演进\n"
    "## 参考文献")

REVIEW_TITLES = (
    "一、核心痛点与流派对立",
    "二、方法论批判",
    "三、未来演进",
)

REVIEW_SYSTEM = (
    "你是《Nature》/《Science》级别的资深审稿人，正在为一份研究材料写审稿意见（referee report），"
    "不是文献综述，也不是内容摘要。严格使用如下四个二级标题、顺序与措辞不得更改：\n"
    f"{REVIEW_HINT}\n"
    "硬性要求：\n"
    f"1) 全文正文不超过 {REPORT_WORDS} 字（不含标题与参考文献）：只输出审稿判断，"
    "不复述原文段落，每节 3-6 句。\n"
    "2) 第一章写「谁在反对谁」：指出这份材料想解决的核心痛点是什么、学界分成哪几个对立流派"
    "（各方的主张与代表路线要能落到检索来源或材料里的具体对象上），"
    "并说明本文站在哪一方、它真正推进了哪一步。只写「该方法受到广泛关注」视为不合格。\n"
    "3) 第二章做方法论批判，这是审稿意见的主战场。按「假设是否成立 → 关键步骤是否可复现 → "
    "对照是否公平 → 指标是否撑得住结论」四问逐条过，指出最致命的一条并说明它会怎样改变结论。"
    "关键公式用 $...$ 行内 LaTeX。材料没给的实验条件、样本量、基线，就写「材料未提供，无法判断」，"
    "不得编造作者、年份、DOI、数值。\n"
    "4) 必须交叉对比外部文献：第三章之前，把材料的主张与「联网检索结果」逐条对照，"
    "点名写出与它冲突或互相印证的来源编号（如 [3][5]）。检索结果与材料说法矛盾时，"
    "以矛盾为主线写下去，不许为了好看抹平分歧；没有可对照的检索来源就写「缺少外部交叉证据」。\n"
    "5) 第三章写「未来演进」：给出 2-3 条可证伪的下一步（谁在什么条件下会做出什么结果、"
    "如果失败说明什么），每条都要能被一个实验或一组数据推翻，禁止「值得进一步研究」这类空话。\n"
    "6) 参考文献章节列出全部联网检索来源（标题 + URL），文献自身的引用如原文可见则一并保留；"
    "正文引用一律用 [1][2] 方括号编号，每个编号都要在参考文献里出现。\n"
    "7) 口吻克制、具体、敢下判断；一次性写完，不要输出「由于篇幅限制…」之类的中断说明。")

#: 两套骨架共用一个表，research_graph 只认 settings.research_report_style 这一个字符串。
REPORT_STYLES = {
    "classic": (SECTION_HINT, SECTION_TITLES, "ANALYZE"),
    "reviewer": (REVIEW_HINT, REVIEW_TITLES, "REVIEW"),
}


def report_style(name: str) -> tuple[str, tuple[str, ...], str]:
    """取骨架：未知值一律回落 reviewer，但绝不回落成「没有标题」——标题丢了 PDF 就没法分节。"""
    return REPORT_STYLES.get(name, REPORT_STYLES["reviewer"])


def section_titles(name: str) -> tuple[str, ...]:
    return report_style(name)[1]

ANALYZE_SYSTEM = (
    "你是资深科研文献分析师。基于给定材料撰写一份可直接交付的中文科研报告，"
    "严格使用如下五个二级标题、顺序与措辞不得更改：\n"
    f"{SECTION_HINT}\n"
    "硬性要求：\n"
    f"1) 全文正文不超过 {REPORT_WORDS} 字（不含标题与参考文献）：只输出结构化要点摘要，"
    "不要长篇大论，不要逐段复述原文，每节 2-4 句。\n"
    "2) 口吻克制、具体；每节必须落到材料里出现过的对象、方法名、数值、公式或结论，"
    "禁止「具有重要意义」「为后续研究提供了参考」这类空话。\n"
    "3) 只依据给定材料（联网检索摘要 + 文献摘录）。材料没有的信息一律写"
    "「原文与检索结果未提供」，不得编造作者、年份、DOI、数值或实验条件。\n"
    "4) 第二章要写出论证链路：前提假设 → 方法/模型 → 关键公式（用 $...$ 行内 LaTeX）"
    "→ 证据 → 结论，缺项就说明缺在哪一步。\n"
    "5) 第三章必须结合联网检索结果说明该文在该领域的定位，引用检索来源时用 [1][2] 方括号编号，"
    "且每个编号都要在「## 参考文献」里出现。\n"
    "6) 参考文献章节列出全部联网检索来源（标题 + URL），文献自身的引用如原文可见则一并保留。\n"
    "7) 一次性写完，不要输出「由于篇幅限制…」之类的中断说明。")

DIAGRAM_SYSTEM = (
    "你是流程图生成器。阅读给定的科研分析报告，把它的论证链路画成一张**简单** Mermaid 流程图。\n"
    "规则：\n"
    "1) 第一行必须是 flowchart TD，节点数 6-10 个，整图不超过 14 行；"
    "只允许 --> 有向边与 %% 注释。\n"
    "2) 节点写法为 A[中文短语]，标签不超过 10 字，只能使用报告里已出现的名词；"
    "标签内禁止出现圆括号、方括号、花括号、竖线、引号和尖括号。\n"
    "3) 分支用 B{条件?} 形式，出边可写 -->|是|。\n"
    "4) 禁止 subgraph、style、classDef、linkStyle 与任何 CSS；需要换行时用 <br/>。\n"
    "5) 只输出 Mermaid 正文，不要 ``` 围栏、不要解释文字。")

PLAN_SYSTEM = (
    "你是科研问题拆解器。把用户的研究问题拆成最多 {limit} 个**可独立检索**的子问题，"
    "用于分头联网取证。\n"
    "规则：\n"
    "1) 只输出 JSON：{{\"subquestions\": [\"…\", \"…\"]}}，不要解释、不要围栏。\n"
    "2) 每个子问题是一句完整、可粘进搜索引擎的中文问句，不超过 40 字，"
    "必须自带主题限定词（不要用「它」「该方法」这种指代）。\n"
    "3) 子问题之间不得重复，也不得只是原问题的换说法；至少要覆盖"
    "「方法与结论」「相关工作与差异」两类，材料里明显缺的那一类优先。\n"
    "4) 问题本身已经足够窄、拆不出有价值的第二问时，就只返回 1 条，不要硬凑。\n"
    "5) 不得引入用户没提到、材料里也没有的主题。")

REFLECT_SYSTEM = (
    "你是报告质检员。检查给定的中文科研报告，只找**一处**最值得补写的地方。\n"
    "规则：\n"
    "1) 只输出 JSON：{{\"section\": \"章节名\", \"weakness\": \"一句话问题\", "
    "\"need_rewrite\": true/false}}。\n"
    "2) section 必须从给定的章节列表里原样选一个；判断依据是这一节是否缺少证据、"
    "是否只有结论没有论证链路、是否有空话。\n"
    "3) 报告整体成立、只是文风问题时，need_rewrite 必须是 false——"
    "补写要多花一次模型调用，不值得就别花。\n"
    "4) 不得输出章节列表之外的名字，不得编造新的数值或结论。")

def _section_system(titles: tuple[str, ...]) -> str:
    """补写器的字数跟着骨架走：三段版每段该写的字数比四段版多，写死就把审稿意见截短了。"""
    return (
        "你是科研报告补写器。只重写指定的一节，其余章节一字不动。\n"
        "规则：\n"
        f"1) 输出不超过 {int(REPORT_WORDS / len(titles)) + 4} 字的纯正文，"
        "不要输出章节标题、不要 Markdown 标题、不要解释。\n"
        "2) 必须用上给定证据里的对象、方法名或数值；证据没有的信息写"
        "「原文与检索结果未提供」，禁止编造作者、年份、DOI、数值。\n"
        "3) 引用来源沿用 [1][2] 方括号编号，编号必须落在给出的来源清单范围内。\n"
        "4) 口吻与前文一致，克制、具体，不复述原文段落。")


SECTION_SYSTEM = _section_system(SECTION_TITLES)


def plan_messages(query: str, file_names: list[str], limit: int) -> list[dict]:
    """拆题：只喂问题与文献名，不喂正文——这一步的目的是决定「去搜什么」。"""
    files = "、".join(n[:40] for n in file_names[:5]) or "（无附件）"
    user = f"研究问题：{query[:400]}\n已上传文献：{files}\n子问题数量上限：{limit}"
    return [{"role": "system", "content": PLAN_SYSTEM.format(limit=max(1, min(5, limit)))},
            {"role": "user", "content": user}]


def analyze_messages(query: str, sources_block: str, literature_text: str,
                     style: str = "classic") -> list[dict]:
    """主调用：`classic` 档与升级前 `analyze_node` 的拼装顺序、截断长度逐字一致；
    `reviewer` 档只换系统提示词的骨架，用户消息一个字节都不动。"""
    parts = [sources_block]
    parts.append("用户上传文献的相关摘录（节选，非全文）：\n\n" + literature_text
                 if literature_text else
                 "（本次没有可用文献摘录，请仅基于联网检索结果与模型知识分析，"
                 "并明确说明哪些结论缺少原文支撑。）")
    parts.append("用户的分析请求：" + (query or ""))
    system = REVIEW_SYSTEM if report_style(style)[2] == "REVIEW" else ANALYZE_SYSTEM
    return [{"role": "system", "content": system},
            {"role": "user", "content": "\n\n".join(p for p in parts if p)[:INPUT_CHAR_BUDGET]}]


def deep_analyze_messages(query: str, sources_block: str, literature_text: str,
                          subq_block: str, style: str = "classic") -> list[dict]:
    """deep 档主调用：在 fast 的基础上多一段「子问题 → 来源」映射。

    fast 档的正文上限是 9000 字，直接前置会把用户的原问题挤出窗口——
    所以这里把上限抬高「映射自身的长度」，保证原问题与原摘录一段不少。
    """
    messages = analyze_messages(query, sources_block, literature_text, style)
    if subq_block:
        body = messages[1]["content"]
        messages[1]["content"] = (subq_block + "\n\n" + body)[:INPUT_CHAR_BUDGET + len(subq_block)]
    return messages


def reflect_messages(query: str, markdown: str, source_count: int,
                     style: str = "classic") -> list[dict]:
    """自查：喂全文（上限 4000 字）与来源条数，让它判断哪一节最弱。

    章节列表必须跟着骨架走——审稿人版只有三段，还拿四段的老列表去找「最弱的一节」
    就会定位不到，reflect 白跑一次调用。
    """
    user = (f"研究问题：{query[:200]}\n"
            f"可用联网来源：{source_count} 条\n"
            f"章节列表：{' / '.join(section_titles(style))}\n\n"
            f"报告全文：\n{markdown[:4000]}")
    return [{"role": "system", "content": REFLECT_SYSTEM}, {"role": "user", "content": user}]


def section_messages(query: str, section: str, sources_block: str,
                     evidence: str, weakness: str, style: str = "classic") -> list[dict]:
    """定向补写：只给这一节需要的材料，别把整份报告再喂一遍。"""
    lead = f"检索到的证据：\n{evidence[:2500]}\n\n" if evidence else ""
    user = (f"要重写的章节：{section}\n"
            f"上一版的问题：{weakness[:200] or '证据不足'}\n\n"
            f"{lead}{sources_block}\n\n研究问题：{query[:300]}")
    return [{"role": "system", "content": _section_system(section_titles(style))},
            {"role": "user", "content": user[:7000]}]


def subquestion_block(map_: dict[str, list[int]]) -> str:
    """子问题 → 来源编号的映射，写进提示词，让第三章的定位有依据可循。"""
    if not map_:
        return ""
    lines = [f"- {q}：来源 {'、'.join(f'[{i}]' for i in ids) if ids else '（无命中）'}"
             for q, ids in map_.items()]
    return "检索分工（每个子问题对应哪些来源编号）：\n" + "\n".join(lines)


def parse_json_object(content: str) -> dict[str, Any] | None:
    """从模型输出里取第一个 JSON 对象，容忍围栏与前后废话。失败返回 None，由调用方降级。"""
    import json
    import re
    if not content:
        return None
    fence = re.search(r"\{.*\}", content, re.S)
    for chunk in (m.group(0) for m in re.finditer(r"\{.*?\}", content, re.S)):
        try:
            data = json.loads(chunk)
            return data if isinstance(data, dict) else None
        except Exception:
            continue
    if fence:
        try:
            data = json.loads(fence.group(0))
            return data if isinstance(data, dict) else None
        except Exception:
            return None
    return None
