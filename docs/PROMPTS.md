# PROMPTS —— 深度科研链路的提示词模板与契约

全部集中在 [backend/app/agent/prompts.py](file:///D:/Backup/Python/Competition/backend/app/agent/prompts.py)（编排代码里不留长 prompt）。
证据侧的取值口径在 [backend/app/agent/evidence.py](file:///D:/Backup/Python/Competition/backend/app/agent/evidence.py)。

**红线**：`ANALYZE_SYSTEM` / `DIAGRAM_SYSTEM` / `SECTION_HINT` 是从升级前 `research_graph.py` **原样搬来**的，
连标点换行都没动——`RESEARCH_MODE=fast` 的输出必须逐字可复现，否则「回滚档」就是一句空话。

---

## 1 模板一览

| 常量 / 构造函数 | 用在哪个节点 | 模型档位 | 输出契约 | 解析失败时 |
|---|---|---|---|---|
| `REVIEW_SYSTEM` + `analyze_messages(..., "reviewer")` | `reason`（**默认档**） | 主力模型 | 顶刊审稿人意见：三段固定标题（核心痛点与流派对立 / 方法论批判 / 未来演进）+ 参考文献，正文 ≤1000 字 | 无降级——`reason` 是唯一致命节点 |
| `ANALYZE_SYSTEM` + `analyze_messages(..., "classic")` | `reason`（`RESEARCH_REPORT_STYLE=classic`） | 主力模型 | 升级前的文献总结：五个固定二级标题，正文 ≤1000 字 | 同上 |
| `deep_analyze_messages()` | `reason`（deep 主调用） | 主力模型 | 骨架同上，多一段「检索分工」映射 | 同上 |
| `DIAGRAM_SYSTEM` | `diagram` | 主力模型 | 纯 Mermaid，首行 `flowchart TD`，6–10 节点、≤14 行 | `diagram_error`，正文照常交付 |
| `PLAN_SYSTEM` + `plan_messages()` | `plan` | 小模型 | `{"subquestions": ["…"]}` | 跳过拆题，主问题自己当唯一子问题 |
| `REFLECT_SYSTEM` + `reflect_messages()` | `reflect` | 小模型 | `{"section","weakness","need_rewrite"}` | 视为「不补写」，保留原版正文 |
| `_section_system(titles)` + `section_messages()` | `reflect`（补写那一节） | 主力模型 | ≤337 字纯正文（三段）/ ≤254 字（四段），不带标题 | 保留原节，不覆盖成空 |
| `FORMULA_CODE_SYSTEM` + `formula_code_messages()` | 科研绘图的公式链路（`kind=chart` 带 `formula`） | 主力模型（standard 档） | **只**输出一个 ```python 代码块：仅 `import numpy / math`，自变量用 `np.linspace` 显式扫 80~200 点，常数带单位注释，模拟实验数据 = 理论 ×(1+N(0,σ))，不写 `np.random.seed`、不 `print`、不定义函数/类；信息不全时只输出 `# UNKNOWN: 缺什么` | 代码过不了 `formula_executor.guard()` 就把闸门原话回灌重试一次，仍失败改用内置教科书模型库；库也命不中 → 中文报错要用户补公式，**绝不编数据** |

两套骨架由 `RESEARCH_REPORT_STYLE` 选择，共用同一批构造函数：`style` 只影响系统提示词与
`section_titles()` 返回的标题列表，**用户消息的拼装顺序与截断长度逐字相同**。
reflect 定位「最弱的一节」用的是 `section_titles(style)`——沿用老的 `SECTION_TITLES`
会让三段版永远匹配不到标题、白花一次调用。

`plan` / `reflect` 用小模型是有意的：拆题和自查都只是「一次结构化输出」，
在 CPU 上换一次主力模型加载要花掉 1~2 分钟（`OLLAMA_MAX_LOADED_MODELS=1`，换模必然重载）。

> 本文只管深度科研链路。对话类模块的系统提示词（`agent` / `figure` / `polish` / `translate` /
> `library`）在 [backend/app/routes/prompts.py](file:///D:/Backup/Python/Competition/backend/app/routes/prompts.py)
> 的 `MODULE_PROMPTS` 里，拼装规则在 `build_system_prompt()`。
> 其中 `library`（文献库沉浸式阅读的问答）**不挂** `DIAGRAM_POLICY`：窄气泡塞不进流程图，
> 而且「按需自动配图」会和「只答文档里有的」直接打架。

## 2 字数与投喂预算（改之前先看这张表）

| 常量 | 值 | 为什么是这个数 |
|---|---|---|
| `REPORT_WORDS` | 1000 | 与 `MAX_TOKENS_REPORT=1200` 同源。7B 一轮写太多必然被 `num_ctx=4096` 截断，得到半句话 |
| `INPUT_CHAR_BUDGET` | 9000 | 用户消息总上限，与升级前 `analyze_node` 的 `[:9000]` 一致 |
| `SECTION_HINT` / `REVIEW_HINT` | 各 4 个固定标题（含参考文献） | 顺序与措辞参与下游解析：`strip_reference_section` 靠「参考文献」这个标题定位（两套骨架都有它），`reflect` 靠 `section_titles()` 定位最弱的一节 |
| `evidence.documents_block(per_doc=900, total=2400)` | 每条原文 900 字、合计 2400 字 | `include_raw_content` 唯一的出口。整页塞进提示词会把推理空间吃光 |
| `reflect_messages` 正文 | `[:4000]` | 自查只需要判断「哪一节最弱」，不需要逐字重读 |
| `section_messages` | 证据 2500 + 总 7000 | 只给这一节需要的材料，别把整份报告再喂一遍 |
| `formula_code_messages` 的用户消息 | 需求 1500 + 补充 400 | 公式链路只要「代算量、常数取值、自变量范围」三件事，正文再长也是噪声；`payload.formula` 本身在入口就限 2000 字 |
| `FORMULA_POINTS` | 120 | 提示词里让模型按 80~200 点扫描。点数太少曲线有折角，太多会撞上沙箱的 `FORMULA_MAX_POINTS` 被等间隔抽稀——抽稀是实话，但白算了一遍 |
| `dataflow.EVIDENCE_CHAR_CAP` | 6200 | 五路小节检索拼在一起喂给结构抽取的总字数上限。`OLLAMA_NUM_CTX` 硬锁 4096，再长就把输出窗口挤没了（表现为 JSON 修不好 → 整段退回规则版，白烧一次主力模型） |
| `dataflow.HEAD_CHAR_CAP` | 1400 | 首页原文预算。标题、作者、单位、摘要全在第一页，给少了封面就没作者，给多了挤占小节节选 |
| `ppt_generator.MAX_NOTES_CHARS` | 100 | 备注是上台时的提词，不是第二份正文。100 字约等于 30 秒口播；不限长时 7B 会把整段摘要复读进备注栏，讲稿反而没法用 |

## 3 反编造：提示词负责说，机器负责查

提示词里已经写明（§3.9 / §3.10 的落地）：

- 材料没有的信息一律写「原文与检索结果未提供」，不得编造作者、年份、DOI、数值、实验条件；
- 引用只用 `[1][2]` 方括号编号，且每个编号都要出现在「## 参考文献」里；
- 一次性写完，不许输出「由于篇幅限制…」这类中断说明。

但**祈祷不算校验**。拿到正文后 `evidence.audit(markdown, sources)` 机器过一遍：

```python
{"cited": [1,2], "unknown": [7],              # 正文引用了不存在的编号
 "uncited": [3], "fabricated_urls": ["https://…"],  # 检索结果里没有的链接
 "ok": False, "note": "正文引用了不存在的来源编号 [7]（本次只检索到 5 条）"}
```

`note` 会渲染成前端横幅与 PDF 封面上的「引用自检」行（`class="flag"`），**不改写用户报告正文**——
静默改字比留一条警告危险得多。补全只做一件事：`normalize_references()` 把漏列的来源**追加**进参考文献清单，
已有的行一个字都不动。

## 4 deep 档的两段结构化输出

`parse_json_object()` 负责从小模型输出里取第一个 JSON 对象，容忍 ``` 围栏和前后废话；
取不到就返回 `None` 由调用方降级。拆题拿到结果后还要过 `_clean_questions()`：

- 只收 `str` 项（小模型会吐 `[{"q": "…"}]`，`str()` 之后会变成一条「{'q': '…'}」的检索词，白烧一次 Tavily 额度）；
- 去空白、去重、每条截 80 字、数量夹进 `1..min(5, RESEARCH_MAX_SUBQUESTIONS)`；
- 少于 4 字的丢弃。

`reflect` 的 `section` 必须落在 `SECTION_TITLES` 里，否则视为无效结论不补写；
`need_rewrite=false` 是**期望结果**——补写要多花一次模型调用，不值得就别花。

## 5 主题板块的提示词（知识前沿 / 美食推荐 / 灵感前沿）

这三块 + `lit-guide` 的提示词不在 `prompts.py`，而是 [backend/app/jobs.py](file:///D:/Backup/Python/Competition/backend/app/jobs.py)
顶部的四张表——它们与 `run_doc` 的执行计划绑在一起，拆开会漂：

| 表 | 作用 | 关键点 |
|---|---|---|
| `SKILL_SYSTEM[kind]` | 主题模式的系统提示词 | 灵感前沿写死了「五个方向母学科必须互不相同」「禁止两条落在同一母学科」「『用深度学习做 X』不算灵感」——把这条删了，模块就退化成一堆同质建议 |
| `SKILL_TRACK[kind]` | 知识前沿「AI 实时追踪」：只许依据服务端取到的 arXiv 条目 | 素材在服务端落地，客户端改不动 |
| `SKILL_DRILL[kind]` | 灵感前沿「深挖这一条」：从发散改为收敛 | 七段固定小标题（研究问题/最小可验证假设/数据与材料/三步走路线含止损条件/对照组与基线/最可能卡住的一环/退选题目），≤700 字，「不得假造已有数据集」 |
| `STRUCTURED[kind]` | `(key, json_schema, 补全提示词)`：正文散文 + 一个 ```json 围栏 | 缺围栏时另开一次 `format` 调用按 schema 补全，并把围栏**追加下发**，所以流式正文与模型原生成功逐字一致 |

`STRUCTURED` 的字段名就是前端卡片读的键名（`discipline/hook/motivation/method/validation/risk/odds`），
改一个字母整张卡就只剩占位文案——[tests/unit/test_inspiration_brainstorm.py](file:///D:/Backup/Python/Competition/tests/unit/test_inspiration_brainstorm.py)
`test_direction_schema_matches_the_card_fields` 专门钉这条对齐。

深挖档**不换 `job.kind`**（任务中心会裂成两栏），只换三样：步骤表用 `DRILL_PLAN`（无 `format`/`audit`）、
预算档用 `inspiration-drill`、产物名 `inspiration-drill.md`。`budget_kind()` 是唯一的重键入口。

附件通道的措辞也是契约的一部分：抽出摘录后系统提示词尾部追加「一律以摘录为准 / 摘录未提供的写
「附件未提供」，不得用记忆补」，抽不出正文则**只发 notice 不加这句话**——让模型以为自己有依据更糟。

### 5.1 文献转组会 PPT 的两段提示词（`kind=ppt`）

两段都不在 `prompts.py`，因为它们的产物不是给人读的正文，而是下一段程序的输入：

| 常量 | 位置 | 档位 | 输出契约 | 拿不到时 |
|---|---|---|---|---|
| `PAPER_STRUCTURE_SYSTEM` + `PAPER_STRUCTURE_SCHEMA` | [backend/app/dataflow.py](file:///D:/Backup/Python/Competition/backend/app/dataflow.py) | `extract`（fast） | ```json 围栏里的七个键：`title / authors[] / background / problem / methods[] / results[] / conclusion`。只许写**节选里出现过**的内容，`results` 的每个数字都要能在节选里逐字找到 | 退回 `rule_structure(head, facets)`：逐句节录，一个字的改写都没有 |
| `OUTLINE_SYSTEM` + `OUTLINE_SCHEMA` | [backend/app/ppt_generator.py](file:///D:/Backup/Python/Competition/backend/app/ppt_generator.py) | `reason`（big） | `{"pages":[{page_type(cover\|toc\|section\|content\|end), title, bullet_points[{text,level}], speaker_notes}]}`，10~15 页；禁止新增数字、方法、结论；原文没给的节写「原文未提及」 | 退回 `rule_outline(structure)` + `fit_page_count(...)` 逼进页数区间 |

两条硬约束是**代码兜着的，不只写在提示词里**：

- 结构抽取回来后过 `numeric_audit(value, 节选数字集)`：≥2 位或带小数的数值若在节选里查不到，
  就在该要点后追加「〔数值 X 未在节选原文中找到，请核对原文〕」——**标注而不是删除**，
  删了会让那页变成没有数字的空话，用户反而看不出哪里不可信；
- `service.status == "mock"` 时**直接不进解析**，立刻降级并 `say()` 一条中文 notice。
  占位模式下 `data` 是「示例文本（mock）」，把它当大纲就会得到一份 12 页的假汇报。

改这两个 schema 的键名要一起改：`_clean_structure()` 的取值表、`rule_outline()` 的字段引用、
前端 `SkillRunner` 展示的 `pages/extracted_by/suspect_numbers`，以及
[tests/unit/test_ppt_chain.py](file:///D:/Backup/Python/Competition/tests/unit/test_ppt_chain.py) 的 `STRUCTURE` 夹具。

## 6 改模板时的检查清单

1. 动了 `SECTION_HINT` 的标题措辞 → 同步 `evidence.REF_HEADING`、`pdf_report.strip_reference_section` 的正则、前端报告渲染的分节解析；
2. 动了 `SECTION_TITLES` 顺序 → `reflect_node` 的定位与 `PDF_REPORT.md` §2 的编号口径一起失效；
3. 动了 `REPORT_WORDS` → 同步 `MAX_TOKENS_REPORT`，否则模型写到一半被截断；
4. 新增长 prompt → 放 `prompts.py`，节点里只做拼装与降级；
5. 任何模板都不得写进密钥、内部绝对路径、真实用户名（§3.3）；
6. 动 `STEP_PLANS` / `DRILL_PLAN` 的步骤名 → 必须同步 `Settings.node_timeouts()` 与
   `Settings.job_budget()`（[backend/app/config.py](file:///D:/Backup/Python/Competition/backend/app/config.py)）。
   这是三张各写各的表，漂一个名字看门狗就按缺省算预算，会把正常在跑的任务当僵尸回收；
   `test_every_step_id_has_a_node_timeout` 就是拦这个的。
   新增预算子桶（如 `inspiration-drill`）时要一并加进 `jobs.SUB_BUCKETS`——
   `/health` 的 `limits.job_budget` 现在从 `KINDS ∪ SUB_BUCKETS` 生成，不再手抄名单，
   漏抄会让排障的人对着 /health 以为深挖档走的是整档预算。
7. 新增 `artifact` 的 `kind`（如出图通道附带的 `code`）→ 三处一起改：`docs/api.yaml` 的 artifact 形状说明、
   画廊里按 kind 分支的渲染（`DataChart.tsx` / `Surface3D.tsx`）、`/status` 终态快照的 `artifacts` 恢复。
   `JobArtifact.kind` 是 `string`，加一类不需要动类型；只加 emit 不加渲染，等于产物躺在磁盘上没人知道。
8. 动 `FORMULA_CODE_SYSTEM` 里允许的写法 → 与 `formula_executor.guard()` 的 AST 白名单是**同一件事的两种说法**：
   提示词放开、闸门没放开，模型每次都被打回重试一次（浪费一次主力模型调用）；闸门放开、提示词没放，
   则等于把「只允许 numpy/math」这句承诺作废。`local_plot._check_formula_code` 直接复用 `guard()`，
   刻意不再抄一份关键字名单——两处判据一旦漂移，本机脚本就能收到服务端拒过的代码。
   另外两条口径也是拼出来的：`*_theory` / `*_exp` 后缀决定前端把系列画成曲线还是散点
   （`jobs._EXP_HINTS` 与 `local_plot._EXPERIMENT_HINTS` 两份名单要一起改），
   `FORMULA_POINTS` 必须落在 `FORMULA_MAX_POINTS` 之内，否则抽稀逻辑会白算一遍。
9. 公式沙箱其实是**三层同一件事的三种说法**：`FORMULA_CODE_SYSTEM`（告诉模型能写什么）→
   `guard()`（父进程 AST 白名单，用户代码只许顶层 `import numpy` / `import math`）→
   worker 里的 `_safe_import`（子进程受限 `__import__`）。第三层必须比第二层**宽**：numpy 2.x
   首次格式化数组时会懒加载 `numpy._core.arrayprint`，那一步走的是子进程的 `__import__` 而不是用户代码。
   早先按「一切点号名都拒」写第三层，用户侧的症状是 `print(T, Cv)` 报
   `Unable to configure default ndarray.__str__`、同一句需求时而出图时而失败。
   判据只有顶层包：改任何一层都要连着 `test_numpy_internals_may_import_themselves_but_os_may_not` 一起想。
10. 科研绘图「无附件也能出图」这条路**不靠模型自觉**：`_INTENT_EXTRACT` 的措辞只是让模型把
    `plot_data` / `plot_surface_3d` 判准，真正分派 `source=formula` 的是后端
    `jobs._wants_formula()` 对 `_FORMULA_WORDS` 的匹配。放开提示词而不补关键词表，用户照样会被
    挡在「请先上传 CSV」上；只补关键词表而忘了 `_keyword_action` 里的 `computable`，
    则在模型不可用（mock）时这条路永远走不通。两处与 `docs/api.yaml` 的 `source` 说明同源。
