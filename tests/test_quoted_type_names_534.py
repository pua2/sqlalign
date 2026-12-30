"""A quoted type is a name, whatever it is spelt like (#534).

sqlglot reads the text inside the quotes again, so `"Date"` was `DATE` to the layout, which
printed another word, and to the comparison, which called the two the same.
"""
import pytest

from sqlalign import format, format_result, sqlcache, tokenguard
from sqlalign.equality import ast_equal
from sqlalign.style import PRESETS, Style, preset_style

BODY = " as $$ select 1 $$ language sql;"
QUOTED = ['"Date"', '"char"', '"Int"', '"Geometry"', '"geometry"']
# Built-in in PostgreSQL and Redshift; elsewhere sqlglot reads a type of the author's.
POSTGRES_QUOTED = ['"Hstore"', '"Vector"', '"regclass"', '"timestamp with time zone"',
                   '"int[]"']
PLAIN = {
    "column": "create table t (a {}, b int);",
    "length": "create table t (a {}(3));",
    "cast": "select cast(a as {}) from t;",
    "colons": "select a::{} from t;",
}
ROUTINE = {
    "argument": "create function f(a {}) returns int" + BODY,
    "returns": "create function f(a int) returns {}" + BODY,
    "table": "create function f(a int) returns table (b {})" + BODY,
    "declare": "create function f() returns int as $$ declare v {}; begin return 1; end $$ "
               "language plpgsql;",
}
ALTER = "alter table t add column a {};"      # Snowflake and T-SQL refuse COLUMN here (1.9)
PARSED_BY = {
    **{name: ["postgres", "redshift", "snowflake", "tsql"] for name in PLAIN},
    **{name: ["postgres", "redshift"] for name in ROUTINE},
    "alter": ["postgres", "redshift"],
    "array": ["postgres", "redshift"],
}
SHAPES = {**PLAIN, **ROUTINE, "alter": ALTER, "array": "create table t (a {}[]);"}
CASES = [(dialect, shape) for shape, dialects in PARSED_BY.items() for dialect in dialects]
BRACKETS = ["[Date]", "[int]", "[nvarchar](50)"]


def _laid_out(sql: str, dialect: str, style: Style) -> str:
    result = format_result(sql, dialect=dialect, style=style)
    assert not result.warnings, result.warnings
    assert format(result.text, dialect=dialect, style=style) == result.text
    return result.text


@pytest.mark.parametrize("dialect, shape", CASES)
def test_a_quoted_type_is_printed_as_written(dialect, shape):
    words = QUOTED
    if dialect in ("postgres", "redshift") and shape != "length":
        words = QUOTED + POSTGRES_QUOTED
    if shape == "array":    # sqlglot reads no `[]` after a pseudo type or a name of more words
        words = [word for word in words
                 if word not in ('"regclass"', '"timestamp with time zone"', '"int[]"')]
    for word in words:
        for type_case, keyword_case in (("keyword", "upper"), ("upper", "lower"),
                                        ("lower", "capitalize"), ("capitalize", "preserve"),
                                        ("preserve", "upper")):
            style = Style(type_case=type_case, keyword_case=keyword_case)
            assert word in _laid_out(SHAPES[shape].format(word), dialect, style)


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("dialect", ["postgres", "redshift", "snowflake", "tsql"])
def test_every_preset(preset, dialect):
    sql = 'select cast(a as "Date") as d, cast(b as "char") as c from t;'
    out = _laid_out(sql, dialect, preset_style(preset))
    assert '"Date"' in out and '"char"' in out


def test_a_backquoted_type_in_databricks():
    out = _laid_out("create table t (a `Date`, b int);", "databricks", Style(type_case="upper"))
    assert "a `Date`" in out and "b INT" in out


@pytest.mark.parametrize("sql", ["create table t (a {}, b int);",
                                 "select cast(a as {}) from t;",
                                 "alter table t add a {};"])
@pytest.mark.parametrize("word", BRACKETS)
def test_a_bracketed_type_is_as_before(sql, word):
    assert word in _laid_out(sql.format(word), "tsql", Style(type_case="upper"))


PAIRS = [('"Date"', "DATE"), ('"Date"', "date"), ('"Date"', '"date"'), ('"char"', "char"),
         ('"Int"', "int"), ('"int4"', "int4"), ('"Geometry"', "Geometry"),
         ('"Geometry"', "geometry"), ('"Geometry"', '"geometry"')]


@pytest.mark.parametrize("dialect", ["postgres", "redshift", "snowflake", "tsql", "databricks"])
@pytest.mark.parametrize("quoted, other", PAIRS)
def test_neither_guard_calls_them_the_same(dialect, quoted, other):
    if dialect == "databricks":
        quoted, other = quoted.replace('"', "`"), other.replace('"', "`")
    for sql in ("select cast(x as {}) from t;", "create table t (x {});"):
        source, output = sql.format(quoted), sql.format(other)
        for before, after in ((source, output), (output, source)):
            assert not ast_equal(before, after, dialect)
            trees = sqlcache.parse(before, read=dialect)
            assert tokenguard.first_change(before, after, dialect, Style(), trees)


# Names of more than one word, and names that are no SQL at all.
NAMES = ['"My Schema"."My Type"', '"my type"[]', '"my type"(3)', '"my-app".thing', '"Foo\'s"',
         '"a""b"', '"a/*b"', '"$$"', '"Date of birth"', '"Date"[]', '"numeric"(3)',
         '"Date"."Thing"', '"Date".thing', '"date x"."T"']


@pytest.mark.parametrize("shape", ["create table t (a {} not null, b int);",
                                   "select cast(a as {}) from t;"])
@pytest.mark.parametrize("name", NAMES)
def test_any_name_is_laid_out_as_written(shape, name):
    assert name in _laid_out(shape.format(name), "postgres", Style())


@pytest.mark.parametrize("name", ['"My S"."My T"', '"it\'s"', '"my type"[]'])
def test_any_name_in_a_routine_header(name):
    sql = f"create function f(a {name}) returns int{BODY}"
    assert name in _laid_out(sql, "postgres", Style())


@pytest.mark.parametrize("alias", ['"interval" day', '"int" unsigned'])
def test_the_word_after_a_quoted_type_is_an_alias(alias):
    assert f"a::{alias}\n" in _laid_out(f"select a::{alias}, b from t;", "postgres", Style())


@pytest.mark.parametrize("one, other", [
    ('"My App"."T1"', '"My App"."T2"'), ('"my type"[]', '"my type"'),
    ('"my type"(3)', '"my type"(4)'), ('"Date"[]', '"Date"'), ('"numeric"(3)', '"numeric"(4)'),
    ('"int[]"', '"int"[]'), ('"Date of birth"', "date"), ('"Date"."T"', '"Text"."T"'),
    ('"Date".t', '"Text".t'), ('"date x"."T"', '"int y"."T"'), ('"Date"."T"', '"Date"."t"')])
@pytest.mark.parametrize("shape", ["select cast(a as {}) from t", "create table t (a {})",
                                   "alter table t add column a {}"])
def test_what_follows_the_name_counts(shape, one, other):
    assert not ast_equal(shape.format(one), shape.format(other), "postgres")
    assert ast_equal(shape.format(one), shape.format(one), "postgres")


def test_an_escaped_quote_in_an_e_string_still_reads():
    assert ast_equal(r"select e'it\'s'", r"select e'it\'s'", "postgres")


@pytest.mark.parametrize("dialect", ["postgres", "redshift", "snowflake", "tsql"])
def test_a_dotted_name_keeps_its_quotes_and_its_own_text(dialect):
    sql = 'select cast(a as "Date"."Thing") from t'
    assert '"Date"."Thing"' in sqlcache.parse_one(sql, read=dialect).sql()
    assert '"Date"."Thing"' in _laid_out(sql + ";", dialect, Style())
    assert not ast_equal(sql, sql.replace('"Thing"', "Thing"), dialect)
