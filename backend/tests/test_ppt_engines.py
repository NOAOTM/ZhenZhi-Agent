import io, json, sys, zipfile
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
from app import ppt_engines, ppt_report
MD = """# 标题
## 方法拆解
- 建模一
- 建模二
- 建模三
## 结果证据
- 证据一
## 关键公式
- $$E = mc^2$$ 符号解释
## 论证逻辑图
```mermaid
flowchart TD
A["问题"] --> B["方法"] --> C["结论"]
```"""

def test_spec_and_marp():
    spec = json.loads(ppt_report.build_slide_spec(MD))
    layouts = [s["layout"] for s in spec["slides"]]
    for k in ("cover", "table", "chart", "process_flow", "closing"):
        assert k in layouts, layouts
    assert len(spec["engines"]) == 5
    assert all(e["license"] == "MIT" for e in spec["engines"])
    marp = ppt_report.build_marp_markdown(MD)
    assert marp.startswith("---\nmarp: true") and "\n---\n" in marp

def test_native_table_chart_transition_evaluation():
    out, audit = ppt_report.build_pptx_with_audit(MD)
    z = zipfile.ZipFile(io.BytesIO(out)); names = z.namelist()
    assert any(n.startswith("ppt/charts/") for n in names), names
    xml = b"".join(z.read(n) for n in names
                   if n.startswith("ppt/slides/slide")).decode()
    assert "transition" in xml and "证据一览" in xml
    ev = audit["evaluation"]
    assert ev["overall"] > 50 and audit["design"]["pages"]
