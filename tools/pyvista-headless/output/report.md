# pyvista-headless-demo · PyVista 无头渲染报告

生成时间：2026-12-07T15:25:59+08:00  
执行状态：**成功** —— 4 张图均来自 input.vtk，全部通过非空校验。

> 口径约定：**已验证** = 本次运行真实执行并检查过；**推断** = 由版本/文档推导，本次未实测；**未验证** = 因环境限制没跑，别当成结论用。

## 1. 摘要

| 项目 | 值 |
| --- | --- |
| 执行状态 | 成功 |
| 输入 | `data/input.vtk` |
| 数据性质 | 由 `pyvista.read()` 读取 input.vtk |
| 输出图片 | 4 / 4 张 |
| 窗口尺寸 | 1600×1200 |
| 用时 | 1.66 秒 |
| 渲染方式 | 离屏（off_screen=True，无交互窗口） |
| 报告 | `report.md` |

一句话结论：

- 4 张图均来自 input.vtk，全部通过非空校验。

## 2. 假设与默认值

未显式提供时，本模板按下列取值运行（改这些值不需要动代码，走命令行参数即可）：

| 变量 | 默认值 | 本次实际值 | 说明 |
| --- | --- | --- | --- |
| PROJECT_NAME | pyvista-headless-demo | `pyvista-headless-demo` | 报告标题用 |
| PYTHON_VERSION | 3.10 | 3.11.17 | 需 3.8+；本次实测解释器见 §3 |
| OS_FAMILY | linux | windows | 本次为 Windows 桌面路径，不需要 Xvfb |
| DATA_PATH | data/input.vtk | `data/input.vtk` | 支持 .vtk/.vtp/.vtu/.ply/.stl/.obj |
| DATA_FORMAT | 由扩展名推断 | `.vtk` | 未知扩展名交给 pyvista 嗅探 |
| OUTPUT_DIR | output | `output` | 报告/日志/环境快照根目录 |
| IMAGE_DIR | output/images | `output/images` | 截图目录 |
| REPORT_PATH | output/report.md | `output/report.md` | 本报告 |
| WINDOW_SIZE | 1600x1200 | 1600x1200 | 传给 Plotter(window_size=...) |
| IMAGE_FORMAT | png | `png` | png/jpg/bmp/tiff |
| CAMERA_POSITION | auto | ['iso', 'front', 'top', 'right'] | 由包围盒推导，见 §5 |
| SCALARS | 第一个可用数组 | `HEIGHT` | 自动选中 point/cell 数据里的第一个非用法向量数组：HEIGHT |
| CMAP | viridis | `viridis` | matplotlib 色表名 |
| ALLOW_SYSTEM_INSTALL | false | false | 只打印系统包命令，不自动装 |
| ALLOW_DOWNGRADE | true | true | 允许给出降级建议（仍需人工执行） |
| ALLOW_GPU | false | false | 不假设可用 GPU，优先软件渲染 |
| EMBED_BASE64 | false | false | 内嵌图片会让报告变大 |
| EXECUTION_MODE | execute-if-possible | `execute-if-possible` | dry-run 只探测不渲染 |
| LANGUAGE | zh-CN | `zh-CN` | 当前模板只提供中文 |

## 3. 环境快照

| 项 | 值 | 证据强度 |
| --- | --- | --- |
| 操作系统 | Windows 10 (AMD64) | 已验证 |
| 主机名（脱敏哈希） | fff324cfb33a | 已验证 |
| Python | 3.11.17 · `.venv/Scripts/python.exe` | 已验证 |
| PyVista | 0.49.3 | 已验证 |
| VTK（包元数据） | 9.4.2 | 已验证 |
| VTK（运行时） | 9.4.2 | 已验证 |
| VTK 一致性 | 一致 | 已验证 |
| numpy | 2.4.6 | 已验证 |
| Pillow | 13.0.0 | 已验证 |
| scooby | 0.12.1 | 已验证 |
| 完整快照 | `output/env.json` | 已验证 |

能力探测（决定哪些兜底路径可用）：

| 能力 | 可用 |
| --- | --- |
| has_plotter | 是 |
| has_off_screen_kwarg | 是 |
| has_window_size_kwarg | 是 |
| has_screenshot | 是 |
| has_render_window | 是 |
| has_camera_position | 是 |
| has_read | 是 |

## 4. 依赖配置

主组合（已在本次环境实测通过）：

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r env/requirements.txt
```

| 包 | 约束 | 本次实装 | 作用 |
| --- | --- | --- | --- |
| pyvista | >=0.45,<0.50 | 0.49.3 | 渲染主 API |
| vtk | >=9.3,<9.5 | 9.4.2 | 底层可视化工具包 |
| numpy | >=1.24,<3 | 2.4.6 | 点阵/标量数组 |
| Pillow | >=9.0 | 13.0.0 | 读取图片尺寸、校验像素 |
| scooby | >=0.9 | 0.12.1 | 版本报告（pyvista 官方推荐） |

刻意**不**写 `pyvista[all]`：extras 会带进 scipy / meshio / jupyter / imageio，与「读网格 → 离屏渲染 → 存图」这条链路无关，属于模板明令禁止的「无关大型依赖」。需要时按 `env/requirements.txt` 末尾注释单独加装。

遗留组合（高风险）：`env/requirements-legacy.txt`，只在 compat 给出 `action=legacy_combo` 且确认目标机器无法安装新版时使用。

系统级依赖策略：`ALLOW_SYSTEM_INSTALL=false` → 只打印命令，不执行任何安装。

| 系统包 | 何时需要 | 安装命令（Linux/deb） |
| --- | --- | --- |
| libgl1 / libgl1-mesa-glx | VTK 需要 OpenGL 运行时 | `sudo apt-get install -y libgl1` |
| xvfb | Linux 服务器无 DISPLAY | `sudo apt-get install -y xvfb` |
| mesa-utils | 想用 glxinfo 查渲染器 | `sudo apt-get install -y mesa-utils` |
| libglib2.0-0 | 老镜像里 vtk import 报缺失符号 | `sudo apt-get install -y libglib2.0-0` |

## 5. 无头渲染配置

本次运行实际采用的离屏方式（三处显式声明，不依赖自动检测）：

```python
pyvista.OFF_SCREEN = True                      # 全局开关（compat.set_off_screen）
plotter = pv.Plotter(off_screen=True, window_size=(1600, 1200))   # 实例级
plotter.screenshot(path)                       # 主路径
```

环境体检：

| 检查项 | 结果 | 影响 |
| --- | --- | --- |
| `DISPLAY` | （未设置） | Linux 无 DISPLAY 时优先 off_screen，必要时 xvfb-run |
| `PYVISTA_OFF_SCREEN` | true | 控制 pyvista 是否自动建渲染窗口 |
| `PV_OFFSCREEN` | （未设置） | 老版本兼容开关 |
| `pyvista.OFF_SCREEN` | True | 运行时的真实值 |
| Xvfb 可用 | 否 | 否 → Linux 上需先装 xvfb |
| xvfb-run 可用 | 否 | 推荐入口，自动管 DISPLAY 与回收 |
| glxinfo -B | （glxinfo 不可用，未探测渲染器） | 判断走 GPU 还是 llvmpipe |
| 渲染窗口类型 | vtkWin32OpenGLRenderWindow | 能建出对象说明离屏管线可用 |
| 是否需要 Xvfb | 否 | Windows 桌面路径，不需要 Xvfb |

出图与兜底顺序（`compat.safe_screenshot`）：

1. `plotter.screenshot(path)`；
2. 文件不存在或为 0 字节 → `vtkWindowToImageFilter(ReadFrontBufferOff) + vtkPNGWriter`；
3. 两条都不通 → 只记录失败，**不**留空文件，也不谎报成功。

资源与告警：每个视图用完即 `plotter.close()`；Python 层警告由 `compat.warning_recorder` 收集（见本表下方），VTK C++ 层写 fd 2 的告警需要靠 shell 重定向进日志（§10 的命令已带），本模板不去碰 `ren_win` 这类内部属性。

渲染期间捕获的警告：

（本次运行没有捕获到 Python 层警告；PyVista 弃用告警不会被隐藏，一旦出现会原样列在这里。）

## 6. 版本兼容与降级决策

兼容矩阵：

| 定位 | Python | PyVista | VTK | 备注 |
| --- | --- | --- | --- | --- |
| 当前环境 | Python 3.11.17 | PyVista 0.49.3 | VTK 9.4.2 | 以实际探测结果为准（已验证） |
| 推荐 | 3.9 ~ 3.12 | >=0.45 | 9.3.x ~ 9.4.x | 本模板默认组合，`env/requirements.txt` |
| 可运行但偏旧 | 3.8 | 0.37 ~ 0.44 | 9.2.x | screenshot 行为有差异，需自行验证（推断，未在本环境测试） |
| 不推荐 | 任意 | <0.30 | 9.0 ~ 9.1 | 多个 render_window 公开属性缺失，兜底取图容易失败 |
| 仅限遗留系统 | <3.8 | ==0.23.0 | ==8.2.0 | 高风险：仅当目标机器装不了新版时使用，见 env/requirements-legacy.txt |

变更/决策日志（`CompatibilityLog.to_markdown_table()`，禁止静默降级的落证据处）：

| 时间 | 步骤 | 旧版本/旧策略 | 新版本/新策略 | 原因 | 结果 | 错误分类 |
| --- | --- | --- | --- | --- | --- | --- |
| 2026-12-07T15:25:58+08:00 | A 版本探测 | — | — | python=3.11.17 pyvista=0.49.3 vtk=9.4.2 | 探测完成 | — |
| 2026-12-07T15:25:59+08:00 | D 渲染收口 | — | — | 4 个机位，成功 4 个 | 未发生任何版本变更 | — |

本次未触发任何降级分支：渲染链路与版本组合都正常，**没有动过任何包的版本**。

## 7. 渲染结果

| 文件 | 视图 | 像素 | 文件大小 | SHA256 | 取图路径 | 说明 |
| --- | --- | --- | --- | --- | --- | --- |
| `images/main_view.png` | 主视图（等轴测） | 1600×1200 | 111.7 KB | `4dda13fddb9982ce…` | pyvista.screenshot | 已验证存在（斜 3/4 视角，能同时看到三个面） |
| `images/front.png` | 前视图（-Y） | 1600×1200 | 76.9 KB | `dd4b126e26c675b2…` | pyvista.screenshot | 已验证存在（正投影感最强，用于核对轮廓） |
| `images/top.png` | 顶视图（+Z） | 1600×1200 | 126.6 KB | `c72c89d9cab595bb…` | pyvista.screenshot | 已验证存在（俯视，up 取 +Y 以免与视线平行） |
| `images/right.png` | 右视图（+X） | 1600×1200 | 77.3 KB | `4ef95079052778d5…` | pyvista.screenshot | 已验证存在（侧向核对厚度与台阶） |

图片（相对路径，便于仓库内直接渲染）：

**主视图（等轴测）** — 斜 3/4 视角，能同时看到三个面

![主视图（等轴测）](images/main_view.png)

**前视图（-Y）** — 正投影感最强，用于核对轮廓

![前视图（-Y）](images/front.png)

**顶视图（+Z）** — 俯视，up 取 +Y 以免与视线平行

![顶视图（+Z）](images/top.png)

**右视图（+X）** — 侧向核对厚度与台阶

![右视图（+X）](images/right.png)


## 8. 运行日志

完整日志：`output/logs/render.log`（1.2 KB）。以下取末 40 行：

```
2026-12-07 15:25:57 INFO    pvkit.render | === 开始：pyvista-headless 渲染与报告 ===
2026-12-07 15:25:57 INFO    pvkit.render | 参数：data=data/input.vtk out=output window=(1600, 1200) format=png
2026-12-07 15:25:58 INFO    pvkit.render | 版本：python=3.11.17 pyvista=0.49.3 vtk(pkg)=9.4.2 vtk(runtime)=9.4.2
2026-12-07 15:25:58 INFO    pvkit.render | 可用标量：point=['HEIGHT', 'Normals'] cell=[]，自动选中 HEIGHT
2026-12-07 15:25:58 INFO    pvkit.render | 网格：PolyData 点=730 单元=1456
2026-12-07 15:25:58 INFO    pvkit.render | 无头渲染参数：OFF_SCREEN=True off_screen=True window_size=(1600,1200)
2026-12-07 15:25:58 INFO    pvkit.render | 主视图（等轴测） -> main_view.png (114353 bytes, 1600×1200)
2026-12-07 15:25:58 INFO    pvkit.render | 前视图（-Y） -> front.png (78786 bytes, 1600×1200)
2026-12-07 15:25:59 INFO    pvkit.render | 顶视图（+Z） -> top.png (129652 bytes, 1600×1200)
2026-12-07 15:25:59 INFO    pvkit.render | 右视图（+X） -> right.png (79174 bytes, 1600×1200)
2026-12-07 15:25:59 INFO    pvkit.render | 环境快照已写入 output/env.json
2026-12-07 15:25:59 INFO    pvkit.render | 报告初稿已写入 output/report.md（16318 字节）
```

## 9. 验证结果

| # | 检查项 | 结论 | 通过 | 证据 |
| --- | --- | --- | --- | --- |
| 1 | 报告文件存在且非空 | 11542 字符（上一版落盘值） | 是 | output/report.md |
| 2 | 章节数达到 12 | 12/12 | 是 | 正则 `^## \d+\. ` 逐行计数 |
| 3 | 至少一张非空图片 | 4/4 张 | 是 | main_view.png=114353B; front.png=78786B; top.png=129652B; right.png=79174B |
| 4 | 图片相对链接可达 | 4/4 条 | 是 | 缺失：无 |
| 5 | env.json 可解析且关键字段齐 | 12 个顶层键 | 是 | 缺字段：无 |
| 6 | 兼容决策表存在 | 有表头 | 是 | §6 CompatibilityLog 表头字符串检查 |
| 7 | 渲染日志存在且非空 | 1.2 KB | 是 | output/logs/render.log |
| 8 | 交付文件齐全 | 6/6 | 是 | 缺失：无 |
| 9 | 未把失败视图说成成功 | 无谎报 | 是 | 涉及文件：无 |

上表是报告落盘之后**重新读盘**跑出来的（`finalize()` 两遍写入），不是渲染过程中的自我评价；同一份结果也写在 `output/verify.log`。

另有两条不进入退出码、但必须知道的口径：

- 渲染耗时 1.66 秒为本脚本自身计时，不含 `pip install`；
- 本次退出码约定：0 成功 / 1 失败或自查未通过 / 2 部分成功 / 3 未验证（dry-run），当前状态「成功」对应 `0`（若 §9 有未通过项则强制为 1）。

## 10. 复现命令

先给本次真实执行的那一条（参数已展开，直接复制即可复现上表）：

```bash
cd <pyvista-headless 目录>   # 本报告的生成位置：pyvista-headless
python src/render_report.py --data data/input.vtk --out output --window-size 1600x1200 --image-format png --views 4 --cmap viridis --no-embed-base64 2>> output/logs/render.log; echo exit=$?
```

各平台的等价入口：

```bash
# 0) 建环境（只打印系统包命令，不自动安装）
bash env/setup_env.sh

# 1) Linux 无头：xvfb-run 是最短路径（自建 DISPLAY，用完自动回收）
xvfb-run -a python src/render_report.py --data data/input.vtk --out output \
    --window-size 1600x1200 --image-format png \
    --views 4 2>> output/logs/render.log

# 2) 已有长驻虚拟显示（多次渲染更省）
Xvfb :99 -screen 0 1600x1200x24 & export DISPLAY=:99
python src/render_report.py --data data/input.vtk

# 3) Windows 桌面（本次实测路径，无需 Xvfb）
.venv\Scripts\python.exe src\render_report.py --data data\input.vtk --out output

# 3b) macOS / Linux 桌面
source .venv/bin/activate && python src/render_report.py --data data/input.vtk

# 4) 容器 / CI（一次性，无需持久化）
docker run --rm -v "$PWD":/w -w /w python:3.11-slim bash -lc \
  "apt-get update && apt-get install -y libgl1 xvfb && pip install -r env/requirements.txt && xvfb-run -a python src/render_report.py"

# 5) 只做探测与报告结构，不渲染（结论一律标未验证）
python src/render_report.py --execution-mode dry-run

# 6) 复核报告里的 SHA256（Linux/macOS）
sha256sum output/images/*
```

退出码约定：0 成功 / 1 失败或自查未通过 / 2 部分成功 / 3 未验证（dry-run）。

## 11. 已知限制与下一步建议

| 限制 | 现状 | 建议 |
| --- | --- | --- |
| 平台覆盖 | 只在 windows 上实测（不需要 Xvfb）；Linux+xvfb路径属**推断** | 上线前在目标 Linux 镜像里跑一次 §10 的 docker 命令，把那份 report.md 一起留档 |
| 渲染后端 | ALLOW_GPU=false；本次没有校验是否走硬件加速（glxinfo：不可用） | 大图慢就先确认渲染器；真要 GPU 需容器里带 `--gpus all` 和 NVIDIA 运行时 |
| 版本区间 | 实测组合 PyVista 0.49.3 / VTK 9.4.2；VTK 9.5+ 与 8.x 未验证 | 换版本时保留 §6 表格，出问题先比对 CompatibilityLog 再猜代码 |
| 数据来源 | 本次读取真实文件 `input.vtk` | 交付验收请用真实模型再跑一次，别拿合成数据的结论交差 |
| 图片格式 | writer 只映射了 png/jpg/bmp/tiff；svg 无 VTK 原生 writer | 要矢量图：导出 `.vtu` 后用 ParaView/`vtk` 外部工具转，或改走 matplotlib 出图 |
| 图内文字 | VTK 内置字体缺 CJK 字形，实测竖线 `|` 也会被吞，故图内标题只用字母/数字/点/空格 | 要中文标注：给 `pv.global_theme.font.family` 指到一个已装的中文字体再渲染，或像本模板一样把中文留给报告正文 |
| 色表标题 | pyvista 0.49 的 `add_scalar_bar(title=...)` 与刻度数字重叠且 `position_y` 不生效，本模板改为不加标题、把标量名写进说明行 | 升级 PyVista 后可重试带标题，验证依据就是这张对比图 |
| 告警可见性 | Python 层告警已进 §5 表格；VTK C++ 层写 fd 2 的告警需要 shell 重定向才进日志 | 复现命令已带 `2>> output/logs/render.log`，别省掉 |

下一步建议（最多 5 条，按优先级）：

1. 在目标 Linux 无头机上复跑一次并把该份报告并入交付（当前只是桌面侧证据）。
2. 把 `xvfb-run -a python src/render_report.py` 接进 CI：退出码非 0 即失败，报告与 SHA256 直接当制品留档。

## 12. 附录：交付清单与安全声明

| 文件 | 状态 | 大小 |
| --- | --- | --- |
| `env/setup_env.sh` | 已生成 | 7.6 KB |
| `env/requirements.txt` | 已生成 | 1.2 KB |
| `env/requirements-legacy.txt` | 已生成 | 1.2 KB |
| `src/compat.py` | 已生成 | 25.1 KB |
| `src/render_report.py` | 已生成 | 57.8 KB |
| `README.md` | 已生成 | 8.8 KB |
| `data/input.vtk` | 已生成 | 65.7 KB |
| `output/report.md` | 已生成 | 16.9 KB |
| `output/env.json` | 已生成 | 5.1 KB |
| `output/verify.log` | 已生成 | 809 B |
| `output/logs/render.log` | 已生成 | 1.2 KB |
| `output/images/main_view.png` | 已生成 | 111.7 KB |
| `output/images/front.png` | 已生成 | 76.9 KB |
| `output/images/top.png` | 已生成 | 126.6 KB |
| `output/images/right.png` | 已生成 | 77.3 KB |

安全声明：本模板不读写任何凭据；`env.json` 与报告只含版本号、仓库内相对路径、图片 SHA256 与主机名的单向短哈希（不落地真实机器名/用户名/绝对路径）；外部命令只有 `glxinfo -B`（只读，且不存在时跳过）。

校验方式：报告内图片链接为相对 `report.md` 的路径；SHA256 可用 `sha256sum output/images/*` 复核。
