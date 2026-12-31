"""Field-audit tests for sqlalign --dialect tsql (written against 1.7.0).

Companion to SQLALIGN_REPORT_v1.7.md. Drop this file into sqlalign's `tests/`
directory, or run it against an installed release:

    uvx --with sqlalign==1.7.0 pytest test_field_audit_tsql.py -q -rxX

Two kinds of test:

* Plain tests pin behaviour that 1.7.0 gets RIGHT (findings from the 1.3 and
  1.6 audits that were fixed, and the edge cases that held). They must pass.
* `@OPEN(...)` tests are `xfail(strict=True)`: each asserts the behaviour the
  audit recommends and currently fails. When you fix one it turns into an
  XPASS failure, which is the cue to delete the marker. IDs R1, R2, ... match
  the 1.7 report; N and F IDs are the 1.6 report's, kept for history. A few are style opinions rather than bugs and say so.

Every input and expected output here was produced by running sqlalign 1.7.0.
All SQL is generic: no table, column or object name comes from a real codebase.
"""
import os
import subprocess
import sys
import unicodedata
from pathlib import Path

import pytest

from sqlalign.cli import main
from sqlalign.formatter import format_sql
from sqlalign.splitter import split_statements

_SRC = Path(__file__).parent.parent / "src"


def OPEN(finding):
    return pytest.mark.xfail(strict=True, reason=f"open audit finding {finding}")


def SQLGLOT(finding, limit):
    """A finding that stays open because sqlglot cannot parse the construct: the test says
    what it would take, and fails (as expected) until sqlglot does."""
    return pytest.mark.xfail(
        strict=True, reason=f"{finding}: sqlglot cannot parse {limit} (dialects.md, T-SQL that sqlglot cannot parse)")


def fmt(sql):
    return format_sql(sql, "tsql")


def text(sql):
    return fmt(sql).text


def run_cli(args, cwd):
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
    if _SRC.is_dir():
        env["PYTHONPATH"] = str(_SRC)
    return subprocess.run([sys.executable, "-m", "sqlalign.cli", *args],
                          capture_output=True, cwd=cwd, env=env)


def width(s):
    """Display width: East Asian wide/fullwidth characters take two columns."""
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in s)


def own_line(out, comment):
    return any(line.strip() == comment for line in out.splitlines())


# ───────────────────────────── fixed since 1.3 ─────────────────────────────

GO_IN_STRING = ("EXEC dbo.p @name=N'x',\n  @command=N'SET NOCOUNT ON\nGO\nSELECT a\nFROM t\nGO\n',\n"
                "  @db=N'y'\nGO\n")


def test_c1_go_inside_a_string_literal_is_not_a_batch_separator():
    assert text(GO_IN_STRING) == GO_IN_STRING


def test_c1_go_inside_a_block_comment_is_not_a_batch_separator():
    sql = "/* keep\nGO\nthis */\nselect a from t\n"
    assert "/* keep\nGO\nthis */" in text(sql)


def test_h1_bom_file_formats_and_keeps_its_bom(tmp_path):
    p = tmp_path / "bom.sql"
    p.write_bytes(b"\xef\xbb\xbfselect a, b from t where x = 1\n")
    assert main(["--dialect", "tsql", str(p)]) == 0
    assert p.read_bytes() == b"\xef\xbb\xbfSELECT a\n     , b\nFROM t\nWHERE x = 1\n"


def test_h2_utf8_file_is_read_as_utf8_whatever_the_code_page(tmp_path):
    p = tmp_path / "u8.sql"
    p.write_bytes("select N'café' as x, N'abcde' as y from t\n".encode())
    assert run_cli(["--dialect", "tsql", str(p)], tmp_path).returncode == 0
    assert p.read_bytes().decode() == "SELECT N'café'  AS x\n     , N'abcde' AS y\nFROM t\n"


def test_h2_bytes_cp1252_cannot_map_are_still_valid_utf8(tmp_path):
    p = tmp_path / "quote.sql"
    p.write_bytes("select N'”' as q from t\n".encode())      # U+201D ends in byte 0x9D
    r = run_cli(["--check", "--dialect", "tsql", str(p)], tmp_path)
    assert b"not valid UTF-8" not in r.stderr


SSMS_HEADER = "SET ANSI_NULLS ON\nGO\nSET QUOTED_IDENTIFIER ON\nGO\n"


def test_h3_ssms_header_above_a_procedure_splits_on_go():
    r = fmt(SSMS_HEADER + "CREATE PROCEDURE dbo.p AS\nBEGIN\n  SET NOCOUNT ON;\n  select a from t;\nEND\nGO\n")
    assert r.text.startswith(SSMS_HEADER)
    assert not r.declines


def test_h4_try_catch_procedure_is_not_cut_after_end_try():
    sql = ("CREATE PROC dbo.p AS\nBEGIN TRY\n  select 1;\nEND TRY\nBEGIN CATCH\n  select 2;\n"
           "END CATCH\nGO\n")
    parts = split_statements(sql, "tsql")
    assert "".join(parts) == sql
    assert not any(p.lstrip().upper().startswith("TRY") for p in parts)


def test_h5_procedure_is_rendered_once():
    r = fmt("CREATE PROCEDURE dbo.p @a int AS\nBEGIN\n  SET NOCOUNT ON;\n"
            "  select a, bb from t where a=@a and bb=2;\nEND\n")
    assert not r.declines
    assert r.text.upper().count("CREATE PROCEDURE") == 1
    assert "  WHERE a  = @a\n    AND bb = 2;" in r.text


def test_h6_type_names_keep_their_spelling():
    assert text("create table dbo.t (id int not null, n integer null)\n") == (
        "CREATE TABLE dbo.t (\n    id INT     NOT NULL\n  , n  INTEGER NULL\n)\n")


def test_h6_is_not_null_is_not_rewritten():
    assert "WHEN x IS NOT NULL THEN" in text("select case when x is not null then 1 end as c from t")


def test_h6_subquery_table_alias_stays_bare():
    out = text("select * from a where x = (select max(y) from b bb where bb.k = a.k)")
    assert "FROM b bb WHERE" in out


def test_m1_nolock_table_hint_formats():
    assert text("select a.id from dbo.a a with (nolock) inner join dbo.b b with (nolock) on a.id = b.id\n") == (
        "SELECT a.id\nFROM dbo.a       a WITH (nolock)\nINNER JOIN dbo.b b WITH (nolock) ON a.id = b.id\n")


def test_m4_ssms_table_with_bracketed_types_and_filegroup_formats():
    r = fmt("CREATE TABLE [dbo].[T]([Id] [int] IDENTITY(1,1) NOT NULL, [Name] [varchar](50) NULL) ON [PRIMARY]\n")
    assert r.outcomes == ("formatted",)
    assert r.text == ("CREATE TABLE [dbo].[T] (\n    [Id]   [int]         IDENTITY(1, 1) NOT NULL\n"
                      "  , [Name] [varchar](50) NULL\n)\nON [PRIMARY]\n")


def test_m4_untouched_statement_is_not_reported_as_formatted():
    assert fmt("SELECT 1;\n").outcomes == ("unchanged",)


def test_l1_a_warning_fits_on_one_line():
    r = fmt("alter index ix\non dbo.t\nrebuild\n")
    assert r.warnings and all("\n" not in w for w in r.warnings)


def test_l1_exec_with_go_in_its_string_is_verbatim():
    r = fmt(GO_IN_STRING)
    assert r.text == GO_IN_STRING and r.outcomes == ("verbatim",) and not r.warnings


def test_l3_stdout_keeps_lf_line_endings(tmp_path):
    (tmp_path / "lf.sql").write_bytes(b"SELECT 1;\n")
    assert run_cli(["--stdout", "--dialect", "tsql", "lf.sql"], tmp_path).stdout == b"SELECT 1;\n"


# ───────────────────── edge cases that held (keep them held) ─────────────────────

EDGE = [
    ("/* outer /* inner */ still comment; select 1 */\nselect a from t\n",
     "/* outer /* inner */ still comment; select 1 */\nSELECT a\nFROM t\n"),
    ("select N'-- not a comment; GO' as s from t\n",
     "SELECT N'-- not a comment; GO' AS s\nFROM t\n"),
    ("select 1\nGO 5\nselect 2\n", "SELECT 1\nGO 5\nSELECT 2\n"),
    (";WITH c AS (select a from t)\nselect a from c\n",
     ";WITH c AS (\n  SELECT a\n  FROM t\n)\n\nSELECT a\nFROM c\n"),
    ("select grp, string_agg(name, ',') within group (order by name) as names from t group by grp\n",
     "SELECT grp\n     , STRING_AGG(name, ',') WITHIN GROUP (ORDER BY name) AS names\nFROM t\nGROUP BY grp\n"),
    ("select x.a from [srv-01].db1.dbo.t x where x.b = - 1\n",
     "SELECT x.a\nFROM [srv-01].db1.dbo.t x\nWHERE x.b = -1\n"),
    ("select a-1 as x, a - -1 as y, a*-b as z from t\n",
     "SELECT a - 1  AS x\n     , a - -1 AS y\n     , a * -b AS z\nFROM t\n"),
]


@pytest.mark.parametrize("sql,expected", EDGE)
def test_edge_case_output(sql, expected):
    assert text(sql) == expected


@pytest.mark.parametrize("sql,expected", EDGE)
def test_edge_case_is_idempotent(sql, expected):
    assert text(expected) == expected


UNSUPPORTED = {
    "cross_apply": "select a.id, x.v from dbo.a a cross apply (select top 1 v from dbo.c c where c.id = a.id order by v desc) x\n",
    "select_into_temp": "select id into #tmp from dbo.a where x = 1\n",
    "option_recompile": "select id from dbo.a option (recompile)\n",
    "delete_output_into": "delete from dbo.a output deleted.id into @ids where x = 1\n",
    "delete_with_join": "delete t from dbo.t t inner join dbo.u u on u.id = t.id where u.x = 1\n",
    "update_top": "update top (100) t set a = 1 where b = 2\n",
    "insert_exec": "insert into #r exec dbo.p @a = 1\n",
    "if_object_id_drop": "IF OBJECT_ID('tempdb..#t') IS NOT NULL DROP TABLE #t\n",
    "waitfor": "WAITFOR DELAY '00:00:05'\n",
    "nonclustered_index": "CREATE NONCLUSTERED INDEX [IX_T] ON [dbo].[T] ([Name] ASC) WITH (PAD_INDEX = OFF) ON [PRIMARY]\n",
    "add_default_for": "ALTER TABLE [dbo].[T] ADD  DEFAULT (getdate()) FOR [Created]\n",
    "create_proc_abbreviation": "create proc dbo.p1 as begin select a,b from t where a = 1; end\n",
    "unnamed_primary_key_clustered": "create table dbo.t (id int not null, primary key clustered (id asc))\n",
    "space_function": "select space(5) as pad, a.id from t a\n",
    "datediff_function": "select datediff(day, a.StartDate, getdate()) as m, a.id from t a\n",
    "computed_column": "CREATE TABLE [dbo].[T]([Id] [int] NOT NULL, [Calc] AS ([Amt]*(2)) PERSISTED) ON [PRIMARY]\n",
}


@pytest.mark.parametrize("sql", UNSUPPORTED.values(), ids=UNSUPPORTED.keys())
def test_unsupported_construct_formats(sql):
    assert not fmt(sql).declines


# ─────────────────────── N1: own-line comments must not move ───────────────────────

N1 = {
    "before_and": ("select a\nfrom t\nwhere x = 1\n  -- exclude test accounts\n  and y = 2\n",
                   "-- exclude test accounts"),
    "before_where": ("select a, b\nfrom t\n-- only recent rows\nwhere d > 1\n", "-- only recent rows"),
    "before_join": ("select a.x from dbo.a a\n-- join to b\ninner join dbo.b b on a.id = b.id\n", "-- join to b"),
    "in_cte": ("with c as (\n  select a, b\n  from t\n  -- before where\n  where d > 1\n)\nselect a from c\n",
               "-- before where"),
    "select_item_header": ("select a,\n-- section two\nb,\nc\nfrom t\n", "-- section two"),
    "after_view_body": ("create view dbo.v as\nselect a, b from t\n-- trailing note\n", "-- trailing note"),
}


@pytest.mark.parametrize("sql,comment", N1.values(), ids=N1.keys())
def test_n1_own_line_comment_stays_on_its_own_line(sql, comment):
    assert own_line(text(sql), comment)


# ───────────────────────────── N2–N4: procedures ─────────────────────────────

N2 = {
    "no_semicolons": "CREATE PROCEDURE dbo.p AS\nBEGIN\n  SET NOCOUNT ON\n  select a from t where x = 1\nEND\nGO\n",
    "if_else": ("CREATE PROCEDURE dbo.p @a INT AS\nBEGIN\n  IF @a = 1\n    update t set x = 1 where id = @a;\n"
                "  ELSE\n    select 2;\nEND\nGO\n"),
    "try_catch": ("CREATE PROC dbo.p AS\nBEGIN TRY\n  select a, bb from t where x=1;\nEND TRY\nBEGIN CATCH\n"
                  "  select ERROR_MESSAGE();\nEND CATCH\nGO\n"),
    "ticket_tag_comment": "CREATE PROCEDURE dbo.p AS\n/* [ABC-123] add filter */\nBEGIN\n  select a from t where x = 1;\nEND\nGO\n",
    "comment_in_body": "CREATE PROCEDURE dbo.p AS\nBEGIN\n  -- step 1\n  select a from t;\nEND\nGO\n",
    "no_begin_set": "CREATE PROCEDURE dbo.p AS\nSET NOCOUNT ON;\nselect a from t where x = 1;\nGO\n",
}


@pytest.mark.parametrize("sql", N2.values(), ids=N2.keys())
def test_n2_procedure_body_formats(sql):
    r = fmt(sql)
    assert not r.declines
    assert "SELECT" in r.text


def test_n2_statement_the_engine_cannot_lay_out_stays_as_written_in_a_formatted_body():
    r = fmt("create procedure dbo.p as\nbegin\nprint 'start'\nselect a from t\nend\n")
    assert "  PRINT 'start'\n" in r.text and "  SELECT a\n  FROM t\n" in r.text


def test_n3_procedure_without_begin_end_formats_without_gaining_one():
    r = fmt("CREATE PROCEDURE dbo.p @FileID int AS\nUPDATE t SET x = 1 WHERE id = @FileID\nGO\n")
    assert not r.declines
    assert "BEGIN" not in r.text


PROC = ("CREATE PROCEDURE dbo.p AS\nBEGIN\n  DECLARE @d DATE = GETDATE();\n  DECLARE @n VARCHAR(50);\n"
        "  select @n = name from t where dt = @d;\nEND\nGO\n")


def _body(out):
    lines = out.splitlines()
    return lines[lines.index("BEGIN") + 1:max(i for i, s in enumerate(lines) if s.startswith("END"))]


def test_n4_this_procedure_does_format():
    assert fmt(PROC).outcomes[0] == "formatted"


def test_n4_procedure_body_is_indented():
    assert all(line.startswith(" ") for line in _body(text(PROC)) if line.strip())


def test_n4_no_semicolon_is_added_after_end():
    assert "END;" not in text(PROC)


def test_n4_consecutive_declares_are_not_separated_by_blank_lines():
    assert "GETDATE();\n\nDECLARE" not in text(PROC)


# ─────────────────────── N5: statements without semicolons ───────────────────────

def test_n5_two_statements_without_semicolons_are_two_statements():
    r = fmt("select a from t\nselect b from u\n")
    assert r.statements == 2 and not r.declines
    assert r.text == "SELECT a\nFROM t\nSELECT b\nFROM u\n" or r.text == "SELECT a\nFROM t\n\nSELECT b\nFROM u\n"


def test_n5_lines_can_select_the_second_statement(tmp_path):
    (tmp_path / "x.sql").write_text("select a from t\n\nselect   b from u\n")
    r = run_cli(["--stdout", "--lines", "3:3", "--dialect", "tsql", "x.sql"], tmp_path)
    assert r.stdout.replace(b"\r\n", b"\n") == b"select a from t\n\nSELECT b\nFROM u\n"


# ───────────────────────────── N6: width and alignment ─────────────────────────────

def longest(s):
    return max(len(line) for line in s.splitlines())


OUTLIER = ("select t.a as a1, t.b as a2, rtrim(cast(t.col1 as varchar)) + rtrim(cast(t.col2 as varchar))"
           " + '|' + t.col3 + '|' + t.col4 + '|' + t.col5 as rec from t\n")


@OPEN("N6 (declined upstream: alignment is not capped)")
def test_n6_one_long_item_does_not_set_the_alias_column():
    assert text(OUTLIER).startswith("SELECT t.a AS a1\n     , t.b AS a2\n")


@OPEN("N6 (declined upstream: alignment is not capped)")
def test_n6_one_long_predicate_does_not_set_the_operator_column():
    out = text("select a from t where a = 1 and a_much_longer_column_name_here"
               " + another_long_column_name_here + third_long_column_name > 2\n")
    assert "WHERE a = 1\n" in out


CHAIN = ("select rtrim(t.c1)\n  + '|' + rtrim(t.c2)\n  + '|' + rtrim(t.c3)\n  + '|' + rtrim(t.c4)\n"
         "  + '|' + rtrim(t.c5)\n  + '|' + rtrim(t.c6)\n  + '|' + rtrim(t.c7)\n  + '|' + rtrim(t.c8) as rec\nfrom t\n")


def test_n6_hand_wrapped_concatenation_is_not_joined_past_width():
    assert longest(CHAIN) <= 100
    assert longest(text(CHAIN)) <= 100


def test_n6_subquery_in_where_wraps_at_width():
    sql = ("select * from a where x = (select max(y) from b bb where bb.k = a.k"
           " and bb.longcolumnname = a.longcolumnname and bb.other = 1)\n")
    assert longest(text(sql)) <= 100


def test_n6_merge_is_laid_out_over_lines():
    sql = ("merge dbo.t as tgt using dbo.s as src on tgt.id = src.id when matched then update set tgt.v = src.v"
           " when not matched then insert (id, v) values (src.id, src.v);\n")
    assert len(text(sql).splitlines()) > 1


def test_n6_formatting_never_makes_a_table_wider_than_width_and_than_its_source():
    sql = ("CREATE TABLE [dbo].[T](\n\t[Id] [int] NOT NULL,\n\t[AVeryLongColumnNameThatSetsThePadding] [int] NULL,\n"
           "\t[Name] [varchar](100) COLLATE SQL_Latin1_General_CP1_CI_AS NOT NULL\n) ON [PRIMARY]\n")
    assert longest(sql.expandtabs(4)) <= 100
    assert longest(text(sql)) <= 100


def test_n6_stacked_constraint_options_are_not_joined_past_width():
    sql = ("CREATE TABLE [dbo].[T](\n\t[Id] [int] NOT NULL,\n CONSTRAINT [PK_T] PRIMARY KEY CLUSTERED \n(\n\t[Id] ASC\n"
           ")WITH (PAD_INDEX = OFF, STATISTICS_NORECOMPUTE = OFF, IGNORE_DUP_KEY = OFF) ON [PRIMARY]\n) ON [PRIMARY]\n")
    assert longest(text(sql)) <= 100


# ───────────────────────────── N7: aliases as written ─────────────────────────────

def test_n7_bare_column_alias_stays_bare():
    assert text("select 1 x from t\n") == "SELECT 1 x\nFROM t\n"


def test_n7_pivot_alias_stays_bare():
    out = text("select * from (select a, b, c from t) s pivot (sum(c) for b in ([x], [y])) p\n")
    assert out.rstrip().endswith(") p")


# ───────────────────────────── N8: performance ─────────────────────────────

def test_n8_opaque_regions_are_scanned_about_once_per_character(monkeypatch):
    """Deterministic stand-in for a timing test: 1.6.0 probes `_region_end`
    5.4 times per input character (12.3M calls over 889 real views)."""
    from sqlalign import scan
    calls = [0]
    real = scan._region_end

    def counting(*a, **k):
        calls[0] += 1
        return real(*a, **k)

    monkeypatch.setattr(scan, "_region_end", counting)
    scan.regions.cache_clear()
    sql = ("select " + ", ".join(f"t.col{i} as c{i}" for i in range(80))
           + " from dbo.t t where t.a = 1 and t.b = 'x'\n")
    assert fmt(sql).outcomes == ("formatted",)
    assert 0 < calls[0] / len(sql) <= 1.5


# ───────────────────────────── N9, N10 ─────────────────────────────

N9 = ["update t set note = 'x; -- y' where id = 1\n", "select 'a; -- b' as s from t\n", "EXEC('select 1; -- x')\n"]


@pytest.mark.parametrize("sql", N9)
def test_n9_semicolon_and_dashes_in_a_string_never_change_it(sql):
    assert sql.split("'")[1] in text(sql)


@pytest.mark.parametrize("sql", N9)
def test_n9_semicolon_and_dashes_in_a_string_are_not_an_internal_error(sql):
    assert not any("internal formatter error" in w for w in fmt(sql).warnings)


def test_n10_report_does_not_go_to_stdout_with_stdout(tmp_path):
    (tmp_path / "ok.sql").write_text("select a from t\n")
    r = run_cli(["--stdout", "--report", "--dialect", "tsql", "ok.sql"], tmp_path)
    assert r.stdout.replace(b"\r\n", b"\n") == b"SELECT a\nFROM t\n"


# ───────────────────────────── N11: smaller items ─────────────────────────────

@OPEN("N11a (design decision)")
def test_n11a_check_does_not_exit_zero_on_a_file_it_cannot_parse(tmp_path):
    p = tmp_path / "bad.sql"
    p.write_text("select from where\n")
    assert main(["--check", "--dialect", "tsql", str(p)]) != 0


def test_n11a_check_exits_one_when_a_file_needs_formatting(tmp_path):
    p = tmp_path / "ok.sql"
    p.write_text("select a from t\n")
    assert main(["--check", "--dialect", "tsql", str(p)]) == 1


def test_n11b_tsql_keeps_the_iso_not_equal_operator():
    assert "x <> 1" in text("select a from t where x <> 1\n")


def test_n11c_alignment_counts_wide_characters_as_two_columns():
    lines = text("select [Größe] as größe, N'日本' as j from t\n").splitlines()
    assert width(lines[0][:lines[0].index(" AS ")]) == width(lines[1][:lines[1].index(" AS ")])


def test_n11e_each_statement_starts_on_its_own_line():
    assert "; SELECT" not in text("select 'a; b' as s from t; select 2\n")


def test_n11f_short_insert_column_list_stays_on_the_insert_line():
    assert text("insert into dbo.x (alpha, beta, gamma) values (1, 2, 3)\n").startswith(
        "INSERT INTO dbo.x (alpha, beta, gamma)\n")


def test_n11g_top_percent_with_ties_is_laid_out():
    assert "\nFROM t\n" in text("select top (10) percent with ties a from t order by a\n")


def test_n11h_leading_comment_in_a_cte_body_formats():
    assert not fmt("with c as (\n  -- recent only\n  select a, b from t\n)\nselect a from c\n").declines


def test_n11i_every_decline_warning_names_a_line():
    r = fmt("select 1\nGO\nalter index ix on dbo.t rebuild\n")
    assert r.warnings and all(w.startswith("line 3:") for w in r.warnings)


# ─────────────── second review: correctness (report F1–F3) ───────────────

F1 = {
    "select_then_delete": ("select @rc = 0\ndelete from t where a = 1\n", "AS delete"),
    "in_procedure_body": ("create procedure dbo.p as\nbegin\nselect @rc = 0\ndelete from t where a = 1;\nend\n",
                          "AS delete"),
    "union_then_commit": ("select 1 union all select 2\ncommit\n", "AS commit"),
}


@pytest.mark.parametrize("sql,broken", F1.values(), ids=F1.keys())
def test_f1_next_statement_is_not_turned_into_a_column_alias(sql, broken):
    """`SELECT @rc = 0 AS delete FROM t` does not compile: valid SQL in, syntax error out."""
    assert broken not in text(sql)


F2 = {
    "unqualified_table_function": ("select s.Item from fn_Split(@list, ',') s where s.Item != ''\n", "fn_Split("),
    "qualified_in_alias_equals_form": ("select Total = dbo.udf_GetTotal(o.Id), o.Id from Orders o\n", "dbo.udf_GetTotal("),
}


@pytest.mark.parametrize("sql,name", F2.values(), ids=F2.keys())
def test_f2_user_defined_function_name_keeps_its_case(sql, name):
    assert name in text(sql)


def test_f2_qualified_function_with_as_alias_keeps_its_case():
    assert "dbo.udf_GetTotal(o.Id) AS Total" in text("select dbo.udf_GetTotal(o.Id) as Total from Orders o\n")


def test_f3_double_quoted_token_keeps_its_quotes():
    """Under QUOTED_IDENTIFIER OFF, "hello" is a string and [hello] is a column."""
    assert '"hello"' in text('select c from t where c = "hello"\n')


# ─────────────── second review: silent fallback and messages ───────────────

ALIAS_EQUALS = ("SELECT Total = a.Amount + a.Tax, Name = RTRIM(a.First) + ' ' + RTRIM(a.Last), a.Id FROM dbo.Accounts a"
                " INNER JOIN dbo.Owners o ON o.Id = a.OwnerId WHERE a.Status = 'A' AND o.Region = 'N'\n")


def test_f8_alias_equals_select_list_is_laid_out_or_reported():
    r = fmt(ALIAS_EQUALS)
    assert r.outcomes == ("formatted",) or r.declines


def test_f14_computed_column_is_not_an_internal_error():
    r = fmt("CREATE TABLE [dbo].[T]([Id] [int] NOT NULL, [Calc] AS ([Amt]*(2)) PERSISTED) ON [PRIMARY]\n")
    assert not any("internal formatter error" in w for w in r.warnings)


def test_f11_set_option_in_a_procedure_body_is_fully_cased():
    out = text("create procedure dbo.p1 @a int as\nbegin\nset nocount on;\nselect a from t where a = @a;\nend\n")
    assert "SET NOCOUNT ON;" in out


# ═══════════════════════ 1.7 audit (report R1–R33) ═══════════════════════

# ── R4 (regression from 1.6): lower-case MAX declines the whole statement ──

MAX_CASES = {
    "declare": "declare @s nvarchar(max)\n",
    "cast": "select cast(a as varchar(max)) as v from t\n",
    "create_table": "create table dbo.t (a nvarchar(max) null)\n",
}


@pytest.mark.parametrize("sql", MAX_CASES.values(), ids=MAX_CASES.keys())
def test_r4_lower_case_max_length_does_not_decline(sql):
    r = fmt(sql)
    assert not r.declines, r.warnings


def test_r4_procedure_with_a_max_parameter_formats():
    r = fmt("create procedure dbo.p @j nvarchar(max) as\nbegin\nselect a from t where b = 1\nend\n")
    assert not r.declines, r.warnings


def test_r4_upper_case_max_already_works():
    assert fmt("declare @s varchar(MAX)\n").outcomes == ("cased",)


# ── R8: CREATE TABLE #temp is reported as a sqlalign bug ──

@pytest.mark.parametrize("sql", ["create table #t (a int)\n", "create table #t (a int, b varchar(10) not null);\n"])
def test_r8_local_temp_table_formats(sql):
    r = fmt(sql)
    assert not any("sqlalign bug" in w for w in r.warnings), r.warnings
    assert r.text.startswith("CREATE TABLE #t (")


def test_r8_global_temp_table_already_formats():
    assert fmt("create table ##g (a int)\n").outcomes == ("formatted",)


# ── R9: ALTER PROCEDURE is not handled like CREATE PROCEDURE ──

def test_r9_alter_procedure_formats_like_create_procedure():
    out = text("alter procedure dbo.p as\nbegin\nselect a from t\nend\n")
    assert out == "ALTER PROCEDURE dbo.p AS\nBEGIN\n  SELECT a\n  FROM t\nEND\n"


def test_r9_create_or_alter_procedure_already_formats():
    out = text("create or alter procedure dbo.p as\nbegin\nselect a from t\nend\n")
    assert "BEGIN\n  SELECT a\n  FROM t\nEND" in out


# ── R6: IF / WHILE / nested BEGIN … END outside a procedure are not laid out ──

TOP_BLOCKS = {
    "if_else": "if @x = 1\nselect 1 as a\nelse\nselect 2 as a\n",
    "while": "while @i < 5\nbegin\nset @i = @i + 1\nend\n",
    "nested_if": "if @a = 1\nbegin\n  if @b = 1\n  begin\n    select 1 as x\n  end\nend\n",
}


@pytest.mark.parametrize("sql", TOP_BLOCKS.values(), ids=TOP_BLOCKS.keys())
def test_r6_control_flow_in_a_script_is_laid_out_as_in_a_procedure(sql):
    r = fmt(sql)
    assert not r.declines, r.warnings


# The same blocks as a procedure body lays them out: `BEGIN` and `END` on lines of their own,
# the body two columns in, a one-statement body under its `IF`. (Until 1.8 a script block was
# left as written: 1.7.1 pinned that here, and this is the layout that replaced it.)
TOP_BLOCKS_LAID_OUT = {
    "if_else": "IF @x = 1\n  SELECT 1 AS a\nELSE\n  SELECT 2 AS a\n",
    "while": "WHILE @i < 5\nBEGIN\n  SET @i = @i + 1\nEND\n",
    "nested_if": "IF @a = 1\nBEGIN\n  IF @b = 1\n  BEGIN\n    SELECT 1 AS x\n  END\nEND\n",
}


@pytest.mark.parametrize("name", TOP_BLOCKS, ids=TOP_BLOCKS.keys())
def test_r6_script_block_is_laid_out_and_stays_laid_out(name):
    out = text(TOP_BLOCKS[name])
    assert out == TOP_BLOCKS_LAID_OUT[name]
    assert text(out) == out


# ── R10: statement words the splitter does not cut before ──

CURSOR_PROC = ("create procedure dbo.p as\nbegin\ndeclare @a int\ndeclare c cursor local fast_forward for\n"
               "select a from t\nopen c\nfetch next from c into @a\nwhile @@fetch_status = 0\nbegin\n"
               "update u set b = @a where id = @a\nfetch next from c into @a\nend\nclose c\ndeallocate c\nend\n")


def test_r10_cursor_statements_are_cut_without_semicolons():
    r = fmt(CURSOR_PROC)
    assert not any("parse error" in w for w in r.warnings), r.warnings


def test_r10_revert_and_goto_are_statement_starts():
    r = fmt("execute as user = 'u1'\nselect a from t\nrevert\n")
    assert not r.declines, r.warnings


# ── R13: SET IDENTITY_INSERT ──

def test_r13_identity_insert_off_is_not_a_bare_alias():
    r = fmt("select a from t\nset identity_insert dbo.MyTable off\n")
    assert not any("bare alias" in w for w in r.warnings), r.warnings


def test_r13_identity_insert_is_cased_like_other_set_options():
    assert text("set identity_insert dbo.MyTable on\n") == "SET IDENTITY_INSERT dbo.MyTable ON\n"


# ── R16: constructs still declined that are common in T-SQL ──

COVERAGE17 = {
    "merge_without_into": ("merge dbo.t as tgt using dbo.s as src on tgt.id = src.id\n"
                           "when matched then update set a = src.a;\n"),
    "case_comment_before_first_when": "select case\n  -- one\n  when a = 1 then 'x'\n  else 'y'\nend as c from t\n",
    "for_xml_path": "select a from t\nfor xml path('')\n",
    "compound_assignment": "declare @i int = 0\nset @i += 1\n",
    "raiserror_with_nowait": "raiserror('x', 0, 1) with nowait\n",
    "raiserror_variable": "raiserror(@m, 16, 1)\n",
    "create_function_scalar": ("create function dbo.f (@a int) returns int as\nbegin\ndeclare @r int\n"
                               "select @r = a from t where b = @a\nreturn @r\nend\n"),
    "create_function_inline": "create function dbo.f (@a int) returns table as return (select a from t where b = @a)\n",
    "create_trigger": ("create trigger dbo.tr on dbo.t after insert as\nbegin\nset nocount on\n"
                       "update t set a = 1 from t join inserted i on i.id = t.id\nend\n"),
    "textimage_on": "CREATE TABLE [dbo].[t]([a] [int] NOT NULL, [b] [varchar](MAX) NULL) ON [PRIMARY] TEXTIMAGE_ON [PRIMARY]\n",
    "with_xmlnamespaces": "with xmlnamespaces ('urn:x' as x)\nselect a from t\n",
}


# What sqlglot cannot parse, and so stays a decline that names sqlglot.
LIMITS17 = {
    "compound_assignment": "`SET @i += 1`",
    "with_xmlnamespaces": "WITH XMLNAMESPACES",
}


@pytest.mark.parametrize("sql", [
    pytest.param(v, id=k, marks=[SQLGLOT("R16", LIMITS17[k])] if k in LIMITS17 else [])
    for k, v in COVERAGE17.items()])
def test_r16_construct_formats(sql):
    r = fmt(sql)
    assert not r.declines, r.warnings


@pytest.mark.parametrize("sql", COVERAGE17.values(), ids=COVERAGE17.keys())
def test_r16_declined_construct_is_byte_identical(sql):
    """A statement that declines comes back exactly as written (when it is the only one)."""
    r = fmt(sql)
    if r.declines and not r.outcomes:
        assert r.text == sql


# ── R17: blank lines around structural lines in a procedure body (style) ──

def test_r17_multi_line_statement_before_if_gets_a_blank_line():
    out = text("create procedure dbo.p as\nbegin\nbegin tran\nupdate t set a = 1\nif @@error <> 0\n"
               "begin\nrollback tran\nreturn 1\nend\ncommit tran\nend\n")
    assert "  SET a = 1\n\n  IF" in out


def test_r17_label_is_not_followed_by_a_blank_line():
    out = text("create procedure dbo.p as\nbegin\nif @@rowcount = 0 goto fail\nselect 1 as a\nreturn 0\nfail:\n"
               "select 2 as a\nreturn 1\nend\n")
    assert "fail:\n\n" not in out


# ── 1.7 behaviour that holds (keep it held) ──

PROC17 = {
    "if_without_begin_else": ("create procedure dbo.p @a int as\nbegin\nif @a = 1\nupdate t set x = 1 where id = @a\n"
                              "else\nupdate t set x = 2 where id = @a\nselect x from t where id = @a\nend\n",
                              "BEGIN\n  IF @a = 1\n    UPDATE t\n    SET x = 1\n    WHERE id = @a\n  ELSE\n    UPDATE t\n"
                              "    SET x = 2\n    WHERE id = @a\n\n  SELECT x\n  FROM t\n  WHERE id = @a\nEND\n"),
    "else_if_chain": ("create procedure dbo.p @a int as\nbegin\nif @a = 1 select 1 as r\nelse if @a = 2 select 2 as r\n"
                      "else select 3 as r\nend\n",
                      "  IF @a = 1\n    SELECT 1 AS r\n  ELSE IF @a = 2\n    SELECT 2 AS r\n  ELSE\n    SELECT 3 AS r\n"),
    "begin_tran_is_not_a_block": ("create procedure dbo.p as\nbegin\nbegin tran\nupdate t set a = 1\ncommit tran\nend\n",
                                  "  BEGIN TRAN\n"),
    "comment_between_if_and_statement": ("create procedure dbo.p @a int as\nbegin\nif @a = 1\n  -- only when one\n"
                                         "  select 1 as x\nend\n", "  IF @a = 1\n    -- only when one\n    SELECT 1 AS x\n"),
    "keywords_in_strings_and_brackets": ("create procedure dbo.p as\nbegin\nselect 'end' as e, [begin] from t\nend\n",
                                         "SELECT 'end' AS e"),
}


@pytest.mark.parametrize("sql,expected", PROC17.values(), ids=PROC17.keys())
def test_procedure_layout_holds(sql, expected):
    r = fmt(sql)
    assert expected in r.text
    assert fmt(r.text).text == r.text


SPLIT17 = {
    "update_set_where": "update t set a = 1\nwhere b = 2\nselect a from t\n",
    "insert_select": "insert into t (a)\nselect a from u\nselect b from v\n",
    "cte_then_delete": "with x as (select a from t)\ndelete from x\n",
    "case_end_on_its_own_line": "select case when a = 1 then 'x'\nend as c\nfrom t\n",
    "with_nolock": "select a from t with (nolock)\nwhere a = 1\n",
    "keyword_in_string": "select 'x\nselect y\ndelete' as s from t\nselect 2 as b\n",
    "keyword_in_block_comment": "select a from t\n/* delete from t\nselect */\nselect b from u\n",
}


@pytest.mark.parametrize("sql", SPLIT17.values(), ids=SPLIT17.keys())
def test_split_without_semicolons_is_lossless(sql):
    """Non-whitespace characters, case-folded, are unchanged by formatting."""
    out = text(sql)
    def squash(s):
        return "".join(s.split()).upper()

    assert squash(out).replace(";", "") == squash(sql).replace(";", "")


# ═══════════════ 1.7 audit, second (independent) review ═══════════════

def _indent(out, line):
    """Leading spaces of the first output line whose stripped text is `line`."""
    for row in out.splitlines():
        if row.strip() == line:
            return len(row) - len(row.lstrip())
    raise AssertionError(f"{line!r} not in output")


# ── R1: a statement after a brace-less IF / ELSE body is printed inside it ──

AFTER_IF = ("CREATE PROCEDURE dbo.p AS\nBEGIN\n    IF @a = 1\n        RETURN\n    OPEN c\n    IF @a = 2\n"
            "        EXEC dbo.q\n    ELSE\n        EXEC dbo.r\n    CLOSE c\n    DEALLOCATE c\nEND\n")


def test_r1_statement_after_a_brace_less_if_body_is_not_indented_under_it():
    out = text(AFTER_IF)
    assert _indent(out, "OPEN c") == _indent(out, "IF @a = 1")


def test_r1_statement_after_a_brace_less_else_body_is_not_indented_under_it():
    out = text(AFTER_IF)
    assert _indent(out, "CLOSE c") == _indent(out, "IF @a = 2")
    assert _indent(out, "DEALLOCATE c") == _indent(out, "IF @a = 2")


def test_r1_goto_after_an_if_body_keeps_the_body_indent():
    out = text("CREATE PROCEDURE dbo.p AS\nBEGIN\nIF @a = 1\nRETURN\nGOTO done\ndone:\nSELECT 1 AS a\nEND\n")
    assert _indent(out, "GOTO done") == _indent(out, "IF @a = 1")


# ── R2: a `;` is added to the code when the last comment ends in `;` ──

@pytest.mark.parametrize("sql", ["SELECT a FROM t\n--WHERE b = 1;\n", "SELECT a FROM t -- note;\n"])
def test_r2_semicolon_inside_a_comment_does_not_add_a_terminator(sql):
    code = "\n".join(line.split("--")[0] for line in text(sql).splitlines())
    assert ";" not in code


# ── R3: output that changes again on a second pass ──

NOT_IDEMPOTENT = {
    "insert_exec_arguments_on_later_lines": ("CREATE PROCEDURE dbo.p AS\nBEGIN\n    INSERT INTO t (a)\n    EXEC dbo.q\n"
                                             "        @x = 1,\n        @y = 2\nEND\n"),
    "comment_with_trailing_space_after_select": "CREATE PROCEDURE dbo.p AS\nBEGIN\n  SELECT\n  --DISTINCT \n  a FROM u\nEND\n",
}


@pytest.mark.parametrize("sql", NOT_IDEMPOTENT.values(), ids=NOT_IDEMPOTENT.keys())
def test_r3_procedure_body_is_idempotent(sql):
    once = text(sql)
    assert text(once) == once


# ── R5: DELETE without FROM is an internal error (exit 2 from the CLI) ──

def test_r5_delete_without_from_is_not_an_internal_error():
    r = fmt("DELETE t WHERE a = 1\n")
    assert not any("internal formatter error" in w for w in r.warnings), r.warnings


def test_r5_delete_without_from_does_not_fail_check(tmp_path):
    (tmp_path / "d.sql").write_bytes(b"DELETE t WHERE a = 1\n")
    assert run_cli(["--check", "--dialect", "tsql", "d.sql"], tmp_path).returncode != 2


# ── R6: top-level blocks are flattened ──

def test_r6_body_of_a_top_level_block_is_not_moved_to_column_zero():
    out = text("IF @a = 1\nBEGIN\n    SELECT a FROM t\n    IF @b = 2\n    BEGIN\n        UPDATE t SET a = 1\n    END\nEND\n")
    assert _indent(out, "SELECT a") > 0 or out.startswith("IF @a = 1\nBEGIN\n    SELECT a FROM t\n")


# ── R7: a file where nothing is formatted is still rewritten ──

JOB = ("BEGIN TRANSACTION\nDECLARE @rc INT\nSELECT @rc = 0\nEXEC @rc = dbo.q @a = N'x',\n\t\t@b = 1\n"
       "EXEC @rc = dbo.r @id = 1\nCOMMIT TRANSACTION\nGOTO EndSave\n"
       "QuitWithRollback:\nROLLBACK TRANSACTION\nEndSave:\nGO\n")


def test_r7_file_with_nothing_formatted_is_left_byte_identical():
    r = fmt(JOB)
    assert "formatted" not in r.outcomes and "cased" not in r.outcomes
    assert r.text == JOB


def test_r7_if_goto_does_not_swallow_the_next_statement():
    r = fmt("IF (@rc <> 0) GOTO done\nEXEC @rc = dbo.r @id = 1\n")
    assert not any("parse error" in w for w in r.warnings), r.warnings


def test_r7_if_goto_is_laid_out_in_a_script_and_does_not_swallow_the_next_statement():
    out = text("IF (@rc <> 0) GOTO done\nEXEC @rc = dbo.r @id = 1\n")
    assert out == "IF (@rc <> 0)\n  GOTO done\nEXEC @rc = dbo.r @id = 1\n"


# ── R11: one comment declines a whole procedure ──

PROC_COMMENTS = {
    "comment_between_parameters": ("CREATE PROCEDURE dbo.p\n  @a INT, -- the id\n  @b INT\nAS\nBEGIN\n"
                                   "  SELECT a FROM t WHERE a = @a\nEND\n"),
    "block_comment_after_a_statement": "CREATE PROCEDURE dbo.p AS\nBEGIN\n  SELECT a FROM t\n  SELECT b FROM u /* tail */\nEND\n",
}


@pytest.mark.parametrize("sql", PROC_COMMENTS.values(), ids=PROC_COMMENTS.keys())
def test_r11_one_comment_does_not_decline_the_whole_procedure(sql):
    assert "formatted" in fmt(sql).outcomes


# ── R12: ;WITH ──

def test_r12_semicolon_before_with_is_not_a_token_change():
    r = fmt("CREATE PROCEDURE dbo.p AS\nBEGIN\n    SET NOCOUNT ON;\n\n    ;WITH c AS (SELECT a FROM t)\n"
            "    INSERT INTO u (a)\n    SELECT a FROM c;\nEND\n")
    assert not any("token changed" in w for w in r.warnings), r.warnings


# ── R14: untouched statements reported as handled, with no warning ──

def test_r14_string_alias_is_laid_out_or_reported():
    r = fmt("SELECT a AS 'my alias', b FROM t WHERE c = 1\n")
    assert r.outcomes == ("formatted",) or r.declines


def test_r14_datepart_names_are_cased_consistently():
    out = text("SELECT DATEPART(month, d), DATEPART(dd, d), DATEADD(yy, 1, a), DATEDIFF(day, a, b) FROM t\n")
    parts = [out.split("DATEPART(")[1].split(",")[0], out.split("DATEPART(")[2].split(",")[0],
             out.split("DATEADD(")[1].split(",")[0], out.split("DATEDIFF(")[1].split(",")[0]]
    assert all(p.isupper() for p in parts) or all(p.islower() for p in parts), parts


# ── R15: keyword_case = "lower" and an OUTPUT parameter ──

def test_r15_lower_keyword_case_formats_a_procedure_with_an_output_parameter(tmp_path):
    (tmp_path / "p.sql").write_bytes(b"CREATE PROCEDURE dbo.p @a INT OUTPUT AS SELECT 1\n")
    r = run_cli(["--stdout", "--dialect", "tsql", "--keyword-case", "lower", "p.sql"], tmp_path)
    assert b"header would change" not in r.stderr


# ── R17 (style): a parameter list written one per line is joined past the width ──

def test_r17_long_parameter_list_is_not_joined_past_the_width():
    sql = ("CREATE PROCEDURE dbo.p\n" + ",\n".join(f"  @parameter_number_{i} VARCHAR(50) = NULL" for i in range(8))
           + "\nAS\nBEGIN\n  SELECT 1 AS a\nEND\n")
    assert longest(text(sql)) <= 100


# ═══════════════ 1.7 audit, third pass: what else is missing for 1.8 ═══════════════

# ── R18: more wrong cuts by the statement splitter ──

def test_r18_drop_table_followed_by_if_is_two_statements():
    r = fmt("drop table #t\nif @@error = 0\n  commit transaction\n")
    assert not any("parse error" in w for w in r.warnings), r.warnings


def test_r18_comment_after_with_does_not_split_the_cte_from_its_query():
    out = text("with -- the ctes\nc as (select a from t)\nselect a from c\n")
    assert "\n\nSELECT" not in out and "\n\nselect" not in out


def test_r18_label_after_a_statement_is_not_glued_to_it():
    r = fmt("create procedure dbo.p as\nbegin\nselect a from t\ndone:\nselect b from u\nend\n")
    assert not any("parse error" in w for w in r.warnings), r.warnings


# ── R19: names the layout upper-cases but the token guard refuses (same class as R4) ──

GUARD_WORDS = {
    "openquery": "select a from openquery([srv-01], 'select a from t') q\n",
    "openrowset": "select a from openrowset('SQLNCLI', 'x', 'select 1') q\n",
    "string_split": "select value from string_split(@s, ',') s\n",
    "containstable": "select a from containstable(t, a, 'x') c\n",
    "declare_as_type": "declare @a as varchar(10) = 'x'\n",
}


@pytest.mark.parametrize("sql", GUARD_WORDS.values(), ids=GUARD_WORDS.keys())
def test_r19_layout_and_token_guard_agree(sql):
    r = fmt(sql)
    assert not any("token changed" in w for w in r.warnings), r.warnings


# ── R20: valid T-SQL that is a parse error ──

PARSE18 = {
    "temp_table_name_starting_with_a_digit": "select a into #100Match from t\n",
    "double_dot_name_with_star": "select db1..t.* from db1.dbo.t\n",
    "parse_using_culture": "select parse(a as date using 'en-US') as d from t\n",
    "not_less_than_operator": "select a from t where b !< 1 and c !> 2\n",
    "isolation_level_snapshot": "set transaction isolation level snapshot\n",
    "sparse_column": "create table dbo.t (a int sparse null)\n",
    "rowguidcol": "create table dbo.t (a uniqueidentifier rowguidcol not null)\n",
    "openxml_with": "select a from openxml(@h, '/r', 1) with (a int) x\n",
    "throw": "throw 50000, 'x', 1\n",
    "save_tran": "save tran s1\n",
    "deny": "deny select on dbo.t to r1\n",
}


# The rest is valid T-SQL that sqlglot cannot parse: a decline that says so.
LIMITS18 = {
    "temp_table_name_starting_with_a_digit": "a temporary table name that starts with a digit",
    "double_dot_name_with_star": "a `db..table.*` select item",
    "parse_using_culture": "PARSE ... USING culture",
    "not_less_than_operator": "the !< and !> operators",
    "isolation_level_snapshot": "SET TRANSACTION ISOLATION LEVEL SNAPSHOT",
    "sparse_column": "a SPARSE column",
    "rowguidcol": "a ROWGUIDCOL column",
    "openxml_with": "OPENXML ... WITH",
}


@pytest.mark.parametrize("sql", [
    pytest.param(v, id=k, marks=[SQLGLOT("R20", LIMITS18[k])] if k in LIMITS18 else [])
    for k, v in PARSE18.items()])
def test_r20_valid_tsql_is_not_a_parse_error(sql):
    r = fmt(sql)
    assert not any("parse error" in w for w in r.warnings), r.warnings


# ── R21: more constructs that decline ──

COVERAGE18 = {
    "join_hint": "select a from t inner hash join u on u.a = t.a\n",
    "view_with_schemabinding": "create view dbo.v with schemabinding as select a from dbo.t\n",
    "data_compression": "create table dbo.t (a int) with (data_compression = page)\n",
    "datename": "select datename(month, a) as m from t\n",
    "eomonth": "select eomonth(a) as e from t\n",
    "merge_output": "merge into t using u on t.a = u.a when matched then update set b = u.b output $action;\n",
    "create_type": "create type dbo.tt as table (a int)\n",
    "create_synonym": "create synonym dbo.s for dbo.t\n",
    "alter_index_rebuild": "alter index ix on dbo.t rebuild\n",
    "update_statistics": "update statistics dbo.t\n",
    "return_at_top_level": "return\n",
}


LIMITS21 = {
    "create_type": "CREATE TYPE (read as an opaque command)",
    "create_synonym": "CREATE SYNONYM (read as an opaque command)",
    "alter_index_rebuild": "ALTER INDEX (read as an opaque command)",
    "update_statistics": "UPDATE STATISTICS (read as an opaque command)",
}


@pytest.mark.parametrize("sql", [
    pytest.param(v, id=k, marks=[SQLGLOT("R21", LIMITS21[k])] if k in LIMITS21 else [])
    for k, v in COVERAGE18.items()])
def test_r21_construct_formats(sql):
    r = fmt(sql)
    assert not r.declines, r.warnings


def test_r21_cte_column_list_formats():
    """Fixed in 1.8 (#308), which lays out a CTE column list for every dialect."""
    r = fmt("with c (a, n) as (select a, count(*) from t group by a)\nselect a, n from c\n")
    assert not r.declines, r.warnings


# ── R22: comment positions that decline the whole statement ──

COMMENTS18 = {
    "after_update_target": "update t --flagged rows\nset a = 'X'\nfrom t\ninner join u on u.id = t.id\n",
    "own_line_before_update_from": "update w\nset a = 1\n-- use the most recent\nfrom #w w\njoin u on u.id = w.id\n",
    "commented_out_line_after_delete": "delete from #d\n--select * from #d\nwhere a = 1\n",
    "after_into": "select m.a\ninto #l -- keep for later\nfrom m\n",
    "in_a_plus_chain": "select a + ',' -- first\n  + b + ',' -- second\n  + c as r\nfrom t\n",
    "inside_a_parenthesised_predicate": "delete from t\nwhere a = 0\n   or (b = 1\n       and c < 5 --purge old\n       and d = 2)\n",
    "commented_out_predicate_before_union": "select a from t where b = 1\n--and c = 2\nunion all\nselect a from u\n",
}


@pytest.mark.parametrize("sql", COMMENTS18.values(), ids=COMMENTS18.keys())
def test_r22_comment_does_not_decline_the_statement(sql):
    r = fmt(sql)
    assert not r.declines, r.warnings


# ── R23: layout of what does format ──

def test_r23_in_list_inside_a_one_line_case_is_not_broken_mid_expression():
    out = text("select row_number() over (partition by emp order by emp, case when rel = 'Employee' then 1 when rel = 'Spouse' then 2 "
               "when rel = 'Domestic Partner' then 2 when rel in ('Dependent', 'Child') then 3 else 4 end) as family_order from t\n")
    assert not any(row.rstrip().endswith("('Dependent'") for row in out.splitlines())


def test_r23_index_options_wrap_at_the_width():
    out = text("CREATE UNIQUE NONCLUSTERED INDEX [ix] ON [dbo].[t]\n(\n\t[a] ASC\n)WITH (PAD_INDEX = OFF, STATISTICS_NORECOMPUTE = OFF, "
               "SORT_IN_TEMPDB = OFF, IGNORE_DUP_KEY = OFF, DROP_EXISTING = OFF, ONLINE = OFF, ALLOW_ROW_LOCKS = ON, "
               "ALLOW_PAGE_LOCKS = ON, OPTIMIZE_FOR_SEQUENTIAL_KEY = OFF) ON [PRIMARY]\n")
    assert longest(out) <= 100


def test_r23_scalar_subquery_in_update_set_is_laid_out():
    r = fmt("update dbo.file_log\nset detail_count = (select count(p.file_id) as detail_count from dbo.file_log f inner join dbo.layout_one p "
            "on p.source_file_id = f.file_id where f.file_id = @file_id)\nwhere file_id = @file_id\n")
    assert r.outcomes == ("formatted",) and longest(r.text) <= 100


def test_r23_long_join_condition_wraps_at_the_width():
    out = text("select a.id from alpha a\ninner join beta b on b.name = replace(a.pattern, isnull(a.date_pattern, 0), "
               "cast(format(dateadd(day, 0, getdate()), isnull(a.date_pattern, '')) as varchar(15)))\n")
    assert longest(out) <= 100


def test_r23_one_long_predicate_does_not_pad_the_operator_column_past_the_width():
    out = text("select a from t\nwhere case when t.active_count = 0 and t.term_date not in ('99991231', '9999-12-31') and "
               "t.calc_term_date is null then t.term_date else t.calc_term_date end = t.term_date\n  and id = @id\n")
    assert "AND id = @id" in out


# ── R24: a declined statement in a procedure body is half re-indented ──

def test_r24_declined_statement_in_a_body_keeps_its_own_indentation_on_every_line():
    tab = chr(9)
    lines = ["create procedure dbo.p as", "begin", tab + "select a + ',' -- first", tab + tab + "+ b as r",
             tab + "from t order by a option (recompile) -- unmodelled", "end", ""]
    out = text(chr(10).join(lines)).split(chr(10))
    first = next(row for row in out if "-- first" in row)
    assert not any(tab in row for row in out), "a body is indented with spaces, not a mix"
    assert first == "  select a + ',' -- first"
    assert next(row for row in out if row.strip().startswith("+ b")) == "    + b as r"


# ── R25: messages that name an internal class instead of the construct ──

OPAQUE = {
    "(Alias)": "goto l1\n",
    "(COLUMN)": "checkpoint\n",
    "(Anonymous)": "raiserror('x', 16, 1)\n",
    "(IfBlock)": "if @x = 1\nselect 1 as a\n",
    "arg: for_": "select a from t for xml path('')\n",
    "arg: hint": "select a from t inner hash join u on u.a = t.a\n",
}


@pytest.mark.parametrize("name,sql", [
    pytest.param(k, v, id=k.strip("()").replace(": ", "_")) for k, v in OPAQUE.items()])
def test_r25_decline_message_names_the_construct_not_a_parser_class(name, sql):
    assert not any(name in w for w in fmt(sql).warnings)


def test_r25_function_header_is_not_reported_as_a_bare_alias():
    r = fmt("CREATE FUNCTION [dbo].f\n(@w int, @n varchar(100))\n\nRETURNS varchar(100)\nAS\nBEGIN\n  RETURN @n\nEND\n")
    assert not any("bare alias" in w for w in r.warnings), r.warnings


# ═══════════════ 1.7 audit: command line, files and config (R26–R33) ═══════════════

CR, LF = chr(13), chr(10)
CRLF = CR + LF


def _tsql(args, cwd):
    return run_cli(["--dialect", "tsql", *args], cwd)


# ── R26: restoring line endings rewrites the inside of a string literal ──

def test_r26_bare_lf_inside_a_literal_survives_in_a_crlf_file(tmp_path):
    src = ("select a,b from t where a=1;" + CRLF + "select 'x" + LF + "y' as s,b from t;" + CRLF).encode()
    (tmp_path / "f.sql").write_bytes(src)
    _tsql(["f.sql"], tmp_path)
    assert ("'x" + LF + "y'").encode() in (tmp_path / "f.sql").read_bytes()


def test_r26_crlf_inside_a_literal_does_not_convert_an_lf_file(tmp_path):
    src = ("select a from t;" + LF + "select 'x" + CRLF + "y' as s;" + LF).encode()
    (tmp_path / "f.sql").write_bytes(src)
    _tsql(["f.sql"], tmp_path)
    assert (tmp_path / "f.sql").read_bytes().count(CR.encode()) == 1


def test_r26_lines_leaves_other_lines_byte_identical_in_a_mixed_file(tmp_path):
    src = ("select a,b from t;" + LF + "select c,d from u;" + CRLF + "select e,f from v;" + LF).encode()
    (tmp_path / "m.sql").write_bytes(src)
    out = _tsql(["--stdout", "--lines", "3", "m.sql"], tmp_path).stdout
    assert out.startswith(("select a,b from t;" + LF).encode())


# ── R27: --diff output that git cannot apply ──

@pytest.mark.skipif(os.sep == "/", reason="Windows path separators only")
def test_r27_diff_header_uses_forward_slashes(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "x.sql").write_bytes(b"select a,b from t where a=1;\n")
    out = _tsql(["--diff", os.path.join("sub", "x.sql")], tmp_path).stdout
    assert b"--- sub/x.sql" in out


def test_r27_diff_marks_a_missing_final_newline(tmp_path):
    (tmp_path / "n.sql").write_bytes(b"select a,b from t where a=1;\nselect c,d from u")
    out = _tsql(["--diff", "n.sql"], tmp_path).stdout
    assert b"No newline at end of file" in out and out.endswith(b"\n")


# ── R28: file and directory handling ──

def test_r28_directory_named_like_a_sql_file_does_not_abort_the_run(tmp_path):
    (tmp_path / "d" / "weird.sql").mkdir(parents=True)
    (tmp_path / "d" / "ok.sql").write_bytes(b"SELECT a\nFROM t\n")
    assert _tsql(["--check", "d"], tmp_path).returncode == 0


def test_r28_stdout_does_not_glue_two_files_together(tmp_path):
    (tmp_path / "a.sql").write_bytes(b"select a from t")
    (tmp_path / "b.sql").write_bytes(b"select b from u\n")
    r = _tsql(["--stdout", "a.sql", "b.sql"], tmp_path)
    assert r.returncode == 2 or b"tSELECT" not in r.stdout


def test_r28_utf16_file_without_a_bom_is_not_passed_as_clean(tmp_path):
    (tmp_path / "u.sql").write_bytes(("select a from t" + CRLF).encode("utf-16-le"))
    r = _tsql(["--check", "u.sql"], tmp_path)
    assert r.returncode != 0 and b"lone CR" not in r.stderr


def test_r28_module_can_be_run_with_python_dash_m(tmp_path):
    r = subprocess.run([sys.executable, "-m", "sqlalign", "--version"], capture_output=True, cwd=tmp_path)
    assert r.returncode == 0


# ── R29: config files ──

def test_r29_config_file_with_a_utf8_bom_is_read(tmp_path):
    (tmp_path / ".sqlalign.toml").write_bytes(b"\xef\xbb\xbf" + b'dialect = "tsql"\r\n')
    (tmp_path / "q.sql").write_bytes(b"SELECT a\nFROM t\n")
    r = run_cli(["--check", "q.sql"], tmp_path)
    assert b"invalid TOML" not in r.stderr and r.returncode == 0


def test_r29_wrong_typed_config_value_is_rejected(tmp_path):
    (tmp_path / ".sqlalign.toml").write_bytes(b'dialect = "tsql"\nalign = "no"\n')
    (tmp_path / "q.sql").write_bytes(b"SELECT a\nFROM t\n")
    assert run_cli(["--check", "q.sql"], tmp_path).returncode == 2


def test_r29_negative_width_is_rejected(tmp_path):
    (tmp_path / "q.sql").write_bytes(b"SELECT a\nFROM t\n")
    assert _tsql(["--check", "--width", "-5", "q.sql"], tmp_path).returncode == 2


# ── R30: recursion limits ──

def test_r30_long_and_chain_is_not_an_internal_error():
    sql = "select a from t where " + " and ".join(f"c{i} = {i}" for i in range(1200)) + "\n"
    r = fmt(sql)
    assert not any("internal formatter error" in w for w in r.warnings)


# ── R31: the formatter entry point and CRLF text ──

def test_r31_format_sql_handles_or_rejects_crlf_text():
    src = "select a,b from t" + CRLF + "GO" + CRLF + "select c,d from u" + CRLF + "GO" + CRLF
    try:
        r = fmt(src)
    except ValueError:
        return
    assert not r.declines, r.warnings
    assert LF not in r.text.replace(CRLF, "")
