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
                ├─ storage._sheet_grid()：表头是哪一行、用第几张表（两档共用，见 §4.1）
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
| 表头行 | `pick_header_row(rows)` | 前 10 行里数**「不是数字的格子」**，数量最多者当表头（数量相同比总字数），并列保留最早行；再叠两道守卫：这行自己不能是数值主导行（`ROW_NUMERIC_SHARE=0.5`）、下面 1~3 行必须真的有数值主导行 | 上一版按「非空格子 ≥ 60% 列宽」判，`A1:C1` 合并标题拆成两格后刚好也过线，真表头掉进数据行，模型报出的 `温度 T (K)` 在列名里根本不存在。**没有沿用用户给的 `len(cell)>2`**：中文表头常常只有两个字（`温度`、`Cv`、`备注`），按长度计数会让它们全不算数，表头反而输给一行 `100 / 24.9` |
| 列名 | `clean_column(raw)` | 去 BOM、换行与连续空白（含全角空格）压成单空格、两端去空白。**不做 NFKC**，不改任何字符 | 模型复述列名时会丢掉换行（`定容\n热容 Cv` → `定容热容 Cv`）；而 NFKC 会把 `龄期（d）` 变成 `龄期(d)`——那是把用户自己写的轴标签换掉了，图上的名字必须和他 Excel 里看到的一字不差 |
| 列名对不上 | `match_column(name, cols)` | 三级：原样 → 洗过空白 → 去掉全部空白且忽略大小写；对不上才报「列不存在」。**绝不做同义猜测** | 只归一空白/大小写能把模型的措辞差异吃掉；把「压力」自动认领成「温度」会画出完全错误的图，比直接报错更糟 |
| 数值列 | `numeric_columns(rows)` | **非空格子**里 ≥30% 能被 `to_number` 转成数字（`MIN_NUMERIC_SHARE`，按用户要求从 50% 降到 30%）。进图另有一道：能配上数的行至少 4 个（`excel_tool.MIN_PLOT_POINTS`，`plot_3d.MIN_POINTS` 就是它） | 脚注行、`290 K` 这种带单位的格子、`1,204.5` 千分位以前会一票否决整列——数据在，渲染却拒了 |
| 单格转数 | `to_number(raw)` | NFKC 归一（全角→半角，**只对值不对列名**）、去千分位与空格、剥 `≈~><≥≤约` 前缀、摘掉 `±0.1` 不确定度尾巴、认会计负数 `(1,204.5) = -1204.5`、尾巴只允许拉丁字母与 °℃%/· 等符号（不含中日韩字）、`%`/`‰` 折算成小数 | 与 `dataflow._dec` 同口径，否则出现「3D 能画、数据编排说 IR 里没有可用的数值列」 |
| IR 侧同一件事 | `dataflow.FieldStat.filled_numeric_share()` | 分母只算**非缺失**格子、阈值同一个常数（原来除以全部行数、门槛 60%） | `profile.numeric_ratio` 仍除以全部行数，那是诊断数字不是判据——两者故意不同，别拿它当阈值读 |
| 空值 | `is_blank_cell(raw)` | 空白与 `-` `—` `N/A` `无` `#DIV/0!` 等占位符 | 只用于比例的分母，**不参与删行**；删行只删整行皆空的 |
| 用哪张表 | `storage._sheet_grid(path)` → `excel_tool.sheet_score(grid)` | 默认第一张。**第一张凑不出 `MIN_SHEET_SCORE=2` 条能画图的对（数值列且每列至少 `MIN_PLOT_POINTS=4` 个点）时**，才在前 `MAX_SHEET_SCAN=8` 张里挑分数更高的一张，试探只读前 `_SHEET_PROBE_ROWS=400` 行，凑够 3 条轴就早停 | 「说明页在前、数据在第二张」是「没找到可用的数值列」最典型的成因。判据不能只是「第一张有没有数值列」：用户的实测文件第 1 张是模型说明页，`300.0 K`、`8.314463 J/(mol·K)` 这些参数**全都能转成数字**，弱判据永远不触发换表，40 行真数据就压在第二张里。仍然**绝不合并多张表**——合并会把两批不同量纲的点拼成一张对不上账的图。换表必须留痕：喂给模型的预览开头写「数据取自第 N 张工作表」，日志写 `[TABLE] … 改用第 N 张重新解析`，`/health` 不受影响 |
| 自动选轴时跳过行号 | `excel_tool.is_row_index(name, values)` | **列名像行号**（`序号`/`编号`/`No.`/`index`/`#`…）**且**取值是连续整数，两个条件缺一不可；只在用户没点名轴的兜底路径生效，且只剩这一列时照用 | 仪器导出表第一列常常是 `序号`，它当然是数值列——拿它当 X 得到的是一条纯等距直线，3D 里更会把真正的自变量整列挤出画面，症状和「没找到可用的数值列」一样让人摸不着头脑。只按名字判会误杀 `龄期 1,2,3…` 这种真自变量，只按「连续整数」判会误杀 `样品 1,2,3…` 的编码列，所以两头都卡 |

`read_document`（喂 LLM 的预览）与 `table_rows`（绘图）现在走同一个 `_sheet_grid()`，
所以「模型看见的列名」和「后端用来画图的列名」不可能再分家——这一条是本轮症状的根因所在。
列名一律保留用户原文（空表头补 `列N`），判定过程不许改名——改了轴名就等于换了数据。
成对的行按「三条轴同时取到数字」筛，缺任一格就整行丢弃并计入 `dropped_rows`；
宁可少画一点也不跳过空值，后者会把 X/Y 拉错位、画出数据里不存在的趋势。

### 4.2 用户点名的 `parse_excel_bruteforce`

`excel_tool.parse_excel_bruteforce(path, ext)` 按用户给的六步实现，返回
`{rows, columns, numeric_cols, numeric_series, header_row, n_rows, truncated, sheet}`
并打一行 `暴力解析成功！提取到数值列: [...]`。**与用户代码唯一的差别：不返回 DataFrame。**
理由有两条，都写在函数文档里：`EXCEL_PARSER=stdlib` 回滚档根本没有 pandas，而 rows 与
numeric_cols 都要 `json.dumps` 进图状态和 SSE 事件，DataFrame 一离开函数作用域就炸（§5 红线）。
`df[col] = converted` 那一步由 `numeric_series` 承担：与 rows 下标对齐的 `float|None` 列表。

本函数**始终走 pandas 引擎**（它就是 pandas 适配层）。线上代码调的是
`storage.bruteforce_table(path, ext)`（同一个 `brute_report` 判据，但尊重 `EXCEL_PARSER`）
与 `storage.table_rows()`；`/api/files/{fid}/table` 的返回值因此多了
`numeric_cols` / `numeric_detail`（每列的比例与**形状指纹**，无原值）/ `min_numeric_share`
三个字段，用户能自己看出「文件里有这列」和「后端把这列判成了文本列」的差别。

测试：`tests/unit/test_table_numeric.py`（含「同一份 xlsx 在 `stdlib` 与 `pandas` 两档得到完全
相同的 rows」这条同形断言、CSV 与 xlsx 共用表头判定的用例，以及跨格标题、含换行列名、
数据在第二张表、30% 边界、`±`/会计负数、日志不含原值各一组）。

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

换 `EXCEL_PARSER` 不需要数据搬迁：解析是读时行为，`files` 表只存原件路径，历史报告不受影响。
唯一需要通知用户的是**日期从序列号变成可读日期**——这会让同一份文献在新引擎下的报告引文措辞略有变化。

判据类改动（表头行、30% 阈值、列名清洗、换表）**两档共用，回滚 `EXCEL_PARSER` 不会退回到旧判据**：
这是刻意的——旧判据本身就是「模型认出了列、底层说没有数值列」的来源。真要把判据也退回去，
只能回退代码版本。
