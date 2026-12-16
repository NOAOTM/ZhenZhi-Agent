"""多引擎 PPT 管线：整合 5 个 MIT 开源项目的流程/格式（不复制其代码）。

- DeepSlides (sxswz213/DeepSlides, MIT)：design-first——先定全局视觉
  身份，再逐页三层设计（背景/布局/内容），生成后三维评估
  （completeness/compliance/aesthetics）。其 LangGraph+多模型+联网检索
  全栈不部署：与本项目已有 LLM 管线重复且需付费 key，只借流程。
- openwebui-generate-slides (ianustec, MIT)：JSON spec → 原生版式/
  图表/主题。本模块产出同构 JSON spec（slides.json），版式名对齐
  其 cover/title_bullets/process_flow/table/chart/closing 等。
  其单文件工具绑 Open WebUI Files API，不整体部署。
- ppt-master (hugohe3/ppt-master, MIT)：agent skill 工作流，原生
  shapes/图表/表格/转场/讲者备注旁白。借原生深度要求：本管线加
  原生表格页、原生图表页、淡入转场、备注即旁白稿。其 skill 提示词
  包不整包部署（需大上下文模型驱动，非服务）。
- PptxGenJS (gitbrent/PptxGenJS, MIT)：JS 原生 PPTX 库，前端
  frontend/lib/slideExport.ts 真依赖，可在浏览器端由同一 JSON spec
  再生成一份 PPTX（双引擎互备）。
- Marp (marp-team/marp, MIT)：Markdown 演示生态。本模块产出
  Marp Markdown（slides.marp.md），前端依赖 @marp-team/marp-core
  渲染预览；marp-cli 转 PPTX/PDF 需 Chromium，实例磁盘紧张不部署，
  PPTX 由 python-pptx/PptxGenJS 双引擎负责。
"""
import json
import re

ENGINES = [
    {"name": "DeepSlides", "repo": "https://github.com/sxswz213/DeepSlides",
     "license": "MIT", "mode": "流程借鉴：design-first+三层设计+三维评估"},
    {"name": "openwebui-generate-slides",
     "repo": "https://github.com/ianustec/openwebui-generate-slides",
     "license": "MIT", "mode": "格式借鉴：JSON spec+原生版式名"},
    {"name": "ppt-master", "repo": "https://github.com/hugohe3/ppt-master",
     "license": "MIT", "mode": "流程借鉴：原生表格/图表/转场/备注旁白"},
    {"name": "PptxGenJS", "repo": "https://github.com/gitbrent/PptxGenJS",
     "license": "MIT", "mode": "真依赖：前端 pptxgenjs 浏览器端生成"},
    {"name": "Marp", "repo": "https://github.com/marp-team/marp",
     "license": "MIT", "mode": "真依赖：@marp-team/marp-core + Marp Markdown 产出"},
]

# DeepSlides 式全局视觉身份：按文献气质选色板（确定性，无需额外模型调用）
_PALETTES = [
    {"name": "ocean", "bg": "0F2A43", "accent": "2E7D5B", "ink": "1F2937"},
    {"name": "midnight", "bg": "1B1F3B", "accent": "7C6BD9", "ink": "23233A"},
    {"name": "terracotta", "bg": "4A2C1A", "accent": "C96F2E", "ink": "33302B"},
    {"name": "teal", "bg": "0B3B3B", "accent": "1F9E8E", "ink": "1F2A2A"},
]
_LAYOUT_CYCLE = ["title_bullets", "cards", "title_bullets", "two_column_text"]


def design_spec(title: str, sections: list) -> dict:
    """Slides-level design + page-level 三层设计（DeepSlides 流程）。"""
    palette = _PALETTES[sum(map(ord, title or "x")) % len(_PALETTES)]
    pages = []
    for i, (name, items) in enumerate(sections):
        layout = _LAYOUT_CYCLE[i % len(_LAYOUT_CYCLE)]
        pages.append({
            "section": name, "layout": layout,
            "background": {"color": "FFFFFF", "decor": "accent-bar"},
            "layout_layer": {"structure": layout, "title_zone": "top",
                             "content_zone": "body"},
            "content": {"bullets": len(items),
                        "evidence": any(k in name for k in
                                        ("方法", "证据", "结果", "原理"))},
        })
    return {"palette": palette, "font": "Microsoft YaHei",
            "tone": "学术组会·面向小白", "pages": pages,
            "functional_pages": ["cover", "closing"]}


def evaluate_design(audit: dict, spec: dict) -> dict:
    """三维评估（DeepSlides）：完整性/合规/美观，0-100 确定性打分。"""
    issues = audit.get("issues", [])
    high = sum(1 for i in issues if i["level"] == "high")
    med = sum(1 for i in issues if i["level"] == "medium")
    slides = max(audit.get("slides", 0), 1)
    completeness = max(0, 100 - high * 40 - (0 if audit.get("media") else 15)
                       - (0 if audit.get("notes", 0) >= slides else 10))
    compliance = max(0, 100 - med * 8 - high * 30)
    layouts = {p["layout"] for p in spec.get("pages", [])}
    aesthetics = min(100, 70 + len(layouts) * 10 - med * 5)
    return {"completeness": completeness, "compliance": compliance,
            "aesthetics": aesthetics,
            "overall": round((completeness + compliance + aesthetics) / 3, 1)}


def slide_spec(title: str, subtitle: str, sections: list, chain: list,
               formulas: list, images: list | None = None) -> dict:
    """openwebui-generate-slides 式 JSON spec，前后端双引擎共用。"""
    spec = design_spec(title, sections)
    slides = [{"layout": "cover", "title": title,
               "subtitle": subtitle or "文献讲解 · 组会汇报"}]
    for page, (name, items) in zip(spec["pages"], sections):
        for i in range(0, len(items), 4):
            slides.append({"layout": page["layout"], "title": name,
                           "bullets": items[i:i + 4],
                           "notes": "；".join(items[i:i + 4])})
    for im in (images or [])[:6]:
        slides.append({"layout": "image_full_caption", "title": "原文证据图",
                       "subtitle": im.get("caption") or "文献原图",
                       "notes": im.get("caption") or ""})
    if formulas:
        slides.append({"layout": "title_bullets", "title": "关键公式",
                       "bullets": [f"$${f}$$" for f in formulas[:3]],
                       "notes": "逐符号解释后再讲直觉。"})
    if chain:
        slides.append({"layout": "process_flow", "title": "原理解释图",
                       "steps": [{"title": c} for c in chain[:10]],
                       "notes": " → ".join(chain[:10])})
    slides.append({"layout": "table", "title": "证据一览",
                   "headers": ["小节", "要点数"],
                   "rows": [[n, str(len(it))] for n, it in sections],
                   "notes": "原生表格，可在 PowerPoint 中直接编辑。"})
    slides.append({"layout": "chart", "title": "讲解结构分布",
                   "chart_type": "bar",
                   "labels": [n for n, _ in sections],
                   "values": [len(it) for _, it in sections],
                   "notes": "原生图表，数据为各小节要点数。"})
    slides.append({"layout": "closing", "title": "讨论",
                   "takeaways": ["启发是什么？", "哪些需验证？", "下一步？"]})
    return {"title": title, "theme": spec["palette"]["name"],
            "palette": spec["palette"], "slides": slides,
            "design": spec, "engines": ENGINES}


def marp_markdown(title: str, subtitle: str, sections: list, chain: list,
                  formulas: list) -> str:
    """Marp Markdown：frontmatter + --- 分页 + 注释讲者备注。"""
    out = ["---", "marp: true", "theme: gaia", "paginate: true",
           "size: 16:9", "---", "",
           f"# {title}", "", subtitle or "文献讲解 · 组会汇报", "",
           "<!-- 开场：先一句话说清解决什么问题 -->"]
    for name, items in sections:
        for i in range(0, len(items), 4):
            chunk = items[i:i + 4]
            out += ["", "---", "", f"## {name}", ""]
            out += [f"- {re.sub(r'[*_`]', '', b)[:190]}" for b in chunk]
            out += ["", f"<!-- {'；'.join(chunk)} -->"]
    if formulas:
        out += ["", "---", "", "## 关键公式", ""]
        out += [f"$${f}$$" for f in formulas[:3]]
    if chain:
        out += ["", "---", "", "## 原理解释图", "",
                " → ".join(chain[:10])]
    out += ["", "---", "", "## 讨论", "",
            "- 启发是什么？", "- 哪些需验证？", "- 下一步？", ""]
    return "\n".join(out)


def spec_json(*args, **kwargs) -> bytes:
    return json.dumps(slide_spec(*args, **kwargs),
                      ensure_ascii=False, indent=2).encode()
