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
    def __init__(self, X, Y, Z) -> None:                # noqa: N803 - 与 pyvista 形参名一致
        self._z = np.asarray(Z, dtype=np.float64)
        self.bounds = (float(np.min(X)), float(np.max(X)),
                       float(np.min(Y)), float(np.max(Y)),
                       float(np.min(self._z)), float(np.max(self._z)))
        self.arrays: dict[str, np.ndarray] = {}

    def __setitem__(self, key: str, value) -> None:
        self.arrays[key] = value


def _mk_plotter(payload: bytes, *, boom: bool = False, empty: bool = False):
    """造一个够用的假 Plotter：记录离屏参数与调用，截图时按 payload 落盘。"""

    class _P:
        live: list["_P"] = []

        def __init__(self, off_screen=False, window_size=None) -> None:
            assert off_screen is True, "后端必须显式要求离屏，否则容器里会弹窗崩掉"
            self.off_screen = off_screen
            self.window_size = window_size
            self.calls: list[tuple[str, object]] = []
            self.closed = False
            self.camera_position = None
            _P.live.append(self)

        def add_mesh(self, mesh, **kw) -> None:
            self.calls.append(("add_mesh", kw))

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
