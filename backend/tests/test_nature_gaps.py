"""nature-paper2ppt 方法补缺口的测试：论文分类/叙事弧、asset manifest、
QA 报告、chart nature 风格。借鉴方法（Apache-2.0），文案自写。"""
import sys
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
from app import chart_render, lit_logic, ppt_report

PNG = bytes.fromhex(
    '89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489'
    '0000000a49444154789c6360000000020001e221bc330000000049454e44ae426082')
MD = """# 标题
## 证据对应
- Fig.1（第2页）→ 支撑结论：趋势成立。横轴温度、纵轴数值，曲线上升。
## 关键公式
- $$E = mc^2$$ 符号解释，代入推导决定判据。
## 论证逻辑图
```mermaid
flowchart TD
A["问题"] --> B["方法"] --> C["结论"]
```"""


def test_classify_each_paper_type():
    cases = {
        "discovery": "We report the first observation of a new phenomenon; "
                     "evidence for the detection is shown in Fig. 1.",
        "methods": "We propose a new algorithm; it outperforms prior work "
                   "on the benchmark, and ablation studies confirm each part.",
        "resource": "We present a dataset and database resource, publicly "
                    "available, with a catalog of samples.",
        "clinical": "In this randomized clinical trial, patients with the "
                    "disease received placebo; the primary endpoint improved.",
        "materials": "Synthesis of a perovskite thin film; crystal structure "
                     "and semiconductor properties were measured.",
        "review": "In this review we review recent advances; this review of "
                  "the field 本文综述 研究进展 综述。",
    }
    for expected, text in cases.items():
        info = lit_logic.classify_paper(text)
        assert info["type"] == expected, (expected, info)
        assert info["narrative_arc"] and info["matched_keywords"]
        assert info["confidence"] in ("high", "medium", "low")


def test_classify_fallback_and_title_weight():
    info = lit_logic.classify_paper("lorem ipsum dolor sit amet")
    assert info["type"] == "discovery" and info["confidence"] == "low"
    info = lit_logic.classify_paper("some text", title="A review of methods")
    assert info["scores"]["review"] > 0


def test_prompt_for_injects_arc_without_changing_sections():
    info = lit_logic.classify_paper(
        "randomized clinical trial patients placebo primary endpoint")
    prompt = lit_logic.prompt_for(info)
    assert "临床型" in prompt and "主要终点结果" in prompt
    assert "## 证据对应" in prompt  # 九阶段标题不变，审计仍可跑
    assert lit_logic.prompt_for(None) == lit_logic.PROMPT + lit_logic.DEEP_NOTES_RULE


def test_audit_logic_carries_paper_type():
    info = lit_logic.classify_paper(
        "randomized clinical trial patients placebo primary endpoint")
    a = lit_logic.audit_logic(MD, info)
    assert a["paper_type"]["type"] == "clinical"
    assert a["paper_type"]["narrative_arc"]
    msgs = " ".join(i["msg"] for i in a["issues"])
    assert "临床型论文讲解未提及" in msgs  # MD 未提患者/终点 -> medium 提示
    assert all(i["level"] != "high" or "临床" not in i["msg"]
               for i in a["issues"])


def test_asset_manifest_and_qa_report():
    images = [
        {"data": PNG, "ext": "png", "page": 2, "label": "Fig.1",
         "caption": "文献原图 Fig.1 第2页"},
        {"data": b"", "ext": "png", "page": 3, "label": "Fig.2",
         "caption": "空图"},
        {"data": PNG, "ext": "tiff", "page": 4, "label": "Fig.3",
         "caption": "格式不支持"},
    ]
    out, audit = ppt_report.build_pptx_with_audit(MD, images=images)
    manifest = audit["asset_manifest"]
    figs = [a for a in manifest["assets"] if a["kind"] == "figure"]
    assert len(figs) == 1 and figs[0]["label"] == "Fig.1"
    assert figs[0]["source_page"] == 2 and figs[0]["target_slide"] >= 2
    assert any(a["kind"] == "formula" for a in manifest["assets"])
    skipped = {s["label"]: s["reason"] for s in manifest["skipped"]}
    assert "无图片数据" in skipped["Fig.2"]
    assert "格式不支持" in skipped["Fig.3"]
    qa = audit["qa_report"]
    for k in ("# PPT QA 报告", "High（必须修）", "Medium（宜修）",
              "Low（提示）", "Fig.1", "asset manifest"):
        assert k in qa, k
    # manifest 可 JSON 序列化（jobs 落盘 asset-manifest.json 的前提）
    import json
    json.dumps(manifest, ensure_ascii=False)


def test_qa_report_groups_defects_by_level():
    qa = ppt_report.qa_report_text({
        "slides": 5, "media": 1, "notes": 5,
        "issues": [{"level": "high", "msg": "裸 LaTeX"},
                   {"level": "low", "msg": "提示项"}],
        "logic": {"issues": [{"level": "medium", "msg": "缺页码"}]},
        "asset_manifest": {"assets": [], "skipped": [],
                           "embedded": 0, "skipped_count": 0}})
    assert "未通过" in qa and "[逻辑] 缺页码" in qa and "裸 LaTeX" in qa


def test_chart_nature_style_constants():
    assert chart_render.NATURE_PALETTE[:3] == ["#0072B2", "#E69F00", "#009E73"]
    assert chart_render.PALETTE == chart_render.NATURE_PALETTE
    assert len(set(chart_render.MARKERS)) == len(chart_render.MARKERS)
    assert chart_render.SEQUENTIAL_CMAP == "viridis"
    assert chart_render.STYLE["max_annotated_series"] == 2
    assert chart_render.STYLE["grid_alpha"] < 0.3


def test_chart_style_applied_to_axes():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    fig, ax = plt.subplots()
    chart_render._apply_nature_style(ax, "x (s)", "y", "标题")
    assert not ax.spines["top"].get_visible()
    assert not ax.spines["right"].get_visible()
    assert ax.spines["left"].get_linewidth() == \
        chart_render.STYLE["axis_linewidth"]
    assert ax.get_title(loc="left") == "标题"
    plt.close(fig)


def test_chart_render_multi_series_and_bar():
    xs = list(range(6))
    series = [(f"s{i}", [float(i + j) for j in xs]) for i in range(4)]
    assert chart_render.render_series(xs, series, title="多序列")[:4] == b"\x89PNG"
    assert chart_render.render_series(
        ["甲", "乙"], [("a", [1.0, 2.0])], kind="bar")[:4] == b"\x89PNG"
    assert chart_render.render_series(
        xs, series[:1], kind="scatter")[:4] == b"\x89PNG"
    assert chart_render.render_surface(
        [0, 1, 0, 1], [0, 0, 1, 1], [0.0, 1.0, 1.0, 2.0])[:4] == b"\x89PNG"


def test_theory_paper_not_review():
    from app import lit_logic
    text = ("We review sphaleron and monopole solutions. We derive the "
            "effective potential for a scalar multiplet phase transition "
            "with boundary condition and topological symmetry coupling.")
    info = lit_logic.classify_paper(text)
    assert info["type"] == "theory"
