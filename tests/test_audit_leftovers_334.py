"""The field-audit leftovers of #334: `FOR XML` casing, `RECONFIGURE`, a computed column,
`CREATE STATISTICS` and `ENABLE TRIGGER` kept as written, and the blank line after an
`IF`. Every check runs with the tree comparison as shipped and with it stubbed out, so the
token guard is shown to hold on its own. All SQL is generic."""
import pytest
import sqlglot

from sqlalign import tokenguard
from sqlalign.casing import parse_dialect
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, Style

LOWER = Style(keyword_case="lower")


def fmt(sql, case, dialect="tsql"):
    style = HOUSE if case == "upper" else LOWER
    result = format_sql(sql, dialect, style)
    assert not result.declines, result.declines
    assert format_sql(result.text, dialect, style).text == result.text
    return result.text


def guard(before, after, dialect="tsql", style=HOUSE):
    return tokenguard.first_change(before, after, dialect, style,
                                   sqlglot.parse(before, read=parse_dialect(dialect)))


# ---- 1. FOR XML / FOR JSON: the whole clause takes the case ---------------------------

FOR = [
    ("select a from t for xml path('');", "SELECT a\nFROM t\nFOR XML PATH('');"),
    ("select a from t for xml path(''), type;", "SELECT a\nFROM t\nFOR XML PATH(''), TYPE;"),
    ("select a from t for xml raw, root('Rt'), elements xsinil;",
     "SELECT a\nFROM t\nFOR XML RAW, ROOT('Rt'), ELEMENTS XSINIL;"),
    ("select a from t for xml auto, binary base64;",
     "SELECT a\nFROM t\nFOR XML AUTO, BINARY BASE64;"),
    ("select a from t for json path, include_null_values, without_array_wrapper;",
     "SELECT a\nFROM t\nFOR JSON PATH, INCLUDE_NULL_VALUES, WITHOUT_ARRAY_WRAPPER;"),
]


@pytest.mark.parametrize(("written", "upper"), FOR)
def test_the_for_clause_is_cased_whole_in_both_cases(checks, written, upper):
    lower = written.replace("select a from t for", "select a\nfrom t\nfor")
    assert fmt(written, "upper") == upper
    assert fmt(written, "lower") == lower
    assert fmt(upper, "lower") == lower
    assert fmt(lower, "upper") == upper
    mixed = upper.replace("\n", " ").replace("FOR XML", "For Xml").replace("FOR JSON", "For Json")
    assert fmt(mixed, "lower") == lower


def test_a_column_named_like_a_for_word_keeps_its_case(checks):
    sql = "select Path, Type from t for xml path('Path'), type;"
    out = fmt(sql, "upper")
    assert out == "SELECT Path\n     , Type\nFROM t\nFOR XML PATH('Path'), TYPE;"
    assert fmt(out, "lower") == "select Path\n     , Type\nfrom t\nfor xml path('Path'), type;"


def test_the_guard_alone_allows_the_for_words_and_not_a_name():
    sql = "select Path from t for xml path(''), type;"
    assert guard(sql, "SELECT Path from t FOR XML PATH(''), TYPE;") is None
    assert guard(sql, "select PATH from t for xml path(''), type;") is not None


# ---- 2. RECONFIGURE -------------------------------------------------------------------

@pytest.mark.parametrize(("written", "upper"), [
    ("reconfigure;", "RECONFIGURE;"),
    ("reconfigure with override;", "RECONFIGURE WITH OVERRIDE;"),
])
def test_reconfigure_is_kept_and_cased(checks, written, upper):
    assert fmt(written, "lower") == written
    assert fmt(written, "upper") == upper
    assert fmt(upper, "lower") == written


def test_reconfigure_splits_a_run_without_semicolons_and_formats_in_a_body(checks):
    out = fmt("create procedure dbo.p as begin reconfigure; select a from t; end", "upper")
    assert "  RECONFIGURE;\n\n  SELECT a\n  FROM t;\nEND" in out
    assert fmt("select 1 as a\nreconfigure with override\n", "upper") == (
        "SELECT 1 AS a\nRECONFIGURE WITH OVERRIDE\n")


def test_a_column_named_reconfigure_is_not_a_statement(checks):
    assert fmt("select reconfigure from t;", "upper") == "SELECT reconfigure\nFROM t;"


# ---- 3. a computed column ---------------------------------------------------------------

COMPUTED = (
    "create table t (id int not null, calc as (amt*(2)) persisted, "
    "[Total] as ([a]+[b]) persisted not null, longer_name as (x+1));")


def test_a_computed_column_is_laid_out_in_the_type_column(checks):
    upper = fmt(COMPUTED, "upper")
    assert upper == (
        "CREATE TABLE t (\n"
        "    id          INT NOT NULL\n"
        "  , calc        AS (amt * (2)) PERSISTED\n"
        "  , [Total]     AS ([a] + [b]) PERSISTED NOT NULL\n"
        "  , longer_name AS (x + 1)\n"
        ");")
    assert fmt(COMPUTED, "lower") == upper.replace("CREATE TABLE", "create table").replace(
        "INT NOT NULL", "int not null").replace(" AS ", " as ").replace(
        "PERSISTED", "persisted").replace("NOT NULL", "not null")


def test_a_computed_column_with_a_constraint_after_it(checks):
    out = fmt("create table t (calc as (a+1) unique, id int);", "upper")
    assert out == "CREATE TABLE t (\n    calc AS (a + 1) UNIQUE\n  , id   INT\n);"


def test_the_computed_column_in_a_bracketed_table_keeps_its_names(checks):
    sql = ("CREATE TABLE [dbo].[T]([Id] [int] NOT NULL, "
           "[Calc] AS ([Amt]*(2)) PERSISTED) ON [PRIMARY]\n")
    out = fmt(sql, "lower")
    assert "[Calc] as ([Amt] * (2)) persisted" in out and "[dbo].[T]" in out


# ---- 4. CREATE STATISTICS and ENABLE TRIGGER stay as written -----------------------------

KEPT = [
    ("create statistics st on dbo.t (a, b);", "CREATE STATISTICS st ON dbo.t (a, b);"),
    ("alter table dbo.t enable trigger tr;", "ALTER TABLE dbo.t ENABLE TRIGGER tr;"),
    ("alter table dbo.t disable trigger Tr, Other;",
     "ALTER TABLE dbo.t DISABLE TRIGGER Tr, Other;"),
    ("alter table dbo.t disable trigger all;", "ALTER TABLE dbo.t DISABLE TRIGGER ALL;"),
    ("create statistics Comment on Comment (Path)", "CREATE STATISTICS Comment ON Comment (Path)"),
]


@pytest.mark.parametrize(("written", "upper"), KEPT)
def test_unparsed_statements_are_kept_with_their_keywords_cased(checks, written, upper):
    assert fmt(written, "lower") == written.replace("ALL", "all")
    assert fmt(written, "upper") == upper
    assert fmt(upper, "lower") == written.replace("ALL", "all")


def test_create_statistics_with_options_is_kept_exactly():
    sql = "create statistics st on dbo.t (a) with fullscan;"
    assert format_sql(sql, "tsql").text == sql


# ---- 6. a blank line next to a laid-out IF ----------------------------------------------

BODY = "create procedure dbo.p as\nbegin\n{}\nend\n"


@pytest.mark.parametrize(("body", "expected"), [
    ("if @a = 1\nexec dbo.q;\nexec dbo.r;", "    EXEC dbo.q;\n\n  EXEC dbo.r;"),
    ("if @a = 1 goto x;\nexec dbo.r;", "    GOTO x;\n\n  EXEC dbo.r;"),
    ("while @a < 1 set @a = 2;\nexec dbo.r;", "    SET @a = 2;\n\n  EXEC dbo.r;"),
    ("if @a = 1 return;\nif @b = 1 return;", "    RETURN;\n\n  IF @b = 1"),
    # a one-line statement before an IF stays against it, as documented
    ("select 1 as a;\nif @a = 1 return;", "  SELECT 1 AS a;\n  IF @a = 1"),
])
def test_a_laid_out_if_gets_a_blank_line_before_the_next_statement(checks, body, expected):
    out = fmt(BODY.format(body), "upper")
    assert expected in out
    assert fmt(out, "upper") == out


# ---- 8. partial casing: ON DELETE actions, OUTPUT in a parameter list ------------------

@pytest.mark.parametrize("dialect", ["postgres", "redshift", "tsql", "snowflake"])
@pytest.mark.parametrize("action", ["on delete cascade", "ON delete CASCADE", "On Delete Set Null"])
def test_the_actions_of_a_reference_are_all_cased(checks, dialect, action):
    sql = f"create table t (a int references u (id) {action});"
    upper = fmt(sql, "upper", dialect)
    assert upper.splitlines()[1].strip() == (
        f"a INT REFERENCES u (id) {action.upper()}")
    lower = fmt(sql, "lower", dialect)
    assert lower.splitlines()[1].strip() == f"a int references u (id) {action.lower()}"
    assert fmt(upper, "lower", dialect) == lower


@pytest.mark.parametrize("word", ["output", "Output", "OUTPUT", "out"])
def test_output_in_a_parameter_list_is_cased_whole(checks, word):
    sql = f"create procedure dbo.p @a int {word}, @b int = 0 {word} as select 1"
    assert f"@a INT {word.upper()}, @b INT = 0 {word.upper()} AS" in fmt(sql, "upper")
    assert f"@a int {word.lower()}, @b int = 0 {word.lower()} as" in fmt(sql, "lower")


# ---- review of #354 ---------------------------------------------------------------------

@pytest.mark.parametrize("sql", [
    "alter resource governor reconfigure;",
    "ALTER RESOURCE GOVERNOR RECONFIGURE;",
    "create procedure dbo.p as begin alter resource governor reconfigure; end",
])
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_reconfigure_after_resource_governor_is_not_a_statement_of_its_own(sql, case):
    style = HOUSE if case == "upper" else LOWER
    out = format_sql(sql, "tsql", style).text
    assert "alter resource governor reconfigure;" in out or out == sql   # kept whole, as main does


SUBQUERIES = [
    ("select stuff((select ',' + b from u for xml path('')), 1, 1, '') as x from t;",
     "SELECT STUFF((SELECT ',' + b FROM u FOR XML PATH('')), 1, 1, '') AS x\nFROM t;"),
    ("select (select b from u for xml path(''), type).value('.', 'varchar(10)') as x from t;",
     "SELECT (SELECT b FROM u FOR XML PATH(''), TYPE).value('.', 'varchar(10)') AS x\nFROM t;"),
]


@pytest.mark.parametrize(("written", "upper"), SUBQUERIES)
def test_for_xml_in_an_inline_subquery_is_cased_whole(checks, written, upper):
    lower = fmt(written, "lower")
    assert fmt(written, "upper") == upper
    assert "for xml path('')" in lower and "FOR" not in lower and "PATH" not in lower
    assert fmt(upper, "lower") == lower


@pytest.mark.parametrize("sql", [
    "create table dbo.t5 (id int, c as a collate Latin1_General_CI_AS, a int)",
    "select a collate Latin1_General_CI_AS as c from t",
])
def test_a_collation_keeps_its_case_in_both_keyword_cases(checks, sql):
    assert "COLLATE Latin1_General_CI_AS" in fmt(sql, "upper")
    assert "collate Latin1_General_CI_AS" in fmt(sql, "lower")
    assert guard(sql, sql.replace("Latin1_General_CI_AS", "latin1_general_ci_as")) is not None


# ---- 7. a literal's prefix letter follows keyword_case ---------------------------------

PREFIXES = [("postgres", p) for p in ("E", "e", "B", "b", "X", "x", "U&")]


@pytest.mark.parametrize(("dialect", "prefix"), PREFIXES)
def test_a_literal_prefix_is_cased_with_the_style(checks, dialect, prefix):
    sql = f"select {prefix}'01' as c from t;"
    assert fmt(sql, "upper", dialect) == f"SELECT {prefix.upper()}'01' AS c\nFROM t;"
    assert fmt(sql, "lower", dialect) == f"select {prefix.lower()}'01' as c\nfrom t;"
    assert fmt(f"SELECT {prefix.upper()}'01' AS c FROM t;", "lower", dialect) == (
        f"select {prefix.lower()}'01' as c\nfrom t;")


def test_the_guard_alone_allows_a_prefix_in_the_style_case_and_nothing_else():
    sql = "select e'Ab' as c from t;"
    assert guard(sql, "SELECT E'Ab' AS c FROM t;", "postgres") is None
    assert guard(sql, "SELECT e'Ab' AS c FROM t;", "postgres") is None
    assert guard(sql, "SELECT E'AB' AS c FROM t;", "postgres") is not None
    assert guard(sql, "SELECT n'Ab' AS c FROM t;", "postgres") is not None
    assert guard("select E'Ab' as c from t;", "select e'Ab' as c from t;", "postgres",
                 style=LOWER) is None
    assert guard("select e'Ab' as c from t;", "select E'Ab' as c from t;", "postgres",
                 style=LOWER) is not None


def test_the_guard_alone_refuses_a_national_prefix_that_changed_case():
    """#393: the `N` of a national string is kept as written, under either case."""
    assert guard("select n'Ab' as c from t;", "SELECT N'Ab' AS c FROM t;") is not None
    assert guard("select N'Ab' as c from t;", "select n'Ab' as c from t;", style=LOWER) is not None
    assert guard("select n'Ab' as c from t;", "SELECT n'Ab' AS c FROM t;") is None


# ---- 9. `returns null on null input` in a $$ function header ----------------------------

NULL_INPUT = [
    "create function f(a int) returns int language sql returns null on null input immutable "
    "as $$ select a $$;",
    "create function g(a int) returns null on null input returns int language plpgsql "
    "as $$ begin return a; end $$;",
    "create function h(a int) returns int returns null on null input language plpgsql "
    "as $$ begin return a; end $$;",
]


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
@pytest.mark.parametrize("sql", NULL_INPUT)
def test_returns_null_on_null_input_formats_in_the_place_written(checks, dialect, sql):
    for case in ("upper", "lower"):
        out = fmt(sql, case, dialect)
        fold = str.upper if case == "upper" else str.lower
        assert fold("returns null on null input") in out
        written = sql.count("returns")
        assert written == 2 and out.count(fold("returns")) == 2
        assert (out.index(fold("returns null")) < out.index(fold("returns int"))) == (
            sql.index("returns null") < sql.index("returns int"))


# ---- re-review of #354: prefixes in every cased statement, hex literals as written ------

KEPT_PREFIX = [
    ("print n'x'", "PRINT n'x'"),
    ("raiserror(n'x', 16, 1)", "RAISERROR(n'x', 16, 1)"),
    ("throw 50000, n'm', 1", "THROW 50000, n'm', 1"),
    ("create procedure dbo.p as begin print n'x'; select n'y' as c from t; end",
     "CREATE PROCEDURE dbo.p AS\nBEGIN\n  PRINT n'x';\n\n  SELECT n'y' AS c\n  FROM t;\nEND"),
]


@pytest.mark.parametrize(("sql", "upper"), KEPT_PREFIX)
def test_a_national_prefix_is_kept_in_a_statement_that_is_only_cased(checks, sql, upper):
    assert fmt(sql, "upper") == upper
    assert fmt(sql, "lower") == upper.lower()
    assert fmt(upper, "lower") == fmt(sql, "lower")


def test_a_prefix_is_cased_in_a_plpgsql_body_but_a_national_one(checks):
    sql = ("create function f() returns int language plpgsql as $$ begin return n'y'; end $$;\n"
           "create function g() returns int language plpgsql as $$ begin perform 1; "
           "select e'x', b'1'; return n'y'; end $$;")
    upper = fmt(sql, "upper", "postgres")
    assert "RETURN n'y';" in upper and "N'y'" not in upper
    assert "E'x'" in upper and "B'1'" in upper
    lower = fmt(sql, "lower", "postgres")
    assert "return n'y';" in lower and "N'y'" not in lower and "e'x'" in lower


@pytest.mark.parametrize("hex_literal", ["0X1F", "0x1F", "0xAbC", "0xff", "0XfF"])
def test_a_hex_literal_is_kept_exactly_as_written(checks, hex_literal):
    sql = f"select {hex_literal} as c from t;"
    assert fmt(sql, "upper") == f"SELECT {hex_literal} AS c\nFROM t;"
    assert fmt(sql, "lower") == f"select {hex_literal} as c\nfrom t;"
    proc = f"create procedure dbo.p @a int = {hex_literal} as select {hex_literal} as c"
    assert fmt(proc, "lower").count(hex_literal) == 2
    assert fmt(proc, "upper").count(hex_literal) == 2


def test_the_guard_alone_refuses_any_change_of_a_hex_literal():
    for before, after in [("0X1F", "0x1F"), ("0xAbC", "0xabc"), ("0xff", "0XFF"), ("0xAB", "0XAB")]:
        sql = f"select {before} as c from t;"
        assert guard(sql, f"SELECT {after} AS c FROM t;") is not None
        assert guard(sql, f"select {after} as c from t;", style=LOWER) is not None
