"""生成「能在用户本机直接跑的」绘图脚本（只拼字符串，服务端绝不执行）。

为什么用确定性模板而不是让大模型现写：
① 列名、dtype、图型、聚合口径在解析阶段已经是服务端算准的事实（IR / spec），模型只是
   把已知量再抄一遍，抄错一个列名脚本就 KeyError；
② 这条链路要求「下载后装完依赖就能出图」，LLM 产码保证不了这点（幻觉列名、漏 import），
   而模板产物可以过 compile() 这道语法闸门；
③ 图表任务本来秒级完成，接一次本地 8GB 模型要几十秒，只会让用户觉得更慢。
所以：输入是真实列名与真实口径，输出保证能编译；真跑一遍是用户本机的事。

Origin 那块按要求用 try/except 包住：没装 originpro / 没开 Origin 的电脑直接跳过并打一行
说明，备用通道仍是 matplotlib/seaborn，保证任何人都能出图。
"""
from __future__ import annotations

import json
import re

__all__ = ["chart_script", "surface_script", "assert_runnable"]

# 与服务端 jobs._chart_png 同一套配色与尺寸：本地重画必须和网页上看到的一致
_PALETTE = ["#3b82f6", "#2e7d5b", "#b85c79", "#2a9d8f", "#b45309", "#6b7280"]
_CHART_CN = {"line": "折线图", "bar": "柱状图", "scatter": "散点图", "pie": "饼图"}
# 与服务端 pdf_report.cjk_font()/jobs._png_font_stack() 的候选顺序保持一致
_FONT_NAMES = ["Noto Sans CJK SC", "Source Han Sans SC", "Microsoft YaHei", "SimHei",
               "PingFang SC", "WenQuanYi Zen Hei", "WenQuanYi Micro Hei"]
_FONT_FILES = ["msyh.ttc", "msyh.ttf", "simhei.ttf", "NotoSansCJKsc-Regular.otf",
               "SourceHanSansSC-Regular.otf", "PingFang.ttc"]
_KINDS = ("line", "bar", "scatter", "pie")
_METHODS = ("cubic", "linear", "nearest")


def _q(v: object) -> str:
    """把值写成 Python 字面量。

    json.dumps 对 str/int/float/bool/None/list/dict 的输出同时是合法 Python 字面量，
    列名里出现引号、反斜杠、换行都会被转义——手写 repr 最容易在这三处翻车。
    """
    return json.dumps(v, ensure_ascii=False, default=str)


def _check_name(label: str, value: str) -> str:
    """文件名只禁三样：路径分隔符、`..`、控制字符——其余标点原样留着。

    上传名是用户自己的文件名，`& # % 空格 中文` 都很常见，卡得太严等于因为一个 `&`
    就把整个下载功能关掉。字面量转义交给 `_q`，注释里的显示交给 `_doc` 抹平。
    分隔符与 `..` 必须拒：这段脚本会在用户本机按这个名字读文件（落盘时 storage._safe_name
    已经剥过一层路径，这里是第二道闸）。
    """
    s = str(value or "").strip()
    if not s or len(s) > 120:
        raise ValueError(f"{label}不适合作为本地脚本名：{value!r}")
    if any(sep in s for sep in ("/", "\\")) or ".." in s:
        raise ValueError(f"{label}不适合作为本地脚本名：{value!r}")
    if any(ord(c) < 32 or ord(c) == 127 for c in s):
        raise ValueError(f"{label}不适合作为本地脚本名：{value!r}")
    return s


def _stem(name: str) -> str:
    return re.sub(r"[^\w.-]+", "_", str(name or "chart")).rsplit(".", 1)[0] or "chart"


def _doc(meta: list[tuple[str, str]], tail: str) -> str:
    """注释头：真值在脚本里以字面量出现（`_q` 负责转义），这里只是给人看的摘要。

    摘要里出现引号、反斜杠、换行会把这段文档串截断，所以一律抹掉并限长——
    列名再怪也只影响注释好不好读，不影响脚本能不能跑。
    """

    def flat(v: object) -> str:
        return re.sub(r'["\\\r\n]', "", str(v or ""))[:160]

    body = "\n".join(f"  {flat(k)}：{flat(v)}" for k, v in meta)
    return f'"""本地绘图脚本 —— 由「科研助手」服务端同一次数据解析生成\n\n{body}\n\n{tail}"""\n'


_FONT_SRC = f'''def setup_cjk_font() -> str:
    """挑一个本机真有的中文字体，否则标题就是豆腐块（服务端当初踩过同一个坑）。

    先查 matplotlib 已登记的字体名，查不到再直接把字体文件喂给它：Windows 的微软雅黑
    常只被认成文件名，不喂路径就还是方块。
    """
    import matplotlib

    try:
        from matplotlib import font_manager
        have = {{f.name for f in font_manager.fontManager.ttflist}}
        found = [n for n in {_q(_FONT_NAMES)} if n in have]
        if not found:
            import pathlib
            roots = [pathlib.Path(matplotlib.get_data_path()) / "fonts" / "ttf",
                     pathlib.Path("C:/Windows/Fonts"),
                     pathlib.Path.home() / "AppData/Local/Microsoft/Windows/Fonts",
                     pathlib.Path("/usr/share/fonts"),
                     pathlib.Path("/System/Library/Fonts")]
            want = set({_q(_FONT_FILES)})
            for root in roots:
                if not root.is_dir():
                    continue
                for p in sorted(root.rglob("*")):
                    if p.name not in want:
                        continue
                    try:
                        font_manager.fontManager.addfont(str(p))
                        found.append(p.stem)
                        break
                    except Exception:
                        continue
                if found:
                    break
    except Exception:
        found = []
    matplotlib.rcParams["font.family"] = "sans-serif"
    matplotlib.rcParams["font.sans-serif"] = found + ["DejaVu Sans"]
    matplotlib.rcParams["axes.unicode_minus"] = False
    return found[0] if found else "未找到中文字体（中文系统一般自带雅黑，标题可能仍是方块）"
'''

_ORIGIN_SRC = '''def _origin_app():
    """连不上 Origin 就返回 None，让调用方降级到 matplotlib——这不是错误。

    originpro 靠 COM 连「正在运行的 Origin 进程」，本机没装 Origin 或在 CI 里都连不上。
    """
    try:
        import originpro as op
    except ImportError:
        print("· 未安装 originpro（pip install originpro）或本机没有 Origin —— 改用 matplotlib 出图。")
        return None
    try:
        op.find_book()
    except Exception as exc:
        print(f"· Origin 未就绪（{exc}）：请先打开一次 Origin 再跑，本次改用 matplotlib 出图。")
        return None
    return op
'''

_SEABORN_SRC = '''try:
    import seaborn as sns
    HAVE_SNS = True
except ImportError:
    HAVE_SNS = False
'''


def _read_src(file_name: str, ext: str) -> str:
    """按真实扩展名生成读取代码，分派口径与后端 storage.table_rows 一致。"""
    e = (ext or _q(file_name).rsplit(".", 1)[-1]).lower().lstrip(".").strip('"')
    if e in ("xlsx", "xlsm", "xls"):
        loader = ('    # 服务端读的是首个工作表；多 sheet 时把 sheet_name 换成你的表名\n'
                  '    return pd.read_excel(DATA_FILE, sheet_name=0)')
    elif e == "json":
        loader = "    return pd.read_json(DATA_FILE)"
    else:
        loader = ('    # sep=None + engine="python" 让 pandas 自己认逗号/制表符，TSV 与 TXT 都不用改代码\n'
                  '    return pd.read_csv(DATA_FILE, sep=None, engine="python")')
    return f'''DATA_FILE = {_q(file_name)}


def load_frame() -> "pd.DataFrame":
{loader}
'''


def chart_script(*, file_name: str, ext: str, x_field: str, y_field: str,
                 x_label: str, y_label: str, chart_type: str, title: str,
                 rows_total: int = 0, rows_used: int = 0, aggregate: str = "",
                 sort_mode: str = "", checksum: str = "", missing_cells: int = 0) -> str:
    """二维图（kind=chart 与 kind=dataflow 共用）：坐标逻辑逐条对齐 jobs._chart_png。"""
    kind = chart_type if chart_type in _KINDS else "line"
    name = _check_name("文件名", file_name)
    meta = [
        ("图型", f"{_CHART_CN[kind]}（{kind}）"),
        ("数据文件", f"{name}（请与本脚本放在同一目录）"),
        ("横轴", f"{x_label} ← 真实列名 {x_field}"),
        ("纵轴", f"{y_label} ← 真实列名 {y_field}"),
        ("标题", title or "（未命名）"),
    ]
    if rows_used:
        meta.append(("数据行", f"读到 {rows_total} 行，本次画 {rows_used} 个点"))
    if aggregate:
        meta.append(("聚合", aggregate))
    if sort_mode:
        meta.append(("排序", sort_mode))
    if missing_cells:
        meta.append(("缺失", f"{missing_cells} 格缺失：位图通道跳过这些点，不按 0 处理（服务端 PNG 同口径）"))
    if checksum:
        meta.append(("数据指纹", checksum))
    head = _doc(meta, "环境准备（Origin 可选，没装也能出图）：\n"
                      "    pip install pandas matplotlib seaborn originpro\n\n"
                      "服务端从未执行本脚本：它只是被拼成字符串发给你，运行它的是你自己的电脑。\n")
    read_src = _read_src(name, ext)
    out_png = _stem(name) + ".png"

    return (
        "#!/usr/bin/env python3\n"
        "# -*- coding: utf-8 -*-\n"
        + head +
        """
from pathlib import Path

import pandas as pd
import matplotlib

""" + _FONT_SRC + "\n" + _ORIGIN_SRC + "\n" + _SEABORN_SRC + """
import matplotlib.pyplot as plt

X_COL = """ + _q(x_field) + """
Y_COL = """ + _q(y_field) + """
X_LABEL = """ + _q(x_label) + """
Y_LABEL = """ + _q(y_label) + """
PLOT_KIND = """ + _q(kind) + """
TITLE = """ + _q(title or name) + """
OUT_PNG = """ + _q(out_png) + """
PALETTE = """ + _q(_PALETTE) + """

""" + read_src + """

def _values(frame, col, as_str=False):
    p = frame[[col]].dropna()[col]
    return [str(v) for v in p] if as_str else [float(v) for v in p]


def draw_origin(op) -> Path:
    \"\"\"Origin 通道：同一份数据丢进去，图型仍由 PLOT_KIND 决定。\"\"\"
    book = op.new_book(0, "科研助手导出")
    w = book[0]
    w.from_data([_values(df, X_COL, as_str=True), _values(df, Y_COL)],
                col_names=[X_COL, Y_COL])
    gx = w.add_graph("pie" if PLOT_KIND == "pie" else PLOT_KIND)
    if gx is None:
        raise RuntimeError("Origin 没能创建该图型")
    gx.title = TITLE
    gx.show()
    out = Path(__file__).resolve().parent / OUT_PNG
    gx.save_fig(str(out), "png")
    return out


def draw_matplotlib(frame) -> Path:
    \"\"\"备用通道：与服务端同一套配色、尺寸、坐标逻辑，没有任何商业软件也能跑。\"\"\"
    pts = frame[[X_COL, Y_COL]].dropna()
    skipped = len(frame) - len(pts)
    if skipped:
        print(f"· 跳过 {skipped} 行（横轴或纵轴为空）：缺失不按 0 画，与服务端口径一致。")
    if pts.empty:
        raise SystemExit("没有可画的点：X/Y 两列全为空值。")
    x, y = pts[X_COL], pts[Y_COL]
    fig, ax = plt.subplots(figsize=(7, 4.5), dpi=150)
    if PLOT_KIND == "pie":
        head = pts.groupby(X_COL, sort=False)[Y_COL].sum()
        ax.pie([float(v) for v in head], labels=[str(v) for v in head.index],
               autopct="%1.1f%%", colors=PALETTE[:len(head)],
               wedgeprops={"linewidth": 1, "edgecolor": "white"})
        ax.set_title(TITLE)
    else:
        numeric_x = bool(pd.to_numeric(x, errors="coerce").notna().all())
        if PLOT_KIND == "line":
            ax.plot(x if numeric_x else range(len(y)), y, marker="o", ms=4, lw=1.6,
                    color=PALETTE[0])
        elif PLOT_KIND == "bar":
            ax.bar([str(v) for v in x], y, color=PALETTE[1], width=0.62)
        elif HAVE_SNS:
            sns.scatterplot(x=x, y=y, ax=ax, color=PALETTE[2], alpha=0.85)
        else:
            ax.scatter(x, y, s=28, color=PALETTE[2], alpha=0.85)
        if not numeric_x and PLOT_KIND != "bar":
            # 横轴是文本/日期时只能用序号定位，并把真实标签贴回去，
            # 否则读者看到的横轴就是一串 0.0 / 0.5 / 1.0
            ax.set_xticks(list(range(len(y))))
            ax.set_xticklabels([str(v) for v in x], rotation=30, ha="right", fontsize=8)
        ax.set_xlabel(X_LABEL)
        ax.set_ylabel(Y_LABEL)
        ax.set_title(TITLE)
        ax.spines[["top", "right"]].set_visible(False)
        ax.grid(alpha=0.3, lw=0.6)
    fig.tight_layout()
    out = Path(__file__).resolve().parent / OUT_PNG
    fig.savefig(out)
    plt.close(fig)
    return out


def main() -> None:
    global df, DATA_FILE
    here = Path(__file__).resolve().parent
    if not Path(DATA_FILE).is_file() and (here / DATA_FILE).is_file():
        DATA_FILE = str(here / DATA_FILE)
    if not Path(DATA_FILE).is_file():
        raise SystemExit(f"找不到数据文件「{DATA_FILE}」：请把它和本脚本放在同一目录再运行。")
    df = load_frame()
    for col in (X_COL, Y_COL):
        if col not in df.columns:
            raise SystemExit(f"文件里没有列「{col}」，实际列名是：{list(df.columns)}")
    df[Y_COL] = pd.to_numeric(df[Y_COL], errors="coerce")
    print(f"· 使用中文字体：{setup_cjk_font()}")
    out = None
    op = _origin_app()
    if op is not None:
        try:
            out = draw_origin(op)
            print(f"· Origin 出图完成：{out}")
        except Exception as exc:
            print(f"· Origin 出图未成功（{exc}），改用 matplotlib 备用通道。")
            out = None
    if out is None:
        print(f"· 备用通道出图完成：{draw_matplotlib(df)}")


if __name__ == "__main__":
    df = None
    main()
"""
    )


def surface_script(*, method: str, grid: int, cmap: str, title: str,
                   x_label: str, y_label: str, z_label: str, views: str,
                   elev: float, azim: float, file_name: str = "", ext: str = "",
                   points: list[tuple[float, float, float]] | None = None) -> str:
    """3D 曲面：本地也用「先插值成网格再画」，与 plot_3d 的 cubic→linear→nearest 链一致。"""
    m = method if method in _METHODS else "cubic"
    v = views if views in ("single", "triptych", "gallery") else "single"
    cols = [x_label or "X", y_label or "Y", z_label or "Z"]
    embedded = bool(points)
    if embedded:
        rows = ",\n        ".join("(" + ", ".join(repr(float(x)) for x in pt) + ")"
                                  for pt in list(points)[:20000])
        read_src = f'''X_COL, Y_COL, Z_COL = {_q(cols[0])}, {_q(cols[1])}, {_q(cols[2])}
STEM = "3d_surface"
# 这次的数据是在网页里粘贴/直接传入的，没有对应的上传文件，所以把真实点集写进脚本：
# 服务端插值用的就是这一批点，本地不需要你再准备文件。
POINTS = [
        {rows}
]


def load_frame() -> "pd.DataFrame":
    return pd.DataFrame(POINTS, columns=[X_COL, Y_COL, Z_COL])
'''
        source_note = f"内嵌 {len(points or [])} 个采样点（本次没有上传文件，数据已在脚本里）"
        guard = ""
    else:
        name = _check_name("文件名", file_name)
        read_src = _read_src(name, ext) + f'''X_COL, Y_COL, Z_COL = {_q(cols[0])}, {_q(cols[1])}, {_q(cols[2])}
STEM = {_q(_stem(name))}
'''
        source_note = f"{name}（请与本脚本放在同一目录）"
        guard = '''    global DATA_FILE
    here = Path(__file__).resolve().parent
    if not Path(DATA_FILE).is_file() and (here / DATA_FILE).is_file():
        DATA_FILE = str(here / DATA_FILE)
    if not Path(DATA_FILE).is_file():
        raise SystemExit(f"找不到数据文件「{DATA_FILE}」：请把它和本脚本放在同一目录再运行。")
'''
    panels = ["平滑曲面", "等高线投影", "线框"] if v != "single" else ["平滑曲面"]
    head = _doc([
        ("图型", f"3D 曲面（插值 {m}，网格 {grid}×{grid}，色标 {cmap}）"),
        ("数据文件", source_note),
        ("三个轴", f"X={cols[0]} · Y={cols[1]} · Z={cols[2]}（真实列名）"),
        ("标题", title or "（默认用文件名）"),
        ("视角", f"俯仰 {elev}° / 方位 {azim}°"),
        ("视图", {"single": "单张平滑曲面", "triptych": "一张三联图",
                  "gallery": "三张独立 PNG"}.get(v, "单张平滑曲面")),
    ], "服务端从未执行本脚本；曲面是本地用 scipy 重新插值出来的，数值与网页那张同源。\n")
    pip = "pip install pandas matplotlib numpy scipy seaborn originpro"

    return (
        "#!/usr/bin/env python3\n"
        "# -*- coding: utf-8 -*-\n"
        + head +
        f"""
# 环境准备（缺 seaborn / Origin 也能出图；scipy 是本地插值必需的）：
#     {pip}
from pathlib import Path

import numpy as np
import pandas as pd
import matplotlib

""" + _FONT_SRC + "\n" + _ORIGIN_SRC + "\n" + _SEABORN_SRC + """
import matplotlib.pyplot as plt

try:
    from scipy.interpolate import griddata
    HAVE_SCIPY = True
except ImportError:
    HAVE_SCIPY = False

METHOD = """ + _q(m) + """
GRID = """ + str(max(2, min(400, int(grid)))) + """
CMAP = """ + _q(cmap or "viridis") + """
TITLE = """ + _q(title) + """
VIEWS = """ + _q(v) + """
ELEV, AZIM = """ + f"{float(elev)}, {float(azim)}" + """
PANELS = """ + _q(panels) + """

""" + read_src + """

def interp_grid(frame):
    \"\"\"离散点 → 规则网格：cubic 补不满就退到 linear、nearest，与服务端 fill_chain 同思路。\"\"\"
    pts = frame[[X_COL, Y_COL, Z_COL]].dropna()
    if len(pts) < 4:
        raise SystemExit(f"至少需要 4 个有效采样点，当前只有 {len(pts)} 个。")
    if not HAVE_SCIPY:
        raise SystemExit("未安装 scipy，本地无法插值成曲面（数据本身没问题）：先跑 """ + pip + """")
    x = pts[X_COL].astype(float).to_numpy()
    y = pts[Y_COL].astype(float).to_numpy()
    z = pts[Z_COL].astype(float).to_numpy()
    gx = np.linspace(x.min(), x.max(), GRID)
    gy = np.linspace(y.min(), y.max(), GRID)
    GX, GY = np.meshgrid(gx, gy)
    for method in (METHOD, "linear", "nearest"):
        if method == "cubic" and len(pts) < 12:
            continue          # 点太少时 cubic 会甩出假振荡，服务端也是这么退档的
        GZ = griddata((x, y), z, (GX, GY), method=method)
        if np.isfinite(GZ).all():
            print(f"· 插值用 {method}：{GRID}×{GRID} 网格，{len(pts)} 个有效点。")
            return GX, GY, GZ, method
    GZ = griddata((x, y), z, (GX, GY), method="nearest")
    print("· cubic/linear 都有空洞，改用 nearest 填满（凸包外属于外推，别当科学结论读）。")
    return GX, GY, GZ, "nearest"


def draw_origin(op) -> Path:
    \"\"\"Origin 3D 曲面：Origin 自己会网格化，直接把三列原始点交给它。\"\"\"
    book = op.new_book(0, "科研助手导出")
    w = book[0]
    w.from_data([df[X_COL].astype(float).dropna(), df[Y_COL].astype(float).dropna(),
                 df[Z_COL].astype(float).dropna()], col_names=[X_COL, Y_COL, Z_COL])
    gx = w.add_graph("3d_surface")
    if gx is None:
        raise RuntimeError("Origin 没能创建 3D 曲面图")
    gx.title = TITLE or STEM + " 3D 曲面"
    gx.show()
    out = Path(__file__).resolve().parent / f"{STEM}_Origin.png"
    gx.save_fig(str(out), "png")
    return out


def _paint(ax, GX, GY, GZ, kind: str) -> None:
    ax.set_title(f"{ax.get_title()} {kind}", fontsize=11)
    ax.set_xlabel(X_COL)
    ax.set_ylabel(Y_COL)
    ax.set_zlabel(Z_COL)
    if kind == "平滑曲面":
        s = ax.plot_surface(GX, GY, GZ, cmap=CMAP, rstride=2, cstride=2,
                            linewidth=0, antialiased=True)
        ax.figure.colorbar(s, ax=ax, shrink=0.6, pad=0.08).set_label(Z_COL)
    elif kind == "等高线投影":
        p = df[[X_COL, Y_COL, Z_COL]].dropna()
        ax.plot_trisurf(p[X_COL].astype(float), p[Y_COL].astype(float),
                        p[Z_COL].astype(float), cmap=CMAP, alpha=0.35, linewidth=0)
        cs = ax.contourf(GX, GY, GZ, zdir="z", offset=float(np.nanmin(GZ)),
                         levels=12, cmap=CMAP)
        ax.figure.colorbar(cs, ax=ax, shrink=0.6, pad=0.08).set_label(Z_COL)
    else:
        ax.plot_wireframe(GX, GY, GZ, rstride=max(1, GRID // 24),
                          cstride=max(1, GRID // 24), linewidth=0.5, color="#334155")
    ax.view_init(elev=ELEV, azim=AZIM)


def draw_matplotlib(GX, GY, GZ) -> list:
    \"\"\"备用通道：出几张由视图模式决定，与网页画廊的张数一一对应。\"\"\"
    outs = []
    if VIEWS == "triptych":
        fig = plt.figure(figsize=(15, 5), dpi=150)
        for i, k in enumerate(PANELS, 1):
            ax = fig.add_subplot(1, len(PANELS), i, projection="3d")
            ax.set_title(TITLE or STEM)
            _paint(ax, GX, GY, GZ, k)
        fig.tight_layout()
        p = Path(__file__).resolve().parent / f"{STEM}_三联图.png"
        fig.savefig(p)
        plt.close(fig)
        outs.append(p)
    else:
        for k in PANELS:
            fig = plt.figure(figsize=(7, 5.5), dpi=150)
            ax = fig.add_subplot(111, projection="3d")
            ax.set_title(TITLE or STEM)
            _paint(ax, GX, GY, GZ, k)
            fig.tight_layout()
            p = Path(__file__).resolve().parent / f"{STEM}_{k}.png"
            fig.savefig(p)
            plt.close(fig)
            outs.append(p)
    return outs


def main() -> None:
    global df
""" + guard + """    df = load_frame()
    for col in (X_COL, Y_COL, Z_COL):
        if col not in df.columns:
            raise SystemExit(f"文件里没有列「{col}」，实际列名是：{list(df.columns)}")
    df[Z_COL] = pd.to_numeric(df[Z_COL], errors="coerce")
    print(f"· 使用中文字体：{setup_cjk_font()}")
    GX, GY, GZ, used = interp_grid(df)
    out = None
    op = _origin_app()
    if op is not None:
        try:
            out = draw_origin(op)
            print(f"· Origin 出图完成：{out}")
        except Exception as exc:
            print(f"· Origin 出图未成功（{exc}），改用 matplotlib 备用通道。")
            out = None
    if out is None:
        for p in draw_matplotlib(GX, GY, GZ):
            print(f"· 备用通道出图完成：{p}")


if __name__ == "__main__":
    df = None
    main()
"""
    )


def assert_runnable(src: str) -> None:
    """只 compile、不执行：证明语法过关，同时绝不触发脚本里的任何 IO 或绘图。

    任务书的硬约束是「服务端不要跑这段代码」。compile 只产出代码对象，不 import、
    不画图、不碰磁盘；真跑一遍是用户本机的事。
    """
    compile(src, "local_plot_script.py", "exec")
