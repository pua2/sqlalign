"""The token guard holds on its own: a name spelled like a keyword is never recased,
and the keywords it knows are a fixed list, not whatever sqlglot's source quotes.

Every pair here is rejected by `tokenguard.first_change`, the token check alone:
`ast_equal` is not called, so these hold even where the tree comparison would not
see the change.
"""
import hashlib

import pytest
import sqlglot

from sqlalign import keywords, tokenguard
from sqlalign.casing import parse_dialect
from sqlalign.style import HOUSE

PROC = "create function f() returns void language plpgsql as $$ begin {} end $$;"


def change(before: str, after: str, dialect: str) -> str | None:
    trees = sqlglot.parse(before, read=parse_dialect(dialect))
    return tokenguard.first_change(before, after, dialect, HOUSE, trees)


# (dialect, input, output): each respells a name as the keyword-case style would
# respell a keyword. All of them are meaning changes.
NAMES = [
    ("snowflake", "select v:name from t", "select v:NAME from t"),
    ("databricks", "select v:name from t", "select v:NAME from t"),
    ("snowflake", "select v:a.date from t", "select v:a.DATE from t"),
    ("tsql", "select @Date", "select @DATE"),
    ("tsql", "exec p @Mode = 1", "exec p @MODE = 1"),
    ("tsql", "declare @Key int", "declare @KEY int"),
    ("tsql", "select cast(a as Name)", "select cast(a as NAME)"),
    ("postgres", PROC.format("Name := 'x';"), PROC.format("NAME := 'x';")),
    ("postgres", PROC.format("if Level > 1 then null; end if;"),
     PROC.format("if LEVEL > 1 then null; end if;")),
    ("postgres", PROC.format("if Count > 1 then null; end if;"),
     PROC.format("if COUNT > 1 then null; end if;")),
    ("postgres", PROC.format("declare Total int; begin Total := 1;"),
     PROC.format("declare TOTAL int; begin TOTAL := 1;")),
    ("postgres", PROC.format("for Item in select 1 loop null; end loop;"),
     PROC.format("for ITEM in select 1 loop null; end loop;")),
]


@pytest.mark.parametrize(("dialect", "before", "after"), NAMES)
def test_a_name_is_never_recased_whatever_it_is_spelled_like(dialect, before, after):
    assert change(before, after, dialect) is not None


@pytest.mark.parametrize(("dialect", "before", "after"), [
    ("postgres", "select a from t where b between 1 and 2 order by a",
     "SELECT a FROM t WHERE b BETWEEN 1 AND 2 ORDER BY a"),
    ("postgres", "select sum(a) over (order by b rows between unbounded preceding and current row)",
     "SELECT SUM(a) OVER (ORDER BY b ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)"),
    ("tsql", "set nocount on", "SET NOCOUNT ON"),
    ("snowflake", "select v:name::string from t", "SELECT v:name::STRING FROM t"),
    ("postgres", PROC.format("if x > 1 then null; end if;"),
     PROC.format("IF x > 1 THEN NULL; END IF;")),
])
def test_a_keyword_is_still_recased(dialect, before, after):
    assert change(before, after, dialect) is None


COMMON_IDENTIFIERS = ["NAME", "TYPE", "VALUE", "LEVEL", "DATA", "KEY", "TEXT", "ROLE", "COMMENT",
                      "SOURCE", "TARGET", "DATE", "COUNT"]


@pytest.mark.parametrize("dialect", sorted(keywords.KEYWORDS))
def test_a_common_identifier_is_not_a_keyword(dialect):
    assert not set(COMMON_IDENTIFIERS) & keywords.KEYWORDS[dialect]


@pytest.mark.parametrize("dialect", sorted(keywords.KEYWORDS))
def test_the_grammar_words_the_formatter_cases_are_keywords(dialect):
    expected = {"SELECT", "FROM", "WHERE", "ROWS", "UNBOUNDED", "PRECEDING", "FOLLOWING",
                "RETURNS", "LANGUAGE", "BEGIN", "END", "IF"}
    assert expected <= keywords.KEYWORDS[dialect]


@pytest.mark.parametrize("dialect", sorted(keywords.KEYWORDS))
def test_the_words_of_a_body_statement_are_in_no_keyword_set(dialect):
    # `RAISE`, `PERFORM`, `EXIT` are keywords by their place in a `$$` body's statement
    # (`sqlalign.bodycase`), never by their spelling (#329).
    body_words = {"RAISE", "NOTICE", "PERFORM", "ASSERT", "ELSIF", "ELSEIF", "EXIT", "FOREACH",
                  "DIAGNOSTICS", "CONSTANT", "ROWTYPE", "REVERSE", "SLICE", "RECORD"}
    assert not body_words & keywords.KEYWORDS[dialect]


# The sets are checked in, so they cannot move with the installed sqlglot. This pins
# them: the same size and the same words under 30.14 and under the newest release is
# this one constant. Regenerating them (`tools/gen_keywords.py`) is a reviewed change,
# and updates this table with it.
PINNED = {
    "databricks": (775, "b0ff4d94"),
    "postgres": (790, "dc591be2"),
    "redshift": (801, "60b73ed1"),
    "snowflake": (825, "6232482e"),
    "tsql": (884, "8a70b16d"),
}


def _digest(words) -> str:
    return hashlib.sha256(" ".join(sorted(words)).encode()).hexdigest()[:8]


@pytest.mark.parametrize("dialect", sorted(PINNED))
def test_the_keyword_set_is_the_checked_in_one(dialect):
    size, digest = PINNED[dialect]
    assert (len(keywords.KEYWORDS[dialect]), _digest(keywords.KEYWORDS[dialect])) == (size, digest)


def test_the_guard_reads_no_sqlglot_source_at_run_time(monkeypatch):
    import inspect

    def refuse(*args, **kwargs):
        raise AssertionError("the guard read a source file")

    monkeypatch.setattr(inspect, "getsource", refuse)
    monkeypatch.setattr(inspect, "getsourcefile", refuse)
    assert change("select a from t where b = 1", "SELECT a FROM t WHERE b = 1",
                  "postgres") is None
    assert not hasattr(tokenguard, "inspect")


# A name spelled like a built-in function is not recased where the parse cannot say it is a
# call or a bare built-in value: after `AS` or `::`, as a type or an argument name, after
# `COLLATE` and the commands that name an object, and a table name that is not a call.
BUILT_IN_NAMES = [
    ("tsql", "select cast(a as Count)", "select cast(a as COUNT)"),
    ("tsql", "select a::Count", "select a::COUNT"),
    ("tsql", "select convert(Count, a)", "select convert(COUNT, a)"),
    ("tsql", "declare @x Count", "declare @x COUNT"),
    ("snowflake", "select f(Max => 1)", "select f(MAX => 1)"),
    ("databricks", "select f(Max => 1)", "select f(MAX => 1)"),
    ("postgres", "select a from t order by a collate Max",
     "select a from t order by a collate MAX"),
    ("postgres", "prepare Count as select 1", "prepare COUNT as select 1"),
    ("postgres", "execute Count", "execute COUNT"),
    ("postgres", "vacuum Count", "vacuum COUNT"),
    ("postgres", "select a from Count", "select a from COUNT"),
    ("postgres", PROC.format("declare v date(Max);"), PROC.format("declare v date(MAX);")),
    ("postgres", PROC.format("declare v text(Max);"), PROC.format("declare v text(MAX);")),
    ("postgres", PROC.format("declare v numeric(Max);"), PROC.format("declare v numeric(MAX);")),
    ("postgres", PROC.format("declare v char(Max);"), PROC.format("declare v char(MAX);")),
]


BUILT_IN_NAMES += [
    ("tsql", "create table t (a Count)", "create table t (a COUNT)"),
    ("tsql", "declare @t table (a Count)", "declare @t table (a COUNT)"),
    ("tsql", "create function f() returns @t table (a Count) as begin return end",
     "create function f() returns @t table (a COUNT) as begin return end"),
    ("tsql", "create function f(@p Count) returns Count as begin return 1 end",
     "create function f(@p COUNT) returns COUNT as begin return 1 end"),
    ("tsql", "create function f(@p int) returns Count as begin return 1 end",
     "create function f(@p int) returns COUNT as begin return 1 end"),
    ("postgres", "create function f(p Count) returns Count language sql as 'select 1'",
     "create function f(p COUNT) returns COUNT language sql as 'select 1'"),
    ("postgres", "create function f(p int) returns Count language sql as 'select 1'",
     "create function f(p int) returns COUNT language sql as 'select 1'"),
    ("snowflake", "alter table t alter column a type Count",
     "alter table t alter column a type COUNT"),
    ("databricks", "alter table t alter column a type Count",
     "alter table t alter column a type COUNT"),
    ("redshift", "alter table t alter column a type Count",
     "alter table t alter column a type COUNT"),
    ("tsql", "alter table t alter column a Count", "alter table t alter column a COUNT"),
    ("snowflake", "create type x as (a Count)", "create type x as (a COUNT)"),
    ("databricks", "create type x as (a Count)", "create type x as (a COUNT)"),
    ("tsql", "create type x as table (a Count)", "create type x as table (a COUNT)"),
    # a built-in function table call that is not a table-valued one keeps its case
    ("tsql", "select a from Crc32(1)", "select a from CRC32(1)"),
    ("tsql", "select a from Isnull(1)", "select a from ISNULL(1)"),
    ("tsql", "select a from User(1)", "select a from USER(1)"),
    ("snowflake", "select a from Hash(1)", "select a from HASH(1)"),
    ("redshift", "select a from Hash(1)", "select a from HASH(1)"),
    # in a body, `Max` that is a parameter or a local is a name
    ("postgres", "create function f(Max int) returns void language plpgsql as $$ begin "
     "declare v varchar(Max); end $$;",
     "create function f(Max int) returns void language plpgsql as $$ begin "
     "declare v varchar(MAX); end $$;"),
    ("postgres", PROC.format("declare Max int; v varchar(Max);"),
     PROC.format("declare Max int; v varchar(MAX);")),
]


@pytest.mark.parametrize(("dialect", "before", "after"), BUILT_IN_NAMES)
def test_a_name_spelled_like_a_built_in_is_not_recased(dialect, before, after):
    assert change(before, after, dialect) is not None


@pytest.mark.parametrize(("dialect", "before", "after"), [
    ("tsql", "declare @s nvarchar(max)", "declare @s NVARCHAR(MAX)"),
    ("tsql", "select cast(a as varchar(max))", "select CAST(a AS VARCHAR(MAX))"),
    ("redshift", "create table t (a varchar(max))", "CREATE TABLE t (a VARCHAR(MAX))"),
    ("redshift", "select sysdate", "select SYSDATE"),
    ("tsql", "select a from string_split(@s, ',') q", "select a from STRING_SPLIT(@s, ',') q"),
    ("postgres", PROC.format("declare v varchar(max);"), PROC.format("declare v varchar(MAX);")),
    ("tsql", "select a from openquery(s, 'x')", "select a from OPENQUERY(s, 'x')"),
    ("postgres", "select a from generate_series(1, 2) g", "select a from GENERATE_SERIES(1, 2) g"),
    ("postgres", "select a from unnest(b) u", "select a from UNNEST(b) u"),
])
def test_a_built_in_is_still_recased_where_the_parse_knows(dialect, before, after):
    assert change(before, after, dialect) is None


# A raw command at the top level that fits a shape of its own: only its shape's keywords
# may change case, the guard alone (#329).
@pytest.mark.parametrize("before, after", [
    ("vacuum Comment;", "VACUUM COMMENT;"),
    ("truncate Comment;", "TRUNCATE COMMENT;"),
    ("comment on table Comment is 'x';", "COMMENT ON TABLE COMMENT IS 'x';"),
])
def test_a_raw_command_keeps_its_names_in_the_guard_alone(before, after):
    assert change(before, after, "postgres") is not None


@pytest.mark.parametrize("before, after", [
    ("vacuum Comment;", "VACUUM Comment;"),
    ("explain (costs off) select corr(a, a) from t;",
     "EXPLAIN (costs off)\nSELECT CORR(a, a)\nFROM t;"),
    ("explain analyze select a::regclass from t;", "EXPLAIN ANALYZE\nSELECT a::REGCLASS\nFROM t;"),
])
def test_a_raw_command_is_cased_where_its_shape_or_its_query_says(before, after):
    assert change(before, after, "postgres") is None


def test_an_explained_query_keeps_its_names_in_the_guard_alone():
    assert change("explain select Comment from t;", "EXPLAIN\nSELECT COMMENT\nFROM t;",
                  "postgres") is not None


@pytest.mark.parametrize("sql", ["alter table t drop c;", "alter table t drop column c;"])
def test_a_statement_with_a_raw_part_inside_it_is_not_raw_text(sql):
    """Only a statement that is raw text as a whole is held to its shape: `ALTER TABLE ...`
    whose tail sqlglot cannot read is still an `ALTER`, and its keyword may be cased. (Newer
    sqlglot reads `drop c` and declines it for a different reason, which is not this guard's.)"""
    from sqlalign.formatter import format_sql

    result = format_sql(sql, "postgres", HOUSE)
    assert not [d for d in result.declines if d.reason.startswith("token changed")], result.declines
