"""Databricks CREATE TABLE attributes (#181), one per line in the order
written. These call the formatter's internal entry point and assert the
statement was laid out."""
import pytest

from sqlalign import formatter
from sqlalign.casing import render_style
from sqlalign.style import HOUSE


def _format(sql, dialect="databricks"):
    with render_style(HOUSE):
        return formatter._format_all(sql, dialect, HOUSE)


def test_using_and_partitioned_by():
    r = _format("create table if not exists t (id bigint, name string) "
                "using delta partitioned by (id);\n")
    assert r.outcomes == ("formatted",)
    assert r.text.endswith(")\nUSING delta\nPARTITIONED BY (id);\n")


def test_every_attribute_in_the_order_written():
    r = _format("create table t (id bigint) comment 'c' tblproperties ('a'='b', 'x'='y') "
                "partitioned by (id) using delta location '/x' cluster by (id);\n")
    assert r.outcomes == ("formatted",)
    assert r.text.endswith(")\nCOMMENT 'c'\nTBLPROPERTIES ('a'='b', 'x'='y')\n"
                           "PARTITIONED BY (id)\nUSING delta\nLOCATION '/x'\nCLUSTER BY (id);\n")


@pytest.mark.parametrize("attr", ["comment 'orders(v2)'", "location 's3://b/p(1)'",
                                  "comment 'stand BY(me)'"])
def test_a_paren_inside_a_string_attribute_is_left_alone(attr):
    r = _format(f"create table t (id bigint) {attr};\n")
    assert r.outcomes == ("formatted",)
    assert attr.split(" ", 1)[1] in r.text


def test_ctas_with_attributes():
    r = _format("create or replace table t using delta partitioned by (d) as "
                "select d, count(*) as n from s group by d;\n")
    assert r.outcomes == ("formatted",)
    assert r.text.startswith("CREATE OR REPLACE TABLE t\nUSING delta\nPARTITIONED BY (d)\nAS\n")


@pytest.mark.parametrize("dialect", ["postgres", "redshift", "snowflake"])
def test_other_dialects_do_not_lay_these_out(dialect):
    """`LOCATION` and the rest are Databricks's: elsewhere they are not laid
    out (without the dialect gate, Postgres and Redshift laid out `LOCATION`)."""
    r = _format("create table t (id int) location '/x';\n", dialect)
    assert "formatted" not in r.outcomes


def test_an_unmodelled_attribute_still_declines():
    r = _format("create table t (a int) using parquet options ('path' '/x');\n")
    assert [d.kind for d in r.declines] == ["unsupported"]


def test_stored_as_declines_explicitly():
    """A Hive SerDe table: printing it as `USING` would make another table."""
    r = _format("create table t (a int) stored as parquet;\n")
    assert [(d.kind, d.reason) for d in r.declines] == [
        ("unsupported", "table property: STORED AS")]
