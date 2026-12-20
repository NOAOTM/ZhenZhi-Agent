import sys
sys.path.insert(0, "backend")
from app.chart_data import formula_surface_rows, numeric_columns
from app.chart_render import column_stats, render_formula, render_series


def test_surface_rows():
    rows = formula_surface_rows("sin(x)*cos(y)", points=10)
    assert len(rows) == 100
    assert all("z" in r for r in rows)


def test_numeric_columns():
    rows = [{"a": "1", "b": "x"}, {"a": "2", "b": "y"}, {"a": "3", "b": "z"}]
    assert numeric_columns(rows) == ["a"]


def test_column_stats():
    s = column_stats([1.0, 2.0, 3.0])
    assert s["n"] == 3 and s["mean"] == 2.0 and s["max"] == 3.0


def test_render_pngs():
    assert render_series([1, 2, 3], [("y", [1.0, 4.0, 9.0])])[:4] == b"\x89PNG"
    assert render_formula("sin(x)")[:4] == b"\x89PNG"
    assert render_formula("x**2+y**2")[:4] == b"\x89PNG"
