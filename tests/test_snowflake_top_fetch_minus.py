"""Snowflake TOP and MINUS, and OFFSET ... ROWS, as written (#195)."""
import pytest

from sqlalign.formatter import format_sql


def test_snowflake_top_rides_the_select_head():
    r = format_sql("select top 10 a, b from t order by a;\n", "snowflake")
    assert r.outcomes == ("formatted",)
    assert r.text == "SELECT TOP 10 a\n     , b\nFROM t\nORDER BY a;\n"


def test_snowflake_limit_stays_limit():
    r = format_sql("select a from t limit 3;\n", "snowflake")
    assert r.text == "SELECT a\nFROM t\nLIMIT 3;\n"


def test_top_and_limit_in_one_statement_fall_back():
    r = format_sql("select top 5 a from (select a from t limit 3) s;\n", "snowflake")
    assert r.outcomes == () and [d.kind for d in r.declines] == ["layout"]


@pytest.mark.parametrize("dialect", ["snowflake", "postgres"])
def test_offset_rows_fetch_next_is_kept(dialect):
    r = format_sql("select a from t order by a offset 5 rows fetch next 10 rows only;\n", dialect)
    assert r.outcomes == ("formatted",)
    assert r.text.endswith("ORDER BY a\nOFFSET 5 ROWS\nFETCH NEXT 10 ROWS ONLY;\n")


def test_offset_without_rows_stays_without():
    r = format_sql("select a from t order by a limit 2 offset 5;\n", "postgres")
    assert r.text.endswith("LIMIT 2 OFFSET 5;\n")


@pytest.mark.parametrize("word", ["minus", "except"])
def test_snowflake_minus_and_except_as_written(word):
    r = format_sql(f"select a from t1 {word} select a from t2;\n", "snowflake")
    assert r.outcomes == ("formatted",)
    assert f"\n\n{word.upper()}\n\n" in r.text


def test_top_with_offset_declines_naming_the_dialect():
    sql = "select top 5 a from t order by a offset 2;\n"
    r = format_sql(sql, "snowflake")
    assert r.text == sql
    assert [d.reason for d in r.declines] == ["snowflake: TOP with OFFSET"]
