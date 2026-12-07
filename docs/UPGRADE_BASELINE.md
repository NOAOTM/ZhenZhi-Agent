# UPGRADE_BASELINE —— 深度科研分析工作流升级基线核查

生成时间：2026-12-07 · 核查人：QoderCN · 仓库：`D:\Backup\Python\Competition`（分支 main，HEAD `cca3930`）

本文件是任务书 §2「执行前事实核查」的交付物。**只记录事实与文件行号，不含改进建议**；
所有行号都在改动前采集，改动后如失效，以 `docs/GRAPH_REFACTOR.md` 的映射表为准。

---

## 1 仓库树与依赖文件

```
backend/app/
  agent/__init__.py, agent/research_graph.py(529)      ← 本次重构目标
  auth.py  config.py  db.py  diagrams.py  image_gen.py  jobs.py(2100+)
  llm/{base,mock,ollama,repair,scheduler}.py
  main.py  pdf_report.py(481)  plot_3d.py  storage.py(771)  web_search.py(152)
  routes/{advanced_research,conversations,files,misc,prefs,prompts,structured}.py
frontend/components/{ThinkingWindow(199),TaskProgressPanel,ResearchReport,MermaidBlock,Jobs,Shell,...}.tsx
docs/api.yaml · docs/ui/*  README.md  PROMPT.md  .env.example(149)  docker-compose.yml
```

| 依赖清单 | 是否存在 | 内容摘要 |
|---|---|---|
| `pyproject.toml` | **不存在** | — |
| `setup.cfg` / `Pipfile` / `poetry.lock` / `Makefile` / `pytest.ini` / `ruff.toml` / `mypy.ini` | **全部不存在** | 无 lint/type 配置，无测试配置 |
| `backend/requirements.txt` | 存在 | fastapi 0.115.6 / uvicorn 0.32.1 / pydantic 2.10.4 / pydantic-settings 2.7.0 / **httpx 0.28.1** / json5 / jsonschema / **pypdf 5.1.0** / matplotlib / **markdown≥3.6** / **jinja2≥3.1** / **weasyprint≥62.0** / scipy / numpy |
| `frontend/package.json` | 存在 | next 14.2.21 / react 18.3.1 / mermaid 11.17.2 —— **无任何图形库**（reactflow/cytoscape/d3 均未引入） |

**本机 Python 环境实测**（`python -c importlib.util.find_spec`，Python 3.14.7）：

| 包 | 状态 | 版本 |
|---|---|---|
| pandas | 已装 | 3.0.6 |
| weasyprint / markdown / jinja2 / pypdf / matplotlib / scipy / numpy / httpx / fastapi / pytest | 已装 | 70.0 / 3.11.4 / 3.1.6 / 6.20.0 / 3.11.2 / 1.16.3 / 2.4.6 / 0.28.1 / 0.115.6 / 8.3.4 |
| **openpyxl** | 升级前**缺失** → 本次已安装 | 3.1.5（+ et-xmlfile 2.0.0） |
| **xlrd** | 升级前**缺失** → 本次已安装 | 2.0.2 |
| defusedxml | 缺失（现解析器不依赖它） | — |

> `openpyxl` / `xlrd` 由 `python -m pip install` 从 PyPI 安装（本机 GitHub 资产下载被网络拦截，PyPI 正常），
> 并已同步写入 `backend/requirements.txt`。除此之外未改动任何依赖版本。

## 2 符号出现位置（全仓 grep，已排除 node_modules/.git/.pytest_cache）

| 检索符号 | 命中 | 位置 |
|---|---|---|
| `research_graph.py` | 文件存在 | **`backend/app/agent/research_graph.py`（529 行）** |
| `graph.py` | 0 | 不存在 |
| `build_graph` | 0 | 不存在 |
| `StateGraph` | 1 | `agent/research_graph.py:5`（**只是注释**：「将来要换成 StateGraph 只需重接边」） |
| `compile(` | 30 | 全部是 `re.compile(...)`，**无 LangGraph 图编译** |
| `plan_report` | 0 | 不存在 |
| `research_section` | 0 | 不存在 |
| `write_section` | 0 | 不存在 |
| `reflect` | 0 | 不存在 |
| `pd.read_excel` / `ExcelFile` / `to_excel` | 0 | 不存在 |
| `load_workbook` / `openpyxl` | 0 | 升级前不存在（本次新增于 `excel_tool.py`） |
| `xlrd` / `xlwt` / `win32com` / `VBA` | 0 | 不存在 |
| `Tavily` / `tavily` | 10 / 16 | `web_search.py`（模块 docstring、`_cfg`、请求头、缓存 key、错误文案）、`config.py:70-71`、`main.py:56`、`requirements.txt:11`、`.env.example:97`、`docs/api.yaml` |
| `search_depth` | 1 | **`web_search.py:111` 硬编码 `"basic"`** |
| `include_raw_content` | 0 | **从未设置** |
| `reportlab` / `fpdf` / `xhtml2pdf` / `pdfkit` | 0 | 不存在 |
| `weasyprint` | 14 | `pdf_report.py`（`weasyprint_ready`、`_pdf_via_weasyprint`、`_TMPL`、CSS）、`config.py:79`、`requirements.txt:15`、`backend/Dockerfile`、`docs/api.yaml` |
| `pandas` | 0 | 升级前全仓零引用 |

### 2.1 关于「research_graph.py 不存在」分支的结论

任务书 §2.3 的条件**不成立**：文件存在、且是被 `jobs.py` 正式调用的活代码。
因此本次是**原地重构 + 兼容层**，不是新建迁移；§4 的 `research_graph/` 包结构按「优先复用现有目录」原则
落到既有位置：

| 任务书要求的位置 | 本仓库实际落点 | 理由 |
|---|---|---|
| `research_graph/state.py` | `backend/app/agent/research_graph.py::ResearchState` | 状态已是 TypedDict，拆文件只会让 jobs 的 import 面变大 |
| `research_graph/graph.py`/`nodes.py` | 同文件 `NODES` + 新增节点函数 | 同上 |
| `research_graph/prompts.py` | **新建 `backend/app/agent/prompts.py`** | 提示词确实该独立（任务书 §1.5 要求模板化） |
| `research_graph/tools/excel_tool.py` | **新建 `backend/app/excel_tool.py`** | 表格解析归 storage 层，与 agent 包无关 |
| `research_graph/tools/tavily_tool.py` | 既有 `backend/app/web_search.py` | 已存在，原地增强 |
| `research_graph/tools/pdf_tool.py` + `renderers/*` | 既有 `backend/app/pdf_report.py` | 已存在，原地增强 |
| `research_graph/stores/evidence_store.py` | **新建 `backend/app/agent/evidence.py`** | 证据 ID 是图内概念，不放全局 storage |
| `research_graph/stores/artifact_store.py` | 既有 `backend/app/storage.py::write_artifact/write_report` | 已存在 |
| `research_graph/cli.py` | **新建 `backend/app/agent/cli.py`** | 便于离线复现与冒烟 |
| `tests/…` `docs/…` | 仓库根新建 `tests/`（此前**零测试**） | 任务书 §4 明确要求 |

## 3 现有 Excel 解析的输入输出契约（§2.4）

全部集中在 `backend/app/storage.py`，**只用标准库 `zipfile` + `xml.etree`**；`docs/api.yaml:172`
甚至把「无第三方依赖」写成了对外承诺：`支持 csv/tsv/txt/md/log/json/xlsx/xlsm（标准库 zipfile+ElementTree 解析，无第三方依赖）`。

| 函数 | 位置 | 签名与返回 |
|---|---|---|
| `_col_index` | storage.py:315 | `("B7") -> 1`，处理 XLSX 跳格 |
| `_shared_strings` | :325 | `xl/sharedStrings.xml -> list[str]`，缺文件返回 `[]` |
| `_cell_text` | :337 | 单元格 -> **`str`**（`t="s"`查文本池 / `t="b"`→`TRUE|FALSE` / `t="e"`→`""`） |
| `_sheet_names` | :355 | 正则 `^xl/worksheets/sheet\d+\.xml$`，按编号排序 |
| `sheet_rows` | :361 | `(path, *, max_rows=20000) -> (list[list[str]], truncated)`，**含表头** |
| `_rows_to_csv` | :406 | 二维文本 -> CSV 串 |
| `table_rows` | :422 | `(path, ext, *, limit_bytes=8MB) -> (list[dict], truncated)` |
| `read_document` | :460 | `(path, ext) -> (list[str], truncated)`，XLSX 走 CSV 文本 |
| `excerpts` | :752 | `(rec, query, budget_tokens=1600) -> str` |

**格式与拒绝口径**（`storage.py:22-28`）：`SHEET_EXT={"xlsx","xlsm"}`、`LEGACY_SHEET_EXT={"xls"}`、
`TABLE_EXT={csv,tsv,txt,md,log,json,xlsx,xlsm,xls}`；无 MIME 校验，扩展名由 `_safe_ext`(:226) 归一。
逐字拒绝文案（必须原样保留，前端与用户都依赖它）：

- `:430` 旧版 .xls：`旧版 .xls 是二进制表格，当前解析器不支持；请在 Excel 里另存为 .xlsx 或 .csv 后重新上传`
- `:372` `XLSX 里没有工作表，文件可能已损坏或不是 Excel 导出的表格`
- `:379` `XLSX 打不开（不是有效的 zip 容器）：{exc}`
- `:383` `XLSX 工作表 XML 解析失败（文件被截断或加密？）：{exc}`
- `:436` `XLSX 里只有表头或全空，没有可绘图的数据行`
- `:482` `XLSX 解析结果为空：表里没有可读的单元格内容`
- `:457` `「.{ext}」不是可解析的表格；请另存为 CSV 或 XLSX 后再绘图`

其余契约要点：

| 维度 | 现状 |
|---|---|
| sheet 选择 | **只取第一张**（`names[0]`，:374），docstring 说明是刻意行为 |
| header 行 | 永远是过滤后的第 1 行；**空行在选表头之前就被丢弃**（:434），所以首部空行会顶掉表头位置 |
| 列名规则 | `(c or f"列{i+1}").strip()`（:437）→ 空表头补 `列N`；**重名由 `dict(zip())` 静默塌陷，后值覆盖前值** |
| dtype | XLSX/CSV 一律 **`str`**；日期与数字以原始序列文本出现；只有 JSON 分支保留原生类型（`None`→`""`） |
| 合并单元格 | 只有锚点有值，其余 `""`（行宽在 :401-402 补齐到最宽行） |
| 公式 | 只读 `<v>` **缓存值**，从不读 `<f>` 公式文本；`t="e"` 错误值当空 |
| 样式 | 完全忽略 |
| 上限 | `TABLE_MAX_ROWS=20000`(:35)、`SHEET_XML_CAP=16MB`(:36，截断即 `truncated=True`)、`limit_bytes=8MB`（仅 CSV 分支）、`MAX_UPLOAD=5GB`(:31，由 `max_upload_gb` 注入) |
| 超时 | 解析本身无超时，由调用方施加：`jobs.py:327 _await_thread` + 节点预算 `load:60s`/`attach:node_timeout_retrieve`（`config.py:215,217`），线程卸载用 `run_in_threadpool`/`asyncio.to_thread` |
| 异常 | 只抛 `ValueError`（中文，直接给用户）+ `TooLarge`(:43) + `BinaryContent`(:47)；`index_file` 捕获后写 `index_status=error`(:591-597) |

**消费方**（改动必须同时满足）：`routes/files.py:80-97`（`GET /api/files/{fid}/table` →
`{name,ext,rows,columns,truncated,preview}`，前端契约 `FileTableMeta` `lib/api.ts:421-428`，
调用者 `DataChart.tsx:40`、`Surface3D.tsx:95`）；`jobs.py:445 _table_rows`（:643 3D、:679 plot_data、:1254 run_chart）；
`plot_3d.py:332 xyz_from_rows`（:350 `float(str(v).strip())`）；文本路径 `research_graph.py:217` 与 `jobs.py:416`
经 `storage.excerpts → read_document → _rows_to_csv`，**XLSX 是以 CSV 文本进 LLM 的**。

## 4 现有图的状态、节点、边、工具调用与输出（§2.5）

`backend/app/agent/research_graph.py`：**不是 LangGraph**，是 5 个 async 节点顺序 `await`。

- 状态：`ResearchState(TypedDict, total=False)` :81-97，字段
  `query / file_ids / sources / literature_text / markdown / mermaid / pdf_rel_path / error / pdf_error / diagram_error / model / llm_status / file_names`
  —— **全部 JSON 可序列化**（dict/list/str），没有 DataFrame/Workbook，符合任务书 §3.5 的既有事实。
- 上下文：`RunCtx` dataclass :100-113（`jid/tr/service/settings/uid/level/override/stream/emit/state`），由 `jobs.py:1327` 注入。
- 节点与预算：`NODES` :488-494 = `search → retrieve → reason → diagram → export`；
  `NODE_TIMEOUT` :41-47 = 30/45/300/90/150s，实际取 `settings.node_timeouts()`（`config.py:206-226`）。
- 边：无分支、无循环、无并行；`run_research` :500-528 每节点前查 `db.cancel_requested`，
  `FATAL_NODES={"reason"}` :497 —— reason 失败整任务落终态，其余节点失败=记 error + 红色日志 + 降级继续。
- 超时封装：`with_timeout`/`_tagged`/`NodeTimeout(asyncio.TimeoutError)` :54-77。
- 工具调用：`web_search.search` :161、`storage.excerpts` :217、`ctx.stream("reason", …)` :272、
  `ctx.service.chat("classify", …)` :336、`pdf_report.generate_pdf` :399、`storage.write_artifact/write_report` :382,460。
- 提示词：`ANALYZE_SYSTEM` :116-132、`DIAGRAM_SYSTEM` :134-143、`SECTION_HINT` :31-37、`REPORT_WORDS=1000` :30、`INPUT_CHAR_CAP=6000` :51。
- 输出：`storage.write_report(jid,"report.pdf",pdf)` → `/api/reports/{jid}/report.pdf`；
  降级时 `write_artifact(jid,"report.md")` → `/api/artifacts/{jid}/report.md`；Mermaid 落 `logic-graph.mmd`。
- **对外契约（不可破坏）**：只有 `jobs.py:16` 导入 `RunCtx, run_research`；
  `jobs.py:1349-1375` 读取 `state` 的 `markdown/mermaid/pdf_rel_path/pdf_error/sources/model/llm_status/error`
  并写进 job result；`routes/advanced_research.py:119-120` 与 `ResearchReport.tsx` 再消费同一份 result。

## 5 现有联网检索与 PDF 的事实

**Tavily（`web_search.py`）**：`configure` :24 / `search` :93 / `status` :64 / `_shape` :75；
请求体 :111-112 = `{"query": q[:500], "topic": "general", "search_depth": "basic", "max_results": 5, "include_answer": true}`；
`POST {base}/search` + `Authorization: Bearer <TAVILY_API_KEY>`；超时 `max(5, tavily_timeout=20)`、
`connect=8.0`；重试 `max(0,min(2,settings.max_retries))` 次、退避 `1.2*(attempt+1)`s；
缓存 key `sha256("tavily|general|5|<q[:1200]>")`、TTL `search_cache_hours=24h`；
**本模块无并发上限**；错误已分类（401/403 鉴权、429 限流、≥500 服务异常、其它非 2xx、超时、网络异常、解析失败）；
每条来源 `{title[:180], url[:400], snippet=content[:700], score, published[:32]}`，`answer[:2000]`。
`tavily-python` 未引入（`requirements.txt:11` 明确「走 httpx 直连 REST」）。

**PDF（`pdf_report.py`）**：`generate_pdf(markdown, meta, engine) -> (bytes, engine)` :459，
引擎分支 `auto|weasyprint|matplotlib` :462-481；HTML 模板与 CSS 是**内联字符串** :239/:266（仓库内无 .html/.j2 文件）；
markdown 扩展 `["extra","sane_lists","fenced_code"]` :296；`_escape_raw_html` :226 防 XSS。

| 任务书要求的版式要素 | 现状 | 证据 |
|---|---|---|
| 目录 TOC | **缺失** | 无 `toc` 扩展、模板无「目录」 |
| 参考文献 + [1][2] 映射 | **半缺失** | `参考来源 <ol class=refs>` :288 只列 sources，无锚点、不与正文 `[n]` 对齐；且标题是「参考来源」不是「参考文献」 |
| 附录 | 已存在 | :280 `附录 · 论证逻辑图` |
| 页眉 | 已存在 | CSS `@top-right` :243；matplotlib `stamp()` :375 |
| 页脚 + 页码 | 已存在 | `@bottom-center "第 X 页 / 共 Y 页"` :241；matplotlib 只有「第 X 页」无总数 :373 |
| 封面页 | **缺失** | 标题块内联 :270-277，无分页 |
| 中文字体 | 部分 | matplotlib 分支有 `pick_cjk_font` :321 并写 `meta["font_warning"]`；**WeasyPrint 分支不探测字体，`font_warning` 永远为空** |
| Mermaid 矢量图 | **缺失** | `meta["svg"]` 恒 `""`（`research_graph.py:432`）；`config.report_render_svg` :81 **全仓无人读取（死开关）** |
| 公式 LaTeX | **缺失** | `$...$` 原样输出（提示词却要求写 `$...$`，`research_graph.py:126`） |
| 表格样式 | 已存在 | CSS :258-260 |

## 6 基线风险清单

**A. 必须保持兼容（改了就是回归）**

1. `RunCtx` 与 `run_research(ctx)` 的签名、`ResearchState` 已有字段的语义（`jobs.py:16,1327,1349`）。
2. job result 的键：`markdown/mermaid/pdf_url/pdf_error/sources/model/llm_status/error`
   （`advanced_research.py` 与 `ResearchReport.tsx` 直接消费）。
3. `GET /api/files/{fid}/table` 的返回形状与 `FileTableMeta` 前端契约；`list[dict[str, Any]]` 且列名规则不变。
4. 所有中文拒绝/降级文案（§3 列出的逐字串）——它们是用户可见契约，也是既有测试口径。
5. `storage` 的硬上限与 `truncated` 语义（20000 行、16MB XML、8MB CSV、5GB 上传）。
6. `web_search.search()` 的返回键 `ok/skipped/cached/sources/answer/error`；缓存 key 变更需同时使旧缓存失效。
7. `pdf_report.generate_pdf()` 的 `(bytes, engine)` 返回与 `PdfError` 中文语义、内存排队与串行锁。
8. `Host/Origin` 伪造头（image_gen，与本任务无关但同仓，禁止顺手改）。

**B. 可以改变（本次就是要改）**

1. 解析引擎：新增 pandas+openpyxl 路径，旧标准库路径**不删除**，由 `EXCEL_PARSER` feature flag 切换（§3.1）。
2. `search_depth` `basic → advanced`、新增 `include_raw_content`、`max_results` 可配、加并发闸门。
3. 图结构：允许新增节点与有界循环（plan/section/reflect），但默认链路的致命节点判定保持「reason 失败=任务失败」。
4. PDF 版式：新增目录、参考文献锚点、封面、WeasyPrint 字体探测与中文可提取性自检。
5. `docs/api.yaml:172` 的「无第三方依赖」表述需同步修订（它已不再成立）。

**C. 已识别的既有缺陷（本次一并处理或如实记录）**

1. `report_render_svg` 是死开关；`meta["svg"]` 恒空。
2. WeasyPrint 分支不设 `font_warning` → 缺中文字体时用户拿到方块 PDF 且无任何提示。
3. 缓存 key 未包含 `search_depth`/`include_raw_content`：改参数后旧缓存会在 24h 内继续返回旧口径结果。
4. `table_rows` 里 `.xls` 直接拒绝，但 `TABLE_EXT` 含 `xls`，导致前端把 `.xls` 当可解析表格提交后才报错。
5. 全仓**零测试**（无 `tests/`、无 `conftest.py`、无 `pytest.ini`），`.pytest_cache/` 是残留。
6. `research_graph.py:2` 文档串声称「五个 async 节点」，任何新增节点都必须同步这段描述，否则注释与代码打架。

---

核查结论：目标文件、节点函数、状态定义、参数传递链均真实存在，未发现需要「停止修改」的阻塞项；
`openpyxl`/`xlrd` 已补齐并可导入；`pandas` 本机已存在。下一步按 §3 非协商约束实施，
每阶段结束跑 `tests/` 后再进入下一阶段。
