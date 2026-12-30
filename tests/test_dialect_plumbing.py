"""Groundwork for Snowflake and Databricks (#160): scanner rules from the
tokenizer, house generators, and one dialect list.

Each dialect was offered to users once its audit was done (Snowflake #162,
Databricks #163). What is here must not change anything for Postgres,
Redshift or T-SQL.
"""
import sqlglot

from sqlalign import plpgsqltext
from sqlalign.casing import render_expr
from sqlalign.scan import ScanRules, scan_rules
from sqlalign.splitter import split_statements


def test_existing_dialects_keep_exactly_their_rules():
    """Derived from the tokenizer now, and identical to the rules that were
    written out by hand before."""
    off = {"backtick": False, "dq_string": False, "slash_comment": False,
           "nested_comments": True, "raw_strings": False}
    assert scan_rules("postgres") == ScanRules(backslash=False, brackets=False,
                                               dollar="tagged", top=False, **off)
    assert scan_rules("redshift") == ScanRules(backslash=True, brackets=False,
                                               dollar="tagged", top=True, **off)
    # T-SQL has no dollar quotes, so `$x$` no longer opens one: `a$x$b` is a
    # legal T-SQL name, and it swallowed the rest of the file before.
    assert scan_rules("tsql") == ScanRules(backslash=False, brackets=True, dollar="",
                                           top=True, **off)


def test_databricks_backticks_and_double_quoted_strings_are_opaque():
    sql = 'select `a;b` from t; select "a\\";b" from u;\n'
    assert split_statements(sql, "databricks") == [
        "select `a;b` from t; ", 'select "a\\";b" from u;\n']


def test_snowflake_slash_comments_are_comments():
    sql = "select 1; // a; comment\nselect 2; // tail\n"
    assert split_statements(sql, "snowflake") == [
        "select 1; // a; comment\n", "select 2; // tail\n"]
    # An own-line `//` comment is a region: its `;` does not end a statement.
    assert split_statements("// a; b\nselect 1;\n", "snowflake") == ["// a; b\nselect 1;\n"]


def test_a_snowflake_dollar_body_is_opaque_and_not_plpgsql():
    """Snowflake's `$$` holds Snowflake Scripting, JavaScript or Python: the
    splitter keeps it whole and the PL/pgSQL formatter never runs on it."""
    sql = ("create procedure p() returns string language javascript as $$ return 'x;y'; $$;\n"
           "select 1;\n")
    assert len([p for p in split_statements(sql, "snowflake") if p.strip()]) == 2
    node = sqlglot.parse_one(sql.split("\n")[0], read="snowflake")
    assert not plpgsqltext.is_dollar_create(node, "snowflake")


def test_the_house_generators_are_registered():
    for dialect in ("snowflake", "databricks"):
        node = sqlglot.parse_one("select a::int from t where b <> 1", read=dialect)
        assert render_expr(node, dialect) == "SELECT a::INT FROM t WHERE b != 1"


def test_the_gui_offers_exactly_the_supported_dialects():
    from sqlalign.gui import sample_for
    from sqlalign.style import SUPPORTED_DIALECTS
    for dialect in SUPPORTED_DIALECTS:
        assert sample_for(dialect)
    assert sample_for("snowflake") == sample_for("postgres")


def test_databricks_raw_strings_take_no_escapes():
    sql = "SELECT r'C:\\', ';' AS x;\nSELECT 2;\n"
    assert split_statements(sql, "databricks") == ["SELECT r'C:\\', ';' AS x;", "\nSELECT 2;\n"]


def test_snowflake_block_comments_do_not_nest():
    sql = "/* a /* b */ SELECT 'x */; y' AS c;\nSELECT 2;\n"
    assert split_statements(sql, "snowflake") == [
        "/* a /* b */ SELECT 'x */; y' AS c;", "\nSELECT 2;\n"]


def test_snowflake_has_only_bare_dollar_quotes():
    """`a$x$b` is one Snowflake identifier, not the start of a `$x$` quote."""
    sql = "SELECT a$x$b FROM t;\nSELECT '$x$;' AS s;\n"
    assert split_statements(sql, "snowflake") == [
        "SELECT a$x$b FROM t;", "\nSELECT '$x$;' AS s;\n"]


def test_databricks_dollar_function_body_is_one_statement():
    """sqlglot parses these bodies in the parser, not the tokenizer (#173)."""
    sql = ("create function f(x int) returns int language python as $$\n"
           "y = x; return y\n$$;\nselect 1;\n")
    assert split_statements(sql, "databricks") == [sql[:-len("\nselect 1;\n")], "\nselect 1;\n"]
    assert scan_rules("databricks").dollar == "bare"


def test_lower_keyword_case_leaves_a_databricks_python_body_alone():
    from sqlalign import keywordcase

    out = keywordcase.apply("SELECT $$ Return X $$", set(), "lower", "databricks")
    assert out == "select $$ Return X $$"
