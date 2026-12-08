"""表格 → 数值列判定的回归测试（用户实测：模型认出了轴，底层回一句「没找到可用的数值列」）。

这条链路的失败模式很特殊：**数据是对的，判定是错的**。所以测试不验「能不能画出图」，
而是逐条钉住两个判据——

1. `to_number` 必须收得下真实表格里的写法（千分位、全角、单位尾巴、`≈`、百分号），
   又必须拒得下中文后缀的分类值（`第3组` 当数字画就是把分类变量当连续量）；
2. 数值列按「非空格子里 ≥ `MIN_NUMERIC_SHARE`（30%）能转数」判，不按整列干净判；空值不进分母；
3. 列名只洗空白（换行折叠、去 BOM），不改字——全角括号被 NFKC 换掉就等于换了用户的轴标签。

外加表头识别：合并标题行占掉第一行时，`温度 T (K)` 会掉进数据行，
列名变成「表1 …」+「列2」，模型报出的轴名在列里根本不存在。
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app import excel_tool


# ------------------------------------------------------------------ to_number 口径

@pytest.mark.parametrize("raw,want", [
    (24.1, 24.1), (100, 100.0), ("24.10", 24.1),
    ("1,204.5", 1204.5),                       # 千分位（Excel 按格式显示出来的）
    ("４２", 42.0),                             # 全角数字
    ("1 204", 1204.0),                         # 手写空格分组
    ("290 K", 290.0), ("12.5MPa", 12.5), ("24.1 (J/mol)", 24.1),   # 单位尾巴由轴标签承载
    ("≈290", 290.0), ("~1.5", 1.5),            # 约等号
    ("35%", 0.35), ("5‰", 0.005),             # 与 dataflow._dec 同样折算成小数
    ("-3e2", -300.0), ("+.5", 0.5),
])
def test_to_number_accepts_how_numbers_actually_get_written(raw: object, want: float) -> None:
    got = excel_tool.to_number(raw)
    assert got is not None and abs(got - want) < 1e-9, (raw, got, want)


@pytest.mark.parametrize("raw", [
    "备注", "末行为脚注", None, "", "   ", "-", "N/A", "nan", "无", "#DIV/0!",
    True, False,                               # 布尔不是量，别把它当 1/0 画进曲线
    "第3组", "5折", "3 of 5", "2025-03-04",     # 中文后缀/混合文本/日期都不是数值
    float("nan"), float("inf"),
])
def test_to_number_refuses_what_is_not_a_number(raw: object) -> None:
    assert excel_tool.to_number(raw) is None, raw


def test_is_blank_cell_covers_placeholders_but_not_real_text() -> None:
    assert all(excel_tool.is_blank_cell(v) for v in [None, "", "  ", "-", "N/A", "无", float("nan")])
    assert not excel_tool.is_blank_cell("0")          # 0 是数据，不是空缺
    assert not excel_tool.is_blank_cell("样品A")


# -------------------------------------------------------------------- 数值列判定

def test_numeric_columns_accepts_a_column_that_is_only_mostly_clean() -> None:
    """过半能转数就算数值列：脚注行、带单位单元格不该把整列判死。"""
    rows = [{"T": "50", "Cv": "1,204.5"}, {"T": "100", "Cv": "24.1"},
            {"T": "150", "Cv": "24.85"}, {"T": "200", "Cv": "290 K"},
            {"T": "备注", "Cv": "脚注文字"}]
    assert excel_tool.numeric_columns(rows) == ["T", "Cv"]


def test_numeric_columns_keeps_the_users_own_column_names() -> None:
    """列名一个字都不改：模型报出的轴名要能在列里查到，改名等于让下一次调用必失败。"""
    rows = [{"温度 T (K)": "50", "定容热容 Cv": "24.1"}, {"温度 T (K)": "100", "定容热容 Cv": "24.9"}]
    assert excel_tool.numeric_columns(rows) == ["温度 T (K)", "定容热容 Cv"]


def test_blank_cells_stay_out_of_the_denominator() -> None:
    """稀疏列（30 行只填了 15 行）仍是数值列——把空格计进分母就会判成文本。"""
    rows = [{"v": "1.0" if i % 2 == 0 else ""} for i in range(20)]
    assert excel_tool.numeric_columns(rows) == ["v"]
    rep = excel_tool.column_report(rows)[0]
    assert (rep["probed"], rep["numeric"], rep["blank"]) == (10, 10, 10)


def test_text_column_is_not_mistaken_for_numeric() -> None:
    rows = [{"g": "样品A"}, {"g": "样品B"}, {"g": "样品C"}, {"g": "样品D"}]
    assert excel_tool.numeric_columns(rows) == []


def test_minority_of_numbers_does_not_make_a_text_column() -> None:
    """过半判据是双向的：只有一格是数字的文本列不该被当成数值列。"""
    rows = [{"t": "1"}, {"t": "甲"}, {"t": "乙"}, {"t": "丙"}, {"t": "丁"}]
    assert excel_tool.numeric_columns(rows) == []


def test_numeric_share_on_empty_input_is_zero_not_crash() -> None:
    assert excel_tool.numeric_share([]) == 0.0
    assert excel_tool.numeric_columns([]) == []


def test_column_report_logs_shape_never_the_values() -> None:
    """日志要能定位问题，但不能把用户数据搬进去：只给形状指纹。"""
    rows = [{"Cv": "290 K"}, {"Cv": "24.1"}, {"Cv": "24.9"}]
    rep = excel_tool.column_report(rows)[0]
    assert rep["numeric"] == 3 and rep["share"] == 1.0
    assert rep["first_text_cell"] == ""
    rows2 = [{"s": "第3组"}, {"s": "第4组"}, {"s": "abc"}]
    rep2 = excel_tool.column_report(rows2)[0]
    assert rep2["numeric"] == 0 and rep2["share"] == 0.0
    assert rep2["first_text_cell"] == "3字[9AA]" or "9" in rep2["first_text_cell"]
    assert "第3组" not in str(rep2) and "abc" not in str(rep2)


# ------------------------------------------------------------------ 表头到底是哪一行

def test_pick_header_row_skips_a_merged_title_row() -> None:
    grid = [["表1  爱因斯坦固体定容热容（实测）", "", ""],
            [],
            ["温度 T (K)", "θ_E/T", "定容热容 Cv (J/mol·K)"],
            ["50", "6", "1204.5"], ["100", "3", "24.1"]]
    assert excel_tool.pick_header_row(grid) == 2


def test_pick_header_row_leaves_a_normal_header_at_zero() -> None:
    grid = [["温度 T (K)", "θ_E/T", "定容热容 Cv"], ["50", "6", "1204.5"], ["100", "3", "24.1"]]
    assert excel_tool.pick_header_row(grid) == 0


def test_pick_header_row_does_not_promote_a_data_row() -> None:
    """全数字的第一行确实是数据时无从猜表头，宁可回 0 也不编一套列名出来。"""
    grid = [["1", "2", "3"], ["4", "5", "6"], ["7", "8", "9"]]
    assert excel_tool.pick_header_row(grid) == 0


def test_pick_header_row_keeps_all_text_tables_untouched() -> None:
    grid = [["样品", "组别", "备注"], ["A", "对照", "无"], ["B", "实验", "无"]]
    assert excel_tool.pick_header_row(grid) == 0


def test_pick_header_row_survives_two_title_rows_before_the_real_header() -> None:
    grid = [["项目：柔性器件稳定性", "", ""],
            ["（单位：K / J·mol⁻¹·K⁻¹）", "", ""],
            ["温度 T (K)", "θ_E/T", "定容热容 Cv"],
            ["50", "6", "1204.5"], ["100", "3", "24.1"]]
    assert excel_tool.pick_header_row(grid) == 2


def test_header_sniffing_applies_to_table_rows_and_keeps_column_n_style() -> None:
    """标题行后仍有空格子时，列名继续补「列N」，与升级前同一套规则。"""
    grid = [["表1 …", "", "", ""], ["温度", "", "Cv", "备注"], ["50", "6", "24.1", "x"],
            ["100", "3", "24.9", "y"]]
    head, body = excel_tool.header_and_rows(grid)
    assert head == ["温度", "列2", "Cv", "备注"] and len(body) == 2


def test_csv_uses_the_same_header_rule_as_xlsx(tmp_path: Path) -> None:
    """CSV 走 csv.DictReader 时表头永远是第一行——同一份数据存成 .csv 就会退回旧症状。"""
    from app import storage
    messy_csv = tmp_path / "cv.csv"
    messy_csv.write_text("表1 爱因斯坦固体定容热容（实测）,,\n"
                         "温度 T (K),θ_E/T,定容热容 Cv\n"
                         "50,6.0,\"1,204.5\"\n100,3.0,24.10\n150,2.0,24.85\n200,1.5,290 K\n",
                         encoding="utf-8", newline="")
    rows, _ = storage.table_rows(str(messy_csv), "csv")
    assert list(rows[0]) == ["温度 T (K)", "θ_E/T", "定容热容 Cv"]
    assert excel_tool.numeric_columns(rows) == ["温度 T (K)", "θ_E/T", "定容热容 Cv"]
    # 老老实实第一行就是表头的普通 CSV，不许被嗅探挪走任何一行
    clean = tmp_path / "clean.csv"
    clean.write_text("a,b\n1,2\n3,4\n5,6\n", encoding="utf-8", newline="")
    assert list(storage.table_rows(str(clean), "csv")[0][0]) == ["a", "b"]


# ------------------------------------------------------------------ 日志与隐私红线


def _lines(caplog, tag: str, levelno: int = 20) -> str:
    return " ⏎ ".join(r.getMessage() for r in caplog.records
                      if tag in r.getMessage() and r.levelno == levelno)


def test_auto_cols_logs_the_verdict_but_never_the_values(caplog) -> None:
    """排障要看得到「为什么这列被拒」，但用户的文献数据本身不许进日志。"""
    import logging

    from app import jobs
    rows = [{"样品": "A", "温度 T (K)": "290 K"}, {"样品": "B", "温度 T (K)": "1,204.5"},
            {"样品": "C", "温度 T (K)": ""}, {"样品": "D", "温度 T (K)": "24.85"}]
    with caplog.at_level(logging.INFO):
        assert jobs._auto_cols(rows) == ("样品", "温度 T (K)")
    info = _lines(caplog, "[TABLE]")
    assert "解析出的真实数值列" in info and "温度 T (K)=3/3" in info
    for leak in ("290 K", "1,204.5", "24.85"):
        assert leak not in info, leak
    assert "字[" in info, "首个文本格应该以形状指纹出现"


def test_surface_logs_the_columns_and_the_dropped_rows(caplog) -> None:
    import logging

    from app import plot_3d
    rows = [{"T": str(i * 50), "a": str(6 - i), "z": "1,20" + str(i) if i else ""}
            for i in range(6)]
    with caplog.at_level(logging.INFO):
        got = plot_3d.xyz_from_rows(rows)
    assert got["dropped_rows"] == 1
    info = _lines(caplog, "[SURFACE]")
    assert "选定 T(X)/a(Y)/z(Z)" in info and "5 行入图，1 行缺值丢弃" in info
    assert "1,20" not in info, "INFO 级不许出现单元格原值"


def test_raw_values_appear_only_at_debug_level(caplog) -> None:
    """`--log-level debug` 才打印 DataFrame 前几行原值——默认必须闭嘴。"""
    import logging

    from app import jobs
    rows = [{"n": "3.5"}, {"n": "4.5"}, {"n": "5.5"}, {"n": "6.5"}]
    with caplog.at_level(logging.DEBUG, logger="keyan"):
        jobs._auto_cols(rows)
    assert "原值" in _lines(caplog, "[TABLE]", logging.DEBUG)
    with caplog.at_level(logging.INFO):
        jobs._auto_cols(rows)
    assert "原值" not in _lines(caplog, "[TABLE]")


# ---------------------------------------------------------------- 端到端：真 xlsx → 三条轴

def _write_messy_sheet(path: Path) -> None:
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.merge_cells("A1:C1")
    ws["A1"] = "表1  爱因斯坦固体定容热容（实测）"
    ws.append([])
    ws.append(["温度 T (K)", "θ_E/T", "定容热容 Cv (J/mol·K)"])
    for row in [[50, 6.0, "1,204.5"], [100, 3.0, 24.10], [150, 2.0, 24.85],
                [200, 1.5, "290 K"], [250, 1.2, None], [300, 1.0, 24.90],
                ["备注", "", "末行为脚注"]]:
        ws.append(row)
    wb.save(path)
    wb.close()


@pytest.fixture()
def messy(tmp_path: Path) -> list[dict]:
    from app import storage
    p = tmp_path / "cv.xlsx"
    _write_messy_sheet(p)
    for mode in ("stdlib", "pandas"):
        original = storage._excel_parser
        storage._excel_parser = mode
        try:
            rows, _ = storage.table_rows(str(p), "xlsx")
        finally:
            storage._excel_parser = original
        if mode == "stdlib":
            stdlib_rows = rows
    assert stdlib_rows == rows, "两条解析档必须给出同一套列名与同一批行，否则换档就等于换文件"
    return rows


def test_messy_sheet_yields_real_headers_and_numeric_columns(messy: list[dict]) -> None:
    assert list(messy[0].keys()) == ["温度 T (K)", "θ_E/T", "定容热容 Cv (J/mol·K)"]
    assert excel_tool.numeric_columns(messy) == list(messy[0].keys())


def test_auto_cols_picks_an_axis_pair_from_the_messy_sheet(messy: list[dict]) -> None:
    from app.jobs import _auto_cols
    assert _auto_cols(messy) == ("温度 T (K)", "θ_E/T")


def test_xyz_from_rows_uses_the_real_numbers_and_reports_the_dropped_rows(messy: list[dict]) -> None:
    from app import plot_3d
    picked = plot_3d.xyz_from_rows(messy)
    assert picked["columns"] == {"x": "温度 T (K)", "y": "θ_E/T", "z": "定容热容 Cv (J/mol·K)"}
    # 「备注」行与 Cv 空缺行都不该出现：数值必须是原文里的数，不是编码序号
    assert picked["x"] == [50.0, 100.0, 150.0, 200.0, 300.0]
    assert picked["z"] == [1204.5, 24.1, 24.85, 290.0, 24.9]
    assert picked["rows"] == 5 and picked["dropped_rows"] == 2
    assert "2 行" in picked["note"] and "未参与绘图" in picked["note"]


def test_xyz_from_rows_still_rejects_a_pure_text_table_with_an_actionable_reason() -> None:
    """放宽判定不等于放弃把关：真的没有数字时仍然要说清缺在哪。"""
    from app import plot_3d
    rows = [{"样品": "A", "组别": "对照", "备注": "无"},
            {"样品": "B", "组别": "实验", "备注": "无"},
            {"样品": "C", "组别": "对照", "备注": "无"},
            {"样品": "D", "组别": "实验", "备注": "无"}]
    with pytest.raises(plot_3d.SurfaceError) as exc:
        plot_3d.xyz_from_rows(rows)
    assert "可用数值列只有 0 个" in str(exc.value)


def test_xyz_from_rows_refuses_a_text_z_column_instead_of_encoding_it() -> None:
    from app import plot_3d
    rows = [{"T": "1", "a": "2", "s": "甲"}, {"T": "2", "a": "3", "s": "乙"},
            {"T": "3", "a": "4", "s": "丙"}, {"T": "4", "a": "5", "s": "丁"}]
    with pytest.raises(plot_3d.SurfaceError) as exc:
        plot_3d.xyz_from_rows(rows, "T", "a", "s")
    assert "Z 轴「s」不是数值列" in str(exc.value)


def test_xyz_from_rows_fails_loudly_when_too_few_rows_align() -> None:
    """每列自己都够「过半是数」，但错开填的——三轴同排只剩 1 行，以前会带着这点数据进渲染器。"""
    from app import plot_3d
    rows = [{"T": str(i + 1), "a": str(i + 1) if i < 5 else "", "z": "" if i < 5 else str(i)}
            for i in range(10)]
    assert excel_tool.numeric_columns(rows) == ["T", "a", "z"]
    with pytest.raises(plot_3d.SurfaceError) as exc:
        plot_3d.xyz_from_rows(rows, "T", "a", "z")
    assert "至少需要" in str(exc.value) and "行已按整行丢弃" in str(exc.value)


# -------------------------------------- 本轮（用户「绝杀修复」）：30% 阈值、跨格标题、多张表、列名归一

needs_openpyxl = pytest.mark.skipif(not excel_tool.available()[0],
                                    reason="pandas/openpyxl 不可用，写不出 xlsx 夹具")


def _switch(mode: str):
    """临时切 `EXCEL_PARSER`，用完必须还原——模块级变量，泄漏出去会污染后面的用例。"""
    from app import storage

    class _To:
        def __enter__(self):
            self.old = storage._excel_parser
            storage._excel_parser = mode
            return self

        def __exit__(self, *exc):
            storage._excel_parser = self.old
            return False
    return _To()


def test_column_threshold_is_thirty_percent_not_half() -> None:
    """按用户要求降到 30%，同时钉住「再少就不收」——放宽判定不等于放弃判定。"""
    assert excel_tool.MIN_NUMERIC_SHARE == 0.3
    ok = [{"v": "24.1"}, {"v": "25.0"}, {"v": "甲"}, {"v": "乙"}, {"v": "丙"}, {"v": "丁"}, {"v": ""}]
    assert excel_tool.numeric_columns(ok) == ["v"], "2/6 = 33% 过线"
    bad = [{"v": "24.1"}, {"v": "甲"}, {"v": "乙"}, {"v": "丙"}, {"v": "丁"}]
    assert excel_tool.numeric_columns(bad) == [], "1/5 = 20% 仍然不算数值列"


def test_a_long_text_data_column_still_cannot_steal_the_header() -> None:
    """行级判据留在 0.5：一列长备注会让「40% 是数字」的数据行看起来像表头。"""
    assert excel_tool.ROW_NUMERIC_SHARE > excel_tool.MIN_NUMERIC_SHARE
    grid = [["温度", "θ_E/T", "Cv", "备注"],
            ["50", "6", "24.1", "低温段样品说明"],
            ["100", "3", "24.9", "高温段样品说明"]]
    assert excel_tool.pick_header_row(grid) == 0


def test_title_spanning_two_cells_does_not_become_the_header() -> None:
    """合并标题拆成两格时，「非空格子够多」这条会被标题行满足，真表头反而掉进数据里。"""
    grid = [["表1 爱因斯坦固体", "定容热容实测值", ""],
            ["温度 T (K)", "θ_E/T", "定容热容 Cv"],
            ["200", "0.5", "1.2"], ["290", "0.7", "3.4"], ["300", "0.8", "4.1"]]
    assert excel_tool.pick_header_row(grid) == 1
    head, body = excel_tool.header_and_rows(grid)
    assert head == ["温度 T (K)", "θ_E/T", "定容热容 Cv"] and len(body) == 3


def test_clean_column_folds_line_breaks_without_rewriting_the_name() -> None:
    """洗的是空白，不是字：全角括号被 NFKC 变成半角，等于偷偷换了用户的轴标签。"""
    assert excel_tool.clean_column("定容\n热容  Cv ") == "定容 热容 Cv"
    assert excel_tool.clean_column("龄期（d）") == "龄期（d）"
    assert excel_tool.clean_column("　温度　") == "温度"
    assert excel_tool.clean_column(None) == ""


def test_match_column_forgives_spacing_but_never_meaning() -> None:
    cols = ["温度 T (K)", "θ_E/T", "定容\n热容 Cv"]
    assert excel_tool.match_column("定容热容 Cv", cols) == "定容\n热容 Cv"
    assert excel_tool.match_column("温度  t (k)", cols) == "温度 T (K)"
    assert excel_tool.match_column("压力 P (kPa)", cols) == "", "同义/相近的列名绝不自动认领"
    assert excel_tool.match_column("", cols) == ""


@pytest.mark.parametrize("mode", ["stdlib", "pandas"])
def test_newline_in_a_header_cell_reaches_the_axes_cleaned(tmp_path: Path, mode: str) -> None:
    from openpyxl import Workbook
    from app import plot_3d, storage

    p = tmp_path / f"nl-{mode}.xlsx"
    wb = Workbook()
    ws = wb.active
    ws.append(["温度 T (K)", "θ_E/T", "定容\n热容 Cv"])
    for row in [[50, 6.0, 1204.5], [100, 3.0, 24.1], [150, 2.0, 24.85],
                [200, 1.5, 24.9], [250, 1.2, 25.0]]:
        ws.append(row)
    wb.save(p)
    wb.close()
    with _switch(mode):
        rows, _ = storage.table_rows(str(p), "xlsx")
        assert list(rows[0]) == ["温度 T (K)", "θ_E/T", "定容 热容 Cv"]
        # 模型报回来的名字通常少了那个换行变出来的空格，必须仍然落到同一列
        got = plot_3d.xyz_from_rows(rows, "温度 T (K)", "θ_E/T", "定容热容 Cv")
    assert got["columns"]["z"] == "定容 热容 Cv"
    assert got["z"] == [1204.5, 24.1, 24.85, 24.9, 25.0]


@pytest.mark.parametrize("mode", ["stdlib", "pandas"])
def test_data_on_the_second_sheet_is_still_found(tmp_path: Path, mode: str) -> None:
    """封面在前、数据在第二张表——症状正是「没找到可用的数值列」，两档都得换过去。"""
    from openpyxl import Workbook
    from app import storage

    p = tmp_path / f"cover-{mode}.xlsx"
    wb = Workbook()
    cover = wb.active
    cover["A1"] = "本文件为 Einstein 热容计算结果"
    cover["A2"] = "数据来源：Phys. Rev. 1940 年第 37 卷，单位 J/mol·K"
    ws = wb.create_sheet("data")
    ws.append(["温度 T (K)", "θ_E/T", "定容热容 Cv"])
    for row in [[50, 6.0, 1204.5], [100, 3.0, 24.1], [150, 2.0, 24.85], [200, 1.5, 24.9]]:
        ws.append(row)
    wb.save(p)
    wb.close()
    with _switch(mode):
        rows, _ = storage.table_rows(str(p), "xlsx")
        pages, _ = storage.read_document(str(p), "xlsx")
    assert list(rows[0]) == ["温度 T (K)", "θ_E/T", "定容热容 Cv"]
    assert excel_tool.numeric_columns(rows) == list(rows[0])
    # 换表必须留下痕迹：喂给模型的预览要写明用了第几张表，否则用户无从核对
    assert "第 2 张工作表" in pages[0]


def test_first_sheet_still_wins_when_it_has_the_numbers(tmp_path: Path) -> None:
    """换表是兜底不是偏好：第一张表能挑出数值列时，绝不碰后面的表。"""
    from openpyxl import Workbook
    from app import storage

    p = tmp_path / "two-data.xlsx"
    wb = Workbook()
    first = wb.active
    first.append(["温度", "Cv"])
    for row in [[50, 24.1], [100, 24.5], [150, 24.8], [200, 25.0]]:
        first.append(row)
    other = wb.create_sheet("另一批")
    other.append(["压力", "体积"])
    for row in [[1, 2], [3, 4], [5, 6], [7, 8]]:
        other.append(row)
    wb.save(p)
    wb.close()
    rows, _ = storage.table_rows(str(p), "xlsx")
    assert list(rows[0]) == ["温度", "Cv"]


def test_parse_excel_bruteforce_shape_is_json_safe_and_logged(tmp_path: Path, caplog) -> None:
    """用户点名的入口：返回 rows/numeric_cols/numeric_series，而不是 DataFrame。"""
    import json
    import logging

    p = tmp_path / "cv.xlsx"
    _write_messy_sheet(p)
    with caplog.at_level(logging.INFO):
        out = excel_tool.parse_excel_bruteforce(p)
    assert out["columns"] == ["温度 T (K)", "θ_E/T", "定容热容 Cv (J/mol·K)"]
    assert out["numeric_cols"] == out["columns"]
    assert out["numeric_series"]["温度 T (K)"][:2] == [50.0, 100.0]
    assert out["numeric_series"]["定容热容 Cv (J/mol·K)"].count(None) == 2
    # 表头下标数的是**剔掉空行之后**的网格：标题占第 0 行，真表头被嗅到第 1 行，其后 7 行是数据
    assert out["header_row"] == 1 and out["n_rows"] == 7
    json.dumps(out)
    assert "暴力解析成功！提取到数值列" in _lines(caplog, "暴力解析")


def test_brute_report_explains_an_all_text_table(tmp_path: Path, caplog) -> None:
    """一列都没挑中时，日志要给出每列的比例与形状指纹，而不是只留一句「没有数值列」。"""
    import json
    import logging

    rows = [{"样品": "A", "组别": "对照组", "备注": "无"}, {"样品": "B", "组别": "实验组", "备注": "无"},
            {"样品": "C", "组别": "对照组", "备注": "无"}, {"样品": "D", "组别": "实验组", "备注": "无"}]
    with caplog.at_level(logging.INFO):
        out = excel_tool.brute_report(rows)
    assert out["numeric_cols"] == [] and json.dumps(out)
    info = _lines(caplog, "[TABLE]")
    assert "没有任何列达到 30%" in info and "字[" in info
    for leak in ("对照组", "实验组"):
        assert leak not in info, "指纹不该把原值带进日志"


@pytest.mark.parametrize("raw,want", [
    ("2.4±0.1 K", 2.4), ("1.5 ± 0.2", 1.5), ("290 K ± 3", 290.0),
    ("(1,204.5)", -1204.5), ("(325)", -325.0),
])
def test_to_number_accepts_uncertainty_and_accounting_negatives(raw: object, want: float) -> None:
    """带 ± 的测量值与括号负数是数据，不是文本；`24.1 (J/mol)` 这种单位括号不受影响。"""
    got = excel_tool.to_number(raw)
    assert got is not None and abs(got - want) < 1e-9, (raw, got, want)
    assert excel_tool.to_number("24.1 (J/mol)") == 24.1


@needs_openpyxl
@pytest.mark.parametrize("mode", ["stdlib", "pandas"])
def test_documentation_page_in_front_yields_to_the_real_data_sheet(tmp_path: Path, mode: str) -> None:
    """用户真实文件的形状：第一张是「模型说明与参数」，参数列全是能转数的物理常数。

    只按「有没有数值列」换表会被它骗过去（`1.380649e-23 J/K` 确实是数字），于是第二张表里
    那 40 行真正的测量值永远读不到——症状就是「大模型认出了列，底层说没有可用的数值列」。
    """
    from openpyxl import Workbook
    from app import storage

    p = tmp_path / f"doc-{mode}.xlsx"
    wb = Workbook()
    doc = wb.active
    doc.title = "模型说明与参数"
    for row in [["量子热力系统模拟 · 爱因斯坦固体模型", "", ""],
                ["【模型假设】", "", ""],
                ["模型名称", "3D 爱因斯坦固体", "每个原子视为 3 个独立谐振子"],
                ["爱因斯坦特征温度 θ_E", "300.0 K", "θ_E = ℏω / k_B"],
                ["玻尔兹曼常数 k_B", "1.380649e-23 J/K", "CODATA 2018"],
                ["约化普朗克常数 ℏ", "1.054572e-34 J·s", "CODATA 2018"],
                ["摩尔气体常数 R", "8.314463 J/(mol·K)", "R = N_A·k_B"],
                ["阿伏伽德罗常数 N_A", "6.022141e+23 /mol", "CODATA 2018"]]:
        doc.append(row)
    data = wb.create_sheet("热力学数据")
    data.append(["温度 T (K)", "θ_E/T", "定容热容 Cv (J/mol·K)"])
    for i in range(40):
        t = 20 + i * 30
        data.append([t, round(300.0 / t, 4), round(3 * 8.314 * (t / 300.0) ** 2 * 0.01, 3)])
    wb.save(p)
    wb.close()

    grid, _ = storage.sheet_rows(p, sheet=0)
    assert excel_tool.sheet_score(grid) == 1, "参数页只有「值」这一列能转数，凑不出成对的轴"
    with _switch(mode):
        rows, _ = storage.table_rows(str(p), "xlsx")
        pages, _ = storage.read_document(str(p), "xlsx")
    assert list(rows[0]) == ["温度 T (K)", "θ_E/T", "定容热容 Cv (J/mol·K)"]
    assert len(rows) == 40
    assert excel_tool.numeric_columns(rows) == list(rows[0])
    assert "第 2 张工作表" in pages[0], "换了表必须让模型和用户都知道"


# ---------------------------------------------------------------- 行号列不抢轴

def test_is_row_index_needs_both_the_name_and_consecutive_integers() -> None:
    """行号判据必须两头都卡：光名字像会误杀 `龄期 1,2,3…`，光数字连续会漏掉 `样品 1,2,3…`。"""
    assert excel_tool.is_row_index("序号", ["1", "2", "3", "4", "5"])
    assert excel_tool.is_row_index("No.", [0, 1, 2, 3, 4])
    assert not excel_tool.is_row_index("序号", ["1", "3", "5", "7", "9"]), "等间距但不是行号"
    assert not excel_tool.is_row_index("温度 T (K)", ["1", "2", "3", "4", "5"]), "名字不像行号就不许剔除"
    assert not excel_tool.is_row_index("序号", ["1", "2", "3"]), "点太少，判成行号只是猜"


def test_auto_cols_prefers_the_real_quantity_over_the_row_number(caplog) -> None:
    """仪器导出表第一列往往是 `序号`——拿它当 X 得到的是一条纯等距直线。"""
    import logging

    from app import jobs
    rows = [{"序号": str(i + 1), "温度 T (K)": str(50 * (i + 1)),
             "θ_E/T": str(6 - i), "定容热容 Cv": f"{24 + i}.1"} for i in range(6)]
    with caplog.at_level(logging.INFO):
        assert jobs._auto_cols(rows) == ("温度 T (K)", "θ_E/T")
    assert "绕开行号列：序号" in _lines(caplog, "[TABLE]")


def test_auto_cols_still_uses_the_index_column_when_it_is_all_there_is() -> None:
    """只有一列数值时不许为了「绕开行号」把整张表判成没有数值列——那是把修好的 bug 换成另一个。"""
    from app import jobs
    rows = [{"序号": str(i + 1), "备注": "同一段"} for i in range(6)]
    assert jobs._auto_cols(rows) == ("备注", "序号")


def test_xyz_from_rows_does_not_waste_an_axis_on_the_row_number(caplog) -> None:
    import logging

    from app import plot_3d
    rows = [{"序号": str(i + 1), "温度 T (K)": str(50 * (i + 1)),
             "θ_E/T": str(6 - i), "定容热容 Cv": f"{24 + i}.1"} for i in range(6)]
    with caplog.at_level(logging.INFO):
        picked = plot_3d.xyz_from_rows(rows)
    assert picked["columns"] == {"x": "温度 T (K)", "y": "θ_E/T", "z": "定容热容 Cv"}
    assert "绕开行号列：序号" in _lines(caplog, "[SURFACE]")


def test_a_named_index_column_is_still_used_as_an_axis() -> None:
    """剔除只发生在「用户没点名」的兜底路径上，点名要的列永远照用。"""
    from app import plot_3d
    rows = [{"序号": str(i + 1), "温度 T (K)": str(50 * (i + 1)),
             "θ_E/T": str(6 - i), "定容热容 Cv": f"{24 + i}.1"} for i in range(6)]
    picked = plot_3d.xyz_from_rows(rows, x_col="序号")
    assert picked["columns"]["x"] == "序号"
