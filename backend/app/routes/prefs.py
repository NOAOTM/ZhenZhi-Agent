from fastapi import APIRouter, Request
from pydantic import BaseModel

from .. import db
from ..auth import current_user

router = APIRouter()


class Prefs(BaseModel):
    research_mode: str = "deep"
    language: str = "zh"
    citation: str = "nature"
    show_process: bool = True
    allow_web: bool = True

    def validate_enums(self) -> None:
        if self.research_mode not in ("quick", "deep", "broad"):
            raise ValueError("research_mode 取值不合法")
        if self.language not in ("zh", "en", "bilingual"):
            raise ValueError("language 取值不合法")
        if self.citation not in ("gbt7714", "apa7", "nature", "vancouver"):
            raise ValueError("citation 取值不合法")


@router.get("/api/prefs")
def get_prefs(request: Request):
    return db.get_prefs(current_user(request)["id"])


@router.put("/api/prefs")
def put_prefs(prefs: Prefs, request: Request):
    from fastapi import HTTPException
    u = current_user(request)
    try:
        prefs.validate_enums()
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))
    return db.save_prefs(prefs.model_dump(), u["id"])