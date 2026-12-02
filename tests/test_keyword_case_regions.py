"""`keyword_case = "lower"` uses the splitter's regions.

The lowering pass had its own scanner: a string ended at the next quote with no
backslash escapes, `[` ended at the first `]` in every dialect, and `/* */` did
not nest. With `--dialect redshift`, `'it\\'s OK'` closed at the backslash and
`OK` was lowered inside the literal; the AST check declined the statement.
"""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.keywordcase import apply
from sqlalign.style import Style

LOWER = Style(keyword_case="lower")


@pytest.mark.parametrize("sql", [
    "comment on column a.b.c is 'it\\'s OK';\n",
    "select 'it\\'s OK' as x from t;\n",
])
def test_a_redshift_backslash_escape_keeps_the_literal(sql):
    result = format_sql(sql, "redshift", LOWER)
    assert result.declines == () and "'it\\'s OK'" in result.text


def test_a_nested_block_comment_is_left_alone():
    assert apply("SELECT a /* x /* y */ FROM */ FROM t", set(), "lower", "postgres") == (
        "select a /* x /* y */ FROM */ from t")


@pytest.mark.parametrize(("dialect", "source", "expected"), [
    ("tsql", "SELECT [Order Id] FROM t", "select [Order Id] from t"),
    # A Postgres subscript is an expression, not a quoted name: cased inside.
    ("postgres", "SELECT a[CASE WHEN b THEN 1 END] FROM t",
     "select a[case when b then 1 end] from t"),
])
def test_brackets_quote_only_in_tsql(dialect, source, expected):
    assert apply(source, {"a", "b", "t"}, "lower", dialect) == expected


def test_a_dollar_tag_keeps_its_case_and_the_body_is_cased():
    sql = ("create function f() returns int language plpgsql as $BODY$ begin return 1; end"
           " $BODY$;\n")
    out = format_sql(sql, "postgres", LOWER).text
    assert "$BODY$" in out and "return 1;" in out
