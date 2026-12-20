import sys
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
from app import lit_deep

MD = """# 一句话讲清
结论：Esph 约 9.06 TeV，Eq.(64) 自洽，Fig.2 给出 1.900506。

## 推导
这一步是我们补的：变分得到 Eq.(64)，第15页。
坑：积分上限取错会错。未能确认：fT 论文未给。
"""

def test_notes_ir_and_storyboard():
    ir = lit_deep.build_notes_ir(MD, {"label": "理论型"}, [{"caption": "Fig.1", "page": 3}])
    assert ir["qa"]["ok"] and ir["qa"]["G2_evidence_bound_ratio"] > 0
    assert ir["appendices"]["F_unverified"]
    md = lit_deep.notes_to_markdown(ir)
    assert "附录D 数值台账" in md and "附录C" in md
    slides = lit_deep.build_storyboard(ir)
    assert slides[0]["type"] == "cover" and slides[-1]["type"] == "closing"
    assert lit_deep.build_pptx_from_notes(ir)[:2] == b"PK"
