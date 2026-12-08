"""`/api/jobs/{id}/status` 的正文快照。

前端 `attach()` 对终态任务会立刻 `stop()` 掐掉 SSE 重放，所以刷新页面后正文只能靠快照还回来。
没有这个字段时，「往期批次」点开的是一个只有步骤、一个字正文都没有的空壳，
而板块还会理直气壮地提示「已导出原始正文」——那是把恢复失败说成模型没输出。
运行中的任务不带上正文：轮询是每几秒一次，不该反复搬运整篇报告。
"""
from __future__ import annotations


def _client(tmp_path):
    from app import auth, db, main
    from fastapi.testclient import TestClient
    db.init_db(str(tmp_path / "s.db"))
    uid = db.create_user("bob", "hb")["id"]
    db.create_session(auth.token_hash("tok-b"), uid, 600)
    return TestClient(main.app), uid


def test_terminal_snapshot_returns_the_body(tmp_path) -> None:
    from app import db, jobs as jobs_mod
    client, uid = _client(tmp_path)
    jid = db.create_job("inspiration", {"topic": "固体电解质"}, uid)
    jobs_mod.emit(jid, {"type": "content", "delta": "第一段\n"})
    jobs_mod.emit(jid, {"type": "content", "delta": "```json\n{}\n```"})

    running = client.get(f"/api/jobs/{jid}/status", cookies={"keyan_session": "tok-b"}).json()
    assert "content" not in running, "运行中的快照不该搬运正文（轮询会被它拖垮）"
    assert running["content_chars"] == len("第一段\n```json\n{}\n```")

    db.set_job_status(jid, "done")
    done = client.get(f"/api/jobs/{jid}/status", cookies={"keyan_session": "tok-b"}).json()
    assert done["content"] == "第一段\n```json\n{}\n```", "终态必须能还原整段正文"
    assert done["content_chars"] == len(done["content"]), "字数与正文必须同源"


def test_body_snapshot_is_capped_not_unbounded(tmp_path) -> None:
    """报告级任务能写到几万字：截断要留在后端，别把内存和带宽当免费资源。"""
    from app import db, jobs as jobs_mod
    client, uid = _client(tmp_path)
    jid = db.create_job("knowledge-front", {"topic": "钙钛矿"}, uid)
    piece = "字" * 30000
    for _ in range(4):
        jobs_mod.emit(jid, {"type": "content", "delta": piece})
    db.set_job_status(jid, "done")
    d = client.get(f"/api/jobs/{jid}/status", cookies={"keyan_session": "tok-b"}).json()
    assert d["content_chars"] == 4 * 30000, "字数统计必须数全部，不能被上限截了"
    assert len(d["content"]) == jobs_mod.CONTENT_SNAPSHOT_CAP
    assert d["content"].endswith("字"), "截断要落在整字上，前端才不会渲染出半个替换符"
