"""`layout_style = "block"` opens the subqueries of a T-SQL `IF` or `WHILE` condition (#441)."""
import itertools
import re

import pytest
from test_block_layout import laid, lint

from sqlalign.config import Width
from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, Style


def opened(sql, **settings):
    return laid(sql, "tsql", **settings)


def one(table, pad=""):
    """`select 1 from <table>` opened, its first row `pad` in."""
    return "".join(f"{pad}{row}\n" for row in ("SELECT", "  1", "FROM", f"  {table}"))


def test_if_exists():
    assert opened("if exists (select 1 from dbo.orders where status = 'open') select 1") == (
        "IF\n  EXISTS (\n    SELECT\n      1\n    FROM\n      dbo.orders\n    WHERE\n"
        "      status = 'open'\n  )\n  SELECT\n    1\n")


def alone(before, *tables, word="IF", after=(")",)):
    """`word` on a row of its own above a condition that opens a subquery of each table."""
    out = f"{word}\n  {before}"
    for table, tail in zip(tables, after, strict=True):
        out += "\n" + one(table, "    ") + "  " + tail
    return out + "\n"


@pytest.mark.parametrize("sql, head", [
    ("if not exists (select 1 from t) select 1", alone("NOT EXISTS (", "t")),
    ("if @x in (select 1 from t) select 1", alone("@x IN (", "t")),
    ("if @x not in (select 1 from t) select 1", alone("@x NOT IN (", "t")),
    ("if exists (select 1 from t) and exists (select 1 from u) or (select 1 from v) = 1 "
     "select 1",
     alone("EXISTS (", "t", "u", "v", after=(") AND EXISTS (", ") OR (", ") = 1"))),
    ("if coalesce((select 1 from t), 0) > 0 select 1",
     alone("COALESCE((", "t", after=("), 0) > 0",))),
    ("if (select 1 from t) > 0 select 1", "IF (\n" + one("t", "  ") + ") > 0\n"),
    ("if ((select 1 from t) > 0) select 1", "IF ((\n" + one("t", "  ") + ") > 0)\n"),
    ("while exists (select 1 from t) break", "WHILE EXISTS (\n" + one("t", "  ") + ")\n"),
])
def test_the_condition_shapes(sql, head):
    out = opened(sql)
    assert out.startswith(head), out
    assert lint(out, "tsql") == [], out


def test_a_nested_subquery():
    out = opened("if exists (select 1 from t where a in (select b from u)) select 1")
    assert ("    WHERE\n      a IN (\n        SELECT\n          b\n        FROM\n          u\n"
            "      )\n  )\n") in out


def test_a_union():
    for sql in ("if exists (select a from t union select b from u) select 1",
                "if ((select a from t) union (select b from u)) is null select 1"):
        out = opened(sql)
        assert "UNION" in out and "FROM\n" in out and "SELECT a FROM" not in out, out


def test_else_if():
    out = opened("if @a = 1 select 1 else if exists (select 1 from t) select 2")
    assert alone("EXISTS (", "t", word="ELSE IF") + "  SELECT\n    2\n" in out
    assert lint(out, "tsql") == [], out


@pytest.mark.parametrize("sql, head", [
    ("if @a = 1\n      and exists (select 1 from t)\nor @b = 2\n  select 1",
     "IF\n  @a = 1\n  AND EXISTS (\n" + one("t", "    ") + "  )\n  OR @b = 2\n  SELECT\n"),
    ("if (@a = 1)\n   and exists (select 1 from t) select 1",
     "IF\n  (@a = 1)\n  AND EXISTS (\n" + one("t", "    ") + "  )\n  SELECT\n"),
    ("if (@a = 1) and exists (select 1 from t) select 1",
     "IF (@a = 1) AND EXISTS (\n" + one("t", "  ") + ")\n  SELECT\n"),
    ("while @a = 1\n    and exists (select 1 from t)\n  break",
     "WHILE @a = 1\nAND EXISTS (\n" + one("t", "  ") + ")\n  BREAK\n"),
    ("if -- why\n exists (select 1 from t)\n -- next\n and @a = 1\n select 1",
     "IF -- why\n  EXISTS (\n" + one("t", "    ") + "  )\n  -- next\n  AND @a = 1\n  SELECT\n"),
    ("if /* why */ exists (select 1 from t) select 1",
     "IF /* why */\n  EXISTS (\n" + one("t", "    ") + "  )\n  SELECT\n"),
])
def test_the_authors_rows_of_a_condition_go_where_lt02_has_them(sql, head):
    out = opened(sql)
    assert out.startswith(head), out
    assert lint(out, "tsql") == [], out


@pytest.mark.parametrize("sql", [
    "IF EXISTS (\n  SELECT\n    1\n  FROM\n    t\n)\n  SELECT 1",
    "IF\n  EXISTS (\n    SELECT\n      1\n    FROM\n      t\n  )\n  SELECT\n    1",
])
def test_either_written_form_gives_the_same_layout(sql):
    assert opened(sql) == opened("if exists (select 1 from t) select 1")


@pytest.mark.parametrize("sql", [
    "if @a = 1\n      and @b = 2\n  select 1",
    "if @x in (1, 2) select 1",
    "if exists ( -- why\n select 1 from a)\n      and @b = 2 select 1",
])
def test_a_condition_with_nothing_opened_keeps_its_rows(sql):
    block = format_sql(sql + "\n", "tsql", Style(layout_style="block")).text
    hanging = format_sql(sql + "\n", "tsql").text
    condition = hanging[:hanging.rindex("\n  SELECT")]
    assert block.startswith(condition + "\n  SELECT"), block


@pytest.mark.parametrize("sql", [
    "create procedure p as begin if exists (select 1 from t) return; end",
    "create function f() returns int as begin if exists (select 1 from t) return 1; "
    "return 0; end",
    "create trigger tr on t after insert as begin if exists (select 1 from t) rollback; end",
])
def test_inside_a_routine_body(sql):
    out = opened(sql)
    assert "\n  IF\n    EXISTS (\n" + one("t", "      ") + "    )\n" in out, out


def test_a_while_in_a_block():
    out = opened("create procedure p as begin while (select 1 from t) > 0 begin break end end")
    assert "\n  WHILE (\n" + one("t", "    ") + "  ) > 0\n  BEGIN\n" in out


def test_a_guarded_drop_in_a_body_opens_and_one_alone_stays_one_line():
    sql = "if exists (select 1 from t) drop table x"
    assert opened(sql) == sql + "\n"
    assert "  IF\n    EXISTS (\n" in opened(f"create procedure p as begin {sql}; end")


def test_comments_keep_their_place():
    out = opened("if exists (select 1 -- one\nfrom t /* two */) select 1")
    assert "      1 -- one\n" in out and "t /* two */\n  )\n" in out
    out = opened("if exists (select 1 from t -- last\n) select 1")
    assert "      t -- last\n  )\n" in out


@pytest.mark.parametrize("kept", [
    "exists ( -- why\n select 1 from a)",
    "exists (select 1 from a where b in (select c\n-- between\nfrom d))",
    "exists (select 1 from a -- sqlalign: skip\n)",
])
def test_a_subquery_with_no_safe_place_for_a_comment_stays_as_written(kept):
    result = format_sql(f"if {kept} and exists (select 1 from t) select 1\n", "tsql",
                        Style(layout_style="block"))
    hanging = format_sql(f"if {kept} and exists (select 1 from t) select 1\n", "tsql")
    assert result.warnings == hanging.warnings
    assert "SELECT 1 FROM a" in result.text, result.text
    assert re.search(r" AND EXISTS \(\n\s*SELECT\n\s*1\n\s*FROM\n\s*t\n", result.text), result.text
    assert format_sql(result.text, "tsql", Style(layout_style="block")).text == result.text


def test_a_bracket_inside_a_string_opens_nothing():
    out = opened("if x = '(select 1)' and exists (select 1 from t) select 1")
    assert out.startswith("IF\n  x = '(select 1)' AND EXISTS (\n" + one("t", "    "))


def test_switching_back_to_hanging_keeps_the_condition_open():
    out = opened("if exists (select 1 from t) select 1")
    back = format_sql(out, "tsql")
    assert back.text == "IF EXISTS (\n" + one("t", "    ") + "  )\n  SELECT 1\n"
    assert not back.warnings and format_sql(back.text, "tsql").text == back.text


def test_tabs_and_keyword_case():
    out = opened("create procedure p as begin if exists (select 1 from t) return; end",
                 indent_style="tabs", indent_width=4)
    rows = ("IF", "\tEXISTS (", "\t\tSELECT", "\t\t\t1", "\t\tFROM", "\t\t\tt", "\t)")
    assert "".join(f"\n\t{row}" for row in rows) in out, out
    assert opened("If Exists (Select 1 From t) Select 1", keyword_case="preserve").startswith(
        "If\n  Exists (\n    Select\n")


BODY = ("create procedure p as begin if exists (select customer_identifier, total_amount "
        "from analytics.customer_orders where order_status = 'open' and region_code = 'north') "
        "and @flag = 1 begin while (select count(*) from dbo.queue_of_pending_messages) > 0 "
        "delete from dbo.queue; end end")


def _words(text):
    return re.sub(r"\s", "", text).casefold()


@pytest.mark.parametrize("width, indent, style", list(itertools.product(
    (60, 80, 100), (2, 4), ("spaces", "tabs"))))
def test_widths_and_indents(width, indent, style):
    settings = {"width": Width(width), "indent_width": indent, "indent_style": style}
    out = opened(BODY, **settings)
    assert "EXISTS (\n" in out and "WHILE (\n" in out, out
    assert max(len(row.expandtabs(indent)) for row in out.split("\n")) <= width, out
    assert _words(out) == _words(format_sql(BODY + "\n", "tsql", Style(**settings)).text)


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_every_preset(preset):
    style = Style(**{**PRESETS[preset], "layout_style": "block"})
    result = format_sql(BODY + "\n", "tsql", style)
    assert not result.warnings
    assert "exists (\n" in result.text.casefold(), result.text
    assert format_sql(result.text, "tsql", style).text == result.text


@pytest.mark.parametrize("commas", ["leading", "trailing"])
@pytest.mark.parametrize("sql", [
    "if (select count(*) from t) > 0 select 1",
    "if (select a from t) = (select b from u) select 1",
    "while (select count(*) from t) > 0 delete from t",
])
def test_a_condition_that_opens_with_its_bracket_lints_clean(sql, commas):
    out = opened(sql, comma_position=commas)
    assert "(\n  SELECT\n" in out
    assert lint(out, "tsql", comma_position=commas) == [], out

def test_sqlfluff_wants_the_begin_a_step_in():
    """The documented limit, as for any `IF ... BEGIN`: only the block's rows are reported."""
    out = opened("if exists (select 1 from t) begin select 1 end")
    begin = out.split("\n").index("BEGIN") + 1
    found = lint(out, "tsql")
    assert found and all(code == "LT02" and row >= begin for code, row, _ in found), found
