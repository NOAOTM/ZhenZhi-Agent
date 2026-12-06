import asyncio
from abc import ABC, abstractmethod
from typing import AsyncIterator


class LLMError(Exception):
    pass


class LLMTimeout(LLMError, asyncio.TimeoutError):
    """模型超时：既是 LLMError（走降级链），也是 TimeoutError（任务落 timeout 终态）。"""


class LLMAdapter(ABC):
    @abstractmethod
    async def chat(self, messages: list[dict], schema: dict | None = None,
                   stream: bool = False, **opts) -> dict:
        """返回 {role, content, reasoning, model, status}"""

    @abstractmethod
    async def stream_chat(self, messages: list[dict], **opts) -> AsyncIterator[dict]:
        """产出 {type: reasoning|content, delta}，结束产出 {type: done, model, status}"""

    @abstractmethod
    def status(self) -> dict:
        """供 /health 使用"""