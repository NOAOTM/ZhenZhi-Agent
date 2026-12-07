#!/usr/bin/env python3
"""3D 曲面链路的「四连验证」——字体、渲染结构、下载落盘、诊断取证，一次跑完并给出可核对的证据。

为什么要有这个脚本：中文字体缺了**不会报错**，只会画出一张全是豆腐块的图；
色标与顶点顺序错了也**不会报错**，只会画出一张形状对、配色错的图；
插值降级更**不会报错**，只会把凸包外的空洞和凸包内的失败混成一句「已自动降级」。
这类失败在日志里完全静默，靠肉眼看交付截图才发现就太晚了。所以把验收口径写成代码：

  ① 字体：容器里 `fc-list :lang=zh` 非空，且 matplotlib/VTK 能解析到一个真实字体**文件**；
  ② 渲染：三视图确实产出三格（每格像素都要有方差，纯色/全白即判失败），
     且 pyvista 的标量顺序与顶点顺序一致（C 序 ravel 会让配色错位）；
  ③ 下载：PNG / SVG / PDF 都真正落盘、字节数达标、魔数对得上；
  ④ 诊断：共线必拒、重复点与空值分别计数、凸包内外分账闭合、留出自检可复现、
     PDF 内嵌的是 TrueType 而不是 Type3 位图字形，且换引擎不许换数值。

用法（本机或容器里都可以，容器里就是 `docker exec <后端容器> python /srv/tools/verify_surface3d.py`）：

    python tools/verify_surface3d.py [--engine matplotlib|pyvista|both] [--out DIR]

退出码：0=全部通过；1=有检查未通过（每行都打印了实测值，不猜）。
"""
from __future__ import annotations

import argparse
import hashlib
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

try:
    import numpy as np
except Exception as exc:                                    # pragma: no cover
    print(f"[FAIL] 缺少 numpy：{exc}")
    raise SystemExit(1)

from app import plot_3d                                     # noqa: E402


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    h.update(path.read_bytes())
    return h.hexdigest()[:16]


def _panel_stats(png: Path, panels: int) -> list[tuple[float, float]]:
    """按横向等分切出每一格，返回 (灰度标准差, 唯一色值数)。

    标准差=0 说明那一格是纯色（没画东西或整段被裁掉）；唯一色值数低到个位说明
    渲染出来的是平色块而不是连续曲面。两项合起来就是「方块图」的量化判据。
    """
    import matplotlib.image as mpimg

    arr = np.asarray(mpimg.imread(str(png)))[:, :, :3]
    arr = (arr * (255 if arr.max() <= 1.0 else 1)).astype(np.uint8)
    h, w, _ = arr.shape
    out: list[tuple[float, float]] = []
    for i in range(panels):
        box = arr[:, int(w * i / panels):max(int(w * (i + 1) / panels), int(w * i / panels) + 1)]
        gray = (0.299 * box[:, :, 0] + 0.587 * box[:, :, 1] + 0.114 * box[:, :, 2])
        uniq = float(len(np.unique(box.reshape(-1, 3), axis=0)))
        out.append((float(gray.std()), uniq))
    return out


def check_fonts() -> list[str]:
    """第 ① 连：字体在不在、能不能被解析成文件路径。失败返回人类可读的原因列表。"""
    fails: list[str] = []
    family = plot_3d._apply_fonts()
    print(f"  matplotlib CJK 族名 = {family or '（没找到）'}")
    if not family:
        fails.append("matplotlib 扫不到中文字体：容器需安装 fonts-noto-cjk 并执行 fc-cache -f")
    ffile = plot_3d._pv_text_font()
    print(f"  VTK font_file    = {ffile or '（没找到）'}")
    if not ffile:
        fails.append("解析不到字体文件路径：VTK 的 add_text(font_file=…) 拿不到中文字体")
    elif not Path(ffile).is_file():
        fails.append(f"font_file 指向的文件不存在：{ffile}")
    fc = shutil.which("fc-list")
    if fc:
        try:
            # Windows 控制台默认 GBK，fc-list 的输出是 UTF-8：不显式指定编码会把整段判成调用失败
            r = subprocess.run([fc, ":lang=zh"], capture_output=True, text=True,
                               encoding="utf-8", errors="replace", timeout=30)
            lines = [ln for ln in (r.stdout or "").splitlines() if ln.strip()]
            print(f"  fc-list :lang=zh = {len(lines)} 个中文字体")
            for ln in lines[:3]:
                # 格式是「路径: 族名: style=…」；Windows 的盘符冒号后面没有空格，所以按 ": " 切不会拆错
                parts = [p.strip() for p in ln.split(": ")]
                print(f"      · {parts[1] if len(parts) > 1 else ln[:60]}  ← {parts[0]}")
            if not lines:
                fails.append("fontconfig 认不出任何中文语言字体（fc-cache 没刷新或字体没装）")
        except Exception as exc:
            print(f"  fc-list 调用失败（不影响主判据）：{type(exc).__name__}: {exc}")
    else:
        print("  fc-list 不在 PATH（Windows 本机正常，容器里必须能在）")
    return fails


def check_interpolation(work: Path, fails: list[str]) -> dict:
    """第 ④ 连：诊断与降级取证。

    「cubic 不可用所以整张图改用 nearest」这句话之所以有害，是因为它把三种完全不同的
    情况混成一句：凸包外本来就无定义（数学事实）、凸包内算不出（数据问题）、方法抛错
    （几何退化）。这里把每种情况各造一份数据，检查回写的诊断能不能把它们分开，
    顺便验证坐标归一化、重复点合并、留出自检和字体嵌入是否真的生效。
    """
    print("  —— 共线拦截")
    t = np.linspace(0.0, 5.0, 14)
    try:
        plot_3d._clean(t.tolist(), (2 * t + 1).tolist(), np.sin(t).tolist(), plot_3d.MAX_POINTS)
        fails.append("共线数据没被拦下：用户只会看到 Qhull 在深处抛的错，或一张莫名奇怪的图")
    except plot_3d.SurfaceError as exc:
        msg = str(exc)
        print(f"      拦截文案：{msg[:110]}")
        if "共线" not in msg:
            fails.append(f"共线报错没说是共线：{msg[:80]}")
        if "扰动" not in msg:
            fails.append("报错没交代「不会给共线点加扰动」，用户会以为换个参数就能画")

    print("  —— 清洗取证（重复点 + 非有限值）")
    gx = np.linspace(0, 3, 6)
    gy = np.linspace(0, 2, 6)
    X, Y = np.meshgrid(gx, gy)
    Z = np.sin(X) * np.cos(Y)
    # 附 4 个重复坐标（合并掉 3 个）+ 把最后一个改成 NaN（剔除 1 个）
    xd = X.ravel().tolist() + X.ravel()[:4].tolist()
    yd = Y.ravel().tolist() + Y.ravel()[:4].tolist()
    zd = Z.ravel().tolist() + Z.ravel()[:4].tolist()
    xd[-1] = yd[-1] = zd[-1] = float("nan")
    _xs, _ys, _zs, dropped, diag = plot_3d._clean(xd, yd, zd, plot_3d.MAX_POINTS)
    print(f"      points_raw={diag['points_raw']} points_used={diag['points_used']} "
          f"duplicate_merged={diag['duplicate_merged']} "
          f"non_finite_dropped={diag['non_finite_dropped']} dropped={dropped}")
    if diag["duplicate_merged"] != 3 or diag["non_finite_dropped"] != 1:
        fails.append(f"清洗计数对不上：{diag}")

    print("  —— 尺度失衡（x 跨 1e6、y 跨 1e-3）")
    big = np.linspace(0, 1e6, 6)
    tiny = np.linspace(0, 1e-3, 6)
    XB, YB = np.meshgrid(big, tiny)
    ZB = np.sin(XB / 1e6 * 4) * np.cos(YB / 1e-3 * 4)
    try:
        db = plot_3d._prepare_surface(XB.ravel().tolist(), YB.ravel().tolist(),
                                      ZB.ravel().tolist(), "cubic", 48, "viridis")
        print(f"      scale_ratio={db['diag'].get('scale_ratio')} "
              f"method_used={db['method_used']} hull_ok={db['diag']['hull_ok']} "
              f"bands={db['bands']}")
        if not (db["diag"].get("scale_ratio") or 0) > 1e3:
            fails.append("两轴量级差 1e9 却没报出 scale_ratio，归一化判据形同虚设")
        if not db["diag"]["hull_ok"] or db["method_used"] not in plot_3d._CHAIN:
            fails.append("尺度失衡后剖分失败或方法名越界：Qhull 精度问题没被归一化挡住")
    except plot_3d.SurfaceError as exc:
        fails.append(f"尺度失衡的数据被判成不可画（{exc}）：归一化没起作用")

    print("  —— 凸包内外分账 + 留出自检")
    d = plot_3d._prepare_surface(X.ravel().tolist(), Y.ravel().tolist(),
                                 Z.ravel().tolist(), "cubic", 50, "viridis")
    dg, ho = d["diag"], d["holdout"]
    print(f"      grid_cells={dg['grid_cells']} interior={dg['interior_cells']} "
          f"exterior={dg['exterior_cells']} interior_unfilled={dg['interior_unfilled']} "
          f"filled={d['filled']} chain={dg['chain']} qhull={dg['qhull_options']!r}")
    print(f"      bands={d['bands']} method_used={d['method_used']} "
          f"errors={ {k: v[:40] for k, v in (dg.get('errors') or {}).items()} }")
    print(f"      留出自检：n={ho.get('n_points')} 训练 {ho.get('n_train')} 测试 "
          f"{ho.get('n_test')} RMSE={ho.get('rmse')} R²={ho.get('r2')} "
          f"RMSE/量程={ho.get('rmse_over_span')} 包外={ho.get('n_outside_hull')} seed={ho.get('seed')}")
    if dg["interior_cells"] + dg["exterior_cells"] != dg["grid_cells"]:
        fails.append("凸包内 + 凸包外 ≠ 总格数：分账口径不一致，note 里的数字不可信")
    if sum(d["bands"].values()) != dg["grid_cells"]:
        fails.append(f"各档格数之和 {sum(d['bands'].values())} ≠ 总格数 {dg['grid_cells']}")
    if d["filled"] > dg["exterior_cells"] + dg["interior_unfilled"]:
        fails.append("外推格数超过了「凸包外 + 凸包内填不上」的总和，说明有格子被重复记账")
    if d["method_used"] not in plot_3d._CHAIN:
        fails.append(f"method_used={d['method_used']!r} 不在链条取值里，前端与历史都没法解释它")
    for key in ("scaled", "qhull_options", "chain", "rbf", "rbf_kernel", "rbf_max_points"):
        if not dg.get(key):
            fails.append(f"诊断缺少 {key}：降级过程无法复现")
    if ho and not (0 <= (ho.get("rmse_over_span") or 1) < 0.5):
        fails.append(f"光滑解析面上的自检误差达到量程的 {ho.get('rmse_over_span')}，插值链本身有问题")
    if ho and ho.get("seed") != plot_3d._HOLDOUT_SEED:
        fails.append("留出自检的种子没回写，事后无法复现这个误差数字")
    if not dg.get("errors") and not dg.get("interior_unfilled") and "不可用" in str(d.get("note")):
        fails.append(f"没有任何失败档却写着「不可用」：{d.get('note')}")

    print("  —— PDF 字体嵌入（fonttype=42 应为 TrueType/CID，不是 Type3 位图字形）")
    probe = work / "fonts-probe.pdf"
    try:
        plot_3d.generate_smooth_3d_surface(
            X.ravel().tolist(), Y.ravel().tolist(), Z.ravel().tolist(),
            work / "fonts-probe.png", method="cubic", grid_resolution=40, dpi=110,
            title="温度-强度响应面", xlabel="温度/℃", ylabel="浓度/%",
            zlabel="强度/MPa", exports=("pdf",))
        if probe.is_file():
            raw = probe.read_bytes()
            print(f"      {probe.name} {len(raw)}B /TrueType={raw.count(b'/TrueType')} "
                  f"/Type0={raw.count(b'/Type0')} /Type3={raw.count(b'/Type3')} "
                  f"/FontFile2={raw.count(b'/FontFile2')}")
            if raw.count(b"/Type3"):
                fails.append("PDF 里出现 /Type3 字形：放大发虚、文字抽不出来，投稿系统按位图打回")
            if not (raw.count(b"/FontFile2") or raw.count(b"/FontFile3")):
                fails.append("PDF 没有内嵌字体文件：换台机器打开就变豆腐块")
        else:
            fails.append("PDF 导出没落盘，字体嵌入无从核对")
    except Exception as exc:
        fails.append(f"字体嵌入检查抛 {type(exc).__name__}: {exc}")
    return {
        "method_used": d["method_used"], "grid_shape": list(np.shape(d["Zg"])),
        "points_used": dg.get("points_used"), "extrapolated_cells": d["filled"],
        "method_bands": dict(d["bands"]), "diagnostics": dg, "holdout": ho,
    }


def check_engine(name: str, work: Path, samples, fails: list[str]) -> dict:
    """第 ②③ 连：单视图 / 三视图 / 矢量导出，逐项看实测字节数与像素分布。

    返回单视图那一次的数值段快照，供 main 比对「换引擎不许换数值」。
    """
    grid, points = samples
    parity: dict = {}
    for views, panels in (("single", 1), ("triptych", 3)):
        png = work / f"{name}-{views}.png"
        fn = (plot_3d.generate_smooth_3d_surface if name == "matplotlib"
              else plot_3d.generate_smooth_3d_surface_pyvista)
        try:
            info = fn(grid["x"], grid["y"], grid["z"], png, method="cubic",
                      grid_resolution=points, title="温度-浓度响应面",
                      xlabel="温度/℃", ylabel="浓度/%", zlabel="抗压强度/MPa",
                      cmap="turbo", views=views, exports=("svg", "pdf"), dpi=120)
        except Exception as exc:
            fails.append(f"{name}/{views}：渲染抛 {type(exc).__name__}: {exc}")
            continue
        got = int(info.get("panels") or 1)
        if views == "single":
            parity = {k: info.get(k) for k in
                      ("method_used", "grid_shape", "points_used", "extrapolated_cells",
                       "method_bands", "diagnostics", "holdout")}
        size = png.stat().st_size if png.is_file() else 0
        stats = _panel_stats(png, max(got, 1)) if got == panels else []
        print(f"  {name:9s} {views:9s} method={info['method_used']:6s} bands={info.get('method_bands')} "
              f"panels={got} png={size}B")
        for i, (std, uniq) in enumerate(stats, 1):
            print(f"      第 {i} 格：灰度σ={std:.1f} 唯一色={uniq:.0f}")
        if got != panels:
            fails.append(f"{name}/{views}：声明了 {panels} 格，实际返回 {got} 格")
        if size < 20 * 1024:
            fails.append(f"{name}/{views}：PNG 只有 {size} 字节，多半是空白图")
        for i, (std, uniq) in enumerate(stats, 1):
            if std < 3.0:
                fails.append(f"{name}/{views} 第 {i} 格几乎纯色（σ={std:.1f}），没有渲染出曲面")
            if uniq < 24:
                fails.append(f"{name}/{views} 第 {i} 格只有 {uniq:.0f} 种颜色，是平色块不是连续曲面")
        note = str(info.get("note") or "")
        if "插值不可用" in note:
            fails.append(f"{name}/{views}：note 又出现「插值不可用」这种整段降级措辞 → {note}")
        for fmt in ("svg", "pdf"):
            p = png.with_suffix(f".{fmt}")
            url = (info.get("exports") or {}).get(fmt, "")
            print(f"      {fmt}: {'存在 ' + str(p.stat().st_size) + 'B sha=' + _sha256(p) if p.is_file() else '未落盘'}"
                  f" url={url or '（无）'}")
            if not p.is_file():
                fails.append(f"{name}/{views}：请求了 {fmt} 导出却没有文件"
                             f"（export_errors={info.get('export_errors')}）")
                continue
            if p.stat().st_size < 512:
                fails.append(f"{name}/{views}：{fmt} 只有 {p.stat().st_size} 字节，视为空文件")
            head = p.read_bytes()[:8]
            if fmt == "pdf" and not head.startswith(b"%PDF"):
                fails.append(f"{name}/{views}：PDF 魔数不对（{head!r}）")
            if fmt == "svg" and b"<svg" not in p.read_bytes()[:4000]:
                fails.append(f"{name}/{views}：SVG 内容里找不到 <svg 标签")
            if fmt == "pdf":
                raw = p.read_bytes()
                print(f"      {fmt} 矢量判据：/Form XObject 段 {raw.count(b'/Subtype /Form')} 个、"
                      f"内嵌位图 {raw.count(b'/Subtype /Image')} 个")
            if fmt == "svg":
                body = p.read_text("utf-8", "ignore")
                print(f"      svg 矢量判据：<path> {body.count('<path')} 个、"
                      f"<image>（内嵌位图）{body.count('<image')} 个")
            if not url.startswith("/api/surface3d/exports/"):
                fails.append(f"{name}/{views}：{fmt} 的下载地址不对：{url!r}")
    return parity


def check_scalar_order(fails: list[str]) -> None:
    """pyvista 专属：标量必须按顶点（Fortran）序写入 StructuredGrid。

    顶点展平是 F 序（x 变化最慢），而 `Zg.ravel()` 默认 C 序，两者在方阵网格上
    互为对角镜像——形状照样对，颜色却配到了别的 (x,y) 上，肉眼完全看不出来。
    extract_surface 之后顶点会被重排，但 VTK 会把标量跟着顶点一起搬，
    所以真正要钉住的只有「写进网格的那一刻」的顺序。
    """
    if not plot_3d._HAVE_PV:
        print("  pyvista 未安装，跳过标量顺序检查")
        return
    gx = np.linspace(0, 1, 3)
    gy = np.linspace(10, 14, 5)
    Xg, Yg = np.meshgrid(gx, gy)
    Zg = Xg * 100 + Yg
    mesh = plot_3d._pv.StructuredGrid(Xg, Yg, Zg)
    print(f"  StructuredGrid 顶点 z 与 Zg 的 F 序一致="
          f"{bool(np.allclose(mesh.points[:, 2], Zg.ravel(order='F')))}"
          f"（C 序一致={bool(np.allclose(mesh.points[:, 2], Zg.ravel(order='C')))}）")
    surf = plot_3d._pv_smooth_surface(mesh, Zg)
    got = np.asarray(mesh.point_data["Z"], dtype=np.float64)
    ok_f = bool(np.allclose(got, Zg.ravel(order="F")))
    bad_c = bool(np.allclose(got, Zg.ravel(order="C")))
    print(f"  写入的标量序 F 匹配={ok_f} C 匹配={bad_c}（应为 F=true / C=false）")
    if not ok_f or bad_c:
        fails.append("pyvista 标量数组与顶点展平顺序不一致：颜色会配到别的 (x,y) 上")
    # 抽一个与 z 无关的场，检验三角化之后颜色仍跟着几何走
    field = 2 * Xg - 3 * Yg
    mesh2 = plot_3d._pv.StructuredGrid(Xg, Yg, Zg)
    mesh2.point_data["F"] = field.ravel(order="F")
    s2 = mesh2.extract_surface().triangulate()
    aligned = bool(np.allclose(s2.point_data["F"], 2 * s2.points[:, 0] - 3 * s2.points[:, 1]))
    print(f"  extract_surface+triangulate 后标量与几何对齐={aligned}")
    if not aligned:
        fails.append("extract_surface 之后标量与顶点脱钩：色标会整体漂移")
    if s2.n_cells != 2 * (len(gx) - 1) * (len(gy) - 1):
        fails.append(f"triangulate 后面片数 {s2.n_cells}，不是四边形的 2 倍 "
                     f"{2 * (len(gx) - 1) * (len(gy) - 1)}：平滑着色会在四边形上出错")


def main() -> int:
    ap = argparse.ArgumentParser(description="3D 曲面链路四连验证")
    ap.add_argument("--engine", choices=["matplotlib", "pyvista", "both"], default="both")
    ap.add_argument("--out", default="", help="产物目录，留空用临时目录")
    ap.add_argument("--keep", action="store_true", help="保留产物目录（默认验证通过就删）")
    args = ap.parse_args()

    work = Path(args.out) if args.out else Path(tempfile.mkdtemp(prefix="surface3d-verify-"))
    work.mkdir(parents=True, exist_ok=True)
    print(f"产物目录：{work}\n")

    fails: list[str] = []
    print("[① 字体]")
    fails += check_fonts()

    # 6x8 规则采样 + 120 网格：cubic 在凸包边缘必然留洞，正好考验分带填充与三视图
    x = np.linspace(0.2, 3.0, 6)
    y = np.linspace(0.0, 2.5, 8)
    X, Y = np.meshgrid(x, y)
    Z = np.sin(X) * np.cos(Y) + 0.15 * (X - 1.5) ** 2 - 0.1 * (Y - 1.2) ** 2
    samples = ({"x": X.ravel().tolist(), "y": Y.ravel().tolist(), "z": Z.ravel().tolist()}, 60)

    print("\n[② 渲染结构 + ③ 下载落盘]")
    engines = ["matplotlib", "pyvista"] if args.engine == "both" else [args.engine]
    snapshots: dict[str, dict] = {}
    for name in engines:
        if name == "pyvista" and not plot_3d._HAVE_PV:
            print(f"  pyvista 不可用（{plot_3d._PV_IMPORT_ERROR}），跳过该引擎")
            continue
        snap = check_engine(name, work, samples, fails)
        if snap:
            snapshots[name] = snap
    check_scalar_order(fails)

    print("\n[④ 诊断与降级取证]")
    numeric = check_interpolation(work, fails)
    if len(snapshots) == 2:
        (a, ea), (b, eb) = list(snapshots.items())
        same = all(ea.get(k) == eb.get(k) for k in
                   ("method_used", "grid_shape", "points_used", "extrapolated_cells",
                    "method_bands", "diagnostics", "holdout"))
        print(f"  {a} vs {b} 数值段全等={same}（method_used={ea['method_used']}/{eb['method_used']} "
              f"外推 {ea['extrapolated_cells']}/{eb['extrapolated_cells']} 格）")
        if not same:
            for k in ("method_used", "grid_shape", "points_used", "extrapolated_cells",
                      "method_bands"):
                if ea.get(k) != eb.get(k):
                    print(f"      差异 {k}: {ea.get(k)!r} ≠ {eb.get(k)!r}")
            fails.append(f"换引擎换了数值（{a} ≠ {b}）：同一个 CSV 得到两张不同的曲面，无法判断哪张代表数据")
    if numeric:
        print(f"  数值段独立复算：method_used={numeric['method_used']}、外推 "
              f"{numeric['extrapolated_cells']} 格（与上方渲染链路用的是两份数据，只作口径对照）")

    print("\n[结论]")
    if fails:
        for f in fails:
            print(f"  ✗ {f}")
        print(f"\n{len(fails)} 项未通过")
        return 1
    if not args.keep and not args.out:
        shutil.rmtree(work, ignore_errors=True)
    print("  ✓ 字体、渲染结构、矢量与位图下载、诊断与降级取证全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
