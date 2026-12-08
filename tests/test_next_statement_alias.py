"""A bare alias that is really the next statement's first word is declined.

T-SQL has no required `;`, so sqlglot reads `delete` in `select @rc = 0` +
newline + `delete from t` as an alias of `0`. The formatter used to write
`AS delete`, which is a syntax error. The splitter now cuts
before a statement-leading word (#248), at the top level and inside a procedure
body (#249), so the parser never sees the two as one statement. The guard is the
safety net for the places the splitter does not cut: a statement that starts with
a word it does not know. There the statement comes back as written, with a
warning that names the reason. These tests hand the guard one uncut statement,
which is what the splitter hands it in those places.
"""
import re
from dataclasses import replace
from typing import NamedTuple

import pytest

from sqlalign.formatter import attempt_statement, format_sql
from sqlalign.style import HOUSE, preset_style


def proc(body):
    """`body` as the inside of a procedure."""
    return f"create procedure dbo.p as\nbegin\n{body.rstrip()};\nend\n"


class Uncut(NamedTuple):
    text: str
    warnings: list
    declines: tuple


def uncut(sql, style=HOUSE):
    """`sql` formatted as ONE statement, as a statement the splitter did not cut."""
    attempt = attempt_statement(sql, "tsql", style, 1)
    return Uncut(attempt.text, list(attempt.warnings), attempt.declines)


REPROS = {
    "select_then_delete": "select @rc = 0\ndelete from t where a = 1\n",
    "union_then_commit": "select 1 union all select 2\ncommit\n",
    "select_then_checkpoint": "select @rc = 0\ncheckpoint\n",
}
NAMED = re.compile(r"bare alias (looks like the start of the next statement|on a later line)")
# Statement-leading and block-ending words. sqlglot reads some of them as an
# alias (and the guard declines by name) and refuses the rest outright; neither
# may ever come out as `AS <word>`.
LEADERS = [
    "delete from t", "insert into t values (1)", "update t set a = 1", "select 2",
    "merge t using u on 1 = 1 when matched then delete;",
    "with c as (select 1) select * from c", "declare @x int", "set nocount on",
    "if 1 = 1 print 'a'", "while 1 = 0 break", "exec p", "execute p", "print 'a'",
    "raiserror('a', 16, 1)", "throw 50000, 'a', 1", "return", "begin tran", "end",
    "truncate table t", "drop table t", "create table t (a int)",
    "alter table t add b int", "commit", "rollback",
]
READ_AS_ALIAS = ["delete from t", "commit", "end", "return"]


def run(sql, dialect="tsql", style=HOUSE):
    return format_sql(sql, dialect, style)


def is_named_decline(result):
    named = any(NAMED.search(w) for w in result.warnings)
    return named and result.declines[0].kind == "unsupported"


@pytest.mark.parametrize("sql", REPROS.values(), ids=REPROS.keys())
def test_repro_comes_back_byte_identical_with_a_named_warning(sql):
    result = uncut(sql)
    assert result.text == sql
    assert is_named_decline(result)


@pytest.mark.parametrize("sep", ["\n", " ", "\n    ", "\n\n-- next\n"])
@pytest.mark.parametrize("leader", LEADERS)
def test_a_statement_word_after_a_select_is_never_written_as_an_alias(leader, sep):
    sql = f"select @rc = 0{sep}{leader}\n"
    result = uncut(sql)
    assert result.text == sql
    assert result.warnings


@pytest.mark.parametrize("leader", READ_AS_ALIAS)
def test_words_sqlglot_reads_as_an_alias_are_declined_by_name(leader):
    assert is_named_decline(uncut(f"select @rc = 0\n{leader}\n"))


@pytest.mark.parametrize("sql", [
    "select a\n    total from t\n",
    "select a,\n       b\n       total from t\n",
    "select count(*)\n  n from t\n",
])
def test_an_alias_on_a_later_line_is_declined(sql):
    result = run(sql)
    assert result.text == sql
    assert is_named_decline(result)


@pytest.mark.parametrize("sql", [
    "select * from (select 1 union all select 2\ncommit) x\n",
    "with c as (select 1\ndelete) select * from c\n",
    "select (select 1\ncommit) from t\n",
])
def test_inside_subqueries_ctes_and_blocks(sql):
    result = run(sql)
    assert result.text == sql
    assert is_named_decline(result)


@pytest.mark.parametrize("case", ["lower", "upper"])
def test_the_keyword_case_styles_pass_the_statement_through_too(case):
    sql = "select @rc = 0\ndelete from t where a = 1\n"
    result = uncut(sql, style=replace(HOUSE, keyword_case=case))
    assert result.text == sql
    assert is_named_decline(result)


@pytest.mark.parametrize("dialect", ["postgres", "redshift", "snowflake", "databricks"])
def test_other_dialects_need_a_semicolon_so_the_guard_stays_out(dialect):
    for sql in ("select o open, c close from candles\n",
                "select min(d) begin, max(d) end from t\n",
                "select 1\ndelete\n", "select a\n  x from t\n"):
        assert not any(NAMED.search(w) for w in run(sql, dialect).warnings)


@pytest.mark.parametrize("dialect", ["postgres", "snowflake", "databricks"])
def test_reserved_looking_aliases_still_format_where_they_are_valid(dialect):
    assert run("select o open, c close from candles\n", dialect).text == (
        "SELECT o open\n     , c close\nFROM candles\n")
    assert not run("select min(d) begin, max(d) end from t\n", dialect).declines


@pytest.mark.parametrize("word", ["checkpoint", "reconfigure", "shutdown", "setuser", "revert",
                                  "dbcc", "deny", "dump", "load", "readtext", "writetext",
                                  "updatetext", "go", "throw"])
def test_every_reserved_word_and_starter_is_declined_as_a_bare_alias(word):
    assert is_named_decline(uncut(f"select @rc = 0 {word}\n"))
    body = f"create procedure dbo.p as\nbegin\nselect @rc = 0\n{word}\nend\n"
    out = run(body).text
    assert not re.search(rf"\bAS\s+{word}\b", out, re.IGNORECASE)
    assert run(out).text == out


@pytest.mark.parametrize("body", [
    "select @rc = 0\ndelete from t where a = 1\n",
    "select 1 union all select 2\ncommit\n",
    "select a from t\nreturn\n",
])
def test_a_procedure_body_is_cut_before_the_next_statement(body):
    """Inside a procedure the splitter cuts as it does at the top level, so the
    guard is not reached and each statement is formatted on its own."""
    result = run(proc(body))
    assert not any(NAMED.search(w) for w in result.warnings)
    assert not re.search(r"\bAS\s+(delete|commit|return)\b", result.text, re.IGNORECASE)
    assert run(result.text).text == result.text


TABLE_ALIAS = [
    "select a from t\ncommit\n",
    "delete from t\ncommit\n",
    "update t set a = 1 from t\ncommit\n",
    "select a from t, u\ncommit\n",
    "select a from t join u\ncommit\n",
    "select a from (select 1 x)\ncommit\n",
    "select a from t union all select b from u\nreturn\n",
    "insert into t select a from u\ncommit\n",
    "select a from t\nend\n",
    "select a from t\nreturn\n",
    "select a from t\nbreak\n",
    "select a from t\ncheckpoint\n",
    "select a from t checkpoint\n",
    "select a from t\n  x\n",
]


@pytest.mark.parametrize("style", [HOUSE, preset_style("gitlab")], ids=["house", "gitlab"])
@pytest.mark.parametrize("sql", TABLE_ALIAS)
def test_a_table_alias_that_starts_the_next_statement_is_declined(sql, style):
    result = uncut(sql, style=style)
    assert result.text == sql
    assert is_named_decline(result)


LEGIT = [
    "select a x, b y from t\n",
    "select a as delete from t\n",
    "select a as\n  total from t\n",
    "select\n    Total = a + b,\n    Name = c\nfrom t\n",
    "select 'x\ndelete' from t\n",
    "select a /* x\ndelete */ from t\n",
    "select a -- delete\nfrom t\n",
    "select a [delete] from t\n",
    "select 'delete' x from t\n",
    "select a\nfrom t\n",
    "select a, b\nfrom t\nwhere c = 1\n",
    "select a x -- note\nfrom t\n",
    "select a from t x\n",
    "with\n  customers as (select 1 as id),\n  orders as (select 2 as id)\n"
    "select id from customers;\n",
    "with\n  customers as (select 1 as id)\n  , orders as (select 2 as id)\n"
    "select id from customers;\n",
    "select 1;\n;with\n  c as (select 1 as id)\nselect id from c;\n",
    "select a from t as x join u y on x.a = y.a\n",
    "select a from t\nwhere a = 1\n",
]


@pytest.mark.parametrize("sql", LEGIT)
@pytest.mark.parametrize("style", [HOUSE, preset_style("gitlab")], ids=["house", "gitlab"])
def test_ordinary_input_still_formats(sql, style):
    result = run(sql, style=style)
    assert not any(NAMED.search(w) for w in result.warnings)
    assert not result.declines


def test_bare_aliases_on_the_same_line_stay_bare():
    assert run("select a x, b y from t\n").text == "SELECT a x\n     , b y\nFROM t\n"
