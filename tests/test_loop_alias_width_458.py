"""A `{% for %}` carried whole is as wide as the text it is written back as (#458).

Its rows move with the place the layout puts its first tag, so their indentation
in the input does not reach the output, and must not reach the column the other
aliases of the list are padded to.
"""
import pytest
from conftest import format_public as _format

from sqlalign.style import PRESETS, preset_style

LOOP = ("select a, 'abcdabcd' as z, {% for x in y %}\n"
        "                      b_{{ x }},\n"
        "                      {% endfor %} c from t9;\n")
SHAPES = {
    "the ticket": LOOP,
    "rows deeper than the tag": ("select a, 'abcdabcd' as z, {% for x in y %}\n"
                                 + " " * 60 + "b_{{ x }},\n"
                                 + " " * 40 + "{% endfor %} c from t9;\n"),
    "two loops": ("select 'abcdabcd' as z, {% for x in y %}\n" + " " * 30 + "b_{{ x }},\n"
                  + " " * 30 + "{% endfor %} c, {% for x in w %}\n" + " " * 30
                  + "d_{{ x }},\n" + " " * 30 + "{% endfor %} e from t9;\n"),
    "nested query": ("select * from (select 'abcdabcd' as z, {% for x in y %}\n" + " " * 30
                     + "b_{{ x }},\n" + " " * 30 + "{% endfor %} c from t9) as s;\n"),
    # The shorter loop fits where the longer one was broken, so its column moves again.
    "the column moves with the width": (
        "insert into t (a, b) values (1, {% for x in yyyyyyyyyyyy %}\n" + " " * 30
        + "b_{{ x }}z,\n" + " " * 30 + "{% endfor %} c);\n"),
}


@pytest.mark.parametrize("dialect", ["postgres", "snowflake", "databricks", "redshift"])
@pytest.mark.parametrize("keyword_case", ["upper", "lower", "capitalize", "preserve"])
@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_the_first_run_is_a_fixed_point(preset, keyword_case, dialect):
    style = preset_style(preset, keyword_case=keyword_case)
    for name, sql in SHAPES.items():
        once = _format(sql, style, dialect)
        assert _format(once, style, dialect) == once, name


def test_the_ticket_input():
    assert _format(LOOP, preset_style("house")) == (
        "SELECT a\n"
        "     , 'abcdabcd'" + " " * 35 + "AS z\n"
        "     , {% for x in y %}\n"
        "  b_{{ x }},\n"
        "  {% endfor %} c\n"
        "FROM t9;\n")


def test_output_does_not_depend_on_the_column_the_loop_was_written_at():
    style = preset_style("house")
    pushed = LOOP.replace("{% for", " " * 40 + "{% for").replace("\n" + " " * 22,
                                                               "\n" + " " * 62)
    assert _format(pushed, style) == _format(LOOP, style)


def test_the_rows_follow_a_column_that_moved_again():
    sql = ("insert into t (a, b) values (1, {% for x in yyyyyyyyyyyy %}\n" + " " * 30
           + "b_{{ x }}z,\n" + " " * 30 + "{% endfor %} c);\n")
    assert _format(sql, preset_style("house")) == (
        "INSERT INTO t (a, b)\n"
        "VALUES (1, {% for x in yyyyyyyyyyyy %}\n"
        "         b_{{ x }}z,\n"
        "         {% endfor %} c);\n")
