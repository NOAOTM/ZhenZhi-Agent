"""报告 PDF 的两条渲染链路：结构（封面/目录/参考文献/附录）+ 中文可提取性自检。

matplotlib 分支跑真渲染（本机就能出 PDF 字节，再用 pypdf 反读文本层核对页码）；
WeasyPrint 分支本机缺 pango，只能核对 HTML 结构并模拟失败路径——这条差异在
docs/PDF_REPORT.md 里如实写明，不假装端到端跑通。
"""
from __future__ import annotations

import io
import re
from pathlib import Path

import pytest

from app import pdf_report as pr

SAMPLE = Path(__file__).resolve().parents[1] / "fixtures" / "report_sample.md"


@pytest.fixture()
def md() -> str:
    return SAMPLE.read_text(encoding="utf-8")


@pytest.fixture()
def sources() -> list[dict]:
    return [{"title": "来源甲", "url": "https://a.dev", "snippet": "s"},
            {"title": "来源乙", "url": "https://b.dev", "snippet": "s"},
            {"title": "Tavily 直接回答", "url": "", "snippet": "s"}]


@pytest.fixture()
def meta(sources: list[dict]) -> dict:
    return {"title": "X 方法能否加速收敛", "generated_at": "2026-12-07 10:00",
            "query": "X 方法能否加速收敛", "model": "qwen2.5:7b", "sources": sources,
            "files": ["paper.pdf"], "subquestions": ["X 的收敛条件", "与 Y 的对比"],
            "mermaid": "flowchart TD\n  A[输入] --> B[模型]\n  B --> C(结论)",
            "svg": "", "citations": {"cited": [1, 2], "unknown": [], "uncited": [3],
                                     "fabricated_urls": [], "ok": True, "note": ""},
            "evidence": [{"id": "E1", "url": "https://a.dev", "title": "来源甲",
                          "sub_question": "", "has_raw": True},
                         {"id": "E2", "url": "https://b.dev", "title": "来源乙",
                          "sub_question": "X 的收敛条件", "has_raw": False}],
            "preface": True}


# ---------------------------------------------------------------- 参考文献归一

def test_reference_section_is_moved_not_dropped(md: str, sources: list[dict]) -> None:
    body, urls = pr.strip_reference_section(md)
    assert "参考文献" not in body and "https://a.dev" not in body
    assert "https://zzz.dev" in urls, "模型自己粘的链接要收回来，不能随正文一起删掉"
    refs = pr.reference_entries(sources, md, [1, 2])
    assert [r["n"] for r in refs] == [1, 2, 3, 4]   # 4 = 3 条来源之后的追补链接
    assert refs[2]["url"] == "" and refs[3]["extra"] is True
    assert refs[3]["url"] == "https://zzz.dev", "凭空的链接追加在末尾且不占可点的 [n] 编号"
    assert refs[0]["title"] == "来源甲"


def test_placeholder_source_keeps_its_number(sources: list[dict]) -> None:
    """编号跟着「模型看到的下标」走：占位来源没链接也要占号，[n] 才不会整体错位。"""
    refs = pr.reference_entries(sources, "", [1, 2])
    assert [r["n"] for r in refs] == [1, 2, 3]
    assert refs[2]["url"] == "" and refs[2]["title"] == "Tavily 直接回答"
    assert pr.citable_refs(refs) == 3
    middle = pr.reference_entries([{"title": "摘要", "url": ""}] + sources, "")
    assert [(r["n"], r["url"]) for r in middle][1] == (2, "https://a.dev")


def test_citable_refs_excludes_fabricated_links(sources: list[dict]) -> None:
    refs = pr.reference_entries(sources, "## 参考文献\n\n- https://zzz.dev\n")
    assert pr.citable_refs(refs) == len(sources), "凭空的链接不能被算进 [n] 的可点范围"
    assert refs[-1]["n"] == len(sources) + 1, "追补的链接排在真实来源之后，不占号也不撞号"


def test_no_reference_section_is_a_noop(sources: list[dict]) -> None:
    body, urls = pr.strip_reference_section("## 一、结论\n\n内容 [1]\n")
    assert urls == [] and body.endswith("内容 [1]\n")
    assert pr.citable_refs(pr.reference_entries(sources, body)) == len(sources)


# ---------------------------------------------------------------- 锚点与映射

def test_anchor_headings_number_sections_in_order() -> None:
    html = "<h2>一、甲</h2><p>x</p><h3>1.1 乙</h3><h2>二、丙</h2>"
    out, toc = pr.anchor_headings(html)
    assert [t[2] for t in toc] == ["sec-1", "sec-2", "sec-3"]
    assert [t[1] for t in toc] == ["一、甲", "1.1 乙", "二、丙"]
    assert 'id="sec-2"' in out and out.count("<h2") == 2


def test_linkify_only_touches_in_range_citations() -> None:
    html = "<p>正文 [1] 越界 [9]</p><pre>代码块里的 [1]</pre><a href='?x=[1]'>链接 [2]</a>"
    out = pr.linkify_citations(html, 2)   # count=2 而不是 len(sources)，专测越界与属性不被动
    assert '<a class="cite" href="#ref-1">[1]</a>' in out
    assert "越界 [9]" in out, "越界编号保持纯文本：宁可不可点，不可点错"
    assert "<pre>代码块里的 [1]</pre>" in out, "代码块里的方括号不是引用"
    assert "href='?x=[1]'" in out, "属性里的方括号不能被动，否则链接就坏了"
    assert out.count("#ref-2") == 1


# ---------------------------------------------------------------- HTML 结构

def test_html_has_cover_toc_refs_and_appendix(md: str, meta: dict) -> None:
    html = pr.build_html(md, meta)
    assert 'class="cover"' in html and 'class="toc"' in html
    assert html.index('class="cover"') < html.index('class="toc"') < html.index('id="sec-1"')
    assert 'id="ref-1"' in html and 'href="#ref-1"' in html, "正文 [1] 要能跳到参考文献第 1 条"
    assert "附录 · 论证逻辑图" in html and "flowchart TD" in html, "附录必须保留 Mermaid 源码"
    assert "附录 · 证据台账" in html and "E2" in html and "X 的收敛条件" in html
    assert "正文未引用" in html, "检索到却没被引用的来源要标出来"


def test_html_escapes_user_text(md: str, meta: dict) -> None:
    meta["title"] = "</title><script>alert(1)</script>"
    meta["query"] = "<img src=x onerror=1>"
    html = pr.build_html(md, meta)
    assert "<script>alert(1)</script>" not in html
    assert "<img src=x" not in html
    assert "&lt;script&gt;" in html, "标题里的裸标签必须转义——PDF 也是会被打开的文件"


def test_html_flag_survives_a_failed_audit(md: str, meta: dict) -> None:
    meta["citations"] = {"cited": [7], "unknown": [7], "ok": False,
                         "note": "正文引用了不存在的来源编号 [7]"}
    html = pr.build_html(md, meta)
    assert 'class="flag"' in html and "正文引用了不存在的来源编号" in html


def test_html_without_sources_still_renders(md: str, meta: dict) -> None:
    meta["sources"], meta["evidence"] = [], []
    html = pr.build_html("## 一、结论\n\n只有模型自己的判断 [1]。\n", meta)
    assert "本次检索未产出可用来源" in html and 'class="refs"' not in html


# ---------------------------------------------------------------- matplotlib

def _pages(pdf: bytes) -> list[str]:
    from pypdf import PdfReader
    return [(p.extract_text() or "") for p in PdfReader(io.BytesIO(pdf)).pages]


def test_matplotlib_pdf_has_cover_and_toc(md: str, meta: dict) -> None:
    pdf, engine = pr.generate_pdf(md, meta, "matplotlib")
    assert engine == "matplotlib"
    assert pdf.startswith(b"%PDF")
    pages = _pages(pdf)
    assert len(pages) >= 3
    assert "真知 Agent · 深度文献分析" in pages[0] and "X 方法能否加速收敛" in pages[0]
    assert "引用自检 一致" in pages[0], "封面上必须看得出这份报告做过引用校验"
    assert pages[1].lstrip().startswith("目录")
    assert "第 2 页" in pages[1] and "第 1 页" not in pages[0], "封面不编页码"


def test_toc_page_numbers_match_the_rendered_pages(md: str, meta: dict) -> None:
    pdf, _ = pr.generate_pdf(md, meta, "matplotlib")
    pages = _pages(pdf)
    rows = [m.groups() for m in
            (re.match(r"^(.+?) (\d+)$", ln) for ln in pages[1].splitlines()) if m]
    assert rows, "目录没解析出行，版式大概变了"
    wrong = [(t, n) for t, n in rows if t not in pages[int(n) - 1]]
    assert not wrong, f"目录页码与实际不符：{wrong}"
    assert any("参考文献" in p for p in pages[2:]), "参考文献必须真的出现在正文之后"


def test_body_headings_appear_after_the_preface(md: str, meta: dict) -> None:
    pdf, _ = pr.generate_pdf(md, meta, "matplotlib")
    pages = _pages(pdf)
    assert "一、文献核心结论" in pages[2], "正文应从封面+目录之后的第一页开始"
    joined = "\n".join(pages)
    assert "https://zzz.dev" in joined, "模型粘的链接留在参考文献末尾，不丢"
    assert "Tavily 直接回答" in joined, "占位来源也要留号，否则 [3] 无处可查"


def test_preface_off_is_the_pre_upgrade_layout(md: str, meta: dict) -> None:
    meta["preface"] = False
    pdf, _ = pr.generate_pdf(md, meta, "matplotlib")
    pages = _pages(pdf)
    assert "目录" not in pages[0]
    assert "附录 · 论证逻辑图" not in "\n".join(pages), "关掉 preface 就是升级前的版式"
    assert "第 1 页" in pages[0], "旧版首页参与编号"
    assert len(pages) < 3


def test_long_report_spills_to_more_pages(md: str, meta: dict) -> None:
    """分页算式一旦失效（写满一页不翻页），后面的页码全是错的——这条是兜底哨兵。"""
    meta["preface"] = False
    extra = "".join(f"## 追加第{i}节\n\n{'内容' * 300}\n" for i in range(20))
    pdf, _ = pr.generate_pdf(md.replace("## 参考文献", extra + "## 参考文献"), meta, "matplotlib")
    assert len(_pages(pdf)) > 6


def test_appended_sections_are_not_lost_with_the_reference_list(md: str, meta: dict) -> None:
    """模型把新章节写在参考文献之后时，内容仍要留在正文里（编号那一段才需要摘走）。"""
    meta["preface"] = False
    pdf, _ = pr.generate_pdf(md + "\n## 致谢\n\n感谢审稿人。\n", meta, "matplotlib")
    assert "感谢审稿人" in "\n".join(_pages(pdf))


def test_toc_page_numbers_stay_right_when_the_toc_itself_spills(meta: dict,
                                                                caplog: pytest.LogCaptureFixture) -> None:
    """目录占两页时正文要往后挪两页——挪的位数由算式给出，算错就整本错位。"""
    meta["preface"] = True
    many = "".join(f"## 第{i:02d}节 · 标题足够长以占满一行目录\n\n{'正文' * 60}\n"
                   for i in range(1, 41))
    with caplog.at_level("WARNING", logger="keyan.pdf_report"):
        pdf, _ = pr.generate_pdf(many, meta, "matplotlib")
    pages = _pages(pdf)
    assert pages[1].lstrip().startswith("目录")
    assert pages[2].lstrip().startswith("第39节"), "续页不重复「目录」标题，否则页数算式就对不上"
    assert not [r for r in caplog.records if "目录页数与预估不一致" in r.getMessage()]
    rows = [m.groups() for pg in (1, 2) for m in
            (re.match(r"^(.+?) (\d+)$", ln) for ln in pages[pg].splitlines()) if m]
    assert len(rows) > 30, f"目录只解析出 {len(rows)} 行，排版大概变了"
    wrong = [(t, n) for t, n in rows if t.rstrip("…") not in pages[int(n) - 1]]
    assert not wrong, f"跨页目录的页码与实际不符：{wrong[:3]}"


def test_heading_less_report_does_not_reserve_an_empty_toc_page(meta: dict,
                                                                caplog: pytest.LogCaptureFixture) -> None:
    """没标题可列就不占目录页：占了一页，正文页码整体偏移一位，而空目录上又看不出问题。"""
    meta.update(sources=[], evidence=[], mermaid="", svg="")   # 连附录标题也不剩
    with caplog.at_level("WARNING", logger="keyan.pdf_report"):
        pdf, _ = pr.generate_pdf("只有一段没有标题的话，没有任何小节。\n", meta, "matplotlib")
    pages = _pages(pdf)
    assert "只有一段没有标题的话" in pages[1] and "目录" not in pages[1]
    assert not [r for r in caplog.records if "目录页数与预估不一致" in r.getMessage()]


# ---------------------------------------------------------------- 中文自检

def test_generated_pdf_reports_chinese_extractable(md: str, meta: dict) -> None:
    pdf, _ = pr.generate_pdf(md, meta, "matplotlib")
    check = meta["extract"]
    assert check["status"] == "ok", f"本机渲染的 PDF 应能提取中文：{check}"
    assert check["cjk_chars"] > 100
    assert meta.get("font_warning", "") == ""


def test_verify_chinese_distinguishes_unchecked_from_missing(md: str, meta: dict,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pr, "extract_text", lambda pdf: ("", "缺少 pypdf，无法自检（ImportError）"))
    assert pr.verify_chinese(b"%PDF", meta)["status"] == "unchecked"
    assert meta.get("font_warning", "") == "", "没检 ≠ 有问题，不能编出一条字体警告"

    monkeypatch.setattr(pr, "extract_text", lambda pdf: ("", ""))
    assert pr.verify_chinese(b"%PDF", meta)["status"] == "no_text"
    assert "fonts-noto-cjk" in meta["font_warning"]

    monkeypatch.setattr(pr, "extract_text", lambda pdf: ("Report only latin", ""))
    assert pr.verify_chinese(b"%PDF", meta)["status"] == "no_cjk"

    monkeypatch.setattr(pr, "extract_text", lambda pdf: ("X 方法能否加速收敛", ""))
    assert pr.verify_chinese(b"%PDF", meta)["status"] == "ok"


def test_weasy_branch_gets_a_real_font_check(meta: dict,
                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """基线 §6-C2 的死开关：原先 font_warning 只有 matplotlib 分支会写。"""
    monkeypatch.setattr(pr, "_pdf_via_weasyprint", lambda html: b"%PDF-1.4 fake")
    monkeypatch.setattr(pr, "extract_text", lambda pdf: ("", ""))
    pdf, engine = pr.generate_pdf("## 一、结论\n\n内容 [1]\n", meta, "weasyprint")
    assert engine == "weasyprint"
    assert meta["extract"]["status"] == "no_text"
    assert "fonts-noto-cjk" in meta["font_warning"], "WeasyPrint 也要有中文字体兜底提示"


def test_weasy_failure_is_actionable(md: str, meta: dict,
                                     monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(html: str) -> bytes:
        raise OSError("cannot load libpango")

    monkeypatch.setattr(pr, "_pdf_via_weasyprint", boom)
    with pytest.raises(pr.PdfError) as exc:
        pr.generate_pdf(md, meta, "weasyprint")
    assert "fonts-noto-cjk" in str(exc.value) and "libpango" in str(exc.value)

    pdf, engine = pr.generate_pdf(md, meta, "auto")
    assert engine == "matplotlib" and pdf.startswith(b"%PDF"), "auto 必须降级而不是把任务打死"


def test_unknown_engine_is_refused(md: str, meta: dict) -> None:
    with pytest.raises(pr.PdfError, match="PDF_ENGINE"):
        pr.generate_pdf(md, meta, "word")


# ---------------------------------------------------------------- 字体探测

def test_cjk_font_probe_is_cached_and_honest(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pr, "_cjk_font_cache", None)
    name, note = pr.cjk_font()
    assert isinstance(name, str) and note, "探测结论必须带说明，不能只回一个空串装没事"
    assert pr.cjk_font() == (name, note)
    assert pr.pick_cjk_font() == name
    assert not any(sep in name for sep in ("/", "\\", ":")), "字体名不该混进文件路径"


def test_font_probe_falls_back_when_matplotlib_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pr, "_cjk_font_cache", None)
    import builtins
    real_import = builtins.__import__

    def blocked(name: str, *a: object, **kw: object):
        if name.startswith("matplotlib"):
            raise ImportError("no matplotlib")
        return real_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", blocked)
    font, note = pr.cjk_font()
    assert font == "" and "matplotlib" in note


def test_matplotlib_renderer_still_works_without_a_cjk_font(md: str, meta: dict,
                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    """没中文字体也得把文件交出来：降级出 PDF + 留下警告，比抛异常让用户啥都没有强。"""
    monkeypatch.setattr(pr, "pick_cjk_font", lambda: "")
    pdf, _ = pr.generate_pdf(md, meta, "matplotlib")
    assert pdf.startswith(b"%PDF")
    assert "中文字体" in meta["font_warning"]
