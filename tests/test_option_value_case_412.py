"""A property's word that is a keyword (`WITH (autovacuum_enabled=OFF)`) is one word in
either case, so every `keyword_case` lays its statement out as upper does (#412)."""
import dataclasses

import pytest
import sqlglot

from sqlalign import formatter, tokenguard

CASES = ("upper", "lower", "capitalize", "preserve")


def run(sql, dialect, case):
    style = dataclasses.replace(formatter.HOUSE, keyword_case=case)
    return formatter.format_sql(sql, dialect, style)


@pytest.mark.parametrize("case, expected", [
    ("upper", "CREATE TABLE t (\n    a INT\n)\nWITH (autovacuum_enabled = OFF);"),
    ("lower", "create table t (\n    a int\n)\nwith (autovacuum_enabled = off);"),
    ("capitalize", "Create Table t (\n    a Int\n)\nWith (autovacuum_enabled = Off);"),
    ("preserve", "CREATE TABLE t (\n    a INT\n)\nWITH (autovacuum_enabled = OFF);"),
])
def test_the_reported_statement(case, expected):
    result = run("CREATE TABLE t (a INT) WITH (autovacuum_enabled=OFF);", "postgres", case)
    assert result.text == expected
    assert not result.declines


STATEMENTS = [
    *[(d, s) for d in ("postgres", "redshift") for s in (
        "CREATE TABLE t (a INT) WITH (autovacuum_enabled=OFF);",
        "CREATE TABLE t (a INT) WITH (OIDS=FALSE);",
        "CREATE TABLE t WITH (autovacuum_enabled=On) AS SELECT 1;",
        "CREATE VIEW v WITH (security_barrier=OFF) AS SELECT 1;",
        "CREATE MATERIALIZED VIEW v WITH (autovacuum_enabled=NONE) AS SELECT 1;",
        "CREATE INDEX i ON t (a) WITH (fastupdate=OFF);",
    )],
    ("postgres", "CREATE TABLE t (a INT) WITH (buffering=AUTO);"),
    ("snowflake", "ALTER TABLE t SET CHANGE_TRACKING=OFF;"),
    ("databricks", "ALTER TABLE t SET TBLPROPERTIES (delta.appendOnly=OFF);"),
    ("databricks", "CREATE TABLE t (a INT) USING delta TBLPROPERTIES (delta.appendOnly=OFF);"),
    ("databricks", "ALTER TABLE t SET TBLPROPERTIES (delta.appendOnly=AUTO);"),
    ("tsql", "CREATE INDEX i ON t (a) WITH (ONLINE=OFF, MAXDOP=1);"),
    ("postgres", "create function f() returns void as $$ begin create table q (a int) "
                 "with (autovacuum_enabled=OFF); end $$ language plpgsql;"),
]


@pytest.mark.parametrize("dialect, sql", STATEMENTS)
@pytest.mark.parametrize("case", CASES[1:])
def test_every_case_lays_out_as_upper(dialect, sql, case):
    upper, result = run(sql, dialect, "upper"), run(sql, dialect, case)
    assert result.text.casefold() == upper.text.casefold()
    assert result.declines == upper.declines
    assert run(result.text, dialect, case).text == result.text
    style = dataclasses.replace(formatter.HOUSE, keyword_case=case)
    trees = sqlglot.parse(sql, read=dialect)
    assert tokenguard.first_change(sql, result.text, dialect, style, trees) is None


@pytest.mark.parametrize("before, after", [
    ("x=MyName", "x=myname"),                 # a word that is no keyword is a name
    ("MyName=1", "myname=1"),
    ("x='OFF'", "x='off'"),                   # a string is not a word
    ("x=OFF", "x=ON"),                        # only the case of a keyword may change
])
def test_the_tree_check_still_refuses(before, after):
    wrap = "CREATE TABLE t (a INT) WITH ({});"
    assert not formatter.ast_equal(wrap.format(before), wrap.format(after), "postgres")


# Words of the author's own that are spelled like keywords: T-SQL object names, and
# Databricks property keys, which are read by their case.
OWN_WORDS = [
    ("tsql", "create table t (a int) with (filestream_on=Files);"),
    ("tsql", "create external table dbo.t (a int) with (data_source=Warehouse, "
             "schema_name='x', object_name='y');"),
    ("tsql", "create table t (a int) with (ledger_view=History);"),
    ("tsql", "create table t (a int) with (filestream_on=Off);"),
    ("tsql", "create external table dbo.t (a int) with (data_source=On, schema_name='x', "
             "object_name='y');"),
    ("tsql", "create procedure p as create table t (a int) with (filestream_on=Files);"),
    ("databricks", "CREATE TABLE t (a INT) USING delta TBLPROPERTIES (Owner=1);"),
    ("databricks", "ALTER TABLE t SET TBLPROPERTIES (Owner=OFF);"),
    ("databricks", "ALTER TABLE t SET TBLPROPERTIES (k=History);"),
    ("databricks", "ALTER TABLE t SET TBLPROPERTIES (delta.x=History);"),
]


@pytest.mark.parametrize("dialect, sql", OWN_WORDS)
@pytest.mark.parametrize("case", CASES)
def test_the_authors_own_word_keeps_its_case(dialect, sql, case):
    result = run(sql, dialect, case)
    again = run(result.text, dialect, case)
    assert again.text == result.text
    for pair in ("=Files", "=Warehouse", "=History", "=Off", "=On", "Owner"):
        if pair in sql:
            assert pair in result.text


# Statements whose layout is given up on under `upper`: the other cases lay the table out
# around the clause as written.
CARRIED = [
    '"Oids"=1',
    'x="OFF"',
    'autovacuum_enabled=OFF, "fillfactor"=70',
]


@pytest.mark.parametrize("options", CARRIED)
@pytest.mark.parametrize("case", CASES)
def test_a_clause_that_cannot_be_laid_out_is_carried_as_before(options, case):
    sql = f"CREATE TABLE t (a INT) WITH ({options});"
    result = run(sql, "postgres", case)
    if case == "lower":
        assert result.text == f"create table t (\n    a int\n)\nwith ({options});"
        assert not result.declines
    else:
        assert result.text == sql
        assert [d.kind for d in result.declines] == [
            "layout" if case == "upper" else "safety"]
    assert run(result.text, "postgres", case).text == result.text


@pytest.mark.parametrize("case", CASES)
def test_a_value_that_starts_with_a_dot_is_laid_out(case):
    """#554: carried as written until `.05` was read as one number."""
    options = "autovacuum_enabled=OFF, autovacuum_vacuum_scale_factor=.05"
    result = run(f"CREATE TABLE t (a INT) WITH ({options});", "postgres", case)
    assert not result.declines
    assert "autovacuum_vacuum_scale_factor = .05" in result.text
    assert run(result.text, "postgres", case).text == result.text


@pytest.mark.parametrize("dialect, before, after", [
    ("databricks", "Owner=1", "owner=1"),                 # a key is read by its case
    ("databricks", "delta.x=History", "delta.x=history"),
    ("tsql", "filestream_on=Files", "filestream_on=files"),
    ("tsql", "filestream_on=Off", "filestream_on=off"),
    ("tsql", "data_source=On", "data_source=on"),
])
def test_the_tree_check_holds_the_authors_word(dialect, before, after):
    wrap = "ALTER TABLE t SET TBLPROPERTIES ({});" if dialect == "databricks" \
        else "CREATE TABLE t (a INT) WITH ({});"
    assert not formatter.ast_equal(wrap.format(before), wrap.format(after), dialect)


@pytest.mark.parametrize("case", CASES)
def test_alter_set_is_as_before(case):
    sql = "ALTER TABLE t SET (FOO=History);"
    result = run(sql, "tsql", case)
    assert result.text == sql
    assert result.declines
    assert run(result.text, "tsql", case).text == result.text
