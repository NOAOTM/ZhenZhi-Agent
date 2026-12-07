"""DataFlow Orchestrator 单测（任务书：准入 / IR / 推荐 / 构建 / 五项校验 / 事件协议）。

钉住的是一条条「不许说谎」的契约，而不是实现细节：
- 类型判定只信文件头，扩展名只能用来发现矛盾；
- 缺失、零值、原文精度必须各自有位置，谁也不许冒充谁；
- spec 可复现（版本三件套 + checksum），校验能真找出被人为破坏的项并机械修回；
- 悬浮窗事件顺序满足「先占位、后结果」，重放事件不会把图画歪。
"""
from __future__ import annotations

import zipfile
from decimal import Decimal
from pathlib import Path

import pytest

from app import dataflow, storage

# ---------------------------------------------------------------- 夹具


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """把 storage 的根目录挪到 tmp_path（exec_guard 要 stat 真实目录）。"""
    prev = (storage._root, storage._images_root, storage._reports_root)
    root = tmp_path / "data"
    storage.init(root)
    monkeypatch.setattr(storage, "_root", root, raising=False)
    yield root
    storage._root, storage._images_root, storage._reports_root = prev


@pytest.fixture
def cfg(monkeypatch: pytest.MonkeyPatch):
    """临时改 DataFlow 运行参数，测完自动还原（configure 的入参形状与 settings 一致）。"""

    class _Settings:
        def __init__(self) -> None:
            self.dataflow_scan_policy = "degrade"
            self.dataflow_max_rows = 20000
            self.dataflow_max_mb = 50
            self.dataflow_av_command = ""

    s = _Settings()

    def apply(**kw: object) -> _Settings:
        for k, v in kw.items():
            setattr(s, f"dataflow_{k}", v)
        dataflow.configure(s)
        return s

    prev = dataflow._cfg
    yield apply
    dataflow._cfg = prev


def _rows(head: list[str], table: list[list[object]]) -> list[dict[str, object]]:
    return [dict(zip(head, r)) for r in table]


def _ir(head: list[str], table: list[list[object]], **extra: object) -> dict:
    return dataflow.rows_to_ir(
        rows=_rows(head, table), head=head,
        source={"truncated": False, "parser": "unit-test", "name": "t.csv"},
        security={"verdict": "allow", "detected_mime": "text/csv"},
        dataset_id="ds-test", quality_extra=dict(extra) or None)


HEAD = ["批次", "抗压强度（MPa）", "备注"]
TABLE = [["A", "100", "对照"], ["B", "200.50", "工艺1"], ["A", "138.7", "工艺2"],
         ["C", "", "未测"], ["A", "0", "失效"], ["B", "85.1", "工艺3"]]


# ---------------------------------------------------------------- 1. 准入：upload_guard.inspect


def test_sniff_magic_trusts_bytes_not_extension() -> None:
    mime, _, text = dataflow.sniff_magic(b"a,b\n1,2\n")
    assert mime == "text/csv" and text is True
    # BOM 不能骗过判定：跳过三字节后仍然是 CSV
    assert dataflow.sniff_magic(b"\xef\xbb\xbfa,b\n1,2\n")[0] == "text/csv"
    # zip 容器（含 xlsx）一律按 OOXML 报，而不是看它叫什么
    assert dataflow.sniff_magic(b"PK\x03\x04\x14\x00")[0].startswith("application/vnd.openxmlformats")
    assert dataflow.sniff_magic(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1")[0] == "application/x-ole-storage"
    assert dataflow.sniff_magic(b"%PDF-1.7\n")[0] == "application/pdf"
    assert dataflow.sniff_magic(b"\x89PNG\r\n\x1a\n")[0] == "image/png"
    assert dataflow.sniff_magic(b'{"a": 1}')[0] == "application/json"
    assert dataflow.sniff_magic(b"RIFF\x00\x00\x00\x00WEBPVP8 ")[0] == "image/webp"
    # 打不通任何签名、又不可打印：老实承认认不出来，不"猜一个最像的"放行
    assert dataflow.sniff_magic(bytes(range(1, 40)))[0] == "application/octet-stream"


def test_null_truncation_only_flags_text_inferred_types() -> None:
    """PNG / ZIP 里到处是合法 0x00，见 NUL 就拒会把正常文件全杀了。"""
    assert dataflow.has_null_truncation(b"a,b\x00\x00evil", True) is True
    assert dataflow.has_null_truncation(b"\x89PNG\r\n\x1a\n\x00\x00\x00", False) is False


def test_expected_mime_matches_the_parser_each_extension_selects() -> None:
    """解析器按扩展名选，所以「内容与扩展名不符」必须是拒绝理由，而不是警告。"""
    assert dataflow.expected_mime("csv") == ("text/", "application/json")
    assert dataflow.expected_mime("xlsx") == ("application/vnd.openxmlformats",)
    assert dataflow.expected_mime("xls") == ("application/x-ole-storage",)
    assert dataflow.expected_mime("pdf") == ("application/pdf",)
    assert dataflow.expected_mime("png")[0] == "image/"
    assert dataflow.expected_mime("exe") == ()      # 不在白名单，由白名单那条负责


def test_inspect_file_rejects_spoofed_extension(store: Path) -> None:
    p = store / "love.csv"
    p.write_bytes(b"PK\x03\x04\x14\x00" + b"\x00" * 40)
    f = {"id": "f1", "path": str(p), "ext": "csv", "name": "love.csv", "size": p.stat().st_size}
    out = dataflow.inspect_file(f, policy="degrade", max_bytes=10 * 1024 * 1024,
                                av={"checked": False, "reason": "未装"})
    assert out["verdict"] == "reject"
    assert out["detected_mime"].startswith("application/vnd.openxmlformats")
    assert "改后缀伪装" in out["reason"]
    assert out["category"] == "table"
    # 已经要拒了就不再扫描：省时间，也不把 scan_status 写成 available
    assert out["scan_status"] == "skipped"

    # 反方向同样成立：叫 xlsx 的纯文本会被 CSV/文本解析器读出一堆乱码列，必须拦
    q = store / "fake.xlsx"
    q.write_text("这不是 zip 容器，是纯文本", encoding="utf-8")
    g = {"id": "f1b", "path": str(q), "ext": "xlsx", "name": "fake.xlsx",
         "size": q.stat().st_size}
    out2 = dataflow.inspect_file(g, av={"checked": False, "reason": "未装"})
    assert out2["verdict"] == "reject" and "改后缀伪装" in out2["reason"]


def test_inspect_file_flags_nul_in_text_and_in_name(store: Path) -> None:
    p = store / "evil.csv"
    p.write_bytes(("批次,强度\n" + "A,1\n" * 60).encode("utf-8") + b"\x00\x00payload")
    f = {"id": "f2", "path": str(p), "ext": "csv", "name": "evil.csv", "size": p.stat().st_size}
    out = dataflow.inspect_file(f, av={"checked": False, "reason": "未装"})
    assert out["null_byte"] is True and out["null_truncation"] is True
    assert out["verdict"] == "reject" and "NUL" in out["reason"]

    f2 = {**f, "name": "bad\x00name.csv"}
    out2 = dataflow.inspect_file(f2, av={"checked": False, "reason": "未装"})
    assert out2["name_null_byte"] is True and "文件名含 NUL" in out2["reason"]


def test_inspect_file_whitelist_size_and_scan_policy(store: Path, cfg) -> None:
    p = store / "ok.csv"
    p.write_text("批次,抗压强度（MPa）\nA,100\nB,200\n", encoding="utf-8")
    f = {"id": "f3", "path": str(p), "ext": "csv", "name": "ok.csv", "size": p.stat().st_size}
    no_av = {"checked": False, "reason": "未找到 clamscan"}

    allow = dataflow.inspect_file(f, policy="degrade", max_bytes=10 * 1024, av=no_av)
    assert allow["verdict"] == "allow"
    # 没装扫描器就是 skipped，绝不写成 available——这是这份代码最不能犯的谎
    assert allow["scan_status"] == "skipped" and allow["scan_engine"] == ""

    reject = dataflow.inspect_file(f, policy="reject", max_bytes=10 * 1024, av=no_av)
    assert reject["verdict"] == "reject" and "DATAFLOW_SCAN_POLICY=reject" in reject["reason"]

    big = dataflow.inspect_file(f, policy="degrade", max_bytes=4, av=no_av)
    assert big["size_ok"] is False and big["verdict"] == "reject" and "超过" in big["reason"]

    other = dataflow.inspect_file({**f, "ext": "exe", "name": "x.exe"}, av=no_av)
    assert other["whitelisted"] is False and other["category"] == "other"

    gone = dataflow.inspect_file({**f, "path": str(store / "missing.csv")}, av=no_av)
    assert gone["verdict"] == "reject" and gone["detected_mime"] == "inode/nonexistent"

    # exec_guard 给的是可核查证据，不是口号
    assert allow["exec_guard"]["static_mount"] is False
    assert allow["exec_guard"]["download_disposition"] == "attachment"
    assert allow["exec_guard"]["uuid_stored_name"] is True


def test_configure_and_status_report_facts_not_wishes(cfg) -> None:
    cfg(scan_policy="reject", max_rows=500, max_mb=1)
    st = dataflow.status()
    assert st["scan_policy"] == "reject" and st["max_rows"] == 500
    assert st["max_bytes"] == 1024 * 1024
    assert st["phases"] == ["intake", "parse", "recommend", "build", "verify"]
    assert set(st["charts"]) == {"line", "bar", "scatter", "pie"}
    assert st["scan_available"] in (True, False)


# ---------------------------------------------------------------- 2. 解析：IR 与质量事实


def test_extract_unit_does_not_eat_the_last_character_of_a_word() -> None:
    # 带分隔符/括号的写法照旧剥得出单位
    assert dataflow.extract_unit("抗压强度（MPa）") == ("抗压强度", "MPa")
    assert dataflow.extract_unit("龄期(d)") == ("龄期", "d")
    assert dataflow.extract_unit("水胶比/%") == ("水胶比", "%")
    assert dataflow.extract_unit("流量/m³/h") == ("流量", "m³/h")
    assert dataflow.extract_unit("温度 ℃") == ("温度", "℃")
    assert dataflow.extract_unit("成本 万元") == ("成本", "万元")
    assert dataflow.extract_unit("循环/次") == ("循环", "次")
    # 汉字单位粘在词尾 = 词的一部分，不能剥（「批次」→「批 / 次」是最难看的误标）
    assert dataflow.extract_unit("批次") == ("批次", "")
    assert dataflow.extract_unit("检测频次") == ("检测频次", "")
    assert dataflow.extract_unit("养护天数") == ("养护天数", "")
    assert dataflow.extract_unit("加载速率") == ("加载速率", "")
    assert dataflow.extract_unit("水灰比") == ("水灰比", "")


def test_ir_keeps_raw_text_and_separates_missing_from_zero() -> None:
    ir = _ir(HEAD, TABLE)
    y = next(f for f in ir["fields"] if f["name"] == "抗压强度（MPa）")
    assert y["dtype"] == "number" and y["unit"] == "MPa"
    assert y["axis_label"] == "抗压强度 / MPa"
    assert y["missing"] == 1, "空串是缺失，不是零"
    assert y["zero"] == 1, "0 是真实测量值，不是缺失"
    assert ir["quality"]["missing_cells"] == 1 and ir["quality"]["zero_cells"] == 1
    # 原文精度：200.50 的两位小数不能被 float 吃掉
    assert "200.50" in {r["抗压强度（MPa）"] for r in ir["rows"]}
    assert ir["quality"]["precision"]["max_decimals"] == 2
    assert ir["ir_version"] == dataflow.IR_VERSION
    assert ir["provenance"]["pipeline_version"] == dataflow.PIPELINE_VERSION


def test_ir_records_merged_cells_formulas_and_multi_header() -> None:
    ir = _ir(HEAD, TABLE,
             merged_cells={"checked": True, "count": 3, "reason": "扫描 xl/worksheets"},
             formula_cells={"checked": True, "formula_cells": 2, "reason": "取缓存值"},
             multi_level_header={"suspected": True, "levels": 2, "reason": "首行半数列为空"})
    q = ir["quality"]
    assert q["merged_cells"]["count"] == 3
    assert q["formula_cells"] == 2
    assert q["multi_level_header"]["suspected"] is True
    text = "；".join(ir["profile"]["issues"])
    assert "合并单元格" in text and "公式" in text and "多级表头" in text
    # 没查过的项必须留 checked=False + 原因，不能被当成"没有"
    plain = _ir(HEAD, TABLE)
    assert plain["quality"]["merged_cells"]["checked"] is False
    assert plain["quality"]["formula_probe"]["checked"] is False


def test_ir_detects_bom_duplicate_rows_and_precision_risk() -> None:
    head = ["编号", "含BOM列"]
    rows = _rows(head, [["1", "\ufeff12.5"], ["1", "\ufeff12.5"], ["2", "3.14159265358979323"]])
    ir = dataflow.rows_to_ir(rows=rows, head=head,
                             source={"truncated": False}, security={}, dataset_id="ds-bom")
    assert ir["quality"]["duplicate_rows"] == 1
    col = next(f for f in ir["fields"] if "BOM" in f["name"])
    assert "\ufeff" not in col["name"], "BOM 不能混进列名"
    assert ir["profile"]["duplicate_rows"] == 1
    long_ir = _ir(["x", "y"], [["a", "12345678901234567890"]])
    assert long_ir["profile"]["precision_risk_fields"] == ["y"]
    assert any("有效数字" in i for i in long_ir["profile"]["issues"])


def test_parse_ir_refuses_images_and_reports_real_mime(store: Path) -> None:
    """图片表格没有 OCR 通道：只能如实拒绝，不能画一张凭空的图。"""
    with pytest.raises(ValueError, match="OCR"):
        dataflow.parse_ir({"detected_mime": "image/png", "category": "image", "size": 10},
                          {"id": "x", "path": str(store / "a.png"), "ext": "png", "name": "a.png"})


def test_parse_ir_reads_a_real_csv(store: Path) -> None:
    p = store / "real.csv"
    p.write_text("批次,龄期（d）,抗压强度（MPa）\nA,7,23.4\nB,28,45.1\nC,28,\n", encoding="utf-8")
    f = {"id": "f9", "path": str(p), "ext": "csv", "name": "real.csv", "size": p.stat().st_size}
    insp = dataflow.inspect_file(f, av={"checked": False, "reason": "未装"})
    assert insp["verdict"] == "allow"
    ir = dataflow.parse_ir(insp, f)
    assert ir["row_count"] == 3
    assert [f_["name"] for f_ in ir["fields"]] == ["批次", "龄期（d）", "抗压强度（MPa）"]
    assert ir["source"]["detected_mime"] == "text/csv"
    assert ir["quality"]["missing_cells"] >= 1
    assert ir["quality"]["merged_cells"]["checked"] is True  # 纯文本必然无合并单元格，且已核实


# ---------------------------------------------------------------- 3. 推荐：候选必须带排除理由


def test_recommend_explains_why_pie_and_bar_are_rejected() -> None:
    neg = _ir(HEAD, [["A", "-5", ""], ["B", "12", ""], ["C", "30", ""], ["D", "7", ""]])
    rec = dataflow.recommend_charts(neg)
    pie = next((c for c in rec["excluded"] if c["chart_type"] == "pie"), None)
    assert pie and "负值" in pie["exclude_reason"]

    wide = _ir(["类别", "值"], [[f"c{i}", str(i)] for i in range(45)])
    rec2 = dataflow.recommend_charts(wide)
    bar = next((c for c in rec2["excluded"] if c["chart_type"] == "bar"), None)
    assert bar and "基数 45" in bar["exclude_reason"]
    assert rec2["candidates"], "高基数仍然要有能画的候选"

    cats = _ir(["类别", "值"], [["a", "1"], ["b", "2"], ["c", "3"]])
    rec3 = dataflow.recommend_charts(cats)
    sc = next((c for c in rec3["excluded"] if c["chart_type"] == "scatter"), None)
    assert sc and "不是连续量" in sc["exclude_reason"]


def test_recommend_without_numeric_columns_says_so() -> None:
    ir = _ir(["名称", "备注"], [["钢", "无"], ["铁", "无"]])
    rec = dataflow.recommend_charts(ir)
    assert rec["candidates"] == []
    assert rec["excluded"] and "数值列" in rec["excluded"][0]["exclude_reason"]
    assert "千分位" in rec["note"]


def test_recommend_never_offers_unrenderable_types() -> None:
    ir = _ir(HEAD, TABLE)
    rec = dataflow.recommend_charts(ir)
    names = {c["chart_type"] for c in rec["candidates"]}
    assert names <= set(dataflow.SUPPORTED_CHARTS), "候选必须真能出图，不能用协议冒充能力"
    excluded_names = {c["chart_type"] for c in rec["excluded"]}
    assert {"boxplot", "heatmap", "stacked-bar"} <= excluded_names
    assert all(c["exclude_reason"] for c in rec["excluded"])


# ---------------------------------------------------------------- 4. 构建：spec 与 ECharts option


def test_build_spec_is_deterministic_and_reproducible() -> None:
    ir = _ir(HEAD, TABLE)
    rec = dataflow.recommend_charts(ir)
    a = dataflow.build_spec(ir, rec, chart_type="bar", jid="j1")
    b = dataflow.build_spec(_ir(HEAD, TABLE), rec, chart_type="bar", jid="j2")
    assert a["checksum"] == b["checksum"], "同一份数据必须给出同一个指纹"
    assert a["data"] == b["data"]
    for k in ("pipeline_version", "ir_version", "dataset_id", "checksum"):
        assert a[k] and a["provenance"][k], f"可复现字段 {k} 缺失"
    assert a["provenance"]["checksum"] == a["checksum"]


def test_build_spec_without_aggregation_keeps_every_row() -> None:
    """两批试件的强度相加没有物理意义：aggregate=none 就逐行出点，不许替用户发明求和。"""
    ir = _ir(HEAD, TABLE)
    rec = dataflow.recommend_charts(ir)
    spec = dataflow.build_spec(ir, rec, chart_type="bar", jid="j", x_field="批次",
                               y_field="抗压强度（MPa）", aggregate="none")
    s = spec["data"]["series"][0]
    assert spec["aggregate"]["grouped"] is False
    assert spec["aggregate"]["requested"] == "none"
    assert spec["aggregate"]["duplicate_x_labels"] == 3, "6 行 / 3 个类别 → 3 个重复标签"
    assert len(spec["data"]["categories"]) == 6 == len(s["values"])
    assert s["values"].count(None) == 1, "「未测」必须是 null，不能被当成 0"
    assert s["raw"].count("") == 1
    assert spec["missing"]["cell_count"] == 1 and spec["missing"]["count"] == 1
    assert spec["zero"]["count"] == 1, "0 与缺失分别计数"
    assert "未聚合" in spec["aggregate"]["note"]


def test_build_spec_pie_groups_and_explicit_aggregates_group() -> None:
    ir = _ir(HEAD, TABLE)
    rec = dataflow.recommend_charts(ir)
    pie = dataflow.build_spec(ir, rec, chart_type="pie", jid="j", x_field="批次",
                              y_field="抗压强度（MPa）", aggregate="none")
    assert pie["aggregate"]["grouped"] is True and pie["aggregate"]["mode"] == "sum"
    assert pie["data"]["categories"] == ["A", "B", "C"]
    vals = pie["data"]["series"][0]["values"]
    assert vals[0] == pytest.approx(238.7), "100 + 138.7 + 0"
    assert vals[2] is None, "整类全缺 → 类别保留、值给 null"
    assert "饼图" in pie["aggregate"]["note"]

    for mode, expect in (("mean", (100 + 138.7 + 0) / 3), ("min", 0.0), ("max", 138.7)):
        sp = dataflow.build_spec(ir, rec, chart_type="bar", jid="j", x_field="批次",
                                 y_field="抗压强度（MPa）", aggregate=mode)
        assert sp["aggregate"]["mode"] == mode
        assert sp["data"]["series"][0]["values"][0] == pytest.approx(expect)
        assert "Decimal 聚合" in sp["aggregate"]["note"]


def test_build_spec_sort_puts_missing_last_and_axis_stays_open() -> None:
    ir = _ir(HEAD, TABLE)
    rec = dataflow.recommend_charts(ir)
    asc = dataflow.build_spec(ir, rec, chart_type="bar", jid="j", x_field="批次",
                              y_field="抗压强度（MPa）", aggregate="none", sort="asc")
    vals = asc["data"]["series"][0]["values"]
    assert vals[-1] is None, "缺失没有大小，混进比较会把「未知」画成「最小」"
    assert [v for v in vals[:-1]] == sorted(v for v in vals[:-1] if v is not None)
    assert asc["sort"]["applied"] is True

    src = dataflow.build_spec(ir, rec, chart_type="bar", jid="j", x_field="批次",
                              y_field="抗压强度（MPa）", aggregate="none", sort="source")
    assert src["sort"]["applied"] is False
    assert src["data"]["categories"][0] == "A", "默认排序保持文件行序"
    # 禁止默认截断坐标轴
    for sp in (asc, src):
        assert sp["axis"]["y"]["min"] is None and sp["axis"]["y"]["max"] is None
        assert sp["axis"]["y"]["truncated"] is False
    assert asc["axis"]["x"]["type"] == "category" and asc["axis"]["x"]["boundary_gap"] is True


def test_to_echarts_carries_units_nulls_and_raw_precision() -> None:
    ir = _ir(HEAD, TABLE)
    rec = dataflow.recommend_charts(ir)
    spec = dataflow.build_spec(ir, rec, chart_type="line", jid="j", x_field="批次",
                               y_field="抗压强度（MPa）", aggregate="none")
    opt = dataflow.to_echarts(spec)
    assert "MPa" in opt["yAxis"]["name"], "单位必须传导到轴标签"
    assert opt["series"][0]["connectNulls"] is False, "折线不许把缺口自己连上"
    pts = opt["series"][0]["data"]
    null_pts = [p for p in pts if p["value"] is None]
    assert len(null_pts) == 1 and null_pts[0]["raw"] == ""
    kept = next(p for p in pts if p["raw"] == "200.50")
    assert kept["value"] == pytest.approx(200.5)
    assert opt["tooltip"]["valueFormatter"] and opt["grid"]["containLabel"] is True

    pie_opt = dataflow.to_echarts(dataflow.build_spec(
        ir, rec, chart_type="pie", jid="j", x_field="批次", y_field="抗压强度（MPa）"))
    assert all(d["value"] is not None for d in pie_opt["series"][0]["data"]), "饼图不进合计的缺口不画扇区"


def test_render_png_reports_dropped_null_points() -> None:
    pytest.importorskip("matplotlib")
    ir = _ir(HEAD, TABLE)
    spec = dataflow.build_spec(ir, dataflow.recommend_charts(ir), chart_type="bar", jid="j",
                               x_field="批次", y_field="抗压强度（MPa）", aggregate="none")
    png, dropped = dataflow.render_png(spec)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    assert dropped == 1, "位图画不出断点，跳过了几个必须如实报出来"


# ---------------------------------------------------------------- 5. 校验 + 机械修复


def _spec(**kw) -> tuple[dict, dict, dict]:
    ir = _ir(HEAD, TABLE)
    rec = dataflow.recommend_charts(ir)
    base = dict(chart_type="bar", jid="j", x_field="批次", y_field="抗压强度（MPa）",
                aggregate="none")
    base.update(kw)
    spec = dataflow.build_spec(ir, rec, **base)
    return ir, spec, dataflow.to_echarts(spec)


def test_verify_passes_five_checks_on_honest_spec() -> None:
    ir, spec, opt = _spec()
    res = dataflow.verify_spec(ir, spec, opt)
    assert res["passed"] is True
    assert [c["id"] for c in res["checks"]] == ["unit", "precision", "axis", "missing_zero",
                                                "reproducible"]
    assert all(c["passed"] and c["detail"] for c in res["checks"])
    assert res["fixes"] == []
    assert "✓" in res["summary"] and "✗" not in res["summary"]


def test_verify_catches_unit_precision_and_missing_lies() -> None:
    ir, spec, opt = _spec()
    spec["y"]["axis_name"] = "抗压强度"                 # 单位从轴名里掉了
    spec["axis"]["y"]["name"] = "抗压强度"
    spec["data"]["series"][0]["values"][0] = 101.0      # 渲染值和原文不符
    spec["missing"]["cell_count"] = 0                   # 缺口被抹平
    res = dataflow.verify_spec(ir, spec, opt)
    failed = {c["id"] for c in res["checks"] if not c["passed"]}
    assert {"unit", "precision", "missing_zero"} <= failed
    assert res["passed"] is False
    assert {f["code"] for f in res["fixes"]} == {"unit", "precision", "missing_zero"}

    fixed = dataflow.fix_spec(ir, spec, res["fixes"])
    assert fixed["y"]["axis_name"].endswith("/ MPa")
    assert fixed["data"]["series"][0]["values"][0] == 100.0
    assert dataflow.verify_spec(ir, fixed, opt)["passed"] is True


def test_verify_requires_explicit_note_for_truncated_axis() -> None:
    """任务书：禁止默认截断坐标轴，截断必须显式标注。"""
    ir, spec, opt = _spec()
    spec["axis"]["y"]["min"] = 50
    res = dataflow.verify_spec(ir, spec, opt)
    axis = next(c for c in res["checks"] if c["id"] == "axis")
    assert axis["passed"] is False, "给了 min 却没写截断说明 = 偷偷把数据切了"

    spec2 = dataflow.fix_spec(ir, dict(spec, axis={**spec["axis"], "y": {**spec["axis"]["y"],
                                                                        "min": 50}}),
                              [{"code": "axis", "action": "清除未标注的 min/max"}])
    assert spec2["axis"]["y"]["min"] is None
    assert dataflow.verify_spec(ir, spec2, opt)["passed"] is True

    # 显式标注过的截断是合法的，校验不该反过来骂用户
    spec["axis"]["y"]["truncated"] = True
    spec["axis"]["y"]["truncation_note"] = "为看清差异，纵轴从 50 MPa 起，0-50 区间未显示"
    assert dataflow.verify_spec(ir, spec, opt)["passed"] is True


def test_verify_flags_broken_provenance_and_null_encoding() -> None:
    ir, spec, opt = _spec()
    del spec["checksum"]
    spec["missing"]["encoding"] = "zero"
    res = dataflow.verify_spec(ir, spec, opt)      # 缺字段要判成不通过，而不是把校验本身跑崩
    failed = {c["id"] for c in res["checks"] if not c["passed"]}
    assert {"reproducible", "missing_zero"} <= failed
    assert any("（缺）" in c["detail"] for c in res["checks"] if c["id"] == "reproducible")
    fixed = dataflow.fix_spec(ir, spec, res["fixes"])
    assert fixed["checksum"] and fixed["provenance"]["checksum"] == fixed["checksum"]
    assert fixed["missing"]["encoding"] == "null"
    assert any("reproducible" in x for x in fixed["repair_log"])
    assert dataflow.verify_spec(ir, fixed, opt)["passed"] is True


# ---------------------------------------------------------------- 6. 事件协议 / 悬浮窗折叠


class _FakeTracker:
    def __init__(self) -> None:
        self.started: list[str] = []
        self.finished: list[tuple[str, str]] = []

    def start(self, sid: str) -> None:
        self.started.append(sid)

    def finish(self, sid: str, note: str = "") -> None:
        self.finished.append((sid, note))

    def fail(self, sid: str, note: str = "") -> None:
        self.finished.append((sid, note))


def test_flow_emits_think_act_observe_decide_in_order() -> None:
    events: list[dict] = []
    tr = _FakeTracker()
    flow = dataflow.Flow("j-test", events.append, tr)
    flow.begin(1)
    flow.think("先看文件头，不信扩展名。", 0.9)
    res = flow.tool("upload_guard.inspect", {"file_id": "f1"}, lambda: {"verdict": "allow"})
    flow.decision("放行：text/csv")
    flow.begin(2)
    assert res == {"verdict": "allow"}

    types = [e["type"] for e in events]
    # thinking → tool_call →（占位）→ observation → decision
    assert types[:6] == ["graph.node", "step.start", "thinking.delta", "tool.call",
                         "phase.awaiting_tool", "tool.result"]
    assert types[-5:] == ["step.end", "graph.node", "graph.node", "step.start", "graph.edge"]
    await_idx = types.index("phase.awaiting_tool")
    result_idx = types.index("tool.result")
    assert await_idx < result_idx, "非流式工具必须先给占位事件，否则画布上留下悬空箭头"
    call = next(e for e in events if e["type"] == "tool.call")
    awaiting = events[await_idx]
    assert awaiting["call_id"] == call["call_id"] and awaiting["tool"] == call["tool"]
    assert call["phase"] == "intake" and call["step"] == 1
    result = events[result_idx]
    assert result["status"] == "ok" and result["latency_ms"] >= 0
    assert "latency_ms" in result
    assert tr.started == ["intake", "parse"]
    assert tr.finished and tr.finished[0][0] == "intake"

    # 阶段间的边带关系标签，正是参考图里那几种连线语义
    edge = next(e for e in events if e["type"] == "graph.edge")
    assert edge["from"] == "p1" and edge["to"] == "p2"
    assert edge["label"] == dataflow.RELATION_REFINE

    folded = dataflow.fold_thinking(events)
    assert dataflow.has_thinking(folded) is True
    assert [p["step"] for p in folded["phases"]] == [1, 2]
    assert folded["console"][0]["text"].startswith("> upload_guard.inspect")
    assert folded["console"][1]["text"].startswith("DONE.")


def test_flow_tool_failure_and_recoverable_error_shape() -> None:
    events: list[dict] = []
    flow = dataflow.Flow("j2", events.append, _FakeTracker())
    flow.begin(1)
    with pytest.raises(ValueError):
        flow.tool("parser.parse", {"file_id": "f"}, lambda: (_ for _ in ()).throw(ValueError("空")))
    bad = next(e for e in events if e["type"] == "tool.result")
    assert bad["status"] == "error" and "ValueError" in bad["summary"]

    flow.fail("E_PARSE_EMPTY", "解析结果为空", recoverable=True)
    err = next(e for e in events if e["type"] == "error")
    assert set(err) >= {"step", "code", "message", "recoverable", "phase"}
    assert err["recoverable"] is True
    kinds = {e["kind"] for e in events if e["type"] == "graph.node"}
    assert "gap" in kinds, "可恢复的缺口要在图上留一个「信息缺失」节点"


def test_fold_thinking_is_idempotent_and_caps_console() -> None:
    events: list[dict] = []
    flow = dataflow.Flow("j3", events.append, _FakeTracker())
    for i in range(1, 6):
        flow.begin(i)
        for k in range(3):
            flow.tool(f"tool.{k}", {"a": k}, lambda: {"ok": 1})
        flow.decision(f"phase {i} done")
    # 生产里 seq 由 db.job_events_from 注入，折叠的高水位靠它
    for i, ev in enumerate(events, 1):
        ev["seq"] = i
    once = dataflow.fold_thinking(events)
    twice = dataflow.fold_thinking(events + events)     # SSE 重连 / 事件重复投递
    key = lambda g: sorted((n["id"], n["status"], n["title"]) for n in g["nodes"])  # noqa: E731
    assert key(once) == key(twice), "重放必须得到同一张图"
    assert sorted((e["from"], e["to"]) for e in once["edges"]) == \
        sorted((e["from"], e["to"]) for e in twice["edges"])
    assert len(twice["console"]) <= dataflow.CONSOLE_CAP
    assert len(once["nodes"]) == 5
    assert dataflow.fold_thinking([]) == {"nodes": [], "edges": [], "console": [], "ir": None,
                                          "candidates": None, "spec": None,
                                          "echarts_option": None, "verify": None,
                                          "final": None, "phases": [], "last_seq": 0}
    # 快照要告诉前端自己折到第几号事件，SSE 续传才不会把控制台拼成双份
    assert once["last_seq"] == max(int(e["seq"]) for e in events)
    assert dataflow.has_thinking(dataflow.fold_thinking([])) is False


def test_fold_thinking_records_dangling_and_missing_events() -> None:
    out = dataflow.fold_thinking([
        {"type": "graph.edge", "from": "p9", "to": "", "label": "x"},      # 缺端点 → 丢弃
        {"type": "graph.node", "id": "gap:scan", "kind": "gap", "step": 1,
         "phase": "intake", "title": "扫描状态未知", "status": "error"},
        {"type": "thinking.delta", "step": 7, "delta": "没有 step.start 也要有节点"},
        {"type": "ir.ready", "dataset_id": "ds-1", "row_count": 3, "fields": [], "profile": {}},
        {"type": "final", "chart_id": "chart-1", "chart_type": "bar", "notices": ["注意"]},
    ])
    assert out["edges"] == []
    ids = {n["id"] for n in out["nodes"]}
    assert {"gap:scan", "p7"} <= ids
    assert next(n for n in out["nodes"] if n["id"] == "p7")["reasoning"]
    assert out["ir"]["dataset_id"] == "ds-1"
    assert out["final"]["notices"] == ["注意"]


# ---------------------------------------------------------------- 7. 位图字体栈（日志噪声）


def test_png_font_stack_only_lists_resolvable_fonts() -> None:
    """未安装的字体名会让 matplotlib 每次渲染刷几十行 findfont 警告。"""
    mpl = pytest.importorskip("matplotlib")
    from app import jobs

    jobs._FONT_STACK = None
    stack = jobs._png_font_stack()
    assert isinstance(stack, list) and stack
    assert stack[-1] == "DejaVu Sans", "兜底字体必须在最后"
    assert len(stack) == len(set(stack)), "重复名会让 fallback 链变长"
    have = {f.name for f in mpl.font_manager.fontManager.ttflist}
    assert set(stack) <= have
    assert jobs._png_font_stack() is stack, "探测结果必须进程内缓存"
