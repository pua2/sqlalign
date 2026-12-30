"""The `*_layout = "expanded"` switches: a construct broken whether it fits or not (#351)."""
import pytest
from conftest import DIALECTS, FIXTURES
from conftest import out_styled as out

from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, Style, preset_style

ALL_DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")
KEYWORD_CASES = ("upper", "lower", "capitalize", "preserve")
SWITCHES = ("column_list_layout", "case_layout", "in_list_layout", "between_layout",
            "boolean_layout")
EXPANDED = dict.fromkeys(SWITCHES, "expanded")

# switch: (statement, rows of the default layout, rows expanded)
CASES = {
    "column_list_layout": (
        "insert into t (a, b) select 1, 2;\n",
        ["INSERT INTO t (a, b)", "SELECT 1", ", 2;"],
        ["INSERT INTO t (", "a", ", b", ")", "SELECT 1", ", 2;"]),
    "case_layout": (
        "select coalesce(case when a = 1 then 1 else 0 end, 2) as x from t;\n",
        ["SELECT COALESCE(CASE WHEN a = 1 THEN 1 ELSE 0 END, 2) AS x", "FROM t;"],
        ["SELECT COALESCE(CASE WHEN a = 1 THEN 1", "ELSE 0", "END, 2) AS x", "FROM t;"]),
    "in_list_layout": (
        "select a from t where b in (1, 2);\n",
        ["SELECT a", "FROM t", "WHERE b IN (1, 2);"],
        ["SELECT a", "FROM t", "WHERE b IN (", "1", ", 2", ");"]),
    "between_layout": (
        "select a from t where b between 1 and 2;\n",
        ["SELECT a", "FROM t", "WHERE b BETWEEN 1 AND 2;"],
        ["SELECT a", "FROM t", "WHERE b BETWEEN 1", "AND 2;"]),
    "boolean_layout": (
        "select a from t where b = 1 or c = 2 and d = 3;\n",
        ["SELECT a", "FROM t", "WHERE b = 1", "OR c = 2 AND d = 3;"],
        ["SELECT a", "FROM t", "WHERE b = 1", "OR c = 2", "AND d = 3;"]),
}


def rows(text):
    return [row.strip() for row in text.strip().split("\n")]


@pytest.mark.parametrize("dialect", ALL_DIALECTS)
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("switch", SWITCHES)
def test_fit_is_the_default_and_expanded_breaks(switch, keyword_case, dialect):
    sql, fit, expanded = CASES[switch]
    default = out(sql, dialect, keyword_case=keyword_case)
    assert default == out(sql, dialect, keyword_case=keyword_case, **{switch: "fit"})
    assert [r.upper() for r in rows(default)] == [r.upper() for r in fit]
    text = out(sql, dialect, keyword_case=keyword_case, **{switch: "expanded"})
    assert [r.upper() for r in rows(text)] == [r.upper() for r in expanded]
    assert "".join(text.split()) == "".join(default.split())
    assert out(text, dialect, keyword_case=keyword_case, **{switch: "expanded"}) == text


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("switch", SWITCHES)
def test_every_preset(switch, preset):
    assert getattr(preset_style(preset), switch) == "fit"
    sql = CASES[switch][0]
    default = out(sql, style=preset_style(preset))
    style = preset_style(preset, **{switch: "expanded"})
    text = out(sql, style=style)
    assert text.count("\n") > default.count("\n")
    assert out(text, style=style) == text


@pytest.mark.parametrize("clause, rows_expected", [
    ("create view v (a, b) as select 1, 2;", "CREATE VIEW v (\n    a\n  , b\n) AS"),
    ("with c (a, b) as (select 1, 2) select a from c;",
     "WITH c (\n    a\n  , b\n) AS (\n  SELECT 1\n       , 2\n)"),
    ("create table t (a int, b int, primary key (a, b));", "PRIMARY KEY (\n"),
])
def test_column_lists(clause, rows_expected):
    text = out(clause + "\n", column_list_layout="expanded")
    assert rows_expected in text, text
    assert out(text, column_list_layout="expanded") == text


def test_a_call_and_a_values_row_are_not_column_lists():
    sql = "insert into t (a) values (f(b, c), 2);\nselect coalesce(a, b) from t;\n"
    assert out(sql, column_list_layout="expanded") == out(sql)


def test_a_window_frame_keeps_its_and():
    sql = ("select sum(a) over (order by b rows between 1 preceding and current row) as s "
           "from t;\n")
    assert out(sql, between_layout="expanded", boolean_layout="expanded") == out(sql)


def test_trailing_commas_and_operators():
    style = preset_style("trailing", **EXPANDED)
    text = out("select a from t where b in (1, 2) and c;\n", style=style)
    assert rows(text) == ["SELECT a", "FROM t", "WHERE b IN (", "1,", "2", ") AND", "c;"]


def test_a_comment_in_the_gap_is_left_alone():
    sql = "select a from t where b in (1, /* two */ 2);\n"
    text = format_sql(sql, "postgres", Style(in_list_layout="expanded")).text
    assert "/* two */" in text
    assert format_sql(text, "postgres", Style(in_list_layout="expanded")).text == text


def test_strings_are_not_read_as_words():
    sql = "select a from t where b = 'x and y between 1 and 2 in (1, 2)';\n"
    assert out(sql, **EXPANDED) == out(sql)


@pytest.mark.parametrize("sample", sorted((FIXTURES / "input").glob("*.sql")),
                         ids=lambda p: p.stem)
def test_the_samples_are_a_fixed_point_with_every_switch(sample):
    dialect = DIALECTS.get(sample.stem, "postgres")
    style = Style(**EXPANDED)
    first = format_sql(sample.read_text(), dialect, style).text
    assert format_sql(first, dialect, style).text == first


@pytest.mark.parametrize("switch", SWITCHES)
def test_a_bad_value_is_refused(switch):
    with pytest.raises(ValueError, match=switch):
        Style(**{switch: "always"})


@pytest.mark.parametrize("sql", [
    "select a from s where a in (1, /* one */ 2);\n",
    "select coalesce(a, /* first */ b) as z\n     , c\nfrom s\nwhere a in (1, /* one */ 2)\n"
    "  and (b = 1 or c = 2 -- lo\n  );\n",
])
def test_a_comment_after_a_comma_survives(sql):
    text = out(sql, **EXPANDED)
    assert "/* one */" in text
    assert out(text, **EXPANDED) == text
