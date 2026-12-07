"""The body's `$tag$` is the first one outside strings and comments, and only
where `$$` delimits a body of SQL (#177)."""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.plpgsql import split_body

FN = "create function f() returns int language sql as $$ select 1 $$;\n"


@pytest.mark.parametrize("before", ["-- was $$ quoted\n", "/* $$ */ ", "-- $body$ x\n"])
def test_a_tag_in_a_leading_comment_is_not_the_body(before):
    header, body, _tail = split_body(before + FN, "postgres")
    assert body == " select 1 "
    assert header.endswith("as $$")


def test_a_tag_in_a_string_is_not_the_body():
    sql = "create function f() returns text language sql as $$ select 'x' $$ comment '$$';"
    assert split_body("select '$$' || $b$ y $b$", "postgres")[1] == " y "
    assert split_body(sql, "postgres")[1] == " select 'x' "


def test_a_function_after_a_comment_naming_dollars_is_laid_out():
    r = format_sql("-- was $$ quoted\n" + FN, "postgres")
    assert r.outcomes == ("formatted", "cased")     # the function, then its one statement


@pytest.mark.parametrize("dialect", ["snowflake", "databricks", "tsql"])
def test_no_sql_bodies_where_dollars_are_not_sql(dialect):
    assert split_body("select $$ select 1 $$", dialect) is None
