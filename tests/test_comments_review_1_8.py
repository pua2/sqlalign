"""Review findings on #306: a comment keeps its row, the guard sees every move,
and positions that declined a statement now format or decline by name."""
import dataclasses

import pytest

from sqlalign.formatter import comments_equal, format_sql
from sqlalign.style import Style

BODY = "create or replace procedure a.p() language plpgsql as $$\n{}\n$$;"


def text(sql, dialect="postgres", style=None):
    result = format_sql(sql, dialect, style or Style())
    assert result.declines == (), result.warnings
    assert format_sql(result.text, dialect, style or Style()).text == result.text
    return result.text


def test_a_block_comment_after_a_body_statement_keeps_its_row():
    out = text(BODY.format("declare\n  n int; /* n */\nbegin\n  perform g(); /* g */\n"
                           "  if n = 1 then\n    return 2; /* two */\n  end if;\n  return 1;\nend;"))
    assert "n INT; /* n */" in out
    assert "PERFORM g(); /* g */" in out
    assert "RETURN 2; /* two */" in out


def test_a_block_comment_after_a_top_level_statement_keeps_its_row():
    assert text("select 1; /* a */\nselect 2;") == "SELECT 1; /* a */\nSELECT 2;"


@pytest.mark.parametrize("a,b", [
    pytest.param("select case /* c */ when a then 1 end from t",
                 "select case\n/* c */ when a then 1 end from t", id="inline_to_own_row"),
    pytest.param("select a from t where a in (1, /* c */ 2)",
                 "select a from t where a in (1 /* c */, 2)", id="across_a_comma"),
    pytest.param("select a /* x */\n, b from t", "select a\n, /* x */ b from t",
                 id="trailing_to_inline"),
    pytest.param("select a from t where b = 1 /* x */ and c = 2",
                 "select a from t where b = 1 and /* x */ c = 2", id="across_and"),
])
def test_the_guard_sees_an_inline_comment_move(a, b):
    assert not comments_equal(a, b, "postgres")


def test_the_guard_looks_inside_dollar_bodies():
    a = BODY.format("begin x := 1; -- c\ny := 2; end;")
    b = BODY.format("begin x := 1;\ny := 2; -- c\nend;")
    assert not comments_equal(a, b, "postgres")
    assert comments_equal(a, a, "postgres")


@pytest.mark.parametrize("width", [40, 30])
def test_a_comment_inside_a_wrapped_window_keeps_its_row_or_declines(width):
    sql = "select a, sum(x) over (partition by b order by c /* c */ ) as rn from t;"
    style = Style()
    style = dataclasses.replace(style, width=dataclasses.replace(style.width, width=width))
    result = format_sql(sql, "postgres", style)
    assert comments_equal(sql, result.text, "postgres")


@pytest.mark.parametrize("sql", [
    "select a from t join (\n select id\n -- c\n from u\n) m on m.id = t.id;",
    "select a from (select id -- c\n from u) m;",
    "select a from s\nleft join lateral (\n  select 1 as id\n  -- newest\n  where true\n) l on true;",
    "select a from (select id from u\n-- end\n) m;",
])
def test_a_comment_in_a_derived_table_formats(sql):
    assert "-- " in text(sql)


def test_a_comment_after_distinct_formats():
    assert text("select distinct -- one\n       a\nfrom s;") == "-- one\nSELECT DISTINCT a\nFROM s;"


def test_tsql_block_comment_before_the_next_statement_trails_the_first():
    sql = "CREATE PROCEDURE dbo.p AS\nBEGIN\n  SELECT 5 /* a */ SELECT 4\n  SELECT 1; /* b */\n" \
          "  SET NOCOUNT ON; /* q */\n  SELECT 2\nEND\n"
    result = format_sql(sql, "tsql")
    assert result.declines == (), result.warnings
    assert "SELECT 5 /* a */\n" in result.text
    assert "SELECT 1; /* b */\n" in result.text and "NOCOUNT ON; /* q */\n" in result.text


def test_tsql_top_level_block_comment_stays_with_the_first_statement():
    out = text("SELECT a FROM t /* x */ SELECT b FROM u", "tsql")
    assert out.startswith("SELECT a\nFROM t /* x */\n")


@pytest.mark.parametrize("comment", ["-- done", "/* done */"])
def test_a_comment_before_the_terminator_keeps_the_terminator_after_it(comment):
    out = text(f"select a\nfrom t\n  {comment}\n  ;")
    assert out == f"SELECT a\nFROM t\n{comment}\n;"


def test_a_plpgsql_statement_with_a_comment_before_its_terminator_formats():
    out = text(BODY.format("begin\nselect cast('d' as varchar(20))\n  -- done\n  ;\nend;"))
    assert "-- done\n  ;" in out


@pytest.mark.parametrize("sql", [
    "select a from t\n-- c\nlimit 10 offset 5;",
    "select 1 from t\n-- c\nwhere a = 1;",
])
def test_a_decline_reason_quotes_no_user_text(sql):
    for d in format_sql(sql, "postgres").declines:
        assert "10" not in d.reason and "5" not in d.reason



def test_the_guard_sees_a_tsql_comment_leave_its_statement_row():
    kept = "SELECT 5 /* a */ SELECT 4"
    assert comments_equal(kept, "SELECT 5 /* a */\nSELECT 4", "tsql")
    assert not comments_equal(kept, "SELECT 5\n/* a */ SELECT 4", "tsql")
