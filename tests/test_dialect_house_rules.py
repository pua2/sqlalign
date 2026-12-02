"""House rules shared by Snowflake and Databricks (#165).

These call the formatter's internal entry point. Each case asserts the
statement was laid out (`formatted`): a respelling would be caught by the
census and fall back to `cased`, which still returns tidy-looking text.
"""
import pytest

from sqlalign import formatter
from sqlalign.casing import render_style
from sqlalign.style import HOUSE

NEW = ("snowflake", "databricks")


def _format(sql, dialect):
    with render_style(HOUSE):
        return formatter._format_all(sql, dialect, HOUSE)


@pytest.mark.parametrize("dialect", NEW)
def test_date_trunc_unit_keeps_its_case(dialect):
    r = _format("select date_trunc('month', ts) from t;\n", dialect)
    assert r.outcomes == ("formatted",)
    assert "DATE_TRUNC('month', ts)" in r.text


@pytest.mark.parametrize("dialect", NEW)
@pytest.mark.parametrize("written", ["current_timestamp", "current_timestamp()"])
def test_current_timestamp_as_written(dialect, written):
    r = _format(f"select {written} from t;\n", dialect)
    assert r.outcomes == ("formatted",)
    assert r.text.startswith(f"SELECT {written.upper()}\n")


@pytest.mark.parametrize(("sql", "shown"), [
    ("select round(x::numeric, 2) from t;\n", "x::NUMERIC,"),
    ("select cast(y as decimal) from t;\n", "AS DECIMAL)"),
    ("select cast(y as number(10, 2)) from t;\n", "AS NUMBER(10, 2))"),
])
def test_snowflake_bare_numeric_gains_no_default_precision(sql, shown):
    r = _format(sql, "snowflake")
    assert r.outcomes == ("formatted",)
    assert shown in r.text


@pytest.mark.parametrize("dialect", NEW)
def test_a_comment_naming_the_call_form_does_not_count(dialect):
    r = _format("-- was current_timestamp()\nselect current_timestamp from t;\n", dialect)
    assert r.outcomes == ("formatted",)
    assert "SELECT CURRENT_TIMESTAMP\n" in r.text


@pytest.mark.parametrize("dialect", [*NEW, "postgres", "tsql"])
def test_redshift_table_attributes_decline_cleanly(dialect):
    """Every dialect parses DISTKEY/SORTKEY, but only Redshift's generator
    prints them; the others raised ValueError, an internal-error decline."""
    r = _format("create table t (a int) diststyle key distkey (a) sortkey (a, b);\n", dialect)
    assert r.outcomes == ("verbatim",) or not r.outcomes
    assert [d.kind for d in r.declines] == ["unsupported"]
    assert "outside Redshift" in r.declines[0].reason


@pytest.mark.parametrize("dialect", NEW)
@pytest.mark.parametrize("written", ["current_date", "current_date()"])
def test_current_date_as_written(dialect, written):
    r = _format(f"select {written} from t;\n", dialect)
    assert r.outcomes == ("formatted",)
    assert r.text.startswith(f"SELECT {written.upper()}\n")


def test_databricks_date_sub_stays_date_sub():
    r = _format("select date_sub(current_date(), 7) from t;\n", "databricks")
    assert r.outcomes == ("formatted",)
    assert "DATE_SUB(CURRENT_DATE(), 7)" in r.text


@pytest.mark.parametrize(("written", "shown"), [
    ("interval 1 hour", "INTERVAL 1 HOUR"),
    ("interval '2' day", "INTERVAL '2' DAY"),
])
def test_databricks_interval_number_keeps_its_quoting(written, shown):
    r = _format(f"select a from t where b > current_timestamp() - {written};\n", "databricks")
    assert r.outcomes == ("formatted",)
    assert shown in r.text


def test_bare_interval_numbers_drop_a_value_also_written_quoted():
    from sqlalign.casing import _bare_interval_numbers

    sql = "select interval 1 hour, interval '1' day, interval 3 day"
    assert _bare_interval_numbers(sql, "databricks") == {"3"}
