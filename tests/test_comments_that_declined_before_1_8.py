"""Comment positions that used to decline the whole statement (#306).

Each comment stays on its own line above the same token, or at the end of the same
row; a position the layout has no row for declines that statement by name, with the
line of the comment, and never the procedure or the file around it.
"""
import pytest

from sqlalign.equality import comment_placement
from sqlalign.formatter import format_sql


def fmt(sql, dialect="postgres"):
    result = format_sql(sql, dialect)
    assert result.declines == (), result.warnings
    return result.text


def fixed_point(sql, dialect="postgres"):
    once = fmt(sql, dialect)
    assert fmt(once, dialect) == once
    return once


@pytest.mark.parametrize("sql,expected", [
    pytest.param("select a\nfrom s\n-- second half\nunion all\nselect a\nfrom r;",
                 "SELECT a\nFROM s\n\n-- second half\nUNION ALL\n\nSELECT a\nFROM r;",
                 id="above_a_set_operator"),
    pytest.param("select a from s union all -- other side\nselect a from r;",
                 "SELECT a\nFROM s\n\nUNION ALL -- other side\n\nSELECT a\nFROM r;",
                 id="after_a_set_operator"),
    pytest.param("select a from s union all\n-- the rest\nselect a from r;",
                 "SELECT a\nFROM s\n\nUNION ALL\n\n-- the rest\nSELECT a\nFROM r;",
                 id="before_the_second_query"),
    pytest.param("with a as (select 1 as x) -- first\n-- next\n, b as (select 2 as y)\n"
                 "-- main\nselect x from a, b;",
                 "WITH a AS (\n  SELECT 1 AS x\n) -- first\n\n-- next\n, b AS (\n  SELECT 2 AS y\n)"
                 "\n\n-- main\nSELECT x\nFROM a\n   , b;",
                 id="between_ctes_and_before_the_main_query"),
    pytest.param("delete from t\n-- old rows\nwhere b = 2;",
                 "DELETE FROM t\n-- old rows\nWHERE b = 2;", id="delete_before_where"),
    pytest.param("delete from t -- all\nwhere b = 2;",
                 "DELETE FROM t -- all\nWHERE b = 2;", id="delete_after_target"),
    pytest.param("update t\nset a = s.a\n-- source\nfrom s\nwhere t.id = s.id;",
                 "UPDATE t\nSET a = s.a\n-- source\nFROM s\nWHERE t.id = s.id;",
                 id="update_before_from"),
    pytest.param("select a from t\n-- cap\nlimit 5 -- five\n;",
                 "SELECT a\nFROM t\n-- cap\nLIMIT 5; -- five", id="limit"),
    pytest.param("select a\nfrom t\n  -- done\n  ;",
                 "SELECT a\nFROM t\n-- done\n;", id="before_the_terminator"),
    pytest.param("select a from t where a between 1 and 2\n-- more\nand b = 3;",
                 "SELECT a\nFROM t\nWHERE a BETWEEN 1 AND 2\n  -- more\n  AND b       = 3;",
                 id="a_between_is_one_condition"),
    pytest.param("select a -- one\n, b /* two */ -- three\nfrom c;",
                 "SELECT a -- one\n     , b /* two */ -- three\nFROM c;",
                 id="two_trailing_comments_on_one_row"),
    pytest.param("select (select b.name from e b where b.id = a.id) as brand --noqa\n, a.id\nfrom a;",
                 "SELECT (SELECT b.name\n        FROM e b\n        WHERE b.id = a.id) AS brand --noqa\n"
                 "     , a.id\nFROM a;", id="after_a_scalar_subquery_item"),
    pytest.param("select o.id\n, case when o.p is not null then 1 end as s -- why\nfrom o;",
                 "SELECT o.id\n     , CASE WHEN o.p IS NOT NULL THEN 1\n       END AS s -- why\nFROM o;",
                 id="after_a_case_item"),
    pytest.param("select coalesce(a, -- first\n                b) as z\nfrom s;",
                 "SELECT COALESCE(a, -- first\n                b) AS z\nFROM s;",
                 id="inside_a_call"),
    pytest.param("select a\nfrom s\nwhere a in (1, -- one\n            2);",
                 "SELECT a\nFROM s\nWHERE a IN (1, -- one\n            2);", id="inside_an_in_list"),
    pytest.param("select a + ',' -- first\n  + b + ',' -- second\n  + c as r\nfrom t;",
                 "SELECT a + ',' -- first\n       + b + ',' -- second\n       + c AS r\nFROM t;",
                 id="inside_an_operator_chain"),
])
def test_position_is_laid_out(sql, expected):
    assert fixed_point(sql) == expected
    assert [c.text for c in comment_placement(sql, "postgres")] == [
        c.text for c in comment_placement(expected, "postgres")]


def test_create_table_comments():
    sql = ("create table s.t (  -- noqa\n  id int, -- the id\n  -- the name\n  name varchar(10) -- last\n"
           "  -- spare\n)\ndiststyle key distkey (id) -- by id\n-- order\nsortkey (id);")
    assert fixed_point(sql, "redshift") == (
        "CREATE TABLE s.t ( -- noqa\n    id   INT -- the id\n  -- the name\n  , name VARCHAR(10) -- last\n"
        "-- spare\n)\nDISTSTYLE KEY DISTKEY (id) -- by id\n-- order\nSORTKEY (id);")


def test_merge_comments():
    sql = "merge into t using s on t.id = s.id\n-- update\nwhen matched then update set a = s.a -- copy;"
    assert "\n-- update\nWHEN MATCHED THEN UPDATE\n  SET a = s.a -- copy" in fixed_point(sql, "redshift")


def test_a_trailing_comment_on_a_kept_statement_keeps_its_row():
    body = ("create or replace procedure a.p() language plpgsql as $$ begin\n"
            "  delete from t where a = 1 -- one\n    and b = 2; -- two\nend; $$;")
    result = format_sql(body, "postgres")
    assert result.declines == ()
    assert "AND b" in result.text and "; -- two" in result.text


def test_a_command_kept_as_written_keeps_its_comment_and_is_not_a_decline():
    result = format_sql("vacuum /* now */ t;\n", "postgres")
    assert (result.text, result.declines) == ("VACUUM /* now */ t;\n", ())


def test_tsql_block_comment_after_a_statement_stays_on_its_row():
    sql = "CREATE PROCEDURE dbo.p AS\nBEGIN\n  SELECT 1\n  CHECKPOINT /* flush */\n  RETURN /* r */\nEND\n"
    assert fixed_point(sql, "tsql") == sql


def test_tsql_header_comment_keeps_the_header_and_formats_the_body():
    sql = "CREATE PROCEDURE dbo.p\n  @a INT, -- the id\n  @b INT\nAS\nBEGIN\n  SELECT a FROM t\nEND\n"
    result = format_sql(sql, "tsql")
    assert result.text.startswith("CREATE PROCEDURE dbo.p\n  @a INT, -- the id\n  @b INT\nAS\n")
    assert "  SELECT a\n  FROM t\n" in result.text
    assert [d.reason for d in result.declines] == ["CREATE PROCEDURE: comment in the header"]


@pytest.mark.parametrize("sql,line", [
    ("insert into a.t -- why\n(x)\nselect 1;", 1),
    ("insert into a.t\n(x, -- why\ny)\nselect 1, 2;", 2),
])
def test_a_decline_names_the_line_of_the_comment(sql, line):
    result = format_sql(sql, "postgres")
    assert result.text == sql
    assert f"comment on line {line}" in result.warnings[0]


def test_a_decline_keeps_the_reason_free_of_the_line():
    result = format_sql("insert into a.t -- why\n(x)\nselect 1;", "postgres")
    assert [d.reason for d in result.declines] == ["comment outside a modelled clause"]
