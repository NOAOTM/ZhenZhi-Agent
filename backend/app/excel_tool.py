"""pandas + openpyxl 表格解析适配层（深度科研分析升级 · 任务书 §1.1 / §3.6 / §3.7）。

**这一层不替换 storage 里的标准库解析器**，只被 `storage` 在 feature flag 打开时调用；
两边的输出必须同形，否则前端 `FileTableMeta` 与 `plot_3d.xyz_from_rows` 会跟着抖：

    sheet_rows(path, ...) -> (含表头的二维表, 是否被截断)
    table_rows(path, ext, ...) -> ([{列名: 值}], 是否被截断)

三条容易被误解的事实，写在这里免得日后有人按「Excel 库都会算公式」的直觉改代码：

1. `openpyxl` **不会计算公式**。公式单元格只有两种可读形态：上次保存时留在文件里的
   缓存值（`data_only=True`，pandas 走的就是这条），或公式本身这串文本（`data_only=False`）。
   从没在 Excel 里算过的公式，缓存值就是 `None`——这是文件格式的性质，不是解析器的 bug。
   所以策略必须可配：`formula_policy="value"|"formula"`，两种不许静默混用。
2. 列名规则刻意复刻标准库那一份（先删空行再定表头、空表头补 `列N`、重名后者覆盖前者），
   而不是采用 pandas 的 `A / A.1` 去重。改了去重方式就等于改了用户看到的列名。
   「哪一行是表头」两边共用 `pick_header_row`——合并标题行占掉第一行时，
   真实列名会掉进数据行，两条路径必须一起认，否则换一档解析列名就变了。
3. 返回的每个值都必须是 JSON 可序列化的 Python 原生标量（`str/int/float/bool/None`），
   绝不把 `DataFrame`、`Series`、`numpy` 标量或 `Workbook` 交给调用方或图状态。
"""
from __future__ import annotations

import csv
import io
import logging
import math
import re
import unicodedata
import zipfile
from datetime import date, datetime, time
from pathlib import Path
from typing import Any

logger = logging.getLogger("keyan.excel_tool")

# 默认上限与 storage 一致；调用方（storage）会把它自己的常量显式传进来，
# 这样「上限只有一个真源」，不会出现两条解析路径各自悄悄改数的情况。
DEFAULT_MAX_ROWS = 20000
DEFAULT_MAX_CELL_CHARS = 200000

FORMULA_VALUE = "value"
FORMULA_TEXT = "formula"
FORMULA_POLICIES = (FORMULA_VALUE, FORMULA_TEXT)

SHEET_EXT = {"xlsx", "xlsm"}
LEGACY_SHEET_EXT = {"xls"}

# 逐字对齐 storage 的中文文案：它们是用户可见契约，两条解析路径必须说同一套话。
# tests/unit/test_excel_tool.py 用同一个坏文件跑两条路径来钉住这条不变量。
ERR_NO_SHEET = "XLSX 里没有工作表，文件可能已损坏或不是 Excel 导出的表格"
ERR_NOT_ZIP = "XLSX 打不开（不是有效的 zip 容器）"
ERR_XML_BROKEN = "XLSX 工作表 XML 解析失败（文件被截断或加密？）"
ERR_ONLY_HEADER = "XLSX 里只有表头或全空，没有可绘图的数据行"
ERR_EMPTY = "XLSX 解析结果为空：表里没有可读的单元格内容"
ERR_LEGACY = ("旧版 .xls 是二进制表格，当前解析器不支持；"
              "请在 Excel 里另存为 .xlsx 或 .csv 后重新上传")
ERR_UNSUPPORTED = "「.{ext}」不是可解析的表格；请另存为 CSV 或 XLSX 后再绘图"
ERR_ENGINE_MISSING = ("读取 {fmt} 需要解析库 {pkg}：请先 pip install {pkg}，"
                      "或设 EXCEL_PARSER=stdlib 改用内置解析器")
ERR_FILE_LOST = "表格文件已丢失，请重新上传"


def available() -> tuple[bool, str]:
    """pandas + openpyxl 是否可用；不可用时说明缺哪个包，供上层回退并记日志。"""
    missing: list[str] = []
    for pkg in ("pandas", "openpyxl"):
        try:
            __import__(pkg)
        except Exception:
            missing.append(pkg)
    return (False, "缺少 " + "/".join(missing)) if missing else (True, "")


def xlrd_available() -> bool:
    """`.xls` 需要 xlrd；缺了就按任务书 §3.6 抛可执行错误，绝不悄悄当成空表。"""
    try:
        import xlrd                                  # noqa: F401
    except Exception:
        return False
    return True


def engine_for(ext: str) -> str | None:
    """按扩展名给出**显式**引擎名（§3.6：不允许让 pandas 自己猜引擎）。"""
    e = (ext or "").lower().lstrip(".")
    if e in SHEET_EXT:
        return "openpyxl"
    if e in LEGACY_SHEET_EXT:
        return "xlrd" if xlrd_available() else None
    return None


def _classify(exc: Exception, ext: str) -> ValueError:
    """把第三方异常翻译成与标准库路径同形的中文 ValueError。

    pandas/openpyxl 对「坏 zip」「加密」「截断」的异常类型并不统一，所以这里按类型名
    而不是按类型判（不依赖 openpyxl 的具体版本），判不出来就归到 XML 解析失败那一档。
    """
    name = type(exc).__name__
    text = str(exc)
    if "BadZipFile" in name or "not a zip file" in text.lower():
        return ValueError(f"{ERR_NOT_ZIP}：{name}")
    if "Encrypted" in name or "encrypted" in text.lower():
        return ValueError(f"{ERR_XML_BROKEN}：文件带密码，请先解密后另存")
    if "no work sheets" in text.lower() or "empty" in text.lower() and "sheet" in text.lower():
        return ValueError(ERR_NO_SHEET)
    return ValueError(f"{ERR_XML_BROKEN}：{name}: {text[:200]}")


def _scalar_to_text(v: Any) -> str:
    """把 pandas/openpyxl 的标量收成与标准库路径同形的文本。

    三个细节决定兼容性：整数值的浮点要写成 `1` 而不是 `1.0`（XLSX 数字单元格存的就是 `1`）、
    布尔要写成 `TRUE/FALSE`（标准库按 `t="b"` 就是这么给的）、日期要写成可读串而不是 45000 序列号。
    """
    if v is None:
        return ""
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, float):
        if math.isnan(v) or math.isinf(v):
            return ""
        return str(int(v)) if v.is_integer() and abs(v) < 1e15 else repr(v)
    if isinstance(v, datetime):
        return v.strftime("%Y-%m-%d %H:%M:%S") if (v.hour or v.minute or v.second) \
            else v.strftime("%Y-%m-%d")
    if isinstance(v, date):
        return v.strftime("%Y-%m-%d")
    if isinstance(v, time):
        return v.strftime("%H:%M:%S")
    if hasattr(v, "item"):                        # numpy 标量先落成 Python 标量
        try:
            return _scalar_to_text(v.item())
        except Exception:
            pass
    s = str(v)
    return "" if s.strip().lower() in ("nan", "none", "null", "<na>") else s


def _scalar_to_native(v: Any) -> Any:
    """`EXCEL_NATIVE_TYPES=true` 时的取值：只保留能直接 `json.dumps` 的原生类型。"""
    if v is None:
        return ""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int,)):
        return int(v)
    if isinstance(v, float):
        return "" if (math.isnan(v) or math.isinf(v)) else float(v)
    if isinstance(v, (datetime, date, time)):
        return _scalar_to_text(v)                 # 日期收成字符串，别让 datetime 进 JSON
    if hasattr(v, "item"):
        try:
            return _scalar_to_native(v.item())
        except Exception:
            pass
    s = str(v)
    return "" if s.strip().lower() in ("nan", "none", "null", "<na>") else s


def _cell(v: Any, *, native: bool, max_cell: int) -> Any:
    out = _scalar_to_native(v) if native else _scalar_to_text(v)
    if isinstance(out, str) and len(out) > max_cell:
        return out[:max_cell]
    return out


def _blank_row(row: Any) -> bool:
    """判空：任一格子去掉空白后非空，这行就不算空行。

    None / NaN 单独处理——pandas 把空单元格给成 NaN，`str(nan)` 是 "nan"，
    不特殊处理就会让每张表末尾多出一行「nan」，白白吃掉提示词预算。
    """
    for c in row:
        if c is None:
            continue
        if isinstance(c, float) and math.isnan(c):
            continue
        if str(c).strip():
            return False
    return True


# ------------------------------------------------------- 数值列判定（绘图侧唯一口径）

# 一列里能被收成数字的格子占多少，这列就算数值列。**定在 0.5 而不是逐格全过**：
# 真实表格的数值列里混脚注行、带单位单元格、空值是常态，逐格判定的症状是
# 「大模型明明认出了这列，底层回答没有可用的数值列」——数据在，渲染却被拒了。
MIN_NUMERIC_SHARE = 0.5

# 表头最多往前找几行：合并标题 + 说明 + 空行，正经导出很少超过 4 行，留点余量。
HEADER_SCAN_ROWS = 10

# 与 dataflow._MISSING_TOKENS 同一批空值写法（那边为 IR 保留，这里为画图判定）。
_MISSING_TEXT = {"", "-", "--", "—", "n/a", "na", "null", "none", "nan", "#n/a", "#value!",
                 "#div/0!", "#ref!", "#name?", "无", "空", "缺失", "待定"}
# 允许挂在数字后面的单位尾巴：只认拉丁单位、度数、括号与比号。**故意不含中日韩字**，
# 否则「第3组」「5折」会被当成数值列，把分类变量画成连续量比不画更糟。
_UNIT_TAIL_RE = re.compile(r"^[A-Za-z°℃%‰/·*\-–—\s()（）\[\]]{1,14}$")
_LEAD_NUM_RE = re.compile(r"^[+-]?(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?")
_APPROX_RE = re.compile(r"^[≈~～><≥≤约]+")


def to_number(raw: Any) -> float | None:
    """单元格 → float，收不了返回 None（绝不折算成 0）。

    与 `dataflow._dec` 的分工要说清：那边为 IR 保留小数位与有效数字（Decimal），
    这边只服务画图，因此允许两件 `_dec` 不做的事——摘掉「290 K」这类已知单位尾巴
    （单位由轴标签单独承载）、把全角数字与千分位先归一化。两边都判不出来的格子，
    才是真的文本。
    """
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        f = float(raw)
        return f if math.isfinite(f) else None
    s = unicodedata.normalize("NFKC", str(raw)).strip()
    if not s or s.lower() in _MISSING_TEXT:
        return None
    s = _APPROX_RE.sub("", s)
    # 千分位与手写空格分组：1,204.5 / 1 204 → 1204.5 / 1204
    s = s.replace(",", "").replace(" ", "")
    try:
        f = float(s)
    except ValueError:
        m = _LEAD_NUM_RE.match(s)
        if not m:
            return None
        tail = s[m.end():]
        if not tail or not _UNIT_TAIL_RE.match(tail):
            return None
        try:
            f = float(m.group(0))
        except ValueError:
            return None
        if "%" in tail:
            f /= 100.0
        elif "‰" in tail:
            f /= 1000.0
    return f if math.isfinite(f) else None


def numeric_share(values: Any) -> float:
    """一批单元格里能被 `to_number` 收下的比例；空集合返回 0，别让除零冒充「全是数值」。"""
    vals = list(values)
    if not vals:
        return 0.0
    return sum(1 for v in vals if to_number(v) is not None) / len(vals)


def column_series(rows: list[dict], name: str) -> list[float | None]:
    """整列按 `to_number` 收成 float，收不下的位置留 None（下标仍与行对齐）。"""
    return [to_number(r.get(name)) for r in rows]


def numeric_columns(rows: list[dict], names: list[str] | None = None, *,
                    min_share: float = MIN_NUMERIC_SHARE) -> list[str]:
    """按「可转数比例」挑数值列，保住用户原始的列名。

    分母只算**有内容**的格子：一列里零星空缺是常态，把空格也计进分母，
    一张 30 行、缺 16 行的稀疏列就会被判成文本列，而它恰恰是用户想画的那根。
    """
    cols = [c for c in (names or (list(rows[0].keys()) if rows else [])) if c]
    out: list[str] = []
    for c in cols:
        filled = [r.get(c) for r in rows if not is_blank_cell(r.get(c))]
        if filled and numeric_share(filled) >= min_share:
            out.append(c)
    return out


def _fingerprint(raw: Any) -> str:
    """单元格的**形状**指纹：数字位/字母/汉字/符号，绝不落原值。

    日志里要的是「为什么这列没被判成数值」，不是用户的数据——`290 K` 与
    `1,204.5` 的指纹就足够定位问题，而原值进日志属于越界。
    """
    s = "" if raw is None else str(raw)
    if not s.strip():
        return "空"
    cls = "".join("9" if ch.isdigit() else "." if ch in ".,-" else
                  "A" if ch.isascii() and ch.isalpha() else
                  "_" if ch.isspace() else "C" if ord(ch) > 0x2E80 else "?"
                  for ch in s[:16])
    return f"{len(s)}字[{cls}]"


def column_report(rows: list[dict], names: list[str] | None = None, *,
                  probe: int = 25) -> list[dict]:
    """每列的判定依据（供 logger.info）：比例、取样的第一个收不进来的格子长什么样。

    `probe` 限制每列实际检查多少格——20k 行的表不必每格都试，前 probe 行的构成
    足以决定 0.5 这条线，而且这才是渲染真正会用到的那批行。
    """
    cols = [c for c in (names or (list(rows[0].keys()) if rows else [])) if c]
    out: list[dict] = []
    for c in cols:
        vals = [r.get(c) for r in rows[:probe]]
        filled = [v for v in vals if not is_blank_cell(v)]
        bad = next((v for v in filled if to_number(v) is None), None)
        out.append({"column": c, "probed": len(filled),
                    "numeric": sum(1 for v in filled if to_number(v) is not None),
                    # 分母与 numeric_columns 必须是同一件事，否则日志里的比例和实际判定对不上
                    "share": round(numeric_share(filled), 3),
                    "blank": len(vals) - len(filled),
                    "first_text_cell": _fingerprint(bad) if bad is not None else ""})
    return out


def pick_header_row(rows: list[list[Any]]) -> int:
    """找真正的表头行下标，找不到回 0（= 升级前的行为，绝不猜出新表头）。

    合并标题行是最常见的一类误判：`A1:C1` 合并写「表1 …」，pandas 只给 A 列值，
    于是列名变成「表1 …」+「列2」「列3」，而 `温度 T (K)` 掉进了数据行——
    模型报出的轴名在列里根本不存在，数值列也一列都凑不齐。判据取三条同时成立：

    1. 这一行有足够多非空格子（标题行通常只有 1 格）；
    2. 它自己不像数据行（可转数比例低于 `MIN_NUMERIC_SHARE`）；
    3. 它下面几行里至少有一行是数值主导的——证明「这行之后才是数据」。
    """
    width = max((len(r) for r in rows), default=0)
    if width < 2 or len(rows) < 3:
        return 0

    def filled(row: list[Any]) -> list[str]:
        return [t for t in (_scalar_to_text(c) for c in row) if t.strip()]

    for i in range(min(len(rows) - 1, HEADER_SCAN_ROWS)):
        cells = filled(rows[i])
        if len(cells) < max(2, math.ceil(width * 0.6)):
            continue
        if numeric_share(cells) >= MIN_NUMERIC_SHARE:
            continue
        if any(numeric_share(filled(r)) >= MIN_NUMERIC_SHARE for r in rows[i + 1:i + 4]):
            return i
    return 0


def is_blank_cell(raw: Any) -> bool:
    """这一格是不是「没有数据」：空白，或 `-` / `N/A` / `无` 这类占位写法。

    只给**数值列比例**当分母用，不参与删行——`_blank_row` 刻意不把 "-" 当空行，
    那是用户真写了内容。两者口径不同是故意的，别合并。
    """
    if raw is None:
        return True
    if isinstance(raw, float) and math.isnan(raw):
        return True
    s = str(raw).strip().lower().replace("﻿", "")
    return not s or s in _MISSING_TEXT


def _normalize(grid: list[list[Any]], *, native: bool, max_cell: int,
               max_rows: int) -> tuple[list[list[Any]], bool]:
    """删空行 → 限行数 → 补齐行宽 → 逐格收型。

    顺序不能换：标准库是「先删空行、再拿第 1 行当表头」，先收型再删就会把 None 变成 ""，
    判空结果一致但日期会被提前格式化，白折腾一遍。
    """
    rows = [list(r) for r in grid if not _blank_row(r)]
    truncated = len(rows) > max_rows
    rows = rows[:max_rows]
    width = max((len(r) for r in rows), default=0)
    return [[_cell(c, native=native, max_cell=max_cell)
             for c in (list(r) + [None] * (width - len(r)))] for r in rows], truncated


def _read_values(path: Path, engine: str, sheet: str | int | None,
                 max_rows: int, ext: str) -> tuple[list[list[Any]], bool]:
    """pandas 路径：读缓存值（公式按上次保存的结果），显式指定 engine。"""
    import pandas as pd

    try:
        # header=None：先拿原始二维网格，列名规则交给 _header_and_rows 统一处理，
        # 否则 pandas 会自己去重列名（A / A.1），用户看到的列名就变了。
        frames = pd.read_excel(path, sheet_name=0 if sheet is None else sheet,
                               engine=engine, header=None, nrows=max_rows + 1)
    except ImportError as exc:
        raise ValueError(ERR_ENGINE_MISSING.format(pkg=engine, fmt=f".{ext}")) from exc
    except FileNotFoundError as exc:
        raise ValueError(ERR_FILE_LOST) from exc
    except ValueError as exc:
        # pandas 对「指定的 sheet 不存在」也是 ValueError，这句话对用户有用，原样透出前半段
        raise ValueError(str(exc)[:200] or ERR_NO_SHEET) from exc
    except Exception as exc:
        raise _classify(exc, ext) from exc

    if frames is None or len(getattr(frames, "index", [])) == 0:
        raise ValueError(ERR_NO_SHEET)
    grid = [list(row) for row in frames.itertuples(index=False, name=None)]
    return grid, len(frames) > max_rows


def _read_formula_text(path: Path, sheet: str | int | None, max_rows: int) -> list[list[Any]]:
    """`formula_policy="formula"`：只读公式文本，绝不声称算出了值（§3.7）。"""
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise ValueError(ERR_ENGINE_MISSING.format(pkg="openpyxl", fmt=".xlsx")) from exc
    try:
        wb = load_workbook(str(path), data_only=False, read_only=True)
    except Exception as exc:
        raise _classify(exc, "xlsx") from exc
    try:
        if not wb.sheetnames:
            raise ValueError(ERR_NO_SHEET)
        try:
            ws = wb[wb.sheetnames[0]] if sheet is None else \
                (wb[sheet] if isinstance(sheet, str) else wb.worksheets[sheet])
        except (KeyError, IndexError) as exc:
            raise ValueError(f"表里没有这张工作表；可选：{wb.sheetnames}") from exc
        grid: list[list[Any]] = []
        for i, row in enumerate(ws.iter_rows(values_only=True)):
            if i > max_rows:
                break
            grid.append(list(row))               # data_only=False 时公式格就是 "=A1+B1" 文本
        return grid
    finally:
        wb.close()


def sheet_rows(path: str | Path, *, sheet: str | int | None = None, ext: str = "",
               max_rows: int = DEFAULT_MAX_ROWS,
               max_cell_chars: int = DEFAULT_MAX_CELL_CHARS,
               formula_policy: str = FORMULA_VALUE,
               native_types: bool = False) -> tuple[list[list[Any]], bool]:
    """读工作表为二维表（含表头行），返回 `(二维表, 是否被截断)`。

    `sheet` 留空 = 第一张表（与标准库同口径）；`formula_policy` 见模块文档；
    `native_types=True` 时值是 Python 原生标量，默认 False 一律收成字符串。
    """
    if formula_policy not in FORMULA_POLICIES:
        raise ValueError(f"EXCEL_FORMULA_POLICY 只能是 {'/'.join(FORMULA_POLICIES)}，"
                         f"收到 {formula_policy!r}")
    p = Path(path)
    if not p.exists():
        raise ValueError(ERR_FILE_LOST)
    e = (ext or p.suffix.lstrip(".")).lower()
    engine = engine_for(e)
    if engine is None:
        if e in LEGACY_SHEET_EXT:
            raise ValueError(ERR_LEGACY)
        raise ValueError(ERR_UNSUPPORTED.format(ext=e))
    if formula_policy == FORMULA_TEXT:
        if e in LEGACY_SHEET_EXT:
            raise ValueError("公式文本模式只支持 .xlsx/.xlsm：BIFF 二进制里读不出公式字符串")
        grid = _read_formula_text(p, sheet, max_rows)
        cut = len([r for r in grid if not _blank_row(r)]) > max_rows
    else:
        grid, cut = _read_values(p, engine, sheet, max_rows, e)
    rows, truncated = _normalize(grid, native=native_types,
                                max_cell=max_cell_chars, max_rows=max_rows)
    if not rows:
        raise ValueError(ERR_EMPTY)
    return rows, truncated or cut


def _header_and_rows(rows: list[list[Any]]) -> tuple[list[str], list[list[Any]]]:
    """表头与列名规则与 `storage._sheet_to_dicts` 逐字一致。

    两条解析路径共用 `pick_header_row`，列名规则也一样（空表头补 `列N`、重名后者覆盖前者）。
    判据只能改那一处：各写各的，同一张表在 stdlib / pandas 两档就会拿到不同列名。
    """
    i = pick_header_row(rows)
    head = [(str(c) or f"列{j + 1}").strip() for j, c in enumerate(rows[i])]
    return head, rows[i + 1:]


def table_rows(path: str | Path, ext: str, *, sheet: str | int | None = None,
               max_rows: int = DEFAULT_MAX_ROWS,
               max_cell_chars: int = DEFAULT_MAX_CELL_CHARS,
               formula_policy: str = FORMULA_VALUE,
               native_types: bool = False) -> tuple[list[dict[str, Any]], bool]:
    """表格文件 -> `([{列名: 值}], 是否截断)`，与 `storage.table_rows` 同形。"""
    rows, cut = sheet_rows(path, sheet=sheet, ext=ext, max_rows=max_rows,
                           max_cell_chars=max_cell_chars, formula_policy=formula_policy,
                           native_types=native_types)
    # 与 storage.table_rows 同一道过滤：pandas 把空白单元格读成 NaN，收型后变成空串，
    # 少过滤一遍就会给图表多画一个「空数据点」——两条路径必须给同一个点数。
    rows = [r for r in rows if any(str(c).strip() for c in r)]
    if len(rows) < 2:
        raise ValueError(ERR_ONLY_HEADER)
    head, body = _header_and_rows(rows)
    return [dict(zip(head, r)) for r in body], cut


def to_csv_text(rows: list[list[Any]]) -> str:
    """二维表 -> CSV 文本，供 `read_document` 把表格喂给 LLM（与标准库同一个 csv 口径）。"""
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(
        [["" if c is None else c for c in r] for r in rows])
    return buf.getvalue()


def sheet_names(path: str | Path, ext: str = "") -> list[str]:
    """列出工作表名（前端选表用）。读不出来就返回空表，不抛异常——它只用于展示。"""
    e = (ext or Path(path).suffix.lstrip(".")).lower()
    if e in LEGACY_SHEET_EXT:
        try:
            import xlrd
            return [str(s.name) for s in xlrd.open_workbook(str(path)).sheets()]
        except Exception:
            return []
    try:
        from openpyxl import load_workbook
        wb = load_workbook(str(path), read_only=True)
    except Exception:
        return []
    try:
        return list(wb.sheetnames)
    finally:
        wb.close()
