"""`extra_keywords` and `extra_functions`: a project's own words, cased by position (#351)."""
import pytest
from conftest import out_settings as out

from sqlalign.configfile import ConfigError, build_style, describe
from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, Style, preset_style

DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")
KEYWORD_CASES = ("upper", "lower", "capitalize", "preserve")
WORDS = {"extra_keywords": ("delta", "parquet"), "extra_functions": ("my_fn",)}
VALUE = {"upper": "LZO", "lower": "lzo", "capitalize": "Lzo", "preserve": "lZo"}
CASED = {"upper": ("DELTA", "MY_FN"), "lower": ("delta", "my_fn"),
         "capitalize": ("Delta", "My_fn"), "preserve": ("dElta", "My_Fn")}


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_a_value_word_takes_the_keyword_case(keyword_case):
    sql = "create table t (lzo int, a int encode lZo);\n"
    default = out(sql, "databricks", keyword_case=keyword_case)
    text = out(sql, "databricks", keyword_case=keyword_case, extra_keywords=("lzo",))
    assert f"ENCODE {VALUE[keyword_case]}".lower() in text.lower() and VALUE[keyword_case] in text
    assert " lzo " in text.replace("  ", " ")
    assert text.lower() == default.lower()
    assert out(text, "databricks", keyword_case=keyword_case, extra_keywords=("DELTA",)) == text


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_a_call_takes_the_function_case(keyword_case, dialect):
    sql = "select My_Fn(a) as x from t;\n"
    text = out(sql, dialect, keyword_case=keyword_case, **WORDS)
    assert f"{CASED[keyword_case][1]}(a)" in text
    assert out(text, dialect, keyword_case=keyword_case, **WORDS) == text


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("sql", [
    "select delta, parquet, my_fn from my_fn;\n",
    "select a as delta, b parquet from t as my_fn;\n",
    "select t.delta, delta.a, x.my_fn(a) from delta join my_fn on 1 = 1;\n",
    "select 'delta my_fn(a)' as a from t; -- delta my_fn(a)\n",
    'select "delta", "my_fn"(a) from t;\n',
    "insert into delta (parquet) values (1);\n",
    "update delta set parquet = 1 where my_fn = 2;\n",
    "create table delta (parquet int, my_fn int);\n",
    "with delta as (select 1 as parquet) select parquet from delta;\n",
    "select @delta, $parquet from t;\n",
])
def test_a_name_is_never_recased(sql, dialect):
    style = Style(**WORDS)
    assert format_sql(sql, dialect, style).text == format_sql(sql, dialect, Style()).text


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_every_preset(preset):
    sql = "create table t (delta int, b int) using delta;\nselect my_fn(delta) from t;\n"
    style = preset_style(preset, **WORDS)
    text = format_sql(sql, "databricks", style).text
    case = preset_style(preset).keyword_case
    word, call = CASED[case]
    if case == "preserve":
        word, call = "delta", "my_fn"
    assert f"{word};" in text and f"{call}(" in text
    assert "delta INT" in " ".join(text.split()).replace("int", "INT")
    assert format_sql(text, "databricks", style).text == text


def test_a_dollar_body():
    sql = ("create function g() returns int as $$ begin insert into t (my_fn) values "
           "(my_fn(1)); return 1; end; $$ language plpgsql;\n")
    text = out(sql, **WORDS)
    assert "INSERT INTO t (my_fn)" in text and "MY_FN(1)" in text
    assert out(text, **WORDS) == text


def test_an_explicit_function_case_wins():
    assert "My_Fn(a)" not in out("select My_Fn(a) from t;\n", function_case="lower", **WORDS)
    assert "my_fn(a)" in out("select My_Fn(a) from t;\n", function_case="lower", **WORDS)


def test_a_statement_left_as_written_is_untouched():
    sql = "-- sqlalign: skip\nselect my_fn(a) from t;\n"
    assert format_sql(sql, "postgres", Style(**WORDS)).text == sql


def test_config_and_describe():
    style = build_style({"extra_keywords": ["delta"], "extra_functions": ["my_fn"]})
    assert style.extra_keywords == ("delta",) and style.extra_functions == ("my_fn",)
    assert 'extra_keywords = ["delta"]' in describe(style)
    assert "extra_functions = []" in describe(Style())


@pytest.mark.parametrize("bad", ["delta", ["two words"], ["a.b"], [1], ['x"y']])
def test_a_bad_value_is_refused(bad):
    with pytest.raises((ValueError, ConfigError), match="extra_keywords"):
        build_style({"extra_keywords": bad})
