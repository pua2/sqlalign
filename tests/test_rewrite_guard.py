"""The guard against sqlalign respelling a statement.

`ast_equal` compares sqlalign's output against its input as a syntax tree, under
the same sqlglot. That is blind to a rewrite sqlglot's own parser performs: two
spellings collapse to one node, so printing either compares equal. Every case
below shipped silently before this check existed, with `declines == ()`.

The division of labour matters and is the reason nothing here is a hand-kept
allowance list:

  * the TREE catches anything that moved, because a different order is a
    different tree;
  * the token CENSUS catches anything added or lost, which the tree cannot see.

So order is deliberately not compared here. `GROUP BY ROLLUP(a, b), c` printed
as `GROUP BY c, ROLLUP(a, b)` is the same grouping sets, and `NOT x IS NULL`
printed as `x IS NOT NULL` is one tree in the dialects that cannot tell the two
apart. A check that fired on those would be a check somebody turned off.

**What the guard does about a respelling changed in 1.3 and its guarantee did
not.** These statements used to pass through untouched. Now the engine falls
back to casing them from their own source, which cannot lose a spelling because
it never rebuilds anything -- so they format, and still come out spelt as
written. The property asserted here is the one that matters either way: what
comes out is never a respelling of what went in.
"""
import pytest
import sqlglot

from sqlalign.formatter import format_sql, spelling_equal
from sqlalign.spelling import token_census

RESPELT = "output would respell the statement"


@pytest.mark.parametrize("dialect,sql,what", [
    ("postgres", "ALTER TABLE t ADD COLUMN c INTEGER ARRAY;", "the array is dropped"),
    ("postgres", "DROP FUNCTION f();", "the overload signature is dropped"),
    ("postgres", "COPY t TO '/x.csv' WITH CSV HEADER FORCE QUOTE a, b;",
     "one option becomes three"),
    ("postgres", "ALTER TABLE t ALTER COLUMN x TYPE TEXT;", "respelt SET DATA TYPE"),
    ("tsql", "ALTER TABLE t SET (LOCK_ESCALATION = AUTO);", "a nested WITH is invented"),
    ("tsql", "ALTER TABLE t ADD c DATETIME2 DEFAULT SYSDATETIME();",
     "a different function"),
    ("redshift", "ALTER TABLE t SET (fillfactor = 70);", "becomes SET TABLE PROPERTIES"),
])
def test_a_statement_the_generator_would_respell_comes_out_as_written(dialect, sql, what):
    """Each of these formatted silently before the guard, changed.

    Two assertions, and the first is the one that would rot: the generator must
    still be respelling these. If sqlglot ever stops, this case has left the
    category and the fallback below is no longer what is being exercised.
    """
    import sqlglot
    assert sqlglot.parse_one(sql, dialect=dialect).sql(dialect=dialect) + ";" != sql, (
        f"sqlglot no longer respells this ({what}): the case has moved")

    result = format_sql(sql, dialect)
    assert all(d.kind == "layout" for d in result.declines), result.declines
    # Either the layout printed it as written, or it was abandoned and is a decline:
    # never both, and never counted as handled when it was given up on.
    assert bool(result.declines) != bool(result.outcomes), (result.declines, result.outcomes)
    assert spelling_equal(sql, result.text, dialect), f"{what}: {result.text}"


@pytest.mark.parametrize(("dialect", "sql"), [
    ("postgres", "SET ROLE reporting;"),
    ("postgres", "RESET ROLE;"),
])
def test_a_command_still_passes_through(dialect, sql):
    """The fallback needs a parse to tell a keyword from an identifier. An
    `exp.Command` is raw text with no content nodes, so every word in it would
    read as grammar and `SET ROLE reporting` would come out `SET ROLE
    REPORTING` -- a renamed role. Those keep passing through."""
    result = format_sql(sql, dialect)
    assert result.outcomes == ("verbatim",), "a Command must not be cased from source"
    assert result.text == sql, "a Command must pass through unchanged"


@pytest.mark.parametrize(("dialect", "sql", "expected"), [
    ("postgres", "alter table t alter column x type text;",
     "ALTER TABLE t ALTER COLUMN x TYPE TEXT;"),
    ("postgres", "drop function f();", "DROP FUNCTION f();"),
    ("postgres", "alter table t add column c integer array;",
     "ALTER TABLE t ADD COLUMN c INTEGER ARRAY;"),
    ("postgres", "set search_path to public;", "SET search_path TO public;"),
    ("postgres", "set local work_mem = '64MB';", "SET LOCAL work_mem = '64MB';"),
])
def test_the_fallback_cases_keywords_and_nothing_else(dialect, sql, expected):
    """It is a formatter, not a passthrough with extra steps: the keywords come
    out cased. Identifiers keep the case the author gave them -- `search_path`
    and `work_mem` are the author's words and stay lowercase."""
    result = format_sql(sql, dialect)
    assert all(d.kind == "layout" for d in result.declines), result.declines
    assert result.text.strip() == expected


@pytest.mark.parametrize("sql", [
    "alter table t add column year int;",          # `year` is a keyword word
    "alter table t add column name text;",
    "alter table t add column value numeric;",
    'alter table "Type" add column "Order" text;',  # quoted: case is meaning
])
def test_an_identifier_that_looks_like_a_keyword_is_left_alone(sql):
    """The reason the fallback reads the tree instead of the keyword table. A
    column named `year` is in the tree; the `ADD COLUMN` around it is not."""
    result = format_sql(sql, "postgres")
    assert not result.declines, [d.reason for d in result.declines]
    for word in ("year", "name", "value", '"Type"', '"Order"'):
        if word in sql:
            assert word in result.text, f"{word} was recased: {result.text}"


@pytest.mark.parametrize("dialect,sql", [
    pytest.param("postgres", "select a from t group by rollup(a, b), c;", marks=pytest.mark.xfail(
        tuple(int(n) for n in sqlglot.__version__.split(".")[:2]) < (30, 36),
        reason="sqlglot before 30.36 loses ROLLUP order; the token guard declines")),
    ("tsql", "SELECT a FROM t WHERE NOT b IS NULL;"),
])
def test_a_reordering_is_not_a_respelling(dialect, sql):
    """The census compares no order, and the token guard allows only the moves
    the layout documents (a NOT that moves onto its operator). Past 30.36 the
    tree keeps ROLLUP's place, so nothing moves."""
    assert not format_sql(sql, dialect).declines


def test_a_letter_case_change_is_not_a_respelling():
    """`keyword_case` is the one setting that chooses a spelling. The census folds
    case and nothing else, so an ordinary reformat is equal."""
    assert spelling_equal("select a from t", "SELECT A FROM T", "postgres")


@pytest.mark.parametrize(("before", "after"), [
    ("SELECT a FROM t AS x", "SELECT a FROM t x"),
    ("SELECT a FROM t x", "SELECT a FROM t AS x"),
    ("SELECT a AS x FROM t", "SELECT a x FROM t"),
    ("SELECT a FROM t WHERE x != 1", "SELECT a FROM t WHERE x <> 1"),
    ("SELECT a FROM t WHERE x <> 1", "SELECT a FROM t WHERE x != 1"),
    ("CREATE TABLE t (a NUMERIC)", "CREATE TABLE t (a DECIMAL)"),
    ("CREATE TABLE t (a DECIMAL)", "CREATE TABLE t (a NUMERIC)"),
    ("SELECT a FROM t", "SELECT a FROM t;"),
    ("SELECT a FROM t;", "SELECT a FROM t"),
])
def test_a_word_or_punctuation_mark_that_is_added_dropped_or_respelt_is_a_respelling(
        before, after):
    """Since 1.8 sqlalign changes layout, spacing and letter case only: `AS`, `;`,
    `!=` / `<>` and `NUMERIC` / `DECIMAL` are counted as written."""
    assert not spelling_equal(before, after, "postgres")


@pytest.mark.parametrize(("before", "after"), [
    ("CREATE TABLE t (a INT)", "CREATE TABLE t (a INTEGER)"),
    ("CREATE TABLE t (a CHARACTER VARYING(5))", "CREATE TABLE t (a VARCHAR(5))"),
    ("CREATE TABLE t (a REAL)", "CREATE TABLE t (a FLOAT)"),
])
def test_a_type_synonym_is_a_respelling(before, after):
    """Type names render as the author wrote them, so the census no longer
    excuses a synonym: one getting through is a respelling to catch."""
    assert not spelling_equal(before, after, "postgres")


def test_bodies_are_left_to_the_structural_check():
    """A `$$` body is one string literal to the tokenizer, so laying it out
    reads as changed tokens. Those statements are compared by
    `_plpgsql_ast_equal` instead, and double-guarding them would decline every
    procedure sqlalign formats."""
    body = ("create function f() returns int as $$ begin return 1; end; $$ "
            "language plpgsql;")
    assert not format_sql(body, "postgres").declines


def test_unreadable_input_does_not_invent_a_reason():
    """Input the tokenizer rejects fails to parse and declines earlier; the
    guard must not add a second, wrong explanation on top."""
    assert spelling_equal("SELECT a /* unterminated", "SELECT a", "postgres")


def test_the_census_ignores_order_but_not_content():
    assert token_census("SELECT a, b", "postgres") == token_census("SELECT b, a", "postgres")
    assert token_census("SELECT a, b", "postgres") != token_census("SELECT a", "postgres")
