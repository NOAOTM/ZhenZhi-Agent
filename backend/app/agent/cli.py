"""离线运行科研链路：不起 FastAPI、不碰生产库，把一条 query 跑成 PDF/Markdown。

用途有三个：换机器后确认依赖齐全、没有前端时排查某个节点到底崩在哪、
以及给 §3.11 的「每阶段跑测试」留一个能人工复现的入口。

    python -m app.agent.cli --query "X 方法能否加速收敛" --file paper.pdf --mock

数据隔离：本工具在 `--out` 目录里自建 sqlite 与产物目录，绝不读写 `SQLITE_PATH`
指向的正式库；`.env` 里的密钥只从环境读取，不会出现在任何输出行里。
"""
from __future__ import annotations

import argparse
import asyncio
import logging
import os
import shutil
import sys
import time
import uuid
from pathlib import Path
from typing import Any

from .. import config as config_mod
from .. import db, jobs, pdf_report, storage, web_search
from ..auth import hash_password
from ..llm import make_service
from . import research_graph as rg


class ConsoleTracker:
    """把 StepTracker 的那几个方法打到终端：离线跑也能看见每个节点的耗时与降级原因。

    只实现 `jobs` 真正会调的那几个：start/finish/skip/fail/close/beat。
    刻意不做进度条——终端宽度、编码、Windows 控制台各不相同，一串纯文本行反而好复制进 issue。
    """

    def __init__(self) -> None:
        self.t0 = time.monotonic()
        self.last_beat = 0.0

    def start(self, sid: str, msg: str = "") -> None:
        print(f"[{sid:>8}] … {self._at()} {msg}", flush=True)

    def finish(self, sid: str, msg: str = "") -> None:
        print(f"[{sid:>8}] ok  {self._at()} {msg}", flush=True)

    def skip(self, sid: str, msg: str = "") -> None:
        print(f"[{sid:>8}] skip {self._at()} {msg}", flush=True)

    def fail(self, sid: str, msg: str = "") -> None:
        print(f"[{sid:>8}] FAIL {self._at()} {msg}", file=sys.stderr, flush=True)

    def beat(self) -> None:
        """心跳：只用于让流式调用别把「慢」当成「卡死」，离线时顺带打个进度点。"""
        now = time.monotonic()
        if now - self.last_beat >= 10:
            self.last_beat = now
            print(f"        · {self._at()}", flush=True)

    def close(self, terminal: bool = False) -> None:
        if terminal:
            print(f"[  done  ] 任务已终止（全程 {self._at().strip()}）", flush=True)

    def _at(self) -> str:
        return f"t+{int(time.monotonic() - self.t0):>3d}s"


def prepare(out_dir: Path) -> str:
    """在 --out 目录里搭一套独立的 db/storage，返回一个临时用户 id。"""
    out_dir.mkdir(parents=True, exist_ok=True)
    db.init_db(str(out_dir / "cli.db"))
    storage.init(out_dir)
    storage.configure(max_upload_bytes=2 * 1024 ** 3, report_dir=str(out_dir / "reports"))
    # 随机口令只为占住 NOT NULL 列：这个用户没有任何登录路径，哈希也不会被打印
    user = db.create_user(f"cli-{uuid.uuid4().hex[:6]}", hash_password(uuid.uuid4().hex))
    return str(user["id"])


def attach_files(uid: str, paths: list[str]) -> list[str]:
    """把命令行给的文献拷进独立目录并建索引，返回 file_id 列表。

    解析失败的原件会被如实报告并跳过：离线工具的目的一半是「先看清哪一步会红」，
    静默丢文件就等于把问题留到线上。
    """
    ids: list[str] = []
    for raw in paths:
        src = Path(raw).expanduser()
        if not src.is_file():
            print(f"[attach] 跳过（文件不存在）：{src.name}", file=sys.stderr)
            continue
        ext = src.suffix.lower().lstrip(".")
        dst = storage.files_dir() / f"{uuid.uuid4().hex}.{ext}"
        shutil.copyfile(src, dst)
        rec = db.add_file(src.name, dst.stat().st_size, ext, str(dst), uid)
        try:
            storage.index_file(dict(rec), force=True)
        except Exception as exc:
            print(f"[attach] 「{src.name}」索引失败，已跳过：{type(exc).__name__}: {exc}",
                  file=sys.stderr)
            continue
        ids.append(str(rec["id"]))
        print(f"[attach] 已索引 {src.name}（{storage.human_size(dst.stat().st_size)}）")
    return ids


def build_ctx(jid: str, uid: str, service: Any, settings: Any,
              query: str, file_ids: list[str]) -> rg.RunCtx:
    """装配 RunCtx：与 jobs 里的线上路径同构，只是事件打到终端、产物落到 --out。"""

    def emit(ev: dict) -> None:
        if ev.get("type") == "notice":
            print(f"[notice ] {ev.get('message', '')}")

    async def stream(task: str, messages: list[dict], level: str, override: str | None,
                     tracker: Any, **kw: Any) -> tuple[str, str, str, str]:
        return await jobs._stream_llm(jid, service, task, messages, level, override,
                                      collect_reasoning=False, tr=tracker, **kw)

    return rg.RunCtx(jid=jid, tr=ConsoleTracker(), service=service, settings=settings,
                     uid=uid, level="deep", override=None,
                     stream=stream, emit=emit,
                     state={"query": query, "file_ids": file_ids})


def fill_defaults() -> None:
    """没有 .env 也能跑离线链路：只在环境变量缺失时填上本机可用的默认值。

    刻意不改动 `load_settings()` 的严格校验——线上少配一项就该启动失败，
    但离线工具是拿来排查问题的，不该被「你没配管理员密码」挡住。
    ADMIN_PASSWORD 用一次性随机值：这个 CLI 不启服务、没有任何登录路径，
    写死一个口令只会让人以为它能登录，还会把「密码」两个字留在源码里。
    """
    defaults = {"LLM_MODE": "mock" if not os.getenv("OLLAMA_BASE_URL") else "ollama",
                "OLLAMA_BASE_URL": "http://127.0.0.1:11434",
                "OLLAMA_MODEL": "qwen2.5:7b-q8:latest", "OLLAMA_MODEL_FAST": "qwen2.5:3b:latest",
                "ADMIN_PASSWORD": uuid.uuid4().hex}
    for k, v in defaults.items():
        os.environ.setdefault(k, v)


async def run(args: argparse.Namespace) -> int:
    fill_defaults()
    settings = config_mod.load_settings()
    settings.llm_mode = "mock" if args.mock else settings.llm_mode
    settings.research_mode = args.mode
    if args.pdf_engine:
        settings.pdf_engine = args.pdf_engine
    out_dir = Path(args.out).expanduser().resolve()
    logging.basicConfig(level=logging.INFO if args.verbose else logging.WARNING,
                        format="%(levelname)s %(name)s: %(message)s")
    if settings.llm_mode == "mock":
        print("[mode   ] LLM=mock：只验证链路与排版，报告文字是占位内容")
    jobs.configure(job_timeout_seconds=settings.job_timeout_seconds, settings=settings)
    web_search.configure(settings)
    uid = prepare(out_dir)
    db.save_prefs({"allow_web": not args.no_web}, uid)
    service = make_service(settings)
    file_ids = attach_files(uid, args.file)
    # 用真任务行拿 id：storage 的落盘路径只接受 32 位十六进制任务号（防目录穿越），
    # 而 jobs.emit 要往 job_events 里写心跳。自建 sqlite 在 --out 下，碰不到生产库。
    jid = db.create_job("research", {"query": args.query}, uid)
    ctx = build_ctx(jid, uid, service, settings, args.query, file_ids)
    try:
        st = await rg.run_research(ctx)
    finally:
        ctx.tr.close(terminal=True)
        await web_search.aclose()
    code = report(st, out_dir, jid)
    db.set_job_status(jid, "done" if code == 0 else "failed")
    return code


def report(st: rg.ResearchState, out_dir: Path, jid: str) -> int:
    """打印结论并把产物从独立目录拷到 --out 根下，方便直接打开。"""
    print("\n===== 结果 =====")
    print(f"子问题：{len(st.get('subquestions') or [])} 个"
          f" · 来源：{len(st.get('sources') or [])} 条"
          f" · 模型：{st.get('model') or '（未产出）'} / {st.get('llm_status', '')}")
    cit = st.get("citations") or {}
    if cit:
        print(f"引用自检：{'一致' if cit.get('ok') else cit.get('note') or '存在偏差'}"
              f" · 正文引用 {cit.get('cited') or []}")
    reflect = st.get("reflect") or {}
    if reflect:
        print(f"反思补写：{reflect.get('action', '')} {reflect.get('reason', '')}")
    for key in ("error", "pdf_error", "diagram_error"):
        if st.get(key):
            print(f"{key:>14}：{st[key]}", file=sys.stderr)
    moved = 0
    md = st.get("markdown") or ""
    if md:
        (out_dir / "report.md").write_text(md, encoding="utf-8")
        moved += 1
    for src in (out_dir / "artifacts" / jid, out_dir / "reports" / jid):
        if not src.is_dir():
            continue
        for f in src.iterdir():
            if f.is_file():
                shutil.copyfile(f, out_dir / f.name)
                moved += 1
    print(f"产物目录：{out_dir}（{moved} 个文件）")
    if not st.get("markdown"):
        print("未产出正文，链路失败", file=sys.stderr)
        return 1
    if not st.get("pdf_rel_path"):
        print("正文已产出，但 PDF 导出失败（详见上面的 pdf_error）", file=sys.stderr)
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.agent.cli",
                                 description="离线跑一遍科研链路（不启服务、不碰生产库）")
    ap.add_argument("--query", required=True, help="研究问题")
    ap.add_argument("--file", action="append", default=[],
                    help="本地文献，可重复；与线上一样按扩展名解析")
    ap.add_argument("--mode", choices=("fast", "deep"), default=None,
                    help="缺省跟随 RESEARCH_MODE")
    ap.add_argument("--out", default="cli-out", help="独立数据目录（自建 sqlite）")
    ap.add_argument("--no-web", action="store_true", help="不联网检索，只用文献原文")
    ap.add_argument("--mock", action="store_true", help="LLM 走 mock，只验链路")
    ap.add_argument("--pdf-engine", choices=("auto", "weasyprint", "matplotlib"), default=None)
    ap.add_argument("-v", "--verbose", action="store_true", help="打印 INFO 级日志")
    args = ap.parse_args(argv)
    fill_defaults()
    if args.mode is None:
        args.mode = config_mod.load_settings().research_mode
    if args.pdf_engine == "weasyprint" and not pdf_report.weasyprint_ready():
        print("本机 WeasyPrint 不可用（缺 pango/字体），改用 --pdf-engine matplotlib",
              file=sys.stderr)
        return 3
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
