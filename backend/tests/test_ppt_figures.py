import io, sys, zipfile
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
from app import ppt_report

PNG = bytes.fromhex(
    '89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489'
    '0000000a49444154789c6360000000020001e221bc330000000049454e44ae426082')
MD = """# 标题
## 方法拆解
- 建模
## 关键公式
- $$E = mc^2$$ 符号解释
## 论证逻辑图
```mermaid
flowchart TD
A["问题"] --> B["方法"] --> C["结论"]
```"""

def test_ppt_embeds_figure_formula_and_diagram():
    out = ppt_report.build_pptx(MD, images=[{"data": PNG, "ext": "png",
                                             "caption": "文献原图 第2页"}])
    z = zipfile.ZipFile(io.BytesIO(out))
    assert "ppt/media/image1.png" in z.namelist()
    xml = b"".join(z.read(n) for n in z.namelist()
                   if n.startswith("ppt/slides/slide")).decode()
    for k in ("原文证据图", "关键公式", "原理解释图"):
        assert k in xml

def test_extract_formulas():
    assert ppt_report.extract_formulas("$$a=b+c$$") == ["a=b+c"]

def test_audit_notes_and_media():
    out, audit = ppt_report.build_pptx_with_audit(
        MD, images=[{"data": PNG, "ext": "png", "caption": "Fig.1 第2页"}])
    assert audit["ok"] and audit["notes"] == audit["slides"] >= 5
    assert audit["media"] >= 1
