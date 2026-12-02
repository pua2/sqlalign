"""Databricks CREATE FUNCTION (#198)."""
from sqlalign.formatter import format_sql
from sqlalign.style import Style

PY = ("create function py(x int) returns int language python as $$\n"
      "def f(v):\n    return v + 1\nreturn f(x)\n$$;\n")


def test_a_sql_function_is_laid_out():
    r = format_sql("create or replace function f(s string) returns string comment 'trims'"
                   " return trim(s);\n", "databricks")
    assert r.outcomes == ("formatted",)
    assert r.text == ("CREATE OR REPLACE FUNCTION f(s STRING)\nRETURNS STRING\n"
                      "COMMENT 'trims'\nRETURN TRIM(s);\n")


def test_a_python_body_is_kept_byte_for_byte():
    for style in (Style(), Style(keyword_case="lower")):
        r = format_sql(PY, "databricks", style)
        assert r.outcomes == ("formatted",)
        assert "$$\ndef f(v):\n    return v + 1\nreturn f(x)\n$$;\n" in r.text


def test_an_unmodelled_clause_still_declines():
    sql = "create function g(x int) returns int deterministic return x;\n"
    r = format_sql(sql, "databricks")
    assert r.text == sql
    assert [d.reason for d in r.declines] == ["CREATE FUNCTION property: StabilityProperty"]
