"""A call after the `FROM` of an expression is a call, not a table source (#509).

The guard read any call after `FROM` as a table's name unless the dialect's function returns
rows, so `a IS DISTINCT FROM upper(b)` and `extract(year FROM now())` were cased by the layout
and refused by the guard. The `FROM` of `IS [NOT] DISTINCT FROM` and of `EXTRACT`, `TRIM`,
`SUBSTRING`, `SUBSTR` and `OVERLAY` belongs to the expression; every other one is a table's.
"""
from dataclasses import replace

import pytest

from sqlalign import tokenguard
from sqlalign.casing import parse_dialect
from sqlalign.formatter import format_sql
from sqlalign.sqlcache import parse
from sqlalign.style import HOUSE

DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")


def style(keyword_case: str, identifier_case: str = "preserve"):
    return replace(HOUSE, keyword_case=keyword_case, identifier_case=identifier_case)


def refused(sql: str, out: str, dialect: str, keyword_case: str = "upper",
            identifier_case: str = "preserve") -> str | None:
    trees = parse(sql, read=parse_dialect(dialect))
    return tokenguard.first_change(sql, out, dialect, style(keyword_case, identifier_case), trees)


def assert_laid_out(sql: str, dialect: str, keyword_case: str) -> str:
    result = format_sql(sql, dialect, style(keyword_case))
    reasons = [d.reason for d in result.declines]
    # `layout abandoned: <word> would be respelt` is another matter: the statement keeps its
    # row, as 1.7.0 did.
    assert all(r.startswith("layout abandoned:") for r in reasons), (result.text, reasons)
    assert format_sql(result.text, dialect, style(keyword_case)).text == result.text
    return result.text


OPERANDS = (
    "SELECT a FROM t WHERE a IS DISTINCT FROM upper(b);\n",
    "SELECT a FROM t WHERE a IS NOT DISTINCT FROM coalesce(b, 1);\n",
    "SELECT extract(year FROM now()) FROM t;\n",
    "SELECT extract(year FROM coalesce(a, now())) FROM t;\n",
)


@pytest.mark.parametrize("keyword_case", ("upper", "lower", "capitalize", "preserve"))
@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("sql", OPERANDS)
def test_a_built_in_after_an_expression_from_lays_out(sql, dialect, keyword_case):
    out = assert_laid_out(sql, dialect, keyword_case)
    if keyword_case == "upper":
        assert "upper(" not in out and "coalesce(" not in out


@pytest.mark.parametrize("keyword_case", ("upper", "lower", "capitalize", "preserve"))
@pytest.mark.parametrize("sql", (
    "SELECT trim(BOTH ' ' FROM lower(a)) FROM t;\n",
    "SELECT substring(a FROM length(b) FOR abs(c)) FROM t;\n",
    "SELECT overlay(a PLACING b FROM length(c)) FROM t;\n",
    "SELECT extract(year FROM (SELECT max(d) FROM u)) FROM t;\n",
    "SELECT a FROM t WHERE trim(LEADING FROM concat(a, b)) = 'x' AND b IS DISTINCT FROM abs(c);\n",
))
def test_the_from_calls_of_postgres(sql, keyword_case):
    assert_laid_out(sql, "postgres", keyword_case)


@pytest.mark.parametrize("dialect", DIALECTS)
def test_a_comment_among_the_words_changes_nothing(dialect):
    sql = "SELECT a FROM t WHERE a IS /* c */ NOT DISTINCT /* c */ FROM /* c */ coalesce(b, 1);\n"
    assert refused(sql, sql.replace("coalesce", "COALESCE"), dialect) is None


@pytest.mark.parametrize("function", ("extract", "overlay", "substr", "substring", "trim"))
def test_each_function_that_writes_a_from(function):
    # Read from the tokens: not every dialect's parse takes each spelling.
    words = tokenguard._tokens(f"SELECT {function}(a FROM abs(b)) FROM t", "postgres")
    assert [word.raw for word in words if word.operand] == ["abs"]


@pytest.mark.parametrize("sql", (
    "(FROM abs(1))", "count(DISTINCT FROM abs(1))", "SELECT DISTINCT FROM abs(1)",
    "trim(a), count(a) FROM abs(1)", "trim((SELECT a FROM abs(1)))",
    "trim(SELECT a FROM abs(1))"))
def test_every_other_from_is_a_tables(sql):
    assert not any(word.operand for word in tokenguard._tokens(sql, "postgres"))


def test_a_stray_bracket_reads_like_any_other():
    words = tokenguard._tokens("a)) FROM f(1)", "postgres")
    assert not any(word.operand for word in words)


# (dialect, statement, the author's name in it)
OWN = (
    ("postgres", "SELECT a FROM t WHERE a IS DISTINCT FROM My_Fn(b);\n", "My_Fn"),
    ("tsql", "SELECT a FROM t WHERE a IS NOT DISTINCT FROM Hash(b);\n", "Hash"),
    ("postgres", "SELECT extract(year FROM My_Fn()) FROM t;\n", "My_Fn"),
    ("postgres", "SELECT substring(a FROM My_Fn(b)) FROM t;\n", "My_Fn"),
    ("postgres", "SELECT trim(BOTH FROM My_Fn(b)) FROM t;\n", "My_Fn"),
    # A table's `FROM`, wherever it stands: `area` is a built-in, but not one known to
    # stand there, so the name is the author's.
    ("postgres", "SELECT DISTINCT FROM Area(1);\n", "Area"),
    ("postgres", "SELECT extract(year FROM (SELECT max(d) FROM Area(1)));\n", "Area"),
    ("postgres", "SELECT substring((SELECT a FROM Area(1)) FROM 2);\n", "Area"),
    ("postgres", "SELECT trim(a) FROM Area(1);\n", "Area"),
    ("postgres", "SELECT a IS DISTINCT FROM b FROM Area(1);\n", "Area"),
    # T-SQL takes no function that returns a value there.
    ("tsql", "SELECT trim(a) FROM Abs(1);\n", "Abs"),
)


@pytest.mark.parametrize("identifier_case", ("preserve", "lower"))
@pytest.mark.parametrize(("dialect", "sql", "name"), OWN)
def test_the_authors_name_recased_is_refused(dialect, sql, name, identifier_case):
    if identifier_case == "lower" and dialect == "tsql":
        pytest.skip("T-SQL has no case to fold to")
    for keyword_case in ("upper", "lower", "capitalize"):
        out = sql.replace(name, name.upper())
        assert refused(sql, out, dialect, keyword_case, identifier_case) is not None


@pytest.mark.parametrize("dialect", ("databricks", "postgres", "redshift", "snowflake"))
@pytest.mark.parametrize("keyword_case", ("upper", "lower"))
def test_a_built_in_after_a_tables_from_is_cased(dialect, keyword_case):
    # As 1.7.0 did: a function that returns a value is a table of one row there.
    out = assert_laid_out("SELECT trim(a) FROM Abs(1);\n", dialect, keyword_case)
    assert out.split()[-1] == ("ABS(1);" if keyword_case == "upper" else "abs(1);")


@pytest.mark.parametrize("identifier_case", ("preserve", "lower"))
@pytest.mark.parametrize("expression", (
    "a IS DISTINCT FROM My_Fn(b)", "extract(year FROM My_Fn(b))", "trim(BOTH FROM My_Fn(b))",
    "substring(a FROM My_Fn(b))", "a IS DISTINCT FROM s.My_Fn(b)",
    "a IS DISTINCT FROM r.s.My_Fn(b)"))
def test_the_authors_name_recased_in_a_body_is_refused(expression, identifier_case):
    sql = ("CREATE FUNCTION f(a int, b int) RETURNS int AS $$\nBEGIN\n"
           f"  RETURN (SELECT {expression});\nEND\n$$ LANGUAGE plpgsql;\n")
    for name in ("MY_FN", "my_fn"):
        out = sql.replace("My_Fn", name)
        assert refused(sql, out, "postgres", "upper", identifier_case) is not None


@pytest.mark.parametrize("keyword_case", ("upper", "lower"))
def test_a_body_lays_out(keyword_case):
    sql = ("CREATE FUNCTION f(a text) RETURNS text AS $$\nBEGIN\n"
           "  IF a IS DISTINCT FROM upper(a) THEN\n    RETURN trim(BOTH FROM lower(a));\n"
           "  END IF;\n  RETURN (SELECT substring(a FROM length(a)));\nEND\n"
           "$$ LANGUAGE plpgsql;\n")
    assert_laid_out(sql, "postgres", keyword_case)
