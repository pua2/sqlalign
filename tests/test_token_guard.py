"""The token guard (#246): the output's tokens are the input's tokens.

The semantic check compares trees, so anything sqlglot reads the same way on both
sides slips through it. These tests feed the guard the output a faulty renderer
would produce and check it names the first token that changed, and that each
difference a setting or a documented behaviour asks for is allowed.
"""
import dataclasses

import pytest
import sqlglot

from sqlalign import tokenguard
from sqlalign.formatter import attempt_statement, format_sql
from sqlalign.style import HOUSE, Style


def change(before, after, dialect="postgres", style=HOUSE):
    trees = sqlglot.parse(before, read=dialect)
    return tokenguard.first_change(before, after, dialect, style, trees)


def with_style(**kwargs):
    return dataclasses.replace(HOUSE, **kwargs)


# ---- the named allowances are accepted -------------------------------------

@pytest.mark.parametrize(("before", "after", "dialect", "style"), [
    # keyword_case: keywords, built-in functions and types, either way round
    ("select a from t where b in (1) group by a", "SELECT a FROM t WHERE b IN (1) GROUP BY a",
     "postgres", HOUSE),
    ("SELECT COUNT(*), Cast(a AS Int) FROM t", "select count(*), cast(a as int) from t",
     "postgres", with_style(keyword_case="lower")),
    ("select upper(a), cast(b as varchar(3)) from t",
     "SELECT UPPER(a), CAST(b AS VARCHAR(3)) FROM t", "tsql", HOUSE),
    # keyword_case, for a literal's prefix letter
    ("select n'x' from t", "SELECT N'x' FROM t", "tsql", HOUSE),
    # neq_style, both ways
    ("select a from t where b <> 1", "select a from t where b != 1", "postgres", HOUSE),
    ("select a from t where b != 1", "select a from t where b <> 1", "postgres",
     with_style(neq_style="<>")),
    # decimal_style
    ("create table t (a numeric(3, 1))", "create table t (a DECIMAL(3, 1))", "postgres",
     with_style(decimal_style="DECIMAL")),
    # table_alias_style, both ways
    ("select a from t as x", "select a from t x", "postgres", HOUSE),
    ("select a from t x join u as y on 1 = 1", "select a from t as x join u as y on 1 = 1",
     "postgres", with_style(table_alias_style="as")),
    # the statement terminator
    ("select a from t", "select a from t;", "postgres", HOUSE),
    # moved_negation: the NOT moves onto its operator
    ("select a from t where not b is null", "select a from t where b is not null", "tsql", HOUSE),
    ("select a from t where not b in (1)", "select a from t where b not in (1)", "postgres", HOUSE),
    # whitespace inside a multi-word keyword
    ("select a from t group  by a order\nby a", "select a from t group by a order by a",
     "postgres", HOUSE),
    # dollar_header: a `$$` function's properties are written in a fixed order
    ("create function f() returns int as $$ select 1 $$ language sql;",
     "create function f() returns int language sql as $$ select 1 $$;", "postgres", HOUSE),
])
def test_an_allowed_difference_is_accepted(before, after, dialect, style):
    assert change(before, after, dialect, style) is None


def test_the_item_of_get_diagnostics_is_printed_in_upper_case():
    before = ("create function f() returns int language plpgsql as $$ declare n int; begin "
              "get diagnostics n = row_count; return n; end; $$;")
    after = before.replace("row_count;", "ROW_COUNT;")
    assert change(before, after) is None


# ---- anything else declines, naming the first differing pair ---------------

def test_a_user_functions_case_is_not_changed():
    assert change("select Split(x, ',') from t", "select SPLIT(x, ',') from t",
                  "tsql") == "token changed: 'Split' -> 'SPLIT'"


def test_two_user_calls_swapped_between_positions():
    before = "select Split(x, ','), SPLIT(y, ',') from t"
    swapped = "select SPLIT(x, ','), Split(y, ',') from t"
    assert change(before, swapped, "tsql") == "token changed: 'Split' -> 'SPLIT'"


def test_a_user_function_keeps_its_name_in_an_unchanged_statement():
    sql = "select Split(x, ','), SPLIT(y, ',') from t"
    assert change(sql, sql, "tsql") is None


def test_a_double_quoted_name_is_not_printed_in_brackets_under_tsql():
    """The guard rejects the bracketed spelling; the T-SQL printer keeps the
    written delimiter (#247), so the statement formats."""
    sql = 'select "hello" from t'
    assert change(sql, "select [hello] from t", "tsql") == "token changed: '\"hello\"' -> '[hello]'"
    result = format_sql(sql, "tsql")
    assert result.text == 'SELECT "hello"\nFROM t'
    assert not result.declines


def test_an_identifiers_case_is_not_changed():
    assert change("select Foo from t", "SELECT FOO FROM t") == "token changed: 'Foo' -> 'FOO'"


def test_a_name_that_is_also_a_keyword_is_not_recased():
    assert change("select end from t", "SELECT END FROM t") == "token changed: 'end' -> 'END'"


def test_a_literal_is_not_changed():
    assert change("select 'a' from t", "select 'b' from t") == "token changed: \"'a'\" -> \"'b'\""
    assert change("select 'a' from t", "select 'A' from t") == "token changed: \"'a'\" -> \"'A'\""


def test_a_dropped_token():
    assert change("select a, b from t", "select a from t") == "token changed: ',' -> 'from'"


def test_a_token_dropped_at_the_end():
    assert change("select a from t where b = 1", "select a from t where b =") \
        == "token dropped: '1'"


def test_an_added_token():
    assert change("select a from t", "select a from t limit 1") == "token added: 'limit'"


def test_an_as_the_author_did_not_write_before_a_select_list_alias_declines():
    assert change("select a x, b y from t", "select a AS x, b AS y from t") \
        == "token changed: 'x' -> 'AS'"


def test_a_bare_select_list_alias_stays_bare():
    result = format_sql("select a x from t;", "postgres")
    assert result.text == "SELECT a x\nFROM t;"
    assert not result.declines


def test_an_as_anywhere_else_still_declines():
    assert change("select a from t where b = 1", "select a from t where AS b = 1") is not None
    assert change("select a x from t", "select a x AS from t") is not None
    assert change("select a from t x", "select a from t AS x") is not None     # bare keeps bare


def test_an_as_removed_from_a_column_alias_is_not_allowed():
    assert change("select a as x from t", "select a x from t") is not None


def test_a_table_alias_as_is_not_removed_when_the_style_asks_for_it():
    assert change("select a from t AS x", "select a from t x",
                  style=with_style(table_alias_style="as")) is not None


def test_decimal_is_not_numeric_unless_the_setting_says_so():
    before, after = "create table t (a numeric)", "create table t (a DECIMAL)"
    assert change(before, after) == "token changed: 'numeric' -> 'DECIMAL'"


def test_neq_follows_the_setting_only():
    assert change("select 1 where a <> b", "select 1 where a != b",
                  style=with_style(neq_style="<>")) == "token changed: '<>' -> '!='"


def test_neq_preserve_allows_no_respelling_either_way():
    style = with_style(neq_style="preserve")
    assert change("select 1 where a <> b", "select 1 where a != b", style=style) \
        == "token changed: '<>' -> '!='"
    assert change("select 1 where a != b", "select 1 where a <> b", style=style) \
        == "token changed: '!=' -> '<>'"
    assert change("select 1 where a <> b", "select 1 where a <> b", style=style) is None


def test_a_not_that_moves_further_than_its_operator_is_not_allowed():
    before = "select a from t where not b is null and c"
    assert change(before, "select a from t where b is not null") is not None


def test_a_reserved_word_as_a_bare_alias_declines_once():
    sql = "select @rc = 0\ncheckpoint\n"
    result = attempt_statement(sql, "tsql", HOUSE, 1)
    assert result.text == sql
    assert len(result.declines) == 1


# ---- a template mask is compared as the mask it is -------------------------

def test_a_template_mask_is_never_recased():
    found = change("select _sqla_tpl_0_xxxx from t", "SELECT _SQLA_TPL_0_XXXX FROM t")
    assert found == "token changed: '_sqla_tpl_0_xxxx' -> '_SQLA_TPL_0_XXXX'"
    result = format_sql("select {{ some_column }} from {{ ref('orders') }}\n", "postgres")
    assert not result.declines
    assert "{{ some_column }}" in result.text


# ---- inside a `$$` body ----------------------------------------------------

BODY = ("create function f() returns int language plpgsql as $$ begin "
        "perform Foo(1); return 1; end; $$;")


def test_a_user_call_in_a_body_is_not_recased():
    after = BODY.replace("Foo(1)", "FOO(1)")
    assert change(BODY, after) == "token changed: 'Foo' -> 'FOO'"


def test_a_body_keyword_may_be_recased():
    assert change(BODY, BODY.replace(" begin ", " BEGIN ").replace("; return", "; RETURN")) is None


def test_a_body_statements_tokens_are_checked():
    before = ("create function f() returns int language plpgsql as $$ begin "
              "insert into r select a, count(*) from t group by a; return 1; end; $$;")
    assert change(before, before.replace("a, count", "a, a, count")) is not None
    assert change(before, before.replace("from t", "from u")) == "token changed: 't' -> 'u'"


def test_a_formatted_body_statement_is_checked(monkeypatch):
    """The guard runs over the statements laid out inside a body: a renderer
    that changed one would be declined."""
    sql = ("create function f() returns int language plpgsql as $$ begin "
           "insert into r select Foo(a) from t; return 1; end; $$;")
    assert format_sql(sql, "postgres").outcomes == ("formatted", "formatted", "cased")
    from sqlalign import plpgsql
    real = plpgsql._attempt
    monkeypatch.setattr(
        plpgsql, "_attempt",
        lambda *args: (lambda r: r._replace(text=r.text.replace("Foo(", "FOO(")))(real(*args)))
    result = format_sql(sql, "postgres")
    assert result.text == sql
    assert result.declines[0].reason == "token changed: 'Foo' -> 'FOO'"


def test_the_tag_of_a_body_is_compared_as_written():
    before = "create function f() returns int language sql as $Body$ select 1 $Body$;"
    assert change(before, before.replace("$Body$", "$body$")) is not None


# ---- the field cases the guard exists for ----------------------------------

def test_every_statement_of_a_formatted_file_is_checked(monkeypatch):
    from sqlalign import plpgsql
    real = plpgsql._attempt
    monkeypatch.setattr(
        plpgsql, "_attempt",
        lambda *args: (lambda r: r._replace(text=r.text.replace("Foo(", "FOO(")))(real(*args)))
    function = ("create function f() returns int language plpgsql as $$ begin "
                "insert into r select Foo(a) from t; return 1; end; $$;")
    result = format_sql(f"{function}\nselect b from t;\n", "postgres")
    assert result.text == f"{function}\nSELECT b\nFROM t;\n"
    assert [d.reason for d in result.declines] == ["token changed: 'Foo' -> 'FOO'"]


def test_the_style_may_be_lower_case_and_the_guard_follows_it():
    result = format_sql("SELECT Count(*) FROM T WHERE A <> 1;", "postgres",
                        Style(keyword_case="lower"))
    assert not result.declines


def test_casing_inside_a_body_follows_the_authors_own_calls():
    """Lower case, `perform CUBE(1)` calls the author's own function and
    `group by cube (a)` is grammar: the call keeps its spelling and the grammar
    is lowered, in the same body."""
    sql = ("create function f() returns int language plpgsql as $$ begin perform CUBE(1); "
           "insert into r select a, count(*) from t group by cube (a); return 1; end; $$;")
    result = format_sql(sql, "postgres", Style(keyword_case="lower"))
    assert not result.declines, [d.reason for d in result.declines]
    assert "perform CUBE(1);" in result.text
    assert "group by cube (a);" in result.text


def test_a_bare_select_list_alias_in_a_dollar_body_is_laid_out():
    sql = ("create function f() returns int language plpgsql as $$ begin "
           "insert into r select a x from t; return 1; end; $$;")
    result = format_sql(sql, "postgres")
    assert not result.declines
    assert "SELECT a x" in result.text


def test_a_bare_select_list_alias_in_a_tsql_block_is_laid_out():
    sql = "create procedure p as begin select a x from t; end\n"
    result = format_sql(sql, "tsql")
    assert not result.declines
    assert "SELECT a x" in result.text


def test_an_as_elsewhere_in_a_dollar_body_still_declines():
    before = ("create function f() returns int language plpgsql as $$ begin "
              "insert into r select a from t x; return 1; end; $$;")
    assert change(before, before.replace("t x", "t AS x")) is not None


# ---- the allowances are as narrow as their names ----------------------------

def test_a_terminator_is_added_only_where_there_was_none():
    assert change("select a from t;", "select a from t;;") == "token added: ';'"
    assert change("select a from t", "select a from t;") is None


def test_a_terminator_is_not_added_inside_a_function_header():
    before = "create function f() returns int as $$ select 1 $$ language sql;"
    assert change(before, before.replace("returns int", "returns int;")) is not None
    assert change(before, "create function f() returns int language sql as $$ select 1 $$;;") \
        is not None


def test_an_as_is_not_doubled():
    assert change("select a as x from t", "select a as as x from t") is not None
    assert change("select a from t as x", "select a from t as as x",
                  style=with_style(table_alias_style="as")) is not None


def test_an_as_in_a_body_is_not_added_before_a_select_list_alias():
    head = "create function f() returns int language plpgsql as $$ begin "
    tail = " return 1; end; $$;"
    assert change(head + "insert into r select a x from t;" + tail,
                  head + "insert into r select a AS x from t;" + tail) is not None
    assert change(head + "insert into r select a from t where b = x;" + tail,
                  head + "insert into r select a from t where b = AS x;" + tail) is not None
    assert change(head + "insert into r select cast(b as foo) from t;" + tail,
                  head + "insert into r select cast(b foo) from t;" + tail) is not None


def test_a_not_is_moved_across_one_operand_only():
    assert change("select 1 where not a = b in (1)", "select 1 where a = b not in (1)") is not None
    assert change("select 1 where not a in (1)", "select 1 where a not in (1)") is None


@pytest.mark.parametrize(("before", "after", "dialect"), [
    ("select cast(a as MyType) from t", "SELECT CAST(a AS MYTYPE) FROM t", "tsql"),
    ("create table t (a MyType)", "CREATE TABLE t (a MYTYPE)", "tsql"),
    ("select sum(a) over W from t window W as (partition by b)",
     "SELECT SUM(a) OVER w FROM t WINDOW W AS (PARTITION BY b)", "postgres"),
    ("select a collate Latin1_General_CS_AS from t",
     "SELECT a COLLATE LATIN1_GENERAL_CS_AS FROM t", "tsql"),
    ("select v:MyKey from t", "SELECT v:MYKEY FROM t", "snowflake"),
])
def test_a_name_that_the_parse_does_not_mark_is_not_recased(before, after, dialect):
    assert change(before, after, dialect) is not None


def test_a_user_call_named_like_a_built_in_in_a_body_is_not_recased():
    sql = ("create function f() returns int language plpgsql as $$ begin perform Cube(1); "
           "return 1; end; $$;")
    assert change(sql, sql.replace("Cube(1)", "CUBE(1)")) == "token changed: 'Cube' -> 'CUBE'"


def test_a_dollar_string_that_is_not_a_routine_body_is_compared_as_a_literal():
    assert change("select $$a  b$$", "select $$a b$$", "postgres") is not None
    assert change("select $$a  b$$", "select $$a  b$$", "postgres") is None


# ---- a derived VALUES list keeps its alias as written --------------------

def test_a_bare_values_alias_stays_bare_and_formats():
    result = format_sql("select * from (values (1, 2)) v (a, b);", "postgres")
    assert result.text == "SELECT *\nFROM (VALUES (1, 2)) v(a, b);"
    assert not result.declines
