"""A call sqlglot has its own rule for, where the dialect has no such function: a T-SQL
function of your own named `ArgMin` (#478), and Snowflake `FILTER` on a call (#469)."""
from __future__ import annotations

import contextlib
from dataclasses import replace

import pytest
import sqlglot

from sqlalign import casing
from sqlalign.formatter import format_sql
from sqlalign.style import preset_style

PRESETS = ("compact", "dbt", "gitlab", "house", "river", "trailing")
KEYWORD_CASES = ("upper", "lower", "capitalize", "preserve")
DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")

# Every name of sqlglot's `ArgMax` and `ArgMin` rules, as an author might write it.
ARG_NAMES = ("ArgMax", "ArgMin", "Arg_Max", "Arg_Min", "Max_By", "Min_By")
ARG_CALLS = (
    "select {}(a) from t;",
    "select {}(a, b) as x from t;",
    "select {}(distinct a, b) from t;",
    "select dbo.{}(a, b) from t;",
    "select {}(a) over (partition by b) from t;",
    "select a from t where {}(a, b) > 1 group by a order by a;",
    "select a from t cross apply {}(t.a) as x;",
    "update t set a = {}(b);",
)
FILTERED = (
    "select foo(a) filter (where b) from t;",
    "select dbo.Foo(a) filter (where b > 1) as x from t;",
    "select sum(a) filter (where b) from t;",
    "select count(*) filter (where b) from t;",
    "select count(distinct a) filter (where b) from t;",
    "select Foo(a) filter (where b) over (partition by c) from t;",
    "select listagg(a, ',') within group (order by c) filter (where b) from t;",
    "select Foo(a) filter (where b) + Bar(c) filter (where d) as Total from t;",
    "select a from t where x = Foo(a) filter (where b);",
    "select a from t group by a having Foo(a) filter (where b) > 1 order by Foo(a);",
)


def laid_out(sql, dialect, preset="house", keyword_case="upper", **settings):
    """The output of `sql`, which must be laid out, stable and word for word."""
    style = replace(preset_style(preset), keyword_case=keyword_case, **settings)
    out = format_sql(sql, dialect, style)
    assert not out.declines, (sql, out.declines, sqlglot.__version__)
    assert format_sql(out.text, dialect, style).text == out.text
    # Layout and letter case only: the same characters in the same order.
    assert "".join(out.text.split()).casefold() == "".join(sql.split()).casefold()
    return out.text


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("preset", PRESETS)
@pytest.mark.parametrize("name", ARG_NAMES)
def test_tsql_call_of_your_own_keeps_its_name(name, preset, keyword_case):
    for call in ARG_CALLS:
        assert f"{name}(" in laid_out(call.format(name), "tsql", preset, keyword_case)


@pytest.mark.parametrize("function_case", ("upper", "lower", "preserve", "capitalize"))
def test_function_case_leaves_your_own_name(function_case):
    out = laid_out("select aRGmIN(a) from t;", "tsql", function_case=function_case)
    assert out == "SELECT aRGmIN(a)\nFROM t;"


@pytest.mark.parametrize("dialect", DIALECTS)
def test_no_call_rule_reads_a_name_the_dialect_dropped(dialect):
    """Each special rule for a name that is out of the house parser's function table
    still parses a plain call, or refuses it as a parse error."""
    parser = casing.parse_dialect(dialect).parser_class
    stock = sqlglot.Dialect.get_or_raise(dialect).parser_class
    for name in sorted(set(parser.FUNCTION_PARSERS) & set(stock.FUNCTIONS) - set(parser.FUNCTIONS)):
        for sql in (f"select {name}(a) from t", f"select {name}(a, b) from t"):
            with contextlib.suppress(sqlglot.errors.ParseError):
                sqlglot.parse_one(sql, read=casing.parse_dialect(dialect))


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("preset", PRESETS)
def test_snowflake_filter_is_laid_out(preset, keyword_case):
    for sql in FILTERED:
        out = laid_out(sql, "snowflake", preset, keyword_case)
        assert "filter" in out.lower() and "iff" not in out.lower()


def test_snowflake_filter_prints_as_written():
    assert laid_out("select foo(a) filter (where b) from t;", "snowflake") == (
        "SELECT foo(a) FILTER(WHERE b)\nFROM t;")
    assert laid_out("select sum(a) filter (where b) from t;", "snowflake") == (
        "SELECT SUM(a) FILTER(WHERE b)\nFROM t;")
