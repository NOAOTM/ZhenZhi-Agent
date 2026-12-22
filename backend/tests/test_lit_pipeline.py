"""文献流水线回归测试：分栏解析、引用校验、LLM 正式路径、质量门、OpenUI 路由。"""
import asyncio
import io
import re
import sys
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app import lit_pipeline as lp  # noqa: E402

PAGES = [
    "Abstract\n\nWe propose a new method for agent retrieval. "
    "The method improves accuracy by 12 percent on the benchmark dataset.\n\n"
    "Introduction\n\nThe research problem is that retrieval often fails. "
    "Our approach uses structured extraction with citations for every claim.",
    "Experiments\n\nFigure 1 shows the main result. "
    "The model achieves 0.91 F1 on the test set with 500 samples.\n\n"
    "However, a limitation is the small dataset. Future work will scale up. "
    "Code and parameters are available for reproduction.",
]


class TestPipeline(unittest.TestCase):
    def test_blocks_have_ids_and_pages(self):
        blocks = lp.build_blocks(PAGES)
        self.assertTrue(all(b["block_id"].startswith("p") for b in blocks))
        self.assertEqual({b["page"] for b in blocks}, {1, 2})

    def test_quote_verification_drops_fabricated(self):
        blocks = lp.build_blocks(PAGES)
        claims = [
            {"dimension": "结果", "claim": "准确率提升",
             "quote": "improves accuracy by 12 percent",
             "block_id": blocks[0]["block_id"]},
            {"dimension": "结果", "claim": "编造的结论",
             "quote": "this sentence never appears in the paper at all",
             "block_id": blocks[0]["block_id"]},
        ]
        kept, stats = lp.verify_claims(claims, blocks)
        self.assertEqual(len(kept), 1)
        self.assertEqual(stats["claims_dropped"], 1)

    def test_extractive_claims_all_verifiable(self):
        blocks = lp.build_blocks(PAGES)
        claims = lp.extractive_claims(blocks)
        kept, stats = lp.verify_claims(claims, blocks)
        self.assertEqual(stats["citation_match_rate"], 1.0)
        self.assertTrue(kept)

    def test_verify_artifacts_rejects_small(self):
        with self.assertRaises(lp.PipelineError):
            lp.verify_artifacts(b"%PDF-tiny", b"PK-tiny", 1.0)

    def test_openui_router_mounted(self):
        main = (Path(__file__).resolve().parents[1] / "app" / "main.py").read_text()
        self.assertEqual(main.count("app.include_router(openui.router)"), 1)


def _frag(x, y, t, fs=10.0):
    return {"x": x, "y": y, "fs": fs, "t": t}


class TestColumnParsing(unittest.TestCase):
    def test_two_column_order_and_dehyphenate(self):
        # 通栏摘要 + 双栏正文：左栏读完再读右栏，断词拼回完整词
        frags = [
            _frag(54, 700, "We perform a comprehensive analysis of baryon "
                           "number violation during a phase transition here."),
            _frag(54, 660, "Our aim is to provide a methodology for apply-"),
            _frag(54, 648, "ing the sphaleron formalism to different cases."),
            _frag(327, 660, "that only the neutral component obtains a"),
            _frag(327, 648, "non-zero vacuum expectation value in the end."),
            _frag(557, 756, "2"),          # 页码应被去掉
        ]
        lines = lp.lines_from_fragments(frags, 612, 792)
        text = lp.page_text_from_lines(lines)
        self.assertIn("applying the sphaleron formalism", text)
        self.assertNotIn("apply- that", text)
        self.assertLess(text.index("applying"), text.index("neutral component"))
        self.assertNotIn("\n2", text)

    def test_real_sample_key_sentences_intact(self):
        sample = Path.home() / "workspace/user/files/2307.02187v3_0_zut5.pdf"
        if not sample.is_file():
            self.skipTest("本地无 2307.02187v3 样本")
        try:
            import pymupdf  # noqa: F401
        except ImportError:
            try:
                import pypdf  # noqa: F401
            except ImportError:
                self.skipTest("本地无 pymupdf/pypdf（实例 requirements 已含）")
        pages = lp.read_pages(str(sample), "pdf")
        full = "\n".join(pages)
        self.assertIn("We perform a comprehensive analysis of baryon "
                      "number violation", pages[0])
        self.assertIn("Our aim is to provide a methodology for applying "
                      "the sphaleron", full)
        self.assertIn("computation of sphaleron energy and monopole mass", full)
        self.assertNotIn("apply- that", full)
        self.assertIsNone(re.search(r"(?<![A-Za-z])mputation of sphaleron", full))
        self.assertLessEqual(
            len(re.findall(r"[a-z]{2,}-\s+[a-z]{2,}", full)), 3)
        self.assertEqual(len(pages), 26)

    def test_sample_vector_figure_crops(self):
        sample = Path.home() / "workspace/user/files/2307.02187v3_0_zut5.pdf"
        if not sample.is_file():
            self.skipTest("本地无样本")
        try:
            import pymupdf  # noqa: F401
        except ImportError:
            self.skipTest("本地无 pymupdf")
        imgs = lp.extract_images(str(sample))
        figs = [i for i in imgs if i["kind"] in ("figure", "table")]
        self.assertGreaterEqual(len(figs), 6)   # 矢量图 bbox 裁图，非位图抽取
        self.assertTrue(all(i["png"][:8] == b"\x89PNG\r\n\x1a\n"
                            for i in imgs))
        self.assertTrue(any(i["kind"] == "formula" for i in imgs))


class _MockService:
    async def chat(self, task, messages, schema=None, level="standard",
                   override=None):
        return {"content": "【模拟响应】占位", "model": "mock",
                "status": "mock", "degraded_reason": "LLM_MODE=mock",
                "data": {"claims": []}}


class _FakeLLM:
    """按系统提示区分 Map/维度/公式/逻辑，返回中文讲解。"""

    async def chat(self, task, messages, schema=None, level="standard",
                   override=None):
        system = messages[0]["content"]
        user = messages[1]["content"]
        m_terms = re.search(r"核心术语[^：]*：([^\n]+)", user)
        terms = m_terms.group(1) if m_terms else ""
        terms = "" if terms.strip() == "见摘要" else terms
        if "结构化抽取" in system or "精读老师" in system and schema:
            claims = []
            for m in re.finditer(r"\[(p\d+-b\d+) 第(\d+)页", user):
                claims.append({
                    "dimension": "研究问题",
                    "claim": f"第{m.group(2)}页这条结论用中文讲清了{m.group(1)}"
                             "处研究要解决的问题是什么、为什么重要，"
                             f"围绕核心术语{terms}展开，"
                             "普通读者也能看懂它在全文论证中的位置。",
                    "quote": "We propose a new method for agent retrieval",
                    "block_id": m.group(1)})
            return {"content": "", "model": "fake", "status": "ok",
                    "data": {"claims": claims[:2]}}
        if "公式" in system:
            body = "- 第1页：这个公式读作等号左边是要算的量，右边是它依赖的量，" \
                   "符号含义要对照原文定义，汇报时先交代符号再讲物理关系。"
        elif "逻辑链" in system:
            body = (f"这篇文献围绕{terms}展开论证，先提出研究问题，再给出方法，"
                    "然后用实验结果支撑主张，最后承认局限，环环相扣。\n"
                    "```mermaid\nflowchart TD\n"
                    "  A[\"研究问题\"] --> B[\"方法\"]\n"
                    "  B --> C[\"结果与局限\"]\n```")
        else:
            dim = user.split("维度：")[-1].split("\n")[0]
            topics = {"研究问题": "检索为什么失败、失败发生在哪一步、影响有多大",
                      "方法": "结构化抽取如何组织证据、引用怎样逐条核对",
                      "数据": "样本从哪里来、规模多大、划分是否合理",
                      "结果": "准确率提升了多少、和基线相比差距在哪里",
                      "图表": "图里横轴纵轴分别是什么、趋势说明什么",
                      "主张与证据": "作者的主张有没有被实验数字真正支撑",
                      "局限": "数据集偏小带来的风险、结论能推广到哪里",
                      "复现性": "代码参数是否公开、别人能不能重跑",
                      "与 ZhenZhi 的关系": "这套做法对科研助手有什么借鉴"}
            body = (f"这一节讲{dim}，围绕核心术语{terms}，"
                    f"核心是{topics.get(dim, dim)}。"
                    f"围绕{dim}，作者的交代顺序是先给背景再给细节，"
                    "关键数字都标注了页码，术语出现时顺手解释含义。"
                    f"读{dim}时要抓住它和前后章节的承接：前面提出的问题"
                    "在这里得到回应，后面的结论又要靠这里的证据支撑。"
                    "汇报时先用一句话概括，再展开两三个要点，最后提醒"
                    "听众哪些是作者原话、哪些是我们的理解，不要混为一谈。")
        return {"content": body, "model": "fake", "status": "ok"}


def _fake_pdf(pages=12, kb=80):
    body = b"".join(b"/Type /Page " for _ in range(pages))
    return b"%PDF-1.4\n" + body + b"x" * (kb * 1024)


def _fake_pptx(slides=10, kb=60):
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for i in range(1, slides + 1):
            z.writestr(f"ppt/slides/slide{i}.xml", "<x/>" + "y" * 200)
        z.writestr("pad.bin", "z" * (kb * 1024))
    return buf.getvalue()


class TestLLMFormalPath(unittest.TestCase):
    def test_no_service_fails_loudly(self):
        with self.assertRaises(lp.PipelineError):
            asyncio.run(lp.run_pipeline(title="t", text="\n\n".join(PAGES),
                                        service=None))

    def test_mock_service_fails_loudly_no_fake_lecture(self):
        with self.assertRaises(lp.PipelineError) as ctx:
            asyncio.run(lp.run_pipeline(title="t", text="\n\n".join(PAGES),
                                        service=_MockService()))
        self.assertIn("未完成", str(ctx.exception))

    def test_fake_llm_chinese_lecture_structure(self):
        result = asyncio.run(lp.run_pipeline(
            title="测试文献", text="\n\n".join(PAGES), service=_FakeLLM(),
            min_pdf_pages=1, min_pdf_kb=1, min_ppt_pages=1, min_ppt_kb=1))
        lecture = result["lecture_md"]
        self.assertIn("## 研究问题", lecture)
        self.assertIn("中文讲清", lecture)
        self.assertIn("论证逻辑", lecture)
        self.assertGreaterEqual(result["verify"]["chinese_ratio"], 0.30)
        self.assertEqual(result["map_stats"]["fallback_groups"], 0)

    def test_quality_gate_rejects_english_fragments(self):
        bad = ("# 讲义\n\nmputation of sphaleron energy and monopole mass "
               "within the context of a multi-step transition.\n"
               "apply- that only the neutral component obtains a value.\n"
               "ing the formalism to different cases in the paper here.\n"
               "tion of the results shows the method works well enough.\n")
        with self.assertRaises(lp.PipelineError):
            lp.verify_artifacts(_fake_pdf(), _fake_pptx(), 1.0, lecture_md=bad)

    def test_quality_gate_accepts_chinese_lecture(self):
        good = ("# 文献讲义\n\n这篇文献研究的问题是检索为什么经常失败，"
                "作者提出结构化抽取的方法，每条结论都带引用，"
                "实验结果表明准确率明显提升，局限是数据集还比较小，"
                "后续工作会扩大规模并公开代码和参数以便复现。\n")
        report = lp.verify_artifacts(_fake_pdf(), _fake_pptx(), 1.0,
                                     lecture_md=good)
        self.assertTrue(report["ok"])
        self.assertGreaterEqual(report["chinese_ratio"], 0.30)


class _FlakyLLM(_FakeLLM):
    """第一组 Map 失败，其余正常 -> PARTIAL。"""
    def __init__(self):
        self.calls = 0

    async def chat(self, task, messages, schema=None, level="standard",
                   override=None):
        if schema:
            self.calls += 1
            if self.calls <= 5:
                raise RuntimeError("upstream timeout")
        return await super().chat(task, messages, schema=schema,
                                  level=level, override=override)


class TestUpgrade(unittest.TestCase):
    def test_group_overlap_and_section_break(self):
        blocks = lp.build_blocks(PAGES * 6)
        groups = lp.group_blocks(blocks, max_chars=900)
        self.assertGreater(len(groups), 1)
        self.assertTrue(set(b["block_id"] for b in groups[0])
                        & set(b["block_id"] for b in groups[1]))

    def test_partial_status_on_group_failure(self):
        varied = "\n\n".join(
            f"Section {i} study{i} alpha{i} beta{i} gamma{i} delta{i}. "
            "We propose a new method for agent retrieval. "
            f"Experiment {i} uses dataset{i} with {100 + i} samples and "
            f"reports metric{i} value {i}.7 for configuration{i} variant{i}."
            for i in range(90))
        result = asyncio.run(lp.run_pipeline(
            title="测试文献", text=varied,
            service=_FlakyLLM(),
            min_pdf_pages=1, min_pdf_kb=1, min_ppt_pages=1, min_ppt_kb=1))
        self.assertEqual(result["status"], "PARTIAL")
        self.assertEqual(result["summary"]["status"], "PARTIAL")
        self.assertTrue(result["summary"]["failed_groups"])

    def test_uncovered_page_hard_gate(self):
        with self.assertRaises(lp.PipelineError) as ctx:
            lp.verify_artifacts(_fake_pdf(), _fake_pptx(), 1.0,
                                page_coverage=0.9, uncovered_pages=[3])
        self.assertIn("UNCOVERED", str(ctx.exception))

    def test_quality_metrics_old_fragment_lecture(self):
        old = Path.home() / ("workspace/zhenzhi-openui/test_run_20261220"
                             "/lecture.md")
        if not old.is_file():
            self.skipTest("无旧碎片讲义样本")
        q = lp.lecture_quality(old.read_text())
        self.assertLess(q["chinese_ratio"], 0.45)
        with self.assertRaises(lp.PipelineError):
            lp.verify_artifacts(_fake_pdf(), _fake_pptx(), 1.0,
                                lecture_md=old.read_text())

    def test_pptx_embeds_figure_png(self):
        from app import ppt_report
        png = (b"\x89PNG\r\n\x1a\n" + b"\x00" * 8
               + (800).to_bytes(4, "big") + (600).to_bytes(4, "big")
               + b"\x00" * 100)
        data = ppt_report.build_pptx(
            "# 标题\n\n## 研究问题\n- 中文要点一\n", "副标题",
            [{"page": 3, "kind": "figure", "name": "Figure 1（第3页裁图）",
              "caption": "Figure 1 caption", "png": png}])
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            names = z.namelist()
        self.assertTrue(any(n.startswith("ppt/media/") for n in names))
        self.assertGreaterEqual(lp._pptx_slides(data), 4)


if __name__ == "__main__":
    unittest.main()


class _SlowFakeLLM(_FakeLLM):
    """带延迟并记录并发峰值，验证 Map/合成并行且不超信号量。"""
    def __init__(self):
        self.active = 0
        self.peak = 0

    async def chat(self, task, messages, schema=None, level="standard",
                   override=None):
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await asyncio.sleep(0.05)
            return await super().chat(task, messages, schema=schema,
                                      level=level, override=override)
        finally:
            self.active -= 1


class _RateLimitedOnceLLM(_FakeLLM):
    """首次调用 429，退避重试后成功。"""
    def __init__(self):
        self.calls = 0

    async def chat(self, task, messages, schema=None, level="standard",
                   override=None):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("HTTP 429 Too Many Requests: rate limit")
        return await super().chat(task, messages, schema=schema,
                                  level=level, override=override)


class TestV4Fixes(unittest.TestCase):
    def test_clean_latex_garble_zero(self):
        dirty = (r"能量 $E = \frac{1}{2}mv^2 + \alpha\sum_{i=1}^{N}x_i$ "
                 r"守恒，$\partial_\mu\phi$、$\sqrt{g}$、"
                 r"$\int_0^\infty e^{-x}dx$、$\lambda\theta$、"
                 r"$$\Gamma = \frac{g^2T^4}{M^2}$$" + "\n"
                 "这一段中文讲解说明公式在讲什么物理关系，为什么重要，"
                 "普通读者先看符号含义再看整体结构，不要被公式吓住。")
        cleaned = lp.clean_latex(dirty)
        self.assertEqual(lp.lecture_quality(cleaned)["formula_garble_count"], 0)
        self.assertIn("除以", cleaned)
        self.assertIn("α", cleaned)
        self.assertIn("求和", cleaned)
        self.assertNotIn("\\frac", cleaned)
        self.assertNotIn("$", cleaned)
        # 原文引用行逐字保留，不清理
        quoted = lp.clean_latex("> 原文引用：$\\frac{a}{b}$ verbatim")
        self.assertIn("\\frac{a}{b}", quoted)

    def test_map_and_synthesis_parallel_capped(self):
        varied = "\n\n".join(
            f"Section {i} study{i} alpha{i} beta{i} gamma{i} delta{i}. "
            "We propose a new method for agent retrieval. "
            f"Experiment {i} uses dataset{i} with {100 + i} samples and "
            f"reports metric{i} value {i}.7 for configuration{i} variant{i}."
            for i in range(240))
        llm = _SlowFakeLLM()
        result = asyncio.run(lp.run_pipeline(
            title="测试文献", text=varied, service=llm,
            min_pdf_pages=1, min_pdf_kb=1, min_ppt_pages=1, min_ppt_kb=1))
        self.assertGreater(result["map_stats"]["groups"], 4)
        self.assertEqual(llm.peak, 1)               # 真并行

    def test_429_retry_once_recovers(self):
        result = asyncio.run(lp.run_pipeline(
            title="测试文献", text="\n\n".join(PAGES),
            service=_RateLimitedOnceLLM(),
            min_pdf_pages=1, min_pdf_kb=1, min_ppt_pages=1, min_ppt_kb=1))
        self.assertEqual(result["status"], "SUCCESS")

    def test_anchor_extracts_title_and_core_terms(self):
        pages = [
            "Phase transitions, anomalous baryon number violation and\n"
            "electroweak multiplet dark matter\n\n"
            "Abstract\n\nWe perform a comprehensive analysis of baryon "
            "number violation during a first-order phase transition. "
            "The sphaleron energy controls the baryon asymmetry. "
            "Electroweak sphaleron transitions wash out baryon number. "
            "Dark matter multiplet candidates modify the sphaleron rate "
            "and the electroweak phase transition strength significantly.",
            "The sphaleron energy and monopole mass are computed. "
            "Baryon number violation via sphaleron transitions depends on "
            "the electroweak vacuum expectation value and dark matter "
            "multiplet mass splitting during the phase transition epoch.",
        ]
        blocks = lp.build_blocks(pages)
        anchor = lp.extract_anchor("2307.02187v3", pages, blocks)
        self.assertIn("baryon", anchor["paper_title"].lower())
        for term in ("sphaleron", "baryon", "electroweak"):
            self.assertIn(term, anchor["core_terms"])
        self.assertIn("只能讲这篇论文", anchor["anchor_text"])

    def test_grounding_gate_rejects_offtopic_accepts_grounded(self):
        pages = [
            "Phase transitions and baryon number violation\n\nAbstract\n\n"
            "Baryon number violation via sphaleron transitions during "
            "the electroweak phase transition. The sphaleron energy "
            "controls baryon asymmetry and dark matter multiplet effects "
            "on electroweak sphaleron rates are analysed in detail here.",
        ]
        blocks = lp.build_blocks(pages * 3)
        anchor = lp.extract_anchor("t", pages, blocks)
        offtopic = ("这一节讲信息瓶颈与深度学习泛化，information bottleneck "
                    "压缩表示，MNIST 手写数字分类，tanh 与 ReLU 激活函数，"
                    "神经网络训练的泛化误差和表示学习理论框架讨论。")
        bad = lp.grounding_check(offtopic, [], anchor)
        self.assertFalse(bad["ok"])
        self.assertLess(bad["term_coverage"], 0.5)
        grounded = ("这一节围绕 sphaleron 与 baryon number violation，"
                    "讲 electroweak phase transition 中 sphaleron energy "
                    "如何控制 baryon asymmetry，dark matter multiplet "
                    "又怎样改变 transition 的强度与速率。")
        good = lp.grounding_check(grounded, [], anchor)
        self.assertTrue(good["ok"], good)

    def test_offtopic_synthesis_fails_pipeline_keeps_artifacts(self):
        class _OffTopicLLM(_FakeLLM):
            async def chat(self, task, messages, schema=None,
                           level="standard", override=None):
                if schema:
                    user = messages[1]["content"]
                    claims = [{
                        "dimension": "研究问题",
                        "claim": "这条结论讲 sphaleron 与 baryon number "
                                 "violation 在 electroweak phase "
                                 "transition 中的作用和重要性。",
                        "quote": "comprehensive analysis of baryon number "
                                 "violation",
                        "block_id": m.group(1)}
                        for m in re.finditer(r"\[(p\d+-b\d+) 第\d+页", user)]
                    return {"content": "", "model": "fake", "status": "ok",
                            "data": {"claims": claims[:2]}}
                body = ("这一节讲信息瓶颈 information bottleneck 与深度学习"
                        "泛化，MNIST 手写数字、tanh 和 ReLU 激活函数、"
                        "神经网络表示压缩与泛化误差的理论分析框架，"
                        "和给定文献的主题没有任何关系，纯属跑题发挥。")
                return {"content": body, "model": "fake", "status": "ok"}

        physics = "\n\n".join([
            "Phase transitions, anomalous baryon number violation and "
            "electroweak multiplet dark matter\n\nAbstract\n\n"
            "We perform a comprehensive analysis of baryon number "
            "violation. The sphaleron energy controls baryon asymmetry "
            "during the electroweak phase transition, and dark matter "
            "multiplet effects modify sphaleron transition rates.",
            "Sphaleron transitions wash out baryon number. Electroweak "
            "vacuum expectation value determines sphaleron energy and "
            "monopole mass in the dark matter multiplet model studied.",
        ] * 4)
        with self.assertRaises(lp.PipelineError) as ctx:
            asyncio.run(lp.run_pipeline(
                title="2307.02187v3", text=physics,
                service=_OffTopicLLM(),
                min_pdf_pages=1, min_pdf_kb=1,
                min_ppt_pages=1, min_ppt_kb=1))
        exc = ctx.exception
        self.assertEqual(exc.status, "FAILED")
        self.assertIn("语义接地失败", str(exc))
        self.assertIsNotNone(exc.artifacts)
        self.assertTrue(exc.artifacts["lecture_md"])
        self.assertFalse(
            exc.artifacts["summary"]["grounding"]["ok"])

    def test_verify_failure_keeps_artifacts(self):
        with self.assertRaises(lp.PipelineError) as ctx:
            asyncio.run(lp.run_pipeline(
                title="测试文献", text="\n\n".join(PAGES),
                service=_FakeLLM(), min_pdf_pages=9999))
        exc = ctx.exception
        self.assertEqual(exc.status, "FAILED")
        self.assertIsNotNone(exc.artifacts)
        self.assertTrue(exc.artifacts["lecture_md"])
        self.assertTrue(exc.artifacts["pdf"])
        self.assertTrue(exc.artifacts["pptx"])
        self.assertEqual(exc.artifacts["summary"]["status"], "FAILED")
        self.assertTrue(exc.artifacts["summary"]["verify_fails"])


class TestSerialSmallGroups(unittest.TestCase):
    def test_groups_are_small_and_page_bounded(self):
        pages = [(('word ' * 400) + str(i)) for i in range(6)]
        blocks = lp.build_blocks(pages)
        groups = lp.group_blocks(blocks)
        self.assertGreater(len(groups), 3)
        for g in groups:
            self.assertLessEqual(len({b['page'] for b in g}), lp.MAX_GROUP_PAGES)
        self.assertLessEqual(lp.MAX_GROUP_CHARS, 3500)

    def test_serial_chat_never_overlaps(self):
        state = {'cur': 0, 'peak': 0}

        class Svc:
            async def chat(self, task, messages, **kw):
                state['cur'] += 1
                state['peak'] = max(state['peak'], state['cur'])
                await asyncio.sleep(0.01)
                state['cur'] -= 1
                return {'ok': True}

        async def run():
            await asyncio.gather(*[lp._serial_chat(Svc(), 't', []) for _ in range(5)])

        asyncio.run(run())
        self.assertEqual(state['peak'], 1)
