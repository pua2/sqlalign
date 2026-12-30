"""#500 (1.8): under the default upper case the type of an argument with no name stayed as
written, beside upper-cased ones (`F(int, x INT)`)."""
import pytest
from test_internal_errors_396 import words

from sqlalign import tokenguard
from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, preset_style

DIALECTS = ["postgres", "redshift"]
BODY = " returns int as $$ select 1 $$ language sql;"


def run(sql: str, dialect: str = "postgres", name: str = "house", **settings) -> str:
    style = preset_style(name, **settings)
    result = format_sql(sql, dialect, style)
    assert not result.declines, result.warnings
    assert format_sql(result.text, dialect, style).text == result.text, "not idempotent"
    assert words(result.text) == words(sql), "a word was added, dropped or moved"
    return " ".join(result.text.split())


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("sql, expected", [
    ("create function F(int, x int)" + BODY, "F(INT, x INT)"),
    ("create function F(date date, text, mytype, \"Text\", MyType, Date)" + BODY,
     "F(date DATE, TEXT, mytype, \"Text\", MyType, DATE)"),
    ("create function F(IN int, OUT text, VARIADIC int[])" + BODY,
     "F(IN INT, OUT TEXT, VARIADIC INT[])"),
    ("create procedure p(int) language sql as $$ select 1 $$;", "p(INT)"),
    ("comment on function F(int) is 'a';", "F(INT)"),
    ("comment on function F(IN int, OUT text) is 'a';", "F(IN INT, OUT TEXT)"),
    ("drop function F(int, date);", "(INT, DATE)"),
    ("drop function app.F(double precision, timestamp with time zone, numeric(10,2));",
     "(DOUBLE PRECISION, TIMESTAMP WITH TIME ZONE, NUMERIC(10, 2))"),
    ("drop procedure F(int);", "(INT)"),
    ("grant execute on function F(int, text) to u;", "F(INT, TEXT)"),
    ("revoke execute on function F(int) from u;", "F(INT)"),
])
def test_unnamed_type_is_upper_cased(sql, expected, dialect):
    assert expected in run(sql, dialect)


@pytest.mark.parametrize("name", sorted(PRESETS))
def test_every_preset(name):
    text = run("create function F(int, x int)" + BODY, name=name, keyword_case="upper")
    assert "F(INT, x INT)" in text


@pytest.mark.parametrize("type_case, expected", [
    ("keyword", "F(INT)"), ("upper", "F(INT)"), ("lower", "F(int)"),
    ("capitalize", "F(Int)"), ("preserve", "F(iNt)")])
@pytest.mark.parametrize("identifier_case", ["preserve", "lower"])
def test_type_case_decides(type_case, expected, identifier_case):
    text = run("create function F(iNt)" + BODY, type_case=type_case,
               identifier_case=identifier_case)
    assert expected.lower() in text.lower() and expected[1:] in text


def recased(monkeypatch, sql: str, word: str):
    """`sql` formatted by a pass that swaps the case of the first `word` it wrote."""
    real = tokenguard.retarget

    def faulty(*args):
        out = real(*args)
        at = out.find(word)
        if at < 0:                  # a statement of the body
            return out
        return out[:at] + word.swapcase() + out[at + len(word):]

    monkeypatch.setattr(tokenguard, "retarget", faulty)
    return format_sql(sql, "postgres", preset_style("house"))


@pytest.mark.parametrize("sql, name", [
    ("create function F(MyType, x int)" + BODY, "MyType"),
    ("create function F(date date)" + BODY, "date"),
    ("drop function F(app.kind, int);", "kind"),
])
def test_the_guard_refuses_a_recased_name(sql, name, monkeypatch):
    result = recased(monkeypatch, sql, name)
    assert result.declines and result.text.strip() == sql


@pytest.mark.parametrize("sql, type_word", [
    ("create function F(int, x int)" + BODY, "INT"),
    ("drop function F(app.kind, text);", "TEXT"),
])
def test_the_guard_accepts_a_recased_type(sql, type_word, monkeypatch):
    assert not recased(monkeypatch, sql, type_word).declines
