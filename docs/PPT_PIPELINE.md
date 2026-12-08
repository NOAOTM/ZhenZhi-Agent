# PPT_PIPELINE —— 文献 → 组会汇报 PPT（`kind=ppt`）

对应任务书「在文献导读模块中集成文献转 PPT」。实现分三处，互不抄写：

- [backend/app/dataflow.py](file:///D:/Backup/Python/Competition/backend/app/dataflow.py) 末段：文献 → **论文结构**（接地与数值审计的归属地）；
- [backend/app/ppt_generator.py](file:///D:/Backup/Python/Competition/backend/app/ppt_generator.py)：结构 → **大纲** → **.pptx**（版式与自检的归属地）；
- [backend/app/jobs.py](file:///D:/Backup/Python/Competition/backend/app/jobs.py) `run_ppt()`：把三步挂进任务生命周期，发 step/progress/artifact/notice 事件。

前端不新增板块：入口在「文献导读」页底部的组会 PPT 卡片
（[frontend/components/skills/SkillRunner.tsx](file:///D:/Backup/Python/Competition/frontend/components/skills/SkillRunner.tsx)），
进度复用 `TaskProgressPanel`，下载复用 `btn-secondary` 链接——没有新组件库、没有新样式类。

---

## 1 五步数据流

步骤 id 与 `jobs.STEP_PLANS["ppt"]` 逐字一致，也必须与 `Settings.node_timeouts()` / `Settings.job_budget()` 的
`"ppt"` 档一致（三张表各写各的，漂一个名字看门狗就把正常任务当僵尸回收）。

| # | stepId | 节点预算 | 干什么 | 失败时 |
|---|---|---|---|---|
| 1 | `gather` | 150s | `dataflow.gather_paper_evidence(file_id)`：解析入库文件 + 按五个小节（背景/问题/方法/结果/结论）各发一次检索，拼成 ≤6200 字的证据块，另留 ≤1400 字首页原文给标题与作者 | 任务失败（没证据就没法谈「基于原文」） |
| 2 | `structure` | 200s | `structure_from_evidence()`：`extract` 档（小模型）按 `PAPER_STRUCTURE_SCHEMA` 出七个键；随后 `numeric_audit` 回查数值 | 降级为 `rule_structure()` 逐句节录，发中文 notice |
| 3 | `outline` | 240s | `ppt_generator.generate_ppt_outline()`：`reason` 档按 `OUTLINE_SCHEMA` 出 10~15 页；`fit_page_count()` 逼进区间 | 降级为 `rule_outline()`，发中文 notice |
| 4 | `render` | 60s | `build_pptx_from_outline()`：python-pptx 逐页落形状 → 写 `.part` → `os.replace` → `verify_pptx()` 反读 | **任务失败**（自检不过绝不交文件） |
| 5 | `export` | 150s | 发 `artifact` 事件（`kind=pptx`）+ 结果摘要，写 `db.set_job_result` | 任务失败 |

整任务熔断预算 `/health → config.limits.job_budget.ppt = 860s`（受 `JOB_TIMEOUT_SECONDS` 封顶）。

粘贴全文那条路（`payload.text`）跳过第 1 步的检索，直接 `extract_structure_from_text()`，
其余三步完全相同；所以两条入口的降级口径、页数区间、自检判据也完全相同。

---

## 2 接地：为什么它编不出东西

任务书的原话是「生成的 PPT 内容必须严格基于文献原文，禁止大模型编造数据或结论」。
提示词只负责**说**，下面三件事负责**查**：

1. **模型看不到全文，只看得到服务端挑的节选**。证据由 `storage.retrieve()` 按小节检索得到（正文不出服务端），
   `PAPER_STRUCTURE_SYSTEM` 明写「只写节选里出现过的内容，`results` 的每个数字都要能在节选里逐字找到」。
   节选没覆盖的节 → 提示词要求写「原文未提及」，`rule_structure()` 的兜底也写这四个字。
2. **数值回查**：`numeric_audit(value, 节选数字集)` 把 ≥2 位整数或带小数的数值拿去回查，
   查不到就在该要点后追加「〔数值 X 未在节选原文中找到，请核对原文〕」。
   **标注而不删除**——删了会让那页变成没有数字的空话，用户反而看不出哪句不可信。
   条数进任务结果的 `suspect_numbers`，摘要里也会点名。个位数（如 `5 mm`）不参与判定，免得每条量纲都挨一遍警告。
3. **mock 绝不冒充真实**：`service.status == "mock"` 时**不进解析**直接降级。
   占位模式下 `data` 是「示例文本（mock）」，若把它当大纲，就得到一份 12 页的假汇报。
   降级必然伴随一条中文 notice，`extracted_by` 字段（`llm` / `rules`）把来源写进任务结果，`/health` 之外也能查。

一句话：**这份片子最坏情况是「朴素」，不会是不存在，也不会是假**。

---

## 3 版式（全部在代码里，仓库不提交 .pptx 模板）

`Presentation()` 自带母版的 11 个版式按名字取用（`_pick()` 取不到就按索引回退），改的是字号、配色与位置。
画布 16:9 = `Inches(13.333) × Inches(7.5)`。

| `page_type` | 母版版式 | 标题 | 正文框 | 其他 |
|---|---|---|---|---|
| `cover` | Title Slide | 论文标题 34pt | 作者（灰 15pt，无项目符号） | 空占位符删掉，不留「单击此处添加」 |
| `toc` | Title and Content | 目录 28pt | 小节名 ≤8 条 19pt，无项目符号 | 左侧强调色条 + 空占位符清理 |
| `section` | Section Header | 「一、研究背景」32pt | — | 只有大标题与色条（过渡页不该有字堆） |
| `content` | Title and Content | 28pt | ≤10 条要点 17pt，支持二级缩进（`level`） | 色条 + 页脚「论文标题 · 第 N/M 页」 |
| `end` | Title Only | 谢谢，欢迎讨论 32pt | 免责说明（灰 15pt） | 色条 |

配色：`NAVY #1F3B63`（标题/色条）、`INK #22262B`（正文）、`GRAY #6B7280`（次要）。
每页备注栏写 ≤100 字讲稿（`speaker_notes`）。

### 3.1 「完全可编辑」到底指什么

只允许 python-pptx 的原生形状：占位符、文本框、矩形色条。**不贴图片、不做整页一张图、不塞自定义 XML**。
于是每个标题、每条要点、每根色条在 PowerPoint / WPS 里都是能单独点选改动的对象。
`verify_pptx()` 里的 `text_shapes` 就是这条的量化证据（离线复现那台 12 页片子给的是 36）。

### 3.2 中文字体必须写进 `a:ea`

PowerPoint 对中文 run 只认 **`a:ea`（East Asian）**，`a.font.name` 只落 `a:latin`——
只写 latin 的结果是「文件合法、能打开、不报错，但中文全回退成宋体」，是这类导出最常见的静默失败。
`_style()` 因此把同一个字体名同时写进 `a:latin` / `a:ea` / `a:cs`（逆序插入保证 XML 里 latin→ea→cs 的顺序合法）。
`verify.ea_font` 会把反读到的 `a:ea` 字体名带回来，为空即自检失败。

字体名写的是「微软雅黑」，它在**打开文件的那台机器**上解析：服务端容器装的是 Noto，用户 Windows 装的是雅黑，
按读者的机器选名字才有意义。没有该字体的机器由 PowerPoint 自行回落，观感会不同（见 README 已知局限）。

---

## 4 降级矩阵

| 触发 | 症状 | 结果 | 用户看到 |
|---|---|---|---|
| `LLM_MODE=mock` / 未接模型 | `status="mock"` 或 `service is None` | 结构走 `rule_structure`、大纲走 `rule_outline` | 两条中文 notice + 摘要写「服务端按原文逐句节录（未使用模型归纳）」 |
| 模型超时 / 连接失败 | `asyncio.TimeoutError` / 异常 | 重试一次仍不行 → 同上 | notice 点名是第几步超时 |
| JSON 修不好 / 整批页非法 | `normalize_outline()` 返回空 | 同上 | notice 写「模型返回的大纲无法解析成合法页」 |
| 抽取字段为空 | 结构里没有 title/background/methods… | 该节写「原文未提及」；全空则 `generate_ppt_outline` 抛 `ValueError` 让任务失败 | 中文错误「论文结构为空，无法编排汇报大纲」 |
| 内容真的少，凑不满 10 页 | `fit_page_count` 三招榨干 | 如实交更短的片子（不拿空页凑数） | 摘要里的页数就是真页数 |
| 渲染异常 / 自检不过 | zip 坏、缺 `[Content_Types].xml`、某页无文字、`a:ea` 缺失 | **任务失败**，不留半成品 | 「任务没能完成：生成的 PPTX 自检未通过：…」 |

节点级超时由 `_bounded()` 夹住：每步都进 `StepTracker`，所以进度面板上不会出现假 pending。

---

## 5 产物落点与下载（与任务书的一处偏离）

任务书写的是 `/data/artifacts/ppt/`。实际落在 **`data/artifacts/{job_id}/group-meeting-deck.pptx`**，
下载走 `GET /api/artifacts/{jid}/{name}`。两个硬约束决定了不能照抄：

1. `storage.artifact_path()` 要求 `job_id` 是 32 位十六进制、文件名过 `SAFE_NAME = ^[A-Za-z0-9_.-]+$`
   ——**中文文件名进不了产物层**，`组会汇报.pptx` 这个名字必须由事件的 `title` 承载而不是磁盘名；
2. 一个共享的 `ppt/` 目录要么挂静态（绕过属主校验，等于把别人的文献汇报挂在公网上），
   要么得再造一套鉴权。而 jobs 的产物目录**本来就按 job 隔离并已验过属主**，复用它是加法最小、
   攻击面也最小的做法。

所以：磁盘名 `group-meeting-deck.pptx`（机器可读、稳定），显示名「组会汇报.pptx」（用户可读）。
前端 `download={a.title || a.name}`，浏览器落盘的就是中文名。

---

## 6 验证

- 单元：[tests/unit/test_ppt_chain.py](file:///D:/Backup/Python/Competition/tests/unit/test_ppt_chain.py)（18 例）——
  注册面与预算面、页数逼进（增长/收缩/首尾锁版式）、兜底大纲逐字复用抽取内容、
  mock 直接降级且 notice 到位、非法回复重试两次再降级、空结构宁可失败、
  真渲染反读（页数/含字文本框/备注/`a:ea`/无图片形状）、截断包被自检拒掉、
  数值审计只标注不删除、路由 401/404/422 与跨用户 file_id 拦截、结果接口的属主与 kind 双校验。
- 端到端（本机 `LLM_MODE=mock`，随机口令的一次性账号）：上传 3 页 PDF → `POST /api/generate-ppt` 202
  → 五步 done → artifact 事件 → `GET /api/artifacts/...` 200 / 60736 字节 / `PK` 头 → 反读
  12 页、`with_notes=12`、`ea_font=微软雅黑`。
- 离线复现命令（不起服务、不碰生产库）见 [docs/RUNBOOK.md](file:///D:/Backup/Python/Competition/docs/RUNBOOK.md) §5。

**尚未验证的两件事**（上线前必须人工补）：
① 真模型（DeepSeek-V3 / Ollama）下的结构与大纲质量——本机 `OLLAMA_BASE_URL` 解析不到，冒烟全在 mock；
② PowerPoint / WPS 真机打开后的版式观感与占位符可点选性——服务端只能验到「包与形状合法」。

---

## 7 改动清单（动之前先看这里）

新增 job kind 要同时改的表，漏一处就有静默故障：
`jobs.KINDS`、`jobs.STEP_PLANS`、`jobs.RUNNERS`、`JobRequest.kind` 正则、`StepTracker.GUESS`、
`Settings.node_timeouts()`、`Settings.job_budget()`；前端四张枚举/标签表
`lib/api.ts` 的 `JobKind`、`lib/modules.ts` 与 `TaskProgressPanel.tsx` / `ThinkingWindow.tsx` 的 `JOB_LABELS`。
契约文档改 `docs/api.yaml`（两个端点 + artifact kind 枚举里的 `pptx`）。

- 改 `OUTLINE_SCHEMA` 的键名 → 同步 `normalize_outline()` 的取值表、`rule_outline()`、
  `test_ppt_chain.py` 的 `STRUCTURE` 夹具、`SkillRunner` 展示的字段。
- 改 `MIN_PAGES` / `BULLETS_PER_PAGE` → `fit_page_count()` 的三招会跟着变松/变紧，
  注意别让「（续 2）」这种页变成主要内容（那是在凑数，不是在做版式）。
- 改字体名 → 只改 `FONT_ZH` 一处；`verify.ea_font` 的期望值同步。
- 加版式（如图表页）→ `PAGE_TYPES`、`build_pptx_from_outline()` 的分支、`_toc_from()` 的过滤三处一起改，
  并给新页型补 `verify_pptx()` 判得动的断言。

