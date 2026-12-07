"""SURFACE3D_ENGINE 双引擎测试：换引擎只能换画法，不能换数值，也不能换诚实度。

三条不变量：
  1. `status()` 必须同时给出「请求的引擎」和「实际生效的引擎」，缺失时如实标回落原因；
  2. pyvista 侧任何引擎故障都必须回落 matplotlib 并在 `note` 留痕（禁止静默降级）；
  3. 数据本身的问题（点数不足）不许被引擎兜底掩盖成「已用 matplotlib 画好了」。
本机没装 pyvista，所以真实 VTK 路径用假模块验证；matplotlib 路径用真 scipy 跑通。
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app import plot_3d, storage


# --------------------------------------------------------------------- 假 pyvista

class _FakeWindow:
    """占位的 VTK 渲染窗口对象，只用来被 type().__name__ 读出一个类名。"""


class _FakeTheme:
    def __init__(self) -> None:
        self.font = SimpleNamespace(family="")


class _FakeMesh:
    """够用的 StructuredGrid 替身：**顶点展平顺序照抄真实 pyvista（Fortran 序）**。

    这个类存在的意义就是复现那个最阴的 bug：`mesh["Z"] = Zg.ravel()`（C 序）与
    `StructuredGrid` 自己的 F 序点云不一致，颜色会配到别的格上。假对象如果按 C 序建点云，
    单测就会一直纵容错误写法。
    """

    def __init__(self, X, Y, Z) -> None:                # noqa: N803 - 与 pyvista 形参名一致
        x = np.asarray(X, dtype=np.float64)
        y = np.asarray(Y, dtype=np.float64)
        z = np.asarray(Z, dtype=np.float64)
        self.points = np.column_stack([x.ravel(order="F"), y.ravel(order="F"),
                                       z.ravel(order="F")])
        self.bounds = (float(x.min()), float(x.max()),
                       float(y.min()), float(y.max()),
                       float(z.min()), float(z.max()))
        self.arrays: dict[str, np.ndarray] = {}

    def __setitem__(self, key: str, value) -> None:
        self.arrays[key] = value

    def extract_surface(self) -> "_FakeMesh":
        new = _FakeMesh.__new__(_FakeMesh)
        new.points = self.points.copy()
        new.bounds = self.bounds
        new.arrays = dict(self.arrays)
        return new

    def triangulate(self) -> "_FakeMesh":
        return self

    def contour(self, isosurfaces: int = 10, scalars: str | None = None) -> "_FakeLines":
        assert scalars == "Z", f"等值线必须按标量场取层，收到 {scalars!r}"
        return _FakeLines(self.points.copy(), dict(self.arrays))

    def copy(self) -> "_FakeMesh":
        return self.extract_surface()


class _FakeLines:
    """contour() 出来的等值线（PolyData 替身），只需要支持压平与平移。"""

    def __init__(self, points, arrays) -> None:
        self.points = np.asarray(points, dtype=np.float64)
        self.arrays = dict(arrays)

    def project_points_to_plane(self, origin=None, normal=None, inplace: bool = False):
        assert tuple(normal or ()) == (0, 0, 1), f"等高线要压到水平面，法线收到 {normal!r}"
        out = self if inplace else _FakeLines(self.points.copy(), dict(self.arrays))
        z = float(np.asarray(origin or (0, 0, 0))[2])
        out.points = out.points.copy()
        out.points[:, 2] = z
        return out

    def translate(self, vector, inplace: bool = False):
        out = self if inplace else _FakeLines(self.points.copy(), dict(self.arrays))
        out.points = out.points + np.asarray(vector, dtype=np.float64)
        return out


def _mk_plotter(payload: bytes, *, boom: bool = False, empty: bool = False):
    """造一个够用的假 Plotter：记录离屏参数与调用，截图时按 payload 落盘。"""

    class _P:
        live: list["_P"] = []

        def __init__(self, off_screen=False, window_size=None, shape=None) -> None:
            assert off_screen is True, "后端必须显式要求离屏，否则容器里会弹窗崩掉"
            self.off_screen = off_screen
            self.window_size = window_size
            self.shape = shape
            self.calls: list[tuple[str, object]] = []
            self.subplots: list[tuple[int, int]] = []
            self.closed = False
            self.camera_position = None
            _P.live.append(self)

        def add_mesh(self, mesh, **kw) -> None:
            self.calls.append(("add_mesh", kw))

        def subplot(self, row, col) -> None:
            self.subplots.append((int(row), int(col)))

        def add_axes(self) -> None:
            self.calls.append(("axes", None))

        def view_xy(self) -> None:
            self.calls.append(("view_xy", None))

        def view_isometric(self) -> None:
            self.calls.append(("view_iso", None))

        def enable_parallel_projection(self) -> None:
            self.calls.append(("parallel", None))

        def save_graphic(self, filename) -> None:
            self.calls.append(("save_graphic", str(filename)))
            Path(filename).write_bytes(b"%PDF-1.4\n" + b"x" * 2048)

        def show_bounds(self, **kw) -> None:
            self.calls.append(("bounds", kw))

        def add_bounds_axes(self, **kw) -> None:
            raise AttributeError("pyvista 0.49 没有这个 API，后端不许再调它")

        def add_text(self, text, **kw) -> None:
            self.calls.append(("text", text, kw))

        def add_scalar_bar(self, **kw) -> None:
            self.calls.append(("bar", kw))

        def reset_camera(self) -> None:
            self.calls.append(("reset", None))

        def render(self) -> None:
            self.calls.append(("render", None))

        @property
        def render_window(self):
            """故意做成属性（不是方法）：真 pyvista 0.49 就是这个形状。

            假对象如果写成方法，单测就会纵容 `render_window()` 这种在生产 VTK 上
            直接 TypeError 的写法——探测一失败，pyvista 引擎永远静默回落。
            """
            return _FakeWindow()

        def screenshot(self, filename, **kw) -> None:
            if boom:
                raise RuntimeError("模拟 VTK 崩溃")
            Path(filename).write_bytes(b"" if empty else payload)

        def close(self) -> None:
            self.closed = True

    return _P


def _fake_pyvista(payload: bytes = b"\x89PNG\r\n\x1a\n" + b"x" * 4096, *,
                  boom: bool = False, empty: bool = False,
                  window_boom: bool = False) -> SimpleNamespace:
    plotter = _mk_plotter(payload, boom=boom, empty=empty)

    class _Plotter(plotter):
        def __init__(self, *a, **kw) -> None:
            if window_boom:
                raise ImportError("模拟 libgl 缺失")
            super().__init__(*a, **kw)

    return SimpleNamespace(OFF_SCREEN=False, Plotter=_Plotter, StructuredGrid=_FakeMesh,
                           PolyData=lambda pts, faces=None: _FakeLines(pts, {}),
                           global_theme=_FakeTheme(), __version__="0.49.3-fake",
                           _plotter_cls=_Plotter)


# --------------------------------------------------------------------- 回落判定

def test_resolve_engine_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plot_3d, "_HAVE_PV", False)
    assert plot_3d._resolve_engine("matplotlib") == ("matplotlib", "matplotlib", "")
    assert plot_3d._resolve_engine(None) == ("matplotlib", "matplotlib", "")
    want, eff, note = plot_3d._resolve_engine("pyvista")
    assert (want, eff) == ("pyvista", "matplotlib") and "回落" in note

    monkeypatch.setattr(plot_3d, "_HAVE_PV", True)
    assert plot_3d._resolve_engine("PyVista") == ("pyvista", "pyvista", "")
    want, eff, note = plot_3d._resolve_engine("paraview")
    assert (want, eff) == ("paraview", "matplotlib") and "不是合法取值" in note


def test_status_reports_effective_engine(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plot_3d, "_HAVE_PV", False)
    monkeypatch.setattr(plot_3d, "_pv_probe", None)
    plot_3d.configure(SimpleNamespace(surface3d_grid=120, surface3d_concurrency=2,
                                      surface3d_timeout=90, surface3d_dpi=300,
                                      surface3d_max_points=20000, surface3d_engine="pyvista"))
    st = plot_3d.status()
    assert st["engine"] == "pyvista", "请求值必须照抄配置，不能伪装成生效值"
    assert st["engine_effective"] == "matplotlib"
    assert st["pyvista_available"] is False
    assert "回落" in st["engine_note"]
    assert st["available"] is True and st["max_grid"] == 200


def test_config_rejects_unknown_engine() -> None:
    from app.config import Settings

    s = Settings(surface3d_engine="vtk")
    with pytest.raises(Exception) as exc:
        s.validate_contract()
    assert "SURFACE3D_ENGINE" in str(exc.value)


# --------------------------------------------------------------------- 纯函数口径

def test_window_size_and_camera() -> None:
    assert plot_3d._pv_window_size(300) == (2400, 1800)
    assert plot_3d._pv_window_size(10) == (640, 480), "小 dpi 也要有能看的底稿尺寸"
    assert plot_3d._pv_window_size(1200) == (2400, 1800), "上限是硬夹的，8G 机器扛不住更大"
    cam = plot_3d._pv_camera(28.0, -60.0, (0, 1, 0, 1, 0, 1), (0.5, 0.5, 0.5))
    assert len(cam) == 3 and all(np.isfinite(cam))
    assert plot_3d._has_cjk("温度") and not plot_3d._has_cjk("temp")


# --------------------------------------------------------------------- 假 pyvista 路径

def _sample() -> tuple[list[float], list[float], list[float]]:
    rng = np.random.default_rng(7)                    # 固定种子：同输入必同输出
    x = np.linspace(0, 3, 6)
    y = np.linspace(0, 2, 5)
    X, Y = np.meshgrid(x, y)
    Z = np.sin(X) * np.cos(Y) + 0.1 * rng.standard_normal(X.shape)
    return X.ravel().tolist(), Y.ravel().tolist(), Z.ravel().tolist()


def test_pyvista_engine_renders_and_closes(monkeypatch: pytest.MonkeyPatch,
                                           tmp_path: Path) -> None:
    x, y, z = _sample()
    monkeypatch.setattr(plot_3d, "_HAVE_PV", True)
    monkeypatch.setattr(plot_3d, "_pv", _fake_pyvista())
    monkeypatch.setattr(plot_3d, "_pv_probe", None)
    out = tmp_path / "pv.png"

    info = plot_3d.generate_smooth_3d_surface_pyvista(
        x, y, z, out, grid_resolution=40, title="温度曲面",
        xlabel="水胶比", ylabel="养护温度", zlabel="强度")

    assert info["engine_used"] == "pyvista"
    assert out.is_file() and out.stat().st_size > 1024
    assert info["method_used"] in plot_3d._CHAIN
    # 与 matplotlib 版返回结构同形，jobs 才不会因为少一个键 KeyError
    expected = {"image_url", "grid_shape", "method_used", "engine_used", "points_used",
                "dropped_points", "extrapolated_cells", "cmap_used", "note", "elapsed_seconds"}
    assert expected <= set(info)
    plotters = plot_3d._pv._plotter_cls.live
    assert plotters and all(p.closed for p in plotters), "Plotter 不关就是内存泄漏"
    assert all(p.window_size[0] > 0 for p in plotters)
    assert plot_3d._pv.OFF_SCREEN is True, "必须显式打开全局离屏开关"
    assert plot_3d._pv_probe["window_type"] == "_FakeWindow", \
        "render_window 必须按属性形态取值，不能当方法调"
    # 中文绝不进 show_bounds（VTK 会整段丢掉），只能进带 font_file 的 add_text
    bounds = [c for p in plotters for c in p.calls if c[0] == "bounds"][-1][1]
    assert not any(plot_3d._has_cjk(v) for v in bounds.values()), bounds
    texts = [c[1] for p in plotters for c in p.calls if c[0] == "text"]
    font_kwargs = [c[2].get("font_file", "") for p in plotters
                   for c in p.calls if c[0] == "text"]
    if texts:
        if plot_3d._has_cjk(texts[0]):
            assert font_kwargs and font_kwargs[0], "图内有中文就必须带字体文件路径"
        assert "水胶比" in texts[0] or not plot_3d._pv_text_font()


def test_pyvista_window_failure_raises_engine_error(monkeypatch: pytest.MonkeyPatch,
                                                    tmp_path: Path) -> None:
    x, y, z = _sample()
    monkeypatch.setattr(plot_3d, "_HAVE_PV", True)
    monkeypatch.setattr(plot_3d, "_pv", _fake_pyvista(window_boom=True))
    monkeypatch.setattr(plot_3d, "_pv_probe", None)
    with pytest.raises(plot_3d._EngineError) as exc:
        plot_3d.generate_smooth_3d_surface_pyvista(x, y, z, tmp_path / "pv.png")
    assert "离屏渲染窗口" in str(exc.value)
    assert plot_3d._pv_probe["window_ok"] is False and "libgl" in plot_3d._pv_probe["error"]


@pytest.mark.asyncio
async def test_render_surface_falls_back_with_note(monkeypatch: pytest.MonkeyPatch,
                                                   tmp_path: Path) -> None:
    """截图为空 -> _EngineError -> 回落 matplotlib，且图里说的引擎名必须是真的。"""
    x, y, z = _sample()
    req = plot_3d.Surface3DRequest(x=x, y=y, z=z, grid_resolution=40,
                                   title="温度曲面", xlabel="x", ylabel="y", zlabel="z")
    monkeypatch.setattr(plot_3d, "_HAVE_PV", True)
    monkeypatch.setattr(plot_3d, "_pv", _fake_pyvista(empty=True, boom=True))
    monkeypatch.setattr(plot_3d, "_pv_probe", None)
    monkeypatch.setattr(plot_3d, "_cfg", {**plot_3d._cfg, "engine": "pyvista",
                                          "engine_effective": "pyvista", "engine_note": ""})
    monkeypatch.setattr(storage, "images_dir", lambda: tmp_path)
    monkeypatch.setattr(plot_3d.db, "add_image",
                        lambda *a, **kw: {"id": "t-1"})

    info = await plot_3d.render_surface("uid-test", req)

    assert info["engine_used"] == "matplotlib"
    assert "matplotlib" in info["note"] and "pyvista" in info["note"]
    assert info["engine_fallback_reason"]
    assert Path(info["image_url"].rsplit("/", 1)[-1]).name.endswith(".png")
    produced = list(tmp_path.glob("*.png"))
    assert len(produced) == 1, "半成品 PNG 必须清掉，只留真正产出的那一张"


@pytest.mark.asyncio
async def test_data_error_is_not_masked_by_fallback(monkeypatch: pytest.MonkeyPatch,
                                                    tmp_path: Path) -> None:
    """只有 3 个点：插值本来就做不到，回落 matplotlib 也做不到——不许假装成功。"""
    req = plot_3d.Surface3DRequest(x=[1.0, 2.0, 3.0], y=[1.0, 2.0, 3.0],
                                   z=[1.0, 2.0, 3.0], grid_resolution=20)
    monkeypatch.setattr(plot_3d, "_HAVE_PV", True)
    monkeypatch.setattr(plot_3d, "_pv", _fake_pyvista())
    monkeypatch.setattr(plot_3d, "_pv_probe", None)
    monkeypatch.setattr(plot_3d, "_cfg", {**plot_3d._cfg, "engine": "pyvista",
                                          "engine_effective": "pyvista", "engine_note": ""})
    monkeypatch.setattr(storage, "images_dir", lambda: tmp_path)
    monkeypatch.setattr(plot_3d.db, "add_image", lambda *a, **kw: {"id": "t-1"})

    with pytest.raises(plot_3d.SurfaceError) as exc:
        await plot_3d.render_surface("uid-test", req)
    assert "已改用 matplotlib" not in str(exc.value), "数据错误不该被包装成引擎回落"
    assert not plot_3d._pv._plotter_cls.live, "护栏没过的数据根本不该进渲染引擎"
    assert not list(tmp_path.glob("*.png")), "失败请求不许留下半成品图片"


# ------------------------------------------------- 分带填充：不再「整张图偷偷换方法」

def _sparse() -> tuple[list[float], list[float], list[float]]:
    """6x6 规则采样：cubic 在凸包边界附近会大量出 NaN，正是旧实现判「不可用」的场景。"""
    x = np.linspace(0, 3, 6)
    y = np.linspace(0, 2, 6)
    X, Y = np.meshgrid(x, y)
    Z = np.sin(X) * np.cos(Y)
    return X.ravel().tolist(), Y.ravel().tolist(), Z.ravel().tolist()


def test_interpolate_keeps_cubic_cells_instead_of_throwing_them_away() -> None:
    x, y, z = _sparse()
    xs, ys, zs, _dropped = plot_3d._clean(x, y, z, plot_3d.MAX_POINTS)
    Xg, Yg = plot_3d._grid(60, xs, ys)
    Zg, used, filled, note, bands, padded = plot_3d._interpolate(
        xs, ys, zs, Xg, Yg, "cubic", plot_3d.MAX_POINTS)

    assert np.isfinite(Zg).all(), "分带填充之后不该再有 NaN"
    assert bands.get("cubic", 0) > 0, "cubic 算出来的内区格必须保留，不能被 linear 整段覆盖"
    assert used in plot_3d._CHAIN
    # 旧文案「cubic 插值不可用，已自动降级为 …」是这次要消灭的误导：只要 cubic 补出过格子就不许出现
    assert "不可用" not in note, note
    assert "降级" not in note, note
    assert filled == int(padded.sum()) if padded is not None else filled == 0
    if filled:
        assert "外推" in note, note


def test_interpolate_reports_full_downgrade_when_primary_yields_nothing() -> None:
    """两点决定一条线：cubic 一格都补不出时，必须明说「补不出」而不是假装用了 cubic。"""
    xs = np.array([0.0, 1.0, 2.0, 3.0, 4.0])
    ys = np.array([0.0, 0.4, 0.8, 1.2, 1.6])
    zs = xs + ys
    Xg, Yg = plot_3d._grid(24, xs, ys)
    try:
        _Zg, used, _filled, note, bands, _p = plot_3d._interpolate(
            xs, ys, zs, Xg, Yg, "cubic", plot_3d.MAX_POINTS)
    except plot_3d.SurfaceError as exc:          # 近共线直接被判定做不到，同样算如实反馈
        pytest.skip(f"该数据集被判为不可插值：{exc}")
    assert used in plot_3d._CHAIN
    if "cubic" not in bands:
        assert "补不出" in note, note


def test_prepare_surface_exposes_bands_and_ext_mask() -> None:
    x, y, z = _sparse()
    d = plot_3d._prepare_surface(x, y, z, "cubic", 50, "viridis")
    assert set(d["bands"]) <= set(plot_3d._CHAIN) | {"mean"}
    assert sum(d["bands"].values()) == 50 * 50, "每一格都要有归属，不然占比没法交代"
    ext = d["ext_mask"]
    if d["filled"]:
        assert ext is not None and int(ext.sum()) == d["filled"]
    else:
        assert ext is None or int(ext.sum()) == 0


# ---------------------------------------------------- 标量顺序：颜色必须落在它自己的格上

def test_pv_scalars_follow_fortran_point_order() -> None:
    """`StructuredGrid` 用 Fortran 序展平顶点；C 序 ravel 会把色标配到别的 (x,y) 上。

    假网格刻意照抄真 pyvista 的 F 序（见 _FakeMesh 的 docstring），否则这条测试形同虚设。
    """
    gx = np.linspace(0, 1, 3)
    gy = np.linspace(10, 14, 5)                       # 非方阵：C/F 序差异不会被对称性掩盖
    Xg, Yg = np.meshgrid(gx, gy)
    Zg = Xg * 100 + Yg
    mesh = _FakeMesh(Xg, Yg, Zg)
    surface = plot_3d._pv_smooth_surface(mesh, Zg)
    got = np.asarray(mesh.arrays["Z"], dtype=np.float64)
    assert np.allclose(got, Zg.ravel(order="F"))
    assert not np.allclose(got, Zg.ravel(order="C")), "退回 C 序就是那张「形状对、配色错」的图"
    assert surface is not mesh, "渲染层拿到的必须是三角化后的曲面，不是原始四边形网格"
    assert np.allclose(np.asarray(surface.arrays["Z"], dtype=np.float64), Zg.ravel(order="F")), \
        "三角化不能把标量场弄丢或弄错位"


def test_pv_smooth_surface_rejects_mismatched_grid() -> None:
    """点数与数组长度不符时宁可拒绝渲染，也不能出一张配色错位的图。"""
    gx = np.linspace(0, 1, 3)
    gy = np.linspace(0, 1, 4)
    Xg, Yg = np.meshgrid(gx, gy)
    mesh = _FakeMesh(Xg, Yg, Xg + Yg)
    with pytest.raises(plot_3d._EngineError) as exc:
        plot_3d._pv_smooth_surface(mesh, np.zeros(9))     # 3x4=12 个顶点，只给 9 个值
    assert "顶点数" in str(exc.value)


# --------------------------------------------------------------------- 三视图与矢量导出

def test_pv_triptych_lays_out_three_subplots(monkeypatch: pytest.MonkeyPatch,
                                             tmp_path: Path) -> None:
    """shape=(1,3) + subplot(0,0..2) 一一对应，且曲面那格必须开 smooth_shading（方块图成因 A）。"""
    x, y, z = _sample()
    monkeypatch.setattr(plot_3d, "_HAVE_PV", True)
    monkeypatch.setattr(plot_3d, "_pv", _fake_pyvista())
    monkeypatch.setattr(plot_3d, "_pv_probe", None)
    out = tmp_path / "tri.png"

    info = plot_3d.generate_smooth_3d_surface_pyvista(
        x, y, z, out, grid_resolution=36, views="triptych", title="响应面")

    assert info["views"] == "triptych" and info["panels"] == 3
    pl = plot_3d._pv._plotter_cls.live[-1]
    assert pl.shape == (1, 3)
    assert pl.subplots == [(0, 0), (0, 1), (0, 2)], "三格必须各就各位，少一格就是只画了单视图"
    meshes = [c[1] for p in plot_3d._pv._plotter_cls.live for c in p.calls if c[0] == "add_mesh"]
    assert any(m.get("smooth_shading") is True and m.get("show_edges") is False for m in meshes), \
        "没有 smooth_shading 的四边形面片就是塑料方块"
    assert any(m.get("style") == "wireframe" for m in meshes), "第三格必须是线框"
    assert all(m.get("n_colors", 0) >= 64 for m in meshes if "n_colors" in m), \
        "色标少于 64 级会出现分层色带"
    assert pl.window_size[0] >= 960 and pl.window_size[1] >= 360
    # 以下三组是真实 VTK 渲染截图取证出来的可读性红线，不是凭空设想的偏好
    bounds = [c[1] for p in plot_3d._pv._plotter_cls.live for c in p.calls if c[0] == "bounds"]
    assert len(bounds) == 3, "三格都要有坐标，② 俯视格没有刻度就只是一张色块图"
    assert all(b.get("show_zlabels") is False for b in bounds), \
        "VTK 把 z 刻度竖排贴在 z 轴上，数字首尾相接糊成一串（实测），量程只能交给色条"
    assert not any(b.get("use_2d") for b in bounds), \
        "use_2d 的标签按整窗坐标摆放，三视图里会跑到隔壁格子上（实测）"
    bars = [c[1] for p in plot_3d._pv._plotter_cls.live for c in p.calls if c[0] == "bar"]
    assert len(bars) == 3 and sum(1 for b in bars if b.get("unique_bar")) == 2, \
        "色条对象跨 renderer 共享，②③ 不加 unique_bar 等于把 ① 那条搬走，两格都是空的"


def test_pv_single_view_stays_single(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    x, y, z = _sample()
    monkeypatch.setattr(plot_3d, "_HAVE_PV", True)
    monkeypatch.setattr(plot_3d, "_pv", _fake_pyvista())
    monkeypatch.setattr(plot_3d, "_pv_probe", None)
    info = plot_3d.generate_smooth_3d_surface_pyvista(x, y, z, tmp_path / "s.png",
                                                      grid_resolution=30)
    assert info["views"] == "single" and info["panels"] == 1
    pl = plot_3d._pv._plotter_cls.live[-1]
    assert pl.shape is None and pl.subplots == []


def test_pv_vector_exports_report_urls_and_failures(monkeypatch: pytest.MonkeyPatch,
                                                    tmp_path: Path) -> None:
    x, y, z = _sample()
    monkeypatch.setattr(plot_3d, "_HAVE_PV", True)
    monkeypatch.setattr(plot_3d, "_pv", _fake_pyvista())
    monkeypatch.setattr(plot_3d, "_pv_probe", None)
    out = tmp_path / "ex.png"

    info = plot_3d.generate_smooth_3d_surface_pyvista(x, y, z, out, grid_resolution=28,
                                                      exports=["svg", "pdf", "eps"])
    # eps 不在白名单里：静默丢掉，绝不因为一个拼错的格式把整次渲染判失败
    assert set(info["exports"]) == {"svg", "pdf"}
    assert all(u.startswith("/api/surface3d/exports/") for u in info["exports"].values())
    assert info["export_errors"] == []
    pl = plot_3d._pv._plotter_cls.live[-1]
    saved = [c[1] for c in pl.calls if c[0] == "save_graphic"]
    assert saved and saved[-1].endswith(".pdf"), "矢量件必须在 close() 之前经 save_graphic 写出"
    assert out.with_suffix(".pdf").is_file() and out.with_suffix(".svg").is_file()


def test_matplotlib_triptych_and_exports(tmp_path: Path) -> None:
    """matplotlib 引擎也要能吃同样的 views/exports 参数：换引擎不许换功能面。"""
    x, y, z = _sample()
    out = tmp_path / "m.png"
    info = plot_3d.generate_smooth_3d_surface(x, y, z, out, grid_resolution=28, dpi=90,
                                              views="triptych", exports=("svg", "pdf"))
    assert info["engine_used"] == "matplotlib" and info["panels"] == 3
    assert out.is_file() and out.stat().st_size > 2048
    for fmt in ("svg", "pdf"):
        p = out.with_suffix(f".{fmt}")
        assert p.is_file() and p.stat().st_size > 512, f"{fmt} 没有真正落盘"
        assert info["exports"][fmt] == f"/api/surface3d/exports/{p.name}"
    svg = out.with_suffix(".svg").read_text(encoding="utf-8", errors="ignore")
    assert svg.lstrip().startswith("<?xml") or "<svg" in svg[:400]
    # 取证事实：matplotlib 的 3D 面片在 SVG 里是真实路径；pyvista 的 save_graphic 反而把
    # 曲面栅格化后塞进 <image>（见 docs/PYVISTA_HEADLESS.md 的偏差清单），所以这里反向钉住。
    assert "<image" not in svg, "矢量件里出现内嵌位图，说明导出退化成了截图包装"


def test_matplotlib_colorbar_never_lands_on_the_3d_axes(monkeypatch: pytest.MonkeyPatch,
                                                        tmp_path: Path) -> None:
    """色条挂在 3D 轴上就会压住 z 刻度（两套数字+两条竖排标签糊成一串，真实截图取证）。"""
    seen: list = []
    real = plot_3d.plt.Figure.colorbar

    def spy(self, mappable, *args, **kwargs):                    # type: ignore[no-untyped-def]
        cb = real(self, mappable, *args, **kwargs)
        seen.append((cb, kwargs.get("ax")))
        return cb

    monkeypatch.setattr(plot_3d.plt.Figure, "colorbar", spy)
    x, y, z = _sample()
    plot_3d.generate_smooth_3d_surface(x, y, z, tmp_path / "c.png", grid_resolution=24,
                                       dpi=80, views="triptych")
    assert len(seen) == 1, "三视图只允许等高线那一格带色条，① 的色条由 z 刻度代替"
    assert type(seen[0][1]).__name__ != "Axes3D", "色条必须挂在 2D 格上"
    assert seen[0][0].ax.yaxis.get_label().get_text(), "② 是整张图唯一的色标，量程名必须写出来"

    seen.clear()
    plot_3d.generate_smooth_3d_surface(x, y, z, tmp_path / "s.png", grid_resolution=24, dpi=80)
    assert len(seen) == 1 and not seen[0][0].ax.yaxis.get_label().get_text(), \
        "单视图的 z 轴已经标过量程名，色条再标一次就正好压在 z 刻度上"


def test_norm_helpers_reject_garbage() -> None:
    assert plot_3d._norm_views("TRIPTYCH") == "triptych"
    assert plot_3d._norm_views("three") == "single", "认不出来的视图名回默认，不报错"
    assert plot_3d._norm_views(None) == "single"
    assert plot_3d._norm_exports("svg") == ("svg",)
    assert plot_3d._norm_exports(["pdf", "svg", "eps", ""]) == ("svg", "pdf"), "顺序固定、非法值丢掉"
    assert plot_3d._norm_exports(None) == ()


def test_export_route_blocks_unknown_ext_and_traversal(monkeypatch: pytest.MonkeyPatch,
                                                       tmp_path: Path) -> None:
    """下载路由必须挡在磁盘之前：后缀白名单 + 路径必须落在 images 目录内。"""
    from fastapi import HTTPException

    monkeypatch.setattr(plot_3d, "current_user", lambda request: {"id": "u1"})
    monkeypatch.setattr(plot_3d.storage, "images_dir", lambda: tmp_path)

    with pytest.raises(HTTPException) as exc:
        plot_3d.get_surface_export("shell.svg.exe", None)      # type: ignore[arg-type]
    assert exc.value.status_code == 400
    with pytest.raises(HTTPException) as exc:
        plot_3d.get_surface_export("..%2Fapp.db", None)        # type: ignore[arg-type]
    assert exc.value.status_code == 400
    with pytest.raises(HTTPException) as exc:
        plot_3d.get_surface_export("missing.svg", None)        # type: ignore[arg-type]
    assert exc.value.status_code == 404

    (tmp_path / "ok.svg").write_text("<svg/>", encoding="utf-8")
    resp = plot_3d.get_surface_export("ok.svg", None)          # type: ignore[arg-type]
    assert resp.media_type == "image/svg+xml"
    assert "attachment" in resp.headers.get("content-disposition", "")


