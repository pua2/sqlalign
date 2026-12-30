"""A comment on the row under a clause keyword, before the first item, is laid out as the same
comment written after the keyword (#532): only the row break differs."""
import pytest

from sqlalign.formatter import comments_equal, format_sql
from sqlalign.style import PRESETS, preset_style

DIALECTS = ["databricks", "postgres", "redshift", "snowflake", "tsql"]
CASES = ["upper", "lower", "capitalize", "preserve"]

# `{g}` is where the comment goes: between a clause keyword and its first item.
STATEMENTS = [
    "select{g}a, b from t;",
    "select distinct{g}a, b from t;",
    "select a, count(*) from t group by{g}a, b;",
    "select a from t order by{g}a, b;",
    "select a from t group by a having{g}count(*) > 1 and a > 2;",
    "select a from t where{g}a = 1 and b = 2;",
    "update t set{g}a = 1, b = 2 where x = 1;",
    "delete from t where{g}a = 1;",
    "select a from (select{g}b from t) s;",
    "with x as (select{g}b from t) select{g}b from x;",
    "select a from t union all select{g}b from u;",
    "select a from{g}t;",
]
BODIES = {
    "postgres": "create function f() returns int language plpgsql as $$\nbegin\n"
                "  select{g}a into x from t;\n  return x;\nend;\n$$;",
    "redshift": "create procedure p() as $$\nbegin\n  update t set{g}a = 1;\nend;\n$$"
                " language plpgsql;",
    "tsql": "create procedure p as\nbegin\n  select{g}a from t\nend\ngo",
}


def _source(dialect, gap):
    body = [BODIES[dialect]] if dialect in BODIES else []
    return "\n\n".join(s.replace("{g}", gap) for s in STATEMENTS + body) + "\n"


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("dialect", DIALECTS)
def test_the_row_under_the_keyword_lays_out_as_the_keywords_row(dialect, preset, case):
    style = preset_style(preset, keyword_case=case)
    one_row = format_sql(_source(dialect, " /* c */ "), dialect, style)
    under = format_sql(_source(dialect, "\n/* c */ "), dialect, style)
    assert not one_row.warnings
    assert not under.warnings
    assert under.text == one_row.text
    assert format_sql(under.text, dialect, style).text == under.text


@pytest.mark.parametrize("dialect", DIALECTS)
def test_the_reported_statement(dialect):
    result = format_sql("select\n/* c */ a, b from t\n", dialect)
    assert not result.warnings
    assert result.text.startswith("SELECT /* c */ a\n     , b\nFROM t")


def test_a_comment_after_the_keyword_still_goes_above_it():
    result = format_sql("select /* first */\n/* c */ a from t;\n", "postgres")
    assert not result.warnings
    assert result.text == "/* first */\nSELECT /* c */ a\nFROM t;\n"


@pytest.mark.parametrize(("source", "output"), [
    ("select\n/* c */ a, b", "select /* c */ a, b"),
    ("select distinct\n/* c */ a", "select distinct /* c */ a"),
    ("group by\n/* c */ a", "group by /* c */ a"),
    ("set\n/* c */ a = 1", "set /* c */ a = 1"),
    ("select\n\n   /* c */ a", "select /* c */ a"),
])
def test_guard_accepts_the_row_break_going(source, output):
    assert comments_equal(source, output, "postgres")


@pytest.mark.parametrize(("source", "output"), [
    ("select\n/* c */ a", "select /* c */ b"),                  # another item
    ("select\n/* c */ a", "where /* c */ a"),                   # another keyword
    ("select x from t where\n/* c */ x", "select /* c */ x from t where x"),   # another clause
    ("select a\n/* c */ b", "select a /* c */ b"),              # no keyword before it
    ("select a,\nfrom\n/* c */ b", "select a, /* c */\nfrom b"),
    ("join\n/* c */ u", "join /* c */ u"),                      # a join has no item rows
    ("select\n/* c */\na", "select /* c */ a"),                 # a row of its own joining
    ("select\n-- c\na", "select -- c a"),                       # it would swallow code
])
def test_guard_refuses_what_is_more_than_the_row_break(source, output):
    assert not comments_equal(source, output, "postgres")
