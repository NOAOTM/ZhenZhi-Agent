"""Excel 适配层测试（任务书 §1.1 / §3.1 / §3.5 / §3.6 / §3.7）。

核心不变量只有一条：`EXCEL_PARSER=stdlib` 的行为必须与升级前逐字一致，
`pandas` 档必须在用户真正看得见的输出上（`table_rows` 的列名字典）与它相等；
无法避免的差异（日期序列号、空白行的原始 grid）由测试明确断言并写进 EXCEL_MIGRATION.md。
"""
from __future__ import annotations

import csv
import io
import json
from pathlib import Path

import pytest

from app import excel_tool, storage

needs_pandas = pytest.mark.skipif(not excel_tool.available()[0],
                                  reason="pandas/openpyxl 不可用，新引擎路径无法验证")


def _both(excel_dir_or_path: Path, monkeypatch: pytest.MonkeyPatch, fn: str = "sheet_rows"):
    """同一个文件在两条解析路径上各读一次 -> (stdlib 结果, pandas 结果)。"""
    out = []
    for mode in ("stdlib", "pandas"):
        monkeypatch.setattr(storage, "_excel_parser", mode)
        out.append(getattr(storage, fn)(excel_dir_or_path))
    return out[0], out[1]


# ---------------------------------------------------------------- 引擎探测


def test_engine_for_maps_extension_explicitly() -> None:
    assert excel_tool.engine_for("xlsx") == "openpyxl"
    assert excel_tool.engine_for("XLSM") == "openpyxl"
    assert excel_tool.engine_for("xls") == "xlrd"
    assert excel_tool.engine_for("csv") is None
    assert excel_tool.engine_for("") is None


def test_available_reports_missing_package_instead_of_bluffing() -> None:
    ok, why = excel_tool.available()
    assert isinstance(ok, bool)
    assert (ok and why == "") or (not ok and why)


def test_health_settings_are_json_serializable() -> None:
    data = storage.excel_settings()
    json.dumps(data)
    assert set(data) == {"requested", "effective", "formula_policy", "native_types", "xlrd"}


def test_pandas_mode_does_not_silently_fall_back(monkeypatch: pytest.MonkeyPatch) -> None:
    """§3.1：明确要求 pandas 时，即使依赖探测失败也不把 effective 改成 stdlib——那会让用户被蒙在鼓里。"""
    monkeypatch.setattr(storage, "_excel_parser", "pandas")
    monkeypatch.setattr(excel_tool, "available", lambda: (False, "缺 pandas"))
    assert storage.excel_mode() == "pandas"
    assert storage.excel_settings()["effective"] == "pandas"


@needs_pandas
def test_missing_dependency_message_is_actionable(excel_dir: Path,
                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    import pandas as pd

    def _imp(*a: object, **k: object) -> None:
        raise ImportError("pandas is not installed")

    monkeypatch.setattr(pd, "read_excel", _imp)
    with pytest.raises(ValueError) as exc:
        excel_tool.sheet_rows(excel_dir / "basic.xlsx", ext="xlsx")
    assert "pip install" in str(exc.value)


# ---------------------------------------------------------------- 兼容性红线


@needs_pandas
def test_basic_grid_identical_on_both_paths(excel_dir: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """无日期/无公式/无合并的表：两条路径必须逐格相同（空白行除外，见 EXCEL_MIGRATION.md 差异表）。

    标准库按 XML 结构保留「整行都是空单元格」的行，pandas 判空后丢弃。
    这行在 `table_rows` 里两条路径都会被过滤，所以用户与图表看不到差别。
    """
    def non_blank(rows: list[list[str]]) -> list[list[str]]:
        return [r for r in rows if any(str(c).strip() for c in r)]

    (old, old_cut), (new, new_cut) = _both(excel_dir / "basic.xlsx", monkeypatch)
    assert non_blank(old) == non_blank(new)
    assert old_cut == new_cut
    assert all(isinstance(c, str) for r in new for c in r), "非 native 档必须全是字符串"


@needs_pandas
def test_table_rows_dicts_match_on_both_paths(excel_dir: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:
    old = storage.table_rows(excel_dir / "basic.xlsx", "xlsx")
    monkeypatch.setattr(storage, "_excel_parser", "pandas")
    new = storage.table_rows(excel_dir / "basic.xlsx", "xlsx")
    assert new == old
    json.dumps(new[0])                                 # §3.5：进图状态的只能是 JSON 可序列化值


@needs_pandas
def test_blank_rows_never_reach_the_chart(excel_dir: Path,
                                          monkeypatch: pytest.MonkeyPatch) -> None:
    """两种空行（有空白单元格 / 连 <c> 节点都没有）：grid 层面允许有差异，出图层面必须一致。"""
    f = excel_dir / "blanks.xlsx"
    monkeypatch.setattr(storage, "_excel_parser", "stdlib")
    grid_old, old = storage.sheet_rows(f)[0], storage.table_rows(f, "xlsx")
    monkeypatch.setattr(storage, "_excel_parser", "pandas")
    grid_new, new = storage.sheet_rows(f)[0], storage.table_rows(f, "xlsx")
    assert old == new, "空白行的处理方式不同，也不该让任何一条路径多画或少画一个数据点"
    assert grid_old[0] == grid_new[0] == ["a", "b"]
    assert all(len(r) == len(grid_old[0]) for r in grid_old)
    assert all(len(r) == len(grid_new[0]) for r in grid_new)


def test_empty_header_column_is_named_not_dropped(excel_dir: Path) -> None:
    rows, _ = excel_tool.sheet_rows(excel_dir / "basic.xlsx", ext="xlsx")
    data, _ = excel_tool.table_rows(excel_dir / "basic.xlsx", "xlsx")
    assert rows[0][4] == ""
    assert "列5" in data[0]
    assert data[0]["列5"] == "extra"


def test_rows_are_padded_to_the_widest_row(excel_dir: Path) -> None:
    """行尾空单元格在 XLSX 里会被省略，不补齐的话下游 zip 会整列消失。"""
    rows, _ = excel_tool.sheet_rows(excel_dir / "basic.xlsx", ext="xlsx")
    assert len({len(r) for r in rows}) == 1


def test_duplicate_rows_are_not_silently_merged(excel_dir: Path) -> None:
    data, _ = excel_tool.table_rows(excel_dir / "basic.xlsx", "xlsx")
    assert data[-1] == data[-2]
    assert len(data) == 5


# ---------------------------------------------------------------- 公式策略


def test_formula_policy_value_gives_empty_without_cache(excel_dir: Path) -> None:
    """openpyxl 不会计算公式；没重算过的文件在 value 档只能拿到空串——必须如实给出。"""
    rows, _ = excel_tool.sheet_rows(excel_dir / "formula.xlsx", ext="xlsx",
                                    formula_policy=excel_tool.FORMULA_VALUE)
    assert rows[1][2] == ""


def test_formula_policy_formula_gives_the_expression(excel_dir: Path) -> None:
    rows, _ = excel_tool.sheet_rows(excel_dir / "formula.xlsx", ext="xlsx",
                                    formula_policy=excel_tool.FORMULA_TEXT)
    assert rows[1][2] == "=A2*B2"


def test_unknown_formula_policy_is_rejected_not_guessed(excel_dir: Path) -> None:
    with pytest.raises(ValueError) as exc:
        excel_tool.sheet_rows(excel_dir / "formula.xlsx", ext="xlsx", formula_policy="nonsense")
    assert "EXCEL_FORMULA_POLICY" in str(exc.value)


# ---------------------------------------------------------------- 已知差异


@needs_pandas
def test_dates_diverge_on_purpose_and_are_documented(excel_dir: Path,
                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """标准库给日期序列号，pandas 给可读日期串：两档不可能逐字相同，测试把差异钉住而不是藏起来。"""
    (old, _), (new, _) = _both(excel_dir / "types.xlsx", monkeypatch)
    assert old[1][0].isdigit(), f"标准库应给出序列号，实际 {old[1][0]!r}"
    assert new[1][0] == "2023-04-05", f"pandas 应给出可读日期，实际 {new[1][0]!r}"


# ---------------------------------------------------------------- 边界与错误


@needs_pandas
def test_broken_file_message_matches_on_both_paths(excel_dir: Path,
                                                   monkeypatch: pytest.MonkeyPatch) -> None:
    """§3.1：换引擎不得改变用户看到的错误口径（冒号前的主句必须逐字相同）。"""
    f = excel_dir / "broken.xlsx"
    msgs = []
    for mode in ("stdlib", "pandas"):
        monkeypatch.setattr(storage, "_excel_parser", mode)
        with pytest.raises(ValueError) as exc:
            storage.sheet_rows(f)
        msgs.append(str(exc.value))
    assert [m.split("：")[0] for m in msgs][0] == msgs[1].split("：")[0], msgs


def test_broken_file_raises_a_readable_chinese_error(excel_dir: Path) -> None:
    with pytest.raises(ValueError) as exc:
        excel_tool.sheet_rows(excel_dir / "broken.xlsx", ext="xlsx")
    assert "zip" in str(exc.value)


def test_header_only_file_raises_executable_error(excel_dir: Path) -> None:
    with pytest.raises(ValueError) as exc:
        excel_tool.table_rows(excel_dir / "empty.xlsx", "xlsx")
    assert "只有表头" in str(exc.value)


def test_missing_file_raises_value_error_not_oserror(excel_dir: Path) -> None:
    with pytest.raises(ValueError):
        excel_tool.sheet_rows(excel_dir / "nope.xlsx", ext="xlsx")


def test_max_rows_marks_truncation(excel_dir: Path) -> None:
    rows, cut = excel_tool.sheet_rows(excel_dir / "basic.xlsx", ext="xlsx", max_rows=3)
    assert len(rows) <= 3
    assert cut is True


def test_max_cell_chars_caps_a_giant_cell(tmp_path: Path) -> None:
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append(["大", "值"])
    wb.active.append(["x" * 5000, "y"])
    f = tmp_path / "big.xlsx"
    wb.save(str(f))
    rows, _ = excel_tool.sheet_rows(f, ext="xlsx", max_cell_chars=10)
    assert len(rows[1][0]) == 10


def test_native_types_are_json_safe(excel_dir: Path) -> None:
    rows, _ = excel_tool.sheet_rows(excel_dir / "basic.xlsx", ext="xlsx", native_types=True)
    json.dumps(rows)
    assert isinstance(rows[1][0], (int, str))


def test_non_native_types_never_leak_objects(excel_dir: Path) -> None:
    """§3.5：DataFrame / Timestamp 之类的东西绝不能出现在返回值里。"""
    rows, _ = excel_tool.sheet_rows(excel_dir / "types.xlsx", ext="xlsx")
    assert all(isinstance(c, str) for r in rows for c in r)


# ---------------------------------------------------------------- 旧版 .xls


def test_legacy_xls_rejected_in_stdlib_mode(excel_dir: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(storage, "_excel_parser", "stdlib")
    with pytest.raises(ValueError) as exc:
        storage.table_rows(excel_dir / "legacy.xls", "xls")
    assert "另存为" in str(exc.value)


@needs_pandas
def test_legacy_xls_reads_in_pandas_mode(excel_dir: Path,
                                         monkeypatch: pytest.MonkeyPatch) -> None:
    """§3.6：读 .xls 必须显式用 xlrd；没装 xlrd 就继续给升级前那句可执行错误。"""
    if not excel_tool.xlrd_available():
        pytest.skip("xlrd 未安装：.xls 走升级前的如实降级路径")
    monkeypatch.setattr(storage, "_excel_parser", "pandas")
    data, cut = storage.table_rows(excel_dir / "legacy.xls", "xls")
    assert cut is False
    assert [str(d["x"]) for d in data] == ["1", "2"]


# ---------------------------------------------------------------- 多表 / CSV


def test_sheet_names_and_selection(excel_dir: Path) -> None:
    assert excel_tool.sheet_names(excel_dir / "multi.xlsx", "xlsx") == ["表1", "表2"]
    a, _ = excel_tool.sheet_rows(excel_dir / "multi.xlsx", ext="xlsx", sheet="表2")
    assert a[1] == ["100", "200"]
    b, _ = excel_tool.sheet_rows(excel_dir / "multi.xlsx", ext="xlsx", sheet=1)
    assert a == b


def test_to_csv_text_matches_stdlib_csv(excel_dir: Path) -> None:
    rows, _ = excel_tool.sheet_rows(excel_dir / "basic.xlsx", ext="xlsx")
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    assert excel_tool.to_csv_text(rows) == buf.getvalue()
