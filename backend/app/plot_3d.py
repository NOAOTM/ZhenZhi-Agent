"""模块十二：科研级 3D 平滑曲面图 —— scipy 插值 + matplotlib 确定性渲染（链路 B）。

与模块十一（sd-cpp 文生图）的分工：
  链路 A / image_gen.py：概念图、示意图，扩散模型画出来的东西**没有可信坐标**；
  链路 B / 本文件：离散 (x,y,z) 点 -> griddata 插值平滑 -> plot_surface，同输入必同输出。
带坐标轴的科学图**禁止**走 sd-cpp，本文件也**绝不**碰 sd-cpp 的任何代码与配置。

渲染引擎由 SURFACE3D_ENGINE 选择（matplotlib | pyvista，默认 matplotlib）：两个引擎共用
同一条「清洗 -> 插值」数值链路，只换画法；pyvista 缺库或缺 libgl 时透明回落并在 note 留痕。
无头渲染的选型依据与实测报告在 tools/pyvista-headless/，接入说明在 docs/PYVISTA_HEADLESS.md。

三条活命约束（4 核 8G 无 GPU 容器）：
  1. `matplotlib.use("Agg")` 必须在 `import pyplot` 之前执行，否则无 display 直接崩；
  2. 每张图结束必须 `plt.close(fig)` 并释放大数组，否则连续请求把 8G 内存吃光；
  3. 网格分辨率与点数在进入渲染前就拦死（上限 200 / 20000），事后止损来不及。
"""
from __future__ import annotations

import asyncio
import logging
import math
import threading
import time
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from . import db, storage
from .auth import current_user

logger = logging.getLogger("keyan.plot_3d")
router = APIRouter()

# 依赖缺失时后端必须照常启动（老镜像没重装 scipy 也要能跑文生图），
# 只在真正调用 3D 接口时如实报错，而不是 import 阶段把整个 app 打死。
try:
    import matplotlib
    matplotlib.use("Agg")                       # 关键：无头环境，必须在 pyplot 之前
    import matplotlib.pyplot as plt
    import numpy as np
    from scipy.interpolate import griddata

    _HAVE_STACK = True
    _IMPORT_ERROR = ""
except Exception as exc:                        # ImportError / 原生库缺失都算
    _HAVE_STACK = False
    _IMPORT_ERROR = f"{type(exc).__name__}: {exc}"
    logger.error("3D 曲面渲染依赖不可用，/api/generate-3d-surface 将返回中文错误：%s", _IMPORT_ERROR)

# pyvista/VTK 是**可选**的第二引擎（SURFACE3D_ENGINE=pyvista）：老镜像没装也照常启动，
# 渲染时透明回落 matplotlib。探测放在模块级是有意的——import pyvista 会拉起整个 VTK，
# 每次请求再试一次会把 90 秒超时预算白吃掉，启动时一次性判定就够。
try:
    import pyvista as _pv

    _HAVE_PV = True
    _PV_IMPORT_ERROR = ""
    _PV_VERSION = str(getattr(_pv, "__version__", "") or "")
except Exception as exc:                        # 缺包 / 缺 libgl / VTK 自身崩，都按不可用处理
    _pv = None                                  # type: ignore[assignment]
    _HAVE_PV = False
    _PV_IMPORT_ERROR = f"{type(exc).__name__}: {exc}"
    _PV_VERSION = ""
    logger.info("pyvista 不可用，3D 曲面只用 matplotlib：%s", _PV_IMPORT_ERROR)

# 输入与资源的硬上限：越界的请求根本进不了 matplotlib
MIN_POINTS = 4
MAX_POINTS = 20000
MAX_GRID = 200
MIN_GRID = 8
DEFAULT_GRID = 120
_CHAIN = ("cubic", "linear", "nearest")         # 2.2 的降级链顺序
_ENGINES = ("matplotlib", "pyvista")            # SURFACE3D_ENGINE 的合法取值
_pv_probe: dict[str, Any] | None = None         # VTK 离屏窗口的一次性探测缓存

_cfg: dict[str, Any] = {"timeout": 90.0, "dpi": 300, "default_grid": DEFAULT_GRID,
                        "max_points": MAX_POINTS, "concurrency": 2,
                        "engine": "matplotlib", "engine_effective": "matplotlib",
                        "engine_note": ""}


def _resolve_engine(raw: Any) -> tuple[str, str, str]:
    """把 SURFACE3D_ENGINE 拆成（请求值 / 实际生效值 / 回落原因）三件套。

    必须三件都留痕：只报「配置了 pyvista」而实际用 matplotlib 画图，等于骗运维。
    """
    want = str(raw or "matplotlib").strip().lower()
    if want not in _ENGINES:
        return want, "matplotlib", (f"SURFACE3D_ENGINE={want or '（空）'} 不是合法取值"
                                    f"（可选 {'/'.join(_ENGINES)}），本次按 matplotlib 跑")
    if want == "pyvista" and not _HAVE_PV:
        return want, "matplotlib", (f"请求 pyvista 但导入失败，已回落 matplotlib"
                                    f"（{_PV_IMPORT_ERROR}）")
    return want, want, ""


def configure(settings) -> None:
    """lifespan 调用一次，把 .env 的 SURFACE3D_* 落到运行时参数上。"""
    global _cfg
    grid = int(getattr(settings, "surface3d_grid", DEFAULT_GRID) or DEFAULT_GRID)
    conc = int(min(4, max(1, int(getattr(settings, "surface3d_concurrency", 2) or 2))))
    want, eff, note = _resolve_engine(getattr(settings, "surface3d_engine", "matplotlib"))
    _cfg = {
        "timeout": float(max(10, int(getattr(settings, "surface3d_timeout", 90) or 90))),
        "dpi": int(min(600, max(80, int(getattr(settings, "surface3d_dpi", 300) or 300)))),
        "default_grid": min(MAX_GRID, max(MIN_GRID, grid)),
        "max_points": int(min(MAX_POINTS, max(64, int(getattr(settings, "surface3d_max_points",
                                                              MAX_POINTS) or MAX_POINTS)))),
        "concurrency": conc,
        "engine": want, "engine_effective": eff, "engine_note": note,
    }
    _gate.reset(conc)
    if note:
        logger.warning("3D 曲面引擎回落：%s", note)
    logger.info("3D 曲面渲染已配置 engine=%s(生效=%s) available=%s pyvista=%s "
                "timeout=%.0fs dpi=%d grid=%d 上限=%d 点/%d 并发",
                want, eff, _HAVE_STACK, _PV_VERSION or "未装",
                _cfg["timeout"], _cfg["dpi"], _cfg["default_grid"],
                _cfg["max_points"], _cfg["concurrency"])


def _pv_render_window(plotter) -> Any:
    """取渲染窗口对象：pyvista 0.49 里 render_window 是**属性**，老版本是方法。

    真 VTK 实测过：把它当方法调会 TypeError，探测失败 → 整条 pyvista 路径永远静默回落，
    这种「看起来兼容其实从没启用」的状态必须靠两种形态都接住来避免。
    """
    rw = getattr(plotter, "render_window", None)
    return rw() if callable(rw) else rw


def _pv_window_probe() -> dict:
    """一次性确认 VTK 真能建出离屏渲染窗口（缺 libgl 的镜像只会在这一步暴露）。

    结果缓存：建渲染窗口是几百毫秒的活儿，不能挂在 /health 的每次调用上。
    """
    global _pv_probe
    if _pv_probe is not None:
        return _pv_probe
    info: dict[str, Any] = {"window_ok": False, "window_type": "", "error": ""}
    if not _HAVE_PV:
        info["error"] = _PV_IMPORT_ERROR or "pyvista 未安装"
        _pv_probe = info
        return info
    plotter = None
    try:
        _pv.OFF_SCREEN = True                   # 与渲染路径同一口径，探测通过≈渲染可用
        plotter = _pv.Plotter(off_screen=True, window_size=(64, 64))
        win = _pv_render_window(plotter)
        if win is None:
            raise RuntimeError("Plotter 未暴露 render_window 公开属性")
        info["window_type"] = type(win).__name__
        info["window_ok"] = True
    except Exception as exc:
        info["error"] = f"{type(exc).__name__}: {exc}"
        logger.error("VTK 离屏渲染窗口探测失败，3D 曲面将回落 matplotlib：%s", info["error"])
    finally:
        if plotter is not None:
            try:
                plotter.close()
            except Exception:                   # 关不掉也不能把探测判成崩溃
                pass
    _pv_probe = info
    return info


def status() -> dict:
    probe = _pv_window_probe() if _cfg["engine_effective"] == "pyvista" else {}
    return {"engine": _cfg["engine"], "engine_effective": _cfg["engine_effective"],
            "engine_note": _cfg["engine_note"],
            "backend": "Agg", "available": _HAVE_STACK,
            "error": _IMPORT_ERROR, "timeout_seconds": int(_cfg["timeout"]),
            "dpi": _cfg["dpi"], "default_grid": int(_cfg["default_grid"]),
            "max_grid": MAX_GRID, "max_points": int(_cfg["max_points"]),
            "concurrency": int(_cfg["concurrency"]),
            # pyvista 侧只报能核实的事实：版本、能否建窗口、窗口类型。没探测过就留空。
            "pyvista_available": _HAVE_PV, "pyvista_version": _PV_VERSION,
            "pyvista_error": _PV_IMPORT_ERROR,
            "pyvista_window_ok": bool(probe.get("window_ok")) if probe else None,
            "pyvista_window_type": probe.get("window_type", "") if probe else "",
            # 容器里到底有没有吃到 fonts-noto-cjk，运维只需看 /health 这一个字段
            "cjk_font": _apply_fonts() if _HAVE_STACK else ""}


class SurfaceError(ValueError):
    """可以被翻译成中文提示的渲染失败——继承 ValueError 让 jobs 的 _run 也能收口。"""


class _EngineError(SurfaceError):
    """引擎本身的问题（库缺失、建不出渲染窗口、截图为空）——这类失败能被 matplotlib 兜底。

    数据问题仍然抛普通 SurfaceError：换引擎救不了坏数据，兜底只是把同一句错误再算一遍。
    """


# --------------------------------------------------------------------- 数值准备

def _prepare_surface(x, y, z, method: str, grid_resolution: int, cmap: str) -> dict[str, Any]:
    """引擎无关的数值段：清洗 -> 建网格 -> 插值降级链 -> 配色兜底。

    两个引擎必须共用这一段，否则同一个 CSV 在 matplotlib 和 pyvista 下会得到不同的曲面，
    用户就无从判断哪张才代表数据——换引擎只能换画法，不能换数值。
    """
    max_points = int(_cfg.get("max_points") or MAX_POINTS)
    xs, ys, zs, dropped = _clean(x, y, z, max_points)
    Xg, Yg = _grid(int(grid_resolution or _cfg["default_grid"]), xs, ys)
    Zg, used, filled, note = _interpolate(xs, ys, zs, Xg, Yg, method, max_points)
    # 三次样条在稀疏采样上会过冲（边界翘成"鳍"），画面平滑但不等于数据。
    # 与其悄悄换成 linear 假装没事，不如把风险写进 note 让用户自己决定。
    if used == "cubic" and len(xs) < 30:
        note = "；".join(v for v in (note, f"只有 {len(xs)} 个采样点，三次样条可能在边界过冲，"
                                        "建议改用 linear 或补采样") if v)
    cmap_used = str(cmap or "viridis")
    try:
        matplotlib.colormaps[cmap_used]
    except Exception:
        logger.warning("未知 colormap=%s，回退 viridis", cmap_used)
        cmap_used = "viridis"
        note = "；".join(v for v in (note, f"配色 {cmap} 不存在，已改用 viridis") if v)
    return {"xs": xs, "Xg": Xg, "Yg": Yg, "Zg": Zg, "method_used": used,
            "filled": int(filled), "dropped": int(dropped), "note": note,
            "cmap_used": cmap_used, "grid": int(grid_resolution or _cfg["default_grid"])}


# --------------------------------------------------------------------- 数据清洗

def _clean(x, y, z, max_points: int) -> tuple[Any, Any, Any, int]:
    """转 float64 -> 剔除 NaN/inf -> 去重（同 xy 取均值）-> 越界与退化判定。"""
    try:
        xs = np.asarray([float(v) for v in x], dtype=np.float64)
        ys = np.asarray([float(v) for v in y], dtype=np.float64)
        zs = np.asarray([float(v) for v in z], dtype=np.float64)
    except (TypeError, ValueError) as exc:
        raise SurfaceError("x/y/z 里存在无法转成数值的元素，请检查数据源") from exc
    if not (len(xs) == len(ys) == len(zs)):
        raise SurfaceError(f"三列长度不一致：x={len(xs)}、y={len(ys)}、z={len(zs)}")
    n_raw = int(len(xs))
    if n_raw == 0:
        raise SurfaceError("没有收到任何数据点")
    if n_raw > max_points:
        raise SurfaceError(f"数据点过多（{n_raw} > {max_points}），请先抽样或降维后再画 3D 曲面")

    keep = np.isfinite(xs) & np.isfinite(ys) & np.isfinite(zs)
    dropped = int(n_raw - int(keep.sum()))
    xs, ys, zs = xs[keep], ys[keep], zs[keep]
    if len(xs) < MIN_POINTS:
        raise SurfaceError(
            f"有效数据点只有 {len(xs)} 个（剔除空值/非数值 {dropped} 个），"
            f"3D 平滑曲面至少需要 {MIN_POINTS} 个不共面的点")

    pts = np.column_stack([xs, ys])
    uniq, inv = np.unique(pts, axis=0, return_inverse=True)
    inv = np.asarray(inv).ravel()      # numpy 2.x 对 axis=0 会把 inverse 返回成 (N,1)
    if len(uniq) != len(pts):
        # 重复坐标直接喂给 Delaunay 会报 "input is degenerate"，同名多值按均值合并最稳
        cnt = np.bincount(inv).astype(np.float64)
        zs = np.bincount(inv, weights=zs) / np.maximum(cnt, 1.0)
        xs, ys = uniq[:, 0], uniq[:, 1]
        dropped += int(len(pts) - len(uniq))
    if len(xs) < MIN_POINTS:
        raise SurfaceError(f"去重后只剩 {len(xs)} 个不同坐标，无法插值成曲面")

    span_x = float(xs.max() - xs.min())
    span_y = float(ys.max() - ys.min())
    if span_x <= 0 or span_y <= 0:
        raise SurfaceError("X 或 Y 方向只有一个取值（数据是一条线/一个点），构不成三维曲面")
    # 所有点几乎落在一条直线上时 Delaunay 三角化会退化，提前拦下比 Qhull 报错更快
    cx = xs - float(xs.mean())
    cy = ys - float(ys.mean())
    sx = float(np.sqrt((cx * cx).sum())) or 1.0
    sy = float(np.sqrt((cy * cy).sum())) or 1.0
    corr = float((cx * cy).sum() / (sx * sy))
    resid = float(np.sqrt(max(0.0, 1.0 - corr * corr)))
    if resid < 1e-6:
        raise SurfaceError("数据点在 X-Y 平面上共线，无法插值出曲面；请补充覆盖二维区域的采样点")
    return xs, ys, zs, dropped


def _grid(res: int, xs, ys) -> tuple[Any, Any]:
    r = int(res)
    if r < MIN_GRID or r > MAX_GRID:
        raise SurfaceError(f"网格分辨率必须在 {MIN_GRID}~{MAX_GRID} 之间（当前 {r}）")
    gx = np.linspace(float(xs.min()), float(xs.max()), r)
    gy = np.linspace(float(ys.min()), float(ys.max()), r)
    return np.meshgrid(gx, gy)


def _blend_exterior(Z: Any, mask: Any, iters: int = 30) -> Any:
    """把 nearest 填出来的分片常值台阶抹平，只动外推格，真实数据格一律保持原值。

    nearest 给凸包外网格点的是「最近采样点的值」，直接渲染会在边界立起垂直裙边——
    看着像数据，其实是填充伪影。这里对外推区做若干轮四邻域平均，让它连续地接在真实边界上；
    图注与 note 仍然如实标注「边界外为外推」，不把它包装成测量结果。
    """
    out = np.array(Z, dtype=np.float64, copy=True)
    for _ in range(iters):
        pad = np.pad(out, 1, mode="edge")
        nbr = (pad[:-2, 1:-1] + pad[2:, 1:-1] + pad[1:-1, :-2] + pad[1:-1, 2:]) * 0.25
        np.putmask(out, mask, nbr)
    return out


def _interpolate(xs, ys, zs, Xg, Yg, method: str,
                 max_points: int) -> tuple[Any, str, int, str]:
    """按 cubic -> linear -> nearest 降级，返回 (网格值, 实际方法, 外推点数, 备注)。

    griddata 只在数据凸包**内部**插值，凸包外一律 NaN；直接 plot_surface 会开出大片
    空洞甚至整面渲染失败，所以最后再用 nearest 只补 NaN 的位置（并在图注里说明边界外是外推）。
    """
    pts = np.column_stack([xs, ys])
    order = [method] + [m for m in _CHAIN if m != method]
    note = ""
    used = ""
    Zg = None
    last_exc: Exception | None = None
    for m in order:
        try:
            cand = griddata(pts, zs, (Xg, Yg), method=m)
        except Exception as exc:                    # QhullError / ValueError 都要接住
            last_exc = exc
            logger.warning("3D 插值 method=%s 失败，准备降级：%s: %s", m, type(exc).__name__, exc)
            continue
        good = int(np.isfinite(cand).sum())
        total = int(cand.size)
        # 命中率过低的 cubic（点少、近共面）不算成功；阈值取 30% 而不是 50%，
        # 否则「凸包恰好占包围盒一半」这类规整采样会被误判成失败，一路降到最难看的 nearest。
        if good >= max(1, int(total * 0.3)):
            Zg, used = cand, m
            if m != method:
                note = f"{method} 插值不可用，已自动降级为 {m}"
            break
        last_exc = SurfaceError(f"{m} 仅覆盖 {good}/{total} 个网格点，空洞过多")
        logger.warning("3D 插值 method=%s 命中率过低（%d/%d），准备降级", m, good, total)
    if Zg is None:
        raise SurfaceError("插值失败：数据点太少或几乎共面，无法生成平滑曲面"
                           + (f"（{type(last_exc).__name__}）" if last_exc else ""))

    holes = ~np.isfinite(Zg)
    filled = int(holes.sum())
    if filled:
        if used != "nearest":
            near = griddata(pts, zs, (Xg, Yg), method="nearest")
            Zg[holes] = near[holes]
            still = ~np.isfinite(Zg)
            if still.any():                          # nearest 理论能填满，填不满就退到均值
                Zg[still] = float(np.mean(zs))
                holes = still | holes
            Zg = _blend_exterior(Zg, holes)
        else:
            Zg[holes] = float(np.mean(zs))
        note = "；".join(v for v in (note, f"凸包外 {filled} 个网格点由 nearest 外推填充，"
                                        "仅用于画面连续，不可作科学解读") if v)
    return Zg, used, filled, note


# --------------------------------------------------------------------- 渲染

def generate_smooth_3d_surface(x, y, z, output_path,
                               method: str = "cubic",
                               grid_resolution: int = DEFAULT_GRID,
                               title: str = "", xlabel: str = "X", ylabel: str = "Y",
                               zlabel: str = "Z", cmap: str = "viridis",
                               view_elev: float = 28.0, view_azim: float = -60.0,
                               dpi: int | None = None) -> dict:
    """对离散 (x,y,z) 做插值平滑后用 matplotlib 渲染 3D 曲面，PNG 落到 output_path。

    返回 {"image_url", "grid_shape", "method_used", ...}；失败抛 SurfaceError（中文原因）。
    """
    if not _HAVE_STACK:
        raise SurfaceError("服务端缺少 scipy/numpy/matplotlib，请重建后端镜像后再试"
                           f"（导入错误：{_IMPORT_ERROR}）")
    t0 = time.monotonic()
    d = _prepare_surface(x, y, z, method, grid_resolution, cmap)
    Xg, Yg, Zg = d["Xg"], d["Yg"], d["Zg"]
    xs, used, filled = d["xs"], d["method_used"], d["filled"]
    note, cmap_used, dropped = d["note"], d["cmap_used"], d["dropped"]
    grid_resolution = d["grid"]

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    # 中文标题/轴标签没有 CJK 字体就是豆腐块，这里探测系统字体并如实写进 note
    font_ok = _apply_fonts()
    if not font_ok and any(v and any("\u4e00" <= ch <= "\u9fff" for ch in str(v))
                           for v in (title, xlabel, ylabel, zlabel)):
        note = "；".join(v for v in (note, "系统缺少中文字体（容器需安装 fonts-noto-cjk），"
                                        "图内中文标签可能显示为方框") if v)
    fig = None
    try:
        fig = plt.figure(figsize=(8, 6))
        ax = fig.add_subplot(111, projection="3d")
        surf = ax.plot_surface(
            Xg, Yg, Zg,
            rstride=1, cstride=1,
            cmap=cmap_used,
            antialiased=True,          # 抗锯齿：Origin 平滑观感的第一半
            edgecolor="none",          # 去网格描边线：第二半
            linewidth=0,
            alpha=1.0,
        )
        cbar = fig.colorbar(surf, ax=ax, shrink=0.6, aspect=15)
        if title:
            ax.set_title(str(title)[:80])
        ax.set_xlabel(str(xlabel or "X")[:40])
        ax.set_ylabel(str(ylabel or "Y")[:40])
        ax.set_zlabel(str(zlabel or "Z")[:40])
        cbar.set_label(str(zlabel or "Z")[:40])
        ax.view_init(elev=float(view_elev), azim=float(view_azim))
        caption = []
        if filled:
            caption.append(f"边界外为外推（{filled} 格）")
        if caption:
            # 图注只写这张图里能核实的事实（外推格数），插值选型建议留在 note；
            # 左上角是 3D 视图里唯一不会压住坐标轴标签文字的位置。
            ax.text2D(0.01, 0.97, "\n".join(caption), transform=ax.transAxes,
                      fontsize=7, color="#666666", va="top", ha="left")
        fig.savefig(out, dpi=int(dpi or _cfg["dpi"]), bbox_inches="tight")
    except SurfaceError:
        raise
    except Exception as exc:
        # 吞异常返回空 image_url 是本模块的红线，宁可让调用方拿到中文原因
        logger.exception("3D 曲面渲染失败：%s: %s", type(exc).__name__, exc)
        raise SurfaceError(f"3D 曲面渲染失败：{type(exc).__name__}: {exc}") from exc
    finally:
        if fig is not None:
            plt.close(fig)             # 不关图就会累积内存，连续 20 次请求必 OOM
        del Xg, Yg, Zg
    cost = time.monotonic() - t0
    if not out.is_file() or out.stat().st_size < 1024:
        raise SurfaceError("PNG 落盘校验失败，渲染未真正产出图片")

    name = out.name
    logger.info("3D 曲面完成 points=%d grid=%dx%d method=%s size=%s cost=%.2fs",
                len(xs), int(grid_resolution), int(grid_resolution), used,
                storage.human_size(out.stat().st_size), cost)
    return {
        "image_url": f"/api/images/{name}",
        "grid_shape": (int(grid_resolution), int(grid_resolution)),
        "method_used": used,
        "engine_used": "matplotlib",
        "points_used": int(len(xs)),
        "dropped_points": int(dropped),
        "extrapolated_cells": int(filled),
        "cmap_used": cmap_used,
        "note": note,
        "elapsed_seconds": round(cost, 2),
    }


# ------------------------------------------------------------- 引擎二：pyvista/VTK

_PV_MAX_WINDOW = (2400, 1800)       # VTK 的 window_size 就是真实像素，不像 matplotlib 还能靠 dpi 压


def _has_cjk(text: Any) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in str(text or ""))


def _pv_window_size(dpi: int | None) -> tuple[int, int]:
    """按 matplotlib 那套 8x6 英寸口径换算像素，再夹到显存/内存扛得住的范围。

    4 核 8G 无 GPU：300dpi 已经是 2400x1800，再大就是拿软渲染换 OOM。
    """
    d = int(dpi or _cfg["dpi"])
    return (max(640, min(_PV_MAX_WINDOW[0], int(8 * d))),
            max(480, min(_PV_MAX_WINDOW[1], int(6 * d))))


def _pv_camera(view_elev: float, view_azim: float, bounds, center) -> tuple[Any, ...]:
    """把 matplotlib 的 (elev, azim) 译成 VTK 的机位三元组，两个引擎视角对齐才可比。"""
    dx = max(float(bounds[1] - bounds[0]), 1e-6)
    dy = max(float(bounds[3] - bounds[2]), 1e-6)
    dz = max(float(bounds[5] - bounds[4]), 1e-6)
    dist = 2.6 * math.sqrt(dx * dx + dy * dy + dz * dz)      # 含 perspective 余量
    elev = math.radians(max(-89.0, min(89.0, float(view_elev))))
    azim = math.radians(float(view_azim))
    return (center[0] + dist * math.cos(elev) * math.cos(azim),
            center[1] + dist * math.cos(elev) * math.sin(azim),
            center[2] + dist * math.sin(elev))


def _pv_screenshot(plotter, out: Path) -> bool:
    """主路径 plotter.screenshot，失败再走 vtkWindowToImageFilter —— 与工具包 compat.py 同口径。

    两条路都不通就返回 False 并清掉半成品：宁可报「没出图」，也不留一张空 PNG 冒充成功。
    """
    try:
        out.unlink(missing_ok=True)
    except OSError:
        pass
    try:
        plotter.screenshot(str(out))
    except Exception as exc:
        logger.warning("plotter.screenshot 失败，改用 VTK 原生取图：%s: %s", type(exc).__name__, exc)
    if out.is_file() and out.stat().st_size > 1024:
        return True
    try:
        from vtkmodules.vtkIOImage import vtkPNGWriter
        from vtkmodules.vtkRenderingCore import vtkWindowToImageFilter

        plotter.render()
        w2i = vtkWindowToImageFilter()
        w2i.SetInput(_pv_render_window(plotter))
        w2i.ReadFrontBufferOff()                # 离屏必须读后台缓冲，否则拿到空白（工具包同口径）
        w2i.Update()
        writer = vtkPNGWriter()
        writer.SetFileName(str(out))
        writer.SetInputConnection(w2i.GetOutputPort())
        writer.Write()
    except Exception as exc:
        logger.error("VTK 原生取图同样失败：%s: %s", type(exc).__name__, exc)
    if out.is_file() and out.stat().st_size > 1024:
        return True
    try:
        out.unlink(missing_ok=True)             # 0 字节的半成品不能留在 /data/images 里当产物
    except OSError:
        pass
    return False


def _pv_text_font() -> str:
    """给 VTK 的 2D 文字找一个真实存在的中文字体**文件**，返回路径（空串=没有）。

    真 VTK 实测（pyvista 0.49.3 / VTK 9.7）：
      * `global_theme.font.family = "Microsoft YaHei"` 直接 ValueError——族名只认 arial/courier/times；
      * `show_bounds(xtitle="水胶比")` 不报错但汉字整段消失（VTK 轴标题走受限族名）；
      * `add_text(..., font_file=<ttf 路径>)` 汉字完整渲染。
    所以中文只能走 font_file，且轴标题必须挪到顶部的 add_text 行里。
    """
    name = _apply_fonts()                       # matplotlib 侧已经扫过一遍，别重复扫
    if not name:
        return ""
    try:
        from matplotlib import font_manager

        path = Path(font_manager.findfont(font_manager.FontProperties(family=name),
                                         fallback_to_default=False))
    except Exception as exc:
        logger.warning("解析不到中文字体文件，3D 图内只用 ASCII 标注：%s: %s",
                       type(exc).__name__, exc)
        return ""
    return str(path) if path.is_file() else ""


def generate_smooth_3d_surface_pyvista(x, y, z, output_path,
                                       method: str = "cubic",
                                       grid_resolution: int = DEFAULT_GRID,
                                       title: str = "", xlabel: str = "X", ylabel: str = "Y",
                                       zlabel: str = "Z", cmap: str = "viridis",
                                       view_elev: float = 28.0, view_azim: float = -60.0,
                                       dpi: int | None = None) -> dict:
    """同一份数值准备，改用 VTK 离屏渲染成 PNG；返回结构与 matplotlib 版完全同形。

    引擎侧的任何失败都抛 _EngineError，交给 render_surface 兜底回 matplotlib——
    数值段失败（数据不够、越界）抛 SurfaceError，那种问题换引擎也解决不了。
    """
    if not _HAVE_PV:
        raise _EngineError(f"pyvista 不可用（{_PV_IMPORT_ERROR}）")
    t0 = time.monotonic()
    d = _prepare_surface(x, y, z, method, grid_resolution, cmap)
    Xg, Yg, Zg = d["Xg"], d["Yg"], d["Zg"]
    xs, used, filled = d["xs"], d["method_used"], d["filled"]
    note, cmap_used, dropped = d["note"], d["cmap_used"], d["dropped"]
    grid_resolution = d["grid"]

    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    probe = _pv_window_probe()
    if not probe["window_ok"]:
        raise _EngineError(f"VTK 建不出离屏渲染窗口（{probe['error'] or probe['window_type']}）")

    font_file = _pv_text_font()
    cjk_ok = bool(font_file)
    if not cjk_ok and any(_has_cjk(v) for v in (title, xlabel, ylabel, zlabel)):
        note = "；".join(v for v in (note, "系统里没有可用的中文字体文件（容器需安装 fonts-noto-cjk），"
                                        "3D 图内标注已改用英文，中文标签见图片说明") if v)

    def _axis(value: Any, dflt: str) -> str:
        """轴标题只能用 ASCII：show_bounds 没有 font_file 通道，汉字在那里会被整段丢掉。"""
        s = str(value or dflt)[:40]
        return s if not _has_cjk(s) else dflt

    def _name(value: Any) -> str:
        return str(value or "")[:24]

    plotter = None
    try:
        _pv.OFF_SCREEN = True                                  # 声明一：全局开关
        mesh = _pv.StructuredGrid(Xg, Yg, Zg)
        # 标量数组名固定用 ASCII 的 "Z"：色表标题就是数组名，中文会渲染成空白（工具包实测）。
        mesh["Z"] = np.asarray(Zg, dtype=np.float64).ravel()
        plotter = _pv.Plotter(off_screen=True, window_size=_pv_window_size(dpi))   # 声明二
        try:
            plotter.add_mesh(mesh, scalars="Z", cmap=cmap_used, show_edges=False,
                             show_scalar_bar=False, lighting=True)
        except Exception as exc:
            raise _EngineError(f"pyvista 配色 {cmap_used} 不被接受：{type(exc).__name__}: {exc}") from exc
        # 色表竖排放右侧：默认的底部横条会压住 Z 轴刻度（实测），
        # 且不加标题——0.49 的 add_scalar_bar(title=...) 会把标题画进刻度数字同一行（工具包实测）
        plotter.add_scalar_bar(vertical=True, position_x=0.90, position_y=0.20,
                               height=0.6, n_labels=5)
        # pyvista 0.49 没有 add_bounds_axes，轴与刻度走 show_bounds；
        # location="outer" 把轴推到包围盒外侧，否则刻度数字会压在曲面上（实测重叠不可读）
        plotter.show_bounds(xtitle=_axis(xlabel, "X"), ytitle=_axis(ylabel, "Y"),
                            ztitle=_axis(zlabel, "Z"), fmt="%.3g", location="outer")
        caps: list[str] = []
        if title and (cjk_ok or not _has_cjk(title)):
            # 没中文字体时 VTK 把汉字画成空白，宁可不写标题，也不留一行看不懂的方块
            caps.append(str(title)[:80])
        if cjk_ok:
            # 中文轴名挪进顶部文字行：add_text 有 font_file 通道，show_bounds 没有
            pairs = [f"{a}={_name(v)}" for a, v in
                     (("X", xlabel), ("Y", ylabel), ("Z", zlabel)) if _has_cjk(v)]
            if pairs:
                caps.append("   ".join(pairs))
        if filled:
            caps.append(f"边界外 {filled} 格为外推" if cjk_ok else f"extrapolated: {filled} cells")
        text = "\n".join(caps)
        if text:
            kw = {"font_file": font_file} if font_file else {}
            plotter.add_text(text, position="upper_edge", font_size=13, color="#222222", **kw)
        bounds = list(mesh.bounds)
        center = ((bounds[0] + bounds[1]) / 2, (bounds[2] + bounds[3]) / 2,
                  (bounds[4] + bounds[5]) / 2)
        plotter.camera_position = _pv_camera(view_elev, view_azim, bounds, center)
        plotter.reset_camera()
        if not _pv_screenshot(plotter, out):                   # 声明三：只走 screenshot/原生取图，绝不 plot()
            raise _EngineError("pyvista 未产出非空 PNG（screenshot 与 VTK 原生取图都失败）")
    except SurfaceError:
        raise
    except Exception as exc:
        raise _EngineError(f"pyvista 渲染失败：{type(exc).__name__}: {exc}") from exc
    finally:
        if plotter is not None:
            try:
                plotter.close()
            except Exception as exc:
                logger.warning("pyvista Plotter 关闭异常（不影响已产出的图）：%s: %s",
                               type(exc).__name__, exc)
        del Xg, Yg, Zg

    cost = time.monotonic() - t0
    if not out.is_file() or out.stat().st_size < 1024:
        raise _EngineError("pyvista 的 PNG 落盘校验失败，渲染未真正产出图片")
    logger.info("3D 曲面完成 engine=pyvista points=%d grid=%dx%d method=%s size=%s cost=%.2fs",
                len(xs), grid_resolution, grid_resolution, used,
                storage.human_size(out.stat().st_size), cost)
    return {
        "image_url": f"/api/images/{out.name}",
        "grid_shape": (int(grid_resolution), int(grid_resolution)),
        "method_used": used,
        "engine_used": "pyvista",
        "points_used": int(len(xs)),
        "dropped_points": int(dropped),
        "extrapolated_cells": int(filled),
        "cmap_used": cmap_used,
        "note": note,
        "elapsed_seconds": round(cost, 2),
    }


# --------------------------------------------------------------------- 数据入口

def xyz_from_rows(rows: list[dict], x_col: str = "", y_col: str = "",
                  z_col: str = "", max_points: int | None = None) -> dict:
    """从 CSV 行里取三条数值列，供 /api/jobs(kind=surface3d) 与科研绘图共用。

    指定了列名就严格按列名取；没指定时自动挑三个「整列都是数值」的列，只有两个数值列
    就把首个文本列按出现顺序编码成 X（分类变量的常规画法），并在 note 里说清是编码值。
    """
    cap = int(max_points or _cfg.get("max_points") or MAX_POINTS)
    if not rows:
        raise SurfaceError("没有可读取的数据行")
    cols = [c for c in (rows[0].keys() if rows else []) if c]
    if len(cols) < 3:
        raise SurfaceError(f"3D 曲面需要 X/Y/Z 三列，当前只有 {len(cols)} 列：{', '.join(cols)}")

    def numeric(name: str) -> list[float] | None:
        vals: list[float] = []
        for r in rows:
            try:
                f = float(str(r.get(name)).strip())
            except (TypeError, ValueError):
                return None
            if not math.isfinite(f):
                return None
            vals.append(f)
        return vals

    asked = {"x": (x_col or "").strip(), "y": (y_col or "").strip(), "z": (z_col or "").strip()}
    for axis, col in asked.items():
        if col and col not in cols:
            raise SurfaceError(f"列不存在：{col}（{axis.upper()} 轴）；可用列：{', '.join(cols)}")

    nums = [c for c in cols if numeric(c) is not None]
    txts = [c for c in cols if c not in nums]

    def encode(name: str) -> list[float]:
        """分类列按首次出现顺序编码为 0,1,2…（样本名/组别当 X 轴时的常规做法）。"""
        seen: dict[str, int] = {}
        return [float(seen.setdefault(str(r.get(name)), len(seen))) for r in rows]

    auto = list(asked.values())
    taken = {v for v in auto if v}
    coded: list[str] = []
    for i, axis in enumerate(("x", "y", "z")):
        if auto[i]:
            continue
        pool = [c for c in nums if c not in taken]
        if pool:
            auto[i] = pool[0]
            taken.add(pool[0])
        elif axis == "x" and len(nums) >= 2 and txts:
            # 长表（样品名 + 两个数值列）很常见：X 用分类列编码，Y/Z 必须是真实数值
            auto[i] = txts[0]
            taken.add(txts[0])
            coded.append(txts[0])
        else:
            raise SurfaceError(
                f"没有合适的列可作为 {axis.upper()} 轴：完整数值列只有 {len(nums)} 个"
                f"（{', '.join(nums) or '无'}），请显式指定 x_col/y_col/z_col")

    data: dict[str, list[float]] = {}
    for axis, col in zip(("x", "y", "z"), auto):
        vals = numeric(col)
        if vals is None:
            if axis == "z":
                raise SurfaceError(f"Z 轴必须是完整数值列，「{col}」含空值或非数值")
            data[axis] = encode(col)
            if col not in coded:
                coded.append(col)
        else:
            data[axis] = vals

    n = len(data["x"])
    if n > cap:
        raise SurfaceError(f"数据点过多（{n} > {cap}），请先抽样后再画 3D 曲面")
    labels = (auto[0], auto[1], auto[2])
    note = f"轴映射：{labels[0]}(X) / {labels[1]}(Y) / {labels[2]}(Z)"
    if coded:
        note += f"；其中「{'、'.join(coded)}」按出现顺序编码为 0,1,2…，不是真实物理量"
    return {"x": data["x"], "y": data["y"], "z": data["z"],
            "columns": {"x": labels[0], "y": labels[1], "z": labels[2]},
            "rows": n, "note": note}


# --------------------------------------------------------------------- 路由（同步）

class Surface3DRequest(BaseModel):
    x: list[float] = Field(default_factory=list, description="离散点的 X 坐标序列")
    y: list[float] = Field(default_factory=list, description="离散点的 Y 坐标序列")
    z: list[float] = Field(default_factory=list, description="离散点的 Z 数值序列")
    method: Literal["cubic", "linear", "nearest"] = "cubic"
    grid_resolution: int = Field(default=DEFAULT_GRID, description="规则网格边长，上限 200")
    title: str = Field(default="", max_length=80)
    xlabel: str = Field(default="X", max_length=40)
    ylabel: str = Field(default="Y", max_length=40)
    zlabel: str = Field(default="Z", max_length=40)
    cmap: str = Field(default="viridis", max_length=40)
    view_elev: float = Field(default=28.0, ge=-90.0, le=90.0)
    view_azim: float = Field(default=-60.0, ge=-360.0, le=360.0)


class Surface3DResponse(BaseModel):
    ok: bool = False
    image_url: str = ""
    method_used: str = ""
    grid_shape: list[int] = Field(default_factory=list)
    points_used: int = 0
    extrapolated_cells: int = 0
    note: str = ""
    elapsed_seconds: float = 0.0
    id: str = ""
    error: str = ""


def _image_name(uid: str) -> str:
    return f"{int(time.time())}-{(uid or 'anon')[:8]}-{uuid.uuid4().hex[:6]}.png"


async def render_surface(uid: str, req: Surface3DRequest) -> dict:
    """同步接口的执行体：入参前置拦截 -> 线程池渲染 -> 落 /data/images -> 记历史。

    只有一处真正调用 generate_smooth_3d_surface，jobs 里的 kind=surface3d 也复用本函数，
    避免两条链路各自演化出不同的护栏。
    """
    if not _HAVE_STACK:
        raise SurfaceError("服务端缺少 scipy/numpy/matplotlib，请重建后端镜像后再试"
                           f"（导入错误：{_IMPORT_ERROR}）")
    _check_payload(req)
    name = _image_name(uid)
    path = storage.images_dir() / name

    def _run() -> dict:
        # 闸门在工作线程里：超时后线程仍会跑完，靠排队而不是靠杀线程兜底
        kwargs = dict(method=req.method, grid_resolution=int(req.grid_resolution),
                      title=req.title, xlabel=req.xlabel, ylabel=req.ylabel,
                      zlabel=req.zlabel, cmap=req.cmap,
                      view_elev=req.view_elev, view_azim=req.view_azim)
        with _gate:
            if _cfg["engine_effective"] != "pyvista":
                return generate_smooth_3d_surface(req.x, req.y, req.z, path, **kwargs)
            try:
                return generate_smooth_3d_surface_pyvista(req.x, req.y, req.z, path, **kwargs)
            except _EngineError as exc:
                # 兜底必须留痕：图确实是 matplotlib 画的，就不能对外说成 pyvista 出的图
                logger.error("pyvista 渲染未成功，已回落 matplotlib：%s", exc)
                try:
                    path.unlink(missing_ok=True)
                except OSError:
                    pass
                info = generate_smooth_3d_surface(req.x, req.y, req.z, path, **kwargs)
                info["engine_fallback_reason"] = str(exc)[:200]
                info["note"] = "；".join(v for v in (
                    info.get("note"),
                    f"pyvista 引擎本次不可用（{str(exc)[:120]}），已改用 matplotlib 出图") if v)
                return info

    timeout = float(_cfg["timeout"])
    n = len(req.x or [])
    try:
        info = await asyncio.wait_for(asyncio.to_thread(_run), timeout=timeout)
    except asyncio.TimeoutError:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        logger.error("3D 曲面渲染超过 %.0fs 未完成 grid=%d points=%d", timeout,
                     req.grid_resolution, n)
        raise SurfaceError(f"渲染超时（超过 {timeout:.0f} 秒），请降低网格分辨率或减少数据点") from None
    except SurfaceError:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    except Exception as exc:
        logger.exception("3D 曲面渲染出现未预期异常：%s: %s", type(exc).__name__, exc)
        raise SurfaceError(f"渲染失败：{type(exc).__name__}: {exc}") from exc

    try:
        size = path.stat().st_size
    except OSError:
        size = 0
    label = (req.title or f"3D 曲面 · {info['method_used']} · {info['points_used']} 点")[:200]
    try:
        rec = db.add_image(uid, label, name, size)
        info["id"] = rec["id"]
    except Exception as exc:                 # 历史写失败不能把已经画好的图判成失败
        logger.error("3D 曲面写入历史失败：%s: %s", type(exc).__name__, exc)
    info["ok"] = True
    return info


class _Gate:
    """限制同时进入 matplotlib 的渲染数（4 核 8G：两个 200x200 曲面已经够呛）。

    必须跨请求生效：asyncio 信号量只约束协程，而超时后仍在跑的工作线程不受它管，
    用线程信号量才能真的挡住堆积。
    """

    def __init__(self) -> None:
        self._sem = threading.BoundedSemaphore(2)
        self._n = 2

    def reset(self, size: int) -> None:
        size = max(1, min(4, int(size)))
        if size != self._n:
            self._sem = threading.BoundedSemaphore(size)
            self._n = size

    def __enter__(self) -> None:
        self._sem.acquire()

    def __exit__(self, *exc) -> None:
        self._sem.release()


_gate = _Gate()


# 图里的标题/轴标签大概率是中文，容器装了 fonts-noto-cjk 才有字形；
# 本机或精简镜像里没有时 matplotlib 只会悄悄画豆腐块，所以必须探测并如实告诉用户。
_CJK_CANDIDATES = ("Noto Sans CJK SC", "Noto Sans SC", "Source Han Sans SC",
                   "WenQuanYi Zen Hei", "WenQuanYi Micro Hei", "Microsoft YaHei",
                   "SimHei", "PingFang SC")
_cjk_font: str | None = None


_WEIGHT_ALIAS = {"hairline": 0, "thin": 100, "extralight": 200, "ultralight": 200,
                 "light": 300, "book": 350, "normal": 400, "regular": 400,
                 "medium": 500, "mediumbold": 600, "demibold": 600, "semibold": 600,
                 "bold": 700, "extrabold": 800, "ultrabold": 800, "black": 900,
                 "heavy": 900}


def _weight_num(w: Any) -> int:
    try:
        return int(float(w))
    except (TypeError, ValueError):
        return _WEIGHT_ALIAS.get(str(w).strip().lower(), 0)


def _pick_cjk() -> str:
    """挑一个能按 normal 字重解析出来的中文字体，返回名字（空串=没有）。

    只有瘦身字重（如 Noto Sans SC 可变字体的 Thin 实例）时，matplotlib 会打
    "Failed to find font weight normal" 然后悄悄用细体：字形还在，但字重不对。
    所以先要 400 字重的族，全都没有才退而求其次接受细体，而不是误报「没有中文字体」。
    """
    try:
        from matplotlib import font_manager
    except Exception as exc:
        logger.warning("扫描系统中文字体失败，按无 CJK 字体处理：%s: %s",
                       type(exc).__name__, exc)
        return ""

    def key(p: Any) -> str:
        # findfont 回的是 FontPath（str 子类），和 ttflist 里的 fname 未必同一实例；
        # 统一成小写正斜杠字符串再比，否则路径大小写差异会把可用字体误判成没有。
        return str(p or "").replace("\\", "/").lower()

    by_file: dict[str, set[str]] = {}
    regular: set[str] = set()
    for f in font_manager.fontManager.ttflist:
        by_file.setdefault(key(f.fname), set()).add(f.name)
        if _weight_num(getattr(f, "weight", 0)) == 400:
            regular.add(f.name)
    thin_hit = ""
    # 探测本身会让 matplotlib 为“只有细字重的可变字体”打 WARNING；结论我们已经自己判定，
    # 这里把 font_manager 的日志临时提到 ERROR，免得每次渲染前都刷无用告警。
    fm_log = logging.getLogger("matplotlib.font_manager")
    prev_level = fm_log.level
    fm_log.setLevel(logging.ERROR)
    try:
        for name in _CJK_CANDIDATES:
            try:
                path = font_manager.findfont(
                    font_manager.FontProperties(family=name, weight="normal"),
                    fallback_to_default=False)
            except Exception:
                continue
            if name not in by_file.get(key(path), ()):
                continue                        # 解析到了别的字体文件，等于没装
            if name in regular:
                return name
            thin_hit = thin_hit or name
    finally:
        fm_log.setLevel(prev_level)
    return thin_hit


def _apply_fonts() -> str:
    """把系统里真实存在的中文字体排到 sans-serif 队首，返回用到的字体名（空串=没有）。"""
    global _cjk_font
    if _cjk_font is None:
        _cjk_font = _pick_cjk()
        if not _cjk_font:
            logger.error("未找到中文字体（容器需安装 fonts-noto-cjk），"
                         "3D 曲面图的中文标题与轴标签会显示为方框")
    plt.rcParams["font.sans-serif"] = ([_cjk_font] if _cjk_font else []) + ["DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    return _cjk_font or ""


def _check_payload(req: Surface3DRequest) -> None:
    """进 matplotlib 之前的前置拦截：越界一律 SurfaceError（路由翻成 422，任务直接失败）。

    这些上限是 4 核 8G 机器的命门——200x200 网格已经 4 万个插值点，
    放任前端传 2000x2000 就是把整台 ECS 打死，所以必须拦在渲染之前而不是超时之后。
    """
    if not _HAVE_STACK:
        raise SurfaceError("服务端缺少 scipy/numpy/matplotlib，请重建后端镜像后再试"
                           f"（导入错误：{_IMPORT_ERROR}）")
    nx, ny, nz = len(req.x or []), len(req.y or []), len(req.z or [])
    if nx == 0 and ny == 0 and nz == 0:
        raise SurfaceError("没有收到任何数据点：请上传 CSV 或直接粘贴 x/y/z 三列数值")
    if not (nx == ny == nz):
        raise SurfaceError(f"x/y/z 三列长度必须一致：x={nx}、y={ny}、z={nz}")
    if nz < MIN_POINTS:
        raise SurfaceError(f"至少需要 {MIN_POINTS} 个 (x,y,z) 数据点才能插值出曲面（当前 {nz} 个）")
    if nz > int(_cfg.get("max_points") or MAX_POINTS):
        raise SurfaceError(f"数据点过多（{nz} > {_cfg['max_points']}），"
                           f"请先抽样或减少采样密度，再画 3D 曲面")
    if not MIN_GRID <= int(req.grid_resolution) <= MAX_GRID:
        raise SurfaceError(f"grid_resolution 必须在 {MIN_GRID}~{MAX_GRID} 之间"
                           f"（默认 {DEFAULT_GRID}；4 核机器建议不超过 160）")


@router.post("/api/generate-3d-surface",
             summary="离散点插值平滑并渲染科研级 3D 曲面（scipy + matplotlib，非 sd-cpp）",
             response_model=Surface3DResponse)
async def generate_3d_surface(req: Surface3DRequest, request: Request):
    """同步接口（渲染本身是秒级任务）：入参越界走 422 中文，渲染失败走 200 + error。

    为什么同步是安全的：`_check_payload` 在进 matplotlib 之前就把点数、网格、列数拦死，
    线程再被 `asyncio.wait_for` 判超时也不会失控堆积——`_gate` 限死了同时在渲染的数量，
    排队请求只会被延后，绝不会把 8G 机器打成 OOM。需要断线恢复/折叠面板时，用
    `POST /api/jobs {kind:"surface3d"}`（同一个 render_surface），两种入口产出完全一致。
    """
    u = current_user(request)
    try:
        _check_payload(req)
    except SurfaceError as exc:
        raise HTTPException(422, str(exc)) from None
    try:
        info = await render_surface(u["id"], req)
    except SurfaceError as exc:
        logger.error("3D 曲面未产出：%s", exc)
        return Surface3DResponse(ok=False, error=str(exc))
    return Surface3DResponse(
        ok=True, image_url=info["image_url"], method_used=info["method_used"],
        grid_shape=[int(info["grid_shape"][0]), int(info["grid_shape"][1])],
        points_used=info["points_used"], extrapolated_cells=info["extrapolated_cells"],
        note=info["note"], elapsed_seconds=info["elapsed_seconds"], id=info.get("id", ""))
