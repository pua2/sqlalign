"""Faults 1.8 carried that are small on their own (#535, #546, #549), and a built-in
called in `FROM`."""
import pytest
import sqlglot

from sqlalign.equality import ast_equal
from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, preset_style

DIALECTS = ["databricks", "postgres", "redshift", "snowflake", "tsql"]


def _stable(sql, dialect, preset="compact"):
    style = preset_style(preset)
    result = format_sql(sql, dialect, style)
    assert format_sql(result.text, dialect, style).text == result.text
    return result


# -- #549: blank rows before an indented routine --

@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("gap", ["\n", "\n  ", "\n\t", "\n\n  ", "\n\t\n  ", "\n\n\n    "])
@pytest.mark.parametrize("routine", [
    "create procedure p as begin select 1 end", "create or alter procedure p as select 1",
    "create function f() returns table as return (select 1 as a)"])
def test_the_gap_before_an_indented_routine_is_settled_at_once(routine, gap, preset):
    """The same gap as with the routine at the margin."""
    text = _stable(f"select 1;{gap}{routine}", "tsql", preset).text
    assert text == _stable(f"select 1;{gap.rstrip(' ' + chr(9))}{routine}", "tsql", preset).text


# -- #535: a dropped `ARRAY` --

@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("action", [
    "add column a int{}", "add a int{}", "alter column a type int{}"])
def test_an_array_type_is_not_its_element_type(action, dialect):
    one = "alter table t " + action.format(" array")
    other = "alter table t " + action.format("")
    assert not ast_equal(one, other, dialect)
    assert not ast_equal(other, one, dialect)
    assert ast_equal(one, one.upper().replace(" T ", " t ").replace(" A ", " a "), dialect)


@pytest.mark.parametrize("dialect", DIALECTS)
def test_an_array_type_moved_to_another_column_is_seen(dialect):
    assert not ast_equal("alter table t add a int array; alter table t add b int",
                         "alter table t add a int; alter table t add b int array", dialect)


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
@pytest.mark.parametrize(("sql", "expected"), [
    ("alter table orders add column tags text array;",
     "ALTER TABLE orders ADD COLUMN tags TEXT ARRAY;"),
    ("alter table t alter column a type int array", "ALTER TABLE t ALTER COLUMN a TYPE INT ARRAY"),
    ("alter table t add column a int array not null default '{}'",
     "ALTER TABLE t ADD COLUMN a INT ARRAY NOT NULL DEFAULT '{}'")])
def test_an_array_column_is_still_cased(sql, expected, dialect):
    assert _stable(sql, dialect).text == expected


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize(("sql", "expected"), [
    ("select Date Array", "SELECT Date Array"),
    ("select a, Text Array", "SELECT a\n     , Text Array"),
    ("insert into t select Date Array", "INSERT INTO t\nSELECT Date Array")])
def test_an_alias_called_array_is_a_name(sql, expected, dialect):
    result = _stable(sql, dialect)
    assert result.text == expected
    assert not result.warnings


@pytest.mark.parametrize(("sql", "expected"), [
    ("alter table t add column a int[]", "ALTER TABLE t ADD COLUMN a INT[]"),
    ("alter view v as select array[1] as a", "ALTER VIEW v AS SELECT ARRAY[1] AS a")])
def test_snowflake_arrays_are_still_cased(sql, expected):
    assert _stable(sql, "snowflake").text == expected


# -- #546: comments inside comments --

@pytest.mark.parametrize(("sql", "expected"), [
    ("set /* a /* b */ c */ search_path to A;", "SET /* a /* b */ c */ search_path TO A;"),
    ("lock table T in /* a /* b */ c */ access share mode;",
     "LOCK TABLE T IN /* a /* b */ c */ ACCESS SHARE MODE;"),
    ("alter table t drop /* a /* b */ c */ X;", "ALTER TABLE t DROP /* a /* b */ c */ X;"),
])
def test_a_statement_with_a_nested_comment_is_cased(sql, expected):
    result = _stable(sql, "postgres")
    assert result.text == expected
    assert not result.warnings


@pytest.mark.parametrize("dialect", ["postgres", "redshift", "tsql"])
def test_a_comment_that_never_closes_is_a_parse_error(dialect):
    sql = "alter table t drop /* a /* b */ X;"
    result = format_sql(sql, dialect, preset_style("compact"))
    assert result.text == sql
    assert [d.kind for d in result.declines] == ["parse"]


def test_snowflake_comments_do_not_nest():
    assert _stable("alter table t drop /* a /* b */ X;", "snowflake").text == (
        "ALTER TABLE t DROP /* a /* b */ X;")


# -- a built-in called in `FROM` --

@pytest.mark.parametrize("preset", ["compact", "dbt"])
@pytest.mark.parametrize("dialect", ["databricks", "postgres", "redshift", "snowflake"])
def test_every_built_in_is_laid_out_in_from(dialect, preset):
    parser = sqlglot.Dialect.get_or_raise(dialect).parser_class
    names = {*parser.FUNCTIONS, *parser.FUNCTION_PARSERS}
    style = preset_style(preset)
    refused = [name for name in sorted(names) if "token changed" in " ".join(
        format_sql(f"select * from {name.lower()}(1) x", dialect, style).warnings)]
    assert refused == []


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize(("sql", "dialects"), [
    ("select * from date_trunc('day', now()) d", ["databricks", "postgres", "redshift",
                                                  "snowflake"]),
    ("select * from date_sub('day', a) d", ["databricks"]),
    ("select * from to_timestamp() d", ["snowflake"]),
    ("select * from trunc('day', a) d", ["snowflake"]),
    ("select * from position('a' in 'b')", ["postgres"]),
    ("select * from xmltable('/a' passing x columns a int path 'b') t", ["postgres"])])
def test_a_built_in_with_a_form_of_its_own_is_laid_out_in_from(sql, dialects, preset):
    for dialect in dialects:
        assert not _stable(sql, dialect, preset).warnings
