import asyncio
import random
from typing import AsyncIterator

from .base import LLMAdapter


def _placeholder(schema: dict):
    t = schema.get("type", "object")
    if t == "object":
        return {k: _placeholder(v) for k, v in schema.get("properties", {}).items()}
    if t == "array":
        return [_placeholder(schema.get("items", {"type": "string"}))]
    if t == "number":
        return 0.0
    if t == "integer":
        return 0
    if t == "boolean":
        return False
    if t == "null":
        return None
    return "示例文本（mock）"


class MockAdapter(LLMAdapter):
    def __init__(self, degraded_reason: str = "LLM_MODE=mock"):
        self.degraded_reason = degraded_reason
        self.ok = True

    async def chat(self, messages: list[dict], schema: dict | None = None,
                   stream: bool = False, **opts) -> dict:
        await asyncio.sleep(random.uniform(0.2, 0.6))
        last_user = next((m["content"] for m in reversed(messages)
                          if m.get("role") == "user"), "")
        content = (f"【模拟响应】已收到你的请求：{last_user[:120]}\n\n"
                   f"当前为 mock 兜底模式（{self.degraded_reason}），"
                   f"回复为占位内容，不代表真实模型输出。")
        result = {"role": "assistant", "content": content,
                  "reasoning": "", "model": "mock", "status": "mock",
                  "degraded_reason": self.degraded_reason}
        if schema is not None:
            result["data"] = _placeholder(schema)
        return result

    async def stream_chat(self, messages: list[dict], **opts) -> AsyncIterator[dict]:
        result = await self.chat(messages)
        text = result["content"]
        for i in range(0, len(text), 8):
            await asyncio.sleep(0.05)
            yield {"type": "content", "delta": text[i:i + 8]}
        yield {"type": "done", "model": "mock", "status": "mock",
               "degraded_reason": self.degraded_reason}

    def status(self) -> dict:
        return {"adapter": "mock", "model": "mock", "ok": True,
                "error": None, "degraded_reason": self.degraded_reason}