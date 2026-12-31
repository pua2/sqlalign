"""A table named like a table function before an old-style hint keeps its name (#433).

`FROM a, String_Split (NOLOCK)` is read as a call, and the generator upper-cased it. No table
function takes a hint word as its arguments, so brackets holding only hints mark a table's name.
A call with real arguments stays the dialect's and is cased as before.
"""
import pytest
import sqlglot
from test_hint_named_table_383 import CASES, fmt

from sqlalign import builtins, tokenguard
from sqlalign.casing import _BARE_HINTS, parse_dialect
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, PRESETS

# `GENERATE_SERIES (NOLOCK)` is a parse error before and after.
NAMES = sorted((builtins.TABLE_FUNCTIONS & builtins.TSQL) - {"GENERATE_SERIES"})
SHAPES = ["SELECT * FROM {n} ({h});", "SELECT * FROM a, {n} ({h});",
          "SELECT * FROM a JOIN dbo.{n} ({h}) x ON x.k = a.k;",
          "SELECT * FROM a CROSS APPLY {n} ({h}) f;"]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("shape", SHAPES)
def test_every_table_function_name_keeps_its_case(name, shape):
    written = name.title()
    out = fmt(shape.format(n=written, h="NOLOCK"))
    assert not out.declines, out.declines
    assert f"{written}(NOLOCK)" in out.text
    assert fmt(out.text).text == out.text


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("name, hint", [
    ("String_Split", "NOLOCK, READPAST"), ("OpenRowset", "NOLOCK, READPAST"),
    # sqlglot's stock parser cannot read a second argument to `OPENJSON` that is no string.
    ("OpenJson", "NOLOCK")])
def test_presets_and_keyword_cases(preset, keyword_case, name, hint):
    for shape in SHAPES:
        out = fmt(shape.format(n=name, h=hint), preset, keyword_case)
        assert not out.declines, out.declines
        assert f"{name}(" in out.text
        assert fmt(out.text, preset, keyword_case).text == out.text


@pytest.mark.parametrize("hint", sorted(_BARE_HINTS))
def test_each_bare_hint(hint):
    out = fmt(f"SELECT * FROM a, String_Split ({hint.title()});")
    assert not out.declines, out.declines
    assert "String_Split(" in out.text


@pytest.mark.parametrize("call", [
    "string_split (x, ',')", "string_split (nolock, ',')", "string_split (',', nolock)",
    "openjson (j)", "string_split (x, y)", "openjson (@j)", "openjson ([nolock])",
    "openjson (n.nolock)", "openjson (nolock + 1)"])
def test_a_call_with_arguments_is_still_cased(call):
    out = fmt(f"SELECT * FROM a CROSS APPLY {call} s;")
    assert not out.declines, out.declines
    assert call.split()[0].upper() + "(" in out.text


@pytest.mark.parametrize("sql", [
    "SELECT * FROM a, String_Split (NOLOCK);", "SELECT * FROM String_Split (NOLOCK);",
    "SELECT * FROM a CROSS APPLY OpenJson (NOLOCK) f;"])
def test_the_guard_reports_a_recased_name(sql):
    recased = sql.replace("String_Split", "STRING_SPLIT").replace("OpenJson", "OPENJSON")
    assert tokenguard.first_change(sql, recased, "tsql", HOUSE,
                                   sqlglot.parse(sql, read=parse_dialect("tsql"))) is not None


def test_a_call_elsewhere_in_the_statement_is_still_cased():
    out = fmt("SELECT * FROM String_Split (NOLOCK) CROSS APPLY string_split (x, ',') s;")
    assert not out.declines, out.declines
    assert "String_Split(NOLOCK)" in out.text and "STRING_SPLIT(x, ',')" in out.text


def test_another_dialect_is_unchanged():
    out = format_sql("SELECT * FROM a, unnest (nolock);\n", "postgres", HOUSE)
    assert "UNNEST(nolock)" in out.text
