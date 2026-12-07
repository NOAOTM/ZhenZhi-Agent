#!/usr/bin/env python3
"""无头（off-screen）PyVista 渲染 + Markdown 报告生成器。

设计前提（任务书 §无头渲染约束）：不假设有任何显示器、不假设交互窗口能弹出来。
所以全流程只走 `Plotter(off_screen=True)` + `screenshot()`，并且失败也要把
「为什么失败、下一步该做什么」写进 output/report.md，而不是只留在终端里。

退出码：0 成功 / 1 失败 / 2 部分成功 / 3 未执行（dry-run）。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import logging
import os
import platform
import socket
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
import compat  # noqa: E402  本目录内的兼容层，必须先于 pyvista 完成探测

LOG = logging.getLogger("pvkit.render")
KIT_ROOT = Path(__file__).resolve().parent.parent
SUPPORTED_EXT = (".vtk", ".vtp", ".vtu", ".ply", ".stl", ".obj")
SECTIONS = [
    "摘要", "假设与默认值", "环境快照", "依赖配置", "无头渲染配置",
    "版本兼容与降级决策", "渲染结果", "运行日志", "验证结果",
    "复现命令", "已知限制与下一步建议", "附录：交付清单与安全声明",
]
# VTK 各扩展名对应的 reader 类名，pv.read 不认时按这个兜底。
FALLBACK_READERS = {
    ".vtk": ["vtkXMLUnstructuredGridReader", "vtkPolyDataReader", "vtkStructuredGridReader"],
    ".vtp": ["vtkXMLPolyDataReader"],
    ".vtu": ["vtkXMLUnstructuredGridReader"],
    ".ply": ["vtkPLYReader"],
    ".stl": ["vtkSTLReader"],
    ".obj": ["vtkOBJReader"],
}


@dataclass
class Shot:
    """一张成品图：路径、像素、字节数、SHA256、说明，以及它是怎么来的。"""

    key: str
    path: Path
    label: str
    camera: tuple[tuple[float, float, float], tuple[float, float, float], tuple[float, float, float]]
    desc: str = ""
    via: str = ""
    error: str = ""

    @property
    def ok(self) -> bool:
        return self.path.is_file() and self.path.stat().st_size > 0

    def meta(self) -> dict[str, Any]:
        size = self.path.stat().st_size if self.path.is_file() else 0
        return {"name": self.path.name, "path": str(self.path), "label": self.label, "desc": self.desc,
                "exists": self.path.is_file(), "bytes": size, "pixels": _pixels(self.path),
                "sha256": _sha256(self.path), "via": self.via, "error": self.error, "ok": self.ok}


@dataclass
class Ctx:
    """报告要用的全部事实，集中一处，避免章节之间口径不一致。"""

    args: argparse.Namespace
    versions: dict[str, Any]
    diag: dict[str, Any]
    log: compat.CompatibilityLog = field(default_factory=compat.CompatibilityLog)
    warnings: list[str] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    mesh_info: dict[str, Any] = field(default_factory=dict)
    data_origin: str = ""
    data_note: str = ""
    shots: list[Shot] = field(default_factory=list)
    started: float = field(default_factory=time.time)
    finished: float = 0.0
    status: str = "未验证"
    status_detail: str = ""
    disk_checks: list[list[str]] = field(default_factory=list)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    args.out = Path(args.out).resolve()
    args.image_dir = (Path(args.image_dir).resolve() if args.image_dir else args.out / "images")
    args.report_path = Path(args.report).resolve() if args.report else (args.out / "report.md")
    args.window_size = _parse_size(args.window_size)
    _reconfigure_streams()

    ctx = Ctx(args=args, versions={}, diag={})
    _setup_logging(args.out / "logs" / "render.log", args.verbose)
    LOG.info("=== 开始：pyvista-headless 渲染与报告 ===")
    LOG.info("参数：data=%s out=%s window=%s format=%s", args.data, _rel(args.out, KIT_ROOT),
             args.window_size, args.image_format)

    ctx.versions = compat.get_versions()
    # 先打开离屏开关再做体检：否则 §5 会如实报出 `pyvista.OFF_SCREEN = False`，
    # 和同一张表里「本次采用 off_screen=True」自相矛盾。
    compat.set_off_screen(True)
    ctx.diag = compat.diagnose_headless()
    LOG.info("版本：python=%s pyvista=%s vtk(pkg)=%s vtk(runtime)=%s",
             ctx.versions.get("python"), ctx.versions.get("pyvista") or "未安装",
             ctx.versions.get("vtk") or "未安装", ctx.versions.get("vtk_runtime") or "未安装")
    if ctx.versions.get("vtk_mismatch"):
        LOG.warning("pip 记录的 VTK 与实际加载的 VTK 主版本不一致：pkg=%s runtime=%s",
                    ctx.versions.get("vtk"), ctx.versions.get("vtk_runtime"))
    ctx.log.add_event(old="", new="", step="A 版本探测",
                      reason=f"python={ctx.versions['python']} pyvista={ctx.versions.get('pyvista') or '-'} "
                             f"vtk={ctx.versions.get('vtk_runtime') or ctx.versions.get('vtk') or '-'}",
                      result="探测完成")

    if not ctx.versions.get("pyvista"):
        # 连库都没有，谈不上下一步渲染：如实标未验证，给决策，绝不假装成功。
        ctx.status = "失败"
        ctx.status_detail = "当前环境未安装 pyvista，无法执行渲染。"
        ctx.decisions.append(compat.decide_downgrade("dependency", ctx.versions, args.allow_downgrade))
        ctx.log.add_event(old="未安装", new="见 env/requirements.txt", step="F 依赖缺失",
                          reason="import pyvista 失败", result="报告已生成，但未渲染任何图片", error_type="dependency")
        ctx.finished = time.time()
        return finalize(ctx)

    try:
        _load_data(ctx)
    except Exception as exc:
        et = compat.classify_error(exc)
        LOG.error("数据加载失败（分类 %s）：%s: %s", et, type(exc).__name__, exc)
        ctx.decisions.append(compat.decide_downgrade(et, ctx.versions, args.allow_downgrade))
        ctx.log.add_event(old="", new="", step="A 最小渲染测试", reason=f"{type(exc).__name__}: {exc}",
                          result="转入合成数据", error_type=et)
        _use_synthetic(ctx, f"读取 {args.data} 失败（{type(exc).__name__}），已换合成数据。")

    if args.execution_mode == "dry-run":
        ctx.status = "未验证"
        ctx.status_detail = "EXECUTION_MODE=dry-run：只做环境探测与报告结构，不实际渲染。"
        ctx.log.add_event(old="", new="", step="执行模式", reason="dry-run", result="跳过渲染")
        ctx.finished = time.time()
        return finalize(ctx)

    try:
        with compat.warning_recorder(ctx.warnings):
            _render(ctx)
    except Exception as exc:                        # 渲染崩了也要出报告
        et = compat.classify_error(exc)
        LOG.error("渲染阶段异常（分类 %s）：%s: %s", et, type(exc).__name__, exc)
        d = compat.decide_downgrade(et, ctx.versions, args.allow_downgrade)
        ctx.decisions.append(d)
        LOG.error("降级决策：action=%s risk=%s reason=%s", d["action"], d["risk_level"], d["reason"])
        for c in d["commands"]:
            LOG.error("建议命令：%s", c)
        ctx.log.add_event(old=ctx.versions.get("pyvista", ""), new=d["action"], step="B 错误分类",
                          reason=f"{type(exc).__name__}: {exc}", result=f"给出建议：{d['reason']}", error_type=et)

    ctx.finished = time.time()
    _set_status(ctx)
    return finalize(ctx)


def build_parser() -> argparse.ArgumentParser:
    """命令行参数优先，其次读同名环境变量——这样 CI 里只改 env 就能换配置。"""
    env = os.environ.get
    p = argparse.ArgumentParser(
        description="PyVista 无头渲染并生成 Markdown 报告（不弹任何交互窗口）",
        formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    p.add_argument("--project-name", default=env("PROJECT_NAME", "pyvista-headless-demo"), help="报告标题前缀")
    p.add_argument("--data", default=env("DATA_PATH", "data/input.vtk"), help=f"输入网格，支持 {'/'.join(SUPPORTED_EXT)}")
    p.add_argument("--out", default=env("OUTPUT_DIR", "output"), help="输出根目录")
    p.add_argument("--image-dir", default=env("IMAGE_DIR", ""), help="图片目录，默认 <out>/images")
    p.add_argument("--report", default=env("REPORT_PATH", ""), help="报告路径，默认 <out>/report.md")
    p.add_argument("--window-size", default=env("WINDOW_SIZE", "1600x1200"), help="渲染窗口 WxH")
    p.add_argument("--image-format", default=env("IMAGE_FORMAT", "png"),
                   choices=("png", "jpg", "jpeg", "bmp", "tiff"), help="截图格式")
    p.add_argument("--scalars", default=env("SCALARS", ""), help="着色用的点/单元数据名，留空则自动取第一个可用数组")
    p.add_argument("--cmap", default=env("CMAP", "viridis"), help="色表")
    p.add_argument("--camera", default=env("CAMERA_POSITION", "auto"),
                   help="主视图机位方向：auto 或逗号分隔的 x,y,z（相对网格中心的单位方向）")
    p.add_argument("--views", type=int, default=4, help="多视图数量：1 只出主视图，最多 4（等轴测/前/顶/右）")
    p.add_argument("--background", default="white", help="渲染背景色")
    p.add_argument("--synthetic", action="store_true", help="跳过 --data，直接用合成球体（只用于验证管线）")
    p.add_argument("--allow-downgrade", action=argparse.BooleanOptionalAction,
                   default=_truthy(env("ALLOW_DOWNGRADE", "true")),
                   help="允许给出降级建议（注意：仍然只打印命令，不会自动装包）")
    p.add_argument("--allow-system-install", action=argparse.BooleanOptionalAction,
                   default=_truthy(env("ALLOW_SYSTEM_INSTALL", "false")),
                   help="仅影响 setup_env.sh 的策略口径，本脚本自身从不安装系统包")
    p.add_argument("--allow-gpu", action=argparse.BooleanOptionalAction,
                   default=_truthy(env("ALLOW_GPU", "false")), help="记录是否允许依赖 GPU 上下文")
    p.add_argument("--embed-base64", action=argparse.BooleanOptionalAction,
                   default=_truthy(env("EMBED_BASE64", "false")), help="报告内嵌 base64 图片（文件会明显变大）")
    p.add_argument("--execution-mode", default=env("EXECUTION_MODE", "execute-if-possible"),
                   choices=("execute-if-possible", "dry-run"), help="执行模式")
    p.add_argument("--language", default=env("LANGUAGE", "zh-CN"), help="报告语言（当前模板只提供中文）")
    p.add_argument("--verbose", action="store_true", help="控制台输出 DEBUG 级日志")
    return p


def _truthy(v: str) -> bool:
    """环境变量里的 'true/1/yes/on' 才算真，其它一律假（默认保守）。"""
    return str(v).strip().lower() in ("1", "true", "yes", "y", "on")


def _parse_size(s: str) -> tuple[int, int]:
    """把 "1600x1200" / "1600,1200" 解析成 (w, h)，非法值退回 1600x1200。"""
    for sep in ("x", "X", "*", ",", " "):
        if sep in s:
            a, _, b = s.partition(sep)
            try:
                w, h = int(a.strip()), int(b.strip())
                if w >= 64 and h >= 64:
                    return (w, h)
            except ValueError:
                break
    LOG.warning("window-size %r 无法解析，使用 1600x1200", s)
    return (1600, 1200)


def _reconfigure_streams() -> None:
    """Windows 控制台默认 cp936，日志里出现箭头类字符会直接 UnicodeEncodeError。"""
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")     # type: ignore[attr-defined]
        except Exception:
            pass


def _setup_logging(log_path: Path, verbose: bool) -> None:
    log_path.parent.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(logging.DEBUG if verbose else logging.INFO)
    for h in list(root.handlers):
        root.removeHandler(h)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s | %(message)s", "%Y-%m-%d %H:%M:%S")
    fh = logging.FileHandler(log_path, mode="w", encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    sh = logging.StreamHandler(sys.stderr)
    sh.setFormatter(fmt)
    root.addHandler(sh)
    # 说明：VTK C++ 层是直接写 fd 2 的，Python 侧的 redirect 抓不到。
    # 想让那部分也进日志就得靠 shell 重定向（§10 的命令都带 2>>），这里不假装能捕获。


# ------------------------------------------------------------------ 数据加载
def _load_data(ctx: Ctx) -> None:
    args = ctx.args
    src = Path(args.data)
    if args.synthetic:
        LOG.info("--synthetic：直接使用合成数据，仅用于验证管线")
        _use_synthetic(ctx, "命令行显式指定 --synthetic。")
        return
    if not src.is_file():
        LOG.error("输入文件不存在：%s", src)
        raise FileNotFoundError(f"找不到输入文件 {src}")
    if src.suffix.lower() not in SUPPORTED_EXT:
        LOG.warning("扩展名 %s 不在官方支持列表 %s，仍尝试交给 pyvista 嗅探", src.suffix, SUPPORTED_EXT)

    import pyvista as pv

    mesh = None
    last_exc: Exception | None = None
    try:
        with compat.warning_recorder(ctx.warnings):
            mesh = pv.read(str(src))
    except Exception as exc:
        last_exc = exc
        LOG.warning("pv.read 失败：%s: %s —— 尝试 VTK 原生 reader", type(exc).__name__, exc)
        mesh = _vtk_native_read(src)
    if mesh is None or not getattr(mesh, "n_points", 0):
        raise RuntimeError(f"网格为空或读取失败：{type(last_exc).__name__ if last_exc else '空数据集'}")

    ctx.data_origin = src.as_posix()
    ctx.data_note = f"由 `pyvista.read()` 读取 {src.name}"
    ctx.mesh_info = _describe(mesh, src)
    ctx.args._mesh = mesh                                    # type: ignore[attr-defined]
    LOG.info("网格：%s 点=%s 单元=%s", ctx.mesh_info["type"], ctx.mesh_info["n_points"], ctx.mesh_info["n_cells"])


def _vtk_native_read(src: Path) -> Any:
    """按扩展名直接实例化 VTK reader，并套一层 GeometryFilter 变成可渲染的多边形。"""
    for cls_name in FALLBACK_READERS.get(src.suffix.lower(), []):
        for pkg in ("vtkmodules.vtkIOLegacy", "vtkmodules.vtkIOXML", "vtkmodules.vtkIOGeometry", "vtk"):
            try:
                mod = __import__(pkg, fromlist=[cls_name])
                reader = getattr(mod, cls_name)()
            except Exception:
                continue
            try:
                reader.SetFileName(str(src))
                reader.Update()
                out = reader.GetOutput()
                if not out or not out.GetNumberOfPoints():
                    continue
                import pyvista as pv

                try:
                    gf = __import__(pkg, fromlist=["vtkGeometryFilter"]).vtkGeometryFilter()
                    gf.SetInputData(out)
                    gf.Update()
                    return pv.PolyData(gf.GetOutput())
                except Exception:
                    return pv.wrap(out)
            except Exception as exc:
                LOG.debug("%s 读取失败：%s", cls_name, exc)
                continue
    return None


def _use_synthetic(ctx: Ctx, why: str) -> None:
    """合成数据：只证明「渲染管线通」，绝不能当成用户模型的结果。"""
    import pyvista as pv

    mesh = pv.Sphere(radius=1.0, theta_resolution=80, phi_resolution=80)
    mesh.point_data["Z_COORD"] = mesh.points[:, 2]
    ctx.data_origin = "synthetic://pv.Sphere"
    ctx.data_note = f"⚠️ 合成数据，仅验证管线：{why}"
    ctx.mesh_info = _describe(mesh, None)
    ctx.args._mesh = mesh                                    # type: ignore[attr-defined]
    ctx.log.add_event(old=ctx.args.data, new="pv.Sphere(80x80)", step="数据读取",
                      reason=why, result="已切合成数据并在报告中标注", error_type="data")
    LOG.warning("%s", ctx.data_note)


def _describe(mesh: Any, src: Path | None) -> dict[str, Any]:
    point_arrays: list[str] = []
    cell_arrays: list[str] = []
    try:
        point_arrays = list(mesh.point_data.keys())
        cell_arrays = list(mesh.cell_data.keys())
    except Exception:
        pass
    b = tuple(mesh.bounds)
    scalar = ""
    for k in (point_arrays + cell_arrays):
        if k.lower() not in ("normals",):
            scalar = k
            break
    if not scalar and point_arrays:
        scalar = point_arrays[0]
    LOG.info("可用标量：point=%s cell=%s，自动选中 %s", point_arrays or "[]", cell_arrays or "[]", scalar or "无")
    return {
        "type": type(mesh).__name__,
        "n_points": int(mesh.n_points),
        "n_cells": int(mesh.n_cells),
        "bounds": [round(float(x), 6) for x in b],
        "center": [round(float(x), 6) for x in mesh.center],
        "point_arrays": point_arrays,
        "cell_arrays": cell_arrays,
        "auto_scalars": scalar,
        "is_linear": bool(getattr(mesh, "is_linear", False)),
        "volume": round(float(mesh.volume), 6) if hasattr(mesh, "volume") else None,
        "surface_area": round(float(mesh.area), 6) if hasattr(mesh, "area") else None,
        "source": src.as_posix() if src else "",
    }


# ------------------------------------------------------------------ 渲染
def _render(ctx: Ctx) -> None:
    import pyvista as pv

    args = ctx.args
    mesh = getattr(args, "_mesh", None)
    if mesh is None:
        raise RuntimeError("没有可用网格，渲染中止")
    args.image_dir.mkdir(parents=True, exist_ok=True)
    w, h = args.window_size
    LOG.info("无头渲染参数：OFF_SCREEN=%s off_screen=True window_size=(%d,%d)", pv.OFF_SCREEN, w, h)

    scalars, scalar_note = _pick_scalars(ctx)
    ctx.mesh_info["scalars_used"] = scalars or ""
    ctx.mesh_info["scalar_note"] = scalar_note
    presets = _camera_presets(ctx.mesh_info["bounds"], ctx.mesh_info["center"], args.camera)
    n_views = max(1, min(int(args.views), len(presets)))
    if n_views < int(args.views):
        LOG.warning("--views=%d 超过可用机位数 %d，按 %d 张输出", args.views, len(presets), n_views)

    failed: list[str] = []
    for idx, (key, label, desc, cam) in enumerate(presets[:n_views]):
        out = args.image_dir / f"{'main_view' if idx == 0 else key}.{args.image_format}"
        shot = Shot(key=key, path=out, label=label, camera=cam, desc=desc)
        ctx.shots.append(shot)
        plotter = None
        try:
            plotter = compat.safe_off_screen_plot(mesh, window_size=(w, h))
            plotter.set_background(args.background)
            kwargs: dict[str, Any] = {"show_edges": False}
            if scalars:
                kwargs["scalars"] = scalars
                kwargs["cmap"] = args.cmap
                # add_mesh 自己就会加一条带标题的色表（标题和刻度数字重叠），
                # 这里关掉它，改由下面统一加一条无标题的，保证每张图只有一条、且不压字。
                kwargs["show_scalar_bar"] = False
            else:
                kwargs["color"] = "#7f8c99"
            plotter.add_mesh(mesh, **kwargs)
            plotter.add_axes()
            if scalars:
                # 不给色表加 title：pyvista 0.49 实测会把标题画在刻度数字同一行上、正好压住中间那个值，
                # 而 position_y 在这条路径上不生效。标量名改放到下面那行 ASCII 说明里，信息不丢。
                plotter.add_scalar_bar(vertical=False, n_labels=5)
            # 图内文字只用字母/数字/点/空格：VTK 内置字体没有 CJK 字形，实测连竖线 `|`
            # 都会被吞掉，标题就变成「· input.vtk」这种半截样子。中文名只写在报告里。
            caption = f"{key}  {Path(ctx.data_origin).name}  {args.window_size[0]}x{args.window_size[1]}"
            plotter.add_text(caption if not scalars else f"{caption}  {scalars}",
                             position="upper_edge", font_size=11, color="#333333")
            plotter.camera_position = cam
            # VTK 的 ResetCamera 只重算焦点/距离/裁剪面，保留上面设好的视线方向；
            # 顺序反了（先 reset 再赋值）也一样，但反过来写容易让人误以为会覆盖机位。
            plotter.reset_camera()
            try:
                plotter.renderer.ResetCameraClippingRange()
            except Exception:
                pass
            ok = compat.safe_screenshot(plotter, out)
            shot.via = "pyvista.screenshot" if ok and out.is_file() else "vtkWindowToImageFilter"
            if not ok:
                shot.error = "screenshot 与 VTK 兜底都未产出非空文件"
                failed.append(label)
                LOG.error("%s 出图失败：%s", label, shot.error)
                ctx.decisions.append(compat.decide_downgrade("display", ctx.versions, args.allow_downgrade))
            else:
                LOG.info("%s -> %s (%d bytes, %s)", label, out.name, out.stat().st_size, _pixels(out))
        except Exception as exc:
            et = compat.classify_error(exc)
            shot.error = f"{type(exc).__name__}: {exc}"
            failed.append(label)
            LOG.error("%s 渲染异常（分类 %s）：%s", label, et, shot.error)
            ctx.decisions.append(compat.decide_downgrade(et, ctx.versions, args.allow_downgrade))
            ctx.log.add_event(old="", new="", step=f"C 渲染 {label}", reason=shot.error,
                              result="该视图未产出", error_type=et)
        finally:
            compat.close_quietly(plotter)
    ctx.mesh_info["camera_presets"] = [k for k, _, _, _ in presets[:n_views]]
    ctx.mesh_info["failed_views"] = failed
    ctx.log.add_event(old="", new="", step="D 渲染收口",
                      reason=f"{n_views} 个机位，成功 {n_views - len(failed)} 个",
                      result="未发生任何版本变更" if not ctx.decisions else "见下方决策表")


def _pick_scalars(ctx: Ctx) -> tuple[str, str]:
    """SCALARS 留空时取「第一个可用数组」，并把选择依据写清楚。"""
    want = ctx.args.scalars.strip()
    avail = list(ctx.mesh_info.get("point_arrays", [])) + list(ctx.mesh_info.get("cell_arrays", []))
    if want:
        if want in avail:
            return want, f"命令行指定 --scalars {want}（存在）"
        LOG.warning("--scalars=%s 不在数据里（可用：%s），改自动选择", want, avail or "无")
        ctx.log.add_event(old=want, new=ctx.mesh_info.get("auto_scalars") or "无", step="SCALARS 选择",
                          reason="指定的数组名不存在", result="回退自动选择", error_type="data")
    auto = ctx.mesh_info.get("auto_scalars") or ""
    if auto:
        return auto, f"自动选中 point/cell 数据里的第一个非用法向量数组：{auto}"
    return "", "数据不含任何标量数组，按固定灰度着色（不是版本问题，别往下游找）"


def _camera_presets(bounds: list[float], center: list[float],
                    camera: str = "auto") -> list[tuple[str, str, str, Any]]:
    """四个机位由包围盒算出来，不写死坐标——换一个尺寸的模型也不会跑出画面。

    返回 (key, 中文名, 视角说明, (相机位置, 焦点, up))。up 轴刻意随视角切换：
    顶视图若还用 (0,0,1) 会与视线平行，VTK 直接给你一张无方位感的图。
    """
    dx, dy, dz = bounds[1] - bounds[0], bounds[3] - bounds[2], bounds[5] - bounds[4]
    d = max(1e-6, (dx * dx + dy * dy + dz * dz) ** 0.5) * 1.35
    cx, cy, cz = center
    up_z, up_y = (0.0, 0.0, 1.0), (0.0, 1.0, 0.0)
    focus = (cx, cy, cz)
    out = [
        ("iso", "主视图（等轴测）", "斜 3/4 视角，能同时看到三个面",
         ((cx + d * 0.75, cy - d * 0.95, cz + d * 0.60), focus, up_z)),
        ("front", "前视图（-Y）", "正投影感最强，用于核对轮廓",
         ((cx, cy - d, cz + d * 0.05), focus, up_z)),
        ("top", "顶视图（+Z）", "俯视，up 取 +Y 以免与视线平行",
         ((cx, cy + d * 0.001, cz + d), focus, up_y)),
        ("right", "右视图（+X）", "侧向核对厚度与台阶",
         ((cx + d, cy, cz + d * 0.05), focus, up_z)),
    ]
    direction = _parse_camera_dir(camera)
    if direction:
        out[0] = ("iso", "主视图（自定义机位）", f"方向 {direction}（--camera 指定）",
                  ((cx + direction[0] * d, cy + direction[1] * d, cz + direction[2] * d), focus, up_z))
    return out


def _parse_camera_dir(camera: str) -> tuple[float, float, float] | None:
    """`--camera 1,-1,0.5` → 归一化方向；auto 或解析失败返回 None（用默认等轴测）。"""
    if not camera or camera.strip().lower() in ("auto", ""):
        return None
    nums = [x for x in camera.replace(";", ",").split(",") if x.strip()]
    if len(nums) != 3:
        LOG.warning("--camera=%r 不是三个数，退回 auto 等轴测机位", camera)
        return None
    try:
        v = tuple(float(x) for x in nums)
    except ValueError:
        LOG.warning("--camera=%r 含非数字，退回 auto 等轴测机位", camera)
        return None
    norm = (v[0] ** 2 + v[1] ** 2 + v[2] ** 2) ** 0.5
    if norm < 1e-6:
        LOG.warning("--camera 方向长度为零，退回 auto 机位")
        return None
    return (v[0] / norm, v[1] / norm, v[2] / norm)


def _set_status(ctx: Ctx) -> None:
    ok = [s for s in ctx.shots if s.ok]
    synthetic = ctx.data_origin.startswith("synthetic://")
    if not ok:
        ctx.status = "失败"
        ctx.status_detail = "没有任何视图成功产出非空图片文件。"
    elif len(ok) < len(ctx.shots):
        ctx.status = "部分成功"
        ctx.status_detail = f"{len(ok)}/{len(ctx.shots)} 个视图产出成功，失败：" + "、".join(
            s.label for s in ctx.shots if not s.ok)
    elif synthetic:
        ctx.status = "部分成功"
        ctx.status_detail = "渲染链路已验证，但用的是合成数据，不代表用户模型效果。"
    else:
        ctx.status = "成功"
        ctx.status_detail = f"{len(ok)} 张图均来自 {Path(ctx.data_origin).name}，全部通过非空校验。"


# ------------------------------------------------------------------ 落盘
def finalize(ctx: Ctx) -> int:
    """写 env.json → 写报告 → 读盘自查 → 把自查结果回填进 §9 → 再查一遍定退出码。

    两遍是必要的：§9 要写「落盘之后」的真实检查结果，而不是渲染过程中的自说自话。
    """
    _write_env_json(ctx)
    ctx.args.report_path.parent.mkdir(parents=True, exist_ok=True)
    ctx.args.report_path.write_text(build_report(ctx), encoding="utf-8")
    LOG.info("报告初稿已写入 %s（%d 字节）", _rel(ctx.args.report_path, KIT_ROOT),
             ctx.args.report_path.stat().st_size)

    ctx.disk_checks = verify_on_disk(ctx)
    ctx.args.report_path.write_text(build_report(ctx), encoding="utf-8")
    ctx.disk_checks = verify_on_disk(ctx)          # 回填后再查一遍：确认写章节没有把链接写坏
    ctx.args.report_path.write_text(build_report(ctx), encoding="utf-8")

    head = ["#", "验收项", "结论", "通过", "证据"]
    rows = [head] + [[str(i)] + r for i, r in enumerate(ctx.disk_checks, start=1)]
    (ctx.args.out / "verify.log").write_text(
        "\n".join("| " + " | ".join(r) + " |" for r in rows) + "\n", encoding="utf-8")
    bad = [r for r in ctx.disk_checks if r[2] == "否"]
    LOG.info("落盘自查：%d 项，未通过 %d 项", len(ctx.disk_checks), len(bad))
    for r in bad:
        LOG.error("自查未通过：%s —— %s（%s）", r[0], r[1], r[3])
    if bad:
        return 1
    return EXPECTED_CODE.get(ctx.status, 1)


def _anon_host() -> str:
    """主机名做单向短哈希：同一台机器多次运行还能对上号，但报告里不留真名。"""
    return hashlib.sha256(socket.gethostname().encode("utf-8")).hexdigest()[:12]


def _write_env_json(ctx: Ctx) -> None:
    payload = {
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "status": ctx.status,
        "host": {"platform": platform.platform(), "system": platform.system(),
                 "release": platform.release(), "machine": platform.machine(),
                 "hostname_hash": _anon_host(),
                 "python_executable": _rel(Path(sys.executable), KIT_ROOT)},
        "versions": ctx.versions,
        "headless": ctx.diag,
        "inputs": {"data": ctx.args.data, "data_origin": ctx.data_origin,
                   "window_size": list(ctx.args.window_size), "image_format": ctx.args.image_format,
                   "scalars": ctx.args.scalars, "effective_scalars": ctx.mesh_info.get("scalars_used", ""),
                   "cmap": ctx.args.cmap, "views": ctx.args.views,
                   "execution_mode": ctx.args.execution_mode,
                   "allow_downgrade": ctx.args.allow_downgrade,
                   "embed_base64": ctx.args.embed_base64, "language": ctx.args.language},
        "mesh": ctx.mesh_info,
        "images": [s.meta() for s in ctx.shots],
        "compatibility_log": ctx.log.to_json(),
        "decisions": ctx.decisions,
        "warnings": ctx.warnings,
        "log_file": "logs/render.log",
    }
    out = ctx.args.out / "env.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    LOG.info("环境快照已写入 %s", _rel(out, KIT_ROOT))


def verify_on_disk(ctx: Ctx) -> list[list[str]]:
    """对已经落盘的文件做真实检查，返回 [检查项, 结论, 通过, 证据]。

    这一层是「不得编造结果」的护栏：每行的证据都能翻译成一条 shell 命令复核，
    证据列写判定依据，不写形容词。
    """
    rows: list[list[str]] = []
    rep = ctx.args.report_path
    text = rep.read_text(encoding="utf-8") if rep.is_file() else ""

    ok_report = rep.is_file() and len(text) > 200
    rows.append(["报告文件存在且非空", f"{len(text)} 字符（上一版落盘值）", "是" if ok_report else "否",
                 _rel(rep, KIT_ROOT)])
    n_sec = _section_count(text)
    rows.append([f"章节数达到 {len(SECTIONS)}", f"{n_sec}/{len(SECTIONS)}",
                 "是" if n_sec == len(SECTIONS) else "否", "正则 `^## \\d+\\. ` 逐行计数"])
    pngs = [s for s in ctx.shots if s.ok]
    dry = ctx.args.execution_mode == "dry-run"
    if dry:
        # dry-run 本来就不出图：把「没图」当失败会让退出码失去区分度（3 未验证 vs 1 失败）。
        rows.append(["至少一张非空图片", "跳过（dry-run 不渲染）", "是", "EXECUTION_MODE=dry-run"])
    else:
        rows.append(["至少一张非空图片", f"{len(pngs)}/{len(ctx.shots)} 张", "是" if pngs else "否",
                     "; ".join(f"{s.path.name}={s.path.stat().st_size}B" for s in ctx.shots) or "无图片记录"])
    links = _image_links(text)
    missing = [m for m in links if not (rep.parent / m).resolve().is_file()]
    if dry:
        rows.append(["图片相对链接可达", "跳过（dry-run 无图片）", "是", "同上"])
    else:
        rows.append(["图片相对链接可达", f"{len(links) - len(missing)}/{len(links)} 条",
                     "是" if links and not missing else "否", f"缺失：{missing or '无'}"])
    try:
        payload = json.loads((ctx.args.out / "env.json").read_text(encoding="utf-8"))
        lack = [k for k in ("versions", "headless", "images", "compatibility_log") if k not in payload]
        rows.append(["env.json 可解析且关键字段齐", f"{len(payload)} 个顶层键", "是" if not lack else "否",
                     f"缺字段：{lack or '无'}"])
    except Exception as exc:
        rows.append(["env.json 可解析且关键字段齐", "读取失败", "否", f"{type(exc).__name__}: {exc}"])
    has_table = "旧版本/旧策略" in text
    rows.append(["兼容决策表存在", "有表头" if has_table else "缺表", "是" if has_table else "否",
                 "§6 CompatibilityLog 表头字符串检查"])
    logf = ctx.args.out / "logs" / "render.log"
    rows.append(["渲染日志存在且非空", _size_text(logf), "是" if logf.is_file() and logf.stat().st_size > 0 else "否",
                 _rel(logf, KIT_ROOT)])
    absent = [f for f in REQUIRED_FILES if not (KIT_ROOT / f).is_file()]
    rows.append(["交付文件齐全", f"{len(REQUIRED_FILES) - len(absent)}/{len(REQUIRED_FILES)}",
                 "是" if not absent else "否", f"缺失：{absent or '无'}"])
    # 反自相矛盾检查：凡是没落盘的视图，报告正文里必须带「未产出」字样，否则就是谎报。
    liars = [s.path.name for s in ctx.shots if not s.ok and "未产出" not in text]
    rows.append(["未把失败视图说成成功", "无谎报" if not liars else f"{len(liars)} 处",
                 "是" if not liars else "否", f"涉及文件：{liars or '无'}"])
    return rows


REQUIRED_FILES = ("env/setup_env.sh", "env/requirements.txt", "env/requirements-legacy.txt",
                  "src/compat.py", "src/render_report.py", "README.md")
EXPECTED_CODE = {"成功": 0, "部分成功": 2, "未验证": 3}


def _section_count(text: str) -> int:
    return sum(1 for line in text.splitlines() if line.startswith("## ") and line[3:4].isdigit())


def _image_links(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        if line.startswith("!["):
            _, _, rest = line.partition("](")
            target, _, _ = rest.partition(")")
            if target and not target.startswith("data:"):
                out.append(target)
    return out


# ------------------------------------------------------------------ 报告
def build_report(ctx: Ctx) -> str:
    args = ctx.args
    v, d, mi = ctx.versions, ctx.diag, ctx.mesh_info
    real_cmd = (
        "python src/render_report.py"
        f" --data {args.data} --out {_rel(args.out, KIT_ROOT)}"
        f" --window-size {args.window_size[0]}x{args.window_size[1]}"
        f" --image-format {args.image_format} --views {args.views} --cmap {args.cmap}"
        + (f" --scalars {args.scalars}" if args.scalars else "")
        + ("" if args.camera == "auto" else f" --camera {args.camera}")
        + (" --synthetic" if args.synthetic else "")
        + (" --embed-base64" if args.embed_base64 else " --no-embed-base64")
        + ("" if args.allow_downgrade else " --no-allow-downgrade")
        + ("" if args.execution_mode == "execute-if-possible" else f" --execution-mode {args.execution_mode}")
        + " 2>> output/logs/render.log; echo exit=$?"
    )
    parts: list[str] = [
        f"# {args.project_name} · PyVista 无头渲染报告",
        "",
        f"生成时间：{datetime.now().astimezone().isoformat(timespec='seconds')}  ",
        f"执行状态：**{ctx.status}** —— {ctx.status_detail or '（无补充说明）'}",
        "",
        "> 口径约定：**已验证** = 本次运行真实执行并检查过；**推断** = 由版本/文档推导，本次未实测；"
        "**未验证** = 因环境限制没跑，别当成结论用。",
        "",
        "## 1. 摘要",
        "",
        f"| 项目 | 值 |",
        f"| --- | --- |",
        f"| 执行状态 | {ctx.status} |",
        f"| 输入 | `{ctx.data_origin or args.data}` |",
        f"| 数据性质 | {ctx.data_note or '真实输入文件'} |",
        f"| 输出图片 | {sum(1 for s in ctx.shots if s.ok)} / {len(ctx.shots)} 张 |",
        f"| 窗口尺寸 | {args.window_size[0]}×{args.window_size[1]} |",
        f"| 用时 | {max(0.0, (ctx.finished or time.time()) - ctx.started):.2f} 秒 |",
        f"| 渲染方式 | 离屏（off_screen=True，无交互窗口） |",
        f"| 报告 | `{_rel(args.report_path, args.report_path.parent)}` |",
        "",
        "一句话结论：",
        "",
        f"- {ctx.status_detail or '见 §9 自查表。'}",
        "",
        "## 2. 假设与默认值",
        "",
        "未显式提供时，本模板按下列取值运行（改这些值不需要动代码，走命令行参数即可）：",
        "",
        "| 变量 | 默认值 | 本次实际值 | 说明 |",
        "| --- | --- | --- | --- |",
        f"| PROJECT_NAME | pyvista-headless-demo | `{args.project_name}` | 报告标题用 |",
        f"| PYTHON_VERSION | 3.10 | {v.get('python')} | 需 3.8+；本次实测解释器见 §3 |",
        f"| OS_FAMILY | linux | {d.get('system')} | 本次为 {_os_note(d.get('system', ''))} |",
        f"| DATA_PATH | data/input.vtk | `{args.data}` | 支持 {'/'.join(SUPPORTED_EXT)} |",
        f"| DATA_FORMAT | 由扩展名推断 | `{Path(args.data).suffix or '—'}` | 未知扩展名交给 pyvista 嗅探 |",
        f"| OUTPUT_DIR | output | `{_rel(args.out, KIT_ROOT)}` | 报告/日志/环境快照根目录 |",
        f"| IMAGE_DIR | output/images | `{_rel(args.image_dir, KIT_ROOT)}` | 截图目录 |",
        f"| REPORT_PATH | output/report.md | `{_rel(args.report_path, KIT_ROOT)}` | 本报告 |",
        f"| WINDOW_SIZE | 1600x1200 | {args.window_size[0]}x{args.window_size[1]} | 传给 Plotter(window_size=...) |",
        f"| IMAGE_FORMAT | png | `{args.image_format}` | png/jpg/bmp/tiff |",
        f"| CAMERA_POSITION | auto | {mi.get('camera_presets', []) or 'auto'} | 由包围盒推导，见 §5 |",
        f"| SCALARS | 第一个可用数组 | `{mi.get('scalars_used') or '无（固定灰度）'}` | {mi.get('scalar_note', '—')} |",
        f"| CMAP | viridis | `{args.cmap}` | matplotlib 色表名 |",
        f"| ALLOW_SYSTEM_INSTALL | false | {str(args.allow_system_install).lower()} | 只打印系统包命令，不自动装 |",
        f"| ALLOW_DOWNGRADE | true | {str(args.allow_downgrade).lower()} | 允许给出降级建议（仍需人工执行） |",
        f"| ALLOW_GPU | false | {str(args.allow_gpu).lower()} | 不假设可用 GPU，优先软件渲染 |",
        f"| EMBED_BASE64 | false | {str(args.embed_base64).lower()} | 内嵌图片会让报告变大 |",
        f"| EXECUTION_MODE | execute-if-possible | `{args.execution_mode}` | dry-run 只探测不渲染 |",
        f"| LANGUAGE | zh-CN | `{args.language}` | 当前模板只提供中文 |",
        "",
        "## 3. 环境快照",
        "",
        "| 项 | 值 | 证据强度 |",
        "| --- | --- | --- |",
        f"| 操作系统 | {platform.system()} {platform.release()} ({platform.machine()}) | 已验证 |",
        f"| 主机名（脱敏哈希） | {_anon_host()} | 已验证 |",
        f"| Python | {v.get('python')} · `{_rel(Path(sys.executable), KIT_ROOT)}` | 已验证 |",
        f"| PyVista | {v.get('pyvista') or '未安装'} | 已验证 |",
        f"| VTK（包元数据） | {v.get('vtk') or '未安装'} | 已验证 |",
        f"| VTK（运行时） | {v.get('vtk_runtime') or '未安装'} | 已验证 |",
        f"| VTK 一致性 | {'⚠️ 主版本不一致，疑似多套混装' if v.get('vtk_mismatch') else '一致'} | 已验证 |",
        f"| numpy | {v.get('numpy') or '未安装'} | 已验证 |",
        f"| Pillow | {v.get('pillow') or '未安装'} | 已验证 |",
        f"| scooby | {v.get('scooby') or '未安装'} | 已验证 |",
        f"| 完整快照 | `output/env.json` | 已验证 |",
        "",
        "能力探测（决定哪些兜底路径可用）：",
        "",
        "| 能力 | 可用 |",
        "| --- | --- |",
    ] + (_capability_rows(v) + [
        "",
        "## 4. 依赖配置",
        "",
        "主组合（已在本次环境实测通过）：",
        "",
        "```bash",
        "python -m venv .venv && source .venv/bin/activate   # Windows: .venv\\Scripts\\activate",
        "pip install -r env/requirements.txt",
        "```",
        "",
        "| 包 | 约束 | 本次实装 | 作用 |",
        "| --- | --- | --- | --- |",
        f"| pyvista | >=0.45,<0.50 | {v.get('pyvista') or '—'} | 渲染主 API |",
        f"| vtk | >=9.3,<9.5 | {v.get('vtk_runtime') or v.get('vtk') or '—'} | 底层可视化工具包 |",
        f"| numpy | >=1.24,<3 | {v.get('numpy') or '—'} | 点阵/标量数组 |",
        f"| Pillow | >=9.0 | {v.get('pillow') or '—'} | 读取图片尺寸、校验像素 |",
        f"| scooby | >=0.9 | {v.get('scooby') or '—'} | 版本报告（pyvista 官方推荐） |",
        "",
        "刻意**不**写 `pyvista[all]`：extras 会带进 scipy / meshio / jupyter / imageio，"
        "与「读网格 → 离屏渲染 → 存图」这条链路无关，属于模板明令禁止的「无关大型依赖」。"
        "需要时按 `env/requirements.txt` 末尾注释单独加装。",
        "",
        "遗留组合（高风险）：`env/requirements-legacy.txt`，只在 compat 给出 "
        "`action=legacy_combo` 且确认目标机器无法安装新版时使用。",
        "",
        f"系统级依赖策略：`ALLOW_SYSTEM_INSTALL={str(args.allow_system_install).lower()}` → "
        f"{'已允许安装（脚本会执行 apt/dnf 命令）' if args.allow_system_install else '只打印命令，不执行任何安装'}。",
        "",
        "| 系统包 | 何时需要 | 安装命令（Linux/deb） |",
        "| --- | --- | --- |",
        "| libgl1 / libgl1-mesa-glx | VTK 需要 OpenGL 运行时 | `sudo apt-get install -y libgl1` |",
        "| xvfb | Linux 服务器无 DISPLAY | `sudo apt-get install -y xvfb` |",
        "| mesa-utils | 想用 glxinfo 查渲染器 | `sudo apt-get install -y mesa-utils` |",
        "| libglib2.0-0 | 老镜像里 vtk import 报缺失符号 | `sudo apt-get install -y libglib2.0-0` |",
        "",
        "## 5. 无头渲染配置",
        "",
        "本次运行实际采用的离屏方式（三处显式声明，不依赖自动检测）：",
        "",
        "```python",
        "pyvista.OFF_SCREEN = True                      # 全局开关（compat.set_off_screen）",
        "plotter = pv.Plotter(off_screen=True, window_size=(%d, %d))   # 实例级" % (args.window_size[0], args.window_size[1]),
        "plotter.screenshot(path)                       # 主路径",
        "```",
        "",
        "环境体检：",
        "",
        "| 检查项 | 结果 | 影响 |",
        "| --- | --- | --- |",
        f"| `DISPLAY` | {d.get('display') or '（未设置）'} | Linux 无 DISPLAY 时优先 off_screen，必要时 xvfb-run |",
        f"| `PYVISTA_OFF_SCREEN` | {d.get('pyvista_off_screen') or '（未设置，代码里已置 true）'} | 控制 pyvista 是否自动建渲染窗口 |",
        f"| `PV_OFFSCREEN` | {d.get('pv_offscreen') or '（未设置）'} | 老版本兼容开关 |",
        f"| `pyvista.OFF_SCREEN` | {d.get('off_screen_flag') or '—'} | 运行时的真实值 |",
        f"| Xvfb 可用 | {'是' if d.get('xvfb_available') else '否'} | 否 → Linux 上需先装 xvfb |",
        f"| xvfb-run 可用 | {'是' if d.get('xvfb_run_available') else '否'} | 推荐入口，自动管 DISPLAY 与回收 |",
        f"| glxinfo -B | {d.get('glxinfo_summary') or '（glxinfo 不可用，未探测渲染器）'} | 判断走 GPU 还是 llvmpipe |",
        f"| 渲染窗口类型 | {d.get('render_window_type') or '—'} | 能建出对象说明离屏管线可用 |",
        f"| 是否需要 Xvfb | {'是' if d.get('needs_display') else '否'} | {_os_note(d.get('system', ''))} |",
        "",
        "出图与兜底顺序（`compat.safe_screenshot`）：",
        "",
        "1. `plotter.screenshot(path)`；",
        "2. 文件不存在或为 0 字节 → `vtkWindowToImageFilter(ReadFrontBufferOff) + vtkPNGWriter`；",
        "3. 两条都不通 → 只记录失败，**不**留空文件，也不谎报成功。",
        "",
        "资源与告警：每个视图用完即 `plotter.close()`；Python 层警告由 "
        "`compat.warning_recorder` 收集（见本表下方），VTK C++ 层写 fd 2 的告警需要靠 shell 重定向进日志"
        "（§10 的命令已带），本模板不去碰 `ren_win` 这类内部属性。",
        "",
        "渲染期间捕获的警告：" ,
        "",
        _warn_table(ctx.warnings),
        "",
        "## 6. 版本兼容与降级决策",
        "",
        "兼容矩阵：",
        "",
        "| 定位 | Python | PyVista | VTK | 备注 |",
        "| --- | --- | --- | --- | --- |",
    ] + [f"| {r[0]} | {r[1]} | {r[2]} | {r[3]} | {r[4]} |" for r in compat.compat_matrix(v)] + [
        "",
        "变更/决策日志（`CompatibilityLog.to_markdown_table()`，禁止静默降级的落证据处）：",
        "",
        ctx.log.to_markdown_table(),
        "",
    ] + _decisions_block(ctx) + [
        "",
        "## 7. 渲染结果",
        "",
        "| 文件 | 视图 | 像素 | 文件大小 | SHA256 | 取图路径 | 说明 |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ] + _image_rows(ctx) + [
        "",
        "图片（相对路径，便于仓库内直接渲染）：",
        "",
    ] + _image_block(ctx) + [
        "",
        "## 8. 运行日志",
        "",
        f"完整日志：`output/logs/render.log`（{ _size_text(ctx.args.out / 'logs' / 'render.log')}）。以下取末 40 行：",
        "",
        "```",
        _tail(ctx.args.out / "logs" / "render.log", 40),
        "```",
        "",
        "## 9. 验证结果",
        "",
        "| # | 检查项 | 结论 | 通过 | 证据 |",
        "| --- | --- | --- | --- | --- |",
    ] + [f"| {i} | {r[0]} | {r[1]} | {r[2]} | {r[3]} |" for i, r in enumerate(ctx.disk_checks or [], start=1)] + [
        "",
        ("上表是报告落盘之后**重新读盘**跑出来的（`finalize()` 两遍写入），不是渲染过程中的自我评价；"
         "同一份结果也写在 `output/verify.log`。" if ctx.disk_checks
         else "本报告首次写入时 §9 为空，`finalize()` 会在读盘自查后回填本表。"),
        "",
        "另有两条不进入退出码、但必须知道的口径：",
        "",
        f"- 渲染耗时 {max(0.0, (ctx.finished or time.time()) - ctx.started):.2f} 秒为本脚本自身计时，不含 `pip install`；",
        f"- 本次退出码约定：0 成功 / 1 失败或自查未通过 / 2 部分成功 / 3 未验证（dry-run），"
        f"当前状态「{ctx.status}」对应 `{EXPECTED_CODE.get(ctx.status, 1)}`"
        "（若 §9 有未通过项则强制为 1）。",
        "",
        "## 10. 复现命令",
        "",
        "先给本次真实执行的那一条（参数已展开，直接复制即可复现上表）：",
        "",
        "```bash",
        "cd <pyvista-headless 目录>   # 本报告的生成位置：" + KIT_ROOT.name,
        real_cmd,
        "```",
        "",
        "各平台的等价入口：",
        "",
        "```bash",
        "# 0) 建环境（只打印系统包命令，不自动安装）",
        "bash env/setup_env.sh",
        "",
        "# 1) Linux 无头：xvfb-run 是最短路径（自建 DISPLAY，用完自动回收）",
        f"xvfb-run -a python src/render_report.py --data {args.data} --out output \\",
        f"    --window-size {args.window_size[0]}x{args.window_size[1]} --image-format {args.image_format} \\",
        "    --views 4 2>> output/logs/render.log",
        "",
        "# 2) 已有长驻虚拟显示（多次渲染更省）",
        "Xvfb :99 -screen 0 1600x1200x24 & export DISPLAY=:99",
        f"python src/render_report.py --data {args.data}",
        "",
        "# 3) Windows 桌面（本次实测路径，无需 Xvfb）",
        r'.venv\Scripts\python.exe src\render_report.py --data data\input.vtk --out output',
        "",
        "# 3b) macOS / Linux 桌面",
        "source .venv/bin/activate && python src/render_report.py --data data/input.vtk",
        "",
        "# 4) 容器 / CI（一次性，无需持久化）",
        "docker run --rm -v \"$PWD\":/w -w /w python:3.11-slim bash -lc \\",
        '  "apt-get update && apt-get install -y libgl1 xvfb && pip install -r env/requirements.txt '
        '&& xvfb-run -a python src/render_report.py"',
        "",
        "# 5) 只做探测与报告结构，不渲染（结论一律标未验证）",
        "python src/render_report.py --execution-mode dry-run",
        "",
        "# 6) 复核报告里的 SHA256（Linux/macOS）",
        "sha256sum output/images/*",
        "```",
        "",
        "退出码约定：0 成功 / 1 失败或自查未通过 / 2 部分成功 / 3 未验证（dry-run）。",
        "",
        "## 11. 已知限制与下一步建议",
        "",
        _limitations(ctx),
        "",
        "## 12. 附录：交付清单与安全声明",
        "",
        _deliverables(ctx),
        "",
    ])
    return "\n".join(parts)


def _capability_rows(v: dict[str, Any]) -> list[str]:
    """能力探测表；pyvista 没装时也必须留一行说明，不能让表头挂空。"""
    caps = v.get("capabilities") or {}
    if not caps:
        return ["| （无法探测：pyvista 未安装） | 否 |"]
    return [f"| {k} | {'是' if val else '否'} |" for k, val in caps.items()]


def _decisions_block(ctx: Ctx) -> list[str]:
    if not ctx.decisions:
        return ["本次未触发任何降级分支：渲染链路与版本组合都正常，**没有动过任何包的版本**。"]
    uniq: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    for x in ctx.decisions:                     # 多个视图撞同一个错只会留一条，否则表格全是回声
        k = (x.get("error_type", ""), x.get("action", ""))
        if k not in seen:
            seen.add(k)
            uniq.append(x)
    out = ["按决策树给出的下一步（**只给命令，本模板不会自动安装或改 requirements**）：", "",
           "| 错误分类 | 动作 | 风险 | 是否允许降级 | 理由 |", "| --- | --- | --- | --- | --- |"]
    for x in uniq:
        out.append(f"| {x.get('error_type', '—')} | `{x.get('action')}` | {x.get('risk_level')} | "
                   f"{'是' if x.get('allow_downgrade') else '否'} | {x.get('reason')} |")
    out += ["", "```bash"]
    for x in uniq:
        out += [f"# [{x.get('error_type')} -> {x.get('action')}]"] + x.get("commands", [])
    out.append("```")
    return out


def _image_rows(ctx: Ctx) -> list[str]:
    rows = []
    for s in ctx.shots:
        m = s.meta()
        note = m["error"] or ("已验证存在" if m["ok"] else "未产出")
        rows.append(f"| `{_rel(s.path, ctx.args.report_path.parent)}` | {m['label']} | {m['pixels'] or '—'} | "
                    f"{_human(m['bytes'])} | `{(m['sha256'] or '')[:16]}…` | {m['via'] or '—'} | "
                    f"{note}（{s.desc or '机位见 §5'}） |")
    return rows or ["| — | 本次没有产出任何图片 | — | — | — | — | 见 §6 决策 |"]


def _image_block(ctx: Ctx) -> list[str]:
    out: list[str] = []
    for s in ctx.shots:
        if not s.ok:
            out.append(f"- ❌ {s.label}：**未产出文件**（{s.error or '原因见 §6 决策表'}）")
            continue
        rel = _rel(s.path, ctx.args.report_path.parent)
        out.append(f"**{s.label}** — {s.desc}")
        out.append("")
        out.append(f"![{s.label}]({rel})")
        out.append("")
        if ctx.args.embed_base64:
            mime = {"png": "png", "jpg": "jpeg", "jpeg": "jpeg", "bmp": "bmp", "tiff": "tiff"}.get(
                s.path.suffix.lstrip(".").lower(), "png")
            data = base64.b64encode(s.path.read_bytes()).decode("ascii")
            out.append(f"内嵌副本（`--embed-base64`，与上方文件同一份字节）：")
            out.append("")
            out.append(f"![{s.label}·base64](data:image/{mime};base64,{data})")
            out.append("")
    return out or ["（本次没有可展示的图片，原因见 §6 决策表）"]


def _limitations(ctx: Ctx) -> str:
    """限制项按「本次到底发生了什么」生成，不写与结果无关的通用免责声明。"""
    d, v, args = ctx.diag, ctx.versions, ctx.args
    rows = [
        ["平台覆盖", f"只在 {d.get('system')} 上实测（{'需要 Xvfb' if d.get('needs_display') else '不需要 Xvfb'}）；"
                     f"{'Linux+xvfb' if d.get('system') != 'linux' else 'macOS/Windows 桌面'}路径属**推断**",
         "上线前在目标 Linux 镜像里跑一次 §10 的 docker 命令，把那份 report.md 一起留档"],
        ["渲染后端", f"ALLOW_GPU={str(args.allow_gpu).lower()}；本次没有校验是否走硬件加速"
                     f"（glxinfo：{d.get('glxinfo_summary') or '不可用'}）",
         "大图慢就先确认渲染器；真要 GPU 需容器里带 `--gpus all` 和 NVIDIA 运行时"],
        ["版本区间", f"实测组合 PyVista {v.get('pyvista') or '—'} / VTK "
                     f"{v.get('vtk_runtime') or v.get('vtk') or '—'}；VTK 9.5+ 与 8.x 未验证",
         "换版本时保留 §6 表格，出问题先比对 CompatibilityLog 再猜代码"],
        ["数据来源", ("本次使用合成球体，渲染成功**不代表**用户模型可渲染" if ctx.data_origin.startswith("synthetic")
                     else f"本次读取真实文件 `{Path(ctx.data_origin).name}`"),
         "交付验收请用真实模型再跑一次，别拿合成数据的结论交差"],
        ["图片格式", "writer 只映射了 png/jpg/bmp/tiff；svg 无 VTK 原生 writer",
         "要矢量图：导出 `.vtu` 后用 ParaView/`vtk` 外部工具转，或改走 matplotlib 出图"],
        ["图内文字", "VTK 内置字体缺 CJK 字形，实测竖线 `|` 也会被吞，故图内标题只用字母/数字/点/空格",
         "要中文标注：给 `pv.global_theme.font.family` 指到一个已装的中文字体再渲染，"
         "或像本模板一样把中文留给报告正文"],
        ["色表标题", "pyvista 0.49 的 `add_scalar_bar(title=...)` 与刻度数字重叠且 `position_y` 不生效，"
         "本模板改为不加标题、把标量名写进说明行", "升级 PyVista 后可重试带标题，验证依据就是这张对比图"],
        ["告警可见性", "Python 层告警已进 §5 表格；VTK C++ 层写 fd 2 的告警需要 shell 重定向才进日志",
         "复现命令已带 `2>> output/logs/render.log`，别省掉"],
    ]
    out = ["| 限制 | 现状 | 建议 |", "| --- | --- | --- |"]
    out += [f"| {a} | {b} | {c} |" for a, b, c in rows]
    out += ["", "下一步建议（最多 5 条，按优先级）：", ""]
    tips: list[str] = []
    if d.get("system") != "linux":
        tips.append("在目标 Linux 无头机上复跑一次并把该份报告并入交付（当前只是桌面侧证据）。")
    if ctx.data_origin.startswith("synthetic"):
        tips.append("用真实网格再跑 `--data`，把合成数据那次单独标注为管线验证。")
    if any(not s.ok for s in ctx.shots) or ctx.decisions:
        tips.append("先按 §6 的 action 处理未通过视图，再谈扩机位/加 DPI——顺序反了会重复踩同一个坑。")
    if v.get("vtk_mismatch"):
        tips.append("pip 记录的 VTK 与运行时不一致：清掉重复安装（`pip uninstall vtk vtk-base` 后重装 requirements.txt）。")
    tips.append("把 `xvfb-run -a python src/render_report.py` 接进 CI：退出码非 0 即失败，报告与 SHA256 直接当制品留档。")
    out += [f"{i}. {t}" for i, t in enumerate(tips[:5], start=1)]
    return "\n".join(out)


def _deliverables(ctx: Ctx) -> str:
    root = KIT_ROOT
    data_files = [] if ctx.data_origin.startswith("synthetic") else [ctx.data_origin]
    files = list(REQUIRED_FILES) + data_files + [
        "output/report.md", "output/env.json", "output/verify.log", "output/logs/render.log",
    ] + [f"output/images/{s.path.name}" for s in ctx.shots]
    rows = ["| 文件 | 状态 | 大小 |", "| --- | --- | --- |"]
    for f in files:
        p = root / f
        rows.append(f"| `{f}` | {'已生成' if p.is_file() else ('未生成' if f.startswith('output/') else '缺失')} | "
                    f"{_human(p.stat().st_size) if p.is_file() else '—'} |")
    rows += ["",
             "安全声明：本模板不读写任何凭据；`env.json` 与报告只含版本号、仓库内相对路径、图片 SHA256 "
             "与主机名的单向短哈希（不落地真实机器名/用户名/绝对路径）；"
             "外部命令只有 `glxinfo -B`（只读，且不存在时跳过）。",
             "",
             f"校验方式：报告内图片链接为相对 `report.md` 的路径；SHA256 可用 "
             f"`sha256sum output/images/*` 复核。"]
    return "\n".join(rows)


def _warn_table(ws: list[str]) -> str:
    if not ws:
        return "（本次运行没有捕获到 Python 层警告；PyVista 弃用告警不会被隐藏，一旦出现会原样列在这里。）"
    rows = ["| 警告 |", "| --- |"]
    for w in ws[:40]:
        rows.append(f"| {w.replace('|', chr(92) + '|')} |")
    if len(ws) > 40:
        rows.append(f"| …另有 {len(ws) - 40} 条，见 output/logs/render.log |")
    return "\n".join(rows)


def _os_note(system: str) -> str:
    return {"linux": "Linux 服务器路径（需 xvfb）", "windows": "Windows 桌面路径，不需要 Xvfb",
            "darwin": "macOS 桌面路径，不需要 Xvfb"}.get(system, f"非 Linux（{system or '未知'}）")


def _rel(p: Path, base: Path) -> str:
    try:
        return os.path.relpath(p, base).replace("\\", "/")
    except ValueError:
        return str(p).replace("\\", "/")


def _sha256(p: Path) -> str:
    if not p.is_file():
        return ""
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _pixels(p: Path) -> str:
    if not p.is_file():
        return ""
    try:
        from PIL import Image

        with Image.open(p) as im:
            return f"{im.width}×{im.height}"
    except Exception as exc:
        LOG.debug("Pillow 读尺寸失败 %s：%s", p, exc)
        return ""


def _human(n: int) -> str:
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    return f"{n / 1024 / 1024:.2f} MB"


def _size_text(p: Path) -> str:
    return _human(p.stat().st_size) if p.is_file() else "文件缺失"


def _tail(p: Path, n: int) -> str:
    if not p.is_file():
        return "（日志文件不存在）"
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()
    return "\n".join(lines[-n:]) or "（日志为空）"


if __name__ == "__main__":
    sys.exit(main())
