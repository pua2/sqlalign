"""A subquery with a comment in it, inside a condition, is kept on the rows it was
written on and wrapped as text. A wrap can put an operator or a comma at the head of a
row (`OR x`, `BETWEEN x AND y`); the next run reads the row back whole, so it saw more
than the first run had measured and wrapped it one step further (#413)."""
import pytest

from sqlalign import formatter, tsqlbody
from sqlalign.config import Width
from sqlalign.formatter import format_sql
from sqlalign.layout import Unsupported
from sqlalign.style import PRESETS, preset_style

BETWEEN = ("delete from t9 where k in (select a  -- c\nfrom warehouse.t where "
           "t.customer_status_code between coalesce('a, b and c', 20886) and 'x');\n")
OR = ("select x from t9 where k in (select a -- c\nfrom t where t.k = 8 or "
      "(8990 * t.customer_code) like t.k group by t.gamma_code order by "
      "t.customer_status_code_long desc, t.a desc);\n")

BETWEEN_30 = """\
DELETE FROM t9
WHERE k IN (SELECT a  -- c
      FROM warehouse.t WHERE t.customer_status_code
      BETWEEN COALESCE('a, b and c'
                     , 20886) AND 'x');
"""
OR_100 = """\
SELECT
  x
FROM t9
WHERE k IN (SELECT a -- c
      FROM t WHERE t.k = 8
      OR (8990 * t.customer_code)
      LIKE t.k GROUP BY t.gamma_code ORDER BY t.customer_status_code_long DESC,
""" + " " * 74 + "t.a DESC);\n"
# The `AND` of this BETWEEN heads a row, and the next run leaves it there: not moved.
LONG_BOUNDS = ("select x from t9 where k in (select a -- c\nfrom t where t.a_long_column_name "
               "between 'aaaaaaaaaaaaaaaaaaaaaaaaaaa' and concat(t.bbbbbbbbbbbbbbbbbbbbbbbbb, "
               "'x, y or z', t.c) );\n")
# A kept text whose first row is wrapped: the rows that makes are kept text too.
FIRST_ROW = ("select t.k = 8 or (8990 * t.customer_code) like t.kkkkkkkkkkkkkkkkkkkkkkkkkkkk\n"
             " -- c\n || t.tail as v, b from t;\n")
FIRST_ROW_30 = """\
SELECT t.k = 8
       OR (8990 * t.customer_code)
       LIKE t.kkkkkkkkkkkkkkkkkkkkkkkkkkkk
       -- c
       || t.tail AS v
     , b
FROM t;
"""
LONG_BOUNDS_30 = """\
SELECT x
FROM t9
WHERE k IN (SELECT a -- c
      FROM t WHERE t.a_long_column_name
      BETWEEN 'aaaaaaaaaaaaaaaaaaaaaaaaaaa'
              AND CONCAT(
                      t.bbbbbbbbbbbbbbbbbbbbbbbbb
                    , 'x, y or z'
                    , t.c
                  ) );
"""


# The first wrap leaves `BETWEEN (...)` behind, which the next run reads with its `BETWEEN`.
LEFT_BEHIND = ("select x from t where k in (select a -- c\nfrom t where t.customer_status_code "
               "between (t.unit_price * t.quantity_sold) and coalesce(t.maximum_total, 0));\n")
# `between_layout = "expanded"` puts the `AND` on its own row after the wrap: a row that fits
# once it has does not move.
EXPANDED = ("select x from t where k in (select a -- c\nfrom t where t.a_long_name between "
            "t.bgd - t.dhccbeffgef and t.hea_d);\n")
EXPANDED_36 = """\
SELECT x
FROM t
WHERE k IN (SELECT a -- c
      FROM t WHERE t.a_long_name
      BETWEEN t.bgd - t.dhccbeffgef
          AND t.hea_d);
"""
# A select item kept for a comment on a later row.
ITEM = ("select t.k = 8 or (8990 * t.customer_code) like t.kkkkkkkkkkkkkkkkkkkkkkkkkkkk\n"
        " -- c\n || t.tail as v, b from t;\n")


def run(sql, dialect, style, width, **settings):
    st = preset_style(style, width=Width(width), **settings)
    first = format_sql(sql, dialect, st)
    assert not first.warnings, first.warnings
    return first.text, format_sql(first.text, dialect, st).text


@pytest.mark.parametrize("sql,dialect,style,width,expected", [
    (BETWEEN, "snowflake", "compact", 30, BETWEEN_30),
    (OR, "postgres", "gitlab", 100, OR_100),
    (LONG_BOUNDS, "postgres", "house", 30, LONG_BOUNDS_30),
    (FIRST_ROW, "postgres", "house", 30, FIRST_ROW_30),
])
def test_the_first_run_is_the_fixed_point(sql, dialect, style, width, expected):
    first, second = run(sql, dialect, style, width)
    assert first == expected
    assert second == first


@pytest.mark.parametrize("style", sorted(PRESETS))
@pytest.mark.parametrize("sql,dialect", [(BETWEEN, "snowflake"), (OR, "postgres"),
                                         (LEFT_BEHIND, "postgres"), (ITEM, "postgres")],
                         ids=["between", "or", "left-behind", "item"])
def test_every_width_settles_on_the_first_run(sql, dialect, style):
    unstable = [w for w in range(30, 131)
                if len(set(run(sql, dialect, style, w))) != 1]
    assert not unstable




@pytest.mark.parametrize("settings", [
    {"between_layout": "expanded"}, {"boolean_layout": "expanded"},
    {"case_layout": "expanded"}, {"in_list_layout": "expanded"}, {"keep_line_breaks": True}],
    ids=lambda s: next(iter(s)))
@pytest.mark.parametrize("style", sorted(PRESETS))
def test_a_row_the_settings_break_after_the_wrap_is_a_fixed_point(style, settings):
    unstable = [w for w in range(30, 61) if len(set(run(EXPANDED, "postgres", style, w,
                                                        **settings))) != 1]
    assert not unstable


def test_a_row_that_fits_once_expanded_does_not_move():
    first, second = run(EXPANDED, "postgres", "house", 36, between_layout="expanded")
    assert first == second == EXPANDED_36


@pytest.mark.parametrize("keyword_case", ["lower", "preserve", "capitalize"])
def test_every_keyword_case_lays_the_statement_out(keyword_case):
    first, second = run(BETWEEN, "snowflake", "compact", 30, keyword_case=keyword_case)
    assert first.lower() == BETWEEN_30.lower()
    assert second == first


def test_a_statement_that_never_settles_keeps_its_first_layout(monkeypatch):
    """Each pass differs from the one before: the first is what is written, as before."""
    passes = []

    def grow(*args, **kwargs):
        passes.append(len(passes))
        return real(*args, **kwargs) + "\n" * len(passes)

    real = formatter._format_statement
    monkeypatch.setattr(formatter, "_format_statement", grow)
    out = format_sql(BETWEEN, "snowflake", preset_style("compact", width=Width(30)))
    assert len(passes) == 4
    assert not out.warnings
    assert out.text.endswith("'x');\n\n") and not out.text.endswith("\n\n\n")


def test_a_statement_with_no_kept_text_is_laid_out_once(monkeypatch):
    calls = []
    real = formatter._format_statement
    monkeypatch.setattr(formatter, "_format_statement",
                        lambda *a: calls.append(1) or real(*a))
    format_sql("select a, -- c\n b from t where x = 1;\n")
    assert len(calls) == 1


def test_a_statement_declined_on_the_way_keeps_its_first_layout(monkeypatch):
    passes = []

    def once(*args, **kwargs):
        passes.append(1)
        if len(passes) > 1:
            raise Unsupported("on the second pass")
        return real(*args, **kwargs) + "\n"

    real = formatter._format_statement
    monkeypatch.setattr(formatter, "_format_statement", once)
    out = format_sql(BETWEEN, "snowflake", preset_style("compact", width=Width(30)))
    assert not out.warnings
    assert out.text.endswith("'x');\n\n")


def test_the_body_rows_are_those_of_the_layout_that_is_kept():
    """A procedure's rows are noted by each pass; a layout that is not the last one keeps
    its own."""
    def declined(text):
        tsqlbody.body_rows()[:] = [("later", "later", False)]
        return formatter.Attempt(text, None, True, False)

    tsqlbody.body_rows()[:] = [("first", "first", False)]
    first = formatter.Attempt("x", "formatted", True, True)
    assert formatter._settled(first, declined) is first
    assert tsqlbody.body_rows() == [("first", "first", False)]


# A routine whose body holds kept text, under `max_blank_lines = 0`: the pass that settles it
# reads its own output, which must not mark its statements as left as written.
KEPT = ("select a from q where k in (select a -- c\n\n from t where t.b = 1);\n")
ONE_STATEMENT = ("create procedure dbo.p as\nbegin\n  with q as (select a from u) " + KEPT
                 + "end\n")
SEVERAL = ("create procedure dbo.p as\nbegin\n  set nocount on;\n\n\n"
           "  with q as (select a from u) select a from q;\n\n\n  " + KEPT + "\n\n"
           "  with r as (select b from v) select b from r;\nend\n")
KEPT_LAID = """\
  SELECT a
  FROM q
  WHERE k IN (SELECT a -- c
        FROM t WHERE t.b = 1);
"""
WITH_U = """\
  WITH q AS (
    SELECT a
    FROM u
  )
"""


@pytest.mark.parametrize("sql,body", [
    (ONE_STATEMENT, WITH_U + KEPT_LAID),
    (SEVERAL, "  SET NOCOUNT ON;\n" + WITH_U + "  SELECT a\n  FROM q;\n" + KEPT_LAID
     + "  WITH r AS (\n    SELECT b\n    FROM v\n  )\n  SELECT b\n  FROM r;\n"),
], ids=["one", "several"])
def test_a_routine_with_kept_text_loses_its_blank_rows(sql, body):
    first, second = run(sql, "tsql", "house", 100, max_blank_lines=0)
    assert first == "CREATE PROCEDURE dbo.p AS\nBEGIN\n" + body + "END\n"
    assert second == first


def test_rows_that_no_longer_line_up_keep_the_first_layout():
    """The settled layout's rows take the first layout's flags, one for one."""
    def fewer(text):
        tsqlbody.body_rows()[:] = []
        return formatter.Attempt("y", "formatted", True, True)

    tsqlbody.body_rows()[:] = [("first", "first", False)]
    first = formatter.Attempt("x", "formatted", True, True)
    assert formatter._settled(first, lambda text: fewer(text)) is first
    assert tsqlbody.body_rows() == [("first", "first", False)]


def test_a_declined_first_layout_is_not_laid_out_again():
    first = formatter.Attempt("x", None, True, False)
    assert formatter._settled(first, pytest.fail) is first


# The inputs of #473 and #474: a select item kept for a comment on a later row, a kept row that
# starts with a bracket, and a later kept row under an expand setting.
BRACKET_ROW = ("select x from t where exists (select a -- c\nfrom t where t.k in\n"
               "(t.first_name, t.second_name, t.third_name));\n")
LATER_ROW = ("select x from t where exists (select a -- c\nfrom t where t.a in (1, 2) and "
             "(t.b = 1\nor t.c = 2));\n")
BETWEEN_ROW = LATER_ROW.replace("t.a in (1, 2)", "t.a between 1 and 2")


@pytest.mark.parametrize("style", sorted(PRESETS))
@pytest.mark.parametrize("sql,settings", [
    (ITEM, {}), (BRACKET_ROW, {}), (LATER_ROW, {"in_list_layout": "expanded"}),
    (BETWEEN_ROW, {"between_layout": "expanded"}), (LATER_ROW, {"boolean_layout": "expanded"}),
], ids=["473", "474-bracket", "474-in-list", "474-between", "474-boolean"])
def test_the_other_reports_settle_on_the_first_run(sql, settings, style):
    unstable = [w for w in range(30, 131)
                if len(set(run(sql, "postgres", style, w, **settings))) != 1]
    assert not unstable


def test_the_settled_layout_keeps_its_row_text_and_the_first_flags():
    def settled(text):
        tsqlbody.body_rows()[:] = [("after", "after", True)]
        return formatter.Attempt("y", "formatted", True, True)

    tsqlbody.body_rows()[:] = [("before", "before", False)]
    first = formatter.Attempt("x", "formatted", True, True)
    assert formatter._settled(first, settled).text == "y"
    assert tsqlbody.body_rows() == [("after", "after", False)]
