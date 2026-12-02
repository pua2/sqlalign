"""Two multi-line statements get their blank line even when the first ends
with a same-line comment (#180)."""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import Style


@pytest.mark.parametrize(("dialect", "comment"), [("postgres", "-- fix"),
                                                  ("snowflake", "// fix")])
def test_blank_line_after_a_trailing_comment(dialect, comment):
    """(A `/* */` after the `;` is split off as the next statement's header,
    not as this one's trailer, so it is not this case.)"""
    r = format_sql(f"update e set a = 1 where id = 1; {comment}\ndelete from e where b < 2;\n",
                   dialect)
    assert f"WHERE id = 1; {comment}\n\nDELETE FROM e\n" in r.text


def test_single_line_statements_stay_adjacent():
    assert format_sql("select 1; -- a\nselect 2;\n", "postgres").text == \
        "SELECT 1; -- a\nSELECT 2;\n"


def test_an_explicit_count_applies_after_a_trailing_comment():
    out = format_sql("select 1; -- a\nselect 2;\n", "postgres",
                     Style(blank_lines_between_statements=1)).text
    assert out == "SELECT 1; -- a\n\nSELECT 2;\n"


def test_a_statement_outside_the_lines_range_keeps_its_bytes():
    """It is emitted as trivia: its trailing newline is not a gap to rewrite."""
    src = "update e set a = 1\nwhere id = 1;\nselect a; -- c\nupdate f set b = 2\nwhere id = 2;\n"
    out = format_sql(src, "postgres", lines=((1, 2), (4, 5))).text
    assert "\nselect a; -- c\nUPDATE f\n" in out
