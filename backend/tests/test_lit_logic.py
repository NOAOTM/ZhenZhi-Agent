import io, sys, zipfile
sys.path.insert(0, str(__import__('pathlib').Path(__file__).resolve().parents[1]))
from app import lit_logic, ppt_report

GOOD = """# 论文标题
## 一句话讲清
- 承接：全文要回答的问题是相变能否保住重子不对称。
## 研究问题
- 承接：因为宇宙物质多于反物质，所以本节先定问题；本节推出判据，下一步才能看缺口。
- 萨哈罗夫三条件缺一不可〔第2页〕。
## 已有缺口
- 承接：因为标准模型相变太弱，所以本节找缺口；本节推出需要新标量，下一步才能建模。
- 已有工作未同时满足暗物质与重子生成〔第2页〕。
## 模型与假设
- 承接：因为缺口在标量扇区，所以本节引入七重态；本节推出势函数，下一步才能推导。
- Φ 为七重态场，耦合 λ₁₃ 控制相互作用〔第3页〕。
## 推导与方法链
- 承接：因为模型已定，所以本节算有效势；本节推出相变路径，下一步才能用公式量化。
- 第一步写树级势，第二步加有限温修正，第三步找极小值〔第5页〕。
## 关键公式
- 承接：因为推导给出势函数，所以本节看公式；本节推出判据，下一步才能判结果。
- $$V = -\\mu^2 H^\\dagger H$$
- μ—质量参数—决定对称性破缺尺度；在推导链中代入有效势，决定极小值位置。
## 关键结果
- 承接：因为公式给出判据，所以本节报结果；本节推出两步相变成立，下一步才能核证据。
- 基准点 v≈246 GeV 时两步相变成立〔第12页〕。
## 证据对应
- 承接：因为结果需要支撑，所以本节逐图核对；本节推出证据闭环，下一步才能下结论。
- Fig.2（第12页）→ 支撑结论：两步相变存在。横轴温度、纵轴真空期望值，曲线出现两个台阶，数值与正文一致。
## 结论
- 承接：因为证据闭环，所以本节收束；本节推出模型可行，下一步才能谈边界。
- 七重态可同时解释暗物质与重子不对称〔第17页〕。
## 局限与未解问题
- 承接：因为结论有前提，所以本节划边界；本节推出未解问题。
- 作者自述未算引力波谱，原文未提及对撞机检验细节。
## 论证逻辑图
```mermaid
flowchart TD
A["研究问题"] -->|"问题暴露缺口"| B["已有缺口"] -->|"缺口迫使建模"| C["模型与假设"] -->|"模型给出推导对象"| D["推导与方法链"] -->|"推导产生可检验量"| E["关键公式"] -->|"公式量化判据"| F["关键结果"] -->|"结果需要证据支撑"| G["证据对应"] -->|"证据支撑结论"| H["结论"] -->|"结论仍有边界"| I["局限与未解问题"]
```"""

def test_audit_logic_passes_good_chain():
    a = lit_logic.audit_logic(GOOD)
    assert a["ok"], a["issues"]
    assert a["stages"] == lit_logic.STAGE_NAMES

def test_audit_logic_flags_template_listing():
    bad = "# t\n## 研究背景与问题\n- 罗列一\n## 方法拆解\n- 罗列二\n"
    a = lit_logic.audit_logic(bad)
    assert not a["ok"]
    msgs = " ".join(i["msg"] for i in a["issues"])
    assert "缺论证阶段" in msgs and "缺承接句" in msgs and "缺论证逻辑图" in msgs

def test_argument_context_covers_stages():
    chunks = [{"i": i, "page": i + 1, "tokens": 100,
               "text": t} for i, t in enumerate([
        "abstract question problem", "however existing limitation gap",
        "model assumption coupling field", "derive effective potential method",
        "equation formula defined", "result find parameter space",
        "figure fig. 2 shown plotted", "conclusion summary conclude",
        "limitation future outlook open"])]
    ctx = lit_logic.argument_context(chunks, budget_tokens=300)
    for st in lit_logic.STAGE_NAMES:
        assert st in ctx, st
    assert "〔第" in ctx

def test_ppt_logic_map_and_evidence_table():
    out, audit = ppt_report.build_pptx_with_audit(GOOD)
    z = zipfile.ZipFile(io.BytesIO(out))
    xml = b"".join(z.read(n) for n in z.namelist()
                   if n.startswith("ppt/slides/slide")).decode()
    assert "论证链地图" in xml and "问题暴露缺口" in xml
    assert "证据—结论对应表" in xml and "Fig.2" in xml
    assert "要点数" not in xml  # 模板填充页已去掉
    assert audit["logic"]["ok"], audit["logic"]["issues"]
