# EXCEL_MIGRATION —— 表格解析双路径与迁移说明

对应任务书 §1.1 / §3.2 / §3.6 / §3.7。改动集中在 [backend/app/excel_tool.py](file:///D:/Backup/Python/Competition/backend/app/excel_tool.py)（新增适配层）
与 [backend/app/storage.py](file:///D:/Backup/Python/Competition/backend/app/storage.py)（只在 flag 打开时改道）。
**升级前的 `zipfile + ElementTree` 解析器一行没删**，它是 `EXCEL_PARSER=stdlib` 时的实际执行路径。

---

## 1 为什么不直接替换

`storage.sheet_rows()` / `storage.table_rows()` 是绘图、`read_document` 喂提示词、前端预览三处共用的出口。
一旦 pandas 的取值口径与标准库不同（日期就是不同），直接替换会让**同一个文件在升级前后画出不同的图**，
而线上没有任何东西能提醒我们这件事。所以做成适配层 + 开关：

```
调用方（routes / agent / jobs）
        └─ storage.table_rows(path, ext, ...)
                ├─ excel_mode() == "stdlib"  →  storage 内部 zipfile+ElementTree（升级前代码）
                └─ excel_mode() == "pandas"  →  excel_tool.sheet_rows() → pandas.read_excel / openpyxl
```

`excel_mode()` 的判定（[backend/app/storage.py:58](file:///D:/Backup/Python/Competition/backend/app/storage.py#L58)）：

| `EXCEL_PARSER` | pandas+openpyxl 已装 | 实际生效 | 行为 |
|---|---|---|---|
| `auto`（默认） | 是 | `pandas` | 用新引擎 |
| `auto` | 否 | `stdlib` | 静默走老路径，`/health` 里能看到 `effective: stdlib` |
| `pandas` | 否 | **启动即失败** | 不偷偷回退——「以为在用 pandas 其实在用 stdlib」是最难查的一类差异 |
| `stdlib` | 任意 | `stdlib` | 回滚档，格子里放什么逐字等于升级前；**表头是哪一行、哪些列算数值两档共用**（§4.1），否则换档就等于换文件 |

---

## 2 开关矩阵

| 环境变量 | 取值 | 默认 | 作用 | 关掉/改回的效果 |
|---|---|---|---|---|
| `EXCEL_PARSER` | `auto` \| `pandas` \| `stdlib` | `auto` | 选引擎 | `stdlib` = 升级前行为 |
| `EXCEL_FORMULA_POLICY` | `value` \| `formula` | `value` | 公式单元格给缓存值还是公式文本 | 见 §4，**openpyxl 不会计算公式** |
| `EXCEL_NATIVE_TYPES` | `true` \| `false` | `false` | 单元格给原生 `int/float/bool` 还是统一字符串 | `false` 时与升级前逐字同形 |

三者都在 `config.py` 里校验（非法值直接启动失败），并由 `storage.excel_settings()` 暴露给 `/health` 的 `excel` 字段：

```json
{"requested": "auto", "effective": "pandas", "formula_policy": "value",
 "native_types": false, "xlrd": true}
```

---

## 3 扩展名到引擎的路由（§3.6 要求显式，禁止 pandas 自己猜）

| 扩展名 | 引擎参数 | `value` 档 | `formula` 档 | 缺库时 |
|---|---|---|---|---|
| `.xlsx` / `.xlsm` | `engine="openpyxl"` | `pandas.read_excel(..., engine="openpyxl")` | 直接 `openpyxl.load_workbook(data_only=False)` 取 `cell.value` 的公式串 | `ERR_ENGINE_MISSING`（点名缺哪个包 + 给 `EXCEL_PARSER=stdlib` 出路） |
| `.xls` | `engine="xlrd"` | 同上 | **拒绝**：BIFF 二进制读不出公式字符串，报错而不是给空表 | 未装 xlrd → 升级前那句「请另存为 .xlsx 或 .csv」 |
| `.csv` / `.tsv` | 不经过 pandas | 内置 `csv` 模块（两条路径共用同一段代码） | 同 | — |
| 其它 | — | `ERR_UNSUPPORTED` | — | — |

> `.xls` 在 `EXCEL_PARSER=stdlib` 下**始终**给可执行错误，不会假装解析成功——这是升级前的既有行为，保持不变。

---

## 4 两条路径的已知差异（刻意保留，不藏）

| 项目 | `stdlib`（升级前） | `pandas` | 影响 |
|---|---|---|---|
| 日期单元格 | Excel 序列号字符串，如 `"45021"` | `"2023-04-05"`（含时间则到秒） | **喂给 LLM 的文本会变**，报告里日期更可读；图不受影响（数值列才入图） |
| 布尔单元格 | `"TRUE"` / `"FALSE"` | 收型后同为 `"TRUE"` / `"FALSE"` | 无差异（`_scalar_to_text` 专门对齐） |
| 整数值的浮点 | `"1"` | `1.0` → 收成 `"1"` | 无差异 |
| 空白行 | 有 `<c>` 节点但无值 → 进 grid，出图前被过滤 | pandas 给 `NaN` → 收型成空串 → 同一道过滤 | grid 层可能不同，**`table_rows()` 出图层必须一致**（测试钉住） |
| 公式单元格 | 读 `<f>` 里的公式文本 | `value` 档给**上次保存的缓存值**；缓存缺失时给空串 | 程序生成的、从未被 Excel 打开过的文件**没有缓存值**，这是空串的唯一来源。要在图里看到公式，用 `formula` 档 |
| 单元格超长 | 截断到 `max_cell_chars` | 同一道截断 | 无差异 |
| 行数上限 | `max_rows` 截断并回 `truncated=True` | 同 | 无差异 |
| 错误文案 | 中文 `ValueError` | 第三方异常经 `_classify` 翻成同形中文 | 用户看到的句子一致 |

`EXCEL_NATIVE_TYPES=true` 时才返回 `int/float/bool`。默认关闭的理由：图状态、SSE 事件、历史 JSON
都要 `json.dumps`，`numpy.int64` 会当场炸；宁可全部收成字符串，也不让一次出图失败换一点类型优雅。

### 4.1 表头是哪一行、哪些列算数值（三档共用一个判据）

引擎选择只影响**格子里放什么**，不允许影响**读成几列**，所以下面两个判据都住在 `excel_tool`，
被 `storage._sheet_to_dicts`（xlsx 两档 + CSV）、`jobs._auto_cols`、`plot_3d.xyz_from_rows`、
`dataflow._dec` 共同调用：

| 判据 | 函数 | 规则 | 为什么这么定 |
|---|---|---|---|
| 表头行 | `pick_header_row(rows)` | 前 10 行里找「非空格子 ≥ 60% 列宽 + 自己不像数据行 + 下面 1~3 行有数值主导行」的第一行；不满足回 0 | 合并标题（`A1:C1` 写「表1 …」）会让真表头掉进数据行，模型报出的 `温度 T (K)` 在列名里根本不存在 |
| 数值列 | `numeric_columns(rows)` | **非空格子**里 ≥50% 能被 `to_number` 转成数字（`MIN_NUMERIC_SHARE`）。进图另有一道：能配上数的行至少 4 个（`plot_3d.MIN_POINTS`） | 脚注行、`290 K` 这种带单位的格子、`1,204.5` 千分位以前会一票否决整列——数据在，渲染却拒了 |
| 单格转数 | `to_number(raw)` | NFKC 归一（全角→半角）、去千分位与空格、剥 `≈~><≥≤约` 前缀、尾巴只允许拉丁字母与 °℃%/· 等符号（不含中日韩字）、`%`/`‰` 折算成小数 | 与 `dataflow._dec` 同口径，否则出现「3D 能画、数据编排说 IR 里没有可用的数值列」 |
| IR 侧同一件事 | `dataflow.FieldStat.filled_numeric_share()` | 分母只算**非缺失**格子、阈值同一个常数（原来除以全部行数、门槛 60%） | `profile.numeric_ratio` 仍除以全部行数，那是诊断数字不是判据——两者故意不同，别拿它当阈值读 |
| 空值 | `is_blank_cell(raw)` | 空白与 `-` `—` `N/A` `无` `#DIV/0!` 等占位符 | 只用于比例的分母，**不参与删行**；删行只删整行皆空的 |

列名一律保留用户原文（空表头补 `列N`），判定过程不许改名——改了轴名就等于换了数据。
成对的行按「三条轴同时取到数字」筛，缺任一格就整行丢弃并计入 `dropped_rows`；
宁可少画一点也不跳过空值，后者会把 X/Y 拉错位、画出数据里不存在的趋势。

测试：`tests/unit/test_table_numeric.py`（含「同一份 xlsx 在 `stdlib` 与 `pandas` 两档得到完全
相同的 rows」这条同形断言，以及 CSV 与 xlsx 共用表头判定的用例）。

---

## 5 JSON 可序列化红线（§3.4）

`excel_tool` 的返回值只有 `list[list[str|int|float|bool]]` 与 `bool`。实现上的三道闸：

1. `_scalar_to_native` 只放行 `None/bool/int/float/str`，`datetime` 一律转字符串，`numpy` 标量先 `.item()`；
2. `NaN` / `Inf` / `"nan"` / `"NaT"` / `"<NA>"` 全部收成空串——它们既不是合法 JSON，也不该变成一个数据点；
3. **任何 `DataFrame` / `Workbook` 都不离开函数作用域**：`load_workbook` 的句柄在 `finally` 里 `close()`。

测试：`test_native_types_are_json_safe`、`test_non_native_types_never_leak_objects`。

---

## 6 验证与回滚

```bash
# 差异是否被钉住（24 项，含两条路径逐格对比）
python -m pytest tests/unit/test_excel_tool.py -v

# 表头行 + 数值列判据是否还在（§4.1，含 xlsx 两档与 CSV 的三方同形断言）
python -m pytest tests/unit/test_table_numeric.py -v

# 线上出问题时回滚（不改代码，重启容器即可）
echo 'EXCEL_PARSER=stdlib' >> .env && docker compose up -d backend
curl -s localhost:8100/health | grep -A6 '"excel"'   # 确认 effective 变成 stdlib
```

迁移到新引擎不需要数据搬迁：解析是读时行为，`files` 表只存原件路径，历史报告不受影响。
唯一需要通知用户的是**日期从序列号变成可读日期**——这会让同一份文献在新引擎下的报告引文措辞略有变化。
