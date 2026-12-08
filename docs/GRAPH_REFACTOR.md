# GRAPH_REFACTOR —— 深度科研分析工作流的结构与不变量

对应任务书 §1.3 / §3.1 / §3.9 / §3.10。改动文件：
[backend/app/agent/research_graph.py](file:///D:/Backup/Python/Competition/backend/app/agent/research_graph.py)、
新拆出的 [evidence.py](file:///D:/Backup/Python/Competition/backend/app/agent/evidence.py) 与
[prompts.py](file:///D:/Backup/Python/Competition/backend/app/agent/prompts.py)、
离线入口 [cli.py](file:///D:/Backup/Python/Competition/backend/app/agent/cli.py)。

---

## 1 它仍然不是 LangGraph

升级前是手写的串行 `await` 序列（529 行的 `research_graph.py`），升级后**依然是串行 `await`**，
只是把节点表、预算、状态契约显式化了。理由写在 `docs/UPGRADE_BASELINE.md` §1：
`langgraph` 不在 `requirements.txt` 里，本机也没有安装；引入它等于为一条线性链路加一个运行时依赖。
所以 §4 要的「DAG 编排」在这里落地为：**节点是纯函数 `(ctx) -> None` + 状态是一个 `TypedDict` + 顺序是一张可替换的表**。
真要换 LangGraph，只要把 `NODES` / `DEEP_NODES` 换成 `StateGraph` 的 `add_node`，节点函数与状态契约无需改动。

## 2 目录决策：为什么没有 `agent/research_graph/` 包

任务书 §4 画的是 `research_graph/` 目录（`nodes/ tools/ renderers/ stores/`）。实际摊平进现有
`backend/app/` —— 理由是 `pdf_report.py`、`web_search.py`、`excel_tool.py`、`storage.py` **本来就存在**，
再包一层 `renderers/`、`tools/` 只会让同一件事出现两个入口（`import` 路径分裂 + 一半是转发壳）。
按 §4 末尾「优先复用现有目录」这一句，落地的分层是：

| 关注点 | 位置 | 说明 |
|---|---|---|
| 编排（节点顺序、预算、失败语义） | `agent/research_graph.py` | 只有编排，不含 prompt 文本 |
| 提示词模板 | `agent/prompts.py` | 改措辞不碰图 |
| 证据登记与引用自检 | `agent/evidence.py` | 只校验、只补全参考文献，**绝不改写正文** |
| 联网检索 | `web_search.py` | Tavily REST + 缓存 + 并发闸门 |
| 表格解析 | `excel_tool.py` | 双引擎适配层 |
| PDF 排版 | `pdf_report.py` | 见 `docs/PDF_REPORT.md` |
| 离线复现 | `agent/cli.py` | 不启服务、自建 sqlite |

## 3 节点契约

`run_research()` 逐节点 `await`，每个节点自带超时（`with_timeout` + `_budget`）。**只有 `reason` 致命**
（`FATAL_NODES = {"reason"}`）：没有正文就没有可交付的报告，其它节点失败一律「留痕 + 继续」。

| 节点 id | 实现 | fast | deep | 预算来源 | 写出的状态字段 | 失败时 |
|---|---|---|---|---|---|---|
| `plan` | `plan_node` | — | ✓ | `node_timeouts()["plan"]` = 45s | `subquestions`, `subquestion_map` | 跳过，主问题自己当唯一子问题 |
| `search` | `search_node` | ✓ | ✓ | `NODE_TIMEOUT_SEARCH` | `sources`, `documents` | 无来源继续走「仅文献」链路 |
| `retrieve` | `literature_node` | ✓ | ✓ | `NODE_TIMEOUT_RETRIEVE` | `literature_text`, `file_names` | 无摘录，提示词里如实写「本次没有可用文献摘录」 |
| `reason` | `analyze_node` | ✓ | ✓ | `NODE_TIMEOUT_REASON` | `markdown`, `model`, `llm_status` | **上抛**，任务落 error/timeout 终态 |
| `reflect` | `reflect_node` | — | ✓ | 60s | `reflect`, 可能重写某一节 | 保留原版正文 |
| `diagram` | `diagram_node` | ✓ | ✓ | `NODE_TIMEOUT_DIAGRAM` | `mermaid` + 产物 `logic-graph.mmd` | `diagram_error`，正文与 PDF 不受影响 |
| `export` | `export_node` | ✓ | ✓ | `NODE_TIMEOUT_EXPORT` | `pdf_rel_path` + 产物 `report.md`（仅失败时） | `pdf_error`，仍交付 Markdown |
| （附带） | `evidence.audit` | ✓ | ✓ | — | `citations`, `evidence` | 只写警告，不改正文 |

每个节点入口都会先过一道取消检查（`db.cancel_requested`），所以前端点「停止」能在节点之间干净落地。

## 4 fast 档 = 升级前，逐字对齐

`RESEARCH_MODE=fast` 时：节点序列、`ANALYZE_SYSTEM` / `DIAGRAM_SYSTEM` 文本、用户消息拼装顺序与
`[:9000]` 截断长度、来源清单格式（`evidence.sources_block` 从图里搬出来但格式逐字相同）全部与升级前一致。
守住这条的不是自觉，是 `tests/unit/test_graph_routing.py` 与
`tests/integration/test_research_graph_e2e.py`（fast 与 deep 共用中间三个节点的实现）。

## 5 deep 档的取证与引用

```
plan ──子问题──▶ search（主问题 + 每个子问题各一次，去重合并）──▶ sources / documents
                                    │
                          subquestion_map {子问题: [来源编号]}
                                    ▼
             reason（一次主生成，prompt 里带「检索分工」）──▶ markdown
                                    ▼
             reflect（只挑最弱的一节，最多补写一次）──▶ 覆盖该节
                                    ▼
             evidence.audit(markdown, sources) ──▶ citations + evidence 台账 ──▶ PDF / 前端
```

- **`[n]` 编号 = 模型看到的下标**。占位来源（Tavily 给的「直接回答」没有 URL）也要占一个号，
  所以 `export_node` 不再按 `url` 过滤 `sources`（[research_graph.py:643](file:///D:/Backup/Python/Competition/backend/app/agent/research_graph.py#L643)）。删掉任何一条都会让后面所有引用整体错位。
- `documents`（整页原文节选）**只活在内存里**，不进 SSE、不进历史、不进 PDF——它只用于摘证据。
- `audit` 产出 `{cited, unknown, uncited, fabricated_urls, ok, note}`：越界编号与凭空 URL 都会被点名，
  结论如实写进封面与前端横幅，**不做静默修正**。

## 6 三条刻意偏离任务书的地方（必须知道再验收）

1. **不做「每个子问题各写一节」的 N 次串行长调用。**
   任务书 §1.3 的字面读法是拆出 3 个子问题就发 3 次生成。在 `OLLAMA_NUM_PARALLEL=1` + CPU 推理下，
   一次千字报告实测 2~4 分钟，三次直接顶穿 `JOB_TIMEOUT_SECONDS=900`，用户等到的是 timeout 而不是报告。
   落地为：**一次主生成（prompt 里带子问题→来源映射）+ 至多一轮定向补写**（`RESEARCH_REFLECT_ROUNDS`，只允许 0/1）。
2. **`.xls` 的 pandas 读取经 `storage` 路由，不在 `excel_tool` 里自己开文件。**
   原件路径由 `storage` 持有（含越权校验），适配层只接受已经落盘的绝对路径。见 `docs/EXCEL_MIGRATION.md` §3。
3. **PDF 的中文可提取性自检用 `pypdf` 而不是 `pdftotext` 子进程。**
   镜像不保证有 poppler，少一条子进程攻击面，且能直接在进程内读到文本层。等价性说明见 `docs/PDF_REPORT.md` §5。

## 7 回滚矩阵（全部是环境变量，不改代码）

| 现象 | 开关 | 回到什么行为 |
|---|---|---|
| 拆题/补写让任务变慢或变贵 | `RESEARCH_MODE=fast` | 升级前五节点链路 |
| Tavily 额度或网络出问题 | `TAVILY_API_KEY=`（留空） | 只分析上传文献，不联网 |
| 表格出图与升级前不一致 | `EXCEL_PARSER=stdlib` | 内置解析器（只回滚「格子里放什么」；表头行与数值列判据两档共用，见 EXCEL_MIGRATION §4.1） |
| PDF 目录页码看着错位 | `REPORT_PREFACE=false` | 升级前首页版式（连附录一起关） |
| WeasyPrint 排版异常 | `PDF_ENGINE=matplotlib` | 纯 matplotlib 文本排版 |

`config.job_budget("research")` 会按 `RESEARCH_MODE` 自动加 `plan/reflect` 与「(子问题数−1) 份 search」的预算，
所以开关一改，看门狗与前端熔断的口径同步跟着变，不会出现「后端还在跑、前端先判死」。

## 8 离线复现

```bash
cd backend
python -m app.agent.cli --query "低秩预条件能否加速大模型收敛" \
       --file "D:/data/文献.pdf" --mode deep --out ../cli-out
```

不启服务、不碰生产库（`--out` 目录下自建 `cli.db`），逐节点打印耗时，产物 `report.md` / `report.pdf` 落在 `--out`。
`--mock` 只用占位内容验链路与排版；`-v` 打 INFO 日志。见 `tests/integration/test_cli_offline.py`。
