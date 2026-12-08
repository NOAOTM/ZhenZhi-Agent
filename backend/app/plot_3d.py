"""模块十二：科研级 3D 平滑曲面图 —— scipy 插值 + matplotlib 确定性渲染（链路 B）。

与模块十一（sd-cpp 文生图）的分工：
  链路 A / image_gen.py：概念图、示意图，扩散模型画出来的东西**没有可信坐标**；
  链路 B / 本文件：离散 (x,y,z) 点 -> griddata 插值平滑 -> plot_surface，同输入必同输出。
带坐标轴的科学图**禁止**走 sd-cpp，本文件也**绝不**碰 sd-cpp 的任何代码与配置。

渲染引擎由 SURFACE3D_ENGINE 选择（matplotlib | pyvista，默认 matplotlib）：两个引擎共用
同一条「清洗 -> 分带插值」数值链路，只换画法；pyvista 缺库或缺 libgl 时透明回落并在 note 留痕。
`views` 三种口径：`single` 一张平滑曲面、`triptych` 三画面合成一张、
`gallery`（接口默认）同一份插值结果输出「平滑曲面 / 等高线投影 / 线框」**三张独立 PNG**；
一次到底产出了几张，只看返回值里的 `charts` 数组，不要拿 views 字符串反推。
`exports=["svg","pdf"]` 追加矢量下载件（组图模式只对第 1 张生效）。
无头渲染的选型依据与实测报告在 tools/pyvista-headless/，接入说明在 docs/PYVISTA_HEADLESS.md。

三条活命约束（4 核 8G 无 GPU 容器）：
  1. `matplotlib.use("Agg")` 必须在 `import pyplot` 之前执行，否则无 display 直接崩；
  2. 每张图结束必须 `plt.close(fig)` 并释放大数组，否则连续请求把 8G 内存吃光；
  3. 网格分辨率与点数在进入渲染前就拦死（上限 200 / 20000），事后止损来不及。
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import re
import threading
import time
import uuid
import warnings
from pathlib import Path
from typing import Any, Iterator, Literal

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from . import db, excel_tool, storage
from . import font_gate as _font_gate
from .auth import current_user

# 字体候选表与字形探针只有一个来源（app.font_gate），docker build 闸门与本模块共用
_CJK_CANDIDATES = _font_gate.CJK_CANDIDATES
_GLYPH_SAMPLE = _font_gate.GLYPH_SAMPLE

logger = logging.getLogger("keyan.plot_3d")
router = APIRouter()

# 依赖缺失时后端必须照常启动（老镜像没重装 scipy 也要能跑文生图），
# 只在真正调用 3D 接口时如实报错，而不是 import 阶段把整个 app 打死。
try:
    import matplotlib
    matplotlib.use("Agg")                       # 关键：无头环境，必须在 pyplot 之前
    import matplotlib.pyplot as plt
    import numpy as np
    import scipy
    from scipy.interpolate import CloughTocher2DInterpolator, RBFInterpolator, griddata
    from scipy.spatial import Delaunay, QhullError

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
# 「至少几个点才算数值列」与选表判据必须是同一个数（定义在 excel_tool，它不依赖本模块）
MIN_POINTS = excel_tool.MIN_PLOT_POINTS
MAX_POINTS = 20000
MAX_GRID = 200
MIN_GRID = 8
DEFAULT_GRID = 120
_CHAIN = ("cubic", "rbf", "linear", "nearest")   # 分带降级链顺序（rbf 是服务端自动档，不开放给用户选）
_METHODS = ("cubic", "linear", "nearest")        # 用户在请求里能选的方法
_ENGINES = ("matplotlib", "pyvista")            # SURFACE3D_ENGINE 的合法取值
_VIEWS = ("single", "triptych", "gallery")     # 单视图 / 三联合成图 / 三张独立图（供挑选）
_GALLERY: tuple[tuple[str, str], ...] = (      # (键, 图内与前端卡片都用的中文名)
    ("smooth", "平滑曲面"), ("contour", "等高线投影"), ("wireframe", "线框"))
_EXPORT_FMT = ("svg", "pdf")                    # 矢量下载格式；PNG 是主图，不在此列
_EXPORT_TYPE = {"svg": "image/svg+xml", "pdf": "application/pdf"}
_CONTOUR_LEVELS = 12                            # 等高线条数，两个引擎用同一个数才可比
_N_COLORS = 256                                 # 连续色标：≥64 才会出现分层色带（方块观感的成因之一）
# Qhull 的剖分判据是纯几何的，坐标尺度失衡（x 跨 1e6、y 跨 1e-3）时会退化甚至直接报 QH6154。
# 先把 (x,y) 归一化到 [0,1] 再剖分，Qbb Qc Qz 让 Qhull 按输入范围缩放并保留共面/窄形信息。
_QHULL_OPTS = "Qbb Qc Qz"
# 全局 RBF 要解稠密线性方程组：O(N³) 计算、O(N²) 内存，4 核 8G 上 1500 点已经是要命的量级。
_RBF_MAX_POINTS = 1500
_RBF_KERNEL = "thin_plate_spline"
_RBF_SMOOTHING = 1e-6                           # 几乎不抹平：这是插值自检，不是拟合平滑
_RBF_DEGREE = 1                                 # 一元多项式尾部，薄板样条的推荐值
_HOLDOUT_SEED = 20261207                        # 固定种子：同输入必同输出，自检数字也得可复现
_HOLDOUT_MIN = 12                               # 少于这个点数，留 20% 出来的误差没有统计意义
_pv_probe: dict[str, Any] | None = None         # VTK 离屏窗口的一次性探测缓存

_cfg: dict[str, Any] = {"timeout": 90.0, "dpi": 300, "default_grid": DEFAULT_GRID,
                        "max_points": MAX_POINTS, "concurrency": 2,
                        "engine": "matplotlib", "engine_effective": "matplotlib",
                        "engine_note": "", "rbf": "auto"}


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
    rbf = str(getattr(settings, "surface3d_rbf", "auto") or "auto").strip().lower()
    if rbf not in ("auto", "off"):
        note = "；".join(v for v in (note, f"SURFACE3D_RBF={rbf} 不是合法取值，按 auto 跑") if v)
        rbf = "auto"
    _cfg = {
        "timeout": float(max(10, int(getattr(settings, "surface3d_timeout", 90) or 90))),
        "dpi": int(min(600, max(80, int(getattr(settings, "surface3d_dpi", 300) or 300)))),
        "default_grid": min(MAX_GRID, max(MIN_GRID, grid)),
        "max_points": int(min(MAX_POINTS, max(64, int(getattr(settings, "surface3d_max_points",
                                                              MAX_POINTS) or MAX_POINTS)))),
        "concurrency": conc,
        "engine": want, "engine_effective": eff, "engine_note": note,
        "rbf": rbf,
    }
    _gate.reset(conc)
    if note:
        logger.warning("3D 曲面引擎回落：%s", note)
    logger.info("3D 曲面渲染已配置 engine=%s(生效=%s) available=%s pyvista=%s "
                "timeout=%.0fs dpi=%d grid=%d 上限=%d 点/%d 并发 rbf=%s",
                want, eff, _HAVE_STACK, _PV_VERSION or "未装",
                _cfg["timeout"], _cfg["dpi"], _cfg["default_grid"],
                _cfg["max_points"], _cfg["concurrency"], rbf)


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
            "cjk_font": _apply_fonts() if _HAVE_STACK else "",
            # 字体**文件**路径：VTK 只认 add_text(font_file=…)，光有族名不够，
            # 运维拿它一眼判断「镜像里的字体到底被 matplotlib 扫到了没有」（四连验证第 ① 条）
            "cjk_font_file": _pv_text_font() if (_HAVE_STACK and _HAVE_PV) else _cjk_font_file,
            # 族名对上但 cmap 里没汉字 = 照样口口口，所以必须单列一个「字形表实测」字段；
            # cache_rebuilt 说明本次是靠丢弃 fontList 缓存才救回来的。
            "cjk_glyph_ok": _cjk_glyph_ok if _HAVE_STACK else False,
            "cjk_glyph_sample": _GLYPH_SAMPLE,
            "font_cache_rebuilt": _font_cache_rebuilt,
            "font_candidates": list(_CJK_CANDIDATES),
            "views": list(_VIEWS), "exports": list(_EXPORT_FMT),
            "contour_levels": _CONTOUR_LEVELS, "n_colors": _N_COLORS,
            # 插值链的口径也要能在 /health 上核实：改了 .env 却没生效，看这几个字段就知道
            "methods": list(_METHODS), "fill_chain": list(_CHAIN),
            "rbf": _cfg.get("rbf", "auto"), "rbf_kernel": _RBF_KERNEL,
            "rbf_max_points": _RBF_MAX_POINTS, "qhull_options": _QHULL_OPTS,
            "holdout_seed": _HOLDOUT_SEED,
            "versions": {"numpy": getattr(np, "__version__", ""),
                         "scipy": getattr(scipy, "__version__", ""),
                         "matplotlib": getattr(matplotlib, "__version__", "")}
            if _HAVE_STACK else {}}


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
    xs, ys, zs, dropped, diag = _clean(x, y, z, max_points)
    Xg, Yg = _grid(int(grid_resolution or _cfg["default_grid"]), xs, ys)
    rbf = str(_cfg.get("rbf") or "auto")
    Zg, used, filled, note, bands, ext_mask, diag = _interpolate(
        xs, ys, zs, Xg, Yg, method, max_points, rbf, diag)
    if diag.get("near_collinear"):
        # 没到拒绝线，但二维结构本来就薄：曲面在垂直方向主要由邻近外推撑起来
        note = "；".join(v for v in (note, f"点集接近共线（退化度 {diag['svd_ratio']:.2e}），"
                                        "垂直方向的曲面形态主要由外推决定") if v)
    # 三次样条在稀疏采样上会过冲（边界翘成"鳍"），画面平滑但不等于数据。
    # 与其悄悄换成 linear 假装没事，不如把风险写进 note 让用户自己决定。
    if used == "cubic" and len(xs) < 30:
        note = "；".join(v for v in (note, f"只有 {len(xs)} 个采样点，三次样条可能在边界过冲，"
                                        "建议改用 linear 或补采样") if v)
    holdout = _holdout(xs, ys, zs, used)
    if holdout.get("rmse_over_span") is not None:
        note = "；".join(v for v in (note, f"留出自检：随机留 {holdout['n_test']} 点回插，"
                                        f"RMSE {holdout['rmse']:g}（z 量程 {holdout['z_span']:g} "
                                        f"的 {holdout['rmse_over_span'] * 100:.1f}%）") if v)
    cmap_used = str(cmap or "viridis")
    try:
        matplotlib.colormaps[cmap_used]
    except Exception:
        logger.warning("未知 colormap=%s，回退 viridis", cmap_used)
        cmap_used = "viridis"
        note = "；".join(v for v in (note, f"配色 {cmap} 不存在，已改用 viridis") if v)
    return {"xs": xs, "Xg": Xg, "Yg": Yg, "Zg": Zg, "method_used": used,
            "filled": int(filled), "dropped": int(dropped), "note": note,
            "bands": dict(bands), "ext_mask": ext_mask, "diag": diag, "holdout": holdout,
            "provenance": _provenance(bands, method, rbf),
            "grid": int(grid_resolution or _cfg["default_grid"]),
            "cmap_used": cmap_used}


# --------------------------------------------------------------------- 数据清洗

def _finite(v: Any, digits: int = 6) -> float | None:
    """把可能为 inf/NaN 的统计量收敛成 JSON 安全的浮点数（宁可少报，不许产出非法 JSON）。"""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(f) or abs(f) > 1e15:
        return None
    return round(f, digits)


def _degeneracy(xs: Any, ys: Any) -> tuple[float, float | None]:
    """点集在 X-Y 平面的二维退化度：返回 (第二奇异值/第一奇异值, 两轴跨度比)。

    判据用 SVD 而不是相关系数：|corr|≈1 只对斜率 ±1 方向的共线敏感，尺度悬殊时又会被大轴
    主导；而 Qhull 报 QH6154 的成因是几何的——三角形面积趋 0。s₂/s₁ 正是点云短轴与长轴之比
    （无量纲、恒在 0~1），所以它才和「cubic 到底能不能剖分」一一对应。
    分母刻意用 s₁ 而不是坐标跨度：跨度不随点数增长，奇异值增长 ~√N，用跨度除会让同一个
    形状的退化度随采样密度漂移，阈值就没有可比性了。
    """
    pts = np.column_stack([xs, ys])
    c = pts - pts.mean(axis=0)
    s = np.linalg.svd(c, compute_uv=False)
    ratio = float(s[-1] / s[0]) if s.size >= 2 and s[0] > 0 else 0.0
    span = np.ptp(pts, axis=0)
    return ratio, (float(span.max() / span.min()) if span.min() > 0 else None)


def _clean(x, y, z, max_points: int) -> tuple[Any, Any, Any, int, dict[str, Any]]:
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
    dup = int(len(pts) - len(uniq))
    if dup:
        # 重复坐标直接喂给 Delaunay 会报 "input is degenerate"，同名多值按均值合并最稳
        cnt = np.bincount(inv).astype(np.float64)
        zs = np.bincount(inv, weights=zs) / np.maximum(cnt, 1.0)
        xs, ys = uniq[:, 0], uniq[:, 1]
        dropped += dup
    if len(xs) < MIN_POINTS:
        raise SurfaceError(f"去重后只剩 {len(xs)} 个不同坐标，无法插值成曲面")

    span_x = float(xs.max() - xs.min())
    span_y = float(ys.max() - ys.min())
    if span_x <= 0 or span_y <= 0:
        raise SurfaceError("X 或 Y 方向只有一个取值（数据是一条线/一个点），构不成三维曲面")
    # 所有点落在一条直线上时 Delaunay 无三角形可剖分，提前拦下比 Qhull 报错更快也更准
    svd_ratio, scale_ratio = _degeneracy(xs, ys)
    if svd_ratio <= 1e-10:
        raise SurfaceError(f"数据点在 X-Y 平面上共线（退化度 {svd_ratio:.2e}），"
                           "无法插值出曲面；请补充覆盖二维区域的采样点。"
                           "这里不会给点加扰动来伪造二维结构")
    diag = {"points_raw": n_raw, "points_used": int(len(xs)),
            "non_finite_dropped": int(n_raw - int(keep.sum())), "duplicate_merged": dup,
            "span_x": _finite(span_x, 6), "span_y": _finite(span_y, 6),
            "svd_ratio": _finite(svd_ratio, 12), "scale_ratio": _finite(scale_ratio, 3),
            # 接近共线但还能剖分：不拦（数据是用户的），但必须让人看见风险
            "near_collinear": bool(svd_ratio < 1e-6)}
    return xs, ys, zs, dropped, diag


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


def _chain_for(method: str) -> list[str]:
    """请求的方法永远排第一，其余按 cubic → rbf → linear → nearest 逐格接管。

    rbf 不开放给用户选（全局 RBF 的核宽度与 smoothing 需要人判断），但它是 cubic 因几何
    退化失败时比 linear/nearest 更体面的一档：不依赖 Delaunay，且只允许补凸包**内**的空洞。
    """
    return [method] + [m for m in _CHAIN if m != method]


def _norm_query(xs, ys, Xg, Yg):
    """把散点与网格点用同一组 (lo, span) 线性映射到 [0,1]，格点顺序与形状完全不变。

    Qhull 的几何判据和 RBF 的距离核都对坐标尺度敏感：x 跨 1e6、y 跨 1e-3 时不归一化，
    等于让大轴独占距离，剖分与核宽度都失真。
    """
    pts = np.column_stack([xs, ys])
    lo = pts.min(axis=0)
    span = np.ptp(pts, axis=0)
    span[span <= 0] = 1.0
    return (pts - lo) / span, (Xg - lo[0]) / span[0], (Yg - lo[1]) / span[1]


def _interpolate(xs, ys, zs, Xg, Yg, method: str, max_points: int,
                 rbf: str = "auto",
                 diag: dict[str, Any] | None = None
                 ) -> tuple[Any, str, int, str, dict[str, int], Any, dict[str, Any]]:
    """分带填充：先用请求的方法算内区，剩下的空洞再依次交给 rbf / linear / nearest。

    griddata 只在数据凸包**内部**插值，凸包外一律 NaN；直接渲染会开出大片空洞。
    旧写法是「cubic 命中率低于 30% 就整张图改用 nearest」——内区明明已经算出光滑值却被
    整段丢掉，画出来一片分片常值的台阶，右侧还写着「cubic 插值不可用」。现在逐格保留
    链条里最好的那一段，并把「凸包外无定义」与「凸包内算不出」分开计数：前者是数学事实
    （网格比数据宽），后者才是数据质量问题——两者该给用户看的话完全不同。

    返回 (网格值, 图面主导方法, 外推格数, 备注, 各方法补出的格数, 外推掩膜, 诊断)。
    `method_used` 取**补出格数最多的内区方法**，因为眼睛看到的平滑度就是它决定的；
    各档实际占比同时放进 bands，前端与 note 都能按格数说话，而不是只报一个方法名。
    """
    pn, Xn, Yn = _norm_query(xs, ys, Xg, Yg)
    qn = np.column_stack([Xn.ravel(), Yn.ravel()])
    Zg = np.full(np.shape(Xg), np.nan, dtype=np.float64)
    bands: dict[str, int] = {}
    masks: dict[str, Any] = {}
    errors: dict[str, str] = {}
    hull = None
    inside = None
    try:
        # 一次剖分同时服务 cubic 与凸包掩膜。griddata 内部还会再剖一次，但它不暴露三角形，
        # 也就回答不了「这格 NaN 是凸包外还是内部失败」。
        hull = Delaunay(pn, qhull_options=_QHULL_OPTS)
        inside = (hull.find_simplex(qn) >= 0).reshape(np.shape(Xg))
    except Exception as exc:
        errors["delaunay"] = f"{type(exc).__name__}: {str(exc)[:140]}"
        logger.warning("3D 插值凸包构造失败（点集近退化）：%s", errors["delaunay"])

    for m in _chain_for(method):
        holes = ~np.isfinite(Zg)
        if not holes.any():
            break
        if m == "rbf":
            if rbf == "off":
                errors["rbf"] = "已关闭（SURFACE3D_RBF=off）"
                continue
            if len(pn) > _RBF_MAX_POINTS:
                errors["rbf"] = f"跳过：点数 {len(pn)} > 上限 {_RBF_MAX_POINTS}（全局 RBF 是 O(N³)）"
                continue
            if inside is None:
                errors["rbf"] = "跳过：凸包构造失败，无法界定 RBF 的可信区"
                continue
        try:
            if m == "cubic":
                if hull is None:
                    raise SurfaceError(errors.get("delaunay") or "Delaunay 剖分未成功")
                cand = CloughTocher2DInterpolator(hull, zs, fill_value=np.nan,
                                                  tol=1e-6, maxiter=400)(Xn, Yn)
            elif m == "rbf":
                cand = RBFInterpolator(pn, zs, kernel=_RBF_KERNEL, smoothing=_RBF_SMOOTHING,
                                       degree=_RBF_DEGREE)(qn).reshape(np.shape(Xg))
            else:
                cand = griddata(pn, zs, (Xn, Yn), method=m)
        except Exception as exc:                    # QhullError / ValueError 都要接住
            errors[m] = f"{type(exc).__name__}: {str(exc)[:140]}"
            logger.warning("3D 插值 method=%s 抛错，剩下的空洞交给下一档：%s", m, errors[m])
            continue
        if cand is None:
            errors[m] = "返回空结果"
            continue
        take = holes & np.isfinite(cand)
        if m == "rbf" and inside is not None:
            # RBF 在凸包外是纯外推，薄板样条能甩出离谱极值；只让它补内区空洞
            take = take & inside
        if not take.any():
            # 「这一档没补上」有两种完全不同的含义：凸包内还剩洞（数据质量问题）vs 只剩凸包外
            # （数学事实）。写混了就是把正常的外推区说成"采样太稀"，用户照着去加密采样也治不好。
            interior_holes = int((holes & inside).sum()) if inside is not None else -1
            if interior_holes == 0:
                errors[m] = "无需接管：剩余空洞全在数据凸包之外（外推区）"
            else:
                errors.setdefault(m, f"凸包内仍有 {interior_holes} 格补不出（采样太稀或近共线）")
                logger.warning("3D 插值 method=%s 凸包内 %d 格一格都没补上，继续下一档",
                               m, interior_holes)
            continue
        Zg[take] = cand[take]
        bands[m] = int(take.sum())
        masks[m] = take

    if not bands:
        raise SurfaceError("插值失败：数据点太少或几乎共面，无法生成平滑曲面"
                           + (f"（{next(iter(errors.values()))[:120]}）" if errors else ""))

    # nearest 理论能填满整个包围盒，真填不满时只剩均值兜底；这一档同样算外推，绝不冒充插值结果。
    still = ~np.isfinite(Zg)
    unfilled_interior = int((inside & still).sum()) if inside is not None else int(still.sum())
    if still.any():
        Zg[still] = float(np.mean(zs))
        bands["mean"] = int(still.sum())
        masks["mean"] = still

    # nearest 补的格 = 凸包外的外推区；用户直接选 nearest 时整张图都是它，那是在
    # 要求「最保守的方法」而不是被偷偷降级，所以计数口径与旧版一致（filled=0，也不抹平）。
    padded = None
    if method != "nearest":
        padded = masks.get("nearest")
        if padded is None:
            padded = masks.get("mean")
        elif masks.get("mean") is not None:
            padded = padded | masks["mean"]
        if padded is not None:
            # 整张图都是外推时不抹平：那等于把用户要的方法重画一遍
            Zg = _blend_exterior(Zg, padded) if (~padded).any() else Zg
    filled = int(padded.sum()) if padded is not None else 0

    interior = {m: n for m, n in bands.items() if m not in ("nearest", "mean")}
    # method_used 必须是 _CHAIN 里的名字（历史、接口文档、前端文案都按它显示），
    # 只剩均值兜底这种极端情况就回落到用户要的方法，绝不返回一个不是插值方法的字符串。
    used = max(interior, key=lambda m: interior[m]) if interior else (
        "nearest" if "nearest" in bands else method)
    note = ""
    if method not in bands:
        why = (f"，原因 {errors.get(method) or errors.get('delaunay')}"
               if errors.get(method) or errors.get("delaunay") else "")
        note = (f"{method} 在本组数据上补不出有效网格点"
                f"（{'、'.join(f'{m} {n} 格' for m, n in bands.items())}），内区由 {used} 完成{why}")
    elif used != method:
        note = (f"{method} 只补出 {bands[method]} 格，图面主要由 {used} "
                f"（{bands[used]} 格）决定")
    if bands.get("rbf"):
        note = "；".join(v for v in (note, f"凸包内 {bands['rbf']} 格三次样条无解，改由 RBF"
                                        f"（{_RBF_KERNEL}, smoothing={_RBF_SMOOTHING:g}）补出") if v)
    if unfilled_interior:
        # 内区还有格填不上 = 数据本身有问题，不是网格画太宽，这句话必须单独说
        note = "；".join(v for v in (note, f"凸包内仍有 {unfilled_interior} 格任何方法都填不上，"
                                        "已按采样均值填充并计入外推") if v)
    if filled:
        note = "；".join(v for v in (note, f"凸包外 {filled} 个网格点由 nearest 外推填充，"
                                        "仅用于画面连续，不可作科学解读") if v)

    d = dict(diag or {})
    d.update({"scaled": True, "qhull_options": _QHULL_OPTS, "chain": _chain_for(method),
              "hull_ok": hull is not None,
              "hull_simplexes": int(hull.nsimplex) if hull is not None else 0,
              "grid_cells": int(np.size(Xg)),
              "interior_cells": int(inside.sum()) if inside is not None else 0,
              "exterior_cells": int(np.size(Xg) - inside.sum()) if inside is not None else 0,
              "interior_unfilled": unfilled_interior, "rbf": rbf,
              "rbf_kernel": _RBF_KERNEL, "rbf_max_points": _RBF_MAX_POINTS,
              "errors": errors})
    return Zg, used, filled, note, bands, padded, d


def _holdout(xs, ys, zs, method: str) -> dict[str, Any]:
    """留出法自检：随机留 20% 点不参与插值，用其余点插到这些位置的坐标上比误差。

    「这次补出来的曲面像不像原始数据」不能只报格数、更不能靠人眼。误差再按 z 量程归一，
    用户才有依据判断这张图能解读到什么程度。落在训练点凸包外的测试点改用 nearest 取值
    （与渲染时的边界处理同口径），所以 `n_outside_hull` 必须一并回写，
    否则这个数会被当成纯插值误差读。
    """
    n = int(len(xs))
    if method == "nearest" or n < _HOLDOUT_MIN or n > _RBF_MAX_POINTS:
        return {}
    idx = np.random.default_rng(_HOLDOUT_SEED).permutation(n)
    k = max(1, int(round(n * 0.2)))
    te, tr = idx[:k], idx[k:]
    pts = np.column_stack([xs, ys])
    lo = pts.min(axis=0)
    span = np.ptp(pts, axis=0)
    span[span <= 0] = 1.0
    pn = (pts - lo) / span
    qn = pn[te]
    try:
        hull = Delaunay(pn[tr], qhull_options=_QHULL_OPTS)
        if method == "cubic":
            pred = CloughTocher2DInterpolator(hull, zs[tr], fill_value=np.nan,
                                              tol=1e-6, maxiter=400)(qn[:, 0], qn[:, 1])
        else:
            pred = griddata(pn[tr], zs[tr], (qn[:, 0], qn[:, 1]), method=method)
        outside = hull.find_simplex(qn) < 0
        pred = np.asarray(pred, dtype=np.float64)
        if outside.any():
            pred = pred.copy()
            pred[outside] = griddata(pn[tr], zs[tr], qn[outside], method="nearest")
    except Exception as exc:
        # 自检失败不是渲染失败：宁可没有这个数，也不许把已经画好的图判死
        logger.warning("3D 插值留出自检未完成（已如实省略误差）：%s: %s", type(exc).__name__, exc)
        return {}
    obs = np.asarray(zs, dtype=np.float64)[te]
    ok = np.isfinite(pred)
    if int(ok.sum()) < max(1, int(k * 0.6)):
        return {}
    resid = pred[ok] - obs[ok]
    rmse = float(np.sqrt(np.mean(resid ** 2)))
    z_span = float(np.ptp(zs))
    ss = float(((obs[ok] - float(np.mean(zs))) ** 2).sum())
    return {"rmse": _finite(rmse, 6), "mae": _finite(float(np.mean(np.abs(resid))), 6),
            "r2": _finite(1.0 - float((resid ** 2).sum()) / ss, 4) if ss > 0 else None,
            "z_span": _finite(z_span, 6),
            "rmse_over_span": _finite(rmse / z_span, 4) if z_span > 0 else None,
            "n_points": n, "n_train": int(len(tr)), "n_test": int(k),
            "n_compared": int(ok.sum()), "n_outside_hull": int(outside.sum()),
            "method": method, "seed": _HOLDOUT_SEED}


def _provenance(bands: dict[str, int], method: str, rbf: str) -> dict[str, Any]:
    """把「这次图是用什么算出来的」钉成可复现记录：版本 + 清洗规则 + 各档参数。

    换 scipy 版本会改 Qhull 的退化判定；事后没人记得当时是哪个版本，只能整批重跑。
    """
    return {"versions": {"numpy": getattr(np, "__version__", ""),
                         "scipy": getattr(scipy, "__version__", ""),
                         "matplotlib": getattr(matplotlib, "__version__", "")},
            "clean": "剔除非有限值 -> 同 (x,y) 取均值合并",
            "scaled": "坐标归一化到 [0,1] 后再剖分",
            "qhull_options": _QHULL_OPTS, "requested": method, "chain": _chain_for(method),
            "cells_by_method": dict(bands), "rbf": rbf,
            "rbf_params": {"kernel": _RBF_KERNEL, "smoothing": _RBF_SMOOTHING,
                           "degree": _RBF_DEGREE},
            "seed": _HOLDOUT_SEED,
            "collinear_jitter": "rejected：不给共线点加扰动伪造二维结构"}


# --------------------------------------------------------------------- 渲染

def _norm_views(views: Any) -> str:
    v = str(views or "single").strip().lower()
    return v if v in _VIEWS else "single"


def _norm_exports(exports: Any) -> tuple[str, ...]:
    """矢量导出格式去重 + 固定成 (svg, pdf) 顺序。

    非法值静默丢弃而不是抛 SurfaceError：主图 PNG 必须先落地，导出格式写错不值得让整次渲染失败。
    """
    if isinstance(exports, str):
        exports = [exports]
    want = {str(x or "").strip().lower() for x in (exports or [])}
    return tuple(f for f in _EXPORT_FMT if f in want)


def _export_url(export_path: Path) -> str:
    """矢量产物与 PNG 同目录存放，走 /api/surface3d/exports/{name} 带鉴权下载。"""
    return f"/api/surface3d/exports/{export_path.name}"


def _drop_outputs(png_path: Path) -> None:
    """一次渲染的全部落盘件（PNG + 同名 SVG/PDF + 组图的兄弟文件）：失败路径必须清干净。

    组图模式的兄弟文件名由主图 stem 派生（`<stem>-2-contour.png`），调用方只持有主图路径，
    所以这里按通配找齐，否则一次失败的渲染会在静态目录里留两张没人引用的孤儿 PNG。
    """
    targets = [png_path, *(png_path.with_suffix(f".{fmt}") for fmt in _EXPORT_FMT)]
    try:
        targets.extend(sorted(png_path.parent.glob(f"{png_path.stem}-[0-9]-*")))
    except (OSError, ValueError, IndexError):
        pass                      # glob 只服务于清理，绝不能让清理本身再抛异常
    for p in targets:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def _note_add(note: str, extra: str) -> str:
    return "；".join(v for v in (note, extra) if v)


# matplotlib 排版时遇到当前字体没有的字形，只按这条格式 warn（见 matplotlib/_text_helpers.py）
_GLYPH_MISSING_RE = re.compile(r"^Glyph (\d+) \(.*?\) missing from font\(s\) (.*)\.$")


@contextlib.contextmanager
def _glyph_watch() -> Iterator[dict[int, str]]:
    """收集渲染期间「这个字形当前字体没有」的告警，键是码位、值是缺它的字体族。

    这类告警默认只打一次日志、图照样落盘，用户拿到的是一张带方框的成品却毫不知情；
    豆腐块是这次改造的头号问题，所以缺什么字必须回写到 note 里，不能只留在服务端日志。
    """
    found: dict[int, str] = {}
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        yield found
    for w in caught:
        m = _GLYPH_MISSING_RE.match(str(w.message))
        if m:
            found.setdefault(int(m.group(1)), m.group(2))


def _glyph_note(found: dict[int, str]) -> str:
    """把缺字集合翻成一句能直接照做的中文说明。"""
    chars = "".join(sorted({chr(c) for c in found
                            if 0x20 <= c < 0xD800 or 0xE000 <= c < 0x110000}))
    fonts = "、".join(sorted({v for v in found.values() if v})) or "当前字体"
    return (f"图内 {len(found)} 个字符在「{fonts}」里没有字形，已按方框绘制："
            f"{chars or '（不可打印字符）'}；请改用常见字符，或为容器安装覆盖这些符号的字体")


def _save(fig: Any, path: Path, missing: dict[int, str], **kw: Any) -> None:
    """savefig + 缺字收集：字形告警只在真正排版落盘这一刻才出现。"""
    with _glyph_watch() as got:
        fig.savefig(str(path), **kw)
    missing.update(got)


def _gallery_paths(out: Path) -> list[Path]:
    """组图模式下三张独立 PNG 的落盘路径，第 1 张就是主图路径本身。

    名字由主图 stem 派生，失败清理与 pyvista 引擎都能用同一个函数算出来，
    不至于出现「matplotlib 删得掉、pyvista 留一堆半成品」。
    """
    paths = [out]
    for idx, (key, _cn) in enumerate(_GALLERY[1:], 2):
        paths.append(out.with_name(f"{out.stem}-{idx}-{key}{out.suffix or '.png'}"))
    return paths


def _paint_smooth(ax: Any, d: dict[str, Any], *, cmap_used: str, head: str,
                  xlabel: str, ylabel: str, zlabel: str, view_elev: float,
                  view_azim: float, colorbar: Any = None, labelpad: Any = None,
                  title_fs: Any = None) -> None:
    """把「平滑曲面」这一画面画进给定的 3D 轴。合成图与独立图共用，差别只在参数。"""
    surf = ax.plot_surface(
        d["Xg"], d["Yg"], d["Zg"],
        rstride=1, cstride=1,
        cmap=cmap_used,
        antialiased=True,          # 抗锯齿：Origin 平滑观感的第一半
        shade=True,                # 法线插值着色：曲面随高度渐变而不是逐面片平色
        edgecolor="none",          # 去网格描边线：第二半
        linewidth=0,
        alpha=1.0,
    )
    if colorbar is not None:
        # 色条只在该画面是整张图唯一色标时画：三联图里它压在 z 刻度上（实测不可读），
        # 而独立图没有别的色标，不画就没人知道颜色对应什么量程。
        colorbar(surf)
    if head:
        ax.set_title(head, **({"fontsize": title_fs} if title_fs else {}))
    ax.set_xlabel(str(xlabel or "X")[:40])
    ax.set_ylabel(str(ylabel or "Y")[:40])
    ax.set_zlabel(str(zlabel or "Z")[:40], labelpad=labelpad)
    ax.view_init(elev=float(view_elev), azim=float(view_azim))
    if d.get("filled"):
        # 图注只写这张图里能核实的事实（外推格数），插值选型建议留在 note；
        # 左上角是 3D 视图里唯一不会压住坐标轴标签文字的位置。
        ax.text2D(0.01, 0.97, f"边界外为外推（{int(d['filled'])} 格）",
                  transform=ax.transAxes, fontsize=7, color="#666666", va="top", ha="left")


def _paint_contour(ax2: Any, d: dict[str, Any], *, cmap_used: str, head: str,
                   xlabel: str, ylabel: str, zlabel: str, add_colorbar: Any,
                   title_fs: Any = None) -> None:
    """「等高线投影」画面：凸包外的外推格不参与画线，免得把填充值伪装成等值线。"""
    drop = d.get("ext_mask")
    cont = np.ma.masked_array(d["Zg"], mask=(~np.isfinite(d["Zg"])) if drop is None
                              else (drop | ~np.isfinite(d["Zg"])))
    cf = ax2.contourf(d["Xg"], d["Yg"], cont, levels=_CONTOUR_LEVELS, cmap=cmap_used,
                      extend="both")
    ax2.contour(d["Xg"], d["Yg"], cont, levels=_CONTOUR_LEVELS, colors="#333333",
                linewidths=0.5, alpha=0.55)
    ax2.set_title(head + ("·外推区不画" if d.get("filled") else ""),
                  **({"fontsize": title_fs} if title_fs else {}))
    ax2.set_xlabel(str(xlabel or "X")[:40])
    ax2.set_ylabel(str(ylabel or "Y")[:40])
    cb = add_colorbar(cf)
    # 整张图只有这里有色标时量程名必须写全；标签默认落在色条左侧（压在等高线上），
    # 挪到刻度外侧才读得清。
    cb.set_label(str(zlabel or "Z")[:40])
    cb.ax.yaxis.set_label_position("right")
    ax2.set_aspect("equal", adjustable="datalim")


def _paint_wire(ax3: Any, d: dict[str, Any], *, grid: int, head: str, xlabel: str,
                ylabel: str, zlabel: str, view_elev: float, view_azim: float,
                title_fs: Any = None) -> None:
    """「线框」画面：格点密度决定「方块感」，按网格边长抽稀到约 30 条线。"""
    step = max(1, int(round(grid / 30)))
    ax3.plot_wireframe(d["Xg"], d["Yg"], d["Zg"], rstride=step, cstride=step,
                       linewidth=0.45, color="#3a4a5f", antialiased=True)
    ax3.set_title(head, **({"fontsize": title_fs} if title_fs else {}))
    ax3.set_xlabel(str(xlabel or "X")[:40])
    ax3.set_ylabel(str(ylabel or "Y")[:40])
    ax3.set_zlabel(str(zlabel or "Z")[:40], labelpad=8)
    ax3.view_init(elev=float(view_elev), azim=float(view_azim))


def _image_url(path: Path) -> str:
    return f"/api/images/{path.name}"


def generate_smooth_3d_surface(x, y, z, output_path,
                               method: str = "cubic",
                               grid_resolution: int = DEFAULT_GRID,
                               title: str = "", xlabel: str = "X", ylabel: str = "Y",
                               zlabel: str = "Z", cmap: str = "viridis",
                               view_elev: float = 28.0, view_azim: float = -60.0,
                               dpi: int | None = None,
                               views: str = "single",
                               exports: tuple[str, ...] = ()) -> dict:
    """对离散 (x,y,z) 做插值平滑后用 matplotlib 渲染 3D 曲面，PNG 落到 output_path。

    三种视图口径：
    - `views="single"`：一张平滑曲面（带色条），output_path 就是那张图。
    - `views="triptych"`：一张三联合成图（① 平滑曲面 ② 等高线投影 ③ 线框）。
    - `views="gallery"`：同一份插值结果输出 **三张独立 PNG**（平滑曲面/等高线投影/线框），
      第 1 张占 output_path，后两张落 `<stem>-2-contour.png` / `<stem>-3-wireframe.png`，
      三张的 URL 都在返回值的 `charts` 数组里（single/triptych 也给 `charts`，长度 1）。

    `exports` 里列出的格式在同目录追加 SVG/PDF 矢量文件，走 /api/surface3d/exports 下载；
    组图模式下矢量件只对第 1 张生效。

    返回 {"image_url", "charts", "grid_shape", "method_used", ...}；失败抛 SurfaceError（中文原因）。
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
    mode = _norm_views(views)
    triptych = mode == "triptych"
    gallery = mode == "gallery"
    want_exports = _norm_exports(exports)
    # 中文标题/轴标签没有 CJK 字体就是豆腐块，这里探测系统字体并如实写进 note
    font_ok = _apply_fonts()
    if not font_ok and any(v and any("\u4e00" <= ch <= "\u9fff" for ch in str(v))
                           for v in (title, xlabel, ylabel, zlabel)):
        note = _note_add(note, "系统缺少中文字体（容器需安装 fonts-noto-cjk），"
                               "图内中文标签可能显示为方框")
    charts: list[dict] = []
    paths = _gallery_paths(out) if gallery else []
    fig = None
    missing: dict[int, str] = {}          # 渲染期间「字体里没这个字形」的码位，出图后写进 note
    exports_done: dict[str, str] = {}
    exports_failed: list[str] = []
    try:
        if gallery:
            # 一次插值、三张独立 PNG：三张图共用同一份 d（Xg/Yg/Zg），差别只在画法，
            # 绝不重算插值——否则「同一份数据的三种看法」就变成了三次互相矛盾的估算。
            primary = None
            for idx, (key, cn) in enumerate(_GALLERY):
                head = f"{str(title)[:44]} · {cn}" if title else cn
                f = plt.figure(figsize=(6.6, 5.4) if key == "contour" else (7.6, 6.0))
                if key == "smooth":
                    ax = f.add_subplot(111, projection="3d")
                    _paint_smooth(ax, d, cmap_used=cmap_used, head=head,
                                  xlabel=xlabel, ylabel=ylabel, zlabel=zlabel,
                                  view_elev=view_elev, view_azim=view_azim,
                                  colorbar=lambda m, _f=f, _ax=ax: _f.colorbar(
                                      m, ax=_ax, shrink=0.7, aspect=15, pad=0.08))
                elif key == "contour":
                    ax2 = f.add_subplot(111)
                    _paint_contour(ax2, d, cmap_used=cmap_used, head=head,
                                   xlabel=xlabel, ylabel=ylabel, zlabel=zlabel,
                                   add_colorbar=lambda cf, _f=f, _a=ax2: _f.colorbar(
                                       cf, ax=_a, shrink=0.8, aspect=15))
                else:
                    ax3 = f.add_subplot(111, projection="3d")
                    _paint_wire(ax3, d, grid=int(grid_resolution), head=head,
                                xlabel=xlabel, ylabel=ylabel, zlabel=zlabel,
                                view_elev=view_elev, view_azim=view_azim)
                _save(f, paths[idx], missing, dpi=int(dpi or _cfg["dpi"]), bbox_inches="tight")
                charts.append({"kind": key, "title": cn, "url": _image_url(paths[idx]),
                               "file_name": paths[idx].name})
                if idx == 0:
                    primary = f          # 矢量导出只跟主图走，另两张没有下载入口引用它们
                else:
                    plt.close(f)         # 落盘即释放，绝不同时攥着三张 figure
            fig = primary
            if want_exports:
                note = _note_add(note, "组图模式的矢量导出仅覆盖第 1 张（平滑曲面）")
        else:
            fig = plt.figure(figsize=(15.5, 5.4) if triptych else (8, 6),
                             layout="constrained" if triptych else None)
            if triptych:
                ax = fig.add_subplot(1, 3, 1, projection="3d")
                # 三联图里 ① 不放色条：色条会落在 3D 轴 z 刻度的正右侧，两套数字加两条竖排
                # 标签挤在一起压成乱码（实测截图不可读）。② 的色条覆盖同一 cmap/同量程，
                # ① 有 z 刻度即可。格子窄，z 轴标题默认也压在刻度数字上，labelpad 推 8pt。
                _paint_smooth(ax, d, cmap_used=cmap_used,
                              head=("① " + str(title)[:76]) if title else "① 平滑曲面",
                              xlabel=xlabel, ylabel=ylabel, zlabel=zlabel,
                              view_elev=view_elev, view_azim=view_azim,
                              labelpad=8, title_fs=10)
                ax2 = fig.add_subplot(1, 3, 2)
                _paint_contour(ax2, d, cmap_used=cmap_used, head="② 等高线投影（俯视）",
                               xlabel=xlabel, ylabel=ylabel, zlabel=zlabel, title_fs=10,
                               add_colorbar=lambda cf: fig.colorbar(cf, ax=ax2,
                                                                    shrink=0.8, aspect=15))
                ax3 = fig.add_subplot(1, 3, 3, projection="3d")
                _paint_wire(ax3, d, grid=int(grid_resolution), head="③ 线框（插值网格）",
                            xlabel=xlabel, ylabel=ylabel, zlabel=zlabel,
                            view_elev=view_elev, view_azim=view_azim, title_fs=10)
            else:
                ax = fig.add_subplot(111, projection="3d")
                # 单视图给色条但不加标题：z 轴已经标过一次，重复的一竖行正好压在 z 刻度上。
                _paint_smooth(ax, d, cmap_used=cmap_used, head=str(title)[:80],
                              xlabel=xlabel, ylabel=ylabel, zlabel=zlabel,
                              view_elev=view_elev, view_azim=view_azim,
                              colorbar=lambda m: fig.colorbar(m, ax=ax, shrink=0.6,
                                                              aspect=15, pad=0.10))
            _save(fig, out, missing, dpi=int(dpi or _cfg["dpi"]), bbox_inches="tight")
        # 矢量导出只在 PNG 确认落盘后追加；单张失败记进 exports_failed，不把整次渲染判死
        if out.is_file() and out.stat().st_size > 1024:
            for fmt in want_exports:
                p = out.with_suffix(f".{fmt}")
                try:
                    _save(fig, p, missing, format=fmt, bbox_inches="tight")
                except Exception as exc:
                    exports_failed.append(f"{fmt.upper()} 导出失败（{type(exc).__name__}）")
                    logger.warning("3D 矢量导出失败 fmt=%s：%s: %s", fmt, type(exc).__name__, exc)
                    continue
                if p.is_file() and p.stat().st_size > 512:
                    exports_done[fmt] = _export_url(p)
                else:
                    p.unlink(missing_ok=True)
                    exports_failed.append(f"{fmt.upper()} 未产出内容，已删除半成品")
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
        _drop_outputs(out)             # 主图都没出来，矢量件和组图兄弟件更不能留在目录里冒充产物
        raise SurfaceError("PNG 落盘校验失败，渲染未真正产出图片")
    bad = [cn for (key, cn), p in zip(_GALLERY, paths)
           if key != "smooth" and (not p.is_file() or p.stat().st_size < 1024)]
    if bad:
        # 组图缺一张就是「说好了给三张只给了一张」，整次判失败并清干净，让用户重试而不是挑剩
        _drop_outputs(out)
        raise SurfaceError("组图落盘校验失败，缺：" + "、".join(bad))
    if exports_failed:
        note = _note_add(note, "、".join(exports_failed))
    if missing:
        # 中文字体在、个别符号（如 ⁻¹、Ø、数学字母）缺字形，是另一种豆腐块：
        # matplotlib 只 warn 不报错，不写进 note 就等于悄悄给了张带方框的图
        note = _note_add(note, _glyph_note(missing))

    name = out.name
    logger.info("3D 曲面完成 points=%d grid=%dx%d method=%s views=%s size=%s cost=%.2fs",
                len(xs), int(grid_resolution), int(grid_resolution), used, mode,
                storage.human_size(out.stat().st_size), cost)
    return {
        "image_url": f"/api/images/{name}",
        "grid_shape": (int(grid_resolution), int(grid_resolution)),
        "method_used": used,
        "method_bands": dict(d["bands"]),
        "engine_used": "matplotlib",
        "views": mode,
        "panels": len(charts) if gallery else (3 if triptych else 1),
        # charts 是「一次任务产出几张图」的唯一事实源：single/triptych 长度 1，gallery 长度 3，
        # 前端只认这个数组，不用再用 views 字符串反推该渲染几张。
        "charts": charts or [{"kind": mode, "title": str(title or "三维曲面"),
                              "url": f"/api/images/{name}", "file_name": name}],
        "points_used": int(len(xs)),
        "dropped_points": int(dropped),
        "extrapolated_cells": int(filled),
        # 诊断 / 留出自检 / 可复现记录：两个引擎、同步与异步都必须给同一份实话
        "diagnostics": dict(d.get("diag") or {}),
        "holdout": dict(d.get("holdout") or {}),
        "provenance": dict(d.get("provenance") or {}),
        "cmap_used": cmap_used,
        "exports": exports_done,
        "export_errors": exports_failed,
        "note": note,
        "elapsed_seconds": round(cost, 2),
    }


# ------------------------------------------------------------- 引擎二：pyvista/VTK

_PV_MAX_WINDOW = (2400, 1800)       # VTK 的 window_size 就是真实像素，不像 matplotlib 还能靠 dpi 压


def _has_cjk(text: Any) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in str(text or ""))


def _pv_window_size(dpi: int | None, panels: int = 1) -> tuple[int, int]:
    """按 matplotlib 那套 8x6 英寸口径换算像素，再夹到显存/内存扛得住的范围。

    4 核 8G 无 GPU：300dpi 已经是 2400x1800，再大就是拿软渲染换 OOM。
    三视图（panels=3）不能简单把宽度乘 3——VTK 的 window_size 就是真实像素，每帧都是 CPU
    软算的，所以改成「每格按 4.2x3.4 英寸、总宽夹在 _PV_MAX_WINDOW 内」，宁可单格小一点。
    """
    d = int(dpi or _cfg["dpi"])
    if panels <= 1:
        return (max(640, min(_PV_MAX_WINDOW[0], int(8 * d))),
                max(480, min(_PV_MAX_WINDOW[1], int(6 * d))))
    pw = max(320, min(900, int(4.2 * d)))
    ph = max(360, min(_PV_MAX_WINDOW[1], int(3.4 * d)))
    return (max(960, min(_PV_MAX_WINDOW[0], pw * int(panels))), ph)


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
    if _cjk_font_file and Path(_cjk_font_file).is_file():
        # 扫描阶段已经按字形表验过这个文件真含汉字，VTK 直接复用，不再二次 findfont
        return _cjk_font_file
    try:
        from matplotlib import font_manager

        path = Path(font_manager.findfont(font_manager.FontProperties(family=name),
                                         fallback_to_default=False))
    except Exception as exc:
        logger.warning("解析不到中文字体文件，3D 图内只用 ASCII 标注：%s: %s",
                       type(exc).__name__, exc)
        return ""
    return str(path) if path.is_file() else ""


def _pv_smooth_surface(mesh, Zg):
    """StructuredGrid -> 三角化 PolyData，并保证每格颜色对应它自己的那个高度。

    两个实测过的坑：
      1. `pv.StructuredGrid(Xg, Yg, Zg)` 展平顶点用的是 **Fortran 序**（x 变化最慢）。
         旧代码 `mesh["Z"] = Zg.ravel()` 是 C 序，于是每个顶点的颜色取自**另一个 (x,y)** 的高度：
         形状正确、色标错位，方阵网格上表现为沿对角线镜像——这正是「方块图 / 花屏」里最难自查的一种。
         这里按点云 z 值反查真实顺序，查不出就停止渲染，绝不出一张配色错位的图。
      2. 四边形面片每个面一组常数法线，VTK 就按面片平色渲染，看着像塑料方块。
         `extract_surface().triangulate()` + `smooth_shading=True` 让法线在顶点间插值，
         **只改光影、不动任何一个 z 值**。几何平滑 `mesh.smooth()` 会真的挪动顶点坐标，
         等于替用户造数据，本模块禁用。
    """
    arr = np.asarray(Zg, dtype=np.float64)
    pts = np.asarray(mesh.points, dtype=np.float64)
    if pts.shape[0] != arr.size:
        raise _EngineError(f"网格顶点数 {pts.shape[0]} 与插值结果 {arr.size} 不一致，已停止渲染")
    zpts = pts[:, 2]
    for order in ("F", "C"):
        if np.allclose(zpts, arr.ravel(order=order), equal_nan=True):
            mesh["Z"] = arr.ravel(order=order)            # 与顶点同序，色标才落在正确的格上
            return mesh.extract_surface().triangulate()
    raise _EngineError("无法确定 StructuredGrid 的顶点展平顺序，已停止渲染以免配色错位")


def _pv_base_plane(bounds, drop: float):
    """等高线底下那张参考平面：手工四个角，不用 `pv.Plane`（它的 bounds 语义跨版本不一致）。"""
    x0, x1, y0, y1, z0, _z1 = bounds
    z = float(z0) - abs(float(drop))
    pts = np.array([[x0, y0, z], [x1, y0, z], [x1, y1, z], [x0, y1, z]], dtype=np.float64)
    return _pv.PolyData(pts, np.array([4, 0, 1, 2, 3]))


def _pv_contour_floor(surface, levels: int):
    """曲面上的等值线 -> 压到 z 最小的底面（等高线投影），只丢坐标不改数值。"""
    lines = surface.contour(isosurfaces=int(levels), scalars="Z")
    dz = float(surface.bounds[5]) - float(surface.bounds[4])
    z0 = float(surface.bounds[4]) - 0.04 * (dz or 1.0)
    flat = lines.project_points_to_plane(origin=(0, 0, 0), normal=(0, 0, 1))
    flat = flat.translate((0, 0, z0))
    return lines, flat


def _pv_text(plotter, text: str, font_file: str, *, position: str = "upper_edge",
             font_size: int = 13, color: str = "#222222") -> None:
    """add_text 是 VTK 里唯一能吃中文字体文件的通道（show_bounds 会把汉字整段丢掉）。"""
    kw = {"font_file": font_file} if font_file else {}
    plotter.add_text(text, position=position, font_size=font_size, color=color, **kw)


def generate_smooth_3d_surface_pyvista(x, y, z, output_path,
                                       method: str = "cubic",
                                       grid_resolution: int = DEFAULT_GRID,
                                       title: str = "", xlabel: str = "X", ylabel: str = "Y",
                                       zlabel: str = "Z", cmap: str = "viridis",
                                       view_elev: float = 28.0, view_azim: float = -60.0,
                                       dpi: int | None = None,
                                       views: str = "single",
                                       exports: tuple[str, ...] = ()) -> dict:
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
    mode = _norm_views(views)
    triptych = mode == "triptych"
    gallery = mode == "gallery"
    want_exports = _norm_exports(exports)
    exports_done: dict[str, str] = {}
    exports_failed: list[str] = []
    charts: list[dict] = []
    paths = _gallery_paths(out) if gallery else []
    probe = _pv_window_probe()
    if not probe["window_ok"]:
        raise _EngineError(f"VTK 建不出离屏渲染窗口（{probe['error'] or probe['window_type']}）")

    font_file = _pv_text_font()
    cjk_ok = bool(font_file)
    if not cjk_ok and any(_has_cjk(v) for v in (title, xlabel, ylabel, zlabel)):
        note = _note_add(note, "系统里没有可用的中文字体文件（容器需安装 fonts-noto-cjk），"
                               "3D 图内标注已改用英文，中文标签见图片说明")

    def _axis(value: Any, dflt: str) -> str:
        """轴标题只能用 ASCII：show_bounds 没有 font_file 通道，汉字在那里会被整段丢掉。"""
        s = str(value or dflt)[:40]
        return s if not _has_cjk(s) else dflt

    def _name(value: Any) -> str:
        return str(value or "")[:24]

    panels = 3 if triptych or gallery else 1
    plotter = None

    def _close(p: Any) -> None:
        if p is None:
            return
        try:
            p.close()
        except Exception as exc:
            logger.warning("pyvista Plotter 关闭异常（不影响已产出的图）：%s: %s",
                           type(exc).__name__, exc)

    def _export(p: Any, base: Path) -> None:
        """矢量件必须在 close() 之前写：save_graphic 依赖还活着的 VTK 渲染窗口。"""
        if not want_exports or not base.is_file() or base.stat().st_size <= 1024:
            return
        for fmt in want_exports:
            q = base.with_suffix(f".{fmt}")
            try:
                p.render()
                p.save_graphic(str(q))
            except Exception as exc:
                exports_failed.append(f"{fmt.upper()} 导出失败（{type(exc).__name__}）")
                logger.warning("3D 矢量导出失败 fmt=%s：%s: %s", fmt, type(exc).__name__, exc)
                continue
            if q.is_file() and q.stat().st_size > 512:
                exports_done[fmt] = _export_url(q)
            else:
                q.unlink(missing_ok=True)
                exports_failed.append(f"{fmt.upper()} 未产出内容，已删除半成品")

    try:
        _pv.OFF_SCREEN = True                                  # 声明一：全局开关
        mesh = _pv.StructuredGrid(Xg, Yg, Zg)
        # 标量数组名固定用 ASCII 的 "Z"：色表标题就是数组名，中文会渲染成空白（工具包实测）。
        surface = _pv_smooth_surface(mesh, Zg)
        bounds = list(surface.bounds)
        center = ((bounds[0] + bounds[1]) / 2, (bounds[2] + bounds[3]) / 2,
                  (bounds[4] + bounds[5]) / 2)
        cam = _pv_camera(view_elev, view_azim, bounds, center)

        def _caps(head: str, small: bool) -> str:
            """一格画面顶部的文字行：标题 + 中文轴名 + 外推格数，缺中文字体时只留 ASCII。"""
            items: list[str] = []
            if head and (cjk_ok or not _has_cjk(head)):
                # 没中文字体时 VTK 把汉字画成空白，宁可不写标题，也不留一行看不懂的方块
                items.append(head[:80])
            if cjk_ok:
                # 中文轴名只能走文字行：show_bounds 没有 font_file 通道
                pairs = [f"{a}={_name(v)}" for a, v in
                         (("X", xlabel), ("Y", ylabel), ("Z", zlabel)) if _has_cjk(v)]
                if pairs:
                    # 三视图每格只有三分之一的窗口宽，横排一行会被裁掉右半边（实测），改成逐行竖排
                    items.append("\n".join(pairs) if small else "   ".join(pairs))
            if filled:
                items.append(f"边界外 {filled} 格为外推" if cjk_ok
                             else f"extrapolated: {filled} cells")
            return "\n".join(items)

        def _smooth_panel(p: Any, *, head: str, small: bool, axes: bool) -> None:
            """「平滑曲面」画面：smooth_shading 让法线逐顶点插值，三角化保证每个面是平面的前提成立。"""
            try:
                p.add_mesh(surface, scalars="Z", cmap=cmap_used, show_edges=False,
                           smooth_shading=True, lighting=True, n_colors=_N_COLORS,
                           show_scalar_bar=False)
            except Exception as exc:
                raise _EngineError(f"pyvista 配色 {cmap_used} 不被接受：{type(exc).__name__}: {exc}") from exc
            # 色表竖排放右侧：默认的底部横条会压住 Z 轴刻度（实测），
            # 且不加标题——0.49 的 add_scalar_bar(title=...) 会把标题画进刻度数字同一行（工具包实测）
            p.add_scalar_bar(vertical=True, position_x=0.90, position_y=0.20,
                             height=0.6, n_labels=5)
            # pyvista 0.49 没有 add_bounds_axes，轴与刻度走 show_bounds；
            # location="outer" 把轴推到包围盒外侧，否则刻度数字会压在曲面上（实测重叠不可读）。
            # z 刻度数字必须关掉：VTK 把它们竖排贴在 z 轴上，字与字首尾相接糊成一串（实测截图），
            # 数值量程由右侧竖色条给出，z 轴本身仍画出来，只是不写数字。
            p.show_bounds(xtitle=_axis(xlabel, "X"), ytitle=_axis(ylabel, "Y"),
                          ztitle=_axis(zlabel, "Z"), fmt="%.3g", location="outer",
                          n_xlabels=4, n_ylabels=4, show_zlabels=False)
            text = _caps(head, small)
            if text:
                _pv_text(p, text, font_file, font_size=11 if small else 13)
            p.camera_position = cam
            if axes:
                p.add_axes()

        def _side_panel(p: Any, kind: str, head: str) -> None:
            """组图里的「等高线投影 / 线框」独立画面，画法与三联图对应格子同源。"""
            if kind == "contour":
                _lines, flat = _pv_contour_floor(surface, _CONTOUR_LEVELS)
                p.add_mesh(_pv_base_plane(bounds, 0.04 * (bounds[5] - bounds[4])),
                           color="#f4f6f8", show_edges=False, lighting=False)
                try:
                    p.add_mesh(flat, scalars="Z", cmap=cmap_used,
                               render_lines_as_tubes=True, line_width=2.2,
                               lighting=True, show_scalar_bar=False)
                except Exception as exc:            # 管子化渲染在部分 VTK 构建里不可用，退回细线
                    logger.warning("等高线管子化渲染失败，改用普通线宽：%s: %s",
                                   type(exc).__name__, exc)
                    p.add_mesh(flat, scalars="Z", cmap=cmap_used, line_width=1.6,
                               show_scalar_bar=False)
                p.add_mesh(surface, cmap=cmap_used, opacity=0.22, show_edges=False,
                           smooth_shading=True, lighting=True, show_scalar_bar=False)
                p.add_scalar_bar(vertical=True, position_x=0.86, position_y=0.22,
                                 height=0.55, n_labels=4, unique_bar=True)
                p.enable_parallel_projection()
                p.view_xy()
                # 俯视格必须有坐标：没有刻度就只是一张色块图。
                p.show_bounds(xtitle=_axis(xlabel, "X"), ytitle=_axis(ylabel, "Y"),
                              fmt="%.3g", location="outer", show_zaxis=False,
                              show_zlabels=False, n_xlabels=4, n_ylabels=4)
                p.add_axes()
            else:
                p.add_mesh(surface, scalars="Z", cmap=cmap_used, style="wireframe",
                           line_width=0.6, show_scalar_bar=False)
                p.show_bounds(xtitle=_axis(xlabel, "X"), ytitle=_axis(ylabel, "Y"),
                              ztitle=_axis(zlabel, "Z"), fmt="%.3g", location="outer",
                              n_xlabels=4, n_ylabels=4, show_zlabels=False)
                # 线框本身没有数值参照，z 刻度又和曲面格一样会糊，所以补一条竖色条承担量程。
                # unique_bar 必须给：一个 Plotter 只有一块共享色条对象，不新建就只是把别格的搬走。
                p.add_scalar_bar(vertical=True, position_x=0.88, position_y=0.22,
                                 height=0.55, n_labels=4, unique_bar=True)
                p.camera_position = cam
                p.add_axes()
            text = _caps(head, False)
            if text:
                _pv_text(p, text, font_file)

        if gallery:
            # 组图：一个画面一个独立窗口。VTK 没有「只截某个子图」的能力，想拿三张各自全尺寸的
            # PNG 就只能开三次软渲染——数值段仍是同一份 d，三张图不会互相矛盾。
            for idx, (kind, cn) in enumerate(_GALLERY):
                head = (f"{str(title)[:44]} · {cn}" if title and (cjk_ok or not _has_cjk(title))
                        else (cn if cjk_ok else kind))
                p = _pv.Plotter(off_screen=True, window_size=_pv_window_size(dpi, 1))
                try:
                    if kind == "smooth":
                        _smooth_panel(p, head=head, small=False, axes=False)
                    else:
                        _side_panel(p, kind, head)
                    p.reset_camera()
                    if not _pv_screenshot(p, paths[idx]):   # 只走 screenshot/原生取图，绝不 plot()
                        raise _EngineError(
                            f"pyvista 组图第 {idx + 1} 张（{cn}）未产出非空 PNG")
                    if idx == 0:
                        _export(p, out)                     # 矢量件只跟主图走
                finally:
                    _close(p)                               # 每格渲染完立刻释放显存/内存
                charts.append({"kind": kind, "title": cn, "url": _image_url(paths[idx]),
                               "file_name": paths[idx].name})
        else:
            shape = {"shape": (1, panels)} if triptych else {}     # 声明二
            plotter = _pv.Plotter(off_screen=True, window_size=_pv_window_size(dpi, panels), **shape)
            if triptych:
                plotter.subplot(0, 0)
            _smooth_panel(plotter, head=str(title), small=triptych, axes=triptych)
            if triptych:
                # ② 等高线投影：等值线压到底面 + 半透明曲面参照，正交俯视（透视会让等高线变形）
                plotter.subplot(0, 1)
                contour_lines, contour_flat = _pv_contour_floor(surface, _CONTOUR_LEVELS)
                plotter.add_mesh(_pv_base_plane(bounds, 0.04 * (bounds[5] - bounds[4])),
                                 color="#f4f6f8", show_edges=False, lighting=False)
                try:
                    plotter.add_mesh(contour_flat, scalars="Z", cmap=cmap_used,
                                     render_lines_as_tubes=True, line_width=2.2,
                                     lighting=True, show_scalar_bar=False)
                except Exception as exc:                # 管子化渲染在部分 VTK 构建里不可用，退回细线
                    logger.warning("等高线管子化渲染失败，改用普通线宽：%s: %s",
                                   type(exc).__name__, exc)
                    plotter.add_mesh(contour_flat, scalars="Z", cmap=cmap_used,
                                     line_width=1.6, show_scalar_bar=False)
                plotter.add_mesh(surface, cmap=cmap_used, opacity=0.22, show_edges=False,
                                 smooth_shading=True, lighting=True, show_scalar_bar=False)
                plotter.add_scalar_bar(vertical=True, position_x=0.86, position_y=0.22,
                                       height=0.55, n_labels=4, unique_bar=True)
                plotter.enable_parallel_projection()
                plotter.view_xy()
                # 俯视格必须有坐标：没有刻度就只是一张色块图。
                # use_2d=True 不能用——它的标签按**整窗**坐标摆放，三视图里会跑到隔壁格子上（实测），
                # 所以照旧用 3D 包围盒，只把退化成一个点的 z 轴关掉。
                plotter.show_bounds(xtitle=_axis(xlabel, "X"), ytitle=_axis(ylabel, "Y"),
                                    fmt="%.3g", location="outer", show_zaxis=False,
                                    show_zlabels=False, n_xlabels=4, n_ylabels=4)
                plotter.add_axes()
                _pv_text(plotter, "② 等高线投影" if cjk_ok else "2) contour projection", font_file)

                # ③ 线框：直接看插值网格的疏密，cubic/nearest 的台阶在这里藏不住
                plotter.subplot(0, 2)
                plotter.add_mesh(surface, scalars="Z", cmap=cmap_used, style="wireframe",
                                 line_width=0.6, show_scalar_bar=False)
                plotter.show_bounds(xtitle=_axis(xlabel, "X"), ytitle=_axis(ylabel, "Y"),
                                    ztitle=_axis(zlabel, "Z"), fmt="%.3g", location="outer",
                                    n_xlabels=4, n_ylabels=4, show_zlabels=False)
                # 线框本身没有数值参照，z 刻度又和 ① 一样会糊，所以这里补一条竖色条承担量程。
                # unique_bar 必须给：一个 Plotter 只有一块共享的色条对象，不新建就只是把 ① 那条搬走，
                # ②③ 两格实测都是空的。
                plotter.add_scalar_bar(vertical=True, position_x=0.88, position_y=0.22,
                                       height=0.55, n_labels=4, unique_bar=True)
                plotter.camera_position = cam
                plotter.add_axes()
                _pv_text(plotter, "③ 线框（插值网格）" if cjk_ok else "3) wireframe", font_file)

            plotter.reset_camera()
            if not _pv_screenshot(plotter, out):                   # 声明三：绝不 plot()
                raise _EngineError("pyvista 未产出非空 PNG（screenshot 与 VTK 原生取图都失败）")
            _export(plotter, out)
    except SurfaceError:
        raise
    except Exception as exc:
        raise _EngineError(f"pyvista 渲染失败：{type(exc).__name__}: {exc}") from exc
    finally:
        _close(plotter)
        del Xg, Yg, Zg

    cost = time.monotonic() - t0
    if not out.is_file() or out.stat().st_size < 1024:
        _drop_outputs(out)             # 主图都没出来，矢量件和组图兄弟件都不能留在目录里冒充产物
        raise _EngineError("pyvista 的 PNG 落盘校验失败，渲染未真正产出图片")
    bad = [cn for (kind, cn), p in zip(_GALLERY, paths)
           if kind != "smooth" and (not p.is_file() or p.stat().st_size < 1024)]
    if bad:
        _drop_outputs(out)
        raise _EngineError("pyvista 组图落盘校验失败，缺：" + "、".join(bad))
    if exports_failed:
        note = _note_add(note, "、".join(exports_failed))
    logger.info("3D 曲面完成 engine=pyvista points=%d grid=%dx%d method=%s panels=%d size=%s cost=%.2fs",
                len(xs), grid_resolution, grid_resolution, used, panels,
                storage.human_size(out.stat().st_size), cost)
    return {
        "image_url": f"/api/images/{out.name}",
        "grid_shape": (int(grid_resolution), int(grid_resolution)),
        "method_used": used,
        "method_bands": dict(d["bands"]),
        "engine_used": "pyvista",
        "views": mode,
        "panels": len(charts) if gallery else panels,
        # 与 matplotlib 版同形：组图给三张，其余一张，前端只认 charts
        "charts": charts or [{"kind": mode, "title": str(title or "三维曲面"),
                              "url": f"/api/images/{out.name}", "file_name": out.name}],
        "points_used": int(len(xs)),
        "dropped_points": int(dropped),
        "extrapolated_cells": int(filled),
        # 诊断 / 留出自检 / 可复现记录：两个引擎、同步与异步都必须给同一份实话
        "diagnostics": dict(d.get("diag") or {}),
        "holdout": dict(d.get("holdout") or {}),
        "provenance": dict(d.get("provenance") or {}),
        "cmap_used": cmap_used,
        "exports": exports_done,
        "export_errors": exports_failed,
        "note": note,
        "elapsed_seconds": round(cost, 2),
    }


# --------------------------------------------------------------------- 数据入口

def _short(v: object, limit: int = 24) -> str:
    """给 DEBUG 日志用的原值短形：只截断，不改写，且只在 log level=debug 时才会被调用。"""
    s = "" if v is None else str(v)
    return s if len(s) <= limit else s[:limit] + "…"


def _resolve_axis(name: str, cols: list[str]) -> str:
    """模型报回来的轴名 → 实际列名，判据在 `excel_tool.match_column`（只归一空白与大小写）。

    模型常把 `定容\n热容 Cv` 写成 `定容热容 Cv`，或自己加/删一个空格。以前这里只做精确匹配，
    一个字对不上就抛「列不存在」，而用户看到的像是后端读不到数据。
    """
    return excel_tool.match_column(name, cols)


def xyz_from_rows(rows: list[dict], x_col: str = "", y_col: str = "",
                  z_col: str = "", max_points: int | None = None) -> dict:
    """从表格行里取三条数值列，供 /api/jobs(kind=surface3d) 与科研绘图共用。

    指定了列名就严格按列名取；没指定时自动挑三个数值列，只有两个数值列
    就把首个文本列按出现顺序编码成 X（分类变量的常规画法），并在 note 里说清是编码值。

    「数值列」的判据在 `excel_tool`：整列里**能转成数字的非空格子占 `MIN_NUMERIC_SHARE`（当前 30%）**
    就算数值列，转不下的行（脚注、空缺、`290 K` 这类带单位写法）单独丢掉并在 note 里报数——
    早先这里要求逐格全过，真实表格几乎必挂，症状正是「模型认出了列，后端说没有数值列」。
    """
    cap = int(max_points or _cfg.get("max_points") or MAX_POINTS)
    if not rows:
        raise SurfaceError("没有可读取的数据行")
    cols = [c for c in (rows[0].keys() if rows else []) if c]
    if len(cols) < 3:
        raise SurfaceError(f"3D 曲面需要 X/Y/Z 三列，当前只有 {len(cols)} 列：{', '.join(cols)}")

    def probe(name: str) -> list:
        """该列实际有内容的格子（空串/NaN 不进分母，否则每列零星空缺会拖垮判定）。"""
        return [r.get(name) for r in rows if not excel_tool.is_blank_cell(r.get(name))]

    series = {c: excel_tool.column_series(rows, c) for c in cols}
    stat = {c: (sum(1 for v in series[c] if v is not None), len(probe(c))) for c in cols}

    def is_numeric(name: str) -> bool:
        got, total = stat.get(name, (0, 0))
        return got >= MIN_POINTS and (not total or got / total >= excel_tool.MIN_NUMERIC_SHARE)

    asked: dict[str, str] = {}
    for axis, raw in (("x", x_col), ("y", y_col), ("z", z_col)):
        name = str(raw or "").strip()
        if not name:
            asked[axis] = ""
            continue
        if name in cols:
            asked[axis] = name
            continue
        hit = _resolve_axis(name, cols)
        if not hit:
            raise SurfaceError(f"列不存在：{name}（{axis.upper()} 轴）；可用列：{', '.join(cols)}")
        logger.info("[SURFACE] %s 轴给的列名「%s」按空白归一对到实际列「%s」",
                    axis.upper(), name, hit)
        asked[axis] = hit

    nums = [c for c in cols if is_numeric(c)]
    txts = [c for c in cols if c not in nums]
    # 自动选轴时才用得上：`序号 1,2,3…` 这种行号列当然是数值列，拿它当轴会画出一条
    # 等距直线，把真正的自变量挤出画面。用户点名的列永远照用，不做任何剔除。
    row_idx = {c for c in nums if excel_tool.is_row_index(c, series[c])}
    if row_idx and not any(asked.values()):
        logger.info("[SURFACE] 自动选轴绕开行号列：%s", ", ".join(sorted(row_idx)))
    for axis, col in asked.items():
        if col and col not in nums:
            logger.warning("[SURFACE] 指定的 %s 轴列「%s」被判为非数值列：可转数 %d/%d，阈值 %.0f%%",
                           axis.upper(), col, stat[col][0], stat[col][1],
                           excel_tool.MIN_NUMERIC_SHARE * 100)
    # 判定过程要能在日志里复原：哪个用户文件被读成了什么样，只看返回值是猜不出来的。
    # 这里只报列名与比例，原值不进日志（形状指纹见 excel_tool._fingerprint）。
    logger.info("[SURFACE] %d 行 · 数值列 %s · 非数值列 %s", len(rows),
                ", ".join(f"{c}({stat[c][0]}/{stat[c][1]})" for c in nums) or "无",
                ", ".join(f"{c}({stat[c][0]}/{stat[c][1]})" for c in txts) or "无")
    if logger.isEnabledFor(logging.DEBUG):
        for i, r in enumerate(rows[:3]):
            logger.debug("[SURFACE] 第 %d 行原值：%s", i + 1,
                         {c: _short(r.get(c)) for c in cols})

    auto = list(asked.values())
    taken = {v for v in auto if v}
    coded: list[str] = []
    for i, axis in enumerate(("x", "y", "z")):
        if auto[i]:
            continue
        pool = [c for c in nums if c not in taken]
        if len(pool) > 1:
            pool = [c for c in pool if c not in row_idx] or pool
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
                f"没有合适的列可作为 {axis.upper()} 轴：可用数值列只有 {len(nums)} 个"
                f"（{', '.join(nums) or '无'}；各列可转数比例见后端日志 [SURFACE]），"
                f"请显式指定 x_col/y_col/z_col")

    # 三轴逐行配对，任何一轴在这一行缺数就整行不画——跳过空值会把 X/Y 拉错位，
    # 画出一条数据里根本不存在的趋势。
    plan = []
    for axis, col in zip(("x", "y", "z"), auto):
        if not is_numeric(col):
            if axis == "z":
                got, total = stat.get(col, (0, 0))
                raise SurfaceError(f"Z 轴「{col}」不是数值列：{total} 个非空格子里只有 {got} 个"
                                   "能转成数字，请改选一列真实测量值")
            plan.append((axis, col, True))
            if col not in coded:
                coded.append(col)
        else:
            plan.append((axis, col, False))

    data: dict[str, list[float]] = {"x": [], "y": [], "z": []}
    seen: dict[str, dict[str, int]] = {}
    dropped = 0
    for i in range(len(rows)):
        vals: list[float] = []
        broken = False
        for axis, col, is_coded in plan:
            if is_coded:
                key = str(rows[i].get(col) or "").strip() or "空"
                bucket = seen.setdefault(col, {})
                vals.append(float(bucket.setdefault(key, len(bucket))))
            else:
                v = series[col][i]
                if v is None:
                    broken = True
                    break
                vals.append(v)
        if broken:
            dropped += 1
            continue
        for (axis, _, _), v in zip(plan, vals):
            data[axis].append(v)

    n = len(data["x"])
    if n > cap:
        raise SurfaceError(f"数据点过多（{n} > {cap}），请先抽样后再画 3D 曲面")
    if n < MIN_POINTS:
        detail = "、".join(f"{col} 有效 {stat.get(col, (0, 0))[0]} 行" for _, col, _ in plan)
        raise SurfaceError(f"三条轴能同时配上数字的行只有 {n} 行（{detail}），"
                           f"3D 曲面至少需要 {MIN_POINTS} 个点；"
                           "缺值的行已按整行丢弃，不参与插值")
    labels = (auto[0], auto[1], auto[2])
    note = f"轴映射：{labels[0]}(X) / {labels[1]}(Y) / {labels[2]}(Z)"
    if coded:
        note += f"；其中「{'、'.join(coded)}」按出现顺序编码为 0,1,2…，不是真实物理量"
    if dropped:
        note += f"；{dropped} 行因三轴未同时取到数字未参与绘图"
    logger.info("[SURFACE] 选定 %s(X)/%s(Y)/%s(Z)：%d 行入图，%d 行缺值丢弃",
                labels[0], labels[1], labels[2], n, dropped)
    return {"x": data["x"], "y": data["y"], "z": data["z"],
            "columns": {"x": labels[0], "y": labels[1], "z": labels[2]},
            "rows": n, "note": note, "dropped_rows": dropped}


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
    views: Literal["single", "triptych", "gallery"] = Field(
        default="gallery",
        description="single=单视图；triptych=三画面合成一张；"
                    "gallery=同一份插值结果输出三张独立 PNG（平滑曲面/等高线投影/线框）供挑选")
    exports: list[Literal["svg", "pdf"]] = Field(
        default_factory=list, description="追加的矢量导出格式（PNG 主图必出，这里只加下载件）")


class Surface3DChart(BaseModel):
    """组图里的一张独立图片：前端只要认这个数组，就不用拿 views 反推该渲染几张。"""
    kind: str = Field(description="画面种类：smooth/contour/wireframe，合成与单视图时为模式名本身")
    title: str = Field(default="", description="中文画面名，直接用作图片标题")
    url: str = Field(default="", description="可直接 <img src> 的图片地址")
    file_name: str = Field(default="", description="落盘文件名，用于另存/下载与历史对账")
    id: str = Field(default="", description="该图在「我的图片」历史里的记录 id（写历史失败时为空）")


class Surface3DResponse(BaseModel):
    ok: bool = False
    image_url: str = ""
    method_used: str = ""
    grid_shape: list[int] = Field(default_factory=list)
    points_used: int = 0
    extrapolated_cells: int = 0
    views: str = "single"
    panels: int = 1
    # 一次渲染产出的所有图片（gallery=三张，single/triptych=一张）。
    # image_url 恒等于 charts[0].url，保留它是为了不破坏既有调用方。
    charts: list[Surface3DChart] = Field(default_factory=list)
    exports: dict[str, str] = Field(default_factory=dict)
    export_errors: list[str] = Field(default_factory=list)
    # 各插值方法实际补出的格数：同步接口不许比异步任务少说一半实话，
    # 否则「cubic 只补了 200 格、图面主要由 nearest 决定」这种事实只有刷新页面才看得到。
    method_bands: dict[str, int] = Field(default_factory=dict)
    # 退化诊断（SVD 退化度、去重合并数、凸包内外格数、每档为什么失败）：
    # 「cubic 补不出格子」必须能说清是数据问题还是网格问题，否则用户只能猜。
    diagnostics: dict[str, Any] = Field(default_factory=dict)
    # 留出法自检（RMSE/MAE/R² + 凸包外测试点数）：曲面可信度的机械证据
    holdout: dict[str, Any] = Field(default_factory=dict)
    # 版本与参数快照：同一次图换 scipy 版本可能换判定，事后要能复现
    provenance: dict[str, Any] = Field(default_factory=dict)
    note: str = ""
    elapsed_seconds: float = 0.0
    id: str = ""
    error: str = ""


def _image_name(uid: str) -> str:
    return f"{int(time.time())}-{(uid or 'anon')[:8]}-{uuid.uuid4().hex[:6]}.png"


def chart_rows(info: dict) -> list[dict]:
    """把渲染结果收敛成「这次到底产出了几张图」的清单，同步接口与 jobs 共用一份口径。

    渲染函数一定给 charts；万一拿到的是老形状（只有 image_url），就按主图补一条，
    但绝不凭空多造 URL——查不到的文件宁可让前端显示失败，也不能给一个 404 图片地址。
    """
    rows: list[dict] = []
    for c in (info.get("charts") or []):
        url = str((c or {}).get("url") or "")
        if not url:
            continue
        rows.append({"kind": str(c.get("kind") or ""),
                     "title": str(c.get("title") or ""),
                     "url": url,
                     "id": str(c.get("id") or ""),
                     "file_name": str(c.get("file_name") or url.rsplit("/", 1)[-1])})
    if not rows and info.get("image_url"):
        url = str(info["image_url"])
        rows.append({"kind": str(info.get("views") or "single"), "title": "三维曲面",
                     "id": str(info.get("id") or ""),
                     "url": url, "file_name": url.rsplit("/", 1)[-1]})
    return rows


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
                      view_elev=req.view_elev, view_azim=req.view_azim,
                      views=req.views, exports=tuple(req.exports or ()))
        with _gate:
            if _cfg["engine_effective"] != "pyvista":
                return generate_smooth_3d_surface(req.x, req.y, req.z, path, **kwargs)
            try:
                return generate_smooth_3d_surface_pyvista(req.x, req.y, req.z, path, **kwargs)
            except _EngineError as exc:
                # 兜底必须留痕：图确实是 matplotlib 画的，就不能对外说成 pyvista 出的图
                logger.error("pyvista 渲染未成功，已回落 matplotlib：%s", exc)
                _drop_outputs(path)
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
        _drop_outputs(path)
        logger.error("3D 曲面渲染超过 %.0fs 未完成 grid=%d points=%d", timeout,
                     req.grid_resolution, n)
        raise SurfaceError(f"渲染超时（超过 {timeout:.0f} 秒），请降低网格分辨率或减少数据点") from None
    except SurfaceError:
        _drop_outputs(path)
        raise
    except Exception as exc:
        _drop_outputs(path)
        logger.exception("3D 曲面渲染出现未预期异常：%s: %s", type(exc).__name__, exc)
        raise SurfaceError(f"渲染失败：{type(exc).__name__}: {exc}") from exc

    charts = chart_rows(info)
    info["charts"] = charts
    base = (req.title or f"3D 曲面 · {info['method_used']} · {info['points_used']} 点")[:200]
    try:
        # 组图的每一张都是真实产物，必须各自进历史：否则「我的图片」里只看到第 1 张，
        # 另外两张成了没人认领、也永远不会被清理的孤儿文件。
        for c in charts:
            p = storage.images_dir() / c["file_name"]
            try:
                csize = p.stat().st_size
            except OSError:
                csize = 0
            rec = db.add_image(uid, f"{base} · {c.get('title') or c['kind']}"[:200],
                               c["file_name"], csize)
            c["id"] = rec["id"]
            if c["file_name"] == name:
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
# 候选表与字形探针在 app.font_gate：docker build 的闸门和这里必须问同一个问题。
_cjk_font: str | None = None
_cjk_font_file: str = ""
_cjk_glyph_ok: bool = False
_font_cache_rebuilt: bool = False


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


def _rebuild_font_list() -> bool:
    """让 matplotlib 丢掉 fontList 缓存重扫系统字体，返回是否真的重扫过。

    字体装在 pip 之后、或本机在装字体前就渲染过一次，缓存里的 ttflist 就是没有中文；
    这种失败 fc-list 完全看不出来，只能重扫。_load_fontmanager 是 matplotlib 的私有接口，
    整段包在 try 里：改名或改签名的最坏结果是维持原状，而不是把渲染搞崩。
    """
    global _font_cache_rebuilt
    try:
        from matplotlib import font_manager
        font_manager._load_fontmanager(try_read_cache=False)
        _font_cache_rebuilt = True
        logger.warning("matplotlib 字体缓存里没有中文字体，已丢弃 fontList 缓存重扫系统字体")
        return True
    except Exception as exc:
        logger.warning("重扫系统字体失败：%s: %s", type(exc).__name__, exc)
        return False


def _scan_cjk(rebuild: bool = True) -> tuple[str, str]:
    """扫一个能按 normal 字重解析、且字形表真含汉字的中文字体，返回 (族名, 字体文件)。

    只有瘦身字重（如 Noto Sans SC 可变字体的 Thin 实例）时，matplotlib 会打
    "Failed to find font weight normal" 然后悄悄用细体：字形还在，但字重不对。
    所以先要 400 字重的族，全都没有才退而求其次接受细体，而不是误报「没有中文字体」。
    """
    try:
        from matplotlib import font_manager
    except Exception as exc:
        logger.warning("扫描系统中文字体失败，按无 CJK 字体处理：%s: %s",
                       type(exc).__name__, exc)
        return "", ""

    def key(p: Any) -> str:
        # findfont 回的是 FontPath（str 子类），和 ttflist 里的 fname 未必同一实例；
        # 统一成小写正斜杠字符串再比，否则路径大小写差异会把可用字体误判成没有。
        return str(p or "").replace("\\", "/").lower()

    fm_log = logging.getLogger("matplotlib.font_manager")
    prev_level = fm_log.level
    # 探测本身会让 matplotlib 为“只有细字重的可变字体”打 WARNING；结论我们已经自己判定，
    # 这里把 font_manager 的日志临时提到 ERROR，免得每次渲染前都刷无用告警。
    fm_log.setLevel(logging.ERROR)
    try:
        by_file: dict[str, set[str]] = {}
        regular: set[str] = set()
        for f in font_manager.fontManager.ttflist:
            by_file.setdefault(key(f.fname), set()).add(f.name)
            if _weight_num(getattr(f, "weight", 0)) == 400:
                regular.add(f.name)
        thin_hit: tuple[str, str] = ("", "")
        for name in _CJK_CANDIDATES:
            try:
                path = font_manager.findfont(
                    font_manager.FontProperties(family=name, weight="normal"),
                    fallback_to_default=False)
            except Exception:
                continue
            if name not in by_file.get(key(path), ()):
                continue                        # 解析到了别的字体文件，等于没装
            if not _font_gate.glyph_covers(path):
                continue                        # 族名对上了但 cmap 里没汉字，照样是方块
            if name in regular:
                return name, str(path)
            thin_hit = (name, str(path))
        if thin_hit[0]:
            return thin_hit
    finally:
        fm_log.setLevel(prev_level)
    if rebuild:
        # 一个都没扫到最常见的成因就是缓存陈旧，重扫一次再试（只试一次，不递归）
        if _rebuild_font_list():
            return _scan_cjk(rebuild=False)
    return "", ""


def _apply_fonts() -> str:
    """把系统里真实存在、且字形表含汉字的中文字体排到 sans-serif 队首，返回用到的字体名。"""
    global _cjk_font, _cjk_font_file, _cjk_glyph_ok
    if _cjk_font is None:
        _cjk_font, _cjk_font_file = _scan_cjk()
        _cjk_glyph_ok = bool(_cjk_font)
        if not _cjk_font:
            logger.error("未找到中文字体（容器需安装 fonts-noto-cjk 并重建镜像，"
                         "matplotlib 的 fontList 缓存也要清），"
                         "3D 曲面图的中文标题与轴标签会显示为方框")
    # 队首放探测到的族，后面仍补齐整张候选表：matplotlib 自己会按序回退，
    # 万一某个进程里 rcParams 被别的库改过，候选链还在而不是只剩一个 DejaVu。
    chain: list[str] = []
    for cand in ((_cjk_font,) if _cjk_font else ()) + _CJK_CANDIDATES + ("DejaVu Sans",):
        if cand and cand not in chain:
            chain.append(cand)
    plt.rcParams["font.sans-serif"] = chain
    plt.rcParams["axes.unicode_minus"] = False
    # 负号必须关 unicode：默认用 U+2212 渲染，中文字体族里常常没有这个字形，
    # 表现是「-0.968」显示成方块，而且日志一条都不报。
    plt.rcParams["font.family"] = "sans-serif"
    # fonttype=42 让 PDF/PS 内嵌 TrueType 而不是 Type3 位图字形：
    # Type3 下中文虽在，但放大发虚、文本抽不出来，投稿系统按「矢量图」验时会打回。
    plt.rcParams["pdf.fonttype"] = 42
    plt.rcParams["ps.fonttype"] = 42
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
        views=str(info.get("views") or "single"),
        panels=int(info.get("panels") or 1),
        charts=list(info.get("charts") or []),
        exports=dict(info.get("exports") or {}),
        export_errors=list(info.get("export_errors") or []),
        method_bands=dict(info.get("method_bands") or {}),
        diagnostics=dict(info.get("diagnostics") or {}),
        holdout=dict(info.get("holdout") or {}),
        provenance=dict(info.get("provenance") or {}),
        note=info["note"], elapsed_seconds=info["elapsed_seconds"], id=info.get("id", ""))


@router.get("/api/surface3d/exports/{name}", summary="下载 3D 曲面的矢量图（SVG / PDF）")
def get_surface_export(name: str, request: Request):
    """矢量件与 PNG 同目录，但 `/api/images/{name}` 只认 .png，所以单开一条带鉴权的下载路由。

    只做三件事：登录校验、后缀白名单、路径必须落在 images 目录内。
    `FileResponse(filename=…)` 自带 `Content-Disposition: attachment`，浏览器直接落盘，
    不会像裸 `media_type` 那样把 PDF 塞进一个新标签页。
    """
    current_user(request)
    ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
    if not storage.SAFE_NAME.match(name) or ext not in _EXPORT_TYPE:
        raise HTTPException(400, "非法的矢量文件名（只支持 .svg / .pdf）")
    root = storage.images_dir().resolve()
    path = (root / name).resolve()
    if not path.is_relative_to(root):
        raise HTTPException(400, "非法的矢量文件路径")
    if not path.is_file():
        raise HTTPException(404, "矢量文件不存在或已被清理")
    return FileResponse(path, media_type=_EXPORT_TYPE[ext], filename=name)
