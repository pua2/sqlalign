"""`literal_case`: the case of TRUE, FALSE and NULL apart from the other keywords (#351)."""
import pytest
from conftest import out_settings as out

from sqlalign.formatter import format_sql
from sqlalign.sqlfluffconfig import sqlfluff_config
from sqlalign.style import PRESETS, Style, preset_style

DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")
KEYWORD_CASES = ("upper", "lower", "capitalize", "preserve")
QUERY = ("select Null as a, TRUE as b, x is not NULL as c, coalesce(y, False) as d "
         "from t where z is null;\n")


# T-SQL has no boolean literals: a statement with `TRUE` in it is passed through.
TSQL_QUERY = "select Null as a, x is not NULL as c from t where z is null;\n"


def query(dialect):
    return TSQL_QUERY if dialect == "tsql" else QUERY


def literals(text):
    return [w.strip(",();") for w in text.split()
            if w.strip(",();").lower() in ("null", "true", "false")]


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_follow_is_the_default(dialect, keyword_case):
    assert out(query(dialect), dialect, keyword_case=keyword_case) == out(
        query(dialect), dialect, keyword_case=keyword_case, literal_case="follow")


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("literal_case, expected", [
    ("upper", ["NULL", "TRUE", "NULL", "FALSE", "NULL"]),
    ("lower", ["null", "true", "null", "false", "null"]),
    ("preserve", ["Null", "TRUE", "NULL", "False", "null"]),
])
def test_each_value(dialect, keyword_case, literal_case, expected):
    text = out(query(dialect), dialect, keyword_case=keyword_case, literal_case=literal_case)
    assert literals(text) == ([expected[0], expected[2], expected[4]]
                              if dialect == "tsql" else expected)
    assert out(text, dialect, keyword_case=keyword_case, literal_case=literal_case) == text


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_every_preset(preset):
    style = preset_style(preset, literal_case="preserve")
    text = format_sql(QUERY, "postgres", style).text
    assert literals(text) == ["Null", "TRUE", "NULL", "False", "null"]
    assert format_sql(text, "postgres", style).text == text


@pytest.mark.parametrize("clause", [
    "create table t (a int not null);",
    "create table t (a int null);",
    "create table t (a numeric(4, 2) default 0 null);",
    "create table t (a int references u (a) on delete set null);",
    "alter table t alter column a set not null;",
    "create table t (a numeric(4, 2) not null, b int default 1 not null);",
    "create table t (a int default true not null);",
])
def test_a_constraint_null_is_a_keyword(clause):
    text = out(clause, literal_case="lower")
    assert "null" not in text
    assert "NULL" in text


@pytest.mark.parametrize("statement", [
    "select * from t where a is not distinct from null;",
    "select case when a then null else null end from t;",
    "insert into t (a) values (null);",
    "update t set a = null where b in (null, 1);",
    "select distinct null from t;",
    "select not null as a from t;",
    "select a from t where not null;",
    "select a from t where b and not null;",
    "select coalesce(a, not null) from t;",
])
def test_a_value_null_is_a_literal(statement):
    text = out(statement, literal_case="lower")
    assert "NULL" not in text and "null" in text


def test_strings_quoted_names_and_comments_are_untouched():
    text = out('select \'NULL\', "True" from t; -- FALSE\n', literal_case="lower")
    assert "'NULL'" in text and '"True"' in text and "-- FALSE" in text


def test_a_dollar_body():
    text = out("create function f() returns int as $$ declare v int := NULL; begin "
               "if v is NULL then return NULL; end if; return 1; end; $$ language plpgsql;",
               literal_case="lower")
    assert "NULL" not in text and text.count("null") == 3


def test_a_body_kept_as_a_string_is_untouched():
    source = ("create function f() returns int as $$ return NULL $$ language python;")
    assert "return NULL" in format_sql(
        source, "databricks", Style(literal_case="lower")).text
    kept = "create function f() returns int as $$ select NULL $$ language sql;"
    assert "select NULL" in format_sql(
        kept, "postgres", Style(literal_case="lower", format_dollar_bodies=False)).text


def test_a_tsql_block_and_procedure():
    source = ("create procedure p @a int as\nbegin\nif @a is NULL return NULL;\n"
              "select NULL;\nend\ngo\n")
    text = out(source, "tsql", literal_case="lower")
    assert "NULL" not in text and text.count("null") == 3
    assert out(text, "tsql", literal_case="lower") == text


@pytest.mark.parametrize("literal_case", ["upper", "lower"])
def test_sqlfluff_config_sets_cp04(literal_case):
    config = sqlfluff_config(Style(keyword_case="capitalize", literal_case=literal_case),
                             "postgres")
    assert (f"[sqlfluff:rules:capitalisation.literals]\ncapitalisation_policy = {literal_case}"
            in config)


def test_sqlfluff_config_preserve_excludes_cp04():
    config = sqlfluff_config(Style(literal_case="preserve"), "postgres")
    assert "capitalisation.types, capitalisation.literals" in config
    assert "[sqlfluff:rules:capitalisation.literals]" not in config


def test_sqlfluff_config_follow_is_unchanged():
    assert sqlfluff_config(Style(), "postgres") == sqlfluff_config(
        Style(literal_case="follow"), "postgres")
    assert "capitalisation_policy = upper" in sqlfluff_config(Style(), "postgres")


def test_a_bad_value_is_refused():
    with pytest.raises(ValueError, match="literal_case"):
        Style(literal_case="capitalize")
