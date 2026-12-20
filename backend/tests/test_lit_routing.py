import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import jobs, lit_logic


def test_chat_with_paper_and_ppt_routes_to_lit_guide(monkeypatch):
    monkeypatch.setattr(jobs.db, "get_file", lambda fid: {
        "id": fid, "user_id": "u1", "ext": "pdf", "name": "paper.pdf"})
    routed = jobs._route_chat_to_lit("u1", {
        "message": "根据这篇文献生成详细讲义和PPT",
        "file_ids": ["f1"], "conversation_id": "c1", "module": "agent",
        "reasoning_level": "standard", "model_override": None})
    assert routed and routed["file_id"] == "f1"
    assert routed["conversation_id"] == "c1"
    assert routed["routed_from"] == "chat"


def test_plain_attachment_question_stays_chat(monkeypatch):
    monkeypatch.setattr(jobs.db, "get_file", lambda fid: {
        "id": fid, "user_id": "u1", "ext": "pdf", "name": "paper.pdf"})
    assert jobs._route_chat_to_lit("u1", {
        "message": "第3页的温度是多少？", "file_ids": ["f1"]}) is None


def test_coverage_batches_include_every_chunk_once():
    chunks = [{"i": i, "page": i // 2 + 1, "tokens": 2000,
               "text": f"chunk-{i}"} for i in range(17)]
    batches = lit_logic.coverage_batches(chunks, budget_tokens=6500)
    flat = [c["i"] for batch in batches for c in batch]
    assert flat == list(range(17))
    assert len(batches) == 6


def test_small_paper_context_is_full_text():
    chunks = [{"i": i, "page": i + 1, "tokens": 100,
               "text": f"PAGE-{i + 1}-ONLY"} for i in range(5)]
    ctx = lit_logic.argument_context(chunks, budget_tokens=9000)
    assert "文献全文" in ctx
    for i in range(5):
        assert f"PAGE-{i + 1}-ONLY" in ctx
