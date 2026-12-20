"""OpenAI 兼容适配器真流式测试：逐 token 转发、max_tokens 透传。"""
import asyncio
import json
import sys
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.config import Settings  # noqa: E402
from app.llm import OpenAICompatAdapter  # noqa: E402


def _adapter(handler):
    s = Settings(llm_mode="openai_compat", openai_base_url="https://x.test/v1",
                 openai_api_key="k", openai_model="m", admin_password="12345678")
    a = OpenAICompatAdapter(s)
    a.client = httpx.AsyncClient(base_url="https://x.test/v1",
                                 transport=httpx.MockTransport(handler))
    return a


def test_stream_chat_yields_tokens_incrementally():
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        body = "\n".join([
            'data: {"choices":[{"delta":{"reasoning_content":"想"}}]}',
            'data: {"choices":[{"delta":{"content":"你"}}]}',
            'data: {"choices":[{"delta":{"content":"好"}}]}',
            "data: [DONE]", ""])
        return httpx.Response(200, text=body,
                              headers={"content-type": "text/event-stream"})

    async def run():
        a = _adapter(handler)
        return [ev async for ev in a.stream_chat(
            [{"role": "user", "content": "hi"}], max_tokens=6000)]

    evs = asyncio.run(run())
    assert seen["stream"] is True and seen["max_tokens"] == 6000
    assert [e["delta"] for e in evs if e["type"] == "content"] == ["你", "好"]
    assert evs[-1]["type"] == "done"
