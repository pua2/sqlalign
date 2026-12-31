"""A T-SQL routine head after a statement with no `;` is found, and the routine is read
whole to the next `GO` (#494). It was cut at each `;` of its body, and the pieces were laid
out as top-level statements."""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.scan import scan_rules
from sqlalign.splitter import (
    _split_on_semicolons,
    _split_unterminated,
    script_statements,
    split_statements,
)
from sqlalign.style import KEYWORD_CASES, PRESETS, preset_style

_BODY = "begin\n  select a from t;\n  select b from t;\nend;\n"
ROUTINES = {
    "proc": "create procedure p as\n" + _BODY,
    "short": "create or alter proc p as\n" + _BODY,
    "alter_proc": "alter procedure p as\n" + _BODY,
    "function": "create or alter function f() returns int as\n" + _BODY,
    "alter_function": "alter function f() returns int as\n" + _BODY,
    "trigger": "create trigger p on t after insert as\n" + _BODY,
    "alter_trigger": "alter /* c */ trigger p on t after insert as\n" + _BODY,
}
BEFORE = ["set nocount on", "use db", "select 1", "exec q", "create table t (a int)",
          "set ansi_nulls on\nset quoted_identifier on", "create view v as select 1",
          "if @a = 1 print 'x'", "begin try\n  select 1\nend try\nbegin catch\n  throw\n"
          "end catch", "grant execute on p to public"]


@pytest.mark.parametrize("before", BEFORE)
@pytest.mark.parametrize("routine", ROUTINES)
def test_the_routine_is_read_whole(before, routine):
    script = before + "\n" + ROUTINES[routine]
    parts = script_statements(script, "tsql")
    assert "".join(parts) == script
    assert parts[-1].strip() == ROUTINES[routine].strip()


@pytest.mark.parametrize("case", KEYWORD_CASES)
@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_it_is_laid_out_as_after_a_semicolon(preset, case):
    style = preset_style(preset, keyword_case=case)
    plain = format_sql("set nocount on;\n" + ROUTINES["proc"], "tsql", style).text
    bare = format_sql("set nocount on\n" + ROUTINES["proc"], "tsql", style)
    assert bare.text.split("create procedure")[-1].lower().endswith("end;\n")
    at = plain.lower().index("create")
    assert bare.text[bare.text.lower().index("create"):] == plain[at:]
    assert format_sql(bare.text, "tsql", style).text == bare.text


def test_the_comments_above_the_head_go_with_the_routine():
    script = "set nocount on /* on */\n-- the loader\n" + ROUTINES["proc"]
    assert script_statements(script, "tsql")[-1] == "\n-- the loader\n" + ROUTINES["proc"]


@pytest.mark.parametrize("script", [
    "select 'x\ncreate procedure p as select 1'",
    "select 1 -- create procedure p\nselect 2",
    "select 1\n/* create procedure p */\nselect 2",
    "select [create procedure] from t\nselect 2",
    "exec ('create procedure p as select 1')\nselect 2",
    "grant alter procedure to x\nselect 1",
    "grant create procedure to x\nselect 1",
    "grant create table, create procedure to x\nselect 1",
    "revoke grant option for create procedure to x\nselect 1",
    "deny alter, create function to x\nselect 1",
    "create event session s on server add event sqlserver.module_start\nselect 1",
    "create trigger p on database for create_procedure, alter_function as select 1",
    "alter table t disable trigger x\nselect 1",
    "if @a = 1\ncreate procedure p as select 1",
    "begin\ncreate procedure p as select 1\nend",
])
def test_no_head(script):
    # Cut as any statements are: no part runs on to the end of the batch for these words.
    plain = _split_unterminated(_split_on_semicolons(script, scan_rules("tsql")))
    assert split_statements(script, "tsql") == plain
    result = format_sql(script + "\n", "tsql")
    assert format_sql(result.text, "tsql").text == result.text


def test_each_routine_of_a_batch_with_no_go_is_its_own():
    second = ROUTINES["alter_function"]
    script = "set nocount on\n" + ROUTINES["proc"] + "-- the next\n" + second
    parts = script_statements(script, "tsql")
    assert parts == ["set nocount on", "\n" + ROUTINES["proc"].rstrip(), "\n-- the next\n" + second]
    result = format_sql(script, "tsql")
    assert not result.warnings
    assert "  SELECT b\n  FROM t;\nEND;\n" in result.text.split("-- the next")[1]


@pytest.mark.parametrize("before", ["", "set nocount on;\n", "set nocount on\n"])
def test_each_routine_of_a_batch_is_its_own_after_any_start(before):
    script = before + ROUTINES["proc"] + ROUTINES["proc"]
    assert len(script_statements(script, "tsql")) == 2 + bool(before)


def test_after_a_semicolon_a_head_in_an_open_block_is_read_as_before():
    script = "begin\n  select 1;\ncreate procedure p as\n  select 2;\n  select 3;\n"
    last = split_statements(script, "tsql")[-1]
    assert last == "create procedure p as\n  select 2;\n  select 3;\n"


def test_a_head_inside_the_body_does_not_end_the_routine():
    script = "set nocount on\ncreate proc p as begin\n  create proc q as select 1\nend\n"
    assert len(split_statements(script, "tsql")) == 2


def test_a_routine_ends_at_go():
    script = "set nocount on\n" + ROUTINES["proc"] + "GO\nselect 1\nselect 2\n"
    parts = script_statements(script, "tsql")
    assert [p.strip() for p in parts[2:]] == ["GO", "select 1", "select 2"]


def test_skip_and_off_inside_it():
    body = ("set nocount on\ncreate procedure p as\nbegin\n  -- sqlalign: skip\n"
            "  select  a  from t;\n  select b from t;\nend;\n")
    out = format_sql(body, "tsql").text
    assert "  select  a  from t;\n" in out and "  SELECT b\n  FROM t;\n" in out


_INLINE = "create function f() returns table as return (select a from t);\n"


@pytest.mark.parametrize("head,kind", [
    ("create /* k */ procedure p as", "PROCEDURE"),
    ("create or alter -- k\nprocedure p as", "PROCEDURE"),
    ("alter /* k */ procedure p as", "PROCEDURE"),
    ("create or /* k */ alter procedure p as", "PROCEDURE"),
    ("create /* a /* b */ */ procedure p as", None),
])
@pytest.mark.parametrize("before", ["", "set nocount on\n", "set nocount on\n" + _INLINE])
def test_a_head_with_a_comment_between_its_words(before, head, kind):
    script = f"{before}{head} begin select 1; end\n"
    parts = script_statements(script, "tsql")
    assert parts[-1].lstrip().startswith(head)
    result = format_sql(script, "tsql", preset_style("house"))
    assert not [w for w in result.warnings if "END without" in w]
    if kind:
        assert "BEGIN\n  SELECT 1;\nEND" in result.text
        assert head[:-len(" as")] in result.text           # the header as written


def test_a_function_with_no_as_and_the_next_routine_are_laid_out():
    script = ("create function f() returns int begin return 1; end;\n"
              "create procedure p as begin select 1; end\n")
    text = format_sql(script, "tsql", preset_style("house")).text
    assert "RETURN 1;" in text and "  SELECT 1;\nEND" in text
