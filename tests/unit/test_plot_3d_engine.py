"""SURFACE3D_ENGINE 双引擎测试：换引擎只能换画法，不能换数值，也不能换诚实度。

三条不变量：
  1. `status()` 必须同时给出「请求的引擎」和「实际生效的引擎」，缺失时如实标回落原因；
  2. pyvista 侧任何引擎故障都必须回落 matplotlib 并在 `note` 留痕（禁止静默降级）；
  3. 数据本身的问题（点数不足）不许被引擎兜底掩盖成「已用 matplotlib 画好了」。
本机没装 pyvista，所以真实 VTK 路径用假模块验证；matplotlib 路径用真 scipy 跑通。
"""
from __future__ import annotations

import json
import warnings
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
    # 请求没写 views -> 模型默认 gallery（三张独立图），所以「真正产出的那一张」现在是三张。
    # 断言跟着产物口径走，否则改默认值就等于悄悄放宽了「半成品必须清干净」这条要求。
    produced = list(tmp_path.glob("*.png"))
    assert info["views"] == "gallery" and len(info["charts"]) == 3
    assert len(produced) == 3, "pyvista 的半成品必须清干净，只留 matplotlib 真正产出的那三张"
    assert {p.name for p in produced} == {c["file_name"] for c in info["charts"]}, \
        "charts 里的文件名必须与磁盘一一对应，多一张少一张都算说谎"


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
    xs, ys, zs, _dropped, diag = plot_3d._clean(x, y, z, plot_3d.MAX_POINTS)
    Xg, Yg = plot_3d._grid(60, xs, ys)
    Zg, used, filled, note, bands, padded, idiag = plot_3d._interpolate(
        xs, ys, zs, Xg, Yg, "cubic", plot_3d.MAX_POINTS)

    assert np.isfinite(Zg).all(), "分带填充之后不该再有 NaN"
    assert bands.get("cubic", 0) > 0, "cubic 算出来的内区格必须保留，不能被下一档整段覆盖"
    assert used in plot_3d._CHAIN
    # 旧文案「cubic 插值不可用，已自动降级为 …」是这次要消灭的误导：只要 cubic 补出过格子就不许出现
    assert "不可用" not in note, note
    assert "降级" not in note, note
    assert filled == int(padded.sum()) if padded is not None else filled == 0
    if filled:
        assert "外推" in note, note
    assert idiag["hull_ok"] is True and idiag["scaled"] is True
    assert idiag["interior_cells"] + idiag["exterior_cells"] == idiag["grid_cells"]
    assert idiag["exterior_cells"] >= filled, "外推格只能来自凸包外或兜底档，不许凭空多出来"
    assert diag["duplicate_merged"] == 0 and diag["non_finite_dropped"] == 0


def test_interpolate_reports_full_downgrade_when_primary_yields_nothing() -> None:
    """两点决定一条线：cubic 一格都补不出时，必须明说「补不出」而不是假装用了 cubic。"""
    xs = np.array([0.0, 1.0, 2.0, 3.0, 4.0])
    ys = np.array([0.0, 0.4, 0.8, 1.2, 1.6])
    zs = xs + ys
    Xg, Yg = plot_3d._grid(24, xs, ys)
    try:
        _Zg, used, _filled, note, bands, _p, _d = plot_3d._interpolate(
            xs, ys, zs, Xg, Yg, "cubic", plot_3d.MAX_POINTS)
    except plot_3d.SurfaceError as exc:          # 近共线直接被判定做不到，同样算如实反馈
        assert "共线" in str(exc), exc
        return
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
    assert d["diag"]["chain"] == list(plot_3d._chain_for("cubic"))
    assert d["provenance"]["requested"] == "cubic"


# ------------------------------------------------ 诊断：降级要能追溯到原始异常

def test_clean_rejects_collinear_without_faking_structure() -> None:
    """共线数据必须直接拒，且明说「不会加扰动伪造二维结构」——拒绝 PDF §7 的 jitter 方案。"""
    t = np.linspace(0, 5, 14)
    with pytest.raises(plot_3d.SurfaceError) as exc:
        plot_3d._clean(t.tolist(), (2 * t + 1).tolist(), np.sin(t).tolist(), plot_3d.MAX_POINTS)
    msg = str(exc.value)
    assert "共线" in msg, msg
    assert "扰动" in msg, msg


def test_clean_reports_duplicate_merge_and_non_finite_drop() -> None:
    x, y, z = _sparse()
    xs = x + x[:4] + [float("nan")]                 # 4 个重复坐标 + 1 个非有限值
    ys = y + y[:4] + [1.0]
    zs = z + z[:4] + [float("nan")]
    out_x, out_y, out_z, dropped, diag = plot_3d._clean(xs, ys, zs, plot_3d.MAX_POINTS)
    assert diag["non_finite_dropped"] == 1, diag
    assert diag["duplicate_merged"] == 4, diag
    assert dropped == 5
    assert len(out_x) == len(out_y) == len(out_z) == diag["points_used"] == 36
    # 同 (x,y) 的多值取均值，不是取第一条
    assert out_z[0] == pytest.approx(z[0])


def test_clean_flags_near_collinear_without_rejecting() -> None:
    """贴得很直但还有一线二维分量：能剖分就让它画，但风险要写进诊断。"""
    rng = np.random.default_rng(7)
    n = 40
    t = np.linspace(0, 4, n)
    x = t.tolist()
    y = (2 * t + rng.normal(0, 1e-8, n)).tolist()
    _xs, _ys, _zs, _d, diag = plot_3d._clean(x, y, (np.sin(np.asarray(x))).tolist(),
                                             plot_3d.MAX_POINTS)
    assert diag["near_collinear"] is True, diag
    assert diag["svd_ratio"] is not None and diag["svd_ratio"] < 1e-6


def test_finite_never_leaks_inf_or_nan() -> None:
    assert plot_3d._finite(float("inf")) is None
    assert plot_3d._finite(float("nan")) is None
    assert plot_3d._finite(-float("inf")) is None
    assert plot_3d._finite(1e30) is None, "超出可读范围的量级不如报 None，否则 JSON 直接崩"
    assert plot_3d._finite(1.23456789) == pytest.approx(1.234568, abs=1e-9)


def test_scale_ratio_catches_mixed_units() -> None:
    """x 跨 1e6、y 跨 1e-3 时 Qhull 精度会崩，归一化之前必须先看见这个比例。"""
    ratio = plot_3d._degeneracy(np.array([0.0, 1e6, 1e6, 0.0]), np.array([0.0, 0.0, 1e-3, 1e-3]))[1]
    assert ratio is not None and ratio > 1e3, ratio


# ------------------------------------------------ RBF 档：只在凸包内补洞

def _scattered() -> tuple[list[float], list[float], list[float]]:
    """随机散点：凸包是圆角多边形，方网格的四个角必然落在包外，链条才会真的往下走。"""
    rng = np.random.default_rng(20261207)
    x = rng.uniform(0, 1, 60)
    y = rng.uniform(0, 1, 60)
    return x.tolist(), y.tolist(), (np.sin(6 * x) * np.cos(6 * y)).tolist()


def test_rbf_is_skipped_when_disabled() -> None:
    x, y, z = _scattered()
    xs, ys, zs, _d, diag = plot_3d._clean(x, y, z, plot_3d.MAX_POINTS)
    Xg, Yg = plot_3d._grid(60, xs, ys)
    _Zg, _used, _filled, _note, bands, _p, d = plot_3d._interpolate(
        xs, ys, zs, Xg, Yg, "cubic", plot_3d.MAX_POINTS, "off", diag)
    assert d["exterior_cells"] > 0, "样例本身要有凸包外空洞，否则这条测试形同虚设"
    assert "rbf" not in bands
    assert d["errors"].get("rbf") == "已关闭（SURFACE3D_RBF=off）", d["errors"]


def test_rbf_takes_over_when_cubic_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    """Clough 抛 QhullError 时，旧写法把整张图偷偷换成 nearest；现在先交给不依赖剖分的 RBF。"""

    class _Boom:
        def __init__(self, *a, **kw) -> None:
            raise RuntimeError("QH6154 input is degenerate.")

    x, y, z = _scattered()
    xs, ys, zs, _d, diag = plot_3d._clean(x, y, z, plot_3d.MAX_POINTS)
    Xg, Yg = plot_3d._grid(60, xs, ys)
    monkeypatch.setattr(plot_3d, "CloughTocher2DInterpolator", _Boom)
    Zg, used, filled, note, bands, _p, d = plot_3d._interpolate(
        xs, ys, zs, Xg, Yg, "cubic", plot_3d.MAX_POINTS, "auto", diag)

    assert "QH6154" in d["errors"]["cubic"], d["errors"]      # 原始异常必须留痕，不许吞
    assert bands.get("rbf", 0) > 0 and bands["rbf"] <= d["interior_cells"]
    assert used == "rbf", bands
    assert "RBF" in note and "QH6154" in note, note
    assert np.isfinite(Zg).all()
    assert filled == d["exterior_cells"], "包外那些格才是外推，别把内区的 RBF 也算进去"


def test_rbf_never_extrapolates_outside_the_hull(monkeypatch: pytest.MonkeyPatch) -> None:
    """薄板样条在凸包外能甩出天文数字，`take &= inside` 这道闸必须真的存在。"""

    class _Boom:
        def __init__(self, *a, **kw) -> None:
            raise RuntimeError("QH6154 input is degenerate.")

    class _Absurd:
        """对每个待求点都答同一个值：RBF 一旦越界接管，档位计数立刻对不上。"""

        def __init__(self, *a, **kw) -> None:
            pass

        def __call__(self, *a, **kw) -> np.ndarray:
            # RBFInterpolator(q) 收 (N,2) 回 (N,)，与 Clough(xi, yi) 的形状约定不同
            return np.full(len(np.atleast_2d(a[0])), 1e29, dtype=np.float64)

    x, y, z = _scattered()
    xs, ys, zs, _d, diag = plot_3d._clean(x, y, z, plot_3d.MAX_POINTS)
    Xg, Yg = plot_3d._grid(60, xs, ys)
    monkeypatch.setattr(plot_3d, "CloughTocher2DInterpolator", _Boom)   # 逼链条走到 rbf
    monkeypatch.setattr(plot_3d, "RBFInterpolator", _Absurd)
    _Zg, _used, filled, _note, bands, padded, d = plot_3d._interpolate(
        xs, ys, zs, Xg, Yg, "cubic", plot_3d.MAX_POINTS, "auto", diag)

    assert d["interior_cells"] > 0 and d["exterior_cells"] > 0
    # 没有这道闸，RBF 会把 3600 格全吞了（nearest 一格都不用），外推区就混进了可信区
    assert bands.get("rbf") == d["interior_cells"], bands
    assert bands.get("nearest") == d["exterior_cells"], bands
    assert filled == d["exterior_cells"] and padded is not None
    assert int(padded.sum()) == bands["nearest"], "外推掩膜必须与 nearest 的档位计数同口径"


def test_rbf_skipped_for_too_many_points() -> None:
    """全局 RBF 是 O(N³)，超上限必须跳过并留下原因，而不是把请求拖死。"""
    rng = np.random.default_rng(5)
    n = plot_3d._RBF_MAX_POINTS + 120
    side = int(np.ceil(np.sqrt(n)))
    gx = rng.uniform(0, 1, side * side)
    gy = rng.uniform(0, 1, side * side)
    xs, ys, zs, _d, diag = plot_3d._clean(
        gx.tolist(), gy.tolist(), (np.sin(6 * gx) * np.cos(6 * gy)).tolist(),
        plot_3d.MAX_POINTS)
    assert len(xs) > plot_3d._RBF_MAX_POINTS, len(xs)
    Xg, Yg = plot_3d._grid(40, xs, ys)
    _Zg, _used, _filled, _note, bands, _p, d = plot_3d._interpolate(
        xs, ys, zs, Xg, Yg, "cubic", plot_3d.MAX_POINTS, "auto", diag)
    assert "rbf" not in bands
    assert "上限" in d["errors"].get("rbf", ""), d["errors"]


def test_hole_free_chain_does_not_blame_the_data() -> None:
    """规则格点把凸包填满时，后续档位是「无需接管」，不许写成「采样太稀」误导用户。"""
    x, y, z = _sparse()
    xs, ys, zs, _d, diag = plot_3d._clean(x, y, z, plot_3d.MAX_POINTS)
    Xg, Yg = plot_3d._grid(60, xs, ys)
    _Zg, used, filled, note, bands, _p, d = plot_3d._interpolate(
        xs, ys, zs, Xg, Yg, "cubic", plot_3d.MAX_POINTS, "auto", diag)
    assert bands == {"cubic": 3600} and filled == 0 and d["exterior_cells"] == 0
    assert used == "cubic" and note == "", note
    assert d["interior_unfilled"] == 0



# ------------------------------------------------ 留出法自检 + 可复现记录

def test_holdout_is_reproducible_and_sane() -> None:
    x, y, z = _sparse()
    xs, ys, zs, _d, _diag = plot_3d._clean(x, y, z, plot_3d.MAX_POINTS)
    h1 = plot_3d._holdout(xs, ys, zs, "cubic")
    h2 = plot_3d._holdout(xs, ys, zs, "cubic")
    assert h1 == h2, "固定种子必须逐位复现，否则自检数字没有意义"
    assert h1.get("seed") == plot_3d._HOLDOUT_SEED
    assert h1["n_test"] == max(1, int(round(len(xs) * 0.2)))
    assert h1["n_compared"] + (h1["n_test"] - h1["n_compared"]) == h1["n_test"]
    assert h1["rmse"] is not None and h1["rmse"] >= 0
    assert h1["rmse_over_span"] is not None and h1["rmse_over_span"] < 0.5, \
        f"光滑解析面上自检误差占到量程 {h1['rmse_over_span']:.0%}，说明自检本身有问题"


def test_holdout_quietly_absent_for_nearest_and_tiny_sets() -> None:
    """nearest 的自检就是它自己（零信息），点太少则没统计意义 —— 两种都该没有这个数。"""
    x, y, z = _sparse()
    xs, ys, zs, _d, _diag = plot_3d._clean(x, y, z, plot_3d.MAX_POINTS)
    assert plot_3d._holdout(xs, ys, zs, "nearest") == {}
    assert plot_3d._holdout(xs[:5], ys[:5], zs[:5], "cubic") == {}


def test_provenance_records_versions_and_rejected_jitter() -> None:
    p = plot_3d._provenance({"cubic": 3600, "nearest": 400}, "cubic", "auto")
    assert p["versions"]["scipy"] == plot_3d.scipy.__version__
    assert p["qhull_options"] == plot_3d._QHULL_OPTS
    assert p["rbf_params"]["kernel"] == plot_3d._RBF_KERNEL
    assert "加扰动" in p["collinear_jitter"] and p["collinear_jitter"].startswith("rejected"), p
    assert p["seed"] == plot_3d._HOLDOUT_SEED


def test_response_carries_diagnostics_and_stays_json_safe() -> None:
    """诊断字典要进 JSON，任何 inf/NaN 都会让响应序列化失败，必须在源头收敛掉。"""
    import json

    x, y, z = _sparse()
    d = plot_3d._prepare_surface(x, y, z, "cubic", 40, "viridis")
    blob = json.dumps({"diagnostics": d["diag"], "holdout": d["holdout"],
                       "provenance": d["provenance"]}, allow_nan=False)
    assert "NaN" not in blob and "Infinity" not in blob
    assert d["diag"]["grid_cells"] == 1600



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


# --------------------------------------------------------------- 组图（三张独立图）

def test_gallery_outputs_three_independent_pngs(tmp_path: Path) -> None:
    """任务书原文：一次渲染、同一份数据、三张能各自下载的真实图片。"""
    x, y, z = _sample()
    out = tmp_path / "g.png"
    info = plot_3d.generate_smooth_3d_surface(x, y, z, out, grid_resolution=32,
                                              views="gallery", title="响应面")

    assert info["views"] == "gallery" and info["panels"] == 3
    assert [c["kind"] for c in info["charts"]] == ["smooth", "contour", "wireframe"]
    assert [c["title"] for c in info["charts"]] == ["平滑曲面", "等高线投影", "线框"]
    assert info["image_url"] == info["charts"][0]["url"], "主图就是组图第 1 张，不能另起一张"
    assert len({c["file_name"] for c in info["charts"]}) == 3, "三张图不能指向同一个文件"
    for c in info["charts"]:
        p = tmp_path / c["file_name"]
        assert p.is_file() and p.stat().st_size > 1024, f"{c['title']} 没有真正落盘"
        assert c["url"] == f"/api/images/{p.name}"


@pytest.mark.parametrize("mode", ["single", "triptych"])
def test_non_gallery_views_still_report_one_chart(tmp_path: Path, mode: str) -> None:
    """前端只认 charts 数组：单视图/三联图也得给一条，不能用 views 字符串反推张数。"""
    x, y, z = _sample()
    info = plot_3d.generate_smooth_3d_surface(x, y, z, tmp_path / f"{mode}.png",
                                              grid_resolution=28, views=mode)
    assert len(info["charts"]) == 1
    assert info["charts"][0]["url"] == info["image_url"]
    assert info["panels"] == (3 if mode == "triptych" else 1)


def test_pv_gallery_three_windows_and_same_numbers(monkeypatch: pytest.MonkeyPatch,
                                                   tmp_path: Path) -> None:
    """组图在 pyvista 侧同样是三张：三次全幅独立窗口，且数值段与 matplotlib 一字不差。"""
    x, y, z = _sample()
    monkeypatch.setattr(plot_3d, "_HAVE_PV", True)
    monkeypatch.setattr(plot_3d, "_pv", _fake_pyvista())
    monkeypatch.setattr(plot_3d, "_pv_probe", None)
    info = plot_3d.generate_smooth_3d_surface_pyvista(
        x, y, z, tmp_path / "pg.png", grid_resolution=30, views="gallery")

    assert [c["kind"] for c in info["charts"]] == ["smooth", "contour", "wireframe"]
    assert all((tmp_path / c["file_name"]).is_file() for c in info["charts"])
    # 窗口探测也会开一个 Plotter，它不 add_mesh，所以只统计真正画图的那三个
    plotters = [p for p in plot_3d._pv._plotter_cls.live
                if any(c[0] == "add_mesh" for c in p.calls)]
    assert len(plotters) == 3 and all(p.closed for p in plotters), \
        "三张图三个窗口，画完必须各自关掉，否则连续请求必 OOM"
    assert all(p.shape is None and p.subplots == [] for p in plotters), \
        "组图是三次独立全幅渲染，不是把三联图切成三块"
    meshes = [c[1] for p in plotters for c in p.calls if c[0] == "add_mesh"]
    assert any(m.get("smooth_shading") is True and m.get("show_edges") is False for m in meshes)
    assert any(m.get("style") == "wireframe" for m in meshes)
    assert any(m.get("render_lines_as_tubes") for m in meshes), "等高线那张必须真的画了等值线"
    bars = [c[1] for p in plotters for c in p.calls if c[0] == "bar"]
    assert len(bars) == 3 and sum(1 for b in bars if b.get("unique_bar")) == 2, \
        "每格都得有自己的色条，跨窗口共享等于后两格没有量程参照"

    ref = plot_3d.generate_smooth_3d_surface(x, y, z, tmp_path / "mg.png",
                                             grid_resolution=30, views="gallery")
    for key in ("grid_shape", "method_used", "method_bands", "points_used", "dropped_points",
                "extrapolated_cells", "diagnostics", "holdout", "provenance"):
        assert info[key] == ref[key], f"换引擎就换数值：{key}"
    assert [c["kind"] for c in ref["charts"]] == [c["kind"] for c in info["charts"]]


def test_drop_outputs_clears_gallery_siblings_only_for_itself(tmp_path: Path) -> None:
    """清理必须连组图的兄弟文件一起删，但绝不能顺手删掉别人家的图。"""
    names = ["a.png", "a-2-contour.png", "a-3-wireframe.png", "a.svg",
             "a-2-contour.svg", "b.png", "b-2-contour.png"]
    for n in names:
        (tmp_path / n).write_bytes(b"x" * 4096)
    plot_3d._drop_outputs(tmp_path / "a.png")
    assert {p.name for p in tmp_path.iterdir()} == {"b.png", "b-2-contour.png"}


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


def test_font_gate_fixes_minus_and_vector_fonttype() -> None:
    """负号方块与 PDF 丢中文都是「画面看起来正常、导出后坏掉」，必须在 rcParams 层钉住。"""
    plot_3d._apply_fonts()
    assert plot_3d.plt.rcParams["axes.unicode_minus"] is False
    assert plot_3d.plt.rcParams["pdf.fonttype"] == 42
    assert plot_3d.plt.rcParams["ps.fonttype"] == 42
    fam = plot_3d.plt.rcParams["font.family"]
    assert set(np.atleast_1d(fam)) == {"sans-serif"}, fam
    sans = list(plot_3d.plt.rcParams["font.sans-serif"])
    assert sans and sans[-1] == "DejaVu Sans", "中文字体排在队首，西文兜底必须留在队尾"


def test_glyph_watch_collects_only_missing_glyph_warnings() -> None:
    """matplotlib 缺字形只 warn 不报错，图照样落盘：这类告警必须被接住而不是冲进日志。"""
    with plot_3d._glyph_watch() as found:
        warnings.warn("Glyph 8315 (\\N{SUPERSCRIPT MINUS}) missing from font(s) Microsoft YaHei.",
                      UserWarning, stacklevel=2)
        warnings.warn("Glyph 8315 (\\N{SUPERSCRIPT MINUS}) missing from font(s) Microsoft YaHei.",
                      UserWarning, stacklevel=2)
        warnings.warn("这条与字形无关，不该混进来", UserWarning, stacklevel=2)
    assert found == {8315: "Microsoft YaHei"}, "同一码位只记一次，无关告警一条不收"


def test_glyph_note_names_the_missing_characters() -> None:
    s = plot_3d._glyph_note({8315: "Microsoft YaHei", 0x2192: "Microsoft YaHei"})
    assert "方框" in s and "⁻" in s and "→" in s, s
    assert "Microsoft YaHei" in s, "得说清是哪个字体缺字，用户才知道要装什么"


def test_plain_render_note_has_no_glyph_complaint(tmp_path: Path) -> None:
    """正常中文标题不该被缺字说明污染：note 里冒出来就真的是丢字形了。"""
    x, y, z = _sample()
    info = plot_3d.generate_smooth_3d_surface(x, y, z, tmp_path / "glyph.png",
                                              grid_resolution=28, title="温度-浓度响应面")
    assert "方框绘制" not in info["note"], info["note"]


def test_chain_for_respects_user_method_and_rbf_slot() -> None:
    assert plot_3d._chain_for("cubic") == ["cubic", "rbf", "linear", "nearest"]
    assert plot_3d._chain_for("linear")[0] == "linear"
    assert "rbf" in plot_3d._chain_for("linear"), "rbf 是服务端自动档，用户没选它也该补洞"
    assert set(plot_3d._chain_for("nearest")) == set(plot_3d._CHAIN)
    # 但 nearest 一旦把格子铺满，链条就地停下——不能拿"还有后备档"当借口重画用户要的方法
    xs = np.array([0.0, 1.0, 2.0, 0.0])
    ys = np.array([0.0, 0.0, 1.0, 1.0])
    Xg, Yg = plot_3d._grid(20, xs, ys)
    _Z, _u, filled, _n, bands, _p, _d = plot_3d._interpolate(
        xs, ys, np.array([0.0, 1.0, 2.0, 3.0]), Xg, Yg, "nearest", plot_3d.MAX_POINTS)
    assert list(bands) == ["nearest"] and filled == 0


def test_status_exposes_chain_and_versions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plot_3d, "_cfg", {**plot_3d._cfg, "engine": "matplotlib",
                                          "engine_effective": "matplotlib"})
    st = plot_3d.status()
    assert st["methods"] == list(plot_3d._METHODS)
    assert st["fill_chain"] == list(plot_3d._CHAIN)
    assert st["rbf"] in ("auto", "off")
    assert st["qhull_options"] == plot_3d._QHULL_OPTS
    assert st["rbf_kernel"] == plot_3d._RBF_KERNEL
    assert st["holdout_seed"] == plot_3d._HOLDOUT_SEED
    assert st["versions"].get("scipy") == plot_3d.scipy.__version__


def test_configure_rejects_unknown_rbf_value(monkeypatch: pytest.MonkeyPatch) -> None:
    """配错环境变量不许静默关掉 RBF，要按 auto 跑并在 engine_note 里留痕。"""
    from app.config import Settings

    monkeypatch.setattr(plot_3d, "_cfg", dict(plot_3d._cfg))   # configure 改全局，跑完还原
    plot_3d.configure(Settings(surface3d_engine="matplotlib", surface3d_rbf="yes-please"))
    assert plot_3d._cfg["rbf"] == "auto"
    assert "SURFACE3D_RBF" in plot_3d._cfg["engine_note"], plot_3d._cfg["engine_note"]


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


def test_docs_stay_in_sync_with_the_chain() -> None:
    """文档是新链路的唯一解释面：开关写了没文档、openapi 写坏了，都等于没交付。

    api.yaml 是纯手写的，之前就在 flow mapping 里塞了 `[0,1]` 直接把整份契约解析弄崩而没人发现，
    所以这里必须真解析一次，而不是 grep 个字符串就算过。
    """
    root = Path(plot_3d.__file__).resolve().parents[2]
    interp = root / "docs" / "INTERPOLATION.md"
    assert interp.exists(), "插值链的口径文档缺失"
    text = interp.read_text(encoding="utf-8")
    for kw in ("共线", "扰动", "凸包", "留出", "thin_plate_spline", "unicode_minus"):
        assert kw in text, f"docs/INTERPOLATION.md 少了 {kw} 的说明"

    runbook = (root / "docs" / "RUNBOOK.md").read_text(encoding="utf-8")
    assert "SURFACE3D_RBF" in runbook, "回滚开关没写进 RUNBOOK"

    yaml = pytest.importorskip("yaml")
    spec = yaml.safe_load((root / "docs" / "api.yaml").read_text(encoding="utf-8"))
    surface = spec["paths"]["/health"]["get"]["responses"]["200"]["content"]["application/json"][
        "schema"]["properties"]["config"]["properties"]["surface3d"]["properties"]
    for key in ("methods", "fill_chain", "rbf", "rbf_kernel", "rbf_max_points",
                "qhull_options", "holdout_seed", "versions"):
        assert key in surface, f"/health.surface3d 契约少了 {key}"
    body = json.dumps(spec["paths"]["/api/generate-3d-surface"]["post"], ensure_ascii=False)
    for key in ("diagnostics", "holdout", "provenance"):
        assert key in body, f"同步接口契约少了 {key}"
    assert "NaN" not in body and "Infinity" not in body


