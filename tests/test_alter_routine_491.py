"""T-SQL `ALTER FUNCTION` and `ALTER TRIGGER` are read whole and laid out as their `CREATE`
forms are (#491). Their bodies were cut at each `;` and the pieces laid out as top-level
statements."""
import re

import pytest

from sqlalign.formatter import format_sql
from sqlalign.splitter import script_statements
from sqlalign.style import KEYWORD_CASES, PRESETS, preset_style

_BODY = ("begin\n  declare @b int = 1;\n  select @b = b from t where a = @a;\n"
         "  return @b;\nend;\n")

# Every routine kind, as `CREATE`: the same text with `ALTER` is what is under test.
FORMS = {
    "scalar": "create function dbo.f(@a int) returns int as\n" + _BODY,
    "scalar_with": ("create function dbo.f(@a int) returns int with schemabinding, "
                    "returns null on null input as\n" + _BODY),
    "inline": ("create function dbo.f(@a int) returns table with schemabinding as\n"
               "return (select a, b from dbo.t where a = @a);\n"),
    "inline_bare": "create function dbo.f(@a int) returns table as return select a from t;\n",
    "multi": ("create function dbo.f() returns @r table (a int, b int) as\nbegin\n"
              "  insert into @r select a, b from t;\n  update @r set b = 1;\n  return;\nend;\n"),
    "external": "create function dbo.f(@a int) returns int as external name a.b.c;\n",
    "comment_in_header": "create function dbo.f(@a int -- x;\n) returns int as\n" + _BODY,
    "comment_above": "-- one; two\n/* three; */\ncreate function dbo.f() returns int as\n" + _BODY,
    "no_semicolons": ("create function dbo.f() returns int as\nbegin\n  declare @a int\n"
                      "  set @a = 1\n  return @a\nend\n"),
    "after": ("create trigger p on t after insert as begin\n  set nocount on;\n"
              "  update t set a = 1;\nend;\n"),
    "instead_of": ("create trigger dbo.p on dbo.v instead of delete, update as\nbegin\n"
                   "  begin try\n    delete from t;\n  end try\n  begin catch\n    throw;\n"
                   "  end catch;\nend;\n"),
    "for_if_else": ("create trigger p on t for update as\nif update(a) begin\n  select 1;\n"
                    "  select 2;\nend else begin\n  select 3;\nend;\n"),
    "database": "create trigger p on database for drop_table as\n  select 1;\n  rollback;\n",
    "all_server": ("create trigger p on all server with execute as 'x' for logon as\nbegin\n"
                   "  select 1;\n  rollback;\nend;\n"),
    "after_statements": ("set ansi_nulls on;\nselect 1;\ncreate function dbo.f() returns int as\n"
                         + _BODY),
    "batches": ("select 1;\nGO\ncreate function dbo.f(@a int) returns int as\n" + _BODY
                + "GO\ncreate trigger p on t after insert as\nselect 1;\nselect 2;\nGO\n"
                  "alter table t enable trigger p;\nenable trigger p on t;\n"
                  "disable trigger p on t;\n"),
}
_HEAD = re.compile(r"\bcreate(?=\s+(?:function|trigger)\b)", re.IGNORECASE)


def _alter(text: str) -> str:
    """`text` with each routine's `CREATE` written `ALTER`, in the same letter case."""
    def word(found: re.Match) -> str:
        create = found.group()
        return ("ALTER" if create.isupper() else "Alter" if create.istitle() else "alter")

    return _HEAD.sub(word, text)


def _format(sql: str, style):
    return format_sql(sql, "tsql", style)


@pytest.mark.parametrize("case", KEYWORD_CASES)
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("name", FORMS)
def test_alter_is_laid_out_as_create_is(name, preset, case):
    style = preset_style(preset, keyword_case=case)
    for source in (FORMS[name], FORMS[name].upper(), FORMS[name].title()):
        create, alter = _format(source, style), _format(_alter(source), style)
        assert alter.text == _alter(create.text)
        assert alter.outcomes == create.outcomes
        assert [d.reason for d in alter.declines] == [d.reason for d in create.declines]
        assert _format(alter.text, style).text == alter.text


@pytest.mark.parametrize("name", FORMS)
def test_no_word_is_changed(name):
    source = _alter(FORMS[name])
    out = _format(source, preset_style("house")).text
    assert re.sub(r"\s", "", out).casefold() == re.sub(r"\s", "", source).casefold()


def test_the_body_keeps_its_indentation():
    out = _format(_alter(FORMS["scalar"]), preset_style("house"))
    assert not out.warnings
    assert out.text.startswith("alter function".upper())
    assert "\n  DECLARE @b INT = 1;\n" in out.text


@pytest.mark.parametrize("head", [
    "ALTER FUNCTION", "alter trigger", "Alter\n\tFunction", "ALTER -- c;\nFUNCTION",
    "ALTER /* c; */ TRIGGER", "ALTER/**/FUNCTION",
])
def test_the_statement_is_read_whole(head):
    routine = head + " dbo.p as\nbegin\n  select 1;\n  select 2;\nend;\n"
    assert script_statements("select 0;\n" + routine, "tsql")[1].strip() == routine.strip()


@pytest.mark.parametrize("routine", [
    "alter -- c\nfunction dbo.f() returns int as\n" + _BODY,
    "ALTER /* c; */ TRIGGER p on t after insert as begin\n select 1; select 2;\nend;\n",
])
def test_a_comment_after_alter_passes_the_whole_statement_through(routine):
    out = _format(routine, preset_style("house"))
    assert out.text == routine
    assert len(out.declines) == 1


@pytest.mark.parametrize("sql", [
    "alter table t enable trigger x;\nselect 1;\n",
    "alter table dbo.t disable trigger all;\nselect 1;\n",
    "enable trigger x on t;\nselect 1;\n",
    "alter partition function f() split range (1);\nselect 1;\n",
    "alter database d set trigger_nest = 1;\nselect 1;\n",
])
def test_these_do_not_start_a_routine(sql):
    assert len(script_statements(sql, "tsql")) == 2


@pytest.mark.parametrize("routine", [
    "alter function f() returns int as\nbegin\n  select 1;\n  select 2;\n",
    "alter trigger p on t after insert as\nselect 1;\nelse select 2;\n",
    "-- sqlalign: skip\nalter function f() returns int as\nbegin\n  select 1;\n  return 2;\nend;\n",
])
def test_a_routine_that_cannot_be_laid_out_passes_through_whole(routine):
    assert _format(routine, preset_style("house")).text == routine


@pytest.mark.parametrize("dialect", ["databricks", "postgres", "redshift", "snowflake"])
def test_other_dialects_still_cut_at_the_semicolon(dialect):
    sql = "alter function f() owner to x;\nalter trigger p on t rename to q;\n"
    assert len(script_statements(sql, dialect)) == 2


@pytest.mark.parametrize("sql", [
    "alter /* /* x */ function */ table t add c int;\nselect a,b from t;\n",
    "alter /* a /* b */ trigger */ view v as select 1;\nselect a,b from t;\n",
])
def test_the_words_of_a_nested_comment_do_not_start_a_routine(sql):
    assert len(script_statements(sql, "tsql")) == 2


def test_a_nested_comment_between_the_words_keeps_the_statement_whole():
    routine = "alter /* a /* b */ c */ function f() returns int as\nbegin\n  select 1;\nend;\n"
    assert script_statements(routine, "tsql") == [routine]
