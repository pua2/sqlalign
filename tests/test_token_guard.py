"""The token guard (#246): the output's tokens are the input's tokens.

The semantic check compares trees, so anything sqlglot reads the same way on both
sides slips through it. These tests feed the guard the output a faulty renderer
would produce and check it names the first token that changed. The one difference it
allows is letter case (`keyword_case`); every word and punctuation mark is compared as
written, so no rewrite sqlalign once made on a setting's request (`!=` for `<>`, `AS` before a table
alias, `NUMERIC` for `DECIMAL`, a `;` the author did not write, a reordered `$$`
header) passes it.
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
    # keyword_case, for a literal's prefix letter (a national string's `N` is not one: #393)
    ("select e'x' from t", "SELECT E'x' FROM t", "postgres", HOUSE),
    # whitespace inside a multi-word keyword
    ("select a from t group  by a order\nby a", "select a from t group by a order by a",
     "postgres", HOUSE),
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


# ---- the rewrites that were allowances before 1.8 are changes now ----------

@pytest.mark.parametrize(("before", "after", "dialect", "message"), [
    ("select a from t where b <> 1", "select a from t where b != 1", "postgres",
     "token changed: '<>' -> '!='"),
    ("select a from t where b != 1", "select a from t where b <> 1", "postgres",
     "token changed: '!=' -> '<>'"),
    ("create table t (a numeric(3, 1))", "create table t (a DECIMAL(3, 1))", "postgres",
     "token changed: 'numeric' -> 'DECIMAL'"),
    ("create table t (a decimal)", "create table t (a NUMERIC)", "postgres",
     "token changed: 'decimal' -> 'NUMERIC'"),
    ("select a from t as x", "select a from t x", "postgres", "token changed: 'as' -> 'x'"),
    ("select a from t x", "select a from t as x", "postgres", "token changed: 'x' -> 'as'"),
    ("select a from t x join u as y on 1 = 1", "select a from t as x join u as y on 1 = 1",
     "postgres", "token changed: 'x' -> 'as'"),
    ("select a from t", "select a from t;", "postgres", "token added: ';'"),
    ("create function f() returns int as $$ select 1 $$ language sql;",
     "create function f() returns int language sql as $$ select 1 $$;", "postgres",
     "token changed: 'as' -> 'language'"),
    ("create function f() returns int as $$ select 1 $$ language sql",
     "create function f() returns int as $$ select 1 $$ language sql;", "postgres",
     "token added: ';'"),
])
def test_a_rewrite_that_was_once_allowed_is_a_change(before, after, dialect, message):
    assert change(before, after, dialect) == message


def test_the_allowances_are_letter_case_only():
    assert set(tokenguard.PAIR_ALLOWANCES) == {
        "keyword_case", "keyword_case (literal prefix)", "identifier_case", "literal_case",
        "extra_keywords and extra_functions"}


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
    # sqlglot cannot read `select CUBE(1)`, so the statement is kept as written; `CUBE(` is
    # a call, a name and not a keyword, and `perform` is already lower: nothing to say.
    assert not result.declines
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

def test_a_terminator_is_never_added():
    assert change("select a from t;", "select a from t;;") == "token added: ';'"
    assert change("select a from t", "select a from t;") == "token added: ';'"
    assert change("select a from t;", "select a from t;") is None


@pytest.mark.parametrize("before", [
    "select a from t\n--where b = 1;\n",
    "select a from t -- note;\n",
    "select a from t /* note; */",
])
def test_a_semicolon_in_a_trailing_comment_is_not_a_terminator_the_layout_gave(before):
    after = "select a from t;" + before[len("select a from t"):]
    assert change(before, after) == "token added: ';'"
    assert change(before, before) is None


def test_a_terminator_is_not_added_inside_a_function_header():
    before = "create function f() returns int as $$ select 1 $$ language sql;"
    assert change(before, before.replace("returns int", "returns int;")) is not None
    assert change(before, "create function f() returns int language sql as $$ select 1 $$;;") \
        is not None


def test_an_as_is_not_doubled():
    assert change("select a as x from t", "select a as as x from t") is not None
    assert change("select a from t as x", "select a from t as as x") is not None


def test_an_as_in_a_body_is_not_added_before_a_select_list_alias():
    head = "create function f() returns int language plpgsql as $$ begin "
    tail = " return 1; end; $$;"
    assert change(head + "insert into r select a x from t;" + tail,
                  head + "insert into r select a AS x from t;" + tail) is not None
    assert change(head + "insert into r select a from t where b = x;" + tail,
                  head + "insert into r select a from t where b = AS x;" + tail) is not None
    assert change(head + "insert into r select cast(b as foo) from t;" + tail,
                  head + "insert into r select cast(b foo) from t;" + tail) is not None


def test_a_moved_not_is_a_change():
    """No allowance remains for a NOT moved onto its operator: the layout prints
    the form that was written, and a statement whose NOT moved is declined."""
    assert change("select 1 where not a = b in (1)", "select 1 where a = b not in (1)") is not None
    assert change("select 1 where not a in (1)", "select 1 where a not in (1)") is not None
    assert change("select 1 where not a is null", "select 1 where a is not null") is not None
    assert change("select 1 where not a like 'x'", "select 1 where a not like 'x'") is not None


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


# ---- a stage path is a name -------------------------------------------------

@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
@pytest.mark.parametrize("identifier_case", ["preserve", "upper"])
@pytest.mark.parametrize(("before", "after"), [
    ("select a from @My_Stage/Path t", "select a from @My_Stage/path t"),
    ("select a from @My_Stage/Path t", "select a from @My_Stage/PATH t"),
    ("select a from @my_stage/path t", "select a from @my_stage/Path t"),
    ("select a from @My_Stage/Select t", "select a from @My_Stage/select t"),
    ("select a from @My_Stage/select t", "select a from @My_Stage/SELECT t"),
    ("select $1 from @My_Stage/Path/Sub t", "select $1 from @My_Stage/path/Sub t"),
    ("select $1 from @My_Stage/Path/Sub t", "select $1 from @My_Stage/Path/SUB t"),
    ("select a from @My_Stage/Path t", "select a from @MY_STAGE/Path t"),
    ("copy into t from @My_Stage/Path", "copy into t from @My_Stage/path"),
])
def test_the_guard_alone_refuses_a_case_change_inside_a_stage_path(
        before, after, keyword_case, identifier_case):
    style = with_style(keyword_case=keyword_case, identifier_case=identifier_case)
    assert change(before, after, "snowflake", style) is not None


@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
def test_a_keyword_beside_a_stage_path_is_still_cased(keyword_case):
    before = "select a from @My_Stage/Path t where a = 1"
    after = before.replace("select", "SELECT").replace("from", "FROM").replace("where", "WHERE")
    style = with_style(keyword_case="upper")
    assert change(before, after, "snowflake", style) is None
