"""灵感前沿改成「一个词 → 5 条互不相同的跨学科野路子」，同时三个主题板块第一次真吃附件。

用例盯四件事：
① 契约对齐：后端 schema 的字段名必须和前端卡片读的键逐字相同，差一个字母整张卡就空了；
② 步骤表与预算表不能各写各的：STEP_PLANS 里出现的节点名必须在 node_timeouts 里有数，
   否则看门狗按缺省算预算，正常在跑的任务会被当僵尸回收；
③ 附件只传 id：摘录由服务端拼进 prompt，并追加「以摘录为准 / 没有就写未提供」的硬约束；
   抽不出正文时要如实说明「本次回答不含文档依据」，不能静默退回纯知识作答；
④ 深挖档不换 job kind（否则任务中心会裂成两栏），但步骤表、预算档、产物名都得跟着换。
"""
from __future__ import annotations

import json

import pytest

# run_doc 只有在正文缺 ```json 围栏时才会另开一次 service.chat 做结构化补全。
# 本文件只验 prompt 拼装与产物落盘，所以给模型一份「已经按契约输出」的正文，
# 免得为了绕开那条路径去伪造 LLMService。
_DIRECTION = {"discipline": "材料科学", "hook": "让电池自己长回去",
              "motivation": "位错自修复已有先例", "method": "循环中途原位退火",
              "validation": "循环后阻抗恢复率", "risk": "界面副反应", "odds": 4}
REPLY = "本期五条方向如下。\n```json\n" + json.dumps(
    {"directions": [_DIRECTION]}, ensure_ascii=False) + "\n```"


@pytest.fixture()
def one_user(tmp_path):
    from app import auth, db
    db.init_db(str(tmp_path / "k.db"))
    uid = db.create_user("alice", "ha")["id"]
    db.create_session(auth.token_hash("tok-a"), uid, 600)
    txt = tmp_path / "src.txt"
    txt.write_text("该方法的要害在于用向量召回替代全文塞入。", encoding="utf-8")
    rec = db.add_file("src.txt", txt.stat().st_size, "txt", str(txt), uid)
    return uid, rec["id"]


# ------------------------------------------------------------------------ 契约

def test_direction_schema_matches_the_card_fields() -> None:
    """前端 normalizeDir 读这七个键；schema 少一个，卡片就只能显示占位文案。"""
    from app.jobs import STRUCTURED
    key, schema, extract = STRUCTURED["inspiration"]
    assert key == "directions"
    required = set(schema["properties"]["directions"]["items"]["required"])
    assert required == {"discipline", "hook", "motivation", "method",
                        "validation", "risk", "odds"}, required
    assert "directions" in extract


def test_brainstorm_prompt_forbids_same_discipline_and_bare_deep_learning() -> None:
    """这条提示词的存在就是本次改造的意义：五个方向不能都是「深度学习 + X」。"""
    from app.jobs import SKILL_SYSTEM
    p = SKILL_SYSTEM["inspiration"]
    for must in ("五个不同领域", "禁止两条落在同一母学科", "```json", "未经文献核实"):
        assert must in p, must


def test_drill_prompt_converges_instead_of_diverging() -> None:
    from app.jobs import SKILL_DRILL
    p = SKILL_DRILL["inspiration"]
    for must in ("止损条件", "对照组", "退选", "不得假造已有数据集"):
        assert must in p, must


# ------------------------------------------------------------------ 步骤表/预算

def test_topic_plans_now_start_with_attach() -> None:
    """三个主题板块都能挂依据附件，进度面板就必须看得见「检索附件」这一步。"""
    from app.jobs import STEP_PLANS
    for kind in ("knowledge-front", "food", "inspiration"):
        ids = [s for s, _ in STEP_PLANS[kind]]
        assert ids[0] == "attach", kind
    assert "format" in [s for s, _ in STEP_PLANS["inspiration"]], "没有 format 就不会补 JSON"


def test_every_step_id_has_a_node_timeout() -> None:
    """STEP_PLANS 与 Settings.node_timeouts 是两张表，漂一个名字预算就算错。"""
    from app.config import Settings
    from app.jobs import DRILL_PLAN, STEP_PLANS
    known = set(Settings().node_timeouts())
    for table in (STEP_PLANS, DRILL_PLAN):
        for plan in table.values():
            for sid, _name in plan:
                assert sid in known, f"{sid} 没有节点超时配置"


def test_drill_uses_its_own_budget_but_keeps_its_kind() -> None:
    from app.config import Settings
    from app.jobs import budget_kind
    d = {"drill": {"discipline": "材料", "hook": "让电池自己长回去"}}
    assert budget_kind("inspiration", d) == "inspiration-drill"
    assert budget_kind("inspiration", {"topic": "固体电解质"}) == "inspiration"
    s = Settings()
    assert s.job_budget("inspiration-drill") > 60
    assert s.job_budget("inspiration") > s.job_budget("inspiration-drill"), \
        "整档多一次结构化补全与配图，预算不该比深挖档还小"


def test_health_lists_every_budget_bucket(client, monkeypatch) -> None:
    """/health 的预算表必须等于 KINDS ∪ SUB_BUCKETS。

    它以前是手抄的一份名单，抄漏 inspiration-drill 之后，排障的人只能看见整档 885s，
    以为深挖档没换预算——而 /status 里明明回的是 555s。两张表得由一张说了算。
    """
    from app import main as main_mod
    from app.jobs import KINDS, SUB_BUCKETS

    class _Llm:
        async def health(self):
            return {"ok": True, "llm": {"adapter": "mock", "model": "mock", "ok": True}}

    # 本文件的 client 故意把 state.llm 置空（create_job 只看 request.app.state.llm），
    # 这里要真走一遍 /health，所以临时挂个哑对象
    monkeypatch.setattr(main_mod.app.state, "llm", _Llm(), raising=False)
    r = client.get("/health")
    assert r.status_code == 200, r.status_code
    got = set(r.json()["config"]["limits"]["job_budget"])
    assert got == set(KINDS) | set(SUB_BUCKETS), got ^ (set(KINDS) | set(SUB_BUCKETS))


# ---------------------------------------------------------------------- run_doc

def _patch_llm(monkeypatch, content: str) -> list[dict]:
    """截住模型调用：只验 prompt 拼装，不去真跑模型。"""
    from app import jobs as jobs_mod
    seen: list[dict] = []

    async def fake(jid, service, task, messages, level, override, *a, **kw):
        seen.append({"task": task, "messages": messages, "level": level})
        return content, "", "mock", "ok"

    monkeypatch.setattr(jobs_mod, "_stream_llm", fake)
    return seen


def _prep(monkeypatch, excerpt: str | Exception) -> list[str]:
    """把落盘与配图也截住，返回产物文件名列表。"""
    from app import diagrams, jobs as jobs_mod, storage
    names: list[str] = []

    def fake_excerpts(rec, query, budget=1600):
        if isinstance(excerpt, Exception):
            raise excerpt
        return excerpt

    async def no_audit(*a, **kw):
        return ""

    def fake_artifact(jid, name, content):
        names.append(name)
        return f"/api/artifacts/{jid}/{name}"

    # 测试没跑过 lifespan，_settings 保持「未配置」，节点预算全用代码里的兜底值
    monkeypatch.setattr(jobs_mod, "_settings", None, raising=False)
    monkeypatch.setattr(storage, "excerpts", fake_excerpts)
    monkeypatch.setattr(jobs_mod, "_await_thread",
                        _await_thread_now)   # 线程池在测试里只会添随机性
    monkeypatch.setattr(diagrams, "audit", no_audit)
    monkeypatch.setattr(storage, "write_artifact", fake_artifact)
    return names


async def _await_thread_now(fn, *args, node: str, default: float, **kw):
    return fn(*args, **kw)


async def test_excerpt_lands_in_the_prompt_with_a_bound_clause(monkeypatch, one_user) -> None:
    """附件必须真的进 prompt，而且要带上「摘录没有的写未提供」——否则禁编造只是句口号。"""
    from app import db, jobs as jobs_mod
    uid, fid = one_user
    names = _prep(monkeypatch, "〔片段 1〕该方法的要害在于用向量召回替代全文塞入。")
    seen = _patch_llm(monkeypatch, REPLY)
    jid = db.create_job("inspiration", {"topic": "固体电解质", "file_ids": [fid]}, uid)
    await jobs_mod.run_doc(jid, {"topic": "固体电解质", "level": "deep",
                                 "file_ids": [fid]}, None, "inspiration")
    user = seen[0]["messages"][1]["content"]
    system = seen[0]["messages"][0]["content"]
    assert "向量召回" in user, "摘录根本没拼进去"
    assert "以摘录为准" in system and "附件未提供" in system
    assert names == ["inspiration.md"]


async def test_unreadable_attachment_is_announced_not_silently_ignored(monkeypatch, one_user) -> None:
    """扫描件抽不出正文时，用户看到的必须是一句实话，而不是一份冒充「有依据」的报告。"""
    from app import db, jobs as jobs_mod
    uid, fid = one_user
    _prep(monkeypatch, ValueError("「src.txt」无法解析"))
    seen = _patch_llm(monkeypatch, REPLY)
    jid = db.create_job("inspiration", {"topic": "固体电解质", "file_ids": [fid]}, uid)
    await jobs_mod.run_doc(jid, {"topic": "固体电解质", "file_ids": [fid]}, None, "inspiration")
    assert "以摘录为准" not in seen[0]["messages"][0]["content"]
    events = [e["data"] if isinstance(e.get("data"), dict) else e
              for e in db.job_events_from(jid, 0)]
    text = str(events)
    assert "不含文档依据" in text or "无法解析" in text, text[:400]


async def test_drill_mode_skips_json_and_renames_the_artifact(monkeypatch, one_user) -> None:
    from app import db, jobs as jobs_mod
    uid, _ = one_user
    names = _prep(monkeypatch, "")
    seen = _patch_llm(monkeypatch, "## 研究问题\n让硫化物电解质在循环中自愈。")
    direction = {"discipline": "材料科学", "hook": "让电池自己长回去",
                 "motivation": "位错自修复已有先例", "method": "原位退火",
                 "validation": "循环后阻抗恢复率", "risk": "界面副反应", "odds": 4}
    jid = db.create_job("inspiration", {"drill": direction}, uid)
    await jobs_mod.run_doc(jid, {"topic": "固体电解质", "drill": direction}, None, "inspiration")
    system = seen[0]["messages"][0]["content"]
    user = seen[0]["messages"][1]["content"]
    assert "可行性评审" in system, "没走深挖档的提示词"
    assert "母学科：材料科学" in user and "选题卖点：让电池自己长回去" in user
    assert "odds" not in user, "可行性分值不该被灌回去让模型复读"
    assert names == ["inspiration-drill.md"]
    steps = [e for e in db.job_events_from(jid, 0) if isinstance(e, dict)]
    assert not any(isinstance(e, dict) and e.get("stepId") == "format" for e in steps)


# ---------------------------------------------------------------------- 闸门

def _post(client, kind: str, payload: dict) -> tuple[int, str]:
    r = client.post("/api/jobs", json={"kind": kind, "payload": payload},
                    cookies={"keyan_session": "tok-a"})
    return r.status_code, r.text


@pytest.fixture()
def client(tmp_path, monkeypatch):
    from app import auth, db, jobs as jobs_mod, main
    from fastapi.testclient import TestClient
    db.init_db(str(tmp_path / "g.db"))
    db.create_user("alice", "ha")
    db.create_session(auth.token_hash("tok-a"), db.list_users()[0]["id"], 600)
    # 不进 context manager 就没有 lifespan，app.state.llm 压根不存在；
    # 而 create_job 是先把实参算完再调 start_job，所以这个属性必须真的挂着
    main.app.state.llm = None
    monkeypatch.setattr(jobs_mod, "start_job", lambda kind, p, uid, service: "job-stub")
    return TestClient(main.app)


def test_bad_file_ids_are_rejected_before_the_job_starts(client) -> None:
    """只挡 chat/research 的话，灵感前沿传错类型会被静默丢掉，用户以为「已经喂过了」。"""
    code, body = _post(client, "inspiration", {"topic": "固体电解质", "file_ids": [123]})
    assert code == 422, body
    assert "file_ids" in body
    code, body = _post(client, "food", {"topic": "人均 30", "file_ids": ["a"] * 6})
    assert code == 422, body
    assert client.get("/api/jobs/job-stub", cookies={"keyan_session": "tok-a"}).status_code == 404


def test_drill_must_be_an_object(client) -> None:
    code, body = _post(client, "inspiration", {"drill": "让电池自己长回去"})
    assert code == 422 and "drill" in body, body
    assert _post(client, "inspiration", {"topic": "固体电解质"})[0] == 200
