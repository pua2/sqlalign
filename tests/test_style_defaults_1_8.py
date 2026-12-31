"""The 1.8 style defaults (#311): output differs from input only in whitespace and case.

Decided by the owner (2026-12-08): `<>` / `!=` and `AS` before a table alias print as
written (1.8 removed `neq_style` and `table_alias_style`, #333), a `NOT` written in front
of a predicate stays there, `LANGUAGE` stays on the side of a `$$` body it was written
on, `EXPLAIN ANALYZE SELECT` formats its SELECT, a procedure body takes a `body_indent`,
a one-line `IF ... THEN ...; END IF;` stays on one line when it fits, and one rule
decides the blank lines in a body. All SQL is generic.
"""
import pytest

from sqlalign import verbatimcase
from sqlalign.formatter import format_sql
from sqlalign.style import Style

# 1.7's body: statements flush with BEGIN, a blank line between elements, THEN on its own row.
OLD = {"body_indent": 0, "body_blank_lines": 1, "then_placement": "own_line"}


def fmt(sql, dialect="postgres", style=None):
    result = format_sql(sql, dialect, style) if style else format_sql(sql, dialect)
    assert result.warnings == [], result.warnings
    return result.text


def proc(body, tail="language plpgsql;"):
    return f"create or replace function f() returns int as $$ {body} $$ {tail}"


# ---- not-equal and a table alias's AS print as written ---------------------------------

@pytest.mark.parametrize("written", ["<>", "!="])
@pytest.mark.parametrize("dialect", ["postgres", "redshift", "tsql", "snowflake"])
def test_the_not_equal_operator_prints_as_written(written, dialect):
    out = fmt(f"select a from t where b {written} 1 and c {written} 2;", dialect)
    assert f"b {written} 1" in out and f"c {written} 2" in out
    assert fmt(out, dialect) == out


def test_a_statement_writing_both_not_equal_spellings_keeps_each():
    out = fmt("select a from t where b <> 1 and c != 2;")
    assert "b <> 1" in out and "c != 2" in out


def test_a_table_alias_keeps_the_as_it_was_written_with():
    out = fmt("select 1 from a as x join b y on y.k = x.k;")
    assert "FROM a AS x\nJOIN b y" in out


def test_a_derived_table_and_a_merge_keep_their_as():
    out = fmt("merge into a.t as target using (select 1 as id) as source "
              "on target.id = source.id when matched then update set x = 1;", "redshift")
    assert out.startswith("MERGE INTO a.t AS target\nUSING (SELECT 1 AS id) AS source\n")


def test_an_alias_without_as_stays_without_in_every_position():
    out = fmt("update orders o set n = 1 from p q where q.k = o.k;")
    assert "UPDATE orders o" in out and "FROM p q" in out


# ---- NOT written in front of a predicate stays there ----------------------------------

IN_FRONT = ["NOT b IS NULL", "NOT b IN (1, 2)", "NOT b BETWEEN 1 AND 2", "NOT b LIKE 'x%'"]
BEHIND = ["b IS NOT NULL", "b NOT IN (1, 2)", "b NOT BETWEEN 1 AND 2", "b NOT LIKE 'x%'"]


@pytest.mark.parametrize("dialect", ["postgres", "redshift", "tsql", "snowflake"])
@pytest.mark.parametrize("written", IN_FRONT + BEHIND)
def test_a_negated_predicate_keeps_its_written_form(dialect, written):
    out = fmt(f"select a from t where {written} and c = 1;", dialect)
    assert written in " ".join(out.split())
    assert fmt(out, dialect) == out


@pytest.mark.parametrize("written", ["NOT b ILIKE 'x%'", "b NOT ILIKE 'x%'",
                                     "NOT b SIMILAR TO 'x%'", "b NOT SIMILAR TO 'x%'"])
def test_ilike_and_similar_to_keep_their_written_form(written):
    for dialect in ("postgres", "redshift"):
        out = fmt(f"select a from t where {written};", dialect)
        assert written in " ".join(out.split())


def test_a_negation_in_a_case_branch_keeps_its_form():
    out = fmt("select case when not a is null then 1 when b not in (1) then 2 end from t;")
    assert "NOT a IS NULL" in out and "b NOT IN (1)" in out


def test_a_prefix_not_in_a_subquery_keeps_its_form():
    out = fmt("select a from t where not b in (select c from u);")
    assert "NOT b IN (SELECT c" in out


# ---- LANGUAGE stays where it was written -----------------------------------------------

def test_language_written_after_the_body_stays_after():
    out = fmt(proc("begin delete from t; end;"))
    assert out.endswith("$$\nLANGUAGE plpgsql;\n") or out.endswith("$$\nLANGUAGE plpgsql;")
    assert fmt(out) == out


def test_language_written_before_the_body_stays_before():
    out = fmt("create or replace function f() returns int language plpgsql as $$ "
              "begin delete from t; end; $$;")
    assert "LANGUAGE plpgsql\nAS $$" in out
    assert fmt(out) == out


def test_each_property_stays_on_its_side_of_the_body():
    out = fmt("create function f() returns int stable as $$ select 1 $$ language sql;")
    assert "RETURNS INT\nSTABLE\nAS $$" in out and out.rstrip().endswith("$$\nLANGUAGE sql;")


# ---- EXPLAIN formats its SELECT ----------------------------------------------------------

def test_explain_analyze_formats_the_select():
    out = fmt("explain analyze select a, b from t where c = 1 and d = 2;")
    assert out == "EXPLAIN ANALYZE\nSELECT a\n     , b\nFROM t\nWHERE c = 1\n  AND d = 2;"
    assert fmt(out) == out


def test_explain_keeps_its_option_list_as_written_and_cases_its_words():
    out = fmt("explain (analyze, buffers) select a from t;", style=Style(keyword_case="lower"))
    assert out == "explain (analyze, buffers)\nselect a\nfrom t;"


def test_explain_of_a_statement_that_declines_stays_as_written():
    sql = "explain analyze select * from t pivot (sum(x) for y in (1, 2)) p;"
    assert format_sql(sql, "postgres").text == sql


# ---- body_indent and the one-line IF ----------------------------------------------------

BODY = ("create or replace function f() returns int language plpgsql as $$ begin "
        "delete from t where a = 1; if x is null then x := 0; end if; return 1; end; $$;")


def test_a_body_statement_is_one_step_in_from_begin_by_default():
    out = fmt(BODY)
    assert "\nBEGIN\n  DELETE FROM t\n  WHERE a = 1;\n" in out
    assert "\nBEGIN\n\nDELETE FROM t\nWHERE a = 1;\n" in fmt(BODY, style=Style(**OLD))


def test_body_indent_moves_the_statements_in():
    out = fmt(BODY, style=Style(body_indent=4))
    assert "\nBEGIN\n    DELETE FROM t\n    WHERE a = 1;\n" in out
    assert "    IF x IS NULL THEN x := 0; END IF;" in out
    assert fmt(out, style=Style(body_indent=4)) == out


def test_a_one_line_if_stays_on_one_line_when_it_fits():
    out = fmt(BODY)
    assert "\n  IF x IS NULL THEN x := 0; END IF;\n" in out
    assert fmt(out) == out


def test_a_one_line_if_that_does_not_fit_is_laid_out_on_three_lines():
    narrow = Style(width=type(Style().width)(width=20, grace=0, floor=0))
    out = fmt(BODY, style=narrow)
    assert "  IF x IS NULL THEN\n    x := 0;\n  END IF;" in out
    assert "IF x IS NULL\n  THEN x := 0;\nEND IF;" in fmt(BODY, style=Style(
        width=type(Style().width)(width=20, grace=0, floor=0), **OLD))


def test_an_if_written_on_several_lines_is_laid_out_on_three():
    out = fmt("create function f() returns int language plpgsql as $$ begin\n"
              "if x is null then\n x := 0;\nend if; return 1; end; $$;")
    assert "  IF x IS NULL THEN\n    x := 0;\n  END IF;" in out


def test_an_if_with_an_else_is_never_joined():
    sql = proc("begin if x then y := 1; else y := 2; end if; end;")
    assert "  IF x THEN\n    y := 1;\n  ELSE\n    y := 2;\n  END IF;" in fmt(sql)
    assert "IF x\n  THEN y := 1;\n  ELSE" in fmt(sql, style=Style(**OLD))


# ---- one rule for tab-indented bodies -----------------------------------------------------

KEPT = ("create function dbo.f (@a int) returns int as begin\n declare @x int\n"
        " return (select max(a) /* m */\n\tfrom t\n\t)\nend\n")


def test_a_tab_in_a_kept_statement_is_one_body_indent():
    out = fmt(KEPT, "tsql")
    assert "\t" not in out and "\n  RETURN (\n    SELECT MAX(a) /* m */\n    FROM t\n  )\n" in out
    assert fmt(out, "tsql") == out


def test_the_tab_width_is_the_body_indent_when_set():
    out = fmt(KEPT, "tsql", Style(body_indent=4))
    assert "\t" not in out and (
        "\n    RETURN (\n        SELECT MAX(a) /* m */\n        FROM t\n    )\n" in out)
    assert fmt(out, "tsql", Style(body_indent=4)) == out


def test_a_tab_inside_a_string_is_not_touched():
    body = "create procedure dbo.p as\nbegin\n\tselect 'a\n\tb' as c\nend\n"
    assert "'a\n\tb'" in fmt(body, "tsql")


# ---- R17: the blank lines in a body ------------------------------------------------------

@pytest.mark.parametrize("sql,expected", [
    # two statements, one multi-line: a blank line between
    ("create procedure dbo.p as\nbegin\nselect 1 as a\nupdate t set a = 1 where b = 2\nend\n",
     "  SELECT 1 AS a\n\n  UPDATE t\n"),
    # a multi-line statement before an IF: a blank line between
    ("create procedure dbo.p as\nbegin\nupdate t set a = 1 where b = 2\nif @a = 1 return\nend\n",
     "  WHERE b = 2\n\n  IF @a = 1\n"),
    # two one-line statements: none
    ("create procedure dbo.p as\nbegin\nselect 1 as a\nselect 2 as b\nend\n",
     "  SELECT 1 AS a\n  SELECT 2 AS b\n"),
    # a label travels with the statement after it
    ("create procedure dbo.p as\nbegin\nupdate t set a = 1 where b = 2\nfail:\n"
     "select 2 as a\nend\n",
     "  WHERE b = 2\n\n  fail:\n  SELECT 2 AS a\n"),
])
def test_blank_lines_in_a_body(sql, expected):
    out = fmt(sql, "tsql")
    assert expected in out
    assert fmt(out, "tsql") == out


# ---- a comma before LATERAL moves with comma_position ------------------------------------

def test_a_lateral_subquery_takes_the_trailing_comma():
    sql = ("select o.id, l.x from orders o, lateral (select x from items i "
           "where i.o = o.id order by x limit 1) l, lateral unnest(o.tags) e;")
    out = fmt(sql, style=Style(comma_position="trailing"))
    assert "o,\n     LATERAL (SELECT x" in out
    assert ") l,\n     LATERAL UNNEST(o.tags) e;" in out
    assert fmt(out, style=Style(comma_position="trailing")) == out


# ---- review follow-ups (#327) ----------------------------------------------------------

def tsql_body(body):
    return format_sql(f"create procedure dbo.p as\nbegin\n{body}\nend\n", "tsql")


def test_a_tab_in_a_statement_kept_in_place_is_spaces_too():
    result = tsql_body(
        "\tSET NOCOUNT ON;\n\tFETCH NEXT FROM c\n\t\tINTO @a, @b;\n\tSELECT a\n\tFROM t;")
    assert "\t" not in result.text
    assert "  FETCH NEXT FROM c\n    INTO @a, @b;" in result.text
    assert format_sql(result.text, "tsql").text == result.text


def test_a_tab_inside_a_kept_literal_survives_the_exact_path():
    result = tsql_body("\tRAISERROR('x\n\ty', 16,\n\t\t1);")
    assert "'x\n\ty'" in result.text
    assert "\n    1);" in result.text


def test_a_label_stays_with_the_statement_after_it_whatever_came_before():
    one_line = tsql_body("select 1 as a\nfail:\nupdate t set a = 1 where b = 2").text
    assert "SELECT 1 AS a\n\n  fail:\n  UPDATE t" in one_line
    short = tsql_body("select 1 as a\nfail:\nselect 3 as c").text
    assert "SELECT 1 AS a\n  fail:\n  SELECT 3 AS c" in short


def test_explain_puts_its_query_on_its_own_line():
    out = fmt("explain analyze select a, b from t")
    assert out == "EXPLAIN ANALYZE\nSELECT a\n     , b\nFROM t"
    assert fmt(out) == out


def test_a_long_explain_option_list_does_not_push_the_query_out():
    out = fmt("EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) SELECT long_column_name_total, b FROM t;")
    assert out.startswith(
        "EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)\nSELECT long_column_name_total\n")


@pytest.mark.parametrize("params,tail,expect", [
    ("language text", "language plpgsql;", "$$\nLANGUAGE plpgsql;"),
    ("stable int", "language plpgsql stable;", "$$\nLANGUAGE plpgsql\nSTABLE;"),
])
def test_a_parameter_named_like_a_property_does_not_move_it(params, tail, expect):
    out = fmt(f"create function f({params}) returns int as $$ begin return 1; end; $$ {tail}")
    assert expect in out
    assert fmt(out) == out


def test_returns_written_after_the_body_stays_after_it():
    out = fmt(
        "create function f(a int) as $$ begin return 1; end; $$ language plpgsql returns int;")
    assert out.endswith("$$\nLANGUAGE plpgsql\nRETURNS INT;")


def test_a_one_line_if_keeps_its_trailing_comment_on_the_line():
    out = fmt(proc("begin\nif a then return 1; end if; -- c\nend;"))
    assert "IF a THEN RETURN 1; END IF; -- c" in out


def test_a_block_comment_before_end_if_is_not_a_decline():
    out = fmt(proc("begin if a then return 1; /* c */ end if; end;"))
    assert "  /* c */\n  END IF;" in out
    assert fmt(out) == out


# ---- casing (#311, after #309) ---------------------------------------------------------

@pytest.mark.parametrize("dialect,sql,upper,lower", [
    ("redshift", "alter table a.b owner to reporting;",
     "ALTER TABLE a.b OWNER TO reporting;", "alter table a.b owner to reporting;"),
    ("postgres", "Lock Table t in share mode nowait;",
     "LOCK TABLE t IN SHARE MODE NOWAIT;", "lock table t in share mode nowait;"),
    ("postgres", "alter table t replica identity full;",
     "ALTER TABLE t REPLICA IDENTITY FULL;", "alter table t replica identity full;"),
    ("redshift", "vacuum full sales;", "VACUUM FULL sales;", "vacuum full sales;"),
    ("tsql", "fetch next from c into @a", "FETCH NEXT FROM c INTO @a", "fetch next from c into @a"),
    ("tsql", "raiserror('x', 16, 1) with nowait", "RAISERROR('x', 16, 1) WITH NOWAIT",
     "raiserror('x', 16, 1) with nowait"),
    ("tsql", "waitfor delay '00:00:01'", "WAITFOR DELAY '00:00:01'", "waitfor delay '00:00:01'"),
])
def test_a_statement_kept_as_written_takes_keyword_case(dialect, sql, upper, lower):
    assert fmt(sql, dialect) == upper
    assert fmt(sql, dialect, Style(keyword_case="lower")) == lower
    assert fmt(upper, dialect, Style(keyword_case="lower")) == lower


@pytest.mark.parametrize("sql,case,expected", [
    ("lock table Comment, Session in share mode;", "lower",
     "lock table Comment, Session in share mode;"),
    ("LOCK TABLE Comment IN SHARE MODE;", "upper", "LOCK TABLE Comment IN SHARE MODE;"),
    ("vacuum Full;", "upper", "VACUUM FULL;"),
    ("alter table Only owner to Reader;", "upper", "ALTER TABLE Only OWNER TO Reader;"),
    ("alter table Public.Orders owner to Reader;", "lower",
     "alter table Public.Orders owner to Reader;"),
])
def test_casing_a_kept_statement_never_touches_a_name(sql, case, expected):
    assert fmt(sql, "postgres", Style(keyword_case=case)) == expected


def test_a_kept_statement_with_a_comment_keeps_it_exactly():
    assert fmt("-- Lock It\nlock table t in share mode; -- Done", "postgres") == (
        "-- Lock It\nLOCK TABLE t IN SHARE MODE; -- Done")


def test_lower_keyword_case_formats_a_procedure_with_an_output_parameter():
    result = format_sql("CREATE PROCEDURE dbo.p @a INT OUTPUT AS SELECT 1\n", "tsql",
                        Style(keyword_case="lower"))
    assert result.warnings == []
    assert result.text.startswith("create procedure dbo.p @a int output as")


def test_foreign_key_is_lowered_on_the_first_run():
    sql = ("ALTER TABLE p.H ADD CONSTRAINT\n\tFK_X FOREIGN KEY\n\t(ID) REFERENCES p.P\n\t(ID)\n"
           "\t\tON UPDATE CASCADE\n\t\tON DELETE CASCADE\n")
    style = Style(keyword_case="lower", comma_position="trailing")
    once = fmt(sql, "tsql", style)
    assert "FOREIGN" not in once and "foreign key" in once
    assert fmt(once, "tsql", style) == once


def test_returns_numeric_is_idempotent_under_lower():
    sql = ("CREATE OR REPLACE FUNCTION f(a INT)\nRETURNS NUMERIC LANGUAGE plpgsql AS $$ DECLARE v "
           "NUMERIC; BEGIN RETURN v; END; $$;")
    once = fmt(sql, "postgres", Style(keyword_case="lower"))
    assert "returns numeric" in once
    assert fmt(once, "postgres", Style(keyword_case="lower")) == once


# ---- review of the casing (#327): a name is never a keyword, a statement is all or none ----

NAME_AFTER_VERB = ["exec Print @x", "open Open", "close Print", "goto Kill", "exec Use", "exec Set",
                   "deallocate Revert", "fetch next from Print into @a"]


@pytest.mark.parametrize("sql", NAME_AFTER_VERB)
def test_a_name_after_a_verb_is_one_statement_and_keeps_its_case(sql):
    verb, name = sql.split()[0], sql.split()[1] if sql.split()[1] != "next" else "Print"
    out = fmt(sql, "tsql")
    assert out.split()[0] == verb.upper() and (name in out)
    assert format_sql(sql, "tsql").outcomes == ("verbatim",)
    assert fmt(sql, "tsql", Style(keyword_case="lower")) == sql.replace(verb, verb.lower())


def test_a_name_after_exec_in_a_body_stays_on_the_exec_line():
    out = fmt("create procedure dbo.p as\nbegin\nexec Print @x\nend\n", "tsql")
    assert "  EXEC Print @x\n" in out


@pytest.mark.parametrize("dialect,sql,expected", [
    ("redshift", "vacuum analyze Full", "VACUUM ANALYZE FULL"),
    ("tsql", "begin tran Tran", "BEGIN TRAN Tran"),
    ("tsql", "raiserror(@m,16,1) with nowait -- c", "RAISERROR(@m,16,1) WITH NOWAIT -- c"),
    ("redshift", "create role User with login", "create role User with login"),
    ("postgres", "reset all", "RESET ALL"),
    ("tsql", "deny select on t to u", "deny select on t to u"),
    ("tsql", "dbcc checkdb (x)", "dbcc checkdb (x)"),
    ("postgres", "reindex Table t", "REINDEX TABLE t"),
])
def test_a_kept_statement_is_cased_in_every_keyword_or_in_none(dialect, sql, expected):
    assert fmt(sql, dialect) == expected
    lowered = fmt(expected, dialect, Style(keyword_case="lower"))
    assert lowered.casefold() == sql.casefold()
    assert fmt(lowered, dialect) == expected


def test_the_token_guard_alone_refuses_a_kept_statement_with_a_changed_name(monkeypatch):
    """The guard sees the kept path: with it refusing everything, the text is as written."""
    from sqlalign import tokenguard
    monkeypatch.setattr(tokenguard, "first_change", lambda *a, **k: "refused")
    for dialect, sql in [("tsql", "exec dbo.p @a = 1"), ("postgres", "lock table t in share mode;"),
                         ("tsql", "print 'x'")]:
        assert fmt(sql, dialect) == sql


# One sample per shape of `verbatimcase`, keywords lower, names in mixed case: every keyword
# takes the case, including each one of a repeated group, and no name does.
SHAPES = [
    ("postgres", "lock table only Foo in share row exclusive mode nowait;",
     "LOCK TABLE ONLY Foo IN SHARE ROW EXCLUSIVE MODE NOWAIT;"),
    ("postgres", "lock Foo;", "LOCK Foo;"),
    ("redshift", "vacuum full freeze verbose analyze Foo to 75 percent boost;",
     "VACUUM FULL FREEZE VERBOSE ANALYZE Foo TO 75 PERCENT BOOST;"),
    ("redshift", "vacuum sort only;", "VACUUM SORT ONLY;"),
    ("postgres", "alter table if exists only Foo owner to Bar;",
     "ALTER TABLE IF EXISTS ONLY Foo OWNER TO Bar;"),
    ("postgres", "alter table Foo replica identity using index Ix;",
     "ALTER TABLE Foo REPLICA IDENTITY USING INDEX Ix;"),
    ("postgres", "alter table Foo replica identity full;",
     "ALTER TABLE Foo REPLICA IDENTITY FULL;"),
    ("redshift", "alter table Foo append from Bar ignoreextra;",
     "ALTER TABLE Foo APPEND FROM Bar IGNOREEXTRA;"),
    ("redshift", "create user Foo with password 'x';", "CREATE USER Foo WITH PASSWORD 'x';"),
    ("redshift", "create schema Foo authorization Bar;", "CREATE SCHEMA Foo AUTHORIZATION Bar;"),
    ("postgres", "begin work;", "BEGIN WORK;"),
    ("tsql", "rollback tran Foo", "ROLLBACK TRAN Foo"),
    ("postgres", "reset all;", "RESET ALL;"),
    ("postgres", "discard temp;", "DISCARD TEMP;"),
    ("postgres", "reindex table concurrently Foo;", "REINDEX TABLE CONCURRENTLY Foo;"),
    ("postgres", "call Foo(1, 'x');", "CALL Foo(1, 'x');"),
    ("postgres", "listen Foo;", "LISTEN Foo;"),
    ("tsql", "waitfor delay '00:00:01'", "WAITFOR DELAY '00:00:01'"),
    ("tsql", "save tran Foo", "SAVE TRAN Foo"),
    ("tsql", "use Foo", "USE Foo"),
    ("tsql", "checkpoint 5", "CHECKPOINT 5"),
    ("tsql", "open global Foo", "OPEN GLOBAL Foo"),
    ("tsql", "fetch next from global Foo into @a, @b", "FETCH NEXT FROM GLOBAL Foo INTO @a, @b"),
    ("tsql", "print 'a' + @b", "PRINT 'a' + @b"),
    ("tsql", "throw 50000, 'x', 1", "THROW 50000, 'x', 1"),
    ("tsql", "raiserror('x', 16, 1) with log, nowait, seterror",
     "RAISERROR('x', 16, 1) WITH LOG, NOWAIT, SETERROR"),
    ("tsql", "exec @rc = Foo @a = null, @b = default, @c = @d output",
     "EXEC @rc = Foo @a = NULL, @b = DEFAULT, @c = @d OUTPUT"),
]


@pytest.mark.parametrize("dialect,sample,upper", SHAPES)
def test_every_keyword_of_a_kept_statement_takes_the_case_both_ways(dialect, sample, upper):
    assert verbatimcase.recase(sample, "upper") == upper
    assert verbatimcase.recase(upper, "lower") == sample
