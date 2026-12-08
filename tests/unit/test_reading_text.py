"""沉浸式阅读的正文通道：重叠必须去干净，而且只有属主本人看得见。

`storage.index_file` 一直的承诺是「正文不进任何列表响应」。现在多了一条
`GET /api/files/{fid}/text`，承诺要改口径才能守住，所以用例盯着三件事：
① 分块是按 CHUNK_OVERLAP 滑窗切的，直接 join 会把同一句话印两遍——重组必须去重；
② 抽不出文本（扫描件/没解析）要说实话并指路 PDF 预览，不能回一片空白让人以为文件是空的；
③ /text 与 /view 都先过 `_own_file`：别人的文件 404，没登录 401，绝不因为「只是读」就放行；
④ 右侧问答用新的 `module="library"`，闸门要放行它、同时继续拦住别的野值。
"""
from __future__ import annotations

import json

import pytest


# ------------------------------------------------------------------------ 分块重组

def test_overlap_between_chunks_is_printed_once() -> None:
    """上一块尾 == 下一块头 → 只留一份，这是阅读视图最基本的正确性。"""
    from app.storage import strip_chunk_overlap
    shared = "这一段的论证链路是前提假设到方法再到证据。"
    out = strip_chunk_overlap([{"text": "第一节开头。" + shared},
                               {"text": shared + "第二节接着说。"}])
    assert out.count(shared) == 1, f"重叠被重复渲染了：{out}"
    assert out.startswith("第一节开头") and out.endswith("第二节接着说。")


def test_chunk_fully_absorbed_by_previous_disappears() -> None:
    from app.storage import strip_chunk_overlap
    tail = "同一批证据同时支撑了第三章的定位判断。"
    out = strip_chunk_overlap([{"text": "报告在这里停住：" + tail}, {"text": tail}])
    assert out.count(tail) == 1


def test_without_overlap_nothing_is_dropped_or_reordered() -> None:
    from app.storage import strip_chunk_overlap
    chunks = [{"text": "第一块内容"}, {"text": "第二块内容"}, {"text": "第三块内容"}]
    out = strip_chunk_overlap(chunks)
    assert [p for p in out.split("\n\n")] == ["第一块内容", "第二块内容", "第三块内容"]


def test_blank_and_missing_text_chunks_are_skipped() -> None:
    from app.storage import strip_chunk_overlap
    assert strip_chunk_overlap([{}, {"text": "   "}, {"text": "有内容的一块"}]) == "有内容的一块"


def test_short_full_duplicate_is_dropped() -> None:
    """末页的整块重复可以很短：它没有新信息，短也要丢，否则就是白印一遍。"""
    from app.storage import strip_chunk_overlap
    out = strip_chunk_overlap([{"text": "结论见表三。"}, {"text": "见表三。"}])
    assert out.count("见表三。") == 1


def test_punctuation_only_coincidence_is_not_treated_as_overlap() -> None:
    """下一块以句号开头是常态，不该被当成重叠啃掉。"""
    from app.storage import strip_chunk_overlap
    out = strip_chunk_overlap([{"text": "第一段结论。"}, {"text": "。第二段另有其人"}])
    assert out == "第一段结论。\n\n。第二段另有其人"


def test_roundtrip_against_the_real_chunker() -> None:
    """正向证据：真分块器切出来的块，重组后每段原文恰好出现一次。

    `CHUNK_OVERLAP` 用 token 计，中文一个字就是一个 token，所以重叠约 150 字。
    只靠手写用例很容易测在阈值边上，这条直接跟着 `build_chunks` 的真实切法走。
    """
    from app.storage import build_chunks, strip_chunk_overlap
    paras = [f"第{i}段方法与证据" + ("甲乙丙丁戊己庚辛壬癸" * 90) + f"（编号{i}）"
             for i in range(1, 7)]
    chunks = build_chunks(["\n\n".join(paras), "第二页只有" + "字" * 400 + "。"])
    assert len(chunks) > 2, "段落不够长就切不出重叠，这条用例会失去意义"
    text = strip_chunk_overlap(chunks)
    for p in paras:
        assert text.count(p) == 1, f"{p[:12]}… 出现了 {text.count(p)} 次"
    assert len(text) < len("\n\n".join(c["text"] for c in chunks)), "重叠一个字都没去掉"


# ------------------------------------------------------------------------ 正文来源

def test_plain_text_file_is_returned_verbatim(tmp_path) -> None:
    from app.storage import reading_text
    p = tmp_path / "note.md"
    p.write_text("# 标题\n正文一字不差。", encoding="utf-8")
    res = reading_text({"ext": "md", "path": str(p)})
    assert res["source"] == "file" and res["text"] == "# 标题\n正文一字不差。"
    assert res["truncated"] is False and res["notice"] == ""


def test_plain_text_cap_reports_the_truth(tmp_path) -> None:
    from app.storage import reading_text
    p = tmp_path / "big.txt"
    p.write_text("甲" * 100, encoding="utf-8")
    res = reading_text({"ext": "txt", "path": str(p)}, cap=40)
    assert res["chars"] == 100 and res["truncated"] is True and len(res["text"]) == 40
    assert "截断" in res["notice"]


def test_unparsed_file_says_so_and_points_at_pdf_preview(tmp_path) -> None:
    """扫描件/加密 PDF：宁可给一句中文原因，也不给空白。"""
    from app.storage import reading_text
    res = reading_text({"ext": "pdf", "path": str(tmp_path / "scan.pdf")})
    assert res["text"] == "" and res["source"] == "index"
    assert "PDF" in res["notice"] and "尚未解析" in res["notice"]


def test_index_reassembly_keeps_block_and_page_counts(tmp_path) -> None:
    from app.storage import reading_text
    shared = "两块之间重叠的那半句话只会出现一次。"
    rows = [{"text": "第 1 页结尾：" + shared, "page": 1},
            {"text": shared + " 第 2 页开头。", "page": 2},
            {"text": "第 3 页的内容。", "page": 3}]
    p = tmp_path / "doc.pdf"
    p.write_bytes(b"%PDF-1.4")
    with (tmp_path / "doc.pdf.jsonl").open("w", encoding="utf-8") as fh:
        fh.write("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n垃圾行\n")
    res = reading_text({"ext": "pdf", "path": str(p)})
    assert res["source"] == "index"
    assert res["text"].count(shared) == 1, "重叠没去掉，阅读视图会白一遍"
    assert "3 块" in res["notice"] and "3 页" in res["notice"]
    assert "排版与原件不同" in res["notice"], "不能假装这是原件版式"


# ------------------------------------------------------------------------ 属主校验

@pytest.fixture()
def two_users(tmp_path):
    """db 是进程级单例，指到 tmp_path 才不会串别的用例。"""
    from app import auth, db, main
    db.init_db(str(tmp_path / "k.db"))
    a = db.create_user("alice", "ha")["id"]
    b = db.create_user("bob", "hb")["id"]
    db.create_session(auth.token_hash("tok-a"), a, 600)
    db.create_session(auth.token_hash("tok-b"), b, 600)
    txt = tmp_path / "own.txt"
    txt.write_text("只有我看得见的一句话。", encoding="utf-8")
    rec = db.add_file("own.txt", txt.stat().st_size, "txt", str(txt), a)
    from fastapi.testclient import TestClient
    client = TestClient(main.app)          # 不进 context manager：跳过 lifespan
    return client, rec["id"], tmp_path


def _as(client, token: str) -> dict:
    return {"cookies": {"keyan_session": token}}


def test_reading_routes_require_a_session(two_users) -> None:
    client, fid, _ = two_users
    assert client.get(f"/api/files/{fid}/text").status_code == 401
    assert client.get(f"/api/files/{fid}/view").status_code == 401


def test_owner_reads_text_and_views_inline(two_users) -> None:
    client, fid, tmp = two_users
    r = client.get(f"/api/files/{fid}/text", **_as(client, "tok-a"))
    assert r.status_code == 200
    assert r.json()["text"] == "只有我看得见的一句话。" and r.json()["name"] == "own.txt"
    v = client.get(f"/api/files/{fid}/view", **_as(client, "tok-a"))
    assert v.status_code == 200
    assert "inline" in v.headers.get("content-disposition", ""), "attachment 会让 iframe 变成下载"


def test_other_users_get_404_not_the_text(two_users) -> None:
    client, fid, _ = two_users
    assert client.get(f"/api/files/{fid}/text", **_as(client, "tok-b")).status_code == 404
    assert client.get(f"/api/files/{fid}/view", **_as(client, "tok-b")).status_code == 404


def test_extract_route_is_still_registered(two_users) -> None:
    """防回归：新增路由时曾把 @router.post("/extract") 一起覆盖掉，前端「解析详情」会 405。"""
    from app import main
    paths = {(m, r.path) for r in main.app.routes if hasattr(r, "methods") and hasattr(r, "path")
             for m in r.methods}
    assert ("POST", "/api/files/{fid}/extract") in paths


# ---------------------------------------------------------------- 精读问答的 module 闸门

def _post_chat(client, token: str, payload: dict):
    return client.post("/api/jobs", json={"kind": "chat", "payload": payload},
                       **_as(client, token))


@pytest.fixture()
def stub_llm(monkeypatch):
    """只验闸门，不跑模型：start_job 换成记录器，避免用例真的去调用 LLM。"""
    from app import jobs as jobs_mod, main
    seen: dict = {}

    def fake_start(kind, p, uid, service):
        seen.update(kind=kind, payload=p, uid=uid)
        return "job-stub"

    monkeypatch.setattr(jobs_mod, "start_job", fake_start)
    monkeypatch.setattr(main.app.state, "llm", None, raising=False)
    return seen


def test_library_module_passes_the_chat_gate(two_users, stub_llm) -> None:
    """精读面板用的是独立 module：不放开这里，右侧提问会在闸门上吃 422。"""
    client, fid, _ = two_users
    r = _post_chat(client, "tok-a", {"module": "library", "message": "式 (3) 的 γ 是什么",
                                     "reasoning_level": "standard", "file_ids": [fid]})
    assert r.status_code == 200, r.text
    assert stub_llm["payload"]["module"] == "library"
    assert stub_llm["payload"]["file_ids"] == [fid], "问答必须带着这一篇走检索摘录"


def test_budget_before_configure_falls_back_instead_of_crashing(monkeypatch) -> None:
    """`_settings` 光有一条注解时这里直接 NameError：所有 `if _settings is None` 兜底等于没写。"""
    from app import jobs as jobs_mod
    assert hasattr(jobs_mod, "_settings"), "_settings 必须绑定初值，不能只是类型注解"
    monkeypatch.setattr(jobs_mod, "_settings", None)
    assert jobs_mod.budget_for("chat") > 0, "没 configure 也得给出可用的墙上预算"
    assert jobs_mod._node_budget("reason", 123.0) == 123.0


def test_unknown_chat_module_is_still_rejected(two_users, stub_llm) -> None:
    client, _, _ = two_users
    r = _post_chat(client, "tok-a", {"module": "everything", "message": "随便问点什么"})
    assert r.status_code == 422, "放宽一个合法值不该顺手把校验关掉"
    assert not stub_llm, "非法 module 必须在起任务之前拦下"


def test_library_conversations_are_listable(two_users) -> None:
    client, _, _ = two_users
    assert client.get("/api/conversations?module=library",
                      **_as(client, "tok-a")).status_code == 200
    assert client.get("/api/conversations?module=nope",
                      **_as(client, "tok-a")).status_code == 422


def test_library_prompt_is_doc_bounded_and_unpimped(two_users) -> None:
    """精读提示词：只挂附件规则，不挂「按需配图」——窄气泡里塞图会挤掉答案。"""
    from app import db
    from app.routes.prompts import DIAGRAM_POLICY, build_system_prompt
    alice = db.get_user_by_name("alice")["id"]
    lib = build_system_prompt("library", alice)
    assert "文献精读助手" in lib and "文档节选中未出现" in lib
    assert DIAGRAM_POLICY not in lib
    # 其余模块的拼装必须逐字不变，别为了一个新模块改坏老口径
    agent = build_system_prompt("agent", alice)
    assert DIAGRAM_POLICY in agent and "文献精读助手" not in agent
    for m in ("polish", "translate"):
        assert DIAGRAM_POLICY not in build_system_prompt(m, alice)

