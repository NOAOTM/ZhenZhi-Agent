"""科研绘图（kind=chat、module=figure）在无附件时的公式通路。

这条链路原本被一句「请先上传含 X/Y/Z 三列的 CSV」硬挡住：用户明明给的是
「用 np.linspace 生成 20-1200K 算爱因斯坦 Cv 再画折线图」这种可计算的需求，
数据根本不需要表格。这里钉住四件事：

- 路由放行：没附件但描述里有可计算的模型 → 动作保持 plot_data / plot_surface_3d，
  并且**绝不出现「请先上传」**；只有既没表又没模型时才降级，且要说清两条补救路；
- 数据接口：沙箱结果必须摊成 `plot_3d.Surface3DRequest` 能直接吃的等长 X/Y/Z 三列，
  曲线侧则摊成 (横轴名, 横轴取值, 系列列表)——两个入口共用同一份口径；
- 异常处理：沙箱自身的故障也收成中文 `FormulaError`，并把 Python 原生报错原文带到前端，
  不留一条没有原因的失败；
- 真跑一次：最后一条用真实子进程 + numpy 算出网格，证明这条链不是靠假数据串起来的。
"""
from __future__ import annotations

import asyncio
import math
from pathlib import Path
from typing import Any

import pytest

from app import formula_executor as fx
from app import jobs as jobs_mod
from app import storage


T_GRID = [20.0 + 40.0 * i for i in range(10)]
CV = [3 * 8.314 * (300.0 / t) ** 2 * math.exp(300.0 / t) / (math.expm1(300.0 / t)) ** 2
      for t in T_GRID]


def _curve_payload() -> dict[str, Any]:
    """worker 真会回的形状（这里手写是为了让「曲线」这条分支不依赖 numpy 在场）。"""
    return {"ok": True,
            "vars": [{"name": "T", "kind": "vector", "shape": [len(T_GRID)],
                      "values": T_GRID, "points": len(T_GRID), "stride": 1,
                      "non_finite": 0, "sampled": False, "exact": True},
                     {"name": "Cv", "kind": "vector", "shape": [len(CV)],
                      "values": CV, "points": len(CV), "stride": 1,
                      "non_finite": 0, "sampled": False, "exact": True}],
            "constants": [{"name": "theta_E", "value": 300.0}], "skipped": [],
            "limits": {"applied": [], "note": "本平台没有 resource 模块"}}


def _grid_payload() -> dict[str, Any]:
    """T 与 θ 两条自变量 + 一张 4×4 的 Cv 网格 = 一张曲面。"""
    xs = [100.0, 400.0, 700.0, 1000.0]
    ys = [150.0, 250.0, 350.0, 450.0]
    matrix = [[round(28.0 + i * 3.5 + j * 1.7, 4) for j in ys] for i in xs]
    return {"ok": True,
            "vars": [{"name": "T", "kind": "vector", "shape": [4], "values": xs,
                      "points": 4, "stride": 1, "non_finite": 0, "exact": True},
                     {"name": "theta", "kind": "vector", "shape": [4], "values": ys,
                      "points": 4, "stride": 1, "non_finite": 0, "exact": True},
                     {"name": "Cv", "kind": "matrix", "shape": [4, 4], "matrix": matrix,
                      "points": 16, "stride": [1, 1], "exact": True}],
            "constants": [], "skipped": [],
            "limits": {"applied": ["RLIMIT_CPU"], "note": ""},
            "axis_pref": ["T", "theta"], "surface_avoid": []}


class _Svc:
    """只回一份预先准备好的意图 JSON：本模块测的是后端的路由与桥接，不是模型听话与否。"""

    def __init__(self, data: dict[str, Any] | None = None) -> None:
        self.data = data or {}

    async def chat(self, task: str, messages: list[dict], **kw: Any) -> dict[str, Any]:
        return {"content": "", "data": self.data, "model": "stub", "status": "ok"}


@pytest.fixture
def job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    from app import db
    db.init_db(str(tmp_path / "f.db"))
    storage.init(tmp_path / "data")
    monkeypatch.setattr(storage, "_root", tmp_path / "data", raising=False)
    uid = db.create_user("alice", "ha")["id"]
    return db.create_job("chat", {"module": "figure", "message": "画一下"}, uid)


def _events(jid: str) -> list[dict]:
    from app import db
    return [e for e in db.job_events_from(jid, 0) if isinstance(e, dict)]


def _notices(jid: str) -> list[str]:
    return [str(e.get("message", "")) for e in _events(jid) if e.get("type") == "notice"]


def _artifacts(jid: str) -> list[dict]:
    return [e for e in _events(jid) if e.get("type") == "artifact"]


def _steps(jid: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for e in _events(jid):
        if e.get("type") == "step":
            out[e["stepId"]] = e.get("status") or ""
    return out


EINSTEIN_MSG = ("请执行 Python 代码生成数据：使用 numpy 的 linspace 生成 20-1200K 的温度，"
                "用爱因斯坦公式算出 Cv，然后用这些算出来的数组画折线图。")


# ---------------------------------------------------------------- 路由放行


def test_formula_words_recognise_a_computable_request() -> None:
    assert jobs_mod._wants_formula(EINSTEIN_MSG)
    assert not jobs_mod._wants_formula("帮我把这张图的配色改得像 Nature 一点")


def test_keyword_action_no_longer_needs_an_attachment(tmp_path: Path) -> None:
    """mock 模式与小模型全靠关键词兜底：无附件 + 可计算描述也必须判成出图，而不是 advise。"""
    assert jobs_mod._keyword_action(EINSTEIN_MSG, False) == "plot_data"
    assert jobs_mod._keyword_action("用爱因斯坦模型算 Cv(T,θ) 画 3D 曲面", False) == "plot_surface_3d"
    # 没有附件也没有模型描述时，仍然不该硬出图
    assert jobs_mod._keyword_action("把结果画成折线图", False) == "advise"


def test_intent_keeps_plot_action_and_marks_formula_source(job: str) -> None:
    """用户报的那条链路：模型判成 plot_surface_3d、没附件 —— 动作必须保住。"""
    tr = jobs_mod.StepTracker(job, "figure")
    intent = asyncio.run(jobs_mod._figure_intent(
        job, _Svc({"action": "plot_surface_3d", "caption": "爱因斯坦固体 Cv 曲面"}),
        EINSTEIN_MSG, False, tr))
    assert intent["action"] == "plot_surface_3d"
    assert intent["source"] == "formula"
    flat = "｜".join(_notices(job))
    assert "请先上传" not in flat, "无附件绝不能再把用户推去上传一个他手上没有的文件"
    assert "公式沙箱" in flat


def test_intent_with_attachment_still_reads_the_table(job: str) -> None:
    tr = jobs_mod.StepTracker(job, "figure")
    intent = asyncio.run(jobs_mod._figure_intent(
        job, _Svc({"action": "plot_data"}), "把这表画成折线图", True, tr))
    assert intent["source"] == "csv"


def test_uncomputable_request_degrades_with_two_way_out(job: str) -> None:
    """确实两样都没有时可以降级，但要把「上传表格」与「写清公式」两条路都说明白。"""
    tr = jobs_mod.StepTracker(job, "figure")
    intent = asyncio.run(jobs_mod._figure_intent(
        job, _Svc({"action": "plot_data"}), "把结果画成折线图", False, tr))
    assert intent["action"] == "advise"
    flat = "｜".join(_notices(job))
    assert "上传" in flat and "公式" in flat


# ---------------------------------------------------------------- 数据接口


def test_surface_points_is_the_shape_plot_3d_wants() -> None:
    """三列必须等长、按 (i,j) 成对，轴名取模型自己的变量名——这就是「无缝对接」。"""
    sel = fx.pick_series(_grid_payload())
    surf = sel["surface"]
    assert surf, "两条一维网格 + 形状对得上的二维结果就该被认出曲面"
    pts = fx.surface_points(surf)
    assert pts["count"] == 16
    assert len(pts["x"]) == len(pts["y"]) == len(pts["z"]) == 16
    assert pts["labels"] == {"x": "T", "y": "theta", "z": "Cv"}
    assert pts["x"][1] == 100.0 and pts["y"][1] == 250.0   # 行优先：i=0, j=1
    assert pts["note"] == ""


def test_surface_points_drops_non_finite_without_inventing_cells() -> None:
    payload = _grid_payload()
    payload["vars"][2]["matrix"][1][2] = None            # 一个 NaN 格
    payload["vars"][2]["matrix"][3][3] = float("nan")
    pts = fx.surface_points(fx.pick_series(payload)["surface"])
    assert pts["count"] == 14
    assert pts["non_finite"] == 2
    assert "剔除 inf/nan 点 2 个" in pts["note"]
    assert all(isinstance(v, float) and math.isfinite(v) for v in pts["z"])


def test_surface_points_respects_the_render_limit() -> None:
    pts = fx.surface_points(fx.pick_series(_grid_payload())["surface"], limit=6)
    assert pts["count"] == 6 and pts["truncated"]
    assert "上限" in pts["note"]


def test_series_rows_falls_back_to_index_axis() -> None:
    sel = fx.pick_series(_curve_payload())
    x_name, xs, series = fx.series_rows(sel)
    assert x_name == "T" and len(xs) == 10 and [s["name"] for s in series] == ["Cv"]
    # 没有单调自变量时用序号当横轴，口径与公式通道一致
    lone = {"ok": True, "vars": [{"name": "y", "kind": "vector", "values": [3.0, 1.0, 2.0],
                                  "points": 3, "stride": 1, "non_finite": 0, "exact": True}],
            "constants": [], "limits": {}}
    n2, xs2, s2 = fx.series_rows(fx.pick_series(lone))
    assert (n2, xs2, [s["name"] for s in s2]) == ("序号", [0, 1, 2], ["y"])


def test_surface_request_from_formula_feeds_plot_3d_entry(job: str, monkeypatch) -> None:
    """公式 → Surface3DRequest 这一段是任务书要求的「统一接口」，用假沙箱结果钉住形状。"""
    async def _code(jid, p, service, text, tr):
        return "import numpy as np\nT = np.linspace(100, 1000, 4)\n", "内置模型库：测试"

    async def _run(code, **kw):
        return _grid_payload()

    monkeypatch.setattr(jobs_mod, "_formula_code", _code)
    monkeypatch.setattr(fx, "execute_formula_code", _run)
    tr = jobs_mod.StepTracker(job, "surface3d")
    tr.start("load")
    req, note, cols = asyncio.run(jobs_mod._surface_request_from_formula(
        job, {"formula": "Cv(T, theta)"}, object(), tr))
    assert len(req.x) == len(req.y) == len(req.z) == 16
    assert (req.xlabel, req.ylabel, req.zlabel) == ("T", "theta", "Cv")
    assert cols["z"] == "Cv" and "公式沙箱" in note


def test_surface_request_from_formula_refuses_a_one_variable_model(job: str, monkeypatch) -> None:
    async def _code(jid, p, service, text, tr):
        return "import numpy as np\nT = np.linspace(20, 1200, 4)\nCv = T * 0.01\n", "测试"

    async def _run(code, **kw):
        return _curve_payload()

    monkeypatch.setattr(jobs_mod, "_formula_code", _code)
    monkeypatch.setattr(fx, "execute_formula_code", _run)
    tr = jobs_mod.StepTracker(job, "surface3d")
    tr.start("load")
    with pytest.raises(ValueError, match="只有一个自变量"):
        asyncio.run(jobs_mod._surface_request_from_formula(job, {"formula": "Cv(T)"}, object(), tr))


# ---------------------------------------------------------------- 聊天通道出图


def _wire_formula_sandbox(monkeypatch, payload: dict[str, Any] | None = None,
                          error: Exception | None = None) -> None:
    async def _code(jid, p, service, text, tr):
        return "import numpy as np\nT = np.linspace(20, 1200, 10)\nCv = T * 0.01\n", \
            "内置模型库：爱因斯坦固体热容"

    async def _run(code, **kw):
        if error is not None:
            raise error
        return payload if payload is not None else _curve_payload()

    monkeypatch.setattr(jobs_mod, "_formula_code", _code)
    monkeypatch.setattr(fx, "execute_formula_code", _run)


def test_figure_formula_draws_curve_and_emits_csv_without_a_file(job: str, monkeypatch) -> None:
    _wire_formula_sandbox(monkeypatch)
    tr = jobs_mod.StepTracker(job, "figure")
    md, note = asyncio.run(jobs_mod._figure_image(
        job, "u", {"action": "plot_data", "source": "formula", "caption": "Cv 随温度变化"},
        [], EINSTEIN_MSG, tr, service=object(), p={"module": "figure"}))
    assert "![Cv 随温度变化](/api/artifacts/" in md
    kinds = {a["kind"]: a["name"] for a in _artifacts(job)}
    assert kinds["png"] == "chart.png" and kinds["csv"] == "formula_data.csv"
    assert "公式沙箱" in note and "不是来自上传的表格" in note
    assert _steps(job)["image"] == "done"


def test_figure_formula_delivers_surface_when_grid_exists(job: str, monkeypatch) -> None:
    _wire_formula_sandbox(monkeypatch, _grid_payload())
    tr = jobs_mod.StepTracker(job, "figure")
    md, note = asyncio.run(jobs_mod._figure_image(
        job, "u", {"action": "plot_surface_3d", "source": "formula"}, [],
        "用爱因斯坦模型算 Cv(T,θ) 画 3D 曲面", tr, service=object(), p={}))
    # 有网格 -> 走的是 plot_3d 渲染，产物名由渲染层给出（本机没有 pyvista 时是 matplotlib 组图）
    assert "![公式计算结果的 3D 曲面" in md and "保存到本地" not in md
    assert "/api/" in md and "3D" in md
    assert "3D 曲面" in note


def test_figure_formula_degrades_to_curve_for_a_single_variable(job: str, monkeypatch) -> None:
    """要 3D 但模型只有一个自变量：如实说明并给二维曲线，比硬失败或画个假曲面诚实。"""
    _wire_formula_sandbox(monkeypatch)
    tr = jobs_mod.StepTracker(job, "figure")
    md, note = asyncio.run(jobs_mod._figure_image(
        job, "u", {"action": "plot_surface_3d", "source": "formula"}, [],
        EINSTEIN_MSG, tr, service=object(), p={}))
    assert "chart.png" in md
    flat = "｜".join(_notices(job))
    assert "只有一个自变量" in flat and "请给出含两个自变量的模型" in flat


def test_sandbox_error_text_reaches_the_user(job: str, monkeypatch) -> None:
    """任务书第②条：Python 原生报错要出现在正文里，不能只剩「执行失败」。"""
    boom = fx.FormulaError("代码运行出错（第 3 行）：ZeroDivisionError: division by zero")
    _wire_formula_sandbox(monkeypatch, error=boom)
    tr = jobs_mod.StepTracker(job, "figure")
    md, note = asyncio.run(jobs_mod._figure_image(
        job, "u", {"action": "plot_data", "source": "formula"}, [], EINSTEIN_MSG, tr,
        service=object(), p={}))
    assert md == ""
    assert "ZeroDivisionError" in note and "division by zero" in note and "第 3 行" in note
    assert _steps(job)["image"] == "error"


def test_unexpected_sandbox_crash_is_still_readable(job: str, monkeypatch) -> None:
    """漏网异常（非 FormulaError）也要变成中文说明，绝不冒出去把回答打死。"""
    async def _code(jid, p, service, text, tr):
        raise RuntimeError("临时目录被杀软占了")

    monkeypatch.setattr(jobs_mod, "_formula_code", _code)
    tr = jobs_mod.StepTracker(job, "figure")
    md, note = asyncio.run(jobs_mod._figure_image(
        job, "u", {"action": "plot_data", "source": "formula"}, [], EINSTEIN_MSG, tr,
        service=object(), p={}))
    assert md == "" and "RuntimeError" in note and "杀软" in note
    assert _steps(job)["image"] == "error"


def test_sandbox_side_failure_does_not_blame_the_formula(job: str, monkeypatch) -> None:
    """reason=worker_error 是沙箱自己崩了（临时目录、numpy 装坏、被信号杀）。

    这时叫用户「检查变量名与数组形状」是把锅甩错地方——三类通道的措辞由
    `_formula_failure_note` 一处决定，这里钉住两条分支。
    """
    _wire_formula_sandbox(monkeypatch, {"ok": False, "reason": "worker_error",
                                        "error": "沙箱自身出错：PermissionError: 目录被占用"})
    tr = jobs_mod.StepTracker(job, "figure")
    note = asyncio.run(jobs_mod._figure_image(
        job, "u", {"action": "plot_data", "source": "formula"}, [], EINSTEIN_MSG, tr,
        service=object(), p={}))[1]
    assert "PermissionError" in note and "服务端沙箱自身" in note
    assert "自变量范围" not in note                      # 不该让用户改公式
    assert jobs_mod._formula_failure_note(
        {"ok": False, "reason": "runtime", "error": "代码运行出错（第 2 行）：TypeError: x"}
    ).count("上传数值表") == 1
    assert jobs_mod._SANDBOX_SIDE_REASONS == ("worker_error", "no_numpy", "killed", "crash")


def test_missing_service_degrades_instead_of_raising(job: str) -> None:
    tr = jobs_mod.StepTracker(job, "figure")
    md, note = asyncio.run(jobs_mod._figure_image(
        job, "u", {"action": "plot_data", "source": "formula"}, [], EINSTEIN_MSG, tr,
        service=None, p={}))
    assert md == "" and "模型服务未就绪" in note


# ---------------------------------------------------------------- 沙箱自身故障


def test_sandbox_internal_fault_becomes_a_formula_error(monkeypatch) -> None:
    def _boom(code, **kw):
        raise PermissionError("TempDir 被占用")

    monkeypatch.setattr(fx, "_run_sandbox", _boom)
    with pytest.raises(fx.FormulaError) as got:
        fx.run_sandbox("x = 1")
    assert "公式执行失败" in str(got.value)
    assert "PermissionError" in str(got.value) and "TempDir 被占用" in str(got.value)
    assert fx.status()["last"]["reason"].startswith("executor_error:")


def test_async_entry_wraps_any_thread_failure(monkeypatch) -> None:
    def _boom(code, **kw):
        raise MemoryError("起不来线程")

    monkeypatch.setattr(fx, "_run_sandbox", _boom)
    with pytest.raises(fx.FormulaError, match="公式执行失败"):
        asyncio.run(fx.execute_formula_code("x = 1"))


def test_real_sandbox_feeds_the_3d_entry_point(job: str) -> None:
    """真跑一次子进程（numpy 参与计算，非 Mock）：代码 → 网格 → Surface3DRequest 参数。"""
    code = """import numpy as np

T = np.linspace(100.0, 1200.0, 12)
theta = np.array([150.0, 250.0, 350.0, 450.0])
Tm, thm = np.meshgrid(T, theta, indexing="ij")
R = 8.314
_u = thm / Tm
Cv = np.where(_u > 800, 0.0, 3 * R * _u ** 2 * np.exp(_u) / (np.exp(_u) - 1) ** 2)
"""
    res = fx.run_sandbox(code)
    assert res.get("ok"), res
    sel = fx.pick_series(res)
    assert sel["surface"], "meshgrid + 一维自变量的代码就该被认出曲面"
    pts = fx.surface_points(sel["surface"])
    assert pts["count"] == 48 and len(set(pts["z"])) > 1
    assert pts["labels"]["z"] == "Cv"
    assert all(math.isfinite(v) for v in pts["z"])
    # 轴名取自 linspace 的那两个变量，而不是被网格骗去拿坐标矩阵当数据
    assert {pts["labels"]["x"], pts["labels"]["y"]} == {"T", "theta"}


def test_surface3d_formula_renders_a_real_png(job: str, monkeypatch) -> None:
    """整条 3D 通路不搭任何假渲染：真子进程算网格 → 真 plot_3d 出图 → 磁盘上真有 PNG。

    用户报的就是这条：模型判对了 plot_surface_3d，却被一句「请先上传 CSV」挡回来。
    这里只替掉「模型写码」这一步（本机没有真 Ollama），其余全部是真的。
    """
    code = """import numpy as np

T = np.linspace(100.0, 1200.0, 14)
theta = np.linspace(150.0, 450.0, 10)
Tm, thm = np.meshgrid(T, theta, indexing="ij")
R = 8.314
_u = thm / Tm
Cv = np.where(_u > 800, 0.0, 3 * R * _u ** 2 * np.exp(_u) / (np.exp(_u) - 1) ** 2)
"""

    async def _code(jid, p, service, text, tr):
        return code, "真模型冒烟（替掉模型写码这一步）"

    monkeypatch.setattr(jobs_mod, "_formula_code", _code)
    asyncio.run(jobs_mod.run_surface3d(job, {"formula": "Cv(T, theta)"}, object()))
    arts = {a["name"]: a for a in _artifacts(job)}
    png = [n for n, a in arts.items() if a["kind"] == "png"]
    assert png, arts
    for n in png:
        url = str(arts[n].get("url") or "")
        # 曲面图走 /api/images/（渲染队列共用生图那套落盘），不是任务的 artifacts 目录
        path = storage.image_path(url.rsplit("/", 1)[-1]) if url.startswith("/api/images/") \
            else storage.artifact_path(job, n)
        assert path.is_file() and path.stat().st_size > 3000, (n, str(path))
        assert path.read_bytes()[:4] == b"\x89PNG"
    assert _steps(job)["load"] == "done" and _steps(job)["render3d"] == "done"


def test_surface3d_channel_accepts_formula_without_file(job: str, monkeypatch) -> None:
    """kind=surface3d 也一样放行：payload 只有 formula 时不再回「请先上传数据文件」。"""
    _wire_formula_sandbox(monkeypatch, _grid_payload())
    seen: dict[str, Any] = {}

    async def _render(uid, req):
        seen["req"] = req
        return {"image_url": "/api/artifacts/x/s.png", "charts": [], "exports": {},
                "export_errors": [], "method_used": "cubic", "engine_used": "matplotlib",
                "grid_shape": (10, 10), "points_used": len(req.z), "panels": 1,
                "extrapolated_cells": 0, "diagnostics": {}, "holdout": {},
                "provenance": {}, "note": "", "elapsed_seconds": 0.4, "views": "single"}

    monkeypatch.setattr(jobs_mod.plot_3d, "render_surface", _render)
    monkeypatch.setattr(jobs_mod.plot_3d, "chart_rows",
                        lambda info: [{"file_name": "surface.png", "url": "/api/a/surface.png",
                                       "title": "平滑曲面"}])
    asyncio.run(jobs_mod.run_surface3d(job, {"formula": "Cv(T, theta)"}, object()))
    req = seen["req"]
    assert len(req.x) == len(req.y) == len(req.z) == 16
    assert (req.xlabel, req.ylabel, req.zlabel) == ("T", "theta", "Cv")
    assert _steps(job)["load"] == "done" and _steps(job)["render3d"] == "done"
    assert any(a["kind"] == "png" for a in _artifacts(job))


def test_surface3d_sandbox_failure_lands_on_the_load_step(job: str, monkeypatch) -> None:
    """3D 通道原先只接 SurfaceError：沙箱失败会一路冒到调度层，用户看到一条没原因的失败。

    现在 FormulaError/ValueError 都在 load 节点落住，任务里留下的是能照做的中文。
    """
    async def _boom(code, **kw):
        return {"ok": False, "reason": "worker_error",
                "error": "沙箱自身出错：PermissionError: 临时目录被占用"}

    async def _code(jid, p, service, text, tr):
        return "import numpy as np\nT = np.linspace(1, 4, 4)\n", "测试"

    monkeypatch.setattr(jobs_mod, "_formula_code", _code)
    monkeypatch.setattr(fx, "execute_formula_code", _boom)
    with pytest.raises(ValueError) as got:
        asyncio.run(jobs_mod.run_surface3d(job, {"formula": "Cv(T, theta)"}, object()))
    assert "服务端沙箱自身" in str(got.value) and "PermissionError" in str(got.value)
    assert _steps(job)["load"] == "error"
