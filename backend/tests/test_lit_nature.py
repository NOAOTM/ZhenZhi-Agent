from app import lit_nature

COV = {"complete": True, "missing_pages": [], "per_page": [
    {"page": 1, "chunks": 2, "chars": 100, "equations": ["1"], "figures": ["1"], "tables": []},
    {"page": 2, "chunks": 1, "chars": 50, "equations": ["2"], "figures": [], "tables": ["1"]}]}


def test_source_map_stable_ids():
    sm = lit_nature.build_source_map(COV, [], {"label": "理论型"})
    assert sm["counts"] == {"body": 3, "equations": 2, "figures": 1, "tables": 1}
    assert sm["blocks"][0]["id"] == "S001" and sm["equations"][1]["id"] == "E002"
    assert sm["complete"] is True


def test_validate_math_catches_bare_latex():
    bad = lit_nature.validate_math(r"正文 \frac{1}{2} 裸露 $$x=1")
    assert not bad["ok"] and len(bad["issues"]) >= 2
    good = lit_nature.validate_math(r"公式 $\frac{1}{2}$ 与 $$E=mc^2$$ 正常")
    assert good["ok"] and good["display_equations"] == 1


def test_terminology_and_notes():
    terms = lit_nature.terminology_ledger("暗物质模型 " * 4 + "EWPT " * 3)
    assert terms and terms[0]["count"] >= 3
    notes = lit_nature.uncertainty_notes(COV, lit_nature.validate_math("无公式"))
    assert "全部页" in notes
