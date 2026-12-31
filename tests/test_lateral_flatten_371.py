"""Snowflake's `LATERAL FLATTEN` lays out with its alias as written (#371).

sqlglot gives a FLATTEN the alias columns `(SEQ, KEY, ...)`, or the name `_flattened`, which
the author never wrote; printed back they made the statement decline.
"""
import pytest
import sqlglot

from sqlalign import tokenguard
from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, preset_style

_CASES = ("upper", "lower", "capitalize", "preserve")

# (statement, what follows the FLATTEN call, as written)
_SHAPES = (
    ("select f.value from t, lateral flatten(input => t.items) f;", " f;"),
    ("select f.value from t, lateral flatten(input => t.items) as F;", " as F;"),
    ("select f.value from t, lateral flatten(input => t.items) \"f\";", " \"f\";"),
    ("select f.value from t, lateral flatten(t.items) f;", " f;"),
    ("select value from t, lateral flatten(input => t.items);", ");"),
    ("select _flattened.value from t, lateral flatten(input => t.items) _flattened;",
     " _flattened;"),
    ("select f.value from t, lateral flatten(input => t.items) f(seq, Key, path, \"Index\","
     " value, this);", " f(seq, Key, path, \"Index\", value, this);"),
    ("select f.value from t, lateral flatten(input => t.items, outer => true, path => 'a.b') f;",
     " f;"),
    ("select f.value from t join lateral flatten(input => t.items) f on true;", "items) f"),
    ("select g.value from t, lateral flatten(input => t.items) f, lateral flatten(input => "
     "f.value, recursive => true, mode => 'object') g;", " g;"),
    ("with c as (select f.value from t, lateral flatten(input => t.items) f) select * from c;",
     " f"),
    ("create view v as select f.value from t, lateral flatten(input => t.items) f;", " f;"),
)


def _words(sql: str) -> list[str]:
    return [token.text.casefold() for token in sqlglot.tokenize(sql, read="snowflake")]


@pytest.mark.parametrize("case", _CASES)
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("sql,tail", _SHAPES)
def test_it_lays_out_and_adds_no_word(sql, tail, preset, case):
    style = preset_style(preset, keyword_case=case)
    result = format_sql(sql, "snowflake", style)
    assert result.declines == ()
    assert result.text != sql
    assert _words(result.text) == _words(sql)
    assert tail.casefold() in result.text.casefold()
    assert format_sql(result.text, "snowflake", style).text == result.text


@pytest.mark.parametrize("case,keyword", [("upper", "LATERAL FLATTEN"),
                                          ("lower", "lateral flatten")])
def test_the_alias_and_the_arguments_are_as_written(case, keyword):
    sql = "select F.Value from t, lateral flatten(Input => t.Items) F;\n"
    out = format_sql(sql, "snowflake", preset_style("house", keyword_case=case)).text
    assert f"{keyword}(Input => t.Items) F;" in out


@pytest.mark.parametrize("case", ("upper", "lower"))
@pytest.mark.parametrize("written,out", [
    ("f", "F"),                       # the alias in another case
    ("f", "f(SEQ, KEY, PATH, INDEX, VALUE, THIS)"),       # sqlglot's columns
    ("", "_flattened"),               # sqlglot's name
    ("f", "AS f"),
    ("as f", "f"),
])
def test_the_guard_alone_refuses_what_sqlglot_makes_up(written, out, case):
    sql = f"select f.value from t, lateral flatten(input => t.items) {written};\n"
    printed = sql.replace(f") {written};", f") {out};")
    style = preset_style("house", keyword_case=case)
    assert tokenguard.first_change(sql, printed, "snowflake", style,
                                   sqlglot.parse(sql, read="snowflake")) is not None
