"""Databricks INSERT OVERWRITE and INSERT INTO TABLE (#197)."""
import pytest

from sqlalign.formatter import format_sql


@pytest.mark.parametrize(("written", "verb"), [
    ("insert overwrite table t", "INSERT OVERWRITE TABLE t"),
    ("insert overwrite t", "INSERT OVERWRITE t"),
    ("insert into table t", "INSERT INTO TABLE t"),
    ("insert into t", "INSERT INTO t"),
])
def test_insert_verb_as_written(written, verb):
    r = format_sql(f"{written} select a, b from s where x = 1;\n", "databricks")
    assert r.outcomes == ("formatted",)
    assert r.text.startswith(verb + "\nSELECT a\n")


def test_insert_overwrite_with_a_partition():
    r = format_sql("insert overwrite table t partition (d = '2024') select a from s;\n",
                   "databricks")
    assert r.outcomes == ("formatted",)
    assert r.text.startswith("INSERT OVERWRITE TABLE t PARTITION (d = '2024')\nSELECT a")
