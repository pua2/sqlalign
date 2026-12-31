"""A `CREATE` cut off mid-statement on Redshift is declined like on every dialect (#477).

`carried` looks for `PROCEDURE` after `CREATE [OR REPLACE]`; a statement that ends there
has no token to look at."""
import pytest

from sqlalign.formatter import format_sql

DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")
CUTS = sorted({" ".join(words[:k])
               for words in (text.split() for text in (
                   "create external table s.t (a int)",
                   "create external schema s from data catalog",
                   "create or replace procedure p()",
                   "create temp table t (a int)"))
               for k in range(1, len(words) + 1)})


@pytest.mark.parametrize("statement", ["create", "create or replace", "CREATE OR REPLACE ;"])
def test_redshift_declines_it_by_the_same_name_as_postgres(statement):
    sql = f"select   a from t;\n{statement}\n"
    result, other = format_sql(sql, "redshift"), format_sql(sql, "postgres")
    assert result.text == other.text == f"SELECT a\nFROM t;\n{statement}\n"
    assert result.warnings == other.warnings
    assert [(d.kind, d.reason) for d in result.declines] == [
        ("unsupported", "unparsed statement")]


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("statement", CUTS)
def test_a_cut_off_create_is_no_error(dialect, statement):
    for tail in ("\n", " ;\n"):
        result = format_sql(f"select   a from t;\n{statement}{tail}", dialect)
        assert result.text.startswith("SELECT a\nFROM t;\n"), result.text
        assert not any("internal formatter error" in w for w in result.warnings)
