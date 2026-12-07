#!/usr/bin/env python3
"""3D 曲面链路的「三连验证」——字体、渲染结构、下载落盘，一次跑完并给出可核对的证据。

为什么要有这个脚本：中文字体缺了**不会报错**，只会画出一张全是豆腐块的图；
色标与顶点顺序错了也**不会报错**，只会画出一张形状对、配色错的图。这类失败在日志里
完全静默，靠肉眼看交付截图才发现就太晚了。所以把验收口径写成代码：

  ① 字体：容器里 `fc-list :lang=zh` 非空，且 matplotlib/VTK 能解析到一个真实字体**文件**；
  ② 渲染：三视图确实产出三格（每格像素都要有方差，纯色/全白即判失败），
     且 pyvista 的标量顺序与顶点顺序一致（C 序 ravel 会让配色错位）；
  ③ 下载：PNG / SVG / PDF 都真正落盘、字节数达标、魔数对得上。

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
            r = subprocess.run([fc, ":lang=zh"], capture_output=True, text=True, timeout=30)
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


def check_engine(name: str, work: Path, samples, fails: list[str]) -> None:
    """第 ②③ 连：单视图 / 三视图 / 矢量导出，逐项看实测字节数与像素分布。"""
    grid, points = samples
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
    ap = argparse.ArgumentParser(description="3D 曲面链路三连验证")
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
    for name in engines:
        if name == "pyvista" and not plot_3d._HAVE_PV:
            print(f"  pyvista 不可用（{plot_3d._PV_IMPORT_ERROR}），跳过该引擎")
            continue
        check_engine(name, work, samples, fails)
    check_scalar_order(fails)

    print("\n[结论]")
    if fails:
        for f in fails:
            print(f"  ✗ {f}")
        print(f"\n{len(fails)} 项未通过")
        return 1
    if not args.keep and not args.out:
        shutil.rmtree(work, ignore_errors=True)
    print("  ✓ 字体、渲染结构、矢量与位图下载全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
