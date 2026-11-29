import logging

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel, Field

from ..llm.base import LLMError
from ..auth import current_user

logger = logging.getLogger("keyan.routes.structured")
router = APIRouter()

DEFAULT_SCHEMAS = {
    "extract": {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "keywords": {"type": "array", "items": {"type": "string"}},
            "summary": {"type": "string"},
        },
        "required": ["title", "keywords", "summary"],
    },
    "classify": {
        "type": "object",
        "properties": {
            "category": {"type": "string"},
            "confidence": {"type": "number"},
        },
        "required": ["category", "confidence"],
    },
    "format": {
        "type": "object",
        "properties": {"result": {"type": "string"}},
        "required": ["result"],
    },
}

_TASK_INSTRUCTION = {
    "extract": "从下面文本中抽取标题、关键词与摘要，严格按 schema 输出 JSON。",
    "classify": "判断下面文本所属类别并给出置信度(0~1)，严格按 schema 输出 JSON。",
    "format": "把下面文本整理为规范格式，严格按 schema 输出 JSON。",
}


class StructuredRequest(BaseModel):
    task: str = Field(pattern="^(extract|classify|format)$")
    text: str = Field(min_length=1, max_length=12000)
    schema_: dict | None = Field(default=None, alias="schema")


@router.post("/api/structured")
async def structured(req: StructuredRequest, request: Request):
    current_user(request)
    service = request.app.state.llm
    schema = req.schema_ or DEFAULT_SCHEMAS[req.task]
    messages = [
        {"role": "system", "content": "你是结构化信息抽取引擎。只输出符合要求的 JSON，不输出任何解释。"},
        {"role": "user", "content": f"{_TASK_INSTRUCTION[req.task]}\n\n文本：\n{req.text}"},
    ]
    try:
        result = await service.chat(req.task, messages, schema=schema)
    except LLMError as exc:
        logger.error("结构化抽取失败: %s", exc)
        raise HTTPException(status_code=502, detail="模型输出无法修复为合法 JSON，请重试或简化输入")
    return {"data": result.get("data"), "model": result["model"],
            "status": result["status"],
            "degraded_reason": result.get("degraded_reason")}