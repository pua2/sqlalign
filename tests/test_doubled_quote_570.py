"""A doubled quote in a string, and a `$$` string, are printed as written (#570)."""
from dataclasses import replace

import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE


def laid_out(sql, dialect, style=HOUSE):
    result = format_sql(sql, dialect, style)
    assert not result.warnings
    assert format_sql(result.text, dialect, style).text == result.text
    return result.text


@pytest.mark.parametrize("dialect, string", [
    ("snowflake", "'it''s'"),
    ("snowflake", "''''"),
    ("snowflake", "N'it''s'"),
    ("redshift", "N'it''s'"),
    ("redshift", "n'it''s'"),
    ("postgres", "$$ab$$"),
    ("redshift", "$$ab$$"),
    ("postgres", "$t$it's \\ ''$t$"),
])
def test_the_string_is_kept(dialect, string):
    assert laid_out(f"select {string}, b from t", dialect).startswith(
        f"SELECT {string}\n     , b\nFROM t")


# One value written two ways, and one of them is the generator's own: each keeps its own.
@pytest.mark.parametrize("dialect, strings", [
    ("snowflake", ["'it''s'", r"'it\'s'"]),
    ("snowflake", [r"'it\'s'", "'it''s'"]),
    ("snowflake", ["N'it''s'", r"'it\'s'", r"N'it\'s'", "'it''s'"]),
    ("snowflake", ["$$it's$$", "'it''s'"]),
    ("redshift", ["N'it''s'", r"'it\'s'", r"N'it\'s'", "'it''s'"]),
    ("snowflake", ["'IT''S'", "'it''s'"]),
])
def test_each_spelling_of_one_value_is_kept(dialect, strings):
    assert laid_out(f"select {', '.join(strings)} from t", dialect) == (
        "SELECT " + "\n     , ".join(strings) + "\nFROM t")


@pytest.mark.parametrize("sql, expected", [
    ("select a from t where b = 'it''s' and c = 1",
     "SELECT a\nFROM t\nWHERE b = 'it''s'\n  AND c = 1"),
    ("-- it's\nselect 'it''s' as a, b -- isn't\nfrom t", "SELECT 'it''s' AS a"),
    ("create table t (a string default 'it''s' comment 'it''s')",
     "a STRING DEFAULT 'it''s' COMMENT 'it''s'"),
    ("insert into t (a) values ('it''s')", "VALUES ('it''s')"),
], ids=["where", "comments", "ddl", "insert"])
def test_a_snowflake_statement_holding_one_formats(sql, expected):
    assert expected in laid_out(sql, "snowflake")


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
def test_a_dollar_string_inside_a_function_body(dialect):
    sql = ("create function f() returns text language sql as "
           "$f$ select $$ab$$, b from t $f$;")
    assert "SELECT $$ab$$\n       , b\n" in laid_out(sql, dialect)


def test_a_dollar_string_of_two_lines_is_not_indented():
    assert "$$one\n   two$$" in laid_out("select $$one\n   two$$, b from t", "postgres")


@pytest.mark.parametrize("case", ["lower", "preserve"])
def test_the_prefix_and_the_text_stay_under_another_keyword_case(case):
    out = laid_out("select n'It''s', 'It''s' from t", "snowflake",
                   replace(HOUSE, keyword_case=case))
    assert out == "select n'It''s'\n     , 'It''s'\nfrom t"
