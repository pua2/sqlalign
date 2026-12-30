"""Snowflake semi-structured paths, stage references and binds are formatted (#362).

`v:Name`, `@Stage/Path` and `:Bind` are names: they keep their spelling in every
case setting (`v:Name` is case-sensitive in Snowflake), and the keywords around them
follow `keyword_case`. They used to decline: the renderer printed `GET_PATH(v, 'Name')`
for a path, and the lower pass took a name spelled like a word for a keyword.
"""
import re

import pytest
import sqlglot

from sqlalign import tokenguard
from sqlalign.casing import parse_dialect
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, PRESETS, Style, preset_style

# input, the names it writes (each must come back spelt as written)
STATEMENTS = [
    ("select v:Name as n from t;", ["v:Name"]),
    ("select v:Name::string as n, $1 as a from @Stage/Path;", ["v:Name::", "@Stage/Path"]),
    ("select * from t where a = :Bind;", [":Bind"]),
    ("select v:a.B[0], v:\"Quoted\", v:Q.\"Deep Key\"::Varchar(10) from t;",
     ["v:a.B[0]", "v:\"Quoted\"", "v:Q.\"Deep Key\"::"]),
    ("select v:a[1]:Bc.d::int, v[0]:Top from t;", ["v:a[1]:Bc.d::", "v[0]:Top"]),
    ("select a from @~, @%Tbl x, @Db.Sc.St/Dir/File.csv;",
     ["@~", "@%Tbl", "@Db.Sc.St/Dir/File.csv"]),
    ("select a from @Stage/Path (file_format => Ff, pattern => '.*A.*') where a = :1;",
     ["@Stage/Path", ":1"]),
    ("select a, ? from t where x = ? and y = :Other and z = :2;", [":Other", ":2"]),
    ("select t.v:Key, t.v:Key2::int from t where t.v:Key > :Min order by t.v:Key;",
     ["t.v:Key", "t.v:Key2::", ":Min"]),
    ("select (v:Name)::string from t;", ["(v:Name)::"]),
    # A name spelt like a keyword: kept, and the keyword beside it still follows the case.
    ("select v:select, v:From, v:a.Order, v:and from t where a = 1 and b = 2;",
     ["v:select", "v:From", "v:a.Order", "v:and"]),
    ("select a from @stage/select/Where.csv where b = :order and c = 1 order by a;",
     ["@stage/select/Where.csv", ":order"]),
    ("select v:a[i], v:a[i]:b.C::int, v:a[i].D, v:a[i][j], v:a[w:B] from t;",
     ["v:a[i]", "v:a[i]:b.C::", "v:a[i].D", "v:a[i][j]", "v:a[w:B]"]),
]
IDS = [s for s, _ in STATEMENTS]


def styles():
    found = [pytest.param(preset_style(preset), id=preset) for preset in sorted(PRESETS)]
    for case in ("upper", "lower"):
        found += [
            pytest.param(Style(keyword_case=case), id=case),
            pytest.param(Style(keyword_case=case, indent_style="tabs"), id=f"{case}-tabs"),
            pytest.param(Style(keyword_case=case, indent_width=4), id=f"{case}-w4"),
            pytest.param(Style(keyword_case=case, indent_style="tabs", indent_width=4),
                         id=f"{case}-tabs-w4")]
    return found


@pytest.mark.parametrize("style", styles())
@pytest.mark.parametrize(("sql", "names"), STATEMENTS, ids=range(len(STATEMENTS)))
def test_formats_keeps_names_and_is_idempotent(sql, names, style):
    result = format_sql(sql, "snowflake", style)
    assert result.declines == (), (sql, result.declines)
    assert result.outcomes in (("formatted",), ("cased",), ("unchanged",))
    flat = re.sub(r"\s+", "", result.text)
    for name in names:
        assert re.sub(r"\s+", "", name) in flat, (name, result.text)
    again = format_sql(result.text, "snowflake", style)
    assert again.text == result.text and again.declines == ()


@pytest.mark.parametrize("sql", IDS, ids=range(len(IDS)))
def test_the_default_layout_changes_a_statement_that_used_to_stay_as_written(sql):
    assert format_sql(sql, "snowflake", HOUSE).outcomes == ("formatted",)


def test_the_keywords_follow_the_case_and_the_names_do_not():
    sql = "select v:Name::string as n, $1 as a from @Stage/Path where a = :Bind;"
    upper = format_sql(sql, "snowflake", Style(keyword_case="upper")).text
    lower = format_sql(sql, "snowflake", Style(keyword_case="lower")).text
    assert upper == ("SELECT v:Name::STRING AS n\n     , $1             AS a\n"
                     "FROM @Stage/Path\nWHERE a = :Bind;")
    assert "select v:Name::string as n" in lower
    assert "from @Stage/Path" in lower and "where a = :Bind" in lower


def test_a_bind_spelt_like_a_keyword_keeps_its_spelling_under_lower_keywords():
    # Root cause of the lower-only decline: the lower pass cased any word the tree did not
    # name as an identifier, and a bind's name (`Placeholder`) is not one.
    sql = "select * from t where a = :Order and b = :Group;"
    result = format_sql(sql, "snowflake", Style(keyword_case="lower"))
    assert result.declines == ()
    assert result.text == "select *\nfrom t\nwhere a = :Order\n  and b = :Group;"


def test_a_path_key_spelt_like_a_keyword_keeps_its_spelling():
    result = format_sql("select v:Order, v:Date from t;", "snowflake", Style(keyword_case="lower"))
    assert result.declines == ()
    assert "v:Order" in result.text and "v:Date" in result.text


# The token guard alone, `ast_equal` not called: it refuses a changed name.
def change(before: str, after: str) -> str | None:
    trees = sqlglot.parse(before, read=parse_dialect("snowflake"))
    return tokenguard.first_change(before, after, "snowflake", HOUSE, trees)


@pytest.mark.parametrize(("before", "after"), [
    ("select v:Name from t", "select v:NAME from t"),
    ("select v:Name from t", "select v:name from t"),
    ("select v:a.Bc[0] from t", "select v:a.BC[0] from t"),
    ('select v:"Quoted" from t', 'select v:"QUOTED" from t'),
    ("select v:a[1]:Bc from t", "select v:a[1]:BC from t"),
    ("select a from @Stage/Path", "select a from @STAGE/PATH"),
    ("select a from @Stage/Path", "select a from @Stage/path"),
    ("select a from @%Tbl", "select a from @%TBL"),
    ("select a from @Db.Sc.St", "select a from @DB.SC.ST"),
    ("select a from t where x = :Bind", "select a from t where x = :BIND"),
    ("select a from t where x = :Bind", "select a from t where x = :bind"),
    ("select a from t where x = :1", "select a from t where x = :2"),
    # Names spelt like keywords: the refusal is by position, not by whether the word is one.
    ("select v:Order from t", "SELECT v:ORDER FROM t"),
    ("select a from t where x = :Order", "SELECT a FROM t WHERE x = :ORDER"),
    ("select a from @stage/select", "SELECT a FROM @stage/SELECT"),
    ("select a from @stage/select/x.csv", "SELECT a FROM @stage/select/X.csv"),
    ("select v:a.date from t", "SELECT v:a.DATE FROM t"),
    ("select v:a[1]:order from t", "SELECT v:a[1]:ORDER FROM t"),
])
def test_the_guard_refuses_a_changed_name(before, after):
    assert change(before, after) is not None


@pytest.mark.parametrize(("before", "after"), [
    ("select v:Name::string from t", "SELECT v:Name::STRING FROM t"),
    ("select a from @Stage/Path where x = :Bind", "SELECT a FROM @Stage/Path WHERE x = :Bind"),
    # A keyword that is spelt like a name elsewhere in the statement is still a keyword.
    ("select v:select from t", "SELECT v:select FROM t"),
    ("select a from @stage/select where b = 1", "SELECT a FROM @stage/select WHERE b = 1"),
])
def test_the_guard_allows_the_keywords_to_change_case(before, after):
    assert change(before, after) is None


def test_a_keyword_beside_a_keyword_spelt_name_is_still_cased():
    # The names are found by where they stand, not by spelling: `v:WHERE` and `v:AND`
    # must not leave the `WHERE` and `AND` beside them upper under lower keywords.
    lower = format_sql("SELECT v:WHERE AS x FROM t WHERE a = 1 AND v:AND = 2;", "snowflake",
                       Style(keyword_case="lower")).text
    assert lower == "select v:WHERE as x\nfrom t\nwhere a     = 1\n  and v:AND = 2;"
    upper = format_sql("select v:select from t where a = 1;", "snowflake", Style()).text
    assert upper == "SELECT v:select\nFROM t\nWHERE a = 1;"


# Statements in dialects other than Snowflake whose keys are strings: a string is not a name
# to the casing pass (it never enters quotes), so none of these may change or decline.
OTHER_DIALECTS = [
    ("postgres", "select data->>'SELECT', data->'FROM' from t where a = 1 and b = 2;",
     "SELECT data ->> 'SELECT'\n     , data -> 'FROM'\nFROM t\nWHERE a = 1\n  AND b = 2;",
     "select data ->> 'SELECT'\n     , data -> 'FROM'\nfrom t\nwhere a = 1\n  and b = 2;"),
    ("postgres", "select json_extract_path_text(data, 'WHERE') from t where x = 1;",
     "SELECT JSON_EXTRACT_PATH_TEXT(data, 'WHERE')\nFROM t\nWHERE x = 1;",
     "select json_extract_path_text(data, 'WHERE')\nfrom t\nwhere x = 1;"),
    ("redshift", "select json_extract_path_text(data, 'WHERE') from t where x = 1;",
     "SELECT JSON_EXTRACT_PATH_TEXT(data, 'WHERE')\nFROM t\nWHERE x = 1;",
     "select json_extract_path_text(data, 'WHERE')\nfrom t\nwhere x = 1;"),
    ("postgres", "select data->>'SELECT' as x from t where a = 1;",
     "SELECT data ->> 'SELECT' AS x\nFROM t\nWHERE a = 1;",
     "select data ->> 'SELECT' as x\nfrom t\nwhere a = 1;"),
    ("snowflake", "select get_path(v, 'WHERE') from t where a = 1;",
     "SELECT GET_PATH(v, 'WHERE')\nFROM t\nWHERE a = 1;",
     "select get_path(v, 'WHERE')\nfrom t\nwhere a = 1;"),
]


@pytest.mark.parametrize(("dialect", "sql", "upper", "lower"), OTHER_DIALECTS)
def test_a_json_key_written_as_a_string_shields_nothing(dialect, sql, upper, lower):
    for case, expected in (("upper", upper), ("lower", lower)):
        result = format_sql(sql, dialect, Style(keyword_case=case))
        assert (result.text, result.declines) == (expected, ())


@pytest.mark.parametrize("dialect", ["postgres", "redshift", "tsql", "databricks"])
def test_no_name_is_taken_from_a_path_outside_snowflake(dialect):
    from sqlalign import keywordcase
    assert keywordcase._snowflake_name_spans("select v:Order from t where a = :Bind", dialect) \
        == frozenset()


def test_a_column_index_is_part_of_the_statement_not_the_path():
    # `v:a[i]` is a subscript of `v:a`: the path ends before it, so it is not printed twice.
    result = format_sql("select v:a[i] from t;", "snowflake", Style())
    assert result.text == "SELECT v:a[i]\nFROM t;"


def test_the_remaining_declines_are_safe_and_named():
    sql = "select v:a::array[0] from t;"
    result = format_sql(sql, "snowflake", Style())
    assert result.text == sql and [d.kind for d in result.declines] == ["upstream"]


@pytest.mark.parametrize("case", ["upper", "lower"])
def test_an_expression_in_a_subscript_is_laid_out_as_any_expression(case):
    result = format_sql("select v:a[1 + 2], v:a[cast(1 as int)] from t;", "snowflake",
                        Style(keyword_case=case))
    assert result.declines == ()
    cast = "CAST(1 AS INT)" if case == "upper" else "cast(1 as int)"
    assert "v:a[1 + 2]" in result.text and f"v:a[{cast}]" in result.text


def test_a_stage_is_a_snowflake_notion_only():
    # In T-SQL `@a-case` is a variable, a minus and a keyword: the guard reads `case` by
    # where it stands, and a stage's no-space run is not one there.
    result = format_sql("select @a-case when 1 = 1 then 1 end from t", "tsql", Style())
    assert result.declines == ()
    assert result.text == "SELECT @a - CASE WHEN 1 = 1 THEN 1 END\nFROM t"
