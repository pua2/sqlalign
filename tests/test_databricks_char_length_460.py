"""A Databricks `CHAR` or `VARCHAR` with a length keeps it outside a column definition too,
so the statement is laid out and the type stays as written (#460). sqlglot reads one in a cast
as STRING and drops the length."""

import pytest
import sqlglot
from sqlglot import exp

from sqlalign import format_result
from sqlalign.casing import parse_dialect
from sqlalign.style import KEYWORD_CASES, NAME_CASES, PRESETS, Style

SPELLINGS = ("char(3)", "varchar(3)", "character(2)", "char varying(2)",
             "character varying(2)", "Char( 3 )", "Character  Varying ( 2 )")

FORMS = (
    "select cast(a as {0}) as x, b from t",
    "select a::{0} as x from t",
    "select try_cast(a as {0}) as x from t",
    "select coalesce(cast(a as {0}), 'z') as x from t",
    "select cast(a as array<{0}>) as x from t",
    "select cast(a as map<string, {0}>) as x from t",
    "create table t (a {0}, b int)",
    "alter table t add column a {0}",
    "create function f(a {0}) returns {0} return cast(a as {0})",
    "create view v as select cast(a as {0}) as x from t",
    "begin\n  set v = 1;\n  select cast(a as {0}) as x from t;\nend",
)


def _format(sql, **style):
    result = format_result(sql, dialect="databricks", style=Style(**style))
    assert format_result(result.text, dialect="databricks",
                         style=Style(**style)).text == result.text
    return result


def _type(spelling):
    """The type as the layout prints it: single spaces, none inside its parentheses."""
    words, length = spelling.split("(")
    return f"{' '.join(words.split())}({length.rstrip(')').strip()})"


def _laid_out(result):
    # A `begin ... end` script's frame is passed through with its own reasons, whatever its
    # statements hold.
    return [d.reason for d in result.declines if d.reason not in ("parse error", "END statement")]


@pytest.mark.parametrize("spelling", SPELLINGS)
@pytest.mark.parametrize("form", FORMS)
def test_the_type_is_laid_out_as_written(form, spelling):
    result = _format(form.format(spelling))
    assert _laid_out(result) == []
    assert _type(spelling).upper() in result.text
    assert "STRING(" not in result.text and "AS STRING)" not in result.text


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("type_case", ("keyword", *NAME_CASES))
@pytest.mark.parametrize("spelling", ("Character(2)", "Char Varying(2)", "VarChar(3)"))
def test_the_type_is_cased_by_the_type_settings(spelling, type_case, keyword_case):
    case = keyword_case if type_case == "keyword" else type_case
    words = {"upper": spelling.upper(), "lower": spelling.lower(), "preserve": spelling,
             "capitalize": " ".join(w.capitalize() for w in spelling.split())}[case]
    result = _format(f"select cast(a as {spelling}) as x from t",
                     keyword_case=keyword_case, type_case=type_case)
    assert result.declines == ()
    assert words in result.text


@pytest.mark.parametrize("preset", PRESETS)
def test_every_preset_keeps_the_type(preset):
    style = Style(**PRESETS[preset])
    result = format_result("select cast(a as character(2)) as x, b::char varying(4) from t",
                           dialect="databricks", style=style)
    assert result.declines == ()
    assert "character(2)" in result.text.lower() and "char varying(4)" in result.text.lower()


def test_a_type_with_no_length_reads_as_before():
    out = _format("select cast(a as varchar), cast(b as char), cast(c as string) from t").text
    assert "AS VARCHAR)" in out and "AS CHAR)" in out and "AS STRING)" in out


@pytest.mark.parametrize("name", ("char", "varchar"))
def test_max_is_not_a_length(name):
    result = _format(f"select cast(a as {name}(max)) from t")
    assert [d.reason for d in result.declines] == ["layout abandoned: MAX would be respelt"]


def test_a_column_with_no_length_keeps_the_kind_hive_gives_it():
    sql = "create table t (a char, b varchar)"

    def kinds(read):
        return [c.args["kind"].this for c in
                sqlglot.parse_one(sql, read=read).find_all(exp.ColumnDef)]

    assert kinds(parse_dialect("databricks")) == kinds("databricks")


# A type that is not words and one number reads as before: main's text and decline.
@pytest.mark.parametrize("sql, text, reason", (
    ("select a, cast(b as varchar(3 char)) from t",
     "SELECT a, CAST(b AS VARCHAR(3 CHAR)) FROM t", "layout abandoned: CHAR would be respelt"),
    ("select a, cast(b as varchar(3 byte)) from t",
     "SELECT a, CAST(b AS VARCHAR(3 BYTE)) FROM t", "layout abandoned: BYTE would be respelt"),
    ("select a, cast(b as varchar(0x3)) from t", "SELECT a, CAST(b AS VARCHAR(0x3)) FROM t",
     "layout abandoned: HEX_STRING:3 would be respelt"),
    ("select a, cast(b as varchar('3')) from t", "SELECT a, CAST(b AS VARCHAR('3')) FROM t",
     "layout abandoned: a string literal would be respelt"),
    ("select a, cast(b as varchar(1.5)) from t", "SELECT a, CAST(b AS VARCHAR(1.5)) FROM t",
     "layout abandoned: VARCHAR would be respelt"),
    ("select a, cast(b as varchar(3, 4)) from t", "SELECT a, CAST(b AS VARCHAR(3, 4)) FROM t",
     "layout abandoned: VARCHAR would be respelt"),
))
def test_a_type_that_is_not_one_number_reads_as_before(sql, text, reason):
    result = _format(sql)
    assert (result.text, [d.reason for d in result.declines]) == (text, [reason])


@pytest.mark.parametrize("sql, text", (
    ("select a, cast(b as `varchar(3)`) from t",
     "SELECT a\n     , CAST(b AS `varchar(3)`)\nFROM t"),
    ("create table t (a `varchar(3)`, b int)",
     "CREATE TABLE t (\n    a `varchar(3)`\n  , b INT\n)")))
def test_a_length_inside_the_quotes_is_part_of_a_name(sql, text):
    result = _format(sql)
    assert (result.text, result.declines) == (text, ())
