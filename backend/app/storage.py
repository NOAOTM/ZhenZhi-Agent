import re
import uuid
from pathlib import Path

from . import db

SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
ALLOWED_EXT = {"pdf", "txt", "md", "csv", "json", "tex", "png", "jpg", "jpeg", "webp"}
MAX_UPLOAD = 20 * 1024 * 1024

_root: Path | None = None


def init(root: str | Path) -> None:
    global _root
    _root = Path(root)
    (_root / "files").mkdir(parents=True, exist_ok=True)
    (_root / "artifacts").mkdir(parents=True, exist_ok=True)


def files_dir() -> Path:
    assert _root is not None
    return _root / "files"


def artifact_path(job_id: str, name: str) -> Path:
    assert _root is not None
    if not SAFE_NAME.match(name) or not re.match(r"^[a-f0-9]{32}$", job_id):
        raise ValueError("非法产物路径")
    return _root / "artifacts" / job_id / name


def write_artifact(job_id: str, name: str, content: str | bytes) -> str:
    p = artifact_path(job_id, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(content, str):
        p.write_text(content, encoding="utf-8")
    else:
        p.write_bytes(content)
    return f"/api/artifacts/{job_id}/{name}"


def save_upload(filename: str, data: bytes, user_id: str) -> dict:
    ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else ""
    if ext not in ALLOWED_EXT:
        raise ValueError(f"不支持的文件类型 .{ext}；支持：{'/'.join(sorted(ALLOWED_EXT))}")
    if len(data) > MAX_UPLOAD:
        raise ValueError("文件超过 20MB 上限")
    if not data:
        raise ValueError("空文件")
    fid = uuid.uuid4().hex
    path = files_dir() / f"{fid}.{ext}"
    path.write_bytes(data)
    return db.add_file(filename[:120], len(data), ext, str(path), user_id)


def purge_artifacts(job_id: str) -> None:
    import shutil
    assert _root is not None
    shutil.rmtree(_root / "artifacts" / job_id, ignore_errors=True)


def extract_text(path: str, ext: str) -> str:
    if ext == "pdf":
        from pypdf import PdfReader
        reader = PdfReader(path)
        parts = [(page.extract_text() or "") for page in reader.pages]
        text = "\n".join(parts).strip()
        if len(text) < 40:
            raise ValueError("PDF 解析结果为空：疑似扫描件或加密文档，请改用文字版 PDF 或粘贴文本")
        return text
    return Path(path).read_text(encoding="utf-8", errors="replace")