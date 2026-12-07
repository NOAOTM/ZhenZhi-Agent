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
# Debian 系后端镜像
apt-get install -y libgl1 fonts-noto-cjk
pip install "pyvista>=0.45,<0.50"
```

`pyvista` **没有**进 `backend/requirements.txt`：默认路径不需要它，装上会让镜像大 300MB 以上，
而它带来的收益只有「稠密曲面更快 + 真 3D 光照」。需要的人在自定义镜像里加装，然后改 `.env` 即可，
不改代码也不用回滚——缺库时后端照常启动。

## 4 实测口径（2026-12-07）

| 结论 | 强度 | 依据 |
|---|---|---|
| pyvista 0.49.3 + VTK 9.7.2 在 Windows 桌面离屏出图可用 | **已验证** | `plot_3d.generate_smooth_3d_surface_pyvista()` 真跑，1200×900 / 214KB，非白像素 19% |
| 生产入口 `render_surface()` 走 pyvista 成功 | **已验证** | 同一脚本 `engine_used=pyvista`、`elapsed_seconds=0.26`、产物 196KB |
| 两引擎数值一致（method/grid/points/extrapolated 全等） | **已验证** | 同一份 396 点数据双跑对比 |
| 图内中文靠 `add_text(font_file=<ttf 路径>)` | **已验证** | `msyh.ttc` 实测渲染出「配合比-养护温度-抗压强度」 |
| Linux + `xvfb-run` + libgl1 路径 | **推断** | 只在工具包侧给过命令，后端镜像未实测 |
| Noto CJK 的 `.ttc/.otf` 在 VTK 里出字 | **推断** | 只验过 Windows 的 msyh.ttc |

### 4.1 真 VTK 才暴露的四个坑（假模块测不出来）

1. `plotter.render_window` 在 0.49 是**属性**不是方法。当方法调 → `TypeError` → 探测失败 →
   pyvista 引擎永远静默回落，看起来「配了但没生效」。现在两种形态都接（`_pv_render_window`）。
2. `Plotter.add_bounds_axes()` **不存在**（那是更新版本的 API），0.49 用 `show_bounds(...)`。
3. `show_bounds(xtitle="水胶比")` 不报错，但汉字**整段消失**——VTK 轴标题只认 arial/courier/times。
   所以轴标题一律 ASCII，中文轴名写进顶部 `add_text` 行（那里有 `font_file` 通道）。
4. `global_theme.font.family = "Microsoft YaHei"` 直接 `ValueError`。同理不要试图用族名设中文字体。

另外两条来自工具包的实测结论继续有效：色表不加标题（0.49 会把标题压进刻度数字），
`add_scalar_bar` 用 `position_x/position_y` 而不是 `position=`；轴用 `location="outer"`，
否则刻度数字压在曲面上不可读。

## 5 怎么验收

```bash
# 1) 看引擎到底生效了没
curl -s localhost:8100/health | python -m json.tool | grep -A 14 '"surface3d"'

# 2) 跑一次真渲染（前端「3D 曲面图」页，或同步接口）
curl -s localhost:8100/api/generate-3d-surface -H 'Content-Type: application/json' \
  -d '{"x":[0,1,2,3,0,1,2,3,0,1,2,3],"y":[0,0,0,0,1,1,1,1,2,2,2,2],
       "z":[0,1,4,9,1,2,5,10,4,5,8,13],"grid_resolution":40}' | python -m json.tool

# 3) 断言口径：note 里出现「已改用 matplotlib」就说明本次不是 pyvista 画的
```

图里必须能核实的事：中文标题在顶部文字行、轴刻度在包围盒外侧、色表在右侧竖排、
没有方块或空白占位。`note` 为空表示没有任何降级发生。

## 6 测试

```bash
python -m pytest tests/unit/test_plot_3d_engine.py -q     # 8 例，本机无 pyvista 也全过
```

用例用假 pyvista 模块覆盖：离屏参数、Plotter 必关、窗口探测失败、空 PNG 回落、
数据错误**不许**被包装成引擎回落。真实 VTK 的行为由上面第 4 节的脚本实测，不靠假模块背书。

复现第 4 节的真实环境（本机默认 Python 3.14 没有 VTK 轮子，必须用 3.11）：

```bash
uv venv --python 3.11 /tmp/pv-int
uv pip install --python /tmp/pv-int/Scripts/python.exe \
  fastapi pydantic pydantic-settings scipy matplotlib "pyvista>=0.45,<0.50" pytest pytest-asyncio
# 在这个环境里跑同一份单测：8 例全过，且 import pyvista 走的是真 VTK 9.7.2
/tmp/pv-int/Scripts/python.exe -m pytest tests/unit/test_plot_3d_engine.py -q
```
