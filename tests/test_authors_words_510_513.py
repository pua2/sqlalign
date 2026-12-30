"""A call's own words and a `MERGE` target's order print as written (#510, #513).

sqlglot prints `EXTRACT(part FROM x)` as `DATE_PART(part, x)` in Snowflake and
`SUBSTRING(x FROM n FOR m)` with commas, and prints a T-SQL table's alias before
its hint, where a `MERGE` target writes the hint first. The token guard declined
each statement whole.
"""
import re
import time

import pytest
import sqlglot

from sqlalign import sqlcache, tokenguard
from sqlalign.casing import parse_dialect, render_expr
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, PRESETS, preset_style

DIALECTS = ["databricks", "postgres", "redshift", "snowflake", "tsql"]
CASES = ["upper", "lower", "capitalize", "preserve"]


def laid_out(sql, dialect, style=HOUSE):
    result = format_sql(sql, dialect, style)
    assert not result.declines, result.warnings
    assert format_sql(result.text, dialect, style).text == result.text, "not a fixed point"
    return result.text


def words(text):
    return "".join(text.split()).casefold()


# Each call with the dialects sqlglot reads it in.
CALLS = {
    "extract(year from d)": DIALECTS,
    "extract(epoch from a - b)": DIALECTS,
    "extract(yr from d)": DIALECTS,
    "extract('year' from d)": DIALECTS,
    'extract("year" from d)': DIALECTS,
    "extract(year, d)": DIALECTS,
    "date_part('year', d)": DIALECTS,
    'date_part("year", d)': ["postgres", "redshift", "snowflake"],
    "substring(a from 1 for 2)": DIALECTS,
    "substring(a from 2)": DIALECTS,
    "substring(a for 2)": DIALECTS,
    "substring(a, 1, 2)": DIALECTS,
    "substr(a, 1, 2)": DIALECTS,
    "substr(a from 1 for 2)": ["databricks", "snowflake"],
    "trim(leading 'x' from y)": ["databricks", "postgres", "redshift", "tsql"],
    "trim(both 'x' from y)": ["databricks", "postgres", "redshift", "tsql"],
    "trim(both from y)": ["databricks", "postgres", "redshift", "tsql"],
    "trim(trailing from y)": ["databricks", "postgres", "redshift", "tsql"],
    "trim('x' from y)": ["databricks", "postgres", "redshift", "tsql"],
    "trim(y, 'x')": DIALECTS,
    "position('a' in b)": DIALECTS,
    "position(a, b)": DIALECTS,
    "strpos(a, 'x')": ["postgres", "redshift", "tsql"],
    "charindex('x', a)": DIALECTS,
    "instr(a, 'x')": ["postgres", "redshift", "tsql"],
    "overlay(a placing b from 1 for 2)": DIALECTS,
    "substring(substring(a from 2) from 1 for 3)": DIALECTS,
    "extract(day from substring(a from 1 for 2))": DIALECTS,
    "position(substring(a from 2) in trim(b))": DIALECTS,
}


@pytest.mark.parametrize("call,dialect", [(c, d) for c, ds in CALLS.items() for d in ds])
def test_a_call_keeps_its_words(call, dialect):
    out = laid_out(f"select {call} as c from t where e = 1;\n", dialect)
    assert words(call) in words(out)
    assert "\n" in out.rstrip()


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("dialect", ["databricks", "snowflake", "tsql"])
def test_every_preset_and_keyword_case(dialect, case, preset):
    sql = ("Select Extract(Year From d) As y, Substring(a From 1 For 2) As s, "
           "Position('A' In b) As p From t;\n")
    out = laid_out(sql, dialect, preset_style(preset, keyword_case=case))
    assert "extract(yearfromd)" in words(out)
    assert "substring(afrom1for2)" in words(out)
    assert "'A'" in out


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("dialect", ["snowflake", "tsql"])
def test_a_part_sqlglot_reads_as_another_word_keeps_its_letters(dialect, case):
    out = laid_out("select extract(yr from d) as y from t;\n", dialect,
                   preset_style("house", keyword_case=case))
    assert "(yr " in out


@pytest.mark.parametrize("call,dialect", [
    ("substring('from' from 2)", "snowflake"),
    ("position('in' in b)", "snowflake"),
    ("position(leading in b)", "snowflake"),
    ("substring(both from 2)", "tsql"),
])
def test_a_word_that_is_an_argument_is_no_separator(call, dialect):
    assert call.casefold() in laid_out(f"select {call} as c from t;\n", dialect,
                                       preset_style("house", keyword_case="preserve")).casefold()


def test_a_built_in_argument_printed_in_capitals_is_still_in_order():
    out = laid_out("select substring(quotename(a) from 1 for 2) as c from t;\n", "tsql")
    assert "SUBSTRING(QUOTENAME(a) FROM 1 FOR 2)" in out


def test_the_commas_are_spaced_as_elsewhere():
    out = laid_out("select substring(a, 1, 2) as c from t;\n", "postgres")
    assert "SUBSTRING(a, 1, 2)" in out


def test_a_call_printed_in_its_own_words_keeps_the_comment_on_it():
    node = sqlglot.parse_one("select extract(year from d) /* c */",
                             read=parse_dialect("postgres")).expressions[0]
    assert render_expr(node, "postgres") == "EXTRACT(YEAR FROM d) /* c */"


@pytest.mark.parametrize("dialect", ["snowflake", "tsql"])
def test_a_unit_takes_the_keyword_case(dialect):
    out = laid_out("select extract(week from d) as w from t;\n", dialect)
    assert "EXTRACT(WEEK FROM d)" in out
    assert "DATEPART(YY, d)" in laid_out("select datepart(yy, d) as y from t;\n", "tsql")


def test_the_ticket_statement_is_laid_out():
    sql = ("select a.customer_id, extract(year from b.order_date) as yr, count(*) as n "
           "from orders b join customers a on a.id = b.customer_id group by 1, 2;\n")
    out = laid_out(sql, "snowflake")
    assert "EXTRACT(YEAR FROM b.order_date) AS yr" in out
    assert "\nJOIN customers a ON a.id = b.customer_id" in out


@pytest.mark.parametrize("call", ["date_part(year, d)", "date_part('year', d)",
                                  "substring(a, 1, 2)", "substr(a, 2)"])
def test_the_comma_form_keeps_its_commas(call):
    out = laid_out(f"select {call} as c from t;\n", "snowflake")
    assert words(call) in words(out)


@pytest.mark.parametrize("dialect", DIALECTS)
def test_comments_between_the_words_stay(dialect):
    sql = "select substring(a /* b */ from 1 /* c */ for 2) as s from t;\n"
    out = format_sql(sql, dialect).text
    assert words(out) == words(sql)


@pytest.mark.parametrize("sql,dialect", [
    ("select a from t where a in (select substring(b from 1 for 2) from u -- why\n);\n",
     "snowflake"),
    ("begin\n  select extract(year from d) from t;\nend\n", "tsql"),
    ("create function f() returns int language plpgsql as $$\nbegin\n"
     "  select substring(a, 1, 2) into x from t;\n  return x;\nend;\n$$;\n", "postgres"),
])
def test_kept_text_blocks_and_bodies(sql, dialect):
    out = laid_out(sql, dialect)
    assert words(out) == words(sql)


@pytest.mark.parametrize("sql,broken", [
    ("select extract(year from d) from t;", "select extract(month from d) from t;"),
    ("select extract(year from d) from t;", "select extract(year, d) from t;"),
    ("select extract(year from d) from t;", "select date_part(year, d) from t;"),
    ("select substring(a from 1 for 2) from t;", "select substring(a, 1, 2) from t;"),
    ("select substring(a from 1 for 2) from t;", "select substring(a for 1 from 2) from t;"),
    ("select substring(a from 1 for 2) from t;", "select substr(a from 1 for 2) from t;"),
    ("select substring(a from 1 for 2) from t;", "select substring(a from 1) from t;"),
    ("select position('a' in b) from t;", "select position(b in 'a') from t;"),
])
def test_the_guard_refuses_a_changed_word(sql, broken):
    assert tokenguard.first_change(sql, broken, "snowflake", HOUSE,
                                   _trees(sql, "snowflake"))


def _trees(sql, dialect):
    return sqlglot.parse(sql, read=parse_dialect(dialect))


@pytest.mark.parametrize("call,dialect,depth", [
    # Postgres prints this one as a `CASE` over copies of its arguments, three to a
    # level, so a shallower nest shows the cost.
    ("charindex('x', {}, 1)", "postgres", 10),
    ("substring({} from 1 for 2)", "snowflake", 20),
    ("substring({} from 1 for 2)", "tsql", 20),
    ("substring({} from 1 for 2)", "databricks", 20),
    ("extract(year from {})", "snowflake", 20),
    ("substring({}, 1, 2)", "postgres", 20),
    ("trim({}, 'x')", "postgres", 20),
    ("ltrim({}, 'x')", "databricks", 20),
    ("ltrim({}, 'x')", "snowflake", 17),
])
def test_nested_calls_do_not_cost_two_to_the_depth(call, dialect, depth):
    nested = "a"
    for _ in range(depth):
        nested = call.format(nested)
    started = time.monotonic()
    format_sql(f"select {nested} as c from t;\n", dialect)
    # Under 0.2 s; printing each level's arguments again takes from seconds to minutes.
    assert time.monotonic() - started < 5


@pytest.mark.parametrize("call,dialect", [
    ("position(f(x) in F(x))", "snowflake"),
    ("position(F(x) in f(x))", "postgres"),
    ("charindex(f(x), F(x))", "postgres"),
    ("trim(F(x), f(x))", "databricks"),
    ("substring(Ab from aB for AB)", "snowflake"),
    ("position(@v in @V)", "tsql"),
])
def test_arguments_that_differ_only_in_case_keep_their_order(call, dialect):
    out = laid_out(f"select {call} as c, b from t;\n", dialect)
    assert "".join(call.split()).replace("position", "POSITION").replace(
        "charindex", "CHARINDEX").replace("trim", "TRIM").replace(
        "substring", "SUBSTRING").replace("from", "FROM").replace("for", "FOR").replace(
        "in", "IN") in "".join(out.split())


# ---- #513: a MERGE target's hint before its alias ---------------------------

MERGES = [
    "merge into t with (holdlock) as x using s on x.a = s.a when matched then delete;",
    "merge t with (holdlock) as x using s on x.a = s.a when matched then delete;",
    "merge into dbo.[T] with (holdlock, index(ix)) as x using s on x.a = s.a "
    "when matched then update set x.b = s.b when not matched then insert (a) values (s.a);",
    "merge into t with (updlock, serializable) as [x] using s as y with (nolock) "
    "on [x].a = y.a when matched then delete;",
    "with c as (select 1 as a) merge into t with (holdlock) as x using c on x.a = c.a "
    "when matched then delete;",
]


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("sql", MERGES)
def test_a_merge_keeps_hint_then_alias(sql, case, preset):
    out = laid_out(sql + "\n", "tsql", preset_style(preset, keyword_case=case))
    assert words(out) == words(sql)


@pytest.mark.parametrize("wrap", ["begin\n{}\nend\n",
                                  "create procedure p as\nbegin\n{}\nend\n"])
def test_a_merge_in_a_block(wrap):
    out = laid_out(wrap.format(MERGES[0]), "tsql")
    assert "MERGE INTO t WITH (holdlock) AS x" in out


@pytest.mark.parametrize("sql", [
    "merge into t as x with (holdlock) using s on x.a = s.a when matched then delete;",
    "update x set a = 1 from t as x with (nolock);",
    "delete x from t as x with (rowlock) join u with (nolock) on u.a = x.a;",
    "select a from t as x with (nolock) join u y with (nolock) on y.a = x.a;",
])
def test_alias_then_hint_stays(sql):
    assert words(laid_out(sql + "\n", "tsql")) == words(sql)


@pytest.mark.parametrize("broken", [
    "merge into t as x with (holdlock) using s on x.a = s.a when matched then delete;",
    "merge into t with (nolock) as x using s on x.a = s.a when matched then delete;",
    "merge into t with (holdlock) x using s on x.a = s.a when matched then delete;",
])
def test_the_guard_refuses_a_moved_hint(broken):
    sql = MERGES[0]
    assert tokenguard.first_change(sql, broken, "tsql", HOUSE, _trees(sql, "tsql"))


@pytest.mark.parametrize("case", ["upper", "lower", "capitalize", "preserve"])
@pytest.mark.parametrize("dialect", ["postgres", "databricks"])
def test_the_bare_first_word_of_date_part_is_a_column_where_the_dialect_has_one(dialect, case):
    """`date_part(Month, d)` and `EXTRACT(Month FROM d)` parse to the same node."""
    result = format_sql("select date_part(Month, d), extract(Month from d) from t", dialect,
                        preset_style("house", keyword_case=case))
    assert not result.declines
    first, second = re.findall(r"\((Month)\b", result.text, re.IGNORECASE)
    assert first == "Month"
    assert second == {"upper": "MONTH", "lower": "month"}.get(case, "Month")


@pytest.mark.parametrize("case, shown", [("upper", "MONTH"), ("lower", "month")])
@pytest.mark.parametrize("dialect", ["redshift", "snowflake"])
def test_the_bare_first_word_of_date_part_is_a_unit_elsewhere(dialect, case, shown):
    result = format_sql("select date_part(Month, d) from t", dialect,
                        preset_style("house", keyword_case=case))
    assert f"({shown}, d)" in result.text and not result.declines


def test_the_variable_given_to_date_part_in_a_body_keeps_its_case():
    sql = ("create function f() returns int language plpgsql as $$ declare Month int; begin "
           "x := date_part(Month, d); return 1; end $$;")
    for case in ("upper", "lower"):
        text = format_sql(sql, "postgres", preset_style("house", keyword_case=case)).text
        assert "(Month, d)" in text


def test_the_guard_refuses_a_recased_date_part_column():
    sql = "select date_part(Month, d) from t"
    trees = sqlcache.parse(sql, read=parse_dialect("postgres"))
    style = preset_style("house")
    assert tokenguard.first_change(sql, sql.replace("Month", "MONTH"), "postgres", style, trees)
