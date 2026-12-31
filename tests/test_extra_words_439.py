"""`extra_functions` reaches a call that a window or a `FILTER` wraps (#439)."""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, Style, preset_style

DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")
KEYWORD_CASES = ("upper", "lower", "capitalize", "preserve")
CALL = {"upper": "MY_FN(", "lower": "my_fn(", "capitalize": "My_fn(", "preserve": "My_Fn("}
ALL = DIALECTS
WRAPPED = [
    ("select My_Fn(a) over (partition by b) from t;\n", ALL),
    ("select My_Fn(a) over w from t window w as (order by b);\n",
     ("databricks", "postgres", "redshift", "tsql")),
    ("select My_Fn(a) within group (order by b) from t;\n", ALL),
    ("select My_Fn(a) within group (order by b) over (partition by c) from t;\n", ALL),
    ("select My_Fn(a) filter (where b) from t;\n", ("databricks", "postgres", "redshift")),
    ("select My_Fn(a) filter (where b) over () from t;\n",
     ("databricks", "postgres", "redshift")),
    ("select My_Fn(a) ignore nulls over (order by b) from t;\n",
     ("databricks", "redshift", "snowflake", "tsql")),
    ("select My_Fn(a) respect nulls over (order by b) from t;\n",
     ("databricks", "redshift", "snowflake", "tsql")),
    ("select a from t qualify My_Fn(a) over (order by b) = 1;\n", ("databricks", "snowflake")),
    ("select sum(My_Fn(a) over ()) as x from t;\n", ALL),
]
CASES = [(sql, dialect) for sql, dialects in WRAPPED for dialect in dialects]


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("sql,dialect", CASES)
def test_a_wrapped_call_takes_the_function_case(sql, dialect, keyword_case):
    style = Style(extra_functions=("my_fn",), keyword_case=keyword_case)
    result = format_sql(sql, dialect, style)
    assert not result.declines, result.warnings
    assert CALL[keyword_case] in result.text
    assert format_sql(result.text, dialect, style).text == result.text


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_every_preset(preset):
    sql = "select My_Fn(a) over (partition by b) from t;\n"
    style = preset_style(preset, extra_functions=("my_fn",))
    result = format_sql(sql, "postgres", style)
    assert not result.declines, result.warnings
    assert CALL[preset_style(preset).keyword_case] in result.text


@pytest.mark.parametrize("dialect", ("postgres", "redshift"))
def test_in_a_dollar_body(dialect):
    sql = ("create function g() returns int as $$ begin select My_Fn(1) over (); return 1; "
           "end; $$ language plpgsql;\n")
    style = Style(extra_functions=("my_fn",))
    result = format_sql(sql, dialect, style)
    assert "MY_FN(1) OVER ()" in result.text
    assert format_sql(result.text, dialect, style).text == result.text


def test_in_a_tsql_procedure():
    result = format_sql("create procedure p as begin select My_Fn(1) over (); end;\n", "tsql",
                        Style(extra_functions=("my_fn",)))
    assert not result.declines and "MY_FN(1) OVER ()" in result.text


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("sql", [
    "select x.my_fn(a) over () from t;\n",
    'select "my_fn"(a) over () from t;\n',
    "select a over my_fn from t window my_fn as (order by b);\n",
    "select sum(a) over my_fn from t window my_fn as (order by b);\n",
    "select sum(my_fn) over (partition by my_fn) as my_fn from my_fn;\n",
    "with my_fn(a) as (select 1) select sum(a) over () from my_fn;\n",
])
def test_a_name_is_never_recased(sql, dialect):
    style = Style(extra_functions=("my_fn",))
    assert format_sql(sql, dialect, style).text == format_sql(sql, dialect, Style()).text


@pytest.mark.parametrize("sql", [
    "select * from table(my_fn(1));\n",
    "select * from t join table(my_fn(1)) on 1;\n",
    "create view v as select * from table(my_fn(1));\n",
])
def test_snowflake_from_and_join_table_are_left_as_written(sql):
    result = format_sql(sql, "snowflake", Style(extra_functions=("my_fn",)))
    assert result.declines and result.text == sql


def test_snowflake_lateral_table_is_cased():
    result = format_sql("select * from t, lateral table(my_fn(1));\n", "snowflake",
                        Style(extra_functions=("my_fn",)))
    assert not result.declines and "TABLE(MY_FN(1))" in result.text


@pytest.mark.parametrize("function_case", ("keyword", "upper", "lower", "capitalize", "preserve"))
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("name", ["foo", "first", "key"])
def test_a_name_that_is_also_a_keyword_lays_out(name, keyword_case, function_case):
    sql = f"select {name}(a) over (partition by b) from t;\n"
    style = Style(extra_functions=(name,), keyword_case=keyword_case, function_case=function_case)
    result = format_sql(sql, "postgres", style)
    assert not result.declines, result.warnings
    assert format_sql(result.text, "postgres", style).text == result.text


def test_an_unlisted_wrapped_call_is_cased_as_without_the_setting():
    sql = "select Foo(a) over () from t;\n"
    listed = Style(keyword_case="lower", extra_functions=("my_fn",))
    assert format_sql(sql, "postgres", listed) == format_sql(sql, "postgres",
                                                              Style(keyword_case="lower"))
