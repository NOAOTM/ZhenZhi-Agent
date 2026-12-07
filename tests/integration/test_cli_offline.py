"""离线入口 `python -m app.agent.cli` 的端到端冒烟（任务书 §4 的交付物之一）。

必须用子进程跑：CLI 会把 db/storage 的单例指向它自己的 `--out` 目录，
在同一进程里跑会把后面用例的全局状态一起带走。顺带也真验了一次「不启服务就能复现」。

mock 档刻意不带 --file、关掉联网：这里要验的是链路装配与排版能不能落地，
不是模型写得好不好（那要真 Ollama，本机不保证有）。
"""
from __future__ import annotations

import io
import os
import subprocess
import sys
from pathlib import Path

import pytest

from app import pdf_report

pytestmark = pytest.mark.integration
ROOT = Path(__file__).resolve().parents[2]


def _run(out: Path, *extra: str) -> subprocess.CompletedProcess[str]:
    cmd = [sys.executable, "-m", "app.agent.cli",
           "--query", "低秩预条件能否加速大模型收敛",
           "--mock", "--no-web", "--out", str(out), *extra]
    return subprocess.run(cmd, cwd=str(ROOT / "backend"),
                          env={**os.environ, "PYTHONPATH": str(ROOT / "backend"),
                               "PYTHONIOENCODING": "utf-8"},
                          stdin=subprocess.DEVNULL,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=300)


def _text(pdf: Path) -> str:
    from pypdf import PdfReader
    return "\n".join((p.extract_text() or "") for p in PdfReader(pdf.open("rb")).pages)


def test_mock_deep_chain_writes_markdown_and_pdf(tmp_path: Path) -> None:
    out = tmp_path / "cli-out"
    proc = _run(out, "--mode", "deep")
    assert proc.returncode == 0, \
        f"退出码 {proc.returncode}\n{proc.stdout[-1500:]}\n{proc.stderr[-1500:]}"
    assert "低秩预条件能否加速大模型收敛" in (out / "report.md").read_text(encoding="utf-8")
    pdf = out / "report.pdf"
    assert pdf.is_file() and pdf.stat().st_size > 20_000
    text = _text(pdf)
    assert "真知 Agent · 深度文献分析" in text, "封面必须真的落到文件里"
    assert "本次检索未产出可用来源" in text, "mock + 关联网时没有来源，参考文献要如实说明"
    assert "产物目录" in proc.stdout and "（2 个文件）" in proc.stdout


def test_fast_mode_runs_the_pre_upgrade_five_nodes(tmp_path: Path) -> None:
    """fast 档必须真的不碰 plan/reflect——它是回滚档，多一次调用就多一份 8G 机器上的风险。"""
    out = tmp_path / "fast"
    proc = _run(out, "--mode", "fast")
    assert proc.returncode == 0, proc.stderr[-1200:]
    trace = proc.stdout.split("===== 结果 =====")[0]
    assert "[    plan]" not in trace and "[ reflect]" not in trace
    assert "[  export]" in trace and (out / "report.pdf").is_file()


def test_named_but_unavailable_engine_fails_fast(tmp_path: Path) -> None:
    """显式点名 WeasyPrint 而本机缺 pango：要立刻退出，而不是跑完几分钟再偷偷降级。"""
    if pdf_report.weasyprint_ready():
        pytest.skip("本机 WeasyPrint 可用，快速失败路径不成立")
    out = tmp_path / "e"
    proc = _run(out, "--mode", "fast", "--pdf-engine", "weasyprint")
    assert proc.returncode == 3
    assert "matplotlib" in proc.stderr, "报错要给出能用的替代引擎"
    assert not (out / "report.pdf").exists(), "校验不过就不该已经开始渲染"
