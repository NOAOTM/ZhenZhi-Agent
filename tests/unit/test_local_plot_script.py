"""「下载本机绘图脚本」的契约：服务端只生成、只语法检查，绝不吃掉已经画好的图。

任务书要的是——图片之外再给一段能在用户自己 Windows/Mac 上直接 `python` 跑的脚本。
这里钉住五条，每条都对应一个真实会翻车的地方：
- 列名、文件名、图型、聚合口径全部来自真实解析结果，模板里不许留占位符（留了用户一跑就 KeyError）；
- pip 说明、originpro 的 try/except、matplotlib/seaborn 备用出图，三段一块都不能少；
- 服务端只做 compile()：模块源码里不许出现 exec/eval/subprocess——那是「顺手在服务器上跑一下」的起点；
- chart / dataflow / surface3d 三条出图通道都把产物挂进 artifacts，下载路由取回的字节能编译；
- 脚本生成失败只降级成一句 notice，图片照常是成功终态。
"""
from __future__ import annotations

import asyncio
import csv
import inspect
from pathlib import Path
from typing import Any

import pytest

from app import local_plot, storage

SCRIPT = "local_plot_script.py"

# ---------------------------------------------------------------- 夹具


def _chart_src(**kw: Any) -> str:
    args: dict[str, Any] = dict(file_name="实验数据.xlsx", ext="xlsx",
                                x_field="温度", y_field="产率",
                                x_label="温度", y_label="产率",
                                chart_type="line", title="产率随温度变化",
                                rows_total=6, rows_used=6)
    args.update(kw)
    return local_plot.chart_script(**args)


def _surface_src(**kw: Any) -> str:
    args: dict[str, Any] = dict(method="cubic", grid=80, cmap="viridis",
                                title="温度-pH 产率曲面", x_label="X坐标", y_label="Y坐标",
                                z_label="Z高度", views="single", elev=28.0, azim=-60.0)
    args.update(kw)
    return local_plot.surface_script(**args)


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """把 storage 的根目录挪进 tmp_path，产物写盘与 /api/artifacts 读盘都用它。"""
    prev = (storage._root, storage._images_root, storage._reports_root)
    root = tmp_path / "data"
    storage.init(root)
    monkeypatch.setattr(storage, "_root", root, raising=False)
    yield root
    storage._root, storage._images_root, storage._reports_root = prev


def _upload(root: Path, head: list[str], rows: list[list[object]],
            name: str = "demo.csv") -> tuple[str, dict]:
    """造一个「已上传的表格 + 归属用户 + 会话」，形状与 /api/files 落盘后一致。

    返回 (uid, 文件记录)。会话固定用 tok-c，好让下载路由测试带上 cookie。
    """
    from app import auth, db
    db.init_db(str(root / "keyan.db"))
    uid = db.create_user("bob", "hb")["id"]
    db.create_session(auth.token_hash("tok-c"), uid, 600)
    path = root / "uploads" / "t" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(head)
        w.writerows(rows)
    return uid, db.add_file(name, path.stat().st_size, "csv", str(path), uid)


def _events(jid: str) -> list[dict]:
    from app import db
    return [e["data"] if isinstance(e.get("data"), dict) else e
            for e in db.job_events_from(jid, 0)]


def _artifacts(jid: str) -> list[dict]:
    return [e for e in _events(jid) if e.get("type") == "artifact"]


def _ok_terminal(jid: str) -> bool:
    """任务是否走到「成功收口」：状态位由外层 runner 写，单跑 runner 时看 done 事件。"""
    return any(e.get("type") == "done" and e.get("status") == "ok" for e in _events(jid))


def _script_body(jid: str) -> str:
    return storage.artifact_path(jid, SCRIPT).read_text(encoding="utf-8")


def _run(coro: Any) -> None:
    asyncio.run(coro)


# ---------------------------------------------------------------- 模板形状


def test_chart_script_names_the_real_columns_and_sections() -> None:
    """占位符留在脚本里等于交付一个必挂的文件——列名、文件名、依赖三处都要是真的。"""
    src = _chart_src()
    local_plot.assert_runnable(src)
    assert '"温度"' in src and '"产率"' in src, "真实列名没被替换进去，用户本机必 KeyError"
    assert "实验数据.xlsx" in src and "pd.read_excel" in src
    assert "pip install pandas matplotlib seaborn originpro" in src
    assert "import originpro" in src, "少了本地 Origin 通道"
    assert "import matplotlib" in src, "少了没有 Origin 也能出图的备用通道"
    assert "你的文件名" not in src and "PLACEHOLDER" not in src


@pytest.mark.parametrize("kind", ["line", "bar", "scatter", "pie"])
def test_every_chart_type_compiles(kind: str) -> None:
    local_plot.assert_runnable(_chart_src(chart_type=kind))


def test_unknown_chart_type_degrades_instead_of_raising() -> None:
    """前端图型名对不上时按折线图出，也不能生成一段跑不起来的代码。"""
    local_plot.assert_runnable(_chart_src(chart_type="radar"))


def test_paths_and_control_chars_in_a_file_name_are_refused() -> None:
    """文件名会进 read_excel：分隔符、`..`、控制字符一律当场拒，别指望转义兜住越权读文件。"""
    for bad in ("../../etc/passwd", "sub\\demo.csv", "a\nb.csv", "  "):
        with pytest.raises(ValueError):
            _chart_src(file_name=bad)


def test_ordinary_punctuation_in_a_file_name_still_generates() -> None:
    """真实文件名满是 & # % 空格：这些既不威胁语法也不构成路径，不该把功能整体关掉。"""
    for name in ("Q3&样本 报告.csv", "a#1(1).csv", "50%-产率.tsv"):
        src = _chart_src(file_name=name, ext=name.rsplit(".", 1)[-1])
        local_plot.assert_runnable(src)
        assert name in src


def test_odd_column_names_cannot_break_the_generated_source() -> None:
    """列名是用户数据：引号、反斜杠、换行都只该影响字面量转义和注释可读性，不许弄坏脚本本身。"""
    for col in ('温度"（℃）', "产率\n均值", "浓度\\mg/L", "a'b"):
        src = _chart_src(x_field=col, x_label=col, y_field=col)
        local_plot.assert_runnable(src)


def test_surface_script_with_a_file_reads_that_file() -> None:
    src = _surface_src(file_name="曲面数据.xlsx", ext="xlsx")
    local_plot.assert_runnable(src)
    assert "曲面数据.xlsx" in src and "pd.read_excel" in src
    assert '"X坐标"' in src and '"Y坐标"' in src and '"Z高度"' in src, "三根轴的真实列名没进脚本"
    assert "originpro" in src and "pip install" in src


def test_surface_script_embeds_points_when_there_is_no_file() -> None:
    """粘贴/数组入参压根没有对应文件：把真实点集写进脚本，并跳过文件存在性检查。"""
    pts = [(1.0, 2.0, 3.0), (1.5, 2.5, 4.25), (2.0, 3.0, 5.0)]
    src = _surface_src(points=pts)
    local_plot.assert_runnable(src)
    assert "POINTS = [" in src and "1.0, 2.0, 3.0" in src
    assert "DATA_FILE" not in src, "没有文件还引用文件路径，脚本一跑就报错"


def test_assert_runnable_rejects_broken_source() -> None:
    """闸门本身要有效：语法不过关必须抛，不能让坏文件流到用户手里。"""
    with pytest.raises(SyntaxError):
        local_plot.assert_runnable("def broken(:\n    pass\n")


# ---------------------------------------------------------------- 服务端不执行


def test_module_never_executes_or_shells_out() -> None:
    """硬约束「不要在服务器端运行这段脚本」的代码级证据：只 compile，不 exec/eval/起进程。"""
    src = inspect.getsource(local_plot)
    for banned in ("exec(", "eval(", "subprocess", "os.system", "runpy", "importlib"):
        assert banned not in src, f"local_plot.py 里出现了 {banned}，服务端可能真的跑起用户脚本了"


# ---------------------------------------------------------------- 三条出图通道


def test_run_chart_attaches_the_script(store: Path) -> None:
    """二维图通道：artifacts 里必须出现 kind=code，落盘字节能编译，列名是真的。"""
    from app import db, jobs as jobs_mod
    uid, f = _upload(store, ["温度", "产率"], [[25, "91.5"], [30, "88"], [37, "79.25"]])
    jid = db.create_job("chart", {"file_id": f["id"], "chart_type": "bar"}, uid)
    _run(jobs_mod.run_chart(jid, {"file_id": f["id"], "x_col": "温度", "y_col": "产率",
                                  "chart_type": "bar"}, None))
    kinds = {a.get("kind"): a for a in _artifacts(jid)}
    assert "png" in kinds, "原有出图链路被改坏了"
    code = kinds.get("code")
    assert code and code["name"] == SCRIPT, kinds
    assert code["url"] == f"/api/artifacts/{jid}/{SCRIPT}"
    body = _script_body(jid)
    local_plot.assert_runnable(body)
    assert '"温度"' in body and '"产率"' in body
    assert _ok_terminal(jid), "任务没有成功收口"


def test_script_failure_does_not_sink_the_chart(store: Path,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """拼装再失败也只是少一个下载按钮：图片、done 事件、任务状态都不许被辅助脚本带崩。"""
    from app import db, jobs as jobs_mod
    uid, f = _upload(store, ["温度", "产率"], [[25, "91.5"], [30, "88"]])
    jid = db.create_job("chart", {"file_id": f["id"]}, uid)

    def boom(**kw: Any) -> str:                 # noqa: ARG001 - 模拟拼装当场失败
        raise ValueError("列名不适合作为本地脚本名")

    monkeypatch.setattr(local_plot, "chart_script", boom)
    _run(jobs_mod.run_chart(jid, {"file_id": f["id"]}, None))
    kinds = [a.get("kind") for a in _artifacts(jid)]
    assert "code" not in kinds and "png" in kinds
    assert any("本地绘图脚本" in str(e.get("message", ""))
               for e in _events(jid) if e.get("type") == "notice"), "降级没告诉用户，等于悄悄少交付"
    assert _ok_terminal(jid), "任务没有成功收口"


def test_surface_job_attaches_the_script(store: Path) -> None:
    """3D 通道与网页上那几张图同源：同一个插值档位，读的是用户自己那份 CSV。"""
    from app import db, jobs as jobs_mod
    uid, f = _upload(store, ["温度", "pH", "产率"],
                     [[t, ph, round(4.0 + 0.3 * t + 1.5 * ph, 3)]
                      for t in (20, 30, 40) for ph in (6.0, 7.0, 8.0)])
    jid = db.create_job("surface3d", {"file_id": f["id"], "method": "linear"}, uid)
    _run(jobs_mod.run_surface3d(jid, {"file_id": f["id"], "method": "linear"}, None))
    kinds = [a.get("kind") for a in _artifacts(jid)]
    assert "code" in kinds, kinds
    body = _script_body(jid)
    local_plot.assert_runnable(body)
    assert "demo.csv" in body, "有上传文件时脚本要读用户自己的那份数据"
    assert _ok_terminal(jid), "任务没有成功收口"


def test_surface_job_embeds_pasted_points(store: Path) -> None:
    """数组入参没有文件可指，脚本内嵌真实点集，而不是留一个读不到的文件名。"""
    from app import db, jobs as jobs_mod
    uid, _ = _upload(store, ["a"], [[1]])
    jid = db.create_job("surface3d", {}, uid)
    _run(jobs_mod.run_surface3d(jid, {"points": [[x, y, round(1.0 * x + 0.5 * y, 3)]
                                                 for x in (1, 2, 3) for y in (1, 2, 3)]},
                                None))
    code = [a for a in _artifacts(jid) if a.get("kind") == "code"]
    assert code, _artifacts(jid)
    body = _script_body(jid)
    local_plot.assert_runnable(body)
    assert "POINTS = [" in body and "DATA_FILE" not in body


def test_dataflow_facade_emits_the_same_artifact(store: Path) -> None:
    """dataflow 经 jobs 的门面走同一条降级路径，两处口径不许分家。"""
    from app import db, jobs as jobs_mod
    uid, _ = _upload(store, ["批次", "强度"], [["A", "1"], ["B", "2"]])
    jid = db.create_job("dataflow", {}, uid)
    url = jobs_mod.local_plot_chart_script(
        jid, file_name="批次.csv", ext="csv", x_field="批次", y_field="强度",
        x_label="批次", y_label="强度", chart_type="bar", title="批次强度",
        rows_total=2, rows_used=2, aggregate="mean", sort_mode="source",
        checksum="deadbeef", missing_cells=0)
    assert url == f"/api/artifacts/{jid}/{SCRIPT}"
    assert [a["kind"] for a in _artifacts(jid)] == ["code"]
    body = _script_body(jid)
    local_plot.assert_runnable(body)
    assert "deadbeef" in body and '"批次"' in body


def test_download_route_serves_the_script(store: Path) -> None:
    """下载按钮走 /api/artifacts：.py 原样取回，属主校验对这类产物同样生效。"""
    from app import auth, db, jobs as jobs_mod, main
    from fastapi.testclient import TestClient
    uid, f = _upload(store, ["温度", "产率"], [[25, "91.5"], [30, "88"]])
    jid = db.create_job("chart", {"file_id": f["id"]}, uid)
    _run(jobs_mod.run_chart(jid, {"file_id": f["id"]}, None))
    client = TestClient(main.app)
    r = client.get(f"/api/artifacts/{jid}/{SCRIPT}", cookies={"keyan_session": "tok-c"})
    assert r.status_code == 200, r.text[:200]
    assert SCRIPT in r.headers.get("content-disposition", "")
    local_plot.assert_runnable(r.text)

    other = db.create_user("mallory", "ha")["id"]
    db.create_session(auth.token_hash("tok-m"), other, 600)
    denied = client.get(f"/api/artifacts/{jid}/{SCRIPT}", cookies={"keyan_session": "tok-m"})
    assert denied.status_code == 404, "别人的任务产物不能凭 job id 直取"
