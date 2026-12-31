"""A comment inside each of many conditions: the statement is read once, not once for each
of them (#556)."""
import pytest

from sqlalign import sourcecase
from sqlalign.formatter import format_sql
from sqlalign.style import preset_style


def conditions(count: int) -> str:
    return "select x from t where " + " and ".join(
        f"(/* c */ a{n}) = c{n}" for n in range(count))


def items(count: int) -> str:
    return "select " + ", ".join(f"(/* c */ a{n} + 1) as c{n}" for n in range(count)) + " from t"


@pytest.mark.parametrize("sql", [conditions, items])
@pytest.mark.parametrize("name", ["content_words", "renders_from_source"])
def test_reads_of_the_whole_statement_do_not_grow(monkeypatch, sql, name):
    calls = []
    read = getattr(sourcecase, name)
    monkeypatch.setattr(sourcecase, name, lambda *args: calls.append(1) or read(*args))
    counts = []
    for size in (5, 40):
        calls.clear()
        assert not format_sql(sql(size), "postgres", preset_style("compact")).declines
        counts.append(len(calls))
    assert counts[0] == counts[1] and counts[0]


def test_one_source_for_one_statement():
    from sqlalign import sqlcache

    one, other = (sqlcache.parse_one(f"select {name} from t", read="postgres")
                  for name in ("a", "a"))
    first = sourcecase.shared_source(one, "postgres")
    assert sourcecase.shared_source(one, "postgres") is first
    assert sourcecase.shared_source(one, "redshift") is not first
    assert sourcecase.shared_source(other, "postgres").node is other
    assert first.cased("select a from t", "upper") == "SELECT a FROM t"
    assert first.cased("select a from t", "lower") == "select a from t"


@pytest.mark.parametrize("keyword_case", ["upper", "lower", "capitalize", "preserve"])
@pytest.mark.parametrize(("dialect", "sql", "kept"), [
    ("postgres", "SELECT Type(a /* c */) FROM t", "Type(a /* c */)"),
    ("postgres", "SELECT Schema(a /* c */), Percent(b /* c */) FROM t", "Percent(b /* c */)"),
    ("postgres", "SELECT Cube(a, -- low\n b) FROM t", "Cube(a, -- low"),
    ("postgres", "SELECT id FROM t WHERE Copy IS /* c */ NULL", "Copy "),
    ("databricks", "SELECT id FROM t WHERE Copy IS /* c */ NULL", "Copy "),
    ("tsql", "SELECT Copy FROM t WHERE Copy IS /* c */ NULL", "Copy "),
    ("snowflake", "SELECT TRIM(Both, /* c */ 'x') FROM t", "(Both, /* c */ 'x')"),
    ("snowflake", "SELECT a FROM t WHERE TRIM(Trailing, -- s\n '-') = 'a'", "(Trailing, -- s"),
    ("snowflake", "SELECT Rows(a /* c */) FROM t", "Rows(a /* c */)"),
    ("databricks", "SELECT Partition(a /* c */) FROM t", "Partition(a /* c */)"),
])
def test_a_name_in_a_kept_row_is_judged_in_its_statement(dialect, sql, kept, keyword_case):
    """The row alone reads as something else: `Type(a)` as a type, `Copy IS` as a command."""
    style = preset_style("compact", keyword_case=keyword_case)
    out = format_sql(sql, dialect, style)
    assert not out.warnings and kept in out.text
    assert format_sql(out.text, dialect, style).text == out.text


def test_a_keyword_in_a_kept_row_is_not_taken_for_a_name():
    sql = "select t.case from t where a = /**/ case when b then 1 end"
    out = format_sql(sql, "postgres", preset_style("compact"))
    assert not out.warnings and out.text.endswith("WHERE a = /**/ CASE WHEN b THEN 1 END")


def test_names_and_comments_are_kept():
    sql = ("select Last from T where (/* One */ Last) = 1 and (/* Two */ b) = 2 "
           "order by a nulls last")
    out = format_sql(sql, "postgres", preset_style("compact"))
    assert not out.declines
    assert "(/* One */ Last) = 1" in out.text and "(/* Two */ b) = 2" in out.text


@pytest.mark.parametrize("sql", [
    "select a -- one\n, b /* two */, c from t -- end",
    "select a from t; /* lead */ select b from u",
    "select a /* x */ /* y */, b from t where a = 1 -- z\n and b = 2",
])
def test_the_tokens_around_a_comment(sql):
    """The comment check finds a comment's neighbours by position; a second run agrees."""
    style = preset_style("compact")
    out = format_sql(sql, "postgres", style)
    assert not out.warnings and format_sql(out.text, "postgres", style).text == out.text


def test_a_comment_after_a_kept_one_trails_it():
    sql = ("select (/* k */ a) + 1 /* e */ /* f */, b from t "
           "where (/* c */ a) = 1 -- end\n and b = 2 /* last */")
    out = format_sql(sql, "postgres", preset_style("compact"))
    assert not out.warnings
    assert out.text == ("SELECT (/* k */ a) + 1 /* e */ /* f */\n     , b\nFROM t\n"
                        "WHERE (/* c */ a) = 1 -- end\n  AND b = 2 /* last */")
