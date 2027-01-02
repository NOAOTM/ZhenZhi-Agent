"""文献详细拆解管线（WorkBuddy 方案落地，2026-12-17）。

流程：讲解 Markdown（模型按论证链生成）→ NotesIR（单一事实源）
→ 详细讲义 PDF（lecture.pdf）+ 基于讲义的故事板 PPT（report.pptx）。
四条铁律：证据绑定（claim 挂 Eq./Fig./页码引用）、数字锁（数值台账只收
正文已出现的数字）、双通道标注（fact/inferred/unverified）、
附录 C/D/E/F 由程序 Join 自动生成，不交给模型。
模板 T1 章目标/T2 逐字引用/T3 推导补步/T4 图卡/T5 坑/T6 数值台账/
T7 结论状态/T8 术语符号——从讲解正文中抽取填充，抽不到如实留空。
"""
import html
import io
import re

_EQ = re.compile(r"(?:Eq\.?|式|公式)\s*\(?\s*(\d{1,3})\s*\)?")
_FIG = re.compile(r"(?:Fig\.?|图)\s*(\d{1,2})")
_NUM = re.compile(r"-?\d+\.\d+(?:[eE][-+]?\d+)?|-?\d{3,}")
_PAGE = re.compile(r"(?:第\s*(\d+)\s*页|p\.?\s*(\d+))")
_BOLD = re.compile(r"\*\*([^*]{2,30})\*\*")


def _sections(md):
    parts, cur = [], {"title": "导读", "lines": []}
    for line in md.splitlines():
        m = re.match(r"^#{1,3}\s+(.*)", line)
        if m:
            if cur["lines"]:
                parts.append(cur)
            cur = {"title": m.group(1).strip(), "lines": []}
        else:
            cur["lines"].append(line)
    if cur["lines"]:
        parts.append(cur)
    return [{"title": p["title"], "text": "\n".join(p["lines"]).strip()}
            for p in parts]


def _channel(sent):
    if any(k in sent for k in ("未能确认", "论文未给", "未提及", "无法核对")):
        return "unverified"
    if any(k in sent for k in ("我们补", "我们的理解", "推断", "类比", "可以理解为")):
        return "inferred"
    return "fact"


def build_notes_ir(markdown, paper_info=None, figures=None):
    secs = _sections(markdown or "")
    chapters, claims, numbers, pitfalls, conclusions = [], [], [], [], []
    glossary = {}
    for ci, sec in enumerate(secs):
        blocks, questions = [], []
        for para in re.split(r"\n\s*\n", sec["text"]):
            para = para.strip()
            if not para:
                continue
            kind = "body"
            if "坑" in para[:12]:
                kind = "T5_pitfall"
                pitfalls.append({"chapter": sec["title"], "text": para[:300]})
            elif para.startswith(("结论", "**结论")):
                kind = "T7_conclusion"
                conclusions.append({"chapter": sec["title"], "text": para[:300]})
            elif "这一步是我们补" in para or "推导" in para[:20]:
                kind = "T3_derivation"
            elif _FIG.search(para) and len(para) < 600:
                kind = "T4_figcard"
            blocks.append({"type": kind, "text": para})
            for sent in re.split(r"(?<=[。；])", para):
                sent = sent.strip(" -*")
                if len(sent) < 8:
                    continue
                refs = (["Eq.(%s)" % n for n in _EQ.findall(sent)] +
                        ["Fig.%s" % n for n in _FIG.findall(sent)] +
                        ["p.%s" % (a or b) for a, b in _PAGE.findall(sent)])
                if refs or _NUM.search(sent) or _channel(sent) != "fact":
                    claims.append({"claim_id": "C-%d-%d" % (ci, len(claims)),
                                   "chapter": sec["title"], "text": sent[:240],
                                   "channel": _channel(sent),
                                   "source_refs": sorted(set(refs))})
                for n in _NUM.findall(sent):
                    numbers.append({"quantity": sent[:60], "value": n,
                                    "chapter": sec["title"],
                                    "provenance": _channel(sent)})
            for term in _BOLD.findall(para):
                glossary.setdefault(term, {"term": term,
                                           "first_chapter": sec["title"],
                                           "context": para[:120]})
        for line in sec["text"].splitlines():
            if line.strip().endswith(("？", "?")) and len(line.strip()) < 80:
                questions.append(line.strip(" -*#"))
        chapters.append({"no": ci, "title": sec["title"],
                         "goal": (blocks[0]["text"][:160] if blocks else ""),
                         "questions": questions[:5], "blocks": blocks})
    figs = [{"fig_id": "Fig.%s" % (i + 1),
             "caption": (f.get("caption") or "")[:200] if isinstance(f, dict) else "",
             "page": f.get("page") if isinstance(f, dict) else None}
            for i, f in enumerate(figures or [])]
    ir = {"meta": {"paper_type": (paper_info or {}).get("label", ""),
                   "audience": "普通用户/本科基础自学",
                   "source": "WorkBuddy方案: 文献→详细讲义PDF→基于PDF的PPT"},
          "chapters": chapters, "claims": claims, "figures": figs,
          "appendices": {
              "B_glossary": sorted(glossary.values(), key=lambda g: g["term"])[:80],
              "C_cross_ref": [{"claim": c["claim_id"], "chapter": c["chapter"],
                               "refs": c["source_refs"]} for c in claims if c["source_refs"]][:100],
              "D_numeric_ledger": numbers[:60],
              "E_inferred": [c for c in claims if c["channel"] == "inferred"][:40],
              "F_unverified": [c for c in claims if c["channel"] == "unverified"][:40],
              "pitfalls": pitfalls, "conclusions": conclusions}}
    ir["qa"] = qa_gates(ir)
    return ir


def qa_gates(ir):
    ch = ir["chapters"]
    claims = ir["claims"]
    bound = [c for c in claims if c["source_refs"]]
    return {"G1_chapters": len(ch),
            "G1_claims": len(claims),
            "G2_evidence_bound_ratio": round(len(bound) / len(claims), 3) if claims else 0,
            "G2_unverified": len(ir["appendices"]["F_unverified"]),
            "G3_numeric_ledger": len(ir["appendices"]["D_numeric_ledger"]),
            "figures": len(ir["figures"]),
            "ok": bool(ch) and len(claims) >= 1}


def notes_to_markdown(ir):
    """讲义 Markdown：封面式导读 + 章节 + 自动附录（PDF 渲染输入）。"""
    out = ["# 文献详细拆解讲义", "",
           "> 面向普通用户：先给结论，再逐章拆解；推断与未能确认均已标注。", ""]
    if ir["appendices"]["conclusions"]:
        out += ["## 一句话先知道结论", ""]
        out += ["- " + c["text"] for c in ir["appendices"]["conclusions"][:5]] + [""]
    for ch in ir["chapters"]:
        out += ["## " + ch["title"], ""]
        if ch["questions"]:
            out += ["**本章要回答的问题**"] + ["- " + q for q in ch["questions"]] + [""]
        for b in ch["blocks"]:
            prefix = {"T5_pitfall": "> ⚠ **坑**：", "T7_conclusion": "> **结论**：",
                      "T3_derivation": "> **推导补步**："}.get(b["type"], "")
            out += [prefix + b["text"], ""]
    ap = ir["appendices"]
    out += ["## 附录B 术语表", "", "| 术语 | 首次出现 | 上下文 |", "|---|---|---|"]
    out += ["| %s | %s | %s |" % (g["term"], g["first_chapter"],
            g["context"].replace("|", " ")[:60]) for g in ap["B_glossary"][:40]]
    out += ["", "## 附录C 证据对照（claim ↔ 论文引用）", "",
            "| claim | 章节 | 引用 |", "|---|---|---|"]
    out += ["| %s | %s | %s |" % (c["claim"], c["chapter"], ", ".join(c["refs"]))
            for c in ap["C_cross_ref"][:40]]
    out += ["", "## 附录D 数值台账", "", "| 数值 | 出处章节 | 通道 |", "|---|---|---|"]
    out += ["| %s | %s | %s |" % (n["value"], n["chapter"], n["provenance"])
            for n in ap["D_numeric_ledger"][:40]]
    out += ["", "## 附录E 推断（非论文原话）", ""]
    out += ["- " + c["text"] for c in ap["E_inferred"][:20]] or ["- 无"]
    out += ["", "## 附录F 未能确认", ""]
    out += ["- " + c["text"] for c in ap["F_unverified"][:20]] or ["- 无"]
    return "\n".join(out)


def build_storyboard(ir):
    """讲义→PPT 故事板：一页一核心，标题即结论，备注层放讲稿。"""
    slides = [{"type": "cover", "title": "文献详细拆解",
               "bullets": [c["text"][:60] for c in ir["appendices"]["conclusions"][:4]],
               "notes": "先给结论，再逐章拆解。", "source": "讲义导读"}]
    for ch in ir["chapters"]:
        bullets = []
        for b in ch["blocks"]:
            first = re.split(r"(?<=[。；])", b["text"])[0].strip(" -*#>")
            if 8 <= len(first) <= 90:
                bullets.append(first[:60])
            if len(bullets) >= 5:
                break
        slides.append({"type": "chapter", "title": ch["title"][:40],
                       "bullets": bullets or [ch["goal"][:60]],
                       "notes": ("本章问题：" + "；".join(ch["questions"]) +
                                 "。讲稿要点：" + ch["goal"])[:400],
                       "source": "讲义章节：" + ch["title"]})
    for ch in ir["chapters"]:
        qs=ch.get("questions") or []
        bl=[str(b) for b in (ch.get("blocks") or [])][:4]
        slides.append({"kind":"bullets","title":ch["title"]+"：证据与问题","bullets":([f"要点：{b[:90]}" for b in bl]+[f"思考：{q}" for q in qs[:2]]) or ["结合讲义对应章节复核证据链"],"notes":"来源："+",".join(str(x) for x in ch.get("claim_ids") or [])})
    for p in ir["appendices"]["pitfalls"][:3]:
        slides.append({"type": "pitfall", "title": "坑：易错点",
                       "bullets": [p["text"][:80]], "notes": p["text"][:300],
                       "source": "讲义 " + p["chapter"]})
    slides.append({"type": "closing", "title": "结论与可信度",
                   "bullets": ["证据绑定率 %.0f%%" % (ir["qa"]["G2_evidence_bound_ratio"] * 100),
                               "数值台账 %d 条" % ir["qa"]["G3_numeric_ledger"],
                               "未能确认 %d 条（见讲义附录F）" % ir["qa"]["G2_unverified"]],
                   "notes": "完整推导与表格见讲义 PDF 附录。", "source": "讲义附录C/D/F"})
    return slides


def build_pptx_from_notes(ir, images=None):
    """python-pptx 渲染故事板；公式/原图复用讲义资产，页脚可追溯。"""
    from pptx import Presentation
    from pptx.util import Inches, Pt
    prs = Presentation()
    prs.slide_width, prs.slide_height = Inches(13.33), Inches(7.5)
    blank = prs.slide_layouts[6]
    img_iter = iter([i for i in (images or []) if isinstance(i, dict) and i.get("data")])
    for s in build_storyboard(ir):
        slide = prs.slides.add_slide(blank)
        tb = slide.shapes.add_textbox(Inches(0.6), Inches(0.4), Inches(12), Inches(1))
        tf = tb.text_frame; tf.word_wrap = True
        tf.text = s["title"]
        tf.paragraphs[0].font.size = Pt(32); tf.paragraphs[0].font.bold = True
        body = slide.shapes.add_textbox(Inches(0.6), Inches(1.6), Inches(7.6), Inches(5))
        bf = body.text_frame; bf.word_wrap = True
        for i, b in enumerate(s["bullets"][:5]):
            p = bf.paragraphs[0] if i == 0 else bf.add_paragraph()
            p.text = "• " + b; p.font.size = Pt(20); p.space_after = Pt(12)
        if s["type"] == "chapter":
            img = next(img_iter, None)
            if img:
                try:
                    slide.shapes.add_picture(io.BytesIO(img["data"]),
                                             Inches(8.6), Inches(1.6),
                                             width=Inches(4.1))
                except Exception:
                    pass
        foot = slide.shapes.add_textbox(Inches(0.6), Inches(7.0), Inches(12), Inches(0.4))
        foot.text_frame.text = "来源：" + s["source"]
        foot.text_frame.paragraphs[0].font.size = Pt(11)
        slide.notes_slide.notes_text_frame.text = s["notes"]
    buf = io.BytesIO(); prs.save(buf)
    return buf.getvalue()
