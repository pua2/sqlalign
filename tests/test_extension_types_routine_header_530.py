"""A `$$` routine's header writes its types as a table's columns do (#530).

In PostgreSQL an extension's type (`geometry`, `hstore`, `vector`) is a name, so no case
setting reaches it. The header was written from the stock parse, which calls it a built-in,
so it came out in capitals and the token guard refused the whole routine.
"""
import re

import pytest
import sqlglot
from sqlglot.parser import Parser

from sqlalign import format, format_result
from sqlalign.style import PRESETS, Style, preset_style

BODY = " as $$ select 1 $$ language sql;"
EXTENSION = ["geometry", "geography", "hstore", "vector", "citext", "halfvec", "ltree", "cube"]
SHAPES = {
    "argument": "create function f(zz {}) returns int" + BODY,
    "length": "create function f(zz {}(3)) returns int" + BODY,
    "array": "create function f(zz {}[]) returns int" + BODY,
    "schema": "create function f(zz app.{}) returns int" + BODY,
    "returns": "create function f(a int) returns {}" + BODY,
    "table": "create function f(a int) returns table (zz {}, b int)" + BODY,
    "inout": "create function f(inout zz {})" + BODY,
    "variadic": "create function f(variadic zz {}[]) returns int" + BODY,
    "default": "create function f(zz {} default null) returns int" + BODY,
    "procedure": "create or replace procedure p(zz {})" + BODY,
    "plpgsql": "create function f(zz {0}) returns {0} as $$ begin return zz; end $$ "
               "language plpgsql;",
}
DIALECTS = ["postgres", "redshift"]
TYPE_CASES = ["keyword", "upper", "lower", "preserve", "capitalize"]
KEYWORD_CASES = ["upper", "lower", "capitalize", "preserve"]


def _laid_out(sql: str, dialect: str, style: Style) -> str:
    result = format_result(sql, dialect=dialect, style=style)
    assert not result.warnings, result.warnings
    assert result.text != sql
    assert format(result.text, dialect=dialect, style=style) == result.text
    return result.text


def _column(word: str, dialect: str, style: Style) -> str:
    """How `create table` writes the type `word`."""
    table = format(f"create table t (zz {word});", dialect=dialect, style=style)
    return re.search(rf"zz\s+({word})", table, re.IGNORECASE).group(1)


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("word", ["geometry", "Hstore", "vector", "geography"])
def test_extension_type_in_header_is_cased_as_a_column(dialect, shape, word):
    # Redshift's parser reads no schema-qualified built-in type.
    if dialect == "redshift" and shape == "schema":
        pytest.skip("sqlglot cannot parse it")
    for type_case in TYPE_CASES:
        for keyword_case in KEYWORD_CASES:
            style = Style(type_case=type_case, keyword_case=keyword_case)
            out = _laid_out(SHAPES[shape].format(word), dialect, style)
            found = re.findall(rf"(?<!\w){word}(?!\w)", out, re.IGNORECASE)
            assert set(found) == {_column(word, dialect, style)}, out


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("dialect", DIALECTS)
def test_every_preset(preset, dialect):
    sql = ("create function f(a Geometry, b hstore, c vector(3)) returns table (d geography)"
           + BODY)
    out = _laid_out(sql, dialect, preset_style(preset))
    for word in ("Geometry", "hstore", "vector", "geography"):
        written = _column(word, dialect, preset_style(preset))
        assert re.search(rf"(?<!\w){written}(?!\w)", out), out


def _type_words() -> list[str]:
    words = {word.lower()
             for dialect in ("postgres", "redshift", "snowflake", "databricks", "tsql")
             for word, token in
             sqlglot.Dialect.get_or_raise(dialect).tokenizer_class.KEYWORDS.items()
             if token in Parser.TYPE_TOKENS}
    # `USER-DEFINED` is sqlglot's name for a type of your own, not a word of SQL.
    return sorted(words.union(EXTENSION) - {"user-defined"})


@pytest.mark.parametrize("dialect", DIALECTS)
def test_no_type_word_is_refused_for_its_case(dialect):
    refused = []
    for word in _type_words():
        for shape in ("argument", "returns", "table", "array"):
            sql = SHAPES[shape].format(word.title())
            refused += [w for w in format_result(sql, dialect=dialect).warnings
                        if "token changed" in w or "sqlalign bug" in w]
    assert not refused


@pytest.mark.parametrize("dialect, sql, expected", [
    ("postgres", "create function f(geometry int) returns int", "f(geometry INT)"),
    ("redshift", "create function f(geometry int) returns int", "f(geometry INT)"),
    ("postgres", "create function f(vector vector) returns int", "f(vector vector)"),
    ("redshift", "create function f(vector vector) returns int", "f(vector VECTOR)"),
    ("postgres", "create function f(Geometry int) returns int", "f(Geometry INT)"),
    ("postgres", "create function f(a my_type) returns My_Type", "f(a my_type)\nRETURNS My_Type"),
    ("postgres", "create function f(a app.geometry) returns app.Vector",
     "f(a app.geometry)\nRETURNS app.Vector"),
    ("postgres", 'create function f("Geometry" int) returns int', 'f("Geometry" INT)'),
])
def test_a_name_keeps_its_case(dialect, sql, expected):
    assert expected in _laid_out(sql + BODY, dialect, Style(type_case="upper"))


@pytest.mark.parametrize("dialect", DIALECTS)
def test_a_quoted_type_keeps_its_case(dialect):
    sql = 'create function f(a "Geometry") returns "vector"' + BODY
    out = _laid_out(sql, dialect, Style(type_case="upper"))
    assert 'f(a "Geometry")\nRETURNS "vector"' in out


@pytest.mark.parametrize("dialect", DIALECTS)
def test_two_spellings_of_one_type_in_a_header_are_each_kept(dialect):
    sql = "create function f(a int, b integer) returns int4" + BODY
    out = _laid_out(sql, dialect, Style())
    assert "f(a INT, b INTEGER)\nRETURNS INT4" in out
