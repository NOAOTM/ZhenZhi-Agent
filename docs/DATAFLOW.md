# DATAFLOW —— 任意文件 → 真实数据 → 图表 + 思考过程悬浮窗

对应任务书「DataFlow Orchestrator」。实现只在两个地方：
后端 [backend/app/dataflow.py](file:///D:/Backup/Python/Competition/backend/app/dataflow.py)（协议与 IR 的归属地）、
前端 [frontend/lib/thinking.ts](file:///D:/Backup/Python/Competition/frontend/lib/thinking.ts)（同一套语义的增量 reducer）。
画图仍走 `jobs._chart_png` 这**唯一**一处位图实现，`jobs.py` 只负责把 `dataflow` 挂进任务生命周期。

整条链路**不调大模型**：文件类型判定、IR 抽取、图型推荐、spec 构建、五项校验全是确定性代码。
理由是任务书的硬约束——「不得编造数据」。让模型自由发挥理由，就给了它编造的空间；
规则打分的置信度、逐项核对的校验、可反推数据的 checksum 都是可复核的。

---

## 1 五阶段与工具映射

阶段 id 与 `jobs.STEP_PLANS["dataflow"]` 逐字一致（老的 `step`/`progress` 事件与新的思考协议事件共用骨架）。

| # | 阶段 | 名义工具（任务书里的 MCP 名） | 实现函数 | 产出 |
|---|---|---|---|---|
| 1 | 文件准入检查 | `upload_guard.inspect` | `inspect_file()` | `detected_mime` / `size` / `scan_status` / `threats` / `verdict` / 中文 `reason` |
| 2 | 解析为统一中间表示 | `parser.parse` + `parser.profile` | `parse_ir()` → `rows_to_ir()` → `profile_ir()` | IR（`fields` + `rows` 原文 + `quality`）与分级 `profile` |
| 3 | 图表类型推荐 | `chart.recommend` | `recommend_charts()` | `candidates`（带置信度与理由）+ `excluded`（带排除理由） |
| 4 | 构建图表规格 | `chart.build` | `build_spec()` + `to_echarts()` | `spec` + `echarts_option` |
| 5 | 五项校验与导出 | `chart.export` + `verify` | `verify_spec()` →（不过则 `fix_spec()` 重来，≤2 轮）→ `render_png()` | `chart.png` + `chart.json` |

用户 `payload`：`{file_id, chart_type?, aggregate?, sort?, title?}`（`jobs.start_job` 校验，
`chart_type` 只收 `line/bar/scatter/pie`，其余 422）。指定图型被规则排除时**不静默替换**：
改用置信度最高者，同时发一条 `notice` 并把排除理由写进图上「结论待完善」节点。

## 2 准入：白名单 + Magic Bytes 双重校验

`backend/app/dataflow.py:98` 起。判定只信文件头，扩展名只用来**发现矛盾**：

- 签名表覆盖 PDF / ZIP(OOXML) / OLE2 / PNG / JPEG / GIF / BMP / RIFF-WEBP；
  文本按「首非空字符 `{`/`[` → JSON」「分隔符密度 → CSV」推断，认不出来就是 `application/octet-stream` 并拒绝。
- `expected_mime(ext)` 把扩展名允许的真实类型收成"族"，对不上即 `改后缀伪装` 拒绝。
  这一步不是形式主义：`parse_ir` 按扩展名选解析器，让 zip 内容走 CSV 规则会读出一堆乱码列然后"成功出图"。
- NUL（`%00`）检测**只对文本推断出的类型成立**（`has_null_truncation`）。
  PNG/ZIP/OLE2 里到处是合法 `0x00`，见 NUL 就拒会把正常文件全杀了；真正的 `%00` 手法是「前半段像文本、NUL 后藏载荷」。
  文件名里的 NUL 单独一条。
- 大小：`DATAFLOW_MAX_MB`（默认 50）；行数：`DATAFLOW_MAX_ROWS`（默认 20000，超出即 `quality.truncated=true` 并在图上声明）。
- 落盘名由 `storage.new_spool()` 的 `uuid4().hex` 决定，原始名只进数据库；
  `exec_guard` 返回可核查证据：无 `StaticFiles` 挂载、下载一律 `FileResponse(filename=…)` → `attachment`。
- 病毒扫描三态**必须分清**：`available`（本次真扫了）/ `unavailable`（扫描器在但调用失败）/ `skipped`（没装）。
  任务书要求「`scan_status != available` 一律拒绝」——本机没装 clamav，所以默认 `DATAFLOW_SCAN_POLICY=degrade`：
  如实标注「未扫描」后继续解析，并给一条 notice。装上 clamav 后设 `reject` 即按任务书执行，代码不用动。

## 3 IR：真实数据的中间表示

```jsonc
{ "ir_version": "ir-1.0", "pipeline_version": "dataflow-1.0", "dataset_id": "ds-<jid>",
  "source": {...}, "security": {...准入结论...}, "headers": [...],
  "fields": [{"name","label","unit","axis_label","role","role_reason","dtype",
              "count","missing","missing_ratio","zero","distinct","numeric",
              "min","max","max_decimals","max_sig_digits","monotonic_up"}],
  "rows":   [{"列名": "单元格原文"}],          // ← 精度靠这一份保住了
  "row_count": 6,
  "quality": {"missing_cells","zero_cells","formula_cells","formula_probe","merged_cells",
              "multi_level_header","duplicate_rows","truncated","precision","display_value","issues"},
  "profile": {"grade","numeric_fields","category_fields","unit_fields","issues",...},
  "provenance": {"pipeline_version","ir_version","extracted_at","parser","dataset_id"} }
```

刻意的取舍：

- **保存单元格原文**，数值一律 `Decimal(text)` 现算。`200.50` 不会被 float 变成 `200.5`，
  19 位整数会进 `precision_risk_fields` 并在 `issues` 里说明「展示值可能与原文不同，原值保存在 rows 与 series.raw」。
- **缺失与零分开计数**。缺失词表 `_MISSING_TOKENS`（`-`、`—`、`N/A`、`#DIV/0!`、`无`、`待定`…）算缺失，
  `0` 算零值，两者在 `quality` / `profile` / `spec` 里都是独立字段。
- **Excel 三口径**：取缓存值（`formula_cells` 报告有几个格子原本是公式 + 为什么可能过期），
  不做数字格式近似（`display_value.checked=false` + 原因）——显示值≠真实值，含糊不得。
- **合并单元格 / 多级表头**显式落在 `quality`，查过才写 `checked: true`；`.xls` 是 BIFF 二进制就写「未解析」。
  未检查 ≠ 没有问题，这个区别在 `quality_extra` 的默认值里体现。
- **`_dec` 与绘图层共用 `excel_tool.to_number`**：`_DEC_RE` 认不得的写法（`12.5 MPa`、`290 K`、
  全角 `４２`、`1 204`）先按数值部分收下，避免「3D 曲面能画、数据编排说 IR 里没有可用的数值列」这种
  两层判据漂移。代价要说清：**带单位尾巴的格子走 float**（`Decimal(repr(f))`），不像纯数字那条路
  保精确；`%` / `‰` 与纯数字同一折算。单元格原文照旧存在 `rows` 与 `series.raw` 里，
  要逐位核对永远看得到。
- **数值列的门槛与非缺失分母**（`FieldStat.filled_numeric_share()`）：`dtype=="number"` 与
  `role!="mixed"` 都按「**非缺失格子里 ≥50% 能转成数**」判，和 `excel_tool.MIN_NUMERIC_SHARE` 同一个常数。
  以前是「全部行数的 60%」，于是 30 行缺 16 行的稀疏列在 IR 里是 `mixed`（画不了）、在 3D 通道里是数值列（能画）。
  `profile.numeric_ratio` 仍然除以**全部行数**——那是给人看的诊断数，不是判据，两者故意不一样，别把它当阈值读。

## 4 spec：聚合、排序、轴、缺失、可复现

`build_spec()` 的默认口径是**逐行出点**：

| 字段 | 语义 |
|---|---|
| `aggregate` | `{mode, requested, grouped, on:"raw_text", duplicate_x_labels, note}`。`aggregate=none` 时柱/线/散点**不合并同类别**（两批试件的抗压强度相加没有物理意义）；饼图例外——饼图就是整体的拆分，不合并算不出占比，故强制 `mode=sum` 并在 note 里写明 |
| `sort` | `source`（默认，保持文件行序）/ `asc` / `desc` / `x_asc`，带 `applied` 与中文 `reason`。缺失点排序时**排末尾**：它没有大小，混进比较会把「未知」画成「最小」 |
| `axis` | 默认 `min=max=None` + `y.scale=true`，即不截断。给了 min/max 就必须同时给 `truncated` 与 `truncation_note`，否则第 3 项校验判不通过 |
| `missing` | `{encoding:"null", policy:"break-line", count, keys, cell_count, note}`。整列/整类全缺时类别保留、值为 `null`，缺口必须在图上看得见 |
| `zero` | 与 `missing` 分别计数 |
| `rounding` | `decimals` 只作用于 `axisLabel`/`tooltip`/`label` 的 formatter；`series.raw` 保存未舍入原文（`raw_kept: true`） |
| `checksum` | `sha256(chart_type|x|y|类别串|原文值串)` 前 16 位，头部与 `provenance` 各一份，能拿产物反推数据 |

`to_echarts()`：折线/柱状 `connectNulls: False` 且逐点 `{value, raw}`（`value` 可为 `null`）；
散点是 `{value: [x, y], raw}`；饼图过滤掉 `null`（不进合计）；`title.subtext` 直接印
`pipeline … · ir … · checksum …`，让人一眼看到可复现指纹；分类数 > 12 时 `legend.type="scroll"` + `dataZoom`。

## 5 思考过程事件协议

后端 `Flow` 每阶段严格按 **thinking → tool_call →（awaiting_tool 占位）→ observation → decision** 发事件，
每行一个 `data: {...}`（走既有 SSE `GET /api/jobs/{jid}/events?from_seq=`，`job_events` 是自由 JSON，新事件类型无需迁移）：

| 事件 | 载荷要点 | 谁产生 |
|---|---|---|
| `step.start` | `step, phase, title, parent, relation, ts` | `Flow.begin()` |
| `graph.node` / `graph.edge` | `id, kind, title, summary, status, confidence` / `from, to, label, status` | 节点、连线（幂等 upsert） |
| `thinking.delta` | `step, phase, delta, confidence` | `Flow.think()` |
| `tool.call` | `tool, call_id, args`（已截断） | `Flow.tool()` 执行前 |
| `phase.awaiting_tool` | `tool, call_id, reason` | **紧接 `tool.call`、先于结果**——工具参数阶段是非流式的，不给占位事件前端会留一根悬空箭头 |
| `tool.result` | `tool, call_id, status, summary, latency_ms` | 成功/异常都发；异常发完再抛 |
| `ir.ready` | `dataset_id, ir_version, fields, quality, profile, row_count` | 阶段 2 |
| `chart.candidates` | `candidates, excluded, x_field, y_field, note` | 阶段 3 |
| `chart.spec` | `spec, echarts_option` | 阶段 4 |
| `verify.result` | `retry, checks[{id,name,passed,detail}], fixes, passed, summary` | 阶段 5，每轮一条 |
| `step.end` | `step, phase, decision, ts` | `Flow.decision()` |
| `final` | `chart_id, download_url, json_url, chart_type, spec, echarts_option, verify, notices, dataset_id` | 收口 |
| `error` | `step, code, message, recoverable` | `E_NO_FILE` / `E_INTAKE_REJECTED` / `E_PARSE_EMPTY` / `E_PARSE_CRASH` / `E_NO_CANDIDATE`；`recoverable=true` 时前端不终止流，只转成 notice |

边语义（前端只按这个着色，不再自己推断）：`目标细化`（1→2）、`归因`（2→3）、`实现方案`（3→4）、
`方案整合`（4→5），加三条交叉边 `上下文支持`（2→5）、`技术可行性`（1→4）、`扩展能力`（答案→被采纳图型），
收口边 `最终回答`（5→answer）。

`GET /api/jobs/{jid}/status` 用同一个 `fold_thinking(events)` 把事件折成
`{nodes, edges, console, ir, candidates, spec, echarts_option, verify, final, phases, last_seq}` 放进
`thinking` 字段——SSE 断了、页面刷新、事件重放都得到同一张图（节点/连线是 upsert，不是 append）。

`last_seq` 是快照折叠到的高水位事件号。控制台与 reasoning 是**追加**语义，去不掉重复，
所以前端 [frontend/lib/thinking.ts](file:///D:/Backup/Python/Competition/frontend/lib/thinking.ts)
用它做闸门：`seq <= lastSeq` 的 SSE 事件直接丢弃。少了这一步，刷新页面后「工具日志」会看到双份行。

## 6 悬浮窗

[frontend/components/ThinkingWindow.tsx](file:///D:/Backup/Python/Competition/frontend/components/ThinkingWindow.tsx) 收到 `thinking` 后切到**逻辑图模式**（`hasThinking()` 为真才切，老任务保持原线性步骤视图）：

- 主干按阶段横向排布，候选/校验/缺口节点挂在所属阶段的列下方，答案节点在最右；缩放 40%~320%、可拖动、小地图、
  连线中点显示关系标签（沿用升级前的自绘 SVG，未引入新组件库）。
- 节点类型角标：`候选`（含置信度）、`校验`（✓/✗）、`信息缺失`、`待复核`（含 `等待 X 返回…` 占位）、`最终回答`。
- 左侧统计栏在图模式下显示 DATA / POINTS / 五项校验通过数；底部控制台显示
  `> DataFlow.Thinking(kind)` 与 `DONE. (Time: …s)` 两行样式。
- 第三个视图「工具日志」是 `tool.call` / `tool.result` 的原始序列；「思考过程」按节点列出 reasoning 与 decision。
- 结果区 [frontend/components/skills/DataChart.tsx](file:///D:/Backup/Python/Competition/frontend/components/skills/DataChart.tsx) 按任务书的输出顺序渲染：
  图型结论 → 推荐理由（含排除项）→ IR 字段摘要 → 五项校验逐项 → 可复现指纹 → notices → 折叠的 ECharts option。
- 刷新/切板块的恢复走 `/status`：[frontend/components/Jobs.tsx](file:///D:/Backup/Python/Competition/frontend/components/Jobs.tsx) 的终态分支同样会灌
  `thinking`、`artifacts` 和 `elapsed_seconds`，所以已完成任务的图、下载链接、真实耗时都能原样回来（否则只剩一个 0.1 秒的空壳气泡）。

## 7 校验五项与修复循环

`verify_spec()` 只判定、不修改；修改集中在 `fix_spec()`，所以重试循环可以安全跑两轮
（`run_dataflow` 里 `for attempt in range(3)` = 首轮 + 最多两轮修复复核）。

1. **单位传导**：IR 里有单位的字段，单位必须出现在对应轴名里。
2. **原始精度**：逐点核对 `series.raw` ↔ `series.values`（绝对或相对误差任一 <1e-12），
   且 `raw==""` 必须对应 `value is None`。1e18 量级整数换算 float 必然差几十，
   这类值单独计成「float64 有效位限制下的近似」而不是算错。
3. **坐标轴范围**：给了 `min`/`max` 却没写 `truncated`/`truncation_note` → 不通过（等于偷偷切数据）。
4. **缺失与零**：`spec` 的计数必须与 IR 复核一致，缺失编码必须是 `null` 且 `connectNulls` 不为 `true`。
5. **可复现**：`pipeline_version` / `ir_version` / `dataset_id` / `checksum` 在头部与 `provenance` 两处齐备。
   缺字段判成不通过并打印 `（缺）`，而不是让校验本身抛异常。

两轮后仍不全绿：产物照出，但发 notice + `pending:verify`「结论待完善」节点，明说「结论请人工复核」。
PNG 与 option 之间唯一被允许的口径差异——位图画不出断点——由 `render_png()` 返回 `dropped` 并如实公告。

## 8 环境变量

| 变量 | 默认 | 说明 |
|---|---|---|
| `DATAFLOW_SCAN_POLICY` | `degrade` | `degrade`=未扫描如实标注后继续；`reject`=按任务书「扫描不可用一律拒绝」，需先装 clamav |
| `DATAFLOW_MAX_ROWS` | `20000` | 解析行数上限，超出 `quality.truncated=true` |
| `DATAFLOW_MAX_MB` | `50` | 单文件字节上限 |
| `DATAFLOW_AV_COMMAND` | 空 | 自定义扫描器 CLI；留空时自动探测 `clamscan` / `clamdscan` |

`/health` 的 `dataflow` 字段回显 `pipeline_version` / `scan_policy` / `scan_engine` / `scan_available` /
`scan_reason` / `max_rows` / `max_bytes` / `charts`——政策与扫描器事实自述，前端不猜、运维不用翻日志。

## 9 验证

```bash
python -m pytest tests/unit/test_dataflow.py -q      # 30 条：准入 / IR / 推荐 / 构建 / 校验 / 事件协议
curl -s -X POST localhost:8100/api/jobs -H 'Content-Type: application/json' \
     -H 'Host: 127.0.0.1:1234' -H 'Origin: http://127.0.0.1:1234' \
     -d '{"kind":"dataflow","payload":{"file_id":"<fid>","chart_type":"bar","aggregate":"none"}}'
curl -N localhost:8100/api/jobs/<jid>/events?from_seq=0   # 逐行 data: {...}
```

## 10 与任务书的偏差（如实列出）

1. **病毒扫描**：本机未装 clamav，默认 `degrade` 而非「`scan_status != available` 一律拒绝」。
   状态三态如实上报，`reject` 档已实现，装上引擎改配置即生效。
2. **ECharts 渲染**：前端没有 `echarts` npm 依赖（不新增 UI/图表组件库），
   option 作为可下载的 `chart.json` 产物交付，位图仍由 matplotlib 画。option 结构是标准 ECharts 形状，接入即可用。
3. **图片表格**：没有 OCR 通道（也不允许走云端图像 API），图片输入直接拒绝并给中文补救建议（另存 CSV/XLSX 或上传带文本层的 PDF），
   不会凭视觉猜数字。
4. **推荐图型**：只出 `line/bar/scatter/pie` 四种真能同时给 option 与位图的类型；
   箱线图/热力图/堆叠柱在 `excluded` 里带理由显式说明，避免「只有协议、没有产物」。
