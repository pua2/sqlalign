"""A wide character before a kept item (#455).

The rows of an item kept as written for a comment in it hang from its first one at
the distance they were written at. That distance is read in the columns `align`
places text in: a wide character takes two, a Jinja block tag none.
"""
import pytest
from conftest import format_public as _format

from sqlalign.style import PRESETS, preset_style

PAD = " " * 50

SHAPES = {
    "condition": "select a from t9 where t.q = 1 and /*{t}*/ (x = 1 -- c\n" + PAD + "or y = 2);",
    "string": "select a from t9 where t.q = '{t}' and (x = 1 -- c\n" + PAD + "or y = 2);",
    "identifier": 'select a from t9 where t."{t}" = 1 and "{t}" = (x = 1 -- c\n'
                  + PAD + "or y = 2);",
    "select item": "select '{t}' as k, (select -- c\n" + PAD + "y\nfrom t) as v from t9;",
}
# CJK, fullwidth, an emoji, a combining mark, and a tab after a wide character.
TEXTS = {"cjk": "名前", "fullwidth": "ＡＢ", "emoji": "\U0001F600", "combining": "é",
         "tab after wide": "名\tx"}


@pytest.mark.parametrize("indent_style", ["spaces", "tabs"])
@pytest.mark.parametrize("keyword_case", ["upper", "lower", "capitalize", "preserve"])
@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_wide_text_before_a_kept_item_is_a_fixed_point(preset, keyword_case, indent_style):
    style = preset_style(preset, keyword_case=keyword_case, indent_style=indent_style)
    for name, text in TEXTS.items():
        for shape, sql in SHAPES.items():
            once = _format(sql.format(t=text), style)
            assert _format(once, style) == once, (name, shape)


def test_the_ticket_input():
    assert _format(SHAPES["condition"].format(t="名前"), preset_style("house")) == (
        "SELECT a\n"
        "FROM t9\n"
        "WHERE t.q = 1\n"
        "  AND /*名前*/ (x = 1 -- c\n"
        "                     OR y = 2);")


def test_a_row_is_hung_at_the_distance_the_source_shows():
    sql = "select '名前' as k, (select -- c\n" + PAD + "y\nfrom t) as v from t9;"
    assert _format(sql, preset_style("house")) == (
        "SELECT '名前' AS k\n"
        "     , (SELECT -- c\n"
        "                                     y\n"
        "       FROM t) AS v\n"
        "FROM t9;")


@pytest.mark.parametrize("indent_style", ["spaces", "tabs"])
@pytest.mark.parametrize("keyword_case", ["upper", "lower", "capitalize", "preserve"])
@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_a_block_tag_before_a_kept_item_takes_no_column(preset, keyword_case, indent_style):
    style = preset_style(preset, keyword_case=keyword_case, indent_style=indent_style)
    sql = ("select a from t9 where t.q = 1 and {% if x %} (x = 1 -- c\n" + PAD
           + "or y = 2) {% endif %};")
    once = _format(sql, style)
    assert _format(once, style) == once
