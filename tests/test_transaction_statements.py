"""BEGIN, COMMIT, ROLLBACK and ANALYZE are cased from their own source.

They parse to real nodes but there is nothing to lay out, and they declined as
`Transaction`, `COMMIT` and `ANALYZE`. Cased from the source, every word the
author wrote stays as written; only the grammar changes case.
"""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import SUPPORTED_DIALECTS, Style


@pytest.mark.parametrize("dialect", sorted(SUPPORTED_DIALECTS))
@pytest.mark.parametrize(("sql", "expected"), [
    ("begin transaction;\n", "BEGIN TRANSACTION;\n"),
    ("commit;\n", "COMMIT;\n"),
    ("commit transaction;\n", "COMMIT TRANSACTION;\n"),
    ("rollback;\n", "ROLLBACK;\n"),
    ("analyze t;\n", "ANALYZE t;\n"),
    ("-- note\ncommit; -- done\n", "-- note\nCOMMIT; -- done\n"),
])
def test_cased_from_source(dialect, sql, expected):
    result = format_sql(sql, dialect)
    assert (result.text, result.declines, result.outcomes) == (expected, (), ("cased",))


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
def test_bare_begin_and_end(dialect):
    assert format_sql("begin;\nend;\n", dialect).text == "BEGIN;\nEND;\n"


def test_an_analyze_column_list_keeps_the_table_name():
    """sqlglot reads `t (a, b)` as a call to an unknown function `t`, whose name
    is a bare string; it was taken for grammar and came out `T`."""
    assert format_sql("analyze verbose t (a, b);\n").text == "ANALYZE VERBOSE t (a, b);\n"


@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
def test_an_analyze_table_name_keeps_its_case_in_either_keyword_case(keyword_case):
    result = format_sql("analyze MyTable (a, B);\n", "postgres", Style(keyword_case=keyword_case))
    assert "MyTable (a, B)" in result.text


def test_a_function_name_still_follows_the_keyword_case():
    """Only a table misparsed as a call is the author's; a real call keeps the
    house rule that function names are cased like keywords."""
    assert format_sql("set x = MyFunc(1);\n").text == "SET x = MYFUNC(1);\n"


def test_lower_keyword_case():
    style = Style(keyword_case="lower")
    assert format_sql("BEGIN TRANSACTION;\n", "postgres", style).text == "begin transaction;\n"
