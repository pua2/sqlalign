"""DDL shapes from the 1.3.0 field reports that the renderer dropped or misplaced.

Each was caught by the safety net (a dropped `IF NOT EXISTS` reads as a
different tree) and passed through, so nothing was changed, but nothing was
formatted either.
"""
import pytest

from sqlalign.formatter import format_sql


def fmt(sql, dialect="postgres"):
    result = format_sql(sql, dialect)
    assert result.declines == (), result.warnings
    # Laid out, not merely cased from source by the census's fallback.
    assert result.outcomes == ("formatted",) * len(result.outcomes)
    assert format_sql(result.text, dialect).text == result.text, "not idempotent"
    return result.text


@pytest.mark.parametrize(("sql", "head"), [
    ("create table if not exists t (a int);\n", "CREATE TABLE IF NOT EXISTS t ("),
    ("create table if not exists x as select a from t;\n", "CREATE TABLE IF NOT EXISTS x AS"),
])
def test_if_not_exists_is_kept(sql, head):
    assert fmt(sql).startswith(head)


@pytest.mark.parametrize(("sql", "head"), [
    ("create temp table x as select a from t;\n", "CREATE TEMP TABLE x AS"),
    ("create temporary table x as select a from t;\n", "CREATE TEMPORARY TABLE x AS"),
    ("create temporary table x (a int);\n", "CREATE TEMPORARY TABLE x ("),
])
def test_temp_keeps_its_spelling(sql, head):
    assert fmt(sql).startswith(head)


def test_a_redshift_ctas_keeps_its_attributes_before_as():
    out = fmt("create temp table x diststyle key distkey(a) sortkey(b) as select a, b from t;\n",
              "redshift")
    assert out.startswith(
        "CREATE TEMP TABLE x\nDISTSTYLE KEY DISTKEY (a)\nSORTKEY (b)\nAS\nSELECT a\n")


def test_no_schema_binding_closes_the_view():
    out = fmt("create view v as select a from t with no schema binding;\n", "redshift")
    assert out == "CREATE VIEW v AS\nSELECT a\nFROM t\nWITH NO SCHEMA BINDING;\n"


def test_a_parenthesised_view_keeps_its_parentheses():
    out = fmt("create view v as (select a from t where b = 1);\n")
    assert out == "CREATE VIEW v AS (\n  SELECT a\n  FROM t\n  WHERE b = 1\n);\n"


@pytest.mark.parametrize("sql", [
    "select a from t x with (nolock) where b = 1;\n",
    "select a from t as x with (nolock) join u y with (nolock) on y.id = x.id;\n",
    "update t set a = 1 from t x with (nolock) where x.b = 2;\n",
])
def test_a_table_hint_goes_after_the_alias(sql):
    out = fmt(sql, "tsql")
    assert "x WITH (nolock)" in out and "WITH (nolock) x" not in out


def test_an_ssms_table_on_a_filegroup_is_no_longer_declined():
    """Laid out since #153 taught the bracketed type names (`[int]`)."""
    sql = ("CREATE TABLE [dbo].[t](\n\t[id] [int] NOT NULL,\n\t[name] [nvarchar](50) NULL\n"
           ") ON [PRIMARY]\n")
    result = format_sql(sql, "tsql")
    assert result.declines == () and result.outcomes == ("formatted",)
    assert result.text.endswith(")\nON [PRIMARY]\n")


def test_temp_is_read_from_the_statements_own_head():
    """A comment naming the other spelling must not answer for it."""
    out = fmt("/* create temporary table */\ncreate temp table x as select a from t;\n")
    assert "CREATE TEMP TABLE x AS" in out


def test_clauses_outside_a_parenthesised_view_decline_as_unsupported():
    """No layout for `AS ( query ) ORDER BY ...`: a plain decline, not one that
    reads as a sqlalign bug."""
    result = format_sql("create view v as (select a from t) order by a limit 1;\n")
    assert [d.kind for d in result.declines] == ["unsupported"]
