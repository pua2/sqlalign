"""String literals keep the quotes the author used under Snowflake and
Databricks (#171). These call the formatter's internal entry point and
assert the statement was laid out."""
import dataclasses

import pytest

from sqlalign import formatter, keywordcase
from sqlalign.casing import render_style
from sqlalign.style import HOUSE

LOWER = dataclasses.replace(HOUSE, keyword_case="lower")


def _format(sql, dialect, style=HOUSE):
    with render_style(style):
        return formatter._format_all(sql, dialect, style)


@pytest.mark.parametrize("style", [HOUSE, LOWER])
@pytest.mark.parametrize(("dialect", "literal"), [
    ("snowflake", "$$Hello World$$"),
    ("databricks", '"Hello World"'),
    ("databricks", '"it\\"s"'),
    ("databricks", 'r"a\\b"'),
    ("databricks", "R'q'"),
])
def test_literal_keeps_its_quotes(dialect, literal, style):
    r = _format(f"select {literal} as g, a from t;\n", dialect, style)
    assert r.outcomes == ("formatted",)
    if literal[0] in "rR":                    # the raw prefix follows keyword_case
        literal = (literal[0].upper() if style is HOUSE else literal[0].lower()) + literal[1:]
    assert f" {literal} " in r.text


def test_a_value_written_two_ways_keeps_both():
    """Each literal is printed in its own quotes, not one looked up by the value."""
    r = _format("select \"a\", 'a' from t;\n", "databricks")
    assert r.outcomes == ("formatted",)
    assert '"a"' in r.text and "'a'" in r.text


def test_lower_keyword_case_leaves_a_snowflake_dollar_string_alone():
    assert keywordcase.apply("SELECT $$Hi There$$", set(), "lower", "snowflake") == \
        "select $$Hi There$$"


def test_lower_keyword_case_still_cases_a_postgres_body():
    out = keywordcase.apply("SELECT $$ SELECT 1 $$", set(), "lower", "postgres")
    assert out == "select $$ select 1 $$"


def test_postgres_strings_are_untouched_by_the_mixin():
    r = _format("select e'a\\nb', 'x' from t;\n", "postgres")
    assert r.outcomes == ("formatted",)
    assert "E'a\\nb'" in r.text         # the prefix follows keyword_case


def test_quoted_spellings_offers_only_unambiguous_values():
    from sqlalign.spelling import quoted_spellings

    assert quoted_spellings("select \"a\", 'a', \"b\", 'c'", "databricks") == {"b": '"b"'}
    # Two spellings, neither of them `'...'`: still neither is offered.
    assert quoted_spellings('select "a", r"a"', "databricks") == {}
    # A prefixed literal counts as a spelling too: `N$$abc$$` would be one name.
    assert quoted_spellings("select N'abc', $$abc$$", "snowflake") == {}
