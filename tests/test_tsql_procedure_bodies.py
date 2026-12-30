"""T-SQL procedure bodies, statement by statement (#249).

sqlglot has no grammar for most of a procedure body, so the body is cut the way a
script is, the control-flow words are structure, and every other statement goes
through the pipeline a top-level statement does. These pin the layout, what stays
exactly as written, what declines the whole procedure, and that none of it can
drop or move a statement.
"""
from dataclasses import replace
from pathlib import Path

import pytest

from sqlalign import tsqlbody
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE

LOWER = replace(HOUSE, keyword_case="lower")


def lines(*rows):
    """The rows as a script: one per line, a newline at the end."""
    return "\n".join(rows) + "\n"


def fmt(sql, style=HOUSE):
    result = format_sql(sql, "tsql", style)
    again = format_sql(result.text, "tsql", style)
    assert again.text == result.text, "not idempotent"
    return result


def text(sql, style=HOUSE):
    return fmt(sql, style).text


# ---- statement by statement, with or without BEGIN ... END ----------------------

def test_a_body_without_semicolons_formats_each_statement():
    result = fmt(lines("CREATE PROCEDURE dbo.p AS", "BEGIN", "  SET NOCOUNT ON",
                       "  select a from t where x = 1", "END", "GO"))
    assert not result.declines
    assert result.text == lines("CREATE PROCEDURE dbo.p AS", "BEGIN", "  SET NOCOUNT ON", "",
                                "  SELECT a", "  FROM t", "  WHERE x = 1", "END", "GO")


def test_a_body_with_no_begin_and_no_end_formats_and_gains_neither():
    result = fmt(lines("CREATE PROCEDURE dbo.p @FileID int AS",
                       "UPDATE t SET x = 1 WHERE id = @FileID", "GO"))
    assert not result.declines
    assert result.text == lines("CREATE PROCEDURE dbo.p @FileID INT AS", "UPDATE t", "SET x = 1",
                                "WHERE id = @FileID", "GO")


def test_set_options_and_a_select_in_a_body_with_no_begin():
    assert text(lines("CREATE PROCEDURE dbo.p AS", "set nocount on;",
                      "select a from t where x = 1;", "GO")) == lines(
        "CREATE PROCEDURE dbo.p AS", "SET NOCOUNT ON;", "", "SELECT a", "FROM t",
        "WHERE x = 1;", "GO")


def test_a_statement_the_engine_cannot_lay_out_stays_as_written_and_is_named():
    result = fmt(lines("CREATE PROCEDURE dbo.p AS", "BEGIN", "  update statistics dbo.t",
                       "    st", "  select a from t", "END"))
    assert result.text == lines("CREATE PROCEDURE dbo.p AS", "BEGIN", "  update statistics dbo.t",
                                "    st", "", "  SELECT a", "  FROM t", "END")
    assert [d.reason for d in result.declines] == ["UPDATE STATISTICS"]
    assert any("update statistics" in w for w in result.warnings)


def test_a_command_left_as_written_in_a_body_is_verbatim_not_a_decline():
    result = fmt(lines("CREATE PROCEDURE dbo.p AS", "BEGIN", "  exec dbo.q @a = 1,",
                       "           @b = 2", "  select a from t", "END"))
    assert result.text == lines("CREATE PROCEDURE dbo.p AS", "BEGIN", "  EXEC dbo.q @a = 1,",
                                "           @b = 2", "", "  SELECT a", "  FROM t", "END")
    assert not result.declines and not result.warnings
    assert result.outcomes == ("formatted", "verbatim", "formatted")


def test_a_multi_line_string_in_a_body_is_not_reindented():
    out = text(lines("CREATE PROCEDURE dbo.p AS", "BEGIN",
                     "  declare @s nvarchar(max) = N'select a", "from t'",
                     "  select 'x", "y' as c from t", "END"))
    assert "N'select a\nfrom t'" in out
    assert "'x\ny'" in out


# ---- IF / ELSE, TRY / CATCH, WHILE as structure ------------------------------

def test_if_else_are_structural_lines_with_their_bodies_indented():
    assert text(lines("CREATE PROCEDURE dbo.p @a INT AS", "BEGIN", "  IF @a = 1",
                      "    update t set x = 1 where id = @a;", "  ELSE", "    select 2;",
                      "END", "GO")) == lines(
        "CREATE PROCEDURE dbo.p @a INT AS", "BEGIN", "  IF @a = 1", "    UPDATE t",
        "    SET x = 1", "    WHERE id = @a;", "  ELSE", "    SELECT 2;", "END", "GO")


def test_else_if_chains_stay_flat():
    assert text(lines("create procedure dbo.p @a int as", "if @a = 1 select 1",
                      "else if @a = 2 select 2", "else select 3")) == lines(
        "CREATE PROCEDURE dbo.p @a INT AS", "IF @a = 1", "  SELECT 1", "ELSE IF @a = 2",
        "  SELECT 2", "ELSE", "  SELECT 3")


def test_blocks_under_if_else_and_while_put_begin_on_its_own_line():
    out = text(lines("create procedure dbo.p @a int as begin",
                     "if @a = 1 begin select 1 end else begin select 2 end",
                     "while @a < 3 begin set @a = @a + 1 end", "end"))
    assert out == lines(
        "CREATE PROCEDURE dbo.p @a INT AS", "BEGIN", "  IF @a = 1", "  BEGIN", "    SELECT 1",
        "  END", "  ELSE", "  BEGIN", "    SELECT 2", "  END", "  WHILE @a < 3", "  BEGIN",
        "    SET @a = @a + 1", "  END", "END")


@pytest.mark.parametrize("sql", [
    lines("create procedure dbo.p as begin try select a from t where x=1; update t set a=2;",
          "end try begin catch select error_message(); end catch"),
    lines("create procedure dbo.p as begin try", " select a from t where x=1",
          " update t set a=2", " end try", " begin catch", " select error_message()",
          " end catch"),
])
def test_statements_inside_try_and_catch_keep_the_blocks_indentation(sql):
    body = text(sql).splitlines()
    inside = (body[2:body.index("END TRY")]
              + body[body.index("BEGIN CATCH") + 1:body.index("END CATCH")])
    assert inside and all(line.startswith("  ") for line in inside if line)
    assert body[0] == "CREATE PROCEDURE dbo.p AS" and body[1] == "BEGIN TRY"


def test_statements_inside_a_nested_block_keep_each_levels_indentation():
    out = text("create procedure dbo.p as begin begin try if @@trancount > 0 begin select 1 end "
               "end try begin catch rollback end catch end\n")
    assert out == lines(
        "CREATE PROCEDURE dbo.p AS", "BEGIN", "  BEGIN TRY", "    IF @@trancount > 0",
        "    BEGIN", "      SELECT 1", "    END", "  END TRY", "  BEGIN CATCH", "    ROLLBACK",
        "  END CATCH", "END")


def test_begin_transaction_is_a_statement_not_a_block():
    out = text(lines("create procedure dbo.p as begin", "begin transaction",
                     "update t set a = 1", "commit transaction", "end"))
    assert out.splitlines()[:3] == ["CREATE PROCEDURE dbo.p AS", "BEGIN", "  BEGIN TRANSACTION"]
    assert not format_sql(out, "tsql").declines


def test_a_condition_is_kept_as_written_with_its_operators_cased():
    assert "IF @a IS NULL AND @b = 'and'" in text(
        "create procedure dbo.p as if @a is null and @b = 'and' select 1\n")


def test_a_condition_with_a_subquery_is_cased_whole_and_keeps_its_names():
    # It was `IF not exists (select ...)`: the `IF` cased and the rest of the same
    # condition left as written (#329). The parse now says which words are keywords.
    out = text("create procedure dbo.p as "
               "if not exists (select 1 from t where a is null) insert t values (1)\n")
    assert "IF NOT EXISTS (SELECT 1 FROM t WHERE a IS NULL)\n" in out


# ---- CREATE PROC ----------------------------------------------------------------

def test_proc_keeps_the_spelling_the_author_wrote():
    assert text("create proc dbo.p as select 1\n").startswith("CREATE PROC dbo.p AS\n")
    assert text("create or alter proc dbo.p as select 1\n").startswith(
        "CREATE OR ALTER PROC dbo.p AS\n")
    assert text("create procedure dbo.p as select 1\n").startswith("CREATE PROCEDURE dbo.p AS\n")


def test_proc_in_lower_case_style():
    assert text("create proc dbo.p as begin select 1 end\n", LOWER) == lines(
        "create proc dbo.p as", "begin", "  select 1", "end")


# ---- comments ---------------------------------------------------------------------

def test_a_comment_after_as_stays_there():
    assert text(lines("CREATE PROCEDURE dbo.p AS", "/* [ABC-123] add filter */", "BEGIN",
                      "  select a from t where x = 1;", "END", "GO")) == lines(
        "CREATE PROCEDURE dbo.p AS", "/* [ABC-123] add filter */", "BEGIN", "  SELECT a",
        "  FROM t", "  WHERE x = 1;", "END", "GO")


def test_an_own_line_comment_between_statements_stays_on_its_own_line():
    out = text(lines("CREATE PROCEDURE dbo.p AS", "BEGIN", "  -- step 1", "  select a from t;",
                     "  -- step 2", "  select b from u;", "END"))
    assert out == lines("CREATE PROCEDURE dbo.p AS", "BEGIN", "  -- step 1", "  SELECT a",
                        "  FROM t;", "", "  -- step 2", "  SELECT b", "  FROM u;", "END")


def test_comments_on_structural_lines_and_around_else():
    sql = lines("create procedure dbo.p @a int as", "begin -- start", "  if @a = 1",
                "    select 1", "  -- otherwise", "  else", "    -- two", "    select 2",
                "  -- last", "end -- fin")
    assert text(sql) == lines(
        "CREATE PROCEDURE dbo.p @a INT AS", "BEGIN -- start", "  IF @a = 1", "    SELECT 1",
        "  -- otherwise", "  ELSE", "    -- two", "    SELECT 2", "  -- last", "END -- fin")


def test_a_comment_in_the_header_keeps_the_header_and_formats_the_body():
    sql = lines("CREATE PROCEDURE dbo.p @a int -- the a", "AS", "select @a", "GO")
    result = fmt(sql)
    assert result.text == lines("CREATE PROCEDURE dbo.p @a int -- the a", "AS", "SELECT @a", "GO")
    assert [d.reason for d in result.declines] == ["CREATE PROCEDURE: comment in the header"]
    assert "comment on line 1" in result.warnings[0]


# ---- header and layout -------------------------------------------------------------

def test_as_stays_where_it_was_written():
    assert text(lines("CREATE PROCEDURE dbo.p @a int", "AS", "select @a, b from t")).startswith(
        "CREATE PROCEDURE dbo.p @a INT\nAS\nSELECT")
    assert text(lines("CREATE PROCEDURE dbo.p @a int AS", "select @a, b from t")).startswith(
        "CREATE PROCEDURE dbo.p @a INT AS\nSELECT")


def test_with_options_take_their_own_line_before_as():
    assert text("create procedure dbo.p @a int = 5 with execute as owner as select 1\n").startswith(
        "CREATE PROCEDURE dbo.p @a INT = 5\nWITH EXECUTE AS OWNER AS\n")


def test_the_end_keeps_the_terminator_the_source_gave_it():
    assert text("create procedure dbo.p as begin select 1 end\n").endswith("\nEND\n")
    assert text("create procedure dbo.p as begin select 1; end;\n").endswith("\nEND;\n")


def test_single_line_statements_are_not_separated_and_a_multi_line_one_is():
    out = text(lines("create procedure dbo.p as begin declare @a int; declare @b int;",
                     "set @a = 1; select a, b from t; select 1; end"))
    assert out == lines(
        "CREATE PROCEDURE dbo.p AS", "BEGIN", "  DECLARE @a INT;", "  DECLARE @b INT;",
        "  SET @a = 1;", "", "  SELECT a", "       , b", "  FROM t;", "", "  SELECT 1;", "END")


def test_a_blank_line_in_the_source_between_single_line_statements_stays():
    out = text(lines("create procedure dbo.p as begin", "  set @a = 1;", "",
                     "  set @b = 2;", "end"))
    assert "SET @a = 1;\n\n  SET @b = 2;" in out


def test_set_options_are_fully_cased_at_the_top_level_too():
    assert text("set nocount on\nset xact_abort off;\n") == "SET NOCOUNT ON\nSET XACT_ABORT OFF;\n"


def test_a_variable_set_is_not_a_session_option():
    assert text("set @on = 1;\n") == "SET @on = 1;\n"


# ---- what still declines, by name, byte for byte ----------------------------------

@pytest.mark.parametrize("sql,reason", [
    (lines("CREATE PROCEDURE dbo.p AS", "select 1;", "END"), "END without a BEGIN"),
    (lines("CREATE PROCEDURE dbo.p AS", "BEGIN", "  select 1;"), "BEGIN without an END"),
    (lines("CREATE PROCEDURE dbo.p AS", "BEGIN TRY", "  select 1;", "END CATCH"),
     "BEGIN and END of different kinds"),
    (lines("CREATE PROCEDURE dbo.p AS", "BEGIN", "  ELSE select 1;", "END"),
     "ELSE without an IF"),
    (lines("CREATE PROCEDURE dbo.p AS", "BEGIN", "  IF @a = 1", "END"),
     "IF, ELSE or WHILE with no statement"),
    ("CREATE PROCEDURE dbo.p AS\n", "CREATE PROCEDURE: no body"),
])
def test_a_body_that_cannot_be_read_declines_the_whole_procedure_by_name(sql, reason):
    result = fmt(sql)
    assert result.text == sql
    assert [d.reason for d in result.declines] == [reason]


def test_a_layout_that_dropped_a_statement_is_caught(monkeypatch):
    """The skeleton check: the structure code cannot lose a statement unseen."""
    original = tsqlbody._Layout.node

    def lossy(self, node, level):
        dropped = isinstance(node, tsqlbody._Stmt) and node.index == 1
        return [] if dropped else original(self, node, level)

    monkeypatch.setattr(tsqlbody._Layout, "node", lossy)
    sql = lines("CREATE PROCEDURE dbo.p AS", "BEGIN", "  select a from t;",
                "  select b from u;", "END")
    result = format_sql(sql, "tsql")
    assert result.text == sql
    assert [d.reason for d in result.declines] == ["T-SQL body: layout would change the structure"]


# ---- the whole thing is a fixed point ----------------------------------------------

BODIES = [
    lines("create procedure dbo.p @a int, @b varchar(10) = 'x' output as", "begin",
          "  set nocount on", "  declare @i int = 0", "  while @i < 3", "  begin",
          "    set @i += 1", "    if @i = 2 break", "    exec dbo.q @i = @i", "  end",
          "  if exists (select 1 from t where a = @a) update t set x = 1 where a = @a",
          "  else insert t (a) values (@a)", "  print 'done' -- bye", "end", "go"),
    lines("create procedure dbo.p as begin try begin tran select 1 commit end try",
          "begin catch if @@trancount > 0 rollback; throw; end catch"),
    lines("create procedure dbo.p as", "-- a", "select 1", "-- b", "select 2", "-- c"),
]


@pytest.mark.parametrize("sql", BODIES)
@pytest.mark.parametrize("style", [HOUSE, LOWER], ids=["upper", "lower"])
def test_formatting_a_procedure_is_a_fixed_point(sql, style):
    result = fmt(sql, style)
    assert not [d for d in result.declines if d.kind in ("safety", "error")]


# ---- every fixture statement, wrapped, is a fixed point ----------------------------

_INPUT = sorted((Path(__file__).parent / "fixtures" / "input").glob("*.sql"))
_WRAPS = {
    "procedure": "CREATE PROCEDURE dbo.p AS\n{s}\n",
    "begin": "CREATE PROCEDURE dbo.p AS\nBEGIN\n{s}\nEND\n",
    "if": "CREATE PROCEDURE dbo.p @a INT AS\nIF @a = 1\nBEGIN\n{s}\nEND\nELSE\nBEGIN\n{s}\nEND\n",
    "try": "CREATE PROCEDURE dbo.p AS\nBEGIN TRY\n{s}\nEND TRY\nBEGIN CATCH\n{s}\nEND CATCH\n",
}


def _fixture_statements():
    from sqlalign.splitter import split_statements
    out = []
    for path in _INPUT:
        for stmt in split_statements(path.read_text()):
            text = stmt.strip().rstrip(";")
            if text and "\0" not in text and not text.upper().startswith(("CREATE", "GO")):
                out.append(text)
    return out


@pytest.mark.parametrize("wrap", sorted(_WRAPS))
def test_every_wrapped_fixture_statement_is_a_fixed_point(wrap):
    bad = []
    for stmt in _fixture_statements():
        sql = _WRAPS[wrap].format(s=stmt)
        once = format_sql(sql, "tsql").text
        if format_sql(once, "tsql").text != once:
            bad.append(stmt[:60])
    assert not bad, bad


def test_a_continuation_line_does_not_drift_on_a_second_run():
    sql = lines("CREATE PROCEDURE dbo.p AS", "BEGIN", "merge t using s on t.id = s.id",
                "when matched then update set x = s.x;", "END")
    once = format_sql(sql, "tsql").text
    assert format_sql(once, "tsql").text == once


def test_an_unconditional_statement_after_a_condition_is_not_indented_under_it():
    sql = lines("CREATE PROCEDURE dbo.p @a INT AS", "IF @a = 1", "DISABLE TRIGGER tr ON t",
                "delete from t where id = @a")
    out = format_sql(sql, "tsql").text.split("\n")
    assert out[-3].startswith("DELETE") and out[2] == "  DISABLE TRIGGER tr ON t"


def test_swapping_two_statements_is_declined(monkeypatch):
    real = tsqlbody._Layout.sequence
    def swapped(self, elems, level):
        keys = list(self.texts)
        if len(keys) >= 2 and not getattr(self, "_done", False):
            self._done = True
            a, b = keys[0], keys[1]
            self.texts[a], self.texts[b] = self.texts[b], self.texts[a]
        return real(self, elems, level)
    monkeypatch.setattr(tsqlbody._Layout, "sequence", swapped)
    sql = lines("CREATE PROCEDURE dbo.p AS", "BEGIN", "select 1 as a;", "select 2 as b;", "END")
    result = format_sql(sql, "tsql")
    assert result.text == sql and result.declines


@pytest.mark.parametrize("word", ["RETURN", "THROW", "BREAK", "CONTINUE"])
def test_a_complete_keyword_statement_is_kept_without_a_decline(word):
    sql = lines("CREATE PROCEDURE dbo.p AS", "WHILE 1 = 1", "BEGIN", f"  {word.lower()}", "END")
    result = format_sql(sql, "tsql")
    assert not result.declines and f"  {word}" in result.text


def test_report_counts_add_up_for_a_body():
    result = format_sql(lines("CREATE PROCEDURE dbo.p AS", "BEGIN", "select 1", "return", "END"),
                        "tsql")
    assert result.statements == len(result.outcomes) + len(result.declines)


def test_a_header_sqlglot_cannot_read_is_a_named_decline():
    result = format_sql("CREATE PROCEDURE dbo.p WITH EXEC AS OWNER AS select 1\n", "tsql")
    assert [d.kind for d in result.declines] == ["unsupported"]


def test_a_comment_after_as_in_the_body_keeps_its_comment_reason():
    result = format_sql("CREATE PROCEDURE dbo.p AS\nBEGIN\n  select /* c */ b from t\nEND\n",
                        "tsql")
    assert not [d for d in result.declines if "round-trip" in d.reason]
