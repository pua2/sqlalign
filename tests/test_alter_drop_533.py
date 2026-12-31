"""`ALTER TABLE t DROP ...` in T-SQL and Snowflake, where sqlglot reads no action (#533): the
forms each dialect's ALTER TABLE page gives are cased by their keywords alone, and every name
stays as written."""
import pytest

from sqlalign import verbatimcase
from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, preset_style

CASES = ["upper", "lower", "capitalize", "preserve"]

# Written with `<>` around each word of the statement's own.
TSQL = [
    "<alter> <table> t <drop> DF_x;",
    "<alter> <table> dbo.[t] <drop> Cascade;",
    "<alter> <table> t <drop> [Column];",
    "<alter> <table> t <drop> Period, Columns, \"Key\";",
    "<alter> <table> t <drop> <if> <exists> Exists_x;",
    "<alter> <table> t <drop> a, <constraint> Drop_b, <column> Cascade, d;",
    "<alter> <table> t <drop> <column> a, b;",
    "<alter> <table> t <drop> <column> <if> <exists> a, <constraint> <if> <exists> b;",
    "<alter> <table> t <drop> <constraint> a, b;",
    "<alter> <table> t <drop> <constraint> c <with> (<online> = <on>);",
    "<alter> <table> t <drop> c <with> (<maxdop> = 1, <online> = <off>);",
    "<alter> <table> t <drop> c <with> (<move> <to> Scheme_x (Col)), d;",
    "<alter> <table> t <drop> c <with> (<move> <to> \"default\");",
    "<alter> <table> t <drop> <period> <for> <system_time>;",
    "<alter> <table> t <drop> /* Why */ a /* and */, b; -- Note",
]
SNOWFLAKE = [
    "<alter> <table> t <drop> a;",
    "<alter> <table> <if> <exists> s.t <drop> Cascade;",
    "<alter> <table> t <drop> a, Restrict, \"Column\";",
    "<alter> <table> t <drop> <if> <exists> a, b;",
    "<alter> <table> t <drop> <column> a, b;",
    "<alter> <table> t <drop> <column> <if> <exists> a, b;",
    "<alter> <table> t <drop> a <cascade>;",
    "<alter> <table> t <drop> Cascade <restrict>;",
    "<alter> <table> t <drop> <clustering> <key>;",
    "<alter> <table> t <drop> <primary> <key>;",
    "<alter> <table> t <drop> <primary> <key> <cascade>;",
    "<alter> <table> t <drop> <unique> (Key, b);",
    "<alter> <table> t <drop> <foreign> <key> (a) <restrict>;",
    "<alter> <table> t <drop> <search> <optimization>;",
    "<alter> <table> t <drop> <row> <access> <policy> Policy;",
    "<alter> <table> t <drop> <all> <row> <access> <policies>;",
    "<alter> <table> t <drop> <privacy> <policy> P;",
    "<alter> <table> t <drop> <storage> <lifecycle> <policy>;",
    "<alter> <table> t <drop> <data> <metric> <function> Db.M <on> (Col, b);",
]
FORMS = [("tsql", s) for s in TSQL] + [("snowflake", s) for s in SNOWFLAKE]


def _source(marked):
    return marked.replace("<", "").replace(">", "") + "\n"


def _cased(marked, case):
    fold = {"upper": str.upper, "lower": str.lower, "capitalize": str.capitalize,
            "preserve": str}[case]
    parts = marked.replace(">", "<").split("<")
    return "".join(fold(p) if i % 2 else p for i, p in enumerate(parts)) + "\n"


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize(("dialect", "marked"), FORMS)
def test_only_the_keywords_are_cased(dialect, marked, preset, case):
    style = preset_style(preset, keyword_case=case)
    result = format_sql(_source(marked), dialect, style)
    assert not result.warnings
    assert result.text == _cased(marked, case)
    assert format_sql(result.text, dialect, style).text == result.text


@pytest.mark.parametrize("sql", [
    "alter table t drop DF_x\nselect 1\n",
    "alter table t drop a, b\ndrop table x\n",
    "alter table t drop constraint c, column d\nalter table u drop e\n",
    "alter table t drop if exists x\nif 1 = 1 select 2\n",
    "alter table t drop c with (online = off)\nwith a as (select 1 b) select b from a\n",
    "alter table t drop period for system_time\nset nocount on\n",
    "if 1 = 1\nbegin\n    alter table t drop a, b\nend\n",
    "create procedure p as\nbegin\n    alter table t drop Cascade\n    select 1\nend\n",
])
def test_tsql_beside_other_statements(sql):
    result = format_sql(sql, "tsql")
    assert not result.warnings
    assert "ALTER TABLE t DROP " in result.text
    assert format_sql(result.text, "tsql").text == result.text


@pytest.mark.parametrize(("dialect", "sql"), [
    ("tsql", "alter table t drop x cascade;\n"),
    ("tsql", "alter table t drop primary key;\n"),
    ("tsql", "alter table t drop clustering key;\n"),
    ("tsql", "alter table t drop a with (foo = 1);\n"),
    ("tsql", "alter table t drop column a with (online = on);\n"),
    ("tsql", "alter table t drop a b;\n"),
    ("tsql", "alter table t drop constraint;\n"),
    ("snowflake", "alter table t drop a, column b;\n"),
    ("snowflake", "alter table t drop a cascade, b;\n"),
    ("snowflake", "alter table t drop a, b cascade;\n"),
    ("snowflake", "alter table t drop constraint c, d;\n"),
    ("snowflake", "alter table t drop search optimization on equality(a);\n"),
    ("snowflake", "alter table t drop a b;\n"),
])
def test_a_form_the_page_does_not_give_stays_as_written(dialect, sql):
    result = format_sql(sql, dialect)
    assert result.warnings
    assert result.text == sql


@pytest.mark.parametrize("dialect", ["tsql", "snowflake"])
@pytest.mark.parametrize("item", ["column x", "constraint x"])
def test_one_name_after_its_kind_is_laid_out_as_before(dialect, item):
    result = format_sql(f"alter table t drop\n{item};\n", dialect)
    assert result.text == f"ALTER TABLE t DROP {item.split()[0].upper()} x;\n"


@pytest.mark.parametrize("dialect, sql", [
    ("tsql", "alter table t drop a {} !"), ("snowflake", "alter table t drop a {} !"),
    ("tsql", "set nocount {} on x"), ("postgres", "lock table a {} !")])
def test_a_row_of_comments_is_refused_at_once(dialect, sql):
    """Twenty comments took seconds and thirty took hours: each `*/` was a choice."""
    assert verbatimcase.spans(sql.format("/* x */ " * 200), dialect) == []
