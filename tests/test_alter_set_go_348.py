"""Multi-action ALTER TABLE, SET values and GO separators (#348).

Each check runs with the tree comparison as shipped and with it stubbed out, so the token
guard is shown to hold on its own, with names spelled like keywords (`Session`, `Values`,
`Comment`, `Default`, `Local`, `Go`). The ALTER and SET statements come out the same on
every sqlglot version: they are cased from their own text, not from a parse. All SQL is
generic."""
import re

import pytest
import sqlglot

from sqlalign import tokenguard
from sqlalign.casing import parse_dialect
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, Style

LOWER = Style(keyword_case="lower")
NAMES = [("Session", "Values"), ("Comment", "Default"), ("Local", "Go")]


def guard(before, after, dialect, style=HOUSE):
    try:
        trees = sqlglot.parse(before, read=parse_dialect(dialect))
    except sqlglot.errors.ParseError:
        trees = []
    return tokenguard.first_change(before, after, dialect, style, trees)


def fmt(sql, case, dialect):
    style = HOUSE if case == "upper" else LOWER
    result = format_sql(sql, dialect, style)
    assert not result.declines, (sql, result.declines)
    assert format_sql(result.text, dialect, style).text == result.text
    return result.text


# ---- 1. a multi-action ALTER TABLE ----------------------------------------------------

ALTER = [
    ("alter table t drop column {a}, drop {b}", "ALTER TABLE t DROP COLUMN {a}, DROP {b}"),
    ("alter table t drop {a}, drop column {b}", "ALTER TABLE t DROP {a}, DROP COLUMN {b}"),
    ("alter table t drop {a}, alter {b} type int",
     "ALTER TABLE t DROP {a}, ALTER {b} TYPE INT"),
    ("alter table t alter column {a} type int, alter {b} type text",
     "ALTER TABLE t ALTER COLUMN {a} TYPE INT, ALTER {b} TYPE TEXT"),
    ("alter table t drop constraint {a}, drop {b}",
     "ALTER TABLE t DROP CONSTRAINT {a}, DROP {b}"),
    ("alter table t drop {a}, add {b} int", "ALTER TABLE t DROP {a}, ADD {b} INT"),
    ("alter table t add {a} int, add column {b} varchar(10) not null",
     "ALTER TABLE t ADD {a} INT, ADD COLUMN {b} VARCHAR(10) NOT NULL"),
]

# `IF EXISTS`, `ONLY` and an `ALTER` action with no `COLUMN` are not T-SQL
ALTER_CASES = [(d, w, c) for d in ("postgres", "redshift", "tsql") for w, c in ALTER] + [
    (d, w, c) for d in ("postgres", "redshift") for w, c in [
        ("alter table t alter {a} set data type numeric(10, 2), drop {b};",
         "ALTER TABLE t ALTER {a} SET DATA TYPE NUMERIC(10, 2), DROP {b};"),
        ("alter table if exists only t drop if exists {a} cascade, "
         "drop column if exists {b} restrict",
         "ALTER TABLE IF EXISTS ONLY t DROP IF EXISTS {a} CASCADE, "
         "DROP COLUMN IF EXISTS {b} RESTRICT"),
    ]]


@pytest.mark.parametrize(("dialect", "written", "cased"), ALTER_CASES)
@pytest.mark.parametrize(("a", "b"), NAMES)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_every_action_is_cased_and_every_name_kept(checks, dialect, written, cased, a, b, case):
    sql = written.format(a=a, b=b)
    expected = (cased if case == "upper" else written).format(a=a, b=b)
    assert fmt(sql, case, dialect) == expected
    # The same statement written in the other case, names unchanged.
    other = cased.format(a=a, b=b) if case == "lower" else written.format(a=a, b=b)
    assert fmt(other, case, dialect) == expected


@pytest.mark.parametrize(("dialect", "written", "cased"), ALTER_CASES)
@pytest.mark.parametrize(("a", "b"), NAMES)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_the_guard_alone_allows_the_keywords_and_refuses_a_name(dialect, written, cased, a, b,
                                                                case):
    style, fold = (HOUSE, str.upper) if case == "upper" else (LOWER, str.lower)
    before = written.format(a=a, b=b)
    after = (cased if case == "upper" else written).format(a=a, b=b)
    assert guard(before, after, dialect, style) is None
    for name in (a, b):
        moved = re.sub(rf"\b{name}\b", fold(name), after)
        if moved != after:
            assert guard(before, moved, dialect, style) is not None, moved


@pytest.mark.parametrize("dialect", ["postgres", "redshift", "tsql"])
def test_a_user_type_is_a_name_and_an_unread_action_declines_the_statement_as_written(
        checks, dialect):
    assert fmt("alter table t drop a, add b Citext;", "upper", dialect) == (
        "ALTER TABLE t DROP a, ADD b Citext;")
    assert fmt("ALTER TABLE T DROP A, ADD B CITEXT;", "lower", dialect) == (
        "alter table T drop A, add B CITEXT;")
    # An action no shape reads (`add ... primary key`) is never half cased. sqlglot 30.14 keeps
    # it as raw text: the statement is declined by name and stays as written. sqlglot 30.39
    # parses it, the layout respells `DROP` and is abandoned, and the statement comes back
    # with every keyword cased from its own text (guarded) under a `layout` decline. Both are a
    # visible decline and neither moves a word or a name.
    for sql, cased in (("alter table t drop a, add b int primary key;",
                        "ALTER TABLE t DROP a, ADD b INT PRIMARY KEY;"),
                       ("ALTER TABLE t DROP a, ADD b INT PRIMARY KEY;",
                        "alter table t drop a, add b int primary key;")):
        for case in ("upper", "lower"):
            r = format_sql(sql, dialect, HOUSE if case == "upper" else LOWER)
            assert r.declines, (sql, r)
            assert r.text in (sql, cased if case == "upper" else sql.lower()), r.text
            if r.text != sql:
                assert {d.kind for d in r.declines} == {"layout"}, r.declines


# ---- 2. SET values and T-SQL option names ---------------------------------------------

SET = [
    ("postgres", "set search_path to default", "SET search_path TO DEFAULT"),
    ("postgres", "set search_path to {a}, {b}", "SET search_path TO {a}, {b}"),
    ("postgres", "set search_path to {a}", "SET search_path TO {a}"),
    ("postgres", "set statement_timeout = {a}", "SET statement_timeout = {a}"),
    ("postgres", "set local statement_timeout to default",
     "SET LOCAL statement_timeout TO DEFAULT"),
    ("postgres", "set enable_seqscan to off", "SET enable_seqscan TO OFF"),
    ("redshift", "set enable_result_cache_for_session = on",
     "SET enable_result_cache_for_session = ON"),
    ("postgres", "set time zone local", "SET TIME ZONE LOCAL"),
    ("postgres", "set time zone default", "SET TIME ZONE DEFAULT"),
    ("postgres", "set time zone 'UTC'", "SET TIME ZONE 'UTC'"),
    ("postgres", "set role none", "SET ROLE NONE"),
    ("postgres", "set session authorization default", "SET SESSION AUTHORIZATION DEFAULT"),
    ("postgres", "set session authorization {a}", "SET SESSION AUTHORIZATION {a}"),
    ("tsql", "set @a = default", "SET @a = DEFAULT"),
    ("tsql", "set @{a} = {a}", "SET @{a} = {a}"),
    ("tsql", "set @a = null", "SET @a = NULL"),
    ("tsql", "set datefirst 7", "SET DATEFIRST 7"),
    ("tsql", "set language us_english", "SET LANGUAGE us_english"),
    ("tsql", "set language {a}", "SET LANGUAGE {a}"),
    ("tsql", "set dateformat dmy", "SET DATEFORMAT dmy"),
    ("tsql", "set lock_timeout 1000", "SET LOCK_TIMEOUT 1000"),
    ("tsql", "set deadlock_priority low", "SET DEADLOCK_PRIORITY LOW"),
    ("tsql", "set deadlock_priority @{a}", "SET DEADLOCK_PRIORITY @{a}"),
    ("tsql", "set ansi_nulls on", "SET ANSI_NULLS ON"),
    ("tsql", "set time zone local", "SET TIME ZONE LOCAL"),
    ("tsql", "set role none", "SET ROLE NONE"),
]


@pytest.mark.parametrize(("dialect", "written", "cased"), SET)
@pytest.mark.parametrize(("a", "b"), NAMES)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_setting_keyword_is_cased_and_a_value_kept(checks, dialect, written, cased, a, b,
                                                     case):
    sql = written.format(a=a, b=b) + ";"
    expected = (cased if case == "upper" else written).format(a=a, b=b) + ";"
    assert fmt(sql, case, dialect) == expected
    other = cased.format(a=a, b=b) if case == "lower" else written.format(a=a, b=b)
    assert fmt(other + ";", case, dialect) == expected


@pytest.mark.parametrize(("dialect", "written", "cased"), SET)
@pytest.mark.parametrize(("a", "b"), NAMES)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_the_guard_alone_allows_a_setting_keyword_and_refuses_a_value(dialect, written, cased,
                                                                      a, b, case):
    style, fold = (HOUSE, str.upper) if case == "upper" else (LOWER, str.lower)
    before = written.format(a=a, b=b) + ";"
    after = (cased if case == "upper" else written).format(a=a, b=b) + ";"
    assert guard(before, after, dialect, style) is None
    for name in (a, b):
        moved = re.sub(rf"(?<![\w@]){name}\b", fold(name), after)
        if moved != after:
            assert guard(before, moved, dialect, style) is not None, moved


def test_a_value_after_the_first_keeps_its_case_where_sqlglot_drops_it():
    # sqlglot reads `set search_path to public, Local` as `public` alone, so the second
    # value was not in the tree, was taken for a keyword and printed `LOCAL`.
    for dialect in ("postgres", "redshift"):
        assert fmt("set search_path to public, Local;", "upper", dialect) == (
            "SET search_path TO public, Local;")
        assert fmt("set search_path to Local;", "upper", dialect) == "SET search_path TO Local;"
        assert fmt("SET search_path TO PUBLIC, LOCAL;", "lower", dialect) == (
            "set search_path to PUBLIC, LOCAL;")


def test_a_quoted_value_that_spells_a_literal_keyword_keeps_its_case():
    for case in ("upper", "lower"):
        assert fmt('set search_path to "Null", "default";', case, "postgres").count('"Null"') == 1
        assert '"default"' in fmt('set search_path to "Null", "default";', case, "postgres")


# ---- 3. GO separators -----------------------------------------------------------------

GO = [
    ("select 1\ngo -- end of batch\nselect 2",
     "SELECT 1\nGO -- end of batch\nSELECT 2", "select 1\ngo -- end of batch\nselect 2"),
    ("select 1\ngo;\nselect 2", "SELECT 1\nGO;\nSELECT 2", "select 1\ngo;\nselect 2"),
    ("select 1\ngo ; -- end\nselect 2", "SELECT 1\nGO ; -- end\nSELECT 2",
     "select 1\ngo ; -- end\nselect 2"),
    ("select 1\ngo 3 -- three times\nselect 2",
     "SELECT 1\nGO 3 -- three times\nSELECT 2", "select 1\ngo 3 -- three times\nselect 2"),
    ("select 1\nGO\nselect 2", "SELECT 1\nGO\nSELECT 2", "select 1\ngo\nselect 2"),
    ("select Go from t\ngo -- c\nselect 2", "SELECT Go\nFROM t\nGO -- c\nSELECT 2",
     "select Go\nfrom t\ngo -- c\nselect 2"),
]


@pytest.mark.parametrize(("written", "upper", "lower"), GO)
@pytest.mark.parametrize("ending", ["\n", "\r\n"])
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_go_with_a_comment_or_a_semicolon_is_a_separator(checks, written, upper, lower, ending,
                                                         case):
    sql = written.replace("\n", ending) + ending
    style = HOUSE if case == "upper" else LOWER
    r = format_sql(sql, "tsql", style)
    assert not r.declines, (sql, r.declines)
    assert r.text == (upper if case == "upper" else lower).replace("\n", ending) + ending
    assert format_sql(r.text, "tsql", style).text == r.text


def test_the_comment_of_a_go_line_is_kept_as_written():
    r = format_sql("select 1\nGo -- Keep THIS\nselect 2\n", "tsql", LOWER)
    assert r.text == "select 1\ngo -- Keep THIS\nselect 2\n"


def test_go_inside_a_string_or_comment_is_not_a_separator():
    sql = "select 'x\ngo;\ny'\ngo\n/*\ngo -- c\n*/\nselect 1\n"
    r = format_sql(sql, "tsql", HOUSE)
    assert "'x\ngo;\ny'" in r.text and "/*\ngo -- c\n*/" in r.text
    assert r.text.count("\nGO\n") == 1


def test_a_file_with_lone_cr_line_endings_comes_back_as_written_with_a_warning():
    # Documented in docs/guide/faq.md: a lone `\r` is not a line ending sqlalign models.
    sql = "select 1\rgo\rselect 2\r"
    r = format_sql(sql, "tsql", HOUSE)
    assert r.text == sql
    assert r.warnings == ["lone CR line endings — passed through untouched"]


# ---- review fixes: a raw-text ALTER action stays a visible decline; raw SET values ----

@pytest.mark.parametrize("sql", [
    "alter table t drop y, alter column z set statistics 100;",
    "alter table t drop y, alter z set default now();",
    "alter table t drop y, owner to Role;",
])
def test_an_alter_action_no_shape_reads_never_hides_a_decline(tmp_path, capsys, sql):
    from sqlalign.cli import main

    result = format_sql(sql, "postgres", HOUSE)
    path = tmp_path / "a.sql"
    path.write_text(sql + "\n")
    code = main(["--isolated", "--check", "--max-declines", "0", str(path)])
    if result.declines:
        # a decline is always a warning and a failed gate, whichever sqlglot parsed it
        assert result.warnings, result
        assert code == 3
        assert "ALTER" in capsys.readouterr().err.upper()
        assert result.text == sql or {d.kind for d in result.declines} == {"layout"}
    else:
        assert result.text == sql, "no decline, so nothing may have changed"


RAW = [
    ("set spark.sql.x = on", "SET spark.sql.x = on"),
    ("set my.flag = true", "SET my.flag = true"),
    ("set my.flag = null", "SET my.flag = null"),
    ("set x = default", "SET x = default"),
    ("set x = a, b", "SET x = a, b"),
    ("set session x = Off", "SET SESSION x = Off"),
]


@pytest.mark.parametrize("dialect", ["databricks", "snowflake"])
@pytest.mark.parametrize(("written", "cased"), RAW)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_set_value_is_kept_as_written_where_the_engine_stores_the_text(
        checks, dialect, written, cased, case):
    style = HOUSE if case == "upper" else LOWER
    r = format_sql(written + ";", dialect, style)
    assert not r.declines
    assert r.text == (cased if case == "upper" else written) + ";", r.text
    before, after = written + ";", (cased if case == "upper" else written) + ";"
    assert guard(before, after, dialect, style) is None
    value = after.split("= ")[-1].split(";")[0]
    moved = after.replace(value, value.upper() if value == value.lower() else value.lower())
    assert guard(before, moved, dialect, style) is not None, moved


@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_list_of_set_values_is_kept_as_written(checks, case):
    for dialect in ("postgres", "tsql"):
        r = format_sql("set x to on, off, true;", dialect, HOUSE if case == "upper" else LOWER)
        expected = "SET x TO on, off, true;" if case == "upper" else "set x to on, off, true;"
        assert r.text == expected


ALTER_NO_TARGET = [
    "alter session set x = true;",
    "alter session set QUERY_TAG = 'x', use_cached_result = off;",
    "alter session unset x;",
    "alter account set x = 1;",
    "alter user u set x = Off;",
    "alter warehouse w set warehouse_size = Large;",
    "alter warehouse w suspend;",
    "alter database d set data_retention_time_in_days = 1;",
    "alter schema s set x = 1;",
    "alter view v set secure;",
]


@pytest.mark.parametrize("dialect", ["snowflake", "postgres", "redshift", "tsql", "databricks"])
@pytest.mark.parametrize("sql", ALTER_NO_TARGET)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_an_alter_with_no_table_target_is_never_an_internal_error(dialect, sql, case):
    r = format_sql(sql, dialect, HOUSE if case == "upper" else LOWER)
    assert all(d.kind != "error" for d in r.declines), r.declines
    assert not any("internal" in w for w in r.warnings), r.warnings
    assert r.text.casefold() == sql.casefold()
    if r.declines:
        assert r.text == sql
