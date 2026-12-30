"""#531 (1.8): common statements that sqlglot prints with another word than the author's are
laid out as written, not given back with `X would be respelt`.

No word changes: the output is the input with other whitespace and letter case, it has no
warning, and formatting it again gives the same text.
"""
import dataclasses
import itertools
import re
import time

import pytest

from sqlalign import written
from sqlalign.equality import ast_equal
from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, preset_style

SQLGLOT_DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")


def laid_out(sql: str, dialect: str, style=None) -> str:
    style = style or preset_style("compact")
    result = format_sql(sql, dialect, style)
    assert result.warnings == [], (dialect, sql, result.warnings)
    again = format_sql(result.text, dialect, style)
    assert (again.text, again.warnings) == (result.text, []), (dialect, sql)
    return result.text


def flat(text: str) -> str:
    return " ".join(text.split())


def words(text: str) -> str:
    return "".join(text.split()).casefold()


CASES = [
    # a string as an alias
    ("tsql", "select a as 'X' from t;"),
    ("tsql", "select a 'X' from t;"),
    ("tsql", "select a as N'X' from t;"),
    ("tsql", "select a from t as 'u';"),
    ("databricks", "select a as 'X' from t;"),
    ("postgres", "select a as 'X' from t;"),
    ("redshift", "select a as 'My Col' from t;"),
    ("snowflake", "select a as 'it''s' from t;"),
    # short date units
    ("tsql", "select dateadd(dd, 1, a) from t;"),
    ("tsql", "select dateadd(s, -1, getdate()) from t;"),
    ("tsql", "select dateadd(ww, datediff(ww, 0, a), 0) from t;"),
    ("tsql", "select datename(dw, a) from t;"),
    ("tsql", "select datename(month, a) from t;"),
    ("tsql", "select eomonth(a, 1) from t;"),
    ("tsql", "select datetrunc(q, a) from t;"),
    ("tsql", "select datetrunc(Q, a) from t;"),
    ("snowflake", "select dateadd(mm, 1, a) from t;"),
    ("redshift", "select dateadd(s, 1, a) from t;"),
    ("databricks", "select dateadd(q, 1, a) from t;"),
    ("databricks", "select datediff(Q, a, b) from t;"),
    ("databricks", "select date_add(qq, 1, a) from t;"),
    ("databricks", "select timestampadd(q, 1, a) from t;"),
    # `ADD` with and without `COLUMN`
    ("snowflake", "alter table t add column a int;"),
    ("tsql", "alter table t add column a int;"),
    ("postgres", "alter table t add c int;"),
    ("redshift", "alter table t add c int;"),
    ("databricks", "alter table t add c int;"),
    ("databricks", "alter table t add c int, add d int;"),
    ("postgres", "alter table t add if not exists a int;"),
    ("snowflake", "alter table t add column if not exists a int;"),
    ("tsql", "alter table t add a int, b int;"),
    ("snowflake", "alter table t add column a int, b int;"),
    ("redshift", "alter table t add columns a int, b int;"),
    # a value written as one bare word
    ("snowflake", "select current_user from t;"),
    ("databricks", "select current_user from t;"),
    ("tsql", "select current_user from t;"),
    ("redshift", "select user from t;"),
    ("postgres", "select current_time;"),
    ("redshift", "select current_time;"),
    ("tsql", "select current_time;"),
    ("snowflake", "select localtime from t;"),
    # a type's name, or ARRAY, as a call
    ("databricks", "select date(a) from t;"),
    ("databricks", "select int(a), string(a), boolean(a) from t;"),
    ("databricks", "select float(a), double(a), bigint(a) from t;"),
    ("databricks", "select timestamp(a), decimal(a), binary(a) from t;"),
    ("databricks", "select instr(a, b) from t;"),
    ("postgres", "select log10(a), mod(a, 7) from t;"),
    ("redshift", "select add_months(a, 1) from t;"),
    ("tsql", "select datediff(weekday, a, b), datename(weekday, a) from t;"),
    ("postgres", "select array(a) from t;"),
    ("snowflake", "select array(a) from t;"),
    # T-SQL types in brackets or quotes
    ("tsql", "create table t (a [MyType]);"),
    ("tsql", "create table t (a [dbo].[MyType]);"),
    ("tsql", "create table t (a dbo.[Status], b [dbo].Date, c [My Schema].[My Type](10));"),
    ("tsql", "create table t (a [hierarchyid], b [geography]);"),
    ("tsql", 'create table t (a "OrderStatus");'),
    ("tsql", "declare @t [dbo].[MyType];"),
    ("tsql", "select cast(a as [MyType]), convert([MyType], b) from t;"),
    ("tsql", "create procedure p @a [dbo].[MyType] readonly as begin select 1; end;"),
    ("tsql", "create function f(@a int) returns [MyType] as begin return @a end;"),
    ("tsql", "create function f(@a [dbo].[MyType]) returns [int] as begin return @a end;"),
    # a return type that is the author's, qualified or sized
    ("tsql", "create function f(@a int) returns [dbo].[MyType] as begin return @a end;"),
    ("tsql", "create function f(@a int) returns dbo.MyType as begin return @a end;"),
    ("tsql", "create function f(@a int) returns [nvarchar](10) as begin return @a end;"),
    # one value written in two quotes
    ("databricks", 'select "x", \'x\' from t;'),
    ("databricks", 'select "a"."x" as "x" from t where b = \'x\';'),
    ("redshift", "select 'it''s', 'it\\'s' from t;"),
    # calls whose later arguments sqlglot drops
    ("databricks", "select transform(a, b, c) from t;"),
    ("databricks", "select transform(a, d, s, n, q, m, y, w, h) from t;"),
    ("databricks", "select transform(a, b, upper(c)) from t;"),
    ("databricks", "select transform(a, b, c) over () from t;"),
    ("databricks", "select transform(a, b, c) using 'x' as (d, e) from t;"),
    ("databricks", "select percentile(a, 0.5, s) from t;"),
    ("databricks", "select ceil(a, b, c), substr(a, b, c, s) from t;"),
    # a sized type on a table with a filegroup of its own for large values
    ("tsql", "create table t (d [varbinary](max) null) on [primary] textimage_on [primary];"),
    ("tsql", "create table t (d nvarchar(max), e varchar (max)) textimage_on [primary];"),
]


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_laid_out_with_no_word_changed(preset):
    style = preset_style(preset)
    for dialect, sql in CASES:
        out = laid_out(sql, dialect, style)
        # A leading comma moves; the words and their order do not.
        assert words(out).replace(",", "") == words(sql).replace(",", ""), (dialect, sql, out)


ROUTINES = {
    "databricks": "create procedure p() language sql as begin\n    {}\nend;",
    "postgres": "create procedure p()\nlanguage plpgsql\nas $$\nbegin\n    {}\nend;\n$$;",
    "redshift": "create procedure p()\nas $$\nbegin\n    {}\nend;\n$$ language plpgsql;",
    "snowflake": ("create procedure p()\nreturns int\nlanguage sql\nas $$\nbegin\n    {}\n"
                  "    return 1;\nend;\n$$;"),
    "tsql": "create procedure dbo.p\nas\nbegin\n    {}\nend;",
}


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_inside_a_routine_body(preset):
    style = dataclasses.replace(preset_style(preset), format_script_bodies=True)
    for dialect, sql in CASES:
        if not sql.startswith("create "):
            laid_out(ROUTINES[dialect].format(sql), dialect, style)


LONG = [
    ("tsql", "select a_long_column_name as 'A long name', dateadd(dd, 1, another_long_column_name)"
             " as 'Next', current_user from a_table_name where b = 1;"),
    ("databricks", "select date(a_long_column_name), int(another_long_column_name),"
                   " current_user, instr(a_long_column_name, b) from a_table_name where b = 1;"),
    ("postgres", "select array(a_long_column_name), current_time, array(another_long_column_name)"
                 " from a_table_name where b = 1 and c = 2;"),
]


@pytest.mark.parametrize("dialect,sql", LONG)
def test_a_long_one_breaks(dialect, sql):
    for preset in sorted(PRESETS):
        out = laid_out(sql, dialect, preset_style(preset))
        assert out.count("\n") >= 4, out
        assert words(out).replace(",", "") == words(sql).replace(",", ""), out


@pytest.mark.parametrize("dialect", ["postgres", "snowflake", "tsql"])
def test_a_long_add_breaks(dialect):
    sql = ("alter table a_rather_long_schema_name.a_rather_long_table_name add column"
           " a_rather_long_column_name_number_one varchar(200) not null default 'long';")
    assert laid_out(sql, dialect).count("\n") == 1


def test_the_shape_of_a_few():
    assert laid_out("select a as 'X' from t;", "tsql") == "SELECT a AS 'X'\nFROM t;"
    assert laid_out("alter table t add column a int;", "tsql") == "ALTER TABLE t ADD COLUMN a INT;"
    assert laid_out("alter table t add a int, b int;", "tsql") == (
        "ALTER TABLE t\n    ADD a INT\n  , b INT;")
    assert laid_out("alter table t add c int;", "postgres") == "ALTER TABLE t ADD c INT;"


@pytest.mark.parametrize("sql", [
    "select a from t, upper('a') u;",
    "select a from t, explode(x) u;",
    "select a from t, explode(x) as u(c);",
    "select a from t, u;",
])
def test_a_databricks_comma_in_from_stays_a_comma(sql):
    out = laid_out(sql, "databricks")
    assert "CROSS" not in out and ", " in out, out
    assert words(out) == words(sql)


def test_case_settings_follow_the_written_word():
    style = dataclasses.replace(preset_style("compact"), keyword_case="lower")
    for dialect, sql in CASES:
        assert words(laid_out(sql, dialect, style)).replace(",", "") == words(sql).replace(",", "")
    upper = dataclasses.replace(preset_style("compact"), function_case="upper")
    assert "DATE(a)" in laid_out("select date(a) from t;", "databricks", upper)


@pytest.mark.parametrize("sql", [
    "select current_user() from t;",
    "select current_timestamp, now() from t;",
    "select substr(a, 1, 2), nvl(b, 0), ifnull(c, 1) from t;",
])
def test_what_sqlglot_already_printed_is_unchanged(sql):
    for dialect in SQLGLOT_DIALECTS:
        result = format_sql(sql, dialect, preset_style("compact"))
        assert words(result.text).replace(",", "") == words(sql).replace(",", ""), result


@pytest.mark.parametrize("dialect", ["databricks", "snowflake", "tsql"])
@pytest.mark.parametrize("call", ["date(", "array(", "charindex(a, "])
def test_nested_calls_are_tried_once(dialect, call):
    sql = "select " + call * 8 + "b" + ")" * 8 + " from t;"
    start = time.perf_counter()
    format_sql(sql, dialect, preset_style("compact"))
    assert time.perf_counter() - start < 10


# The two statements of the corpus that were cased, not laid out, with their aliases kept:
# sqlglot's own optimizer fixtures, and the AdventureWorks warehouse's install script.
CORPUS = [
    ("databricks", """
SELECT
  "piv"."x" AS "x",
  "piv"."y" AS "y"
FROM (
  SELECT
    "u"."f" AS "f",
    "u"."h" AS "h"
  FROM "u" AS "u"
) AS "_0"
PIVOT(SUM("_0"."f") FOR "_0"."h" IN ('x', 'y')) AS "piv";"""),
    ("tsql", """CREATE TABLE [dbo].[sysdiagrams](
\t[name] [sysname] NOT NULL,
\t[principal_id] [int] NOT NULL,
\t[diagram_id] [int] IDENTITY(1,1) NOT NULL,
\t[version] [int] NULL,
\t[definition] [varbinary](max) NULL
\t) ON [PRIMARY] TEXTIMAGE_ON [PRIMARY]"""),
]


@pytest.mark.parametrize("dialect,sql", CORPUS)
def test_the_two_corpus_statements_are_laid_out(dialect, sql):
    for preset in sorted(PRESETS):
        out = laid_out(sql, dialect, preset_style(preset))
        assert words(out).replace(",", "") == words(sql).replace(",", ""), out


@pytest.mark.parametrize("dialect", SQLGLOT_DIALECTS)
@pytest.mark.parametrize("sql", [
    "select transform(a, b, c) from t;",
    "select transform(a, d, s, n, q, m, y, w, h) from t;",
])
def test_no_argument_of_transform_changes_case(dialect, sql):
    """Laid out in Databricks; the other dialects cannot read it and give it back."""
    for preset in sorted(PRESETS):
        out = format_sql(sql, dialect, preset_style(preset)).text
        names = out[out.index("(") + 1:out.index(")")]
        assert names == sql[sql.index("(") + 1:sql.index(")")], (preset, out)


def test_a_type_inside_a_call_still_takes_its_case():
    """A call with a grammar of its own is not read by name, where its type would be taken
    for a column and keep the case it was written in."""
    out = format_sql("select convert(varchar, a) from t;", "redshift", preset_style("compact"))
    assert "CONVERT(VARCHAR, a)" in out.text, out


@pytest.mark.parametrize("dialect,call,one,other", [
    ("databricks", "unix_timestamp", "yyyy-MM-dd HH:mm:ss", "yyyy-MM-dd hh:mm:ss"),
    ("databricks", "from_unixtime", "yyyyMMdd", "yyyy MM dd"),
    ("snowflake", "json_extract_path_text", "firstname", "first name"),
    ("snowflake", "get_path", "MMM yyyy", "MMMyyyy"),
    ("tsql", "format", "MON", "Mon"),
])
def test_what_was_formatted_before_changes_nothing(dialect, call, one, other):
    """A call is answered by its own text and dialect: strings that differ only in case or
    spacing are two calls, in either order."""
    style = preset_style("compact")
    alone = {}
    for text in (one, other):
        written._prints_only_by_name.cache_clear()
        alone[text] = format_sql(f"select {call}(a, '{text}') from t;", dialect, style)
    for first, second in ((one, other), (other, one)):
        written._prints_only_by_name.cache_clear()
        format_sql(f"select {call}(a, '{first}') from t;", dialect, style)
        after = format_sql(f"select {call}(a, '{second}') from t;", dialect, style)
        assert (after.text, after.warnings) == (alone[second].text, alone[second].warnings)


@pytest.mark.parametrize("word", ["week", "day", "weekday", "month"])
@pytest.mark.parametrize("dialect,call,folded", [
    ("redshift", "datepart", "lower"),
    ("snowflake", "date_part", "upper"),
    ("tsql", "datepart", "preserve"),
])
def test_a_column_named_like_a_unit_is_a_name(dialect, call, folded, word):
    """Only the unit position is a unit: the column beside it follows `identifier_case`."""
    name = word.title()
    sql = f"select {call}({name}, {name}) from t;"
    style = dataclasses.replace(preset_style("compact"), keyword_case="upper",
                                identifier_case=folded)
    column = {"lower": word, "upper": word.upper(), "preserve": name}[folded]
    assert f"({word.upper()}, {column})" in laid_out(sql, dialect, style)


@pytest.mark.parametrize("dialect,sql", [
    ("databricks", "select Current_User.a, current_user.* from s.Current_User;"),
    ("databricks", "select Current_Date.a from Current_Date;"),
    ("redshift", "select user.id from user;"),
])
def test_a_word_before_a_dot_is_a_name(dialect, sql):
    out = flat(laid_out(sql, dialect)).replace(" ,", ",")
    assert sql[len("select "):sql.index(" from")] in out


@pytest.mark.parametrize("dialect,sql", [
    ("snowflake", "select array(a)[1] from t;"),
    ("redshift", "select dateadd(mm, 1, convert(date, a)) as z from t;"),
    ("snowflake", "select dateadd(mm, 1, (select top 1 a from u)) as z from t;"),
    ("tsql", "select dateadd(dd, 1, a::date) from t;"),
])
def test_what_cannot_be_laid_out_is_still_cased(dialect, sql):
    result = format_sql(sql, dialect, preset_style("compact"))
    assert result.text.casefold() == sql.casefold()
    # Newer sqlglot reads `array(a)[1]` another way, and the statement is passed through.
    assert result.text != sql or [d.kind for d in result.declines] == ["upstream"]


@pytest.mark.parametrize("dialect,call", [
    ("tsql", "datetrunc({}, a)"), ("tsql", "dateadd({}, 1, a)"),
    ("snowflake", "dateadd({}, 1, a)"), ("databricks", "date_add({}, 1, a)"),
])
def test_two_units_are_never_equal(dialect, call):
    """`m` is the month in T-SQL and the minute elsewhere, so neither is read into it."""
    units = ["m", "mi", "minute", "month", "mm", "w", "week"]
    for one, other in itertools.combinations(units, 2):
        sql = ["select " + call.format(unit) + " from t" for unit in (one, other)]
        assert not ast_equal(*sql, dialect), sql
    assert ast_equal("select " + call.format("month"), "SELECT " + call.format("MONTH"), dialect)


@pytest.mark.parametrize("dialect", ["snowflake", "tsql"])
@pytest.mark.parametrize("table", ['"ADD a INT"', '"ADD a INT, b INT"'])
def test_a_table_named_like_the_clause_keeps_its_name(dialect, table):
    out = laid_out(f"alter table {table} add column a int;", dialect)
    assert flat(out) == f"ALTER TABLE {table} ADD COLUMN a INT;"


@pytest.mark.parametrize("sql", [
    "select json_query(a) from t;",
    "select Border = json_query('{' + replace(replace(a, 'P ', ''), '(', '[') + '}') from t;",
    "select json_query(json_query(isnull(a, '{}'), '$.a'), '$.b') from t;",
])
def test_a_call_printed_inside_itself_is_not_tried_without_end(sql):
    """sqlglot prints T-SQL's `JSON_QUERY(x)` as `ISNULL(JSON_QUERY(x), JSON_VALUE(x))`,
    which holds the call again, longer."""
    written._prints_only_by_name.cache_clear()
    start = time.monotonic()
    out = laid_out(sql, "tsql")
    assert time.monotonic() - start < 10
    assert words(out) == words(sql)


def test_any_spacing_of_a_call_is_one_answer():
    written._prints_only_by_name.cache_clear()
    for sql in ("select date(a) from t;", "select date ( a ) from t;", "SELECT DATE(a) FROM t;"):
        laid_out(sql, "databricks")
    assert written._prints_only_by_name.cache_info().currsize == 1


@pytest.mark.parametrize("dialect", ["postgres", "snowflake"])
@pytest.mark.parametrize("call", [
    "array(a)::int[1]", "array(a)::int[1][2]", "array(a, b)::varchar(3)[2]",
    "cast(array(a) as int)[1]", "array(a)::int::text[1]"])
def test_an_index_on_a_cast_is_no_array_constructor(dialect, call):
    result = format_sql(f"select {call} from t;", dialect, preset_style("compact"))
    assert not result.declines
    assert "".join(result.text.split()).casefold() == f"select{call}fromt;".replace(" ", "")


def test_an_array_constructor_with_a_cast_is_still_one():
    sql = "select array[a, b]::int[], array[array(select c from u)::int[1]] from t;"
    result = format_sql(sql, "postgres", preset_style("compact"))
    assert not result.declines
    assert "ARRAY[a, b]::INT[]" in result.text


@pytest.mark.parametrize("function_case,word", [
    ("keyword", "current_user"), ("upper", "CURRENT_USER"), ("preserve", "Current_USER"),
    ("capitalize", "Current_user")])
@pytest.mark.parametrize("identifier_case", ["preserve", "upper"])
@pytest.mark.parametrize("dialect", ["snowflake", "databricks", "postgres"])
@pytest.mark.parametrize("names", [", a.Current_User from t a", "from Current_User"])
def test_a_function_beside_a_name_like_it(
        dialect, names, identifier_case, function_case, word):
    """Each word is cased as what it is where it stands: a function, or a column or table."""
    if identifier_case == "upper" and dialect != "snowflake":
        pytest.skip("not a setting of this dialect")
    style = dataclasses.replace(preset_style("compact"), keyword_case="lower",
                                identifier_case=identifier_case, function_case=function_case)
    out = laid_out(f"select Current_USER {names};", dialect, style)
    if identifier_case == "upper":
        names = names.upper().replace("FROM", "from")
    assert "".join(out.split()) == "".join(f"select {word} {names};".split())


@pytest.mark.parametrize("dialect,sql", [
    ("redshift", "select sysdate, Sysdate.x from a Sysdate;"),
    ("databricks", "select curdate(), Curdate.x from a Curdate;"),
])
@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
def test_a_table_called_like_a_one_word_function_keeps_its_name(dialect, sql, keyword_case):
    style = dataclasses.replace(preset_style("compact"), keyword_case=keyword_case)
    out = laid_out(sql, dialect, style)
    name = sql.split(".")[0].split()[-1]
    assert f"{name}.x" in out and out.endswith(f"{name};")


@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
@pytest.mark.parametrize("dialect,word,name", [
    ("redshift", "sysdate", "Sysdate"), ("redshift", "user", "User"),
    ("postgres", "current_date", "Current_Date")])
def test_a_function_beside_a_name_like_it_in_a_body(dialect, word, name, keyword_case):
    sql = (f"create procedure p() as $$\nbegin\n  insert into z select b, t.{name}, {word} "
           "from t;\nend;\n$$ language plpgsql;")
    style = dataclasses.replace(preset_style("compact"), keyword_case=keyword_case)
    out = "".join(laid_out(sql, dialect, style).split())
    assert f",t.{name},{getattr(word, keyword_case)()}" in out


@pytest.mark.parametrize("dialect", ["databricks", "postgres", "snowflake", "tsql"])
@pytest.mark.parametrize("sql", [
    "select mod(0x1F, 7), date(0x1F), array(0x1F) from t;", "select 0x1F from t;",
    "select a % 0xaBc, f(0X1f) from t where b = 0x00;",
    "insert into t (a) values (0x1F);"])
def test_a_hex_number_stays_as_written(dialect, sql):
    out = laid_out(sql, dialect)
    assert re.findall("0[xX][0-9a-fA-F]+", out) == re.findall("0[xX][0-9a-fA-F]+", sql)


@pytest.mark.parametrize("dialect", ["databricks", "postgres", "snowflake"])
def test_a_hex_string_is_no_hex_number(dialect):
    assert "X'1F'" in laid_out("select X'1F', 0x1F from t;", dialect)


@pytest.mark.parametrize("body", [
    "select SYSDATE from a;\nperform SYSDATE, b from t;", "select sysdate, a.SYSDATE from a;",
    "return SYSDATE;"])
def test_a_one_word_function_in_a_body_follows_function_case(body):
    style = dataclasses.replace(preset_style("compact"), keyword_case="lower",
                                function_case="upper")
    out = laid_out(f"create procedure p() as $$\nbegin\n{body}\nend;\n$$ language plpgsql;",
                   "redshift", style)
    assert "sysdate" not in out and out.count("SYSDATE") == body.upper().count("SYSDATE")
