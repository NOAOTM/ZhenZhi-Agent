"""字体闸门测试：这一模块的唯一职责是「别让用户拿到口口口的图」，所以判定必须按字形表来。

覆盖三条契约：
  1. `glyph_covers` 按码位逐个查，缺一个就回 False（族名对上了但只装到西文子集是最阴的失败）；
  2. `scan` 去重、按可用性排序，`usable` 只认字形表实测够用的那个；
  3. `main` 的退出码：扫不到 = 1 并给出清缓存命令，扫到但没字形 = 1，真能用 = 0。
本机字体装了什么不作数：全部用假 FT2Font / 假 ttflist，判据只来自代码。
"""
from __future__ import annotations

import pytest

from app import font_gate as fg


class _FakeFont:
    """只有码位表的假字体：出现在 have 里的字符有字形，其余回 0（= matplotlib 画方框）。"""

    def __init__(self, path: str) -> None:
        self.have = _BROKEN if "broken" in str(path) else _GOOD

    def get_char_index(self, code: int) -> int:
        return 1 if code in self.have else 0


_GOOD = {ord(c) for c in fg.GLYPH_SAMPLE}
_BROKEN = {ord(c) for c in fg.GLYPH_SAMPLE if ord(c) < 128}   # 有西文没汉字，最典型的假命中


def _ttflist(rows: list[tuple[str, str]]) -> list[object]:
    return [type("F", (), {"name": n, "fname": p})() for n, p in rows]


# ------------------------------------------------------------------- 候选表与探针口径

def test_sc_region_precedes_jp_and_tc() -> None:
    """思源 JP/TC 也含常用汉字，但简体字形细节只有 SC 对，所以 SC 必须排在前面。"""
    idx = {n: fg.CJK_CANDIDATES.index(n) for n in fg.CJK_CANDIDATES}
    assert idx["Noto Sans CJK SC"] < idx["Noto Sans CJK JP"] < idx["Noto Sans CJK TC"]
    assert idx["Noto Sans CJK SC"] < idx["Microsoft YaHei"]


def test_glyph_sample_covers_three_failure_modes() -> None:
    """样本必须一次探到汉字、ASCII 负号、数字：只测汉字会漏掉 U+2212 那种坑。"""
    assert any("一" <= ch <= "鿿" for ch in fg.GLYPH_SAMPLE)
    assert "-" in fg.GLYPH_SAMPLE and any(ch.isdigit() for ch in fg.GLYPH_SAMPLE)


def test_plot_3d_reuses_the_same_table(monkeypatch: pytest.MonkeyPatch) -> None:
    """两份字体清单必然漂移，plot_3d 只能引用本模块的对象本身，不能复制一份。"""
    from app import plot_3d
    assert plot_3d._CJK_CANDIDATES is fg.CJK_CANDIDATES
    assert plot_3d._GLYPH_SAMPLE == fg.GLYPH_SAMPLE


# ------------------------------------------------------------------------- glyph_covers

def test_glyph_covers_accepts_only_full_coverage(monkeypatch: pytest.MonkeyPatch) -> None:
    import matplotlib.ft2font as ft
    monkeypatch.setattr(ft, "FT2Font", _FakeFont)
    assert fg.glyph_covers("/fonts/noto-sc.ttf") is True
    assert fg.glyph_covers("/fonts/noto-broken.ttf") is False, "西文子集冒充中文字体必须判 False"


def test_glyph_covers_is_false_when_the_file_cannot_open(monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(path: str) -> None:
        raise OSError("bad font file")
    monkeypatch.setattr("matplotlib.ft2font.FT2Font", boom)
    assert fg.glyph_covers("/fonts/missing.ttf") is False


# ------------------------------------------------------------------------ scan / usable

def test_scan_dedupes_by_file_and_puts_usable_first(monkeypatch: pytest.MonkeyPatch) -> None:
    from matplotlib import font_manager
    monkeypatch.setattr(font_manager.fontManager, "ttflist", _ttflist([
        ("Noto Sans CJK JP", "/f/jp-broken.ttf"),
        ("Noto Sans CJK SC", "/f/sc.ttf"),
        ("Noto Sans CJK SC", "/f/sc.ttf"),         # 同一文件被扫到两次，只该留一条
        ("Noto Sans CJK SC", "/f/sc-old.ttf"),     # 同族不同文件仍是两个候选
        ("DejaVu Sans", "/f/dejavu.ttf"),          # 不在候选表，不该出现
    ]))
    import matplotlib.ft2font as ft
    monkeypatch.setattr(ft, "FT2Font", _FakeFont)

    rows = fg.scan()
    assert [r[1] for r in rows] == ["/f/sc.ttf", "/f/sc-old.ttf", "/f/jp-broken.ttf"]
    assert [r[2] for r in rows] == [True, True, False], "够用的排前面，这是 usable 取第一个的前提"
    assert len({r[1] for r in rows}) == 3, "重复文件不能算两个候选"


def test_scan_is_empty_when_matplotlib_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    """没装 matplotlib 时不能抛 ImportError 把 /health 带崩，如实回空表即可。"""
    import builtins
    real = builtins.__import__

    def fake(name: str, *a: object, **kw: object) -> object:
        if name.startswith("matplotlib"):
            raise ImportError("no matplotlib")
        return real(name, *a, **kw)
    monkeypatch.setattr(builtins, "__import__", fake)
    assert fg.scan() == []


def test_usable_picks_the_first_font_with_real_glyphs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(fg, "scan", lambda: [("Noto Sans CJK SC", "/f/sc.ttf", False)])
    assert fg.usable() == ("", "")
    monkeypatch.setattr(fg, "scan",
                        lambda: [("A", "/f/a.ttf", False), ("Noto Sans SC", "/f/b.ttf", True)])
    assert fg.usable() == ("Noto Sans SC", "/f/b.ttf")


# ------------------------------------------------------------------------------ main

def test_main_blames_stale_cache_when_nothing_is_found(monkeypatch: pytest.MonkeyPatch,
                                                       capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(fg, "scan", lambda: [])
    assert fg.main([]) == 1
    out = capsys.readouterr().out
    assert "fontList" in out or "缓存陈旧" in out
    assert "get_cachedir" in out, "要把清缓存的命令直接打在屏幕上，运维不用再去翻文档"


def test_main_fails_when_family_matches_but_glyphs_do_not(monkeypatch: pytest.MonkeyPatch,
                                                          capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(fg, "scan", lambda: [("Noto Sans CJK SC", "/f/sc.ttf", False)])
    monkeypatch.setattr(fg, "usable", lambda: ("", ""))
    assert fg.main([]) == 1
    assert "口口口" in capsys.readouterr().out


def test_main_passes_when_a_usable_font_exists(monkeypatch: pytest.MonkeyPatch,
                                               capsys: pytest.CaptureFixture[str]) -> None:
    monkeypatch.setattr(fg, "scan", lambda: [("Noto Sans CJK SC", "/f/sc.ttf", True)])
    monkeypatch.setattr(fg, "usable", lambda: ("Noto Sans CJK SC", "/f/sc.ttf"))
    assert fg.main([]) == 0
    assert "全部有字形" in capsys.readouterr().out
