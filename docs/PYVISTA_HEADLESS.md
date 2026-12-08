# PyVista 无头渲染接入说明（模块十二的第二引擎）

本文只讲**后端生产链路**怎么用这套东西。选型证据、兼容矩阵、降级决策树和 12 章审计报告
都在工具包里：`tools/pyvista-headless/`（报告 `output/report.md`，环境快照 `output/env.json`）。

## 1 两者的分工

| 位置 | 作用 | 会不会被容器装进镜像 |
|---|---|---|
| `tools/pyvista-headless/` | 无头渲染的**证据**：能不能离屏出图、版本怎么配、失败怎么判 | 否，交付物是源码 + 报告 |
| `backend/app/plot_3d.py` | **生产**：离散点 → 插值 → 3D 曲面 PNG | 是，但 pyvista 默认不装 |

一句话：工具包回答「PyVista 在无头上到底行不行」，后端只负责「行就画，不行就换画法并且说实话」。

## 2 开关与生效判定

```bash
SURFACE3D_ENGINE=matplotlib   # 默认，唯一保底路径
SURFACE3D_ENGINE=pyvista      # VTK 离屏，稠密曲面更快、立体感更强
```

两个引擎共用同一条数值链路（`_prepare_surface`：清洗 → 去重 → griddata 降级链），
**只换画法，不换数值**。这条是硬约束：同一个 CSV 在两个引擎下必须给出同样的
`method_used / grid_shape / points_used / extrapolated_cells`，否则用户无法判断哪张代表数据。

| 场景 | `engine`（请求） | `engine_effective`（生效） | `engine_note` |
|---|---|---|---|
| 默认配置 | `matplotlib` | `matplotlib` | 空 |
| 配了 pyvista 且镜像里有库有 libgl | `pyvista` | `pyvista` | 空 |
| 配了 pyvista 但 `import pyvista` 失败 | `pyvista` | `matplotlib` | 点名导入错误 |
| 库装了但 VTK 建不出离屏窗口（缺 libgl1） | `pyvista` | `pyvista` | 空——**渲染时才暴露**，每张图的 `note` 里写明回落原因 |
| 取值写错（如 `paraview`） | 原值 | `matplotlib` | 「不是合法取值」；`validate_contract()` 启动即报错 |

第 4 行是刻意留到渲染时的：探测要建一次渲染窗口（几百毫秒），不该挂在每次 `/health` 上，
所以 `pyvista_window_ok` 只在真正启用 pyvista 时探测一次并缓存，没启用时是 `null`（未探测，不是 false）。

## 3 镜像里要装什么

```bash
# Debian 系后端镜像（backend/Dockerfile 已经装了前四项，pyvista 需要自己加）
apt-get install -y libgl1 libglib2.0-0 libxrender1 libxext6 fonts-noto-cjk fontconfig
pip install "pyvista>=0.45,<0.50"
```

`pyvista` **没有**进 `backend/requirements.txt`：默认路径不需要它，装上会让镜像大 300MB 以上，
而它带来的收益只有「稠密曲面更快 + 真 3D 光照」。需要的人在自定义镜像里加装，然后改 `.env` 即可，
不改代码也不用回滚——缺库时后端照常启动。

字体这一层不是「装了就行」：`fc-cache` 不刷新的话，matplotlib 与 VTK 都扫不到新字体，
表现是**图照样出、中文全是豆腐块**，日志里一个异常都没有。所以 `backend/Dockerfile` 里放了构建期硬闸门：

```dockerfile
RUN fc-cache -f && fc-list :lang=zh | tee /tmp/zh-fonts.log \
    && test -s /tmp/zh-fonts.log || { echo "BUILD FAILED: 镜像里没有任何中文字体"; exit 1; }
```

判据是「fontconfig 认得出中文语言」而不是「某个 .ttf 存在」，所以换字体族（思源/文泉驿）不用改 Dockerfile。

## 4 实测口径（2026-12-07）

| 结论 | 强度 | 依据 |
|---|---|---|
| pyvista 0.49.3 + VTK 9.7.2 在 Windows 桌面离屏出图可用 | **已验证** | `plot_3d.generate_smooth_3d_surface_pyvista()` 真跑，1200×900 / 214KB，非白像素 19% |
| 生产入口 `render_surface()` 走 pyvista 成功 | **已验证** | 同一脚本 `engine_used=pyvista`、`elapsed_seconds=0.26`、产物 196KB |
| 两引擎数值一致（method/grid/points/extrapolated 全等） | **已验证** | 同一份 396 点数据双跑对比 |
| 图内中文靠 `add_text(font_file=<ttf 路径>)` | **已验证** | `msyh.ttc` 实测渲染出「温度-浓度响应面」等标题与轴名 |
| 三视图 `shape=(1,3)` 三格都真出图且各自可读 | **已验证** | `tools/verify_surface3d.py`：每格灰度 σ=34~57、唯一色 5226~8783，纯色/平色块直接判失败 |
| `StructuredGrid` 顶点展平是 **Fortran 序**，标量必须同序写入 | **已验证** | 3×5 非方阵实测：`points[:,2]` 与 `Zg.ravel(order="F")` 全等、与 C 序不等 |
| `extract_surface().triangulate()` 后标量仍跟着顶点走 | **已验证** | 用与 z 无关的场 `2x-3y` 检验，逐点重算全等；四边形 8 面 → 三角 16 面 |
| pyvista 的 SVG/PDF 里**曲面本体是栅格** | **已验证** | `save_graphic` 产物只有 12~34 个 `<path>` + 1 个 `<image>`；matplotlib 同场景是 3735 个 `<path>` + 0 个 `<image>` |
| Linux + `xvfb-run` + libgl1 路径 | **推断** | 只在工具包侧给过命令，后端镜像未实测 |
| Noto CJK 的 `.ttc/.otf` 在 VTK 里出字 | **推断** | 只验过 Windows 的 msyh.ttc |

### 4.1 「方块图」的三个成因与对应处置

用户截图里的方块感不是单一原因，逐条对应到代码：

| 成因 | 现象 | 处置 |
|---|---|---|
| A 没开平滑着色 | 每个四边形面片一个平色，像塑料模具 | `smooth_shading=True` + `lighting=True` + `show_edges=False`，并且先 `triangulate()`（平滑法线落在四边形上会自相交） |
| B 离散色阶 | 曲面被切成几层色带，边界像台阶 | `n_colors=256`（下限 64），连续 cmap |
| C 网格过稀 | 本来就只有一二十个面片 | `grid_resolution` 默认 120，前端可调到 160 |
| D 网格过**密** | 每格像素小于一个色阶，看着还是块 | 三视图的第 ③ 格（线框）专门用来看网格疏密 |

**刻意没有采纳**的一条：`mesh.smooth(n_iter=…)` 几何平滑。它会真的挪动顶点坐标，
画出来的曲面不再是数据插值出来的那个 z——图更好看，但数值是假的。科研图不许这样，
只允许 `smooth_shading`（纯法线插值，不改任何 z 值）。

另一条真缺陷（修复报告没提，是本轮取证发现的）：`mesh["Z"] = Zg.ravel()` 是 C 序，
而 `pv.StructuredGrid(Xg, Yg, Zg)` 的顶点是 F 序，两者在方阵网格上互为**对角镜像**。
形状照样对、颜色却配到了别的 (x,y) 上，肉眼完全看不出来。现在由 `_pv_smooth_surface()`
先比对顶点 z 再决定展平顺序，比不出来就抛 `_EngineError` 回落 matplotlib——
宁可换引擎，也不出一张配色错位的图。

### 4.2 真 VTK 才暴露的坑（假模块测不出来）

1. `plotter.render_window` 在 0.49 是**属性**不是方法。当方法调 → `TypeError` → 探测失败 →
   pyvista 引擎永远静默回落，看起来「配了但没生效」。现在两种形态都接（`_pv_render_window`）。
2. `Plotter.add_bounds_axes()` **不存在**（那是更新版本的 API），0.49 用 `show_bounds(...)`。
3. `show_bounds(xtitle="水胶比")` 不报错，但汉字**整段消失**——VTK 轴标题只认 arial/courier/times。
   所以轴标题一律 ASCII，中文轴名写进顶部 `add_text` 行（那里有 `font_file` 通道）。
4. `global_theme.font.family = "Microsoft YaHei"` 直接 `ValueError`。同理不要试图用族名设中文字体。
   （修复报告 §4.4 写的 `pv.global_theme.font.family = "wenquanyi zen hei"` 在本项目**不可用**，
   已按实测改成 `add_text(font_file=…)`。）
5. `show_bounds` 的 **z 刻度数字竖排贴在 z 轴上，首尾相接糊成一串**（`fmt="%.3g"` 时最明显），
   截图里读作「-0.968 50 8047 81 0.873」。处置：`show_zlabels=False`，量程交给右侧竖色条。
6. `show_bounds(use_2d=True)` 的标签按**整窗**坐标摆放，三视图里会跑到隔壁格子上（实测在 ②③
   交界处留下一个孤零零的「0」）。正交俯视格只能用 3D 包围盒 + `show_zaxis=False`。
7. 一个 `Plotter` 只有**一块共享的色条对象**：`add_scalar_bar()` 在第二个 subplot 里再调一次，
   只是把第一个 renderer 那条搬走，②③ 两格都是空的。必须 `unique_bar=True`。
8. `save_graphic()` 导出的 SVG/PDF 里，**曲面本体是栅格**（VTK 导出器把场景位图化，只有坐标轴、
   色条这类 2D 演员是矢量）。要真矢量（投稿、可编辑）就用 matplotlib 引擎，别用 pyvista。
9. `mesh.extract_surface()` 在 0.49 会打一条 `PyVistaFutureWarning`（`algorithm` 默认值将改变）。
   一次性、按位置去重，不影响出图；本项目钉在 `>=0.45,<0.50`，该默认值在本区间内语义不变，
   所以不显式传 `algorithm=`——传了反而会让 0.45 之前的版本 `TypeError` 静默降级成 matplotlib。

另外两条来自工具包的实测结论继续有效：色表不加标题（0.49 会把标题压进刻度数字），
`add_scalar_bar` 用 `position_x/position_y` 而不是 `position=`；轴用 `location="outer"`，
否则刻度数字压在曲面上不可读。

## 5 组图（三视图）与矢量导出

两个引擎共用同一组参数，`views="single"|"triptych"|"gallery"`、`exports=("svg","pdf")`：

| 格 | matplotlib | pyvista |
|---|---|---|
| ① | `plot_surface(antialiased, shade, edgecolor="none")` | `add_mesh(smooth_shading=True, lighting=True, show_edges=False)` |
| ② | `contourf + contour`，外推格用 `masked_array` 剔掉 | `contour()` → `project_points_to_plane(normal=(0,0,1))` → 压到底面 + 半透明曲面 |
| ③ | `plot_wireframe(rstride≈grid/30)` | `add_mesh(style="wireframe")` |

`triptych` 把三格拼成一张图；`gallery`（接口默认）用同一份插值结果出**三张独立 PNG**，
文件名是 `{主图 stem}` / `{stem}-2-contour.png` / `{stem}-3-wireframe.png`，各自进图片历史、各自可下载。
pyvista 侧的组图是**三次独立全幅 Plotter**（VTK 没法只截某个 subplot），每格画完立刻 `close()` 再开下一个，
所以峰值显存与单视图同级；②③ 各自新建色条（`unique_bar`），三张图的标量完全相同。
任一兄弟文件没落盘就整次判失败并 `_drop_outputs` 清干净，宁可让用户重试也不发半套产物。

矢量件走 `GET /api/surface3d/exports/{name}`（`FileResponse` + `Content-Disposition: attachment`），
后缀白名单只放 `.svg/.pdf`，路径必须落在 images 目录内。导出失败**只记 `export_errors`**，
不把已经画好的 PNG 判成失败——这一点和插值降级一样，是「能给的先给足，实话写在说明里」。
组图模式的矢量件只覆盖第 1 张（平滑曲面），`note` 里会写明，另两张没有下载入口引用它们。

三视图/组图的耗时约为单视图的 2~3 倍（CPU 软渲染实测）。

## 6 怎么验收（四连验证）

上面第 4 节那些「肉眼看不出来的错」不能靠人眼验收，所以口径写成了脚本：

```bash
python tools/verify_surface3d.py --engine both --keep      # 本机有 pyvista 的环境
# 容器里：docker exec <后端容器> python /srv/tools/verify_surface3d.py --engine both
```

它逐条回答四个问题，任何一条不满足就退出码 1 并打印实测值（不猜）：

| 连 | 检查 | 失败长什么样 |
|---|---|---|
| ① 字体 | `fc-list :lang=zh` 非空 + `_pv_text_font()` 能给出真实存在的 .ttf/.ttc 路径 | 豆腐块图，日志零异常 |
| ② 结构 | 三视图返回 `panels=3`，按横向三等分切开后**每格**灰度 σ≥3、唯一色≥24 | 空白格、纯色块、分层色带 |
| ③ 落盘 | PNG/SVG/PDF 都在、字节数达标、魔数对（`%PDF`/`<svg`）、下载地址前缀对，并打印 `<path>` 与 `<image>` 数量 | 按钮点了 404，或「矢量」其实是截图包装 |
| ④ 插值 | 共线必须被拒且文案点名「不会加扰动」、重复点与非有限值的清洗计数对得上、`interior+exterior==grid_cells` 且 `sum(method_bands)==grid_cells`、固定种子的留出自检落在合理区间、PDF 里 `/Type3` 必须为 0 | 把正常外推说成数据质量差、格子分账不平、自检每次变数、PDF 换台机器就掉字 |

④ 还顺带比对两引擎的**数值段全等**（`method_used/grid_shape/points_used/method_bands/
diagnostics/holdout`）——引擎只换画法，一换数值就说明有人把插值抄了两份。

脚本只调 `generate_smooth_3d_surface*()`，不碰数据库也不发 HTTP 请求，因此在任何装了
numpy/scipy/matplotlib 的环境里都能跑；`--engine pyvista` 时才要求 VTK。

人工核对仍然保留三条：

```bash
# 1) 看引擎到底生效了没
curl -s localhost:8100/health | python -m json.tool | grep -A 14 '"surface3d"'

# 2) 跑一次真渲染（前端「3D 曲面图」页，或同步接口）
curl -s localhost:8100/api/generate-3d-surface -H 'Content-Type: application/json' \
  -d '{"x":[0,1,2,3,0,1,2,3,0,1,2,3],"y":[0,0,0,0,1,1,1,1,2,2,2,2],
       "z":[0,1,4,9,1,2,5,10,4,5,8,13],"grid_resolution":40,"views":"gallery",
       "exports":["svg"]}' | python -m json.tool

# 3) 断言口径：note 里出现「已改用 matplotlib」就说明本次不是 pyvista 画的
```

图里必须能核实的事：中文标题在顶部文字行、轴刻度在包围盒外侧、色表在右侧竖排、
没有方块或空白占位、z 轴上没有糊成一串的竖排数字。`note` 为空表示没有任何降级发生。

## 7 测试

```bash
python -m pytest tests/unit/test_plot_3d_engine.py -q     # 38 例，本机无 pyvista 也全过
```

用例用假 pyvista 模块覆盖：离屏参数、Plotter 必关、窗口探测失败、空 PNG 回落、
数据错误**不许**被包装成引擎回落，以及三视图的 `shape=(1,3)`/`subplot` 一一对应、
`smooth_shading`+`show_edges=False`+`n_colors≥64`、`show_zlabels=False`、
`unique_bar=True`、F 序标量写入。插值链那边覆盖共线拒绝（**不许**用扰动伪造二维结构）、
重复点/非有限值清洗计数、凸包内外分账闭合、RBF 只在凸包内接管、RBF 关闭与超限跳过、
无洞数据不许甩锅给采样、留出自检固定种子、`provenance` 版本快照、响应体 JSON 安全。
假模块的每个方法签名都按 0.49.3 的真实 API 对齐过，
但**真实 VTK 的行为由第 6 节的脚本实测，不靠假模块背书**。

复现第 4 节的真实环境（本机默认 Python 3.14 没有 VTK 轮子，必须用 3.11）：

```bash
uv venv --python 3.11 /tmp/pv-int
uv pip install --python /tmp/pv-int/Scripts/python.exe \
  fastapi pydantic pydantic-settings scipy matplotlib "pyvista>=0.45,<0.50" pytest pytest-asyncio
# 在这个环境里跑第 6 节的四连验证：`matplotlib vs pyvista 数值段全等` 必须 True。
# 注意 pydantic 版本不要钉死：pinned 2.10.4 在 3.14 上没有 pydantic-core 轮子，构建会失败。
/tmp/pv-int/Scripts/python.exe tools/verify_surface3d.py --engine both   # 四连验证
```
