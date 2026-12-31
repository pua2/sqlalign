"""A comment at the end of the `SELECT` row, or after a subquery's `(` (#559)."""
from dataclasses import replace

import pytest

from sqlalign.equality import comments_equal
from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, preset_style

OWN_LINE = replace(preset_style("compact"), select_placement="own_line")


def laid_out(sql, dialect, style):
    out = format_sql(sql, dialect, style)
    assert not out.warnings, (sql, out.warnings)
    assert comments_equal(sql, out.text, dialect)
    again = format_sql(out.text, dialect, style)
    assert (again.text, again.warnings) == (out.text, out.warnings)
    return out.text


@pytest.mark.parametrize("comment", [
    "-- c\n", "/* c\n d */", "/* c\n d */\n", "/* b */ /* c\nd */"])
@pytest.mark.parametrize("head", ["select", "select distinct"])
@pytest.mark.parametrize("wrap", [
    "create procedure p as begin {} end",
    "create procedure p as begin insert into u {} end",
    "if @a = 1 {}",
    "with q as ({}) select 1 as b from q",
    "select x from ({}) z",
    "select x from v join ({}) z on z.a = v.a",
])
@pytest.mark.parametrize("layout_style", ["hanging", "block"])
@pytest.mark.parametrize("preset", PRESETS)
def test_a_comment_after_select_is_kept_inside_other_statements(
        preset, layout_style, wrap, head, comment):
    style = replace(preset_style(preset), layout_style=layout_style)
    for placement in (style.select_placement, "own_line"):
        laid_out(wrap.format(f"{head} -- c\n a, b from t"), "tsql",
                 replace(style, select_placement=placement))


@pytest.mark.parametrize("cond", [
    "exists (select -- c\n 1 from t)", "(select -- c\n 1) = 1",
    "@a in (select distinct -- c\n b from t)"])
@pytest.mark.parametrize("word", ["if", "while"])
@pytest.mark.parametrize("preset", ["dbt", "gitlab"])
def test_a_condition_with_one_opens_without_losing_the_procedure(preset, word, cond):
    style = replace(preset_style(preset), layout_style="block")
    text = laid_out(f"create procedure p as begin {word} {cond} select 2 end", "tsql", style)
    assert "\n" in text and "-- c\n" in text


def test_the_comment_stays_between_the_keyword_and_its_item():
    assert laid_out("create procedure p as begin select -- c\n a from t end", "tsql",
                    OWN_LINE) == (
        "CREATE PROCEDURE p AS\nBEGIN\n  SELECT\n    -- c\n    a\n  FROM t\nEND")


@pytest.mark.parametrize("sql", [
    "select x from (select -- c\n a from t) z", "select x from ( -- c\nselect a from t) z",
    "select x from (\n-- c\nselect a from t) z"])
def test_a_derived_table_gives_the_comment_a_row(sql):
    assert laid_out(sql, "postgres", preset_style("compact")) == (
        "SELECT x\nFROM (\n      -- c\n      SELECT a\n      FROM t\n     ) z")


@pytest.mark.parametrize("keyword_case", ["upper", "lower", "preserve", "capitalize"])
@pytest.mark.parametrize("preset", PRESETS)
def test_a_comment_that_spans_rows_is_placed_on_the_first_run(preset, keyword_case):
    for layout_style in ("hanging", "block"):
        for sql in ("select /* m\n n */ a from t", "select x from (select /* m\n n */ a from t) x",
                    "select x from v, (select /* m\n n */ a from t) x"):
            text = laid_out(sql, "postgres", replace(
                preset_style(preset), keyword_case=keyword_case, layout_style=layout_style))
            rows = text.split("\n")
            assert [r.strip() for r in rows if "m" in r and "/*" in r] == ["/* m"], text


def test_two_comments_and_a_nested_one_keep_their_order():
    sql = "select x from ( -- c\n select -- d\n y from (select -- e\n a from t) z) w"
    assert laid_out(sql, "postgres", preset_style("compact")) == (
        "SELECT x\nFROM (\n      -- c\n      -- d\n      SELECT y\n      FROM (\n"
        "            -- e\n            SELECT a\n            FROM t\n           ) z\n"
        "     ) w")


@pytest.mark.parametrize(("before", "after"), [
    # Past the first item, or from another clause.
    ("select a, -- c\n b from t", "SELECT\n  -- c\n  a, b\nFROM t"),
    ("select a from t where -- c\n b = 1", "SELECT\n  -- c\n  a\nFROM t\nWHERE b = 1"),
    ("select a from t join -- c\n u on a = b", "SELECT\n  -- c\n  a\nFROM t JOIN u ON a = b"),
])
def test_the_check_still_refuses_a_comment_that_moved(before, after):
    assert not comments_equal(f"begin {before} end", f"BEGIN\n{after}\nEND", "tsql")


@pytest.mark.parametrize("comment", ["-- c\n", "/* c */ ", "/* c\n d */ ", "\n-- c\n"])
@pytest.mark.parametrize("top", [
    "top 3", "top (3)", "top (@n + (1))", "top 12.5 percent", "top 3 percent",
    "top (3) percent with ties", "distinct top 3"])
@pytest.mark.parametrize("wrap", [
    "{}", "create procedure p as begin {} end", "select x from ({}) z",
    "if exists ({}) select 1"])
def test_a_comment_after_top_is_one_after_select(wrap, top, comment):
    sql = wrap.format(f"select {top} {comment}a, b from t")
    for style in (preset_style("compact"), OWN_LINE, replace(OWN_LINE, layout_style="block")):
        assert laid_out(sql, "tsql", style).lower().count("top") == 1


def test_top_is_a_keyword_where_the_dialect_has_it():
    for dialect in ("tsql", "snowflake"):
        assert laid_out("select top 3 -- c\n a from t", dialect, preset_style("compact")) == (
            "-- c\nSELECT TOP 3 a\nFROM t")
    # Redshift's is printed as `LIMIT` by sqlglot, so its layout is given up, comment or not.
    for sql in ("select top 3 -- c\n a from t", "select top 3 a from t"):
        assert [d.reason for d in format_sql(sql, "redshift").declines] == [
            "layout abandoned: TOP would be respelt"]
    # A function elsewhere: the comment is about its call.
    assert laid_out("select top (3) -- c\n , b from t", "postgres", preset_style("compact")
                    ).split("\n")[0].endswith("-- c")


LONG = ("coalesce(aaaaaaaaaaaaaaaaaaaa, greatest(bbbbbbbbbbbbbbbbbbbbbbbb, "
        "case when d = 1 then eeeeeeeeeeeeeeeee else ffffffffffffffff end), 0)")


@pytest.mark.parametrize("comment", ["-- c", "/* c */", "/* c\n d */"])
@pytest.mark.parametrize("sql", [
    "with q as (\n@\nselect {} as g from o) select 1 from q",
    "select a,\n@\n{} as g, b from o",
    "select a from o where a = 1\n@\nand {} > 1",
    "select a from o order by a,\n@\n{}",
    "update o set a = 1,\n@\nb = {}",
])
@pytest.mark.parametrize("preset", PRESETS)
def test_a_long_row_wraps_the_same_under_a_comment(preset, sql, comment):    # 560
    sql, style = sql.format(LONG), preset_style(preset)
    marked = laid_out(sql.replace("@", comment), "postgres", style).split("\n")
    plain = laid_out(sql.replace("@", ""), "postgres", style).split("\n")
    assert [r for r in marked if r.strip() not in ("-- c", "/* c */", "/* c", "d */")] == plain
