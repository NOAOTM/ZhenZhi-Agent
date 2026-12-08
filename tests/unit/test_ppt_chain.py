"""文献转组会 PPT（kind=ppt）的契约测试。

这条链路的红线是「一个字都不能编」：证据由服务端按小节从文献里检索，模型只做归纳，
拿不到可信的模型结果就退回逐句节录。所以测试盯的不是「有没有出片」，而是
① 兜底路径没有偷偷新增内容；② 数值查无实据时是标注而不是删除；
③ 真渲染出的 .pptx 能被 python-pptx 反读、每页都有可编辑文本框与备注（这是「能在
   PowerPoint / WPS 里打开」这条要求里可自动化的那一半，渲染观感仍需真机肉眼验）；
④ 路由的属主校验和参数门禁，别让别人的文献汇报挂到公网。
"""
from __future__ import annotations

import asyncio
import json
import re
import zipfile
from pathlib import Path

import pytest

# 一份「已经有原文依据」的结构：所有要点都必须能在下面这些句子中找到出处
STRUCTURE = {
    "title": "面向柔性钙钛矿太阳能电池的界面钝化策略",
    "authors": ["张三", "李四", "王五"],
    "background": "柔性钙钛矿电池在弯折工况下的界面衰减限制了器件寿命，"
                  "现有钝化层多为刚性结构，难以兼顾应力耗散与能级匹配。",
    "problem": "本文旨在用一层可自组装的小分子钝化层同时完成缺陷钝化与应力释放。",
    "methods": ["采用 PEAI 与 adamantylamine 双分子共吸附制备钝化层。",
                "用掠入射广角 X 射线散射表征界面取向。"],
    "results": ["开路电压提高 40 mV，循环 500 次后仍保持 92% 初始效率。",
                "在 5 mm 弯折半径下 1000 次循环效率衰减小于 6%。"],
    "conclusion": "该策略在柔性衬底上实现了效率与稳定性的同步提升，适合户外弱光场景。",
}


# ---------------------------------------------------------------- 注册面/预算面

def test_ppt_is_registered_in_every_lookup_table() -> None:
    """新 kind 必须一次登记齐：漏 RUNNERS 任务永远 running，漏正则前端建不出任务。"""
    from app import jobs as jobs_mod
    from app.config import Settings
    assert "ppt" in jobs_mod.KINDS
    assert "ppt" in jobs_mod.STEP_PLANS and "ppt" in jobs_mod.RUNNERS
    ids = [s for s, _ in jobs_mod.STEP_PLANS["ppt"]]
    # 第一步若沿用 index，会继承文献导读那档 120s 预算，正常解析会被看门狗判成僵尸
    assert ids[0] == "gather", ids
    assert ids == ["gather", "structure", "outline", "render", "export"], ids
    s = Settings()
    assert s.job_budget("ppt") > 0
    assert jobs_mod.JobRequest(kind="ppt", payload={"file_id": "a" * 32}).kind == "ppt"


def test_ppt_step_labels_are_human_readable() -> None:
    from app.jobs import STEP_PLANS
    assert all(name.strip() for name in dict(STEP_PLANS["ppt"]).values())


# ------------------------------------------------------------------ 页数逼进

def test_fit_page_count_grows_a_short_outline_to_at_least_ten() -> None:
    from app.ppt_generator import MAX_PAGES, MIN_PAGES, fit_page_count, rule_outline

    thin = [dict(page_type="cover", title="封面", bullet_points=[], speaker_notes=""),
            dict(page_type="content", title="只有一页", bullet_points=[
                {"text": f"要点{i}", "level": 0} for i in range(12)], speaker_notes=""),
            dict(page_type="end", title="谢谢", bullet_points=[], speaker_notes="")]
    out = fit_page_count(thin, STRUCTURE)
    assert MIN_PAGES <= len(out) <= MAX_PAGES
    assert out[0]["page_type"] == "cover" and out[-1]["page_type"] == "end"
    # 拆页只是把要点挪到下一页：输入那页被截到 10 条，拆完总数不能少
    assert sum(len(p["bullet_points"]) for p in out) >= 10


def test_fit_page_count_shrinks_an_overlong_outline() -> None:
    from app.ppt_generator import MAX_PAGES, fit_page_count
    pages = [dict(page_type="cover", title="封面", bullet_points=[], speaker_notes="")]
    pages += [dict(page_type="content", title=f"第{i}页", bullet_points=[
        {"text": f"内容 {i}-{k}", "level": 0} for k in range(3)], speaker_notes="")
        for i in range(30)]
    pages.append(dict(page_type="end", title="谢谢", bullet_points=[], speaker_notes=""))
    out = fit_page_count(pages, STRUCTURE)
    assert len(out) <= MAX_PAGES
    assert out[0]["page_type"] == "cover" and out[-1]["page_type"] == "end"


def test_rule_outline_only_reuses_extracted_sentences() -> None:
    """兜底大纲必须逐字取自抽取结果——它一旦开始改写，「严格基于原文」就没了依据。

    封面署名、目录条目、致谢页那两条免责说明属于版式固定文案，不是论文内容，不在断言范围。
    """
    from app.ppt_generator import rule_outline
    deck = rule_outline(STRUCTURE)
    corpus = "\n".join([STRUCTURE["title"], "、".join(STRUCTURE["authors"]),
                        STRUCTURE["background"], STRUCTURE["problem"],
                        STRUCTURE["conclusion"], *STRUCTURE["methods"], *STRUCTURE["results"]])
    seen = 0
    for page in deck:
        if page["page_type"] != "content":
            continue
        for b in page["bullet_points"]:
            t = re.sub(r"^\s*[•·\-.\d]+\s*", "", b["text"]).strip()
            if not t or t == "原文未提及":
                continue
            assert t[:12] in corpus, f"兜底大纲新增了内容：{t}"
            seen += 1
    assert seen >= 4, f"正文页几乎没内容，这条断言等于没测：{seen}"
    assert any("界面钝化" in p["title"] for p in deck), [p["title"] for p in deck]


# ---------------------------------------------------------------- 降级不炸

class _Svc:
    """假 LLMService：按脚本逐次回包，并记下收到的 task/schema，防止把 outline 发错任务。"""

    def __init__(self, replies):
        self.replies = list(replies)
        self.calls: list[dict] = []

    async def chat(self, task, messages, schema=None, level="standard",
                   override=None, *, num_predict=None, timeout=None):
        self.calls.append({"task": task, "schema": schema, "level": level})
        return self.replies.pop(0) if self.replies else {"role": "assistant",
                                                         "content": "", "model": "m",
                                                         "status": "error"}


async def test_mock_service_degrades_to_rule_outline_and_says_so() -> None:
    """mock 模式下绝不能把占位文案当成大纲，也不能报错——要出片并如实说明来源。"""
    from app.ppt_generator import fit_page_count, generate_ppt_outline, rule_outline
    notices: list[str] = []
    svc = _Svc([{"role": "assistant", "content": "示例文本（mock）", "model": "mock",
                 "status": "mock", "data": {"pages": [{"title": "示例文本（mock）"}]}}])
    deck = await generate_ppt_outline(STRUCTURE, service=svc, on_notice=notices.append)
    assert len(deck) >= 10
    assert not any("示例文本" in p["title"] + json.dumps(p, ensure_ascii=False) for p in deck)
    assert any("mock" in n for n in notices), notices
    # 兜底必须可复现：同样的抽取结果，两次降级给出同一份大纲
    assert [p["title"] for p in deck] == [p["title"] for p in
                                          fit_page_count(rule_outline(STRUCTURE), STRUCTURE)]


async def test_empty_structure_raises_instead_of_rendering_an_empty_deck() -> None:
    """没解析出任何东西时宁可让任务失败并说明原因，也别交一份空白 PPT。"""
    from app.ppt_generator import generate_ppt_outline
    with pytest.raises(ValueError):
        await generate_ppt_outline({}, service=_Svc([]))


async def test_unparsable_model_reply_retries_then_falls_back() -> None:
    from app.ppt_generator import generate_ppt_outline
    svc = _Svc([{"role": "assistant", "content": "抱歉，我无法完成", "model": "m", "status": "ok"},
                {"role": "assistant", "content": "", "model": "m", "status": "error"}])
    notices: list[str] = []
    deck = await generate_ppt_outline(STRUCTURE, service=svc, on_notice=notices.append)
    assert len(svc.calls) == 2, "只试一次就把兜底当正常，模型抖一下大纲就没了"
    assert len(deck) >= 10 and any("规则模板" in n for n in notices), notices


# ---------------------------------------------------------------- 真渲染自检

def test_build_pptx_roundtrip_is_readable_and_editable(tmp_path: Path) -> None:
    from pptx import Presentation

    from app.ppt_generator import build_pptx_from_outline, rule_outline, verify_pptx
    outline = rule_outline(STRUCTURE)
    out = tmp_path / "group-meeting-deck.pptx"
    res = build_pptx_from_outline(outline, str(out),
                                  meta={"title": STRUCTURE["title"],
                                        "authors": "、".join(STRUCTURE["authors"])})
    assert res["verify"]["ok"], res["verify"]
    assert res["verify"]["ea_font"] == "微软雅黑", res["verify"]
    assert res["verify"]["with_notes"] == res["pages"] == len(outline)
    assert res["pages"] == len(outline)
    assert res["bytes"] == out.stat().st_size > 10_000

    with zipfile.ZipFile(out) as zf:                      # 包结构合法：PowerPoint 只认这个
        assert "[Content_Types].xml" in zf.namelist()
        assert not zf.testzip()
        slide_xml = zf.read("ppt/slides/slide2.xml").decode("utf-8")
    assert 'typeface="微软雅黑"' in slide_xml, "中文字体没落到 a:ea，PowerPoint 里会变宋体乱码"

    prs = Presentation(str(out))
    assert (round(prs.slide_width.inches, 2), round(prs.slide_height.inches, 2)) == (13.33, 7.5)
    assert len(prs.slides) == len(outline)
    from pptx.enum.shapes import MSO_SHAPE_TYPE
    for i, (page, slide) in enumerate(zip(outline, prs.slides), start=1):
        boxes = [sh for sh in slide.shapes if sh.has_text_frame and sh.text_frame.text.strip()]
        want = 1 if page["page_type"] == "section" else 2      # 过渡页只有一行大标题
        assert len(boxes) >= want, f"第 {i} 页（{page['page_type']}）只有 {len(boxes)} 个含字文本框"
        assert not [sh for sh in slide.shapes if sh.shape_type == MSO_SHAPE_TYPE.PICTURE], \
            f"第 {i} 页塞了图片：文字被渲染成图就不叫可编辑了"
        assert slide.has_notes_slide and slide.notes_slide.notes_text_frame.text.strip(), \
            f"第 {i} 页没有备注讲稿"
    # 封面标题就是论文标题，不是文件名也不是「未命名页」
    assert STRUCTURE["title"][:8] in prs.slides[0].shapes[0].text_frame.text
    assert prs.core_properties.title == STRUCTURE["title"]


def test_verify_pptx_rejects_a_truncated_file(tmp_path: Path) -> None:
    """自检必须真的能抓坏包，否则它只是给「出片了」盖个章。"""
    from app.ppt_generator import build_pptx_from_outline, rule_outline, verify_pptx
    out = tmp_path / "deck.pptx"
    build_pptx_from_outline(rule_outline(STRUCTURE), str(out))
    raw = out.read_bytes()
    out.write_bytes(raw[: len(raw) // 2])
    assert verify_pptx(out, expect_pages=len(rule_outline(STRUCTURE)))["ok"] is False


def test_empty_outline_is_refused_before_writing(tmp_path: Path) -> None:
    from app.ppt_generator import build_pptx_from_outline
    with pytest.raises(ValueError):
        build_pptx_from_outline([], str(tmp_path / "x.pptx"))
    assert not (tmp_path / "x.pptx").exists()


# ---------------------------------------------------------------- 接地与审计

def test_numeric_audit_marks_invented_numbers_without_deleting_text() -> None:
    """标注而不是删除：删掉会让一页 PPT 变成没有数字的空话，用户看不出哪里不可信。"""
    from app.dataflow import _number_set, numeric_audit
    evidence = "开路电压提高 40 mV，循环 500 次后仍保持 92% 初始效率。"
    nums = _number_set(evidence)
    kept, bad = numeric_audit(
        ["开路电压提高 40 mV，循环 1250 次后效率 88%。", "在 5 mm 弯折半径下表现稳定。"], nums)
    assert bad == 1, bad
    assert "1250" in kept[0] and "未在节选原文中找到" in kept[0], kept
    assert "88" in kept[0], "被标注的那句原文内容不能丢"
    # 个位数（5 mm）不算「有实据的数值」，也不该被当成编造——否则每条量纲都要挨一遍警告
    assert "未在节选原文中找到" not in kept[1], kept[1]
    clean, none_bad = numeric_audit("效率提升 92%。", nums)
    assert none_bad == 0 and "未在节选原文中找到" not in clean


def test_rule_structure_never_turns_the_abstract_into_a_title() -> None:
    from app.dataflow import rule_structure
    head = ("面向柔性钙钛矿太阳能电池的界面钝化策略\n"
            "张三，李四，王五\n"
            "某大学材料学院，北京 100084\n"
            "摘要：柔性钙钛矿电池在弯折工况下的界面衰减限制了器件寿命。本文旨在……\n")
    facets = {"background": head + "现有钝化层多为刚性结构，难以兼顾应力耗散与能级匹配。",
              "problem": "本文旨在用一层可自组装的小分子钝化层同时完成缺陷钝化与应力释放。",
              "methods": "采用 PEAI 与 adamantylamine 双分子共吸附制备钝化层。",
              "results": "开路电压提高 40 mV，循环 500 次后仍保持 92% 初始效率。",
              "conclusion": "该策略在柔性衬底上实现了效率与稳定性的同步提升。"}
    st = rule_structure(head, facets)
    assert st["title"].startswith("面向柔性钙钛矿"), st["title"]
    assert "摘要" not in st["title"] and "100084" not in st["title"]
    assert st["authors"][:2] == ["张三", "李四"], st["authors"]
    assert "40 mV" in st["results"][0]
    assert all(st[k] for k in ("background", "problem", "methods", "results", "conclusion"))


def test_paste_only_structure_falls_back_without_crashing() -> None:
    """正文太短/抽不出结构时也得给一个诚实的空壳，而不是抛 KeyError 让任务变 500。"""
    from app.dataflow import rule_structure
    st = rule_structure("", {})
    assert st["title"] == ""
    assert st["methods"] == ["原文未提及"] and st["results"] == ["原文未提及"]


# ---------------------------------------------------------------- 路由门禁

@pytest.fixture()
def gate(tmp_path, monkeypatch):
    from app import auth, db, jobs as jobs_mod, main
    from fastapi.testclient import TestClient
    db.init_db(str(tmp_path / "ppt-route.db"))
    uid = db.create_user("alice", "ha")["id"]
    other = db.create_user("bob", "ha")["id"]
    db.create_session(auth.token_hash("tok-a"), uid, 600)
    db.create_session(auth.token_hash("tok-b"), other, 600)
    txt = tmp_path / "paper.txt"
    txt.write_text("本文提出一种界面钝化策略。" * 20, encoding="utf-8")
    mine = db.add_file("paper.txt", txt.stat().st_size, "txt", str(txt), uid)["id"]
    theirs = db.add_file("other.txt", txt.stat().st_size, "txt", str(txt), other)["id"]
    started: list[tuple] = []
    # 不起线程：路由只该做校验与建号，跑不跑归 jobs 的测试管
    monkeypatch.setattr(jobs_mod, "start_job",
                        lambda kind, p, u, service: started.append((kind, p, u)) or "f" * 32)
    main.app.state.llm = None                    # 没有 lifespan 就没有 app.state.llm
    # 限流桶是进程级全局，同一次 pytest 里前面的用例早把 12 次/分 吃满了，
    # 这里放宽本模块额度并清空桶，否则测到的是限流器而不是路由门禁
    monkeypatch.setattr(main.settings, "rate_limit_llm_per_min", 200)
    monkeypatch.setattr(main.settings, "rate_limit_per_min", 200)
    for bucket in (main._hits, main._read_hits, main._llm_hits):
        bucket.clear()
    return TestClient(main.app), started, mine, theirs


def _post(client, cookie, **body):
    return client.post("/api/generate-ppt", json=body, cookies={"keyan_session": cookie})


def test_generate_ppt_gates_bad_input_before_creating_a_job(gate) -> None:
    client, started, mine, _ = gate
    assert _post(client, "tok-nope", file_id=mine).status_code == 401
    assert _post(client, "tok-a").status_code == 422, "没文件也没正文，不该起任务"
    assert _post(client, "tok-a", text="太短了").status_code == 422
    assert _post(client, "tok-a", file_id=mine, level="turbo").status_code == 422
    assert _post(client, "tok-a", file_id=mine, model_override="gpt").status_code == 422
    assert started == []


def test_generate_ppt_refuses_another_users_file(gate) -> None:
    """跨用户 file_id 必须 404：否则谁能拿别人的文献生成汇报，还能顺着产物链接下载。"""
    client, started, _, theirs = gate
    r = _post(client, "tok-a", file_id=theirs)
    assert r.status_code == 404, r.text
    assert started == []


def test_generate_ppt_accepts_and_returns_sse_handle(gate) -> None:
    client, started, mine, _ = gate
    r = _post(client, "tok-a", file_id=mine, level="standard")
    assert r.status_code == 202, r.text
    body = r.json()
    assert body["task_id"] == "f" * 32 and body["status"] == "running"
    assert body["events_url"] == f"/api/jobs/{'f' * 32}/events"
    kind, payload, uid = started[0]
    assert kind == "ppt" and payload["file_id"] == mine and payload["level"] == "standard"
    assert "text" not in payload, "选了文件就不该把空正文一起塞进 payload"
    # 粘贴路径：没有 file_id 时正文进 payload，不碰文献库
    assert _post(client, "tok-a", text="本文提出一种界面钝化策略。" * 5).status_code == 202
    assert started[1][1]["text"]


def test_result_endpoint_is_owner_and_kind_scoped(gate) -> None:
    from app import db
    client, _, mine, _ = gate
    assert client.get("/api/generate-ppt/does-not-exist",
                      cookies={"keyan_session": "tok-a"}).status_code == 404
    jid = db.create_job("lit-guide", {"file_id": mine}, db.list_users()[0]["id"])
    # 不是 ppt 任务就当成不存在：拿导读的 id 查 PPT 产物会串栏位
    assert client.get(f"/api/generate-ppt/{jid}",
                      cookies={"keyan_session": "tok-a"}).status_code == 404
    other = db.list_users()[1]["id"]
    pid = db.create_job("ppt", {"file_id": mine}, other)
    assert client.get(f"/api/generate-ppt/{pid}",
                      cookies={"keyan_session": "tok-a"}).status_code == 404
    ok = client.get(f"/api/generate-ppt/{pid}", cookies={"keyan_session": "tok-b"})
    assert ok.status_code == 200 and ok.json()["task_id"] == pid


# ------------------------------------------------------ 宿主模块（文献导读）的提示词绑定

def test_lit_guide_binds_its_system_prompt(gate, monkeypatch) -> None:
    """PPT 是挂在文献导读页上的，导读自己崩了这条入口就是死的。

    run_doc 的 lit-guide 分支自己拼 user，不走 else 里那套 system 赋值，
    少绑一次 system 就会在统一构造 messages 时抛 UnboundLocalError——
    前端只看到「任务执行失败」，查不出是没给提示词。
    """
    from app import db
    from app import jobs as jobs_mod
    captured: dict = {}

    class _Stop(Exception):
        pass

    async def fake_stream(jid, service, task, messages, level, override, *, tr=None, deadline=None):
        captured["task"] = task
        captured["messages"] = messages
        raise _Stop()

    monkeypatch.setattr(jobs_mod, "_settings", None, raising=False)
    monkeypatch.setattr(jobs_mod, "_stream_llm", fake_stream)
    payload = {"text": "本文提出一种界面钝化策略，用于柔性钙钛矿太阳能电池的稳定性提升。" * 4,
               "question": "重点讲循环稳定性"}
    jid = db.create_job("lit-guide", payload, db.list_users()[0]["id"])
    with pytest.raises(_Stop):
        asyncio.run(jobs_mod.run_doc(jid, payload, None, "lit-guide"))
    assert captured["messages"][0] == {"role": "system",
                                       "content": jobs_mod.SKILL_SYSTEM["lit-guide"]}
    assert captured["task"] == "reason"
    assert "重点讲循环稳定性" in captured["messages"][1]["content"]
