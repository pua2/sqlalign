"""Comments inside statements the layout used to decline outright.

UPDATE / DELETE rows, the head of an INSERT or CREATE ... AS, CASE branches, the
top of a CTE body, a line right after a clause keyword, a comment before a
trailing comma, and a term after GROUP BY ROLLUP. Each is reproduced on the row
it was written for, in every preset, at a fixed point on the second pass; where
there is no row for it the statement declines by name.
"""
import re

import pytest

from sqlalign.formatter import comments_equal, format_sql
from sqlalign.style import PRESETS, Style, preset_style

STYLES = {name: preset_style(name) for name in PRESETS if name != "compact"}
STYLES["lower"] = Style(keyword_case="lower")
ALL = pytest.mark.parametrize("style", STYLES.values(), ids=STYLES.keys())


def run(sql, style=None, dialect="postgres"):
    return format_sql(sql, dialect, style or Style())


def fixed_point(sql, style):
    once = run(sql, style)
    assert once.warnings == [], f"declined: {once.warnings}"
    assert comments_equal(sql, once.text, "postgres")
    assert run(once.text, style).text == once.text
    return once.text


def declined(sql, reason):
    result = run(sql)
    assert result.text == sql
    assert [w for w in result.warnings if reason in w], result.warnings


UPDATE = "update a set b = 1 -- why\nwhere c = 2;"
UPDATE_MANY = ("update a\n-- about the set\nset b = 1, -- two\n c = 2\n"
               "where d = 3\n  -- before and\n  and e = 4;")
DELETE = "delete from a where c = 2 -- why\n  and d = 1;"
INSERT = "insert into a.t (x) -- cols\nselect 1;"
INSERT_CTE = ("insert into a.t (x, y) -- cols\n-- own\nwith c as (\n  -- first\n"
              "  select 1 as x\n)\nselect x from c;")
CTAS = "create table a.t as\n-- why\nselect 1 as x from y;"
CTAS_TRAILING = "create table a.t as -- why\nselect 1 as x from y;"
CASE = "select a\n     , case when b = 1 then 2 -- two\n            else 3 end as c\nfrom t;"
CASE_OWN = ("select a\n     -- rule one\n     , case when b = 1 then 'x'\n     -- rule two\n"
            "            when b = 2 then 'y' -- why y\n     -- before else\n"
            "            else 'z' -- why z\n     -- before end\n       end as c\nfrom t;")
CASE_LONG = ("select case when b = 1 and d = 2 then 'xxxxxxxxxxxxxx' -- one\n"
             "when b = 3 then 'yyyyyyyyyyyyy'\n-- last\nelse 'z' end as c from t;")
CTE = ("with a as (\n  -- first cte\n  select 1 as x\n),\nb as (\n  -- second\n"
       "  select 2 as y\n)\nselect x from a;")
KEYWORD = "select\n  -- the key\n  a\nfrom t\nwhere\n  -- only open rows\n  x = 1;"
KEYWORDS_MORE = ("select a, b\nfrom\n  -- from note\n  t\ngroup by\n  -- group note\n  a, b\n"
                 "order by\n  -- order note\n  a;")
SAME_LINE = "select a, b from -- note\nt where -- note2\n x = 1;"
COMMA = "select a /* about a */,\n b\nfrom t;"
COMMA_AFTER = "select a, /* about a */\n b\nfrom t;"
AND_AFTER = "select 1 from a where d = 3 and /* about d */\n e = 4;"
ROLLUP = "select a, b, c, count(*) as n\nfrom t\ngroup by rollup (a, b),\n  -- about c\n  c;"


@ALL
@pytest.mark.parametrize("sql", [
    UPDATE, UPDATE_MANY, DELETE, INSERT, INSERT_CTE, CTAS, CTAS_TRAILING, CASE, CASE_OWN,
    CASE_LONG, CTE, KEYWORD, KEYWORDS_MORE, SAME_LINE, COMMA, COMMA_AFTER, AND_AFTER,
], ids=lambda s: s.split("\n")[0][:30])
def test_every_statement_is_laid_out_and_reaches_a_fixed_point(sql, style):
    fixed_point(sql, style)


# ---- #233: UPDATE, DELETE, INSERT, CREATE ... AS -----------------------------

def test_a_comment_after_a_set_assignment_stays_on_its_row():
    assert fixed_point(UPDATE, Style()) == "UPDATE a\nSET b = 1 -- why\nWHERE c = 2;"


def test_update_comments_keep_their_rows():
    assert fixed_point(UPDATE_MANY, Style()) == (
        "UPDATE a\n-- about the set\nSET b = 1 -- two\n  , c = 2\nWHERE d = 3\n"
        "  -- before and\n  AND e = 4;")


def test_a_comment_in_a_delete_where_stays_on_its_row():
    assert fixed_point(DELETE, Style()) == "DELETE FROM a\nWHERE c = 2 -- why\n  AND d = 1;"


def test_a_comment_after_an_insert_column_list_ends_that_row():
    assert fixed_point(INSERT, Style()) == "INSERT INTO a.t (x) -- cols\nSELECT 1;"


def test_comments_between_an_insert_head_and_its_cte_query():
    assert fixed_point(INSERT_CTE, Style()) == (
        "INSERT INTO a.t (x, y) -- cols\n-- own\nWITH c AS (\n  -- first\n  SELECT 1 AS x\n)\n"
        "SELECT x\nFROM c;")


def test_an_own_line_comment_after_ctas_as_leads_the_query():
    assert fixed_point(CTAS, Style()) == "CREATE TABLE a.t AS\n-- why\nSELECT 1 AS x\nFROM y;"


def test_a_comment_on_the_line_of_ctas_as_trails_it():
    assert fixed_point(CTAS_TRAILING, Style()) == (
        "CREATE TABLE a.t AS -- why\nSELECT 1 AS x\nFROM y;")


@pytest.mark.parametrize("sql,reason", [
    ("update a set b = 1 -- why\nwhere c = 2 returning b;", "comments outside a plain SELECT"),
    ("insert into a.t -- why\n(x)\nselect 1;", "comment outside a modelled clause"),
    ("insert into a.t (x, -- why\ny)\nselect 1, 2;", "comment outside a modelled clause"),
    ("create table a.t -- why\nas select 1 as x;", "comment outside a modelled clause"),
])
def test_a_position_with_no_row_declines_by_name(sql, reason):
    declined(sql, reason)


# ---- #234: CASE branches and the top of a CTE --------------------------------

def test_a_trailing_comment_stays_on_its_case_branch():
    assert fixed_point(CASE, Style()) == (
        "SELECT a\n     , CASE WHEN b = 1 THEN 2 -- two\n            ELSE 3\n"
        "       END AS c\nFROM t;")


def test_own_line_comments_sit_above_the_branch_they_precede():
    assert fixed_point(CASE_OWN, Style()) == (
        "SELECT a\n     -- rule one\n     , CASE WHEN b = 1 THEN 'x'\n            -- rule two\n"
        "            WHEN b = 2 THEN 'y' -- why y\n            -- before else\n"
        "            ELSE 'z' -- why z\n       -- before end\n       END AS c\nFROM t;")


def test_a_comment_after_a_long_form_then_row():
    out = fixed_point(CASE_LONG, Style())
    assert "THEN 'xxxxxxxxxxxxxx' -- one" in out
    assert "-- last\n" in out and out.index("-- last") < out.index("ELSE")


def test_an_own_line_comment_opens_a_cte_body():
    assert fixed_point(CTE, Style()).startswith("WITH a AS (\n  -- first cte\n  SELECT 1 AS x\n)")


@pytest.mark.parametrize("sql", [
    "select case when b -- why\n = 1 then 2 end as c from t;",
    "select case\n -- first\n when b = 1 then 2 end as c from t;",
    "select case when b = 1 then case when d = 2 then 3 -- why\n end end as c from t;",
    "select coalesce(case when b = 1 then 2 -- why\n end, 0) as c from t;",
    "select coalesce(a /* mid */, 0) from t;",
    "update a -- why\nset b = 1 where c = 2;",
    "update a set b = 1\nfrom z -- why\nwhere z.i = a.i;",
    "delete from a -- why\nwhere c = 2;",
])
def test_a_comment_buried_in_a_branch_or_a_clause_is_kept_where_it_was_written(sql):
    """Once declined; now each comment keeps its row: a branch expression is
    kept as written and a clause comment trails its clause keyword's row."""
    for style in STYLES.values():
        fixed_point(sql, style)


# ---- #271: a comment on the line after a clause keyword -----------------------

def test_a_comment_after_select_and_where_heads_the_first_row():
    assert fixed_point(KEYWORD, Style()) == (
        "-- the key\nSELECT a\nFROM t\n-- only open rows\nWHERE x = 1;")


def test_a_comment_after_select_in_the_own_line_presets_sits_above_the_first_item():
    assert fixed_point(KEYWORD, preset_style("dbt")) == (
        "select\n    -- the key\n    a\nfrom t\n-- only open rows\nwhere x = 1;")
    assert fixed_point(KEYWORD, preset_style("gitlab")) == (
        "SELECT\n  -- the key\n  a\nFROM t\n-- only open rows\nWHERE x = 1;")


@pytest.mark.parametrize("preset", ["dbt", "gitlab"])
def test_the_own_line_shape_is_kept_exactly(preset):
    sql = "select\n  -- the key\n  a,\n  b\nfrom t;"
    out = run(sql, preset_style(preset)).text
    assert out.splitlines()[1].strip() == "-- the key" and out.splitlines()[2].strip() == "a,"


def test_comments_after_from_group_by_and_order_by():
    assert fixed_point(KEYWORDS_MORE, Style()) == (
        "SELECT a\n     , b\n-- from note\nFROM t\n-- group note\nGROUP BY a\n       , b\n"
        "-- order note\nORDER BY a;")


@ALL
def test_a_comment_after_a_keyword_on_the_keyword_line_is_a_fixed_point(style):
    fixed_point("select a, b from -- note\nt;", style)
    fixed_point("select a from t where -- note\nx = 1;", style)


def test_the_river_keeps_a_comment_at_its_keyword_column():
    out = fixed_point(SAME_LINE, preset_style("river"))
    assert "  -- note\n  FROM t" in out and " -- note2\n WHERE x = 1" in out


def test_a_comment_after_select_distinct_is_part_of_the_keyword():
    assert fixed_point("select distinct\n-- why\na from t;", Style()) == (
        "-- why\nSELECT DISTINCT a\nFROM t;")


# ---- #272: a comment before the comma -----------------------------------------

@ALL
def test_a_block_comment_before_the_comma_stays_with_its_row(style):
    out = fixed_point(COMMA, style)
    assert re.search(r"\ba,? /\* about a \*/", out), out


def test_the_trailing_presets_print_the_comment_after_the_comma_on_its_items_row():
    out = fixed_point(COMMA, preset_style("trailing"))
    assert out == "SELECT a, /* about a */\n       b\nFROM t;"


def test_a_comment_after_the_comma_on_its_items_line_is_about_that_item():
    assert fixed_point(COMMA_AFTER, Style()) == "SELECT a /* about a */\n     , b\nFROM t;"


def test_a_comment_after_a_trailing_and_is_about_the_row_before_it():
    out = fixed_point(AND_AFTER, preset_style("trailing"))
    assert out == "SELECT 1\nFROM a\nWHERE d = 3 AND /* about d */\n      e = 4;"


# ---- #273: a term after GROUP BY ROLLUP ---------------------------------------

@ALL
def test_a_comment_before_a_term_after_rollup_is_above_that_term_or_named(style):
    result = run(ROLLUP, style)
    if result.warnings:
        assert any("GROUP BY the parser reordered" in w for w in result.warnings)
        assert result.text == ROLLUP
        return
    lines = result.text.splitlines()
    at = next(i for i, line in enumerate(lines) if "about c" in line)
    assert lines[at + 1].strip(" ,;").lower() == "c"
    assert run(result.text, style).text == result.text


@pytest.mark.parametrize("sql", [
    "select a, b\nfrom t\n-- before group\ngroup by rollup (a, b), c;",
    ROLLUP,
])
def test_a_comment_in_or_before_a_rollup_group_by_is_placed_or_named(sql):
    result = run(sql)
    if result.warnings:
        assert any("GROUP BY the parser reordered" in w for w in result.warnings)
        assert result.text == sql
    else:
        assert comments_equal(sql, result.text, "postgres")
        assert run(result.text).text == result.text
