"""`function_case` and `type_case` (#332): the case of built-in function names and built-in
type names, apart from the keywords around them.

Values: `keyword` (the default: follow `keyword_case`, which is what every earlier release
did), `upper`, `lower` and `preserve` (the spelling the author wrote). The setting reaches
only what the dialect ships: a function the author defined, a quoted name, a schema-
qualified name and a user type are names, and keep their case under every value.

One place sets the case of those two kinds of word (`tokenguard.retarget`) and the token
guard holds every statement to it, so the laid-out statements, the ones cased from their
source, a `$$` body and a T-SQL routine cannot disagree: each path has a test below.
"""
import itertools
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest
import sqlglot
from conftest import DIALECTS, SAMPLES, load_pair

from sqlalign import cli, configfile, spelling, sqlcache, tokenguard
from sqlalign.casing import parse_dialect
from sqlalign.formatter import format_sql
from sqlalign.sqlfluffconfig import sqlfluff_config
from sqlalign.style import NAME_CASES, Style, capitalized

CASES = ("upper", "lower")
CORPUS = Path(__file__).parent / "corpus"


def spelled(text: str, name: str) -> str:
    """How `text` writes `name`, found without regard to case: the first whole word."""
    found = re.search(rf"(?<![\w.]){re.escape(name)}(?![\w])", text, re.IGNORECASE)
    assert found, f"{name} not in {text!r}"
    return found.group()


def expected(word: str, kind_case: str, keyword_case: str) -> str:
    """The word as a style with `kind_case` and `keyword_case` writes it."""
    return {"upper": word.upper(), "lower": word.lower(), "preserve": word,
            "capitalize": capitalized(word),
            "keyword": word.upper() if keyword_case == "upper" else word.lower()}[kind_case]


# ---- the settings -----------------------------------------------------------------------

def test_the_defaults_follow_keyword_case():
    assert Style().function_case == Style().type_case == "keyword"


@pytest.mark.parametrize("knob", ["function_case", "type_case"])
@pytest.mark.parametrize("value", ["Upper", "UPPER", "none", "", None, True])
def test_a_bad_value_is_refused(knob, value):
    with pytest.raises(ValueError, match=knob):
        Style(**{knob: value})


@pytest.mark.parametrize("knob", ["function_case", "type_case"])
@pytest.mark.parametrize("value", NAME_CASES)
def test_a_config_file_sets_it(tmp_path, knob, value):
    path = tmp_path / ".sqlalign.toml"
    path.write_text(f'{knob} = "{value}"\n')
    settings, _ = configfile.load_settings(path)
    assert getattr(configfile.build_style(settings), knob) == value


@pytest.mark.parametrize("knob", ["function_case", "type_case"])
def test_a_flag_wins_over_the_config_file(tmp_path, knob):
    flag = "--" + knob.replace("_", "-")
    (tmp_path / ".sqlalign.toml").write_text(f'{knob} = "upper"\n')
    (tmp_path / "q.sql").write_text("select sum(a)::int from t;\n")
    shown = subprocess.run([sys.executable, "-m", "sqlalign", "--show-config", flag, "preserve",
                            "q.sql"], capture_output=True, text=True, cwd=tmp_path)
    assert f'{knob} = "preserve"' in shown.stdout, shown.stderr


@pytest.mark.parametrize("knob", ["function_case", "type_case"])
def test_show_config_and_the_starter_name_it(knob):
    style = Style(**{knob: "lower"})
    assert f'{knob} = "lower"' in configfile.describe(style)
    assert f'# {knob} = "lower"' in configfile.starter(style)


def test_a_flag_outside_the_values_is_an_argparse_error(capsys):
    with pytest.raises(SystemExit):
        cli.main(["--function-case", "Camel", "--stdout", "-"])
    assert "invalid choice" in capsys.readouterr().err


# ---- every keyword case x every value ---------------------------------------------------

QUERY = ("select Sum(a) as s, my_func(b) as f, app.Coalesce(c) as g, coalesce(a, b) as c, "
         "current_date as d, cast(a as Int) as i, a::varchar(10) as v, "
         "x::timestamp with time zone as z, e::My_Type as u from t;")
TABLE = ("create table t (a int, b Double Precision, c my_type, d timestamp with time zone "
         "not null, e Varchar(10), f numeric(10, 2));")
FUNCTIONS = ("Sum", "coalesce", "current_date", "cast")     # built-ins, spelled as written
TYPES = ("Int", "varchar", "Varchar")


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("function_case", NAME_CASES)
def test_function_case_sets_the_built_in_functions_only(keyword_case, function_case):
    out = format_sql(QUERY, "postgres", Style(keyword_case=keyword_case,
                                              function_case=function_case)).text
    for name in FUNCTIONS:
        assert spelled(out, name) == expected(name, function_case, keyword_case), (name, out)
    assert "my_func(b)" in out and "app.Coalesce(c)" in out        # the author's own
    assert spelled(out, "select") == expected("select", "keyword", keyword_case)
    assert spelled(out, "as") == expected("as", "keyword", keyword_case)
    assert "My_Type" in out or "MY_TYPE" in out.upper()           # a user type is not touched


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("function_case", NAME_CASES)
def test_function_case_leaves_the_user_names_as_written(keyword_case, function_case):
    out = format_sql(QUERY, "postgres", Style(keyword_case=keyword_case,
                                              function_case=function_case)).text
    assert "my_func(" in out
    assert "app.Coalesce(" in out
    assert "My_Type" in out


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("type_case", NAME_CASES)
def test_type_case_sets_the_built_in_types_only(keyword_case, type_case):
    out = format_sql(TABLE + "\n" + QUERY, "postgres",
                     Style(keyword_case=keyword_case, type_case=type_case)).text
    folded = expected("int", type_case, keyword_case)
    assert re.search(rf"\b{'Int|' if type_case == 'preserve' else ''}{folded}\b", out)
    for written in ("Double Precision", "timestamp with time zone", "Varchar(10)"):
        want = expected(written, type_case, keyword_case)
        assert want in out, (want, out)
    assert "my_type" in out                                       # a user type keeps its case
    assert "My_Type" in out
    assert spelled(out, "not") == expected("not", "keyword", keyword_case)
    assert spelled(out, "create") == expected("create", "keyword", keyword_case)


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize(("function_case", "type_case"),
                         list(itertools.product(NAME_CASES, NAME_CASES)))
def test_both_settings_together_are_idempotent(keyword_case, function_case, type_case):
    style = Style(keyword_case=keyword_case, function_case=function_case, type_case=type_case)
    first = format_sql(TABLE + "\n" + QUERY, "postgres", style)
    assert not first.warnings, first.warnings
    assert format_sql(first.text, "postgres", style).text == first.text


@pytest.mark.parametrize("keyword_case", CASES)
def test_the_default_value_is_the_old_behaviour(keyword_case):
    plain = format_sql(TABLE + "\n" + QUERY, "postgres", Style(keyword_case=keyword_case)).text
    both = format_sql(TABLE + "\n" + QUERY, "postgres",
                      Style(keyword_case=keyword_case, function_case="keyword",
                            type_case="keyword")).text
    assert plain == both


# ---- every path that writes a statement ---------------------------------------------------

def test_a_statement_cased_from_its_source_follows_them():
    """A quoted function name stops the layout (`layout abandoned`); the statement is
    cased from its text, and the two settings reach that path too."""
    sql = 'select Sum(a) as s, "upper"(z) as q, cast(b as Int) as i from t;'
    got = format_sql(sql, "postgres", Style(function_case="lower", type_case="preserve"))
    assert got.warnings and "abandoned" in got.warnings[0]
    assert "sum(a)" in got.text and "cast(b AS Int)" in got.text and '"upper"(z)' in got.text


PROC = """create or replace function f(a int, b varchar(10)) returns numeric language plpgsql as $$
declare n Int := 0; t timestamp with time zone; v my_type;
begin
  n := Coalesce(a, 0) + length(b);
  if Coalesce(n, 1) > 1 then
    perform Now();
    select Sum(x)::bigint into n from t where y = Cast(1 as Numeric);
  end if;
  return n;
end $$;
"""


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("function_case", NAME_CASES)
@pytest.mark.parametrize("type_case", NAME_CASES)
def test_a_dollar_body_follows_them(keyword_case, function_case, type_case):
    style = Style(keyword_case=keyword_case, function_case=function_case, type_case=type_case)
    got = format_sql(PROC, "postgres", style)
    assert not got.warnings, got.warnings
    out = got.text
    # the engine's statements, the declarations, and the conditions of the body
    for name in ("Coalesce", "Sum", "Cast", "Now"):
        assert re.search(rf"\b{expected(name, function_case, keyword_case)}\(", out), (name, out)
    for written in ("Int", "Numeric", "bigint", "timestamp with time zone"):
        assert expected(written, type_case, keyword_case) in out, (written, out)
    assert "my_type" in out.lower()
    assert format_sql(out, "postgres", style).text == out


TSQL = """create procedure dbo.p @a int, @b varchar(10) = null as
begin
  declare @n Int = 0;
  if IsNull(@n, 0) > 1
    select Count(*), Cast(@a as Decimal(10,2)) from t where x = GetDate();
  while @n < 3 set @n = @n + Len(@b);
end
"""


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("function_case", NAME_CASES)
@pytest.mark.parametrize("type_case", NAME_CASES)
def test_a_tsql_routine_follows_them(keyword_case, function_case, type_case):
    style = Style(keyword_case=keyword_case, function_case=function_case, type_case=type_case)
    got = format_sql(TSQL, "tsql", style)
    assert not got.warnings, got.warnings
    out = got.text
    for name in ("IsNull", "Count", "Cast", "GetDate", "Len"):
        assert re.search(rf"\b{expected(name, function_case, keyword_case)}\(", out), (name, out)
    for written in ("int", "varchar", "Int", "Decimal"):
        assert expected(written, type_case, keyword_case) in out, (written, out)
    assert format_sql(out, "tsql", style).text == out


@pytest.mark.parametrize("dialect", ["postgres", "redshift", "snowflake", "databricks", "tsql"])
@pytest.mark.parametrize("function_case", NAME_CASES)
def test_every_dialect_follows_function_case(dialect, function_case):
    got = format_sql("select Coalesce(a, 0), my_fn(a), Cast(a as Int) from t;", dialect,
                     Style(function_case=function_case))
    assert not got.warnings, got.warnings
    assert expected("Coalesce", function_case, "upper") + "(" in got.text
    assert expected("Cast", function_case, "upper") + "(" in got.text
    assert "my_fn(" in got.text
    assert "INT" in got.text            # type_case follows keyword_case, as ever


# ---- the guard holds each kind to its own case, by itself ------------------------------------

def change(before, after, dialect="postgres", **style):
    trees = sqlglot.parse(before, read=parse_dialect(dialect))
    return tokenguard.first_change(before, after, dialect, Style(**style), trees)


def stubbed(before, after, dialect="postgres", **style):
    """The guard alone: the tree comparison is never asked."""
    return change(before, after, dialect, **style)


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize(("function_case", "word"),
                         [("upper", "SUM"), ("lower", "sum"), ("preserve", "Sum")])
def test_a_function_name_may_take_only_the_configured_case(keyword_case, function_case, word):
    before = "select Sum(a) from t"
    style = {"keyword_case": keyword_case, "function_case": function_case}
    assert stubbed(before, f"select {word}(a) from t", **style) is None
    for other in {"SUM", "sum", "sUm"} - {word}:   # (`Sum` is no change at all)
        assert stubbed(before, f"select {other}(a) from t", **style), (other, style)


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize(("type_case", "word"),
                         [("upper", "BIGINT"), ("lower", "bigint"), ("preserve", "BigInt")])
def test_a_type_name_may_take_only_the_configured_case(keyword_case, type_case, word):
    before = "select cast(a as BigInt) from t"
    style = {"keyword_case": keyword_case, "type_case": type_case}
    keywords = "SELECT" if keyword_case == "upper" else "select"
    assert stubbed(before, f"{keywords} {'CAST' if keyword_case == 'upper' else 'cast'}"
                           f"(a {'AS' if keyword_case == 'upper' else 'as'} {word}) "
                           f"{'FROM' if keyword_case == 'upper' else 'from'} t", **style) is None
    for other in {"BIGINT", "bigint", "bIgInt"} - {word}:
        assert stubbed(before, before.replace("BigInt", other), **style), (other, style)


def test_the_keywords_around_a_function_still_take_keyword_case_alone():
    before = "select Sum(a) from t where b between 1 and 2"
    assert stubbed(before, "SELECT Sum(a) FROM t WHERE b BETWEEN 1 AND 2", keyword_case="upper",
                   function_case="preserve") is None
    assert stubbed(before, "SELECT SUM(a) FROM t WHERE b BETWEEN 1 AND 2", keyword_case="upper",
                   function_case="preserve") is not None


# Names spelled like a built-in function or a type: each is the author's, so no setting may
# respell it, and the guard refuses the respelling alone (`ast_equal` is never called).
USER_NAMES = [
    ("postgres", "select app.Sum(a) from t", "select app.SUM(a) from t"),
    ("postgres", "select app.Coalesce(a, b) from t", "select app.COALESCE(a, b) from t"),
    ("postgres", "select app.Coalesce(a, b) from t", "select app.coalesce(a, b) from t"),
    ("postgres", 'select "upper"(a) from t', 'select "UPPER"(a) from t'),
    ("postgres", "select My_Func(a) from t", "select MY_FUNC(a) from t"),
    ("postgres", "select My_Func(a) from t", "select my_func(a) from t"),
    ("postgres", "select t.Count from t", "select t.COUNT from t"),
    ("postgres", "select Count from t", "select COUNT from t"),
    ("postgres", "select a::My_Type from t", "select a::MY_TYPE from t"),
    ("postgres", "select a::My_Type from t", "select a::my_type from t"),
    ("postgres", "select a::app.Varchar from t", "select a::app.VARCHAR from t"),
    ("postgres", "select t.Int from t", "select t.INT from t"),
    ("postgres", 'select a::"Int" from t', 'select a::"INT" from t'),
    ("postgres", "create table t (Varchar int)", "create table t (VARCHAR int)"),
    ("postgres", "select Date, Text from t", "select DATE, TEXT from t"),
    ("tsql", "select dbo.Len(a) from t", "select dbo.LEN(a) from t"),
    ("tsql", "select Fn_Split(a) from t", "select FN_SPLIT(a) from t"),
    ("tsql", "select a from t where x = @Int", "select a from t where x = @INT"),
    ("snowflake", "select v:Int::int from t", "select v:INT::int from t"),
]


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("function_case", NAME_CASES)
@pytest.mark.parametrize("type_case", NAME_CASES)
@pytest.mark.parametrize(("dialect", "before", "after"), USER_NAMES)
def test_a_user_name_is_never_recased(dialect, before, after, keyword_case, function_case,
                                      type_case):
    assert stubbed(before, after, dialect, keyword_case=keyword_case,
                   function_case=function_case, type_case=type_case)


@pytest.mark.parametrize("function_case", NAME_CASES)
@pytest.mark.parametrize("type_case", NAME_CASES)
def test_a_user_name_survives_the_whole_formatter(function_case, type_case):
    sql = ("select app.Sum(a), app.Coalesce(a, b), My_Func(a), a::My_Type, t.Int, Count "
           "from t;")
    out = format_sql(sql, "postgres", Style(function_case=function_case,
                                            type_case=type_case)).text
    for name in ("app.Sum(", "app.Coalesce(", "My_Func(", "My_Type", "t.Int", "Count"):
        assert name in out, (name, out)


# ---- INTERVAL is a type word, as TIMESTAMP is --------------------------------------------------

INTERVALS = ("select Interval '1 day', Timestamp '2020-01-01', x::Interval, cast(y as Interval),"
             " Interval '1 day' + z from t")


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("type_case", NAME_CASES)
@pytest.mark.parametrize("dialect", ["postgres", "redshift", "snowflake", "databricks"])
def test_interval_follows_type_case_like_timestamp(dialect, keyword_case, type_case):
    style = Style(keyword_case=keyword_case, type_case=type_case)
    out = format_sql(INTERVALS, dialect, style).text
    for word in ("Interval", "Timestamp"):
        want = expected(word, type_case, keyword_case)
        assert out.count(want) == (4 if word == "Interval" else 1), (word, want, out)
    assert format_sql(out, dialect, style).text == out


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("type_case", NAME_CASES)
def test_interval_in_a_dollar_body_follows_type_case(keyword_case, type_case):
    sql = ("create function f() returns int language plpgsql as $$\ndeclare\n"
           "  i Interval := Interval '1 day';\nbegin\n  if now() > Interval '2 days' then\n"
           "    update t set a = Interval '3 days';\n  end if;\n  return 1;\nend;\n$$;")
    style = Style(keyword_case=keyword_case, type_case=type_case)
    out = format_sql(sql, "postgres", style).text
    assert out.count(expected("Interval", type_case, keyword_case)) == 4, out
    assert format_sql(out, "postgres", style).text == out


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize(("type_case", "word"),
                         [("upper", "INTERVAL"), ("lower", "interval"), ("preserve", "Interval")])
def test_an_interval_prefix_may_take_only_the_type_case(keyword_case, type_case, word):
    before = "select Interval '1 day' from t"
    style = {"keyword_case": keyword_case, "type_case": type_case}
    keywords = ("SELECT", "FROM") if keyword_case == "upper" else ("select", "from")
    assert stubbed(before, f"{keywords[0]} {word} '1 day' {keywords[1]} t", **style) is None
    for other in {"INTERVAL", "interval", "iNtErVaL"} - {word}:
        assert stubbed(before, f"{keywords[0]} {other} '1 day' {keywords[1]} t", **style), other


# ---- a T-SQL RETURN's expression is cased like any other expression ------------------------------

RETURNS = {
    "function": "create function dbo.f(@a int) returns int as begin "
                "return Abs(@a) + Len('x') + Cast(@a as Int) + dbo.Abs(1); end",
    "procedure": "create procedure dbo.p @a int as begin select Abs(@a); "
                 "return Abs(@a) + Len('x') + Cast(@a as Int) + dbo.Abs(1); end",
}


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("function_case", NAME_CASES)
@pytest.mark.parametrize("routine", RETURNS)
def test_a_tsql_return_expression_follows_function_case(routine, keyword_case, function_case):
    style = Style(keyword_case=keyword_case, function_case=function_case, type_case="preserve")
    out = format_sql(RETURNS[routine], "tsql", style).text
    last = out[out.lower().rindex("return"):]
    for name in ("Abs", "Len", "Cast"):
        assert expected(name, function_case, keyword_case) + "(" in last, (name, last)
    assert "dbo.Abs(1)" in last, last                      # a schema-qualified name is the author's
    assert "Int)" in last                                  # type_case = preserve
    assert format_sql(out, "tsql", style).text == out


# ---- the words inside a type's parentheses -----------------------------------------------------

@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("type_case", NAME_CASES)
@pytest.mark.parametrize("dialect", ["snowflake"])
def test_a_parameterised_type_cases_its_keywords_and_element_types(
        dialect, keyword_case, type_case):
    style = Style(keyword_case=keyword_case, type_case=type_case)
    sql = ("select cast(c as Vector(Int, 3)), d::Vector(Int, 3), cast(e as Array(Int)),"
           " cast(f as Map(Varchar, Int)) from t;")
    out = format_sql(sql, dialect, style).text
    assert out.startswith(expected("select", "keyword", keyword_case)), out
    assert out.count(expected("Vector", type_case, keyword_case)) == 2, out
    assert out.count(f"({expected('Int', type_case, keyword_case)}, 3)") == 2, out
    array = expected("Array", type_case, keyword_case)
    assert f"{array}({expected('Int', type_case, keyword_case)})" in out, out
    assert expected("Varchar", type_case, keyword_case) in out, out
    assert format_sql(out, dialect, style).text == out


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("type_case", NAME_CASES)
def test_the_modifier_of_a_name_type_is_kept_in_every_path(keyword_case, type_case):
    style = Style(keyword_case=keyword_case, type_case=type_case)
    plain = format_sql("create table t (g Geometry(Point, 4326), f Foo(Bar, 3), n Int); "
                       "select g::Geometry(Point, 4326) from t;", "postgres", style)
    in_body = format_sql(declare("Geometry(Point, 4326)"), "postgres", style)
    assert not plain.warnings and not in_body.warnings, (plain.warnings, in_body.warnings)
    assert plain.text.count("Geometry(Point, 4326)") == 2, plain.text
    assert "Foo(Bar, 3)" in plain.text, plain.text
    assert "v Geometry(Point, 4326);" in in_body.text, in_body.text
    for got in (plain, in_body):
        assert format_sql(got.text, "postgres", style).text == got.text


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("function_case", NAME_CASES)
@pytest.mark.parametrize("dialect", ["postgres", "snowflake", "databricks"])
def test_an_interval_unit_is_not_a_function_name(dialect, keyword_case, function_case):
    """`day` is also a function; as the unit of an interval it is cased as it is with
    `function_case` left alone, whichever value that has."""
    sql = "select Interval 1 day, Day(x) from t"
    out = format_sql(sql, dialect, Style(keyword_case=keyword_case, function_case=function_case))
    base = format_sql(sql, dialect, Style(keyword_case=keyword_case))
    assert out.text.split(",")[0] == base.text.split(",")[0], (out.text, base.text)
    if dialect != "postgres":                  # (PostgreSQL has no DAY function)
        assert expected("Day", function_case, keyword_case) + "(x)" in out.text, out.text


# ---- a national string's N is kept as written, by the guard alone ------------------------------

KEPT_IN_A_BLOCK = ("if 1 = 1 begin alter database x modify file (name = n'f'); "
                   "select n'a'; end;")


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize(("moved", "to"), [("n'f'", "N'f'"), ("n'a'", "N'a'")])
def test_the_guard_alone_refuses_a_national_prefix_that_changed_case(keyword_case, moved, to):
    """In a statement kept as written and in one laid out alike (#393)."""
    after = KEPT_IN_A_BLOCK.replace(moved, to)
    assert stubbed(KEPT_IN_A_BLOCK, after, "tsql", keyword_case=keyword_case)


@pytest.mark.parametrize("keyword_case", CASES)
def test_the_formatter_leaves_every_national_prefix_as_written(keyword_case):
    style = Style(keyword_case=keyword_case)
    out = format_sql(KEPT_IN_A_BLOCK, "tsql", style).text
    assert "name = n'f'" in out and "n'a'" in out, out
    assert format_sql(out, "tsql", style).text == out


# ---- an extension's type is a name, whichever way the parse reads it ---------------------------

EXTENSION_TYPES = ["Hstore", "citext", "Ltree", "Geography", "Geometry(Point, 4326)", "Vector(3)",
                   "Hstore[]"]


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("type_case", NAME_CASES)
@pytest.mark.parametrize("extension_type", EXTENSION_TYPES)
def test_an_extension_type_keeps_its_case_in_every_path(extension_type, keyword_case, type_case):
    style = Style(keyword_case=keyword_case, type_case=type_case)
    word = extension_type.split("(")[0].split("[")[0]
    laid_out = format_sql(f"create table t (a {extension_type}, b Int); "
                          f"select a::{extension_type} from t;", "postgres", style)
    in_body = format_sql(declare(extension_type), "postgres", style)
    for got in (laid_out, in_body):
        assert got.text.count(word) == (2 if got is laid_out else 1), got.text
        assert format_sql(got.text, "postgres", style).text == got.text
    # a built-in type beside it still follows type_case
    assert expected("Int", type_case, keyword_case) in laid_out.text, laid_out.text


# ---- a user type in a `$$` DECLARE is a name too ---------------------------------------------

USER_TYPES = ["My_Type", "public.Money_T", '"Quoted"', "citext", "My_Type[]", "public.Money_T[]"]


def declare(type_text):
    return ("create function f() returns int language plpgsql as $$\ndeclare\n"
            f"  v {type_text};\nbegin\n  return 1;\nend;\n$$;")


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("type_case", NAME_CASES)
@pytest.mark.parametrize("user_type", USER_TYPES)
def test_a_declared_user_type_is_refused_a_respelling_by_the_guard_alone(
        user_type, keyword_case, type_case):
    before = declare(user_type)
    for other in (user_type.upper(), user_type.lower()):
        if other != user_type:
            assert stubbed(before, before.replace(user_type, other), keyword_case=keyword_case,
                           type_case=type_case), (other, keyword_case, type_case)


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("type_case", NAME_CASES)
@pytest.mark.parametrize("user_type", USER_TYPES)
def test_a_declared_user_type_keeps_its_case_through_the_formatter(
        user_type, keyword_case, type_case):
    style = Style(keyword_case=keyword_case, type_case=type_case)
    got = format_sql(declare(user_type), "postgres", style)
    assert not got.warnings, got.warnings
    assert f"v {user_type};" in got.text, got.text
    assert format_sql(got.text, "postgres", style).text == got.text


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("type_case", NAME_CASES)
def test_a_built_in_declared_type_follows_type_case_beside_a_user_type(keyword_case, type_case):
    sql = ("create function f() returns int language plpgsql as $$\ndeclare\n"
           "  a Int[];\n  b My_Type;\n  c Numeric(10, 2);\nbegin\n  return 1;\nend;\n$$;")
    out = format_sql(sql, "postgres", Style(keyword_case=keyword_case, type_case=type_case)).text
    assert f"a {expected('Int', type_case, keyword_case)}[];" in out, out
    assert "b My_Type;" in out, out
    assert f"c {expected('Numeric', type_case, keyword_case)}(10, 2);" in out, out


# ---- a literal prefix beside a statement the whole-statement parse cannot see -------------------

ALTER_IN_IF = """if exists (select name from sys.databases where name = {prefix}'Futon')
begin
  alter database Futon set single_user with rollback immediate;
  drop database Futon;
end
"""


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("prefix", ["N", "n"])
def test_a_tsql_national_prefix_is_kept_beside_an_unparsed_statement(keyword_case, prefix):
    style = Style(keyword_case=keyword_case)
    once = format_sql(ALTER_IN_IF.format(prefix=prefix), "tsql", style).text
    assert f"= {prefix}'Futon'" in once, once
    assert format_sql(once, "tsql", style).text == once


@pytest.mark.parametrize("keyword_case", CASES)
def test_a_prefix_in_a_condition_and_in_a_kept_statement_settles_together(keyword_case):
    sql = ("if not exists (select 1 from sys.databases where name = n'x') begin "
           "alter database x set recovery simple; print n'done'; end;")
    style = Style(keyword_case=keyword_case)
    once = format_sql(sql, "tsql", style).text
    assert "name = n'x'" in once and "n'done'" in once, once
    assert format_sql(once, "tsql", style).text == once


# Whatever a statement is or holds, a literal's prefix settles in one run: the second run finds
# the prefixes of the first where they are (the corpus files and the goldens, each in its dialect).

CORPUS_FOLDERS = {"sql-server-samples": "tsql", "amazon-redshift-utils": "redshift",
                  "postgres-regress": "postgres"}
PREFIX_FILES = (
    [(f"golden {sid}", DIALECTS.get(sid, "postgres"), load_pair(sid)[0]) for sid in SAMPLES]
    + [(f"{folder}/{path.name}", dialect, path.read_text(encoding="utf-8", errors="replace"))
       for folder, dialect in CORPUS_FOLDERS.items()
       for path in sorted((CORPUS / folder).rglob("*.sql"))])


def prefix_letters(text, dialect):
    """The letter before the quote of every string literal in `text`, in order."""
    return [tokenguard.LITERAL_PREFIX.match(text[t.start:t.end + 1]).group()
            for t in sqlcache.guard_tokens(text, dialect)
            if t.token_type in spelling.LITERAL_TOKENS]


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize(("name", "dialect", "text"), PREFIX_FILES,
                         ids=[name for name, _, _ in PREFIX_FILES])
def test_a_literal_prefix_settles_in_one_run(name, dialect, text, keyword_case):
    style = Style(keyword_case=keyword_case)
    once = format_sql(text, dialect, style).text
    twice = format_sql(once, dialect, style).text
    assert prefix_letters(twice, dialect) == prefix_letters(once, dialect)


# ---- with identifier_case: a name folds, a built-in follows its own setting, a user's never ------

ALL_NAMES = ("select Cust.ID, Coalesce(Sum(Cust.Total), 0)::Numeric(12, 2) as Paid, "
             "app.Coalesce(Cust.A, Cust.B), My_Func(Cust.C), Cust.D::My_Type, Cust.E::Int "
             "from Customers Cust where Cust.Segment = 'x';")


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("function_case", NAME_CASES)
@pytest.mark.parametrize("type_case", NAME_CASES)
@pytest.mark.parametrize("identifier_case", ["preserve", "lower"])
def test_identifier_case_function_case_and_type_case_together(
        identifier_case, type_case, function_case, keyword_case):
    style = Style(keyword_case=keyword_case, function_case=function_case,
                  type_case=type_case, identifier_case=identifier_case)
    got = format_sql(ALL_NAMES, "postgres", style)
    assert not got.warnings, got.warnings
    out = got.text
    for user in ("app.Coalesce(", "My_Func(", "::My_Type"):       # a user's name never folds
        assert user in out, (user, out)
    for built_in in ("Coalesce", "Sum"):
        assert expected(built_in, function_case, keyword_case) + "(" in out, (built_in, out)
    assert expected("Numeric", type_case, keyword_case) in out, out
    assert expected("Int", type_case, keyword_case) in out, out
    folded = identifier_case == "lower"
    assert ("cust.id" in out) is folded and ("Cust.ID" in out) is not folded, out
    assert ("customers cust" in out) is folded, out
    assert format_sql(out, "postgres", style).text == out


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("function_case", NAME_CASES)
@pytest.mark.parametrize("type_case", NAME_CASES)
def test_the_guard_alone_holds_identifier_case_apart_from_the_other_two(
        type_case, function_case, keyword_case):
    base = {"keyword_case": keyword_case, "function_case": function_case,
            "type_case": type_case, "identifier_case": "lower"}
    before = "select Cust.ID, My_Func(Cust.C), Cust.D::My_Type, Sum(Cust.Total) from Customers Cust"
    # a name folds, which only identifier_case allows
    assert stubbed(before, before.replace("Cust.ID", "cust.id"), **base) is None
    assert stubbed(before, before.replace("Cust.ID", "cust.id"),
                   **{**base, "identifier_case": "preserve"})
    # a user's function or type is no name's to fold, whichever setting is on
    assert stubbed(before, before.replace("My_Func", "my_func"), **base)
    assert stubbed(before, before.replace("My_Type", "my_type"), **base)
    # a built-in's case is its own setting's, never identifier_case's
    folded_builtin = "SUM" if keyword_case == "upper" else "sum"
    if function_case == "keyword" and keyword_case == "upper":
        assert stubbed(before, before.replace("Sum", folded_builtin), **base) is None
    assert stubbed(before, before.replace("Sum", "sUm"), **base)


# ---- the generated .sqlfluff ------------------------------------------------------------------

def test_the_two_capitalisation_rules_stay_excluded_under_every_value():
    for function_case, type_case in itertools.product(NAME_CASES, NAME_CASES):
        config = sqlfluff_config(Style(function_case=function_case, type_case=type_case),
                                 "postgres")
        assert "capitalisation.functions" in config.split("exclude_rules", 1)[1].split("\n", 1)[0]
        assert "capitalisation.types" in config.split("exclude_rules", 1)[1].split("\n", 1)[0]
        assert "[sqlfluff:rules:capitalisation.functions]" not in config
        assert "[sqlfluff:rules:capitalisation.types]" not in config


def _lint(directory, dialect, config):
    (directory / ".sqlfluff").write_text(config)
    run = subprocess.run([sys.executable, "-m", "sqlfluff", "lint", ".", "--format", "json"],
                         capture_output=True, text=True, cwd=directory)
    return [(f["filepath"], v) for f in json.loads(run.stdout) for v in f["violations"]]


def _golden_outputs(tmp_path, dialect, style):
    box = tmp_path / dialect
    box.mkdir()
    names = []
    for sid in SAMPLES:
        if DIALECTS.get(sid, "postgres") != dialect:
            continue
        (box / f"{sid}.sql").write_text(format_sql(load_pair(sid)[0], dialect, style).text + "\n")
        names.append(sid)
    return box, names


@pytest.mark.parametrize("dialect", sorted({DIALECTS.get(s, "postgres") for s in SAMPLES}))
@pytest.mark.parametrize(("keyword_case", "function_case", "type_case"), [
    ("upper", "lower", "lower"), ("upper", "upper", "upper"), ("lower", "upper", "upper"),
    ("lower", "lower", "lower"), ("upper", "preserve", "preserve"),
    ("lower", "preserve", "preserve")])
def test_the_generated_config_reports_no_name_case_finding_on_the_goldens(
        tmp_path, dialect, keyword_case, function_case, type_case):
    pytest.importorskip("sqlfluff")
    style = Style(keyword_case=keyword_case, function_case=function_case, type_case=type_case)
    box, names = _golden_outputs(tmp_path, dialect, style)
    if not names:
        pytest.skip("no golden in this dialect")
    found = _lint(box, dialect, sqlfluff_config(style, dialect))
    assert not [v for _, v in found if v["code"] in ("CP03", "CP05")]
    assert not [v for _, v in found if v["code"].startswith("LT")]


def test_enabling_the_rule_would_make_sqlfluff_fight_the_formatter(tmp_path):
    """Why the two rules stay excluded: with CP03 on and `function_case = upper`, sqlfluff
    flags the goldens' own functions (`get_customer_ltv`), which sqlalign keeps as written,
    and `sqlfluff fix` would upper-case them. It cannot tell a built-in from a user
    function, and neither can a `.sqlfluff` short of listing every name."""
    pytest.importorskip("sqlfluff")
    style = Style(function_case="upper")
    box, _ = _golden_outputs(tmp_path, "postgres", style)
    config = (sqlfluff_config(style, "postgres").replace("layout, capitalisation.functions, "
                                                         "capitalisation.types", "layout")
              + "\n[sqlfluff:rules:capitalisation.functions]\n"
                "extended_capitalisation_policy = upper\n")
    flagged = set()
    for path, v in _lint(box, "postgres", config):
        if v["code"] == "CP03":
            row = (box / path).read_text().split("\n")[v["start_line_no"] - 1]
            flagged.add(re.match(r"\w+", row[v["start_line_pos"] - 1:]).group())
    assert {"get_customer_ltv", "refresh_daily_revenue"} <= flagged, flagged
