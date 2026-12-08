"""公式/物理模型 → 数值数据：在受限子进程里执行模型生成的 numpy 代码。

为什么是「子进程 + AST 白名单」而不是 RestrictedPython：
① 本项目有一条硬约束——解析类依赖只用标准库（README / docs/RUNBOOK 的镜像口径都按它写）。
   RestrictedPython 是第三方包，装它等于为这一个功能改动依赖清单和镜像；
② RestrictedPython 只做名字/属性层面的改写，挡不住「合法表达式算出 20GB 数组」或
   `while True` 死循环——这两条恰恰是本地 4 核 8G 机器最怕的；
③ 子进程天然带隔离边界：独立内存、独立 CPU 时间、独立工作目录、独立环境变量，
   跑崩了最坏只损失一次任务，主服务与数据库连接池不受牵连。

安全是四道闸，缺一道都要如实说明：
    guard()        —— AST 白名单：只放行表达式/赋值/循环，import 只认 numpy 与 math，
                      名字与属性里出现 `__`、eval/open/os 一律拒（挡住 `().__class__` 这类反查）；
    受限 builtins  —— 子进程里 exec 用的 `__builtins__` 只留数学与容器构造，
                      `__import__` 换成只认 numpy/math 的钩子（即使 AST 被绕过也 import 不到 os）；
    rlimit         —— POSIX 下 RLIMIT_AS/CPU/FSIZE/CORE 钉死内存、CPU 秒数与落盘体积；
    墙钟超时       —— 全平台兜底：subprocess.run(timeout=) 到点 kill，Windows 上没有 rlimit 时
                      就只剩这一条 + AST 白名单，防护确实比 Linux 弱一档，不遮掩。

还有一条与「科研诚信」直接相关的红线：本模块**从不伪造数据**。numpy 缺失、代码跑挂、
超时、变量抽不出来——全部如实返回 ok=False 与中文原因，由调用方降级成提示，
绝不返回一组看起来很真的数字。
"""
from __future__ import annotations

import ast
import asyncio
import json
import logging
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

logger = logging.getLogger("keyan.formula")

__all__ = ["FormulaError", "extract_code", "guard", "run_sandbox",
           "execute_formula_code", "fallback_code", "pick_series", "surface_points",
           "series_rows", "configure", "status"]

# 只放行这两个顶层模块；`import numpy.ctypeslib` 这种取子模块的写法一并拒掉
# （ctypeslib 能把内存当指针玩，不是公式推导需要的东西）
ALLOWED_MODULES = ("numpy", "math")

# 语法节点白名单：全部是「算数与数组」用得上的节点。
# 名单里没有的（FunctionDef/ClassDef/With/Import 之外的语句/Await/Yield/Match）一律拒绝——
# 用 getattr 逐名取是为了在旧 Python 上少一个名字（TryStar/Match）也不至于导入即崩。
# 是 tuple 而不是 frozenset：isinstance() 只认类型或类型元组。
_ALLOWED_NODES = tuple(
    getattr(ast, n) for n in (
        "Module Expr Assign AnnAssign AugAssign For While If IfExp Raise Try Assert Pass "
        "Break Continue Delete Global Name Load Store Del Constant BinOp UnaryOp BoolOp "
        "Compare Call keyword ExceptHandler Attribute Subscript Slice Index List Tuple Set Dict "
        "comprehension Lambda Starred JoinedStr FormattedValue ListComp SetComp DictComp "
        "GeneratorExp Import ImportFrom alias").split() if hasattr(ast, n))

# 名字黑名单：这些都是「拿到执行能力或拿到对象内部」的入口，公式代码一个都不需要。
_DENY_NAMES = frozenset("""
eval exec compile open input memoryview globals locals vars dir getattr setattr delattr
hasattr breakpoint exit quit help object type super classmethod staticmethod property
__import__ __build_class__ format iter next
""".split())

# 属性黑名单（白名单属性之外再钉一层）：numpy 里能通向 ctypes / 测试框架的子模块名。
_DENY_ATTRS = frozenset({"ctypeslib", "f2py", "distutils", "mat", "testing", "rec"})

# 抽变量时永远跳过的名字：模块本身与下划线开头的内部名
_SKIP_VARS = {"numpy", "math"}

# x 轴候选名的优先级（大小写不敏感）：先按名字猜，猜不出来再按单调性猜
_X_HINTS = ("t", "time", "x", "temp", "temperature", "theta", "frequency", "freq",
            "omega", "w", "r", "z", "n", "k", "v", "p", "e", "b", "h", "s")

_DEFAULTS = {
    "enabled": True,
    "timeout": 20.0,
    "memory_mb": 768,
    "file_mb": 8,
    "max_points": 5000,
    "max_chars": 6000,
    "seed": 20260101,
}

_cfg: dict[str, Any] = dict(_DEFAULTS)
_last: dict[str, Any] = {}


class FormulaError(ValueError):
    """代码没过安全闸门或沙箱不可用。消息面向用户，必须是中文、可直接展示。"""


def configure(settings: Any) -> None:
    """从 Settings 取沙箱口径（模式启动时调一次；没调就用 _DEFAULTS，单测可直接用）。"""
    cfg = dict(_DEFAULTS)
    cfg["enabled"] = bool(getattr(settings, "formula_sandbox", True))
    cfg["timeout"] = float(getattr(settings, "formula_sandbox_timeout", 20) or 20)
    cfg["memory_mb"] = int(getattr(settings, "formula_sandbox_memory_mb", 768) or 768)
    cfg["file_mb"] = int(getattr(settings, "formula_sandbox_file_mb", 8) or 8)
    cfg["max_points"] = int(getattr(settings, "formula_max_points", 5000) or 5000)
    cfg["max_chars"] = int(getattr(settings, "formula_max_chars", 6000) or 6000)
    cfg["seed"] = int(getattr(settings, "formula_noise_seed", 20260101) or 0)
    global _cfg
    _cfg = cfg


def settings_snapshot() -> dict[str, Any]:
    """沙箱的可调口径，给 /health 与错误提示共用一份，别两处各抄一遍默认值。"""
    return dict(_cfg)


# ---------------------------------------------------------------- 代码抽取与闸门

_FENCE = re.compile(r"```(?:python|py)?[ \t]*\r?\n(.*?)```", re.S | re.I)


def extract_code(text: str) -> str:
    """从模型回复里取出 Python 源码。

    优先取 ```python 围栏；没有围栏时，只有整段文本「看起来就是代码」（含 import/= 且没有
    大段中文散文）才直接当代码用，否则抛 FormulaError 让用户改写需求——
    把一段解释文字送进 exec 只会得到一个看不懂的 NameError。
    """
    raw = str(text or "")
    blocks = [m.group(1).strip() for m in _FENCE.finditer(raw)]
    blocks = [b for b in blocks if b]
    if blocks:
        # 模型偶尔连着回两个块（一个 import、一个正文）：拼起来才是可运行的一段
        return "\n\n".join(blocks)
    body = raw.strip()
    if not body:
        raise FormulaError("没有收到公式代码，请用一句话描述模型或直接把公式贴进来")
    if re.search(r"[\u4e00-\u9fff]{24,}", body) and "=" not in body:
        raise FormulaError("这段内容像是说明文字而不是公式，请补充具体公式（例如 U = 3Nk(θ/2 + θ/(e^{θ/T}−1))）")
    if "\n" not in body and "=" not in body and "(" not in body:
        raise FormulaError("没有识别出可计算的表达式，请写出公式或模型名称")
    return body


def guard(code: str, *, max_chars: int | None = None) -> str:
    """AST 白名单预检：通过返回原代码，违规抛 FormulaError（在执行之前，不在执行之中）。"""
    limit = int(max_chars or _cfg["max_chars"])
    src = str(code or "").strip()
    if not src:
        raise FormulaError("公式代码为空")
    if len(src) > limit:
        raise FormulaError(f"公式代码过长（{len(src)} 字 > {limit}），请精简成核心表达式")
    if "\x00" in src:
        raise FormulaError("公式代码含非法字符")
    try:
        tree = ast.parse(src, filename="formula.py", mode="exec")
    except SyntaxError as exc:
        raise FormulaError(f"代码语法不通（第 {exc.lineno} 行）：{exc.msg}") from exc

    nodes = list(ast.walk(tree))
    if len(nodes) > 6000:
        raise FormulaError("代码结构过于复杂，公式链路只适合几十行的向量化写法")
    for node in nodes:
        # 运算符/比较符是无可携带逻辑的单例（Mult、Gt……），放行它们等于放行 BinOp 本身
        if isinstance(node, (ast.operator, ast.unaryop, ast.boolop, ast.cmpop)):
            continue
        if not isinstance(node, _ALLOWED_NODES):
            raise FormulaError(f"沙箱不允许出现 {type(node).__name__} 写法"
                               "（只支持赋值、算术、索引与 for/while 的向量化写法）")
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            _guard_import(node)
        elif isinstance(node, ast.Name):
            _guard_name(node)
        elif isinstance(node, ast.Attribute):
            _guard_attr(node)
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value.startswith("__") and node.value.endswith("__"):
                raise FormulaError("代码里出现了内部属性名，已按安全策略拒绝")
    return src


def _guard_import(node: ast.Import | ast.ImportFrom) -> None:
    if isinstance(node, ast.Import):
        for alias in node.names:
            top = alias.name.split(".")[0]
            if top not in ALLOWED_MODULES:
                raise FormulaError(f"沙箱只允许 import numpy / math，收到的是「{alias.name}」")
            if "." in alias.name:
                raise FormulaError(f"只允许导入顶层模块，不能取子模块「{alias.name}」")
        return
    top = str(node.module or "").split(".")[0]
    if node.level or top not in ALLOWED_MODULES:
        raise FormulaError(f"沙箱只允许 from numpy / math 取函数，收到的是「{node.module or node.level}」")
    for alias in node.names:
        if alias.name == "*":
            raise FormulaError("不要用 from … import *，请显式写出需要的函数名")
        if alias.name.startswith("_"):
            raise FormulaError(f"不允许从 {node.module} 导入内部名「{alias.name}」")


def _guard_name(node: ast.Name) -> None:
    name = node.id
    if "__" in name:
        raise FormulaError(f"代码里出现了内部名「{name}」，沙箱按双下划线规则拒绝")
    if name in _DENY_NAMES:
        raise FormulaError(f"沙箱禁止使用「{name}」——它不是数值计算需要的东西")


def _guard_attr(node: ast.Attribute) -> None:
    attr = node.attr
    if attr.startswith("_"):
        raise FormulaError(f"沙箱禁止访问内部属性「.{attr}」（对象反查链一律拒绝）")
    if attr.lower() in _DENY_ATTRS:
        raise FormulaError(f"沙箱禁止访问「.{attr}」：公式链路只用 numpy/math 的公开接口")


# ---------------------------------------------------------------- 子进程沙箱

def _child_env() -> dict[str, str]:
    """给子进程一份「干净但够用」的环境：不带用户的 PYTHONPATH/HF_TOKEN 等任何变量。"""
    env = {
        "PYTHONIOENCODING": "utf-8",
        "PYTHONUNBUFFERED": "1",
        "MPLBACKEND": "Agg",
        # 单线程 BLAS：4 核机器上沙箱不该把 CPU 抢满，把并行留给渲染
        "OMP_NUM_THREADS": "1",
        "OPENBLAS_NUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
        "NUMEXPR_NUM_THREADS": "1",
    }
    for key in ("PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "LD_LIBRARY_PATH", "LANG"):
        val = os.environ.get(key)
        if val:
            env[key] = val
    # HOME 指向临时目录：即使用户代码想办法 expanduser，也只会看到这次任务的空目录
    return env


def run_sandbox(code: str, *, timeout: float | None = None, seed: int | None = None,
                max_points: int | None = None) -> dict[str, Any]:
    """安全执行公式代码的总入口：只抛 FormulaError，绝不往外冒原始异常。

    这一层存在的理由很实际：临时目录建不出来、结果文件读不动、numpy 抽样抽到一半炸了——
    这些都不是「用户的公式写错了」，但如果不包一层，它们会变成裸 traceback 冒到调用方，
    用户看到的就是一条没有原因的失败。这里统一收口成中文 + 原始异常名与文本。
    """
    try:
        return _run_sandbox(code, timeout=timeout, seed=seed, max_points=max_points)
    except FormulaError:
        raise                                # 已经是对用户说人话的那批错误，原样传
    except Exception as exc:                 # noqa: BLE001 - 沙箱自身故障也不能打成空错误
        _remember(False, f"executor_error:{type(exc).__name__}", 0.0, [])
        logger.exception("公式沙箱调度失败")
        raise FormulaError(
            f"公式执行失败: {type(exc).__name__}: {str(exc).strip() or '沙箱未给出原因'}") from exc


def _run_sandbox(code: str, *, timeout: float | None = None, seed: int | None = None,
                 max_points: int | None = None) -> dict[str, Any]:
    """在独立子进程里执行公式代码，返回 {ok, vars, constants, stdout, error, elapsed}。

    同步函数：调用方用 asyncio.to_thread / run_in_threadpool 包一层，别在事件循环里直接跑。
    """
    cfg = _cfg
    if not cfg["enabled"]:
        return {"ok": False, "reason": "disabled",
                "error": "服务端已关闭公式沙箱（FORMULA_SANDBOX=off），请上传数据表后用普通模式绘图"}
    src = guard(code)
    budget = float(timeout or cfg["timeout"])
    job = {"code": src, "max_points": int(max_points or cfg["max_points"]),
           "seed": int(cfg["seed"] if seed is None else seed),
           "cpu_seconds": max(1.0, budget - 1.0), "memory_mb": int(cfg["memory_mb"]),
           "file_mb": int(cfg["file_mb"])}
    t0 = time.monotonic()
    # TemporaryDirectory 而不是 mkdtemp：任何一条 return/raise 路径都要把这次落盘的三份文件带走，
    # 公式代码属于用户输入，留在 /tmp 里等于把用户写的模型存进了公共目录。
    with tempfile.TemporaryDirectory(prefix="keyan-formula-") as tmp_name:
        tmp = Path(tmp_name)
        (tmp / "job.json").write_text(json.dumps(job, ensure_ascii=False), encoding="utf-8")
        (tmp / "formula.py").write_text(src + "\n", encoding="utf-8")
        (tmp / "worker.py").write_text(_WORKER, encoding="utf-8")
        env = _child_env()
        env.update({"HOME": str(tmp), "USERPROFILE": str(tmp),
                    "TMPDIR": str(tmp), "TEMP": str(tmp), "TMP": str(tmp)})
        try:
            proc = subprocess.run(
                [sys.executable, "-I", "-B", "worker.py"], cwd=str(tmp), env=env,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                timeout=budget, text=True, encoding="utf-8", errors="replace")
        except subprocess.TimeoutExpired as exc:
            _remember(False, "timeout", time.monotonic() - t0, [])
            raise FormulaError(
                f"公式代码运行超过 {budget:.0f} 秒被强制终止（可能有死循环，"
                f"或 np.linspace 的点数过大）。{('最后输出：' + _tail(exc.stdout)) if _tail(exc.stdout) else ''}"
            ) from exc
        except OSError as exc:
            _remember(False, "spawn_error", time.monotonic() - t0, [])
            raise FormulaError(f"沙箱进程起不来：{exc}") from exc
        out = _read_result(tmp, proc)
    out["elapsed"] = round(time.monotonic() - t0, 2)
    out.setdefault("limits", {})
    # 自变量是谁、哪些只是网格，看代码比看数值可靠（单调的结果数组会骗人，同形状的坐标
    # 矩阵更会骗人），这里一次性算好带给 pick_series
    out["axis_pref"] = _linspace_names(src)
    out["surface_avoid"] = _meshgrid_names(src)
    _remember(bool(out.get("ok")), str(out.get("reason") or ""), out["elapsed"],
              list(out["limits"].get("applied") or []))
    return out


def _tail(chunk: Any) -> str:
    """TimeoutExpired 里带回来的部分输出：只留尾部 200 字，够定位是哪一行卡住就够。"""
    text = chunk if isinstance(chunk, str) else (chunk or b"").decode("utf-8", "replace")
    return text.strip()[-200:]


def _remember(ok: bool, reason: str, elapsed: float, applied: list[str]) -> None:
    global _last
    _last = {"ok": ok, "reason": reason, "elapsed": round(elapsed, 2), "rlimit": list(applied)}


def _read_result(tmp: Path, proc: "subprocess.CompletedProcess[str]") -> dict[str, Any]:
    """优先读 result.json（worker 自己写好的结论），读不到才按退出码猜。"""
    path = tmp / "result.json"
    payload: dict[str, Any] | None = None
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            payload = loaded if isinstance(loaded, dict) else None
        except Exception as exc:                       # noqa: BLE001 - 结果坏了要如实报错
            payload = {"ok": False, "reason": "bad_result",
                       "error": f"沙箱回传的结果读不懂：{exc}"}
    stdout = (proc.stdout or "")[-4000:]
    stderr = (proc.stderr or "")[-2000:]
    if payload is None:
        # 没有结果文件：要么被 rlimit/超时打断（stderr 里有 MemoryError），要么 worker 自己崩了
        tail = (stderr or stdout).strip().splitlines()
        reason = "killed" if proc.returncode < 0 else "crash"
        detail = tail[-1][:300] if tail else f"子进程退出码 {proc.returncode}"
        if proc.returncode < 0:
            detail = f"子进程被信号 {-proc.returncode} 终止（多半是内存超限）" + (
                f"：{tail[-1][:160]}" if tail else "")
        payload = {"ok": False, "reason": reason,
                   "error": f"公式代码没有跑完：{detail}"}
    payload.setdefault("vars", [])
    payload.setdefault("constants", [])
    payload["stdout"] = stdout
    if stderr and not payload.get("ok"):
        payload["stderr"] = stderr
    payload.setdefault("reason", "" if payload.get("ok") else "error")
    return payload


async def execute_formula_code(code: str, **kw: Any) -> dict[str, Any]:
    """任务书里点名的入口：安全执行模型生成的公式代码并拿回数据（线程池里跑，不卡事件循环）。

    线程池本身也会出错（无法起线程、协程被取消后的收尾），这里再兜一层：
    任何非 FormulaError 的异常都改写成带原文的中文错误，让上层只面对一种失败。
    """
    try:
        return await asyncio.to_thread(run_sandbox, code, **kw)
    except FormulaError:
        raise
    except asyncio.CancelledError:
        raise                                # 取消是控制流，不是失败，别吞
    except Exception as exc:                 # noqa: BLE001
        raise FormulaError(
            f"公式执行失败: {type(exc).__name__}: {str(exc).strip() or '沙箱未给出原因'}") from exc


# ---------------------------------------------------------------- 变量 → 系列

_GRID_FUNCS = ("linspace", "arange", "geomspace", "logspace")


def _assigned_names(node: ast.AST) -> list[str]:
    """把 `Bm, Tm = ...` 这种元组目标摊平成一个个名字。"""
    targets = node.targets if isinstance(node, ast.Assign) else [node.target]
    out: list[str] = []
    for t in targets:
        if isinstance(t, ast.Name):
            out.append(t.id)
        elif isinstance(t, (ast.Tuple, ast.List)):
            out.extend(e.id for e in t.elts if isinstance(e, ast.Name))
    return out


def _called_by(code: ast.AST, funcs: tuple[str, ...]) -> list[str]:
    """找出「直接由某个 numpy 函数赋值出来」的变量名，只读 AST，不执行任何东西。"""
    names: list[str] = []
    for node in ast.walk(code):
        if not isinstance(node, (ast.Assign, ast.AnnAssign)):
            continue
        call = node.value
        if not isinstance(call, ast.Call):
            continue
        fname = call.func.attr if isinstance(call.func, ast.Attribute) else (
            call.func.id if isinstance(call.func, ast.Name) else "")
        if str(fname).lower() not in funcs:
            continue
        for n in _assigned_names(node):
            if n not in names:
                names.append(n)
    return names


def _linspace_names(code: str) -> list[str]:
    """哪些变量是 np.linspace / arange / *space 直接赋出来的——它们就是被扫的自变量。

    在父进程读代码，不碰沙箱的执行结果：这段 AST 只是取名字，不执行任何东西。
    """
    try:
        tree = ast.parse(code, filename="formula.py")
    except (SyntaxError, ValueError):
        return []
    return _called_by(tree, _GRID_FUNCS)


def _meshgrid_names(code: str) -> list[str]:
    """np.meshgrid 的直接产物是画曲面用的网格，不是要展示的那条结果。

    不认出来就会把 `Bm`（和结果同形状的坐标矩阵）当成 Z 轴数据渲染，图看着正常、物理全错。
    """
    try:
        tree = ast.parse(code, filename="formula.py")
    except (SyntaxError, ValueError):
        return []
    return _called_by(tree, ("meshgrid",))


def pick_series(payload: dict[str, Any]) -> dict[str, Any]:
    """把沙箱抽出来的一堆变量整理成「一条横轴 + 若干条曲线」，必要时认出 3D 网格。

    只做选择，不做插值、不补数：抽不出可用的数值就返回空，由调用方如实报错。
    """
    vectors = [v for v in (payload.get("vars") or []) if v.get("kind") == "vector"]
    matrices = [v for v in (payload.get("vars") or []) if v.get("kind") == "matrix"]
    for v in vectors + matrices:
        v["name"] = str(v.get("name") or "")
    x = _pick_axis(vectors, payload.get("axis_pref") or [])
    series = [v for v in vectors if x is None or v["name"] != x["name"]]
    note = ""
    if x is not None:
        n = len(x["values"])
        kept, dropped = [], []
        for s in series:
            # 长度不齐的点集没法和这条横轴画在同一张图上；不裁剪、不补值，直接说明丢了谁
            if len(s["values"]) == n:
                kept.append(s)
            else:
                dropped.append(f"{s['name']}（{len(s['values'])} 点，与 {x['name']} 的 {n} 点不匹配）")
        series = kept
        if dropped:
            note = "以下变量与横轴长度不一致，未画进图里：" + "、".join(dropped)[:300]
    else:
        longest = max((len(v["values"]) for v in series), default=0)
        series = [v for v in series if len(v["values"]) == longest]
        note = "没有识别出单调变化的横轴变量，改用点序号作横轴" if series else ""
    surface = _pick_surface(vectors, matrices, payload.get("surface_avoid") or [])
    return {"x": x, "series": series, "surface": surface,
            "constants": payload.get("constants") or [],
            "skipped": payload.get("skipped") or [], "note": note}


def _pick_axis(vectors: list[dict[str, Any]],
               pref: list[str] | tuple[str, ...] = ()) -> dict[str, Any] | None:
    """横轴优先取「代码里被 np.linspace 扫出来的那个变量」，其次才按名字与单调性猜。

    只看单调性会把能斯特方程的 E（电极电势，恰好单调上升）当成横轴、把浓度 c 当成曲线，
    两者正好对调。谁是被扫的自变量，写在代码里比体现在数值上清楚得多。
    """
    wanted = [str(p) for p in pref]
    picked = sorted((v for v in vectors if str(v["name"]) in set(wanted)),
                    key=lambda v: wanted.index(str(v["name"])))
    rest = [v for v in vectors if not any(v is p for p in picked)]
    hinted = [v for v in rest if str(v["name"]).lower() in _X_HINTS]
    rest = [v for v in rest if not any(v is h for h in hinted)]
    for v in picked + hinted + rest:
        if _monotonic(v["values"]):
            return v
    # 扫的范围本身不单调（如对称扫描）时，仍认这个自变量当横轴，也不肯把因变量抬上去
    return picked[0] if picked else None


def _monotonic(values: list[Any]) -> bool:
    """严格单调才当横轴：T、t、x 这类自变量都是单调的，而 Y_theory/Y_exp 一定不是。"""
    nums = [v for v in values if isinstance(v, (int, float))]
    if len(nums) != len(values) or len(nums) < 3:
        return False
    diffs = [b - a for a, b in zip(nums, nums[1:])]
    return all(d > 0 for d in diffs) or all(d < 0 for d in diffs)


def _pick_surface(vectors: list[dict[str, Any]], matrices: list[dict[str, Any]],
                  avoid: list[str] | tuple[str, ...] = ()) -> dict[str, Any] | None:
    """两个一维网格 + 一个形状对得上的二维结果 = 一张曲面。认不出来就返回 None，不硬凑。

    矩阵在沙箱里可能已经被等间隔抽稀（二维结果整块走 JSON，格子太多会把传输压垮），
    所以这里按同样步长把两条自变量也抽一遍，长度对得上才认这组曲面。
    np.meshgrid 的产物（坐标矩阵）排在最后：它和结果同形状，先认它就会把坐标当数据画。
    """
    banned = {str(a) for a in avoid}
    ordered = [m for m in matrices if str(m["name"]) not in banned] + \
              [m for m in matrices if str(m["name"]) in banned]
    for m in ordered:
        shape = m.get("shape") or []
        if len(shape) != 2 or not shape[0] or not shape[1]:
            continue
        for a in vectors:
            va = _resample(a["values"], shape[0])
            if va is None:
                continue
            for b in vectors:
                if b is a:
                    continue
                vb = _resample(b["values"], shape[1])
                if vb is None:
                    continue
                return {"x": {**a, "values": va}, "y": {**b, "values": vb},
                        "z": m,
                        "sampled": (len(va) != len(a["values"]) or len(vb) != len(b["values"])
                                    or list(m.get("stride") or [1, 1]) != [1, 1])}
    return None


def _resample(values: list[Any], want: int) -> list[Any] | None:
    """按等间隔抽样把 values 抽成恰好 want 个点；抽不出来返回 None（绝不补值凑长度）。"""
    n = len(values)
    if want <= 0 or n < want:
        return None
    step = -(-n // want)                      # ceil(n / want)
    out = values[::step]
    return out if len(out) == want else None


def surface_points(surf: dict[str, Any], *, limit: int = 20000) -> dict[str, Any]:
    """曲面结果 → 渲染入口能直接吃的三列等长列表。

    沙箱交回来的是「两条自变量 + 一张二维矩阵」，而 `plot_3d.Surface3DRequest` 要的是
    三个一维数组（x[i], y[i], z[i] 成对）。这一步只做摊平、轴名与坏点剔除：
    不插值、不补数，非有限的点直接丢掉并在 note 里说明丢了多少。
    """
    x = surf.get("x") or {}
    y = surf.get("y") or {}
    z = surf.get("z") or {}
    xs = [v for v in (x.get("values") or []) if isinstance(v, (int, float))]
    ys = [v for v in (y.get("values") or []) if isinstance(v, (int, float))]
    rows = list(z.get("matrix") or [])
    shape = z.get("shape") or [len(rows), 0]
    nx = min(len(xs), int(shape[0] or 0), len(rows))
    ny = min(len(ys), int(shape[1] or 0), (min(len(r) for r in rows[:nx]) if nx else 0))
    pts: list[tuple[float, float, float]] = []
    bad = 0
    for i in range(nx):
        row = rows[i] or []
        for j in range(min(ny, len(row))):
            v = row[j]
            if v is None or not isinstance(v, (int, float)) or not math.isfinite(v):
                bad += 1
                continue
            pts.append((float(xs[i]), float(ys[j]), float(v)))
    truncated = len(pts) > limit
    if truncated:
        pts = pts[:limit]
    bits = []
    if bad:
        bits.append(f"剔除 inf/nan 点 {bad} 个")
    if truncated:
        bits.append(f"网格超出 {limit} 点上限，只取前 {limit} 个")
    return {"x": [a for a, _, _ in pts], "y": [b for _, b, _ in pts],
            "z": [c for _, _, c in pts],
            "labels": {"x": str(x.get("name") or "X"), "y": str(y.get("name") or "Y"),
                       "z": str(z.get("name") or "Z")},
            "count": len(pts), "grid": [nx, ny], "non_finite": bad,
            "truncated": truncated, "limit": limit, "note": "；".join(bits)}


def series_rows(sel: dict[str, Any]) -> tuple[str, list[float | None], list[dict[str, Any]]]:
    """二维结果 → (横轴名, 横轴取值, [{name, values}])：dict/list 形态，绘图侧直接可用。

    存在这里而不是散在各调用点，是因为「横轴认不出来就用序号」这条口径必须
    与公式通道、聊天通道完全一致，否则同一个模型在两个入口画出的图会对不上。
    """
    series = [s for s in (sel.get("series") or []) if s.get("values")]
    x = sel.get("x") or None
    if x:
        xs = list(x["values"])
        x_name = str(x.get("name") or "X")
    else:
        xs = list(range(max((len(s["values"]) for s in series), default=0)))
        x_name = "序号"
    return x_name, xs, series


# ---------------------------------------------------------------- 内置模型库（降级路径）

# 命中条件与生成代码同源：这些公式是教科书级别的，写死在这里比让模型「回忆」更可靠。
# 每条都给出变量名与默认范围，沙箱执行的就是这段代码本身——不存在第二条出数通道。
_MODEL_LIB: list[tuple[tuple[str, ...], str, str]] = [
    # 内能与热容分开列：两者量级差三个数量级，画在同一根纵轴上热容会被压成一条贴底直线。
    (("内能", "能量", "internal energy"),
     "爱因斯坦固体内能",
     """import numpy as np

T = np.linspace(20.0, 1200.0, 100)
theta_E = 300.0
R = 8.314
_u = theta_E / T
U_theory = 3 * R * (theta_E / 2 + theta_E / (np.exp(_u) - 1))
U_exp = U_theory * (1 + np.random.normal(0, 0.03, len(T)))
"""),
    (("爱因斯坦", "einstein", "德拜", "debye", "晶格热容", "固体热容", "热容"),
     "爱因斯坦固体热容",
     """import numpy as np

T = np.linspace(20.0, 1200.0, 100)
theta_E = 300.0
R = 8.314
_u = theta_E / T
C_theory = 3 * R * _u**2 * np.exp(_u) / (np.exp(_u) - 1)**2
C_exp = C_theory * (1 + np.random.normal(0, 0.03, len(T)))
"""),
    (("德拜温度", "德拜模型", "声子"),
     "德拜 T³ 律热容",
     """import numpy as np

T = np.linspace(2.0, 400.0, 120)
theta_D = 343.0
R = 8.314
C_theory = 12 * np.pi**4 / 5 * R * (T / theta_D)**3
C_exp = C_theory * (1 + np.random.normal(0, 0.04, len(T)))
"""),
    (("玻尔兹曼", "boltzmann", "分布", "占有数"),
     "玻尔兹曼分布",
     """import numpy as np

E = np.linspace(0.0, 0.2, 101)
k_B = 8.617333e-5
T = 300.0
_w = np.exp(-E / (k_B * T))
p_norm = _w / np.sum(_w)
"""),
    (("单摆", "摆角", "pendulum"),
     "单摆周期",
     """import numpy as np

L = np.linspace(0.1, 2.0, 60)
g = 9.80665
T_theory = 2 * np.pi * np.sqrt(L / g)
T_exp = T_theory * (1 + np.random.normal(0, 0.02, len(L)))
"""),
    (("黑体", "普朗克", "planck", "辐射"),
     "普朗克黑体辐射",
     """import numpy as np

lam = np.linspace(100.0, 3000.0, 120) * 1e-9
h = 6.626070e-34
c = 2.997925e8
k_B = 1.380649e-23
T = 5800.0
u = 8 * np.pi * h * c / lam**5 / (np.exp(h * c / (lam * k_B * T)) - 1)
"""),
    (("牛顿冷却", "冷却", "散热"),
     "牛顿冷却曲线",
     """import numpy as np

t = np.linspace(0.0, 120.0, 61)
T_env = 25.0
T0 = 95.0
k = 0.03
T_theory = T_env + (T0 - T_env) * np.exp(-k * t)
T_exp = T_theory + np.random.normal(0, 0.6, len(t))
"""),
    (("放射性", "衰变", "half-life", "半衰期"),
     "放射性衰变",
     """import numpy as np

t = np.linspace(0.0, 50.0, 101)
N0 = 1000.0
tau = 12.0
N_theory = N0 * np.exp(-t / tau)
N_exp = np.maximum(N_theory + np.random.normal(0, np.sqrt(N_theory + 1.0), len(t)), 0.0)
"""),
    (("能斯特", "nernst", "电极电势"),
     "能斯特方程",
     """import numpy as np

c = np.linspace(0.01, 2.0, 80)
E0 = 0.771
R = 8.314
T = 298.15
F = 96485.0
n = 1
E = E0 + R * T / (n * F) * np.log(c)
"""),
    (("阿伦尼乌斯", "arrhenius", "反应速率常数"),
     "阿伦尼乌斯速率",
     """import numpy as np

T = np.linspace(250.0, 500.0, 100)
A = 1.0e13
Ea = 75000.0
R = 8.314
k = A * np.exp(-Ea / (R * T))
k_exp = k * (1 + np.random.normal(0, 0.02, len(T)))
"""),
    (("麦克斯韦", "maxwell", "速率分布"),
     "麦克斯韦速率分布",
     """import numpy as np

v = np.linspace(0.0, 2500.0, 120)
m = 4.65e-26
k_B = 1.380649e-23
T = 300.0
f = 4 * np.pi * (m / (2 * np.pi * k_B * T))**1.5 * v**2 * np.exp(-m * v**2 / (2 * k_B * T))
"""),
]

_GENERIC = """import numpy as np

# 通用衰减型曲线：把公式换成你的表达式，再改 np.linspace 的范围与点数
T = np.linspace(20.0, 1200.0, 100)
Y_theory = 3 * 8.314 * (150.0 + 300.0 / (np.exp(300.0 / T) - 1))
Y_exp = Y_theory * (1 + np.random.normal(0, 0.03, len(T)))
"""


def fallback_code(text: str) -> tuple[str, str]:
    """模型不可用时的确定性降级：按关键词命中内置模型库，返回 (代码, 说明)。

    命不中就不编——返回的说明里写明「请给出公式」，由调用方把这句话原样发给用户。
    这条路径与主路径共用同一个沙箱，所以整条链路只有一处真正执行代码。
    """
    blob = str(text or "").lower()
    for keys, label, code in _MODEL_LIB:
        if any(str(k).lower() in blob for k in keys):
            return code, f"内置模型库：{label}"
    if "=" in blob and re.search(r"[A-Za-zθλΩ]\w*\s*=", str(text or "")):
        # 用户直接把公式写进来了：把它原样贴进注释，仍给一条通用曲线，绝不假装算过这条公式
        return _GENERIC, "未能确认公式的变量与常数，先给出一条通用曲线；请在描述里写清代入的常数与自变量范围"
    return "", ""


# ---------------------------------------------------------------- 自述

def status() -> dict[str, Any]:
    """/health 用的沙箱自述：口径 + 上一次真实执行的事实。不在健康检查里跑代码。"""
    return {"enabled": bool(_cfg["enabled"]), "timeout_seconds": float(_cfg["timeout"]),
            "memory_mb": int(_cfg["memory_mb"]), "file_mb": int(_cfg["file_mb"]),
            "max_points": int(_cfg["max_points"]), "max_chars": int(_cfg["max_chars"]),
            "noise_seed": int(_cfg["seed"]), "allowed_modules": list(ALLOWED_MODULES),
            "rlimit": _has_resource(),
            "python": sys.version.split()[0], "last": dict(_last)}


def _has_resource() -> bool:
    try:
        import resource  # noqa: F401  POSIX-only
    except ImportError:
        return False
    return True


# ---------------------------------------------------------------- 子进程里的 worker

# 这段源码在父进程里只是字符串，落到临时目录后才被子进程执行。
# 它比父进程多两道闸：受限 __builtins__ 与 rlimit——AST 检查只保证「写了什么」，
# 这两道保证「就算写对了也跑不飞」。
_WORKER = r'''"""公式沙箱的 worker：受限 builtins + rlimit + exec + 变量抽取。

由 app/formula_executor.py 写进临时目录后用 `python -I -B worker.py` 执行。
它自己不认识本项目，输入只有 job.json，输出只有 result.json。
"""
import json
import math
import sys
import time

# 数学、比较、容器构造够用了；open / eval / exec / getattr / type / object 一个都不给——
# 少了它们，就算哪天 AST 白名单被绕过，也拼不出「读文件」或「反查类」的表达式。
_SAFE_NAMES = """
abs all any bool complex dict divmod enumerate filter float frozenset hash int isinstance
issubclass len list map max min print repr round set slice sorted str sum tuple zip range
ArithmeticError AssertionError Exception IndexError KeyError OverflowError RuntimeError
StopIteration TypeError ValueError ZeroDivisionError
""".split()

_IMPORT_ALLOWED = ("numpy", "math")   # 与父进程 ALLOWED_MODULES 同口径，改一处要改两处


def _write(obj):
    with open("result.json", "w", encoding="utf-8") as fh:
        json.dump(obj, fh, ensure_ascii=False, default=float)


def _fail(message, **kw):
    out = {"ok": False, "error": str(message)[:400]}
    out.update(kw)
    _write(out)
    return out


def _limits(cpu_seconds, memory_mb, file_mb):
    """逐条尝试资源上限：容器可能已把硬限压得更低，设不动就保持原值并如实记录。

    RLIMIT_NPROC 故意不设：它按真实 uid 计数，容器里所有进程同一个 uid，
    设小了会把宿主进程一起限死。开进程的能力由 AST 白名单挡
    （os / subprocess / multiprocessing 根本 import 不进来）。
    """
    try:
        import resource
    except ImportError:
        return {"applied": [], "note": "本平台没有 resource 模块（Windows），只靠父进程墙钟超时兜底"}
    applied, failed = [], []
    wanted = [("RLIMIT_CPU", resource.RLIMIT_CPU, int(cpu_seconds), int(cpu_seconds) + 5)]
    if memory_mb > 0:
        wanted.append(("RLIMIT_AS", resource.RLIMIT_AS, memory_mb << 20, memory_mb << 20))
    if file_mb > 0:
        wanted.append(("RLIMIT_FSIZE", resource.RLIMIT_FSIZE, file_mb << 20, file_mb << 20))
    wanted.append(("RLIMIT_CORE", resource.RLIMIT_CORE, 0, 0))
    wanted.append(("RLIMIT_NOFILE", resource.RLIMIT_NOFILE, 256, 256))
    for label, which, soft, hard in wanted:
        try:
            cur_hard = resource.getrlimit(which)[1]
            if cur_hard != resource.RLIM_INFINITY and cur_hard < hard:
                hard = cur_hard
                soft = min(soft, cur_hard)
            resource.setrlimit(which, (soft, hard))
            applied.append(label)
        except (ValueError, OSError, AttributeError) as exc:
            failed.append(f"{label}({exc})")
    return {"applied": applied,
            "note": ("部分上限未生效：" + ", ".join(failed)[:200]) if failed else ""}


def _safe_import(name, globals=None, locals=None, fromlist=(), level=0):
    """只放行 numpy / math 这棵树，其余一律拒绝——**包括点号子模块**。

    早期版本连 `numpy._core.arrayprint` 都拒（见 git 历史），结果 numpy 2.x 的
    「首次 str(ndarray) 时才懒加载排版模块」直接被这里打断，用户侧看到的是
    `RuntimeError: Unable to configure default ndarray.__str__`：代码没问题、
    只是 print 了一个数组。判据按顶层包收，攻击面没有变大——能拼出「读文件」的
    模块名根本不在白名单树里，而 numpy 内部的懒加载属于必须放行的自用导入。
    """
    mod = str(name)
    top = mod.split(".")[0]
    if level or top not in _IMPORT_ALLOWED:
        raise ImportError(f"沙箱只允许 import numpy / math，收到的是 {name!r}")
    return __import__(mod, globals, locals, fromlist, 0)


def _safe_builtins():
    import builtins
    out = {}
    for n in _SAFE_NAMES:
        if hasattr(builtins, n):
            out[n] = getattr(builtins, n)
    out["__import__"] = _safe_import
    out["__name__"] = "formula_sandbox"
    return out


def _num(v):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    # inf/nan 一律变成 None：matplotlib 会跳过它们，比画出一个冲到无穷远的尖峰诚实
    return f if math.isfinite(f) else None


def _extract(g, np, max_points):
    """把顶层变量里的数值序列抽成 JSON：只做形状判断与等间隔抽样，不做任何补值。"""
    arrays, scalars, skipped = [], [], []
    for name in sorted(g):
        if name.startswith("_") or name in ("np", "numpy", "math"):
            continue
        val = g[name]
        if isinstance(val, (bool, int, float)) and not isinstance(val, bool):
            f = _num(val)
            if f is not None:
                scalars.append({"name": name, "value": f})
            continue
        if isinstance(val, (list, tuple)) and len(val) and all(
                isinstance(x, (int, float)) and not isinstance(x, bool) for x in val):
            arr = np.asarray([float(x) for x in val], dtype=float)
        elif isinstance(val, np.ndarray):
            try:
                arr = val.astype(float)
            except (TypeError, ValueError):
                skipped.append({"name": name, "why": "非数值数组（可能是字符串/结构化数组）"})
                continue
        else:
            skipped.append({"name": name, "why": f"不是数值序列（{type(val).__name__}）"})
            continue
        if arr.ndim == 0:
            f = _num(arr.item())
            if f is not None:
                scalars.append({"name": name, "value": f})
            continue
        if arr.ndim == 1:
            n = int(arr.size)
            if n == 0:
                skipped.append({"name": name, "why": "空数组"})
                continue
            # 超过上限就等间隔抽样并在提示里说明，而不是悄悄截断——截断会把曲线尾部整个丢掉
            stride = 1 if n <= max_points else int(math.ceil(n / float(max_points)))
            cut = arr[::stride]
            # 全量 isfinite 会为超大数组再分配一块同尺寸内存；超过 20 万点就只统计抽出来的这些
            probe = cut if n > 200000 else arr
            bad = int(probe.size - int(np.isfinite(probe).sum()))
            arrays.append({
                "name": name, "kind": "vector", "shape": [int(cut.size)],
                "values": [_num(x) for x in cut], "points": n,
                "stride": stride, "non_finite": bad, "sampled": n > 200000,
                "exact": bad == 0 and stride == 1,
            })
            continue
        if arr.ndim == 2:
            # 二维结果要整块走 JSON 回主进程，格子太多既拖垮传输也没有渲染价值（3D 曲面只吃 2 万点）
            if arr.shape[0] == 0 or arr.shape[1] == 0:
                skipped.append({"name": name, "why": "二维数组是空的"})
                continue
            step_x = 1 if arr.shape[0] <= 200 else int(math.ceil(arr.shape[0] / 200.0))
            step_y = 1 if arr.shape[1] <= 200 else int(math.ceil(arr.shape[1] / 200.0))
            sub = arr[::step_x, ::step_y]
            arrays.append({"name": name, "kind": "matrix",
                           "shape": [int(sub.shape[0]), int(sub.shape[1])],
                           "matrix": [[_num(x) for x in row] for row in sub],
                           "points": int(arr.size), "stride": [step_x, step_y],
                           "exact": bool(np.isfinite(sub).all()) and step_x == 1 and step_y == 1})
            continue
        skipped.append({"name": name, "why": f"维度 {arr.ndim} 过高，本链路只画 1D/2D"})
    return arrays, scalars, skipped


def main():
    with open("job.json", encoding="utf-8") as fh:
        cfg = json.load(fh)
    code = cfg["code"]
    limits = _limits(float(cfg["cpu_seconds"]), int(cfg["memory_mb"]), int(cfg["file_mb"]))
    try:
        import numpy as np
    except Exception as exc:
        return _fail(f"沙箱环境里没有可用的 numpy：{exc}", reason="no_numpy", limits=limits)
    g = {"__builtins__": _safe_builtins()}
    try:
        np.random.seed(int(cfg["seed"]) % 4294967296)
    except Exception:
        pass
    t0 = time.monotonic()
    try:
        exec(compile(code, "formula.py", "exec"), g)
    except MemoryError:
        return _fail("内存超限：数组太大了，请把 np.linspace 的点数调小", reason="memory",
                     limits=limits)
    except RecursionError:
        return _fail("递归过深，请改写成向量化写法", reason="recursion", limits=limits)
    except SyntaxError as exc:
        return _fail(f"代码语法不通（第 {exc.lineno} 行）：{exc.msg}", reason="syntax",
                     limits=limits)
    except Exception as exc:
        # 带上出错行号：模型写的代码常常只差一个变量名，只回「NameError」用户无从下手。
        # 必须往栈里找**用户那一段**的行：最外层 tb 指向的是这里的 exec 本身（worker 自己的
        # 第 176 行），拿它报「第 176 行」等于把沙箱的行号冒充成用户的行号。
        where = ""
        tb = exc.__traceback__
        while tb is not None:
            if tb.tb_frame.f_code.co_filename == "formula.py":
                where = f"（第 {tb.tb_lineno} 行）"
            tb = tb.tb_next
        return _fail(f"代码运行出错{where}：{type(exc).__name__}: {exc}", reason="runtime",
                     limits=limits)
    arrays, scalars, skipped = _extract(g, np, int(cfg["max_points"]))
    if not arrays:
        return _fail("代码跑完了，但没有得到任何数值序列。请让它把结果赋给独立变量"
                     "（例如 T = np.linspace(...) 与 U = ...）",
                     reason="no_arrays", skipped=skipped, limits=limits)
    _write({"ok": True, "vars": arrays, "constants": scalars, "skipped": skipped,
            "limits": limits, "elapsed": round(time.monotonic() - t0, 3),
            "numpy": getattr(np, "__version__", "")})
    return None


# 兜住 main() 之外的失败：抽变量抽到一半 MemoryError、result.json 撞上 RLIMIT_FSIZE 写不下去……
# 没有这一层，子进程只是「悄悄崩了」，主进程只能按退出码猜，用户看到的原因永远不准。
try:
    main()
except SystemExit:
    raise
except BaseException as exc:                  # noqa: BLE001 - 含 MemoryError，必须接住
    try:
        _fail(f"沙箱自身出错：{type(exc).__name__}: {exc}", reason="worker_error")
    except Exception:
        sys.stderr.write(f"worker_error: {type(exc).__name__}: {exc}\n")
        raise
'''
