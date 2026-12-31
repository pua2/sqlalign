"""Statements that used to decline (or come back unchanged) and are now laid out,
carried as written, or kept verbatim on purpose. All SQL is generic."""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, Style


def fmt(sql, dialect, style=HOUSE):
    return format_sql(sql, dialect, style)


# ---- verbatim by decision: counted as verbatim, never as a decline ----

VERBATIM = [
    ("postgres", "LOCK TABLE a.b IN EXCLUSIVE MODE;", "LOCK TABLE a.b IN EXCLUSIVE MODE;"),
    ("redshift", "LOCK a.b.c;", "LOCK a.b.c;"),
    ("postgres", "DO $$ BEGIN RAISE NOTICE 'x'; END $$;", "DO $$ BEGIN RAISE NOTICE 'x'; END $$;"),
    ("postgres", "alter table a.t replica identity using index i;",
     "ALTER TABLE a.t REPLICA IDENTITY USING INDEX i;"),
    ("redshift", "create or replace external function a.f(varchar) returns varchar stable lambda "
                 "'fn' iam_role 'arn';",
     "create or replace external function a.f(varchar) returns varchar stable lambda "
     "'fn' iam_role 'arn';"),
    ("tsql", "EXEC dbo.p @a = 1\n", "EXEC dbo.p @a = 1\n"),
    ("tsql", "exec dbo.p @a = 1,\n       @b = 2\n", "EXEC dbo.p @a = 1,\n       @b = 2\n"),
    ("tsql", "WAITFOR DELAY '00:00:05'\n", "WAITFOR DELAY '00:00:05'\n"),
    ("tsql", "IF OBJECT_ID('tempdb..#t') IS NOT NULL DROP TABLE #t\n",
     "IF OBJECT_ID('tempdb..#t') IS NOT NULL DROP TABLE #t\n"),
    ("tsql", "-- note\nif object_id('dbo.v') is not null drop view dbo.v\n",
     "-- note\nif object_id('dbo.v') is not null drop view dbo.v\n"),
]


@pytest.mark.parametrize("dialect,sql,expected", VERBATIM)
def test_verbatim_statement_has_its_own_words_cased_and_is_not_a_decline(dialect, sql, expected):
    r = fmt(sql, dialect)
    assert r.text == expected
    assert r.outcomes == ("verbatim",)
    assert not r.declines and not r.warnings


def test_verbatim_statement_takes_keyword_case_under_lower():
    r = fmt("LOCK TABLE a.b IN EXCLUSIVE MODE;", "postgres", Style(keyword_case="lower"))
    assert r.text == "lock table a.b in exclusive mode;"


def test_an_if_that_is_not_a_drop_guard_is_laid_out():
    r = fmt("if @x = 1 select 1\n", "tsql")
    assert r.text == "IF @x = 1\n  SELECT 1\n"
    assert not r.declines
    assert fmt(r.text, "tsql").text == r.text


def test_exec_in_a_procedure_body_is_verbatim_beside_formatted_statements():
    r = fmt("CREATE PROCEDURE dbo.p AS\nBEGIN\n  exec dbo.q @a = 1\n"
            "  select a from t\nEND\n", "tsql")
    assert "  EXEC dbo.q @a = 1\n" in r.text
    assert r.outcomes == ("formatted", "verbatim", "formatted")
    assert not r.declines


# ---- Postgres DDL clauses carried through ----

POSTGRES = [
    ("create table if not exists a.t (id int, x text) tablespace pg_default;",
     "CREATE TABLE IF NOT EXISTS a.t (\n    id INT\n  , x  TEXT\n)\nTABLESPACE pg_default;"),
    ("create table a.t (id int, x text) with (fillfactor = 90);",
     "CREATE TABLE a.t (\n    id INT\n  , x  TEXT\n)\nWITH (fillfactor = 90);"),
    ("create table a.t (id int) with (fillfactor = 90) tablespace fast;",
     "CREATE TABLE a.t (\n    id INT\n)\nWITH (fillfactor = 90)\nTABLESPACE fast;"),
    ("create materialized view a.v as select count(*) as n from t with no data;",
     "CREATE MATERIALIZED VIEW a.v AS\nSELECT COUNT(*) AS n\nFROM t\nWITH NO DATA;"),
    ("create materialized view if not exists a.v tablespace pg_default as select 1 as n from t with data;",
     "CREATE MATERIALIZED VIEW IF NOT EXISTS a.v\nTABLESPACE pg_default\nAS\nSELECT 1 AS n\nFROM t\nWITH DATA;"),
    ("create index a.i on a.t (x);", "CREATE INDEX a.i ON a.t (x);"),
    ("create unique index concurrently a.i on a.t (x) where y > 1;",
     "CREATE UNIQUE INDEX CONCURRENTLY a.i ON a.t (x) WHERE y > 1;"),
    ("-- keep\ncreate table a.t (id int) tablespace x; -- done",
     "-- keep\nCREATE TABLE a.t (\n    id INT\n)\nTABLESPACE x; -- done"),
]


@pytest.mark.parametrize("sql,expected", POSTGRES)
def test_postgres_ddl_clause_is_carried_and_the_rest_laid_out(sql, expected):
    r = fmt(sql, "postgres")
    assert r.text == expected
    assert not r.declines and not r.warnings
    assert fmt(expected, "postgres").text == expected


def test_a_carried_clause_follows_keyword_case_but_its_names_stay_as_written():
    r = fmt("CREATE TABLE a.t (id int) WITH (FillFactor = 90) TABLESPACE Fast;", "postgres",
            Style(keyword_case="lower"))
    assert r.text.endswith(")\nwith (FillFactor = 90)\ntablespace Fast;")


def test_a_clause_that_does_not_parse_as_a_clause_is_still_a_named_decline():
    sql = "create table a.t (id int) tablespace;"
    r = fmt(sql, "postgres")
    assert r.text == sql and r.declines


# ---- T-SQL DML ----

TSQL = [
    ("select a.id, y.n from dbo.a a outer apply dbo.f(a.id) y cross apply dbo.g(a.id) z",
     "SELECT a.id\n     , y.n\nFROM dbo.a              a\nOUTER APPLY dbo.f(a.id) y\nCROSS APPLY dbo.g(a.id) z"),
    ("select id, name into dbo.b from dbo.a", "SELECT id\n     , name\nINTO dbo.b\nFROM dbo.a"),
    ("select a from t union all select b from u option (maxrecursion 5)",
     "SELECT a\nFROM t\n\nUNION ALL\n\nSELECT b\nFROM u\nOPTION (MAXRECURSION 5)"),
    ("delete t output deleted.id from dbo.t t join dbo.u u on u.id = t.id where u.x = 1",
     "DELETE t\nOUTPUT DELETED.id\nFROM dbo.t t\nJOIN dbo.u u ON u.id = t.id\nWHERE u.x = 1"),
    ("delete top (10) from dbo.a where x = 1", "DELETE TOP (10) FROM dbo.a\nWHERE x = 1"),
    ("update top (5) percent t set a = 1 where b = 2", "UPDATE TOP (5) PERCENT t\nSET a = 1\nWHERE b = 2"),
    ("insert t (a, b)\nexec dbo.p @a = 1,\n   @b = 2;", "INSERT t (a, b)\nEXEC dbo.p @a = 1,\n   @b = 2;"),
    ("create nonclustered index ix on t(a,b) with (pad_index=off, fillfactor = 90) on [PRIMARY]",
     "CREATE NONCLUSTERED INDEX ix ON t (a, b) WITH (PAD_INDEX=OFF, FILLFACTOR = 90) ON [PRIMARY]"),
    ("create unique clustered index ix on t (a, b desc) include (c) where a > 1",
     "CREATE UNIQUE CLUSTERED INDEX ix ON t (a, b DESC) INCLUDE (c) WHERE a > 1"),
    ("ALTER TABLE [dbo].[T]  WITH CHECK ADD  CONSTRAINT [FK] FOREIGN KEY([a]) REFERENCES [dbo].[U] ([id])",
     "ALTER TABLE [dbo].[T] WITH CHECK ADD CONSTRAINT [FK] FOREIGN KEY([a]) REFERENCES [dbo].[U] ([id])"),
    ("alter table [dbo].[T] check constraint [FK];", "ALTER TABLE [dbo].[T] CHECK CONSTRAINT [FK];"),
    ("alter table [dbo].[T] add constraint [DF_T] default ((0)) for [x]",
     "ALTER TABLE [dbo].[T] ADD CONSTRAINT [DF_T] DEFAULT ((0)) FOR [x]"),
    ("create table dbo.t (id int not null, a int, primary key nonclustered (id asc, a desc) "
     "with (pad_index = off), unique clustered (a))",
     "CREATE TABLE dbo.t (\n    id INT NOT NULL\n  , a  INT\n"
     "  , PRIMARY KEY NONCLUSTERED (id ASC, a DESC) WITH (PAD_INDEX = OFF)\n  , UNIQUE CLUSTERED (a)\n)"),
    ("select top (10) percent with ties a from t order by a",
     "SELECT TOP (10) PERCENT WITH TIES a\nFROM t\nORDER BY a"),
    ("select top (@n) a from t", "SELECT TOP (@n) a\nFROM t"),
    ("select top 5 a from t", "SELECT TOP 5 a\nFROM t"),
    ("select datediff_big(day, x, y) as a, space(2) as b from t",
     "SELECT DATEDIFF_BIG(DAY, x, y) AS a\n     , SPACE(2)                AS b\nFROM t"),
    ("select 'a; b' as s from t; select 2", "SELECT 'a; b' AS s\nFROM t;\nSELECT 2"),
    ("select a from t; select b from u;", "SELECT a\nFROM t;\n\nSELECT b\nFROM u;"),
]


@pytest.mark.parametrize("sql,expected", TSQL)
def test_tsql_form_is_laid_out_and_idempotent(sql, expected):
    r = fmt(sql, "tsql")
    assert r.text == expected
    assert not r.declines and not r.warnings
    assert fmt(expected, "tsql").text == expected


def test_a_top_without_parentheses_is_not_given_any_and_a_mix_is_left_alone():
    assert fmt("select top 5 a from t", "tsql").text == "SELECT TOP 5 a\nFROM t"
    mixed = fmt("select top (10) a from (select top 5 b from u) x", "tsql")
    assert mixed.text == "SELECT TOP (10) a FROM (SELECT TOP 5 b FROM u) x"
    assert [d.reason for d in mixed.declines] == ["layout abandoned: TOP would be respelt"]


def test_wide_characters_count_as_two_columns_in_a_column():
    out = fmt("select [Größe] as größe, N'日本' as j from t", "tsql").text
    assert out == "SELECT [Größe] AS größe\n     , N'日本' AS j\nFROM t"


# ---- T-SQL table DDL ----

def test_constraint_options_keep_their_spacing_and_stack_when_over_width():
    sql = ("CREATE TABLE [dbo].[T](\n\t[Id] [int] NOT NULL,\n CONSTRAINT [PK_T] PRIMARY KEY CLUSTERED \n(\n\t[Id] ASC\n"
           ")WITH (PAD_INDEX = OFF, STATISTICS_NORECOMPUTE = OFF, IGNORE_DUP_KEY = OFF, ALLOW_ROW_LOCKS = ON,"
           " ALLOW_PAGE_LOCKS = ON) ON [PRIMARY]\n) ON [PRIMARY]\n")
    out = fmt(sql, "tsql").text
    assert out == (
        "CREATE TABLE [dbo].[T] (\n    [Id] [int] NOT NULL\n  , CONSTRAINT [PK_T] PRIMARY KEY CLUSTERED\n"
        "    ([Id] ASC)\n"
        "    WITH (PAD_INDEX = OFF, STATISTICS_NORECOMPUTE = OFF, IGNORE_DUP_KEY = OFF, ALLOW_ROW_LOCKS = ON,\n"
        "          ALLOW_PAGE_LOCKS = ON)\n    ON [PRIMARY]\n)\nON [PRIMARY]\n")
    assert max(len(line) for line in out.splitlines()) <= 100
    assert fmt(out, "tsql").text == out


def test_a_column_pushed_past_the_width_moves_its_constraints_under_the_type():
    sql = ("CREATE TABLE [dbo].[T](\n\t[Id] [int] NOT NULL,\n\t[AVeryLongColumnNameThatSetsThePadding] [int] NULL,\n"
           "\t[Name] [varchar](100) COLLATE SQL_Latin1_General_CP1_CI_AS NOT NULL\n) ON [PRIMARY]\n")
    out = fmt(sql, "tsql").text
    assert out == (
        "CREATE TABLE [dbo].[T] (\n"
        "    [Id]                                    [int]          NOT NULL\n"
        "  , [AVeryLongColumnNameThatSetsThePadding] [int]          NULL\n"
        "  , [Name]                                  [varchar](100)\n"
        "                                            COLLATE SQL_Latin1_General_CP1_CI_AS NOT NULL\n"
        ")\nON [PRIMARY]\n")
    assert fmt(out, "tsql").text == out


@pytest.mark.parametrize("sql", [
    "LOCK TABLE a; LOCK TABLE b;",
    "select 1 from; select 2 from;",
    "select 1; /* c */ select 2;",
])
def test_statements_the_tool_lays_out_nothing_in_keep_their_line(sql):
    assert fmt(sql, "postgres").text.lower() == sql.lower()
    assert fmt(sql, "postgres").text.upper() == sql.upper()


def test_a_comment_after_a_statement_on_its_line_keeps_the_space():
    assert fmt("select 1; /* c */ select 2;", "postgres").text == "SELECT 1; /* c */ SELECT 2;"
    assert fmt("select 1; /* c */ select a, b from t;", "postgres").text == (
        "SELECT 1;\n/* c */ SELECT a\n     , b\nFROM t;")


def test_a_file_of_verbatim_statements_on_one_line_passes_check(tmp_path):
    from sqlalign.cli import main

    path = tmp_path / "q.sql"
    path.write_text("LOCK TABLE a; LOCK TABLE b;\n")
    assert main(["--check", "--dialect", "postgres", str(path)]) == 0


def test_a_laid_out_statement_still_starts_its_own_line():
    assert fmt("select 1; select a, b from t;", "postgres").text == "SELECT 1;\nSELECT a\n     , b\nFROM t;"
    assert fmt("select 1 from t; LOCK TABLE b;", "postgres").text == "SELECT 1\nFROM t;\nLOCK TABLE b;"


def test_unterminated_tsql_statements_each_start_their_own_line():
    out = fmt("select a,b from t select c from u", "tsql").text
    assert out == "SELECT a\n     , b\nFROM t\n\nSELECT c\nFROM u"
    assert fmt(out, "tsql").text == out


@pytest.mark.parametrize("case", ["upper", "lower"])
def test_names_in_a_carried_clause_keep_their_spelling(case):
    out = fmt("delete from dbo.t output deleted.Data into Data where x = 1", "tsql",
              Style(keyword_case=case)).text
    assert "deleted.Data into Data".casefold() in out.casefold()
    assert ".Data" in out and " Data" in out
    assert out.count("Data") == 2


def test_a_comment_inside_a_carried_clause_is_kept():
    sql = "ALTER TABLE t -- why\n ADD DEFAULT 0 FOR c"
    result = fmt(sql, "tsql")
    assert result.text == sql
    assert not result.warnings
