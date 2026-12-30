"""A `;` inside a trailing comment is text, not the statement's terminator."""

import pytest

from sqlalign.formatter import format_sql


@pytest.mark.parametrize("dialect", ["tsql", "postgres"])
@pytest.mark.parametrize(("sql", "expected"), [
    ("select a from t\n--where b = 1;\n", "SELECT a\nFROM t\n--where b = 1;\n"),
    ("select a from t -- note;\n", "SELECT a\nFROM t -- note;\n"),
    ("select a from t /* note; */\n", "SELECT a\nFROM t /* note; */\n"),
    ("select a from t; -- note;\n", "SELECT a\nFROM t; -- note;\n"),
    ("select a from t /* x; */;\n", "SELECT a\nFROM t /* x; */;\n"),
])
def test_a_comment_ending_in_a_semicolon_adds_no_terminator(sql, expected, dialect):
    result = format_sql(sql, dialect)
    assert result.text == expected
    assert not result.declines, result.warnings
    assert format_sql(result.text, dialect).text == result.text
