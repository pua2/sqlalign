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
                "RETURNS", "LANGUAGE", "BEGIN", "END", "IF", "ELSIF", "RAISE"}
    assert expected <= keywords.KEYWORDS[dialect]


# The sets are checked in, so they cannot move with the installed sqlglot. This pins
# them: the same size and the same words under 30.14 and under the newest release is
# this one constant. Regenerating them (`tools/gen_keywords.py`) is a reviewed change,
# and updates this table with it.
PINNED = {
    "databricks": (790, "dc9bd545"),
    "postgres": (805, "025d7af3"),
    "redshift": (816, "ada18b6b"),
    "snowflake": (840, "889f749c"),
    "tsql": (898, "c24b3eb9"),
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
