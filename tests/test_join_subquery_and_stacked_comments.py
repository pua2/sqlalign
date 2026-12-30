"""A subquery in a JOIN's ON hangs from its condition (#237), and runs of comments
that used to decline a statement are laid out (#235).

The ON column is settled when the rows are rendered, so a subquery body written at
the condition's unpadded column sat left of its own `(`, with its `)` four columns
short of the condition. It hangs from the condition's first word now, as the body
of `IN (SELECT ...)` hangs from the condition in a WHERE.
"""
import dataclasses
import re

import pytest

from sqlalign.equality import comment_placement
from sqlalign.formatter import ast_equal, format_sql
from sqlalign.scan import split_trailing_comment
from sqlalign.style import PRESETS, SUPPORTED_DIALECTS, preset_style

DIALECTS = sorted(SUPPORTED_DIALECTS)

IN_JOIN = ("select 1 as x from a.lo lo join a.c c on lo.id = c.lo_id and lo.status_id in "
           "(select id from a.statuses where name in ('accepted')) "
           "left join b.ct ct on ct.id = c.ct_id;")
FIRST = ("select 1 as x from a.lo lo join a.c c on lo.status_id in "
         "(select id from a.statuses where name in ('accepted', 'rejected', 'cancelled')) "
         "and lo.id = c.lo_id;")
NOT_IN = ("select 1 as x from a.lo lo join a.c c on lo.id = c.lo_id and lo.status_id not in "
          "(select id from a.statuses where name in ('accepted', 'rejected', 'cancelled')) "
          "join b.ct ct on ct.id = c.ct_id;")
SCALAR = ("select 1 as x from a.lo lo join a.c c on lo.id = c.lo_id and lo.amount > "
          "(select max(amount) from a.limits where kind = 'standard' "
          "and region = 'north' and active) "
          "join b.ct ct on ct.id = c.ct_id;")
LIST = ("select 1 as x from a.lo lo join a.c c on lo.id = c.lo_id and lo.status in "
        "('accepted', 'rejected', 'cancelled', 'pending', 'archived', 'deleted', 'something_else') "
        "left join b.ct ct on ct.id = c.ct_id;")
# a subquery whose column is pushed right by the long table name in a later join
PADDED = ("select a from t join u on u.k = t.k and u.j in (select k from v where v.status_code in "
          "('aaaa', 'bbbb', 'cccc', 'dddd', 'eeee', 'ffff', 'gggg') and v.other_long_name = 2 and "
          "v.third = 3) left join some_schema.a_long_table_name_for_padding w on w.k = u.k;")
NESTED = ("select 1 as x from a.lo lo join a.c c on lo.id = c.lo_id and lo.status_id in "
          "(select s.id from a.statuses s join a.k k on k.id = s.k_id and k.v in "
          "(select v from a.vals where name in ('accepted', 'rejected')) "
          "where s.name in ('accepted', 'rejected', 'cancelled')) and c.x = 1;")


def style_for(preset="house", keyword_case="upper", **extra):
    return dataclasses.replace(preset_style(preset), keyword_case=keyword_case, **extra)


def fmt(sql, dialect="postgres", style=None):
    result = format_sql(sql, dialect, style or style_for())
    assert result.declines == (), result.warnings
    return result.text


def check(sql, dialect, style):
    out = fmt(sql, dialect, style)
    assert ast_equal(sql, out, dialect)
    assert format_sql(out, dialect, style).text == out
    return out


def hung_under_condition(out):
    """How many conditions hang as a WHERE's do. A subquery opens on its row and its
    body starts under the first word after the `(`; a list, or a subquery too far right
    to open there, ends its row with `(`, its first row is further in than the condition
    and its `)` stands under the condition's first word."""
    rows = [r.replace("\t", "  ") for r in out.split("\n")]
    found = 0
    for n, row in enumerate(rows):
        opens = re.search(r"(?:\bIN|[<>=!]+) \(SELECT\b", row, re.IGNORECASE)
        if opens:
            nxt = rows[n + 1]
            assert len(nxt) - len(nxt.lstrip()) >= row.index("(") + 1, out
            found += 1
        elif row.rstrip().endswith("("):
            head = row.rsplit("(", 1)[0]
            starts = list(re.finditer(r"(?:^|\s)(?:on|and|or|where)\s+(\S+)", head, re.IGNORECASE))
            col = starts[-1].start(1) if starts else len(head) - len(head.lstrip())
            assert any(r.lstrip().startswith(")") and r.index(")") == col
                       for r in rows[n + 1:]), out
            assert len(rows[n + 1]) - len(rows[n + 1].lstrip()) > col, out
            found += 1
    return found


def hang_kinds(out):
    """`(hung, fell back)`: how many multi-row conditions hang from their own condition
    (`hung_under_condition`'s shapes), and how many fell back to the join row, as a
    WHERE's do when they pass the width: the `)` at the join row's item column (4, or 6
    on a continuation row) and the body four columns in from it."""
    rows = [r.replace("\t", "  ") for r in out.split("\n")]
    hung = fell = 0
    for n, row in enumerate(rows):
        if re.search(r"(?:\bIN|[<>=!]+) \(SELECT\b", row, re.IGNORECASE):
            hung += 1
        elif row.rstrip().endswith("("):
            head = row.rsplit("(", 1)[0]
            starts = list(re.finditer(r"(?:^|\s)(?:on|and|or|where)\s+(\S+)", head, re.IGNORECASE))
            col = starts[-1].start(1) if starts else len(head) - len(head.lstrip())
            close = next(r for r in rows[n + 1:] if r.lstrip().startswith(")"))
            at = close.index(")")
            body = len(rows[n + 1]) - len(rows[n + 1].lstrip())
            if at == col and body > col:
                hung += 1
            elif at in (4, 6) and body == at + 4:
                fell += 1
    return hung, fell


def test_the_ticket_repro_hangs_under_its_condition():
    assert fmt(IN_JOIN) == (
        "SELECT 1 AS x\n"
        "FROM a.lo      lo\n"
        "JOIN a.c       c  ON lo.id = c.lo_id\n"
        "                 AND lo.status_id IN (SELECT id\n"
        "                                      FROM a.statuses\n"
        "                                      WHERE name IN ('accepted'))\n"
        "LEFT JOIN b.ct ct ON ct.id = c.ct_id;")


def test_a_scalar_subquery_hangs_the_same_way():
    assert fmt(SCALAR) == (
        "SELECT 1 AS x\n"
        "FROM a.lo lo\n"
        "JOIN a.c  c  ON lo.id = c.lo_id\n"
        "            AND lo.amount > (SELECT MAX(amount)\n"
        "                             FROM a.limits\n"
        "                             WHERE kind   = 'standard'\n"
        "                               AND region = 'north'\n"
        "                               AND active)\n"
        "JOIN b.ct ct ON ct.id = c.ct_id;")


def test_a_subquery_inside_a_subquery_hangs_from_its_own_condition():
    out = check(NESTED, "postgres", style_for())
    assert hung_under_condition(out) == 2


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
@pytest.mark.parametrize("sql", [IN_JOIN, FIRST, NOT_IN, SCALAR, NESTED, LIST, PADDED],
                         ids=["in", "first", "not_in", "scalar", "nested", "list", "padded"])
def test_every_dialect_and_keyword_case(sql, dialect, keyword_case):
    out = check(sql, dialect, style_for(keyword_case=keyword_case))
    assert hung_under_condition(out) >= 1


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("extra", [{}, {"indent_style": "tabs"}, {"indent_width": 4},
                                   {"on_placement": "own_line"}],
                         ids=["spaces", "tabs", "width4", "own_line"])
@pytest.mark.parametrize("sql", [IN_JOIN, FIRST, NOT_IN, SCALAR, NESTED, LIST, PADDED],
                         ids=["in", "first", "not_in", "scalar", "nested", "list", "padded"])
def test_every_preset(sql, preset, extra):
    out = check(sql, "postgres", style_for(preset, **extra))
    assert hung_under_condition(out) >= 1


def test_tabs_write_the_hung_rows_with_spaces():
    """The body hangs from a word, so no tab leads it; a tab leads only a row whose
    indentation is whole steps."""
    out = fmt(IN_JOIN, style=style_for(indent_style="tabs"))
    assert "\t" not in out


def test_a_list_in_a_join_on_stacks_under_its_condition():
    assert fmt(LIST) == (
        "SELECT 1 AS x\n"
        "FROM a.lo      lo\n"
        "JOIN a.c       c  ON lo.id      = c.lo_id\n"
        "                 AND lo.status IN (\n"
        "                         'accepted'\n"
        "                       , 'rejected'\n"
        "                       , 'cancelled'\n"
        "                       , 'pending'\n"
        "                       , 'archived'\n"
        "                       , 'deleted'\n"
        "                       , 'something_else'\n"
        "                     )\n"
        "LEFT JOIN b.ct ct ON ct.id      = c.ct_id;")


def test_the_body_is_laid_out_for_the_column_it_is_printed_in():
    """The `ON` column is pushed right by a later join's long table name. The body used
    to be laid out as if it began at the left, then printed 40 columns further right and
    ran past the width; it is judged where it is printed."""
    out = fmt(PADDED)
    assert max(len(row) for row in out.split("\n")) <= 100, out
    assert "WHERE v.status_code    IN (\n" in out      # too narrow for the list here: stacked


def test_a_using_join_before_a_hung_condition():
    """`USING (cols)` names a local in the function that lays the joins out; a hung
    condition after it still gets the columns it was measured in."""
    sql = ("select 1 from a join b using (k) join c on c.k = a.k and c.status in "
           "(select id from s where s.name in ('accepted', 'rejected', 'cancelled', 'pending'));")
    out = check(sql, "postgres", style_for())
    assert hung_under_condition(out) == 1


def test_a_short_subquery_stays_on_its_row():
    sql = "select 1 from a join b on a.i = b.i and a.s in (select id from s);"
    assert fmt(sql) == (
        "SELECT 1\nFROM a\nJOIN b ON a.i  = b.i\n      AND a.s IN (SELECT id FROM s);")


# ---- #235: runs of comments --------------------------------------------------

FOUR = [
    ("select a -- one\n, b /* two */ -- three\nfrom c;",
     "SELECT a -- one\n     , b /* two */ -- three\nFROM c;"),
    ("select\n      -- one\n      -- two\n      a / 7 as w\n    , b\nfrom t;",
     "-- one\n-- two\nSELECT a / 7 AS w\n     , b\nFROM t;"),
    ("select (select b.name from e b where b.id = a.id) as brand  --noqa\n"
     "     , a.id as file_id\nfrom a;",
     "SELECT (SELECT b.name\n        FROM e b\n        WHERE b.id = a.id) AS brand --noqa\n"
     "     , a.id                AS file_id\nFROM a;"),
    ("create table a.c (  -- noqa: PRS\n    a timestamp with time zone\n  , b date\n);",
     "CREATE TABLE a.c ( -- noqa: PRS\n    a TIMESTAMP WITH TIME ZONE\n  , b DATE\n);"),
]

RUNS = [
    pytest.param("select a, /* x */ -- y\n b from t;",
                 "SELECT a /* x */ -- y\n     , b\nFROM t;", id="block_then_line_after_a_comma"),
    pytest.param("select a, /* x */ /* y */ b from t;",
                 "SELECT a\n     , /* x */ /* y */ b\nFROM t;", id="two_leading_blocks"),
    pytest.param("select a from t where a = 1 and /* x */ /* y */ b = 2;",
                 "SELECT a\nFROM t\nWHERE a                 = 1\n  AND /* x */ /* y */ b = 2;",
                 id="two_leading_blocks_in_where"),
    pytest.param("select case when a then 1 /* x */ -- y\n else 2 end as z from t;",
                 "SELECT CASE WHEN a THEN 1 /* x */ -- y\n            ELSE 2\n"
                 "       END AS z\nFROM t;",
                 id="two_trailing_on_a_case_branch"),
    pytest.param("with c as ( -- x\n select 1 as a) select a from c;",
                 "WITH c AS (\n  -- x\n  SELECT 1 AS a\n)\n\nSELECT a\nFROM c;",
                 id="after_the_paren_of_a_cte"),
]


def comment_texts(sql, dialect):
    return [c.text for c in comment_placement(sql, dialect)]


@pytest.mark.parametrize("sql,expected", FOUR)
def test_the_ticket_cases_format(sql, expected):
    assert fmt(sql) == expected


@pytest.mark.parametrize("sql,expected", RUNS)
def test_runs_are_laid_out(sql, expected):
    assert fmt(sql) == expected


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
@pytest.mark.parametrize("sql", [s for s, _ in FOUR[:3]] + [p.values[0] for p in RUNS[:4]])
def test_comment_runs_in_every_dialect_and_case(sql, dialect, keyword_case):
    out = check(sql, dialect, style_for(keyword_case=keyword_case))
    assert comment_texts(sql, dialect) == comment_texts(out, dialect)


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("extra", [{}, {"indent_style": "tabs"}, {"indent_width": 4}],
                         ids=["spaces", "tabs", "width4"])
@pytest.mark.parametrize("sql", [s for s, _ in FOUR] + [p.values[0] for p in RUNS],
                         ids=lambda s: s[:24])
def test_comment_runs_under_every_preset(sql, preset, extra):
    out = check(sql, "postgres", style_for(preset, **extra))
    assert comment_texts(sql, "postgres") == comment_texts(out, "postgres")


def test_a_comment_after_a_derived_tables_paren_has_a_row_of_its_own():
    out = format_sql("select a from ( -- x\n select 1 as a) s;", "postgres")
    assert not out.warnings
    assert out.text == "SELECT a\nFROM (\n      -- x\n      SELECT 1 AS a\n     ) s;"


def test_a_line_comment_is_never_followed_by_another_on_its_row():
    sql = "select a, -- x\n -- y\n b from t;"
    out = fmt(sql)
    assert comment_texts(sql, "postgres") == comment_texts(out, "postgres")
    assert format_sql(out).text == out


# ---- a run of comments is read as one --------------------------------------

@pytest.mark.parametrize("sql,expected", [
    pytest.param("select a,\n /* x */ -- y\n b from t;",
                 "SELECT a\n     /* x */\n     -- y\n     , b\nFROM t;",
                 id="own_line_after_a_comma"),
    pytest.param("select a\n, /* x */ -- y\n b from t;",
                 "SELECT a\n     /* x */\n     -- y\n     , b\nFROM t;",
                 id="after_a_leading_comma"),
    pytest.param("select a from t where a = 1\n and /* x */ -- y\n b = 2;",
                 "SELECT a\nFROM t\nWHERE a = 1\n  /* x */\n  -- y\n  AND b = 2;",
                 id="after_a_leading_and"),
    pytest.param("select a,\n /* x */ /* y */\n b from t;",
                 "SELECT a\n     /* x */\n     /* y */\n     , b\nFROM t;",
                 id="two_blocks_on_a_row"),
    pytest.param("select a from t order by a,\n /* x */ -- y\n b;",
                 "SELECT a\nFROM t\nORDER BY a\n       /* x */\n       -- y\n       , b;",
                 id="order_by"),
    pytest.param("with c as ( /* x */ -- y\n select 1 as a) select a from c;",
                 "WITH c AS (\n  /* x */\n  -- y\n  SELECT 1 AS a\n)\n\nSELECT a\nFROM c;",
                 id="after_a_cte_paren"),
    pytest.param("select a, /* _x */ /* y */ b from t;",
                 "SELECT a\n     , /* _x */ /* y */ b\nFROM t;",
                 id="a_comment_that_looks_like_a_mask"),
])
def test_a_run_goes_where_a_single_comment_there_goes(sql, expected):
    assert fmt(sql) == expected


RUN_SHAPES = [
    "select a{sep}{R}{nl}b from t;",
    "select a{nl}, {R}{nl}b from t;",
    "select a,{nl}{R}{nl}b from t;",
    "select a from t where a = 1{nl}and {R}{nl}b = 2;",
    "select a from t where a = 1 and{nl}{R}{nl}b = 2;",
    "select a from t order by a,{nl}{R}{nl}b;",
    "select a from t order by a{nl}, {R}{nl}b;",
    "select a from t group by a,{nl}{R}{nl}b;",
    "select a from t join u on t.i = u.i{nl}and {R}{nl}t.j = u.j;",
    "select a {R}{nl}, b from t;",
    "with c as ( {R}\n select 1 as a) select a from c;",
    "with c as (\n{R}\n select 1 as a) select a from c;",
    "select a from t where {R}{nl}a = 1;",
    "select case when a then 1 {R}{nl}else 2 end as z from t;",
]
RUNS_OF_COMMENTS = ["/* x */ -- y", "/* x */ /* y */", "-- y", "/* x */ /* y */ -- z"]


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("extra", [{}, {"indent_style": "tabs"}, {"indent_width": 4}],
                         ids=["spaces", "tabs", "width4"])
@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
def test_runs_never_swallow_code_or_leave_their_place(preset, extra, keyword_case):
    """Whatever the layout does with a run, the statement means the same, keeps its
    comments in order, and settles; a decline is by name, never a safety one."""
    style = style_for(preset, keyword_case, **extra)
    for shape in RUN_SHAPES:
        for run in RUNS_OF_COMMENTS:
            for nl in ("\n", " "):
                sql = shape.format(R=run, nl=nl, sep=", ")
                result = format_sql(sql, "postgres", style)
                if result.declines:
                    assert all(d.kind != "safety" for d in result.declines), (sql, result.warnings)
                    continue
                assert ast_equal(sql, result.text, "postgres"), sql
                assert format_sql(result.text, "postgres", style).text == result.text, sql
                assert comment_texts(sql, "postgres") == comment_texts(result.text, "postgres"), sql


@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
@pytest.mark.parametrize("sql", [
    "select a from t join lateral ( -- x\n select 1 as b) s on true;",
    "select a from ( -- x\n select 1 as a) s;",
])
def test_a_comment_after_a_derived_paren_is_kept(sql, keyword_case):
    result = format_sql(sql, "postgres", style_for(keyword_case=keyword_case))
    assert not result.warnings
    assert "(\n" in result.text and "-- x\n" in result.text
    again = format_sql(result.text, "postgres", style_for(keyword_case=keyword_case))
    assert again.text == result.text and not again.warnings


# ---- the rows are judged where they print, after a long join row drops its ON -----------

LONG_TABLE = "analytics_schema.customer_subscription_history_snapshots"
SUB = "select max(z) from zz where zz.k = {a}.k and zz.long_column_name = 1"
LONG_LIST = ("('accepted', 'rejected', 'cancelled', 'pending', 'archived', 'deleted', "
             "'something_else')")
WIDTH_SHAPES = {
    "dropped_on_subquery": (
        "select a from t left outer join " + LONG_TABLE + " h "
        "on h.amount > (" + SUB.format(a="h") + ");"),
    "dropped_on_list": (
        "select a from t left outer join " + LONG_TABLE + " h "
        "on h.status in " + LONG_LIST + " left join u on u.k = t.k;"),
    "and_row_after_a_dropped_on": (
        "select a from t join w a0 on a0.k = t.k left outer join "
        "some_schema.a_long_table_name_that_is_really_long a1 on a1.k = t.k and a1.j in "
        "(select k from v where v.something_long = a1.k and v.other_long_name = 2 "
        "and v.third = 3);"),
    "list_then_subquery": (
        "select a from t left join some_schema.a_long_table_name a0 on a0.s in ('accepted', "
        "'rejected', 'cancelled', 'pending', 'archived', 'deleted') and a0.k = t.k and "
        "a0.m > (" + SUB.format(a="a0") + ") join u a1 on a1.k = t.k;"),
    "narrow_width": (
        "select a from t left outer join x_rather_long_name a0 on a0.m > ("
        + SUB.format(a="a0") + ");"),
    "later_join_pushes_on_right": (
        "select a from t join u on u.k = t.k and u.j in (select k from v where "
        "v.something_long = t.k and v.other_long_name = 2 and v.third = 3) "
        "left join some_tab_x w on w.k = t.k;"),
}


# The widest row origin/main printed for each shape, by preset, at widths 30, 40, ... 120.
MAIN_WIDEST = {
    ("list_then_subquery", "house"): [42, 42, 42, 58, 58, 58, 82, 82, 82, 82],
    ("list_then_subquery", "compact"): [42, 42, 42, 55, 55, 55, 82, 82, 82, 82],
    ("list_then_subquery", "trailing"): [42, 46, 46, 61, 61, 61, 78, 78, 78, 78],
    ("dropped_on_subquery", "house"): [74, 74, 74, 74, 74, 74, 90, 90, 90, 90],
    ("dropped_on_subquery", "compact"): [74, 74, 74, 74, 74, 74, 90, 90, 90, 90],
    ("dropped_on_subquery", "trailing"): [74, 74, 74, 74, 74, 74, 90, 90, 90, 90],
    ("dropped_on_list", "house"): [74, 74, 74, 74, 74, 74, 74, 94, 94, 94],
    ("dropped_on_list", "compact"): [74, 74, 74, 74, 74, 74, 74, 91, 91, 91],
    ("dropped_on_list", "trailing"): [74, 74, 74, 74, 74, 74, 74, 94, 94, 94],
    ("and_row_after_a_dropped_on", "house"): [68, 68, 68, 68, 68, 68, 83, 83, 83, 83],
    ("and_row_after_a_dropped_on", "compact"): [68, 68, 68, 68, 68, 68, 82, 82, 82, 82],
    ("and_row_after_a_dropped_on", "trailing"): [68, 68, 68, 68, 68, 68, 87, 87, 87, 87],
    ("narrow_width", "house"): [37, 40, 49, 49, 49, 49, 49, 49, 49, 118],
    ("narrow_width", "compact"): [37, 37, 49, 49, 49, 49, 49, 49, 49, 118],
    ("narrow_width", "trailing"): [37, 44, 49, 49, 49, 49, 49, 49, 49, 118],
    ("later_join_pushes_on_right", "house"): [39, 39, 39, 39, 39, 39, 39, 39, 39, 39],
    ("later_join_pushes_on_right", "compact"): [38, 38, 38, 38, 38, 38, 38, 38, 38, 38],
    ("later_join_pushes_on_right", "trailing"): [42, 43, 43, 43, 43, 43, 43, 43, 43, 43],
}


# `(hung, fell back)` for each shape, by preset, at widths 30, 40, ... 120: how many of its
# conditions hang from their own condition, and how many fell back to the join row because
# the hung form would pass the width. Every condition is one or the other.
HANGS = {
    ("dropped_on_subquery", "house"):
        [(0, 1), (0, 1), (1, 0), (1, 0), (1, 0),
         (1, 0), (0, 1), (0, 1), (0, 1), (1, 0)],
    ("dropped_on_subquery", "compact"):
        [(0, 1), (1, 0), (1, 0), (1, 0), (1, 0),
         (1, 0), (0, 1), (0, 1), (0, 1), (1, 0)],
    ("dropped_on_subquery", "trailing"):
        [(0, 1), (0, 1), (1, 0), (1, 0), (1, 0),
         (1, 0), (0, 1), (0, 1), (0, 1), (1, 0)],
    ("dropped_on_list", "house"):
        [(1, 0), (1, 0), (1, 0), (1, 0), (1, 0),
         (1, 0), (1, 0), (1, 0), (1, 0), (1, 0)],
    ("dropped_on_list", "compact"):
        [(1, 0), (1, 0), (1, 0), (1, 0), (1, 0),
         (1, 0), (1, 0), (1, 0), (1, 0), (1, 0)],
    ("dropped_on_list", "trailing"):
        [(1, 0), (1, 0), (1, 0), (1, 0), (1, 0),
         (1, 0), (1, 0), (1, 0), (1, 0), (1, 0)],
    ("and_row_after_a_dropped_on", "house"):
        [(1, 0), (1, 0), (1, 0), (1, 0), (1, 0),
         (1, 0), (0, 1), (0, 1), (1, 0), (1, 0)],
    ("and_row_after_a_dropped_on", "compact"):
        [(1, 0), (1, 0), (1, 0), (1, 0), (1, 0),
         (1, 0), (1, 0), (1, 0), (1, 0), (1, 0)],
    ("and_row_after_a_dropped_on", "trailing"):
        [(0, 1), (0, 1), (1, 0), (1, 0), (1, 0),
         (1, 0), (0, 1), (0, 1), (0, 1), (1, 0)],
    ("list_then_subquery", "house"):
        [(2, 0), (2, 0), (2, 0), (0, 2), (1, 1),
         (1, 1), (2, 0), (2, 0), (2, 0), (2, 0)],
    ("list_then_subquery", "compact"):
        [(2, 0), (2, 0), (2, 0), (1, 1), (2, 0),
         (2, 0), (2, 0), (2, 0), (2, 0), (2, 0)],
    ("list_then_subquery", "trailing"):
        [(1, 1), (1, 1), (1, 1), (0, 2), (1, 1),
         (1, 1), (2, 0), (2, 0), (2, 0), (2, 0)],
    ("narrow_width", "house"):
        [(0, 1), (0, 1), (0, 1), (0, 1), (0, 1),
         (1, 0), (1, 0), (1, 0), (1, 0), (1, 0)],
    ("narrow_width", "compact"):
        [(0, 1), (1, 0), (0, 1), (0, 1), (0, 1),
         (1, 0), (1, 0), (1, 0), (1, 0), (1, 0)],
    ("narrow_width", "trailing"):
        [(0, 1), (0, 1), (0, 1), (0, 1), (0, 1),
         (0, 1), (1, 0), (1, 0), (1, 0), (1, 0)],
    ("later_join_pushes_on_right", "house"):
        [(0, 1), (0, 1), (0, 1), (1, 0), (1, 0),
         (1, 0), (1, 0), (1, 0), (1, 0), (1, 0)],
    ("later_join_pushes_on_right", "compact"):
        [(1, 0), (1, 0), (1, 0), (1, 0), (1, 0),
         (1, 0), (1, 0), (1, 0), (1, 0), (1, 0)],
    ("later_join_pushes_on_right", "trailing"):
        [(0, 1), (0, 1), (0, 1), (0, 1), (1, 0),
         (1, 0), (1, 0), (1, 0), (1, 0), (1, 0)],
}


@pytest.mark.parametrize("shape", sorted(WIDTH_SHAPES))
@pytest.mark.parametrize("width", range(30, 121, 10))
@pytest.mark.parametrize("preset", ["house", "compact", "trailing"])
def test_no_row_runs_past_the_width_the_old_layout_kept(shape, width, preset):
    """Where the body hangs from the condition it is judged where it prints, and no row
    runs further than the layout before it (the body hung from the row) ran. Each
    construct hangs from its condition (`)` under it) or falls back to the join row."""
    from sqlalign.config import Width
    style = dataclasses.replace(preset_style(preset), width=Width(width=width))
    out = check(WIDTH_SHAPES[shape], "postgres", style)
    before = MAIN_WIDEST[(shape, preset)][(width - 30) // 10]
    assert max(len(r) for r in out.split("\n")) <= max(width, before), out
    assert hang_kinds(out) == HANGS[(shape, preset)][(width - 30) // 10], out


@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
def test_a_hung_body_follows_its_condition_when_the_on_is_dropped(keyword_case):
    """The `ON` of a long join row goes to a row of its own, which moves the condition
    left; the body hangs from the condition, so it moves with it."""
    out = check(WIDTH_SHAPES["dropped_on_subquery"], "postgres",
                style_for(keyword_case=keyword_case))
    assert max(len(r) for r in out.split("\n")) <= 100, out


def test_the_narrow_repro_stays_as_narrow_as_it_was():
    from sqlalign.config import Width
    style = dataclasses.replace(style_for(), width=Width(width=40))
    out = fmt(WIDTH_SHAPES["later_join_pushes_on_right"], style=style)
    assert max(len(r) for r in out.split("\n")) <= 40, out


# ---- what follows a hung condition on its last row ---------------------------------------

STATUSES = "select id from a.statuses where name in ('accepted', 'rejected', 'cancelled')"
# The widest row origin/main printed for the shapes below, at every width from 50 to 120.
MAIN_REACH = 61
FOLLOWED = {
    "subquery_then_condition": (
        "select a from t left join b.ct a0 on a0.amount > (" + STATUSES + ") and a0.k = t.k;",
        [("gitlab", {"boolean_operator_position": "trailing"}),
         ("trailing", {"on_placement": "own_line"})]),
    "subquery_in_a_cte": (
        "with c as (select a from t left join b.ct a0 on a0.amount > (" + STATUSES
        + ") and a0.k = t.k) select * from c;",
        [("trailing", {}), ("house", {"boolean_operator_position": "trailing"})]),
    "list_then_long_condition": (
        "select a from t join a.c a1 on a1.status in ('accepted', 'deleted', 'cancelled', "
        "'pending') and a1.some_long_column_name_here = t.another_long_column_name;",
        [("compact", {"boolean_operator_position": "trailing"}),
         ("house", {"boolean_operator_position": "trailing"})]),
    "comments_after_the_close": (
        "select a from t join a.c a1 on a1.status_id not in (" + STATUSES
        + ") /* x */ /* y */ ;",
        [("gitlab", {"on_placement": "own_line"}), ("house", {}), ("compact", {})]),
}


@pytest.mark.parametrize("width", range(50, 121, 5))
@pytest.mark.parametrize("shape", sorted(FOLLOWED))
def test_a_trailing_operator_and_comments_count_toward_the_row_they_follow(shape, width):
    """The `)` row of a hung subquery or list carries the trailing `AND`/`OR` of its
    condition and the comments after it, so the layout is chosen for that whole row."""
    from sqlalign.config import Width
    sql, styles = FOLLOWED[shape]
    for preset, extra in styles:
        style = dataclasses.replace(preset_style(preset), width=Width(width=width), **extra)
        out = check(sql, "postgres", style)
        assert max(len(r) for r in out.split("\n")) <= max(width, MAIN_REACH), out


@pytest.mark.parametrize("width", [55, 58, 60, 62, 64])
def test_a_list_joined_into_a_comparison_declines_nothing(width):
    """A long `IN` list on a dropped `ON` row is wrapped with its comparison joined into
    one segment, and the rows below it stay hung from that segment: the measured column
    of the condition is the one of the segment the comparison became."""
    from sqlalign.config import Width
    sql = ("select a from t join some_schema.a_long_table_name a1 on a1.status in "
           "('accepted', 'deleted', 'cancelled', 'pending');")
    style = dataclasses.replace(preset_style("house"), width=Width(width=width))
    out = check(sql, "postgres", style)
    assert max(len(r) for r in out.split("\n")) <= width, out


@pytest.mark.parametrize("preset, extra", [("gitlab", {"boolean_operator_position": "trailing"}),
                                           ("trailing", {"on_placement": "own_line"})])
def test_a_subquery_before_a_condition_declines_nothing(preset, extra):
    from sqlalign.config import Width
    style = dataclasses.replace(preset_style(preset), width=Width(width=100), **extra)
    out = check(FOLLOWED["subquery_then_condition"][0], "postgres", style)
    assert hung_under_condition(out) == 1
    assert max(len(r) for r in out.split("\n")) <= 100, out


# ---- never wider than the layout before conditions hung (#237) ---------------------------

# Statements whose hung layout printed a row wider than the same statement laid out from the
# join row, each found by a sweep (the number is its place in it). A hung layout shortens the
# row that would have triggered a narrow-width fallback further down, and is judged by an
# estimate of the column its condition prints in.
WIDER_THAN_BEFORE = {
    "a_cte_with_a_list_in_a_group_555": (
        "with c as (select a, b from t inner join some_schema.a_long_table_name a0 on a0.k = "
        "t.k and (a0.x = 1 or a0.y in ('pending', 'accepted', 'archived', 'deleted')) left "
        "outer join t2 a1 on a1.status in ('archived', 'deleted', 'accepted') and a1.status_id "
        "in (select k from v where v.something_long = a1.k and v.other_long_name = 2 and "
        "v.third = 3) and (a1.x = 1 or a1.y in ('archived', 'another_value_here', 'deleted', "
        "'pending'))) select * from c;"
        , "snowflake", "house", "lower", 75, {}),
    "a_derived_select_with_three_hung_conditions_1009": (
        "select * from (select a, b from t inner join t2 a0 on a0.amount > (select s.id from "
        "a.statuses s join a.k k on k.id = s.k_id and k.v in (select v from a.vals where name "
        "in ('accepted', 'rejected')) where s.name = a0.n) and a0.status in ('archived', "
        "'deleted') and a0.amount > (select id from a.statuses where name in ('accepted', "
        "'rejected', 'cancelled')) left join some_schema.a_long_table_name a1 on a1.k = t.k and "
        "(a1.x = 1 or a1.y in ('deleted', 'archived', 'rejected', 'accepted'))) s where s.a = "
        "1;"
        , "postgres", "trailing", "upper", 75, {'boolean_operator_position': 'trailing'}),
    "a_list_after_a_scalar_subquery_1017": (
        "select a, b from t left outer join t2 a0 on a0.status in ('something_else', "
        "'accepted') and a0.k = t.k and (a0.x = 1 or a0.y in ('rejected', 'pending', "
        "'accepted', 'deleted')) join x_rather_long_name a1 on a1.amount > (select max(z) from "
        "zz where zz.k = a1.k and zz.long_column_name = 1) and a1.status_id in (select 1) and "
        "a1.status in ('rejected', 'something_else', 'pending', 'deleted') and a1.status in "
        "('cancelled', 'accepted', 'rejected', 'something_else', 'deleted', "
        "'another_value_here');"
        , "databricks", "trailing", "lower", 70, {'indent_width': 4}),
    "subqueries_between_groups_narrow_1150": (
        "select a, b from t inner join t2 a0 on a0.amount > (select 1) and a0.status_id not in "
        "(select k from v where v.something_long = a0.k and v.other_long_name = 2 and v.third = "
        "3) and (a0.x = 1 or a0.y in ('accepted', 'archived', 'pending', 'something_else')) and "
        "a0.status_id in (select 1);"
        , "databricks", "house", "lower", 45, {'boolean_operator_position': 'trailing'}),
    "derived_and_lateral_joins_2017": (
        "select a, b from t join (select * from t3 where t3.flag = 1) a0 on (a0.x = 1 or a0.y "
        "in ('deleted', 'rejected', 'archived', 'something_else')) and a0.amount > (select s.id "
        "from a.statuses s join a.k k on k.id = s.k_id and k.v in (select v from a.vals where "
        "name in ('accepted', 'rejected')) where s.name = a0.n) join lateral (select 1 as k) a1 "
        "on a1.status in ('something_else', 'archived', 'pending', 'deleted', 'cancelled', "
        "'rejected') and (a1.x = 1 or a1.y in ('accepted', 'deleted', 'cancelled', 'rejected')) "
        "and a1.status_id not in (select s.id from a.statuses s join a.k k on k.id = s.k_id and "
        "k.v in (select v from a.vals where name in ('accepted', 'rejected')) where s.name = "
        "a1.n) and a1.amount > (select max(z) from zz where zz.k = a1.k and zz.long_column_name "
        "= 1) join lateral (select 1 as k) a2 on a2.status in ('something_else', 'deleted') and "
        "a2.amount > (select id from a.statuses where name in ('accepted', 'rejected', "
        "'cancelled')) and a2.amount > (select id from a.statuses where name in ('accepted', "
        "'rejected', 'cancelled')) and a2.status_id in (select id from a.statuses where name in "
        "('accepted', 'rejected', 'cancelled')) -- note\n;"
        , "databricks", "trailing", "lower", 90, {'boolean_operator_position': 'trailing'}),
    "a_subquery_in_a_where_subquery_9298": (
        "select x from t9 where t9.k in (select a, b from t inner join a.c a0 on (a0.x = 1 or "
        "a0.y in ('pending', 'another_value_here', 'accepted', 'archived')) join "
        "some_schema.a_long_table_name a1 on a1.k = t.k and a1.amount > (select 1) and "
        "a1.status_id not in (select id from a.statuses where name in ('accepted', 'rejected', "
        "'cancelled')));"
        , "postgres", "gitlab", "upper", 95, {}),
}


def widest(text, style):
    return max(len(row) for row in text.expandtabs(style.indent_width).split("\n"))


@pytest.mark.parametrize("name", sorted(WIDER_THAN_BEFORE))
def test_no_row_is_wider_than_the_layout_from_the_join_row(name):
    """Whatever the hung layout prints, no row is wider than the width or than the widest
    row of the statement laid out from the join row, which is what it replaces."""
    from sqlalign.config import Width
    from sqlalign.layout.conditions import lay_on_from_the_row
    sql, dialect, preset, keyword_case, width, extra = WIDER_THAN_BEFORE[name]
    style = dataclasses.replace(style_for(preset, keyword_case, **extra), width=Width(width=width))
    with lay_on_from_the_row():
        before = widest(fmt(sql, dialect, style), style)
    out = check(sql, dialect, style)
    assert widest(out, style) <= max(width, before), out


# A `--` note before the `;` is the note after it (#382): the row is judged without it, so
# the first pass lays out what the second reads.
LONG_CONDITION = "u.some_long_column_name_here = t.another_long_column_name"
NOTE_BEFORE_THE_TERMINATOR = {
    "382_house_40": (
        f"select a from t join u on {LONG_CONDITION} -- note\n;\n",
        "postgres", "house", 40, {}),
    "382_compact_40": (
        f"select a from t join u on {LONG_CONDITION} -- note\n;\n",
        "postgres", "compact", 40, {}),
    "382_postgres_twin_of_29": (
        "select a, b from t join x_rather_long_name a0 on a0.k = t.k left outer join "
        "x_rather_long_name a1 on a1.status_id not in (select 1) and "
        "a1.some_long_column_name_here = t.another_long_column_name -- note\n;",
        "postgres", "river", 55, {"comma_position": "trailing"}),
    "a_list_that_fits_once_the_note_is_behind_the_semicolon": (
        "select a, b from t join analytics_schema.customer_subscription_history_snapshots a1 "
        "on a1.status in ('something_else', 'accepted') -- note\n;\n",
        "postgres", "house", 65, {}),
    "a_list_in_a_long_statement_redshift_81": (
        "select a, case when t.a_long_column_name = 1 then 'first long value' when "
        "t.a_long_column_name = 2 then 'second' else 'other' end as cs, t.x, "
        "coalesce(some_table_alias.a_really_long_column_name, "
        "another_alias.another_long_column_name, 0) as c from t join (select k, status, amount "
        "from some_schema.x_table) a0 on a0.k = t.k join "
        "analytics_schema.customer_subscription_history_snapshots a1 on a1.status in "
        "('pending', 'rejected', 'something_else', 'accepted') -- note\n;",
        "redshift", "trailing", 81, {}),
    "a_note_after_a_block_comment_in_a_long_statement_6365": (
        "select a, b from t left outer join x_rather_long_name a0 on a0.k = t.k inner join "
        "some_schema.a_long_table_name a1 on a1.status in ('something_else', 'archived', "
        "'cancelled', 'another_value_here', 'deleted', 'accepted', 'pending', 'rejected') and "
        "a1.k = t.k and a1.amount > (select k from v where v.something_long = a1.k and "
        "v.other_long_name = 2 and v.third = 3) and (a1.x = 1 or a1.y in ('accepted', "
        "'archived', 'something_else', 'cancelled')) inner join some_schema.a_long_table_name "
        "a2 on a2.status_id in (select max(z) from zz where zz.k = a2.k and zz.long_column_name "
        "= 1) /* x */ -- y\n;",
        "postgres", "house", 110, {"indent_width": 4}),
    "a_note_after_a_block_comment_2703": (
        "select a, b from t join analytics_schema.customer_subscription_history_snapshots a0 on "
        "a0.amount > (select max(z) from zz where zz.k = a0.k and zz.long_column_name = 1) "
        "/* x */ -- y\n;",
        "databricks", "dbt", 60, {"indent_style": "tabs"}),
}


@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
@pytest.mark.parametrize("name", sorted(NOTE_BEFORE_THE_TERMINATOR))
def test_a_note_before_the_terminator_is_laid_out_as_the_note_after_it(name, keyword_case):
    from sqlalign.config import Width
    sql, dialect, preset, width, extra = NOTE_BEFORE_THE_TERMINATOR[name]
    style = dataclasses.replace(style_for(preset, keyword_case, **extra), width=Width(width=width))
    out = check(sql, dialect, style)
    note = re.search(r"-- \w+", sql).group()
    assert out.endswith(f"; {note}\n") or out.endswith(f"; {note}"), out
    assert [p.text for p in comment_placement(out, dialect)] == [
        p.text for p in comment_placement(sql, dialect)]


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("width", range(50, 99, 4))
def test_a_note_before_the_terminator_is_a_fixed_point_at_every_width(dialect, preset, width):
    from sqlalign.config import Width
    sql = NOTE_BEFORE_THE_TERMINATOR["a_list_that_fits_once_the_note_is_behind_the_semicolon"][0]
    style = dataclasses.replace(style_for(preset), width=Width(width=width))
    check(sql, dialect, style)


@pytest.mark.parametrize("sql,head,suffix", [
    ("select a -- x\n;", "select a;", " -- x"),
    ("select a -- x\n;\n", "select a;", " -- x\n"),
    ("select a -- x\r\n;\r\n", "select a;", " -- x\r\n"),
    ("select a   -- x \n   ;   ", "select a;", " -- x   "),
    ("select a /* b */ -- x\n;", "select a /* b */;", " -- x"),
    ("select a /* b\n c */ -- x\n;", "select a /* b\n c */;", " -- x"),
    ("select a -- x\n;; \n", None, None),
    ("select 'a -- x\n;'", None, None),
    ("select a\n-- x\n;", None, None),
    ("select a /* b */\n-- x\n;", None, None),
    ("select a\n/* b */ -- x\n;", None, None),
    ("select a /* x */\n;", None, None),
    ("select a -- x\n; -- y", "select a -- x\n;", " -- y"),
    ("select a -- x\n", None, None),
    ("select a -- x\n; select b", None, None),
])
def test_a_note_on_a_row_of_code_before_the_terminator_is_the_suffix(sql, head, suffix):
    assert split_trailing_comment(sql, dialect="postgres") == (
        (sql, "") if head is None else (head, suffix))


def test_a_slash_note_before_the_terminator_is_the_suffix_where_the_dialect_has_one():
    assert split_trailing_comment("select a // x\n;", dialect="snowflake") == (
        "select a;", " // x")


@pytest.mark.parametrize("sql,expected", [
    ("select a from t\n-- note\n;\n", "SELECT a\nFROM t\n-- note\n;\n"),
    ("select a from t /* note */\n;\n", "SELECT a\nFROM t /* note */;\n"),
    ("select a -- note\nfrom t;\n", "SELECT a -- note\nFROM t;\n"),
    (f"select a from t join u on {LONG_CONDITION} -- note\nwhere t.a = 1;\n",
     f"SELECT a\nFROM t\nJOIN u ON {LONG_CONDITION} -- note\nWHERE t.a = 1;\n"),
    (f"select a from t join u on {LONG_CONDITION}\n-- note\n;\n",
     "SELECT a\nFROM t\nJOIN u\n  ON u.some_long_column_name_here\n"
     "     = t.another_long_column_name\n-- note\n;\n"),
])
def test_a_comment_that_is_not_a_note_before_the_terminator_stays_where_it_was(sql, expected):
    from sqlalign.config import Width
    style = dataclasses.replace(style_for(), width=Width(width=40))
    assert check(sql, "postgres", style) == expected


@pytest.mark.parametrize("sql", ["select   a   from   t -- sqlalign: skip\n;\n",
                                 "select   a   from   t; -- sqlalign: skip\n"])
def test_a_skip_note_before_the_terminator_skips_the_statement_as_one_after_it_does(sql):
    result = format_sql(sql, "postgres", style_for())
    assert result.text == sql
    assert [d.kind for d in result.declines] == ["skipped"]
