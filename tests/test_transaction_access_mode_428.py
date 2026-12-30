"""`READ ONLY`, `READ WRITE` and `[NOT] DEFERRABLE` of a Postgres or Redshift transaction are
keywords (#428), after `BEGIN`, `START TRANSACTION`, `SET TRANSACTION` and `SET SESSION
CHARACTERISTICS AS TRANSACTION`, at the top level and in a `$$` body.

sqlglot reads some of these as a parse error and others as raw text; those are cased by position
and every word keeps its place. A name spelled `read` or `only` keeps its case.
"""
import re
from dataclasses import replace

import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, PRESETS, preset_style

KEYWORD_CASES = ("upper", "lower", "capitalize", "preserve")
FOLD = {"upper": str.upper, "lower": str.lower, "capitalize": str.capitalize, "preserve": str}
DIALECTS = ("postgres", "redshift")
HEADS = ("begin", "begin transaction", "begin work", "start transaction", "set transaction",
         "set local transaction", "set session transaction",
         "set session characteristics as transaction")
MODES = ("read only", "read write", "deferrable", "not deferrable", "read only, deferrable",
         "isolation level serializable read only",
         "isolation level read committed, read write",
         "isolation level repeatable read, read only, not deferrable")
# `BEGIN` in a `$$` body opens a block, so the transaction statements there are the others.
BODY_HEADS = tuple(h for h in HEADS if not h.startswith("begin"))
BODY = {"postgres": "create function f() returns void as $$ begin {0} end $$ language plpgsql;\n",
        "redshift": "create procedure p() as $$ begin {0} end $$ language plpgsql;\n"}


def run(sql: str, dialect: str = "postgres", keyword_case: str = "upper", style=HOUSE):
    return format_sql(sql, dialect, replace(style, keyword_case=keyword_case))


def clean(sql: str, dialect: str = "postgres", keyword_case: str = "upper", style=HOUSE) -> str:
    out = run(sql, dialect, keyword_case, style)
    assert not out.declines and not out.warnings, (out.declines, out.warnings)
    assert run(out.text, dialect, keyword_case, style).text == out.text
    return out.text


def words(text: str) -> list[str]:
    return re.findall(r"[A-Za-z_]+", text)


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("modes", MODES)
@pytest.mark.parametrize("head", HEADS)
def test_every_mode_follows_the_keyword_case(head, modes, keyword_case, dialect):
    for sql in (f"{head} {modes};\n", f"{head.upper()} {modes.upper()};\n"):
        text = clean(sql, dialect, keyword_case)
        assert words(text) == [FOLD[keyword_case](w) for w in words(sql)], text
        assert re.sub(r"\s", "", text).lower() == re.sub(r"\s", "", sql).lower(), text


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("modes", MODES)
@pytest.mark.parametrize("head", BODY_HEADS)
def test_every_mode_in_a_body(head, modes, keyword_case, dialect):
    sql = BODY[dialect].format(f"{head} {modes};")
    text = clean(sql, dialect, keyword_case)
    expected = " ".join(FOLD[keyword_case](w) for w in words(f"{head} {modes}"))
    assert expected in " ".join(words(text)), text


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_every_preset(preset):
    style = preset_style(preset)
    sql = "start transaction isolation level serializable read only;\nselect a from t;\n"
    out = format_sql(sql, "postgres", style)
    assert not out.declines
    assert format_sql(out.text, "postgres", style).text == out.text
    first = out.text.splitlines()[0]
    assert first in ("START TRANSACTION ISOLATION LEVEL SERIALIZABLE READ ONLY;",
                     "start transaction isolation level serializable read only;"), out.text


def test_the_statement_keeps_its_comments_and_spacing():
    sql = "-- a\nstart transaction /* b */ read only; -- c\n"
    assert clean(sql) == "-- a\nSTART TRANSACTION /* b */ READ ONLY; -- c\n"


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_the_ticket_repro(keyword_case):
    sql = "begin isolation level read committed read only;\nstart transaction read only;\n"
    text = clean(sql, keyword_case=keyword_case)
    assert words(text) == [FOLD[keyword_case](w) for w in words(sql)]


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("name", ("read", "only", "write", "deferrable", "Read", "Only"))
def test_a_name_keeps_its_case(name, dialect):
    for template in ("select {0} from t;\n", "select a as {0} from t;\n", "select a from {0};\n",
                     "lock table {0};\n", "set search_path to {0};\n"):
        out = run(template.format(name), dialect)
        assert name in words(out.text), out.text


def test_a_name_beside_the_modes_keeps_its_case():
    sql = ("select read, write from t;\nstart transaction read only;\n"
           "set session characteristics as transaction read write;\nselect deferrable from t;\n")
    assert words(clean(sql)) == [
        "SELECT", "read", "write", "FROM", "t", "START", "TRANSACTION", "READ", "ONLY", "SET",
        "SESSION", "CHARACTERISTICS", "AS", "TRANSACTION", "READ", "WRITE", "SELECT",
        "deferrable", "FROM", "t"]


@pytest.mark.parametrize("name", ("Deferrable", "Only", "Read"))
def test_a_tsql_transaction_name_keeps_its_case(name):
    assert clean(f"begin tran {name};\n", "tsql") == f"BEGIN TRAN {name};\n"
    assert clean(f"begin transaction {name};\n", "tsql") == f"BEGIN TRANSACTION {name};\n"


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("keyword_case,written", (
    ("upper", "BEGIN TRAN Deferrable;\n"), ("lower", "begin tran Deferrable;\n"),
    ("capitalize", "begin tran Deferrable;\n"), ("preserve", "begin tran Deferrable;\n")))
def test_the_word_after_tran_is_a_name(keyword_case, written, dialect):
    # `TRAN` is no Postgres or Redshift syntax, so this reads as T-SQL's named transaction.
    assert run("begin tran Deferrable;\n", dialect, keyword_case).text == written


@pytest.mark.parametrize("dialect", ("databricks", "snowflake", "tsql"))
@pytest.mark.parametrize("sql", ("start transaction read only;\n", "set transaction deferrable;\n"))
def test_other_dialects_are_as_before(sql, dialect):
    assert run(sql, dialect).text == sql


@pytest.mark.parametrize("sql", (
    "start transaction read;\n", "start transaction only read;\n",
    "set transaction read only write;\n"))
def test_a_shape_that_is_not_a_mode_list_is_left_as_written(sql):
    assert run(sql).text == sql
