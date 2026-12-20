import json
import math
import re
import time
import uuid
import zipfile
from pathlib import Path
from xml.etree.ElementTree import XMLPullParser

from . import db

SAFE_NAME = re.compile(r"^[A-Za-z0-9_.-]+$")
ALLOWED_EXT = {"pdf", "txt", "md", "csv", "json", "tex", "docx", "xlsx", "png", "jpg", "jpeg", "webp"}
TEXT_EXT = {"txt", "md", "csv", "json", "tex"}
IMAGE_EXT = {"png", "jpg", "jpeg", "webp"}
MAX_UPLOAD = 5 * 1024 ** 3
PDF_MAX_PAGES = 120
FIGURE_SCAN_PAGES = 60
CHUNK_TOKENS = 2000
CHUNK_OVERLAP = 150

_root: Path | None = None
_reports_root: Path | None = None
_images_root: Path | None = None


class TooLarge(Exception):
    pass


def configure(*, max_upload_bytes: int, report_dir: str = "") -> None:
    """由 lifespan 按 .env 覆盖上传上限与报告目录，非法值保持默认。"""
    global MAX_UPLOAD, _reports_root
    if max_upload_bytes > 0:
        MAX_UPLOAD = int(max_upload_bytes)
    if report_dir:
        _reports_root = Path(report_dir)
        _reports_root.mkdir(parents=True, exist_ok=True)


def init(root: str | Path) -> None:
    global _root, _images_root, _reports_root
    _root = Path(root)
    (_root / "files").mkdir(parents=True, exist_ok=True)
    (_root / "artifacts").mkdir(parents=True, exist_ok=True)
    _images_root = _root / "images"
    _images_root.mkdir(parents=True, exist_ok=True)
    if _reports_root is None:
        _reports_root = _root / "reports"
    _reports_root.mkdir(parents=True, exist_ok=True)


def files_dir() -> Path:
    assert _root is not None
    return _root / "files"


def reports_dir() -> Path:
    assert _reports_root is not None
    return _reports_root


def images_dir() -> Path:
    assert _images_root is not None
    return _images_root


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


def purge_artifacts(job_id: str) -> None:
    import shutil
    assert _root is not None
    shutil.rmtree(_root / "artifacts" / job_id, ignore_errors=True)


# ---------------------------------------------------------------- 报告与图片落盘

def _job_dir(base: Path, job_id: str, name: str) -> Path:
    """报告/图片按任务分目录存放：URL 里带 job_id，鉴权时能直接核对归属，避免越权下载。"""
    if not SAFE_NAME.match(name) or not re.match(r"^[a-f0-9]{32}$", job_id):
        raise ValueError("非法文件路径")
    return base / job_id / name


def write_report(job_id: str, name: str, data: bytes) -> str:
    p = _job_dir(reports_dir(), job_id, name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return f"/api/reports/{job_id}/{name}"


def report_path(job_id: str, name: str) -> Path:
    p = _job_dir(reports_dir(), job_id, name).resolve()
    if not p.is_relative_to(reports_dir().resolve()):
        raise ValueError("非法报告路径")
    return p


def cleanup_reports(retain_hours: int) -> int:
    """按 mtime 删除过期 PDF/HTML，返回删除文件数；空目录顺手清掉。"""
    if retain_hours <= 0 or not reports_dir().is_dir():
        return 0
    cutoff = time.time() - retain_hours * 3600
    removed = 0
    for f in reports_dir().rglob("*"):
        if f.is_file() and f.suffix.lower() in (".pdf", ".html", ".svg"):
            try:
                if f.stat().st_mtime < cutoff:
                    f.unlink()
                    removed += 1
            except OSError:
                continue
    for d in reports_dir().iterdir():
        if d.is_dir():
            try:
                next(d.iterdir())
            except StopIteration:
                d.rmdir()
            except OSError:
                continue
    return removed


def write_image(name: str, data: bytes) -> Path:
    p = images_dir() / name
    p.write_bytes(data)
    return p


def image_path(name: str) -> Path:
    if not SAFE_NAME.match(name) or not name.lower().endswith(".png"):
        raise ValueError("非法图片名")
    p = (images_dir() / name).resolve()
    if not p.is_relative_to(images_dir().resolve()):
        raise ValueError("非法图片路径")
    return p


# ---------------------------------------------------------------- 上传（流式）

def human_size(n: int) -> str:
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:g}GB"
    if n >= 1024 ** 2:
        return f"{n / 1024 ** 2:g}MB"
    return f"{n / 1024:g}KB"


def new_spool(filename: str) -> "Spool":
    name = (filename or "unnamed").rsplit("/", 1)[-1]
    ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
    if ext not in ALLOWED_EXT:
        raise ValueError(f"不支持的文件类型 .{ext}；支持：{'/'.join(sorted(ALLOWED_EXT))}")
    return Spool(uuid.uuid4().hex, ext, name[:120])


class Spool:
    """分段落盘：边收边写，超限立即中断，避免大文件占用内存。"""

    def __init__(self, fid: str, ext: str, name: str):
        self.fid = fid
        self.ext = ext
        self.name = name
        self.tmp = files_dir() / f"{fid}.part"
        self._fh = self.tmp.open("wb")
        self.size = 0

    def write(self, chunk: bytes) -> None:
        self.size += len(chunk)
        if self.size > MAX_UPLOAD:
            raise TooLarge(f"文件超过 {human_size(MAX_UPLOAD)} 上限，请拆分后再上传")
        self._fh.write(chunk)

    def abort(self) -> None:
        self._close()
        self.tmp.unlink(missing_ok=True)

    def commit(self) -> Path:
        self._close()
        final = files_dir() / f"{self.fid}.{self.ext}"
        self.tmp.replace(final)
        return final

    def _close(self) -> None:
        if not self._fh.closed:
            self._fh.close()


# ---------------------------------------------------------------- 文本抽取

def _est_tokens(s: str) -> int:
    cjk = len(re.findall(r"[\u4e00-\u9fff\u3040-\u30ff\uac00-\ud7af]", s))
    return max(1, cjk + (len(s) - cjk) // 4)


def _docx_text(path: str) -> str:
    ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    parts: list[str] = []
    with zipfile.ZipFile(path) as z:
        with z.open("word/document.xml") as fh:
            pull = XMLPullParser(["start", "end"])
            depth = 0
            buf: list[str] = []
            while True:
                chunk = fh.read(65536)
                if not chunk:
                    break
                pull.feed(chunk)
                for event, elem in pull.read_events():
                    if event == "start" and elem.tag == ns + "p":
                        depth += 1
                        buf = []
                    elif event == "end" and elem.tag == ns + "t":
                        if depth:
                            buf.append(elem.text or "")
                    elif event == "end" and elem.tag == ns + "p":
                        parts.append("".join(buf))
                        depth = max(0, depth - 1)
                if depth > 5000:
                    break
            pull.close()
    return "\n".join(p for p in parts if p.strip())


def read_document(path: str, ext: str) -> tuple[list[str], bool]:
    """返回 (每页/每段文本列表, 是否被截断)。PDF 取前 PDF_MAX_PAGES 页。"""
    if ext == "pdf":
        from .lit_pipeline import mineru_parse
        mined = mineru_parse(path)  # DeepSeek方案：MinerU优先，缺失回退pypdf
        if mined:
            return mined[:PDF_MAX_PAGES], len(mined) > PDF_MAX_PAGES
        from pypdf import PdfReader
        reader = PdfReader(path)
        total = len(reader.pages)
        cap = min(total, PDF_MAX_PAGES)
        pages = [(reader.pages[i].extract_text() or "").strip() for i in range(cap)]
        return [p for p in pages], total > cap
    if ext == "docx":
        text = _docx_text(path)
        if len(text.strip()) < 40:
            raise ValueError("DOCX 解析结果为空：文档可能是纯图片或受保护内容，请另存为文字版")
        return _split_plain(text), False
    if ext == "xlsx":
        from .chart_data import read_table
        rows=read_table(path,ext)
        return ["\n".join(", ".join(f"{k}={v}" for k,v in r.items()) for r in rows[:200])], len(rows)>200
    if ext in IMAGE_EXT:
        return [], False
    raw = Path(path).read_text(encoding="utf-8", errors="replace")
    if not raw.strip():
        raise ValueError("文件内容为空，无法解析")
    return _split_plain(raw), False


def _split_plain(text: str) -> list[str]:
    """非分页文档按 ~CHUNK_TOKENS 切成「页」，保证后续分块与检索口径一致。"""
    out: list[str] = []
    cur: list[str] = []
    tokens = 0
    for line in text.splitlines(keepends=True):
        cur.append(line)
        tokens += _est_tokens(line)
        if tokens >= CHUNK_TOKENS:
            out.append("".join(cur).strip())
            cur, tokens = [], 0
    if cur:
        out.append("".join(cur).strip())
    return [p for p in out if p]


def build_chunks(pages: list[str]) -> list[dict]:
    """页内再按 CHUNK_TOKENS 细分，块间保留 CHUNK_OVERLAP 重叠。"""
    chunks: list[dict] = []
    for page_no, page in enumerate(pages, 1):
        paras = [p for p in re.split(r"\n{2,}", page) if p.strip()] or ([page] if page.strip() else [])
        buf = ""
        for para in paras:
            if buf and _est_tokens(buf) + _est_tokens(para) > CHUNK_TOKENS:
                chunks.append({"i": len(chunks), "page": page_no,
                               "tokens": _est_tokens(buf), "text": buf.strip()})
                buf = _tail(buf, CHUNK_OVERLAP)
            buf = (buf + "\n\n" + para) if buf else para
            while _est_tokens(buf) > CHUNK_TOKENS * 2:
                cut = len(buf) // 2
                chunks.append({"i": len(chunks), "page": page_no,
                               "tokens": _est_tokens(buf[:cut]), "text": buf[:cut].strip()})
                buf = buf[cut:]
        if buf.strip():
            chunks.append({"i": len(chunks), "page": page_no,
                           "tokens": _est_tokens(buf), "text": buf.strip()})
    for n, c in enumerate(chunks):
        c["i"] = n
    return chunks


def _tail(text: str, tokens: int) -> str:
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi) // 2
        if _est_tokens(text[mid:]) > tokens:
            lo = mid + 1
        else:
            hi = mid
    return text[lo:]


def index_path(rec: dict) -> Path:
    return Path(str(rec["path"]) + ".jsonl")


def index_file(rec: dict, force: bool = False) -> dict:
    """解析 + 分块落盘，只回元信息。正文永不返回给前端。"""
    fid, ext = rec["id"], rec["ext"]
    if ext in IMAGE_EXT:
        db.update_file_index(fid, pages=1, chars=0, chunks=0, truncated=0,
                             index_status="skipped", index_error="")
        return meta_from_record({**rec, "pages": 1, "chars": 0, "chunks": 0,
                                 "truncated": False, "index_status": "skipped",
                                 "index_error": ""})
    if not force:
        if index_path(rec).is_file() and (rec.get("chunks") or 0) > 0:
            return meta_from_record(rec)

    truncated = False
    try:
        pages, truncated = read_document(str(rec["path"]), ext)
        text = "\n".join(pages)
        if len(text.strip()) < 40:
            raise ValueError(_empty_hint(ext))
        chunks = build_chunks(pages)
        if not chunks:
            raise ValueError(_empty_hint(ext))
        tmp = index_path(rec).with_suffix(".jsonl.part")
        with tmp.open("w", encoding="utf-8") as fh:
            for c in chunks:
                fh.write(json.dumps(c, ensure_ascii=False) + "\n")
        tmp.replace(index_path(rec))
        total_pages = _total_pages(rec, ext, len(pages))
        status, err = "ok", ""
    except Exception as exc:
        text, chunks, total_pages, truncated = "", [], 0, False
        status, err = "error", str(exc)

    parsed = min(PDF_MAX_PAGES, total_pages) if ext == "pdf" else len(chunks)
    db.update_file_index(fid, pages=total_pages, chars=len(text), chunks=len(chunks),
                         truncated=1 if truncated else 0, index_status=status, index_error=err)
    return meta_from_record({**rec, "pages": total_pages, "chars": len(text),
                             "chunks": len(chunks), "truncated": bool(truncated),
                             "index_status": status, "index_error": err})


def _empty_hint(ext: str) -> str:
    if ext == "pdf":
        return "PDF 解析结果为空：疑似扫描件或加密文档，请改用文字版 PDF 或粘贴文本"
    return "解析结果为空：文件可能没有可读文本"


def _total_pages(rec: dict, ext: str, parsed_pages: int) -> int:
    if ext != "pdf":
        return parsed_pages
    try:
        from pypdf import PdfReader
        return len(PdfReader(str(rec["path"])).pages)
    except Exception:
        return parsed_pages


def meta_from_record(rec: dict) -> dict:
    ext = rec["ext"]
    pages = rec.get("pages") or 0
    truncated = bool(rec.get("truncated"))
    chunks = rec.get("chunks") or 0
    status = rec.get("index_status") or "ok"
    err = rec.get("index_error") or ""
    parsed = min(PDF_MAX_PAGES, pages) if ext == "pdf" else chunks
    if status == "skipped":
        notice = f"✅ 文件 {rec['name']} 已接收，图片文件无需解析"
    elif status == "error":
        notice = f"⚠️ 文件 {rec['name']} 已接收，但解析失败：{err}"
    elif ext == "pdf":
        tail = f"（本次仅解析前 {PDF_MAX_PAGES} 页）" if truncated else ""
        notice = f"✅ 文件 {rec['name']} 已接收，共 {pages} 页，可正常解析{tail}"
    else:
        notice = f"✅ 文件 {rec['name']} 已接收，约 {parsed} 段 / {chunks} 块，可正常解析"
    return {
        "id": rec["id"], "name": rec["name"], "size": rec["size"], "ext": ext,
        "created_at": rec.get("created_at"), "pages": pages, "pages_parsed": parsed,
        "chars": rec.get("chars") or 0, "chunks": chunks, "truncated": truncated,
        "index_status": status, "index_error": err or None, "notice": notice,
    }


def ensure_meta(rec: dict) -> dict:
    """给已索引过的记录拼出对外元信息；没索引过则现场索引。"""
    if (rec.get("chunks") or 0) > 0 or rec.get("index_status") in ("skipped", "error"):
        return meta_from_record(rec)
    return index_file(rec, force=True)


# ---------------------------------------------------------------- 检索

_WORD = re.compile(r"[A-Za-z][A-Za-z0-9_-]{1,}|[\u4e00-\u9fff]{2,}")


def query_terms(q: str) -> list[str]:
    terms: list[str] = []
    for m in _WORD.finditer(q or ""):
        tok = m.group()
        if tok.isascii():
            terms.append(tok.lower())
        else:
            terms.extend(tok[i:i + 2] for i in range(max(1, len(tok) - 1)))
            if len(tok) <= 4:
                terms.append(tok)
    seen, out = set(), []
    for t in terms:
        if t and t not in seen:
            seen.add(t)
            out.append(t)
    return out[:64]


def load_chunks(rec: dict) -> list[dict]:
    p = index_path(rec)
    if not p.is_file():
        return []
    out = []
    with p.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                out.append(json.loads(line))
            except Exception:
                continue
    return out


def _select(chunks: list[dict], query: str, budget_tokens: int,
            max_chunks: int = 8) -> list[dict]:
    """IDF 加权的词法检索：稀有词更能决定相关性。"""
    if not chunks:
        return []
    terms = query_terms(query)
    if not terms:
        return chunks[:max_chunks]
    lows = [c.get("text", "").lower() for c in chunks]
    n = len(chunks)
    weight = {}
    for t in terms:
        df = sum(1 for low in lows if t in low)
        base = 1.0 if len(t) > 2 else 0.6
        weight[t] = base * math.log(1.0 + n / (1.0 + df))
    scored = []
    for c, low in zip(chunks, lows):
        s = 0.0
        for t in terms:
            k = low.count(t)
            if k:
                s += weight[t] * min(k, 4)
        if s:
            s /= max(1.0, math.log(2.0 + c.get("tokens", 200) / 200.0))
        scored.append((s, c))
    scored.sort(key=lambda x: (-x[0], x[1].get("i", 0)))
    if not scored or scored[0][0] <= 0:
        return chunks[:max_chunks]          # 查询词与正文无交集：退回开头，别空手而归
    picked: list[dict] = []
    used = 0
    for score, c in scored:
        if not score or len(picked) >= max_chunks:
            break
        t = c.get("tokens", _est_tokens(c.get("text", "")))
        if picked and used + t > budget_tokens:
            break
        picked.append(c)
        used += t
    picked.sort(key=lambda c: c.get("i", 0))
    return picked


def retrieve(rec: dict, query: str, budget_tokens: int = 1600) -> list[dict]:
    return _select(load_chunks(rec), query, budget_tokens)


def select_from_text(text: str, query: str, budget_tokens: int = 2000) -> list[dict]:
    """粘贴文本走同一套分块 + 检索口径，不落盘。"""
    return _select(build_chunks(_split_plain(text)), query, budget_tokens)


def excerpts(rec: dict, query: str, budget_tokens: int = 1600) -> str:
    meta = ensure_meta(rec)
    limit = max(3000, int(budget_tokens) * 3)
    sep = chr(10) + chr(10)
    if meta["index_status"] != "ok":
        pages, _ = read_document(rec["path"], meta.get("ext") or "pdf")
        text = sep.join(pages)[:limit]
        if text.strip():
            return "【附件正文摘录】" + chr(10) + text
        raise ValueError(meta["index_error"] or "附件索引失败")
    picked = retrieve(rec, query, budget_tokens)
    if not picked:
        pages, _ = read_document(rec["path"], meta.get("ext") or "pdf")
        text = sep.join(pages)[:limit]
        if text.strip():
            return "【附件正文摘录】" + chr(10) + text
        raise ValueError("附件未检索到可引用片段")
    unit = "页" if meta["ext"] == "pdf" else "段"
    parts = []
    for c in picked:
        parts.append("【" + rec["name"] + " · 第" + str(c.get("page", "?")) + unit + "】" + chr(10) + c.get("text", ""))
    return sep.join(parts)[:limit]

def read_head(path: str, limit_bytes: int) -> tuple[str, bool]:
    """按字节上限读取（CSV 绘图用），返回 (文本, 是否被截断)。"""
    p = Path(path)
    cut = p.stat().st_size > limit_bytes
    with p.open("rb") as fh:
        raw = fh.read(limit_bytes)
    return raw.decode("utf-8", errors="replace"), cut


def extract_pdf_figures(rec: dict, max_n: int = 10) -> list[dict]:
    """nature-paper2ppt 式抽图：PyMuPDF 按图注定位渲染裁图（矢量图也能抽）。

    找 Fig./Figure/图 N 图注，裁图注上方区域（扩边保留面板字母/轴/图例），
    200dpi 渲染；无图注时回退内嵌位图。返回 asset manifest 字段
    [{data, ext, page, label, caption}]，失败静默 []。
    """
    if rec.get("ext") != "pdf":
        return []
    try:
        import re
        import pymupdf
        doc = pymupdf.open(str(rec["path"]))
        found, seen_labels = [], set()
        # 图注锚定：只认块首的 Figure N. / Fig. N. / 图N，避免正文
        # 首次引用 Fig.1 时就把正文上方区域误裁成图、页码也错位。
        cap_re = re.compile(
            r"^\s*(Figure\s*\d+|Fig\.\s*\d+|图\s*\d+)\s*[.。:：]")
        for page_no, page in enumerate(doc[:FIGURE_SCAN_PAGES], 1):
            if len(found) >= max_n:
                break
            for block in page.get_text("blocks"):
                m = cap_re.search(block[4] or "")
                if not m or len(found) >= max_n:
                    continue
                x0, y0, x1, y1 = block[:4]
                # 图通常在图注上方：向上扩 42% 页高、左右扩边保轴/图例
                clip = pymupdf.Rect(max(0, x0 - 36), max(0, y0 - page.rect.height * 0.42),
                                    min(page.rect.width, x1 + 36), y0 - 4)
                if clip.height < 60 or clip.width < 120:
                    continue
                pix = page.get_pixmap(clip=clip, dpi=200)
                data = pix.tobytes("png")
                if len(data) < 15_000:
                    continue
                label = re.sub(r"\s+", "", m.group(1)).replace("Figure", "Fig.")
                if label in seen_labels:
                    continue
                seen_labels.add(label)
                found.append({"data": data, "ext": "png", "page": page_no,
                              "label": label,
                              "caption": f"文献原图 {label} · 出自《{rec['name']}》"
                                         f"第 {page_no} 页（PyMuPDF 按图注裁图，"
                                         "面板/坐标轴/图例保留）"})
        if found:
            def _num(f):
                m = re.search(r"\d+", f.get("label") or "")
                return int(m.group()) if m else 999
            return sorted(found, key=_num)[:max_n]
    except Exception:
        pass
    # 回退：内嵌位图（旧逻辑）
    try:
        import hashlib
        from pypdf import PdfReader
        reader = PdfReader(str(rec["path"]))
        seen, found = set(), []
        for page_no, page in enumerate(reader.pages[:FIGURE_SCAN_PAGES], 1):
            try:
                imgs = list(page.images)
            except Exception:
                continue
            for im in imgs:
                try:
                    data = im.data
                except Exception:
                    continue
                ext = (im.name.rsplit(".", 1)[-1].lower()
                       if "." in (im.name or "") else "")
                if ext not in ("png", "jpg", "jpeg") or not (15_000 <= len(data) <= 3_000_000):
                    continue
                h = hashlib.md5(data).hexdigest()
                if h in seen:
                    continue
                seen.add(h)
                found.append({"data": data, "ext": ext, "page": page_no,
                              "caption": f"文献原图 · 出自《{rec['name']}》第 {page_no} 页，"
                                         "请对照原文图注理解（图为原文，未做改动）"})
        found.sort(key=lambda d: -len(d["data"]))
        return sorted(found[:max_n], key=lambda d: d["page"])
    except Exception:
        return []
