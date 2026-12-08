"""T-SQL `alias = expr` select items are laid out as written (#254).

The `=` form is the author's spelling, kept the way a bare alias is: never
rewritten to `expr AS alias`, and each item of a mixed list keeps its own form.
`@var = expr` is an assignment and a string on the left is left as written.
Every statement is generic, must come out formatted, and must be a fixed point.
"""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, Style


def laid_out(sql, style=HOUSE):
    result = format_sql(sql, "tsql", style)
    assert result.outcomes == ("formatted",), (result.outcomes, result.warnings)
    assert not result.declines
    assert format_sql(result.text, "tsql", style).text == result.text, "not a fixed point"
    return result.text


def test_equals_aliases_stack_with_the_equals_signs_in_a_column():
    out = laid_out("SELECT Total = a.Amount + a.Tax, Name = RTRIM(a.First) + ' ' + RTRIM(a.Last),"
                   " a.Id FROM dbo.Accounts a\n")
    assert out == (
        "SELECT Total = a.Amount + a.Tax\n"
        "     , Name  = RTRIM(a.First) + ' ' + RTRIM(a.Last)\n"
        "     , a.Id\n"
        "FROM dbo.Accounts a\n")


def test_a_list_mixing_the_three_forms_keeps_each_form():
    out = laid_out("SELECT Total = a.x, a.y AS Name, a.z Third FROM t a\n")
    assert "Total = a.x" in out
    assert "a.y AS Name" in out
    assert "a.z Third" in out
    assert "AS Total" not in out


def test_a_quoted_alias_keeps_its_brackets():
    out = laid_out("SELECT [Order Total] = a.x, [Id] = a.y FROM t a\n")
    assert "[Order Total] = a.x" in out
    assert "[Id]" in out


def test_an_equals_inside_the_value_is_not_the_alias_equals():
    out = laid_out("SELECT Flag = CASE WHEN a = 1 THEN 1 END, Same = IIF(a = b, 1, 0) FROM t\n")
    assert out.startswith("SELECT Flag = CASE WHEN a = 1 THEN 1\n")
    assert "Same = IIF(a = b, 1, 0)" in out


def test_a_case_value_hangs_from_the_value_not_the_alias():
    out = laid_out("SELECT Flag = CASE WHEN a = 1 THEN 'x' ELSE 'y' END, Other = 2 FROM t\n")
    lines = out.splitlines()
    assert lines[0] == "SELECT Flag  = CASE WHEN a = 1 THEN 'x'"
    assert lines[1].index("ELSE") == lines[0].index("WHEN")
    assert lines[2].index("END") == lines[0].index("CASE")


def test_a_scalar_subquery_value_is_laid_out_under_its_alias():
    out = laid_out("SELECT Mx = (SELECT MAX(x) FROM u WHERE u.id = t.id), Id = t.id FROM t\n")
    assert out == (
        "SELECT Mx = (SELECT MAX(x)\n"
        "             FROM u\n"
        "             WHERE u.id = t.id)\n"
        "     , Id = t.id\n"
        "FROM t\n")


def test_a_nested_select_keeps_the_form_too():
    out = laid_out("SELECT * FROM (SELECT Id = a.Id, Nm = a.Name FROM t a) d\n")
    assert "SELECT Id = a.Id" in out
    assert ", Nm = a.Name" in out


def test_a_cte_and_a_union_arm_keep_the_form():
    out = laid_out("WITH c AS (SELECT Id = a.Id FROM t a) SELECT Id = c.Id FROM c"
                   " UNION ALL SELECT Id = 1\n")
    assert out.count("Id = ") == 3
    assert " AS Id" not in out


def test_top_and_distinct_ride_the_first_row():
    out = laid_out("SELECT DISTINCT TOP 5 Total = a, Longer = b FROM t\n")
    assert out.splitlines()[0] == "SELECT DISTINCT TOP 5 Total = a"
    assert out.splitlines()[1].index("=") == out.splitlines()[0].index("=")


def test_a_variable_assignment_is_not_an_alias():
    out = laid_out("SELECT @a = x, @b = y FROM t\n")
    assert out == "SELECT @a = x\n     , @b = y\nFROM t\n"


def test_a_string_on_the_left_is_an_alias_in_the_equals_column():
    out = laid_out("SELECT 'the total' = a.x, Name = a.y, N'n' = a.z FROM t a\n")
    assert out == ("SELECT 'the total' = a.x\n     , Name        = a.y\n"
                   "     , N'n'        = a.z\nFROM t a\n")


def test_a_qualified_name_on_the_left_is_a_comparison_not_an_alias():
    result = format_sql("SELECT a.b = 1, c = 2 FROM t a\n", "tsql")
    assert "a.b = 1" in result.text
    assert "1 AS" not in result.text


def test_the_alias_column_aligns_across_a_trailing_comma_style():
    style = Style(comma_position="trailing")
    out = laid_out("SELECT Total = a.x, Name = a.y FROM t a\n", style)
    assert out.startswith("SELECT Total = a.x,\n       Name  = a.y\n")


def test_without_alignment_each_equals_follows_its_alias():
    out = laid_out("SELECT Total = a.x, N = a.y FROM t a\n", Style(align=False))
    assert out.splitlines()[:2] == ["SELECT Total = a.x", "     , N = a.y"]


def test_lower_case_keywords_keep_the_form_and_the_function_names():
    out = laid_out("select total = sum(a.amount), cnt = my_func(a.id) from t a\n",
                   Style(keyword_case="lower"))
    assert "total = " in out and "cnt   = " in out
    assert " as " not in out.lower()
    assert "my_func(a.id)" in out


def test_a_line_comment_after_an_item_stays_with_it():
    out = laid_out("SELECT Total = a.x, -- the total\n  Name = a.y\nFROM t a\n")
    assert "Total = a.x -- the total" in out


def test_a_leading_block_comment_stays_ahead_of_the_alias():
    out = laid_out("SELECT Total = a.x, /* lead */ Name = a.y FROM t a\n")
    assert "/* lead */ Name" in out


@pytest.mark.parametrize("sql", [
    "SELECT Total = /* in */ a.x, Name = a.y FROM t a\n",
    "SELECT Total /* in */ = a.x, Name = a.y FROM t a\n",
])
def test_a_comment_inside_the_item_is_a_named_decline(sql):
    result = format_sql(sql, "tsql")
    assert result.text == sql
    assert [d.reason for d in result.declines] == ["comment buried in expression"]
