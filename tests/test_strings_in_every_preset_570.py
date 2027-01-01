"""Strings holding a backslash, a newline or a tab are printed as written, and nothing inside
a `$$` string that is no body is cased, whatever the preset (#570)."""
from dataclasses import replace

import pytest

from sqlalign import casing, extrawords, keywordcase, literalcase, sqlcache, tokenguard
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, PRESETS, preset_style
from sqlalign.written import written_string

STYLES = {name: preset_style(name) for name in sorted(PRESETS)}
STYLES |= {case: replace(HOUSE, keyword_case=case)
           for case in ("lower", "preserve", "capitalize")}
STYLES["literals"] = replace(HOUSE, literal_case="lower", extra_keywords=("hello",))
STYLES["bodies"] = replace(HOUSE, keyword_case="lower", literal_case="upper",
                           extra_keywords=("hello",), format_dollar_bodies=True,
                           format_script_bodies=True)


@pytest.fixture(params=sorted(STYLES))
def style(request):
    return STYLES[request.param]


def kept(sql, dialect, style, *strings):
    result = format_sql(sql, dialect, style)
    assert not result.warnings
    for string in strings:
        assert result.text.count(string) == sql.count(string)
    assert format_sql(result.text, dialect, style).text == result.text
    return result.text


@pytest.mark.parametrize("sql, string", [
    (r"select regexp_replace(a, '\\d+', '') as x, b from t", r"'\\d+'"),
    (r"select '\d+', b from t", r"'\d+'"),
    (r"select '\x41', b from t", r"'\x41'"),
    (r"select a from t where b like '%\_%' escape '\\'", r"'%\_%'"),
    (r"select N'\d+', b from t", r"N'\d+'"),
    ("select 'One\n   Two', b from t", "'One\n   Two'"),
    ("select 'One\tTwo', b from t", "'One\tTwo'"),
    (r"select 'It\'s \d', b from t", r"'It\'s \d'"),
], ids=["regexp", "digit", "hex", "like", "national", "newline", "tab", "quote"])
@pytest.mark.parametrize("dialect", ["snowflake", "redshift", "databricks"])
def test_a_string_of_escapes_is_kept(dialect, sql, string, style):
    kept(sql, dialect, style, string)


@pytest.mark.parametrize("dialect", ["snowflake", "redshift"])
@pytest.mark.parametrize("string", ["N'One\nTwo'", "N'One\tTwo'"])
def test_a_national_string_of_two_lines_or_a_tab_is_kept(dialect, string, style):
    kept(f"select {string}, b from t", dialect, style, string)


INNER = ["$$Hello$$", "$$it's$$", "$$e'x'$$", "$$null NULL$$", "$tAg$select Null$tAg$",
         "$$ U&'x' b'1' N'z' $$", "$$begin x := e'X'; end$$"]
AROUND = {
    "select": "select {0}, b from t",
    "sql_body": "create function f() returns text language sql as "
                "$f$ select {0} as a, b from t $f$;",
    "plpgsql_body": "create function f() returns text language plpgsql as "
                    "$f$ begin x := {0}; return {0}; end $f$;",
    "insert": "insert into t (a) values ({0})",
    "comment": "comment on table t is {0}",
    "default": "create table t (a text default {0}, b int)",
}


@pytest.mark.parametrize("around", sorted(AROUND))
@pytest.mark.parametrize("string", INNER)
@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
def test_nothing_inside_a_dollar_string_is_cased(dialect, string, around, style):
    kept(AROUND[around].format(string), dialect, style, string)


def test_a_string_after_a_nested_body_is_not_cased(style):
    sql = ("create function f() returns void language plpgsql as $f$\nBEGIN\n"
           "  CREATE FUNCTION g() RETURNS int AS $$ SELECT 1 $$ LANGUAGE sql;\n"
           "  INSERT INTO t (a) VALUES ($$Hello NULL$$);\n"
           "  SELECT A INTO B FROM T;\nEND $f$;")
    result = format_sql(sql, "postgres", style)
    assert result.text != sql
    assert "$$Hello NULL$$" in result.text
    # The nested CREATE FUNCTION is a statement the body formatter does not read.
    assert all("statement in a body not read" in str(w) for w in result.warnings)


def test_a_dollar_string_is_no_body_to_fold():
    sql = ("CREATE FUNCTION f(a text DEFAULT $$select Abc from Tbl$$) RETURNS int "
           "AS $f$ select Xy from Tq $f$ LANGUAGE sql")
    out = tokenguard.fold_body_names(sql, sql, "postgres", "lower", frozenset(), [])
    assert "$$select Abc from Tbl$$" in out and "select xy from tq" in out


def test_a_body_is_still_cased():
    sql = "create function f() returns text language sql as $f$ SELECT A, B FROM T $f$;"
    out = format_sql(sql, "postgres", STYLES["lower"]).text
    assert "select A\n" in out and "from T" in out


@pytest.mark.parametrize("before", [
    "create function f() returns int language sql as ",
    "create function f() returns int language sql as -- note\n",
    "create function f() returns int language sql as /* note */ ",
    "do ", "do language plpgsql ", "execute immediate ", "",
])
def test_the_dollar_quote_after_as_or_do_is_a_body(before):
    sql = f"{before}$$ SELECT NULL $$"
    assert keywordcase.apply(sql, frozenset(), "lower", "postgres").endswith("$$ select null $$")


@pytest.mark.parametrize("before", ["SELECT ", "SELECT a AS b, ", "INSERT INTO t VALUES ("])
def test_any_other_dollar_quote_is_a_string(before):
    sql = f"{before}$$ SELECT NULL $$"
    assert keywordcase.apply(sql, frozenset(), "lower", "postgres").endswith("$$ SELECT NULL $$")


def test_the_literal_and_extra_word_passes_leave_a_dollar_string_alone():
    sql = "select null, hello(1), $$select null, hello(1)$$ from t"
    assert literalcase.apply(sql, sql, "postgres", "upper", True) == sql.replace(
        "null,", "NULL,", 1)
    style = replace(HOUSE, extra_functions=("HELLO",))
    out = extrawords.apply(sql, "postgres", style, True)
    assert out != sql and "$$select null, hello(1)$$" in out


@pytest.mark.parametrize("sql", [
    r"select 'a\d'", r"select N'it''s'", r"select e'it\'s'", r"select U&'it''s'",
    "select $$ab$$",
])
def test_a_stamp_is_not_used_once_the_value_has_changed(sql):
    (tree,) = sqlcache.parse(sql, read=casing.parse_dialect("redshift"))
    literal = tree.expressions[0]
    assert written_string(literal) == sql[len("select "):]
    literal.set("this", "other")
    assert written_string(literal) is None
    assert "other" in casing.render_expr(tree.expressions[0], "redshift")
