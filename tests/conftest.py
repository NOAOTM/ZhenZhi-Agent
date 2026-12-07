"""测试夹具：所有 Excel 夹具都在会话开始时现生成，仓库里不留二进制文件。

生成方式本身也是被测契约的一部分——`basic.xlsx` 刻意不含日期与公式，
这样「两条解析路径输出逐字相同」这条不变量才有可证性；
带日期/公式/合并单元格的差异全部放进 `types.xlsx`，由测试**明确断言差异**（见 EXCEL_MIGRATION.md）。
"""
from __future__ import annotations

from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"
EXCEL_DIR = FIXTURES / "excel"


def _write_basic(path: Path) -> None:
    """无日期、无公式、无合并：两条解析路径必须给出逐字相同的结果。"""
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "数据"
    rows = [
        ["温度", "pH", "产率", "备注", ""],          # 第 5 列表头为空 → 必须补成「列5」
        [25, 6.8, 91.5, "对照组", "extra"],
        [30, 7.2, 88, "实验组", ""],
        ["", "", "", "", ""],                       # 整行空白 → 定表头之前就该被丢掉
        [37, "7.0", 79.25, "高温组", ""],           # 数字存成文本，两条路径都得原样给字符串
        [42, 6.5, 60, "重复列", ""],
        [42, 6.5, 60, "重复列", ""],                # 与上一行完全相同，考验不去重
    ]
    for r in rows:
        ws.append(r)
    wb.save(str(path))


def _write_types(path: Path) -> None:
    """日期、公式、合并单元格、布尔——已知差异集中在这里，测试逐条断言而不是装作没有。"""
    import datetime as dt
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.title = "类型"
    ws.append(["取样时间", "数量", "单价", "金额", "已复核", "说明"])
    ws.append([dt.datetime(2023, 4, 5), 3, 12.5, "=B2*C2", True, "公式未计算过"])
    ws.append([dt.datetime(2023, 4, 6, 18, 30), 2, 9.0, "=B3*C3", False, ""])
    ws.merge_cells("F2:F3")                          # 合并：只有锚点有值
    wb.save(str(path))


def _write_formula(path: Path) -> None:
    """openpyxl 写公式时不会留下缓存值，正好用来钉住 §3.7 的两种策略差异。"""
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["a", "b", "sum"])
    ws.append([2, 3, "=A2*B2"])
    wb.save(str(path))


def _write_multi(path: Path) -> None:
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.title = "表1"
    wb.active.append(["x", "y"])
    wb.active.append([1, 2])
    s2 = wb.create_sheet("表2")
    s2.append(["x", "y"])
    s2.append([100, 200])
    wb.save(str(path))


def _write_empty(path: Path) -> None:
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append(["只有", "表头"])
    wb.save(str(path))


def _write_legacy(path: Path) -> None:
    import xlwt
    book = xlwt.Workbook()
    sheet = book.add_sheet("S1")
    for i, col in enumerate(["x", "y", "z"]):
        sheet.write(0, i, col)
    for r, row in enumerate([[1, 2.5, "a"], [2, 3.5, "b"]], start=1):
        for i, v in enumerate(row):
            sheet.write(r, i, v)
    book.save(str(path))


def _write_blanks(path: Path) -> None:
    """两种「空行」：一种有空白单元格、一种连 `<c>` 节点都没有。

    标准库按 XML 结构走，前者保留、后者跳过；pandas 只看网格，两者都保留。
    差异只存在于原始 grid，`table_rows` 之后必须消失——这个文件就是为了让测试能钉住它。
    """
    import re
    import zipfile
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    ws.append(["a", "b"])
    ws.append([1, 2])
    ws.append(["", ""])                  # 第 3 行：稍后改写成 <row r="3"/>（完全没有单元格）
    ws.append(["", ""])                  # 第 4 行：保留空白单元格
    ws.append([3, 4])
    tmp = path.with_name("blanks.tmp.xlsx")
    wb.save(str(tmp))
    with zipfile.ZipFile(tmp) as zin:
        order = zin.namelist()
        data = {n: zin.read(n) for n in order}
    key = next(n for n in order if n.startswith("xl/worksheets/sheet"))
    data[key] = re.sub(r'<row r="3"[^>]*>.*?</row>', '<row r="3"/>',
                       data[key].decode("utf-8"), flags=re.S).encode("utf-8")
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zout:
        for n in order:
            zout.writestr(n, data[n])
    tmp.unlink()


@pytest.fixture(scope="session")
def excel_dir() -> Path:
    EXCEL_DIR.mkdir(parents=True, exist_ok=True)
    _write_basic(EXCEL_DIR / "basic.xlsx")
    _write_types(EXCEL_DIR / "types.xlsx")
    _write_formula(EXCEL_DIR / "formula.xlsx")
    _write_multi(EXCEL_DIR / "multi.xlsx")
    _write_empty(EXCEL_DIR / "empty.xlsx")
    _write_blanks(EXCEL_DIR / "blanks.xlsx")
    _write_legacy(EXCEL_DIR / "legacy.xls")
    bad = EXCEL_DIR / "broken.xlsx"
    bad.write_text("这不是 zip 容器", encoding="utf-8")
    return EXCEL_DIR
