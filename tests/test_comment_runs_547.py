"""Several comments on one row, and a comment before a body's statement, are laid out where
1.7.0 laid them out (#547)."""
import dataclasses
import time

import pytest
import sqlglot

from sqlalign import tokenguard
from sqlalign.formatter import comments_equal, format_sql
from sqlalign.scan import split_trailing_comment
from sqlalign.style import PRESETS, preset_style

DIALECTS = ["databricks", "postgres", "redshift", "snowflake", "tsql"]
RUNS = ["/* a */ /* b */", "/* a */ -- b", "/* a */ /* b */ /* c */ -- d"]
STATEMENTS = ["select a, b from t where a = 1;", "drop table t;", "insert into t (a) values (1);",
              "update t set a = 1 where b = 2;"]


def _laid_out(sql, dialect, preset="compact"):
    style = preset_style(preset)
    result = format_sql(sql, dialect, style)
    assert not result.warnings
    assert format_sql(result.text, dialect, style).text == result.text
    return result.text


@pytest.mark.parametrize("run", RUNS)
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("dialect", DIALECTS)
def test_a_run_of_comments_after_the_semicolon(dialect, preset, run):
    for statement in STATEMENTS:
        for after in ("", "\nselect 1;"):
            text = _laid_out(f"{statement} {run}{after}\n", dialect, preset)
            assert f"; {run}\n" in text


@pytest.mark.parametrize(("sql", "suffix"), [
    ("select 1; /* a */ /* b */", " /* a */ /* b */"),
    ("select ';' ; -- a\n-- b", " -- a\n-- b"),
    ("select 1; /* a */ select 2", ""),
    ("select '; /* a */ /* b */'", ""),
    ("select 1;", ""),
])
def test_what_follows_the_semicolon_is_peeled_whole(sql, suffix):
    head, found = split_trailing_comment(sql, dialect="postgres")
    assert (head + found, found) == (sql, suffix)


BODIES = [
    "begin{c}\n  return a;\nend;",
    "begin\n  return a;{c}\nend;",
    "declare\n  x int;{c}\n  y int;\nbegin\n  return a;\nend;",
    "begin\n  if a = 1 then{c}\n    return a;\n  end if;{c}\nend;",
    "begin\n  if a = 1{c}\n  then\n    return a;\n  end if;\nend;",
    "begin\n  loop{c}\n    exit;\n  end loop;\nend;",
    "begin\n  return a;\nend;{c}",
]
BEFORE = [
    "begin /* c */ delete from t;\nend;",
    "begin\n  if a = 1 then /* c */ delete from t;\n  else /* c */ truncate t;\n  end if;\nend;",
    "declare /* c */ x int;\nbegin\n  return a;\nend;",
    "declare\n  x int; /* c */ y int;\nbegin\n  return a;\nend;",
]
HEAD = "create function f(a int) returns int as $$\n"
TAIL = "\n$$ language plpgsql;"


@pytest.mark.parametrize("run", ["/* a */", *RUNS])
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("body", BODIES)
def test_a_run_of_comments_in_a_body(body, preset, run):
    if "--" in run and "1{c}" in body:
        pytest.skip("a line comment cannot have THEN after it")
    text = _laid_out(HEAD + body.replace("{c}", " " + run) + TAIL, "postgres", preset)
    assert text.count(run) == body.count("{c}")


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("body", BEFORE)
def test_a_comment_before_a_statement_on_its_row(body, preset, dialect):
    text = _laid_out(HEAD + body + TAIL, dialect, preset).lower()
    for word in ("delete from t", "truncate t", "x int", "y int"):
        assert (f"/* c */ {word}" in body) == (f"/* c */ {word}" in text)


@pytest.mark.parametrize("after", [
    "select 1", "exec p", "update t set a = 1", "with x as (select 1 a) select a from x",
    "if exists (select 1 from t) select 2", "kill 5", "lbl:\nselect 1", "drop table x"])
def test_a_statement_after_a_dropped_column_named_like_an_object(after):
    text = _laid_out(f"alter table t drop Search\n{after}\n", "tsql")
    assert text.startswith("ALTER TABLE t DROP Search\n")


def test_comments_on_both_sides_of_distinct_are_named():
    for sql in ("select -- c\ndistinct -- d\na, b from t;",
                "select -- c\ndistinct on (a, -- d\nb) a, b from t;"):
        result = format_sql(sql, "postgres", preset_style("compact"))
        assert result.text == sql
        assert "comments before and after DISTINCT" in result.warnings[0]


def test_a_nested_comment_keeps_a_cte_with_its_query():
    sql = "set nocount on\nwith q /* a /* n */ b */ as (select a from t) select * from q"
    result = format_sql(sql, "tsql", preset_style("compact"))
    assert result.text.endswith("with q /* a /* n */ b */ as (select a from t) select * from q")
    assert result.warnings


def test_nested_comments_are_read_in_no_time():
    start = time.perf_counter()
    format_sql("with " + "/* a /* b */ c */ " * 60 + "-" * 80 + "\nx y;", "tsql")
    assert time.perf_counter() - start < 5


@pytest.mark.parametrize("first", ["add c int", "drop df_x", "drop Search"])
@pytest.mark.parametrize("drop", ["table if exists x", "view if exists dbo.v", "table x",
                                  "procedure p"])
@pytest.mark.parametrize("around", [("", ""), ("begin\n", "\nend"),
                                    ("create procedure p as\nbegin\n", "\nend")])
def test_a_drop_of_an_object_after_alter_table_stays_a_statement(first, drop, around):
    sql = f"{around[0]}alter table t {first}\ndrop {drop}\nselect a from t{around[1]}"
    rows = [r.strip() for r in _laid_out(sql, "tsql").lower().split("\n")]
    assert f"alter table t {first}".lower() in rows
    assert f"drop {drop}" in rows
    assert "select a" in rows


@pytest.mark.parametrize(("a", "b"), [
    ("select x /* c */, loop from t", "select x, /* c */ loop from t"),
    ("select 1 where a /* c */\nand then", "select 1 where a and /* c */ then"),
])
def test_a_comment_does_not_cross_a_separator_before_then_or_loop(a, b):
    assert not comments_equal(a, b, "postgres")


@pytest.mark.parametrize("statement", [
    "select case when a = 1 /* c */\n then 1\n else 2 end into x from t;",
    "select case when a = 1 /* c */\n then 1\n else 2 end from t;",
])
@pytest.mark.parametrize("indent", ["", "  ", "        "])
def test_the_rows_after_a_comment_do_not_drift_in_a_body(statement, indent):
    _laid_out(HEAD + f"begin\n{indent}{statement}\nend;" + TAIL, "postgres")


def test_a_nested_comment_before_a_declaration_is_named():
    result = format_sql(HEAD + "declare /* a /* b */ c integer */ x integer;\nbegin\n  return a;"
                        "\nend;" + TAIL, "postgres", preset_style("compact"))
    assert result.warnings


@pytest.mark.parametrize("statement", [
    "set enable_memoize to off;", "set local jit = off;",
    "create temp table z as select a /* c */, b from t;", "alter table t drop /* c */ c;",
    "select a from t;",
])
@pytest.mark.parametrize("before", ["", "\n\n", "-- c\n", "select 1;\n"])
def test_an_indented_statement_reads_as_one_at_the_margin(statement, before):
    flush = _laid_out(before + statement, "postgres")
    assert _laid_out(f"{before}    {statement}", "postgres") == flush


@pytest.mark.parametrize("statement", [
    "create temp table z as select a /* c */, b from t;", "alter table t drop /* c */ c;",
    "alter table t\n-- c\ndrop c;", "create table x (a int, b int)\n  with -- c\n(fillfactor=70);",
    "create temp table x () with (oids /* a */ /* b */\n= false);",
    "select -- c\ncount(*) from t;  -- 65", "select /* a */ /* b */\ncount(*) from t;  -- 65",
])
@pytest.mark.parametrize("indent", ["", "  ", "        ", "\t"])
@pytest.mark.parametrize("preset", ["compact", "dbt", "gitlab", "house", "river", "trailing"])
def test_a_statement_in_a_body_reads_as_one_at_the_margin(statement, indent, preset):
    style = preset_style(preset)
    at_margin = format_sql(HEAD + f"begin\n{statement}\nend;" + TAIL, "postgres", style)
    rows = statement.replace("\n", "\n" + indent)
    result = format_sql(HEAD + f"begin\n{indent}{rows}\nend;" + TAIL, "postgres", style)
    assert not result.warnings, result.warnings
    assert result.text == at_margin.text
    assert format_sql(result.text, "postgres", style).text == result.text


def test_a_string_over_rows_keeps_its_rows_when_the_indent_comes_off():
    text = "'x\n      y'"
    sql = HEAD + f"begin\n    insert into t /* c */\n    select {text};\nend;" + TAIL
    assert text in _laid_out(sql, "postgres")


@pytest.mark.parametrize("comment", ["-- c\n", "/* c */\n", "/* a */ /* b */\n"])
def test_a_first_row_under_its_own_comment_wraps(comment):
    call = "f(" + ", ".join(f"'{letter * 40}'" for letter in "abcd") + ")"
    rows = _laid_out(f"select {comment}{call};", "postgres").split("\n")
    assert max(map(len, rows)) < 121


def test_the_rows_after_a_comment_do_not_drift_in_a_returned_query():
    _laid_out("create function dbo.f (@id int)\nreturns table\nas\nreturn (\n\tselect a.k /* a */\n"
              "as b, a.v as v1\n\tfrom a)", "tsql")


@pytest.mark.parametrize("indent", ["", "  ", "        ", "\t"])
@pytest.mark.parametrize("style", [{}, {"indent_style": "tabs"}, {"body_indent": 4}])
@pytest.mark.parametrize("rows", ["SELECT a\n     , b\nFROM t", "SELECT a -- c\n     , b\nFROM t"])
def test_a_returned_query_moves_to_its_column_however_it_was_indented(rows, indent, style):
    style = dataclasses.replace(preset_style("compact"), **style)
    head = "CREATE FUNCTION f()\nRETURNS TABLE\nAS\nRETURN (\n"
    texts = {format_sql(head + "\n".join(pad + row for row in rows.split("\n")) + "\n)", "tsql",
                        style).text for pad in (indent, "")}
    assert len(texts) == 1
    text = texts.pop()
    step = "\t" if style.indent_style == "tabs" else " " * style.body_step
    assert f"\n{step}SELECT a" in text
    assert format_sql(text, "tsql", style).text == text


def test_a_string_over_rows_in_a_returned_query_keeps_its_text():
    text = _laid_out("create function f() returns table as return (\n    select 'x\n      y' as a, "
                     "b from t)", "tsql")
    assert "SELECT 'x\n      y' AS a" in text


@pytest.mark.parametrize("before", ["", "\n", "\t", "\n\t", "/* c */ ", "/* c */\n\t", "-- c\n  "])
def test_the_guard_reads_a_kept_statement_at_any_indent(before):
    """The finished file is held to the guard again (tools/differential.py), as written."""
    sql = before + "CREATE STATISTICS [St] ON [p].[D]([Es], [Ed])"
    style = preset_style("dbt")
    text = format_sql(sql, "tsql", style).text
    assert text.endswith("create statistics [St] on [p].[D]([Es], [Ed])")
    trees = sqlglot.parse(sql, read="tsql")
    assert tokenguard.first_change(sql, text, "tsql", style, trees) is None
    assert tokenguard.first_change(sql, text.replace("[St]", "[st]"), "tsql", style, trees)


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("fold", [str.lower, str.upper])
@pytest.mark.parametrize("query", [
    "return (select max(a) /* m */\n\tfrom t\n\t)", "return (select max(a)\n    from t\n    )",
    "return (select max(a) -- m\n  from t)", "return (\nselect max(a)\nfrom t\n)",
    "return (select max(a) from t)"])
def test_a_returned_query_that_only_needs_its_case_is_laid_out_at_once(query, fold, preset):
    head = "create function dbo.f (@a int) returns int as begin\n declare @x int\n "
    rows = _laid_out(fold(head + query + "\nend\n"), "tsql", preset).lower().split("\n")
    assert [row.strip() for row in rows].count("return (") == 1
