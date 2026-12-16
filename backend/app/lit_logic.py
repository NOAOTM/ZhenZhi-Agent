"""文献论证链拆解：按论文自身逻辑组织讲解，而非固定模板罗列。

借鉴 nature-paper2ppt（Apache-2.0，Yuan1z0825/nature-skills）的
「先读图注/摘要、按论文类型选叙事弧、证据当论据」流程，只借方法，
未复制其文案。核心改造：
1. 分阶段检索原文（问题/缺口/模型/推导/结果/证据/结论/局限），
   每阶段取原文片段并标注页码，覆盖全文而非只取最相关几段；
2. 提示词强制承接关系与证据—结论一一对应；
3. 生成后逻辑审计：章节顺序、承接句、证据对应、逻辑图一致性。
"""
import re

# (阶段名, 检索词, 承接箭头因果词) —— 顺序即论文论证链顺序
STAGES = [
    ("研究问题", "abstract introduction question problem motivation 研究问题 背景 动机", "问题暴露缺口"),
    ("已有缺口", "however limitation insufficient existing previous gap 然而 不足 缺口 已有工作", "缺口迫使建模"),
    ("模型与假设", "model assumption framework setup field coupling 模型 假设 框架 耦合 参数", "模型给出推导对象"),
    ("推导与方法链", "derive derivation method calculate effective potential 推导 方法 计算 有效势", "推导产生可检验量"),
    ("关键公式", "equation formula defined given 公式 定义 表达式", "公式量化判据"),
    ("关键结果", "result find show obtain parameter space 结果 发现 得到 参数空间", "结果需要证据支撑"),
    ("证据对应", "figure fig table shown plotted 证据 图 表 数值", "证据支撑结论"),
    ("结论", "conclusion summary conclude 结论 总结 表明", "结论仍有边界"),
    ("局限与未解问题", "limitation caveat future outlook open 局限 未解 未来 展望", ""),
]
STAGE_NAMES = [s[0] for s in STAGES]
ALIASES = {
    "研究背景与问题": "研究问题", "原理解释": "推导与方法链",
    "方法拆解": "推导与方法链", "关键证据与结果": "证据对应",
    "结论与贡献": "结论", "局限与存疑": "局限与未解问题",
}


def stage_of(section_name: str):
    name = re.sub(r"^[0-9０-９]+[.、\s]*", "", section_name or "").strip()
    if name in STAGE_NAMES:
        return name
    for alias, stage in ALIASES.items():
        if alias in name:
            return stage
    for stage in STAGE_NAMES:
        if stage in name:
            return stage
    return None


def argument_context(chunks, budget_tokens: int = 12000) -> str:
    """按论证阶段分桶取原文片段，拼成带阶段与页码的上下文。

    旧逻辑只按相关性取 ≤8 段/2600 token，43 页论文只剩碎片，
    模型只能套模板补齐。改为每阶段独立检索、全覆盖、按原文顺序，
    并强制带上开头（摘要/引言）与结尾（结论）片段。
    """
    if not chunks:
        return ""
    per_stage = max(600, budget_tokens // len(STAGES))
    picked = {}

    def take(stage, c):
        entry = picked.setdefault(c.get("i", id(c)), ([], c))
        if stage not in entry[0]:
            entry[0].append(stage)

    take("研究问题", chunks[0])
    if len(chunks) > 1:
        take("研究问题", chunks[1])
    take("结论", chunks[-1])
    for stage, query, _arrow in STAGES:
        terms = [t.lower() for t in query.split() if len(t) > 1]
        scored = []
        for c in chunks:
            low = (c.get("text") or "").lower()
            s = sum(min(low.count(t), 4) for t in terms)
            if stage in ("证据对应", "关键公式") and re.search(
                    r"fig\.|figure|table|eq\.|equation", low):
                s += 3
            if s:
                scored.append((s, c))
        scored.sort(key=lambda x: (-x[0], x[1].get("i", 0)))
        used = 0
        for _s, c in scored:
            t = c.get("tokens") or max(50, len(c.get("text", "")) // 3)
            if used and used + t > per_stage:
                continue
            take(stage, c)
            used += t
            if used >= per_stage:
                break
    lines = ["以下原文按论文论证链分阶段节选（阶段名是组织线索，"
             "内容以原文为准；〔第N页〕为出处页码，讲解时必须标注）："]
    for _i, (stages, c) in sorted(picked.items(),
                                   key=lambda kv: kv[1][1].get("i", 0)):
        lines.append(f"\n【阶段：{'/'.join(stages)}】"
                     f"〔第 {c.get('page', '?')} 页〕\n{c.get('text', '')}")
    return "\n\n".join(lines)


PROMPT = (
    "你是文献讲解专家，像组会汇报人一样按这篇论文自身的论证链讲清它，"
    "不是套固定模板罗列知识点。仅依据用户提供的分阶段原文节选输出 Markdown，"
    "面向知识小白：术语首次出现用一句话解释，可用一个生活类比建立直觉，"
    "但类比必须服务于论证链，不能代替推导。"
    "先在心里画出论证链再写：研究问题→已有缺口→模型与假设→推导与方法链→"
    "关键公式→关键结果→证据对应→结论→局限与未解问题。"
    "依次用二级标题分节，标题必须正是：## 一句话讲清、## 研究问题、## 已有缺口、"
    "## 模型与假设、## 推导与方法链、## 关键公式、## 关键结果、## 证据对应、"
    "## 结论、## 局限与未解问题、## 论证逻辑图。"
    "每节第一条必须是承接句，格式「- 承接：因为上一节……，所以本节必须……；"
    "本节推出……，下一步才能……」（一句话讲清节写承接：全文要回答的问题是……）。"
    "承接句要写清为什么需要这一步、这一步推出什么，禁止只写「下面介绍」。"
    "每节其余 3-5 条要点，每条 60-120 字，紧扣本节在链条中的角色，"
    "不要每节都套「是什么/为什么/怎么做/意义」同一组维度重复罗列；"
    "关键数值、参数、图号、公式编号、页码只要原文有就写进要点并标注〔第N页〕。"
    "推导与方法链节按原文顺序编号写清每一步的输入、操作与输出，"
    "以及这一步为什么能推出下一步；原文跳步处写明「原文未提及中间步骤」。"
    "关键公式节：每个公式单独一行 $$...$$，其后逐符号解释（符号—含义—量级或作用），"
    "并写清它在推导链中的作用（由哪一步得到、代入哪里、决定哪个判据），"
    "再补参数变化时结果如何变；原文无公式写「原文未提及」。"
    "证据对应节逐条写成「证据→结论」对应：每条以「Fig.N（第N页）→ 支撑结论：……」"
    "或「表N/公式(N)（第N页）→ 支撑结论：……」开头，"
    "逐图讲横纵轴、曲线或分组、关键数值/趋势，再说它为什么能支撑该结论；"
    "没有对应证据的结论要明说「原文未给出直接证据」。"
    "结论节只收束前面已推出的结论，不引入新内容；"
    "局限与未解问题节区分作者自述局限与原文未回答的问题。"
    "最后一节论证逻辑图只放一个 ```mermaid 代码块：flowchart TD，"
    "节点必须与正文章节同名同序（研究问题、已有缺口、模型与假设、推导与方法链、"
    "关键公式、关键结果、证据对应、结论、局限与未解问题），"
    "箭头带因果词，如 A[\"研究问题\"] -->|\"问题暴露缺口\"| B[\"已有缺口\"]，"
    "标签内禁用括号、冒号、分号。逻辑图是正文的地图，不是装饰。"
    "正文除块公式外不要写 LaTeX 命令，符号直接用 Unicode（如 Φ、λ、μ）。"
    "不得编造文本中不存在的数据或结论；信息不足写明「原文未提及」。")


def audit_logic(markdown: str) -> dict:
    """逻辑审计：顺序/承接/证据对应/公式作用/逻辑图一致性。"""
    from .ppt_legacy import parse_sections
    _title, sections, chain = parse_sections(markdown)
    issues = []
    present = [(stage_of(n), n, items) for n, items in sections]
    stages = [s for s, _n, _i in present if s]
    for stage in STAGE_NAMES:
        if stage not in stages:
            issues.append({"level": "high", "msg": f"缺论证阶段：{stage}"})
    order = [STAGE_NAMES.index(s) for s in stages]
    if order != sorted(order):
        issues.append({"level": "high",
                       "msg": f"章节顺序与论证链不一致：{'→'.join(stages)}"})
    for stage, name, items in present:
        if not stage:
            continue
        if not any("承接" in it for it in items):
            issues.append({"level": "high",
                           "msg": f"「{name}」缺承接句（为什么需要这一步/推出什么）"})
    by_stage = {s: items for s, _n, items in present if s}
    ev = " ".join(by_stage.get("证据对应", []))
    if ev:
        if not re.search(r"Fig\.?\s*\d|图\s*\d|表\s*\d|公式\s*\(?\d", ev):
            issues.append({"level": "high", "msg": "证据对应节未点名图/表/公式编号"})
        if "第" not in ev or "页" not in ev:
            issues.append({"level": "medium", "msg": "证据对应节未标注出处页码"})
        if "支撑" not in ev and "→" not in ev:
            issues.append({"level": "high", "msg": "证据未与结论一一对应（缺「支撑结论」）"})
        if not re.search(r"轴|趋势|曲线|数值|分组", ev):
            issues.append({"level": "medium",
                           "msg": "证据节未逐图讲轴/趋势/数值"})
    fo = " ".join(by_stage.get("关键公式", []))
    if fo and "原文未提及" not in fo:
        if not re.search(r"推导|代入|判据|决定|作用", fo):
            issues.append({"level": "medium",
                           "msg": "关键公式未写在推导链中的作用"})
    if chain:
        chain_stages = [stage_of(c) or c for c in chain]
        expected = [s for s in STAGE_NAMES if s in stages]
        got = [c for c in chain_stages if c in STAGE_NAMES]
        if got != expected:
            issues.append({"level": "high",
                           "msg": f"逻辑图节点与正文章节不一致：图={'→'.join(got)}"
                                  f" 正文={'→'.join(expected)}"})
    else:
        issues.append({"level": "high", "msg": "缺论证逻辑图"})
    return {"ok": not any(i["level"] == "high" for i in issues),
            "stages": stages, "chain": chain, "issues": issues}
