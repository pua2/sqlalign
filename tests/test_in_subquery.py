"""IN (subquery) in a JOIN's ON, and Snowflake's NOT IN (subquery) (#194)."""
import pytest

from sqlalign.formatter import format_sql


@pytest.mark.parametrize("negation", ["", "not "])
def test_a_short_in_subquery_in_on_stays_on_its_row(negation):
    r = format_sql(f"select a from t join u on u.id = t.id and u.k {negation}in "
                   "(select k from v);\n", "postgres")
    assert r.outcomes == ("formatted",)
    assert f"AND u.k {negation.upper()}IN (SELECT k FROM v);" in r.text


def test_a_long_in_subquery_in_on_hangs_from_its_condition():
    sql = ("select a from t join u on u.k in (select k from v where v.something_long = 1"
           " and v.other_long_name = 2 and v.third = 3);\n")
    r = format_sql(sql, "postgres")
    assert not r.declines
    assert r.text == ("SELECT a\nFROM t\nJOIN u ON u.k IN (SELECT k\n"
                      "                  FROM v\n"
                      "                  WHERE v.something_long  = 1\n"
                      "                    AND v.other_long_name = 2\n"
                      "                    AND v.third           = 3);\n")
    assert format_sql(r.text, "postgres").text == r.text


def test_snowflake_not_in_subquery_is_laid_out_as_written():
    r = format_sql("select a from t where a not in (select id from u) and b = 1;\n", "snowflake")
    assert r.outcomes == ("formatted",)
    assert "WHERE a NOT IN (SELECT id\n                FROM u)\n  AND b = 1;" in r.text


def test_a_written_all_is_kept():
    r = format_sql("select a from t where a <> all (select id from u);\n", "snowflake")
    assert r.outcomes == ("formatted",)
    assert "ALL (SELECT id FROM u)" in r.text and "NOT IN" not in r.text


def test_both_forms_in_one_statement_fall_back_to_cased():
    r = format_sql("select a from t where a not in (select id from u)"
                   " and b <> all (select x from y);\n", "snowflake")
    assert r.outcomes == () and [d.kind for d in r.declines] == ["layout"]


def test_postgres_all_is_never_rewritten():
    """Only Snowflake reads NOT IN as <> ALL; a Postgres <> ALL was written so."""
    r = format_sql("select a from t where a not in (1, 2) and b <> all (select y from u);\n",
                   "postgres")
    assert r.outcomes == ("formatted",)
    assert "ALL (SELECT y FROM u)" in r.text


def test_snowflake_not_in_subquery_in_on():
    r = format_sql("select a from t join u on u.id = t.id and u.k not in (select k from v);\n",
                   "snowflake")
    assert r.outcomes == ("formatted",)
    assert "AND u.k NOT IN (SELECT k FROM v);" in r.text
