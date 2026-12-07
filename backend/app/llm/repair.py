import re


_FENCE_RE = re.compile(r"```(?:json|json5)?\s*([\s\S]*?)```", re.IGNORECASE)
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")
_MULTI_COMMA_RE = re.compile(r",\s*,+")
_SINGLE_KEY_RE = re.compile(r"([{,]\s*)'([A-Za-z_][A-Za-z0-9_]*)'\s*:")
_SPECIAL_TOKEN_RE = re.compile(r"<｜[^｜]*｜>|<\|[^|]*\|>")


def repair_json(text: str) -> str:
    if not isinstance(text, str) or not text.strip():
        return text
    original = text
    try:
        s = text.strip()
        m = _FENCE_RE.search(s)
        if m:
            s = m.group(1).strip()
        starts = [i for i in (s.find("{"), s.find("[")) if i >= 0]
        if not starts:
            return original
        start = min(starts)
        opener = s[start]
        closer = "}" if opener == "{" else "]"
        end = s.rfind(closer)
        if end <= start:
            return original
        s = s[start:end + 1]
        s = _MULTI_COMMA_RE.sub(",", s)
        s = _TRAILING_COMMA_RE.sub(r"\1", s)
        s = _SINGLE_KEY_RE.sub(r'\1"\2":', s)
        return s
    except Exception:
        return original


def strip_think_noise(content: str, *, keep_edges: bool = False) -> tuple[str, str]:
    """分离混入 content 的思维链与特殊 token 残留，返回 (content, extra_reasoning)

    keep_edges=True 只给流式分块用：逐块 trim 会把恰好落在块边界的换行吃掉，
    代码块和 Mermaid 源码于是粘成一行，前端必然解析失败。
    """
    if not content:
        return content, ""
    extra = ""
    closed = re.search(r"<think>([\s\S]*?)</think>", content)
    if closed:
        extra = closed.group(1).strip()
        content = content[closed.end():]
    # 只有闭合标签：标签之前全部视为思维链
    if "</think>" in content:
        idx = content.rfind("</think>")
        extra = (extra + "\n" + content[:idx]).strip()
        content = content[idx + len("</think>"):]
    content = re.sub(r"</?think>", "", content)
    content = _SPECIAL_TOKEN_RE.sub("", content)
    if keep_edges:
        return content, extra
    return content.strip(), extra