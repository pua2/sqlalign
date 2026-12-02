"""Type names print as the author wrote them.

sqlglot parses every spelling of a type to one node and each dialect's generator
prints its own: Redshift turned `int` into `INTEGER`, Postgres `integer` into
`INT`, `character varying` became `VARCHAR`, T-SQL `timestamp` became
`ROWVERSION`. The census excused all of it as synonyms. Now the renderer puts
the source spelling back and the census compares type names as written.
"""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.spelling import type_spellings
from sqlalign.style import Style


@pytest.mark.parametrize(("dialect", "sql", "spelt"), [
    ("postgres", "select a::integer from t;\n", "a::INTEGER"),
    ("postgres", "select a::character varying(9) from t;\n", "a::CHARACTER VARYING(9)"),
    ("postgres", "select a::timestamp with time zone from t;\n", "a::TIMESTAMP WITH TIME ZONE"),
    ("postgres", "select a::int4 from t;\n", "a::INT4"),
    ("redshift", "select a::int from t;\n", "a::INT"),
    ("redshift", "select a::float from t;\n", "a::FLOAT"),
    ("tsql", "select cast(a as timestamp) from t;\n", "CAST(a AS TIMESTAMP)"),
])
def test_a_type_prints_as_written(dialect, sql, spelt):
    result = format_sql(sql, dialect)
    assert spelt in result.text
    assert (result.declines, result.outcomes) == ((), ("formatted",))


def test_lower_keyword_case_lowers_the_written_spelling():
    out = format_sql("select a::CHARACTER VARYING from t;\n", "postgres",
                     Style(keyword_case="lower")).text
    assert "a::character varying" in out


def test_a_type_with_a_trailing_clause_is_just_the_type():
    """sqlglot's CAST quietly drops a trailing `DEFAULT`, so `int default` parses
    as the same INT as `int`; the shortest run naming the type is its spelling."""
    spellings = type_spellings(
        "create table t (a int default 0, b timestamp with time zone not null)", "postgres")
    assert sorted(spellings.values()) == ["int", "null", "timestamp with time zone"]


def test_a_type_spelt_two_ways_keeps_each_spelling():
    """`int` and `integer` are one kind, so the statement-wide map offers
    neither; each DataType carries its own spelling from the layout parse, so
    the statement is laid out with both kept (#187). Before, it was cased."""
    sql = "create table t (a int, b integer);\n"
    assert type_spellings(sql, "postgres") == {}
    result = format_sql(sql, "postgres")
    assert result.text == "CREATE TABLE t (\n    a INT\n  , b INTEGER\n);\n"
    assert result.outcomes == ("formatted",)


@pytest.mark.parametrize(("setting", "expected", "outcome"), [
    # Both spellings in one statement: each node keeps its own (#187).
    ("preserve", "CAST(a AS DECIMAL(5, 2))\n     , b::NUMERIC", "formatted"),
    ("NUMERIC", "CAST(a AS NUMERIC(5, 2))\n     , b::NUMERIC", "formatted"),
    ("DECIMAL", "CAST(a AS DECIMAL(5, 2))\n     , b::DECIMAL", "formatted"),
])
def test_decimal_style_preserves_by_default_and_unifies_on_request(setting, expected, outcome):
    sql = "select cast(a as decimal(5,2)), b::numeric from t;\n"
    result = format_sql(sql, "postgres", Style(decimal_style=setting))
    assert expected in result.text and result.outcomes == (outcome,)


def test_types_inside_a_dollar_body_keep_their_spelling():
    """Each body statement is its own source, so the header's `int` and the
    body's `integer` are two statements' spellings, not one type spelt twice."""
    sql = ("create function f(x numeric) returns int language plpgsql as $$"
           " begin update t set a = x::integer; end $$;\n")
    result = format_sql(sql, "postgres")
    assert result.declines == ()
    assert "RETURNS INT\n" in result.text and "SET a = x::INTEGER;" in result.text


def test_redshift_text_is_looked_up_before_the_generator_rewrites_it():
    """Redshift's generator turns a TEXT node into VARCHAR(MAX) in place."""
    result = format_sql("select a::text from t;\n", "redshift")
    assert "a::TEXT" in result.text and result.outcomes == ("formatted",)


def test_timestamp_without_time_zone_keeps_its_spelling():
    result = format_sql("create table t (a timestamp without time zone);\n", "postgres")
    assert "a TIMESTAMP WITHOUT TIME ZONE" in result.text
    assert result.outcomes == ("formatted",)


def test_a_clause_after_a_type_is_not_part_of_its_spelling():
    spellings = type_spellings("create table t (a date not null, b int default 0)", "postgres")
    assert sorted(spellings.values()) == ["date", "int", "null"]


def test_a_time_zone_phrase_never_takes_a_trailing_precision():
    """`timestamp(3) with time zone` puts the precision mid-phrase; the phrase
    from another column must not come out `TIMESTAMP WITH TIME ZONE(3)`. (The
    statement as a whole declines upstream: sqlglot cannot round-trip it, so
    the generator is checked directly.)"""
    import sqlglot
    from sqlglot import exp

    from sqlalign.casing import render_expr, reset_source, set_source

    sql = "select a::timestamp with time zone, b::timestamp(3) with time zone from t"
    token = set_source(sql, "postgres")
    try:
        precise = next(d for d in sqlglot.parse_one(sql, read="postgres").find_all(exp.DataType)
                       if d.expressions)
        assert "TIME ZONE(" not in render_expr(precise, "postgres")
    finally:
        reset_source(token)
