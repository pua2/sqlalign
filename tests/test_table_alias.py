"""A table alias keeps the `AS` it was written with: `FROM orders o` stays bare and
`FROM orders AS o` stays explicit.

`FROM t AS a` and `FROM t a` produce an identical AST, so the safety net is BLIND
here -- `ast_equal` compares the two as equal -- and these tests, with the token
guard, are the only thing standing between a wrong spelling and a silent rewrite of
every table reference in a repo. Until 1.8 `table_alias_style` chose one spelling for
all of them; sqlalign changes layout, spacing and letter case, never which words are
written, so the setting is gone (#333) and sqlfluff's AL01 is the rule for requiring
or forbidding the `AS`.

Five call sites print a table alias -- FROM, JOIN, a derived table, and the DML
verbs -- and the risk is that they drift apart, so every one is covered here.
"""
import pytest
from conftest import fmt

from sqlalign.formatter import ast_equal
from sqlalign.style import HOUSE, Style

# ---- every site that prints a table alias --------------------------------

@pytest.mark.parametrize("written,out", [
    ("select 1 from orders o;", "FROM orders o"),
    ("select 1 from orders as o;", "FROM orders AS o"),
    ("select 1 from a x join b as y on y.id = x.id;", "JOIN b AS y ON"),
    ("select 1 from a as x join b y on y.id = x.id;", "JOIN b y ON"),
    ("update orders as o set n = 1;", "UPDATE orders AS o"),
    ("update orders o set n = 1;", "UPDATE orders o"),
    ("delete from orders as o where o.id = 1;", "DELETE FROM orders AS o"),
    ("delete from orders o where o.id = 1;", "DELETE FROM orders o"),
    ("select 1 from t x join (select a from u) as d on d.a = x.a;", ") AS d ON"),
    ("select 1 from t x join (select a from u) d on d.a = x.a;", ") d ON"),
    ("merge into t as target using s as source on target.id = source.id "
     "when matched then update set x = 1;", "MERGE INTO t AS target"),
    ("merge into t target using s source on target.id = source.id "
     "when matched then update set x = 1;", "MERGE INTO t target"),
])
def test_each_alias_is_printed_as_it_was_written(written, out):
    """A table alias keeps its `AS` or lacks it, per alias, so the output differs from
    the input only in whitespace and keyword case."""
    text = fmt(written)
    assert out in text
    assert fmt(text) == text


@pytest.mark.parametrize("sql", [
    "select 1 from orders o;",
    "select 1 from orders as o;",
    "select 1 from a x join b as y on y.id = x.id and y.k = 'z';",
])
@pytest.mark.parametrize("style", [HOUSE, Style(align=False), Style(keyword_case="lower"),
                                   Style(select_placement="own_line", on_placement="own_line")])
def test_no_as_is_added_or_dropped_under_any_style(sql, style):
    """The words of the output, `AS` included, are the words of the input."""
    words = lambda text: [w.upper() for w in text.replace("(", " ").split()]   # noqa: E731
    assert words(fmt(sql, style)).count("AS") == words(sql).count("AS")


# ---- the safety net cannot see this, so pin it explicitly ----------------

def test_ast_equal_is_blind_to_the_spelling():
    """Documents WHY this file exists: the re-parse guard passes either way, so
    it would not catch a regression here."""
    assert ast_equal("select 1 from t a;", "select 1 from t AS a;", "postgres")


@pytest.mark.parametrize("sql", [
    "select 1 from orders o;",
    "select 1 from a x join b y on y.id = x.id;",
    "update orders as o set n = 1;",
])
def test_output_still_means_the_input(sql):
    assert ast_equal(sql, fmt(sql), "postgres")


def test_column_aliases_are_as_written_too():
    """A column alias keeps the form it was written with (#255)."""
    assert "x foo" in fmt("select x foo from t;")
    assert "x AS foo" in fmt("select x as foo from t;")


def test_composes_with_lowercase_keywords():
    assert "from orders as o" in fmt("select 1 from orders as o;", Style(keyword_case="lower"))
    assert "from orders o" in fmt("select 1 from orders o;", Style(keyword_case="lower"))


# ---- quoted aliases keep their quotes ------------------------------------

@pytest.mark.parametrize("alias", ['"My Alias"', '"x"', '"X"'])
def test_quoted_aliases_survive(alias):
    """Reading the alias off `.name` returned it UNQUOTED, so `FROM a "My Alias"`
    came out as bare `My Alias` -- a different identifier. Nothing declined it
    explicitly; the re-parse guard noticed the quoting had changed and passed the
    statement through, which is a silent decline behind the safety net where the
    house rule is to decline deliberately or not at all. Rendering the identifier
    keeps the quotes, so these format instead."""
    sql = f'select 1 from a {alias} join b y on y.id = {alias}.id;'
    out = fmt(sql)
    assert f"FROM a {alias}" in out
    assert ast_equal(sql, out, "postgres")


def test_idempotent():
    once = fmt("select 1 from a x join b as y on y.id = x.id;")
    assert fmt(once) == once
