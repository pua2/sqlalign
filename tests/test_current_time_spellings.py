"""The current-timestamp functions print as written (#199): NOW(), GETDATE(),
SYSTIMESTAMP() and the rest are one node in sqlglot."""
import pytest

from sqlalign.casing import _written_current_time
from sqlalign.formatter import format_sql


@pytest.mark.parametrize(("dialect", "written"), [
    ("postgres", "now()"), ("postgres", "current_timestamp"),
    ("redshift", "getdate()"),
    ("snowflake", "getdate()"), ("snowflake", "systimestamp()"),
    ("databricks", "now()"), ("databricks", "current_timestamp()"),
    ("tsql", "getdate()"), ("tsql", "sysdatetime()"),
])
def test_current_time_as_written(dialect, written):
    r = format_sql(f"select {written}, x from t;\n", dialect)
    assert r.outcomes == ("formatted",)
    assert r.text.startswith(f"SELECT {written.upper()}\n")


def test_two_spellings_each_print_as_written():
    r = format_sql("select current_timestamp(), getdate() from t;\n", "snowflake")
    assert r.outcomes == ("formatted",)
    assert r.text == "SELECT CURRENT_TIMESTAMP()\n     , GETDATE()\nFROM t;\n"


def test_two_call_spellings_offer_neither():
    assert _written_current_time("select now(), getdate() from t", "redshift") is None


def test_a_column_named_now_is_not_a_spelling():
    assert _written_current_time("select now, now() from t", "postgres") == "NOW()"
    assert _written_current_time("select now from t", "postgres") is None


def test_a_table_named_now_is_not_a_call():
    sql = "insert into now (a) values (current_timestamp)"
    assert _written_current_time(sql, "postgres") == "CURRENT_TIMESTAMP"
    assert _written_current_time('select "now"() from t', "postgres") is None
