"""A type's word is cased as a type wherever it stands: a Databricks `char` column is no
call to the `CHAR` function (#438), and a `$` in a variable's name does not hide the type
declared after it (#449)."""

import pytest

from sqlalign import format_result
from sqlalign.style import KEYWORD_CASES, NAME_CASES, Style

DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")

COLUMNS = "create table t (a char(10), b varchar(5));"
CAST = "select cast(a as char(3)) from t;"


def _words(sql, dialect, **style):
    return format_result(sql, dialect=dialect, style=Style(**style)).text


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("function_case", NAME_CASES)
@pytest.mark.parametrize("sql", (COLUMNS, CAST))
def test_function_case_leaves_types_to_the_keyword_case(dialect, keyword_case, function_case,
                                                        sql):
    def types(text):
        return [word for word in text.replace("(", " ").split()
                if word.lower() in ("char", "varchar")]

    out = _words(sql, dialect, keyword_case=keyword_case, function_case=function_case)
    assert types(out) == types(_words(sql, dialect, keyword_case=keyword_case))
    assert _words(out, dialect, keyword_case=keyword_case, function_case=function_case) == out


@pytest.mark.parametrize("function_case", ("lower", "capitalize", "preserve"))
def test_databricks_char_column_follows_the_keyword_case(function_case):
    out = _words(COLUMNS, "databricks", function_case=function_case)
    assert "a CHAR(10)" in out


@pytest.mark.parametrize("type_case, expected", (
    ("lower", ("a char(10)", "b varchar(5)")),
    ("capitalize", ("a Char(10)", "b Varchar(5)"))))
def test_databricks_char_columns_follow_type_case(type_case, expected):
    out = _words(COLUMNS, "databricks", type_case=type_case, function_case="upper")
    assert all(column in out for column in expected)


def test_a_call_to_char_still_follows_function_case():
    out = _words("select char(65), cast(a as char(1)) from t;", "tsql", function_case="lower")
    assert "char(65)" in out and "AS CHAR(1)" in out


BODY = ("create function f() returns int as $$ declare {name} int; "
        "begin {name} := 1; return {name}; end $$ language plpgsql;")


@pytest.mark.parametrize("dialect", ("postgres", "redshift"))
@pytest.mark.parametrize("name", ("V$Count", "v$1", "_v$"))
@pytest.mark.parametrize("keyword_case, spelled", (("upper", "INT"), ("lower", "int"),
                                                   ("capitalize", "Int"), ("preserve", "int")))
def test_dollar_named_variable_type_is_cased(dialect, name, keyword_case, spelled):
    sql = BODY.format(name=name)
    out = _words(sql, dialect, keyword_case=keyword_case)
    assert f"  {name} {spelled};" in out
    assert _words(out, dialect, keyword_case=keyword_case) == out


def test_dollar_named_variables_beside_the_other_statements():
    sql = ("create function f() returns int as $$ declare a$b constant varchar(3) := 'x'; "
           "c$d record; begin for r$x in select 1 loop raise notice '%', r$x; end loop; "
           "select 1 into strict x$y; get diagnostics n$m = row_count; end "
           "$$ language plpgsql;")
    out = _words(sql, "postgres")
    for line in ("a$b CONSTANT VARCHAR(3) := 'x';", "c$d RECORD;", "FOR r$x IN SELECT 1 LOOP",
                 "SELECT 1 INTO STRICT x$y;", "GET DIAGNOSTICS n$m = ROW_COUNT;"):
        assert line in out
