"""A comment on its own line introduces the code AFTER it.

The engine read such a comment as trailing the row above, so it came out
annotating the wrong code, and the comment oracle compared texts only, so a
comment that kept its words and lost its meaning passed. Two things hold now:

  - the layout puts an own-line comment on its own line, directly above the row
    it preceded, at that row's indent, or declines the statement by name;
  - the oracle records per comment whether it was own-line or trailing and which
    token follows an own-line one, and refuses output that changes either.
"""
import pytest
from conftest import fmt_dialect as fmt

from sqlalign import formatter
from sqlalign.equality import Placement, comment_placement
from sqlalign.formatter import comments_equal, format_sql
from sqlalign.style import Style


def declined(sql, dialect="postgres"):
    result = format_sql(sql, dialect)
    assert result.text == sql
    return result.warnings


def fixed_point(sql, dialect="postgres"):
    once = fmt(sql, dialect)
    assert fmt(once, dialect) == once
    return once


def test_before_an_and_row():
    assert fixed_point("select a\n     , b\nfrom t\nwhere c = 1\n  -- next filter explained here\n"
                       "  and d = 2;") == (
        "SELECT a\n     , b\nFROM t\nWHERE c = 1\n  -- next filter explained here\n  AND d = 2;")


def test_before_a_clause_keyword():
    assert fixed_point("select a\nfrom t\nwhere d = 2\n-- final note\ngroup by a;") == (
        "SELECT a\nFROM t\nWHERE d = 2\n-- final note\nGROUP BY a;")


def test_before_a_comma_first_select_item():
    assert fixed_point("select a\n     -- rule one\n     , b\nfrom t;") == (
        "SELECT a\n     -- rule one\n     , b\nFROM t;")


def test_before_a_comma_last_select_item():
    assert fixed_point("select a,\n-- section two\nb,\nc\nfrom t\n") == (
        "SELECT a\n     -- section two\n     , b\n     , c\nFROM t\n")


def test_before_from_and_where():
    assert fixed_point("select a, b\nfrom t\n-- only recent rows\nwhere d > 1\n") == (
        "SELECT a\n     , b\nFROM t\n-- only recent rows\nWHERE d > 1\n")


def test_before_a_join():
    assert fixed_point("select a.x from dbo.a a\n-- join to b\ninner join dbo.b b on a.id = b.id\n",
                       "tsql") == (
        "SELECT a.x\nFROM dbo.a       a\n-- join to b\nINNER JOIN dbo.b b ON a.id = b.id\n")


def test_inside_a_cte():
    assert fixed_point("with c as (\n  select a, b\n  from t\n  -- before where\n  where d > 1\n)\n"
                       "select a from c\n", "tsql") == (
        "WITH c AS (\n  SELECT a\n       , b\n  FROM t\n  -- before where\n  WHERE d > 1\n)\n\n"
        "SELECT a\nFROM c\n")


def test_after_the_last_line_of_a_view():
    assert fixed_point("create view dbo.v as\nselect a, b from t\n-- trailing note\n", "tsql") == (
        "CREATE VIEW dbo.v AS\nSELECT a\n     , b\nFROM t\n-- trailing note\n")


def test_two_in_a_row_stay_in_order():
    assert fixed_point("select a\nfrom t\nwhere c = 1\n-- one\n-- two\n  and d = 2;") == (
        "SELECT a\nFROM t\nWHERE c = 1\n  -- one\n  -- two\n  AND d = 2;")


def test_a_trailing_comment_and_an_own_line_one_keep_their_places():
    assert fixed_point("select a -- trailing a\n-- leads b\n, b\nfrom t;") == (
        "SELECT a -- trailing a\n     -- leads b\n     , b\nFROM t;")


def test_a_block_comment_on_its_own_line():
    assert fixed_point("select a\nfrom t\nwhere c = 1\n/* the second filter */\nand d = 2;") == (
        "SELECT a\nFROM t\nWHERE c = 1\n  /* the second filter */\n  AND d = 2;")


def test_trailing_comma_style_keeps_the_comment_above_its_row():
    out = format_sql("select a\n-- rule one\n, b\nfrom t;", "postgres",
                     Style(comma_position="trailing"))
    assert out.warnings == []
    assert out.text == "SELECT a,\n       -- rule one\n       b\nFROM t;"


def test_before_limit():
    assert fixed_point("select a\nfrom t\n-- cap\nlimit 5;") == (
        "SELECT a\nFROM t\n-- cap\nLIMIT 5;")


def test_at_the_end_of_a_cte_body():
    assert fixed_point("with c as (\n  select a from t\n  -- end of body\n)\nselect a from c;") == (
        "WITH c AS (\n  SELECT a\n  FROM t\n  -- end of body\n)\n\nSELECT a\nFROM c;")


def test_before_the_terminator_the_terminator_follows_the_comment():
    assert fixed_point("select a\nfrom t\njoin b using (id)\n-- load guard removed\n;") == (
        "SELECT a\nFROM t\nJOIN b USING (id)\n-- load guard removed\n;")


# Positions the layout has no row for decline by name rather than move the comment.

@pytest.mark.parametrize("sql,reason", [
    ("insert into a.t -- why\n(x)\nselect 1;", "comment outside a modelled clause"),
])
def test_unmodelled_positions_decline_by_name(sql, reason):
    warnings = declined(sql)
    assert len(warnings) == 1 and reason in warnings[0]


# The oracle.

@pytest.mark.parametrize("before,after,equal", [
    # Same words, but the own-line comment now trails the row above.
    ("SELECT a\n-- note\n, b", "SELECT a -- note\n, b", False),
    # A trailing comment that moved onto its own line.
    ("SELECT a -- note\n, b", "SELECT a\n-- note\n, b", False),
    # Own-line, but above a different row.
    ("SELECT a\nFROM t\nWHERE c = 1\n-- n\nAND d = 2\nAND e = 3",
     "SELECT a\nFROM t\nWHERE c = 1\nAND d = 2\n-- n\nAND e = 3", False),
    # Re-indented, re-cased and comma-moved: same comment, same follower.
    ("select a\n-- n\n, b", "SELECT a,\n  -- n\n  B", True),
    # A comment after SELECT may head the statement: it still annotates `select`.
    ("select -- c\n a", "-- c\nSELECT a", True),
    ("select a -- c\n, b", "-- c\nSELECT a\n, b", False),
    # Trailing stays trailing wherever the row goes.
    ("SELECT a -- note\n, b", "SELECT a -- note\n     , b", True),
])
def test_oracle_compares_placement(before, after, equal):
    assert comments_equal(before, after, "postgres") is equal


def test_placement_records_who_a_comment_is_about():
    assert comment_placement("select a -- t\n-- o\n, b", "postgres") == [
        Placement("t", False, ("a", 0)), Placement("o", True, ("b", 0))]


@pytest.mark.parametrize("before,after", [
    # Every `t.col` row starts with the same token; the comment is about one of them.
    ("WHERE t.x = 1\n  -- about y\n  AND t.y = 2",
     "WHERE\n  -- about y\n  t.x = 1\n  AND t.y = 2"),
    # Trailing to trailing, on a different token.
    ("SELECT a -- about a\n, b", "SELECT a\n, b -- about a"),
    # Trailing to own line, above a token of the same spelling that is not the one it followed.
    ("SELECT a, b -- about b\nFROM t\nWHERE b = 1",
     "SELECT a, b\nFROM t\nWHERE\n-- about b\nb = 1"),
    # Same shape with function calls.
    ("WHERE coalesce(a, 0) = 1\n-- about two\nAND coalesce(b, 0) = 2",
     "WHERE\n-- about two\ncoalesce(a, 0) = 1\nAND coalesce(b, 0) = 2"),
])
def test_the_check_is_not_fooled_by_a_shared_spelling(before, after):
    assert comments_equal(before, after, "postgres") is False


def test_a_renderer_that_moves_an_own_line_comment_is_stopped(monkeypatch):
    """The net under the layout: output that keeps every word but puts the
    comment on the row above is refused, whatever layout produced it."""
    real = formatter._format_statement

    def moving(stmt, dialect, style):
        return real(stmt, dialect, style).replace("\n  -- note\n", " -- note\n")

    monkeypatch.setattr(formatter, "_format_statement", moving)
    source = "select a\n, b\nfrom t\nwhere c = 1\n-- note\nand d = 2;\n"
    result = format_sql(source, "postgres")
    assert result.text == source
    assert result.warnings


# A comment whose line holds only separators and keywords before it leads the
# token after it: it never ends up trailing the previous row.

@pytest.mark.parametrize("sql,expected", [
    ("select a\n     , -- about b\n       -- more about b\n       b\nfrom t;",
     "SELECT a\n     -- about b\n     -- more about b\n     , b\nFROM t;"),
    ("select a\nfrom t\nwhere c = 1\n  and -- about d\n  d = 2;",
     "SELECT a\nFROM t\nWHERE c = 1\n  -- about d\n  AND d = 2;"),
    ("select a\nfrom t\nleft join -- about u\n  u on u.id = t.id;",
     "SELECT a\nFROM t\n-- about u\nLEFT JOIN u ON u.id = t.id;"),
    ("select a\nfrom t\ngroup by -- note\n  a;", "SELECT a\nFROM t\n-- note\nGROUP BY a;"),
    ("select a\nfrom t\norder by -- note\n  a;", "SELECT a\nFROM t\n-- note\nORDER BY a;"),
])
def test_a_comment_after_a_separator_leads_the_next_row(sql, expected):
    assert fixed_point(sql) == expected


def test_a_comment_after_a_join_keyword_on_its_own_line_declines():
    sql = "select a\nfrom t\nleft join\n  -- about u\n  u on u.id = t.id;"
    warnings = declined(sql)
    assert "own-line comment inside a join clause head" in warnings[0]


@pytest.mark.parametrize("sql", [
    "select a\nfrom -- note\n  t;",
    "select a\nfrom t\nwhere -- note\n  x = 1;",
])
def test_a_comment_after_a_keyword_is_stable_in_a_river(sql):
    river = Style(clause_keyword_align="river")
    once = format_sql(sql, "postgres", river)
    assert once.warnings == []
    assert format_sql(once.text, "postgres", river).text == once.text
