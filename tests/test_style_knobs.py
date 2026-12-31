"""Scope knobs on `Style`, and the spellings that are no knob at all.

sqlglot's parser DESTROYS `<>`/`!=` and DECIMAL/NUMERIC (both collapse to one AST node),
so sqlalign stamps what was written and prints it back. Until 1.8 `neq_style` and
`decimal_style` chose a spelling for the whole codebase; both were removed (#333)
because sqlalign never changes which words are written. Cast form, GROUP BY references
and alias presence were never configurable.

`format_dollar_bodies` is a SCOPE switch (whether to touch a region), not a style
choice.
"""
import pytest
from conftest import DIALECTS, SAMPLES, load_pair

from sqlalign.formatter import ast_equal, format_sql
from sqlalign.style import HOUSE, Style

# ---- not-equal and DECIMAL print as written ----------------------------------

@pytest.mark.parametrize("written", ["<>", "!="])
def test_neq_prints_as_written(written):
    out = format_sql(f"select a from t where x {written} 1;", "postgres").text
    assert out == f"SELECT a\nFROM t\nWHERE x {written} 1;"


def test_neq_outside_laid_out_clauses_prints_as_written():
    """render_expr's path (a select-list expression) and conditions.py's laid-out WHERE
    path both print what was written."""
    out = format_sql("select (a <> b) as differs from t where c != 1;", "postgres").text
    assert "(a <> b)" in out and "c != 1" in out


def test_neq_is_semantics_preserving():
    sql = "select a from t where x <> 1;"
    assert ast_equal(sql, format_sql(sql, "postgres", HOUSE).text, "postgres")


@pytest.mark.parametrize("spelling", ["decimal", "numeric"])
def test_decimal_keeps_the_authors_spelling(spelling):
    out = format_sql(f"select cast(x as {spelling}) from t;", "postgres").text
    assert f"CAST(x AS {spelling.upper()})" in out


@pytest.mark.parametrize("spelling", ["decimal", "numeric"])
def test_decimal_keeps_precision_args(spelling):
    out = format_sql(f"select cast(x as {spelling}(10, 2)) from t;", "postgres").text
    assert f"{spelling.upper()}(10, 2)" in out


# ---- validation ------------------------------------------------------------

@pytest.mark.parametrize("kwargs", [
    {"neq_style": "!="}, {"decimal_style": "NUMERIC"}, {"table_alias_style": "as"},
    {"keyword_case": "title"}, {"comma_position": "middle"},
])
def test_invalid_knobs_are_rejected(kwargs):
    with pytest.raises((ValueError, TypeError)):
        Style(**kwargs)


# ---- format_dollar_bodies --------------------------------------------------

def test_dollar_bodies_formatted_by_default():
    inp, expected = load_pair("19")
    assert format_sql(inp, "postgres").text == expected


def test_no_format_bodies_passes_procedure_through_byte_identical():
    inp = load_pair("19")[0]
    result = format_sql(inp, "postgres", Style(format_dollar_bodies=False))
    assert result.text == inp
    assert result.warnings == []      # a user choice, not a decline


def test_no_format_bodies_still_formats_surrounding_statements():
    """The switch is per-region, not per-file: ordinary statements beside a
    procedure still format."""
    inp = "select a,b from t;\n\n" + load_pair("20")[0].split("\n", 1)[1]
    result = format_sql(inp, "postgres", Style(format_dollar_bodies=False))
    assert result.text.startswith("SELECT a\n     , b\nFROM t;")
    assert "create procedure" in result.text     # body untouched, still lowercase


# ---- knobs do not disturb the house defaults -------------------------------

@pytest.mark.parametrize("sid", SAMPLES)
def test_defaults_reproduce_the_goldens(sid):
    inp, expected = load_pair(sid)
    assert format_sql(inp, DIALECTS.get(sid, "postgres"), HOUSE).text == expected
