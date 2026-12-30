"""A comment between `SELECT` and `DISTINCT` is a comment after the keyword (#544), a T-SQL
column named like a kind of object can be dropped, and a row of comments is read in no time."""
import time

import pytest

from sqlalign import splitter
from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, preset_style

DIALECTS = ["databricks", "postgres", "redshift", "snowflake", "tsql"]
STATEMENTS = [
    "select{g}distinct a, b from t;",
    "with x as (select{g}distinct a, b from t) select * from x;",
    "insert into z (a, b) select{g}distinct a, b from t;",
]


def _format(sql, dialect, preset="compact"):
    result = format_sql(sql, dialect, preset_style(preset))
    assert format_sql(result.text, dialect, preset_style(preset)).text == result.text
    return result


@pytest.mark.parametrize("gap", [" -- c\n", "\n-- c\n"])
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("dialect", DIALECTS)
def test_a_comment_before_distinct_is_laid_out(dialect, preset, gap):
    # Inside another statement, a comment ending the `SELECT` row has no row of its own in
    # the presets that open the list below `SELECT`: 1.7.0 left those as written too.
    below = preset in ("dbt", "gitlab") and not gap.startswith("\n")
    for statement in STATEMENTS[:1] if below else STATEMENTS:
        result = _format(statement.replace("{g}", gap), dialect, preset)
        assert not result.warnings, statement
        assert result.text.count("-- c") == 1


@pytest.mark.parametrize("gap", [" -- c\n", "\n-- c\n"])
@pytest.mark.parametrize("dialect", DIALECTS)
def test_it_reads_like_the_comment_after_distinct(dialect, gap):
    before = _format(f"select{gap}distinct a, b from t;", dialect).text
    assert before == _format(f"select distinct{gap}a, b from t;", dialect).text
    assert before.split("\n")[0].strip() == "-- c"


def test_distinct_on_keeps_its_list():
    sql = _format("select -- c\ndistinct on (a, b) a, b from t;", "postgres").text
    assert "SELECT DISTINCT ON (a, b) a" in sql


@pytest.mark.parametrize("name", ["Search", "Type", "Role", "Queue", "Contract", "Service, Y"])
@pytest.mark.parametrize("end", [";", "", " -- c", "\ngo"])
def test_a_column_named_like_a_kind_of_object_is_dropped(name, end):
    sql = _format(f"alter table t drop {name}{end}\n", "tsql").text
    assert sql.startswith(f"ALTER TABLE t DROP {name}")


@pytest.mark.parametrize("drop", ["drop table x", "drop type x", "drop role x, y"])
def test_a_drop_of_an_object_still_starts_a_statement(drop):
    sql = f"alter table t add c int\n{drop};\n"
    assert len(splitter.split_statements(sql, "tsql")) == 2


@pytest.mark.parametrize("sql", ["with " + "/* a */ " * 60 + "x y;",
                                 "select * from (" + "/* a */ " * 60 + "x y);",
                                 "with " + "-" * 80 + "\n(nolock);",
                                 "select * from ( " + "-" * 80 + "\nx join y on a = b) z;"])
def test_a_row_of_comments_is_read_in_no_time(sql):
    start = time.perf_counter()
    format_sql(sql, "tsql")
    assert time.perf_counter() - start < 5
