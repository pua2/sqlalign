"""A function the author wrote keeps its spelling; only the dialect's built-ins are cased.

On a case-sensitive or binary collation `FN_SPLIT` is not `fn_Split`, so
respelling a user-defined function can break the statement. A name is upper-cased
only when it is a built-in of the dialect in use (sqlglot's function tables);
never when schema-qualified, never when sqlglot does not know it.

Three places decided a call's case, and each is covered through both of the
formatter's render paths (laid out, and cased from the source when the layout
would respell something):

* the generator, for the laid-out statement (`casing.anonymous_sql`);
* `sourcecase.recase`, the cased-from-source fallback;
* `keywordcase.apply`, which lowers every word the parse tree does not name
  under `keyword_case = "lower"`.
"""
import re

import pytest
import sqlglot

from sqlalign import builtins
from sqlalign.casing import is_builtin_function, parse_dialect
from sqlalign.formatter import ast_equal, format_sql
from sqlalign.sourcecase import recase
from sqlalign.style import Style

DIALECTS = ["tsql", "postgres", "redshift", "snowflake", "databricks"]


def _fmt(sql, dialect, **style):
    result = format_sql(sql, dialect=dialect, style=Style(**style))
    assert result.outcomes[0] in ("formatted", "unchanged") and not result.warnings, result.warnings
    return result.text


def _stable(sql, dialect, **style):
    first = _fmt(sql, dialect, **style)
    assert _fmt(first, dialect, **style) == first
    return first


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("name", ["my_Func", "MY_FUNC", "my_func", "MyFunc"])
def test_unqualified_user_function_keeps_its_case(dialect, name):
    out = _stable(f"select {name}(o.id) as x from t o where {name}(o.id) > 1 order by {name}(o.id)",
                  dialect)
    assert out.count(f"{name}(o.id)") == 3


@pytest.mark.parametrize("dialect", DIALECTS)
def test_table_valued_function_in_from_keeps_its_case(dialect):
    out = _stable("select s.item from fn_Split(1, ',') s", dialect)
    assert "FROM fn_Split(1, ',') s" in out


@pytest.mark.parametrize("dialect", DIALECTS)
def test_built_ins_are_still_upper_case(dialect):
    out = _stable("select count(*), coalesce(a, b), sum(c), max(d) from t", dialect)
    for call in ("COUNT(*)", "COALESCE(a, b)", "SUM(c)", "MAX(d)"):
        assert call in out
    assert "count(" not in out


@pytest.mark.parametrize("dialect", DIALECTS)
def test_a_user_function_beside_a_built_in(dialect):
    out = _stable("select upper(a), my_Func(a) from t", dialect)
    assert "UPPER(a)" in out and "my_Func(a)" in out


@pytest.mark.parametrize("dialect", DIALECTS)
def test_lowercase_style_lowers_built_ins_but_not_user_functions(dialect):
    out = _stable("select COUNT(*), My_Func(a), dbo.Other_Fn(b) from t", dialect,
                  keyword_case="lower")
    assert "count(*)" in out and "My_Func(a)" in out and "dbo.Other_Fn(b)" in out


def test_tsql_alias_equals_select_keeps_a_qualified_name():
    out = format_sql("select Total = dbo.udf_GetTotal(o.Id), o.Id from Orders o\n",
                     dialect="tsql").text
    assert out == "SELECT Total = dbo.udf_GetTotal(o.Id)\n     , o.Id\nFROM Orders o\n"


def test_tsql_alias_equals_select_keeps_an_unqualified_name():
    out = format_sql("select Total = my_Func(o.Id), count(*) from Orders o\n",
                     dialect="tsql").text
    assert out == "SELECT Total = my_Func(o.Id)\n     , COUNT(*)\nFROM Orders o\n"


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
def test_cased_from_source_keeps_user_functions(dialect, keyword_case):
    sql = "select my_Func(a), sch.Other_Fn(b), count(*) from t"
    cased = recase(sql, sqlglot.parse_one(sql, dialect=dialect), dialect, keyword_case)
    fold = str.upper if keyword_case == "upper" else str.lower
    select, count, from_ = fold("select"), fold("count"), fold("from")
    assert cased == f"{select} my_Func(a), sch.Other_Fn(b), {count}(*) {from_} t"


def test_tsql_procedure_body_keeps_user_functions():
    sql = ("create procedure dbo.p as\nbegin\n"
           "select a from fn_Split(@l, ',') s where Mine(a) = 1 and count(a) > 0;\n"
           "set @x = dbo.udf_G(1) + My_f(2);\nend\n")
    out = _stable(sql, "tsql")
    for kept in ("fn_Split(@l, ',')", "Mine(a)", "dbo.udf_G(1)", "My_f(2)"):
        assert kept in out
    assert "count(a)" not in out.replace("COUNT(a)", "")


def test_postgres_function_body_keeps_user_functions():
    sql = ("create function f() returns int language plpgsql as $$\nbegin\n"
           "select My_F(a), sch.Q_f(b) into x from t where Other_Fn(a) > 1;\nend\n$$;\n")
    out = _stable(sql, "postgres")
    for kept in ("My_F(a)", "sch.Q_f(b)", "Other_Fn(a)"):
        assert kept in out


# Where a call's spelling is also a keyword or built-in elsewhere in the
# statement, only the call itself keeps its case.
def test_a_qualified_call_does_not_shield_a_keyword_of_the_same_spelling():
    sql = "select dbo.LEFT(a, 1) as q, b from t LEFT JOIN u on t.id = u.id;"
    out = format_sql(sql, dialect="tsql", style=Style(keyword_case="lower")).text
    assert "dbo.LEFT(a, 1)" in out and "left join" in out and "LEFT JOIN" not in out


def test_a_qualified_call_does_not_shield_a_built_in_of_the_same_spelling():
    sql = "select Total = dbo.Count(o.x), count(*) as n from Orders o;"
    out = format_sql(sql, dialect="tsql").text
    assert "dbo.Count(o.x)" in out and "COUNT(*)" in out


def test_a_qualified_call_does_not_shield_a_join_in_the_cased_from_source_path():
    sql = "select Total = dbo.Left(o.x, 1), b from Orders o left join u on o.id = u.id;"
    out = format_sql(sql, dialect="tsql").text
    assert "dbo.Left(o.x, 1)" in out and "LEFT JOIN" in out


def test_a_user_function_sharing_a_builtin_spelling_is_protected_only_as_a_call():
    cased = _recased("select Split(a, ','), upper(b) from t left join u on 1 = 1",
                     "tsql", "upper")
    assert cased == "SELECT Split(a, ','), UPPER(b) FROM t LEFT JOIN u ON 1 = 1"


def _recased(sql, dialect, keyword_case):
    return recase(sql, sqlglot.parse_one(sql, dialect=parse_dialect(dialect)), dialect,
                  keyword_case)


# T-SQL treats a name as built-in only if Microsoft documents it.
@pytest.mark.parametrize(("name", "args"), [
    ("Split", "a, ','"), ("Explode", "a"), ("fn_Split", "a"),
    ("Date_Trunc", "'day', a"), ("Nvl", "a, b")])
def test_tsql_names_outside_the_microsoft_list_are_user_functions(name, args):
    assert not is_builtin_function(name, "tsql")
    assert f"{name}({args})" in _stable(f"select {name}({args}) from t", "tsql")


def test_tsql_split_is_kept_in_from():
    out = _stable("select s.value from Split(@s, ',') s", "tsql")
    assert "FROM Split(@s, ',') s" in out


@pytest.mark.parametrize(("name", "args"), [
    ("error_message", ""), ("scope_identity", ""), ("patindex", "'%a%', a"),
    ("quotename", "a"), ("string_split", "a, ','"), ("isnull", "a, b"), ("newid", "")])
def test_tsql_documented_built_ins_are_upper_case(name, args):
    assert is_builtin_function(name, "tsql")
    assert f"{name.upper()}({args})" in _stable(f"select {name}({args}) from t", "tsql")


# Built-ins sqlglot lacks, or lacks in one of the versions sqlalign supports,
# come out the same whichever sqlglot is installed. A valid call shape for each:
# sqlglot's own node for some of them wants a given number of arguments. btrim
# is printed by the cased-only path on 30.38 (main does the same), so the name
# is checked whatever the outcome.
SUPPLEMENT_SAMPLE = {
    "postgres": ["jsonb_build_object(a)", "to_jsonb(a)", "nextval(a)", "btrim(a, 'x')",
                 "cardinality(a)", "make_date(1, 2, 3)", "jsonb_array_elements(a)"],
    "redshift": ["btrim(a, 'x')", "listagg(a, ',')", "json_parse(a)", "json_array_length(a)",
                 "json_extract_array_element_text(a, 1)", "is_valid_json(a)",
                 "is_valid_json_array(a)"],
    "snowflake": ["try_to_number(a)", "parse_json(a)", "as_char(a)", "as_varchar(a)",
                  "as_decimal(a)", "as_number(a)", "as_double(a)", "as_real(a)",
                  "as_timestamp_ltz(a)", "as_timestamp_ntz(a)", "as_timestamp_tz(a)",
                  "is_char(a)", "is_varchar(a)", "is_date(a)", "is_date_value(a)",
                  "is_double(a)", "is_real(a)", "is_timestamp_ltz(a)",
                  "is_timestamp_ntz(a)", "is_timestamp_tz(a)"],
    "databricks": ["from_json(a, 'x')", "stack(2, a, b)", "btrim(a, 'x')",
                   "make_date(1, 2, 3)", "cardinality(a)", "every(a)"],
}


@pytest.mark.parametrize(("dialect", "call"), [
    (d, c) for d, calls in SUPPLEMENT_SAMPLE.items() for c in calls])
def test_vendor_built_ins_are_upper_case(dialect, call):
    name = call.partition("(")[0]
    assert is_builtin_function(name, dialect)
    text = format_sql(f"select {call} from t", dialect=dialect).text
    assert f"{name.upper()}(" in text
    assert name + "(" not in text
    assert format_sql(text, dialect=dialect).text == text


# The lists are scraped from vendor pages, which print keywords and operators
# beside functions; none of those belongs in them.
_NOT_FUNCTIONS = frozenset({
    "and", "or", "not", "in", "between", "like", "ilike", "exists", "any", "some", "all",
    "case", "when", "then", "else", "end", "next", "prev", "window", "cube", "rollup",
    "select", "from", "where", "switch", "sprintf", "div"})


@pytest.mark.parametrize("dialect", sorted(builtins.SUPPLEMENT))
def test_the_vendor_lists_hold_only_function_names(dialect):
    names = builtins.SUPPLEMENT[dialect]
    assert names
    assert not [n for n in names if not re.fullmatch(r"[a-z_][a-z0-9_]*", n)]
    assert not names & _NOT_FUNCTIONS


def test_the_tsql_list_holds_only_function_names():
    assert not [n for n in builtins.TSQL if not re.fullmatch(r"[A-Z_][A-Z0-9_]*", n)]
    assert not {n.lower() for n in builtins.TSQL} & _NOT_FUNCTIONS


# These formatted before the T-SQL list was strict; a name sqlglot renames must
# not make the statement decline.
@pytest.mark.parametrize("sql", [
    "select approx_count_distinct(a) as x from t;",
    "select get_bit(a, b) as x from t;",
])
def test_tsql_calls_that_formatted_still_format(sql):
    result = format_sql(sql, dialect="tsql")
    assert result.outcomes and not result.declines, result.warnings
    assert not result.warnings


def test_an_odbc_escape_call_is_cased_and_named_as_an_abandoned_layout():
    result = format_sql("select {fn CURRENT_TIMESTAMP()} as t1, {fn ucase(a)} as u from t;",
                        dialect="tsql")
    assert result.text == "SELECT {FN CURRENT_TIMESTAMP()} AS t1, {FN ucase(a)} AS u FROM t;"
    assert [d.reason for d in result.declines] == [
        "layout abandoned: a {fn} escape would be respelt"]


def test_a_user_call_does_not_shield_a_keyword_that_is_not_a_call():
    sql = "create table t (a int default KEY(1), b int, primary key (a));"
    for dialect in ("postgres", "tsql"):
        out = format_sql(sql, dialect=dialect, style=Style(keyword_case="lower")).text
        assert "default KEY(1)" in out and "primary key (a)" in out


# The comparison that gates every statement must see a respelt user function.
def test_ast_equal_rejects_a_changed_case_in_a_user_function_name():
    assert not ast_equal("select my_Func(a) from t", "select MY_FUNC(a) from t", "tsql")
    assert not ast_equal("select dbo.My_Func(a) from t", "select dbo.MY_FUNC(a) from t",
                         "postgres")
    assert not ast_equal("select Split(a, b) from t", "select SPLIT(a, b) from t", "tsql")


def test_ast_equal_still_accepts_the_case_of_a_built_in():
    assert ast_equal("select jsonb_array_elements(a) from t",
                     "select JSONB_ARRAY_ELEMENTS(a) from t", "postgres")
    assert ast_equal("select string_split(a) from t", "select STRING_SPLIT(a) from t", "tsql")
