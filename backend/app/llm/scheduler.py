import asyncio
import logging
import time
from typing import AsyncIterator

from ..config import Settings
from .base import LLMError
from .ollama import OllamaAdapter

logger = logging.getLogger("keyan.llm.scheduler")

TASK_TIER = {
    "extract": "fast",
    "classify": "fast",
    "format": "fast",
    "chat": "big",
    "reason": "big",
}

# 推理档位 -> (强制 tier 或 None 走路由表, think 开关或 None 默认)
LEVEL_MAP = {
    "instant": ("fast", False),
    "light": ("fast", True),
    "standard": (None, None),
    "deep": ("big", True),
    "research": ("big", True),
    "ultra": ("big", True),
}


class Scheduler:
    """6GB 单卡双模型调度：全局串行锁 + fast 常驻 + big 用完退位 + 抖动抑制。"""

    def __init__(self, adapter: OllamaAdapter, settings: Settings):
        self.adapter = adapter
        self.s = settings
        self.lock = asyncio.Lock()
        self.current: str | None = None
        self.last_switch = 0.0
        self.metrics = {
            "model_loaded": None,
            "switches_total": 0,
            "switch_cost_ms": 0.0,
            "cache_hits": 0,
        }

    def _model_for(self, tier: str) -> str:
        return self.s.ollama_model_fast if tier == "fast" else self.s.ollama_model

    def _keep_alive(self, tier: str) -> str:
        return self.s.ollama_keep_alive if tier == "fast" else self.s.ollama_keep_alive_big

    def _route(self, task: str, level: str, override: str | None = None) -> tuple[str, bool | None]:
        tier_override, think = LEVEL_MAP.get(level, (None, None))
        tier = override or tier_override or TASK_TIER.get(task, "big")
        return tier, think

    async def _ensure(self, tier: str) -> str:
        """调用方必须已持有 self.lock。返回实际使用的模型名。"""
        want = self._model_for(tier)
        if self.current == want:
            self.metrics["cache_hits"] += 1
            return want
        now = time.monotonic()
        if (self.current == self.s.ollama_model and tier == "fast"
                and now - self.last_switch < self.s.switch_jitter_seconds):
            logger.info("抖动抑制：%ds 内不回切 fast，继续用 %s",
                        self.s.switch_jitter_seconds, self.current)
            self.metrics["cache_hits"] += 1
            return self.current
        if self.current:
            await self.adapter.evict(self.current)
        cost = await self.adapter.load(want, self._keep_alive(tier))
        self.current = want
        self.last_switch = time.monotonic()
        self.metrics["switches_total"] += 1
        self.metrics["switch_cost_ms"] = round(cost, 1)
        self.metrics["model_loaded"] = want
        logger.info("换模 -> %s（耗时 %.0fms，keep_alive=%s）",
                    want, cost, self._keep_alive(tier))
        return want

    async def chat(self, task: str, messages: list[dict],
                   schema: dict | None = None, level: str = "standard",
                   override: str | None = None) -> dict:
        tier, think = self._route(task, level, override)
        async with self.lock:
            try:
                model = await self._ensure(tier)
            except Exception as exc:
                logger.error("加载模型失败: %s", exc)
                if tier == "big":
                    model = await self._fallback_fast()
                    tier, think = "fast", False
                else:
                    raise LLMError(f"模型加载失败: {exc}")
            try:
                return await self.adapter.chat(
                    messages, schema=schema, model=model, think=think,
                    keep_alive=self._keep_alive(tier))
            except LLMError:
                if tier == "big":
                    logger.error("大模型推理不可用，降级到 fast")
                    model = await self._fallback_fast()
                    return await self.adapter.chat(
                        messages, schema=schema, model=model, think=False,
                        keep_alive=self._keep_alive("fast"))
                raise

    async def stream(self, task: str, messages: list[dict],
                     level: str = "standard",
                     override: str | None = None) -> AsyncIterator[dict]:
        tier, think = self._route(task, level, override)
        async with self.lock:
            try:
                model = await self._ensure(tier)
            except Exception as exc:
                logger.error("加载模型失败: %s", exc)
                if tier == "big":
                    model = await self._fallback_fast()
                    tier, think = "fast", False
                    yield {"type": "notice", "message": "推理模型暂不可用，已降级到轻量模型"}
                else:
                    raise LLMError(f"模型加载失败: {exc}")
            async for ev in self.adapter.stream_chat(
                    messages, model=model, think=think,
                    keep_alive=self._keep_alive(tier)):
                yield ev

    async def _fallback_fast(self) -> str:
        try:
            if self.current and self.current != self.s.ollama_model_fast:
                await self.adapter.evict(self.current)
            await self.adapter.load(self.s.ollama_model_fast, self.s.ollama_keep_alive)
            self.current = self.s.ollama_model_fast
            self.metrics["model_loaded"] = self.current
            return self.current
        except Exception as exc:
            self.current = None
            raise LLMError(f"fast 模型也不可用: {exc}")

    def status(self) -> dict:
        st = self.adapter.status()
        st["scheduler"] = dict(self.metrics)
        return st