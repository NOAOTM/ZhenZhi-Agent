"""PyVista / VTK 无头渲染的兼容层：探测、诊断、安全截图、受控降级决策。

为什么要单独一层：无头渲染的失败原因几乎从不写在错误信息里——`DISPLAY` 缺、llvmpipe
没装、VTK 与 PyVista 版本错位、数据本身是空网格，最后都可能表现为同一句
"screenshot returned None"。这一层把「先探测再动手」固化成函数，并且要求：

1. 任何版本变更都留痕（`CompatibilityLog`），禁止静默降级；
2. 不依赖 `ren_win` 这类 PyVista 内部属性，只走公开 API 与 VTK 官方管线；
3. 探测失败返回空值而不是抛异常——诊断代码自己崩掉是最糟的结局。
"""
from __future__ import annotations

import logging
import os
import platform
import shutil
import subprocess
import sys
import warnings
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Iterator

logger = logging.getLogger("pvkit.compat")

# 任务书 §版本兼容与降级约束 步骤 B 要求的六类错误，顺序即判定优先级。
ERROR_TYPES: tuple[str, ...] = ("display", "opengl", "vtk_api", "pyvista_api", "dependency", "data")
ACTIONS: tuple[str, ...] = ("none", "upgrade_pyvista", "pin_vtk_9_3", "legacy_combo", "manual_review")
RISK_LEVELS: tuple[str, ...] = ("none", "low", "medium", "high")

# PyVista 官方推荐区间：0.45+ 修掉了 VTK 9.3/9.4 上的一批 screenshot 行为差异。
MIN_PYVISTA = (0, 45)
PREFERRED_VTK = (9, 3)
MAX_PREFERRED_VTK = (9, 4)


def parse_version_tuple(version: str | None) -> tuple[int, ...]:
    """把 "9.4.1" / "0.45.0.post0" / "v8.2" 这类版本串切成可比较的整数元组。

    非数字段（post/rc/dev）直接丢掉：降级判定只关心主次版本，比较后缀反而会误判。
    空值返回空元组，方便调用方用 `>= MIN_PYVISTA` 直接比而不必先判空。
    """
    parts: list[int] = []
    for chunk in str(version or "").replace("_", ".").replace("-", ".").split("."):
        digits = ""
        for ch in chunk:
            if ch.isdigit():
                digits += ch
            else:
                break
        if digits:
            parts.append(int(digits))
    return tuple(parts)


def _dist_version(name: str) -> str:
    """从包元数据读版本；包没装或元数据损坏时返回空串。"""
    try:
        from importlib.metadata import version

        return str(version(name))
    except Exception:                                     # PackageNotFoundError / 残缺 egg-info
        return ""


def _runtime_vtk_version() -> str:
    """真正载入内存的 VTK 版本，而不是 pip 认为装了哪个。

    Windows 上 `vtk.dll` 与 wheel 元数据可能来自两套安装；只读 metadata 会把
    「装了 9.4、实际加载 9.3」这种情况完全藏掉，而 screenshot 的行为差异恰恰在这上面。
    """
    for importer in ("vtkmodules.vtkCommonCore", "vtk"):
        try:
            mod = __import__(importer, fromlist=["vtkVersion"])
            return str(mod.vtkVersion.GetVTKVersion())
        except Exception:
            continue
    return ""


def get_versions() -> dict[str, Any]:
    """返回当前环境的版本快照，全部字段可 JSON 序列化。

    `vtk` 给包版本、`vtk_runtime` 给运行时版本，两者不一致时 `vtk_mismatch` 为 True，
    这条信息比版本本身更有诊断价值（多套 VTK 混装的典型症状）。
    """
    pv_pkg = _dist_version("pyvista") or (getattr(_import_or_none("pyvista"), "__version__", "") or "")
    vtk_pkg = _dist_version("vtk") or _dist_version("vtk-base")
    vtk_rt = _runtime_vtk_version() if vtk_pkg or _import_or_none("vtkmodules") else ""
    caps: dict[str, bool] = {}
    pv = _import_or_none("pyvista")
    if pv is not None:
        plotter = getattr(pv, "Plotter", None)
        caps = {
            "has_plotter": plotter is not None,
            "has_off_screen_kwarg": _accepts_kwarg(plotter, "off_screen"),
            "has_window_size_kwarg": _accepts_kwarg(plotter, "window_size"),
            "has_screenshot": bool(plotter and hasattr(plotter, "screenshot")),
            "has_render_window": bool(plotter and hasattr(plotter, "render_window")),
            "has_camera_position": bool(plotter and hasattr(plotter, "camera_position")),
            "has_read": hasattr(pv, "read"),
        }
    return {
        "python": platform.python_version(),
        "python_tuple": list(sys.version_info[:3]),
        "implementation": platform.python_implementation(),
        "pyvista": pv_pkg,
        "vtk": vtk_pkg,
        "vtk_runtime": vtk_rt,
        "vtk_mismatch": bool(vtk_pkg and vtk_rt and _version_major(vtk_pkg) != _version_major(vtk_rt)),
        "numpy": _dist_version("numpy"),
        "pillow": _dist_version("pillow"),
        "scooby": _dist_version("scooby"),
        "meshio": _dist_version("meshio"),
        "capabilities": caps,
    }


def _version_major(v: str) -> tuple[int, ...]:
    return parse_version_tuple(v)[:2]


def _import_or_none(name: str) -> Any:
    """能 import 就返回模块，不能就返回 None——探测路径上绝不允许抛。"""
    try:
        return __import__(name)
    except Exception:
        return None


def _accepts_kwarg(cls: Any, kw: str) -> bool:
    """判断 `Plotter.__init__` 是否接受某关键字（老版本没有 `window_size`）。"""
    if cls is None:
        return False
    try:
        import inspect

        sig = inspect.signature(cls.__init__)
    except (TypeError, ValueError):                        # C 实现/无签名
        return False
    p = sig.parameters.get(kw)
    if p is not None:
        return True
    return any(x.kind == inspect.Parameter.VAR_KEYWORD for x in sig.parameters.values())


def diagnose_headless() -> dict[str, Any]:
    """无头环境体检：显示变量、Xvfb、OpenGL 渲染器、以及该怎么修的具体命令。

    只读不写：本函数绝不尝试启动 Xvfb 或装包，修复命令交给调用方打印（任务书
    §依赖配置约束 3：`ALLOW_SYSTEM_INSTALL=false` 时只输出命令）。
    """
    env = {k: os.environ.get(k, "") for k in
           ("DISPLAY", "PYVISTA_OFF_SCREEN", "PV_OFFSCREEN", "QT_QPA_PLATFORM", "LIBGL_ALWAYS_SOFTWARE")}
    system = platform.system().lower()
    is_linux = system == "linux"
    diag: dict[str, Any] = {
        "system": system,
        "is_linux": is_linux,
        "display": env["DISPLAY"],
        "pyvista_off_screen": env["PYVISTA_OFF_SCREEN"],
        "pv_offscreen": env["PV_OFFSCREEN"],
        "qt_qpa_platform": env["QT_QPA_PLATFORM"],
        "libgl_always_software": env["LIBGL_ALWAYS_SOFTWARE"],
        "xvfb_available": bool(shutil.which("Xvfb")),
        "xvfb_run_available": bool(shutil.which("xvfb-run")),
        "glxinfo_available": bool(shutil.which("glxinfo")),
        "glxinfo_summary": "",
        "off_screen_flag": "",
        "needs_display": False,
        "fix_commands": [],
        "notes": [],
    }
    pv = _import_or_none("pyvista")
    if pv is not None:
        diag["off_screen_flag"] = str(bool(getattr(pv, "OFF_SCREEN", False)))
        try:
            diag["render_window_type"] = type(pv.Plotter(off_screen=True).render_window).__name__
        except Exception as exc:                          # 建不出来本身就是最有用的一条信息
            diag["render_window_type"] = ""
            diag["notes"].append(f"离屏 Plotter 创建失败：{type(exc).__name__}: {exc}")
    if diag["glxinfo_available"]:
        diag["glxinfo_summary"] = _glxinfo_renderer()
    if is_linux and not env["DISPLAY"]:
        diag["needs_display"] = True
        diag["fix_commands"] += [
            "xvfb-run -a python src/render_report.py --data data/input.vtk",
            "Xvfb :99 -screen 0 1600x1200x24 &",
            "export DISPLAY=:99",
            "apt-get update && apt-get install -y mesa-utils libgl1-mesa-glx xvfb",
        ]
        if not diag["xvfb_available"] and not diag["xvfb_run_available"]:
            diag["notes"].append("本机没有 Xvfb：离屏渲染只能靠 VTK 的 headless 实现，失败时需先装 xvfb。")
    elif is_linux:
        diag["notes"].append(f"DISPLAY={env['DISPLAY']} 已设置；仍建议显式 off_screen=True，别把自动检测当依赖。")
    else:
        diag["notes"].append(f"{system} 桌面环境不需要 Xvfb，但 CI 里的 headless runner 需要 xvfb（Linux 容器）。")
    return diag


def _glxinfo_renderer() -> str:
    """取 `glxinfo -B` 里的 OpenGL renderer 一行；没有 glxinfo 或超时都返回空串。"""
    try:
        out = subprocess.run(["glxinfo", "-B"], capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.SubprocessError) as exc:
        logger.debug("glxinfo 执行失败：%s", exc)
        return ""
    for line in (out.stdout or "").splitlines():
        if "OpenGL renderer string" in line or "OpenGL vendor string" in line:
            return line.strip()
    return (out.stdout or "").strip()[:160]


@contextmanager
def warning_recorder(sink: list[str]) -> Iterator[list[warnings.WarningMessage]]:
    """把 Python 层警告收进 sink，特别是 `PyVistaDeprecationWarning`。

    任务书禁止「隐藏 PyVistaDeprecationWarning」：`simplefilter("always")` 而不是
    `ignore`，且即便调用方不检查 sink 也不会丢日志（同时落 logging）。
    """
    with warnings.catch_warnings(record=True) as buf:
        warnings.simplefilter("always")
        try:
            yield buf
        finally:
            for w in buf:
                sink.append(f"{w.category.__name__}: {w.message}")
            if buf:
                logger.warning("渲染期间捕获 %d 条警告：%s", len(buf), "; ".join(sink[-len(buf):]))


def set_off_screen(flag: bool = True) -> bool:
    """显式打开/关闭 PyVista 的全局离屏开关，必须在创建 Plotter 之前调用。"""
    os.environ["PYVISTA_OFF_SCREEN"] = "true" if flag else "false"
    pv = _import_or_none("pyvista")
    if pv is None:
        return False
    try:
        pv.OFF_SCREEN = bool(flag)
    except Exception as exc:                              # 极老版本只认环境变量
        logger.warning("pyvista.OFF_SCREEN 设置失败，仅保留环境变量： %s", exc)
        return False
    return True


def safe_off_screen_plot(mesh: Any, **kwargs: Any) -> Any:
    """按「新 API → 老 API」的顺序建一个离屏 Plotter，返回给调用方（调用方负责 close）。

    kwargs 里能识别的 PyVista 参数原样透传；某个关键字不被支持时，只把它单独摘掉重试，
    而不是整包丢掉——静默丢参数会让「配色没生效」这种问题查半天。
    """
    pv = _import_or_none("pyvista")
    if pv is None:
        raise RuntimeError("当前环境没有 pyvista，无法创建离屏 Plotter（见 env/requirements.txt）")
    set_off_screen(True)
    kwargs.pop("compat_log", None)
    accepted = dict(kwargs)
    plotter_cls = pv.Plotter
    last_exc: Exception | None = None
    for _ in range(len(kwargs) + 1):                      # 每轮最多摘掉一个不支持的关键字
        try:
            if _accepts_kwarg(plotter_cls, "off_screen"):
                p = plotter_cls(off_screen=True, **accepted)
            else:                                         # 老版本：只能靠全局开关
                p = plotter_cls(**{k: v for k, v in accepted.items() if k != "window_size"})
            return p
        except TypeError as exc:
            last_exc = exc
            dropped = _missing_kwarg(str(exc))
            if not dropped or dropped not in accepted:
                break
            logger.warning("Plotter 不支持参数 %s，已摘除后重试（原因：%s）", dropped, exc)
            accepted.pop(dropped)
        except Exception:
            raise
    raise RuntimeError(f"离屏 Plotter 创建失败：{type(last_exc).__name__}: {last_exc}") from last_exc


def _missing_kwarg(text: str) -> str:
    """从 "Plotter.__init__() got an unexpected keyword argument 'foo'" 里抠出 foo。"""
    marker = "keyword argument"
    if marker not in text:
        return ""
    tail = text.split(marker, 1)[1]
    for q in ("'", '"'):
        if q in tail:
            return tail.split(q)[1]
    return ""


def safe_screenshot(plotter: Any, path: str | os.PathLike[str]) -> bool:
    """保存渲染结果，返回是否真的落盘——两条路都走不通才返回 False，绝不抛到调用方。

    顺序：PyVista 的 `screenshot()` → VTK 官方 `vtkWindowToImageFilter` + `vtkPNGWriter`。
    第二条路用 `plotter.render_window`（公开属性），不碰 `ren_win` 这种内部实现。
    """
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    try:
        out.unlink(missing_ok=True)
    except OSError:
        pass

    try:
        plotter.screenshot(str(out), return_img=False)
        if out.is_file() and out.stat().st_size > 0:
            return True
        logger.warning("screenshot 调用成功但文件为空：%s，转 VTK 原生管线重试", out)
    except TypeError:
        # 老版本 screenshot 没有 return_img 参数
        try:
            plotter.screenshot(str(out))
            if out.is_file() and out.stat().st_size > 0:
                return True
        except Exception as exc:
            logger.warning("screenshot(path) 失败：%s: %s", type(exc).__name__, exc)
    except Exception as exc:
        logger.warning("screenshot 失败：%s: %s", type(exc).__name__, exc)

    return _vtk_native_screenshot(plotter, out)


def _vtk_native_screenshot(plotter: Any, out: Path) -> bool:
    """用 VTK 自己的窗口取图管线兜底。"""
    try:
        from vtkmodules.vtkRenderingCore import vtkWindowToImageFilter
    except Exception:
        try:
            from vtk import vtkWindowToImageFilter        # vtk 8.x 的顶层布局
        except Exception as exc:
            logger.error("没有 vtkWindowToImageFilter，无法兜底取图：%s", exc)
            return False
    try:
        render = getattr(plotter, "render", None)
        if callable(render):
            render()                                       # 没渲染过的窗口取到的是全黑
        win = getattr(plotter, "render_window", None)
        if win is None:
            logger.error("Plotter 未暴露 render_window 公开属性，放弃内部属性兜底")
            return False
        w2i = vtkWindowToImageFilter()
        w2i.SetInput(win)
        w2i.ReadFrontBufferOff()                           # 离屏渲染必须读后台缓冲，否则拿到空白
        w2i.Update()
        writer = _image_writer(out)
        if writer is None:
            logger.error("不支持的图片格式后缀：%s", out.suffix)
            return False
        writer.SetInputConnection(w2i.GetOutputPort())
        writer.SetFileName(str(out))
        writer.Write()
        return out.is_file() and out.stat().st_size > 0
    except Exception as exc:
        logger.error("VTK 原生取图失败：%s: %s", type(exc).__name__, exc)
        return False


def _image_writer(out: Path) -> Any:
    """按后缀挑 VTK writer；png/jpg/bmp/tiff 之外一律不猜。"""
    suffix = out.suffix.lower()
    names = {".png": "vtkPNGWriter", ".jpg": "vtkJPEGWriter", ".jpeg": "vtkJPEGWriter",
             ".bmp": "vtkBMPWriter", ".tif": "vtkTIFFWriter", ".tiff": "vtkTIFFWriter"}
    cls_name = names.get(suffix)
    if not cls_name:
        return None
    for pkg in ("vtkmodules.vtkIoImage", "vtk"):
        try:
            mod = __import__(pkg, fromlist=[cls_name])
            return getattr(mod, cls_name)()
        except Exception:
            continue
    return None


def close_quietly(plotter: Any) -> None:
    """关闭 Plotter 并释放渲染窗口；关不掉只记日志，不能盖掉真正的渲染结论。"""
    if plotter is None:
        return
    try:
        plotter.close()
    except Exception as exc:
        logger.warning("Plotter.close() 失败：%s: %s", type(exc).__name__, exc)


@dataclass
class CompatibilityLog:
    """每一次版本/策略变更都写一行，报告 §6 的表就是它 `to_markdown_table()` 的结果。"""

    events: list[dict[str, str]] = field(default_factory=list)

    def add_event(self, old: str, new: str, reason: str, result: str,
                  *, step: str = "", error_type: str = "") -> None:
        """记录一条变更。时间是本地时区的 ISO 串，便于和 render.log 对齐。"""
        self.events.append({
            "time": datetime.now().astimezone().isoformat(timespec="seconds"),
            "step": str(step),
            "old": str(old),
            "new": str(new),
            "reason": str(reason),
            "result": str(result),
            "error_type": str(error_type),
        })

    def to_rows(self) -> list[list[str]]:
        """表格行（含表头），给 Markdown 和终端打印共用。"""
        head = ["时间", "步骤", "旧版本/旧策略", "新版本/新策略", "原因", "结果", "错误分类"]
        rows = [head]
        for e in self.events:
            rows.append([e["time"], e["step"] or "—", e["old"] or "—", e["new"] or "—",
                         e["reason"], e["result"], e["error_type"] or "—"])
        return rows

    def to_markdown_table(self) -> str:
        """没有事件也要输出表头 + 一行说明：章节不能因为「一切正常」而缺一块。

        分隔行 `| --- |` 必须有：少了它 Markdown 不认这是表格，§6 会退化成一行竖线文本。
        """
        rows = self.to_rows()
        if len(rows) == 1:
            rows.append(["—", "—", "—", "—", "未发生任何版本或策略变更", "无需回滚", "—"])
        lines = ["| " + " | ".join(_cell(c) for c in rows[0]) + " |",
                 "| " + " | ".join(["---"] * len(rows[0])) + " |"]
        lines += ["| " + " | ".join(_cell(c) for c in r) + " |" for r in rows[1:]]
        return "\n".join(lines)

    def to_json(self) -> list[dict[str, str]]:
        """JSON 友好的副本（写进 env.json 用）。"""
        return [dict(e) for e in self.events]


def _cell(v: Any) -> str:
    """Markdown 单元格里不能出现裸竖线和裸换行。"""
    return str(v).replace("|", "\\|").replace("\n", " ").strip() or "—"


def classify_error(exc_or_text: BaseException | str) -> str:
    """把异常归进任务书要求的六类；认不出来归到 dependency（最保守，动作最轻）。

    顺序很关键：`ModuleNotFoundError: No module named 'vtkmodules'` 既含 vtk 又含 import，
    按 §失败处理 2 它属于 VTK API 问题，所以 vtk 相关判定必须排在通用 import 判定之前。
    """
    text = str(exc_or_text).lower()
    name = type(exc_or_text).__name__.lower() if not isinstance(exc_or_text, str) else ""
    table: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("display", ("no display name", "cannot open display", "couldn't connect to display",
                     "display :0", "x server", "no current context", "wgl", "null renderer")),
        ("opengl", ("opengl", "glx", "libgl", "egl", "llvmpipe", "mesa", "shader", "gpu")),
        ("data", ("no such file", "filenotfounderror", "is a directory", "not a vtk",
                  "reader", "empty mesh", "no points", "cannot open file", "unsupported file")),
        ("vtk_api", ("vtkmodules", "vtkversion", "ren_win", "renderwindow", "vtkpngwriter",
                     "vtkobject", "vtkRenderWindowInteractor")),
        ("pyvista_api", ("plotter", "pyvista", "add_mesh", "screenshot", "off_screen", "camera_position")),
        ("dependency", ("importerror", "modulenotfounderror", "dll load failed",
                        "cannot import name", "numpy", "pillow", "version mismatch",
                        "incompatible")),
    )
    if name in ("filenotfounderror", "notadirectoryerror", "isadirectoryerror"):
        return "data"
    if name in ("importerror", "modulenotfounderror") and "vtk" in text:
        return "vtk_api"
    for kind, tokens in table:
        if any(t in text for t in tokens):
            return kind
    return "dependency" if (name or text) else "display"


def decide_downgrade(error_type: str, versions: dict[str, Any], allow_downgrade: bool) -> dict[str, Any]:
    """按决策树给出「下一步做什么」，只给命令，不改文件、不装包。

    返回字段固定为 `action` / `reason` / `commands` / `risk_level`。核心红线：
    `allow_downgrade=False` 时，任何会动版本的建议一律降级成 `manual_review`——
    降级必须由人决定并留日志，不能由脚本顺手做掉。
    """
    if error_type not in ERROR_TYPES:
        error_type = "dependency"
    pv = parse_version_tuple(versions.get("pyvista", ""))
    vtk = parse_version_tuple(versions.get("vtk_runtime") or versions.get("vtk", ""))
    py = tuple(versions.get("python_tuple") or ())
    commands: list[str] = []
    action = "none"
    risk = "none"

    if error_type == "display":
        action = "none"
        risk = "none"
        reason = "缺显示环境，与库版本无关；先补 Xvfb 或显式离屏，不要动 VTK。"
        commands = [
            "xvfb-run -a python src/render_report.py --data data/input.vtk",
            "Xvfb :99 -screen 0 1600x1200x24 & export DISPLAY=:99",
        ]
    elif error_type == "opengl":
        action = "none"
        risk = "low"
        reason = "OpenGL 上下文/驱动问题，优先走软件渲染（llvmpipe），而不是降级 VTK。"
        commands = [
            "apt-get install -y mesa-utils libgl1-mesa-glx xvfb",
            "export LIBGL_ALWAYS_SOFTWARE=1",
            "export PYVISTA_OFF_SCREEN=true",
        ]
    elif error_type in ("vtk_api", "pyvista_api"):
        label = "VTK API" if error_type == "vtk_api" else "PyVista API"
        if py and py < (3, 9):
            action, risk = "manual_review", "high"
            reason = f"Python {'.'.join(map(str, py))} 过旧，新版 PyVista 不支持，需先换解释器。"
            commands = ["conda create -n pvkit python=3.10 -y && conda activate pvkit"]
        elif not pv or pv < MIN_PYVISTA:
            action, risk = "upgrade_pyvista", "low"
            reason = f"{label} 接口差异，首选把 PyVista 升到 0.45+（当前 {versions.get('pyvista') or '未安装'}）。"
            commands = ['pip install -U "pyvista>=0.45"']
        elif vtk and vtk > MAX_PREFERRED_VTK:
            action, risk = ("pin_vtk_9_3", "medium") if allow_downgrade else ("manual_review", "medium")
            reason = (f"VTK {versions.get('vtk_runtime') or versions.get('vtk')} 高于本管线验证区间，"
                      f"{'建议固定到 9.3.x' if allow_downgrade else '需人工确认后再固定版本'}。")
            commands = ['pip install "vtk==9.3.*"']
        elif vtk and vtk < PREFERRED_VTK:
            action, risk = ("legacy_combo", "high") if allow_downgrade else ("manual_review", "high")
            reason = (f"检测到遗留 VTK {versions.get('vtk_runtime') or versions.get('vtk')}；"
                      "旧组合（pyvista 0.23 + vtk 8.2）高风险，仅遗留系统使用。")
            commands = ["pip install -r env/requirements-legacy.txt"]
        else:
            action, risk = "manual_review", "high"
            reason = (f"PyVista {versions.get('pyvista')} / VTK "
                      f"{versions.get('vtk_runtime') or versions.get('vtk')} 已在推荐区间，"
                      "仍报接口错误，说明不是版本问题，继续降级只会掩盖真因。")
            commands = ["python -c \"import pyvista, vtk; print(pyvista.__version__)\"", "cat output/logs/render.log"]
    elif error_type == "data":
        action, risk = "none", "none"
        reason = "数据读取问题，与版本无关；换文件或用合成数据先验证管线。"
        commands = ["python src/render_report.py --synthetic   # 用合成球体验证渲染链路"]
    else:
        action, risk = "manual_review", "medium"
        reason = "依赖缺失或版本冲突，需要人工确认后再动 requirements.txt（禁止静默降级）。"
        commands = ["pip install -r env/requirements.txt", "python -c \"import pyvista; print(pyvista.__version__)\""]
    return {"action": action, "reason": reason, "commands": commands, "risk_level": risk,
            "error_type": error_type, "allow_downgrade": bool(allow_downgrade)}


def compat_matrix(versions: dict[str, Any]) -> list[list[str]]:
    """兼容矩阵：当前环境、测试过的组合、推荐与不推荐，直接进报告 §6。"""
    return [
        ["当前环境", f"Python {versions.get('python', '?')}",
         f"PyVista {versions.get('pyvista') or '未安装'}",
         f"VTK {versions.get('vtk_runtime') or versions.get('vtk') or '未安装'}",
         "以实际探测结果为准（已验证）"],
        ["推荐", "3.9 ~ 3.12", ">=0.45", "9.3.x ~ 9.4.x",
         "本模板默认组合，`env/requirements.txt`"],
        ["可运行但偏旧", "3.8", "0.37 ~ 0.44", "9.2.x",
         "screenshot 行为有差异，需自行验证（推断，未在本环境测试）"],
        ["不推荐", "任意", "<0.30", "9.0 ~ 9.1",
         "多个 render_window 公开属性缺失，兜底取图容易失败"],
        ["仅限遗留系统", "<3.8", "==0.23.0", "==8.2.0",
         "高风险：仅当目标机器装不了新版时使用，见 env/requirements-legacy.txt"],
    ]
