# PDF_REPORT —— 报告排版、页码与中文可提取性

对应任务书 §1.4 / §3.12。实现文件：[backend/app/pdf_report.py](file:///D:/Backup/Python/Competition/backend/app/pdf_report.py)。
两条渲染链路产出**同一套内容**，只有排版方式不同：

| 引擎 | 触发条件 | 目录页码来源 | 本机是否端到端验过 |
|---|---|---|---|
| `weasyprint` | `PDF_ENGINE=weasyprint`，或 `auto` 且 pango/字体齐备 | CSS `target-counter(attr(href), page)` | **否**——本机缺 `libpango-2.0-0`，`import weasyprint` 直接 OSError，只验到 HTML 结构 |
| `matplotlib` | `PDF_ENGINE=matplotlib`，或 `auto` 时 WeasyPrint 失败自动降级 | 先布局后插目录的两趟算式 | **是**——`tests/unit/test_pdf_renderer.py` 用 pypdf 反读逐页文本核对 |

`auto` 是默认且推荐值：WeasyPrint 不可用时**降级而不是把任务打死**，日志留一条 WARNING。
显式点名 `weasyprint` 而本机跑不动时，`generate_pdf` 抛 `PdfError`，提示里带 `fonts-noto-cjk` 与缺失库名——
不静默换引擎，因为换引擎就等于换了排版结果，用户有权知道。

---

## 1 版式结构（`REPORT_PREFACE=true`）

```
第 1 页  封面    ：主标题 + 信息表 + [n] 口径说明（无页眉页脚，不参与编号）
第 2 页  目录    ：h2/h3 两级 + 真实页码（续页不重复「目录」标题）
第 3 页起 正文   ：Markdown 转 HTML 后排版
        参考文献 ：编号 = 提示词里的 [n]
        附录 · 论证逻辑图：Mermaid 源码 + 文字版链路
        附录 · 证据台账：编号 | 标题 | 子问题 | 原文节选有无
页脚 第 N 页 / 共 M 页    页眉 真知 Agent · 深度文献分析报告
```

`REPORT_PREFACE=false` 完全退回升级前的首页版式（首页参与编号、连附录都不加）。
它刻意做成**不改代码就能关的闸门**：线上万一排版错位，先把版式关回去再排查。

## 2 参考文献编号的不变量（最容易错的地方）

`[n]` 的编号口径是「**模型看到的下标**」，不是「有链接的来源序号」：

- 占位来源（如 Tavily 的「直接回答」，没有 URL）**也占一个号**，渲染成 `[3] Tavily 直接回答 —（检索摘要，无独立链接）`。
  一旦把它跳过，正文里所有 `[3]` 之后的引用全部指错行——这是静默错误，PDF 看起来完全正常。
- 模型自己在「## 参考文献」里粘的、检索结果里没有的 URL，作为 `extra` 追加在清单末尾，**占展示编号但不进 `[n]` 可点范围**
  （`citable_refs()` 只数非 extra）。宁可那个 `[7]` 不可点，也不能让它指向一条不相干的来源。
- `strip_reference_section()` 只摘走「参考文献」这一节（找到下一个标题为止），
  **该节之后模型新写的章节仍留在正文里**——早先整段截断的实现会连「致谢」一起吃掉。

对应测试：`test_placeholder_source_keeps_its_number`、`test_citable_refs_excludes_fabricated_links`、
`test_appended_sections_are_not_lost_with_the_reference_list`。

## 3 正文引用变成可点锚点

`anchor_headings()` 给 h2/h3 补 `id="sec-N"`（同时产出目录条目），`linkify_citations(html, count)` 再把
`[n]` 包成 `<a class="cite" href="#ref-n">`。三条不替换的规则：

1. `<pre>` / `<code>` 内部的方括号不动——代码块里的 `arr[1]` 不是引用；
2. 标签属性内部的方括号不动——`href="?x=[1]"` 被改写就坏了链接；
3. `n > citable_refs` 越界编号保持纯文本——不可点 ≠ 点错。

## 4 matplotlib 分支为什么要两趟

纯文本分页必须先知道「每个标题落在第几页」才能写目录，而目录本身又要占页数——**循环依赖**。
解法是同一份宽度估算跑两趟：

```
第一趟 measure：只算分页（_layout_blocks 不产生绘制指令，只记录 heads[(相对页, 层级, 标题)]）
        ↓  offset = 1 + _toc_pages(目录行数)
第二趟 draw   ：封面 + 目录 + 正文 + 附录，落成「指令表」ops，再交给 _render 出 PDF
```

`_toc_pages(n)` 是纯算式，`_toc_ops()` 是逐行绘制，两者必须给出同一个页数，否则正文绝对页码整体错位。
两处不一致时打 WARNING（`目录页数与预估不一致`），并且**以实际渲染页数为准**重算偏移。
行数为 0 时不占目录页——空目录页会让每页页码偏一位而看不出来。
这套算式能成立的前提是 `wrap()` / `text_width()` 只用自写的宽度估算，不掺字体度量，两趟结果才会完全一致。

## 5 中文到底有没有渲染出来（§3.12 的硬要求）

`pdf_rel_path` 有值 ≠ 报告能看：缺 CJK 字体时 matplotlib 照样吐得出一个「看起来正常」的文件，打开全是方块。
所以 `generate_pdf` 渲染完必须再过 `verify_chinese(pdf, meta)`，**两条引擎都会走**（升级前只有 matplotlib 分支会写 `font_warning`）。

状态必须分开，不能混成一句「失败」：

| `meta["extract"]["status"]` | 含义 | 是否写 `font_warning` |
|---|---|---|
| `ok` | 提取到足够中文（`cjk_chars` 达阈值） | 否 |
| `partial` | 中文提取到了一部分 | 是 |
| `no_cjk` | 有文本层但一个汉字都没有 | 是 |
| `no_text` | 整份 PDF 提不出文本层 | 是（点名 `fonts-noto-cjk`） |
| `unchecked` | 没装 pypdf，无法自检 | **否**——没检 ≠ 有问题，不能编出一条警告 |

字体本身先由 `cjk_font()` 探测一次并缓存，返回 `(字体名, 探测说明)`；`/health` 里能看到
`pdf.cjk_font` 与 `pdf.font_probe`。探测不到也会**照常出 PDF** 并留下警告，而不是抛异常让人什么产物都没有。

**为什么用 pypdf 而不是 `pdftotext`**：任务书 §3.12 说「pdftotext 或等价工具」。部署镜像不保证有 poppler，
起子进程还要处理编码和路径注入；pypdf 已在 `requirements.txt` 里，进程内直接读文本层，与任务书意图等价。
人工复核仍可用：

```bash
pdftotext -enc UTF-8 cli-out/report.pdf - | grep 参考文献
```

## 6 其它工程约束

- **转义**：Jinja 模板没开 `autoescape`，所以所有用户可控字段（标题/问题/文件名/来源标题）在模板里显式 `| e`。
  报告标题来自模型输出，`</title><script>` 这类内容必须变实体——PDF 也是会被打开的文件。
- **并发与内存**：`pdf_lock()` 是全局信号量（同一时刻 1 个渲染），`MemAvailable` 低于 `MIN_FREE_MEM_MB`（默认 1200）
  时排队而不是并发跑；渲染在 `asyncio.to_thread` 里执行，不阻塞事件循环。
- **落盘校验**：`storage.write_report` 写完后核对字节数，不一致直接 `OSError`——半截 PDF 比导出失败更糟。
- **产物保留**：`REPORT_RETAIN_HOURS`（默认 24h）后由 `storage.cleanup_reports` 清掉。

## 7 测试与手工验证

```bash
python -m pytest tests/unit/test_pdf_renderer.py -v      # 26 项：HTML 结构 + matplotlib 真渲染 + 自检四态
python -m app.agent.cli --query "任意问题" --mock --no-web --out ../cli-out
# 打开 ../cli-out/report.pdf：封面→目录→正文→参考文献→两个附录，目录页码与正文实际页一致
```

WeasyPrint 链路要在装了 pango 的机器上补一次端到端确认：
`PDF_ENGINE=weasyprint python -m app.agent.cli --query ... --out ../cli-out`，
核对目录页码由 `target-counter` 生成、PDF 大纲（bookmark）可见。
