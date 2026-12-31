"""A table named like a built-in function before an old-style hint keeps its name (#383).

T-SQL reads `FROM a, Log (NOLOCK)` as a call to `LOG`, and the generator printed the node's own
name, so the author's `Log` came back `LOG` (`log` in dbt) with no decline. In the first table's
place the token guard caught it and declined the statement; after a comma it did not, because
the guard judged "a call in a table position" by the token before it (`FROM`, `JOIN`) alone.
On sqlglot 30.40 a single hint after a name that is not a built-in (`Foo (NOLOCK)`) is read as a
hint and declined, as on main; the shapes below avoid that one.
The parse now reads a call to a built-in that returns no rows, where a table stands, as the
author's name; the guard looks the call up in the parse.
"""
from dataclasses import replace

import pytest
import sqlglot

from sqlalign import tokenguard
from sqlalign.casing import parse_dialect
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, PRESETS, preset_style

NAMES = ["Log", "Count", "Abs", "Coalesce", "Max", "Foo"]
HINTS = ["NOLOCK", "READUNCOMMITTED", "NOLOCK, READUNCOMMITTED", "READPAST"]
CASES = ("upper", "lower", "capitalize", "preserve")


def fmt(sql, preset="house", keyword_case="upper", dialect="tsql"):
    return format_sql(sql, dialect, replace(preset_style(preset), keyword_case=keyword_case))


def guard(before, after, dialect="tsql"):
    return tokenguard.first_change(before, after, dialect, HOUSE,
                                   sqlglot.parse(before, read=parse_dialect(dialect)))


def test_the_ticket_repro_keeps_the_name():
    out = fmt("SELECT * FROM a, Log (NOLOCK);\n")
    assert out.text == "SELECT *\nFROM a\n   , Log(NOLOCK);\n"
    assert not out.declines


def test_dbt_keeps_the_name_too():
    out = fmt("SELECT * FROM a, Log (NOLOCK);\n", "dbt", "lower")
    assert out.text == "select\n    *\nfrom a,\n     Log(NOLOCK);\n"


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("shape", [
    "SELECT * FROM {n} ({h});", "SELECT * FROM a, {n} ({h});",
    "SELECT * FROM a JOIN {n} ({h}) x ON x.k = a.k;", "SELECT * FROM a, {n} ({h}) AS x;"])
def test_every_shape_keeps_the_name_and_is_a_fixed_point(preset, keyword_case, name, shape):
    hint = "NOLOCK, READUNCOMMITTED" if name in ("Log", "Foo") else "NOLOCK"
    out = fmt(shape.format(n=name, h=hint), preset, keyword_case)
    assert not out.declines, out.declines
    assert f"{name}({hint})" in out.text
    assert fmt(out.text, preset, keyword_case).text == out.text


@pytest.mark.parametrize("hint", HINTS)
def test_other_hints_and_a_qualified_name(hint):
    for sql in (f"SELECT * FROM a, dbo.Log ({hint}) l;", f"SELECT * FROM Log ({hint}) l, b;"):
        out = fmt(sql)
        assert not out.declines
        assert f"Log({hint})" in out.text


def test_a_call_to_a_table_function_is_still_cased():
    out = fmt("SELECT * FROM a, string_split (x, ',') s;\n")
    assert "STRING_SPLIT(x, ',')" in out.text


def test_a_table_function_keeps_its_own_clause():
    out = fmt("SELECT * FROM OPENJSON(@j) WITH (a int '$.a') AS j;\n")
    assert out.text == "SELECT *\nFROM OPENJSON(@j) WITH (a INT '$.a') AS j;\n"
    assert not out.declines


def test_a_scalar_call_outside_a_table_is_still_cased():
    out = fmt("SELECT log (x), count (y) FROM a, b;\n")
    assert out.text.startswith("SELECT LOG(x)\n     , COUNT(y)")


@pytest.mark.parametrize(("dialect", "sql", "text"), [
    ("postgres", "SELECT * FROM a, Foo (NOLOCK);", "SELECT *\nFROM a\n   , Foo(NOLOCK);\n"),
    ("redshift", "SELECT * FROM a, Foo (NOLOCK);", "SELECT *\nFROM a\n   , Foo(NOLOCK);\n"),
    ("postgres", "SELECT * FROM generate_series(1, 3) g;",
     "SELECT *\nFROM GENERATE_SERIES(1, 3) g;\n")])
def test_other_dialects_are_unchanged(dialect, sql, text):
    assert fmt(sql + "\n", dialect=dialect).text == text


@pytest.mark.parametrize("name", ["Log", "Count", "Abs"])
def test_the_guard_reports_a_recased_name_after_a_comma(name):
    before = f"SELECT * FROM a, {name} (NOLOCK);"
    after = f"SELECT * FROM a, {name.upper()}(NOLOCK);"
    assert guard(before, after) == f"token changed: {name!r} -> {name.upper()!r}"


def test_the_guard_still_allows_a_call_inside_an_argument_list():
    assert guard("SELECT f(a, Log(x)) FROM t;", "SELECT f(a, LOG(x)) FROM t;") is None


# ---- APPLY, which sqlglot reads without the table-part parser ------------------------------

APPLY = [
    ("SELECT * FROM a CROSS APPLY Log (NOLOCK) f;", "CROSS APPLY Log(NOLOCK) f"),
    ("SELECT * FROM a OUTER APPLY Count (NOLOCK) c;", "OUTER APPLY Count(NOLOCK) c"),
    ("SELECT * FROM a CROSS APPLY Log(a.id) f;", "CROSS APPLY Log(a.id) f"),
    ("SELECT * FROM a CROSS APPLY dbo.Log(a.id) f;", "CROSS APPLY dbo.Log(a.id) f"),
    ("UPDATE t SET a = 1 FROM t CROSS APPLY Log(t.id) f;", "CROSS APPLY Log(t.id) f"),
    ("CREATE PROCEDURE p AS BEGIN SELECT * FROM a CROSS APPLY Log(a.id) f; END;",
     "CROSS APPLY Log(a.id) f")]


@pytest.mark.parametrize(("preset", "keyword_case"),
                         [("house", "upper"), ("dbt", "lower"), ("river", "capitalize")])
@pytest.mark.parametrize(("sql", "row"), APPLY)
def test_an_applied_name_is_kept(sql, row, preset, keyword_case):
    out = fmt(sql + "\n", preset, keyword_case)
    assert not out.declines, out.declines
    assert row.lower() in out.text.lower()
    assert row.split("APPLY ")[1] in out.text
    assert fmt(out.text, preset, keyword_case).text == out.text


@pytest.mark.parametrize(("sql", "name"), [
    ("SELECT * FROM a CROSS APPLY Log (NOLOCK) f;", "Log"),
    ("SELECT * FROM a OUTER APPLY Count (NOLOCK) c;", "Count"),
    ("SELECT * FROM a CROSS APPLY Log(a.id) f;", "Log")])
def test_the_guard_reports_a_recased_applied_name(sql, name):
    after = sql.replace(name, name.upper())
    assert guard(sql, after) == f"token changed: {name!r} -> {name.upper()!r}"


def test_a_table_function_after_apply_is_still_cased():
    out = fmt("SELECT * FROM a CROSS APPLY string_split(a.x, ',') s;\n")
    assert "CROSS APPLY STRING_SPLIT(a.x, ',') s" in out.text


@pytest.mark.parametrize("tail", [
    "a, Log (NOLOCK)", "a JOIN Log (NOLOCK) ON 1 = 1", "a CROSS APPLY Log(a.id) f"])
@pytest.mark.parametrize("call", ["log", "Log"])
def test_a_call_to_the_same_name_is_still_cased_and_nothing_declines(tail, call):
    out = fmt(f"SELECT {call}(x) FROM {tail};\n")
    assert not out.declines, out.declines
    assert out.text.startswith("SELECT LOG(x)\n")
    assert "Log(" in out.text


# ---- a bracket after a name that is not a call ---------------------------------------------

@pytest.mark.parametrize(("sql", "text"), [
    ("INSERT INTO Log (a, b) VALUES (1, 2);", "INSERT INTO Log (a, b)\nVALUES (1, 2);\n"),
    ("CREATE TABLE Log (a int);", "CREATE TABLE Log (\n    a INT\n);\n"),
    ("CREATE TABLE t (a int REFERENCES Log (id));",
     "CREATE TABLE t (\n    a INT REFERENCES Log (id)\n);\n"),
    ("SELECT * FROM Log WITH (NOLOCK);", "SELECT *\nFROM Log WITH (NOLOCK);\n"),
    ("SELECT * FROM Log..t;", "SELECT *\nFROM Log..t;\n")])
def test_a_name_that_is_not_called_is_read_as_before(sql, text):
    out = fmt(sql + "\n")
    assert not out.declines, out.declines
    assert out.text == text


def test_a_declined_statement_cases_the_call_and_keeps_the_name():
    out = fmt("SELECT LOG(x) FROM a, Log (NOLOCK), [Abs](@y);\n", keyword_case="lower")
    assert out.declines
    assert out.text == "select log(x) from a, Log (NOLOCK), [Abs](@y);\n"
