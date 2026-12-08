# RUNBOOK —— 升级后的安装、验证、排障与回滚

部署与启动的完整步骤仍以 [README.md](file:///D:/Backup/Python/Competition/README.md) 为准，本文件只写这次升级新增的部分。
深度链路结构见 `docs/GRAPH_REFACTOR.md`，排版见 `docs/PDF_REPORT.md`，提示词见 `docs/PROMPTS.md`，表格见 `docs/EXCEL_MIGRATION.md`，
3D 双引擎见 `docs/PYVISTA_HEADLESS.md`，3D 插值降级链与自检口径见 `docs/INTERPOLATION.md`，数据编排（DataFlow）见 `docs/DATAFLOW.md`。

---

## 1 依赖

```bash
# 运行时（生产镜像用这个）
pip install -r backend/requirements.txt        # 新增 pandas / openpyxl / xlrd
# 开发/测试（生产镜像不需要）
pip install -r requirements-dev.txt            # pytest / pytest-asyncio / xlwt
```

| 包 | 缺了会怎样 | 是否致命 |
|---|---|---|
| `pandas` + `openpyxl` | `EXCEL_PARSER=auto` 自动退回内置解析器；`=pandas` 时**启动即失败**并点名缺哪个包 | 否 |
| `xlrd` | `.xls` 走升级前那句「请另存为 .xlsx 或 .csv」 | 否 |
| `weasyprint` | PDF 降级到 matplotlib 排版（日志一条 WARNING） | 否 |
| `pypdf` | 跳过中文可提取性自检，`extract.status = "unchecked"`（**不会**编出一条字体警告） | 否 |
| `markdown` / `jinja2` | `pdf_report` 导入即失败，导出节点报错 | 是（PDF） |
| `matplotlib` | 无字体探测、无 matplotlib 兜底引擎 | 是（PDF） |
| `python-pptx` | 组会 PPT 的渲染节点失败并回中文原因（结构与大纲两步不受影响）；纯 XML 生成，**不需要**服务器上装 PowerPoint / WPS，也不需要 LibreOffice | 是（PPT） |

Linux 服务器上要让 WeasyPrint 真的能跑，还需要系统库与中文字体：

```bash
apt-get install -y libpango-1.0-0 libpangocairo-1.0-0 fonts-noto-cjk
```

## 2 跑测试

```bash
cd D:/Backup/Python/Competition
python -m pytest                 # 185 passed, 1 deselected（约 45s）
python -m pytest -m network -v   # 需要 Tavily key，默认不跑（会真扣额度）
python -m pytest tests/unit/test_pdf_renderer.py -v
python -m pytest tests/unit/test_dataflow.py -v   # 准入 / IR / 推荐 / 构建 / 五项校验 / 事件协议
python -m pytest tests/unit/test_plot_3d_engine.py -v   # 3D 双引擎：插值分带、诊断取证、三视图、矢量导出

# 3D 曲面的「四连验证」（字体 / 渲染结构 / 下载落盘 / 诊断与降级取证），需要能 import pyvista 的环境才有第 ② 步的引擎比对
python tools/verify_surface3d.py --engine matplotlib   # 没有 VTK 也能跑，①③④ 全在里面
python tools/verify_surface3d.py --engine both         # 真 VTK 环境，退出码非 0 就是没验收过
```

单测里的假 pyvista 只保证「调用形状对」；**方块图、配色错位、文字压字这类只有真渲染才暴露**，
所以验收口径写在 `tools/verify_surface3d.py` 里，跑一次出实测数字，不靠人眼截图判断。

- 测试**不碰生产库**：`tests/integration` 全用替身 settings 与 `tmp_path`，
  `python -m app.agent.cli` 在 `--out` 里自建 `cli.db`。跑完可以核对
  `D:/data/app.db` 的 mtime 没变来确认这一点。
- `pytest.ini` 里 `pythonpath = backend`，不需要额外设 `PYTHONPATH`。
- 缺 `openpyxl` / `xlrd` / `weasyprint` 时相关用例是 **skip**，不是假通过。

## 3 升级后先看这几个 `/health` 字段

```bash
curl -s localhost:8100/health | python -m json.tool
```

| 字段 | 期望 | 不对时怎么办 |
|---|---|---|
| `config.search.enabled` | 配了 key 才为 `true` | 留空是正常状态：深度分析跳过联网，只按上传文献分析 |
| `config.search.search_depth` | `advanced` | `basic` 每次扣的额度少但摘要明显更短 |
| `excel.effective` | `pandas` | 装了 pandas+openpyxl 才会变；`auto` 下缺库退回 `stdlib` 是预期行为 |
| `research.mode` / `subquestions` / `reflect_rounds` | `deep` / 3 / 1 | 8G 机器嫌贵就 `RESEARCH_MODE=fast` |
| `pdf.weasyprint_ready` | 本机常为 `false`（缺 pango） | `false` 时 `PDF_ENGINE=auto` 会走 matplotlib，属正常降级 |
| `pdf.cjk_font` | 非空 | 空串说明没中文字体，PDF 会出但中文可能变方块 → 装 `fonts-noto-cjk` |
| `pdf.preface` | `true` | 目录页码错位时先关成 `false` 再排查 |
| `pdf.reports_writable` | `true` | `reports_error` 里是给用户的中文原因（挂载权限/磁盘） |
| `limits.job_budget.research` | deep 档约 900s | 前端熔断与看门狗都以它为准，改节点超时会自动跟着算 |
| `config.surface3d.engine` / `engine_effective` | 两者相同 | 不同就是回落了，`engine_note` 给原因；只看 `engine` 会被配置值骗到 |
| `config.surface3d.pyvista_window_ok` | 启用 pyvista 时为 `true` | `null`=本次没启用 pyvista（未探测，不是失败）；`false`=VTK 建不出离屏窗口，装 `libgl1` |
| `config.surface3d.cjk_font` | 非空 | 空串时 pyvista 图内一律 ASCII 标注，matplotlib 图内中文会是方块 → 装 `fonts-noto-cjk` |
| `config.surface3d.cjk_font_file` | 启用 pyvista 时非空 | 族名匹配上了但**没有可传给 VTK 的文件路径**，中文照样不出字；`fc-cache -f` 后重启 |
| `config.surface3d.cjk_glyph_ok` | `true` | 这是**按字形表实测**的结论（拿 `cjk_glyph_sample` 那串字逐个查 cmap），比 `cjk_font` 非空更硬：族名对上了却只装到西文子集时 `cjk_font` 照样非空、图里却全是方块。`false` → `apt install fonts-noto-cjk` + `fc-cache -f` + `rm -rf /root/.cache/matplotlib` 后重启 |
| `config.surface3d.font_cache_rebuilt` | 装完字体后为 `true` | `false` 且 `cjk_glyph_ok=false`，说明缓存里连候选族名都没有（字体没装上或 apt 层没生效），不是「重扫一次就好」 |
| `config.surface3d.views` / `exports` | `["single","triptych","gallery"]` / `["svg","pdf"]` | 空说明前端拿不到勾选入口，是 `/health` 缓存或旧镜像，不是代码开关。默认口径是 `gallery`：一次任务出**三张独立 PNG**，张数只看响应里的 `charts` 数组 |
| `config.surface3d.methods` / `fill_chain` | `["cubic","linear","nearest"]` / `["cubic","rbf","linear","nearest"]` | `methods` 是用户能选的，`fill_chain` 是服务端逐格接管的顺序；改 `.env` 后链条没变就是旧镜像 |
| `config.surface3d.rbf` | `auto` | `off` 时 cubic 因几何退化失败就只剩 linear/nearest 兜底（摘要里会写「已关闭」）；填别的值按 `auto` 跑并在 `engine_note` 留痕 |
| `config.surface3d.qhull_options` / `rbf_kernel` / `rbf_max_points` | `Qbb Qc Qz` / `thin_plate_spline` / `1500` | 与 `docs/INTERPOLATION.md` 第 3 节不一致说明镜像里的代码不是这一版 |
| `config.surface3d.holdout_seed` | `20261207` | 固定种子，留出自检数字靠它复现；改了它，历史任务的误差就没法重算 |
| `config.surface3d.versions` | 三个非空版本串 | 留空 = 后端缺 scipy/numpy/matplotlib（`available=false`），出图整条链路不可用 |
| `config.dataflow.scan_policy` | `degrade` | 装上 clamav 后才可切 `reject`（任务书原口径：扫描不可用一律拒绝）；没装就切 `reject` 会让所有上传被拒 |
| `config.dataflow.scan_available` | 本机常为 `false` | `false` 时 `scan_engine=""` + `scan_reason` 给原因，事件里 `scan_status=skipped` 是**如实上报**，不是扫描失败 |
| `config.dataflow.pipeline_version` / `ir_version` | `dataflow-1.0` / `ir-1.0` | 每个 `chart.json` 的 `spec.provenance` 里都带着，对不上就是产物与代码版本混用了 |
| `config.limits.job_budget.dataflow` | 5 阶段合计 | 前端熔断与看门狗以它为准 |
| `config.limits.job_budget.chart-formula` | 比 `chart` 高一档 | 公式档多一次「模型写码 + 子进程求解」。看不到这一档说明 `chart-formula` 没进 `jobs.SUB_BUCKETS`，于是 `budget_kind()` 换的档在 /health 上找不到出处 |
| `config.limits.job_budget.ppt` | `gather+structure+outline+render+export` 五档合计（约 700~900s，受 `JOB_TIMEOUT_SECONDS` 封顶） | 组会 PPT 比导读多两次模型调用与一次渲染，却省掉了配图与 PDF 导出。改 `NODE_TIMEOUT_*` 后这一档要跟着变，不变说明 `Settings.job_budget()` 的 `"ppt"` 计划表被删了 |
| `config.formula.enabled` | `true` | `false` 时公式模式直接给中文提示改走「上传数据表」，连子进程都不起——这是整条公式链路的回滚档，不用改代码 |
| `config.formula.timeout_seconds` | `20` | 墙钟到点即 kill。调大只是让死循环多烧 4 核机器的 CPU，正常几行向量化运算远用不到 |
| `config.formula.memory_mb` / `file_mb` / `max_points` / `max_chars` / `noise_seed` | 与 `.env` 逐字一致 | 这几个数直接来自 `formula_executor.settings_snapshot()`，健康检查不再手抄第二份默认值；对不上就是镜像里的代码不是这一版 |
| `config.formula.rlimit` | Linux 容器为 `true`，**本机 Windows 为 `false`** | `false` 不是配错：Windows 没有 `resource` 模块，内存/文件大小上限根本挂不上，此时只有墙钟超时（`timeout_seconds`）在兜底。别把这条读成「沙箱失效」，也别据此判定代码有 bug |
| `config.formula.last` | 跑过一次公式任务后非空 | `{ok, reason, elapsed, rlimit}` 是**上一次真实执行**的事实，不是探测结果。`last.rlimit` 为空列表同样印证上一条；健康检查本身从不执行用户代码（`test_health_never_runs_formula_code` 钉住） |
| `config.formula.allowed_modules` | `["numpy", "math"]` | 与 `worker` 里的 `_IMPORT_ALLOWED` 同源，两处不一致就会出现「过得了 AST 闸门、子进程 import 不了」的代码 |

## 4 排障

| 现象 | 先看 | 处理 |
|---|---|---|
| 任务一直「进行中」后被判 timeout | 后端日志 `节点 X 结束 用时` | 单个节点慢就调对应的 `NODE_TIMEOUT_*`；`reason` 在 CPU 上 2~4 分钟是正常的 |
| 报告里 `[7]` 是空的 | 封面「引用自检」行 / 前端红色横幅 | 模型编号越界，`audit` 已点名。别改代码，让它重跑或调 `RESEARCH_MAX_SUBQUESTIONS` |
| PDF 打开是方块 | `/health` 的 `pdf.cjk_font`、任务日志 `font_warning` | 装 `fonts-noto-cjk` 后重启容器；已出的老 PDF 不会自愈 |
| 只出了 Markdown 没 PDF | 日志 `[NODE export] FAILED` | 报告目录不可写或渲染超时；先查挂载，再考虑 `MIN_FREE_MEM_MB` 调低 |
| 逻辑图没生成 | `diagram_error`（前端 notice 也有） | 模型输出没带合法 `flowchart TD` 图头，属正常降级，不影响正文 |
| Tavily 4xx | 日志 `SearchError` 的分类 | key 无效 / 额度用尽 / 超时是三类不同提示，`TAVILY_TIMEOUT` 可调；并发由 `TAVILY_CONCURRENCY` 夹住 |
| 换模型后第一次调用特别慢 | 日志换模记录；`llm_first_budget()` | 首 token 红线 = `LLM_FIRST_TOKEN_SECONDS + LLM_LOAD_ALLOWANCE`（60+150s），别把它调小 |
| 同一问题改了检索口径却没生效 | `/health` 的 `config.search` | 缓存 key 已编码口径，但仍可能命中 `SEARCH_CACHE_HOURS` 内的旧结果；调小或清缓存 |
| 配了 `SURFACE3D_ENGINE=pyvista` 但图仍是 matplotlib 画的 | `config.surface3d.engine_effective` + 图片 `note` | `note` 里有「已改用 matplotlib」就是引擎侧失败（缺 libgl / 建不出窗口 / 取图为空），按第 3 节处置，别先改渲染代码 |
| 3D 图里中文轴名整段消失 | 图内顶部有没有中文行；`config.surface3d.cjk_font` | VTK 的轴标题只认 arial/courier/times，中文只能走 `add_text(font_file=…)`；没中文字体文件时后端刻意只用 ASCII 并写进 `note`，不是 bug |
| 3D 曲面像塑料方块（每片一个平色） | 该次任务的 `method_bands`、`grid_shape`、引擎 | 成因有四个，逐个排：① 没开平滑着色（pyvista 的 `smooth_shading` / matplotlib 的 `shade`，代码里已钉死）② 色阶太离散（`n_colors=256`）③ 网格太稀（调 `grid_resolution`）④ 网格太密反而看不出过渡——用三视图的第 ③ 格（线框）判断真实网格密度 |
| 3D 曲面形状对但**颜色配错位置** | `tools/verify_surface3d.py` 的标量序三行 | pyvista 的 `StructuredGrid` 顶点是 Fortran 序，`Zg.ravel()` 默认 C 序，方阵网格上表现为沿对角线镜像。`_pv_smooth_surface()` 已按顶点实际顺序写标量，顺序判不出来直接抛错回落 matplotlib；出现回落说明 numpy/pyvista 版本组合超出实测范围 |
| 右侧面板写「cubic 插值不可用，已自动降级为 nearest」 | 该任务的 `method_bands` 与步骤摘要 | 这句文案已经废除（它是整段换方法，把 cubic 已经补出的格子全丢了）。现在按格分带保留，摘要里写「cubic N 格 · RBF M 格」。若还看到这句，说明跑的是旧镜像 |
| 报「数据点在 X-Y 平面上共线」 | `diagnostics.svd_ratio`（≤1e-10 才拒） | 这是如实拒绝，不是 bug：**不给共线点加扰动伪造二维结构**。让用户补覆盖二维区域的采样点；贴着直线但有一线分量的薄带不会被拒，只会写 `near_collinear` + note |
| 报 QH6154 / input is degenerate | `diagnostics.errors.delaunay`、`duplicate_merged` | 重复 (x,y) 已按均值合并，剩下的成因是共线或点太少；把 `errors` 里的原始异常直接给用户看，别只说「插值失败」 |
| cubic 出来一大片 NaN | `interior_cells` vs `exterior_cells` | 凸包外无定义是数学事实（网格比数据宽），掩膜交给 nearest 并计入 `extrapolated_cells`；只有 `interior_unfilled>0` 才是数据问题 |
| 曲面形状像 cubic 但突然变成分片常值 | `method_bands` 里 nearest/rbf 是否占多数 + `errors` | 说明内区 cubic 无解由下一档接管，`note` 里带着那一档的原始异常；加密采样或改用 linear，而不是怀疑渲染 |
| 曲面边缘有锯齿/翘成鳍 | `interior_unfilled`、`filled`、`holdout.rmse_over_span` | 边缘靠外推撑出来就不能当数据解读；点数 <30 时 note 会主动建议改 linear 或补采样 |
| 图上负号 `-0.968` 显示成方块 | `plt.rcParams["axes.unicode_minus"]`（代码已置 `False`） | 默认用 U+2212，中文字体族里常常没有这个字形，而且日志零异常；看到方块先确认跑的是这一版镜像 |
| 中文标题正常，只有 `mol·L⁻¹` 这类符号是方框 | 该次任务 `note` 里的「图内 N 个字符…已按方框绘制：⁻」 | matplotlib 对缺字形**只 warn 不报错**，所以 note 会点名是哪几个字、哪个字体族缺。要么让用户换成 ASCII 写法（`mol/L`、`-1` 次方），要么给容器装覆盖该符号的字体；这不是渲染逻辑坏了 |
| 不确定镜像里到底有没有可用中文字体 | `docker exec <后端> python -m app.font_gate` | 退出码 0 = 字形表实测能画「温度-0.5」；非 0 会直接把「缓存陈旧 → 清 `matplotlib.get_cachedir()`」打在屏幕上。构建期用的是同一条命令，运行期排查也用它，两边判据不会漂移 |
| 色标条上文字乱码/和刻度打架 | 三视图第 ① 格截图 + `tests/unit/test_plot_3d_engine.py::test_matplotlib_colorbar_never_lands_on_the_3d_axes` | 色条axes 不能挂进 3D 轴的投影里；这条已由单测钉住，出现回归说明有人重排了子图 |
| 下载的 PDF 打开变豆腐块 / 文字复制不出来 | 导出件里 `/Type3`、`/FontFile2` 计数（`verify_surface3d.py` 第 ④ 连会打印） | `pdf.fonttype=42` 未生效才会出 `/Type3` 位图字形；期望是 `/Type0 + /FontFile2` 内嵌 |
| 导出图整张空白 | PNG 字节数 + 每格灰度 σ（第 ② 连） | σ≈0 就是那格没画东西；先跑 `tools/verify_surface3d.py` 再怀疑 DPI |
| 留出自检的 RMSE 大得离谱 | `holdout.rmse_over_span`、`n_outside_hull` | 按 z 量程归一后才可读；`n_outside_hull` 占比高说明测试点大量落在训练凸包外，那个数是外推误差不是插值误差 |
| 下载的 SVG/PDF 放大就糊 | 文件里的 `<path>` / `<image>` 数量（`verify_surface3d.py` 会打印） | pyvista 的 `save_graphic` 只把坐标轴和色条画成矢量，曲面本体是栅格；要真矢量用 matplotlib 引擎。两个引擎的矢量程度不同是**实测事实**，不是导出坏了 |
| `docker build` 挂在 `BUILD FAILED: 镜像里没有任何中文字体` | 构建日志里 `fc-list :lang=zh` 的输出 | 这是刻意留的构建期闸门：字体没装成功就**不许**出镜像，否则用户只会收到一张豆腐块图且日志零异常。检查 `fonts-noto-cjk` 是否被镜像源/代理挡下，或换字体族后重新 `fc-cache -f` |
| DataFlow 报「改后缀伪装」 | `chart.json` 的 `ir.security.detected_mime` 与 `mime_evidence` | 真是用户改错了后缀（常见：把 xlsx 改名成 csv）→ 让他改回来；真是我们判错 → 只有在这种情况下才动 `_SIGNATURES`/`expected_mime`，别放宽校验 |
| DataFlow 出图点数比行数少 | `spec.aggregate.grouped` 与 `spec.missing` | `aggregate=none` 才逐行出点；饼图按定义强制按类别合并求和（note 里写明了）。缺失点以 null 存在 option 里、PNG 中被跳过并公告数量 |
| 模型报出了轴名，前端却说「没找到可用的数值列」 | 后端日志 `[TABLE] 解析出的真实数值列:` 与 `暴力解析成功！提取到数值列:` 两行（含每列 `能转数/非空格子` 比例与首个文本格的指纹）；`GET /api/files/{fid}/table` 的 `numeric_cols` / `numeric_detail` | 判据是**非空格子里 ≥30% 能转成数字**（`excel_tool.MIN_NUMERIC_SHARE=0.3`），不是整列干净。列被拒只剩四种真原因：① 能转数的行数 <4（`excel_tool.MIN_PLOT_POINTS`，`plot_3d.MIN_POINTS` 就是它）② ≥70% 是文本（`第3组`、`2025-03-04` 这种）③ 列名对不上（见下面两行）④ 数值根本不在被读的那张表里（见「数据在第二张表」行）。千分位 `1,204.5`、全角 `４２`、单位尾巴 `290 K`、`≈290`、`35%`、不确定度 `2.4±0.1 K`、会计负数 `(1,204.5)` 现在都收；**别为了一张图把 `float()` 改回逐格过**——那正是这次的症状 |
| xlsx 有数据但列名是「表1 …」+「列2」「列3」 | 后端日志 `[SURFACE] N 行 · 数值列 …`；`storage.table_rows` 返回的 keys | 合并标题行占了第一行，真表头掉进了数据行。表头由 `excel_tool.pick_header_row` 嗅探：**数「不是数字的格子」最多的一行**，再叠「自己不像数据行 + 下面有数值主导行」两道守卫，xlsx 两档与 CSV 共用同一个函数（`header_and_rows`）。若仍是旧症状，说明跑的是修复前的镜像 |
| 列名里有换行，模型报的轴名总是「列不存在」 | 日志 `[SURFACE] x 轴给的列名「…」按空白归一对到实际列「…」` | 列名由 `excel_tool.clean_column` 折叠换行与连续空白（`定容\n热容 Cv` → `定容 热容 Cv`），比对由 `excel_tool.match_column` 三级放宽（原样 → 洗过 → 去全部空白且忽略大小写）。**只做空白与大小写归一，不做同义猜测**：把「压力」自动认成「温度」会画出完全错误的图 |
| 数据在第二张表，前端说没有数值列 | 日志 `[TABLE] 第一张工作表挑不出成对的数值列（只 k 个），改用第 N 张的 m 个重新解析` 或 `[TABLE] 前 N 张工作表最多只挑出 k 个可绘图数值列，仍用第一张`；`read_document` 预览开头的「（注：数值数据取自第 N 张工作表…）」 | `storage._sheet_grid` 只在前几张（≤8）里换表，触发线是 `excel_tool.sheet_score < MIN_SHEET_SCORE=2`——分数是「全是数值且至少凑得出 4 个点」的列数，凑够 3 条轴就早停，试探只读前 400 行。**判据不是「第一张有没有数值列」**：说明页里的 `8.314463 J/(mol·K)` 一样能转数，只按「有没有」判就永远不会换表。仍然绝不合并多张表：合并会把两批不同量纲的点拼成一张对不上账的图。要精确控制就读 `docs/EXCEL_MIGRATION.md` §4.1 那张表 |
| 改了文件明明修好了，模型还是引用旧列名 | 该文件的索引状态（`/api/files/{fid}` 的 `chunks`/`index_status`）与 `D:/data/files/<fid>.jsonl` | 正文索引在上传时算一次就落盘（`storage.index_file` 的 `if not force` 分支），**解析判据升级不会自动回头重算旧文件**。绘图与 `GET /table` 是每次现场解析、立刻生效；模型摘录要让老文件也更新，重新上传一份即可。别为这个去放宽 force 逻辑 |
| 图画出来了，但 X 轴是一条完全等距的直线 | 步骤说明里的「轴映射：…(X)/(Y)/(Z)」；日志 `[TABLE] 自动选列绕开行号列：…` / `[SURFACE] 自动选轴绕开行号列：…` | 自动选轴撞上了 `序号 1,2,3…`。`excel_tool.is_row_index` 要「列名像行号」且「取值连续整数」两个条件同时成立才绕开，且只在用户没点名轴时生效——点名要的列永远照用。想指定就显式填 X/Y/Z 列名，或在需求里写清「用温度当横轴」 |
| 3D 曲面画出来了但 `note` 写「N 行因三轴未同时取到数字未参与绘图」 | 该 job 的 `dropped_rows` 与 `rows` | 如实降级：任一轴在该行缺数就**整行丢弃**，绝不跳过空值——后者会把 X/Y 拉错位、画出数据里不存在的趋势。行数掉到 4 以下会直接报错而不是硬凑 |
| 想看日志里到底读到了什么值 | 启动加 `--log-level debug` | INFO 级只有列名、比例和形状指纹（`290 K` → `5字[999_A]`），原值一律不落日志——用户上传的是文献数据。DEBUG 才打印前 3 行原值，只在排查当场用，不要把后端常驻跑在 debug |
| DataFlow 五项校验有 ✗ | 悬浮窗「五项校验」逐项 detail + `spec.repair_log` | `unit`/`precision`/`axis`/`missing_zero`/`reproducible` 都是机械可修的，两轮内没修好才降级为 notice + 「结论待完善」节点。 ✗ 的产物仍可下载，但结论要人工复核 |
| 悬浮窗停在「等待 X 返回…」不动 | 该事件的 `phase.awaiting_tool` 之后有没有 `tool.result` | 占位事件是刻意设计（工具参数阶段非流式）。真悬着就是该工具超时/异常：`tool.result` 的 `status=error` 里带中文原因，按对应 `NODE_TIMEOUT_*` 处置 |
| PNG 每次渲染刷几十行 `findfont` 警告 | 是否有人往 `plt.rcParams["font.family"]` 塞了未安装字体名 | `jobs._png_font_stack()` 只写 matplotlib 真能解析到的名字（探测结果进程内缓存）；字体没装是 `fonts-noto-cjk` 的事，不是渲染代码的事 |
| 刷新后悬浮窗退回线性视图、下载按钮没了 | `/api/jobs/{id}/status` 里有没有 `thinking` / `artifacts` | 终态任务的恢复只能靠快照（SSE 已不再连），`Jobs.tsx` 的 TERMINAL 分支必须把 `thinking`、`artifacts`、`elapsed_seconds` 都补上；快照有而页面没有才是前端问题 |
| 图出来了但画廊下没有「下载本地绘图脚本 (.py)」 | 该 job 的 `notices` 与后端日志 `本地绘图脚本生成失败` | 三条出图通道都在图片之后拼一段 `local_plot_script.py`；文件名带路径/控制字符、`compile()` 不过或落盘失败都只降级成一句 notice，图片与任务状态照常成功（测试 `tests/unit/test_local_plot_script.py::test_script_failure_does_not_sink_the_chart` 钉住这条）。服务端**从不执行**这段脚本，用户本机跑不出来先看脚本头注释里的列名与实际文件名是否同名 |
| 用户说脚本在自己电脑上报「找不到数据文件」 | 脚本顶部 `数据文件：` 那行与他下载的数据文件名是否一致 | 脚本按上传原名读文件，必须与 `.py` 放同一目录；粘贴/数组入参那次没有文件，脚本里是内嵌 `POINTS`，此时若还提示找文件就是生成通道选错了 |
| 「工具日志」行数比 `/status` 的 `console` 多 | `thinking.last_seq` 是否随快照返回 | 快照已折过的事件必须按 `seq<=lastSeq` 丢弃，否则 SSE 从 `from_seq=1` 重放时控制台会被拼两遍（节点/连线幂等，追加语义的只有控制台与 reasoning） |
| 轴标签像「批 / 次」这样把列名拆了 | `ir.fields[].unit` 与 `spec.x.unit` | `extract_unit()` 对汉字单位要求前面有分隔符（`_tail_unit_ok`）；出现词尾误剥说明单位表加了不该加的词，宁可少剥也别拆列名 |
| 报告还是「一、文献核心结论」四段总结 | `/health` 的 `config.research.report_style` | 默认已是 `reviewer`（三段审稿意见）。还在出四段说明跑的是旧镜像，或 `.env` 里写了 `RESEARCH_REPORT_STYLE=classic` |
| 知识前沿一片空白，却写着「该栏目库里还没有条目」 | 后端日志有没有 `/api/arxiv/items … 429` | 那是被限流挡了，不是真没数据。GET 走 `RATE_LIMIT_READ_PER_MIN`（默认 240/分）、写走 `RATE_LIMIT_PER_MIN`（60/分）两个独立桶——门户一次浏览就发 3~5 个只读请求，混在一个额度里正常点击就会吃到 429。桶满时页面应显示「目次没有加载出来：请求过于频繁」+「重新加载」，还显示「库里没有条目」才是前端在谎报状态 |
| 被限流后跳到登录页，重新登录却说密码不对 | 是不是 `/api/auth/me` 回了 429 | 旧版 `Shell.tsx` 把任何 `fetchMe` 失败都当未登录。现在只有 `kind==='auth'`（401/403）才落到登录页，其余显示「登录状态暂时无法确认」+「重新校验」，重试 2 次才放弃。看到假登录墙说明跑的是旧前端 |
| 刊头 badge 说「库内快照」但用户以为刚抓过 | `/api/arxiv/sync` 的 `source` 字段 | 四态各有含义：`live` 真抓到、`recent` 命中 30 秒冷却回库内、`cache` arXiv 不通回退快照、刷新页面后前端自己标 `db`（库内上次抓的目次）。badge 与「上次抓取 X 分钟前」同时出现就是实话，别把它改成一律显示「实时」 |
| 被引榜里全是「未查」 | 该批条目的 `citations` 是否为 `-1` | `-1` 是「没查过」，`0` 才是「真没人引」。点「刷新被引」按 OpenAlex 回填一批（一次最多 20 条）；OpenAlex 查不到的仍留 `-1`，绝不写 0 冒充 |
| 文献库「沉浸式阅读」右侧提问吃 422「module 非法」 | `backend/app/jobs.py` 的 chat module 白名单 | 阅读面板用 `module="library"`（会话独立于 Agent 列表）。白名单在 `create_job` 与 `GET /api/conversations` 各一处，只加一边就会出现「能提问、看不到历史」 |
| 阅读面板正文里同一句话凭空出现两遍 | `storage.strip_chunk_overlap()` | 分块带 `CHUNK_OVERLAP≈150` 字滑窗重叠，重组必须去重。整块被上一块吃掉的（末页常见）不看长度也要丢；阈值 12 字以下只可能是标点撞车，去掉会啃句子 |
| 扫描件 PDF 在阅读面板里一片空白 | `GET /api/files/{id}/text` 的 `notice` | 抽不出文本时 `text=""` 是**如实结果**，面板应显示「该文件尚未解析出文本…请用 PDF 原样预览阅读」+「改看 PDF 原件」。直接渲染空白才是不诚实 |
| 阅读面板左侧 iframe 一点就下载 | `/api/files/{id}/view` 的 `content-disposition` | 必须是 `inline`。用 `/download` 那条路由填 iframe 就会变成下载，属主校验两边是同一条 `_own_file`，别为省事先给 iframe 指到 `/download` |
| 学术检索那栏一片白 | 浏览器控制台里 chongbuluo 域名的响应头 | 站方是否允许内嵌我们看不见（跨域），所以 8 秒没确认加载就提示「可能是站方禁止内嵌」+ 新窗口打开，绝不说成「加载失败」也绝不假装加载好了 |
| 灵感前沿五条方向看着都一样（全是「用 XX 模型做 Y」） | 该任务正文的 `discipline` 字段有无重复 | 契约写在 `SKILL_SYSTEM["inspiration"]`：五个母学科必须互不相同。删这段措辞 = 模块退化成同质建议。用户侧的补救是点「换一批学科」，它会把本轮学科写进 `extra` 要求避开 |
| 灵感前沿卡片全空、只剩「（模型未给出卖点）」 | 后端日志有没有「模型未输出结构化列表，正在用格式化模型按 schema 补全 JSON」 | 说明模型没吐 ```json 围栏，`format` 节点在补。补完仍不合法才报「模型返回格式异常」。前端此时会显示 `parseError` 提示并保留原始正文导出，别把它当成模型没跑 |
| 深挖档右侧没有进度条 / 卡片挤成一团 | 该 job 的 `kind` 是否仍是 `inspiration` | 深挖**不换 kind**（换了任务中心就裂成两栏），只把步骤表换成 `DRILL_PLAN`（attach→reason→export，无 format/audit）。产物名是 `inspiration-drill.md`，与整批的 `inspiration.md` 区分 |
| 灵感前沿深挖任务被判 timeout，但后端还在正常输出 | `budget_kind("inspiration", payload)` 是否返回 `inspiration-drill`；`GET /health` 的 `limits.job_budget` 里有没有这一档 | 三张表（`STEP_PLANS` / `node_timeouts` / `job_budget`）各写各的，漂一个名字看门狗就按整档预算放行或按缺省误杀。`/health` 那张表现在从 `KINDS ∪ SUB_BUCKETS` 生成，新子桶忘了进 `SUB_BUCKETS` 就看不见。`test_every_step_id_has_a_node_timeout`、`test_drill_uses_its_own_budget_but_keeps_its_kind`、`test_health_lists_every_budget_bucket` 是这道闸门 |
| 勾了附件但回答里毫无文档痕迹 | 事件流里有没有 `attach` 步骤与那条 notice | 两条诚实路径：抽到正文 → 系统提示词尾部追加「一律以摘录为准 / 摘录未提供的写『附件未提供』」；抽不出 → 只发 notice「本次回答不含文档依据」且**不加**那句话。两者都没有才是附件没传上来（检查 `file_ids` 是否 ≤5 且属于当前用户） |
| 附件选择器里某一行是灰的 | `GET /api/files` 的 `index_status` 与扩展名 | 不可检索的文件（图片/扫描件/不支持格式）如实标「不可检索」，不让用户勾了才发现没内容。任意类型都能上传，能否抽正文以后端解析结果为准 |
| 灵感卡片「复制」按钮点了没反应 | 是不是用 `http://局域网IP` 打开的 | 非安全上下文里 `navigator.clipboard` 会被浏览器拒绝，这时前端明说「浏览器拒绝了剪贴板写入，请改用『下载这条』」，不假装复制成功。要剪贴板就走 `localhost` 或 HTTPS |
| 公式模式报「沙箱只允许 import numpy / math，收到的是 'numpy._core._methods'」 | 该次事件的 `code` 与后端日志 | 这条**已经不会因点号子模块触发**：`_safe_import` 现在按顶层包放行，`numpy._core.*` 这类 numpy 自用懒加载走得通（此前它会把 `print(数组)` 打成 `RuntimeError: Unable to configure default ndarray.__str__`）。今天再看到这条，报的必须是 `os`/`pandas`/`scipy` 这类真不该出现的顶层包——那是模型越界，照提示改公式即可 |
| `print(数组)` 报 `Unable to configure default ndarray.__str__` | 跑的是不是修复前的镜像 | numpy 2.x 首次格式化 ndarray 时才懒加载排版模块，这道加载经过沙箱的受限 `__import__`。旧版把带点号的名字一律拒绝 → 加载失败。**判据是沙箱太严，不是用户代码写错**；升级到放行 `numpy.*` 子模块的版本即可，别让用户去掉 print |
| 用户说「我给了 90℃/k=0.15，图上却是 95℃ 起温」 | notice 里有没有「已改用内置模型库」 | 那是库兜底：`_MODEL_LIB` 每条目带的是**教科书常数**，不解析用户写在自然语言里的数字（只有真模型走代码那条路才会照抄用户参数）。notice 已明说「内置库用的是教科书常数」并给了写法示例；用户侧的解法是把公式本身写进描述（`T = 20 + 70·exp(-0.15 t)`）。别去给库加数值解析——那是拿正则猜物理量 |
| 公式任务卡在 load 节点直到被判超时 | `config.formula.last` 的 `ok=false` + `reason=timeout` | 模型写出了 `while True` 或自变量点数爆到几十万。墙钟到点 kill 是**预期行为**，事件里是中文原因不是 500；先看 `code` 是哪一行，再决定是收紧提示词口径还是调 `FORMULA_SANDBOX_TIMEOUT` |
| 公式模式在 Windows 上跑飞了内存 | `config.formula.last` 的 `rlimit` 是不是空列表 | 空列表 = 资源上限一个都没挂上（没有 `resource` 模块）。这台机器只有墙钟在兜底，别按 Linux 容器的防护力度评估它；要真上限制就跑在 Linux/Docker 里 |
| 用户说「图只有理论线，没有模拟实验点」 | 该系列的变量名（产物 `formula_data.csv` 的表头） | 散点判据是名字里带 `exp/sim/meas/实验/测量/模拟` 这类词。模型给结果起了个不带这些词的名字就会连成线——这是命名口径问题，让需求里写明「输出 U_theory 与 U_exp」即可，别改绘图逻辑 |
| 科研绘图里发了公式却仍弹「请先上传含 X/Y/Z 三列的 CSV」 | 该任务事件流里 `intent` 步的 `source` 字段 | 只有 `source="none"` 才会出这句话，条件是**既没附件、描述里也认不出可计算模型**（`_wants_formula` 那批关键词）。带 linspace/公式/模型/爱因斯坦…这类词 + `plot_data`/`plot_surface_3d` 必定走 `source="formula"` 进沙箱。看到「请先上传」但用户确实写了公式 → 是关键词表漏了那个说法，往 `_FORMULA_WORDS` 补词，不要去恢复旧的那道 `has_csv` 硬闸 |
| 同一句公式需求时而成功时而 500 | 后端日志的 `[TRACE xxxxxxxx]` 与 `/api/jobs` 响应的 `detail` | 现在任何漏网 500 都带异常类型 + 原始报错前 200 字 + 8 位追踪号，不再是空错误，拿追踪号去日志里定位那一条即可。沙箱本身失败**不打 500**：错误以中文 notice/error 事件落在任务里（`代码运行出错（第 N 行）：ZeroDivisionError…`），正文照常流完 |
| 事件里出现「沙箱自身出错：…（worker_error）」 | 该次 `code` 与该机器上的临时目录 | `reason=worker_error` 表示子进程在**取结果之前**就崩了（临时目录被杀软占、磁盘满、解释器被拦），不是用户公式写错。和 `runtime`（第 N 行报错）严格区分，别把这条让用户去改公式 |
| 只给公式不给数据，3D 通道也出了图 | `kind=surface3d` 的 `payload.formula` | 沙箱算出的网格经 `surface_points` 摊平成 `x/y/z` 一维列表，再喂 `plot_3d.Surface3DRequest`——和上传 CSV 同一个参数入口、同一套渲染/组图/矢量导出。只认出一个自变量时如实 notice「这是曲线不是曲面」并降级画二维图，不会硬凑网格 |
| 3D 通道把坐标网格当成数据画了 | `pick_series` 结果里的 `surface` 与代码里的 `np.meshgrid` | meshgrid 的直接产物会进 `surface_avoid` 排到最后再选，Z 优先。若还是认错，说明模型把结果写成了二维数组，那是代码问题：如实回 notice，不硬画 |
| 同一句需求重跑，模拟实验散点变了 | `FORMULA_NOISE_SEED` 是否被改过；本机脚本头注释里的种子 | 服务端与生成的 `.py` 用的是**同一个种子**，两边复现的应是同一条曲线。种子改了，历史任务的噪声就不再可复现——这是留痕口径，不是 bug |
| 本机脚本报 `ModuleNotFoundError: pandas` | 脚本头注释里的 `pip install pandas matplotlib` | 脚本只在**用户自己电脑**上跑，服务端从不执行它（`test_module_never_executes_or_shells_out` 钉住）。少装依赖是环境问题，按脚本开头那行装即可 |

| 组会 PPT 只有 9 页（说好 10~15 页） | 该任务的 `notices` 与 `extracted_by` | `fit_page_count` 的补页只有三招：拆要点最多的正文页 → 回灌规则版没用上的小节页 → 再把 ≥4 条要点的页对半拆。三招榨干仍不够，说明这篇文献能抽出的内容就这么点——**宁可少一页也不拿空页凑数**。要真凑，去调 `MIN_PAGES`，别在提示词里许愿 |
| PPT 能打开但正文全是宋体/细体，改字体没生效 | `verify.ea_font`（应为「微软雅黑」） | 中文字体只写 `a:latin` 时 PowerPoint 不报错、只是回退默认字体。`_style()` 会把名字同时写进 `a:latin/a:ea/a:cs`；`verify.ea_font` 空 = 这条丢了，`build_pptx_from_outline` 会直接自检失败而不是静默出片 |
| PPT 要点里写着「原文未提及」 | 后端日志 `按小节检索` 与各 facet 字数 | 只表示**本次节选**没覆盖到那一节（`EVIDENCE_CHAR_CAP=6200` 截断或扫描件抽不出正文），不代表论文没写。让用户改上传文字版 PDF，或在导读页粘贴全文走 `text` 分支 |
| PPT 要点后面跟着「〔数值 X 未在节选原文中找到，请核对原文〕」 | 该任务结果的 `suspect_numbers` | 这是 `numeric_audit` 的回查标注，**故意不删**：删掉会让那页变成没有数字的空话。逐个核对即可；若原文确有该数（常见于单位被写成 `1,250` 或 `1250.0`），说明节选太窄，加密检索而不是放宽审计 |
| 任务报「生成的 PPTX 自检未通过」 | 结果里的 `verify.problems` | 这是刻意让任务失败：.pptx 是本链路唯一交付物，静默交坏文件比报错更糟。九成是磁盘满 / `data/artifacts/` 不可写 / 中途被保留期清理，按 `problems` 的原话处置 |
| 下载按钮存下来的文件打不开 | 文件头两字节是不是 `PK`、`bytes` 与 `st_size` 是否一致 | 一致且 `PK` = 包本身没问题，去查打开方（WPS 旧版对 `Title Only` 版式的占位符更挑）；不一致多半是写盘被 `os.replace` 之前的 `.part` 打断，看后端日志的渲染节点 |
| PPT 里出现了文献中没有的方法/结论 | `extracted_by` 与该 job 的 notices | `rules` 分支逐字节录，不可能新增内容；`llm` 分支说明是模型归纳，此时对照 `results` 里的数值标注定位是哪一句越界。别去改 `OUTLINE_SYSTEM` 前先确认走的哪条分支 |

## 5 离线复现（不用启服务）

```bash
cd backend
python -m app.agent.cli --query "你的研究问题" --mode deep --out ../cli-out
python -m app.agent.cli --query "..." --mock --no-web --pdf-engine matplotlib   # 只验链路与排版
python -m app.agent.cli --query "..." --file "D:/data/文献.pdf" -v              # 真模型 + 真文献 + INFO 日志

# 只验一份表格到底被读成了什么（不起服务、不碰模型）：列名、每列可转数比例、三条轴能不能配上
python - <<'PY'
from app import excel_tool, jobs, plot_3d, storage
path = "D:/data/cv.xlsx"
rows, cut = storage.table_rows(path, "xlsx")           # 线上绘图与模型预览共用这一条（含换表兜底）
print("列名 =", list(rows[0]), "| 行数 =", len(rows), "| 截断 =", cut)
for r in excel_tool.column_report(rows, list(rows[0])):
    print(f"  {r['column']!r:24} 可转数 {r['numeric']}/{r['probed']} 空格 {r['blank']} 首个文本格 {r['first_text_cell']}")
print("数值列 =", excel_tool.numeric_columns(rows), "| 阈值 =", excel_tool.MIN_NUMERIC_SHARE)
grid, _cut, used = storage._sheet_grid(path)            # 换表兜底到底用了几张表里的哪一张
print("实际取数 =", f"第 {used + 1} 张", "| 可绘图列 =", excel_tool.sheet_score(grid),
      "| 行号列 =", [c for c in rows[0] if excel_tool.is_row_index(c, [r.get(c) for r in rows])])
print("自动选轴 =", jobs._auto_cols(rows))
try:
    got = plot_3d.xyz_from_rows(rows)
    print("三条轴 =", got["columns"], "| 入图", got["rows"], "行 | 丢弃", got["dropped_rows"], "行")
except plot_3d.SurfaceError as exc:
    print("3D 拒绝原因 =", exc)
# 只按 pandas 引擎再看一遍（parse_excel_bruteforce 不看 EXCEL_PARSER 开关，stdlib 档下这是有意为之的对照）
print("暴力解析 =", excel_tool.parse_excel_bruteforce(path)["numeric_cols"])
PY

# 只验公式沙箱（不起服务、不碰模型）：拿一段代码看它能不能算出系列
python - <<'PY'
import asyncio
from app import formula_executor as fx
code = ("import numpy as np\n"
        "k_B = 1.380649e-23\n"
        "theta = 300.0\n"
        "N = 6.02214076e23\n"
        "T = np.linspace(50.0, 600.0, 120)\n"
        "U_theory = 9*k_B*theta*N*(0.5 + 1.0/(np.exp(theta/T)-1.0))\n"
        "U_exp = U_theory*(1+np.random.normal(0,0.03,len(T)))\n")
res = asyncio.run(fx.execute_formula_code(code))
sel = fx.pick_series(res)
print(res["ok"], res["elapsed"], res["axis_pref"], res["surface_avoid"])
print(sel["x"]["name"], len(sel["x"]["values"]), [s["name"] for s in sel["series"]])
print(sel["constants"], sel["note"])
PY
```

期望（本机实测）：`True 0.27 ['T'] []` → `T 120 ['U_exp', 'U_theory']`，常数 `N / k_B / theta` 被单独认出来。
`axis_pref=['T']` 说明自变量是从代码里读出来的，不是靠「哪个数组单调」猜的。

```bash
# 两个自变量 → 网格 → 3D 参数入口（无需附件，验证 surface_points 的摊平口径）
cd backend && python - <<'PY'
import asyncio
from app import formula_executor as fx
code = ("import numpy as np\n"
        "T = np.linspace(80.0, 400.0, 12)\n"
        "th = np.linspace(150.0, 450.0, 4)\n"
        "Tg, thg = np.meshgrid(T, th, indexing='ij')\n"
        "Cv = 3*8.314*(thg/Tg)**2*np.exp(thg/Tg)/(np.exp(thg/Tg)-1.0)**2\n"
        "print(T, th, Cv)\n")
res = asyncio.run(fx.execute_formula_code(code))
surf = fx.pick_series(res)["surface"]
pts = fx.surface_points(surf)
print(len(pts["x"]), len(pts["y"]), len(pts["z"]), pts["grid"], pts["labels"])
print(pts["non_finite"], pts["truncated"], pts["note"])
PY
```

期望（本机实测）：`ok=True`、`axis_pref=['T', 'th']`、`surface_avoid=['Tg', 'thg']`（meshgrid 的直接产物被认成网格，不会被当成要展示的曲线）→ 摊平后 `48 48 48 [12, 4] {'x': 'T', 'y': 'th', 'z': 'Cv'}`、`non_finite=0`、`truncated=False`、`note=""`；头三个点是 `(80.0, 150.0, 18.7598…) / (80.0, 250.0, 11.7081…) / (80.0, 350.0, 6.1638…)`。
摊平是**行优先**（`indexing='ij'` 的第 0 轴先走），与 `plot_3d.Surface3DRequest(x, y, z)` 的散点网格约定一致；出现 inf/nan 时只剔除坏点并在 `note` 里报数，绝不补值。

```bash
# 只验组会 PPT 的渲染与自检（不起服务、不碰模型）：规则大纲 → 真渲染 → 反读
cd backend && python - <<'PY'
import json
from app.ppt_generator import build_pptx_from_outline, fit_page_count, rule_outline
structure = {
    "title": "面向柔性钙钛矿太阳能电池的界面钝化策略", "authors": ["张三", "李四"],
    "background": "柔性钙钛矿电池在弯折工况下的界面衰减限制了器件寿命，现有钝化层多为刚性结构。",
    "problem": "本文旨在用一层可自组装的小分子钝化层同时完成缺陷钝化与应力释放。",
    "methods": ["采用 PEAI 与 adamantylamine 双分子共吸附制备钝化层。", "用掠入射广角 X 射线散射表征界面取向。"],
    "results": ["开路电压提高 40 mV，循环 500 次后仍保持 92% 初始效率。"],
    "conclusion": "该策略在柔性衬底上实现了效率与稳定性的同步提升。"}
deck = fit_page_count(rule_outline(structure), structure)
print(len(deck), [p["page_type"] for p in deck])
print(json.dumps(build_pptx_from_outline(deck, "../deck-check.pptx",
      meta={"title": structure["title"], "authors": "张三、李四"}), ensure_ascii=False))
PY
```

期望（本机实测）：`12 ['cover', 'toc', 'section', 'content', …, 'content', 'end']` →
`{"pages": 12, "bytes": 60870, "warnings": [], "verify": {"ok": true, "pages": 12, "with_notes": 12, "text_shapes": 36, "ea_font": "微软雅黑", "problems": []}}`。
`warnings` 为空说明每页都有要点且都有备注；`text_shapes=36` 是「文字都还是文本框」的量化证据（12 页 × 标题+正文，扣掉两张纯标题页）。
字节数会随 python-pptx 版本小幅浮动，**别拿它当判据**，判据是 `verify.ok` 与 `verify.ea_font`。


产物：`../cli-out/report.md`、`report.pdf`；`cli.db` 里能看到该任务的完整事件流。
上面那段 PPT 复现把文件写在仓库根的 `deck-check.pptx`，是一次性检查件，看完删掉即可（未入 `.gitignore`，别提交）。
`--out` 目录自建 sqlite，**绝不碰 `SQLITE_PATH` 指向的生产库**；`--mock` 用一次性随机值占住配置校验，
不落任何口令。`cli-out/` 已加进 `.gitignore`。

## 6 回滚（全部是 `.env` 开关 + 重启，不改代码）

```bash
# 整条深度链路退回升级前
RESEARCH_MODE=fast
RESEARCH_REPORT_STYLE=classic   # 只退报告骨架：回到「文献核心结论/方法与论证链路/…」四段，链路节点不动
EXCEL_PARSER=stdlib
REPORT_PREFACE=false
SURFACE3D_ENGINE=matplotlib   # 3D 曲面退回唯一保底引擎，pyvista 装了也不用
SURFACE3D_RBF=off             # 关掉链条里的 RBF 档：cubic 退化时直接由 linear/nearest 接管
PDF_ENGINE=matplotlib        # 或直接 TAVILY_API_KEY= 关掉联网
DATAFLOW_SCAN_POLICY=degrade # 装了 clamav 才会用 reject；degrade 只多一条 notice，不改判定逻辑
FORMULA_SANDBOX=off           # 公式模式不再起子进程，直接中文提示改走「上传数据表」
docker compose up -d backend
```

数据层零迁移：`job_events` / `files` / 报告目录的结构都没改，回滚不需要清库。
DataFlow 的思考协议事件走同一张 `job_events`（`payload` 是自由 JSON），新增事件类型同样不需要迁移。
唯一不可逆的是已经生成的 PDF 产物——它们只按 `REPORT_RETAIN_HOURS` 过期清理。

## 7 安全红线（每次交付都重申）

- 密钥只从服务端环境读取：`.env` 保持 gitignore，`TAVILY_API_KEY` / `ADMIN_PASSWORD` **不进代码、日志、测试、报告、Git**。
  `/health` 的 `config.search` 只暴露口径不回显 key；PDF 不写管理员凭据。
- 任何新增外部调用都必须可 mock：`web_search` 的检索客户端由模块级注入点提供，
  `tests/unit/test_web_search.py` 全部走 `httpx.MockTransport`，不联网、不需要真 Key。
- 历史会话中曾在明文聊天里共享过的 GitHub 口令**仍未确认轮换**——请尽快在 GitHub 上修改该密码，
  并检查该账号下的仓库是否有需要一并失效的 token。
