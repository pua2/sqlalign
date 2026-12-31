"""`literal_case` and the extra words on a T-SQL function whose body opens with `IF`: the
layout never parses the function whole, and the parser crashes when asked to."""
import pytest

from sqlalign import formatter, sqlcache
from sqlalign.casing import parse_dialect
from sqlalign.style import Style

HEADS = ("create function f() returns int as\n",
         "create or alter function f(@x int) returns int as\n",
         "create function dbo.f(@x int) returns int as\n")
BODIES = ("if exists (select 1) begin update t set a=Null; end\n",
          "if @x is Null set @y = Null else set @y = 0\n",
          "if 1=1 return Null\n")
FUNCTION = HEADS[0] + BODIES[0]


def _format(sql: str, **knobs):
    result = formatter.format_sql(sql, dialect="tsql", style=Style(**knobs))
    assert not result.declines, result.warnings
    return result.text


def test_the_parser_still_crashes_on_the_function():
    with pytest.raises(sqlcache.ParserCrash):
        sqlcache.parse(FUNCTION, read=parse_dialect("tsql"))


@pytest.mark.parametrize("keyword_case", ["upper", "lower", "capitalize", "preserve"])
@pytest.mark.parametrize("literal_case", ["upper", "lower", "preserve"])
@pytest.mark.parametrize("body", BODIES)
@pytest.mark.parametrize("head", HEADS)
def test_the_function_is_laid_out_as_under_follow(head, body, literal_case, keyword_case):
    sql = head + body
    followed = _format(sql, keyword_case=keyword_case)
    text = _format(sql, keyword_case=keyword_case, literal_case=literal_case)
    assert text.casefold() == followed.casefold()
    wanted = {"upper": "NULL", "lower": "null", "preserve": "Null"}[literal_case]
    nulls = [text[i:i + 4] for i in range(len(text)) if text[i:i + 4].lower() == "null"]
    assert nulls and set(nulls) == {wanted}
    assert _format(text, keyword_case=keyword_case, literal_case=literal_case) == text


def test_an_extra_word_is_cased_in_the_function():
    sql = HEADS[0] + "if 1=1 begin select myfunc(a) from t end\n"
    assert "SELECT MYFUNC(a)" in _format(sql, extra_functions=("myfunc",))


def test_the_guard_without_trees_still_refuses_another_word():
    laid = formatter.format_sql(FUNCTION, dialect="tsql").text
    style = Style(literal_case="lower")
    assert formatter._guarded(FUNCTION, laid, laid.replace("NULL", "null"), style, "tsql")
    assert not formatter._guarded(FUNCTION, laid, laid.replace("SET a", "SET A"), style, "tsql")
    assert not formatter._guarded(FUNCTION, laid, laid.replace("NULL", "nil"), style, "tsql")
