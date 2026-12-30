"""`DATEDIFF` is laid out whatever its unit, and compared as written (#536)."""
import pytest

from sqlalign.equality import ast_equal
from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, preset_style

UNITS = [
    "s", "ss", "second", "mi", "n", "minute", "hh", "hour", "d", "dd", "day", "dy", "y", "wk",
    "ww", "week", "dw", "w", "m", "mm", "month", "q", "qq", "quarter", "yy", "yyyy", "year",
    "ms", "mcs", "ns"]


@pytest.mark.parametrize("name", ["datediff", "DateDiff_Big"])
@pytest.mark.parametrize("unit", UNITS)
def test_every_unit_is_laid_out(name, unit):
    sql = f"select {name}({unit}, @a, b.Col) from b;"
    for preset in PRESETS:
        result = format_sql(sql, "tsql", preset_style(preset))
        assert not result.declines, (preset, result.warnings)
        assert "".join(result.text.lower().split()) == "".join(sql.lower().split())
        assert "@a, b.Col)" in result.text


@pytest.mark.parametrize("one, other", [
    ("datediff(s, x, y)", "datediff(ms, x, y)"), ("datediff(s, x, y)", "datediff(s, y, x)"),
    ("datediff(s, x, y)", "datediff_big(s, x, y)"),
    ("datediff(s, cast(x as datetime2), y)", "datediff(s, x, y)")])
def test_a_different_call_is_not_equal(one, other):
    assert not ast_equal(f"select {one} from t", f"select {other} from t", "tsql")
    assert ast_equal(f"select {one} from t", f"select {one} from t", "tsql")


def test_the_unit_may_change_case():
    assert ast_equal("select datediff(s, x, y)", "select DATEDIFF(S, x, y)", "tsql")
