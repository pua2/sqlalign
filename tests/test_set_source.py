"""SET renders from its own source, not from the source around it.

A top-level SET with a comment before or after it printed the comment twice
(once from the statement's source, once from the caller that keeps comments),
and the comment guard declined it in every dialect. A SET inside a T-SQL
procedure body printed the WHOLE procedure's source in its place.
"""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import SUPPORTED_DIALECTS


@pytest.mark.parametrize("dialect", sorted(SUPPORTED_DIALECTS))
@pytest.mark.parametrize("src,expected", [
    ("-- note\nset x = 1;\n", "-- note\nSET x = 1;\n"),
    ("set x = 1; -- note\n", "SET x = 1; -- note\n"),
    ("/* a */\nset x = 1;\n", "/* a */\nSET x = 1;\n"),
])
def test_a_comment_beside_a_set_is_printed_once(dialect, src, expected):
    result = format_sql(src, dialect)
    assert result.declines == ()
    assert result.text == expected
    assert format_sql(result.text, dialect).text == result.text


def test_set_to_keeps_its_spelling_at_top_level():
    assert format_sql("set search_path to public;\n").text == "SET search_path TO public;\n"


def test_a_set_in_a_tsql_procedure_body_formats():
    src = ("CREATE PROCEDURE dbo.p AS\nBEGIN\n  set nocount on;\n  set @x = 1;\n"
           "  select a from t;\nEND\n")
    result = format_sql(src, "tsql")
    assert result.declines == ()
    assert result.text.count("CREATE PROCEDURE") == 1
    assert "SET NOCOUNT ON;" in result.text and "SET @x = 1;" in result.text
    assert format_sql(result.text, "tsql").text == result.text
