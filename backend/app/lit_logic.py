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


# 论文类型分类（借鉴 nature-paper2ppt「先分类再选叙事弧」的方法，
# 关键词与弧线文案为本项目自写）：类型不同，讲解的叙事重心不同——
# 发现型先立主张再排他，方法型重对比与消融，临床型重终点与安全性。
# 关键词分强（短语，权重3）/弱（单词，权重1）两档，计数封顶防长文刷分。
PAPER_TYPES = {
    "discovery": {
        "label": "发现型",
        "strong": ["we report", "first observation", "first evidence",
                   "evidence for", "discovery of", "we discover",
                   "首次观测", "首次发现", "发现了"],
        "weak": ["observation", "detection", "phenomenon", "anomaly",
                 "观测", "探测", "现象", "反常"],
        "arc": ["现象或反常", "排除已知解释", "关键证据", "机制解释",
                "意义与边界"],
        "emphasis": ["研究问题", "证据对应", "结论"],
        "advice": "先把核心主张说在前面，再逐条排除已知解释；"
                  "证据对应节要讲清每张图排除了什么、留下了什么。",
        "must_mention": ["证据", "机制"],
    },
    "methods": {
        "label": "方法型",
        "strong": ["we propose", "we present a method", "state-of-the-art",
                   "outperforms", "benchmark", "ablation",
                   "提出一种", "提出的方法", "消融实验", "基准测试"],
        "weak": ["algorithm", "pipeline", "framework", "method",
                 "算法", "流程", "框架", "方法"],
        "arc": ["现有痛点", "核心想法", "算法与流程", "对比实验",
                "消融与适用范围"],
        "emphasis": ["已有缺口", "推导与方法链", "关键结果"],
        "advice": "推导与方法链节按输入—操作—输出拆步；关键结果节必须"
                  "与已有方法同口径对比（好多少、代价是什么），"
                  "有消融实验就讲清每个部件的贡献。",
        "must_mention": ["对比", "基准"],
    },
    "resource": {
        "label": "资源型",
        "strong": ["we present a dataset", "database", "data resource",
                   "publicly available", "atlas of",
                   "数据集", "数据库", "公开可用", "数据资源"],
        "weak": ["dataset", "catalog", "atlas", "resource", "survey",
                 "图谱", "目录", "资源", "样本库"],
        "arc": ["数据缺口", "构建流程", "覆盖与质量", "用法示例",
                "维护与局限"],
        "emphasis": ["已有缺口", "模型与假设", "关键结果"],
        "advice": "讲清数据从哪来、覆盖什么、质量如何校验；关键结果节"
                  "报覆盖规模与质量指标，并给一个具体用法示例。",
        "must_mention": ["数据", "覆盖"],
    },
    "clinical": {
        "label": "临床型",
        "strong": ["clinical trial", "randomized", "placebo", "patients with",
                   "primary endpoint", "cohort study",
                   "临床试验", "随机对照", "安慰剂", "主要终点", "患者"],
        "weak": ["clinical", "patient", "therapy", "treatment", "survival",
                 "临床", "治疗", "疗效", "生存率"],
        "arc": ["临床问题", "研究设计与人群", "主要终点结果", "安全性",
                "适用人群与边界"],
        "emphasis": ["模型与假设", "关键结果", "局限与未解问题"],
        "advice": "模型与假设节讲清研究设计、纳入人群与对照；关键结果节"
                  "报主要终点的效应量与不确定度，并单列安全性；"
                  "结论不得外推到未研究人群。",
        "must_mention": ["患者", "终点"],
    },
    "materials": {
        "label": "材料型",
        "strong": ["synthesis of", "perovskite", "semiconductor",
                   "crystal structure", "thin film",
                   "合成", "钙钛矿", "半导体", "晶体结构", "薄膜"],
        "weak": ["material", "crystal", "alloy", "catalyst", "polymer",
                 "材料", "晶体", "合金", "催化", "聚合物"],
        "arc": ["性能瓶颈", "设计与合成", "结构表征", "性能证据",
                "稳定性与应用"],
        "emphasis": ["模型与假设", "证据对应", "关键结果"],
        "advice": "证据对应节把表征图（结构/形貌）与性能图分开讲："
                  "前者证明做出来了，后者证明性能到了；"
                  "关键结果节报性能数值与稳定性/重复性。",
        "must_mention": ["合成", "性能"],
    },
    "theory": {
        "label": "理论型",
        "strong": ["we derive", "effective potential", "phase transition",
                   "sphaleron", "monopole", "lagrangian", "boundary condition",
                   "有效势", "相变", "球子", "单极子", "拉氏量", "边界条件"],
        "weak": ["theoretical", "symmetry", "topological", "coupling",
                 "parameter space", "理论", "对称性", "拓扑", "耦合", "参数空间"],
        "arc": ["物理问题", "模型与对称性", "拓扑构造与推导",
                "数值结果与判据", "唯象约束与未解问题"],
        "emphasis": ["模型与假设", "推导与方法链", "关键公式", "关键结果"],
        "advice": "这是理论推导型论文，不是综述：不要画领域地图或谈共识分歧。"
                  "模型节写清新增场/表示/超荷与对称性破缺图样；推导节按原文"
                  "编号步骤写满（可6-8条），每步标输入、操作、输出与公式编号；"
                  "关键公式节至少3个公式逐符号解释并写清判据（如指数压低、"
                  "阈值、能量/质量定义）；关键结果逐条报无量纲量与物理量数值、"
                  "参数取值和与标准模型/旧结果的相对变化；证据节逐图讲参数扫描"
                  "的轴、等高线与结论；局限节区分作者声明的近似（领头阶、"
                  "平衡假设、推迟到未来工作）与复现所需输入、方程和数值方法。",
        "must_mention": ["推导", "判据"],
    },
    "review": {
        "label": "综述型",
        "strong": ["in this review", "this review", "a review of",
                   "recent advances", "本文综述", "研究进展", "综述"],
        "weak": ["review", "overview", "perspective", "outlook",
                 "述评", "展望", "前沿"],
        "arc": ["领域地图", "共识与分歧", "代表性证据", "未解问题",
                "展望"],
        "emphasis": ["已有缺口", "证据对应", "局限与未解问题"],
        "advice": "不要把综述讲成单篇论文：已有缺口节画领域地图，"
                  "证据对应节区分学界共识与仍有分歧之处，"
                  "结论只收束共识，分歧留给未解问题节。",
        "must_mention": ["共识", "未解"],
    },
}
PAPER_TYPE_NAMES = list(PAPER_TYPES)


def classify_paper(text: str, title: str = "") -> dict:
    """关键词启发式判定论文类型，返回类型/置信度/叙事弧建议。

    标题命中权重翻倍；每词计数封顶 4。无命中时回退 discovery
    且置信度 low（讲解按通用论证链走，不假装判定成功）。
    """
    low = (text or "").lower()
    title_low = (title or "").lower()
    scores, matched = {}, {}
    for ptype, spec in PAPER_TYPES.items():
        score, hits = 0, []
        for weight, terms in ((3, spec["strong"]), (1, spec["weak"])):
            for term in terms:
                t = term.lower()
                if t.isascii():
                    pat = r"\b" + re.escape(t) + r"\b"
                    n = len(re.findall(pat, low))
                    n_title = len(re.findall(pat, title_low))
                else:
                    n, n_title = low.count(t), title_low.count(t)
                if n or n_title:
                    hits.append(term)
                    score += weight * (min(n, 4) + 2 * min(n_title, 2))
        scores[ptype], matched[ptype] = score, hits
    ranked = sorted(scores.items(), key=lambda kv: -kv[1])
    best, best_score = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0
    if best_score == 0:
        best, confidence = "discovery", "low"
    elif best_score >= 9 and best_score >= 2 * second:
        confidence = "high"
    elif best_score >= 4 and best_score > second:
        confidence = "medium"
    else:
        confidence = "low"
    spec = PAPER_TYPES[best]
    return {"type": best, "label": spec["label"], "confidence": confidence,
            "scores": scores, "matched_keywords": matched[best][:8],
            "narrative_arc": spec["arc"], "emphasis_stages": spec["emphasis"],
            "advice": spec["advice"]}


DEEP_NOTES_RULE = (
    '【详细拆解讲义标准（WorkBuddy方案）】目标是生成普通用户能看懂的详细讲义，再据此做PPT；正文必须是讲义本身，严禁只输出PPT结构设计、页码安排或配图建议，PPT文件由系统在讲义完成后自动生成：每节先给本章要回答的问题；抽象概念先给物理图像/类比再给形式定义；论文跳步处补中间步骤并标注「这一步是我们补的」；每节至少一个「坑」易错点；关键断言挂Eq./Fig./页码引用，数值原样抄录不得编造；论文没写清的写「未能确认」，推断标注「我们的理解」；节末给编号结论。')


def prompt_for(paper_info: dict | None = None) -> str:
    """讲解提示词：基础论证链 + 按论文类型注入叙事弧（不改章节标题/顺序）。"""
    if not paper_info or paper_info.get("type") not in PAPER_TYPES:
        return PROMPT + DEEP_NOTES_RULE
    spec = PAPER_TYPES[paper_info["type"]]
    return PROMPT + DEEP_NOTES_RULE + (
        f"【论文类型与叙事弧】本篇判定为{spec['label']}论文"
        f"（{paper_info['type']}，置信度 {paper_info.get('confidence', '?')}，"
        f"命中词：{'、'.join(paper_info.get('matched_keywords') or ['无'])}）。"
        f"叙事弧按「{'→'.join(spec['arc'])}」组织重心，"
        f"重点展开{'、'.join(spec['emphasis'])}节（要点写满、数值图号齐全），"
        "其余节不删节但可精简；章节标题与顺序仍严格按上文九阶段，"
        "叙事弧只决定每节的讲述角度与详略。"
        f"本类型讲法：{spec['advice']}"
        "一句话讲清节先点明论文类型与核心主张，再进入论证链。")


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


def argument_context(chunks, budget_tokens: int = 8000) -> str:
    """按论证阶段分桶取原文片段，拼成带阶段与页码的上下文。

    旧逻辑只按相关性取 ≤8 段/2600 token，43 页论文只剩碎片，
    模型只能套模板补齐。改为每阶段独立检索、全覆盖、按原文顺序，
    并强制带上开头（摘要/引言）与结尾（结论）片段。
    """
    if not chunks:
        return ""
    total_tokens = sum(c.get("tokens") or max(50, len(c.get("text", "")) // 3)
                       for c in chunks)
    if total_tokens <= budget_tokens:
        lines = ["以下为文献全文（按原文顺序，〔第N页〕为出处页码，讲解时必须标注）："]
        for c in sorted(chunks, key=lambda x: x.get("i", 0)):
            lines.append(f"\n〔第 {c.get('page', '?')} 页〕\n{c.get('text', '')}")
        return "\n\n".join(lines)
    # 整页 chunk 太大（理论论文一页约1300 token）会把每阶段预算吃光，
    # 26页只覆盖9页、推导页全丢。先按段落切成约450 token子块再选，
    # 页码随子块保留，覆盖面与速度兼顾。
    split = []
    for c in chunks:
        text = c.get("text") or ""
        if len(text) <= 1400:
            split.append(c); continue
        buf = ""
        for para in text.split("\n"):
            if buf and len(buf) + len(para) > 1300:
                split.append({**c, "text": buf,
                              "i": len(split), "tokens": max(50, len(buf)//3)})
                buf = para
            else:
                buf = (buf + "\n" + para) if buf else para
        if buf.strip():
            split.append({**c, "text": buf,
                          "i": len(split), "tokens": max(50, len(buf)//3)})
    chunks = split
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
        covered = {c.get("page") for _st, c in picked.values()}
        scored.sort(key=lambda x: (-(x[0] + (2 if x[1].get("page")
                                            not in covered else 0)),
                                   x[1].get("i", 0)))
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


def coverage_batches(chunks, budget_tokens: int = 6500):
    """把全部 chunk 按原文顺序切批，保证每段恰好进入一次全文精读。"""
    batches, cur, used = [], [], 0
    for c in sorted(chunks or [], key=lambda x: x.get("i", 0)):
        t = c.get("tokens") or max(50, len(c.get("text", "")) // 3)
        if cur and used + t > budget_tokens:
            batches.append(cur)
            cur, used = [], 0
        cur.append(c)
        used += t
    if cur:
        batches.append(cur)
    return batches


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
    "每节其余 3-4 条要点，每条 50-90 字，紧扣本节在链条中的角色，"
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
    "每节至少写出一个原文硬信息（数值/参数/图号/公式编号/页码），没有就写明原文未提及，禁止空泛套话凑数。"
    "模型与假设节补一张原理解释：用生活类比讲清核心机制，再回扣原文参数，类比与原文不一致处必须指出。"
    "关键结果节逐条写数值、单位、不确定度或适用范围，并与已有缺口节的旧结果对比（变好多少/仍差多少）。"
    "不得编造文本中不存在的数据或结论；信息不足写明「原文未提及」。")


def audit_logic(markdown: str, paper_info: dict | None = None) -> dict:
    """逻辑审计：顺序/承接/证据对应/公式作用/逻辑图一致性。

    传入 classify_paper 的结果时，审计输出带论文类型与叙事弧，
    并按类型查必讲要素（如临床型须提患者与终点）；缺失记 medium，
    不单独判失败——类型判定本身是启发式，不能反过来卡死讲解。
    """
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
    result = {"ok": not any(i["level"] == "high" for i in issues),
              "stages": stages, "chain": chain, "issues": issues}
    if paper_info and paper_info.get("type") in PAPER_TYPES:
        spec = PAPER_TYPES[paper_info["type"]]
        result["paper_type"] = {
            "type": paper_info["type"], "label": spec["label"],
            "confidence": paper_info.get("confidence"),
            "matched_keywords": paper_info.get("matched_keywords", []),
            "narrative_arc": spec["arc"],
            "emphasis_stages": spec["emphasis"]}
        for term in spec["must_mention"]:
            if term not in (markdown or ""):
                issues.append({
                    "level": "medium",
                    "msg": f"{spec['label']}论文讲解未提及「{term}」"
                           f"（叙事弧：{'→'.join(spec['arc'])}）"})
    return result
