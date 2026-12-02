"""A table's own alias before a PIVOT is not moved after it (#183)."""
import pytest

from sqlalign import formatter
from sqlalign.casing import render_style
from sqlalign.style import HOUSE


def _format(sql, dialect):
    with render_style(HOUSE):
        return formatter._format_all(sql, dialect, HOUSE)


@pytest.mark.parametrize("dialect", ["snowflake", "databricks"])
def test_table_alias_with_pivot_declines_cleanly(dialect):
    sql = "SELECT * FROM u AS u PIVOT(SUM(u.f) FOR h IN ('x', 'y'));\n"
    r = _format(sql, dialect)
    assert r.text == sql
    assert [(d.kind, d.reason) for d in r.declines] == [("unsupported", "table alias with PIVOT")]


@pytest.mark.parametrize("dialect", ["snowflake", "databricks"])
def test_a_pivots_own_alias_still_lays_out(dialect):
    r = _format("SELECT * FROM u PIVOT(SUM(f) FOR h IN ('x', 'y')) AS p;\n", dialect)
    assert r.outcomes == ("formatted",)


@pytest.mark.parametrize(("dialect", "sql"), [
    ("postgres", "SELECT a FROM t AS x TABLESAMPLE SYSTEM (10);\n"),
    ("snowflake", "SELECT a FROM t AS x SAMPLE (10);\n"),
    ("tsql", "SELECT a FROM t AS x TABLESAMPLE (10 PERCENT);\n"),
])
def test_alias_before_tablesample_declines_cleanly(dialect, sql):
    """The alias would be put after the sample: a clean decline, not a safety
    decline that blames the renderer."""
    r = _format(sql, dialect)
    assert r.text == sql
    assert [(d.kind, d.reason) for d in r.declines] == [
        ("unsupported", "table alias before TABLESAMPLE")]


def test_databricks_alias_after_tablesample_still_lays_out():
    r = _format("SELECT a FROM test TABLESAMPLE (10 PERCENT) AS x;\n", "databricks")
    assert r.outcomes == ("formatted",)
