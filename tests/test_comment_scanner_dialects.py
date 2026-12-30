"""The comment scanner walks the splitter's regions under each dialect's
rules (#169), and the file guard compares a literal's body exactly."""
import pytest

from sqlalign import formatter
from sqlalign.casing import render_style
from sqlalign.scan import scan_comments, scan_rules
from sqlalign.style import HOUSE


def _texts(sql, dialect):
    return [c.verbatim for c in scan_comments(sql, scan_rules(dialect))]


@pytest.mark.parametrize(("dialect", "sql", "comments"), [
    # Snowflake `//` is a line comment; elsewhere it is two slashes.
    ("snowflake", "select a // note\n, b from t", ["// note"]),
    ("postgres", "select 4 // 2 -- x\n", ["-- x"]),
    # A backslash escapes the quote in Redshift and Databricks strings.
    ("redshift", "select 'a\\' -- not' -- yes\n", ["-- yes"]),
    ("databricks", "select 'a\\' -- not' -- yes\n", ["-- yes"]),
    # Quoted identifiers: T-SQL brackets, Databricks backticks.
    ("tsql", "select [a--b] -- yes\n", ["-- yes"]),
    ("databricks", "select `a--b` -- yes\n", ["-- yes"]),
    # Databricks `"..."` is a string, still opaque.
    ("databricks", 'select "a -- b" -- yes\n', ["-- yes"]),
])
def test_comments_follow_the_dialect(dialect, sql, comments):
    assert _texts(sql, dialect) == comments


def _format(sql, dialect="snowflake"):
    with render_style(HOUSE):
        return formatter._format_all(sql, dialect, HOUSE)


@pytest.mark.parametrize(("sql", "laid_out"), [
    ("// header\nselect a // first\n, b from t;\n",
     "// header\nSELECT a // first\n     , b\nFROM t;\n"),
    ("select a from t where x = 1\n// lead y\nand y = 2; // tail\n",
     "SELECT a\nFROM t\nWHERE x = 1\n  // lead y\n  AND y = 2; // tail\n"),
])
def test_snowflake_slash_comments_are_laid_out(sql, laid_out):
    r = _format(sql)
    assert r.outcomes == ("formatted",)
    assert r.text == laid_out


@pytest.mark.parametrize("where", ["// sqlalign: skip\nselect a,b from t;\n",
                                   "select a,b from t; // sqlalign: skip\n"])
def test_snowflake_skip_directive_with_slashes(where):
    r = _format(where)
    assert r.text == where
    assert [d.kind for d in r.declines] == ["skipped"]


@pytest.mark.parametrize(("sql", "laid_out"), [
    ("select a,\n// why b\nb from t;\n", "SELECT a\n     // why b\n     , b\nFROM t;\n"),
    ("select a from t where x = 1 and\n// why y\ny = 2;\n",
     "SELECT a\nFROM t\nWHERE x = 1\n  // why y\n  AND y = 2;\n"),
])
def test_an_own_line_slash_comment_stays_above_its_row(sql, laid_out):
    """It leads the next item, so it sits on its own line above it."""
    r = _format(sql)
    assert r.outcomes == ("formatted",)
    assert r.text == laid_out


def test_whitespace_skipping_steps_over_slash_comments():
    from sqlalign.layout.comments import _skip_ws_comments

    assert _skip_ws_comments("// c\n select", 0, scan_rules("snowflake")) == 6
    assert _skip_ws_comments("// c\n select", 0, scan_rules("postgres")) == 0


@pytest.mark.parametrize(("dialect", "before", "after"), [
    ("snowflake", "select $$Hi$$;", "select $$hi$$;"),
    ("databricks", 'select "Hi";', 'select "hi";'),
])
def test_the_file_guard_sees_case_inside_a_literal(dialect, before, after):
    assert not formatter.file_opaque_equal(before, after, dialect)


def test_the_file_guard_refuses_a_national_prefix_that_changed_case():
    assert not formatter.file_opaque_equal("select n'x';", "select N'x';", "postgres")


@pytest.mark.parametrize(("dialect", "before", "after"), [
    ("postgres", "select e'x';", "select E'x';"),
    ("postgres", "select u&'x';", "select U&'x';"),
    # T-SQL's quoteless hex: the generator prints `0x`.
    ("tsql", "select 0XFF;", "select 0xFF;"),
])
def test_the_file_guard_still_folds_a_prefix(dialect, before, after):
    assert formatter.file_opaque_equal(before, after, dialect)


def test_tsql_upper_hex_literal_still_formats():
    from sqlalign.formatter import format_sql

    r = format_sql("select 0XFF as a from t;\n", "tsql")
    assert r.outcomes == ("formatted",)


def test_snowflake_temp_table_after_a_slash_comment_keeps_temp():
    r = _format("// scratch\ncreate temp table t (a int);\n")
    assert r.outcomes == ("formatted",)
    assert "CREATE TEMP TABLE" in r.text


def test_a_slash_header_does_not_make_a_statement_multiline():
    from sqlalign.formatter import format_sql

    sql = "// nightly\ntruncate table staging;\ninsert into staging select a from src;\n"
    out = format_sql(sql, "snowflake").text
    assert out.startswith("// nightly\nTRUNCATE TABLE staging;\nINSERT INTO staging\n")
