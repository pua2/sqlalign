"""A condition's row counts what follows it: a trailing AND/OR, comments, the `;`."""
import time

import pytest

from sqlalign import formatter
from sqlalign.config import Width
from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, preset_style

SUBQUERY = "select id from a.statuses where name in ('accepted', 'rejected', 'cancelled')"
LIST = "a.status in ('accepted', 'deleted', 'cancelled')"


def _format(sql, preset="house", width=70, dialect="postgres", **knobs):
    style = preset_style(preset, width=Width(width), **knobs)
    result = format_sql(sql, dialect, style)
    assert not result.warnings and not result.declines
    assert format_sql(result.text, dialect, style).text == result.text
    return result.text


def _widest(text):
    return max(len(row) for row in text.split("\n"))


def test_a_trailing_and_after_a_hung_subquery_drops_the_body():
    sql = f"select a from t where a.amount > ({SUBQUERY}) and a.k = t.k;\n"
    assert _format(sql, boolean_operator_position="trailing") == (
        "SELECT a\n"
        "FROM t\n"
        "WHERE a.amount > (\n"
        "          SELECT id\n"
        "          FROM a.statuses\n"
        "          WHERE name IN ('accepted', 'rejected', 'cancelled')\n"
        "      ) AND\n"
        "      a.k = t.k;\n")


def test_comments_after_the_closing_bracket_are_counted():
    sql = f"select a from t where a.status_id not in ({SUBQUERY}) /* x */ /* y */ ;\n"
    assert _format(sql, width=80) == (
        "SELECT a\n"
        "FROM t\n"
        "WHERE a.status_id NOT IN (\n"
        "          SELECT id\n"
        "          FROM a.statuses\n"
        "          WHERE name IN ('accepted', 'rejected', 'cancelled')\n"
        "      ) /* x */ /* y */;\n")


def test_a_comment_after_a_one_row_list_leaves_it_on_its_row():
    out = _format(f"select a from t where {LIST} /* a long remark here */;\n", width=60)
    assert out == f"SELECT a\nFROM t\nWHERE {LIST} /* a long remark here */;\n".replace(
        "a.status in", "a.status IN")


CLAUSES = {
    "where": "select a from t where {c} and a.k = 1;\n",
    "where_last": "select a from t where a.k = 1 and {c};\n",
    "having": "select a from t group by a having {c} and a > 1;\n",
    "qualify": "select a from t qualify {c} and a > 1;\n",
    "merge": "merge into t using s on {c} and t.k = s.k when matched then delete;\n",
    "group": "select a from t where a.k = 1 and (b = 2 or {c}) /* c */;\n",
    "delete": "delete from t where a.k = 1 and {c};\n",
}
CONDITIONS = [
    f"a.amount > ({SUBQUERY})",
    f"a.k in ({SUBQUERY})",
    f"a.k not in ({SUBQUERY})",
    f"exists ({SUBQUERY})",
    f"not exists ({SUBQUERY})",
]


@pytest.mark.parametrize("case", ["upper", "lower"])
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("clause", sorted(CLAUSES))
@pytest.mark.parametrize("condition", CONDITIONS)
def test_every_row_fits_once_the_tail_is_counted(condition, clause, preset, case):
    dialect = "snowflake" if clause == "qualify" else "postgres"
    out = _format(CLAUSES[clause].format(c=condition), preset, 90, dialect, keyword_case=case,
                  boolean_operator_position="trailing")
    assert _widest(out) <= 95          # the width and the grace of an indented row


def test_a_subquery_in_a_case_when_counts_the_trailing_and():
    sql = f"select case when a.k in ({SUBQUERY}) and a.b = 1 then 1 end as x from t;\n"
    out = _format(sql, width=66, boolean_operator_position="trailing")
    assert "WHEN a.k IN (\n" in out and "\n                 ) AND\n" in out


def test_the_terminator_is_counted():
    sql = f"select a from t where a.k = 1 and a.amount > ({SUBQUERY});\n"
    row = "                  WHERE name IN ('accepted', 'rejected', 'cancelled'));"
    assert row in _format(sql, width=len(row))
    assert _widest(_format(sql, width=len(row) - 1)) < len(row)


@pytest.mark.parametrize("width", range(40, 121, 8))
def test_the_terminator_alone_never_passes_the_width(width):
    pad = "x" * (width - len("      AND id IN (SELECT id FROM s WHERE n = '')") - 2)
    for extra in range(4):
        sql = (f"select a from t where a.k = 1 and a.amount > (select id from a.statuses "
               f"where name = '{pad}{'y' * extra}');\n")
        rows = _format(sql, width=width).split("\n")
        hung = [row for row in rows if row.endswith("(SELECT id")]
        assert not hung or len(rows[-2]) <= width


def test_a_note_after_the_semicolon_is_counted():
    sql = f"select a from t where a.amount > ({SUBQUERY}); -- about the statuses\n"
    out = _format(sql, width=80)
    assert _widest(out) <= 80 and out.endswith("\n      ); -- about the statuses\n")


def test_block_layout_counts_the_tail_too():
    sql = f"select a from t where a.status_id not in ({SUBQUERY}) /* x */ /* y */ ;\n"
    out = _format(sql, width=80, layout_style="block")
    assert "NOT IN (\n" in out and _widest(out) <= 80


def test_only_the_last_condition_of_a_group_is_opened():
    sql = (f"select a from t where a.k = 1 and (a.i in ({SUBQUERY}) or a.j in ({SUBQUERY}) "
           f"or a.m in ({SUBQUERY})) "
           "/* x */ /* y */;\n")
    out = _format(sql, width=85)
    assert "a.j IN (SELECT id\n" in out and "a.m IN (\n" in out


def test_a_statement_that_fits_keeps_its_padding_given_up():
    # Alignment padding past the width is not printed, so it opens nothing.
    sql = ("select a from t where t.k in (select id from s where a.some_long_column_name_here "
           "not in ('p') and t.k in ('p', 'xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx'));\n")
    assert _widest(_format(sql, width=100)) == 72
    # A row too wide elsewhere has the tails counted; this condition still prints in 72.
    wide = sql.replace(");\n", f") and a.z = '{'z' * 100}';\n")
    out = _format(wide, width=100, boolean_operator_position="trailing")
    assert "\nWHERE t.k IN (SELECT id\n" in out


@pytest.mark.parametrize("width", [61, 65, 69, 70])
def test_the_ticket_statements_fit_at_every_width_their_opened_layout_does(width):
    first = f"select a from t where a.amount > ({SUBQUERY}) and a.k = t.k;\n"
    third = f"select a from t where a.status_id not in ({SUBQUERY}) /* x */ /* y */ ;\n"
    assert _widest(_format(first, width=width, boolean_operator_position="trailing")) <= width
    assert _widest(_format(third, width=width)) <= width


@pytest.mark.parametrize("head", [
    "with c as (select 1 as z) ",
    "with c as (select 1 as z), d as (select 2 as y) ",
])
def test_the_terminator_is_counted_after_a_cte(head):
    sql = (head + "select a from t where a.k = 1 and a.amount > (select id from s where name = '"
           + "n" * 66 + "');\n")
    assert "AND a.amount > (\n" in _format(sql, width=100)


@pytest.mark.parametrize("condition", ["a.status in (1, 2)", "x = (select 1)", "x in (select 1)"])
def test_a_comment_alone_keeps_a_condition_on_its_row(condition):
    out = _format(f"select a from t where {condition} /* {'r' * 80} */;\n", width=100)
    assert f"WHERE {condition}".lower() in out.lower()


def test_a_leading_comment_is_part_of_the_row():
    lead = f"/* {'l' * 60} */"
    out = _format(f"select a from t where {lead} {LIST}; -- x\n", width=100)
    assert f"WHERE {lead} a.status IN (\n" in out


def test_an_expanded_layout_that_fits_is_left():
    # The expanded layout breaks a row after it is measured: what prints fits.
    sql = ("select a from t where a.k = 1 and a.amount > (select id from s where k in "
           "('accepted', 'deleted'));\n")
    out = _format(sql, width=60, in_list_layout="expanded")
    assert "a.amount > (SELECT id FROM s WHERE k IN (\n" in out


def test_nested_conditions_are_not_tried_again_at_every_depth():
    condition = "b = 1"
    for _ in range(12):
        condition = f"exists (select 1 from s where {condition} and b = '{'p' * 60}')"
    start = time.monotonic()
    _format(f"select a from t where {condition};\n", width=100,
            boolean_operator_position="trailing")
    assert time.monotonic() - start < 20          # a minute and more when tried again


NOTE = "-- only the active and pending ones, since all of the others were archived by the ops"


@pytest.mark.parametrize("condition", ["a.status in (1, 2)", "x = (select 1)"])
@pytest.mark.parametrize("width", [70, 100])
def test_a_note_alone_keeps_a_condition_on_its_row(condition, width):
    out = _format(f"select a from t where {condition}; {NOTE}\n", width=width)
    assert f"WHERE {condition}; {NOTE}\n".lower() in out.lower()


def test_a_cte_of_each_nested_condition_is_not_tried_again_at_every_depth():
    condition = "b = 1"
    for _ in range(12):
        condition = (f"exists (with c as (select 1 as q) select 1 from c where {condition} "
                     f"and b = '{'p' * 70}')")
    start = time.monotonic()
    _format(f"select a from t where {condition};\n", width=100,
            boolean_operator_position="trailing")
    assert time.monotonic() - start < 30          # minutes when every copy is tried again


@pytest.mark.parametrize("condition", [
    "a.status_name in ('accepted_value', 'rejected_value', 'cancelled_value')",
    "a.x = (select id from s where name in ('accepted_value', 'rejected_value'))",
    "a.x in (select id from s where name in ('accepted_value', 'rejected_value'))",
])
@pytest.mark.parametrize("width", [60, 80])
def test_an_expanded_in_list_is_measured_as_it_prints(condition, width):
    # A wide row elsewhere has the tails counted; the list is broken after that.
    sql = f"select a from t where {condition};\n"
    alone = _format(sql, width=width, in_list_layout="expanded")
    wide = _format(sql.replace("select a ", f"select '{'z' * 90}' as s "), width=width,
                   in_list_layout="expanded")
    assert alone.partition("FROM t")[2] == wide.partition("FROM t")[2]


@pytest.mark.parametrize("sql, counted", [
    ("select '{}' as s from t where a = 1 and b between 2 and 3;\n", False),
    ("select a from t where b = '{}';\n", False),
    ("select '{}' as s from t where a in (1, 2);\n", True),
    ("select '{}' as s from t where exists (select 1 from u);\n", True),
])
def test_tails_are_counted_only_where_a_condition_could_open(monkeypatch, sql, counted):
    calls = []
    real = formatter.counting_tails
    monkeypatch.setattr(formatter, "counting_tails", lambda: calls.append(1) or real())
    _format(sql.format("z" * 90))
    assert bool(calls) is counted
