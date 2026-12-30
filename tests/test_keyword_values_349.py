"""Keyword values (#349): a word that stands where a value goes but is the dialect's own
keyword takes `keyword_case`; any other word is a name and keeps its case."""
import re

import pytest

from sqlalign.formatter import format_sql
from sqlalign.sqlfluffconfig import sqlfluff_config
from sqlalign.style import Style

CASES = [
    ("redshift", "create table t (a bigint encode {w}, b int encode {w2});", "az64", "zstd",
     ("ENCODE AZ64", "ENCODE ZSTD"), ("encode az64", "encode zstd")),
    ("redshift", "create external table s.t (a int) stored as {w} location 's3://x/';",
     "Parquet", "ORC", ("STORED AS PARQUET",), ("stored as parquet",)),
    ("databricks", "create table t (a int) using {w} partitioned by (a);", "Delta", "csv",
     ("USING DELTA",), ("using delta",)),
    ("tsql", "merge t using s on t.a = s.a when matched then update set a = 1 "
             "output {w}, {w2}.id, deleted.x;", "$Action", "Inserted",
     ("OUTPUT $ACTION, INSERTED.id, DELETED.x",), ("output $action, inserted.id, deleted.x",)),
    ("postgres", "select {w}(1, 2), {w2}(a, b) from t;", "Row", "row", ("ROW(1, 2)", "ROW(a, b)"),
     ("row(1, 2)", "row(a, b)")),
]


@pytest.mark.parametrize(("dialect", "template", "w", "w2", "upper", "lower"), CASES)
@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
def test_a_keyword_value_takes_keyword_case(dialect, template, w, w2, upper, lower, keyword_case):
    sql = template.format(w=w, w2=w2)
    result = format_sql(sql, dialect, Style(keyword_case=keyword_case))
    assert not result.declines, result.declines
    for want in (upper if keyword_case == "upper" else lower):
        assert want in result.text, result.text
    again = format_sql(result.text, dialect, Style(keyword_case=keyword_case))
    assert again.text == result.text


@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
def test_a_word_off_the_list_keeps_its_case(keyword_case):
    """Formatted under both cases, the name as written: it is not a keyword value, and lowering
    it would change it."""
    for dialect, sql, name in [
            ("databricks", "create table t (a int) using My_Format partitioned by (a);",
             "My_Format"),
            ("redshift", "create table t (a int encode Custom_Codec);", "Custom_Codec")]:
        out = format_sql(sql, dialect, Style(keyword_case=keyword_case))
        assert out.text.count(name) == sql.count(name)
        assert not out.declines and out.text != sql


DELETES = [
    ("delete from t output {w}.a;", "DELETE FROM t\nOUTPUT DELETED.a;",
     "delete from t\noutput deleted.a;"),
    ("delete from t output {w}.a into @x where b = 1;", "OUTPUT DELETED.a INTO @x\nWHERE b = 1;",
     "output deleted.a into @x\nwhere b = 1;"),
    ("delete t output {w}.a into @x where b = 1;", "OUTPUT DELETED.a INTO @x\nWHERE b = 1;",
     "output deleted.a into @x\nwhere b = 1;"),
]


@pytest.mark.parametrize(("template", "upper", "lower"), DELETES)
@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
@pytest.mark.parametrize("written", ["deleted", "Deleted"])
def test_delete_output_is_cased_like_the_other_statements(template, upper, lower, keyword_case,
                                                          written):
    result = format_sql(template.format(w=written), "tsql", Style(keyword_case=keyword_case))
    assert not result.declines, result.declines
    assert (upper if keyword_case == "upper" else lower) in result.text
    assert format_sql(result.text, "tsql", Style(keyword_case=keyword_case)).text == result.text


@pytest.mark.parametrize("function_case", ["keyword", "lower", "upper", "preserve"])
@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
def test_encode_is_a_keyword_whatever_function_case_says(keyword_case, function_case):
    """`encode` is also a function; before a codec it is the clause."""
    result = format_sql("create table t (a int encode zstd);", "redshift",
                        Style(keyword_case=keyword_case, function_case=function_case))
    assert not result.declines
    want = "ENCODE ZSTD" if keyword_case == "upper" else "encode zstd"
    assert want in result.text


@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
@pytest.mark.parametrize("sql", [
    "set @r = (select a from t for xml raw('db'), elements);",
    "declare @r xml = (select a from t for xml path('x'), root('rs'), type);",
    "select a from t for xml raw('db'), elements;",
])
def test_for_xml_options_are_keywords_in_a_set_and_keep_their_names(sql, keyword_case):
    out = format_sql(sql, "tsql", Style(keyword_case=keyword_case)).text
    fold = str.upper if keyword_case == "upper" else str.lower
    for word in ("raw", "elements", "path", "root", "type"):
        if f" {word}" in sql:
            assert fold(word) in re.findall(r"[A-Za-z_]+", out), out
    for name in ("'db'", "'x'", "'rs'"):
        assert name in out or name not in sql


@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
def test_words_off_the_list_and_names_in_the_risky_positions_keep_their_case(keyword_case):
    """A word sqlfluff reads as an object, a column named like a value and a table named like
    a keyword value are names, in statements that do hold keyword values."""
    style = Style(keyword_case=keyword_case)
    cases = [
        ("redshift", "create table t (Zstd int encode az64, Raw int encode zstd);",
         ("Zstd", "Raw")),
        ("databricks", "create table Delta (Hive int) using delta;", ("Delta", "Hive")),
        ("tsql", "update Inserted set Deleted = 1 output inserted.Deleted, deleted.Inserted;",
         ("Inserted", "Deleted")),
        ("tsql", "delete from Inserted output deleted.Inserted;", ("Inserted",)),
    ]
    for dialect, sql, names in cases:
        out = format_sql(sql, dialect, style)
        assert not out.declines, (sql, out.declines)
        for name in names:       # every occurrence, not only one of them
            assert out.text.count(name) == sql.count(name), (name, sql, out.text)


@pytest.mark.parametrize("dialect", ["databricks"])
@pytest.mark.parametrize("word", ["Hive", "Libsvm", "My_Format"])
def test_a_word_off_the_list_after_using_is_a_name(dialect, word):
    """sqlfluff reads `hive` and `libsvm` as objects, not keywords, and the author's own format
    class is a name: kept as written in upper and in lower case."""
    sql = f"create table t (a int) using {word};"
    out = format_sql(sql, dialect, Style(keyword_case="upper"))
    assert not out.declines and f"USING {word}" in out.text
    low = format_sql(sql, dialect, Style(keyword_case="lower"))
    assert not low.declines and f"using {word}" in low.text


# ---- an explicit function_case / type_case wins, and the generated config agrees -----------

def test_an_explicit_function_case_wins_over_sqlfluffs_lexing_in_tsql():
    sql = "select Cast(a as int), Coalesce(a, 1), Row_Number() over (order by a) from t;"
    preserved = format_sql(sql, "tsql", Style(function_case="preserve")).text
    assert "Cast(a" in preserved and "Coalesce(a" in preserved and "Row_Number()" in preserved
    lowered = format_sql(sql, "tsql", Style(keyword_case="upper", function_case="lower")).text
    assert "cast(a" in lowered and "coalesce(a" in lowered and "row_number()" in lowered
    default = format_sql(sql, "tsql", Style(keyword_case="upper")).text
    assert "CAST(a" in default and "COALESCE(a" in default and "ROW_NUMBER()" in default


def test_an_explicit_type_case_wins_for_interval():
    sql = "select interval '1 day', x::interval from t;"
    out = format_sql(sql, "redshift", Style(keyword_case="upper", type_case="lower")).text
    assert out.count("interval") == 2 and "INTERVAL" not in out


def test_the_max_of_a_tsql_type_follows_type_case_not_function_case():
    sql = "select cast(y as nvarchar(max)), max(a) from t;"
    lowered = format_sql(sql, "tsql", Style(keyword_case="upper", type_case="lower")).text
    assert "nvarchar(max)" in lowered and "MAX(a)" in lowered
    named = format_sql(sql, "tsql", Style(keyword_case="upper", function_case="lower")).text
    assert "NVARCHAR(MAX)" in named and "max(a)" in named


@pytest.mark.parametrize("function_case", ["keyword", "lower", "preserve"])
def test_the_generated_config_ignores_t_sql_functions_only_while_function_case_is_explicit(
        function_case):
    config = sqlfluff_config(Style(function_case=function_case, type_case="lower"), "tsql")
    assert "ignore_words = " in config
    words = config.split("ignore_words = ")[1].split("\n")[0].split(",") \
        if "ignore_words = " in config else []
    assert ("CAST" in words) is (function_case != "keyword")
    assert "MAX" in words                   # type_case is lower in this config
    assert "INTERVAL" not in words


@pytest.mark.parametrize("type_case", ["keyword", "upper", "preserve"])
def test_the_generated_config_ignores_redshift_interval_only_while_type_case_is_explicit(
        type_case):
    config = sqlfluff_config(Style(type_case=type_case), "redshift")
    assert ("ignore_words = INTERVAL" in config) is (type_case != "keyword")
