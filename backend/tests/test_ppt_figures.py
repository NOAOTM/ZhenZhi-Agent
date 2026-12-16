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
    for k in ("原文证据图", "关键公式", "论证链地图"):
        assert k in xml

def test_extract_formulas():
    assert ppt_report.extract_formulas("$$a=b+c$$") == ["a=b+c"]

def test_audit_notes_and_media():
    out, audit = ppt_report.build_pptx_with_audit(
        MD, images=[{"data": PNG, "ext": "png", "caption": "Fig.1 第2页"}])
    assert audit["ok"] and audit["notes"] == audit["slides"] >= 5
    assert audit["media"] >= 1

def test_no_raw_latex_and_rich_pages():
    md = """# 标题
## 研究背景与问题
- 物质远多于反物质是核心谜题，标准模型给不出足够强的重子数破坏，因此需要新物理提供更强的相变与拓扑缺陷来源。
- 满足萨哈罗夫三条件需要重子数破坏、CP 破坏与远离平衡态，缺一不可，这正是强一级电弱相变被看重的原因。
- 七重态标量场 Φ 与 Higgs 场耦合，耦合常数 λ₁₃ 控制两者相互作用强度，数值大小直接影响相变路径。
- 两步相变先让 Φ 获得真空期望值，再让 Higgs 获得真空期望值，中间态决定磁单极子能否形成。
## 关键公式
- 势函数核心项：$$V \\supset -\\mu^2H^\\dagger H + \\lambda(H^\\dagger H)^2$$
- $H$：Higgs 双态场，决定电弱对称性破缺的尺度，普通物质质量由此而来。
- $\\Phi$：七重态场（J=3），其中性组分可作暗物质候选者，稳定性需额外对称性。
- $\\lambda_{13}$：耦合常数，越大两场相互作用越强，相变越容易走两步路径。
## 论证逻辑图
```mermaid
flowchart TD
A["问题"] --> B["方法"] --> C["结论"]
```"""
    out, audit = ppt_report.build_pptx_with_audit(md)
    z = zipfile.ZipFile(io.BytesIO(out))
    xml = b"".join(z.read(n) for n in z.namelist()
                   if n.startswith("ppt/slides/slide")).decode()
    assert "$$" not in xml and "\\Phi" not in xml and "\\lambda" not in xml
    assert "Φ" in xml and "λ₁₃" in xml and "论证链地图" in xml
    assert audit["ok"], audit["issues"]
    assert ppt_report._sanitize_mathtext(r"\dfrac{1}{\sqrt{14}}\text{ GeV}") \
        == r"\frac{1}{\sqrt{14}}\mathrm{\ GeV}"
    assert ppt_report._formula_png(r"V \supset -\mu^2H^\dagger H")
