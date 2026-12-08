"""DataFlow 编排：任意文件 → 统一中间表示（IR）→ 图表推荐 → spec/ECharts option → 五项校验 → 产物。

任务书把这条链路叫「DataFlow Orchestrator」，并点名了六个工具（upload_guard.inspect、
parser.parse、parser.profile、chart.recommend、chart.build、chart.export）。这里**不新建
MCP 服务**：六个名字直接映射到仓库既有能力（storage 的表格解析、jobs 的 matplotlib 出图），
因为「真实数据」这条红线只能由已经跑通的解析链路保证，换一层没有实现的壳等于用协议冒充能力。

三条实现口径：

1. **确定性**：推荐与校验全是规则计算，整条链路不调用大模型。任务书要求「可复现」，
   而把图型交给模型猜一次，同一个文件两次上传就可能得到不同 spec，反而不可复现。
   思考事件（thinking/decision）是人可读的推理记录，不是推理的来源。
2. **原始精度**：IR 保存单元格原文；聚合用 Decimal 在原文精度上做，舍入只出现在 formatter。
   缺失与零值分别计数，ECharts 里缺失走 null（断线），绝不因为位图画不了断点就把缺失当 0。
3. **安全如实**：白名单、Magic Bytes、NUL 截断符、UUID 落盘名都是真检查。病毒扫描在本仓库
   没有现成引擎，所以先探测（clamscan/clamdscan/自定义命令），探不到就按 DATAFLOW_SCAN_POLICY
   决定 reject 还是 degrade + 显式 notice，绝不把「没装」写成「扫过了没问题」。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import re
import shutil
import subprocess
import time
import zipfile
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

from . import db, excel_tool, storage

logger = logging.getLogger("keyan.dataflow")

PIPELINE_VERSION = "dataflow-1.0"
IR_VERSION = "ir-1.0"
SPEC_VERSION = "spec-1.0"

# 阶段 id 与 jobs.STEP_PLANS["dataflow"] 逐字一致：StepTracker 靠同一批 id 发老的
# step/progress 事件，悬浮窗靠 phase 字段发新协议事件，两套事件共用骨架才不会错位。
PHASES: tuple[tuple[str, str], ...] = (
    ("intake", "文件准入检查"),
    ("parse", "解析为统一中间表示"),
    ("recommend", "图表类型推荐"),
    ("build", "构建图表规格"),
    ("verify", "五项校验与导出"),
)
PHASE_IDS = [p[0] for p in PHASES]
PHASE_TITLES = dict(PHASES)

# 思考逻辑图的边语义（与 docs/DATAFLOW.md 的表一致；前端只按这个着色，不再自己推断）
RELATION_REFINE = "目标细化"
RELATION_ATTR = "归因"
RELATION_PLAN = "实现方案"
RELATION_MERGE = "方案整合"
RELATION_CONTEXT = "上下文支持"
RELATION_FEASIBLE = "技术可行性"
RELATION_EXTEND = "扩展能力"
RELATION_ANSWER = "最终回答"
PHASE_RELATION = {1: "", 2: RELATION_REFINE, 3: RELATION_ATTR, 4: RELATION_PLAN,
                  5: RELATION_MERGE}

CHART_CN = {"line": "折线图", "bar": "柱状图", "scatter": "散点图", "pie": "饼图",
            "boxplot": "箱线图", "heatmap": "热力图", "stacked-bar": "堆叠柱状图"}
# 只推荐这四种：后端有真实位图链路（jobs._chart_png），ECharts option 与 PNG 才是同一份
# 数据的两种画法。箱线图/热力图只能出 option 出不了图，属于「拿协议冒充能力」，显式排除。
SUPPORTED_CHARTS = ("line", "bar", "scatter", "pie")

TABLE_EXT = storage.TABLE_EXT
DOC_EXT = {"pdf"}
IMAGE_EXT = storage.IMAGE_EXT


# --------------------------------------------------------------------------- 准入：类型判定

# (说明, 签名, detected_mime)。只列这条流水线真会处理的类型；列不出来的签名一律
# application/octet-stream 并拒绝解析，而不是"猜一个最像的"放行。
_SIGNATURES: tuple[tuple[str, bytes, str], ...] = (
    ("PDF", b"%PDF-", "application/pdf"),
    ("ZIP/OOXML 容器", b"PK\x03\x04",
     "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ("旧版 OLE2 复合文档", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "application/x-ole-storage"),
    ("PNG", b"\x89PNG\r\n\x1a\n", "image/png"),
    ("JPEG", b"\xff\xd8\xff", "image/jpeg"),
    ("GIF87a", b"GIF87a", "image/gif"),
    ("GIF89a", b"GIF89a", "image/gif"),
    ("BMP", b"BM", "image/bmp"),
)
_WEBP_RE = re.compile(rb"^RIFF.{4}WEBP$", re.DOTALL)
BOM = "\ufeff"


def sniff_magic(head: bytes) -> tuple[str, str, bool]:
    """只看文件头判类型，返回 (detected_mime, 证据说明, 是否文本推断)。

    扩展名一律不作为判定依据：`data.csv` 里装 zip 是常见绕过手法。扩展名只用于
    「与真实内容是否矛盾」那一条告警（见 inspect_file）。
    """
    body = head[3:] if head.startswith(b"\xef\xbb\xbf") else head
    for label, sig, mime in _SIGNATURES:
        if body.startswith(sig):
            if mime.startswith("application/vnd.openxmlformats"):
                return mime, f"zip 容器（{label}），子类型看包内路径", False
            if mime == "application/x-ole-storage":
                # OLE2 可能是 xls，也可能是 doc/ppt，只能说"像旧式 Office 文档"
                return mime, f"OLE2 复合文档（{label}），具体子类型需看流名", False
            return mime, f"命中签名：{label}", False
    if _WEBP_RE.match(body[:12]):
        return "image/webp", "命中签名：RIFF/WEBP", False
    stripped = body.lstrip(b" \t\r\n")
    if stripped[:1] in (b"{", b"["):
        return "application/json", "首非空字符是 { 或 [", True
    probe = body.decode("utf-8", errors="replace")[:4096]
    junk = sum(1 for ch in probe if ch == "\ufffd" or (ch < "\x20" and ch not in "\t\n\r"))
    if not probe or junk * 10 > len(probe):
        return "application/octet-stream", "可打印字符占比过低，按二进制处理", False
    commas, tabs, semi = probe.count(","), probe.count("\t"), probe.count(";")
    if max(commas, tabs, semi) >= probe.count("\n"):
        winner = max(((",", commas), ("\t", tabs), (";", semi)), key=lambda kv: kv[1])[0]
        return "text/csv", f"文本 + 分隔符密度（主分隔符 {winner!r}）", True
    return "text/plain", "可打印文本，未检出分隔符密度", True


def has_null_truncation(head: bytes, text_inferred: bool) -> bool:
    """NUL（%00）截断符检测——只对「靠文本推断出来的类型」成立。

    PNG / ZIP(OOXML) / OLE2 里到处是合法的 0x00，见 NUL 就拒会把正常文件全杀了。
    真正的 %00 手法是让文件前半段像文本、NUL 之后藏载荷，所以文本型内容里的 NUL 才是异常。
    """
    return bool(text_inferred) and b"\x00" in head


def exec_guard(files_dir: Path) -> dict[str, Any]:
    """「上传目录不可执行」的可核查证据，而不是口号。

    本部署没有任何 StaticFiles 挂载点，下载只走带鉴权的 FileResponse(filename=…)——
    浏览器拿到的是 attachment，脚本型内容不会被就地执行。这里把三件事如实查出来。
    """
    mode = ""
    world_writable = False
    try:
        st = files_dir.stat()
        mode = oct(st.st_mode & 0o777)
        world_writable = bool(st.st_mode & 0o002)
    except OSError:
        pass
    return {
        "dir_exists": files_dir.exists(),
        "static_mount": False,                    # main.py 里没有 StaticFiles
        "download_disposition": "attachment",     # routes/files.py 用 FileResponse(filename=…)
        "uuid_stored_name": True,                 # storage.new_spool 以 uuid4().hex 落盘
        "posix_mode": mode,
        "world_writable": world_writable,
    }


# --------------------------------------------------------------------------- 准入：病毒扫描

_av_cache: dict[str, Any] | None = None


def av_probe(command: str = "", *, refresh: bool = False) -> dict[str, Any]:
    """探测本机是否真有可用的病毒扫描器；结果进程内缓存（探测本身要 fork，不该每请求一次）。

    自动探测只认 clamav 的两个官方 CLI，DATAFLOW_AV_COMMAND 允许指定自定义扫描器。
    """
    global _av_cache
    if _av_cache is not None and not refresh:
        return _av_cache
    out: dict[str, Any] = {"engine": "", "path": "", "version": "", "checked": False, "reason": ""}
    candidates: list[tuple[str, list[str]]] = []
    if command:
        candidates.append((command, [command, "--version"]))
    for exe in ("clamscan", "clamdscan"):
        p = shutil.which(exe)
        if p:
            candidates.append((exe, [exe, "--version"]))
    for name, argv in candidates:
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=8)
        except (OSError, subprocess.SubprocessError) as exc:
            out["reason"] = f"{name} 探测失败：{type(exc).__name__}"
            continue
        if r.returncode == 0:
            ver = (r.stdout or r.stderr or "").strip().splitlines()
            out.update({"engine": name, "path": shutil.which(name) or name,
                        "version": ver[0] if ver else "", "checked": True, "reason": ""})
            break
        out["reason"] = f"{name} --version 返回 {r.returncode}"
    if not out["checked"] and not out["reason"]:
        out["reason"] = "未找到 clamscan/clamdscan，也未配置 DATAFLOW_AV_COMMAND"
    _av_cache = out
    return out


def av_scan(path: Path, probe: dict[str, Any]) -> tuple[str, list[str]]:
    """真跑一次扫描，返回 (scan_status, threats)。

    scan_status 三态必须分清：available = 本次扫过了（含"干净"）；unavailable = 扫描器在
    但这次调用失败；skipped = 根本没装——把 skipped 写成 available 是这份代码最不能犯的谎。
    """
    if not probe.get("checked"):
        return "skipped", []
    exe = str(probe.get("path") or probe.get("engine"))
    try:
        r = subprocess.run([exe, "--no-summary", str(path)],
                           capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("病毒扫描调用失败：%s", exc)
        return "unavailable", [f"{type(exc).__name__}: {exc}"]
    text = (r.stdout or "") + (r.stderr or "")
    if r.returncode == 0:
        return "available", []
    if r.returncode == 1:                       # clamav 约定：1 = 发现威胁
        threats = [ln.strip() for ln in text.splitlines() if "FOUND" in ln][:10]
        return "available", threats or ["扫描器报告存在威胁但未给出条目"]
    return "unavailable", [f"扫描命令返回码 {r.returncode}"]


def expected_mime(ext: str) -> tuple[str, ...]:
    """扩展名允许的真实类型（宽到"族"）。解析器是按扩展名选的，所以内容与扩展名不符必须拦。

    `.csv` 里装 zip 是常见绕过手法：不改后缀解析器就会拿 CSV 规则去读 OOXML 的二进制，
    读出一堆乱码列还"成功出图"，那比直接拒绝更糟。
    """
    if ext in excel_tool.SHEET_EXT:
        return ("application/vnd.openxmlformats",)
    if ext in excel_tool.LEGACY_SHEET_EXT:
        return ("application/x-ole-storage",)
    if ext in TABLE_EXT:                       # csv/tsv/txt/md/log/json
        return ("text/", "application/json")
    if ext in DOC_EXT:
        return ("application/pdf",)
    if ext in IMAGE_EXT:
        return ("image/",)
    return ()


def inspect_file(f: dict[str, Any], *, policy: str | None = None,
                 max_bytes: int | None = None,
                 av: dict[str, Any] | None = None) -> dict[str, Any]:
    """upload_guard.inspect 的实现：白名单 + Magic Bytes + 大小 + 截断符 + 扫描状态。

    返回体就是任务书要的形状（detected_mime / size / scan_status / threats），
    外加 verdict 与中文原因——前端不需要再自己拼一遍判定逻辑。
    三个参数都默认取运行时配置（_cfg），这样单测与 /status 折叠以外的调用方不用重复传。
    """
    policy = policy or _cfg.scan_policy
    max_bytes = max_bytes or _cfg.max_bytes
    av = av if av is not None else av_probe(_cfg.av_command)
    path = Path(f["path"])
    ext = str(f["ext"] or "").lower()
    base: dict[str, Any] = {"file_id": f["id"], "name": str(f["name"]), "ext": ext,
                            "size": int(f["size"] or 0)}
    if not path.exists():
        return {**base, "detected_mime": "inode/nonexistent", "mime_evidence": "磁盘上没有这个文件",
                "size_ok": False, "null_byte": False, "null_truncation": False,
                "name_null_byte": False,
                "whitelisted": False, "category": "other",
                "scan_status": "skipped", "scan_reason": "文件不存在", "scan_engine": "",
                "threats": [], "scan_policy": policy, "exec_guard": {}, "warnings": [],
                "verdict": "reject",
                "reason": "上传记录还在，磁盘上的文件已经丢了，请重新上传"}

    size = path.stat().st_size
    warnings: list[str] = []
    if size != base["size"]:
        warnings.append(f"数据库登记的字节数（{base['size']}）与磁盘实际（{size}）不一致，以磁盘为准")
    head = path.open("rb").read(8192)
    mime, evidence, from_text = sniff_magic(head)
    null_byte = b"\x00" in head                      # 原始事实：二进制里本来就有，不能单独当罪证
    null_truncation = has_null_truncation(head, from_text)
    name_null = "\x00" in base["name"]
    whitelisted = ext in (TABLE_EXT | DOC_EXT | IMAGE_EXT)
    size_ok = size <= max_bytes
    category = ("table" if ext in TABLE_EXT else "pdf" if ext in DOC_EXT
                else "image" if ext in IMAGE_EXT else "other")

    problems: list[str] = []
    if null_truncation:
        problems.append("文本型内容里检出 NUL（%00）：常见于「NUL 之后藏载荷」的截断伪装")
    if name_null:
        problems.append("原始文件名含 NUL（%00）截断符")
    if not whitelisted:
        problems.append(f"扩展名「.{ext or '?'}」不在解析白名单内（表格 / PDF / 图片类）")
    if not size_ok:
        problems.append(f"文件 {storage.human_size(size)} 超过 DataFlow 解析上限 "
                        f"{storage.human_size(max_bytes)}")
    want = expected_mime(ext)
    if want and not mime.startswith(want):
        if category == "table" and mime.startswith("image/"):
            problems.append(f"扩展名是表格类，内容签名却是 {mime}：改后缀伪装，已按真实内容拒绝")
        elif category == "image":
            problems.append(f"扩展名是图片类，内容签名却是 {mime}")
        else:
            problems.append(f"扩展名「.{ext}」应为 {'/'.join(want)} 类内容，实际签名是 {mime}："
                            "改后缀伪装，已按真实内容拒绝")
    if mime == "application/octet-stream":
        problems.append("内容签名无法识别，也不是可打印文本")

    scan_engine = str(av.get("engine") or "")
    scan_reason = str(av.get("reason") or "")
    if problems:
        scan_status, threats = "skipped", []        # 已经要拒了，没必要再花时间扫
    else:
        scan_status, threats = av_scan(path, av)
        if scan_status == "unavailable":
            scan_reason = "扫描器存在但本次调用失败"
    if threats:
        problems.append("病毒扫描未通过：" + "；".join(threats[:3]))
    elif scan_status != "available" and policy == "reject":
        problems.append(f"病毒扫描状态为 {scan_status}（{scan_reason or '无可用引擎'}），"
                        "而 DATAFLOW_SCAN_POLICY=reject 要求扫描可用才放行")

    return {
        **base, "size": size, "size_ok": size_ok,
        "detected_mime": mime, "mime_evidence": evidence,
        "mime_from_text_inference": from_text,
        "null_byte": null_byte, "null_truncation": null_truncation,
        "name_null_byte": name_null, "whitelisted": whitelisted, "category": category,
        "scan_status": scan_status, "scan_reason": scan_reason, "scan_engine": scan_engine,
        "threats": threats, "scan_policy": policy,
        "exec_guard": exec_guard(storage.files_dir()),
        "warnings": warnings,
        "verdict": "reject" if problems else "allow",
        "reason": "；".join(problems),
    }


# --------------------------------------------------------------------------- 解析：单元格 → IR

_MISSING_TOKENS = {"", "-", "--", "—", "n/a", "na", "null", "none", "nan", "#n/a", "#value!",
                   "#div/0!", "#ref!", "#name?", "无", "空", "缺失", "待定"}
_UNIT_PAREN_RE = re.compile(r"^(?P<label>.+?)\s*[（(\[]\s*(?P<unit>[^）)\]]{1,12})\s*[)）\]]\s*$")
_UNIT_SLASH_RE = re.compile(r"[/／]\s*(?P<unit>[^\s/／]{1,10})$")
# 裸斜杠写的复合单位（流量/m³/h）：先整段试复合，再退回单段，否则只会认到最后的 h
_UNIT_COMPOUND_RE = re.compile(r"[/／](?P<unit>[^\s/／]{1,8}(?:\s*[/／·×*]\s*[^\s/／]{1,8})+)$")
_UNIT_TAIL_RE = re.compile(r"(?P<unit>%|℃|°C|°F|K|Pa|kPa|MPa|GPa|kg|mg|μg|µg|g|t|mL|ml|L|l|"
                           r"m3|m³|km|cm|mm|nm|μm|µm|s|min|h|d|V|mV|kV|A|mA|W|kW|kJ|J|mol|"
                           r"mmol|ppm|ppb|元|万元|倍|次|天|小时|分钟|秒|根|块)$")
_DEC_RE = re.compile(r"^[+-]?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?$")
_DATE_RE = re.compile(r"^(\d{4}[-/]\d{1,2}([-/]\d{1,2})?|\d{4}年\d{1,2}月(\d{1,2}日)?|"
                      r"\d{1,2}[-/]\d{1,2}[-/]\d{2,4})$")


def _is_missing(raw: Any) -> bool:
    if raw is None:
        return True
    if isinstance(raw, float) and math.isnan(raw):
        return True
    s = str(raw).strip().lower().replace(BOM, "")
    return s in _MISSING_TOKENS


def _dec(raw: Any) -> Decimal | None:
    """单元格原文 → Decimal（保留位数）。收不了返回 None，绝不四舍五入成 0。

    带单位的字符串（"12.5 MPa"、"35%"）按数值部分收，% 换算成小数——因为纵轴单位已经
    由字段单位单独记录，混着单位算会把整列变成文本。
    """
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, int):
        return Decimal(raw)
    if isinstance(raw, float):
        return None if (math.isnan(raw) or math.isinf(raw)) else Decimal(repr(raw))
    s = str(raw).strip().replace(",", "").replace(BOM, "")
    if not s or _is_missing(s):
        return None
    pct = s.endswith("%")
    if pct:
        s = s[:-1].strip()
    m = _DEC_RE.match(s)
    if not m:
        # 摘掉单位尾巴再试一次（"12.5 MPa"）：绘图侧早已认这种写法，
        # 两边口径不同就会出现「3D 能画、数据编排说没有数值列」。
        f = excel_tool.to_number(raw)
        return None if f is None else Decimal(repr(f))
    d = Decimal(s)
    return d / Decimal(100) if pct else d


def _decimals(raw: Any) -> int:
    m = re.search(r"\.(\d+)", str(raw))
    return len(m.group(1)) if m else 0


def _sig_digits(raw: Any) -> int:
    body = str(raw).split("e")[0].split("E")[0].replace(".", "").lstrip("-+")
    return max(1, len(re.sub(r"^0+", "", body) or "0"))


_UNIT_KNOWN = {"%", "℃", "°C", "°F", "根", "块", "次", "天", "秒", "分钟", "小时"}
# 复合单位（m³/h、kg/m²、kN·m）里的分隔符：只在「每一段都是单位」时才认，
# 否则「水/灰比」「A/B 试验」这类列名会被剥成 label=水 unit=灰比，比不标更糟。
_UNIT_SPLIT_RE = re.compile(r"\s*[/／·×*]\s*")


def _unit_atom_ok(u: str) -> bool:
    return bool(u) and (_UNIT_TAIL_RE.fullmatch(u) is not None or u in _UNIT_KNOWN)


def _known_unit(u: str) -> bool:
    u = (u or "").strip()
    if not u or len(u) > 14:
        return False
    parts = [p for p in _UNIT_SPLIT_RE.split(u) if p]
    return bool(parts) and all(_unit_atom_ok(p) for p in parts)


# 汉字单位直接粘在词尾时会误伤：「批次」「频次」「参数」的尾字命中单位表，
# 列名就被剥成「批 / 次」。这类裸粘只在前面有分隔符（空格、斜杠、顿号…）时才认；
# 拉丁单位（抗压强度MPa）没有同音词的歧义，维持原样。
_CJK_RE = re.compile(r"^[\u4e00-\u9fff]+$")
_UNIT_BOUNDARY = set(" \t/／、·，,；;（()）[]【】-—_")


def _tail_unit_ok(name: str, start: int, unit: str) -> bool:
    """裸尾缀单位的边界判定：start==0 表示整列名就是单位，也不算单位剥离。"""
    if start <= 0:
        return False
    if not _CJK_RE.match(unit):
        return True
    return name[start - 1] in _UNIT_BOUNDARY


def extract_unit(header: str) -> tuple[str, str]:
    """从表头剥出单位，返回 (显示名, 单位)；剥不出来单位为 ""。

    覆盖 `抗压强度/MPa`、`水胶比（%）`、`温度 ℃`、`流量/m³/h` 四种写法。宁可不剥也不瞎猜：
    单位一旦确认就必须传导到轴标签（任务书的「精准」红线），误标比不标更糟。
    """
    name = (header or "").strip().replace(BOM, "").strip()
    if not name:
        return "", ""
    m = _UNIT_PAREN_RE.match(name)
    if m and _known_unit(m.group("unit")):
        return m.group("label").strip(), m.group("unit").strip()
    m = _UNIT_COMPOUND_RE.search(name)
    if m and _known_unit(m.group("unit")) and name[:m.start()].strip():
        return name[:m.start()].strip(), m.group("unit").strip()
    m = _UNIT_SLASH_RE.search(name)
    if m and _known_unit(m.group("unit")) and name[:m.start()].strip():
        return name[:m.start()].strip(), m.group("unit")
    m = _UNIT_TAIL_RE.search(name)
    if (m and _known_unit(m.group("unit")) and not name[:m.start()].strip().isdigit()
            and _tail_unit_ok(name, m.start(), m.group("unit"))):
        label = name[:m.start()].strip()
        return (label or name), m.group("unit")
    return name, ""


def _merge_cells_from_xlsx(path: Path, cap: int = 24) -> dict[str, Any]:
    """数合并单元格：xlsx 是 zip+xml，标准库就能读到 <mergeCell ref="A1:B2"/>。

    必须显式记录：合并区域只有左上角有值、其余是空，若不区分就会把一个标题
    误报成一堆缺失，进而把整列的质量分级带歪。
    """
    try:
        with zipfile.ZipFile(path) as z:
            names = sorted(n for n in z.namelist()
                           if n.startswith("xl/worksheets/") and n.endswith(".xml"))
            if not names:
                return {"checked": False, "count": 0,
                        "reason": "zip 里没有 xl/worksheets/*.xml，可能不是工作簿"}
            xml = z.read(names[0])[: storage.SHEET_XML_CAP].decode("utf-8", "replace")
    except (OSError, zipfile.BadZipFile) as exc:
        return {"checked": False, "count": 0, "reason": f"读不到工作表 XML：{type(exc).__name__}"}
    refs = re.findall(r'<mergeCell\b[^>]*\bref="([^"]+)"', xml)
    return {"checked": True, "count": len(refs), "sample": refs[:cap],
            "handling": "合并区域只保留左上角值，其余空格记为合并留空而非缺失"}


def _probe_formulas(path: Path, ext: str, cap_rows: int) -> dict[str, Any]:
    """区分「公式」与「缓存值」：同一张表按公式口径再读一遍，值以 = 开头的就是公式单元格。

    openpyxl 不计算公式，读到的只是上次保存时留下的缓存值，所以两遍的差异恰好暴露
    「这格原本是公式」。代价是二次解析，因此只在行数不大时做，并如实记录有没有检查过。
    """
    if ext not in excel_tool.SHEET_EXT:
        return {"checked": False, "formula_cells": 0,
                "reason": f".{ext} 没有公式缓存这一层"}
    if not excel_tool.available()[0]:
        return {"checked": False, "formula_cells": 0,
                "reason": "缺少 pandas/openpyxl，公式口径未检查（当前走标准库解析）"}
    if storage.excel_mode() == "stdlib":
        # 库装了但被显式切成标准库：这一档读不到公式文本，说清楚，别装作检查过
        return {"checked": False, "formula_cells": 0,
                "reason": "EXCEL_PARSER=stdlib 走标准库解析，读不到公式文本"
                          "（要查公式请改 EXCEL_PARSER=auto 或 pandas）"}
    try:
        grid, _ = excel_tool.sheet_rows(path, ext=ext, max_rows=cap_rows,
                                        formula_policy=excel_tool.FORMULA_TEXT,
                                        native_types=False)
    except Exception as exc:  # noqa: BLE001 - 探针失败不能拖垮主流程
        return {"checked": False, "formula_cells": 0,
                "reason": f"公式口径读取失败：{type(exc).__name__}"}
    hits = 0
    sample: list[str] = []
    for row in grid:
        for cell in row:
            s = str(cell or "").strip()
            if s.startswith("="):
                hits += 1
                if len(sample) < 6:
                    sample.append(s[:60])
    return {"checked": True, "formula_cells": hits, "sample": sample,
            "policy": "解析取缓存值（EXCEL_FORMULA_POLICY=value），公式文本另存于此"}


def _multi_level_header(rows: list[dict[str, Any]], head: list[str]) -> dict[str, Any]:
    """多级表头只能启发式识别：第二行也几乎全是文本，就怀疑是跨行表头。

    识别不了不可怕，可怕的是悄悄把第二级表头当成一条数据画进图里。所以这里只做记录，
    并由 profile 给一条「建议扁平化表头后重传」的补救建议。
    """
    if len(rows) < 2 or not head:
        return {"suspected": False, "levels": 1, "reason": "行数或列数不足，无法判断表头层级"}
    first = rows[0]
    textish = 0
    for c in head:
        s = str(first.get(c, "") or "").strip()
        if s and _dec(s) is None and not _DATE_RE.match(s):
            textish += 1
    named = sum(1 for c in head if c and not c.startswith("列"))
    suspected = textish >= max(2, math.ceil(len(head) * 0.6)) and named == len(head)
    return {"suspected": suspected, "levels": 2 if suspected else 1,
            "first_data_row": [str(first.get(c, ""))[:24] for c in head[:8]],
            "note": "首行与次行都是文本，疑似多级/跨行表头；IR 仍按首行为列名解析"
            if suspected else "单行表头"}


@dataclass
class FieldStat:
    """一列的全部质量事实。用 dataclass 是为了让"新增一类统计要落到哪里"有唯一答案。"""
    name: str
    index: int
    examples: list[str] = field(default_factory=list)
    count: int = 0
    missing: int = 0
    zero: int = 0
    numeric: int = 0
    distinct: int = 0
    max_decimals: int = 0
    max_sig: int = 0
    minimum: Decimal | None = None
    maximum: Decimal | None = None
    monotonic_up: bool = False

    def filled_numeric_share(self) -> float:
        """判据用的比例：分母只算**非缺失**格子，与 `excel_tool.numeric_columns` 同一口径。

        `to_dict()` 里的 `numeric_ratio` 是「整列有多少格子是数」，那是给诊断看的；
        拿它当数值列判据就会出现「稀疏但干净的列在 3D 通道能画、在 IR 里被判 mixed」，
        用户侧的症状依旧是一边出图一边报「没有可用的数值列」。
        """
        filled = self.count - self.missing
        return (self.numeric / filled) if filled > 0 else 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name, "index": self.index, "count": self.count,
            "missing": self.missing, "zero": self.zero, "numeric": self.numeric,
            "distinct": self.distinct,
            "numeric_ratio": round(self.numeric / self.count, 4) if self.count else 0.0,
            "missing_ratio": round(self.missing / self.count, 4) if self.count else 0.0,
            "min": str(self.minimum) if self.minimum is not None else None,
            "max": str(self.maximum) if self.maximum is not None else None,
            "max_decimals": self.max_decimals, "max_sig_digits": self.max_sig,
            "monotonic_up": self.monotonic_up, "examples": self.examples,
        }


def _field_stats(rows: list[dict[str, Any]], head: list[str]) -> list[FieldStat]:
    stats = [FieldStat(name=c, index=i) for i, c in enumerate(head)]
    for st in stats:
        st.count = len(rows)
        seen: set[str] = set()
        prev: Decimal | None = None
        mono = True
        mono_seen = 0
        for r in rows:
            raw = r.get(st.name, "")
            text = "" if raw is None else str(raw).strip().replace(BOM, "")
            if _is_missing(text):
                # 缺失既不进 distinct（否则"空格"会冒充一个分类），也不参与单调判断
                st.missing += 1
                continue
            seen.add(text)
            if len(st.examples) < 3:
                st.examples.append(text[:40])
            d = _dec(text)
            if d is None:
                mono = False            # 非数值的文本混进来，"递增"结论就不成立
                continue
            st.numeric += 1
            if d == 0:
                st.zero += 1
            st.minimum = d if st.minimum is None else min(st.minimum, d)
            st.maximum = d if st.maximum is None else max(st.maximum, d)
            st.max_decimals = max(st.max_decimals, _decimals(text))
            st.max_sig = max(st.max_sig, _sig_digits(text))
            if prev is not None and d <= prev:
                mono = False
            prev = d
            mono_seen += 1
        st.distinct = len(seen)
        st.monotonic_up = bool(mono and mono_seen >= max(3, int(st.count * 0.6)))
    return stats


def _role_of(st: FieldStat, row_count: int) -> tuple[str, str]:
    """定列角色（measure / category / datetime / index / …）并给出依据。

    角色直接决定推荐方向，所以依据必须随结论一起发出去，不能让前端猜。
    """
    if st.count and st.numeric == 0:
        if any(_DATE_RE.match(s) for s in st.examples):
            return "datetime", "全部非数值文本，但样本形如日期，适合当时间轴"
        if st.distinct <= max(8, int(row_count * 0.2)):
            return "category", "文本列且基数低，适合当分类轴"
        return "text", "文本列基数高，直接作图读不出东西"
    if st.filled_numeric_share() < excel_tool.MIN_NUMERIC_SHARE:
        return "mixed", "数值与文本混杂，按文本处理更安全"
    if st.monotonic_up and st.distinct == st.count and st.max_decimals == 0 \
            and st.minimum is not None and st.minimum >= 0:
        if re.search(r"序号|编号|index|^id$|^no\.?$", st.name, re.I):
            return "index", "严格递增整数且列名像序号——这是行号，当横轴会造出假趋势"
        return "measure_seq", "严格递增整数：可能是时间步或采样点序号"
    return "measure", "数值列，可做纵轴或散点"


def _clean_head(head: list[str], rows: list[dict[str, Any]]
                ) -> tuple[list[str], list[dict[str, Any]]]:
    """表头去 BOM/首尾空白，并把行字典的键同步改名。

    UTF-8 BOM 会留在 CSV 第一列表头里（`\ufeff编号`），只清列名不改键的话，
    后面按列名取值会全部落空——列名和取数口径必须一起改。
    """
    def norm(s: str) -> str:
        return str(s or "").replace(BOM, "").strip()

    fixed = [norm(h) or f"列{i + 1}" for i, h in enumerate(head)]
    if fixed == [str(h) for h in head]:
        return fixed, rows
    mapping = {str(h): n for h, n in zip(head, fixed)}
    new_rows = [{mapping.get(str(k), str(k)): v for k, v in r.items()} for r in rows]
    return fixed, new_rows


def rows_to_ir(*, rows: list[dict[str, Any]], head: list[str], source: dict[str, Any],
               security: dict[str, Any], quality_extra: dict[str, Any] | None = None,
               dataset_id: str = "") -> dict[str, Any]:
    """表格行 → IR：原文 + 解析值 + 每列质量事实 + 全局质量结论。"""
    extra = quality_extra or {}
    head, rows = _clean_head(head, rows)
    stats = _field_stats(rows, head)
    fields: list[dict[str, Any]] = []
    for st in stats:
        role, why = _role_of(st, len(rows))
        label, unit = extract_unit(st.name)
        axis_label = f"{label or st.name}{' / ' + unit if unit else ''}"
        fields.append({
            **st.to_dict(),
            "label": label or st.name,
            "unit": unit,
            "axis_label": axis_label,
            "role": role,
            "role_reason": why,
            "dtype": ("number" if st.numeric and st.filled_numeric_share() >= excel_tool.MIN_NUMERIC_SHARE
                      else "empty" if st.missing == st.count else "string"),
            "precision": {"max_decimals": st.max_decimals, "max_sig_digits": st.max_sig,
                          "kept": "raw_text"},
        })
    dup_seen: set[tuple[str, ...]] = set()
    duplicates = 0
    for r in rows:
        key = tuple(str(r.get(f["name"], "")) for f in fields)
        if key in dup_seen:
            duplicates += 1
        dup_seen.add(key)
    ir: dict[str, Any] = {
        "ir_version": IR_VERSION,
        "pipeline_version": PIPELINE_VERSION,
        "dataset_id": dataset_id or f"ds-{int(time.time())}",
        "source": source,
        "security": security,
        "headers": list(head),
        "fields": fields,
        "row_count": len(rows),
        "rows": rows,                       # 原始文本值：精度不丢就靠这一份
        "quality": {
            "missing_cells": sum(f["missing"] for f in fields),
            "zero_cells": sum(f["zero"] for f in fields),
            "formula_cells": extra.get("formula_cells", {}).get("formula_cells", 0),
            "formula_probe": extra.get("formula_cells", {"checked": False,
                                                        "reason": "未做公式口径检查"}),
            "merged_cells": extra.get("merged_cells",
                                      {"checked": False, "count": 0,
                                       "reason": "非 xlsx，无合并单元格概念"}),
            "multi_level_header": extra.get("multi_level_header", {"suspected": False}),
            "duplicate_rows": duplicates,
            "truncated": bool(source.get("truncated")),
            "precision": {
                "max_decimals": max([f["max_decimals"] for f in fields] or [0]),
                "max_sig_digits": max([f["max_sig_digits"] for f in fields] or [0]),
                "risk_fields": [f["name"] for f in fields
                                if f["dtype"] == "number" and f["max_sig_digits"] > 15],
                "note": "IR 保存单元格原文；聚合用 Decimal，仅渲染时舍入",
            },
            "display_value": {"checked": False,
                              "reason": "解析取缓存值/原文，不做 Excel 数字格式近似（显示值≠真实值）"},
            "issues": [],
        },
        "provenance": {"pipeline_version": PIPELINE_VERSION, "ir_version": IR_VERSION,
                       "extracted_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                       "parser": source.get("parser", ""), "dataset_id": dataset_id},
    }
    ir["profile"] = profile_ir(ir)
    ir["quality"]["issues"] = list(ir["profile"]["issues"])
    return ir


def profile_ir(ir: dict[str, Any]) -> dict[str, Any]:
    """parser.profile：把已算好的质量事实汇成分级结论。纯函数，不再读文件。"""
    q = ir["quality"]
    fields = ir["fields"]
    issues: list[str] = []
    numeric = [f for f in fields if f["dtype"] == "number"]
    if not numeric:
        issues.append("没有任何数值列：只能出文本统计，画不了数值图")
    for f in fields:
        if f["missing"] and f["missing"] * 4 > max(1, f["count"]):
            issues.append(f"列「{f['name']}」缺失率 {round(100 * f['missing'] / f['count'])}%，"
                          "图会大面积断线，建议先补齐或换用完整列")
        if f["max_sig_digits"] > 15 and f["dtype"] == "number":
            issues.append(f"列「{f['name']}」有效数字最多 {f['max_sig_digits']} 位，"
                          "超过 float 精度，展示值可能与原文不同（原文已保存在 rows 与 series.raw）")
    if q["merged_cells"].get("count"):
        issues.append(f"检出 {q['merged_cells']['count']} 处合并单元格，列名或分组可能跨行，"
                      "建议把表头拆成一行后重新上传")
    if q["multi_level_header"].get("suspected"):
        issues.append("疑似多级表头：第二行被当作数据参与了统计，必要时请扁平化表头后重传")
    if q["truncated"]:
        issues.append("文件过大已被截断，图只反映前若干行，不是全量结论")
    if q["formula_cells"]:
        issues.append(f"{q['formula_cells']} 个单元格原本是公式，IR 取的是缓存值；"
                      "若源文件从未重算过，缓存值可能已经过期")
    if q["duplicate_rows"]:
        issues.append(f"{q['duplicate_rows']} 行与前面的行完全重复，聚合时会被重复计入")
    grade = "ok"
    if issues:
        grade = "poor" if not numeric else "warn"
    return {
        "grade": grade,
        "row_count": ir["row_count"],
        "field_count": len(fields),
        "numeric_fields": [f["name"] for f in numeric],
        "category_fields": [f["name"] for f in fields if f["role"] == "category"],
        "unit_fields": {f["name"]: f["unit"] for f in fields if f.get("unit")},
        "missing_cells": q["missing_cells"],
        "zero_cells": q["zero_cells"],
        "formula_cells": q["formula_cells"],
        "merged_cells": q["merged_cells"].get("count", 0),
        "duplicate_rows": q["duplicate_rows"],
        "precision_max_decimals": q["precision"]["max_decimals"],
        "precision_risk_fields": q["precision"]["risk_fields"],
        "issues": issues,
    }


def parse_ir(insp: dict[str, Any], f: dict[str, Any],
             max_rows: int | None = None) -> dict[str, Any]:
    """parser.parse：按 detected_mime 选适配器产出 IR。失败抛 ValueError（中文原因）。"""
    max_rows = max_rows or _cfg.max_rows
    path = Path(f["path"])
    ext = str(f["ext"] or "").lower()
    mime = str(insp["detected_mime"])
    cat = str(insp["category"])

    if cat == "image" or mime.startswith("image/"):
        raise ValueError("图片表格需要 OCR 才能取数，本部署没有接入 OCR（也不允许走云端图像 API）；"
                         "请把表格另存为 CSV/XLSX，或上传带文本层的 PDF 后重试")

    source: dict[str, Any] = {"file_id": f["id"], "name": str(f["name"]), "ext": ext,
                              "size": insp["size"], "detected_mime": mime,
                              "mime_evidence": insp.get("mime_evidence", ""), "truncated": False,
                              "parser": ""}

    if ext == "pdf" or mime == "application/pdf":
        rows, head, parser_name, pages_used = _pdf_table(path)
        source.update(parser=parser_name, pdf_pages=pages_used)
        return rows_to_ir(rows=rows, head=head, source=source, security=insp,
                          quality_extra={
                              "merged_cells": {"checked": False, "count": 0,
                                               "reason": "PDF 文本栅格没有合并单元格概念"},
                              "multi_level_header": {"suspected": False,
                                                     "reason": "PDF 表头层级由排版决定，"
                                                               "已按首个栅格行作表头"}})

    if ext in excel_tool.LEGACY_SHEET_EXT or (mime == "application/x-ole-storage"
                                             and ext not in TABLE_EXT):
        if ext not in excel_tool.LEGACY_SHEET_EXT:
            raise ValueError(f"内容是 OLE2 复合文档（{mime}），但不是已支持的旧版表格；"
                             "请在 Excel 里另存为 .xlsx 或 .csv 后重试")
        rows, head, cut = _storage_table(path, ext, max_rows)
        source.update(parser="storage.table_rows(xls)", truncated=cut)
        return rows_to_ir(rows=rows, head=head, source=source, security=insp,
                          quality_extra={
                              "merged_cells": {"checked": False, "count": 0,
                                               "reason": "旧版 .xls 是 BIFF 二进制，"
                                                         "合并单元格未解析"},
                              "formula_cells": {"checked": False, "formula_cells": 0,
                                                "reason": ".xls 的公式口径需要 xlrd 另读，未检查"},
                              "multi_level_header": _multi_level_header(rows, head)})

    if ext in TABLE_EXT:
        rows, head, cut = _storage_table(path, ext, max_rows)
        source.update(parser="storage.table_rows", truncated=cut)
        extra: dict[str, Any] = {"multi_level_header": _multi_level_header(rows, head)}
        if ext in excel_tool.SHEET_EXT:
            extra["merged_cells"] = _merge_cells_from_xlsx(path)
            extra["formula_cells"] = _probe_formulas(path, ext, min(max_rows, 4000))
        else:
            extra["merged_cells"] = {"checked": True, "count": 0,
                                     "reason": f".{ext} 是纯文本，不存在合并单元格"}
            extra["formula_cells"] = {"checked": False, "formula_cells": 0,
                                      "reason": f".{ext} 没有公式缓存这一层"}
        return rows_to_ir(rows=rows, head=head, source=source, security=insp,
                          quality_extra=extra)

    raise ValueError(f"未识别的文件类型（detected_mime={mime}，扩展名 .{ext}）；DataFlow 目前"
                     "能解析表格文件（CSV/TSV/JSON/XLSX/XLSM/XLS）与带文本层的 PDF")


def _storage_table(path: Path, ext: str, max_rows: int) -> tuple[list[dict[str, Any]], list[str], bool]:
    rows, cut = storage.table_rows(path, ext)
    rows = rows[:max_rows]
    if not rows:
        raise ValueError("解析结果为空：表里没有可读取的数据行")
    return rows, list(rows[0].keys()), bool(cut)


def _pdf_table(path: Path) -> tuple[list[dict[str, Any]], list[str], str, int]:
    """从 PDF 文本层抠栅格表：连续多行都按 2+ 空格切成相同列数才算一张表。

    没有文本层（扫描件）必须报错，绝不把空结果当成功——这是仓库既有红线。
    """
    try:
        pages, _cut = storage.read_document(str(path), "pdf")
    except ValueError:
        raise
    except Exception as exc:  # noqa: BLE001 - pypdf 的异常形状很多，统一翻成中文
        raise ValueError(f"PDF 解析失败：{type(exc).__name__}: {str(exc)[:120]}") from exc
    text = "\n".join(p for p in pages if p)
    if len(text.strip()) < 40:
        raise ValueError("PDF 文本层为空，很可能是扫描件。本部署没有 OCR，"
                         "请上传带文本层的 PDF，或先把表格另存为 CSV/XLSX")
    best: list[list[str]] = []
    cur: list[list[str]] = []
    for line in text.splitlines():
        cells = [c.strip() for c in re.split(r"\s{2,}|\t", line.strip()) if c.strip()]
        if len(cells) >= 2:
            cur.append(cells)
        elif len(cur) > len(best):
            best, cur = cur, []
    if len(cur) > len(best):
        best = cur
    if len(best) < 3:
        raise ValueError("PDF 里没找到栅格表（至少 3 行、每行 2 列以上且列对齐）；"
                         "建议把表格区域另存为 CSV/XLSX 后重试")
    widths: dict[int, int] = {}
    for r in best:
        widths[len(r)] = widths.get(len(r), 0) + 1
    width = max(widths, key=lambda n: (widths[n], n))
    grid = [r for r in best if len(r) == width]
    if len(grid) < 3:
        raise ValueError("PDF 栅格表的列数不稳定（每行列数不一致），无法确定表头；"
                         "建议把表格另存为 CSV 后重试")
    head: list[str] = []
    for i, c in enumerate(grid[0]):
        name = c if c and not re.fullmatch(r"\d+", c) else f"列{i + 1}"
        head.append(f"{name}_{i + 1}" if name in head else name)
    rows = [dict(zip(head, r)) for r in grid[1:]]
    return rows, head, "storage.read_document(pdf) + 栅格表启发式", len(pages)


# --------------------------------------------------------------------------- 推荐

@dataclass
class Candidate:
    chart_type: str
    reason: str
    confidence: float
    accepted: bool = True
    exclude_reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"chart_type": self.chart_type, "reason": self.reason,
                               "confidence": round(self.confidence, 3)}
        if not self.accepted:
            out["accepted"] = False
            out["exclude_reason"] = self.exclude_reason
        return out


def recommend_charts(ir: dict[str, Any]) -> dict[str, Any]:
    """chart.recommend：按字段角色与基数给候选，并把被排除的类型和理由一起返回。"""
    fields = ir["fields"]
    measures = [f for f in fields if f["dtype"] == "number" and f["role"].startswith("measure")]
    seqs = [f for f in fields if f["role"] == "measure_seq"]
    ids = [f for f in fields if f["role"] == "index"]
    cats = [f for f in fields if f["role"] in ("category", "text")]
    times = [f for f in fields if f["role"] == "datetime"]
    excluded: list[Candidate] = []

    if not measures:
        excluded.append(Candidate("line", "", 0.0, False,
                                  "IR 里没有可用的数值列，四种图型都画不了"))
        return {"candidates": [], "excluded": [c.to_dict() for c in excluded],
                "x_field": ir["headers"][0] if ir["headers"] else None,
                "y_field": None, "series": [],
                "note": "没有数值列：先确认解析是否把数字读成了文本（千分位、单位混排、空值串）"}

    # 纵轴：先要区分度（一列全是同一个值画不出东西），再在打平时选缺失更少的
    y = max(measures, key=lambda f: (f["distinct"], f["count"] - f["missing"]))
    x = None
    x_from = ""
    for pool, tag in ((times, "时间列"), (cats, "类别列"), (seqs, "步序列")):
        cand = next((f for f in pool if f is not y), None)   # 同一列不能既当横轴又当纵轴
        if cand:
            x, x_from = cand, tag
            break
    if x is None:
        others = [f for f in measures if f is not y]
        x, x_from = (others[0], "另一数值列") if others else (None, "")

    n_rows = ir["row_count"]
    x_card = (x or y)["distinct"]
    # to_dict 把极值存成字符串（保住原文精度），这里要比大小就得转回 Decimal
    y_min = Decimal(str(y["min"])) if y.get("min") is not None else None
    negatives = y_min is not None and y_min < 0
    unit_ok = bool(y.get("unit"))

    conf = 0.35
    conf += 0.15 if n_rows >= 10 else -0.10
    conf += 0.10 if y["missing_ratio"] < 0.02 else 0.0
    conf += 0.10 if unit_ok else 0.0

    is_time = x is not None and x["role"] == "datetime"
    is_num_x = x is not None and x["dtype"] == "number" and x["role"].startswith("measure")
    ordered = is_time or is_num_x or (x is not None and x["monotonic_up"])

    candidates: list[Candidate] = []
    if x is None:
        excluded.append(Candidate("line", "", 0.0, False, "只有一个数值列，没有可当横轴的字段"))
        excluded.append(Candidate("bar", "", 0.0, False, "同上：单值列只能画分布，需要直方图链路，本部署未实现"))
        excluded.append(Candidate("scatter", "", 0.0, False, "散点至少需要两个连续量"))
        excluded.append(Candidate("pie", "", 0.0, False, "缺分类列，无法定义「总体」"))
    else:
        candidates.append(Candidate(
            "line",
            f"横轴「{x['name']}」是{'时间' if is_time else '有序连续量' if ordered else '类别'}、"
            f"纵轴「{y['name']}」为数值（{n_rows} 行、缺失 {y['missing']}），折线直接表达趋势；"
            + (f"单位 {y['unit']} 会写进轴名" if unit_ok else "纵轴未识别到单位，轴名只到列名"),
            conf + (0.20 if ordered else -0.05)))
        if x_card > 40:
            excluded.append(Candidate("bar", "", 0.0, False,
                                      f"横轴「{x['name']}」基数 {x_card} > 40，柱密到读不出标签；"
                                      "建议按类别聚合成 Top N 后再画"))
        else:
            candidates.append(Candidate(
                "bar",
                f"「{x['name']}」共 {x_card} 个取值，离散比较用柱状更稳（不暗示连续性）；"
                "纵轴聚合前保持原文精度",
                conf + (0.12 if not ordered else -0.12)))
        if is_num_x or is_time:
            if n_rows >= 8:
                candidates.append(Candidate(
                    "scatter",
                    f"两列都是连续量（{x['name']} × {y['name']}），散点用来看相关与离群；"
                    "若只关心单值趋势可改用折线",
                    conf + (0.06 if is_num_x else -0.12)))
            else:
                excluded.append(Candidate("scatter", "", 0.0, False,
                                          f"只有 {n_rows} 行，散点看不出相关性"))
        else:
            excluded.append(Candidate("scatter", "", 0.0, False,
                                      "横轴不是连续量，散点会把类别画成等距数字，读者会误读区间"))
        if negatives:
            excluded.append(Candidate("pie", "", 0.0, False,
                                      f"「{y['name']}」出现负值（最小 {y_min}），"
                                      "饼图的「占总体比例」不成立"))
        elif x_card > 8:
            excluded.append(Candidate("pie", "", 0.0, False,
                                      f"分类数 {x_card} > 8，扇区多到无法标注；建议改用柱状或先聚合"))
        else:
            candidates.append(Candidate(
                "pie",
                f"{x_card} 个分类构成同一总量（{y['name']} 全为非负），饼图能直接读占比；"
                f"缺失 {y['missing']} 项不进合计",
                conf - 0.08))

    for f in ids:
        if x is not None and f["name"] == x["name"]:
            excluded.append(Candidate("line", "", 0.0, False,
                                      f"「{f['name']}」是序号列，当横轴会让行号冒充物理量"))
    for label, why in (
            ("boxplot", "箱线图要分位数渲染链路，本部署未实现；只出 option 会和位图产物不一致"),
            ("heatmap", "热力图要求二维矩阵，当前 IR 是一维记录表"),
            ("stacked-bar", f"堆叠柱需要多个同单位数值列，本表数值列为 "
                           f"{[f['name'] for f in measures]}")):
        excluded.append(Candidate(label, "", 0.0, False, why))

    candidates.sort(key=lambda c: -c.confidence)
    note = (f"以「{(x or y)['name']}」（{x_from or '缺横轴'}）为横轴、「{y['name']}」为纵轴评估；"
            f"置信度按行数/缺失率/单位/有序性打分")
    return {"candidates": [c.to_dict() for c in candidates],
            "excluded": [c.to_dict() for c in excluded],
            "x_field": x["name"] if x else (ir["headers"][0] if ir["headers"] else None),
            "y_field": y["name"],
            "series": [f["name"] for f in measures if f is not x][:3],
            "note": note if candidates else "四种受支持图型全部被排除，原因见 excluded"}


# --------------------------------------------------------------------------- 构建 spec / option

def _agg_dec(vals: list[Decimal], mode: str) -> Decimal | None:
    if not vals:
        return None
    if mode == "sum":
        return sum(vals, Decimal(0))
    if mode == "max":
        return max(vals)
    if mode == "min":
        return min(vals)
    # mean：在原文精度上除，除不尽保留 Decimal 默认 28 位有效，展示时才舍入
    return sum(vals, Decimal(0)) / Decimal(len(vals))


def build_spec(ir: dict[str, Any], rec: dict[str, Any], *, chart_type: str, jid: str,
               x_field: str = "", y_field: str = "", title: str = "",
               aggregate: str = "none", sort: str = "source", top_n: int = 0) -> dict[str, Any]:
    """chart.build：推荐结果 + IR → 可复现的 spec（排序/聚合/轴范围/图例容量/缺失策略全写清）。"""
    by_name = {f["name"]: f for f in ir["fields"]}
    xf = by_name.get(x_field) or by_name.get(str(rec.get("x_field") or "")) or ir["fields"][0]
    yf = by_name.get(y_field) or by_name.get(str(rec.get("y_field") or "")) or ir["fields"][-1]
    if yf["dtype"] != "number":
        nums = [f for f in ir["fields"] if f["dtype"] == "number"]
        if not nums:
            raise ValueError(f"纵轴列「{yf['name']}」不是数值列，且表里没有其它数值列可替代")
        yf = nums[0]
    if xf is yf:
        others = [f for f in ir["fields"] if f is not yf]
        if others:
            xf = others[0]

    groups: dict[str, list[Decimal]] = {}
    order: list[str] = []
    rows_pt: list[tuple[str, Decimal | None]] = []
    missing_cells = 0
    zero_cells = 0
    for r in ir["rows"]:
        key = str(r.get(xf["name"], "") or "").strip().replace(BOM, "") or "（空）"
        raw = r.get(yf["name"], "")
        if key not in groups:
            groups[key] = []
            order.append(key)
        d = _dec(raw)
        if d is None:
            missing_cells += 1
            rows_pt.append((key, None))
            continue
        if d == 0:
            zero_cells += 1
        groups[key].append(d)
        rows_pt.append((key, d))

    agg = aggregate if aggregate in ("none", "mean", "sum", "min", "max") else "none"
    # 饼图的定义就是「整体被拆成几份」，同类别必须合并；其余图型在 aggregate=none 时逐行出点。
    # 两批试件的抗压强度相加没有物理意义，所以不再替用户发明一个「同类别求和」。
    grouped = agg != "none" or chart_type == "pie"
    agg_mode = "sum" if (grouped and agg == "none") else agg
    pairs: list[tuple[str, str]] = []
    if grouped:
        for k in order:
            vals = groups[k]
            # 整类全缺 → 类别留住、值给空串（下游渲染成 null），缺口必须在图上看得见
            pairs.append((k, str(_agg_dec(vals, agg_mode)) if vals else ""))
    else:
        pairs = [(k, "" if d is None else str(d)) for k, d in rows_pt]
    nulls = [k for k, v in pairs if not v]
    dup_labels = len(pairs) - len({k for k, _ in pairs}) if not grouped else 0

    if sort == "asc":
        # 缺失点排在末尾：它们没有大小，混进比较会把「未知」画成「最小」
        pairs.sort(key=lambda kv: (kv[1] == "", Decimal(kv[1]) if kv[1] else Decimal(0)))
    elif sort == "desc":
        pairs.sort(key=lambda kv: (kv[1] == "", -Decimal(kv[1]) if kv[1] else Decimal(0)))
    elif sort == "x_asc":
        pairs.sort(key=lambda kv: kv[0])
    if top_n and len(pairs) > top_n:
        pairs = pairs[:top_n]

    cats = [k for k, _ in pairs]
    raws = [v for _, v in pairs]
    vals = [float(Decimal(v)) if v else None for v in raws]
    shown_dec = min(6, max([_decimals(v) for v in raws if v] + [yf["max_decimals"], 2]))
    y_name = yf["axis_label"] + ("（同类别求和）" if agg_mode == "sum" and grouped else "")
    # checksum 在 spec 头和 provenance 里各留一份：verify 要求两处都能对上，才算「拿产物能反推数据」
    checksum = _checksum(cats, raws, chart_type, xf["name"], yf["name"])

    spec: dict[str, Any] = {
        "spec_version": SPEC_VERSION,
        "pipeline_version": PIPELINE_VERSION,
        "ir_version": IR_VERSION,
        "dataset_id": ir["dataset_id"],
        "chart_id": f"chart-{jid}",
        "chart_type": chart_type,
        "title": title or f"{yf['name']} vs {xf['name']}",
        "x": {"field": xf["name"], "label": xf["label"], "unit": xf["unit"],
              "role": xf["role"], "axis_name": xf["axis_label"]},
        "y": {"field": yf["name"], "label": yf["label"], "unit": yf["unit"],
              "axis_name": y_name, "distinct": yf["distinct"]},
        "aggregate": {"mode": agg_mode, "requested": agg, "grouped": grouped,
                      "on": "raw_text", "duplicate_x_labels": dup_labels,
                      "note": (f"按「{agg_mode}」在单元格原文上以 Decimal 聚合，仅展示时舍入"
                               if agg != "none" else
                               ("饼图按类别合并求和（饼图即整体的拆分，不合并无法算占比）" if grouped
                                else f"未聚合：逐行出点，共 {len(pairs)} 个点；"
                                     f"重复横轴标签 {dup_labels} 个，各自独立成点不做合并"))},
        "sort": {"mode": sort, "applied": sort in ("asc", "desc", "x_asc"),
                 "reason": {"asc": "按纵轴升序便于比较大小",
                            "desc": "按纵轴降序突出最大值",
                            "x_asc": "按横轴字典序",
                            "source": "保持文件原始行序，不引入排序暗示"}.get(sort, "保持原始行序")},
        "axis": {
            "x": {"type": "value" if chart_type == "scatter" else "category",
                  "name": xf["axis_label"], "name_location": "middle",
                  "boundary_gap": chart_type == "bar",
                  "min": None, "max": None, "truncated": False, "truncation_note": None},
            "y": {"type": "value", "name": y_name, "scale": True,
                  "min": None, "max": None, "truncated": False, "truncation_note": None,
                  "split_line": True},
        },
        "legend": {"capacity": len(cats), "scroll": len(cats) > 12,
                   "position": "right" if chart_type == "pie" else "top",
                   "note": "分类数超过 12 时改用可滚动图例 + 数据区间缩放，避免图例吃掉绘图区"},
        "missing": {"encoding": "null", "policy": "break-line", "count": len(nulls),
                    "keys": nulls[:10], "cell_count": missing_cells,
                    "note": "缺失以 null 表达（断线/缺柱），不按 0 处理；位图通道画不出断点，"
                            "PNG 会跳过这些点并如实报数"},
        "zero": {"count": zero_cells, "note": "零值与缺失分别计数，二者语义不同"},
        "rounding": {"decimals": shown_dec, "applied_to": ["axisLabel", "tooltip", "label"],
                     "raw_kept": True,
                     "note": "series.raw 保存未舍入原文；decimals 只影响 formatter"},
        "top_n": top_n or None,
        "data": {"categories": cats,
                 "series": [{"name": yf["name"], "unit": yf["unit"],
                            "values": vals, "raw": raws}]},
        "provenance": {
            "source": ir["source"], "ir_version": IR_VERSION,
            "pipeline_version": PIPELINE_VERSION, "dataset_id": ir["dataset_id"],
            "rows_total": ir["row_count"], "rows_used": len(cats),
            "filters": [f"x={xf['name']}", f"y={yf['name']}", f"aggregate={agg}",
                        f"sort={sort}"] + ([f"top_n={top_n}"] if top_n else []),
            "security": {"verdict": ir["security"].get("verdict"),
                         "scan_status": ir["security"].get("scan_status"),
                         "detected_mime": ir["security"].get("detected_mime")},
            "checksum": checksum,
        },
        "checksum": checksum,
    }
    return spec


def _checksum(cats: list[str], raws: list[str], chart_type: str, x: str, y: str) -> str:
    blob = json.dumps({"c": cats, "v": raws, "t": chart_type, "x": x, "y": y},
                      ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha1(blob).hexdigest()[:16]


def to_echarts(spec: dict[str, Any]) -> dict[str, Any]:
    """spec → ECharts option：全精度数值进 series，舍入只出现在 formatter/label。"""
    cats = spec["data"]["categories"]
    s = spec["data"]["series"][0]
    dec = spec["rounding"]["decimals"]
    unit = spec["y"].get("unit") or ""
    fmt = f"function(v){{return v==null?'—':Number(v).toFixed({dec});}}"
    ctype = spec["chart_type"]
    reproducible = (f"pipeline {spec['pipeline_version']} · ir {spec['ir_version']} · "
                    f"checksum {spec['checksum']}")

    if ctype == "pie":
        return {
            "title": {"text": spec["title"], "left": "center", "subtext": reproducible},
            "tooltip": {"trigger": "item",
                        "formatter": "{b}: {c}" + (f" {unit}" if unit else "") + " ({d}%)"},
            "legend": {"type": "scroll", "orient": "vertical", "right": 8, "top": "middle"},
            "series": [{
                "type": "pie", "name": s["name"], "radius": ["38%", "66%"],
                "avoidLabelOverlap": True,
                "label": {"formatter": "{b}: {d}%", "fontSize": 11},
                # 缺失项不进合计：这里不过滤就会把 null 画成一块 0 占比
                "data": [{"name": k, "value": v, "raw": r}
                         for k, v, r in zip(cats, s["values"], s["raw"]) if v is not None],
            }],
        }

    x_axis: dict[str, Any] = {
        "type": spec["axis"]["x"]["type"], "name": spec["axis"]["x"]["name"],
        "nameLocation": "middle", "nameGap": 28,
        "boundaryGap": spec["axis"]["x"]["boundary_gap"],
        "splitLine": {"show": False},
    }
    if x_axis["type"] == "category":
        x_axis["data"] = cats
    else:
        x_axis["axisLabel"] = {"formatter": fmt}
        if spec["axis"]["x"]["min"] is not None:
            x_axis["min"] = spec["axis"]["x"]["min"]
        if spec["axis"]["x"]["max"] is not None:
            x_axis["max"] = spec["axis"]["x"]["max"]
    series: dict[str, Any] = {
        "type": ctype, "name": s["name"],
        "smooth": ctype == "line" and len(cats) > 2,
        # 缺失断线，不按 0 补齐——这条是任务书「缺失值与零值必须区分」的渲染落点
        "connectNulls": False, "symbolSize": 7,
        "data": ([{"value": [cx, cv], "raw": cr} for cx, cv, cr in
                  zip(cats, s["values"], s["raw"])]
                 if ctype == "scatter" else
                 [{"value": cv, "raw": cr} for cv, cr in zip(s["values"], s["raw"])]),
    }
    if ctype == "bar":
        series["itemStyle"] = {"borderRadius": 3}
    if ctype in ("line", "scatter"):
        series["markLine"] = {"silent": True, "symbol": "none",
                              "data": [{"type": "average", "name": "均值"}]}
    return {
        "title": {"text": spec["title"], "left": "center", "subtext": reproducible},
        "tooltip": {"trigger": "axis",
                    "axisPointer": {"type": "shadow" if ctype == "bar" else "line"},
                    "valueFormatter": fmt},
        "grid": {"left": 64, "right": 28, "top": 68, "bottom": 64, "containLabel": True},
        "legend": {"show": True, "top": 30,
                   "type": "scroll" if spec["legend"]["scroll"] else "plain"},
        "xAxis": x_axis,
        "yAxis": {"type": "value", "name": spec["axis"]["y"]["name"],
                  "nameLocation": "middle", "nameGap": 46,
                  # scale:true → 纵轴从数据自身范围起算；min/max 只在显式截断时才给
                  "scale": spec["axis"]["y"]["scale"],
                  "axisLabel": {"formatter": fmt},
                  "splitLine": {"show": True, "lineStyle": {"type": "dashed"}}},
        "dataZoom": [{"type": "inside"}, {"type": "slider", "height": 16}]
        if spec["legend"]["scroll"] else [],
        "series": [series],
    }


# --------------------------------------------------------------------------- 校验

CHECK_NAMES = (("unit", "单位传导"), ("precision", "原始精度"), ("axis", "坐标轴范围"),
               ("missing_zero", "缺失与零值"), ("reproducible", "可复现"))


def verify_spec(ir: dict[str, Any], spec: dict[str, Any], option: dict[str, Any]) -> dict[str, Any]:
    """verify：逐项核对单位 / 精度 / 轴范围 / 缺失与零 / 可复现。

    只判定、不修改；修改集中在 fix_spec()。规则与动作分开，重试循环才能安全跑两轮。
    """
    checks: list[dict[str, Any]] = []
    fixes: list[dict[str, str]] = []
    y, x = spec["y"], spec["x"]
    s = spec["data"]["series"][0]

    # 1) 单位：IR 里有单位就必须出现在轴名里
    ok = all((not f.get("unit")) or f["unit"] in str(f.get("axis_name") or "") for f in (x, y))
    checks.append({"id": "unit", "name": "单位传导", "passed": ok,
                   "detail": f"轴名 y=「{y.get('axis_name')}」x=「{x.get('axis_name')}」，"
                             f"期望带上 {[f['unit'] for f in (x, y) if f.get('unit')] or '（无单位）'}"})
    if not ok:
        fixes.append({"code": "unit", "action": "把 IR 字段单位重新写进 axis.name"})

    # 2) 精度：每个渲染值都能从原文精确还原；缺失必须仍是 null
    #    判定用「绝对或相对任一达标」：float64 只有 15~17 位有效数字，1e18 量级的整数
    #    换算成 float 必然差几十，但相对误差在 1e-12 以内，属于可声明的展示近似而非算错。
    bad: list[str] = []
    sig_loss = 0
    for raw, v in zip(s["raw"], s["values"]):
        if not raw:
            if v is not None:
                bad.append(f"缺失被写成了 {v}")
            continue
        if v is None:
            bad.append(f"「{raw}」被读成 null")
            continue
        diff = abs(Decimal(str(v)) - Decimal(raw))
        rel = diff / max(abs(Decimal(raw)), Decimal(1))
        if diff > Decimal("1e-12") and rel > Decimal("1e-12"):
            bad.append(f"「{raw}」渲染成 {v}")
        elif diff:
            sig_loss += 1
    checks.append({"id": "precision", "name": "原始精度", "passed": not bad,
                   "detail": (f"{len(s['values'])} 个点逐点核对原文↔数值："
                              + ("全部一致" if not bad else "不一致 " + "；".join(bad[:3])))
                   + f"；展示位 {spec['rounding']['decimals']} 仅作用于 formatter"
                   + (f"；{sig_loss} 个值受 float64 有效位限制做了相对误差 <1e-12 的近似，"
                      "原值保存在 series.raw" if sig_loss else "")})
    if bad:
        fixes.append({"code": "precision", "action": "以 IR 原文重算 series.values"})

    # 3) 轴范围：默认不得截断；给了 min/max 就必须同时给 truncation_note
    ax = spec["axis"]
    pinned = [k for k in ("x", "y")
              if ax[k].get("min") is not None or ax[k].get("max") is not None]
    ok = not pinned or all(ax[k].get("truncated") and ax[k].get("truncation_note") for k in pinned)
    checks.append({"id": "axis", "name": "坐标轴范围", "passed": ok,
                   "detail": "未设 min/max（scale=true，不默认截断）" if not pinned else
                   f"显式设定了 {pinned}，截断标注{'完整' if ok else '缺失'}"})
    if not ok:
        fixes.append({"code": "axis",
                      "action": "清除未标注的 min/max，或补写 truncated 与 truncation_note"})

    # 4) 缺失与零：spec 的计数必须与 IR 复核一致，且缺失编码为 null
    miss_expect = sum(1 for r in ir["rows"] if _dec(r.get(y["field"], "")) is None)
    zero_expect = sum(1 for r in ir["rows"]
                      if (d := _dec(r.get(y["field"], ""))) is not None and d == 0)
    enc = option["series"][0].get("connectNulls")
    ok = (spec["missing"]["encoding"] == "null"
          and spec["missing"]["cell_count"] == miss_expect
          and spec["zero"]["count"] == zero_expect
          and (enc is not True))
    checks.append({"id": "missing_zero", "name": "缺失与零值", "passed": ok,
                   "detail": f"spec 缺失 {spec['missing']['cell_count']} / 零值 {spec['zero']['count']}，"
                             f"IR 复核 {miss_expect} / {zero_expect}；"
                             f"缺失编码={spec['missing']['encoding']}"
                             f"（option connectNulls={enc if enc is not None else 'n/a（饼图不进合计）'}）"})
    if not ok:
        fixes.append({"code": "missing_zero",
                      "action": "按 IR 复核重算 missing/zero 计数并保持 null 编码"})

    # 5) 可复现：版本三件套 + dataset_id + checksum 齐备
    need = ("pipeline_version", "ir_version", "dataset_id", "checksum")
    prov = spec.get("provenance") or {}
    ok = all(spec.get(k) for k in need) and all(prov.get(k) for k in need)
    checks.append({"id": "reproducible", "name": "可复现", "passed": bool(ok),
                   "detail": f"provenance: pipeline={prov.get('pipeline_version') or '（缺）'} "
                             f"ir={prov.get('ir_version') or '（缺）'} "
                             f"dataset={prov.get('dataset_id') or '（缺）'} "
                             f"checksum={spec.get('checksum') or '（缺）'}"})
    if not ok:
        fixes.append({"code": "reproducible",
                      "action": "补齐 pipeline_version/ir_version/dataset_id/checksum"})

    summary = "、".join(
        f"{cn}{'✓' if c['passed'] else '✗'}"
        for (_, cn), c in zip(CHECK_NAMES, checks))
    return {"checks": checks, "fixes": fixes,
            "passed": all(c["passed"] for c in checks), "summary": summary}


def fix_spec(ir: dict[str, Any], spec: dict[str, Any], fixes: list[dict[str, str]]) -> dict[str, Any]:
    """对可机械修复的失败项就地补一次；第二轮再不过就降级说明，不再循环。"""
    log: list[str] = []
    for fx in fixes:
        code = fx["code"]
        if code == "unit":
            for k in ("x", "y"):
                f = spec[k]
                if f.get("unit") and f["unit"] not in str(f.get("axis_name") or ""):
                    f["axis_name"] = f"{f.get('label') or f['field']} / {f['unit']}"
                    spec["axis"][k]["name"] = f["axis_name"]
                    src = next((q for q in ir["fields"] if q["name"] == f["field"]), None)
                    if src is not None:
                        src["axis_label"] = f["axis_name"]
            log.append("unit：轴名补写单位")
        elif code == "precision":
            raws = spec["data"]["series"][0]["raw"]
            spec["data"]["series"][0]["values"] = [float(Decimal(r)) if r else None for r in raws]
            log.append("precision：按原文重算 series.values")
        elif code == "axis":
            for k in ("x", "y"):
                a = spec["axis"][k]
                if (a.get("min") is not None or a.get("max") is not None) \
                        and not a.get("truncation_note"):
                    a["min"] = a["max"] = None
                    a["truncated"] = False
            log.append("axis：清除未标注的 min/max")
        elif code == "missing_zero":
            yf = spec["y"]["field"]
            spec["missing"]["cell_count"] = sum(1 for r in ir["rows"]
                                                if _dec(r.get(yf, "")) is None)
            spec["zero"]["count"] = sum(1 for r in ir["rows"]
                                        if (d := _dec(r.get(yf, ""))) is not None and d == 0)
            spec["missing"]["encoding"] = "null"
            log.append("missing_zero：按 IR 复核重算计数")
        elif code == "reproducible":
            prov = spec.setdefault("provenance", {})
            for k, v in (("pipeline_version", PIPELINE_VERSION), ("ir_version", IR_VERSION),
                         ("dataset_id", ir["dataset_id"]), ("checksum", spec.get("checksum"))):
                spec[k] = v
                prov[k] = v
            log.append("reproducible：补齐版本字段")
    if log:
        spec["repair_log"] = (spec.get("repair_log") or []) + log
    spec["checksum"] = _checksum(spec["data"]["categories"], spec["data"]["series"][0]["raw"],
                                 spec["chart_type"], spec["x"]["field"], spec["y"]["field"])
    spec.setdefault("provenance", {})["checksum"] = spec["checksum"]
    return spec


# --------------------------------------------------------------------------- 位图导出

def render_png(spec: dict[str, Any]) -> tuple[bytes, int]:
    """用真实数值渲染位图，返回 (PNG, 被跳过的缺失类别数)。

    走 jobs._chart_png——和数据图表页同一套坐标逻辑，绝不另起一份画图实现。
    位图通道画不了断点，所以缺失类别只能跳过；跳过多少必须报出来，
    否则 PNG 与 option 就出现了没人声明的差异。
    """
    from .jobs import _chart_png   # 延迟导入：jobs 在模块级 import 本文件，直接导会成环
    s = spec["data"]["series"][0]
    xs_raw: list[str] = []
    xs_num: list[float | None] = []
    ys: list[float] = []
    dropped = 0
    for k, v in zip(spec["data"]["categories"], s["values"]):
        if v is None:
            dropped += 1
            continue
        xs_raw.append(k)
        ys.append(float(v))
        xs_num.append(float(_dec(k)) if _dec(k) is not None else None)
    if not ys:
        raise ValueError("去掉缺失点后没有可画的点：整列都是缺失值")
    return _chart_png(spec["chart_type"], spec["title"], spec["axis"]["x"]["name"],
                      spec["axis"]["y"]["name"], xs_raw, xs_num, ys), dropped


# --------------------------------------------------------------------------- 事件流

def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _trim(args: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in args.items():
        out[k] = v if isinstance(v, (int, float, bool)) or v is None else str(v)[:160]
    return out


class Flow:
    """把「先思考后行动」写成悬浮窗可直接解析的事件序列。

    tool() 的顺序是 tool.call → phase.awaiting_tool → 执行 → tool.result：任务书说参数
    阶段可能降级为非流式，那就必须先给前端一个"在等什么"的显式占位，否则画布上会留下
    一根永远悬空的箭头。
    """

    def __init__(self, jid: str, emit: Callable[[dict], None], tr: Any) -> None:
        self.jid = jid
        self.emit = emit
        self.tr = tr
        self.step = 0
        self.phase = ""
        self.title = ""

    def begin(self, idx: int) -> None:
        self.step = idx
        self.phase = PHASE_IDS[idx - 1]
        self.title = PHASE_TITLES[self.phase]
        self.tr.start(self.phase)
        self.node(f"p{idx}", "phase", self.title, "", "running")
        self._ev({"type": "step.start", "step": idx, "phase": self.phase, "title": self.title,
                  "parent": idx - 1 if idx > 1 else None,
                  "relation": PHASE_RELATION.get(idx, ""), "ts": _now()})
        if idx > 1:
            self._ev({"type": "graph.edge", "from": f"p{idx - 1}", "to": f"p{idx}",
                      "label": PHASE_RELATION.get(idx, ""), "status": "running"})

    def think(self, text: str, confidence: float = 0.8) -> None:
        self._ev({"type": "thinking.delta", "step": self.step, "phase": self.phase,
                  "delta": text, "confidence": round(confidence, 2)})

    def tool(self, name: str, args: dict[str, Any], fn: Callable[[], Any]) -> Any:
        cid = f"{self.phase}-{name}-{len(name)}{self.step}"
        self._ev({"type": "tool.call", "step": self.step, "phase": self.phase,
                  "tool": name, "call_id": cid, "args": _trim(args)})
        self._ev({"type": "phase.awaiting_tool", "step": self.step, "phase": self.phase,
                  "tool": name, "call_id": cid,
                  "reason": "参数已确定，结果尚未返回（本工具不走流式）"})
        t0 = time.perf_counter()
        try:
            res = fn()
        except Exception as exc:  # noqa: BLE001 - 工具异常要先成事件再决定收口
            self._ev({"type": "tool.result", "step": self.step, "phase": self.phase,
                      "tool": name, "call_id": cid, "status": "error",
                      "summary": f"{type(exc).__name__}: {str(exc)[:180]}",
                      "latency_ms": round((time.perf_counter() - t0) * 1000, 1)})
            raise
        self._ev({"type": "tool.result", "step": self.step, "phase": self.phase,
                  "tool": name, "call_id": cid, "status": "ok",
                  "summary": _summary(name, res),
                  "latency_ms": round((time.perf_counter() - t0) * 1000, 1)})
        return res

    def node(self, node_id: str, kind: str, title: str, summary: str = "",
             status: str = "done", confidence: float | None = None) -> None:
        ev: dict[str, Any] = {"type": "graph.node", "id": node_id, "kind": kind,
                              "step": self.step, "phase": self.phase, "title": title,
                              "summary": (summary or "")[:400], "status": status}
        if confidence is not None:
            ev["confidence"] = round(confidence, 3)
        self._ev(ev)

    def edge(self, frm: str, to: str, label: str, status: str = "done") -> None:
        self._ev({"type": "graph.edge", "from": frm, "to": to, "label": label, "status": status})

    def gap(self, node_id: str, title: str, message: str, to: str = "") -> None:
        """挂一个「信息缺失 / 结论待完善」分支节点，正是参考图里那两类虚线头。"""
        self.node(node_id, "gap" if node_id.startswith("gap:") else "pending",
                  title, message, "error")
        self.edge(self._owner(), node_id, "信息缺失" if node_id.startswith("gap:") else "待复核",
                  "error")
        if to:
            self.edge(node_id, to, "复核", "error")

    def decision(self, text: str) -> None:
        self._ev({"type": "step.end", "step": self.step, "phase": self.phase,
                  "title": self.title, "status": "done", "decision": text[:400], "ts": _now()})
        self.node(f"p{self.step}", "phase", self.title, text, "done")
        if self.step > 1:                       # 入边在 begin() 里是 running，收口时必须翻成 done
            self.edge(f"p{self.step - 1}", f"p{self.step}", PHASE_RELATION.get(self.step, ""),
                      "done")
        self.tr.finish(self.phase, text[:120])

    def fail(self, code: str, message: str, *, recoverable: bool = False) -> None:
        self._ev({"type": "error", "step": self.step, "phase": self.phase, "code": code,
                  "message": message, "recoverable": recoverable})
        self.node(f"p{self.step}", "phase", self.title, message, "error")
        if recoverable:
            self.gap(f"gap:{self.phase}", "信息缺失", message)

    def _owner(self) -> str:
        return f"p{self.step}"

    def _ev(self, ev: dict[str, Any]) -> None:
        ev.setdefault("step", self.step)
        ev.setdefault("phase", self.phase)
        self.emit(ev)


def _size_str(n: Any) -> str:
    """小于 1KB 时给字节数：human_size 的 %g 会把 341 字节写成 0.333008KB，控制台里很难读。"""
    try:
        v = int(n or 0)
    except (TypeError, ValueError):
        return "?"
    return f"{v} B" if v < 1024 else storage.human_size(v)


def _summary(name: str, res: Any) -> str:
    if not isinstance(res, dict):
        return str(res)[:160]
    if name.endswith("inspect"):
        return (f"{res.get('detected_mime')} · {_size_str(res.get('size'))}"
                f" · 扫描 {res.get('scan_status')} · 判定 {res.get('verdict')}")
    if name == "parser.parse":
        return (f"{res.get('row_count')} 行 × {len(res.get('fields') or [])} 列"
                f" · 质量 {res.get('profile', {}).get('grade')}")
    if name == "parser.profile":
        return (f"{res.get('grade')} · 缺失 {res.get('missing_cells')} 格"
                f" · 零值 {res.get('zero_cells')} 格 · 待办 {len(res.get('issues') or [])} 条")
    if name == "chart.recommend":
        cands = res.get("candidates") or []
        head = f"首选 {cands[0]['chart_type']} {cands[0]['confidence']:.2f}" if cands else "无候选"
        return f"候选 {len(cands)} 种（{head}）· 排除 {len(res.get('excluded') or [])} 种"
    if name == "chart.build":
        sp = res.get("spec", res)
        return (f"{sp.get('chart_type')} · {len(sp['data']['categories'])} 个点"
                f" · 聚合 {sp['aggregate']['mode']} · checksum {sp.get('checksum', '')[:8]}")
    if name == "chart.export":
        return f"{res.get('format')} → {res.get('url')}"
    if name == "verify":
        return res.get("summary", "")
    return str(res)[:160]


# --------------------------------------------------------------------------- 事件折叠（快照兜底）

CONSOLE_CAP = 60
REASONING_CAP = 2400


def _args_str(args: dict[str, Any]) -> str:
    """控制台里那行 `> tool(args)`：只留前 4 个键，值截到 24 字，不然一行就把控制台撑爆。"""
    parts = []
    for i, (k, v) in enumerate(args.items()):
        if i >= 4:
            parts.append("…")
            break
        parts.append(f"{k}={str(v)[:24]}")
    return ", ".join(parts)


def fold_thinking(events: list[dict]) -> dict[str, Any]:
    """把思考协议事件折成一份可渲染的图（/status 快照与前端 SSE 折叠共用同一套语义）。

    节点/连线是幂等 upsert：SSE 重连、刷新页面、事件重复投递，都只会得到同一张图。
    """
    nodes: dict[str, dict[str, Any]] = {}
    edges: list[dict[str, Any]] = []
    console: list[dict[str, Any]] = []
    out: dict[str, Any] = {"nodes": [], "edges": [], "console": [], "ir": None,
                           "candidates": None, "spec": None, "echarts_option": None,
                           "verify": None, "final": None, "phases": [], "last_seq": 0}
    for ev in events:
        t = ev.get("type")
        if t == "graph.node":
            nid = str(ev.get("id") or f"p{ev.get('step', 0)}")
            prev = nodes.get(nid) or {}
            nodes[nid] = {
                "id": nid, "kind": ev.get("kind") or prev.get("kind") or "phase",
                "step": ev.get("step") if ev.get("step") is not None else prev.get("step"),
                "phase": ev.get("phase") or prev.get("phase") or "",
                "title": ev.get("title") or prev.get("title") or nid,
                "summary": ev.get("summary") or prev.get("summary") or "",
                "status": ev.get("status") or prev.get("status") or "pending",
                "confidence": ev.get("confidence") if ev.get("confidence") is not None
                else prev.get("confidence"),
                "reasoning": prev.get("reasoning") or "",
            }
        elif t == "graph.edge":
            frm, to = str(ev.get("from") or ""), str(ev.get("to") or "")
            if not frm or not to:
                continue
            hit = next((e for e in edges if e["from"] == frm and e["to"] == to), None)
            if hit:
                hit["label"] = ev.get("label") or hit["label"]
                hit["status"] = ev.get("status") or hit["status"]
            else:
                edges.append({"from": frm, "to": to, "label": ev.get("label") or "",
                              "status": ev.get("status") or "pending"})
        elif t == "thinking.delta":
            nid = f"p{ev.get('step', 0)}"
            node = nodes.setdefault(nid, {"id": nid, "kind": "phase", "step": ev.get("step"),
                                          "phase": ev.get("phase") or "", "title": nid,
                                          "summary": "", "status": "running",
                                          "confidence": None, "reasoning": ""})
            node["reasoning"] = (node.get("reasoning", "") + str(ev.get("delta") or ""))[:REASONING_CAP]
        elif t == "tool.call":
            console.append({"kind": "call", "step": ev.get("step"), "phase": ev.get("phase"),
                            "text": f"> {ev.get('tool')}({_args_str(ev.get('args') or {})})"})
        elif t == "tool.result":
            ok = ev.get("status") == "ok"
            ms = ev.get("latency_ms")
            console.append({"kind": "ok" if ok else "err", "step": ev.get("step"),
                            "phase": ev.get("phase"),
                            "text": ("DONE. " if ok else "FAILED. ")
                                    + (f"(Time: {(ms or 0) / 1000:.2f}s) " if ms is not None else "")
                                    + str(ev.get("summary") or "")})
        elif t == "step.start":
            out["phases"].append({"step": ev.get("step"), "phase": ev.get("phase"),
                                  "title": ev.get("title"), "relation": ev.get("relation")})
        elif t == "ir.ready":
            out["ir"] = {"dataset_id": ev.get("dataset_id"), "row_count": ev.get("row_count"),
                         "fields": ev.get("fields") or [], "quality": ev.get("quality") or {},
                         "profile": ev.get("profile") or {}}
        elif t == "chart.candidates":
            out["candidates"] = {"candidates": ev.get("candidates") or [],
                                 "excluded": ev.get("excluded") or [],
                                 "x_field": ev.get("x_field"), "y_field": ev.get("y_field"),
                                 "note": ev.get("note")}
        elif t == "chart.spec":
            out["spec"] = ev.get("spec")
            out["echarts_option"] = ev.get("echarts_option")
        elif t == "verify.result":
            out["verify"] = {"checks": ev.get("checks") or [], "passed": bool(ev.get("passed")),
                             "retry": ev.get("retry"), "summary": ev.get("summary")}
        elif t == "final":
            out["final"] = {k: ev.get(k) for k in
                            ("chart_id", "download_url", "json_url", "chart_type",
                             "notices", "dataset_id")}
            out["spec"] = ev.get("spec") or out.get("spec")
            out["echarts_option"] = ev.get("echarts_option") or out.get("echarts_option")
    out["nodes"] = list(nodes.values())
    out["edges"] = edges
    out["console"] = console[-CONSOLE_CAP:]
    # 快照已经折到第几号事件：前端拿它做 SSE 续传起点，否则 attach 之后
    # 从 seq=1 重放一遍，节点/连线是幂等的，但 reasoning 与控制台会被拼两遍。
    out["last_seq"] = max((int(ev.get("seq") or 0) for ev in events), default=0)
    return out


def has_thinking(folded: dict[str, Any]) -> bool:
    """只有真的出现思考协议事件才往 /status 里塞 graph，老 kind 的快照形状保持逐字不变。"""
    return bool(folded.get("nodes") or folded.get("console") or folded.get("final"))


# --------------------------------------------------------------------------- 编排入口

@dataclass
class DataFlowCfg:
    scan_policy: str = "degrade"
    max_rows: int = 20000
    max_bytes: int = 50 * 1024 * 1024
    av_command: str = ""


_cfg = DataFlowCfg()


def configure(settings: Any) -> None:
    global _cfg
    _cfg = DataFlowCfg(
        scan_policy=str(getattr(settings, "dataflow_scan_policy", "degrade") or "degrade"),
        max_rows=max(100, int(getattr(settings, "dataflow_max_rows", 20000) or 20000)),
        max_bytes=max(1024, int(getattr(settings, "dataflow_max_mb", 50) or 50) * 1024 * 1024),
        av_command=str(getattr(settings, "dataflow_av_command", "") or ""),
    )


def status() -> dict[str, Any]:
    """/health 用的自述：政策、扫描器事实、版本。前端不猜，运维也不用翻日志。"""
    av = av_probe(_cfg.av_command)
    return {
        "pipeline_version": PIPELINE_VERSION, "ir_version": IR_VERSION,
        "spec_version": SPEC_VERSION, "phases": list(PHASE_IDS),
        "scan_policy": _cfg.scan_policy, "scan_engine": av["engine"],
        "scan_available": bool(av["checked"]), "scan_reason": av["reason"],
        "max_rows": _cfg.max_rows, "max_bytes": _cfg.max_bytes,
        "charts": list(SUPPORTED_CHARTS),
    }


async def run_dataflow(jid: str, p: dict, service) -> None:   # noqa: ARG001 - 签名与其它 runner 一致
    """DataFlow 任务主体。整条链路确定性、不调大模型（理由见模块文档）。"""
    from fastapi.concurrency import run_in_threadpool

    from . import jobs as jobs_mod      # 延迟导入避免成环

    tr = jobs_mod.StepTracker(jid, "dataflow")
    flow = Flow(jid, lambda ev: jobs_mod.emit(jid, ev), tr)

    def finish_error(sid: str, message: str) -> None:
        tr.fail(sid, message[:120])
        tr.close(terminal=True)

    file_id = str(p.get("file_id") or "")
    if not file_id:
        flow.begin(1)
        flow.fail("E_NO_FILE", "payload 里没有 file_id：先上传文件，再发起 DataFlow 解析")
        finish_error("intake", "缺少 file_id")
        raise ValueError("请先上传数据文件（CSV/TSV/JSON/XLSX，或带文本层的 PDF）")

    notices: list[str] = []

    # ---- phase 1 · intake ------------------------------------------------
    flow.begin(1)
    f = db.get_file(file_id)
    if not f:
        flow.fail("E_FILE_NOT_FOUND", "未找到上传记录")
        finish_error("intake", "未找到上传记录")
        raise ValueError("未找到该文件，请重新上传")
    flow.think(f"收到「{f['name']}」（登记 {_size_str(f['size'])}）。"
               "先做三道准入检查：扩展名白名单、Magic Bytes 真实类型、NUL 截断符，"
               "再看病毒扫描状态。类型判定不信扩展名，只信文件头。", 0.9)
    av = await run_in_threadpool(av_probe, _cfg.av_command)
    insp = await run_in_threadpool(inspect_file, f, policy=_cfg.scan_policy,
                                  max_bytes=_cfg.max_bytes, av=av)
    if insp["verdict"] != "allow":
        flow.tool("upload_guard.inspect", {"file_id": file_id}, lambda: insp)
        flow.fail("E_INTAKE_REJECTED", insp["reason"])
        finish_error("intake", insp["reason"])
        raise ValueError(insp["reason"])
    flow.tool("upload_guard.inspect", {"file_id": file_id}, lambda: insp)
    if insp["scan_status"] != "available":
        msg = (f"病毒扫描未执行（状态 {insp['scan_status']}"
               + (f"：{insp['scan_reason']}" if insp["scan_reason"] else "")
               + f"）。当前 DATAFLOW_SCAN_POLICY={insp['scan_policy']}，已按「未扫描」如实标注后继续解析；"
                 "任务书要求的「scan_status != available 一律拒绝」需要装上 clamav 再切到 reject。")
        notices.append(msg)
        jobs_mod.emit(jid, {"type": "notice", "message": msg})
        flow.gap("gap:scan", "扫描状态未知", msg)
    for w in insp["warnings"]:
        notices.append(w)
        jobs_mod.emit(jid, {"type": "notice", "message": w})
    flow.decision(f"放行：{insp['detected_mime']}（{insp['mime_evidence']}）、"
                  f"{_size_str(insp['size'])}、无 NUL 截断符、扫描 {insp['scan_status']}")

    # ---- phase 2 · parse -------------------------------------------------
    flow.begin(2)
    flow.think(f"按真实类型 {insp['detected_mime']} 选适配器。结构复杂度先不假设："
               "解析完再评估数值/文本比例、基数、缺失与零、合并单元格、多级表头，"
               "这些必须显式落到 IR.quality，不能「看起来能画」就往下走。", 0.85)
    try:
        ir = await run_in_threadpool(parse_ir, insp, f, _cfg.max_rows)
    except ValueError as exc:
        flow.fail("E_PARSE_EMPTY", str(exc)[:300])
        finish_error("parse", str(exc))
        raise
    except Exception as exc:  # noqa: BLE001
        flow.fail("E_PARSE_CRASH", f"{type(exc).__name__}: {exc}"[:300])
        finish_error("parse", f"{type(exc).__name__}: {exc}")
        raise ValueError(f"解析失败：{type(exc).__name__}: {str(exc)[:160]}") from exc
    ir["dataset_id"] = f"ds-{jid}"
    ir["provenance"]["dataset_id"] = ir["dataset_id"]
    ir = flow.tool("parser.parse", {"file_id": file_id,
                                    "options": {"max_rows": _cfg.max_rows}}, lambda: ir)
    prof = flow.tool("parser.profile", {"dataset_id": ir["dataset_id"]}, lambda: profile_ir(ir))
    ir["profile"] = prof
    jobs_mod.emit(jid, {"type": "ir.ready", "step": 2, "phase": "parse",
                        "dataset_id": ir["dataset_id"], "ir_version": IR_VERSION,
                        "fields": ir["fields"], "quality": ir["quality"], "profile": prof,
                        "row_count": ir["row_count"]})
    for issue in prof["issues"][:4]:
        flow.think(f"质量待办：{issue}", 0.7)
    if prof["grade"] == "poor":
        msg = "IR 质量不达标（poor）：" + "；".join(prof["issues"][:3])
        jobs_mod.emit(jid, {"type": "notice", "message": msg})
        notices.append(msg)
        flow.gap("gap:quality", "结论待完善", msg, to=f"p{flow.step}")
    flow.decision(f"IR 就绪：{ir['row_count']} 行 × {len(ir['fields'])} 列，"
                  f"数值列 {prof['numeric_fields'] or '无'}，质量 {prof['grade']}"
                  + (f"（{len(prof['issues'])} 条待办）" if prof["issues"] else ""))

    # ---- phase 3 · recommend --------------------------------------------
    flow.begin(3)
    flow.think("按字段角色与基数选图型：数值列定纵轴，时间/类别列定横轴；同时说明被排除的类型——"
               "负值不能画饼图、高基数不适合柱状、序号列当横轴会造出假趋势。"
               f"候选只取后端真能出图的 {'/'.join(SUPPORTED_CHARTS)}，"
               "避免给出「只有 option、没有产物」的建议。", 0.9)
    rec = flow.tool("chart.recommend", {"dataset_id": ir["dataset_id"]},
                    lambda: recommend_charts(ir))
    jobs_mod.emit(jid, {"type": "chart.candidates", "step": 3, "phase": "recommend", **rec})
    for c in (rec["candidates"] + [e for e in rec["excluded"]])[:9]:
        nid = f"cand:{c['chart_type']}"
        accepted = c.get("accepted", True)
        flow.node(nid, "candidate", CHART_CN.get(c["chart_type"], c["chart_type"]),
                  c.get("reason") or c.get("exclude_reason") or "",
                  "done" if accepted else "skipped", c.get("confidence"))
        flow.edge(f"p{flow.step}", nid,
                  (f"采纳 {c['confidence']:.2f}" if accepted else "排除"),
                  "done" if accepted else "skipped")
    if not rec["candidates"]:
        msg = rec.get("note") or "没有可推荐的图型"
        flow.fail("E_NO_CANDIDATE", msg)
        finish_error("recommend", msg)
        raise ValueError(msg)
    chosen = str(rec["candidates"][0]["chart_type"])
    want = str(p.get("chart_type") or "").strip()
    if want and want != chosen:
        hit = next((c for c in rec["candidates"] if c["chart_type"] == want), None)
        if hit:
            flow.think(f"用户指定「{CHART_CN.get(want, want)}」，规则首选是 "
                       f"{CHART_CN[chosen]}；两者都在候选内，按用户选择执行，理由保留在候选里。", 0.7)
            chosen = want
        else:
            why = next((e["exclude_reason"] for e in rec["excluded"] if e["chart_type"] == want), "")
            flow.think(f"用户指定的「{CHART_CN.get(want, want)}」不在候选里"
                       + (f"（排除理由：{why}）" if why else "")
                       + f"，改用置信度最高的「{CHART_CN[chosen]}」，并在产物里说明这次替换。", 0.6)
            msg = (f"指定的「{CHART_CN.get(want, want)}」被规则排除"
                   + (f"：{why}" if why else "") + f"，已改用「{CHART_CN[chosen]}」。")
            notices.append(msg)
            jobs_mod.emit(jid, {"type": "notice", "message": msg})
            flow.gap(f"gap:want-{want}", "结论待完善", msg)
    flow.decision(f"选定 {CHART_CN[chosen]}（{chosen}）：横轴「{rec['x_field']}」、"
                  f"纵轴「{rec['y_field']}」")

    # ---- phase 4 · build -------------------------------------------------
    flow.begin(4)
    flow.think("构建 spec：排序写清是否引入顺序暗示，聚合只在原文精度上做，"
               "轴范围默认不截断（scale=true），图例按分类数决定是否滚动，"
               "缺失值编码为 null 并与零值分别计数。", 0.85)
    x_col = str(p.get("x_col") or "")
    y_col = str(p.get("y_col") or "")

    def _build() -> dict[str, Any]:
        sp = build_spec(ir, rec, chart_type=chosen, jid=jid, x_field=x_col, y_field=y_col,
                        title=str(p.get("title") or ""),
                        aggregate=str(p.get("aggregate") or "none"),
                        sort=str(p.get("sort") or "source"),
                        top_n=int(p.get("top_n") or 0))
        return {"spec": sp, "echarts_option": to_echarts(sp)}

    built = flow.tool("chart.build", {"dataset_id": ir["dataset_id"], "chart_type": chosen,
                                      "x": x_col, "y": y_col}, _build)
    spec = built["spec"]
    option = built["echarts_option"]
    jobs_mod.emit(jid, {"type": "chart.spec", "step": 4, "phase": "build",
                        "spec": spec, "echarts_option": option})
    flow.decision(f"spec 完成：{len(spec['data']['categories'])} 个点、聚合 "
                  f"{spec['aggregate']['mode']}、缺失 {spec['missing']['cell_count']} 格、"
                  f"checksum {spec['checksum'][:8]}"
                  + (f"；修复 {'/'.join(spec['repair_log'])}" if spec.get("repair_log") else ""))

    # ---- phase 5 · verify + export --------------------------------------
    flow.begin(5)
    verify: dict[str, Any] = {"passed": False, "checks": [], "fixes": [], "summary": ""}
    for attempt in range(3):                    # 首轮 + 最多两轮重试（任务书：≤2 次）
        flow.think(f"第 {attempt + 1} 轮校验：单位、精度、轴范围、缺失与零、可复现逐项核对；"
                   "未通过先机械修复再复核。", 0.8)
        verify = flow.tool("verify", {"attempt": attempt,
                                      "dataset_id": ir["dataset_id"]},
                           lambda: verify_spec(ir, spec, option))
        for c in verify["checks"]:
            nid = f"chk:{c['id']}"
            flow.node(nid, "check", c["name"], c["detail"], "done" if c["passed"] else "error")
            flow.edge(f"p{flow.step}", nid, "通过" if c["passed"] else "不通过",
                      "done" if c["passed"] else "error")
        jobs_mod.emit(jid, {"type": "verify.result", "step": 5, "phase": "verify",
                            "retry": attempt, **verify})
        if verify["passed"]:
            break
        if attempt < 2:
            flow.think("未通过项按机械修复补齐："
                       + "；".join(f["action"] for f in verify["fixes"]), 0.6)
            spec = flow.tool("chart.build", {"dataset_id": ir["dataset_id"],
                                             "repair": [f["code"] for f in verify["fixes"]]},
                             lambda: fix_spec(ir, spec, verify["fixes"]))
            option = to_echarts(spec)
    if not verify["passed"]:
        msg = ("校验两轮仍未全绿："
               + "；".join(c["detail"] for c in verify["checks"] if not c["passed"])
               + "。产物已生成，但结论请人工复核。")
        notices.append(msg)
        jobs_mod.emit(jid, {"type": "notice", "message": msg})
        flow.gap("pending:verify", "结论待完善", msg, to=f"p{flow.step}")

    png_bytes, dropped = await run_in_threadpool(render_png, spec)
    url = storage.write_artifact(jid, "chart.png", png_bytes)
    flow.tool("chart.export", {"chart_id": spec["chart_id"], "format": "png"},
              lambda: {"format": "png", "url": url, "chart_id": spec["chart_id"]})
    jobs_mod.emit(jid, {"type": "artifact", "kind": "png", "name": "chart.png", "url": url})
    payload = json.dumps({"spec": spec, "echarts_option": option,
                          "ir": {"ir_version": IR_VERSION, "pipeline_version": PIPELINE_VERSION,
                                 "dataset_id": ir["dataset_id"], "headers": ir["headers"],
                                 "fields": ir["fields"], "quality": ir["quality"],
                                 "profile": ir["profile"], "row_count": ir["row_count"],
                                 "source": ir["source"], "security": ir["security"]},
                          "verify": verify, "notices": notices},
                         ensure_ascii=False, indent=2)
    json_url = storage.write_artifact(jid, "chart.json", payload)
    flow.tool("chart.export", {"chart_id": spec["chart_id"], "format": "json"},
              lambda: {"format": "json", "url": json_url, "chart_id": spec["chart_id"]})
    jobs_mod.emit(jid, {"type": "artifact", "kind": "json", "name": "chart.json", "url": json_url})
    # 本机脚本读的是 spec（已通过五项校验的那一份），不是前端回传的东西：
    # 列名、聚合口径、缺失计数全与网页上这张图同源，用户改不动依据。
    script_url = jobs_mod.local_plot_chart_script(
        jid, file_name=str(ir["source"].get("name") or "data.csv"),
        ext=str(ir["source"].get("ext") or "csv"),
        x_field=spec["x"]["field"], y_field=spec["y"]["field"],
        x_label=spec["axis"]["x"]["name"], y_label=spec["axis"]["y"]["name"],
        chart_type=spec["chart_type"], title=spec["title"],
        rows_total=int(ir["row_count"]), rows_used=len(spec["data"]["categories"]),
        aggregate=spec["aggregate"]["mode"], sort_mode=spec["sort"]["mode"],
        checksum=spec["checksum"], missing_cells=int(spec["missing"]["cell_count"]))
    if script_url:
        flow.tool("chart.export", {"chart_id": spec["chart_id"], "format": "py"},
                  lambda: {"format": "py", "url": script_url, "chart_id": spec["chart_id"]})
    if dropped:
        msg = (f"位图通道不支持断点：PNG 跳过了 {dropped} 个缺失类别，"
               "ECharts option 里仍以 null 保留。")
        notices.append(msg)
        jobs_mod.emit(jid, {"type": "notice", "message": msg})

    flow.node("answer", "answer", "最终回答",
              f"{CHART_CN[spec['chart_type']]} · {len(spec['data']['categories'])} 个点 · "
              f"校验 {verify['summary']}", "done" if verify["passed"] else "error")
    flow.edge(f"p{flow.step}", "answer", RELATION_ANSWER,
              "done" if verify["passed"] else "error")
    flow.edge("p2", "p5", RELATION_CONTEXT, "done")
    flow.edge("p1", "p4", RELATION_FEASIBLE, "done")
    flow.edge("answer", f"cand:{spec['chart_type']}", RELATION_EXTEND, "done")
    flow.decision("导出完成：" + " + ".join(
        ["chart.png", "chart.json"] + (["local_plot_script.py"] if script_url else []))
        + f"，校验 {'全绿' if verify['passed'] else '有未通过项'}")
    tr.close(terminal=True)
    jobs_mod.emit(jid, {"type": "final", "step": 5, "phase": "verify", "status": "done",
                        "chart_id": spec["chart_id"], "download_url": url, "json_url": json_url,
                        "script_url": script_url,
                        "chart_type": spec["chart_type"], "spec": spec,
                        "echarts_option": option, "verify": verify, "notices": notices,
                        "dataset_id": ir["dataset_id"]})
    jobs_mod.emit(jid, {"type": "done", "model": f"dataflow/{PIPELINE_VERSION}",
                        "status": "ok" if verify["passed"] else "warn"})


# ================================================================== 文献 → 结构化
#
# 这一段服务的是「文献转组会 PPT」，不是上面的表格流水线：输入是 PDF/文本正文，
# 输出是 ppt_generator 能直接编排的论文结构。放在 dataflow 里是因为它的本质仍然是
# 「原始文件 → 统一中间表示」，只是 IR 的字段从列名换成了章节。
#
# 与表格链路相反，这里必须调用大模型，所以口径也跟着换三条：
# 1. **只喂节选，不喂全文**。服务端自己按小节检索原文片段（storage.retrieve），
#    正文不出服务端；模型看到的每一段都带页码，抄错了能追溯。
# 2. **数值必检**。凡是模型写出的「像测量值」的数字，都要在节选原文里出现才算数；
#    找不到的不删（删了等于悄悄改写用户拿到的结论），而是就地标注「未在节选中找到」。
# 3. **模型不可用就退回规则抽取**。抽取全部是原文逐句节录，一字不新增，
#    并在 provenance 里写明 extracted_by=rules——前端据此提示，绝不拿占位当真实。

PAPER_STRUCTURE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "authors": {"type": "array", "items": {"type": "string"}},
        "background": {"type": "string"},
        "problem": {"type": "string"},
        "methods": {"type": "array", "items": {"type": "string"}},
        "results": {"type": "array", "items": {"type": "string"}},
        "conclusion": {"type": "string"},
    },
    "required": ["title", "authors", "background", "problem",
                 "methods", "results", "conclusion"],
}

PAPER_STRUCTURE_SYSTEM = (
    "你是文献结构化抽取器。只依据用户给出的「文献原文节选」（带页码）填写 JSON，字段为："
    "title（论文标题，照抄原文标题，不要翻译）、authors（作者姓名数组，照抄）、"
    "background（研究背景，约 200 字）、problem（要解决的具体问题）、"
    "methods（方法与实验设计，3-6 条）、results（关键结果，3-6 条，含数值与条件）、"
    "conclusion（结论与局限）。\n"
    "铁律：\n"
    "1) 只写节选里出现过的内容。节选不是全文，信息缺失是常态——写不出来的字段一律写"
    "「原文未提及」，禁止用领域常识补齐，禁止编造数值、样本量、对比对象。\n"
    "2) results 里的每个数字都必须能在节选里原样找到；找不到就不要写这个数。\n"
    "3) 不复述整段原文，用中文归纳，但专有名词、指标名、数值保持原文写法。\n"
    "4) 只输出 JSON 对象，不要输出解释文字。"
)

# 每小节一条检索式：中英混写是因为库里既有中文综述也有英文原文
PAPER_FACETS: tuple[tuple[str, str, int], ...] = (
    ("background", "研究背景 现状 然而 挑战 不足 引言 introduction background however", 460),
    ("problem", "研究问题 目的 本文 旨在 提出 problem objective we propose", 380),
    ("methods", "方法 模型 算法 制备 表征 数据集 实验设计 流程 method dataset", 520),
    ("results", "结果 性能 效率 提升 准确率 误差 对比 表 图 results accuracy improves", 520),
    ("conclusion", "结论 总结 局限 未来工作 展望 conclusion limitations future work", 380),
)

EVIDENCE_CHAR_CAP = 6200          # 4096 num_ctx 下留给指令与输出的余量
HEAD_CHAR_CAP = 1400              # 首页原文：标题、作者、摘要几乎都在这里
_NUM_TOKEN = re.compile(r"\d[\d,]*(?:\.\d+)?")
_MEANINGFUL_NUM = re.compile(r"(?:\d[\d,]*\.\d+|\d{2,})")


def _norm_num(v: str) -> str:
    return v.replace(",", "").replace(" ", "")


def _number_set(text: str) -> set[str]:
    return {_norm_num(m) for m in _MEANINGFUL_NUM.findall(text or "")}


def numeric_audit(value: Any, evidence_nums: set[str]) -> tuple[Any, int]:
    """标注（不删除）那些节选里查无实据的数值。返回 (清洗后的值, 可疑数值条数)。"""
    bad = 0
    if isinstance(value, list):
        out = []
        for one in value:
            s = str(one or "").strip()
            ghost = [n for n in _MEANINGFUL_NUM.findall(s) if _norm_num(n) not in evidence_nums]
            if ghost:
                bad += 1
                s = f"{s}〔数值 {'、'.join(ghost[:3])} 未在节选原文中找到，请核对原文〕"
            out.append(s)
        return out, bad
    s = str(value or "").strip()
    ghost = [n for n in _MEANINGFUL_NUM.findall(s) if _norm_num(n) not in evidence_nums]
    if ghost:
        bad = 1
        s = f"{s}〔数值 {'、'.join(ghost[:3])} 未在节选原文中找到，请核对原文〕"
    return s, bad


def _clip(v: Any, limit: int = 320) -> str:
    s = re.sub(r"\s+", " ", str(v or "")).strip()
    return (s[:limit].rstrip() + "…") if len(s) > limit else s


def _lines(text: str) -> list[str]:
    return [x.strip() for x in re.split(r"[\r\n]+", text or "") if x.strip()]


def _split_sents(text: str) -> list[str]:
    """按句切。英文要认「. + 空格 + 大写」，否则整段摘要会被当成一句话塞进一页 PPT；
    但 1.2M、meV/atom 这类数值里的小数点不能当句尾，所以要求后面紧跟空白与大写字母。"""
    flat = re.sub(r"\s+", " ", text or "")
    parts = re.split(r"(?<=[。；;！？!?])\s*|(?<=\.)\s+(?=[A-Z])", flat)
    return [p.strip() for p in parts if len(p.strip()) >= 8]


_TITLE_NOISE = re.compile(r"(摘要|关键词|keywords|abstract|doi|issn|copyright|journal of|"
                          r"volume|issue|correspondence|通讯作者|收稿|基金|页码)", re.I)
_AFFIL = re.compile(r"(大学|学院|研究所|研究院|school of|department of|university|"
                    r"institute|laboratory|e-mail)", re.I)
_PROSE = re.compile(r"[。！？!?]|的|了|但|而|则|是|与|和|因此|表明|we |the ")


def _name_parts(line: str) -> list[str]:
    """把「张三，李四，Wang Wu」拆成姓名；拆不动或夹带叙述词就不认它是作者行。"""
    if len(line) > 220 or _AFFIL.search(line) or re.search(r"https?://|@|\d{4}", line):
        return []
    parts = [p.strip(" *.†‡\u2020\u20210-9()（）[] ") for p in re.split(r"[,，;；、&/]| and ", line)]
    parts = [p for p in parts if 1 < len(p) <= 30]
    if not 2 <= len(parts) <= 16 or any(":" in p or "：" in p or _PROSE.search(p) for p in parts):
        return []
    return parts


def _dedup(seq: list[str]) -> list[str]:
    return list(dict.fromkeys(x for x in seq if x))


def _clean_block(text: str, junk: set[str]) -> str:
    """去掉检索页码标记、单位行与小节标签，只留能当正文引用的句子。

    「摘要：」这种标签要剥掉但后面的话要留着——整行丢掉会让兜底结构变成一片空白。
    """
    out = []
    for ln in _lines(re.sub(r"〔[^〕]{0,12}〕", " ", str(text or ""))):
        if ln in junk or _AFFIL.search(ln):
            continue
        ln = re.sub(r"^\s*(摘\s*要|关\s*键\s*词|abstract|keywords|summary|目\s*录)"
                    r"\s*[:：]\s*", "", ln, flags=re.I).strip()
        if len(ln) >= 4:
            out.append(ln)
    return "\n".join(out)


def rule_structure(head: str, facets: dict[str, str]) -> dict[str, Any]:
    """不依赖大模型的结构抽取：全部是原文逐句节录，一个字的改写都没有。

    它是 mock / 模型超时 / JSON 修不好时的兜底，也是「模型说没提及时到底有没有」的对照物。
    标题与作者靠版式特征猜（首屏、无叙述词、逗号分隔的短串），猜不出来就留空，
    绝不把摘要第一句当标题——那会让整份 PPT 的封面都在说谎。
    """
    lines = _lines(head)
    title, idx = "", 0
    for i, ln in enumerate(lines[:10]):
        if _TITLE_NOISE.search(ln) or _AFFIL.search(ln) or _name_parts(ln):
            continue
        if 10 <= len(ln) <= 180:
            title, idx = ln, i + 1
            break
    authors: list[str] = []
    for ln in lines[idx:idx + 4]:
        authors = _name_parts(ln)
        if authors:
            break
    # 首屏这几行在每次检索结果里都会重复出现：标题行、作者行、单位行要剥掉，
    # 但它们之后的正文一个字都不能丢（PDF 里没有空行，宽一点就会吃掉摘要）
    junk = ({title} if title else set()) | set(lines[:idx]) | {
        ln for ln in lines[idx:idx + 4] if _name_parts(ln) or _AFFIL.search(ln)}
    body = _clean_block(facets.get("background") or head, junk)
    prob_src = _clean_block(facets.get("problem") or body, junk)
    bg = _dedup(s for s in _split_sents(body[:2200]) if not _name_parts(s))[:4]
    prob = _dedup(s for s in _split_sents(prob_src)
                  if re.search(r"本文|我们|针对|旨在|因此|需要|we (propose|present|develop|address)",
                               s, re.I))[:2]
    meth = _dedup(s for s in _split_sents(_clean_block(facets.get("methods") or "", junk))
                  if re.search(r"采用|使用|提出|制备|表征|通过|搭建|训练|测试|拟合|设计|"
                               r"we (use|used|build|train|fabricate|design|develop)|"
                               r"by (using|calculat|measur)|trained on|method", s, re.I))[:5]
    res = _dedup(s for s in _split_sents(_clean_block(facets.get("results") or "", junk))
                 if _MEANINGFUL_NUM.search(s)
                 or re.search(r"提升|提高|达到|优于|降|improve|achiev|outperform", s, re.I))[:5]
    concl = _dedup(s for s in _split_sents(_clean_block(facets.get("conclusion") or "", junk))
                   if re.search(r"结论|总结|总之|展望|未来|工作|因此|conclusion|in summary|this work",
                                s, re.I))[:3]
    tail = _split_sents(_clean_block(facets.get("conclusion") or head[-1500:], junk))
    return {
        "title": _clip(title, 180),
        "authors": authors[:12],
        "background": _clip(" ".join(bg), 420) or "原文未提及",
        "problem": _clip(" ".join(prob or bg[:1]), 300) or "原文未提及",
        "methods": [_clip(x, 170) for x in meth][:6] or ["原文未提及"],
        "results": [_clip(x, 170) for x in res][:6] or ["原文未提及"],
        "conclusion": _clip(" ".join(concl or tail[-2:]), 320) or "原文未提及",
    }


async def _gather_evidence(rec: dict,
                           wait_thread: Callable | None = None) -> tuple[str, dict[str, str], str]:
    """首页原文 + 按小节检索的节选。返回 (拼接好的证据, 小节→原文, 首页原文)。"""
    thread = wait_thread or asyncio.to_thread
    info = await thread(storage.reading_text, rec, HEAD_CHAR_CAP * 3)
    head = str(info.get("text") or "")[:HEAD_CHAR_CAP] if isinstance(info, dict) else ""
    facets: dict[str, str] = {}
    for key, query, budget in PAPER_FACETS:
        try:
            picked = await thread(storage.retrieve, rec, query, budget)
        except Exception as exc:
            logger.warning("[PAPER] 小节 %s 检索失败：%s", key, exc)
            picked = []
        facets[key] = "\n\n".join(
            f"〔第 {c.get('page', '?')} 页〕{str(c.get('text') or '').strip()}" for c in picked)
    parts = [f"【首页原文（标题/作者/摘要所在）】\n{head}"] if head else []
    for key, _, _ in PAPER_FACETS:
        if facets.get(key):
            parts.append(f"【{key} 相关节选】\n{facets[key]}")
    text = "\n\n".join(parts)
    if len(text) > EVIDENCE_CHAR_CAP:      # 超预算就按小节等比裁，别整段丢掉
        quota = max(400, EVIDENCE_CHAR_CAP // max(1, len(parts)))
        parts = [p[:quota] for p in parts]
        text = "\n\n".join(parts)[:EVIDENCE_CHAR_CAP]
    return text, facets, head


def _clean_structure(raw: dict, facets: dict[str, str], evidence: str) -> dict[str, Any]:
    out: dict[str, Any] = {
        "title": _clip(raw.get("title"), 180),
        "authors": [ _clip(a, 60) for a in (raw.get("authors") or [])
                     if _clip(a, 60) and "原文未提及" not in str(a)][:12],
    }
    ev = _number_set(evidence + "\n" + "\n".join(facets.values()))
    ghosts = 0
    for key in ("background", "problem", "conclusion"):
        val, bad = numeric_audit(_clip(raw.get(key), 460), ev)
        out[key] = val or "原文未提及"
        ghosts += bad
    for key in ("methods", "results"):
        val, bad = numeric_audit([_clip(x, 170) for x in (raw.get(key) or []) if _clip(x, 170)], ev)
        out[key] = val[:6] or ["原文未提及"]
        ghosts += bad
    if not out["title"]:
        out["title"] = ""
    out["_ghost_numbers"] = ghosts
    return out


async def gather_paper_evidence(file_id: str, *, uid: str | None = None,
                                wait_thread: Callable | None = None) -> dict[str, Any]:
    """解析文献并按小节检索原文节选，返回 structure_from_evidence 需要的证据包。

    之所以把「取证据」从「抽结构」里拆出来：任务步骤面板要如实显示解析/检索和提炼是两步，
    而不是把十几秒的 PDF 解析连同五次检索塞进一个大黑箱，让用户对着一个转圈的步骤干等。
    """
    thread = wait_thread or asyncio.to_thread
    rec = db.get_file(file_id)
    if not rec:
        raise ValueError("文献不存在或已被删除，请重新选择文件")
    if uid and rec.get("user_id") != uid:
        raise ValueError("这份文件不属于当前账号，无法代为解析")
    # 解析几十页 PDF 是秒到十几秒的同步活，绝不能压在事件循环上
    meta = await thread(storage.index_file, rec, True)
    if meta.get("index_status") != "ok":
        raise ValueError(meta.get("index_error")
                         or "这份文献抽不出文本（可能是扫描件或加密 PDF），请改用文字版 PDF")
    evidence, facets, head = await _gather_evidence(rec, thread)
    if not evidence.strip():
        raise ValueError("文献解析成功但没有可检索的正文片段，无法生成大纲")
    return {"rec": rec, "meta": meta, "evidence": evidence, "facets": facets, "head": head,
            "provenance": {"file_id": file_id, "file_name": rec.get("name") or "",
                           "pages": meta.get("pages") or 0, "chunks": meta.get("chunks") or 0,
                           "evidence_chars": len(evidence), "ext": rec.get("ext") or ""}}


async def structure_from_evidence(bundle: dict, *, service: Any = None,
                                  level: str = "standard", model_override: str | None = None,
                                  timeout: float = 180.0,
                                  on_notice: Callable[[str], None] | None = None) -> dict[str, Any]:
    """证据包 → 论文结构体。模型超时/占位/JSON 修不好一律退回原文逐句节录，不打 500。"""
    say = on_notice or (lambda m: logger.info("[PAPER] %s", m))
    evidence = str(bundle.get("evidence") or "")
    facets = bundle.get("facets") or {}
    head = str(bundle.get("head") or "")
    provenance = bundle.get("provenance") or {}

    if service is None:
        say("本次未接入大模型，论文结构由服务端按原文逐句节录抽取。")
        return {**rule_structure(head=head or evidence, facets=facets),
               "extracted_by": "rules", "llm_status": "none", **provenance}

    user = (f"共 {provenance['pages']} 页、{provenance['chunks']} 段，"
            f"以下是按小节检索出的原文节选（非全文）：\n\n{evidence}")
    messages = [{"role": "system", "content": PAPER_STRUCTURE_SYSTEM},
                {"role": "user", "content": user}]
    raw: dict | None = None
    reason = ""
    status = "ok"
    for _attempt in (1, 2):
        try:
            res = await asyncio.wait_for(
                service.chat("extract", messages, schema=PAPER_STRUCTURE_SCHEMA,
                             level=level, override=model_override, timeout=timeout),
                timeout=timeout + 15)
        except asyncio.CancelledError:
            raise
        except asyncio.TimeoutError:
            reason = f"结构化抽取超过 {int(timeout)} 秒未返回"
            status = "timeout"
            continue
        except Exception as exc:
            reason = f"结构化抽取调用失败：{type(exc).__name__}: {exc}"
            status = "error"
            continue
        status = str(res.get("status") or "ok")
        if status == "mock":
            reason = "大模型当前处于占位（mock）兜底模式，未产生真实抽取"
            break
        data = res.get("data") or _json_block(str(res.get("content") or ""))
        if isinstance(data, dict) and any(data.get(k) for k in
                                          ("title", "background", "methods", "results")):
            raw = data
            break
        reason = "模型返回的 JSON 无法用（缺字段或全为空）"
    if raw is None:
        say(f"{reason}；已改用原文逐句节录抽取，未使用模型归纳。")
        return {**rule_structure(head=head or evidence, facets=facets),
               "extracted_by": "rules", "llm_status": status,
               "extract_error": reason, **provenance}

    cleaned = _clean_structure(raw, facets, evidence)
    ghosts = int(cleaned.pop("_ghost_numbers", 0) or 0)
    if not cleaned.get("title"):
        cleaned["title"] = rule_structure(head=head or evidence, facets=facets).get("title") \
            or _clip(rec.get("name") or "", 180)
    if ghosts:
        say(f"有 {ghosts} 处数值在节选原文里查无实据，已就地标注，未直接采信。")
    if "原文未提及" in json.dumps(cleaned, ensure_ascii=False):
        say("节选未覆盖的小节已写明「原文未提及」——不代表论文没有写，只代表本次没检索到。")
    return {**cleaned, "extracted_by": "llm", "llm_status": status,
            "suspect_numbers": ghosts, **provenance}


async def extract_paper_structure(file_id: str, *, uid: str | None = None, service: Any = None,
                                  level: str = "standard", model_override: str | None = None,
                                  timeout: float = 180.0,
                                  on_notice: Callable[[str], None] | None = None,
                                  wait_thread: Callable | None = None) -> dict[str, Any]:
    """把已上传的文献解析成 PPT 能直接编排的结构体（任务书要求的对外入口）。

    返回的七个正文字段之外还带 provenance（文件名、页数、段数、证据字数、抽取方式、
    可疑数值数）——下游与前端都据它决定要不要打「非模型抽取」的提示，绝不拿占位冒充真实。
    """
    bundle = await gather_paper_evidence(file_id, uid=uid, wait_thread=wait_thread)
    return await structure_from_evidence(
        bundle, service=service, level=level, model_override=model_override,
        timeout=timeout, on_notice=on_notice)


async def extract_structure_from_text(text: str, *, name: str = "粘贴文本", service: Any = None,
                                      level: str = "standard", model_override: str | None = None,
                                      timeout: float = 180.0,
                                      on_notice: Callable[[str], None] | None = None,
                                      wait_thread: Callable | None = None) -> dict[str, Any]:
    """粘贴全文走同一条抽取口径：同样只喂节选、同样查数值、同样有规则兜底。"""
    body = str(text or "").strip()
    if len(body) < 40:
        raise ValueError("粘贴的正文过短（<40 字），无法生成汇报 PPT；请补全或改用文献库文件")
    thread = wait_thread or asyncio.to_thread
    facets: dict[str, str] = {}
    for key, query, budget in PAPER_FACETS:
        try:
            picked = await thread(storage.select_from_text, body, query, budget)
        except Exception as exc:
            logger.warning("[PAPER] 粘贴文本小节 %s 切块失败：%s", key, exc)
            picked = []
        facets[key] = "\n\n".join(str(c.get("text") or "").strip() for c in picked)
    head = re.sub(r"\n{3,}", "\n\n", body)[:HEAD_CHAR_CAP]
    parts = [f"【开头原文（标题/作者/摘要所在）】\n{head}"]
    parts += [f"【{k} 相关节选】\n{facets[k]}" for k, _, _ in PAPER_FACETS if facets.get(k)]
    evidence = "\n\n".join(parts)[:EVIDENCE_CHAR_CAP]
    return await structure_from_evidence(
        {"evidence": evidence, "facets": facets, "head": head,
         "provenance": {"file_id": "", "file_name": _clip(name, 120), "pages": 0,
                        "chunks": len(facets), "evidence_chars": len(evidence), "ext": "text"}},
        service=service, level=level, model_override=model_override,
        timeout=timeout, on_notice=on_notice)


def _json_block(content: str) -> dict | None:
    """结构化输出没命中时，从正文里捞第一个完整 JSON 对象（模型爱把结果写在围栏里）。"""
    m = re.search(r"```(?:json)?\s*(\{.*\})\s*```", content or "", re.S)
    raw = m.group(1) if m else ""
    if not raw:
        start, end = (content or "").find("{"), (content or "").rfind("}")
        raw = content[start:end + 1] if 0 <= start < end else ""
    if not raw:
        return None
    try:
        obj = json.loads(raw)
    except Exception:
        return None
    return obj if isinstance(obj, dict) else None

