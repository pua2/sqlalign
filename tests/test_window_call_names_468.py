"""A window or `FILTER` call to the author's own function keeps its name's case (#468)."""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, Style, preset_style

DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")
KEYWORD_CASES = ("upper", "lower", "capitalize", "preserve")
FORMS = [
    ("select {}(a) over (partition by b) from t;\n", DIALECTS),
    ("select {}(a) over () from t;\n", DIALECTS),
    ("select {}(a) within group (order by b) from t;\n", DIALECTS),
    ("select {}(a) filter (where b) from t;\n", ("databricks", "postgres", "redshift")),
    ("select {}(a) ignore nulls over (order by b) from t;\n",
     ("databricks", "redshift", "snowflake", "tsql")),
    ("select {}(a) respect nulls over (order by b) from t;\n",
     ("databricks", "redshift", "snowflake", "tsql")),
]
CASES = [(sql.format(name), name, dialect)
         for sql, dialects in FORMS for dialect in dialects
         for name in ("Foo", "My_Fn", "Key")]


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("sql,name,dialect", CASES)
def test_the_name_keeps_its_case(sql, name, dialect, keyword_case):
    style = Style(keyword_case=keyword_case)
    result = format_sql(sql, dialect, style)
    assert not result.declines, result.warnings
    assert f"{name}(a)" in result.text
    assert format_sql(result.text, dialect, style).text == result.text


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_every_preset(preset):
    result = format_sql("select Foo(a) over (partition by b) from t;\n", "postgres",
                        preset_style(preset))
    assert not result.declines and "Foo(a)" in result.text


@pytest.mark.parametrize("keyword_case,call", [("upper", "COUNT("), ("lower", "count(")])
def test_a_built_in_is_cased_as_before(keyword_case, call):
    result = format_sql("select Count(a) over () from t;\n", "postgres",
                        Style(keyword_case=keyword_case))
    assert call in result.text


@pytest.mark.parametrize("sql,dialect,call", [
    ("create procedure p as begin if (select first(a) over () from t) > 1 select 1; end;\n",
     "tsql", "first(a) OVER ()"),
    ("create function g() returns int as $$ declare v int; begin "
     "v := (select window(a) over () from t); return v; end; $$ language plpgsql;\n",
     "postgres", "window(a) OVER ()"),
    ("create function g() returns int as $$ begin if (select window(a) over () from t) > 1 "
     "then return 1; end if; return 0; end; $$ language plpgsql;\n",
     "postgres", "window(a) OVER ()"),
])
def test_in_a_routine_body_a_keyword_like_name_is_not_recased(sql, dialect, call):
    result = format_sql(sql, dialect, Style(keyword_case="upper"))
    assert not result.declines, result.warnings
    assert call in result.text


def test_a_name_that_is_no_keyword_already_laid_out():
    result = format_sql("select My_fn(a) over () from t;\n", "postgres",
                        Style(keyword_case="lower"))
    assert not result.declines
    assert result.text == "select My_fn(a) over ()\nfrom t;\n"
