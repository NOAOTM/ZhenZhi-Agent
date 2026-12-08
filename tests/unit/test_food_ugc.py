"""美食推荐 UGC：点赞必须数真实行，换设备不能归零，删号不能留幽灵内容。

原来这一块的「点赞数」是 `liked ? 1 : 0` 加 localStorage——清缓存就没了，也不算数。
这里钉住四件事：幂等、按账户隔离、级联清理、排行榜只数真实反应。
"""
from __future__ import annotations

import pytest

from app import db


@pytest.fixture()
def users(tmp_path):
    """每个用例一套独立库：db 是进程级单例，指向 tmp_path 才不会串数据。"""
    db.init_db(str(tmp_path / "k.db"))
    a = db.create_user("alice", "hash-a")["id"]
    b = db.create_user("bob", "hash-b")["id"]
    return a, b


# ------------------------------------------------------------------------ 发布与列表

def test_post_roundtrip_carries_zero_counts(users) -> None:
    a, _ = users
    rec = db.add_food_post(a, title="云南小锅米线", body="酸浆水打底", cover="/food/a.jpg",
                           tags="米线,昆明", source="user")
    rows = db.list_food_posts(a)
    assert [r["id"] for r in rows] == [rec["id"]]
    assert rows[0]["like_count"] == 0 and rows[0]["comment_count"] == 0
    assert rows[0]["i_liked"] is False and rows[0]["i_faved"] is False


def test_feed_is_scoped_to_the_owner(users) -> None:
    a, b = users
    db.add_food_post(a, title="A 的笔记")
    db.add_food_post(b, title="B 的笔记")
    assert [r["title"] for r in db.list_food_posts(a)] == ["A 的笔记"]
    assert [r["title"] for r in db.list_food_posts(b)] == ["B 的笔记"]


def test_tag_and_keyword_filter(users) -> None:
    a, _ = users
    db.add_food_post(a, title="菌子火锅", tags="野生菌,火锅")
    db.add_food_post(a, title="汽锅鸡", tags="野生菌")
    assert [r["title"] for r in db.list_food_posts(a, tag="火锅")] == ["菌子火锅"]
    assert len(db.list_food_posts(a, tag="野生菌")) == 2
    assert [r["title"] for r in db.list_food_posts(a, q="汽锅")] == ["汽锅鸡"]


def test_ai_saved_post_keeps_its_job_id(users) -> None:
    """AI 推荐存进瀑布流要能回指那次任务，否则产物说明与笔记就断链了。"""
    a, _ = users
    rec = db.add_food_post(a, title="AI 推荐", source="ai", job_id="f" * 32)
    assert db.get_food_post(rec["id"])["source"] == "ai"
    assert db.get_food_post(rec["id"])["job_id"] == "f" * 32


def test_unknown_source_is_not_silently_relabelled(users) -> None:
    a, _ = users
    rec = db.add_food_post(a, title="脏来源", source="whatever")
    assert db.get_food_post(rec["id"])["source"] == "user", "认不出来就按用户发布，不冒充 AI"


# ------------------------------------------------------------------------- 点赞/收藏

def test_reaction_is_an_idempotent_toggle(users) -> None:
    a, _ = users
    pid = db.add_food_post(a, title="过桥米线")["id"]
    for _ in range(3):
        out = db.set_food_reaction(pid, a, "like", True)
    assert out["like_count"] == 1, "连点三次只能算一票，点一次加一票是刷榜入口"
    assert db.set_food_reaction(pid, a, "like", False)["like_count"] == 0
    assert db.set_food_reaction(pid, a, "like", False)["like_count"] == 0, "取消两次不该变负数"


def test_like_and_favorite_count_separately(users) -> None:
    a, _ = users
    pid = db.add_food_post(a, title="豆花米线")["id"]
    db.set_food_reaction(pid, a, "like", True)
    db.set_food_reaction(pid, a, "fav", True)
    db.set_food_reaction(pid, a, "fav", True)
    row = db.list_food_posts(a)[0]
    assert (row["like_count"], row["fav_count"], row["i_liked"], row["i_faved"]) == (1, 1, True, True)


def test_reaction_rejects_other_peoples_posts(users) -> None:
    a, b = users
    pid = db.add_food_post(a, title="只属于 A")["id"]
    assert db.set_food_reaction(pid, b, "like", True) is None
    assert db.list_food_posts(a)[0]["like_count"] == 0


def test_bad_reaction_kind_raises(users) -> None:
    a, _ = users
    pid = db.add_food_post(a, title="标题")["id"]
    with pytest.raises(ValueError):
        db.set_food_reaction(pid, a, "dislike", True)


# ---------------------------------------------------------------------------- 评论

def test_comments_are_ordered_and_attributed(users) -> None:
    a, b = users
    pid = db.add_food_post(a, title="酸汤鱼")["id"]
    db.add_food_comment(pid, a, "汤底是关键")
    assert db.add_food_comment(pid, b, "别人的帖子") is None, "评论也要过属主这道关"
    db.add_food_comment(pid, a, "第二次放木姜子油")
    rows = db.list_food_comments(pid)
    assert [r["content"] for r in rows] == ["汤底是关键", "第二次放木姜子油"]
    assert {r["author"] for r in rows} == {"alice"}


def test_delete_post_takes_reactions_and_comments(users) -> None:
    a, _ = users
    pid = db.add_food_post(a, title="要删掉的笔记")["id"]
    db.set_food_reaction(pid, a, "like", True)
    db.add_food_comment(pid, a, "先留一句")
    assert db.delete_food_post(pid, a) is True
    assert db.list_food_comments(pid) == []
    with db._lock:                                       # noqa: SLF001 - 断言「真清干净」只能直接数行
        n = db._conn.execute("SELECT COUNT(*) FROM food_reactions").fetchone()[0]      # noqa: SLF001
    assert n == 0, "留下指向已删帖子的反应，排行榜就会数到幽灵内容"


def test_delete_comment_needs_both_the_comment_and_the_post_owner(users) -> None:
    a, b = users
    pid = db.add_food_post(a, title="A 的帖子")["id"]
    cid = db.add_food_comment(pid, a, "A 的评论")["id"]
    assert db.get_food_comment(cid)["post_id"] == pid
    assert db.delete_food_comment(cid, b) is False, "别人不能删我的评论"
    assert db.delete_food_comment(cid, a) is True


# -------------------------------------------------------------------------- 排行榜

def test_rankings_count_real_reactions_only(users) -> None:
    a, _ = users
    hot = db.add_food_post(a, title="人气最高")["id"]
    mid = db.add_food_post(a, title="有收藏")["id"]
    db.add_food_post(a, title="没人理")
    db.set_food_reaction(hot, a, "like", True)
    db.set_food_reaction(mid, a, "fav", True)
    db.add_food_comment(mid, a, "顺手评一句")
    assert [r["title"] for r in db.food_rankings(a, "likes")] == ["人气最高", "没人理", "有收藏"], \
        "同票按「新的在前」破平：这是瀑布流的默认排序口径，不是随手写的排序键"
    assert db.food_rankings(a, "favorites")[0]["title"] == "有收藏"
    assert db.food_rankings(a, "comments")[0]["count"] == 1
    assert [r["rank"] for r in db.food_rankings(a, "likes")] == [1, 2, 3]


def test_rankings_rejects_unknown_kind(users) -> None:
    a, _ = users
    with pytest.raises(ValueError):
        db.food_rankings(a, "hotness")


def test_delete_user_leaves_no_orphan_ugc(users) -> None:
    """删号靠 delete_user 里的显式清理：本库没开 PRAGMA foreign_keys，级联不会自己发生。"""
    a, b = users
    pid = db.add_food_post(a, title="A 的笔记")["id"]
    db.set_food_reaction(pid, a, "like", True)
    db.add_food_comment(pid, a, "A 的评论")
    db.set_food_reaction(db.add_food_post(b, title="B 的笔记")["id"], b, "fav", True)
    assert db.delete_user(a) is True
    assert db.list_food_posts(b)[0]["fav_count"] == 1, "清理不能顺手把别人的数据带走"
    with db._lock:                                       # noqa: SLF001
        for table in ("food_posts", "food_reactions", "food_comments"):
            assert db._conn.execute(f"SELECT COUNT(*) FROM {table} WHERE user_id=?",        # noqa: SLF001
                                    (a,)).fetchone()[0] == 0
