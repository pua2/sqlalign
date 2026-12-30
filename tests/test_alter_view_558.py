"""`ALTER VIEW v AS <query>` is laid out as `CREATE VIEW v AS <query>` is (#558)."""
import re
from dataclasses import replace

import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import preset_style

PRESETS = ("compact", "dbt", "gitlab", "house", "river", "trailing")
QUERIES = (
    "select a, b from t where id in (select id from u where b = 1) and c = 2",
    "with q as (select 1 as a) select a from q",
    "select a from t union all select b from u",
    "-- why\nselect a, -- one\n b from t",
    "\n-- own row\nselect a from t where (/* kept */ a) = 1",
    "select a from t; ",
)


def laid_out(sql: str, dialect: str, style) -> str:
    result = format_sql(sql, dialect, style)
    assert not result.warnings and not result.declines, (sql, result.warnings)
    assert format_sql(result.text, dialect, style).text == result.text
    return result.text


def test_the_query_takes_its_rows():
    assert laid_out("alter view v as select a, b from t where c = 2", "tsql",
                    preset_style("compact")) == (
        "ALTER VIEW v AS\nSELECT a\n     , b\nFROM t\nWHERE c = 2")


@pytest.mark.parametrize("layout", ["hanging", "block"])
@pytest.mark.parametrize("preset", PRESETS)
@pytest.mark.parametrize("dialect", ["tsql", "databricks"])
@pytest.mark.parametrize("name", ["v", "dbo.v (x, y)"])
def test_as_create_view(name, dialect, preset, layout):
    style = replace(preset_style(preset), layout_style=layout)
    for query in QUERIES:
        altered, created = (laid_out(f"{verb} view {name} as {query}", dialect, style)
                            for verb in ("alter", "create"))
        assert re.sub("^alter", "create", altered, flags=re.I).lower() == created.lower()
        assert altered.count("\n") > 1


@pytest.mark.parametrize("query", [
    "select count(*) from (select distinct name from road)",
    "select (((select 2)) union select 2)",
])
def test_a_query_with_no_layout_keeps_the_row_it_had(query):
    """`CREATE VIEW` refuses these; an ALTER VIEW was printed on one row, and still is."""
    style = preset_style("compact")
    assert format_sql(f"create view v as {query}", "postgres", style).declines
    out = laid_out(f"alter view v as {query}", "postgres", style)
    assert "\n" not in out and out.startswith("ALTER VIEW v AS SELECT")


def test_a_comment_is_never_lost_on_one_row():
    sql = "alter view v as select count(*) /* n */ from (select distinct name from road)"
    result = format_sql(sql, "postgres", preset_style("compact"))
    assert result.text == sql
    # The reason named is the query's own, not that one row has no place for a comment.
    assert [d.reason for d in result.declines] == ["derived table: missing alias"]


@pytest.mark.parametrize("sql", ["alter view v rename to w;", "alter view v set (a = 1);"])
def test_other_actions_are_as_they_were(sql):
    assert "\n" not in format_sql(sql, "postgres", preset_style("compact")).text


def test_in_a_batch_of_a_script():
    out = laid_out("alter view v as select a, b from t\ngo\nselect 1\ngo\n", "tsql",
                   preset_style("compact"))
    assert out.startswith("ALTER VIEW v AS\nSELECT a\n     , b\nFROM t\n")
