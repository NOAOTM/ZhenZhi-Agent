import asyncio
import json
import logging
import re
import time
from pathlib import Path
from typing import AsyncIterator

import httpx
import json5
import jsonschema

from ..config import Settings
from .base import LLMAdapter, LLMError
from .repair import repair_json, strip_think_noise

logger = logging.getLogger("keyan.llm.ollama")

_THINK_BLOCK_RE = re.compile(r"<think>[\s\S]*?</think>")


def _est_tokens(text: str) -> int:
    return max(1, int(len(text) * 0.7))


class OllamaAdapter(LLMAdapter):
    def __init__(self, settings: Settings, dump_dir: str = "/data"):
        self.s = settings
        headers = {}
        if settings.ollama_api_key:
            headers["Authorization"] = f"Bearer {settings.ollama_api_key}"
        self.client = httpx.AsyncClient(
            base_url=settings.ollama_base_url,
            timeout=httpx.Timeout(settings.request_timeout, connect=10.0),
            headers=headers,
        )
        self.ok = False
        self.error: str | None = None
        self.dump_dir = Path(dump_dir)

    # ---------- 生命周期 ----------
    async def warmup(self) -> None:
        try:
            r = await self.client.post("/api/generate", json={
                "model": self.s.ollama_model_fast,
                "prompt": "",
                "keep_alive": self.s.ollama_keep_alive,
            })
            r.raise_for_status()
            self.ok = True
            self.error = None
            logger.info("LLM warmed up: %s 常驻显存 (keep_alive=%s)",
                        self.s.ollama_model_fast, self.s.ollama_keep_alive)
        except Exception as exc:
            self.ok = False
            self.error = f"warmup 失败: {exc}"
            logger.error("LLM warmup 失败，退回 mock 兜底: %s", exc)

    async def ping(self) -> bool:
        try:
            r = await self.client.get("/api/tags", timeout=5.0)
            self.ok = r.status_code == 200
            if self.ok:
                self.error = None
            return self.ok
        except Exception as exc:
            self.ok = False
            self.error = str(exc)
            return False

    async def evict(self, model: str) -> None:
        try:
            await self.client.post("/api/generate",
                                   json={"model": model, "prompt": "", "keep_alive": 0},
                                   timeout=30.0)
            logger.info("已主动卸载模型 %s（避免瞬时双载）", model)
        except Exception as exc:
            logger.warning("卸载模型 %s 失败: %s", model, exc)

    async def load(self, model: str, keep_alive: str) -> float:
        t0 = time.monotonic()
        r = await self.client.post("/api/generate",
                                   json={"model": model, "prompt": "", "keep_alive": keep_alive})
        r.raise_for_status()
        return (time.monotonic() - t0) * 1000

    # ---------- 预算守卫 ----------
    def _trim(self, messages: list[dict]) -> tuple[list[dict], bool]:
        budget = self.s.prompt_token_budget
        total = sum(_est_tokens(m.get("content", "")) for m in messages)
        if total <= budget:
            return messages, False
        logger.warning("prompt 约 %d tokens 超预算 %d，主动截断历史", total, budget)
        out = [dict(m) for m in messages]
        # 保留 system 与最后一条用户消息，从最旧的历史开始截断
        protected = {i for i, m in enumerate(out) if m["role"] == "system"}
        protected.add(len(out) - 1)
        for i in range(len(out)):
            if total <= budget:
                break
            if i in protected:
                continue
            content = out[i].get("content", "")
            freed = _est_tokens(content)
            out[i]["content"] = "[历史内容因预算截断]"
            total -= freed - _est_tokens(out[i]["content"])
        if total > budget:
            last = out[-1]
            allow_chars = int(budget / 0.7) - sum(
                _est_tokens(m.get("content", "")) for m in out[:-1])
            keep = max(200, allow_chars)
            if len(last.get("content", "")) > keep:
                last["content"] = last["content"][:keep] + "\n[输入过长，已按预算截断]"
        return out, True

    # ---------- 输出解包 ----------
    @staticmethod
    def _unpack(message: dict) -> tuple[str, str]:
        reasoning = message.get("thinking") or message.get("reasoning_content") or ""
        content = message.get("content", "") or ""
        cleaned, extra = strip_think_noise(content)
        if extra:
            reasoning = (reasoning + "\n" + extra).strip()
        return cleaned, reasoning.strip()

    def _options(self, num_ctx: int | None = None) -> dict:
        return {
            "temperature": self.s.ollama_temperature,
            "num_ctx": num_ctx or self.s.ollama_num_ctx,
            "top_p": self.s.ollama_top_p,
            "repeat_penalty": self.s.ollama_repeat_penalty,
        }

    def _dump_failure(self, raw: str) -> None:
        try:
            self.dump_dir.mkdir(parents=True, exist_ok=True)
            with open(self.dump_dir / "llm_failures.log", "a", encoding="utf-8") as f:
                f.write(f"--- {time.strftime('%Y-%m-%d %H:%M:%S')} ---\n{raw}\n")
        except Exception as exc:
            logger.warning("落盘原始响应失败: %s", exc)

    # ---------- 非流式 ----------
    async def chat(self, messages: list[dict], schema: dict | None = None,
                   stream: bool = False, *, model: str | None = None,
                   think: bool | None = None, keep_alive: str | None = None,
                   num_ctx: int | None = None) -> dict:
        model = model or self.s.ollama_model_fast
        keep_alive = keep_alive or self.s.ollama_keep_alive
        trimmed, truncated = self._trim(messages)
        payload: dict = {
            "model": model,
            "messages": trimmed,
            "stream": False,
            "keep_alive": keep_alive,
            "options": self._options(num_ctx),
        }
        if think is not None:
            payload["think"] = think
        if schema is not None:
            payload["format"] = schema

        last_exc: Exception | None = None
        for attempt in range(self.s.max_retries + 1):
            try:
                r = await self.client.post("/api/chat", json=payload)
                if r.status_code == 400 and "think" in r.text and "think" in payload:
                    payload.pop("think")
                    r = await self.client.post("/api/chat", json=payload)
                r.raise_for_status()
                data = r.json()
                content, reasoning = self._unpack(data.get("message", {}))
                if truncated:
                    content += "\n\n（注：输入超出预算，已被主动截断）"
                result = {"role": "assistant", "content": content,
                          "reasoning": reasoning, "model": model, "status": "ok"}
                if schema is not None:
                    result["data"] = await self._enforce_schema(
                        content, schema, trimmed, payload, model)
                self.ok = True
                self.error = None
                return result
            except LLMError:
                raise
            except Exception as exc:
                last_exc = exc
                logger.warning("Ollama 调用失败(第%d次): %s", attempt + 1, exc)
                if attempt < self.s.max_retries:
                    await asyncio.sleep(2 ** attempt)
        self.ok = False
        self.error = str(last_exc)
        raise LLMError(f"Ollama 请求失败: {last_exc}")

    async def _enforce_schema(self, content: str, schema: dict,
                              messages: list[dict], payload: dict, model: str) -> dict:
        raw = content
        for attempt in range(self.s.max_retries + 1):
            candidate = repair_json(content)
            try:
                parsed = json.loads(candidate)
            except Exception:
                try:
                    parsed = json5.loads(candidate)
                except Exception as exc:
                    parsed = None
                    parse_err = str(exc)
            if parsed is not None:
                try:
                    jsonschema.validate(parsed, schema)
                    return parsed
                except jsonschema.ValidationError as exc:
                    parse_err = f"schema 校验失败: {exc.message}"
            if attempt >= self.s.max_retries:
                break
            logger.warning("结构化输出不合法，回喂错误重采样(第%d次): %s", attempt + 1, parse_err)
            retry_payload = dict(payload)
            retry_payload["messages"] = messages + [
                {"role": "assistant", "content": content},
                {"role": "user", "content": f"你的输出不是合法的目标 JSON（{parse_err}）。"
                                            f"请严格按规定 schema 重新输出，只输出 JSON，不要任何解释。"},
            ]
            r = await self.client.post("/api/chat", json=retry_payload)
            r.raise_for_status()
            content, _ = self._unpack(r.json().get("message", {}))
        self._dump_failure(raw)
        raise LLMError("模型输出无法修复为合法 JSON，原始响应已落盘 llm_failures.log")

    # ---------- 流式 ----------
    async def stream_chat(self, messages: list[dict], *, model: str | None = None,
                          think: bool | None = None,
                          keep_alive: str | None = None) -> AsyncIterator[dict]:
        model = model or self.s.ollama_model_fast
        keep_alive = keep_alive or self.s.ollama_keep_alive
        trimmed, truncated = self._trim(messages)
        payload: dict = {
            "model": model,
            "messages": trimmed,
            "stream": True,
            "keep_alive": keep_alive,
            "options": self._options(),
        }
        if think is not None:
            payload["think"] = think
        try:
            async with self.client.stream("POST", "/api/chat", json=payload) as r:
                if r.status_code == 400:
                    body = (await r.aread()).decode("utf-8", "replace")
                    if "think" in body and "think" in payload:
                        payload.pop("think")
                        async with self.client.stream("POST", "/api/chat", json=payload) as r2:
                            r2.raise_for_status()
                            async for ev in self._iter_stream(r2, model):
                                yield ev
                        return
                    raise LLMError(f"Ollama 400: {body[:200]}")
                r.raise_for_status()
                async for ev in self._iter_stream(r, model):
                    yield ev
            if truncated:
                yield {"type": "content", "delta": "\n\n（注：输入超出预算，已被主动截断）"}
            self.ok = True
            self.error = None
            yield {"type": "done", "model": model, "status": "ok"}
        except LLMError:
            raise
        except Exception as exc:
            self.ok = False
            self.error = str(exc)
            logger.warning("Ollama 流式调用失败: %s", exc)
            raise LLMError(f"Ollama 流式请求失败: {exc}")

    async def _iter_stream(self, r: httpx.Response, model: str) -> AsyncIterator[dict]:
        async for line in r.aiter_lines():
            if not line.strip():
                continue
            try:
                data = json.loads(line)
            except Exception:
                continue
            if data.get("error"):
                raise LLMError(str(data["error"]))
            msg = data.get("message", {})
            thinking = msg.get("thinking") or msg.get("reasoning_content") or ""
            if thinking:
                yield {"type": "reasoning", "delta": thinking}
            content = msg.get("content", "")
            if content:
                cleaned, extra = strip_think_noise(content)
                if extra:
                    yield {"type": "reasoning", "delta": extra}
                if cleaned:
                    yield {"type": "content", "delta": cleaned}

    def status(self) -> dict:
        return {
            "adapter": "ollama",
            "model": self.s.ollama_model,
            "model_fast": self.s.ollama_model_fast,
            "ok": self.ok,
            "error": self.error,
        }