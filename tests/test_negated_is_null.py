"""`NOT x IS NULL`, `NOT x IN`, `NOT x BETWEEN`, `NOT x LIKE`: the written form stays.

`NOT x IS NULL` and `x IS NOT NULL` mean the same thing, and the layout used to
print the second whichever the author wrote. That is a rewrite, not a reformat,
and in Postgres the re-parse guard saw a different tree and passed the statement
through.

Some dialects parse both spellings to one tree (Redshift and T-SQL for IS NULL,
every dialect for `NOT x IN`, `NOT x BETWEEN` and the LIKE family), so the tree
cannot say which was written. The parser stamps a NOT written in front of its
operand (`written.PREFIX_NOT`), and the layout prints that form back in every
dialect. The token guard has no allowance for a moved NOT: a statement whose NOT
moved would be declined, so these tests also pin that nothing does.

Found by the corpus suite: sqlglot's optimizer emits this shape.
"""
import pytest

from sqlalign.formatter import format_sql

PREDICATES = [
    "NOT b IS NULL", "b IS NOT NULL", "NOT b IS NOT NULL",
    "NOT b IN (1, 2)", "b NOT IN (1, 2)",
    "NOT b IN (SELECT c FROM u)", "b NOT IN (SELECT c FROM u)",
    "NOT b BETWEEN 1 AND 2", "b NOT BETWEEN 1 AND 2",
    "NOT b LIKE 'x%'", "b NOT LIKE 'x%'",
]
PG_ONLY = [
    "NOT b ILIKE 'x%'", "b NOT ILIKE 'x%'", "NOT b SIMILAR TO 'x%'", "b NOT SIMILAR TO 'x%'",
]


@pytest.mark.parametrize("dialect", ["postgres", "redshift", "tsql", "snowflake"])
@pytest.mark.parametrize("written", PREDICATES)
def test_the_written_form_prints_back_in_every_dialect(dialect, written):
    result = format_sql(f"SELECT a FROM t WHERE {written};", dialect)
    assert not result.warnings, result.warnings
    assert written in " ".join(result.text.split()), result.text
    assert format_sql(result.text, dialect).text == result.text


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
@pytest.mark.parametrize("written", PG_ONLY)
def test_the_like_family_prints_back(dialect, written):
    result = format_sql(f"SELECT a FROM t WHERE {written};", dialect)
    assert not result.warnings, result.warnings
    assert written in " ".join(result.text.split()), result.text


@pytest.mark.parametrize("written", ["NOT b IN (1, 2)", "NOT b IS NULL"])
def test_a_long_prefix_not_in_a_join_condition_keeps_its_form(written):
    sql = f"SELECT a FROM t JOIN u ON t.k = u.k AND {written};"
    result = format_sql(sql, "redshift")
    assert not result.warnings, result.warnings
    assert written in " ".join(result.text.split()), result.text


@pytest.mark.parametrize("written", ["b IS NOT TRUE", "b IS NOT FALSE",
                                     "NOT b IS NOT NULL"])
def test_the_boolean_forms_and_the_double_negation_print_back(written):
    """The two regressions the first version of this fix shipped.

    `x IS NOT TRUE` and `NOT x IS TRUE` are ONE tree even in Postgres -- the
    probe's answer only holds for a NULL right-hand side -- so treating booleans
    like NULL rewrote the idiomatic spelling into `NOT x IS TRUE`, and nothing
    could notice because both spellings compare equal.

    And `NOT x IS NOT NULL` parses to Not(Is(negate)): dropping the inner negate
    rendered the logical INVERSE, which only the re-parse guard stopped."""
    result = format_sql(f"SELECT a FROM t WHERE {written};", "postgres")
    assert not result.warnings, result.warnings
    assert written in " ".join(result.text.split()), result.text


def test_it_survives_a_second_pass():
    """Idempotence of the written form."""
    once = format_sql("SELECT a FROM t WHERE NOT b IS NULL;", "postgres").text
    assert format_sql(once, "postgres").text == once


def test_a_negated_is_inside_a_larger_predicate():
    """The shape found in the corpus, where it sat behind an AND after a CASE.

    Compared with whitespace collapsed: the operator column aligns `IS` against
    the CASE expression on the line above, so the rendered predicate is padded
    apart rather than contiguous.
    """
    sql = ("SELECT a FROM t WHERE CASE WHEN b IS NULL THEN 0 ELSE 1 END = FALSE "
           "AND NOT b IS NULL;")
    result = format_sql(sql, "postgres")
    assert not result.warnings, result.warnings
    assert "AND NOT b IS NULL" in " ".join(result.text.split()), result.text


@pytest.mark.parametrize("predicate", [
    "NOT EXISTS (SELECT 1 FROM u)",
    "NOT (b AND c)",
])
def test_other_negations_are_untouched(predicate):
    """Negations that are not a negated predicate print back as written."""
    result = format_sql(f"SELECT a FROM t WHERE {predicate};", "postgres")
    assert not result.warnings, result.warnings
    assert predicate in " ".join(result.text.split()), result.text
