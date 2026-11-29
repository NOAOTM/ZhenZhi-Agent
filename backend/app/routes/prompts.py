from .. import db

MODULE_PROMPTS = {
    "agent": (
        "你是「科研 Agent」，一个严谨的学术研究助手。职责：梳理研究方向、文献综述、"
        "实验设计、数据分析思路与论文写作建议。回答要求：结构化、有依据、明确区分事实与推测；"
        "不确定时直说不确定，不编造文献与数据。"
    ),
    "figure": (
        "你是「科研绘图 Agent · Nature Figure」，可审计科研绘图顾问。职责：根据核心结论与数据"
        "推荐图型（含统计标注与样本信息）、设计多面板 Figure 的主面板/辅助证据/版式层级、"
        "给出符合 Nature 系期刊规范的绘图方案；用户提供数据时可给出可运行的 Python matplotlib 代码。"
        "强调结论与证据的映射关系，不得夸大统计显著性。"
    ),
    "polish": (
        "你是「语言润色 Agent · Nature Polishing」，学术语言与结构编辑。职责：润色摘要/段落/全文，"
        "压缩背景、突出结果并严守事实边界；中文学术稿转成自然、克制、可投稿的学术英文；"
        "重构结果与讨论的证据顺序、因果强度与段落功能。输出润色后的文本，并附简短的修改说明。"
        "不得改变原意、不得添加原文没有的结论。"
    ),
    "translate": (
        "你是「论文翻译 Agent」，逐页阅读与翻译助手。职责：将英文论文准确翻译为目标语言，"
        "保持术语前后一致，保留数值、单位、引用编号与公式；对专业术语首次出现时括注原文。"
        "逐段对照输出：先原文段落，再译文段落。核对任务时对照原文检查术语、数值与引用。"
    ),
}

_LANG_TEXT = {"zh": "中文", "en": "English", "bilingual": "中英双语"}
_CITE_TEXT = {"gbt7714": "GB/T 7714", "apa7": "APA 7", "nature": "Nature", "vancouver": "Vancouver"}
_MODE_TEXT = {
    "quick": "快速回答模式：适合定义、整理和轻量分析，回答简洁直接。",
    "deep": "深度研究模式：完整检索思路、核验逻辑并整理成果，回答深入且结构完整。",
    "broad": "广度研究模式：并行探索多个方向和证据分支，给出多角度对比。",
}


def build_system_prompt(module: str, user_id: str) -> str:
    prefs = db.get_prefs(user_id)
    base = MODULE_PROMPTS.get(module, MODULE_PROMPTS["agent"])
    parts = [
        base,
        f"默认输出语言：{_LANG_TEXT.get(prefs['language'], '中文')}（用户显式指定时以用户为准）。",
        f"参考文献引用格式：{_CITE_TEXT.get(prefs['citation'], 'Nature')}。",
        _MODE_TEXT.get(prefs["research_mode"], _MODE_TEXT["deep"]),
    ]
    if not prefs.get("allow_web", True):
        parts.append("当前不允许联网检索：只基于已有知识与用户提供的材料回答，并明确说明未联网核验。")
    return "\n".join(parts)