"""One type spelled two ways in a statement keeps each spelling (#187)."""
import pytest

from sqlalign.formatter import format_sql


@pytest.mark.parametrize(("dialect", "sql", "shown"), [
    ("postgres", "create table t (b decimal(10, 2), c numeric, d int, e integer);\n",
     ["b DECIMAL(10, 2)", "c NUMERIC", "d INT", "e INTEGER"]),
    ("redshift", "select cast(a as int), cast(b as integer) from t;\n",
     ["CAST(a AS INT)", "CAST(b AS INTEGER)"]),
    ("tsql", "create table t ([a] [int], b integer, c decimal(5,2), d numeric);\n",
     ["[a] [int]", "b   INTEGER", "c   DECIMAL(5, 2)", "d   NUMERIC"]),
    ("postgres", "select a::timestamp with time zone, b::timestamptz from t;\n",
     ["a::TIMESTAMP WITH TIME ZONE", "b::TIMESTAMPTZ"]),
    # The spelling is the ARRAY's element type, not the ARRAY.
    ("postgres", "select a::int[], b::integer[] from t;\n", ["a::INT[]", "b::INTEGER[]"]),
])
def test_each_spelling_is_kept(dialect, sql, shown):
    r = format_sql(sql, dialect)
    assert r.outcomes == ("formatted",)
    for piece in shown:
        assert piece in r.text
