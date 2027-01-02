"""数据/公式图表渲染：2D多序列、3D散点/曲面、统计摘要。

供 chart 任务与 PPT 数据页共用，避免两处各画一份。
公式支持一元 y=f(x) 与二元 z=f(x,y) 曲面；数据支持多数值列同图对比。

绘图规范借鉴 nature 系列期刊的通用图件要求（方法层面，非原文案）：
色盲友好配色（Okabe-Ito）、只留左/下轴线、刻度朝外、网格克制、
图内标注只标关键极值——图是证据，不是装饰。
"""
import io
import math

# Okabe-Ito 色盲友好配色（蓝/橙/绿/粉/天蓝/朱红/黄/黑）；
# 黄色在白底对比弱，排在靠后位置，仅多序列时才用到。
NATURE_PALETTE = ["#0072B2", "#E69F00", "#009E73", "#CC79A7",
                  "#56B4E9", "#D55E00", "#F0E442", "#000000"]
PALETTE = NATURE_PALETTE  # 兼容旧引用
# 颜色之外再用标记形状区分序列（色盲/灰度打印仍可辨）
MARKERS = ["o", "s", "^", "D", "v", "P", "X", "*"]
SEQUENTIAL_CMAP = "viridis"  # 感知均匀、色盲安全的连续色标

STYLE = {
    "axis_linewidth": 0.8,     # 轴线细而明确
    "tick_length": 3.5,        # 刻度朝外、短
    "tick_width": 0.8,
    "tick_labelsize": 10,
    "labelsize": 11,           # 轴标题含单位时仍可读
    "titlesize": 12,
    "legend_fontsize": 9.5,
    "annotate_fontsize": 9,
    "grid_alpha": 0.18,        # 网格只作读数辅助，不抢数据
    "grid_linewidth": 0.6,
    "line_width": 1.8,
    "marker_size": 4.0,
    "max_annotated_series": 2,  # 图内标注克制：超过 2 条序列只标全局极值
}


def _apply_nature_style(ax, xlabel="", ylabel="", title=""):
    """nature 式轴线/刻度规范：去上/右边框、刻度朝外、仅 y 向淡网格。"""
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_linewidth(STYLE["axis_linewidth"])
        ax.spines[side].set_color("#333333")
    ax.tick_params(direction="out", length=STYLE["tick_length"],
                   width=STYLE["tick_width"],
                   labelsize=STYLE["tick_labelsize"], colors="#333333")
    ax.set_axisbelow(True)
    ax.grid(axis="y", alpha=STYLE["grid_alpha"],
            linewidth=STYLE["grid_linewidth"], color="#666666")
    ax.set_xlabel(xlabel, fontsize=STYLE["labelsize"])
    ax.set_ylabel(ylabel, fontsize=STYLE["labelsize"])
    if title:
        ax.set_title(title, fontsize=STYLE["titlesize"],
                     fontweight="bold", loc="left")


def _setup():
    import matplotlib
    matplotlib.use("Agg")
    import matplotlib.pyplot as plt
    try:
        from .pdf_report import pick_cjk_font
        font = pick_cjk_font()
    except Exception:
        font = None
    if font:
        plt.rcParams["font.family"] = "sans-serif"
        plt.rcParams["font.sans-serif"] = [font, "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    plt.rcParams["axes.linewidth"] = STYLE["axis_linewidth"]
    plt.rcParams["xtick.direction"] = plt.rcParams["ytick.direction"] = "out"
    plt.rcParams["font.size"] = STYLE["tick_labelsize"]
    return plt


def column_stats(values):
    """一列数值的统计摘要（PPT 数据页/讲者备注用）。"""
    vals = [v for v in values if v is not None and math.isfinite(v)]
    if not vals:
        return None
    n = len(vals)
    mean = sum(vals) / n
    var = sum((v - mean) ** 2 for v in vals) / n
    s = sorted(vals)
    return {"n": n, "min": s[0], "max": s[-1], "mean": mean,
            "median": s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2,
            "std": math.sqrt(var),
            "trend": "上升" if s[-1] > s[0] else "下降" if s[-1] < s[0] else "平稳"}


def render_series(xs, series, title="", xlabel="", ylabel="", kind="line"):
    """多序列 2D 图：series=[(名称,[y...]),...]，xs 可为数值或类目标签。"""
    plt = _setup()
    fig, ax = plt.subplots(figsize=(8, 4.8), dpi=170)
    numeric = all(isinstance(v, (int, float)) for v in xs)
    xplot = xs if numeric else list(range(len(xs)))
    for i, (name, ys) in enumerate(series):
        c = PALETTE[i % len(PALETTE)]
        if kind == "bar":
            w = 0.8 / max(1, len(series))
            ax.bar([x + (i - (len(series) - 1) / 2) * w for x in xplot],
                   ys, width=w, color=c, label=name, edgecolor="white",
                   linewidth=0.5)
        elif kind == "scatter":
            ax.scatter(xplot, ys, s=34, color=c, alpha=0.9, label=name,
                       marker=MARKERS[i % len(MARKERS)],
                       edgecolors="white", linewidths=0.5)
        else:
            ax.plot(xplot, ys, marker=MARKERS[i % len(MARKERS)],
                    ms=STYLE["marker_size"], lw=STYLE["line_width"],
                    color=c, label=name)
    # 图内标注克制：序列少时标各序列最大值，多时只标全局最大值，
    # 避免每个峰都挂数字把图变成表格（nature 图件惯例）。
    if kind != "bar" and series:
        if len(series) <= STYLE["max_annotated_series"]:
            targets = [(i, max(range(len(ys)), key=lambda k: ys[k]))
                       for i, (_n, ys) in enumerate(series) if ys]
        else:
            i = max(range(len(series)),
                    key=lambda t: max(series[t][1] or [float("-inf")]))
            vals = series[i][1]
            targets = [(i, max(range(len(vals)), key=lambda k: vals[k]))] \
                if vals else []
        for i, j in targets:
            ys = series[i][1]
            ax.annotate(f"{ys[j]:.3g}", (xplot[j], ys[j]),
                        textcoords="offset points", xytext=(0, 8),
                        ha="center", fontsize=STYLE["annotate_fontsize"],
                        color=PALETTE[i % len(PALETTE)])
    if not numeric:
        step = max(1, len(xs) // 12)
        ax.set_xticks(xplot[::step])
        ax.set_xticklabels([str(xs[i]) for i in range(0, len(xs), step)],
                           rotation=30, ha="right")
    _apply_nature_style(ax, xlabel, ylabel, title)
    if len(series) > 1:
        ax.legend(frameon=False, fontsize=STYLE["legend_fontsize"],
                  handlelength=1.6)
    fig.tight_layout()
    buf = io.BytesIO(); fig.savefig(buf, format="png"); plt.close(fig)
    return buf.getvalue()


def render_surface(xs, ys, zs, title="", xlabel="x", ylabel="y", zlabel="z"):
    """3D 曲面（网格数据 plot_surface，散点数据 trisurf）+ 等高投影。"""
    plt = _setup()
    fig = plt.figure(figsize=(8.5, 6.2), dpi=170)
    ax = fig.add_subplot(111, projection="3d")
    surf = ax.plot_trisurf(xs, ys, zs, cmap=SEQUENTIAL_CMAP, alpha=0.92,
                           linewidth=0.08, antialiased=True)
    zfloor = min(zs) - 0.08 * (max(zs) - min(zs) or 1)
    try:
        ax.contour(xs, ys, zs, zdir="z", offset=zfloor, cmap=SEQUENTIAL_CMAP,
                   alpha=0.5, linewidths=0.7)
    except Exception:
        pass
    # 只标极值两处，不在曲面上撒数字
    for idx in {zs.index(min(zs)), zs.index(max(zs))}:
        ax.text(xs[idx], ys[idx], zs[idx], f"  {zlabel}={zs[idx]:.3g}",
                fontsize=STYLE["annotate_fontsize"], color="#333333")
    ax.set_xlabel(xlabel, fontsize=STYLE["labelsize"])
    ax.set_ylabel(ylabel, fontsize=STYLE["labelsize"])
    ax.set_zlabel(zlabel, fontsize=STYLE["labelsize"])
    if title:
        ax.set_title(title, fontsize=STYLE["titlesize"],
                     fontweight="bold", loc="left")
    ax.tick_params(labelsize=STYLE["tick_labelsize"], colors="#333333")
    ax.view_init(elev=24, azim=-52)
    for pane in (ax.xaxis, ax.yaxis, ax.zaxis):
        pane.pane.set_alpha(0.08)
        pane.pane.set_edgecolor("#cccccc")
    cbar = fig.colorbar(surf, shrink=0.6, pad=0.08, label=zlabel)
    cbar.outline.set_visible(False)
    cbar.ax.tick_params(labelsize=STYLE["tick_labelsize"], length=0)
    fig.tight_layout()
    buf = io.BytesIO(); fig.savefig(buf, format="png"); plt.close(fig)
    return buf.getvalue()


def render_formula(expr, x_min=-5.0, x_max=5.0, y_min=None, y_max=None):
    """公式绘图：一元画曲线+零线+极值标注；含 y 变量画二元曲面。"""
    from .chart_data import eval_formula, formula_surface_rows, formula_rows
    if "y" in expr.replace("exp", "").replace("sinh", "").replace("cosh", ""):
        rows = formula_surface_rows(expr, x_min, x_max,
                                    y_min if y_min is not None else x_min,
                                    y_max if y_max is not None else x_max)
        return render_surface([float(r["x"]) for r in rows],
                              [float(r["y"]) for r in rows],
                              [float(r["z"]) for r in rows],
                              title=f"z = {expr}", zlabel="z")
    rows = formula_rows(expr, x_min, x_max)
    xs = [float(r["x"]) for r in rows]; ys = [float(r["y"]) for r in rows]
    plt = _setup()
    fig, ax = plt.subplots(figsize=(8, 4.8), dpi=170)
    ax.plot(xs, ys, lw=STYLE["line_width"], color=PALETTE[0],
            label=f"y = {expr}")
    ax.axhline(0, color="#999999", lw=0.8)
    ax.axvline(0, color="#999999", lw=0.8)
    for j in {ys.index(min(ys)), ys.index(max(ys))}:
        ax.plot(xs[j], ys[j], "o", ms=5, color=PALETTE[3])
        ax.annotate(f"({xs[j]:.2g}, {ys[j]:.3g})", (xs[j], ys[j]),
                    textcoords="offset points", xytext=(8, 8),
                    fontsize=STYLE["annotate_fontsize"])
    _apply_nature_style(ax, "x", "y", f"y = {expr}")
    ax.legend(frameon=False, fontsize=STYLE["legend_fontsize"],
              handlelength=1.6)
    fig.tight_layout()
    buf = io.BytesIO(); fig.savefig(buf, format="png"); plt.close(fig)
    return buf.getvalue()


def render_3d(kind, xs, ys, zs, title="", xlabel="x", ylabel="y", zlabel="z"):
    """多种3D立体图: scatter3d/surface3d/bar3d/line3d/contour3d, 返回PNG bytes。"""
    if kind == "surface3d":
        return render_surface(xs, ys, zs, title, xlabel, ylabel, zlabel)
    plt = _setup()
    fig = plt.figure(figsize=(8.5, 6.2), dpi=170)
    ax = fig.add_subplot(111, projection="3d")
    if kind == "bar3d":
        ux = sorted(set(xs)); uy = sorted(set(ys))
        xi = {v:i for i,v in enumerate(ux)}; yi = {v:i for i,v in enumerate(uy)}
        dx = 0.55; dy = 0.55
        z0 = [min(0.0, z) for z in zs]; dz = [abs(z) for z in zs]
        colors = [PALETTE[(xi[x]+yi[y]) % len(PALETTE)] for x,y in zip(xs,ys)]
        ax.bar3d([xi[x]-dx/2 for x in xs], [yi[y]-dy/2 for y in ys], z0, dx, dy, dz, color=colors, alpha=0.88, shade=True)
        ax.set_xticks(range(len(ux))); ax.set_xticklabels([f"{v:g}" for v in ux])
        ax.set_yticks(range(len(uy))); ax.set_yticklabels([f"{v:g}" for v in uy])
    elif kind == "line3d":
        ax.plot(xs, ys, zs, color=PALETTE[0], lw=2.4, marker="o", ms=4, markerfacecolor=PALETTE[1])
        ax.scatter(xs[:1], ys[:1], zs[:1], s=90, color="#2ca02c", label="起点")
        ax.scatter(xs[-1:], ys[-1:], zs[-1:], s=90, color="#d62728", label="终点")
        ax.legend(frameon=False)
    elif kind == "contour3d":
        ux = sorted(set(xs)); uy = sorted(set(ys))
        grid = {(x,y): z for x,y,z in zip(xs,ys,zs)}
        if len(ux) >= 2 and len(uy) >= 2 and len(grid) == len(ux)*len(uy):
            X = [[x for x in ux] for _ in uy]; Y = [[y for _ in ux] for y in uy]
            Z = [[grid[(x,y)] for x in ux] for y in uy]
            import numpy as np; X,Y,Z=np.array(X),np.array(Y),np.array(Z); cs = ax.contour(X, Y, Z, levels=14, cmap=SEQUENTIAL_CMAP, linewidths=1.2)
            ax.clabel(cs, fontsize=8, fmt="%.2g")
            ax.plot_surface(X, Y, Z, cmap=SEQUENTIAL_CMAP, alpha=0.28, linewidth=0)
        else:
            ax.tricontour(xs, ys, zs, levels=14, cmap=SEQUENTIAL_CMAP, linewidths=1.2)
            ax.plot_trisurf(xs, ys, zs, cmap=SEQUENTIAL_CMAP, alpha=0.25, linewidth=0)
    else:  # scatter3d
        sc = ax.scatter(xs, ys, zs, c=zs, cmap=SEQUENTIAL_CMAP, s=55, alpha=0.9, edgecolors="white", linewidths=0.4)
        cbar = fig.colorbar(sc, shrink=0.6, pad=0.08, label=zlabel); cbar.outline.set_visible(False)
    ax.set_xlabel(xlabel, fontsize=STYLE["labelsize"]); ax.set_ylabel(ylabel, fontsize=STYLE["labelsize"]); ax.set_zlabel(zlabel, fontsize=STYLE["labelsize"])
    if title: ax.set_title(title, fontsize=STYLE["titlesize"], fontweight="bold", loc="left")
    ax.tick_params(labelsize=STYLE["tick_labelsize"], colors="#333333")
    ax.view_init(elev=24, azim=-52)
    for pane in (ax.xaxis, ax.yaxis, ax.zaxis):
        pane.pane.set_alpha(0.08); pane.pane.set_edgecolor("#cccccc")
    fig.tight_layout()
    buf = io.BytesIO(); fig.savefig(buf, format="png"); plt.close(fig)
    return buf.getvalue()
