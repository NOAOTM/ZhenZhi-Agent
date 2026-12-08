import csv
import io
import json
import logging
import math
import os
import re
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any
from xml.etree.ElementTree import XMLPullParser

from . import db, excel_tool

logger = logging.getLogger("keyan.storage")

SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
# 上传不再按扩展名设白名单：类型闸门只会让用户「连选都选不上」。
# 这里只描述「哪一类能抽出文本」，抽不出文本的文件照样接收、下载、进历史。
TEXT_EXT = {"txt", "md", "csv", "tsv", "json", "tex", "log", "yaml", "yml", "html", "xml"}
IMAGE_EXT = {"png", "jpg", "jpeg", "webp", "gif", "bmp"}
SHEET_EXT = {"xlsx", "xlsm"}          # OOXML 是 zip+xml，标准库拆得动
LEGACY_SHEET_EXT = {"xls"}           # BIFF 二进制，标准库拆不动，只能如实降级
DOC_EXT = {"pdf", "docx"}
PARSEABLE_EXT = TEXT_EXT | IMAGE_EXT | SHEET_EXT | DOC_EXT
TABLE_EXT = {"csv", "tsv", "txt", "md", "log", "json", "xlsx", "xlsm", "xls"}
EXT_SAFE = re.compile(r"^[a-z0-9]{1,10}$")
NAME_STRIP = re.compile(r"[\x00-\x1f\x7f]")
MAX_UPLOAD = 5 * 1024 ** 3
PDF_MAX_PAGES = 30
CHUNK_TOKENS = 2000
CHUNK_OVERLAP = 150
TABLE_MAX_ROWS = 20000
SHEET_XML_CAP = 16 * 1024 * 1024
# 换表试探只读前这么几行：判「这页有没有数值列」看的是列的构成，不是全表长度。
# 没有这道上限，一个 8 张表、每张 2 万行的工作簿会把 16 万行全读一遍。
_SHEET_PROBE_ROWS = 400
# 3D 曲面要 X/Y/Z 三列：某张表凑齐三条轴就停止往前扫，不必把剩下的表全读一遍。
_AXES_NEEDED = 3

_root: Path | None = None
_reports_root: Path | None = None
_images_root: Path | None = None

# ---------------------------------------------------------------- 表格解析引擎开关
# 任务书 §3.1：旧的 zipfile+ElementTree 解析器一行不删，两条路径靠这个开关切换。
#   stdlib  = 永远走标准库（升级前的行为，回滚档）
#   pandas  = 永远走 pandas+openpyxl（缺库就直接报可执行错误，不偷偷回退）
#   auto    = 装了 pandas+openpyxl 就用新引擎，否则用标准库
EXCEL_PARSER_MODES = ("auto", "pandas", "stdlib")
_excel_parser = "auto"
_excel_formula_policy = excel_tool.FORMULA_VALUE
_excel_native_types = False


def excel_mode() -> str:
    """这次实际会走哪条解析路径（"pandas"/"stdlib"）——给日志、/health 和测试用。

    `pandas` 档**不会**因为缺库就悄悄退回标准库：那样用户以为自己在用新引擎，
    实际拿到的还是旧口径，比直接报错更糟。缺库就报错，错误里写清缺哪个包。
    """
    if _excel_parser == "stdlib":
        return "stdlib"
    if _excel_parser == "pandas":
        return "pandas"
    return "pandas" if excel_tool.available()[0] else "stdlib"


def excel_settings() -> dict[str, Any]:
    """当前表格解析口径（JSON 可序列化，直接塞进 /health）。"""
    return {"requested": _excel_parser, "effective": excel_mode(),
            "formula_policy": _excel_formula_policy, "native_types": _excel_native_types,
            "xlrd": excel_tool.xlrd_available()}


class TooLarge(Exception):
    pass


class BinaryContent(ValueError):
    """收到的是二进制、又抽不出文本：文件正常入库，只是没法预览/检索。

    单独一个类型是为了让索引层能把它记成 skipped 而不是 error——
    上传压缩包或 .doc 不是用户的错，不该在界面上标红「解析失败」。
    """


def configure(*, max_upload_bytes: int, report_dir: str = "",
              excel_parser: str = "auto", excel_formula_policy: str = "value",
              excel_native_types: bool = False) -> None:
    """由 lifespan 按 .env 覆盖上传上限、报告目录与表格解析引擎，非法值保持默认。"""
    global MAX_UPLOAD, _reports_root, _excel_parser, _excel_formula_policy, _excel_native_types
    if max_upload_bytes > 0:
        MAX_UPLOAD = int(max_upload_bytes)
    if report_dir:
        _reports_root = Path(report_dir)
        _reports_root.mkdir(parents=True, exist_ok=True)
    if excel_parser in EXCEL_PARSER_MODES:
        _excel_parser = excel_parser
    if excel_formula_policy in excel_tool.FORMULA_POLICIES:
        _excel_formula_policy = excel_formula_policy
    _excel_native_types = bool(excel_native_types)
    ok, why = excel_tool.available()
    if excel_parser == "pandas" and not ok:
        # 明确要新引擎却缺库：现在就说破，别等用户上传了表格才报一个看不懂的 ImportError
        logger.error("EXCEL_PARSER=pandas 但依赖不完整（%s），表格解析将直接报错；"
                     "请 pip install pandas openpyxl 或改回 EXCEL_PARSER=auto", why)
    logger.info("表格解析引擎 requested=%s effective=%s formula=%s native_types=%s",
                excel_parser, excel_mode(), _excel_formula_policy, _excel_native_types)


def init(root: str | Path) -> None:
    global _root, _images_root, _reports_root
    _root = Path(root)
    (_root / "files").mkdir(parents=True, exist_ok=True)
    (_root / "artifacts").mkdir(parents=True, exist_ok=True)
    _images_root = _root / "images"
    _images_root.mkdir(parents=True, exist_ok=True)
    if _reports_root is None:
        _reports_root = _root / "reports"
    _reports_root.mkdir(parents=True, exist_ok=True)


def files_dir() -> Path:
    assert _root is not None
    return _root / "files"


def reports_dir() -> Path:
    assert _reports_root is not None
    return _reports_root


def images_dir() -> Path:
    assert _images_root is not None
    return _images_root


def artifact_path(job_id: str, name: str) -> Path:
    assert _root is not None
    if not SAFE_NAME.match(name) or not re.match(r"^[a-f0-9]{32}$", job_id):
        raise ValueError("非法产物路径")
    return _root / "artifacts" / job_id / name


def _atomic_write(p: Path, content: str | bytes) -> None:
    """先写 .part 再 os.replace：渲染中途被杀也绝不会留下半截 PDF 让人以为成功。"""
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(p.name + ".part")
    try:
        with tmp.open("wb") as fh:
            fh.write(content.encode("utf-8") if isinstance(content, str) else content)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, p)
    except OSError:
        try:
            tmp.unlink()
        except OSError as clean_exc:
            logger.warning("临时产物 %s 写入失败且残留未清理：%s", tmp.name, clean_exc)
        raise


def write_artifact(job_id: str, name: str, content: str | bytes) -> str:
    _atomic_write(artifact_path(job_id, name), content)
    return f"/api/artifacts/{job_id}/{name}"


def purge_artifacts(job_id: str) -> None:
    import shutil
    assert _root is not None
    shutil.rmtree(_root / "artifacts" / job_id, ignore_errors=True)


# ---------------------------------------------------------------- 报告与图片落盘

def _job_dir(base: Path, job_id: str, name: str) -> Path:
    """报告/图片按任务分目录存放：URL 里带 job_id，鉴权时能直接核对归属，避免越权下载。"""
    if not SAFE_NAME.match(name) or not re.match(r"^[a-f0-9]{32}$", job_id):
        raise ValueError("非法文件路径")
    return base / job_id / name


def write_report(job_id: str, name: str, data: bytes) -> str:
    p = _job_dir(reports_dir(), job_id, name)
    _atomic_write(p, data)
    if not p.is_file() or p.stat().st_size != len(data):
        raise OSError(f"报告落盘校验失败：{p.name}")
    return f"/api/reports/{job_id}/{name}"


def reports_probe() -> str:
    """真写一个测试文件：报告目录不可写必须在启动/健康检查就暴露，而不是等第一份 PDF。

    返回空串表示正常，否则返回可读的失败原因（供 /health 与导出失败提示复用）。
    """
    try:
        d = reports_dir()
        d.mkdir(parents=True, exist_ok=True)
        t = d / ".write_test"
        t.write_text("ok", encoding="utf-8")
        t.unlink()
        return ""
    except OSError as exc:
        logger.error("报告目录不可写 %s :: %s: %s", reports_dir(), type(exc).__name__, exc)
        return f"{type(exc).__name__}: {exc}"


def report_path(job_id: str, name: str) -> Path:
    p = _job_dir(reports_dir(), job_id, name).resolve()
    if not p.is_relative_to(reports_dir().resolve()):
        raise ValueError("非法报告路径")
    return p


def cleanup_reports(retain_hours: int) -> int:
    """按 mtime 删除过期 PDF/HTML，返回删除文件数；空目录顺手清掉。"""
    if retain_hours <= 0 or not reports_dir().is_dir():
        return 0
    cutoff = time.time() - retain_hours * 3600
    removed = 0
    for f in reports_dir().rglob("*"):
        if f.is_file() and f.suffix.lower() in (".pdf", ".html", ".svg"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
                    removed += 1
            except OSError:
                continue
    for d in reports_dir().iterdir():
        if d.is_dir():
            try:
                next(d.iterdir())
            except StopIteration:
                d.rmdir()
            except OSError:
                continue
    return removed


def write_image(name: str, data: bytes) -> Path:
    p = images_dir() / name
    p.write_bytes(data)
    return p


def image_path(name: str) -> Path:
    if not SAFE_NAME.match(name) or not name.lower().endswith(".png"):
        raise ValueError("非法图片名")
    p = (images_dir() / name).resolve()
    if not p.is_relative_to(images_dir().resolve()):
        raise ValueError("非法图片路径")
    return p


# ---------------------------------------------------------------- 上传（流式）

def human_size(n: int) -> str:
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:g}GB"
    if n >= 1024 ** 2:
        return f"{n / 1024 ** 2:g}MB"
    return f"{n / 1024:g}KB"


def _safe_name(filename: str) -> str:
    """消毒用户可控的文件名：去路径、去控制字符，只留显示用的名字。"""
    name = (filename or "unnamed").replace("\\", "/").rsplit("/", 1)[-1]
    name = NAME_STRIP.sub("", name).strip()
    return name or "unnamed"


def _safe_ext(name: str) -> str:
    """扩展名只用于落盘文件名，必须白字符化——这里不做类型白名单，只做注入防护。

    浏览器传来的文件名是不可信的：`报告.xlsx/../../etc/passwd` 之类
    会让 ext 变成带路径的字符串，所以非 [a-z0-9] 一律当 `bin` 存。
    """
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    return ext if EXT_SAFE.match(ext) else "bin"


def new_spool(filename: str) -> "Spool":
    """任意类型都接收；能不能解析由索引层判定，不在这道门口拦人。"""
    name = _safe_name(filename)
    return Spool(uuid.uuid4().hex, _safe_ext(name), name[:120])


class Spool:
    """分段落盘：边收边写，超限立即中断，避免大文件占用内存。"""

    def __init__(self, fid: str, ext: str, name: str):
        self.fid = fid
        self.ext = ext
        self.name = name
        self.tmp = files_dir() / f"{fid}.part"
        self._fh = self.tmp.open("wb")
        self.size = 0

    def write(self, chunk: bytes) -> None:
        self.size += len(chunk)
        if self.size > MAX_UPLOAD:
            raise TooLarge(f"文件超过 {human_size(MAX_UPLOAD)} 上限，请拆分后再上传")
        self._fh.write(chunk)

    def abort(self) -> None:
        self._close()
        self.tmp.unlink(missing_ok=True)

    def commit(self) -> Path:
        self._close()
        final = files_dir() / f"{self.fid}.{self.ext}"
        self.tmp.replace(final)
        return final

    def _close(self) -> None:
        if not self._fh.closed:
            self._fh.close()


# ---------------------------------------------------------------- 文本抽取

def _est_tokens(s: str) -> int:
    cjk = len(re.findall(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", s))
    return max(1, cjk + (len(s) - cjk) // 4)


def _docx_text(path: str) -> str:
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    parts: list[str] = []
    with zipfile.ZipFile(path) as z:
        with z.open("word/document.xml") as fh:
            pull = XMLPullParser(["start", "end"])
            depth = 0
            buf: list[str] = []
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                pull.feed(chunk)
                for event, elem in pull.read_events():
                    if event == "start" and elem.tag == ns + "p":
                        depth += 1
                        buf = []
                    elif event == "end" and elem.tag == ns + "t":
                        if depth:
                            buf.append(elem.text or "")
                    elif event == "end" and elem.tag == ns + "p":
                        parts.append("".join(buf))
                        depth = max(0, depth - 1)
                if depth > 5000:
                    break
            pull.close()
    return "\n".join(p for p in parts if p.strip())


# ---------------------------------------------------------------- 表格（CSV / XLSX）

_SHEET_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def _col_index(ref: str) -> int:
    """`B7` -> 1：XLSX 允许跳格写单元格，缺了列号就会把数据整体左移。"""
    n = 0
    for ch in ref:
        if not ch.isalpha():
            break
        n = n * 26 + (ord(ch.upper()) - 64)
    return max(0, n - 1)


def _shared_strings(z: zipfile.ZipFile) -> list[str]:
    """sharedStrings.xml -> 文本池；XLSX 单元格里的 t="s" 存的是这里的下标。"""
    try:
        xml = z.read("xl/sharedStrings.xml")
    except KeyError:
        return []
    pool: list[str] = []
    for si in ET.fromstring(xml).iter(_SHEET_NS + "si"):
        pool.append("".join(t.text or "" for t in si.iter(_SHEET_NS + "t")))
    return pool


def _cell_text(cell: ET.Element, pool: list[str]) -> str:
    kind = cell.get("t") or ""
    if kind == "inlineStr":
        return "".join(t.text or "" for t in cell.iter(_SHEET_NS + "t"))
    node = cell.find(_SHEET_NS + "v")
    raw = (node.text or "") if node is not None else ""
    if kind == "s":
        try:
            return pool[int(raw)]
        except (IndexError, ValueError):
            return raw
    if kind == "b":
        return "TRUE" if raw == "1" else "FALSE"
    if kind == "e":
        return ""                       # 公式错误值（#N/A 之类）当空，别把乱码画进图
    return raw


def _sheet_names(z: zipfile.ZipFile) -> list[str]:
    return sorted((n for n in z.namelist()
                   if re.match(r"^xl/worksheets/sheet\d+\.xml$", n)),
                  key=lambda n: int(re.search(r"(\d+)", n.rsplit("/", 1)[-1]).group(1)))


def sheet_rows(path: str | Path, *, max_rows: int = TABLE_MAX_ROWS,
               sheet: int = 0) -> tuple[list[list[Any]], bool]:
    """读 XLSX 的**第 `sheet` 张**工作表，返回 (含表头的二维文本, 是否被截断)。

    默认只读第一张表，且**绝不合并多张表**：多表工作簿的「该用哪张表」得由用户指定，
    后端悄悄合并只会把两批不同量纲的点拼成一张对不上账的图。
    换表只发生在 `_sheet_grid()` 里——第一张表凑不出成对的绘图轴（`sheet_score` 低于
    `excel_tool.MIN_SHEET_SCORE`）时，才在前几张里换一张真有数据的表，并把「用了第几张」如实告诉模型和用户。

    这里是两条解析路径的唯一分岔口（任务书 §3.1）：`EXCEL_PARSER` 决定走
    pandas+openpyxl（`excel_tool`）还是走下面这段 zipfile+ElementTree 老代码。
    老代码一行都没删，`stdlib` 档下行为与升级前逐字一致。
    """
    if excel_mode() == "pandas":
        return _sheet_rows_pandas(path, max_rows=max_rows, sheet=sheet)
    try:
        with zipfile.ZipFile(path) as z:
            names = _sheet_names(z)
            if not names:
                raise ValueError("XLSX 里没有工作表，文件可能已损坏或不是 Excel 导出的表格")
            if sheet >= len(names):
                raise ValueError(f"表里只有 {len(names)} 张工作表，取不到第 {sheet + 1} 张")
            pool = _shared_strings(z)
            info = z.getinfo(names[sheet])
            raw = z.read(names[sheet])
            cut = info.file_size > SHEET_XML_CAP or len(raw) > SHEET_XML_CAP
            xml = raw[:SHEET_XML_CAP]
    except zipfile.BadZipFile as exc:
        raise ValueError(f"XLSX 打不开（不是有效的 zip 容器）：{exc}") from exc
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise ValueError(f"XLSX 工作表 XML 解析失败（文件被截断或加密？）：{exc}") from exc
    rows: list[list[str]] = []
    truncated = cut
    for row_el in root.iter(_SHEET_NS + "row"):
        cells: dict[int, str] = {}
        for i, cell in enumerate(row_el.iter(_SHEET_NS + "c")):
            ref = cell.get("r") or ""
            idx = _col_index(ref) if ref else i
            cells[idx] = _cell_text(cell, pool)
        if not cells:
            continue
        rows.append([cells.get(i, "") for i in range(max(cells) + 1)])
        if len(rows) > max_rows:
            rows.pop()
            truncated = True
            break
    # Excel 会省略行尾空单元格，行宽天然不齐。不补齐到最宽行的话，
    # 「最后一列没有值的行」会让下游 zip 直接把那一列整个丢掉（选列下拉里就看不见它）。
    width = max((len(r) for r in rows), default=0)
    rows = [r + [""] * (width - len(r)) for r in rows]
    return rows, truncated


def _sheet_rows_pandas(path: str | Path, *, max_rows: int,
                       sheet: int = 0) -> tuple[list[list[Any]], bool]:
    """pandas+openpyxl 路径：上限由 storage 传下去，保证两条路径共用同一套数。

    刻意不做「新引擎炸了就退回标准库」：那样用户拿到的是旧口径结果却毫不知情。
    缺依赖或解析失败一律抛中文 ValueError，运维把 `EXCEL_PARSER` 调回 `stdlib` 即可。
    """
    return excel_tool.sheet_rows(
        path, sheet=sheet, max_rows=max_rows, ext=Path(str(path)).suffix.lstrip("."),
        formula_policy=_excel_formula_policy, native_types=_excel_native_types)


def _sheet_count(path: str | Path) -> int:
    """工作表张数，只为「要不要往前多试一张表」服务。数不出来就当 1 张，绝不因此报错。"""
    try:
        if excel_mode() == "pandas":
            return len(excel_tool.sheet_names(path))
        with zipfile.ZipFile(path) as z:
            return len(_sheet_names(z))
    except Exception:
        return 1


def _sheet_grid(path: str | Path, *, max_rows: int = TABLE_MAX_ROWS
                ) -> tuple[list[list[Any]], bool, int]:
    """读工作表网格，返回 `(网格, 是否截断, 实际用了第几张表)`。

    默认就是第一张表（与升级前逐字一致）。只有一种情况会换表：**第一张表凑不出成对的绘图轴**
    （`excel_tool.sheet_score` < `MIN_SHEET_SCORE=2`，分数 = 既全是数值、又至少凑得出
    `MIN_PLOT_POINTS=4` 个点的列数）——典型是「说明页/封面在前、数据在第二张」，此时模型看到的
    预览里只有标题文字和几行物理常数，用户却确信自己传了数据，症状就是「没找到可用的数值列」。
    判据不能只是「第一张有没有数值列」：实测的量子热力文件第 1 张是模型说明页，
    `300.0 K`、`8.314463 J/(mol·K)` 这些参数全都能转成数字，弱判据永远不触发换表，
    40 行真数据就压在第二张里读不到。这时才在前 `MAX_SHEET_SCAN` 张里挑分数更高的一张，
    并且用浅读（只读前 `_SHEET_PROBE_ROWS` 行）试探，避免为一张 5 万行的表把每页都读满。

    换表必须留下痕迹：调用方拿到 index>0 时要在给模型的预览和给用户的说明里写明用了第几张表，
    后端悄悄换表比画错图更难查。
    """
    grid, cut = sheet_rows(path, max_rows=max_rows)
    total = _sheet_count(path)
    if total < 2:
        return grid, cut, 0
    score = excel_tool.sheet_score([r for r in grid if any(str(c).strip() for c in r)])
    if score >= excel_tool.MIN_SHEET_SCORE:
        return grid, cut, 0
    best, best_score = 0, score
    for i in range(1, min(total, excel_tool.MAX_SHEET_SCAN)):
        try:
            probe, _ = sheet_rows(path, max_rows=_SHEET_PROBE_ROWS, sheet=i)
        except ValueError:
            continue                      # 空表/损坏的附表直接跳过，别让整份文件读不出来
        s = excel_tool.sheet_score([r for r in probe if any(str(c).strip() for c in r)])
        if s > best_score:
            best, best_score = i, s
        if best_score >= _AXES_NEEDED:
            break                         # 已经凑齐三条轴，不必再把剩下的表全读一遍
    if best == 0:
        logger.info("[TABLE] 前 %d 张工作表最多只挑出 %d 个可绘图数值列，仍用第一张",
                    min(total, excel_tool.MAX_SHEET_SCAN), best_score)
        return grid, cut, 0
    logger.info("[TABLE] 第一张工作表挑不出成对的数值列（只 %d 个），改用第 %d 张的 %d 个重新解析",
                score, best + 1, best_score)
    return sheet_rows(path, max_rows=max_rows, sheet=best) + (best,)


def _rows_to_csv(rows: list[list[str]]) -> str:
    buf = io.StringIO()
    csv.writer(buf, lineterminator="\n").writerows(rows)
    return buf.getvalue()


def _delim_of(text: str) -> str:
    """嗅探分隔符：先看首行谁的次数多，制表符优先于逗号（Excel 复制出来常是 TSV）。"""
    head = next((ln for ln in text.splitlines() if ln.strip()), "")
    best, cnt = ",", head.count(",")
    for cand in ("\t", ";", "|"):
        if head.count(cand) > cnt:
            best, cnt = cand, head.count(cand)
    return best


def _sheet_to_dicts(rows: list[list[Any]], cut: bool = False) -> tuple[list[dict[str, Any]], bool]:
    """二维表 → [{列名: 值}]：xlsx、xls、CSV 共用同一套规则。

    表头是哪一行、列名怎么洗，全部由 `excel_tool.header_and_rows` 说——两条解析档、
    三种文件后缀必须同一套判据，否则合并标题行的文件换个 `EXCEL_PARSER`、
    或者从 CSV 换成 xlsx，就得到两套列名，模型报回来的轴名立刻对不上。
    """
    rows = [r for r in rows if any(str(c).strip() for c in r)]
    if len(rows) < 2:
        raise ValueError("XLSX 里只有表头或全空，没有可绘图的数据行")
    head, body = excel_tool.header_and_rows(rows)
    return [dict(zip(head, r)) for r in body], cut


def table_rows(path: str | Path, ext: str, *, limit_bytes: int = 8 * 1024 * 1024
               ) -> tuple[list[dict], bool]:
    """把表格类文件统一读成 [{列名: 值}]，供数据折线图与 3D 曲面共用同一条口径。

    返回 (数据行, 是否被截断)。不支持的类型抛 ValueError，中文原因直接给用户看。
    """
    ext = (ext or "").lower()
    if ext in LEGACY_SHEET_EXT:
        # 升级前 .xls 一律拒绝（TABLE_EXT 却含 xls，前端选了才发现解不了，见基线文档 §6-C4）。
        # 现在只有「pandas 档 + 装了 xlrd」才真读得动；条件不满足时保持原来的逐字文案，
        # 绝不为了少报错而悄悄换个引擎试试。
        if excel_mode() == "pandas" and excel_tool.xlrd_available():
            grid, cut, _ = _sheet_grid(path)
            return _sheet_to_dicts(grid, cut)
        raise ValueError("旧版 .xls 是二进制表格，当前解析器不支持；"
                         "请在 Excel 里另存为 .xlsx 或 .csv 后重新上传")
    if ext in SHEET_EXT:
        grid, cut, _ = _sheet_grid(path)
        return _sheet_to_dicts(grid, cut)
    if ext == "json":
        data = json.loads(Path(path).read_text(encoding="utf-8", errors="replace"))
        if isinstance(data, dict):
            data = next((v for v in data.values() if isinstance(v, list)), None)
        rows = [{k: ("" if v is None else v) for k, v in r.items()}
                for r in (data or []) if isinstance(r, dict)]
        if len(rows) < 2:
            raise ValueError("JSON 里找不到「对象数组」，无法当表格解析"
                             "（需要 [{列: 值}, …] 这种结构）")
        return rows[:TABLE_MAX_ROWS], len(rows) > TABLE_MAX_ROWS
    if ext in TABLE_EXT:
        text, cut = read_head(str(path), limit_bytes)
        # 走和 xlsx 同一个 _sheet_to_dicts：CSV 里也常有「表1 XXX」这种纯文字首行，
        # 用 DictReader 死认第一行会让真表头掉进数据里，列名变成一个长标题加两列空名。
        grid = [r for r in csv.reader(io.StringIO(text), delimiter=_delim_of(text))
                if any(str(c).strip() for c in r)]
        if len(grid) < 2:
            raise ValueError("文件里没有可解析的数据行（表头之外的空行已跳过）")
        rows, _ = _sheet_to_dicts(grid, cut)
        return rows[:TABLE_MAX_ROWS], cut or len(rows) > TABLE_MAX_ROWS
    raise ValueError(f"「.{ext}」不是可解析的表格；请另存为 CSV 或 XLSX 后再绘图")


def bruteforce_table(path: str | Path, ext: str) -> dict:
    """和 `table_rows` 同一条读表路径，额外回「后端认为哪些列是数值列」。

    存在的意义只有一个：用户看到「没找到可用的数值列」时，需要知道后端到底读出了什么列、
    其中哪些被判定成数值。走 `table_rows` 而不是 `excel_tool.parse_excel_bruteforce`，
    是为了让 `EXCEL_PARSER=stdlib` 回滚档依然生效——判据两档共用，读表引擎由开关决定。
    """
    rows, cut = table_rows(path, ext)
    out = excel_tool.brute_report(rows)
    out["truncated"] = bool(cut)
    return out


def read_document(path: str, ext: str) -> tuple[list[str], bool]:
    """返回 (每页/每段文本列表, 是否被截断)。PDF 取前 PDF_MAX_PAGES 页。"""
    if ext == "pdf":
        from pypdf import PdfReader
        reader = PdfReader(path)
        total = len(reader.pages)
        cap = min(total, PDF_MAX_PAGES)
        pages = [(reader.pages[i].extract_text() or "").strip() for i in range(cap)]
        return [p for p in pages], total > cap
    if ext == "docx":
        try:
            text = _docx_text(path)
        except (zipfile.BadZipFile, KeyError) as exc:
            raise ValueError(f"DOCX 打不开（缺少 word/document.xml 或不是有效的 Office 文件）："
                             f"{type(exc).__name__}") from exc
        if len(text.strip()) < 40:
            raise ValueError("DOCX 解析结果为空：文档可能是纯图片或受保护内容，请另存为文字版")
        return _split_plain(text), False
    if ext in SHEET_EXT:
        grid, cut, used = _sheet_grid(path)
        text = _rows_to_csv([r for r in grid if any(str(c).strip() for c in r)])
        if used:
            # 喂给模型的预览必须和绘图读同一张表，否则模型报出的列名在数据里根本不存在；
            # 换了表就在正文里写明白，让报告里的数字能追溯到用户自己的文件。
            text = (f"（注：本文件的数值数据取自第 {used + 1} 张工作表，"
                    f"第 1 张表里没有可用的数值列）\n" + text)
        if len(text.strip()) < 40:
            raise ValueError("XLSX 解析结果为空：表里没有可读的单元格内容")
        return _split_plain(text), cut
    if ext in IMAGE_EXT:
        return [], False
    raw = Path(path).read_bytes()
    if b"\x00" in raw[:8192]:
        raise BinaryContent("文件是二进制内容，没有可检索的文本（原文件已保存，可随时下载）")
    text = raw.decode("utf-8", errors="replace")
    probe = text[:200000]
    junk = sum(1 for ch in probe if ch == "\ufffd" or (ch < "\x20" and ch not in "\t\n\r"))
    if probe and junk * 10 > len(probe):
        raise BinaryContent("文件内容不是可识别的文本编码（原文件已保存，可随时下载）")
    if not text.strip():
        raise ValueError("文件内容为空，无法解析")
    return _split_plain(text), False


def _split_plain(text: str) -> list[str]:
    """非分页文档按 ~CHUNK_TOKENS 切成「页」，保证后续分块与检索口径一致。"""
    out: list[str] = []
    cur: list[str] = []
    tokens = 0
    for line in text.splitlines(keepends=True):
        cur.append(line)
        tokens += _est_tokens(line)
        if tokens >= CHUNK_TOKENS:
            out.append("".join(cur).strip())
            cur, tokens = [], 0
    if cur:
        out.append("".join(cur).strip())
    return [p for p in out if p]


def build_chunks(pages: list[str]) -> list[dict]:
    """页内再按 CHUNK_TOKENS 细分，块间保留 CHUNK_OVERLAP 重叠。"""
    chunks: list[dict] = []
    for page_no, page in enumerate(pages, 1):
        paras = [p for p in re.split(r"\n{2,}", page) if p.strip()] or ([page] if page.strip() else [])
        buf = ""
        for para in paras:
            if buf and _est_tokens(buf) + _est_tokens(para) > CHUNK_TOKENS:
                chunks.append({"i": len(chunks), "page": page_no,
                               "tokens": _est_tokens(buf), "text": buf.strip()})
                buf = _tail(buf, CHUNK_OVERLAP)
            buf = (buf + "\n\n" + para) if buf else para
            while _est_tokens(buf) > CHUNK_TOKENS * 2:
                cut = len(buf) // 2
                chunks.append({"i": len(chunks), "page": page_no,
                               "tokens": _est_tokens(buf[:cut]), "text": buf[:cut].strip()})
                buf = buf[cut:]
        if buf.strip():
            chunks.append({"i": len(chunks), "page": page_no,
                           "tokens": _est_tokens(buf), "text": buf.strip()})
    for n, c in enumerate(chunks):
        c["i"] = n
    return chunks


def _tail(text: str, tokens: int) -> str:
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi) // 2
        if _est_tokens(text[mid:]) > tokens:
            lo = mid + 1
        else:
            hi = mid
    return text[lo:]


#: 沉浸式阅读一次最多给多少字符。再大浏览器渲染会卡死，而且没人能在页面上读完。
READ_TEXT_CAP = 200_000


#: 认作「重叠」的最短公共段。中文一个字算一个 token，块间重叠约 150 字，
#: 12 字连续相同在正文里几乎不可能是巧合；再短就只是标点撞车，去掉只会啃掉句子。
_MIN_OVERLAP_CHARS = 12


def _is_text(seg: str) -> bool:
    return bool(re.search(r"[\u4e00-\u9fff3040-\u30ffA-Za-z0-9]", seg))


def strip_chunk_overlap(chunks: list[dict]) -> str:
    """把带重叠的分块拼回连续正文。

    分块时下一块会以 `buf = _tail(buf, CHUNK_OVERLAP)` 开头，直接 join 就会把重叠
    那段字重复两遍——阅读视图里表现为「同一句话凭空白一遍」，比排版难看更误导人。
    这里在上一块尾部与下一块头部找最长公共段（限 400 字内，够覆盖 150 token 的重叠）
    并只留一份。整块都被上一块吃掉的（末页常见）直接丢弃，不看长度——它没有新信息。
    """
    out: list[str] = []
    for c in chunks:
        text = str(c.get("text") or "").strip()
        if not text:
            continue
        if out:
            prev = out[-1]
            limit = min(len(prev), len(text), 400)
            for n in range(limit, _MIN_OVERLAP_CHARS - 1, -1):
                seg = prev[-n:].strip()
                if len(seg) >= _MIN_OVERLAP_CHARS and _is_text(seg) and seg == text[:n].strip():
                    text = text[n:].strip()
                    break
            else:
                if text in prev:      # 整块重复：无论多短都是同一句话
                    continue
        if text:
            out.append(text)
    return "\n\n".join(out)


def reading_text(rec: dict, cap: int = READ_TEXT_CAP) -> dict:
    """沉浸式阅读的正文来源：只给文件属主，且只读已经落盘的东西，不重新解析。

    纯文本类直接读原件（排版与原文一字不差）；PDF/docx/xlsx 用索引里已有的分块拼接，
    这种情况下 `notice` 会写清「按解析块重组，排版与原件不同」——不假装它是原文版式。
    扫描件/加密 PDF 抽不出文本，返回空串加如实原因，让前端提示去用 PDF 原样预览。
    """
    ext = (rec.get("ext") or "").lower()
    path = Path(str(rec.get("path") or ""))
    if ext in TEXT_EXT and path.is_file():
        raw = path.read_text(encoding="utf-8", errors="replace")
        return {"text": raw[:cap], "chars": len(raw), "truncated": len(raw) > cap,
                "source": "file", "notice": "" if len(raw) <= cap
                else f"文件共 {len(raw)} 字符，已截断到前 {cap} 字符。"}
    jp = index_path(rec)
    if not jp.is_file():
        return {"text": "", "chars": 0, "truncated": False, "source": "index",
                "notice": "该文件尚未解析出文本（扫描件、加密或后端不支持的格式），"
                          "请用 PDF 原样预览阅读。"}
    chunks: list[dict] = []
    with jp.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                chunks.append(json.loads(line))
            except ValueError:
                continue
    text = strip_chunk_overlap(chunks)
    pages = {int(c.get("page") or 0) for c in chunks if c.get("page")}
    return {"text": text[:cap], "chars": len(text), "truncated": len(text) > cap,
            "source": "index",
            "notice": (f"正文由解析分块重组（共 {len(chunks)} 块、覆盖 {len(pages)} 页），"
                       f"排版与原件不同{f'；已截断到前 {cap} 字符' if len(text) > cap else ''}。")}


def index_path(rec: dict) -> Path:
    return Path(str(rec["path"]) + ".jsonl")


def index_file(rec: dict, force: bool = False) -> dict:
    """解析 + 分块落盘，只回元信息。正文不进任何列表/上传响应——
    唯一能读到正文的是属主本人的 `GET /api/files/{fid}/text`（沉浸式阅读），
    它走 `_own_file` 校验，别人的文件 404。"""
    fid, ext = rec["id"], rec["ext"]
    if ext in IMAGE_EXT:
        db.update_file_index(fid, pages=1, chars=0, chunks=0, truncated=0,
                             index_status="skipped", index_error="")
        return meta_from_record({**rec, "pages": 1, "chars": 0, "chunks": 0,
                                 "truncated": False, "index_status": "skipped",
                                 "index_error": ""})
    if ext not in PARSEABLE_EXT:
        # 压缩包、老版 .doc、音视频……接收但不解析：这不是错误，界面不该标红
        db.update_file_index(fid, pages=0, chars=0, chunks=0, truncated=0,
                             index_status="skipped", index_error="")
        return meta_from_record({**rec, "pages": 0, "chars": 0, "chunks": 0,
                                 "truncated": False, "index_status": "skipped",
                                 "index_error": ""})
    if not force:
        if index_path(rec).is_file() and (rec.get("chunks") or 0) > 0:
            return meta_from_record(rec)

    truncated = False
    try:
        pages, truncated = read_document(str(rec["path"]), ext)
        text = "\n".join(pages)
        if len(text.strip()) < 40:
            raise ValueError(_empty_hint(ext))
        chunks = build_chunks(pages)
        if not chunks:
            raise ValueError(_empty_hint(ext))
        tmp = index_path(rec).with_suffix(".jsonl.part")
        with tmp.open("w", encoding="utf-8") as fh:
            for c in chunks:
                fh.write(json.dumps(c, ensure_ascii=False) + "\n")
        tmp.replace(index_path(rec))
        total_pages = _total_pages(rec, ext, len(pages))
        status, err = "ok", ""
    except BinaryContent as exc:
        text, chunks, total_pages, truncated = "", [], 0, False
        status, err = "skipped", ""
        logger.info("文件 %s（.%s）无可抽取文本：%s", rec["name"], ext, exc)
    except Exception as exc:
        text, chunks, total_pages, truncated = "", [], 0, False
        status, err = "error", str(exc)

    parsed = min(PDF_MAX_PAGES, total_pages) if ext == "pdf" else len(chunks)
    db.update_file_index(fid, pages=total_pages, chars=len(text), chunks=len(chunks),
                         truncated=1 if truncated else 0, index_status=status, index_error=err)
    return meta_from_record({**rec, "pages": total_pages, "chars": len(text),
                             "chunks": len(chunks), "truncated": bool(truncated),
                             "index_status": status, "index_error": err})


def _empty_hint(ext: str) -> str:
    if ext == "pdf":
        return "PDF 解析结果为空：疑似扫描件或加密文档，请改用文字版 PDF 或粘贴文本"
    return "解析结果为空：文件可能没有可读文本"


def _total_pages(rec: dict, ext: str, parsed_pages: int) -> int:
    if ext != "pdf":
        return parsed_pages
    try:
        from pypdf import PdfReader
        return len(PdfReader(str(rec["path"])).pages)
    except Exception:
        return parsed_pages


def meta_from_record(rec: dict) -> dict:
    ext = rec["ext"]
    pages = rec.get("pages") or 0
    truncated = bool(rec.get("truncated"))
    chunks = rec.get("chunks") or 0
    status = rec.get("index_status") or "ok"
    err = rec.get("index_error") or ""
    parsed = min(PDF_MAX_PAGES, pages) if ext == "pdf" else chunks
    if status == "skipped":
        notice = (f"✅ 文件 {rec['name']} 已接收，图片文件无需解析" if ext in IMAGE_EXT
                  else f"✅ 文件 {rec['name']} 已上传，暂不支持预览")
    elif status == "error":
        notice = f"⚠️ 文件 {rec['name']} 已接收，但解析失败：{err}"
    elif ext == "pdf":
        tail = f"（本次仅解析前 {PDF_MAX_PAGES} 页）" if truncated else ""
        notice = f"✅ 文件 {rec['name']} 已接收，共 {pages} 页，可正常解析{tail}"
    else:
        notice = f"✅ 文件 {rec['name']} 已接收，约 {parsed} 段 / {chunks} 块，可正常解析"
    return {
        "id": rec["id"], "name": rec["name"], "size": rec["size"], "ext": ext,
        "created_at": rec.get("created_at"), "pages": pages, "pages_parsed": parsed,
        "chars": rec.get("chars") or 0, "chunks": chunks, "truncated": truncated,
        "index_status": status, "index_error": err or None, "notice": notice,
    }


def ensure_meta(rec: dict) -> dict:
    """给已索引过的记录拼出对外元信息；没索引过则现场索引。"""
    if (rec.get("chunks") or 0) > 0 or rec.get("index_status") in ("skipped", "error"):
        return meta_from_record(rec)
    return index_file(rec, force=True)


# ---------------------------------------------------------------- 检索

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_-]{1,}|[\u4e00-\u9fff]{2,}")


def query_terms(q: str) -> list[str]:
    terms: list[str] = []
    for m in _WORD.finditer(q or ""):
        tok = m.group()
        if tok.isascii():
            terms.append(tok.lower())
        else:
            terms.extend(tok[i:i + 2] for i in range(max(1, len(tok) - 1)))
            if len(tok) <= 4:
                terms.append(tok)
    seen, out = set(), []
    for t in terms:
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out[:64]


def load_chunks(rec: dict) -> list[dict]:
    p = index_path(rec)
    if not p.is_file():
        return []
    out = []
    bad = 0
    with p.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception as exc:
                bad += 1
                if bad == 1:
                    logger.warning("索引 %s 存在损坏的分片行，已跳过：%s", p.name, exc)
    if bad:
        logger.warning("索引 %s 共 %d 行无法解析，检索覆盖范围会受影响", p.name, bad)
    return out


def _select(chunks: list[dict], query: str, budget_tokens: int,
            max_chunks: int = 8) -> list[dict]:
    """IDF 加权的词法检索：稀有词更能决定相关性。"""
    if not chunks:
        return []
    terms = query_terms(query)
    if not terms:
        return chunks[:max_chunks]
    lows = [c.get("text", "").lower() for c in chunks]
    n = len(chunks)
    weight = {}
    for t in terms:
        df = sum(1 for low in lows if t in low)
        base = 1.0 if len(t) > 2 else 0.6
        weight[t] = base * math.log(1.0 + n / (1.0 + df))
    scored = []
    for c, low in zip(chunks, lows):
        s = 0.0
        for t in terms:
            k = low.count(t)
            if k:
                s += weight[t] * min(k, 4)
        if s:
            s /= max(1.0, math.log(2.0 + c.get("tokens", 200) / 200.0))
        scored.append((s, c))
    scored.sort(key=lambda x: (-x[0], x[1].get("i", 0)))
    if not scored or scored[0][0] <= 0:
        return chunks[:max_chunks]          # 查询词与正文无交集：退回开头，别空手而归
    picked: list[dict] = []
    used = 0
    for score, c in scored:
        if not score or len(picked) >= max_chunks:
            break
        t = c.get("tokens", _est_tokens(c.get("text", "")))
        if picked and used + t > budget_tokens:
            break
        picked.append(c)
        used += t
    picked.sort(key=lambda c: c.get("i", 0))
    return picked


def retrieve(rec: dict, query: str, budget_tokens: int = 1600) -> list[dict]:
    return _select(load_chunks(rec), query, budget_tokens)


def select_from_text(text: str, query: str, budget_tokens: int = 2000) -> list[dict]:
    """粘贴文本走同一套分块 + 检索口径，不落盘。"""
    return _select(build_chunks(_split_plain(text)), query, budget_tokens)


def excerpts(rec: dict, query: str, budget_tokens: int = 1600) -> str:
    meta = ensure_meta(rec)
    if meta["index_status"] != "ok":
        raise ValueError(meta["index_error"] or f"「{rec['name']}」无法解析")
    picked = retrieve(rec, query, budget_tokens)
    if not picked:
        raise ValueError(f"「{rec['name']}」没有可检索到的正文片段")
    unit = "页" if meta["ext"] == "pdf" else "块"
    return "\n\n".join(
        f"〔{rec['name']} · 第 {c.get('page', '?')} {unit}〕\n{c.get('text', '')}"
        for c in picked)


def read_head(path: str, limit_bytes: int) -> tuple[str, bool]:
    """按字节上限读取（CSV 绘图用），返回 (文本, 是否被截断)。"""
    p = Path(path)
    cut = p.stat().st_size > limit_bytes
    with p.open("rb") as fh:
        raw = fh.read(limit_bytes)
    return raw.decode("utf-8", errors="replace"), cut
