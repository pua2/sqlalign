"""`extra_functions` leaves a T-SQL table with an old-style hint as written (#470)."""
import pytest
import sqlglot

from sqlalign import extrawords, tokenguard
from sqlalign.formatter import format_sql
from sqlalign.style import Style

KEYWORD_CASES = ("upper", "lower", "capitalize", "preserve")
FUNCTION_CASES = ("keyword", "upper", "lower", "capitalize", "preserve")
HINTED = [
    "select a from My_fn (nolock);\n",
    "select a from t, My_fn (nolock);\n",
    "select a from t join My_fn (nolock) on 1 = 1;\n",
    "select a from t cross apply My_fn (nolock);\n",
    "select a from t outer apply My_fn (nolock) x;\n",
    "select a from My_fn (nolock, readpast) x;\n",
    "select a from My_fn (index(ix));\n",
    "select a from My_fn (index = ix);\n",
    "select a from My_fn (forceseek);\n",
    "delete from My_fn (tablock) where a = 1;\n",
    "create procedure p as begin select a from My_fn (nolock); end;\n",
    "if 1 = 1 begin select a from My_fn (nolock); end;\n",
]
CALLS = [
    "select a from My_fn(1);\n",
    "select a from My_fn();\n",
    "select a from t cross apply My_fn(t.a) x;\n",
    "select a from t join My_fn(nolock, 1) on 1 = 1;\n",
    "select a from My_fn(x.nolock);\n",
    "select My_fn(nolock) from t;\n",
]


def style(**settings):
    return Style(extra_functions=("my_fn",), **settings)


@pytest.mark.parametrize("function_case", FUNCTION_CASES)
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("sql", HINTED)
def test_a_hinted_table_keeps_its_name(sql, keyword_case, function_case):
    settings = {"keyword_case": keyword_case, "function_case": function_case}
    result = format_sql(sql, "tsql", style(**settings))
    assert result.text == format_sql(sql, "tsql", Style(**settings)).text
    assert "My_fn" in result.text


@pytest.mark.parametrize("sql", HINTED)
def test_the_casing_side_leaves_it(sql):
    assert extrawords._cased(sql, "tsql", style()) == sql


@pytest.mark.parametrize("sql", HINTED[:10])
def test_the_guard_refuses_the_recase(sql):
    recased = sql.replace("My_fn", "MY_FN")
    trees = sqlglot.parse(sql, read="tsql")
    assert tokenguard.first_change(sql, recased, "tsql", style(), trees) is not None


@pytest.mark.parametrize("sql", CALLS)
def test_a_call_is_still_cased(sql):
    result = format_sql(sql, "tsql", style())
    assert not result.declines, result.warnings
    assert "MY_FN(" in result.text


def test_other_dialects_read_a_call():
    result = format_sql("select a from My_fn(nolock);\n", "postgres", style())
    assert "MY_FN(nolock)" in result.text
