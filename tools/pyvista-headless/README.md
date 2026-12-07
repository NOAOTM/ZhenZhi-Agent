# pyvista-headless —— 无头 PyVista 渲染 + 可审计 Markdown 报告

给「服务器上没有显示器、CI 里没有 GPU、但必须把三维网格出成图片并留下证据」的场景。
两条硬性原则：

1. **不弹任何窗口**：全程 `off_screen=True`，`plot()` 这类交互入口一次都不调用；
2. **不写没有证据的结论**：报告里每张图都有字节数和 SHA256，每次版本变更都进
   `CompatibilityLog` 表格，跑不通的地方直接标 **未验证**，而不是含糊过去。

```
pyvista-headless/
├── env/
│   ├── setup_env.sh              # conda / venv 两条建环境路径；系统包默认只打印不安装
│   ├── requirements.txt          # 实测通过的组合（不含 pyvista[all] 那批无关大件）
│   └── requirements-legacy.txt   # ⚠️ 高风险，仅遗留系统
├── src/
│   ├── compat.py                 # 版本探测 / 无头诊断 / 安全截图 / 降级决策 / 变更日志
│   └── render_report.py          # 主流程：读网格 → 离屏渲染 → 写 12 章 Markdown 报告
├── data/input.vtk                # 示例网格（730 点球体，仅用于跑通链路）
└── output/
    ├── report.md                 # 交付报告（12 章）
    ├── env.json                  # 机器可读的环境快照 + 图片 SHA256 + 决策记录
    ├── verify.log                # 落盘自查表
    ├── logs/render.log           # 完整运行日志
    └── images/{main_view,front,top,right}.png
```

## 快速开始

### 路径 A：Linux 无头服务器（生产/CI 主路径）

```bash
bash env/setup_env.sh                       # ALLOW_SYSTEM_INSTALL=false，只打印 apt 命令
sudo apt-get install -y libgl1 xvfb mesa-utils   # 按上面打印的结果执行
xvfb-run -a .venv/bin/python src/render_report.py --data data/input.vtk --out output \
    --window-size 1600x1200 --views 4 2>> output/logs/render.log
echo $?                                      # 0 成功 / 1 失败或自查未通过 / 2 部分成功 / 3 dry-run
```

不想用 `xvfb-run` 就自己起长驻虚拟显示（多次渲染更省）：

```bash
Xvfb :99 -screen 0 1600x1200x24 &
export DISPLAY=:99
python src/render_report.py --data data/input.vtk
```

判定依据：`compat.diagnose_headless()` 会读 `DISPLAY` / `PYVISTA_OFF_SCREEN` / `PV_OFFSCREEN`，
检查 `Xvfb`、`xvfb-run` 是否存在，能跑 `glxinfo -B` 就顺便把渲染器名带进报告 §5。

### 路径 B：Windows / macOS 桌面

桌面环境自带 OpenGL 上下文，**不需要 Xvfb**：

```bat
:: Windows（本次实测路径，Python 3.11.17）
py -3.11 -m venv .venv
.venv\Scripts\activate
pip install -r env\requirements.txt
.venv\Scripts\python.exe src\render_report.py --data data\input.vtk --out output
```

```bash
# macOS
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r env/requirements.txt
python src/render_report.py --data data/input.vtk
```

Windows 上若 `import vtk` 报缺 DLL，装「Microsoft Visual C++ Redistributable 2015-2022 (x64)」。

### 路径 C：容器 / CI

```bash
docker run --rm -v "$PWD":/w -w /w python:3.11-slim bash -lc '
  apt-get update && apt-get install -y libgl1 xvfb &&
  pip install -r env/requirements.txt &&
  xvfb-run -a python src/render_report.py --data data/input.vtk'
```

CI 里把 `output/` 整个目录当制品上传；退出码非 0 直接判失败——报告 §9 的自查表就是门禁依据，
不需要再去 grep 日志。

## 常用参数

| 参数 | 默认 | 说明 |
| --- | --- | --- |
| `--data` | `data/input.vtk` | 支持 `.vtk/.vtp/.vtu/.ply/.stl/.obj`；`pv.read` 不认时按扩展名退到 VTK 原生 reader |
| `--out` | `output` | 报告、日志、`env.json`、图片的根目录 |
| `--window-size` | `1600x1200` | 传给 `Plotter(window_size=...)` |
| `--image-format` | `png` | png / jpg / bmp / tiff（svg 不支持，VTK 没有原生 writer） |
| `--scalars` | 空=自动 | 留空取第一个可用数组，并跳过 `Normals` 这种用法向量 |
| `--cmap` | `viridis` | matplotlib 色表名 |
| `--views` | `4` | 等轴测 / 前 / 顶 / 右；机位由包围盒算出，不写死坐标 |
| `--camera` | `auto` | `--camera 1,-1,0.5` 覆盖主视图方向（会自动归一化） |
| `--synthetic` | 关 | 跳过 `--data`，直接用合成球体——只验证管线，报告里会打 ⚠️ |
| `--allow-downgrade` | 开 | 允许给出降级**建议**；脚本自身从不装包、从不改 requirements 文件 |
| `--embed-base64` | 关 | 报告里内嵌 base64 图片（自包含，但文件会变大） |
| `--execution-mode` | `execute-if-possible` | `dry-run` 只探测环境并出报告骨架，结论一律标未验证 |

大部分参数也能用同名环境变量给（`DATA_PATH` / `WINDOW_SIZE` / `CMAP` / `ALLOW_DOWNGRADE` …），
方便 CI 只改 env 不改命令行。

## 报告结构

`output/report.md` 固定 12 章：摘要、假设与默认值、环境快照、依赖配置、无头渲染配置、
版本兼容与降级决策、渲染结果、运行日志、验证结果、复现命令、已知限制与下一步建议、
附录（交付清单与安全声明）。图片一律用相对 `report.md` 的路径，仓库内直接渲染。

## 无头渲染是怎么保证不翻车的

```python
import pyvista as pv, compat
compat.set_off_screen(True)                     # pyvista.OFF_SCREEN = True + 环境变量
plotter = compat.safe_off_screen_plot(mesh, window_size=(1600, 1200))   # off_screen=True
plotter.add_mesh(mesh, scalars="HEIGHT", cmap="viridis")
plotter.camera_position = ((...), (...), (...))
compat.safe_screenshot(plotter, "output/images/main_view.png")
compat.close_quietly(plotter)
```

`safe_screenshot` 的顺序是 `plotter.screenshot()` → 文件为空/报错则退
`vtkWindowToImageFilter(ReadFrontBufferOff) + vtkPNGWriter` → 两条都不通只记失败，
**不会留一张 0 字节图骗过检查**。兜底路径用公开属性 `plotter.render_window`，
不碰 `ren_win` 这类内部实现——那正是升级 PyVista 后最容易静默坏掉的地方。

## 版本与降级

`compat.decide_downgrade(error_type, versions, allow_downgrade)` 返回
`action ∈ none|upgrade_pyvista|pin_vtk_9_3|legacy_combo|manual_review` 加 `reason` /
`commands` / `risk_level`。它只输出建议命令，改版本这件事永远由人执行、由 `CompatibilityLog` 记录。

`classify_error()` 把异常归进 `display|opengl|vtk_api|pyvista_api|dependency|data` 六类，
顺序有讲究：`ModuleNotFoundError: No module named 'vtkmodules'` 归 `vtk_api`（该升 PyVista），
而不是笼统的 `dependency`。

## 本次实测结论与偏离说明

- **实测环境**：Windows 11 x64 + CPython 3.11.17（uv 管理）+ PyVista 0.49.3 + VTK 9.4.2 +
  numpy 2.4.6 + Pillow 13.0.0。4 张 1600×1200 PNG 全部产出，`output/verify.log` 9 项自查通过。
- **偏离 1｜OS_FAMILY**：模板默认 `linux`，本机是 Windows，所以 **Linux + xvfb 那条路径属于「推断」，
  未在本机实跑**。交付前请按路径 A 或 C 在目标 Linux 上再跑一次，把那份报告一起留档。
- **偏离 2｜不装 `pyvista[all]`**：extras 会带进 scipy / meshio / jupyter / imageio，与
  「读网格 → 离屏渲染 → 存图」无关，属于模板自己禁止的「无关大型依赖」。需要时看
  `env/requirements.txt` 末尾的可选件注释。
- **偏离 3｜`--allow-downgrade` 语义**：模板要求「降级必须记录」，同时禁止静默安装。所以本实现里
  这个开关只决定**是否给出降级建议**，任何 `pip install` 都由人执行——不存在脚本顺手把版本改掉的可能。

## 实测踩到的两个坑（都已写进代码）

1. **图内文字不能用中文，甚至不能用竖线**：VTK 内置字体缺 CJK 字形，实测
   `add_text("主视图（等轴测） · input.vtk")` 渲染出来只剩 `· input.vtk`；连 `|` 也会被吞。
   所以图内标题只用字母/数字/点/空格，中文名留在报告里。
2. **色表标题会和刻度数字重叠，且 `position_y` 在这条路径上不生效**：pyvista 0.49 实测
   `add_scalar_bar(title="HEIGHT")` 把标题画在刻度数字同一行、正好压住中间那个值，改 `position_y` 也不动。
   本模板因此**不给色表加标题**，标量名改写在图片上方的 ASCII 说明行里，信息不丢。

## 排查顺序

1. 看 `output/report.md` §9 哪一项没过；
2. §6 的决策表有没有 `action != none`——有就照它的命令做，别先改代码；
3. §8 日志末尾 40 行 + `output/logs/render.log` 全文；
4. 仍无解时跑 `python src/render_report.py --execution-mode dry-run`，先确认探测层本身是否健康。

> 本目录不含任何凭据；`env.json` 与报告只有版本号、路径、SHA256、主机名。
> `setup_env.sh` 从不写 `sudo` 以外的隐式操作，且默认连 `sudo` 都不执行。

## 行尾与换行符

本仓库 `core.autocrlf=true`，Windows 侧检出会把 `.sh` 转成 CRLF，而 CRLF 的 shebang 在
Linux 下直接报 `bad interpreter: /bin/bash^M`。因此本目录用 `.gitattributes` 把
`.sh/.py/.md/.txt/.json/.log` 钉成 LF，图片与网格文件标 `binary` 不参与转换。
若你的全局配置也是 `autocrlf=true`，请确认检出后 `file env/setup_env.sh` 不含 CRLF 再上服务器。

## 与后端的关系

这个目录**不是**后端依赖，也不需要装进镜像。后端 `SURFACE3D_ENGINE=pyvista` 走的是
`backend/app/plot_3d.py` 里自己的一小段离屏渲染代码（不 import 本目录的 `compat.py`，
避免跨目录路径依赖把 Docker 构建搞复杂）。本目录提供的是它的**选型证据**：
无头能力探测、兼容矩阵、降级决策与 12 章审计报告。接入口径见 `docs/PYVISTA_HEADLESS.md`。
