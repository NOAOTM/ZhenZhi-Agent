# 3D 曲面插值链：诊断、降级与自检口径

对应实现：`backend/app/plot_3d.py` 的 `_clean / _degeneracy / _interpolate / _holdout / _provenance`。
验收脚本：`tools/verify_surface3d.py` 的第 ④ 连。

## 1 为什么没有「cubic 不可用，已自动降级」这句话

`griddata(method="cubic")` 内部就是 `CloughTocher2DInterpolator`，它**没有**「失败就换 nearest」
这种行为。线上看到的现象是三种原因叠加的结果：

1. 数据几何退化（共线、重复点、尺度失衡）→ Qhull 抛 `QhullError`；
2. 网格比数据宽 → 凸包外必然 NaN（这是数学事实，不是失败）；
3. 封装代码写了 `except Exception: method="nearest"` 或 `if np.isnan(Z).any(): method="nearest"`
   → 把内区已经算好的光滑值整段丢掉，画出一张分片常值的台阶图。

第 3 条是本项目唯一能改的部分，也是那句话真正有害的原因：**它把「外推区无定义」和
「内区算不出」混成同一句话**，用户据此去加密采样，而真正的问题是采样点落在一条线上。

所以现在的口径是：

- 禁止 `except Exception: 换方法` 之后不留原始异常——每档失败原因写进
  `diagnostics.errors[method]`，`note` 里带上前 120 字符；
- 禁止整段替换——逐格保留链条里最好的那一段，各档实际格数写进 `method_bands`；
- `method_used` = **补出格数最多的内区方法**（眼睛看到的平滑度由它决定），
  取值永远在 `cubic/rbf/linear/nearest` 之内，只剩均值兜底时回落到用户请求的方法。

## 2 cubic 失败的四类成因与对应判据

| 成因 | 判据（`diagnostics`） | 处理 |
|---|---|---|
| 共线（二维退化成一维） | `svd_ratio ≤ 1e-10` | 直接 `SurfaceError` 拒绝，文案点名「共线」 |
| 接近共线但还能剖分 | `svd_ratio < 1e-6` → `near_collinear=true` | 照常画，但 `note` 写明「垂直方向主要由外推决定」 |
| 重复 (x,y) 多值 | `duplicate_merged` 计数 | 同坐标取均值合并（直接喂 Delaunay 会报 degenerate） |
| 坐标尺度失衡 | `scale_ratio`（两轴跨度比） | 归一化到 [0,1] 后再剖分；比值照样回写 |
| 凸包外无定义 | `exterior_cells` | 掩膜区分，交给 nearest 并计入 `extrapolated_cells` |
| 凸包内失败 | `interior_unfilled` | 单独一句话，只可能由内区残留空洞触发 |

共线判据用 SVD 最小奇异值/尺度，不用相关系数：相关系数只认「直线」，对**贴着直线但有一线
二维分量**的薄带完全不敏感，而 Qhull 正是在这种点集上出精度问题。

## 3 链条与每一档的边界

```
用户请求的方法 → rbf → linear → nearest →（仍填不上时）采样均值
```

`_chain_for()` 把用户选的方法排第一，其余按 `cubic → rbf → linear → nearest` 补位。
`SURFACE3D_METHOD` 只开放 `cubic/linear/nearest`：全局 RBF 的核宽度与 `smoothing` 需要人判断，
所以 rbf 只做服务端自动档，不对外承诺。

| 档 | 参数 | 边界 |
|---|---|---|
| cubic | `CloughTocher2DInterpolator(hull, zs, fill_value=np.nan, tol=1e-6, maxiter=400)` | 传的是**已经建好的 Triangulation 对象**，与凸包掩膜共用一次剖分 |
| rbf | `RBFInterpolator(pn, zs, kernel="thin_plate_spline", smoothing=1e-6, degree=1)` | 只用归一化坐标；**`take &= inside`**，凸包外一律不接管（薄板样条外推能甩出天文数字）；点数 > 1500 直接跳过（O(N³)） |
| linear | `griddata(..., method="linear")` | 内区无解时的主力 |
| nearest | `griddata(..., method="nearest")` | 只用于凸包外，`note` 明写「不可作科学解读」；用户主动选它时整张图都是它，不算降级 |

一次 `Delaunay(pn, qhull_options="Qbb Qc Qz")` 同时服务 cubic 与凸包掩膜。`griddata` 内部还会
再剖一次，但它不暴露三角形，回答不了「这格 NaN 是包外还是包内失败」——这就是必须自己剖分的原因。

## 4 留出自检与可复现记录

`_holdout()`：固定 `seed=20261207`，随机留 20% 点不参与插值，把其余点插到这些位置比误差，
回写 `rmse / mae / r2 / rmse_over_span / n_outside_hull`。落在训练点凸包外的测试点改用 nearest
取值，所以 `n_outside_hull` 必须一并回写，否则这个数会被当成纯插值误差读。

- 自检**只报数不判死**：跑不起来就只留一条 warning 并返回空字典，绝不因为自检失败而不给图；
- `method=nearest`、点数 <12、点数 >1500 三种情况下没有这个数字（零信息或没统计意义）；
- 误差按 z 量程归一（`rmse_over_span`），否则「RMSE=0.37」这句话没有任何解读依据。

`_provenance()` 把 numpy/scipy/matplotlib 版本、清洗规则、`qhull_options`、RBF 参数、种子
钉成一条记录随响应返回。换 scipy 版本会改 Qhull 的退化判定，事后没人记得当时是哪个版本就只能整批重跑。

## 5 与需求文档的两处刻意偏差

1. **拒绝 `make_non_degenerate(jitter=True)`**：给共线点加极小扰动可以把 Qhull 哄过去，
   但画出来的曲面在垂直方向上完全是扰动的产物。本项目的选择是拒绝并在报错文案里写明
   「这里不会给点加扰动来伪造二维结构」。
2. **不采用 percentile 的 `vmin/vmax`**：色标范围按百分位裁剪确实更能压住过冲极值，
   但两个引擎、三视图、下载件必须共用同一组色标读数，否则同一张图在不同入口颜色不同。
   过冲问题改由 `note` 提示（`used == "cubic"` 且点数 <30 时建议改用 linear 或补采样）。

## 6 中文字体与导出（第 ① 连覆盖的部分）

```python
plt.rcParams["axes.unicode_minus"] = False   # 默认 U+2212 负号在中文字体族里常常没有字形 → 方块，且日志不报错
plt.rcParams["pdf.fonttype"] = 42            # Type3 位图字形：放大发虚、文字抽不出来，投稿系统按位图打回
plt.rcParams["ps.fonttype"] = 42
```

`pdf.fonttype=42` 下中文字体走 `/Type0 + /FontFile2` 内嵌（实测 `/Type3=0`）。字体缓存不刷新时
删掉 matplotlib 的 `fontList` 缓存再重启容器，否则装了 `fonts-noto-cjk` 也扫不到。

## 7 排查表

| 现象 | 先看哪个字段 | 结论 |
|---|---|---|
| QH6154 / input is degenerate | `diagnostics.errors.delaunay`、`svd_ratio` | 共线或重复点，加扰动是掩盖不是修复 |
| cubic 出来大片 NaN | `interior_cells` vs `exterior_cells` | 包外是正常；包内才有问题 |
| 图突然变成台阶状 | `method_bands` 里 nearest 是否占多数 | 是内区无解，看 `errors` 哪档抛了什么 |
| 曲面边缘锯齿 | `interior_unfilled`、`filled` | 边缘靠外推撑出来的，不能当数据解读 |
| 局部过冲翘成鳍 | `note` 的点数提示、`holdout.rmse_over_span` | 三次样条在稀采样上的固有行为，换 linear 或补采样 |
| 中文/负号方块 | `status().cjk_font`、`axes.unicode_minus` | 见第 6 节 |
| PDF 打开变豆腐块/文字抽不出 | 导出件里 `/Type3` 与 `/FontFile2` 计数 | `pdf.fonttype` 没生效 |
| 保存出来是空白图 | 文件字节数 + 每格灰度 σ | 走 `tools/verify_surface3d.py` 第 ② 连 |
