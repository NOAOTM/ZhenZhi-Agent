"""nature-skills 方法借鉴层（自写实现，注明来源）。

来源：Yuan1z0825/nature-skills（Apache-2.0）nature-reader / nature-paper2ppt。
该项目是给 AI 代理的 SKILL.md 提示词包，不是可部署服务；本模块只借鉴其
流程思想并自写代码，不复制其文案/脚本：
- source-map-first：全文先建稳定 ID 锚点（S 正文/C 图注/F 图/T 表/E 公式），
  后续讲义/PPT/问答都指回同一 ID，不编造出处。
- 公式交付前确定性校验：裸 LaTeX、未闭合 $$、伪数学写法必须检出。
- Terminology Ledger： recurring 术语台账，讲义与 PPT 用词一致。
- 不确定性如实标注（translation_notes），缺口不假装覆盖。
"""
from __future__ import annotations

import re
from collections import Counter

_BARE_LATEX = re.compile(r"\\(frac|sum|int|begin|end|sqrt|partial|nabla|infty|alpha|beta|gamma|delta|epsilon|lambda|mu|nu|pi|sigma|tau|phi|omega|cdot|times|leq|geq|neq|approx|rightarrow|left|right)\b")
_PSEUDO_MATH = re.compile(r"\([A-Za-z]_\d+\)")  # (I_0) 式伪数学
_TERM = re.compile(r"[A-Z][A-Za-z0-9]{2,}(?:[- ][A-Z][A-Za-z0-9]+)*|[\u4e00-\u9fff]{2,6}(?:模型|理论|效应|机制|方法|系统|场|态|数|率|度)")


def build_source_map(coverage: dict | None, figs: list | None = None,
                     paper_info: dict | None = None) -> dict:
    """由覆盖清单逐页清点生成稳定锚点 source_map（程序生成，不经模型）。"""
    blocks, eqs, fgs, tbs = [], [], [], []
    for e in (coverage or {}).get("per_page", []):
        page = e.get("page", 0)
        for i in range(e.get("chunks", 0)):
            blocks.append({"id": f"S{len(blocks)+1:03d}", "type": "body",
                           "page": page, "chunk_index_on_page": i + 1})
        for v in e.get("equations", []):
            eqs.append({"id": f"E{len(eqs)+1:03d}", "type": "equation",
                        "printed_number": v, "page": page})
        for v in e.get("figures", []):
            fgs.append({"id": f"F{len(fgs)+1:03d}", "type": "figure",
                        "printed_number": v, "page": page})
        for v in e.get("tables", []):
            tbs.append({"id": f"T{len(tbs)+1:03d}", "type": "table",
                        "printed_number": v, "page": page})
    assets = [{"index": i, "page": (f.get("page") if isinstance(f, dict) else None),
               "caption": (f.get("caption", "") if isinstance(f, dict) else "")}
              for i, f in enumerate(figs or [])]
    return {"paper_type": (paper_info or {}).get("label"),
            "complete": bool((coverage or {}).get("complete")),
            "missing_pages": (coverage or {}).get("missing_pages", []),
            "blocks": blocks, "equations": eqs, "figures": fgs,
            "tables": tbs, "figure_assets": assets,
            "counts": {"body": len(blocks), "equations": len(eqs),
                       "figures": len(fgs), "tables": len(tbs)}}


def validate_math(markdown: str) -> dict:
    """公式确定性校验：裸 LaTeX（不在 $...$ 内）、未闭合定界符、伪数学。"""
    text = markdown or ""
    issues = []
    if text.count("$$") % 2:
        issues.append({"severity": "high", "msg": "display 公式 $$ 未闭合"})
    stripped = re.sub(r"\$\$.+?\$\$", "", text, flags=re.S)
    stripped = re.sub(r"\$[^$\n]+?\$", "", stripped)
    stripped = re.sub(r"```.*?```", "", stripped, flags=re.S)
    for m in _BARE_LATEX.finditer(stripped):
        issues.append({"severity": "high",
                       "msg": f"裸 LaTeX 出现在正文：\\{m.group(1)}（应放进 $...$）"})
        if len(issues) >= 20:
            break
    for m in _PSEUDO_MATH.finditer(stripped):
        issues.append({"severity": "medium", "msg": f"伪数学写法 {m.group(0)}，应写成 $...$"})
        if len(issues) >= 30:
            break
    return {"ok": not any(i["severity"] == "high" for i in issues),
            "issues": issues,
            "display_equations": text.count("$$") // 2}


def terminology_ledger(markdown: str, limit: int = 40) -> list[dict]:
    """recurring 术语台账：出现≥3 次的术语，讲义/PPT 共用同一译法核对。"""
    counts = Counter(t.strip() for t in _TERM.findall(markdown or ""))
    return [{"term": t, "count": c} for t, c in counts.most_common(limit) if c >= 3]


def uncertainty_notes(coverage: dict | None, math_qa: dict) -> str:
    lines = ["# 不确定性与缺口说明（程序生成）", ""]
    cov = coverage or {}
    if cov.get("complete"):
        lines.append("- 全文覆盖：全部页已解析并分段精读，无缺页。")
    else:
        lines.append(f"- 全文覆盖未完全：缺页 {cov.get('missing_pages') or '无'}，"
                     f"截断 {'是' if cov.get('truncated') else '否'}，"
                     f"精读失败批次 {cov.get('failed_batches') or '无'}；"
                     "讲义不得假装覆盖缺口。")
    if math_qa.get("ok"):
        lines.append(f"- 公式校验：通过（display 公式 {math_qa['display_equations']} 个）。")
    else:
        lines.append("- 公式校验未通过，问题如下，交付前应修复：")
        lines += [f"  - [{i['severity']}] {i['msg']}" for i in math_qa["issues"]]
    return "\n".join(lines) + "\n"
