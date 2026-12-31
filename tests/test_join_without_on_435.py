"""A `LEFT`, `RIGHT` or `FULL JOIN` with no `ON` or `USING` is declined by name,
not reported as a sqlalign bug."""

import re

import pytest

from sqlalign import formatter
from sqlalign.formatter import format_sql
from sqlalign.style import Style

DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")


def _report(sql, dialect, **style):
    return format_sql(sql, dialect=dialect, style=Style(**style))


def _declines(report):
    return [(d.kind, d.reason) for d in report.declines]


# Databricks reads a join with no condition as `ON TRUE` and keeps it cased only.
@pytest.mark.parametrize("dialect", [d for d in DIALECTS if d != "databricks"])
@pytest.mark.parametrize("join", ["left join", "right join", "full join"])
@pytest.mark.parametrize("statement", [
    "select a.x, b.y from a {join} b;",
    "select a.x from a {join} b where a.x = 1;",
    "select a.x from a {join} b join c on b.x = c.x;",
    "select a.x from a {join} (select 1 as y) t;",
    "update a set x = 1 from a {join} b;",
])
def test_a_side_join_with_no_condition_is_named(dialect, join, statement):
    sql = statement.format(join=join)
    report = _report(sql, dialect)
    reason = f"{join.upper()} without ON or USING"
    # Snowflake's `ON` is optional, and a later join's `ON` can be this one's.
    kind = "unsupported" if dialect == "snowflake" or " on " in statement else "invalid"
    assert report.text.strip() == sql
    assert _declines(report) == [(kind, reason)]
    assert report.warnings[0].startswith(
        f"line 1: unsupported construct ({reason}), passed through: ")
    assert "sqlalign bug" not in report.warnings[0]


@pytest.mark.parametrize("case", ["lower", "capitalize", "preserve"])
def test_the_reason_is_the_same_in_every_keyword_case(case):
    report = _report("select a.x from a left join b;", "postgres", keyword_case=case)
    assert _declines(report) == [("invalid", "LEFT JOIN without ON or USING")]


def test_a_tsql_join_hint_is_named_with_the_join():
    report = _report("select a.x from a left hash join b;", "tsql")
    assert _declines(report) == [("invalid", "LEFT HASH JOIN without ON or USING")]


@pytest.mark.parametrize("dialect,sql", [
    *[(d, f"select a.x from a {join} b;") for d in DIALECTS
      for join in ("cross join", "natural join", "natural left join")],
    *[(d, "select a.x from a left join b using (x);") for d in DIALECTS],
    *[(d, "select a.x from a left join b on a.x = b.x;") for d in DIALECTS],
    *[(d, "select a.x from a, b;") for d in DIALECTS if d != "databricks"],
    ("tsql", "select a.x from a cross apply f(a.x) t;"),
    ("tsql", "select a.x from a outer apply f(a.x) t;"),
    ("snowflake", "select a.x from a, lateral (select 1) t;"),
    ("postgres", "select a.x from a, lateral (select 1) t;"),
    # No side: main lays these out although no dialect accepts them.
    ("tsql", "select a.x from a inner join b;"),
    ("postgres", "select a.x from a left outer join b;"),
])
def test_joins_that_need_no_condition_still_lay_out(dialect, sql):
    report = _report(sql, dialect)
    assert _declines(report) == []
    assert report.text != sql


@pytest.mark.parametrize("join", ["left join", "right join", "full join", "inner join"])
def test_a_renderer_that_drops_on_is_still_a_sqlalign_bug(monkeypatch, join):
    render = formatter._format_statement

    def drop_on(stmt, dialect, style):
        text = render(stmt, dialect, style)
        assert "a.x = b.x" in text
        return re.sub(r"\s+ON\s+a\.x = b\.x", "", text)

    monkeypatch.setattr(formatter, "_format_statement", drop_on)
    report = _report(f"select a.x from a {join} b on a.x = b.x;", "postgres")
    assert _declines(report) == [("safety", "output would differ semantically")]
    assert "a sqlalign bug, please report" in report.warnings[0]


@pytest.mark.parametrize("sql,expected", [
    ("select case when exists (select 1 from b left join c) then 1 else 0 end as k from a;",
     "SELECT CASE WHEN EXISTS (SELECT 1 FROM b LEFT JOIN c) THEN 1 ELSE 0 END AS k FROM a;"),
    ("select case when a.x in (select b.x from b right join c) then 1 else 0 end as k from a;",
     "SELECT CASE WHEN a.x IN (SELECT b.x FROM b RIGHT JOIN c) THEN 1 ELSE 0 END AS k FROM a;"),
])
def test_a_subquery_in_a_case_keeps_the_join_and_lays_out(sql, expected):
    """The CASE layout prints a subquery it cannot lay out on one line, side and all."""
    report = _report(sql, "postgres")
    assert _declines(report) == []
    assert " ".join(report.text.split()) == expected
    assert _report(report.text, "postgres").text == report.text


def test_a_renderer_that_drops_the_side_is_still_a_sqlalign_bug(monkeypatch):
    render = formatter._format_statement

    def drop_side(stmt, dialect, style):
        text = render(stmt, dialect, style)
        assert "LEFT JOIN" in text
        return text.replace("LEFT JOIN", "JOIN")

    monkeypatch.setattr(formatter, "_format_statement", drop_side)
    report = _report("select a.x from a left join b on a.x = b.x;", "postgres")
    assert _declines(report) == [("safety", "output would differ semantically")]
    assert "a sqlalign bug, please report" in report.warnings[0]
