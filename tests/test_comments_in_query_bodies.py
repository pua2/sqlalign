"""Comments inside a CTE body, an INSERT ... SELECT and a CTAS are laid out
with the same row model as a top-level SELECT (#193)."""
import pytest

from sqlalign.formatter import format_sql


def test_comments_in_cte_bodies():
    sql = ("with orders as (\n  select id, -- the key\n  total from raw.orders"
           " where status = 'paid' -- only paid\n), big as (select id from orders)\n"
           "select * from big;\n")
    r = format_sql(sql, "postgres")
    assert r.outcomes == ("formatted",)
    assert "  SELECT id -- the key\n       , total\n" in r.text
    assert "  WHERE status = 'paid' -- only paid\n)" in r.text


def test_comments_in_the_main_query_after_ctes():
    r = format_sql("with a as (select 1 as x)\nselect x, -- the x\n y from a;\n", "postgres")
    assert r.outcomes == ("formatted",)
    assert "SELECT x -- the x\n     , y\n" in r.text


def test_comments_in_insert_select():
    r = format_sql("insert into t (a, b)\nselect a, -- first\nb from s where x = 1;\n",
                   "postgres")
    assert r.outcomes == ("formatted",)
    assert "SELECT a -- first\n     , b\n" in r.text


@pytest.mark.parametrize("sql", [
    "create table t as\nselect a, -- first\nb from s;\n",
    "create table t as\nwith s as (select a, -- why\n b from src)\nselect a from s;\n",
])
def test_comments_in_ctas(sql):
    r = format_sql(sql, "postgres")
    assert r.outcomes == ("formatted",)
    assert " -- " in r.text


@pytest.mark.parametrize("sql", [
    # Between two CTEs, and in an INSERT column list: no row to attach to.
    "with a as (select 1 as x) -- between\n, b as (select 2 as y)\nselect x from a, b;\n",
    "insert into t (a, -- col\n b)\nselect a, b from s;\n",
])
def test_comments_outside_every_query_still_decline(sql):
    r = format_sql(sql, "postgres")
    assert r.text == sql
    assert [d.kind for d in r.declines] == ["unsupported"]


@pytest.mark.parametrize("sql", [
    # A clause after the query: its comment must not move onto the query's row.
    "INSERT INTO t\nSELECT a\nFROM s\nRETURNING id -- new id\n;\n",
    "INSERT INTO t SELECT a FROM s ON CONFLICT DO NOTHING -- skip dupes\n;\n",
    "CREATE TABLE t AS SELECT a FROM s WITH NO DATA -- empty\n;\n",
])
def test_a_comment_after_the_query_declines(sql):
    r = format_sql(sql, "postgres")
    assert r.text == sql
    assert r.declines


def test_a_subquerys_where_is_not_the_outer_where():
    """The comment is inside the subquery: it must not lead the outer `q`."""
    sql = "SELECT x FROM (SELECT y FROM s WHERE -- c\n p) d WHERE q;\n"
    r = format_sql(sql, "postgres")
    assert r.text == sql
    assert r.declines


def test_comments_around_a_subquery_still_lay_out():
    r = format_sql("select a, -- c\n b from (select x from y where z) t where a = 1 -- tail\n"
                   " order by a;\n", "postgres")
    assert r.outcomes == ("formatted",)
    assert "WHERE a = 1 -- tail\nORDER BY a;" in r.text
