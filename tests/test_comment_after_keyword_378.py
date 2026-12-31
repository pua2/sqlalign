"""A comment after a clause keyword may go down to the first item's row or back up, and no
further."""
import pytest

from sqlalign.formatter import comments_equal, format_sql
from sqlalign.style import PRESETS, preset_style

CASES = ["upper", "lower"]


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("sql", [
    "select /* x */ a, b from t;\n",
    "select distinct /* x */ a, b from t;\n",
    "select /* x */ /* y */ a from t;\n",
])
def test_comment_after_select_stays_with_the_first_item(sql, preset, case):
    style = preset_style(preset, keyword_case=case)
    first = format_sql(sql, "postgres", style)
    assert not first.warnings
    words = " ".join(first.text.split()).lower()
    assert words.startswith(" ".join(sql.split(" a")[0].split()).lower() + " a")
    assert format_sql(first.text, "postgres", style).text == first.text


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("sql", [
    "select a from t join -- c\nu on u.a = t.a;\n",
    "delete from /* c */ t;\n",
])
def test_a_comment_the_layout_cannot_keep_is_declined_by_name(sql, preset, case):
    result = format_sql(sql, "postgres", preset_style(preset, keyword_case=case))
    assert result.text == sql
    assert [d.reason for d in result.declines] == [
        "output would change a comment after a clause keyword"]


@pytest.mark.parametrize(("source", "output", "kept"), [
    ("select /* c */ a, b", "select\n/* c */ a, b", True),
    ("select distinct /* c */ a", "select distinct\n/* c */ a", True),
    ("order by /* c */ a", "order by\n/* c */ a", True),
    ("select /* c */ a, b", "/* c */ select a, b", False),       # past the keyword
    ("select /* c */ a, b", "select a /* c */, b", False),       # past an item
    ("select /* c */ a, b", "select a, /* c */ b", False),       # past a comma
    ("select /* c */ (a), b", "select (/* c */ a), b", False),   # past a bracket
    ("select /* c */ a from t", "select a from /* c */ t", False),   # another clause
    ("select /* c */ a", "select\n/* c */\na", False),           # off the item's row
    ("select count(distinct /* c */ a)", "select count(distinct\n/* c */ a)", False),
    ("select f(a, /* c */ b)", "select f(a,\n/* c */ b)", True),     # a comma: as on main
    ("select a /* c */ + b", "select a\n/* c */ + b", False),    # no keyword before it
    ("join /* c */ u", "join\n/* c */ u", False),                # a join has no item rows
    ("select a from t where -- c\na", "select a from t where\n-- c a", False),
    ("from t order by -- c\na", "from t\n-- c\norder by a", True),     # above the clause
    ("from t order by -- c\na", "from t order -- c\nby a", False),     # inside its name
    ("order by /* c */ a", "/* c */\norder by a", False),       # on the item's row
])
def test_guard_allows_only_the_row_break_after_the_keyword(source, output, kept):
    assert comments_equal(source, output, "postgres") is kept


@pytest.mark.parametrize(("source", "output", "kept"), [
    ("select\n/* c */ a, b", "select /* c */ a, b", True),       # the row break going
    ("select distinct\n/* c */ a", "select distinct /* c */ a", True),
    ("order by\n/* c */ a", "order by /* c */ a", True),
    ("/* c */ select a, b", "select /* c */ a, b", False),
    ("select a /* c */, b", "select /* c */ a, b", False),
    ("select a, /* c */ b", "select /* c */ a, b", False),
    ("select (/* c */ a), b", "select /* c */ (a), b", False),
    ("select a from /* c */ t", "select /* c */ a from t", False),
    ("select\n/* c */\na", "select /* c */ a", False),
    ("select count(distinct\n/* c */ a)", "select count(distinct /* c */ a)", False),
    ("select a\n/* c */ + b", "select a /* c */ + b", False),
    ("join\n/* c */ u", "join /* c */ u", False),
    ("select a from t where\n-- c a", "select a from t where -- c\na", False),
    ("from t\n-- c\norder by a", "from t order by -- c\na", False),
    ("from t order -- c\nby a", "from t order by -- c\na", False),
    ("/* c */\norder by a", "order by /* c */ a", False),
    ("select\n/* c */ b", "select /* c */ a", False),           # another item
])
def test_guard_on_the_way_back(source, output, kept):
    assert comments_equal(source, output, "postgres") is kept


def test_a_comment_lost_elsewhere_keeps_the_general_reason():
    result = format_sql("select a from t limit /* c */ 5;\n", "postgres")
    assert [d.reason for d in result.declines] == ["output would change a comment"]


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("clause", ["order", "group"])
def test_a_note_after_order_by_goes_above_the_clause(clause, preset, case):
    style = preset_style(preset, keyword_case=case)
    result = format_sql(f"select a from t {clause} by -- c\na;\n", "postgres", style)
    assert not result.warnings
    rows = [row.strip().lower() for row in result.text.split("\n")]
    assert rows[rows.index("-- c") + 1] == f"{clause} by a;"
    assert format_sql(result.text, "postgres", style).text == result.text
