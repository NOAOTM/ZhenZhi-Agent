"""中文字体闸门：构建期与运行期回答同一个问题——matplotlib 到底画不画得出汉字。

装完 fonts-noto-cjk 不等于图里会有中文。两种失败在日志里都是零异常：

1. matplotlib 把字体列表缓存在 `~/.cache/matplotlib/fontList*.json`。缓存早于装字体生成
   （先 import 过一次再 apt-get install，或本机装过新字体）就永远扫不到，fc-list 却有输出；
2. 族名解析落到 DejaVu Sans——它的 cmap 里根本没有汉字，`get_char_index` 回 0，
   于是标题与轴标签整片变口口口，图片尺寸、色标、坐标轴全都正常。

所以判定必须按**字形表**做，不能按 fc-list 有没有输出做。

本模块只依赖 matplotlib，绝不 import app 里的任何东西：docker build 要在环境变量还没就绪
的阶段跑起来（`python -m app.font_gate`），运行时 plot_3d 也复用这里的候选表与探针，
避免出现两份会各自漂移的字体清单。
"""
from __future__ import annotations

import logging
import sys
from typing import Any

logger = logging.getLogger("keyan.font_gate")

# SC 排在 JP/TC 前面：思源 CJK 三个 region 版本都含常用汉字，但简体的字形细节（「骨」「直」）
# 只有 SC 对；JP 留作后备，因为有些镜像只装了 fonts-noto-cjk 的 JP 子集，有字总比方块强。
CJK_CANDIDATES: tuple[str, ...] = (
    "Noto Sans CJK SC", "Noto Sans SC", "Source Han Sans SC",
    "Noto Sans CJK JP", "Noto Sans CJK TC",
    "WenQuanYi Zen Hei", "WenQuanYi Micro Hei", "Microsoft YaHei",
    "SimHei", "PingFang SC",
)

# 汉字 + ASCII 负号 + 数字的混排样本：豆腐块最常露馅的三类字形一次探完。
# 负号单列是因为 matplotlib 默认用 U+2212 画负号，很多中文字体族里恰好缺这一个码位。
GLYPH_SAMPLE: str = "温度-0.5"


def glyph_covers(path: Any, sample: str = GLYPH_SAMPLE) -> bool:
    """按字形表判定这个字体文件能不能真画出 sample 里的每个字符（打不开就回 False）。"""
    try:
        from matplotlib.ft2font import FT2Font
        font = FT2Font(str(path))
    except Exception as exc:
        logger.warning("字形覆盖探测打不开字体文件 %s：%s: %s", path, type(exc).__name__, exc)
        return False
    try:
        return all(int(font.get_char_index(ord(ch))) != 0 for ch in sample)
    except Exception as exc:
        logger.warning("字形覆盖探测失败（按不可用处理）：%s: %s", type(exc).__name__, exc)
        return False


def scan() -> list[tuple[str, str, bool]]:
    """列出系统里被 matplotlib 扫到的候选中文字体：[(族名, 文件, 字形表是否够用)]。"""
    try:
        from matplotlib import font_manager
    except Exception as exc:
        logger.error("matplotlib 不可用，无法扫描字体：%s: %s", type(exc).__name__, exc)
        return []
    want = {c.lower() for c in CJK_CANDIDATES}
    out: list[tuple[str, str, bool]] = []
    seen: set[str] = set()
    for f in font_manager.fontManager.ttflist:
        if str(f.name).strip().lower() not in want or str(f.fname) in seen:
            continue
        seen.add(str(f.fname))
        out.append((str(f.name), str(f.fname), glyph_covers(f.fname)))
    out.sort(key=lambda r: (not r[2], CJK_CANDIDATES.index(r[0])))
    return out


def usable() -> tuple[str, str]:
    """返回第一个「族名在候选表里且字形表实测够用」的字体，没有就回 ("", "")。"""
    for name, path, ok in scan():
        if ok:
            return name, path
    return "", ""


def main(argv: list[str] | None = None) -> int:
    """诊断入口：`python -m app.font_gate`，非零退出 = 图里的中文一定会变方块。"""
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    import matplotlib

    hits = scan()
    print(f"matplotlib {matplotlib.__version__} 字体缓存: "
          f"{matplotlib.get_cachedir()}")
    print(f"候选中文字体命中 {len(hits)} 个（按可用性排序）：")
    for name, path, ok in hits[:12]:
        print(f"  {'OK ' if ok else 'NO '} {name:<20} {path}")
    if not hits:
        print("  一个都没扫到。若 apt 已装 fonts-noto-cjk，就是缓存陈旧：")
        print("  rm -rf $(python -c 'import matplotlib;print(matplotlib.get_cachedir())')")
        return 1
    name, path = usable()
    if not name:
        print("族名对上了但字形表里没有汉字（多半只装到了西文子集），图里会是口口口。")
        return 1
    print(f"可用中文字体：{name} <- {path}，样本 {GLYPH_SAMPLE!r} 全部有字形")
    return 0


if __name__ == "__main__":
    sys.exit(main())
