import json
import logging
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from typing import Any

logger = logging.getLogger("keyan.db")

_lock = threading.Lock()
_conn: sqlite3.Connection | None = None

DEFAULT_PREFS = {
    "research_mode": "deep",
    "language": "zh",
    "citation": "nature",
    "show_process": True,
    "allow_web": True,
}


def init_db(path: str) -> None:
    global _conn
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    _conn = sqlite3.connect(path, check_same_thread=False)
    _conn.row_factory = sqlite3.Row
    with _lock:
        _conn.executescript("""
        CREATE TABLE IF NOT EXISTS conversations(
            id TEXT PRIMARY KEY, module TEXT NOT NULL, title TEXT NOT NULL,
            created_at REAL NOT NULL, updated_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS messages(
            id TEXT PRIMARY KEY, conv_id TEXT NOT NULL, role TEXT NOT NULL,
            content TEXT NOT NULL, reasoning TEXT DEFAULT '',
            model TEXT DEFAULT '', status TEXT DEFAULT 'ok', created_at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_messages_conv ON messages(conv_id, created_at);
        CREATE TABLE IF NOT EXISTS prefs(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS jobs(
            id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL,
            payload TEXT NOT NULL, cancel_requested INTEGER DEFAULT 0,
            created_at REAL NOT NULL, updated_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS job_events(
            job_id TEXT NOT NULL, seq INTEGER NOT NULL, data TEXT NOT NULL,
            PRIMARY KEY(job_id, seq));
        CREATE TABLE IF NOT EXISTS files(
            id TEXT PRIMARY KEY, name TEXT NOT NULL, size INTEGER NOT NULL,
            ext TEXT NOT NULL, path TEXT NOT NULL, created_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS schedule(
            id TEXT PRIMARY KEY, title TEXT NOT NULL, weekday INTEGER NOT NULL,
            start_min INTEGER NOT NULL, end_min INTEGER NOT NULL,
            weeks TEXT DEFAULT '', location TEXT DEFAULT '', created_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS users(
            id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE,
            password_hash TEXT NOT NULL, role TEXT NOT NULL DEFAULT 'user',
            status TEXT NOT NULL DEFAULT 'active', created_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS sessions(
            token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL,
            created_at REAL NOT NULL, expires_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS user_prefs(
            user_id TEXT NOT NULL, key TEXT NOT NULL, value TEXT NOT NULL,
            PRIMARY KEY(user_id, key));
        CREATE TABLE IF NOT EXISTS step_stats(
            step TEXT PRIMARY KEY, avg_seconds REAL NOT NULL,
            n INTEGER NOT NULL DEFAULT 0, updated_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS web_cache(
            qkey TEXT PRIMARY KEY, payload TEXT NOT NULL, created_at REAL NOT NULL);
        CREATE TABLE IF NOT EXISTS images(
            id TEXT PRIMARY KEY, user_id TEXT NOT NULL, prompt TEXT NOT NULL,
            name TEXT NOT NULL, size INTEGER NOT NULL DEFAULT 0, created_at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_images_user ON images(user_id, created_at);
        /* 美食推荐 UGC：只做加法，users/jobs/files/images 的既有列一列不动。
           外键写成 REFERENCES 是为了让 schema 自己说明关系；是否强制由连接级
           PRAGMA foreign_keys 决定（本库默认不开，删用户靠 delete_user 里的显式清理，
           开了反而会让历史孤儿行把删除操作顶死）。 */
        CREATE TABLE IF NOT EXISTS food_posts(
            id TEXT PRIMARY KEY,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '',
            cover TEXT NOT NULL DEFAULT '', tags TEXT NOT NULL DEFAULT '',
            source TEXT NOT NULL DEFAULT 'ai', job_id TEXT NOT NULL DEFAULT '',
            created_at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_food_posts_user ON food_posts(user_id, created_at);
        CREATE TABLE IF NOT EXISTS food_reactions(
            post_id TEXT NOT NULL REFERENCES food_posts(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            kind TEXT NOT NULL, created_at REAL NOT NULL,
            PRIMARY KEY(post_id, user_id, kind));
        CREATE INDEX IF NOT EXISTS idx_food_reactions_post ON food_reactions(post_id, kind);
        CREATE TABLE IF NOT EXISTS food_comments(
            id TEXT PRIMARY KEY,
            post_id TEXT NOT NULL REFERENCES food_posts(id) ON DELETE CASCADE,
            user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
            content TEXT NOT NULL, created_at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_food_comments_post ON food_comments(post_id, created_at);
        """)
        for table in ("conversations", "files", "jobs", "schedule"):
            cols = [r["name"] for r in _conn.execute(f"PRAGMA table_info({table})")]
            if "user_id" not in cols:
                _conn.execute(f"ALTER TABLE {table} ADD COLUMN user_id TEXT NOT NULL DEFAULT ''")
        file_cols = [r["name"] for r in _conn.execute("PRAGMA table_info(files)")]
        for col, decl in (("pages", "INTEGER DEFAULT 0"), ("chars", "INTEGER DEFAULT 0"),
                          ("chunks", "INTEGER DEFAULT 0"), ("truncated", "INTEGER DEFAULT 0"),
                          ("index_status", "TEXT DEFAULT ''"), ("index_error", "TEXT DEFAULT ''")):
            if col not in file_cols:
                _conn.execute(f"ALTER TABLE files ADD COLUMN {col} {decl}")
        # jobs.result 承载模块十的结构化产物；放在 user_id 之后追加，避免列序错位
        job_cols = [r["name"] for r in _conn.execute("PRAGMA table_info(jobs)")]
        if "result" not in job_cols:
            _conn.execute("ALTER TABLE jobs ADD COLUMN result TEXT NOT NULL DEFAULT ''")
        _conn.commit()


def ensure_admin(username: str, password_hash: str) -> str:
    """预置管理员；把无主旧数据与旧 prefs 归到管理员名下。返回管理员 id。"""
    with _lock:
        row = _conn.execute("SELECT id FROM users WHERE role='admin' ORDER BY created_at LIMIT 1").fetchone()
        if row:
            admin_id = row["id"]
        else:
            admin_id = uuid.uuid4().hex
            _conn.execute("INSERT INTO users VALUES(?,?,?,?,?,?)",
                          (admin_id, username, password_hash, "admin", "active", time.time()))
        for table in ("conversations", "files", "jobs", "schedule"):
            _conn.execute(f"UPDATE {table} SET user_id=? WHERE user_id=''", (admin_id,))
        legacy = _conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='prefs'").fetchall()
        if legacy:
            for r in _conn.execute("SELECT key,value FROM prefs").fetchall():
                _conn.execute("INSERT INTO user_prefs(user_id,key,value) VALUES(?,?,?) "
                              "ON CONFLICT(user_id,key) DO UPDATE SET value=excluded.value",
                              (admin_id, r["key"], r["value"]))
            _conn.execute("DROP TABLE prefs")
        _conn.commit()
    return admin_id


def ping() -> bool:
    try:
        with _lock:
            _conn.execute("SELECT 1")
        return True
    except Exception:
        return False


def create_user(username: str, password_hash: str, role: str = "user") -> dict:
    uid = uuid.uuid4().hex
    now = time.time()
    with _lock:
        _conn.execute("INSERT INTO users VALUES(?,?,?,?,?,?)",
                      (uid, username, password_hash, role, "active", now))
        _conn.commit()
    return {"id": uid, "username": username, "role": role, "status": "active", "created_at": now}


def get_user(uid: str) -> dict | None:
    with _lock:
        row = _conn.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
    return dict(row) if row else None


def get_user_by_name(username: str) -> dict | None:
    with _lock:
        row = _conn.execute("SELECT * FROM users WHERE username=?", (username,)).fetchone()
    return dict(row) if row else None


def list_users() -> list[dict]:
    with _lock:
        rows = _conn.execute(
            "SELECT u.id,u.username,u.role,u.status,u.created_at,"
            "(SELECT COUNT(*) FROM conversations c WHERE c.user_id=u.id) convs,"
            "(SELECT COUNT(*) FROM files f WHERE f.user_id=u.id) files,"
            "(SELECT COUNT(*) FROM jobs j WHERE j.user_id=u.id) jobs "
            "FROM users u ORDER BY u.created_at").fetchall()
    return [dict(r) for r in rows]


def update_user(uid: str, *, status: str | None = None, role: str | None = None,
                password_hash: str | None = None) -> bool:
    sets, args = [], []
    if status is not None:
        sets.append("status=?"); args.append(status)
    if role is not None:
        sets.append("role=?"); args.append(role)
    if password_hash is not None:
        sets.append("password_hash=?"); args.append(password_hash)
    if not sets:
        return False
    args.append(uid)
    with _lock:
        cur = _conn.execute(f"UPDATE users SET {','.join(sets)} WHERE id=?", args)
        if password_hash is not None:
            _conn.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
        _conn.commit()
    return cur.rowcount > 0


def delete_user(uid: str) -> bool:
    from . import storage
    with _lock:
        cur = _conn.execute("DELETE FROM users WHERE id=?", (uid,))
        for table in ("conversations", "jobs", "schedule"):
            ids = [r["id"] for r in _conn.execute(
                f"SELECT id FROM {table} WHERE user_id=?", (uid,)).fetchall()]
            for rid in ids:
                if table == "conversations":
                    _conn.execute("DELETE FROM messages WHERE conv_id=?", (rid,))
                if table == "jobs":
                    _conn.execute("DELETE FROM job_events WHERE job_id=?", (rid,))
                    storage.purge_artifacts(rid)
                _conn.execute(f"DELETE FROM {table} WHERE id=?", (rid,))
        for r in _conn.execute("SELECT path FROM files WHERE user_id=?", (uid,)).fetchall():
            Path(r["path"]).unlink(missing_ok=True)
            Path(str(r["path"]) + ".jsonl").unlink(missing_ok=True)
        _conn.execute("DELETE FROM files WHERE user_id=?", (uid,))
        _conn.execute("DELETE FROM user_prefs WHERE user_id=?", (uid,))
        _conn.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
        # 美食 UGC：外键声明了 ON DELETE CASCADE，但本库没开 PRAGMA foreign_keys，
        # 级联不会自动发生；删号不留别人的帖子/反应/评论，否则排行榜会数到幽灵内容。
        pids = [r["id"] for r in _conn.execute(
            "SELECT id FROM food_posts WHERE user_id=?", (uid,)).fetchall()]
        if pids:
            q = ",".join("?" * len(pids))
            _conn.execute(f"DELETE FROM food_reactions WHERE post_id IN ({q})", pids)
            _conn.execute(f"DELETE FROM food_comments WHERE post_id IN ({q})", pids)
        _conn.execute("DELETE FROM food_reactions WHERE user_id=?", (uid,))
        _conn.execute("DELETE FROM food_comments WHERE user_id=?", (uid,))
        _conn.execute("DELETE FROM food_posts WHERE user_id=?", (uid,))
        _conn.commit()
    return cur.rowcount > 0


def create_session(token_hash: str, user_id: str, ttl: float) -> None:
    now = time.time()
    with _lock:
        _conn.execute("DELETE FROM sessions WHERE expires_at<?", (now,))
        _conn.execute("INSERT INTO sessions VALUES(?,?,?,?)",
                      (token_hash, user_id, now, now + ttl))
        _conn.commit()


def session_user(token_hash: str) -> dict | None:
    with _lock:
        row = _conn.execute(
            "SELECT u.* FROM sessions s JOIN users u ON u.id=s.user_id "
            "WHERE s.token_hash=? AND s.expires_at>?", (token_hash, time.time())).fetchone()
    return dict(row) if row else None


def delete_session(token_hash: str) -> None:
    with _lock:
        _conn.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash,))
        _conn.commit()


def create_conversation(module: str, title: str, user_id: str) -> str:
    cid = uuid.uuid4().hex
    now = time.time()
    with _lock:
        _conn.execute("INSERT INTO conversations VALUES(?,?,?,?,?,?)",
                      (cid, module, title[:60], now, now, user_id))
        _conn.commit()
    return cid


def list_conversations(module: str | None = None, user_id: str = "") -> list[dict]:
    with _lock:
        if module:
            rows = _conn.execute(
                "SELECT id,module,title,updated_at FROM conversations "
                "WHERE module=? AND user_id=? ORDER BY updated_at DESC LIMIT 50",
                (module, user_id)).fetchall()
        else:
            rows = _conn.execute(
                "SELECT id,module,title,updated_at FROM conversations "
                "WHERE user_id=? ORDER BY updated_at DESC LIMIT 50", (user_id,)).fetchall()
    return [dict(r) for r in rows]


def get_conversation(cid: str) -> dict | None:
    with _lock:
        row = _conn.execute("SELECT * FROM conversations WHERE id=?", (cid,)).fetchone()
        if not row:
            return None
        msgs = _conn.execute(
            "SELECT role,content,reasoning,model,status,created_at FROM messages "
            "WHERE conv_id=? ORDER BY created_at", (cid,)).fetchall()
    conv = dict(row)
    conv["messages"] = [dict(m) for m in msgs]
    return conv


def delete_conversation(cid: str) -> bool:
    with _lock:
        cur = _conn.execute("DELETE FROM conversations WHERE id=?", (cid,))
        _conn.execute("DELETE FROM messages WHERE conv_id=?", (cid,))
        _conn.commit()
    return cur.rowcount > 0


def add_message(conv_id: str, role: str, content: str,
                reasoning: str = "", model: str = "", status: str = "ok") -> None:
    now = time.time()
    with _lock:
        _conn.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?)",
                      (uuid.uuid4().hex, conv_id, role, content, reasoning,
                       model, status, now))
        _conn.execute("UPDATE conversations SET updated_at=? WHERE id=?", (now, conv_id))
        _conn.commit()


def history_for_llm(cid: str, limit: int = 12) -> list[dict]:
    with _lock:
        rows = _conn.execute(
            "SELECT role,content FROM messages WHERE conv_id=? "
            "ORDER BY created_at DESC LIMIT ?", (cid, limit)).fetchall()
    return [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]


def get_prefs(user_id: str) -> dict:
    with _lock:
        rows = _conn.execute("SELECT key,value FROM user_prefs WHERE user_id=?",
                             (user_id,)).fetchall()
    stored = {r["key"]: json.loads(r["value"]) for r in rows}
    return {**DEFAULT_PREFS, **stored}


def save_prefs(prefs: dict, user_id: str) -> dict:
    with _lock:
        for k, v in prefs.items():
            _conn.execute("INSERT INTO user_prefs(user_id,key,value) VALUES(?,?,?) "
                          "ON CONFLICT(user_id,key) DO UPDATE SET value=excluded.value",
                          (user_id, k, json.dumps(v, ensure_ascii=False)))
        _conn.commit()
    return get_prefs(user_id)


def create_job(kind: str, payload: dict, user_id: str) -> str:
    jid = uuid.uuid4().hex
    now = time.time()
    with _lock:
        # 显式列名：jobs 表靠 ALTER 追加 user_id / result，位置式 INSERT 会错位
        _conn.execute("INSERT INTO jobs(id,kind,status,payload,cancel_requested,"
                      "created_at,updated_at,user_id) VALUES(?,?,?,?,?,?,?,?)",
                      (jid, kind, "running", json.dumps(payload, ensure_ascii=False),
                       0, now, now, user_id))
        _conn.commit()
    return jid


def get_job(jid: str) -> dict | None:
    with _lock:
        row = _conn.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
    if not row:
        return None
    job = dict(row)
    job["payload"] = json.loads(job["payload"])
    return job


def list_jobs(status: str | None = None, kind: str | None = None, limit: int = 50,
              user_id: str | None = None,
              conversation_id: str | None = None) -> list[dict]:
    """conversation_id 存在 payload JSON 里，取回后在内存过滤，避免依赖 SQLite 的 JSON1。"""
    sql = "SELECT id,kind,status,payload,created_at,updated_at FROM jobs"
    conds: list[str] = []
    args: list = []
    if user_id is not None:
        conds.append("user_id=?"); args.append(user_id)
    if status:
        conds.append("status=?"); args.append(status)
    if kind:
        conds.append("kind=?"); args.append(kind)
    if conds:
        sql += " WHERE " + " AND ".join(conds)
    sql += " ORDER BY created_at DESC LIMIT ?"
    # 按会话过滤时先多取一些，否则 LIMIT 会先截断再筛，命中不到较早的任务
    args.append(max(1, min(limit, 200)) * (20 if conversation_id else 1))
    with _lock:
        rows = _conn.execute(sql, args).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        try:
            d["payload"] = json.loads(d["payload"]) if d.get("payload") else {}
        except Exception:
            d["payload"] = {}
        out.append(d)
    if conversation_id:
        out = [d for d in out
               if d["payload"].get("conversation_id") == conversation_id][:max(1, min(limit, 200))]
    return out


def set_job_status(jid: str, status: str) -> None:
    with _lock:
        _conn.execute("UPDATE jobs SET status=?, updated_at=? WHERE id=?",
                      (status, time.time(), jid))
        _conn.commit()


def set_job_conversation(jid: str, cid: str) -> None:
    """research 任务是先建任务、后建会话的，把 cid 回填进 payload 才能按会话找回报告。"""
    with _lock:
        row = _conn.execute("SELECT payload FROM jobs WHERE id=?", (jid,)).fetchone()
        if not row:
            return
        try:
            payload = json.loads(row["payload"]) if row["payload"] else {}
        except Exception:
            payload = {}
        if not isinstance(payload, dict) or payload.get("conversation_id") == cid:
            return
        payload["conversation_id"] = cid
        _conn.execute("UPDATE jobs SET payload=?, updated_at=? WHERE id=?",
                      (json.dumps(payload, ensure_ascii=False), time.time(), jid))
        _conn.commit()


def set_job_result(jid: str, result: dict) -> None:
    """模块十：任务的结构化产物（markdown / mermaid / pdf_url …）落库，供 /result 轮询。"""
    with _lock:
        _conn.execute("UPDATE jobs SET result=?, updated_at=? WHERE id=?",
                      (json.dumps(result, ensure_ascii=False), time.time(), jid))
        _conn.commit()


def job_result(jid: str) -> dict:
    with _lock:
        row = _conn.execute("SELECT result FROM jobs WHERE id=?", (jid,)).fetchone()
    if not row or not row["result"]:
        return {}
    try:
        data = json.loads(row["result"])
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def prune_jobs_result(max_age_hours: float) -> int:
    """报告文件按 REPORT_RETAIN_HOURS 清掉后，库里的 pdf_url 也一起失效，避免死链。"""
    cutoff = time.time() - max(0.0, max_age_hours) * 3600.0
    with _lock:
        rows = _conn.execute(
            "SELECT id,result FROM jobs WHERE result LIKE '%pdf_url%' AND updated_at<?",
            (cutoff,)).fetchall()
        n = 0
        for r in rows:
            try:
                data = json.loads(r["result"])
            except Exception as exc:      # 历史脏数据：记一笔继续，不让一行坏 JSON 挡住清理
                logger.warning("任务 %s 的 result 不是合法 JSON，跳过清理：%s", r["id"], exc)
                continue
            if isinstance(data, dict) and data.get("pdf_url"):
                data["pdf_url"] = ""
                data["pdf_expired"] = True
                data["pdf_error"] = "报告 PDF 已按保留策略（REPORT_RETAIN_HOURS）自动清理，正文仍可查阅"
                _conn.execute("UPDATE jobs SET result=? WHERE id=?",
                              (json.dumps(data, ensure_ascii=False), r["id"]))
                n += 1
        _conn.commit()
    return n


def request_cancel(jid: str) -> bool:
    with _lock:
        cur = _conn.execute("UPDATE jobs SET cancel_requested=1 WHERE id=? AND status='running'",
                            (jid,))
        _conn.commit()
    return cur.rowcount > 0


def cancel_requested(jid: str) -> bool:
    with _lock:
        row = _conn.execute("SELECT cancel_requested FROM jobs WHERE id=?", (jid,)).fetchone()
    return bool(row and row["cancel_requested"])


def add_job_event(jid: str, data: dict) -> int:
    with _lock:
        seq = _conn.execute("SELECT COALESCE(MAX(seq),0)+1 FROM job_events WHERE job_id=?",
                            (jid,)).fetchone()[0]
        _conn.execute("INSERT INTO job_events VALUES(?,?,?)",
                      (jid, seq, json.dumps(data, ensure_ascii=False)))
        _conn.execute("UPDATE jobs SET updated_at=? WHERE id=?", (time.time(), jid))
        _conn.commit()
    return seq


def job_events_from(jid: str, start: int) -> list[dict]:
    with _lock:
        rows = _conn.execute(
            "SELECT seq,data FROM job_events WHERE job_id=? AND seq>=? ORDER BY seq",
            (jid, start)).fetchall()
    return [{"seq": r["seq"], **json.loads(r["data"])} for r in rows]


FILE_FIELDS = ("id,name,size,ext,created_at,user_id,pages,chars,chunks,truncated,"
               "index_status,index_error")


def add_file(name: str, size: int, ext: str, path: str, user_id: str) -> dict:
    fid = uuid.uuid4().hex
    now = time.time()
    with _lock:
        _conn.execute("INSERT INTO files(id,name,size,ext,path,created_at,user_id) "
                      "VALUES(?,?,?,?,?,?,?)", (fid, name, size, ext, path, now, user_id))
        _conn.commit()
    return {"id": fid, "name": name, "size": size, "ext": ext, "created_at": now,
            "path": path, "pages": 0, "chars": 0, "chunks": 0, "truncated": 0,
            "index_status": "", "index_error": ""}


def update_file_index(fid: str, **fields) -> None:
    cols = [k for k in fields if k in ("pages", "chars", "chunks", "truncated",
                                       "index_status", "index_error")]
    if not cols:
        return
    sets = ",".join(f"{c}=?" for c in cols)
    with _lock:
        _conn.execute(f"UPDATE files SET {sets} WHERE id=?", [fields[c] for c in cols] + [fid])
        _conn.commit()


def list_files(user_id: str) -> list[dict]:
    with _lock:
        rows = _conn.execute(
            f"SELECT {FILE_FIELDS} FROM files WHERE user_id=? "
            "ORDER BY created_at DESC LIMIT 200", (user_id,)
        ).fetchall()
    return [dict(r) for r in rows]


def get_file(fid: str) -> dict | None:
    with _lock:
        row = _conn.execute(f"SELECT {FILE_FIELDS},path FROM files WHERE id=?", (fid,)).fetchone()
    return dict(row) if row else None


def delete_file(fid: str) -> bool:
    with _lock:
        row = _conn.execute("SELECT path FROM files WHERE id=?", (fid,)).fetchone()
        cur = _conn.execute("DELETE FROM files WHERE id=?", (fid,))
        _conn.commit()
    if row:
        Path(row["path"]).unlink(missing_ok=True)
        Path(str(row["path"]) + ".jsonl").unlink(missing_ok=True)
    return cur.rowcount > 0


def list_schedule(user_id: str) -> list[dict]:
    with _lock:
        rows = _conn.execute("SELECT * FROM schedule WHERE user_id=? ORDER BY weekday, start_min",
                             (user_id,)).fetchall()
    return [dict(r) for r in rows]


def get_schedule(sid: str) -> dict | None:
    with _lock:
        row = _conn.execute("SELECT * FROM schedule WHERE id=?", (sid,)).fetchone()
    return dict(row) if row else None


def add_schedule(item: dict, user_id: str) -> dict:
    sid = uuid.uuid4().hex
    now = time.time()
    with _lock:
        _conn.execute("INSERT INTO schedule VALUES(?,?,?,?,?,?,?,?,?)",
                      (sid, item["title"], item["weekday"], item["start_min"],
                       item["end_min"], item.get("weeks", ""), item.get("location", ""),
                       now, user_id))
        _conn.commit()
    return {**item, "id": sid, "created_at": now}


def update_schedule(sid: str, item: dict) -> bool:
    with _lock:
        cur = _conn.execute(
            "UPDATE schedule SET title=?, weekday=?, start_min=?, end_min=?, weeks=?, location=? "
            "WHERE id=?",
            (item["title"], item["weekday"], item["start_min"], item["end_min"],
             item.get("weeks", ""), item.get("location", ""), sid))
        _conn.commit()
    return cur.rowcount > 0


def delete_schedule(sid: str) -> bool:
    with _lock:
        cur = _conn.execute("DELETE FROM schedule WHERE id=?", (sid,))
        _conn.commit()
    return cur.rowcount > 0


def usage_stats(user_id: str) -> dict:
    with _lock:
        convs = _conn.execute("SELECT COUNT(*) c FROM conversations WHERE user_id=?",
                              (user_id,)).fetchone()["c"]
        msgs = _conn.execute(
            "SELECT COUNT(*) c FROM messages m JOIN conversations c ON c.id=m.conv_id "
            "WHERE c.user_id=?", (user_id,)).fetchone()["c"]
        chars = _conn.execute(
            "SELECT COALESCE(SUM(LENGTH(m.content)+LENGTH(m.reasoning)),0) c FROM messages m "
            "JOIN conversations c ON c.id=m.conv_id WHERE c.user_id=?", (user_id,)).fetchone()["c"]
        by_module = [dict(r) for r in _conn.execute(
            "SELECT module, COUNT(*) c FROM conversations WHERE user_id=? GROUP BY module",
            (user_id,)).fetchall()]
        jobs_done = _conn.execute(
            "SELECT COUNT(*) c FROM jobs WHERE status='done' AND user_id=?",
            (user_id,)).fetchone()["c"]
        files_n = _conn.execute("SELECT COUNT(*) c FROM files WHERE user_id=?",
                                (user_id,)).fetchone()["c"]
    return {
        "conversations": convs,
        "messages": msgs,
        "tokens_est": int(chars * 0.7),
        "by_module": by_module,
        "jobs_done": jobs_done,
        "files": files_n,
    }


# ------------------------------------------------------------------ 步骤耗时统计

def record_step_cost(step: str, seconds: float, alpha: float = 0.3) -> None:
    """指数平滑记录某步骤的真实耗时，供后续任务估算 ETA。异常样本忽略。"""
    if not step or not (0.05 <= seconds <= 900.0):
        return
    with _lock:
        row = _conn.execute("SELECT avg_seconds, n FROM step_stats WHERE step=?",
                            (step,)).fetchone()
        avg = seconds if row is None else alpha * seconds + (1 - alpha) * row["avg_seconds"]
        n = (row["n"] if row else 0) + 1
        _conn.execute(
            "INSERT INTO step_stats(step, avg_seconds, n, updated_at) VALUES(?,?,?,?) "
            "ON CONFLICT(step) DO UPDATE SET avg_seconds=excluded.avg_seconds, "
            "n=excluded.n, updated_at=excluded.updated_at",
            (step, round(avg, 3), n, time.time()))
        _conn.commit()


def step_stats() -> dict[str, float]:
    """返回 {step_id: 平均秒数}；样本少于 3 次时不采信，交给调用方的静态估算。"""
    try:
        with _lock:
            rows = _conn.execute(
                "SELECT step, avg_seconds FROM step_stats WHERE n>=3").fetchall()
        return {r["step"]: float(r["avg_seconds"]) for r in rows}
    except sqlite3.Error:
        return {}


# ------------------------------------------------------------------ 联网检索缓存
# Tavily 免费额度约 1000 credits/月：同一 query 命中缓存就不再真联网。

def web_cache_get(qkey: str, ttl_seconds: float) -> dict | None:
    """ttl_seconds<=0 表示不缓存（SEARCH_CACHE_HOURS=0），一律当未命中。"""
    if ttl_seconds <= 0:
        return None
    try:
        with _lock:
            row = _conn.execute("SELECT payload, created_at FROM web_cache WHERE qkey=?",
                                (qkey,)).fetchone()
        if not row:
            return None
        if time.time() - row["created_at"] > ttl_seconds:
            return None
        data = json.loads(row["payload"])
        return data if isinstance(data, dict) else None
    except (sqlite3.Error, ValueError):
        return None


def web_cache_put(qkey: str, payload: dict) -> None:
    if not qkey:
        return
    with _lock:
        _conn.execute("INSERT OR REPLACE INTO web_cache(qkey, payload, created_at) VALUES(?,?,?)",
                      (qkey, json.dumps(payload, ensure_ascii=False), time.time()))
        _conn.commit()


def web_cache_purge(ttl_seconds: float) -> int:
    """清掉过期缓存行，返回删除条数。ttl_seconds<=0 表示不保留任何缓存，整表清空。"""
    with _lock:
        if ttl_seconds <= 0:
            cur = _conn.execute("DELETE FROM web_cache")
        else:
            cur = _conn.execute("DELETE FROM web_cache WHERE created_at < ?",
                                (time.time() - ttl_seconds,))
        _conn.commit()
        return cur.rowcount


# ------------------------------------------------------------------ 文生图历史

def add_image(user_id: str, prompt: str, name: str, size: int) -> dict:
    iid = uuid.uuid4().hex
    now = time.time()
    with _lock:
        _conn.execute("INSERT INTO images(id, user_id, prompt, name, size, created_at) "
                      "VALUES(?,?,?,?,?,?)", (iid, user_id, prompt[:2000], name, size, now))
        _conn.commit()
    return {"id": iid, "user_id": user_id, "prompt": prompt[:2000], "name": name,
            "size": size, "created_at": now}


def list_images(user_id: str, limit: int = 24) -> list[dict]:
    with _lock:
        rows = _conn.execute("SELECT * FROM images WHERE user_id=? ORDER BY created_at DESC LIMIT ?",
                             (user_id, int(limit))).fetchall()
    return [dict(r) for r in rows]


def get_image(iid: str) -> dict | None:
    with _lock:
        row = _conn.execute("SELECT * FROM images WHERE id=?", (iid,)).fetchone()
    return dict(row) if row else None


def delete_image(iid: str, user_id: str) -> bool:
    with _lock:
        cur = _conn.execute("DELETE FROM images WHERE id=? AND user_id=?", (iid, user_id))
        _conn.commit()
        return cur.rowcount > 0


# ------------------------------------------------------- 美食推荐 UGC（发布/点赞/收藏/评论）
#
# 三张新表只做加法：users/jobs/files/images 一列没动，关系靠外键声明。
# 内容按账户隔离——A 的推荐与笔记不会出现在 B 的瀑布流里（侧栏承诺的就是「数据按账户隔离」，
# 要做跨用户分享得先有审核与可见性模型，那不是几张表能顺手带出来的）。

FOOD_REACTION_KINDS = ("like", "fav")


def add_food_post(user_id: str, *, title: str, body: str = "", cover: str = "",
                  tags: str = "", source: str = "ai", job_id: str = "") -> dict:
    pid, now = uuid.uuid4().hex, time.time()
    with _lock:
        _conn.execute(
            "INSERT INTO food_posts(id, user_id, title, body, cover, tags, source, job_id, created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?)",
            (pid, user_id, title[:120], body[:8000], cover[:200], tags[:200],
             source if source in ("ai", "user") else "user", job_id[:64], now))
        _conn.commit()
    return {"id": pid, "user_id": user_id, "title": title[:120], "body": body[:8000],
            "cover": cover[:200], "tags": tags[:200], "source": source, "job_id": job_id,
            "created_at": now}


def get_food_post(pid: str) -> dict | None:
    with _lock:
        row = _conn.execute("SELECT * FROM food_posts WHERE id=?", (pid,)).fetchone()
    return dict(row) if row else None


def delete_food_post(pid: str, user_id: str) -> bool:
    """删笔记连带删它的点赞与评论：留下没人认领的反应，排行榜就会数到已经不存在的帖子。"""
    with _lock:
        cur = _conn.execute("DELETE FROM food_posts WHERE id=? AND user_id=?", (pid, user_id))
        if cur.rowcount:
            _conn.execute("DELETE FROM food_reactions WHERE post_id=?", (pid,))
            _conn.execute("DELETE FROM food_comments WHERE post_id=?", (pid,))
        _conn.commit()
        return cur.rowcount > 0


def list_food_posts(user_id: str, *, tag: str = "", q: str = "",
                    limit: int = 30, offset: int = 0) -> list[dict]:
    """瀑布流一屏的数据：帖子本体 + 四个计数 + 「我点过没有」。计数用子查询而不是先查 ID 再数，
    是为了让排序（按点赞数）和分页在同一条 SQL 里成立。"""
    sql = ["SELECT p.*, "
           "(SELECT COUNT(*) FROM food_reactions r WHERE r.post_id=p.id AND r.kind='like') AS like_count,",
           "(SELECT COUNT(*) FROM food_reactions r WHERE r.post_id=p.id AND r.kind='fav') AS fav_count,",
           "(SELECT COUNT(*) FROM food_comments c WHERE c.post_id=p.id) AS comment_count,",
           "(SELECT COUNT(*) FROM food_reactions m WHERE m.post_id=p.id AND m.kind='like' AND m.user_id=?) AS i_liked,",
           "(SELECT COUNT(*) FROM food_reactions m WHERE m.post_id=p.id AND m.kind='fav' AND m.user_id=?) AS i_faved ",
           "FROM food_posts p WHERE p.user_id=?"]
    args: list[Any] = [user_id, user_id, user_id]
    if tag:
        sql.append("AND p.tags LIKE ?")
        args.append(f"%{tag}%")
    if q:
        sql.append("AND (p.title LIKE ? OR p.body LIKE ?)")
        args += [f"%{q}%", f"%{q}%"]
    sql.append("ORDER BY p.created_at DESC LIMIT ? OFFSET ?")
    args += [max(1, min(int(limit), 100)), max(0, int(offset))]
    with _lock:
        rows = _conn.execute(" ".join(sql), args).fetchall()
    return [_food_row(r) for r in rows]


def _food_row(r: sqlite3.Row) -> dict:
    d = dict(r)
    for k in ("i_liked", "i_faved"):
        d[k] = bool(d.get(k))
    for k in ("like_count", "fav_count", "comment_count"):
        d[k] = int(d.get(k) or 0)
    return d


def set_food_reaction(post_id: str, user_id: str, kind: str, on: bool) -> dict | None:
    """点赞/收藏是幂等的开关，不是「点一次加一票」：重复点同一边不会把计数刷上去。
    返回该帖最新计数；帖子不属于这个用户时返回 None（路由翻 404）。"""
    if kind not in FOOD_REACTION_KINDS:
        raise ValueError(f"kind 只能是 {FOOD_REACTION_KINDS} 之一")
    with _lock:
        own = _conn.execute("SELECT id FROM food_posts WHERE id=? AND user_id=?",
                            (post_id, user_id)).fetchone()
        if not own:
            return None
        if on:
            _conn.execute("INSERT OR IGNORE INTO food_reactions(post_id, user_id, kind, created_at)"
                          " VALUES(?,?,?,?)", (post_id, user_id, kind, time.time()))
        else:
            _conn.execute("DELETE FROM food_reactions WHERE post_id=? AND user_id=? AND kind=?",
                          (post_id, user_id, kind))
        _conn.commit()
        counts = {k: int(_conn.execute(
            "SELECT COUNT(*) FROM food_reactions WHERE post_id=? AND kind=?", (post_id, k)
        ).fetchone()[0]) for k in FOOD_REACTION_KINDS}
    return {"post_id": post_id, "kind": kind, "on": bool(on),
            "like_count": counts["like"], "fav_count": counts["fav"]}


def add_food_comment(post_id: str, user_id: str, content: str) -> dict | None:
    cid, now = uuid.uuid4().hex, time.time()
    with _lock:
        own = _conn.execute("SELECT id FROM food_posts WHERE id=? AND user_id=?",
                            (post_id, user_id)).fetchone()
        if not own:
            return None
        _conn.execute("INSERT INTO food_comments(id, post_id, user_id, content, created_at)"
                      " VALUES(?,?,?,?,?)", (cid, post_id, user_id, content[:2000], now))
        _conn.commit()
    return {"id": cid, "post_id": post_id, "user_id": user_id, "content": content[:2000],
            "created_at": now, "author": (get_user(user_id) or {}).get("username", "")}


def list_food_comments(post_id: str) -> list[dict]:
    with _lock:
        rows = _conn.execute(
            "SELECT c.*, u.username AS author FROM food_comments c "
            "LEFT JOIN users u ON u.id=c.user_id WHERE c.post_id=? ORDER BY c.created_at ASC",
            (post_id,)).fetchall()
    return [{**dict(r), "content": r["content"][:2000]} for r in rows]


def get_food_comment(cid: str) -> dict | None:
    """路由删评论前要先确认这条评论属于哪篇笔记（笔记得是本人发的）。"""
    with _lock:
        row = _conn.execute("SELECT id, post_id, user_id FROM food_comments WHERE id=?",
                            (cid,)).fetchone()
    return dict(row) if row else None


def delete_food_comment(cid: str, user_id: str) -> bool:
    with _lock:
        cur = _conn.execute("DELETE FROM food_comments WHERE id=? AND user_id=?", (cid, user_id))
        _conn.commit()
        return cur.rowcount > 0


def food_rankings(user_id: str, kind: str = "likes", limit: int = 8) -> list[dict]:
    """排行榜只有一种算法：数真实反应，不读模型随口报的「人气」。"""
    order = {"likes": "like_count", "favorites": "fav_count", "comments": "comment_count"}
    if kind not in order:
        raise ValueError(f"kind 只能是 {tuple(order)} 之一")
    rows = list_food_posts(user_id, limit=100)
    picked = sorted(rows, key=lambda r: (-r[order[kind]], -r["created_at"]))[:max(1, min(int(limit), 50))]
    return [{"rank": i + 1, "id": r["id"], "title": r["title"],
             "count": r[order[kind]], "tags": r["tags"]} for i, r in enumerate(picked)]

