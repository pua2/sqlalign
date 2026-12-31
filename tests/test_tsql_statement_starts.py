"""Every word that starts a T-SQL statement is cut before, wherever it stands (#302).

The splitter, the procedure reader and the layout all rest on one list of
statement-leading words. A word missing from it glues the statement it starts to
the one before, and in a procedure puts it under an `IF` body it never belonged to.
So the list is tested as a class: each word in each place a statement can follow.
Every input is generic.
"""
import ast
from pathlib import Path

import pytest
from conftest import DIALECTS, SAMPLES, load_pair

from sqlalign.formatter import format_sql
from sqlalign.splitter import split_statements

# The words 1.7.0 did not cut before, each with a statement it opens.
STARTS = {
    "open": "open c",
    "fetch": "fetch next from c into @a",
    "close": "close c",
    "deallocate": "deallocate c",
    "goto": "goto done",
    "label": "done:",
    "revert": "revert",
    "grant": "grant select on t to u",
    "revoke": "revoke select on t from u",
    "deny": "deny select on t to u",
    "use": "use db1",
    "waitfor": "waitfor delay '00:00:01'",
    "dbcc": "dbcc checkdb",
    "checkpoint": "checkpoint",
    "kill": "kill 55",
    "save": "save transaction sp1",
    "second_alter_table": "alter table u add b int",
}

# Where a statement can follow another with nothing between them. The second
# alter table follows an alter table; every other word follows a select.
PLACES = {
    "after_a_statement": "{before}\n{stmt}",
    "after_a_braceless_if_body": "if @a = 1\n  select 1 as a\n{stmt}",
    "after_an_else_body": "if @a = 1\n  select 1 as a\nelse\n  select 2 as a\n{stmt}",
}


def _sql(word, place):
    before = "alter table t add a int" if word == "second_alter_table" else "select 1 as a"
    return PLACES[place].format(before=before, stmt=STARTS[word])


MATRIX = [pytest.param(w, p, id=f"{w}-{p}") for w in STARTS for p in PLACES]


@pytest.mark.parametrize("word,place", MATRIX)
def test_a_leading_word_is_cut_before_in_every_place(word, place):
    sql = _sql(word, place)
    pieces = split_statements(sql, "tsql")
    assert "".join(pieces) == sql
    assert len(pieces) == 2 and pieces[-1].strip() == STARTS[word], pieces


@pytest.mark.parametrize("word,place", [m for m in MATRIX if "if" in m.id])
def test_a_statement_after_an_if_body_stands_where_the_if_stands(word, place):
    out = format_sql(f"create procedure dbo.p as\nbegin\n{_sql(word, place)}\nend\n", "tsql")
    assert not any("parse error" in w for w in out.warnings), out.warnings
    rows = out.text.splitlines()
    stands = next(r for r in rows if r.strip().casefold() == STARTS[word].casefold())
    assert len(stands) - len(stands.lstrip()) == 2


# ── a second run changes nothing, over everything the audit and the goldens hold ──

def _strings(path):
    tree = ast.parse(Path(path).read_text(encoding="utf-8"))
    return sorted({node.value for node in ast.walk(tree)
                   if isinstance(node, ast.Constant) and isinstance(node.value, str)
                   and len(node.value) > 12})


AUDIT = _strings(Path(__file__).parent / "test_field_audit_tsql.py")


@pytest.mark.parametrize("sql", AUDIT, ids=range(len(AUDIT)))
def test_a_second_run_over_an_audit_input_changes_nothing(sql):
    once = format_sql(sql, "tsql").text
    assert format_sql(once, "tsql").text == once


@pytest.mark.parametrize("sid", SAMPLES)
def test_a_second_run_over_a_golden_input_changes_nothing(sid):
    dialect = DIALECTS.get(sid, "postgres")
    once = format_sql(load_pair(sid)[0], dialect).text
    assert format_sql(once, dialect).text == once


# ── review findings on #317 ──

def _twice(sql):
    once = format_sql(sql, "tsql")
    return once, format_sql(once.text, "tsql").text


@pytest.mark.parametrize("indent", ["\t", "    "])
@pytest.mark.parametrize("lead", ["if @a = 1", "else", "begin"])
def test_a_declined_statement_after_its_if_on_the_same_line_is_a_fixed_point(lead, indent):
    sql = ("create procedure dbo.p as\nbegin\n\t" + lead + " merge t using u on t.a = u.a\n"
           "\t\twhen matched then update set b = 1;\n\tselect a from t\nend\n")
    sql = sql.replace("\t\t", indent * 2).replace("\t", indent)
    if lead == "else":
        sql = sql.replace("\telse merge", "\tif @a = 1 select 1 as x\n\telse merge")
    if lead == "begin":
        sql = sql.replace("\tselect a from t\nend\n", "\tend\n\tselect a from t\nend\n")
    once, again = _twice(sql)
    assert again == once.text


@pytest.mark.parametrize("literal", ["'abc   \ndef'", "/* c   \n d */ 1"])
def test_trailing_spaces_inside_a_literal_or_comment_are_kept_in_a_body(literal):
    sql = f"create procedure dbo.p as\nbegin\nselect {literal} as a from t where b = 1\nend\n"
    result = format_sql(sql, "tsql")
    assert "formatted" in result.outcomes and not result.declines
    assert literal.split("\n")[0] in result.text


def test_end_conversation_in_a_procedure_is_a_statement_not_the_end_of_a_block():
    sql = ("create procedure dbo.p as\nbegin\nif @h is not null\nbegin\nend conversation @h\n"
           "select 1 as a\nend\nend\n")
    result = format_sql(sql, "tsql")
    assert not result.declines, result.warnings


def test_end_conversation_does_not_close_a_script_block():
    sql = "if @h is not null\nbegin\n  end conversation @h\n  select 1 as a\nend\nselect 2 as b\n"
    text = format_sql(sql, "tsql").text
    assert text == ("IF @h IS NOT NULL\nBEGIN\n  end conversation @h\n  SELECT 1 AS a\nEND\n"
                    "SELECT 2 AS b\n")
    assert format_sql(text, "tsql").text == text


@pytest.mark.parametrize("name", ["dbo.Audit", "Type", "role", "Queue", "service", "policy"])
def test_drop_table_then_if_is_two_statements_whatever_the_table_is_called(name):
    sql = f"drop table {name}\nif @@error = 0\n  commit transaction\n"
    assert len(split_statements(sql, "tsql")) == 2


def test_fetch_from_a_cursor_after_an_offset_clause_is_its_own_statement():
    sql = "select a from t order by a offset 5 rows\nfetch next from c into @a\n"
    assert len(split_statements(sql, "tsql")) == 2
    assert len(split_statements("select a from t order by a offset 5 rows fetch next 10 rows only",
                                "tsql")) == 1


@pytest.mark.parametrize("sql", ["select open, close from t\n", "update t set kill = 1\n",
                                 "select a from t where use = 1\n"])
def test_a_lead_word_used_as_a_column_name_declines_by_name_not_as_an_internal_error(sql):
    result = format_sql(sql, "tsql")
    assert not any("internal" in w for w in result.warnings), result.warnings
    assert all(d.kind != "error" for d in result.declines)


# ── second review ──

def test_a_tab_indented_statement_after_if_is_laid_out_as_one_block():
    sql = ("create procedure dbo.p as\nbegin\n\tif @a = 1 merge t using u on t.a = u.a\n"
           "\t\twhen matched then update set b = 1;\nend\n")
    result = format_sql(sql, "tsql")
    assert not result.declines
    assert result.text == ("CREATE PROCEDURE dbo.p AS\nBEGIN\n  IF @a = 1\n    MERGE t\n"
                           "    USING u\n      ON t.a = u.a\n    WHEN MATCHED THEN UPDATE\n"
                           "      SET b = 1;\nEND\n")
    assert format_sql(result.text, "tsql").text == result.text


@pytest.mark.parametrize("sql", ["select 1 as a\ncheckpoint /* flush */\n",
                                 "select 1 as a\nrevert /* x */\n",
                                 "select 1 as a\nkill 55 -- now\n"])
def test_a_command_followed_by_a_comment_is_still_its_own_statement(sql):
    assert len(split_statements(sql, "tsql")) == 2


def test_a_cursor_fetch_without_from_after_offset_rows_is_its_own_statement():
    head = "select a from t order by a offset 5 rows\n"
    assert len(split_statements(head + "fetch c into @a\n", "tsql")) == 2
    assert len(split_statements(head + "fetch next @n rows only", "tsql")) == 1
