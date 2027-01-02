import json
import logging
from typing import AsyncIterator

import httpx

from ..config import Settings
from .base import LLMAdapter, LLMError
from .mock import MockAdapter
from .ollama import OllamaAdapter
from .scheduler import Scheduler

logger = logging.getLogger("keyan.llm")


class OpenAICompatAdapter(LLMAdapter):
    def __init__(self, settings: Settings):
        self.s = settings
        self.client = httpx.AsyncClient(
            trust_env=False,
            base_url=settings.openai_base_url,
            timeout=httpx.Timeout(settings.request_timeout, connect=10.0),
            headers={"Authorization": f"Bearer {settings.openai_api_key}"},
        )
        self.ok = bool(settings.openai_api_key)
        self.error = None if self.ok else "缺少 OPENAI_API_KEY"

    async def chat(self, messages: list[dict], schema: dict | None = None,
                   stream: bool = False, max_tokens: int | None = None, **opts) -> dict:
        payload = {"model": self.s.openai_model,
                   "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
                   "temperature": self.s.ollama_temperature,
                   "chat_template_kwargs": {"enable_thinking": False}}
        if max_tokens:
            payload["max_tokens"] = int(max_tokens)
        if schema is not None:
            payload["response_format"] = {"type": "json_object"}
        try:
            r = await self.client.post("/chat/completions", json=payload)
            r.raise_for_status()
            msg = r.json()["choices"][0]["message"]
            result = {"role": "assistant", "content": msg.get("content") or "",
                      "reasoning": msg.get("reasoning_content", ""),
                      "model": self.s.openai_model, "status": "openai_compat"}
            if schema is not None:
                import json
                try:
                    result["data"] = json.loads(result["content"])
                except Exception:
                    import re
                    bs=chr(92); c=re.sub(bs+bs+'(?![%s/bfnrtu])'%(chr(34)+bs+bs), bs+bs, result['content'])
                    try:
                        result["data"] = json.loads(c)
                    except Exception:
                        i=c.rfind("},")
                        if i<0: raise
                        result["data"] = json.loads(c[:i+1]+"]")
            return result
        except Exception as exc:
            self.ok = False
            self.error = str(exc)
            raise LLMError(f"openai_compat 调用失败: {exc}")

    async def stream_chat(self, messages: list[dict],
                          max_tokens: int | None = None, **opts) -> AsyncIterator[dict]:
        """真流式：逐 token 转发。此前是等整篇生成完才一次性返回，
        长文献讲解几分钟内前端 0 字、像卡死（2026-12-17 小诺实测半小时无结果）。"""
        payload = {"model": self.s.openai_model, "stream": True,
                   "messages": [{"role": m["role"], "content": m["content"]} for m in messages],
                   "temperature": self.s.ollama_temperature}
        if max_tokens:
            payload["max_tokens"] = int(max_tokens)
        got = False
        try:
            # read 超时 = 相邻数据块间隔上限：模型 90 秒不吐字就判定卡住并降级，
            # 不再无限等到任务硬超时。
            timeout = httpx.Timeout(90.0, connect=10.0)
            async with self.client.stream("POST", "/chat/completions",
                                          json=payload, timeout=timeout) as r:
                r.raise_for_status()
                async for line in r.aiter_lines():
                    line = line.strip()
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        break
                    try:
                        delta = json.loads(data)["choices"][0].get("delta") or {}
                    except Exception:
                        continue
                    if delta.get("reasoning_content"):
                        got = True
                        yield {"type": "reasoning", "delta": delta["reasoning_content"]}
                    if delta.get("content"):
                        got = True
                        yield {"type": "content", "delta": delta["content"]}
        except Exception as exc:
            self.ok = False
            self.error = str(exc)
            raise LLMError(f"openai_compat 流式调用失败: {exc}")
        if not got:
            raise LLMError("openai_compat 流式调用无内容返回")
        yield {"type": "done", "model": self.s.openai_model, "status": "openai_compat"}

    def status(self) -> dict:
        return {"adapter": "openai_compat", "model": self.s.openai_model,
                "ok": self.ok, "error": self.error}


class LLMService:
    """降级链: ollama -> 重试(适配器内) -> openai_compat(需 key) -> mock。每次降级记 warn。"""

    def __init__(self, settings: Settings):
        self.s = settings
        self.degraded_reason: str | None = None
        self.ollama: OllamaAdapter | None = None
        self.scheduler: Scheduler | None = None
        self.openai: OpenAICompatAdapter | None = None
        self.mock = MockAdapter()

        if settings.llm_mode == "ollama":
            self.ollama = OllamaAdapter(settings)
            self.scheduler = Scheduler(self.ollama, settings)
            if settings.openai_api_key:
                self.openai = OpenAICompatAdapter(settings)
        elif settings.llm_mode == "openai_compat":
            self.openai = OpenAICompatAdapter(settings)
        else:
            self.degraded_reason = "LLM_MODE=mock（显式配置）"

    async def warmup(self) -> None:
        if self.ollama:
            await self.ollama.warmup()
            if not self.ollama.ok:
                self.degraded_reason = self.ollama.error

    async def chat(self, task: str, messages: list[dict],
                   schema: dict | None = None, level: str = "standard",
                   override: str | None = None,
                   max_tokens: int | None = None) -> dict:
        if self.scheduler:
            try:
                result = await self.scheduler.chat(task, messages, schema, level, override)
                self.degraded_reason = None
                return result
            except LLMError as exc:
                logger.warning("降级: ollama 不可用 -> 下一级 (%s)", exc)
                self.degraded_reason = str(exc)
        if self.openai and self.openai.ok:
            try:
                result = await self.openai.chat(messages, schema, max_tokens=max_tokens)
                logger.warning("已降级到 openai_compat")
                self.degraded_reason = "本地模型不可用，已切换云端兼容接口"
                result["degraded_reason"] = self.degraded_reason
                return result
            except LLMError as exc:
                logger.warning("降级: openai_compat 不可用 -> mock (%s)", exc)
                self.degraded_reason = str(exc)
        self.mock.degraded_reason = self.degraded_reason or "LLM_MODE=mock"
        return await self.mock.chat(messages, schema)

    async def stream(self, task: str, messages: list[dict],
                     level: str = "standard",
                     override: str | None = None,
                     max_tokens: int | None = None) -> AsyncIterator[dict]:
        if self.scheduler:
            try:
                got_any = False
                async for ev in self.scheduler.stream(task, messages, level, override):
                    got_any = True
                    yield ev
                if got_any:
                    self.degraded_reason = None
                    return
            except LLMError as exc:
                logger.warning("流式降级: ollama 不可用 -> 下一级 (%s)", exc)
                self.degraded_reason = str(exc)
                yield {"type": "notice", "message": "本地模型暂不可用，已降级兜底"}
        if self.openai and self.openai.ok:
            try:
                async for ev in self.openai.stream_chat(messages, max_tokens=max_tokens):
                    yield ev
                return
            except LLMError as exc:
                logger.warning("流式降级: openai_compat 不可用 -> mock (%s)", exc)
                self.degraded_reason = str(exc)
        self.mock.degraded_reason = self.degraded_reason or "LLM_MODE=mock"
        async for ev in self.mock.stream_chat(messages):
            yield ev

    async def health(self) -> dict:
        if self.ollama:
            await self.ollama.ping()
            llm = self.scheduler.status()
            llm["degraded_reason"] = self.degraded_reason
            ok = self.ollama.ok
        elif self.openai:
            llm = self.openai.status()
            ok = self.openai.ok
        else:
            llm = self.mock.status()
            llm["degraded_reason"] = self.degraded_reason
            ok = False  # mock 属降级运行，不得伪装正常
        return {"ok": ok, "llm": llm}


def make_service(settings: Settings) -> LLMService:
    return LLMService(settings)
