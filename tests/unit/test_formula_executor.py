"""「公式/物理模型 → 数据 → 绘图」全链路的契约。

这条链路和读表画图有本质区别：服务器上真的会执行一段代码，所以测试钉的是安全边界，
而不只是产物形状。逐条对应真实风险：

- 闸门在执行之前：`guard()` 只放行 numpy/math 的向量化写法，逃逸写法（`__class__`、
  `open`、`import os`、`eval`）必须在父进程就被中文拒绝，而不是等子进程报错；
- 真的算得出数：沙箱跑的是 numpy，不是 Mock——同一种子必须给出同一组点（交付红线 R1）；
- 认得出横轴：只看单调性会把能斯特方程的电势当自变量，代码里被 linspace 扫出来的才算；
- 命不中就不编：模型不可用时用内置教科书模型库，库也命不中要用户补公式，绝不返回编的数；
- 交付三件套：chart.png + formula_data.csv + local_plot_script.py，脚本内联同一段公式，
  用户本机不需要任何数据文件；
- 任何一步失败都只是少一个产物或一句提示，不许把已经画好的图或整个任务打死（不打 500）。
"""
from __future__ import annotations

import asyncio
import csv
import re
import time
from pathlib import Path
from typing import Any

import pytest

from app import formula_executor as fx
from app import local_plot, storage

EINSTEIN = """import numpy as np

T = np.linspace(20.0, 1200.0, 100)
theta_E = 300.0
R = 8.314
U_theory = 3 * R * (theta_E / 2 + theta_E / (np.exp(theta_E / T) - 1))
U_exp = U_theory * (1 + np.random.normal(0, 0.03, len(T)))
"""


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    prev = (storage._root, storage._images_root, storage._reports_root)
    root = tmp_path / "data"
    storage.init(root)
    monkeypatch.setattr(storage, "_root", root, raising=False)
    yield root
    storage._root, storage._images_root, storage._reports_root = prev


def _events(jid: str) -> list[dict]:
    from app import db
    return [e["data"] if isinstance(e.get("data"), dict) else e
            for e in db.job_events_from(jid, 0)]


def _artifacts(jid: str) -> list[dict]:
    return [e for e in _events(jid) if e.get("type") == "artifact"]


def _notices(jid: str) -> list[str]:
    return [str(e.get("message", "")) for e in _events(jid) if e.get("type") == "notice"]


def _ok_terminal(jid: str) -> bool:
    return any(e.get("type") == "done" and e.get("status") == "ok" for e in _events(jid))


def _done(jid: str) -> dict:
    return next(e for e in _events(jid) if e.get("type") == "done")


# ---------------------------------------------------------------- 安全闸门


def test_guard_accepts_vectorised_numpy() -> None:
    assert fx.guard(EINSTEIN) == EINSTEIN.strip()


@pytest.mark.parametrize("bad,why", [
    ("import os\nx = os.getcwd()", "只放行 numpy/math"),
    ("import subprocess as s\nx = 1", "起进程"),
    ("from os import path\nx = 1", "from 也要管"),
    ("x = ().__class__.__bases__", "对象反查链"),
    ("x = eval('1+1')", "eval"),
    ("x = open('/etc/passwd').read()", "读文件"),
    ("x = np.__loader__", "dunder 属性"),
    ("x = np.testing", "numpy 的测试/工具子模块"),
    ("def f():\n    return 1\nx = f()", "定义函数不是向量化写法"),
    ("class A:\n    pass\nx = 1", "定义类"),
    ("with open('a') as f:\n    x = 1", "with 语句"),
    ("x = __import__('os')", "绕过 import 关键字"),
])
def test_guard_refuses_escapes_in_chinese(bad: str, why: str) -> None:
    """每条逃逸写法都要在「执行之前」被拒，并且报错是中文——这句话会直接展示给用户。"""
    with pytest.raises(fx.FormulaError) as got:
        fx.guard(bad)
    msg = str(got.value)
    assert msg and any("\u4e00" <= c <= "\u9fff" for c in msg), (why, msg)


def test_guard_rejects_oversized_and_empty() -> None:
    for bad in ("", "   ", "x = 1" * 4000):
        with pytest.raises(fx.FormulaError):
            fx.guard(bad)


def test_extract_code_takes_every_python_fence() -> None:
    text = ("前言\n```python\nimport numpy as np\nT = np.linspace(0, 1, 5)\n```\n"
            "中间解释\n```python\nU = T ** 2\n```\n")
    code = fx.extract_code(text)
    assert "np.linspace" in code and "U = T ** 2" in code
    assert "前言" not in code and "```" not in code


def test_extract_code_refuses_prose_instead_of_guessing() -> None:
    """没有代码块时宁可报错要用户补公式，也不把一段中文说明当代码执行。"""
    for bad in ("请用爱因斯坦模型算一下", "这个实验的温度是 300K"):
        with pytest.raises(fx.FormulaError):
            fx.extract_code(bad)


# ---------------------------------------------------------------- 真执行


def test_sandbox_returns_real_arrays() -> None:
    res = fx.run_sandbox(EINSTEIN)
    assert res["ok"], res.get("error")
    names = {v["name"] for v in res["vars"]}
    assert {"T", "U_theory", "U_exp"} <= names, names
    t = next(v for v in res["vars"] if v["name"] == "T")
    assert len(t["values"]) == 100 and t["values"][0] == pytest.approx(20.0)
    # 内能随温度单调上升——不是随机数，也不是模型「回忆」出来的一组常数
    u = next(v for v in res["vars"] if v["name"] == "U_theory")["values"]
    assert all(b > a for a, b in zip(u, u[1:]))
    assert res["numpy"], "沙箱要如实报出用的 numpy 版本"


def test_same_seed_gives_the_same_noisy_curve() -> None:
    """固定种子是这条链路可复现的唯一保证：换一次运行不能给出另一条「实验数据」。"""
    a = fx.run_sandbox(EINSTEIN, seed=12345)
    b = fx.run_sandbox(EINSTEIN, seed=12345)
    assert a["ok"] and b["ok"]
    for name in ("U_theory", "U_exp"):
        va = next(v for v in a["vars"] if v["name"] == name)["values"]
        vb = next(v for v in b["vars"] if v["name"] == name)["values"]
        assert va == vb, name


def test_different_seed_changes_only_the_noise() -> None:
    a = fx.run_sandbox(EINSTEIN, seed=1)
    b = fx.run_sandbox(EINSTEIN, seed=2)
    va = next(v for v in a["vars"] if v["name"] == "U_theory")["values"]
    vb = next(v for v in b["vars"] if v["name"] == "U_theory")["values"]
    na = next(v for v in a["vars"] if v["name"] == "U_exp")["values"]
    nb = next(v for v in b["vars"] if v["name"] == "U_exp")["values"]
    assert va == vb and na != nb


def test_runaway_loop_is_killed_by_the_wall_clock() -> None:
    """死循环必须被超时带走，而不是把 worker 拖住——这是 Windows 上唯一真正生效的闸。"""
    t0 = time.monotonic()
    with pytest.raises(fx.FormulaError) as got:
        fx.run_sandbox("import numpy as np\nwhile True:\n    np.arange(3)\n", timeout=4.0)
    assert "秒" in str(got.value)
    assert time.monotonic() - t0 < 60


def test_sandbox_reports_broken_code_in_chinese_without_crashing() -> None:
    res = fx.run_sandbox("import numpy as np\nx = np.arange(3)\ny = undefined_name + x\n")
    assert not res["ok"] and res["error"]
    assert any("\u4e00" <= c <= "\u9fff" for c in res["error"])


def test_printing_an_array_does_not_break_the_sandbox() -> None:
    """numpy 2.x 首次格式化 ndarray 才懒加载排版模块，这一步会走沙箱的受限 `__import__`。

    旧版把带点号的名字一律拒了，于是模型「照提示 print 一下结果」就得到
    `RuntimeError: Unable to configure default ndarray.__str__`——同一句需求时而成功
    时而失败的现场就在这里。这条钉住：打印数组是安全动作，不许把它算成用户代码的错。
    """
    res = fx.run_sandbox("import numpy as np\nT = np.linspace(80.0, 400.0, 12)\n"
                         "Cv = 3 * 8.314 * np.exp(-T / 300.0)\nprint(T, Cv)\n")
    assert res["ok"], res.get("error")
    assert "ndarray" not in str(res.get("error") or "")
    assert [v["name"] for v in res["vars"]] == ["Cv", "T"]
    assert "80." in res["stdout"]


def test_numpy_internals_may_import_themselves_but_os_may_not() -> None:
    """白名单按**顶层包**收口：`numpy.*` 子模块是 numpy 自用，`os`/`scipy` 才是越界。

    此前 worker 还额外禁一切点号名，于是 numpy 自己的懒加载也被打断（见上一条测试）。
    父进程 `guard` 与子进程 `_safe_import` 现在口径一致：只认顶层包。
    """
    res = fx.run_sandbox("import numpy as np\nfrom numpy._core import arrayprint\n"
                         "x = np.arange(4)\nprint(arrayprint.array2string(x))\n")
    assert res["ok"], res.get("error")
    assert "[0 1 2 3]" in res["stdout"], res["stdout"][:120]
    with pytest.raises(fx.FormulaError):
        fx.guard("import numpy.linalg\n")     # 用户代码只能 import 顶层，numpy 自用不受此限
    for bad in ("import os\nprint(os.getcwd())\n",
                "from scipy import linalg\nprint(linalg)\n"):
        with pytest.raises(fx.FormulaError) as got:
            fx.run_sandbox(bad)
        assert "numpy / math" in str(got.value)


def test_runtime_error_points_at_the_users_line_not_the_workers() -> None:
    """行号取**栈里最深的 formula.py 帧**：最外层那帧是 worker 自己的 exec（第 176 行），
    拿它报给用户等于让模型去改一段并不存在的代码。"""
    res = fx.run_sandbox("import numpy as np\nT = np.linspace(20.0, 1200.0, 20)\n"
                         "theta = 300.0\nx = theta / T\ny = 1.0 / (theta - theta)\n")
    assert not res["ok"] and res["reason"] == "runtime"
    assert "第 5 行" in res["error"], res["error"]
    assert "ZeroDivisionError" in res["error"]


def test_disabled_sandbox_tells_the_user_to_upload_a_table(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fx, "_cfg", {**fx._cfg, "enabled": False})
    res = fx.run_sandbox(EINSTEIN)
    assert not res["ok"] and res["reason"] == "disabled" and "上传数据表" in res["error"]


def test_non_finite_points_are_flagged_not_hidden() -> None:
    """θ/T 在 T=0 处会炸出 inf：这些点必须被数出来并说明「按缺失断开」，不许悄悄补 0。"""
    res = fx.run_sandbox("import numpy as np\nT = np.linspace(0.0, 10.0, 11)\n"
                         "U = 1.0 / T\n")
    assert res["ok"], res.get("error")
    u = next(v for v in res["vars"] if v["name"] == "U")
    assert u["non_finite"] >= 1
    assert u["values"][0] is None


# ---------------------------------------------------------------- 变量 → 系列


def test_axis_prefers_the_swept_variable_over_a_monotonic_result() -> None:
    """能斯特方程里电势 E 也单调上升：只有「被 linspace 扫出来的那个」才是横轴。"""
    code = ("import numpy as np\n\nc = np.linspace(0.01, 2.0, 80)\n"
            "E = 0.771 + 0.0257 * np.log(c)\n")
    sel = fx.pick_series(fx.run_sandbox(code))
    assert sel["x"]["name"] == "c", sel["x"]
    assert [s["name"] for s in sel["series"]] == ["E"]


def test_ragged_series_are_dropped_with_a_note() -> None:
    res = fx.run_sandbox("import numpy as np\n\nT = np.linspace(1.0, 9.0, 9)\n"
                         "Y = T ** 2\nZ = np.arange(5, dtype=float)\n")
    sel = fx.pick_series(res)
    assert [s["name"] for s in sel["series"]] == ["Y"]
    assert "Z" in sel["note"] and "长度不一致" in sel["note"], sel["note"]


def test_meshgrid_becomes_a_surface_not_five_lines() -> None:
    code = ("import numpy as np\n\nB = np.linspace(0.1, 2.0, 6)\n"
            "T = np.linspace(1.0, 60.0, 6)\nBm, Tm = np.meshgrid(B, T, indexing='ij')\n"
            "Z = np.tanh(Bm / Tm)\n")
    sel = fx.pick_series(fx.run_sandbox(code))
    surf = sel["surface"]
    assert surf and surf["z"]["name"] == "Z"
    assert {surf["x"]["name"], surf["y"]["name"]} == {"B", "T"}


def test_constants_and_skipped_names_come_through() -> None:
    res = fx.run_sandbox("import numpy as np\n\nT = np.linspace(1.0, 4.0, 4)\n"
                         "theta_E = 300.0\nY = T * 2\n_hidden = T\ns = 'abc'\n")
    sel = fx.pick_series(res)
    assert any(c["name"] == "theta_E" for c in sel["constants"])
    assert "_hidden" not in {v["name"] for v in res["vars"]}


# ---------------------------------------------------------------- 降级路径


def test_fallback_hits_the_internal_energy_model() -> None:
    code, label = fx.fallback_code("请画出爱因斯坦固体内能随温度的变化趋势，特征温度300K")
    assert "内能" in label and "linspace" in code
    sel = fx.pick_series(fx.run_sandbox(code))
    assert sel["x"]["name"] == "T"
    assert {s["name"] for s in sel["series"]} == {"U_theory", "U_exp"}, \
        "内能与热容量级差三个数量级，不许画在同一根轴上"


def test_fallback_separates_heat_capacity_from_energy() -> None:
    _code, label = fx.fallback_code("算一下爱因斯坦晶格热容随温度的变化")
    assert label == "内置模型库：爱因斯坦固体热容", label


@pytest.mark.parametrize("text", [
    "爱因斯坦固体热容", "德拜温度下的热容", "单摆周期随摆长", "普朗克黑体辐射谱",
    "牛顿冷却曲线", "放射性衰变", "能斯特电极电势", "阿伦尼乌斯反应速率常数",
    "麦克斯韦速率分布", "玻尔兹曼分布占有数",
])
def test_every_built_in_model_actually_computes(text: str) -> None:
    """降级库不是摆设：每条都要过闸门、真跑出至少一条可画的曲线，否则宁可不命中。"""
    code, label = fx.fallback_code(text)
    assert code, f"{text} 没命中任何模型"
    sel = fx.pick_series(fx.run_sandbox(code))
    assert sel["series"] or sel["surface"], (label, sel)
    assert sel["x"] or sel["surface"], (label, sel)


def test_unknown_request_asks_for_the_formula_instead_of_inventing_data() -> None:
    code, label = fx.fallback_code("帮我画一下我们公司去年的销售情况")
    assert code == "" and label == "", "命不中就不该编——这是交付红线 R1"


# ---------------------------------------------------------------- 本机脚本


def _script(**kw: Any) -> str:
    args: dict[str, Any] = dict(code=EINSTEIN, title="爱因斯坦固体内能", x_name="T",
                                series=[{"name": "U_theory", "values": [0.0] * 100},
                                        {"name": "U_exp", "values": [0.0] * 100}],
                                constants=[{"name": "theta_E", "value": 300.0}],
                                seed=20260101, chart_type="line",
                                provenance="模型生成（本地模型）")
    args.update(kw)
    return local_plot.formula_script(**args)


def test_formula_script_inlines_the_same_formula_and_seed() -> None:
    src = _script()
    local_plot.assert_runnable(src)
    assert "U_theory = 3 * R * (theta_E / 2" in src, "公式没内联，用户拿到的是一段读不到数据的空壳"
    assert "np.random.seed(20260101)" in src
    assert "DATA_FILE" not in src, "公式模式没有数据文件，脚本里不许留读文件的分支"
    assert "pip install" in src and "import originpro" in src
    assert "formula_data.csv" in src and "formula_plot.png" in src


def test_formula_script_marks_the_experimental_series_as_points() -> None:
    """网页上画散点的那条，本机也必须画散点，否则同一份数据两处两张图。"""
    src = _script()
    assert "_is_experiment(name)" in src and '"exp"' in src


@pytest.mark.parametrize("bad", [
    "import os\nx = np.arange(4)",
    "x = ().__class__",
    "x = eval('1')",
    "def f():\n    return 1",
])
def test_formula_script_refuses_what_the_sandbox_refuses(bad: str) -> None:
    """闸门只有一处判据：沙箱不收的代码，模板生成器同样不能收进用户本机的脚本。"""
    with pytest.raises(ValueError):
        _script(code=bad)


def test_formula_script_rejects_names_that_are_not_identifiers() -> None:
    """非法自变量名退回点序号（脚本照样能跑），非法系列名必须当场拒——它会被拼进代码。"""
    src = _script(x_name="for")
    local_plot.assert_runnable(src)
    assert 'X_NAME = ""' in src and "序号" in src
    with pytest.raises(ValueError):
        _script(series=[{"name": "class", "values": [1.0]}])
    with pytest.raises(ValueError):
        _script(series=[])
    with pytest.raises(ValueError):
        _script(surface={"x": "a-b", "y": "T", "z": "Z"})


def test_formula_script_with_a_surface_draws_3d_and_keeps_1d_out_of_csv() -> None:
    code = ("import numpy as np\n\nB = np.linspace(0.1, 2.0, 6)\n"
            "T = np.linspace(1.0, 60.0, 6)\nBm, Tm = np.meshgrid(B, T, indexing='ij')\n"
            "Z = np.tanh(Bm / Tm)\n")
    sel = fx.pick_series(fx.run_sandbox(code))
    surf = sel["surface"]
    src = _script(code=code, x_name=surf["x"]["name"],
                  series=[{"name": s["name"], "values": s["values"]} for s in sel["series"]],
                  surface={"x": surf["x"]["name"], "y": surf["y"]["name"],
                           "z": surf["z"]["name"]}, constants=[])
    local_plot.assert_runnable(src)
    assert "def draw_surface()" in src and "plot_surface" in src
    assert "v.ndim == 1" in src, "二维矩阵摊进 DataFrame 会让脚本一跑就崩"


# ---------------------------------------------------------------- 任务链路


def _run_formula_job(store: Path, payload: dict) -> str:
    from app import db, jobs as jobs_mod
    uid = db.create_user("bob", "hb")["id"]
    jid = db.create_job("chart", payload, uid)
    asyncio.run(jobs_mod.run_chart(jid, payload, None))
    return jid


def test_chart_job_dispatches_on_formula(store: Path) -> None:
    """payload 里有 formula 就走公式链路，产物是三件套；老链路（file_id）不受影响。"""
    from app import db
    db.init_db(str(store / "keyan.db"))
    jid = _run_formula_job(store, {"formula": "爱因斯坦固体内能，特征温度300K"})
    kinds = {a["kind"]: a["name"] for a in _artifacts(jid)}
    assert kinds == {"png": "chart.png", "csv": "formula_data.csv",
                     "code": "local_plot_script.py"}, kinds
    body = storage.artifact_path(jid, "local_plot_script.py").read_text(encoding="utf-8")
    local_plot.assert_runnable(body)
    rows = list(csv.reader(storage.artifact_path(jid, "formula_data.csv")
                           .read_text(encoding="utf-8").splitlines()))
    assert rows[0] == ["T", "U_exp", "U_theory"], rows[0]
    assert len(rows) == 101 and _ok_terminal(jid)
    assert _done(jid)["formula"]["points"] == 100
    assert Path(storage.artifact_path(jid, "chart.png")).stat().st_size > 1000


def test_mock_model_degrades_to_the_library_with_a_notice(store: Path) -> None:
    """LLM 不可用/返回 mock 时不许打 500，也不许装作算过：来源与降级理由都要写在提示里。"""
    from app import db
    db.init_db(str(store / "keyan.db"))
    jid = _run_formula_job(store, {"formula": "请画出爱因斯坦固体内能随温度的变化趋势，特征温度300K"})
    assert _ok_terminal(jid)
    assert any("内置模型库" in m for m in _notices(jid)), _notices(jid)
    assert "内置库用的是教科书常数" in "".join(_notices(jid)), \
        "库兜底时必须说清常数不是用户给的那组，否则图就在冒充用户的参数"
    assert "内置模型库" in _done(jid)["formula"]["source"]


def test_status_snapshot_carries_the_notices(store: Path) -> None:
    """刷新页面后 caveat 还得在：notice 只活在 SSE 里 = 一刷新就没人知道图是兜底出来的。

    这条同时钉住「快照条数/长度有上限」——/status 是 2 秒一次的轮询，不该搬说明文。
    """
    from fastapi.testclient import TestClient

    from app import auth, db, jobs as jobs_mod, main
    db.init_db(str(store / "keyan.db"))
    uid = db.create_user("bob", "hb")["id"]
    db.create_session(auth.token_hash("tok-c"), uid, 600)
    payload = {"formula": "爱因斯坦固体热容，特征温度300K"}
    jid = db.create_job("chart", payload, uid)
    asyncio.run(jobs_mod.run_chart(jid, payload, None))
    db.set_job_status(jid, "done")
    main.app.state.llm = None
    st = TestClient(main.app).get(f"/api/jobs/{jid}/status",
                                  cookies={"keyan_session": "tok-c"}).json()
    got = st.get("notices") or []
    assert any("内置模型库" in m for m in got), got
    assert any("resource" in m for m in got), got
    assert len(got) <= 8 and all(len(m) <= 300 for m in got), [len(m) for m in got]


def test_unrecognisable_formula_fails_with_a_chinese_prompt(store: Path) -> None:
    from app import db, jobs as jobs_mod
    db.init_db(str(store / "keyan.db"))
    uid = db.create_user("bob", "hb")["id"]
    jid = db.create_job("chart", {"formula": "随便画点什么"}, uid)
    with pytest.raises(ValueError) as got:
        asyncio.run(jobs_mod.run_chart_formula(jid, {"formula": "随便画点什么"}, None,
                                               "随便画点什么"))
    assert "公式" in str(got.value)
    assert not _artifacts(jid), "没能算出数据就不该留下半张图"


def test_script_failure_keeps_the_chart_and_the_csv(store: Path,
                                                    monkeypatch: pytest.MonkeyPatch) -> None:
    from app import db, jobs as jobs_mod

    def boom(**kw: Any) -> str:                      # noqa: ARG001 - 模拟拼装当场失败
        raise ValueError("公式代码为空或过长，无法生成本机脚本")

    monkeypatch.setattr(local_plot, "formula_script", boom)
    db.init_db(str(store / "keyan.db"))
    uid = db.create_user("bob", "hb")["id"]
    jid = db.create_job("chart", {"formula": "爱因斯坦固体内能"}, uid)
    asyncio.run(jobs_mod.run_chart_formula(jid, {"formula": "爱因斯坦固体内能"}, None,
                                           "爱因斯坦固体内能"))
    kinds = [a["kind"] for a in _artifacts(jid)]
    assert "code" not in kinds and "png" in kinds and "csv" in kinds
    assert any("本地绘图脚本" in m for m in _notices(jid))
    assert _ok_terminal(jid)


def test_formula_bucket_has_its_own_budget_and_health_entry() -> None:
    """换档与 /health 必须同时看得见 chart-formula，否则排障时对着一句「预算不够」查不到出处。"""
    from app import config, jobs as jobs_mod
    st = config.Settings()
    assert jobs_mod.budget_kind("chart", {"formula": " 爱因斯坦固体内能 "}) == "chart-formula"
    assert jobs_mod.budget_kind("chart", {"file_id": "f1"}) == "chart"
    assert "chart-formula" in jobs_mod.SUB_BUCKETS
    # 公式档比普通读表档长：多了一次模型写码 + 一次子进程求解
    assert st.job_budget("chart-formula") > st.job_budget("chart")
    assert st.node_timeouts()["formula"] > 0


def test_health_reports_the_sandbox_from_the_same_numbers(store: Path) -> None:
    """/health 里必须有沙箱自述，而且数字要直接取自 executor。

    健康检查若手抄一份默认值，改 `.env` 后前端与排障的人会看到两个真相；
    `status()` 里的 `rlimit` 更是只能问运行时——Windows 上它是 false，
    这台机器只有墙钟在兜底，这一点必须看得见而不是藏在代码注释里。
    """
    from fastapi.testclient import TestClient

    from app import main

    class _Llm:
        async def health(self):
            return {"ok": True, "llm": {"adapter": "mock", "model": "mock", "ok": True}}

    main.app.state.llm = _Llm()
    cfg = TestClient(main.app).get("/health").json()["config"]["formula"]
    snap = fx.settings_snapshot()
    assert cfg["enabled"] == bool(snap["enabled"])
    assert cfg["timeout_seconds"] == float(snap["timeout"])
    assert cfg["max_points"] == int(snap["max_points"])
    assert cfg["noise_seed"] == int(snap["seed"])
    assert cfg["allowed_modules"] == list(fx.ALLOWED_MODULES)
    assert "last" in cfg and "python" in cfg


def test_health_never_runs_formula_code(store: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """健康检查是每分钟被探针打的接口：它一旦顺手跑代码，探测本身就成了执行入口。"""
    from fastapi.testclient import TestClient

    from app import main

    class _Llm:
        async def health(self):
            return {"ok": True, "llm": {"adapter": "mock", "model": "mock", "ok": True}}

    def boom(*a: object, **k: object) -> object:
        raise AssertionError("/health 里不许执行沙箱代码")

    monkeypatch.setattr(main.formula_executor, "run_sandbox", boom)
    monkeypatch.setattr(main.formula_executor, "execute_formula_code", boom)
    main.app.state.llm = _Llm()
    assert TestClient(main.app).get("/health").status_code == 200


def test_create_job_validates_the_formula_field(store: Path) -> None:
    from fastapi.testclient import TestClient

    from app import db, main
    db.init_db(str(store / "keyan.db"))
    uid = db.create_user("bob", "hb")["id"]
    import app.auth as auth
    db.create_session(auth.token_hash("tok-f"), uid, 600)
    # 不进 context manager 就没有 lifespan：create_job 只从 app.state 取 llm，手动补上
    main.app.state.llm = None
    client = TestClient(main.app)
    cookie = {"keyan_session": "tok-f"}
    r = client.post("/api/jobs", json={"kind": "chart", "payload": {"formula": 123}},
                    cookies=cookie)
    assert r.status_code == 422, r.text[:200]
    r2 = client.post("/api/jobs", json={"kind": "chart", "payload": {"formula": "x" * 2001}},
                     cookies=cookie)
    assert r2.status_code == 422
    r3 = client.post("/api/jobs", json={"kind": "chart", "payload": {"formula": "爱因斯坦内能"}},
                     cookies=cookie)
    assert r3.status_code == 200, r3.text[:200]


def test_worker_source_is_valid_python() -> None:
    """_WORKER 是塞进子进程的真代码：它自己语法不通，整条链路只会报「沙箱起不来」。"""
    compile(fx._WORKER, "worker.py", "exec")
    assert fx._WORKER.count("def main()") == 1


def test_guard_and_worker_share_the_same_allow_list() -> None:
    """闸门放行 numpy/math，子进程的 import 白名单也必须只有这两个——两处不一致就会出现
    「过得了检查、跑不起来」的代码。"""
    assert fx.ALLOWED_MODULES == ("numpy", "math")
    line = next(l for l in fx._WORKER.splitlines() if l.startswith("_IMPORT_ALLOWED"))
    assert sorted(re.findall(r'"([a-z_]+)"', line)) == sorted(fx.ALLOWED_MODULES), line


def test_meshgrid_intermediates_are_not_mistaken_for_the_result() -> None:
    """`Bm, Tm = np.meshgrid(...)` 与 Z 同形状：认错就会把坐标矩阵当数据渲染，物理全错。"""
    code = ("import numpy as np\n\nB = np.linspace(0.1, 2.0, 6)\n"
            "T = np.linspace(1.0, 60.0, 6)\nBm, Tm = np.meshgrid(B, T, indexing='ij')\n"
            "Z = np.tanh(Bm / Tm)\n")
    assert fx._meshgrid_names(code) == ["Bm", "Tm"]
    assert fx._linspace_names(code) == ["B", "T"]
