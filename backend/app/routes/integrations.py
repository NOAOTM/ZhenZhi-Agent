from fastapi import APIRouter, Request
from pydantic import BaseModel, Field
from .. import integrations
from ..auth import current_user

router = APIRouter()

class FeedIn(BaseModel):
    content: str = Field(max_length=2000000)
class HtmlIn(BaseModel):
    html: str = Field(max_length=2000000)
    url: str = ""
class TextCheckIn(BaseModel):
    source: str = Field(max_length=200000)
    output: str = Field(max_length=200000)
    glossary: dict = Field(default_factory=dict)
class OpenUIIn(BaseModel):
    text: str = Field(max_length=50000)

@router.get("/api/integrations")
def list_integrations(request: Request):
    current_user(request)
    return {"integrations": integrations.registry()}

@router.post("/api/integrations/feed")
def feed(body: FeedIn, request: Request):
    current_user(request)
    return {"entries": integrations.parse_feed(body.content)}

@router.post("/api/integrations/extract")
def extract(body: HtmlIn, request: Request):
    current_user(request)
    return {"text": integrations.extract_web_text(body.html)[:50000]}

@router.post("/api/integrations/recipe")
def recipe(body: HtmlIn, request: Request):
    current_user(request)
    return integrations.extract_recipe(body.html, body.url)

@router.post("/api/integrations/text-check")
def text_check(body: TextCheckIn, request: Request):
    current_user(request)
    return integrations.text_check(body.source, body.output, body.glossary)

@router.post("/api/integrations/openui-check")
def openui_check(body: OpenUIIn, request: Request):
    current_user(request)
    return integrations.openui_check(body.text)
