"""T-SQL coverage added in 1.8 (#307): each construct that used to decline is laid out.

Every case states the exact output and that formatting it again changes nothing.
The constructs sqlglot cannot parse stay declines, byte for byte, with a message
that names sqlglot and a row in `dialects.md`. Every input is generic.
"""
import re
from pathlib import Path

import pytest

from sqlalign.formatter import format_sql
from sqlalign.splitter import split_statements

ROOT = Path(__file__).resolve().parent.parent


def fmt(sql):
    return format_sql(sql, "tsql")


def check(sql, expected):
    result = fmt(sql)
    assert not result.declines, result.warnings
    assert result.text == expected
    assert fmt(result.text).text == result.text, "the second run changed the output"


LAID_OUT = {
    "scalar_function": (
        "create function dbo.f (@a int) returns int as begin return @a + 1 end\n",
        "CREATE FUNCTION dbo.f(@a INT)\nRETURNS INT\nAS\nBEGIN\n  RETURN @a + 1\nEND\n"),
    "inline_function": (
        "create function dbo.g (@a int) returns table as return (select a from t where a = @a)\n",
        "CREATE FUNCTION dbo.g(@a INT)\nRETURNS TABLE\nAS\n"
        "RETURN (\n  SELECT a\n  FROM t\n  WHERE a = @a\n)\n"),
    "multi_statement_function": (
        "create function dbo.h (@a int) returns @r table (a int) as begin "
        "insert @r select a from t where a = @a return end\n",
        "CREATE FUNCTION dbo.h(@a INT)\nRETURNS @r TABLE (a INT)\nAS\nBEGIN\n"
        "  INSERT @r\n  SELECT a\n  FROM t\n  WHERE a = @a\n\n  RETURN\nEND\n"),
    "trigger": (
        "create trigger dbo.tr on dbo.t after insert as begin set nocount on; "
        "update t set a = 1 where b = 2 end\n",
        "CREATE TRIGGER dbo.tr ON dbo.t AFTER INSERT AS\nBEGIN\n  SET NOCOUNT ON;\n\n"
        "  UPDATE t\n  SET a = 1\n  WHERE b = 2\nEND\n"),
    "if_without_begin": (
        "if @a = 1 select 1\n", "IF @a = 1\n  SELECT 1\n"),
    "try_catch_on_one_line": (
        "begin try\nselect 1\nend try begin catch\nselect 2\nend catch\n",
        "BEGIN TRY\n  SELECT 1\nEND TRY\nBEGIN CATCH\n  SELECT 2\nEND CATCH\n"),
    "identity_insert": (
        "set identity_insert dbo.t on\ninsert into dbo.t (id) values (1)\n"
        "set identity_insert dbo.t off\n",
        "SET IDENTITY_INSERT dbo.t ON\nINSERT INTO dbo.t (id)\nVALUES (1)\n"
        "SET IDENTITY_INSERT dbo.t OFF\n"),
    "for_xml": (
        "select a from t for xml path('r'), root('rs')\n",
        "SELECT a\nFROM t\nFOR XML PATH('r'), ROOT('rs')\n"),
    "for_json": ("select a from t for json auto\n", "SELECT a\nFROM t\nFOR JSON AUTO\n"),
    "merge_without_into": (
        "merge t using s on t.id = s.id when matched then delete;\n",
        "MERGE t\nUSING s\n  ON t.id = s.id\nWHEN MATCHED THEN DELETE;\n"),
    "merge_output": (
        "merge t using s on t.id = s.id when matched then update set a = s.a "
        "output $action, inserted.id;\n",
        "MERGE t\nUSING s\n  ON t.id = s.id\nWHEN MATCHED THEN UPDATE\n  SET a = s.a\n"
        "OUTPUT $ACTION, INSERTED.id;\n"),
    "textimage_on": (
        "create table [dbo].[t] ([a] int not null) on [PRIMARY] textimage_on [PRIMARY]\n",
        "CREATE TABLE [dbo].[t] (\n    [a] INT NOT NULL\n)\nON [PRIMARY]\n"
        "TEXTIMAGE_ON [PRIMARY]\n"),
    "join_hints": (
        "select a from t inner loop join u on t.a = u.a inner hash join v on v.a = t.a\n",
        "SELECT a\nFROM t\nINNER LOOP JOIN u ON t.a = u.a\nINNER HASH JOIN v ON v.a = t.a\n"),
    "view_schemabinding": (
        "create view dbo.v with schemabinding as select a from dbo.t\n",
        "CREATE VIEW dbo.v\nWITH SCHEMABINDING\nAS\nSELECT a\nFROM dbo.t\n"),
    "data_compression": (
        "create table t (a int, constraint pk primary key (a) with (data_compression = page))\n",
        "CREATE TABLE t (\n    a INT\n  , CONSTRAINT pk PRIMARY KEY (a) "
        "WITH (DATA_COMPRESSION = PAGE)\n)\n"),
    "table_data_compression": (
        "create table t (a int, b int) on [PRIMARY] with (data_compression = row)\n",
        "CREATE TABLE t (\n    a INT\n  , b INT\n)\nON [PRIMARY]\n"
        "WITH (DATA_COMPRESSION = ROW)\n"),
    "cte_column_list": (
        "with c (a, b) as (select 1, 2) select a from c\n",
        "WITH c (a, b) AS (\n  SELECT 1\n       , 2\n)\n\nSELECT a\nFROM c\n"),
}


@pytest.mark.parametrize("sql,expected", LAID_OUT.values(), ids=LAID_OUT.keys())
def test_a_construct_that_used_to_decline_is_laid_out(sql, expected):
    check(sql, expected)


def test_an_index_on_a_partition_scheme_with_long_names_declines_instead_of_failing():
    """Was a ValueError (an internal error, exit 2): sqlglot's own round trip is what
    fails on it, so it is a decline that says so."""
    sql = ("CREATE INDEX [FK_Fact_Sale] ON [Fact].[Sale]([Bill To Customer Key] ASC) "
           "ON [PS_Date] ([Invoice Date Key]);\n")
    result = fmt(sql)
    assert result.text == sql
    assert [d.kind for d in result.declines] == ["upstream"]


def test_a_column_constraint_with_options_is_the_same_on_the_second_run():
    sql = ("CREATE TABLE t (a int NOT NULL, b int NULL CONSTRAINT [PK_t] PRIMARY KEY CLUSTERED "
           "([a] ASC) WITH (PAD_INDEX = OFF, STATISTICS_NORECOMPUTE = OFF, IGNORE_DUP_KEY = OFF), "
           "CONSTRAINT [AK] UNIQUE NONCLUSTERED ([a] ASC, [b] ASC) WITH (PAD_INDEX = OFF));\n")
    once = fmt(sql)
    assert not once.declines
    assert "PAD_INDEX=OFF" not in once.text and "PAD_INDEX = OFF" in once.text
    assert fmt(once.text).text == once.text


VERBATIM = (("raiserror ('x %d', 16, 1, @a)\n", "RAISERROR ('x %d', 16, 1, @a)\n"),
            ("print 'hi'\n", "PRINT 'hi'\n"), ("throw 50000, 'x', 1\n", "THROW 50000, 'x', 1\n"),
            ("save tran sp1\n", "SAVE TRAN sp1\n"),
            ("deny select on t to u\n", "deny select on t to u\n"))


@pytest.mark.parametrize("sql,expected", VERBATIM)
def test_a_message_or_permission_statement_is_kept_as_written(sql, expected):
    result = fmt(sql)
    assert result.text == expected
    assert result.outcomes == ("verbatim",) and not result.declines


def test_print_inside_a_block_is_kept_as_written_beside_formatted_statements():
    result = fmt("if @a = 1\nbegin\nprint 'x'\nselect b from t\nend\n")
    assert result.text == "IF @a = 1\nBEGIN\n  PRINT 'x'\n\n  SELECT b\n  FROM t\nEND\n"


CUTS = {
    "alter_table_then_drop": "alter table t add a int\ndrop table u",
    "alter_table_then_set": "alter table t add a int\nset nocount on",
    "alter_table_then_if": "alter table t add a int\nif @a = 1 print 'x'",
    "alter_table_then_alter_index": "alter table t add a int\nalter index ix on t rebuild",
    "two_alter_index": "alter index ix on t rebuild\nalter index iy on t rebuild",
    "drop_index_then_select": "drop index ix on t\nselect 1",
    "if_then_alter_index": "if @a = 1 print 'x'\nalter index ix on t rebuild",
    "end_try_begin_catch": "begin try\nselect 1\nend try begin catch\nselect 2\nend catch",
}


@pytest.mark.parametrize("sql", CUTS.values(), ids=CUTS.keys())
def test_statements_that_were_glued_into_one_piece_are_cut(sql):
    pieces = split_statements(sql, "tsql")
    assert "".join(pieces) == sql
    assert len(pieces) >= 2


def test_a_statement_after_alter_table_is_formatted_not_glued_to_it():
    result = fmt("alter table t add a int\ndrop table u\nset nocount on\n")
    assert result.text == "ALTER TABLE t ADD a INT\nDROP TABLE u\nSET NOCOUNT ON\n"
    assert not result.declines


# What sqlglot cannot parse, one valid T-SQL statement per gap name.
GAPS = {
    "a temporary table name that starts with a digit": "select a from #100Match\n",
    "a `db..table.*` select item": "select db1..t.* from db1..t\n",
    "PARSE ... USING culture": "select parse('1' as int using 'en-US') as a\n",
    "the !< and !> operators": "select a from t where a !< 1\n",
    "SET TRANSACTION ISOLATION LEVEL SNAPSHOT": "set transaction isolation level snapshot\n",
    "a SPARSE column": "create table t (a int sparse null)\n",
    "a ROWGUIDCOL column": "create table t (a uniqueidentifier rowguidcol not null)\n",
    "a compound assignment (+=, -=, ...)": "set @i += 1\n",
    "WITH XMLNAMESPACES": "with xmlnamespaces ('u' as ns) select 1 as a for xml path\n",
    "OPENXML ... WITH": "select a from openxml(@h, '/r', 1) with (a int)\n",
}


def test_every_gap_has_a_sample_here_and_a_row_in_the_dialects_page():
    from sqlalign.sqlglotgaps import _GAPS

    names = {name for _, name in _GAPS}
    assert names == set(GAPS), "a gap name changed or was added without a sample"
    page = (ROOT / "docs" / "guide" / "dialects.md").read_text()
    for name in names:
        assert f"`{name}`" in page or name in page, f"dialects.md has no row for {name}"


@pytest.mark.parametrize("name,sql", GAPS.items(), ids=range(len(GAPS)))
def test_valid_tsql_sqlglot_cannot_parse_declines_by_naming_sqlglot(name, sql):
    result = fmt(sql)
    assert result.text == sql, "a decline is byte-identical"
    assert [d.reason for d in result.declines] == [f"sqlglot cannot parse {name}"]
    assert len(result.warnings) == 1
    assert f"(valid T-SQL: sqlglot cannot parse {name})" in result.warnings[0]
    assert re.match(r"line 1: parse error", result.warnings[0])


# ---- review fixes (#324) ----

def _semicolons(sql):
    return sql.count(";")


SEMICOLON_FIRST = {
    "procedure": "create procedure p as\n;with c as (select 1 x)\ninsert into t\nselect x from c\n",
    "script_block": ("if @a = 1\nbegin\n\tbegin select 1 end\n\t;with c as (select 1 x)\n"
                     "\tinsert into t\n\tselect x -- note\n\tfrom c\nend\n"),
    "function": ("create function dbo.f() returns int as begin\n;with c as (select 1 x)\n"
                 "select x from c\nreturn 1 end\n"),
}


@pytest.mark.parametrize("sql", SEMICOLON_FIRST.values(), ids=SEMICOLON_FIRST.keys())
def test_a_semicolon_the_author_wrote_before_a_statement_is_kept(sql):
    result = fmt(sql)
    assert _semicolons(result.text) == _semicolons(sql)
    assert fmt(result.text).text == result.text


def test_a_layout_that_drops_a_structural_semicolon_is_refused(monkeypatch):
    from sqlalign import tsqlbody

    real = tsqlbody._Layout.sequence

    def losing(self, *args, **kwargs):
        return [row.replace("END;", "END") for row in real(self, *args, **kwargs)]

    monkeypatch.setattr(tsqlbody._Layout, "sequence", losing)
    sql = "create procedure p as\nbegin\n  select a from t\nend;\n"
    result = fmt(sql)
    assert result.text == sql and result.declines


def test_a_layout_that_changes_the_case_of_a_name_in_a_condition_is_refused(monkeypatch):
    from sqlalign import bodycase

    monkeypatch.setattr(bodycase, "recase_predicate", lambda cond, dialect, fold: cond.upper())
    for sql in ("if @Total > 1\n  select 1\n",
                "create procedure p as\nbegin\n  while @Total > 1\n    select 1\nend\n"):
        result = fmt(sql)
        assert result.text == sql and result.declines


def test_a_condition_keeps_the_case_of_its_names_and_cases_its_operators():
    assert fmt("if @Total > 1 and not @Done = 1\n  select 1\n").text == (
        "IF @Total > 1 AND NOT @Done = 1\n  SELECT 1\n")


STAYS_ONE_STATEMENT = {
    "drop_default_name": "alter table t drop DF_x\nselect 1",
    "drop_if_exists": "alter table t drop if exists c\nselect 1",
    "event_session": "alter event session s on server drop event x\nselect 1",
    "inside_if": "if @a = 1 alter table t drop column x\nselect 1",
}


@pytest.mark.parametrize("sql", STAYS_ONE_STATEMENT.values(), ids=STAYS_ONE_STATEMENT.keys())
def test_a_drop_clause_inside_an_alter_is_not_a_cut(sql):
    pieces = split_statements(sql, "tsql")
    assert "".join(pieces) == sql
    assert len(pieces) == 2 and pieces[1].strip() == "select 1"


def test_an_alter_table_drop_inside_an_if_is_laid_out_whole():
    result = fmt("if @a = 1 alter table t drop column x\n")
    assert result.text == "IF @a = 1\n  ALTER TABLE t DROP COLUMN x\n"
    assert not result.declines


def test_if_update_in_a_trigger_is_a_condition_not_a_statement():
    sql = ("create trigger dbo.tr on dbo.t after update as begin\n"
           "  if update(a) or columns_updated() > 0\n    update t set b = 1\n"
           "  if update (b) select 1\nend\n")
    result = fmt(sql)
    assert not result.declines and not result.warnings
    assert result.text == (
        "CREATE TRIGGER dbo.tr ON dbo.t AFTER UPDATE AS\nBEGIN\n"
        "  IF update(a) OR columns_updated() > 0\n    UPDATE t\n    SET b = 1\n"
        "\n  IF update (b)\n    SELECT 1\nEND\n")
    assert fmt(result.text).text == result.text


def test_an_inline_function_returning_a_bare_query_keeps_it_with_its_return():
    sql = "create function dbo.g (@a int) returns table as return select a, b from t where a = @a\n"
    result = fmt(sql)
    assert not result.declines
    assert result.text == ("CREATE FUNCTION dbo.g(@a INT)\nRETURNS TABLE\nAS\n"
                           "RETURN SELECT a, b FROM t WHERE a = @a\n")
    assert fmt(result.text).text == result.text


def test_an_inline_function_returning_a_bare_cte_keeps_it_with_its_return():
    sql = ("create function dbo.g () returns table as return with c as (select 1 a) "
           "select a from c\n")
    result = fmt(sql)
    assert "RETURN WITH c AS (SELECT 1 a) SELECT a FROM c" in result.text


def test_an_inline_function_query_in_parentheses_is_laid_out():
    check(
        "create function dbo.g (@a int) returns table as return (select a, b from t "
        "where a = @a)\n",
        "CREATE FUNCTION dbo.g(@a INT)\nRETURNS TABLE\nAS\nRETURN (\n  SELECT a\n       , b\n"
        "  FROM t\n  WHERE a = @a\n)\n")


def test_a_returned_scalar_subquery_is_laid_out_inside_its_parentheses():
    check(
        "create function dbo.f (@a int) returns int as begin return (select max(a) from t) end\n",
        "CREATE FUNCTION dbo.f(@a INT)\nRETURNS INT\nAS\nBEGIN\n  RETURN (\n"
        "    SELECT MAX(a)\n    FROM t\n  )\nEND\n")


def test_a_returned_query_with_a_comment_stays_as_written():
    sql = ("create function dbo.g (@a int) returns table as return (select a /* c */, b "
           "from t) -- end\n")
    assert "RETURN (SELECT a /* c */, b FROM t) -- end" in fmt(sql).text


def test_a_word_after_rollback_tran_is_the_transaction_name():
    sql = "begin try\nselect 1\nend try\nbegin catch rollback tran throw end catch\n"
    result = fmt(sql)
    assert not result.declines
    assert "  ROLLBACK TRAN throw\n" in result.text
    assert fmt(result.text).text == result.text
    assert len(split_statements("rollback transaction throw\nselect 1\n", "tsql")) == 2


def test_a_semicolon_after_begin_is_kept():
    check("begin try;\nselect 1\nend try\nbegin catch\nselect 2\nend catch\n",
          "BEGIN TRY;\n  SELECT 1\nEND TRY\nBEGIN CATCH\n  SELECT 2\nEND CATCH\n")


def test_only_throw_after_a_transaction_word_is_taken_for_its_name():
    assert len(split_statements("commit transaction\ngoto EndSave\n", "tsql")) == 2
    assert len(split_statements("rollback tran\nopen c\n", "tsql")) == 2


# ---- second review (#324) ----

def test_a_query_after_a_return_in_an_if_is_not_its_body():
    result = fmt("if @x = 1 return\nselect 1\n")
    assert not result.declines
    assert result.text == "IF @x = 1\n  RETURN\nSELECT 1\n"
    proc = fmt("create procedure p as\nbegin\n  if @x = 1 return\n  select 1\nend\n")
    assert not proc.declines
    assert proc.text == "CREATE PROCEDURE p AS\nBEGIN\n  IF @x = 1\n    RETURN\n\n  SELECT 1\nEND\n"


def test_return_keeps_the_query_after_it_only_in_an_inline_function():
    assert len(split_statements("return\nselect 1\n", "tsql")) == 2
    scalar = fmt("create function dbo.f() returns int as begin return\nselect 1 end\n")
    assert scalar.text == ("CREATE FUNCTION dbo.f()\nRETURNS INT\nAS\nBEGIN\n  RETURN\n"
                           "  SELECT 1\nEND\n")


CONDITION_NAMES = ("[and] = 1", "t.[Between] = 1", '"Like" = 1', "@Not = 1", "@Is = 1",
                   "#In = 1", "x.In = 1", "a = 'in'", "@Total > 1")


def _condition_change(written: str, cased: str):
    """What the frame guard says of `if <written>` laid out as `if <cased>`, the keywords
    of the condition being the ones the parse finds in `written`."""
    from sqlalign import bodycase, tokenguard
    from sqlalign.style import HOUSE

    source, output = f"if {written} select 1", f"if {cased} select 1"
    spans = bodycase.predicate_spans(written, "tsql") or []
    words = frozenset({0, *(3 + start for start, _ in spans)})
    return tokenguard.first_change_frame(source, output, "tsql", HOUSE, words)


@pytest.mark.parametrize("written", CONDITION_NAMES)
def test_the_condition_guard_refuses_a_changed_name(written):
    assert _condition_change(written, written.upper()) is not None


def test_the_condition_guard_accepts_a_changed_operator_word():
    assert _condition_change("a is not null and b in (1)", "a IS NOT NULL AND b IN (1)") is None


@pytest.mark.parametrize("sql", [
    "alter database d set recovery simple\ndrop table t",
    "alter user u with name = v\ndrop user x",
    "alter role r add member m\ndrop role q",
])
def test_a_drop_that_starts_a_line_after_alter_database_user_or_role_is_a_statement(sql):
    assert len(split_statements(sql, "tsql")) == 2


@pytest.mark.parametrize("sql", [
    "alter role r drop member m\nselect 1",
    "alter login l drop credential c\nselect 1",
    "alter database d set recovery simple drop table t",
])
def test_a_drop_inside_those_alters_is_not_a_cut(sql):
    first = split_statements(sql, "tsql")[0]
    assert first.lstrip().lower().startswith("alter") and "drop" in first.lower()


def test_a_returned_query_written_with_tabs_is_laid_out_like_one_written_with_spaces():
    sql = ("create function dbo.f (@a int) returns int as begin\n declare @x int\n"
           " return (select max(a) /* m */\n\tfrom t\n\t)\nend\n")
    result = fmt(sql)
    assert "\n  RETURN (\n    SELECT MAX(a) /* m */\n    FROM t\n  )\n" in result.text
    assert fmt(sql.replace("\t", "  ")).text == result.text
    assert fmt(result.text).text == result.text
