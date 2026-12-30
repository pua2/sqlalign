"""A subquery with a comment in it, inside a condition, is kept on the rows it was
written on and wrapped as text. A row holding a list after a clause word
(`WHERE x IN (...) ORDER BY a, b`) was wrapped with the whole row before the first
comma as the head of the list, so the first run hung the comma rows at the column
the unbroken row would end at, and the second run, which found the row already
broken, laid it out differently (#385)."""
import re

import pytest

from sqlalign.casing import render_style
from sqlalign.config import Width
from sqlalign.formatter import format_sql
from sqlalign.ir import Line, Seg
from sqlalign.layout.wrap import wrap_overlong
from sqlalign.style import PRESETS, preset_style

IN_LIST = "('something_else', 'cancelled', 'archived', 'accepted', 'rejected')"
REPRO = (f"select x from t9 where t9.k in (select a from t -- c\n"
         f"where a0.status in {IN_LIST} order by t.a desc, t.b asc);\n")

HOUSE_57 = """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a FROM t -- c
      WHERE a0.status IN ('something_else'
                        , 'cancelled'
                        , 'archived'
                        , 'accepted'
                        , 'rejected') ORDER BY t.a DESC
                                             , t.b ASC);
"""
TRAILING_57 = """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a FROM t -- c
      WHERE a0.status IN ('something_else',
                          'cancelled',
                          'archived',
                          'accepted',
                          'rejected') ORDER BY t.a DESC,
                                               t.b ASC);
"""
EXISTS_40 = """\
SELECT x
FROM t9
WHERE EXISTS (SELECT a -- c
      FROM t WHERE a0.status IN (
          'something_else'
        , 'cancelled'
        , 'archived'
        , 'accepted'
        , 'rejected'
      ) ORDER BY t.a DESC
               , t.b ASC);
"""
GROUP_57 = """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT y FROM t8 WHERE t8.q IN (SELECT a FROM t -- c
      WHERE a0.status IN ('something_else'
                        , 'cancelled'
                        , 'archived'
                        , 'accepted'
                        , 'rejected') GROUP BY t.alpha
                                             , t.beta
                                             , t.gamma));
"""
# A statement whose rows were already within the width keeps its layout.
ORDER_MANY_57 = """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a -- c
      FROM t WHERE a0.k > 1 ORDER BY t.alpha DESC
                                   , t.beta ASC
                                   , t.gamma DESC
                                   , t.delta ASC
                                   , t.epsilon);
"""

SUBQUERY = "select a{c1} from t{c2} where a0.status in " + IN_LIST + " {tail}"
CASES = {
    "in_order": ("select x from t9 where t9.k in (" + SUBQUERY + ");",
                 "order by t.a desc, t.b asc"),
    "exists_order": ("select x from t9 where exists (" + SUBQUERY + ");",
                     "order by t.a desc, t.b asc"),
    "in_group": ("select x from t9 where t9.k in (" + SUBQUERY + ");",
                 "group by t.alpha, t.beta"),
    "nested_order": ("select x from t9 where t9.k in (select y from t8 where t8.q in ("
                     + SUBQUERY + "));", "order by t.a desc, t.b asc"),
}


def run(sql, style="house", width=57):
    st = preset_style(style, width=Width(width))
    first = format_sql(sql, "postgres", st)
    assert not first.warnings, first.warnings
    return first.text, format_sql(first.text, "postgres", st).text


def words(text):
    return re.findall(r"\w+|--|/\*|\*/", text.lower())


@pytest.mark.parametrize(("style", "expected"), [("house", HOUSE_57), ("compact", HOUSE_57),
                                                 ("trailing", TRAILING_57)])
def test_the_repro_is_laid_out_once_and_stays(style, expected):
    first, second = run(REPRO, style)
    assert first == expected
    assert second == first


@pytest.mark.parametrize("width", range(100, 112))
def test_a_head_that_fits_alone_but_not_with_its_first_value_is_wrapped_too(width):
    """The row up to `ORDER BY t.a` fits and `DESC` after it does not: the first run kept
    the head whole and hung the comma at its end, the second broke the list."""
    first, second = run(REPRO, "house", width)
    assert second == first
    assert max(map(len, first.splitlines())) <= width, first


TRAILING_30 = """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a -- c
      FROM t WHERE a0.k > 1 ORDER BY t.alpha DESC,
                                     t.beta ASC,
                                     t.gamma DESC,
                                     t.delta ASC,
                                     t.epsilon);
"""
TRAILING_AND_99 = """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a -- c
      FROM t WHERE a0.status IN ('something_else',
                                 'cancelled',
                                 'archived',
                                 'accepted',
                                 'rejected') AND
          a0.kind IN ('something_else',
                      'cancelled',
                      'archived',
                      'accepted',
                      'rejected') ORDER BY t.a DESC,
                                           t.b ASC LIMIT 10);
"""


def test_a_row_ending_in_a_trailing_comma_gets_no_blank_row():
    """A row the first run ended with `,` (`comma_position = "trailing"`) was read by the
    second as a list whose last element is empty, and wrapped with a blank row."""
    sql = ("select x from t9 where t9.k in (select a -- c\n from t where a0.k > 1 order by "
           "t.alpha desc, t.beta asc, t.gamma desc, t.delta asc, t.epsilon);\n")
    first, second = run(sql, "trailing", 30)
    assert first == TRAILING_30
    assert second == first


def test_a_row_ending_in_a_trailing_and_leaves_room_for_it():
    """The `AND` is added after the operand is wrapped, so the operand left no room for it
    and the second run, which found it on the row, broke the row (and left a blank one)."""
    sql = ("select x from t9 where t9.k in (select a -- c\n from t where a0.status in "
           f"{IN_LIST} and a0.kind in {IN_LIST} order by t.a desc, t.b asc limit 10);\n")
    first, second = run(sql, "trailing", 99)
    assert first == TRAILING_AND_99
    assert second == first


@pytest.mark.parametrize("width", [20, 30, 40, 69])
def test_trailing_booleans_are_a_fixed_point_whatever_the_row_can_break_into(width):
    sql = ("select x from t9 where t9.k in (select a -- c\n from t where a0.status_code_long = 1 "
           "and a0.kind_code_long = 2 or a0.region_code_long = 3 order by t.alpha desc, "
           "t.beta asc);\n")
    first, second = run(sql, "trailing", width)
    assert second == first
    assert "\n\n" not in first


def test_a_narrow_width_stacks_the_list_and_stays():
    sql = REPRO.replace("t9.k in (", "exists (").replace("where t9.k", "where")
    first, second = run(sql.replace("select a from t -- c\nwhere", "select a -- c\nfrom t where"),
                        width=40)
    assert first == EXISTS_40
    assert second == first


def test_a_group_by_after_a_nested_list_is_laid_out_once():
    sql = ("select x from t9 where t9.k in (select y from t8 where t8.q in "
           f"(select a from t -- c\nwhere a0.status in {IN_LIST} "
           "group by t.alpha, t.beta, t.gamma));\n")
    first, second = run(sql)
    assert first == GROUP_57
    assert second == first


def test_a_row_that_fitted_keeps_its_layout():
    sql = ("select x from t9 where t9.k in (select a -- c\n from t where a0.k > 1 order by "
           "t.alpha desc, t.beta asc, t.gamma desc, t.delta asc, t.epsilon);\n")
    first, second = run(sql)
    assert first == ORDER_MANY_57
    assert second == first


@pytest.mark.parametrize("case", sorted(CASES))
@pytest.mark.parametrize(("c1", "c2"), [("", " -- c\n"), (" -- c\n", "")])
@pytest.mark.parametrize(("style", "width"), [("house", 40), ("house", 57), ("trailing", 57),
                                              ("compact", 80)])
def test_a_nested_comment_with_a_list_is_a_fixed_point_within_the_width(
        case, c1, c2, style, width):
    template, tail = CASES[case]
    sql = template.format(c1=c1, c2=c2, tail=tail) + "\n"
    first, second = run(sql, style, width)
    assert second == first
    assert words(first) == words(sql)                    # no word or comment lost or moved
    # The keyword after the last value rides that row and a row with a comment is not wrapped, so
    # a row can pass the width; the rows of the ticket hung at column 104.
    assert max(map(len, first.splitlines())) <= 70, first



# What a review found after the first fix. The input is on the left of each pair as written, the
# layout on the right; each is a fixed point. `l`, `j`, `i` and `g` are laid out as they were
# before the fix: a head that fits stays whole, a CASE that fits is not split, a BETWEEN's `AND`
# is not a separator, and a row the author ended with `AND` under the leading positions is kept.
SQL = {
    'f1': (
        'select x from t9 where t9.k in (select a from t -- c\n'
        "where a0.status in ('something_else', 'cancelled', 'archived') "
        'order by t.alphabet_soup_code, t.b, t.c);\n'),
    'l': (
        'select x from t9 where t9.k in ( -- c\n'
        'select coalesce(a.note, a.memo) as note, coalesce(a.note_text, '
        'a.memo_text, a.other_text) as note2 from t where a.status in '
        "('active', 'closed'));\n"),
    'j': (
        'select x from t9 where t9.k in (select a.id, -- newest first\n'
        "case when a.kind = 'x' then 'credit' else 'debit' end as side, "
        'a.amount, coalesce(a.note_text, a.memo_text, a.fallback_text, '
        'a.other_text) as note\n'
        'from finance.transactions a);\n'),
    'i': (
        'select x from t9 where t9.k in (select a -- c\n'
        'from t\n'
        'where t.customer_status_code_number_two_long between '
        't.aaaaaaaaaaaaaaaaaaaaaa and\n'
        't.bbbbbbbbbbbbbbbbbbbbbbb);\n'),
    'g': (
        'select x from t9 where t9.k in (select a -- c\n'
        'from t\n'
        "where t.customer_status_code = 'something_else' and "
        "t.customer_region_code = 'cancelled_by_user' and\n"
        't.b = 1);\n'),
    'a63': (
        "select x from t9 where a0.status in ('something_else', "
        "'cancelled', 'archived') and a0.kind in ('something_else', "
        "'cancelled', 'archived') and coalesce(t.aaaaaaaa, "
        't.bbbbbbbbbbbbbbbbbbb) = 1;\n'),
    'a65': (
        "select x from t9 where a0.status in ('something_else', "
        "'cancelled', 'archived') and a0.kind in ('something_else', "
        "'cancelled', 'archived') and coalesce(t.aaaaaaaa, "
        't.bbbbbbbbbbbbbbbbbbb) = 1;\n'),
    'a49': (
        "select x from t9 where a0.status in ('something_else', "
        "'cancelled', 'archived') and a0.kind in ('something_else', "
        "'cancelled', 'archived') and coalesce(t.aaaaaaaa, "
        't.bbbbbbbbbbbbbbbbbbb) = 1;\n'),
    'k60': (
        'select x from t9 where t9.k in (select a -- c\n'
        " from t where a0.status in ('something_else', 'cancelled', "
        "'archived') and a0.kind in ('something_else', 'cancelled', "
        "'archived') and t.zone in ('something_else', 'cancelled', "
        "'archived') and t.q = 1 order by t.a, coalesce(t.bbbbbbbbb, "
        't.ccccccc));\n'),
}

EXPECTED = {
    'f1': ('trailing', 98, """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a FROM t -- c
      WHERE a0.status IN ('something_else',
                          'cancelled',
                          'archived') ORDER BY t.alphabet_soup_code,
                                               t.b,
                                               t.c);
"""),
    'l': ('house', 100, """\
SELECT x
FROM t9
WHERE t9.k IN ( -- c
      SELECT COALESCE(a.note, a.memo) AS note
           , COALESCE(a.note_text, a.memo_text, a.other_text) AS note2 FROM t WHERE a.status IN (
                 'active'
               , 'closed'
             ));
"""),
    'j': ('house', 100, """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a.id, -- newest first
      CASE WHEN a.kind = 'x' THEN 'credit' ELSE 'debit' END AS side
      , a.amount
      , COALESCE(a.note_text, a.memo_text, a.fallback_text, a.other_text) AS note
      FROM finance.transactions a);
"""),
    'i': ('house', 80, """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a -- c
      FROM t
      WHERE t.customer_status_code_number_two_long
      BETWEEN t.aaaaaaaaaaaaaaaaaaaaaa AND
      t.bbbbbbbbbbbbbbbbbbbbbbb);
"""),
    'g': ('house', 100, """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a -- c
      FROM t
      WHERE t.customer_status_code = 'something_else'
      AND t.customer_region_code = 'cancelled_by_user'
      AND
      t.b = 1);
"""),
    'a63': ('trailing', 63, """\
SELECT x
FROM t9
WHERE a0.status IN ('something_else',
                    'cancelled',
                    'archived') AND
      a0.kind IN ('something_else',
                  'cancelled',
                  'archived') AND
      COALESCE(t.aaaaaaaa, t.bbbbbbbbbbbbbbbbbbb) = 1;
"""),
    'a65': ('trailing', 65, """\
SELECT x
FROM t9
WHERE a0.status IN ('something_else',
                    'cancelled',
                    'archived') AND
      a0.kind IN ('something_else', 'cancelled', 'archived') AND
      COALESCE(t.aaaaaaaa, t.bbbbbbbbbbbbbbbbbbb) = 1;
"""),
    'a49': ('trailing', 49, """\
SELECT x
FROM t9
WHERE a0.status IN (
          'something_else',
          'cancelled',
          'archived'
      ) AND
      a0.kind IN ('something_else',
                  'cancelled',
                  'archived') AND
      COALESCE(t.aaaaaaaa,
               t.bbbbbbbbbbbbbbbbbbb) = 1;
"""),
    'k60': ('trailing', 60, """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a -- c
      FROM t WHERE a0.status IN ('something_else',
                                 'cancelled',
                                 'archived') AND
          a0.kind IN ('something_else',
                      'cancelled',
                      'archived') AND
          t.zone IN ('something_else',
                     'cancelled',
                     'archived') AND
          t.q = 1 ORDER BY t.a, COALESCE(t.bbbbbbbbb, t.ccccccc));
"""),
}



@pytest.mark.parametrize("name", sorted(SQL))
def test_a_list_head_that_fits_stays_whole_and_a_trailing_separator_has_room(name):
    sql = SQL[name]
    style, width, expected = EXPECTED[name]
    first, second = run(sql, style, width)
    assert first == expected
    assert second == first
    assert words(first) == words(sql)


# Boundary cases one column either side of a decision: each pins what the layout does there.
BOUNDARY = [
    ('trailing', 67, (
        'select x from t9 where t9.k in (select a -- c\n'
        " from t where a0.status in ('something_else', 'cancelled', "
        "'archived') and a0.kind in ('something_else', 'cancelled', "
        "'archived') and t.zone in ('something_else', 'cancelled', "
        "'archived') and t.q = 1 order by t.a, coalesce(t.bbbbbbbbb, "
        't.ccccccc));\n'), """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a -- c
      FROM t WHERE a0.status IN ('something_else',
                                 'cancelled',
                                 'archived') AND
          a0.kind IN ('something_else',
                      'cancelled',
                      'archived') AND
          t.zone IN ('something_else', 'cancelled', 'archived') AND
          t.q = 1 ORDER BY t.a, COALESCE(t.bbbbbbbbb, t.ccccccc));
"""),
    ('trailing', 59, (
        'select x from t9 where t9.k in (select a -- c\n'
        " from t where a0.status in ('something_else', 'cancelled', "
        "'archived') or a0.kind in ('something_else', 'cancelled', "
        "'archived') or t.zone in ('something_else', 'cancelled', "
        "'archived') or t.q = 1);\n"), """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a -- c
      FROM t WHERE a0.status IN ('something_else',
                                 'cancelled',
                                 'archived') OR
         a0.kind IN ('something_else',
                     'cancelled',
                     'archived') OR
         t.zone IN ('something_else', 'cancelled', 'archived') OR
         t.q = 1);
"""),
    ('house', 49, (
        'select x from t9 where t9.k in ( -- c\n'
        'select coalesce(a.note, a.memo) as note, coalesce(a.note_text, '
        'a.memo_text, a.other_text) as note2 from t where a.status in '
        "('active', 'closed'));\n"), """\
SELECT x
FROM t9
WHERE t9.k IN ( -- c
      SELECT COALESCE(a.note, a.memo) AS note
           , COALESCE(a.note_text
                    , a.memo_text
                    , a.other_text) AS note2 FROM t WHERE a.status IN (
                        'active'
                      , 'closed'
                    ));
"""),
    ('house', 30, (
        'select x from t9 where t9.k in (select a -- c\n'
        " from t where a0.status in ('something_else', 'cancelled', "
        "'archived') order by t.alphabet_soup_code,\n"
        ' t.b, t.c);\n'), """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a -- c
      FROM t WHERE a0.status IN (
          'something_else'
        , 'cancelled'
        , 'archived'
      ) ORDER BY t.alphabet_soup_code
               ,
      t.b, t.c);
"""),
    ('trailing', 49, (
        "select x from t9 where a0.status in ('something_else', "
        "'cancelled', 'archived') or a0.kind in ('something_else', "
        "'cancelled', 'archived') or coalesce(t.aaaaaaaa, "
        't.bbbbbbbbbbbbbbbbbbb) = 1;\n'), """\
SELECT x
FROM t9
WHERE a0.status IN (
          'something_else',
          'cancelled',
          'archived'
      ) OR
      a0.kind IN ('something_else',
                  'cancelled',
                  'archived') OR
      COALESCE(t.aaaaaaaa,
               t.bbbbbbbbbbbbbbbbbbb) = 1;
"""),
    ('house', 57, (
        'select x from t9 where t9.k in (select a -- c\n'
        " from t where a0.status in ('something_else', 'cancelled', "
        "'archived') and a0.kind in ('something_else', 'cancelled', "
        "'archived') and t.zone in ('something_else', 'cancelled', "
        "'archived') and t.q = 1 order by t.a, coalesce(t.bbbbbbbbb, "
        't.ccccccc));\n'), """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a -- c
      FROM t WHERE a0.status IN ('something_else'
                               , 'cancelled'
                               , 'archived')
      AND a0.kind IN ('something_else'
                    , 'cancelled'
                    , 'archived')
      AND t.zone IN ('something_else', 'cancelled', 'archived')
      AND t.q = 1 ORDER BY t.a
                         , COALESCE(t.bbbbbbbbb, t.ccccccc));
"""),
    ('trailing', 30, (
        'select x from t9 where t9.k in (select a -- c\n'
        'from t\n'
        'where t.customer_status_code_number_two_long between '
        't.aaaaaaaaaaaaaaaaaaaaaa and\n'
        't.bbbbbbbbbbbbbbbbbbbbbbb);\n'), """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a -- c
      FROM t
      WHERE t.customer_status_code_number_two_long
      BETWEEN t.aaaaaaaaaaaaaaaaaaaaaa AND
      t.bbbbbbbbbbbbbbbbbbbbbbb);
"""),
    ('trailing', 30, (
        'select x from t9 where t.customer_status_code_number between '
        't.aaaaaaaaaaaaaaaaaaaaaa and t.bbbbbbbbbbbbbbbbbbbbbbb and t.c = '
        '1 and t.d = 2;\n'), """\
SELECT x
FROM t9
WHERE t.customer_status_code_number
      BETWEEN t.aaaaaaaaaaaaaaaaaaaaaa AND
                  t.bbbbbbbbbbbbbbbbbbbbbbb AND
      t.c = 1 AND
      t.d = 2;
"""),
    ('trailing', 82, (
        'select x from t9 where t9.k in (select a.id, -- newest first\n'
        "case when a.kind = 'x' then 'credit' else 'debit' end as side, "
        'a.amount, coalesce(a.note_text, a.memo_text, a.fallback_text, '
        'a.other_text) as note\n'
        'from finance.transactions a);\n'), """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a.id, -- newest first
      CASE WHEN a.kind = 'x' THEN 'credit' ELSE 'debit' END AS side,
      a.amount,
      COALESCE(a.note_text, a.memo_text, a.fallback_text, a.other_text) AS note
      FROM finance.transactions a);
"""),
    ('trailing', 99, (
        'select x from t9 where t9.k in ( -- c\n'
        'select coalesce(a.note, a.memo) as note, coalesce(a.note_text, '
        'a.memo_text, a.other_text) as note2 from t where a.status in '
        "('active', 'closed'));\n"), """\
SELECT x
FROM t9
WHERE t9.k IN ( -- c
      SELECT COALESCE(a.note, a.memo) AS note,
             COALESCE(a.note_text, a.memo_text, a.other_text) AS note2 FROM t WHERE a.status IN (
                 'active',
                 'closed'
             ));
"""),
    ('trailing', 73, (
        'select x from t9 where t9.k in (select a -- c\n'
        ' from t where coalesce(t.ccccccccccccccccccccc, '
        't.cccccccccccccccc) = 35 and coalesce(t.ccccc, t.ccccccccc) = 98 '
        'and coalesce(t.cccccccccccccccccccccc, t.cccccccccccccccc) = 28 '
        'and\n'
        ' t.cccccccccccccccccccc between t.cccccccccccccccccc and '
        't.cccccccc order by t.ccccccccc, t.ccccccc);\n'), """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a -- c
      FROM t WHERE COALESCE(t.ccccccccccccccccccccc,
                            t.cccccccccccccccc) = 35 AND
          COALESCE(t.ccccc, t.ccccccccc) = 98 AND
          COALESCE(t.cccccccccccccccccccccc, t.cccccccccccccccc) = 28 AND
      t.cccccccccccccccccccc BETWEEN t.cccccccccccccccccc AND t.cccccccc ORDER BY t.ccccccccc,
                                                                                  t.ccccccc);
"""),
    ('dbt', 99, (
        'select x from t9 where t9.k in (select a from t -- c\n'
        ' where t.cccccccccccc || t.ccccccccccccccccccc || '
        "t.ccccccccccccccccc = 'x' or coalesce(t.cccccccccccccccccccccc, "
        't.ccccccccccccccccccccc) = 51 order by t.ccccccccccccc,\n'
        ' t.cccccc,\n'
        ' t.cccccccccccccccccc);\n'), """\
select
    x
from t9
where t9.k in (select a from t -- c
      where t.cccccccccccc || t.ccccccccccccccccccc || t.ccccccccccccccccc = 'x'
      or coalesce(t.cccccccccccccccccccccc, t.ccccccccccccccccccccc) = 51 order by t.ccccccccccccc,
      t.cccccc,
      t.cccccccccccccccccc);
"""),
    ('house', 98, (
        'select x from t9 where t9.k in (select a -- c\n'
        ' from t where t.ccccccccccc || t.ccccccccccccccccccc || '
        "t.ccccccccccccccccc = 'x' and coalesce(t.ccccccccccc, "
        't.cccccccccccccccccc) = 87 and\n'
        " t.ccccccc in ('cccccccccccccccccccc', 'cccccccccc', "
        "'ccccccccccccc') order by t.ccccc, t.ccccccc desc);\n"), """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a -- c
      FROM t WHERE t.ccccccccccc || t.ccccccccccccccccccc || t.ccccccccccccccccc = 'x'
      AND COALESCE(t.ccccccccccc, t.cccccccccccccccccc) = 87
      AND
      t.ccccccc IN ('cccccccccccccccccccc'
                  , 'cccccccccc'
                  , 'ccccccccccccc') ORDER BY t.ccccc
                                            , t.ccccccc DESC);
"""),
    ('trailing', 59, (
        'select x from t9 where t9.k in (select a from t -- c\n'
        " where t.cccccccccccccccccc in ('cccccccccccccccccccc', "
        "'ccccccccccccccc', 'ccccccccccccccc', 'cccccccccccccccccccccc', "
        "'cccccccccccccccc', 'cccccccccccccccccccc') or\n"
        ' t.cccccccccccccccc || t.cccccccccccccccccc || t.ccccccccccc = '
        "'x' order by t.ccccccccc desc, t.cccc desc);\n"), """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a FROM t -- c
      WHERE t.cccccccccccccccccc IN ('cccccccccccccccccccc',
                                     'ccccccccccccccc',
                                     'ccccccccccccccc',
                                     'cccccccccccccccccccccc',
                                     'cccccccccccccccc',
                                     'cccccccccccccccccccc') OR
      t.cccccccccccccccc || t.cccccccccccccccccc || t.ccccccccccc
      = 'x' ORDER BY t.ccccccccc DESC, t.cccc DESC);
"""),
]



@pytest.mark.parametrize(("style", "width", "sql", "expected"), BOUNDARY,
                         ids=[f"{case[0]}-{case[1]}-{n}" for n, case in enumerate(BOUNDARY)])
def test_a_decision_at_the_edge_of_the_width(style, width, sql, expected):
    first, second = run(sql, style, width)
    assert first == expected
    assert second == first
    assert words(first) == words(sql)


# `wrapped_over < over`, not `<=`: a tie keeps the head whole (`cm.json` of the review, 18 of
# 3,392 statements change under `<=`).
TIE = ("select x from t9 where t9.k in (select a, -- c\ncoalesce(t.aaaaaaaaaa, t.bbbbbbbbbbbb) "
       "as n, concat(t.first_name, t.last_name) as full_name, "
       "concat(t.first_name, t.last_name_two) as full_name2, t.c\nfrom t);\n")
TIE_EXPECTED = """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a, -- c
      COALESCE(t.aaaaaaaaaa, t.bbbbbbbbbbbb) AS n,
      CONCAT(t.first_name, t.last_name) AS full_name,
      CONCAT(t.first_name,
             t.last_name_two) AS full_name2,
      t.c
      FROM t);
"""


def test_a_kept_item_list_settles_at_the_edge_of_the_width():
    first, second = run(TIE, "trailing", 48)
    assert first == TIE_EXPECTED
    assert second == first


def test_a_tie_in_the_overhang_keeps_the_head_whole():
    """A head that would be wrapped to no gain stays whole. Text kept as written ends such
    a head at a clause word, so this one is a row a layout handler made."""
    row = ("COALESCE(t.aaaaaaaaaa, t.bbbbbbbbbbbb) AS n, CONCAT(t.first_name, t.last_name) AS "
           "full_name, CONCAT(t.first_name, t.last_name_two) AS full_name2, t.c")
    with render_style(preset_style("trailing")):
        lines = wrap_overlong([Line(6, [Seg(row)])], "postgres", Width(48))
    assert lines[0].segs[0].text == "COALESCE(t.aaaaaaaaaa, t.bbbbbbbbbbbb) AS n"


# #381: a blank row after a trailing `AND` / `OR` or `,` that a row ends in.
ISSUE_381 = {
    "dropped_on": ("select a from t join a.c a1 on a1.status = "
                   "'a_rather_long_status_literal_value_for_the_test' and a1.k = t.k;", 50),
    "dropped_on_55": ("select a from t join a.c a1 on a1.status = "
                      "'a_rather_long_status_literal_value_for_the_test' and a1.k = t.k;", 55),
    "long_where": ("select a from t where a.status = "
                   "'a_rather_long_status_literal_value_for_the_test_and_more' and a.k = t.k;", 50),
    "trailing_comma": ("select x from t9 where t9.k in (select a from t -- c\norder by "
                       "t.a_long_ordering_column_name_that_is_long desc, "
                       "t.another_ordering_column asc);", 50),
}


@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("name", sorted(ISSUE_381))
@pytest.mark.parametrize("position", ["trailing", "leading"])
def test_381_no_blank_row_after_a_trailing_separator(name, preset, keyword_case, position):
    sql, width = ISSUE_381[name]
    style = preset_style(preset, width=Width(width), keyword_case=keyword_case,
                         boolean_operator_position=position)
    first = format_sql(sql + "\n", "postgres", style)
    assert not first.warnings
    second = format_sql(first.text, "postgres", style).text
    assert second == first.text
    assert all(row.strip() for row in first.text.splitlines())
    assert words(first.text) == words(sql)


def test_a_comment_in_the_list_head_does_not_make_the_statement_pass_through():
    sql = ("select x from t9 where t9.k in (select a -- c\nfrom t where t.status in ('active', "
           "/* old */ 'cancelled', 'archived', 'rejected') order by t.created_at desc, t.id);\n")
    first, second = run(sql, "house", 100)
    assert second == first
    assert words(first) == words(sql)


def _lay_calls(levels, monkeypatch):
    from sqlalign.layout import wrap
    calls = []
    original = wrap._lay
    monkeypatch.setattr(wrap, "_lay", lambda *a, **k: (calls.append(1), original(*a, **k))[1])
    expr = "t.a"
    for n in range(levels):
        expr = f"sum(1) over (partition by {expr}, t.bbbbbbbb{n})"
    items = wrap._parse("order by " + expr + ", t.b", "postgres")[0]
    wrap._lay(items, 6, 100, 0)
    return len(calls)


def test_a_list_head_is_not_laid_twice_so_nesting_costs_linear_work(monkeypatch):
    # Laying the elements twice per level doubled the work for every level of a window
    # inside another window's PARTITION BY: 12 levels took ~1,000 times what main took.
    assert _lay_calls(12, monkeypatch) <= 8 * 12   # 59 now; doubling per level is 4,096+


# A `/* */` can stand anywhere in a kept row: in a list head, before an element, a BETWEEN bound,
# an operand, the clause word, or ahead of a trailing `,` / `AND` / `OR`. Wrapping must keep it
# where it is (no pass-through, no second-run change), whichever way the row is laid out.
COMMENT_BASES = [
    "where t.status in ('active', 'cancelled', 'archived', 'rejected') "
    "order by t.created_at desc, t.id",
    "where t.q between t.aaaaaaaaaaaaaaaaaaaa and t.bbbbbbbbbbbbbbbbbbbbbbb "
    "and t.z in ('x1', 'x2', 'x3') group by t.p, t.q",
    "where case when t.a = 1 then 'x' when t.a = 2 then 'y' else 'z' end "
    "in ('something_else', 'cancelled') and t.b = 2 order by t.k desc, t.j",
    "where coalesce(t.aaaaaaaa, nullif(t.bbbbbbbb, '')) in ('x1', 'x2', 'x3') "
    "or t.c = 1 and t.d = (t.e + t.f) order by 1, 2",
]


def _with_comment(base, spot, comment):
    sql = f"select x from t9 where t9.k in (select a -- c\nfrom t {base});\n"
    cut = sql.index("from t ") + len("from t ")
    gaps = [m.end() for m in re.finditer(r" ", sql[cut:-3])]
    at = cut + gaps[spot]
    if sql[:at].split()[-1] in ("order", "group"):
        return None             # sqlglot cannot read a comment between `ORDER` and `BY`
    return sql[:at] + comment + " " + sql[at:]


@pytest.mark.parametrize("style", ["house", "trailing"])
@pytest.mark.parametrize("width", [45, 60, 100])
@pytest.mark.parametrize("base", range(len(COMMENT_BASES)))
def test_a_comment_in_any_place_of_a_kept_row_is_kept_and_stable(base, width, style):
    for spot in range(COMMENT_BASES[base].count(" ")):
        sql = _with_comment(COMMENT_BASES[base], spot, "/* n */")
        if sql is None:
            continue
        first, second = run(sql, style, width)
        assert second == first, sql
        assert words(first) == words(sql), sql


_HEAD = "select x from t9 where t9.k in (select a -- c\nfrom t "
NAMED_COMMENTS = {
    "s1_after_the_list": (
        _HEAD + "where t.status in ('active', 'cancelled', 'archived', 'deleted') /* s */ "
        "order by t.created_at desc, t.id);\n", "house", 100),
    "t1_element_trailing": (
        _HEAD + "where t.status in ('active', /* old */ 'cancelled', 'archived') "
        "and t.kind in ('active', /* old */ 'cancelled', 'archived') and t.b = 1);\n",
        "trailing", 77),
    "between_bound": (
        _HEAD + "where t.q between t.aaaaaaaaaaaaaaaaaaaa and /* b */ t.bbbbbbbbbbbbbbbbbbbbbbb "
        "and t.z = 1);\n", "trailing", 46),
    "order_by_element": (
        _HEAD + "order by t.aaaaaaaaaaaaaaaaaaaaaaaa desc, /* o */ "
        "t.bbbbbbbbbbbbbbbbbbbbbbbbbbb asc, t.c);\n", "trailing", 60),
}


@pytest.mark.parametrize("name", sorted(NAMED_COMMENTS))
def test_the_review_s_comment_cases_are_formatted_and_stable(name):
    sql, style, width = NAMED_COMMENTS[name]
    first, second = run(sql, style, width)
    assert second == first
    assert words(first) == words(sql)
    assert first != sql
