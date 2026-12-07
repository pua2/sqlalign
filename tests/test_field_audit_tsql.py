"""Field-audit tests for sqlalign --dialect tsql (written against 1.6.0).

They come from a field audit of 1.6.0 on a large SSMS-scripted T-SQL codebase.

Two kinds of test:

* Plain tests pin behaviour that 1.6.0 gets RIGHT (the 1.3 findings that were
  fixed, and the edge cases that held). They must pass.
* `@OPEN(...)` tests are `xfail(strict=True)`: each asserts the behaviour the
  audit recommends and currently fails. When you fix one it turns into an
  XPASS failure, which is the cue to delete the marker. IDs (N1, F1, ...) are
  the audit's finding numbers. A few are style opinions rather than bugs and
  say so.

Every input and expected output here was produced by running sqlalign 1.6.0.
All SQL is generic: no table, column or object name comes from a real codebase.
"""
import os
import re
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


def test_h6_subquery_table_alias_follows_table_alias_style():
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
    r = fmt("CREATE TABLE [dbo].[T](\n\t[Id] [int] NOT NULL,\n\t[Calc] AS ([Amt]*(2)) PERSISTED\n) ON [PRIMARY]\n")
    assert r.warnings and all("\n" not in w for w in r.warnings)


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


# What 1.6.0 passed through unchanged and now lays out (or carries): each with
# its output, which is also a fixed point.
FORMATTED = {
    "cross_apply": (
        "select a.id, x.v from dbo.a a cross apply (select top 1 v from dbo.c c where c.id = a.id order by v desc) x\n",
        "SELECT a.id\n     , x.v\nFROM dbo.a a\nCROSS APPLY (SELECT TOP 1 v\n"
        "             FROM dbo.c c\n             WHERE c.id = a.id\n             ORDER BY v DESC\n            ) x\n"),
    "select_into_temp": (
        "select id into #tmp from dbo.a where x = 1\n", "SELECT id\nINTO #tmp\nFROM dbo.a\nWHERE x = 1\n"),
    "option_recompile": (
        "select id from dbo.a option (recompile)\n", "SELECT id\nFROM dbo.a\nOPTION (RECOMPILE)\n"),
    "delete_output_into": (
        "delete from dbo.a output deleted.id into @ids where x = 1\n",
        "DELETE FROM dbo.a\nOUTPUT deleted.id INTO @ids\nWHERE x = 1\n"),
    "delete_with_join": (
        "delete t from dbo.t t inner join dbo.u u on u.id = t.id where u.x = 1\n",
        "DELETE t\nFROM dbo.t       t\nINNER JOIN dbo.u u ON u.id = t.id\nWHERE u.x = 1\n"),
    "update_top": (
        "update top (100) t set a = 1 where b = 2\n", "UPDATE TOP (100) t\nSET a = 1\nWHERE b = 2\n"),
    "insert_exec": (
        "insert into #r exec dbo.p @a = 1\n", "INSERT INTO #r\nEXEC dbo.p @a = 1\n"),
    "nonclustered_index": (
        "CREATE NONCLUSTERED INDEX [IX_T] ON [dbo].[T] ([Name] ASC) WITH (PAD_INDEX = OFF) ON [PRIMARY]\n",
        "CREATE NONCLUSTERED INDEX [IX_T] ON [dbo].[T] ([Name] ASC) WITH (PAD_INDEX = OFF) ON [PRIMARY]\n"),
    "add_default_for": (
        "ALTER TABLE [dbo].[T] ADD  DEFAULT (getdate()) FOR [Created]\n",
        "ALTER TABLE [dbo].[T] ADD DEFAULT (getdate()) FOR [Created]\n"),
    "unnamed_primary_key_clustered": (
        "create table dbo.t (id int not null, primary key clustered (id asc))\n",
        "CREATE TABLE dbo.t (\n    id INT NOT NULL\n  , PRIMARY KEY CLUSTERED (id ASC)\n)\n"),
    "space_function": (
        "select space(5) as pad, a.id from t a\n", "SELECT SPACE(5) AS pad\n     , a.id\nFROM t a\n"),
    "datediff_function": (
        "select datediff(day, a.StartDate, getdate()) as m, a.id from t a\n",
        "SELECT DATEDIFF(day, a.StartDate, GETDATE()) AS m\n     , a.id\nFROM t a\n"),
}


@pytest.mark.parametrize("sql,expected", FORMATTED.values(), ids=FORMATTED.keys())
def test_unsupported_construct_formats(sql, expected):
    r = fmt(sql)
    assert not r.declines and not r.warnings
    assert r.text == expected
    assert r.outcomes == ("formatted",) or r.text == sql


@pytest.mark.parametrize("sql,expected", FORMATTED.values(), ids=FORMATTED.keys())
def test_unsupported_construct_output_is_a_fixed_point(sql, expected):
    assert text(expected) == expected


# What still declines, byte for byte, and by name.
UNSUPPORTED = {
    "computed_column": "CREATE TABLE [dbo].[T]([Id] [int] NOT NULL, [Calc] AS ([Amt]*(2)) PERSISTED) ON [PRIMARY]\n",
}


@pytest.mark.parametrize("sql", UNSUPPORTED.values(), ids=UNSUPPORTED.keys())
def test_unsupported_construct_passes_through_byte_identical(sql):
    r = fmt(sql)
    assert r.text == sql
    assert r.declines and all(d.reason for d in r.declines)


@pytest.mark.parametrize("sql", UNSUPPORTED.values(), ids=UNSUPPORTED.keys())
@OPEN("coverage (report section 6)")
def test_unsupported_construct_formats_open(sql):
    assert not fmt(sql).declines


def test_unsupported_construct_formats_create_proc_abbreviation():
    r = fmt("create proc dbo.p1 as begin select a,b from t where a = 1; end\n")
    assert not r.declines
    assert r.text == "CREATE PROC dbo.p1 AS\nBEGIN\n  SELECT a\n       , b\n  FROM t\n  WHERE a = 1;\nEND\n"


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
    assert r.text != sql
    assert not re.search(r"\b(select|update|set)\b", r.text)   # every statement was cased
    assert fmt(r.text).text == r.text


# What still declines the whole procedure: a body whose structure cannot be read.
N2_DECLINED = {
    "end_without_begin": "CREATE PROCEDURE dbo.p AS\nselect a from t;\nEND\nGO\n",
    "else_without_if": "CREATE PROCEDURE dbo.p AS\nBEGIN\n  ELSE select 1;\nEND\nGO\n",
    "unclosed_begin": "CREATE PROCEDURE dbo.p AS\nBEGIN\n  select a from t;\nGO\n",
    "mismatched_end": "CREATE PROCEDURE dbo.p AS\nBEGIN TRY\n  select 1;\nEND CATCH\nGO\n",
    "if_without_statement": "CREATE PROCEDURE dbo.p AS\nBEGIN\n  IF @a = 1\nEND\nGO\n",
    "comment_in_header": "CREATE PROCEDURE dbo.p @a int -- the a\nAS\nselect @a;\nGO\n",
}


@pytest.mark.parametrize("sql", N2_DECLINED.values(), ids=N2_DECLINED.keys())
def test_n2_declined_procedure_is_byte_identical(sql):
    r = fmt(sql)
    assert r.text == sql
    assert r.declines and all(d.reason for d in r.declines)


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


def test_n6_one_long_item_sets_the_alias_column():
    """Decided, not open: an alignment column is not capped. A cap was asked for
    in both field reports; the owner deferred it until the wrapping work landed,
    and re-measured over the corpus (48 files, 5 dialects) only 4 of 396 lines
    over 100 columns came from alignment padding alone: the rest are unformatted
    input or long calls, strings, JOIN ON and windows. A long item now wraps, so
    the column is set by its last row, but one long row still sets it."""
    assert text(OUTLIER).startswith("SELECT t.a    AS a1\n     , t.b    AS a2\n")


def test_n6_one_long_predicate_sets_the_operator_column():
    """Decided, not open: see `test_n6_one_long_item_sets_the_alias_column`."""
    out = text("select a from t where a = 1 and a_much_longer_column_name_here"
               " + another_long_column_name_here + third_long_column_name > 2\n")
    assert out.splitlines()[2].startswith("WHERE a  ") and out.splitlines()[2].endswith(" = 1")


CHAIN = ("select rtrim(t.c1)\n  + '|' + rtrim(t.c2)\n  + '|' + rtrim(t.c3)\n  + '|' + rtrim(t.c4)\n"
         "  + '|' + rtrim(t.c5)\n  + '|' + rtrim(t.c6)\n  + '|' + rtrim(t.c7)\n  + '|' + rtrim(t.c8) as rec\nfrom t\n")


def test_n6_hand_wrapped_concatenation_is_not_joined_past_width():
    assert longest(CHAIN) <= 100
    assert longest(text(CHAIN)) <= 100


def test_n6_subquery_in_where_wraps_at_width():
    sql = ("select * from a where x = (select max(y) from b bb where bb.k = a.k"
           " and bb.longcolumnname = a.longcolumnname and bb.other = 1)\n")
    assert longest(text(sql)) <= 100


@OPEN("N6")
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


def test_n7_pivot_alias_follows_table_alias_style():
    out = text("select * from (select a, b, c from t) s pivot (sum(c) for b in ([x], [y])) p\n")
    assert out.startswith("SELECT")      # formatted, not declined (the token guard, #246)
    assert out.rstrip().endswith(") p")


# ───────────────────────────── N8: performance ─────────────────────────────

def test_n8_opaque_regions_are_scanned_about_once_per_character(monkeypatch):
    """Deterministic stand-in for a timing test: 1.6.0 probes `_region_end`
    5.4 times per input character (12.3M calls over 889 real views)."""
    import sqlalign.keywordcase
    import sqlalign.layout.comments
    import sqlalign.plpgsql
    import sqlalign.splitter as splitter
    calls = [0]
    real = splitter._region_end

    def counting(*a, **k):
        calls[0] += 1
        return real(*a, **k)

    for mod in (splitter, sqlalign.keywordcase, sqlalign.plpgsql, sqlalign.layout.comments):
        monkeypatch.setattr(mod, "_region_end", counting, raising=False)
    sql = ("select " + ", ".join(f"t.col{i} as c{i}" for i in range(80))
           + " from dbo.t t where t.a = 1 and t.b = 'x'\n")
    assert fmt(sql).outcomes == ("formatted",)
    assert calls[0] / len(sql) <= 1.5


# ───────────────────────────── N9, N10 ─────────────────────────────

N9 = ["update t set note = 'x; -- y' where id = 1\n", "select 'a; -- b' as s from t\n", "EXEC('select 1; -- x')\n"]


@pytest.mark.parametrize("sql", N9)
def test_n9_semicolon_and_dashes_in_a_string_never_change_it(sql):
    assert sql.split("'")[1] in text(sql)


@pytest.mark.parametrize("sql", N9)
def test_n9_semicolon_and_dashes_in_a_string_are_not_an_internal_error(sql):
    assert not any("internal formatter error" in w for w in fmt(sql).warnings)


@OPEN("N10")
def test_n10_report_does_not_go_to_stdout_with_stdout(tmp_path):
    (tmp_path / "ok.sql").write_text("select a from t\n")
    r = run_cli(["--stdout", "--report", "--dialect", "tsql", "ok.sql"], tmp_path)
    assert r.stdout.replace(b"\r\n", b"\n") == b"SELECT a\nFROM t\n"


# ───────────────────────────── N11: smaller items ─────────────────────────────

def test_n11a_check_exits_zero_on_a_parse_error_file_without_max_declines(tmp_path):
    """The documented contract: a statement passed through is not a failure."""
    p = tmp_path / "bad.sql"
    p.write_text("select from where\n")
    assert main(["--check", "--dialect", "tsql", str(p)]) == 0


def test_n11a_check_exits_three_when_declines_pass_max_declines(tmp_path):
    p = tmp_path / "bad.sql"
    p.write_text("select from where\n")
    assert main(["--check", "--max-declines", "0", "--dialect", "tsql", str(p)]) == 3


def test_n11a_declines_within_max_declines_exit_zero(tmp_path):
    p = tmp_path / "bad.sql"
    p.write_text("select from where\n")
    assert main(["--check", "--max-declines", "1", "--dialect", "tsql", str(p)]) == 0


def test_n11a_an_internal_error_exits_two(tmp_path, monkeypatch, capsys):
    import sqlalign.formatter as formatter

    def boom(*args):
        raise RuntimeError("boom")

    monkeypatch.setattr(formatter, "_format_statement", boom)
    p = tmp_path / "ok.sql"
    p.write_text("select a from t\n")
    assert main(["--check", "--dialect", "tsql", str(p)]) == 2
    assert "internal formatter error" in capsys.readouterr().err


def test_n11a_an_internal_error_outranks_a_decline_limit(tmp_path, monkeypatch):
    import sqlalign.formatter as formatter

    def boom(*args):
        raise RuntimeError("boom")

    monkeypatch.setattr(formatter, "_format_statement", boom)
    p = tmp_path / "ok.sql"
    p.write_text("select a from t\n")
    assert main(["--check", "--max-declines", "0", "--dialect", "tsql", str(p)]) == 2


def test_n11a_check_exits_one_when_a_file_needs_formatting(tmp_path):
    p = tmp_path / "ok.sql"
    p.write_text("select a from t\n")
    assert main(["--check", "--dialect", "tsql", str(p)]) == 1


@OPEN("N11b (design decision)")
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
    r = fmt("select 1\nGO\nselect from where\n")
    assert r.warnings and all(w.startswith("line 3:") for w in r.warnings)


def test_n11i_a_later_statement_names_its_own_line():
    r = fmt("select a from t;\n\nselect b from u;\nselect from where;\n")
    assert [w.split(":")[0] for w in r.warnings] == ["line 4"]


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



# ─────────────── F17: what a decline says ───────────────

def test_n11i_a_parse_error_names_the_line_it_failed_on_and_the_token():
    r = fmt("select a\nfrom t\nwhere\n")
    assert [w for w in r.warnings if w.startswith("line 3: parse error")], r.warnings


def test_n11i_a_command_sqlglot_cannot_parse_is_named_for_what_it_is():
    r = fmt("create trigger tr on t after insert as select 1\n")
    assert [d.reason for d in r.declines] == ["unparsed statement"]


@pytest.mark.parametrize("rest,name", [
    (" PROCEDURE p AS SELECT 1", "unparsed procedure"),
    (" or replace proc dbo.p AS SELECT 1", "unparsed procedure"),
    (" FUNCTION f() RETURNS int", "unparsed function"),
    (" TRIGGER tr ON t", "unparsed statement"),
    (" PROCEDURES_LOG (a int)", "unparsed statement"),
])
def test_n11i_an_unparsed_definition_is_named_by_its_kind(rest, name):
    from sqlglot import exp

    from sqlalign.layout import construct_name
    assert construct_name(exp.Command(this="CREATE", expression=rest), "tsql") == name


def test_n11i_an_unparsed_procedure_is_not_offered_as_a_construct_to_ask_for(tmp_path, capsys):
    p = tmp_path / "proc.sql"
    p.write_text("create extension if not exists postgis;\n")
    main(["--isolated", "--check", "--report", str(p)])
    assert "unparsed statement" in capsys.readouterr().out
    main(["--isolated", "--check", "--report", str(p)])
    assert "declining most often" not in capsys.readouterr().out


def test_n11i_tsql_under_the_default_dialect_suggests_the_dialect():
    for sql in ("select [a] from [dbo].[t] where", "select top 5 a from t where",
                "select 1\nGO\nselect from where\n"):
        r = format_sql(sql, "postgres")
        assert any("--dialect tsql" in w for w in r.warnings), (sql, r.warnings)


def test_n11i_a_plain_parse_error_does_not_suggest_a_dialect():
    assert not any("--dialect" in w for w in format_sql("select from where", "postgres").warnings)
    assert not any("--dialect" in w for w in fmt("select from where").warnings)
    assert not any("--dialect" in w for w in format_sql("select a[i] from where", "postgres").warnings)


@pytest.mark.parametrize("sql", [
    "create procedure dbo.p as select 1\n",
    "create procedure dbo.p @a int as\nbegin\n  select @a;\nend\n",
    "create procedure dbo.p as\nbegin\nreturn\nend\n",
    "create function dbo.f() returns int as begin return 1 end\n",
])
def test_n11i_ordinary_input_never_reaches_the_report_this_bug_message(sql):
    assert not any("sqlalign bug" in w for w in fmt(sql).warnings)


# ─────────────── C1: --report and --show-config ───────────────

def test_c1_report_shows_a_handled_figure(tmp_path, capsys):
    p = tmp_path / "grants.sql"
    p.write_text("GRANT SELECT ON t TO r;\n" * 3)
    main(["--isolated", "--check", "--report", "--dialect", "tsql", str(p)])
    line = capsys.readouterr().out.splitlines()[-1]
    assert "100.0% handled" in line and "0 declined" in line


def test_c1_show_config_runs_without_a_file(tmp_path, monkeypatch, capsys):
    (tmp_path / ".sqlalign.toml").write_text('dialect = "tsql"\nwidth = 77\n')
    monkeypatch.chdir(tmp_path)
    assert main(["--show-config"]) == 0
    out = capsys.readouterr().out
    assert 'dialect = "tsql"' in out and "width = 77" in out
