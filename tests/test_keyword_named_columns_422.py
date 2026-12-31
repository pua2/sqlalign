"""A name in an INSERT or UNIQUE column list or a T-SQL inline index is not cased, whatever it is
spelled like (#422).

sqlglot reads `INSERT INTO t (exclude, b)` as a table constraint, and `INDEX Date (Date)` as a
column called `INDEX` of type `Date`, so both printed the names in upper case.
"""
import re
from dataclasses import replace
from functools import cache

import pytest
import sqlglot

from sqlalign import identifiercase
from sqlalign.casing import parse_dialect
from sqlalign.formatter import format_sql
from sqlalign.keywords import KEYWORDS
from sqlalign.style import HOUSE, PRESETS, preset_style

DIALECTS = tuple(sorted(KEYWORDS))
KEYWORD_CASES = ("upper", "lower", "capitalize", "preserve")
# `NOT` there hangs sqlglot's parser.
NEVER = {"Not"}
# Reserved value words (and `AS`): a MERGE column list naming one is passed through.
NOT_IN_MERGE = {"As", "Current_catalog", "Current_date", "Current_schema", "Current_time",
                "Current_timestamp", "Current_user", "Current_user_id", "Default", "False",
                "Localtime", "Localtimestamp", "Null", "Session_user",
                "System_user", "True", "User"}
WORDS = sorted(word.capitalize() for word in set().union(*KEYWORDS.values()))


@cache
def words(statement: str, dialect: str) -> tuple[str, ...]:
    """The keywords sqlglot reads unquoted in `statement`'s `{}`; it passes the others through."""
    def read(word):
        try:
            return sqlglot.parse_one(statement.format(word), read=dialect,
                                     error_level=sqlglot.ErrorLevel.RAISE) is not None
        except sqlglot.errors.SqlglotError:
            return False

    found = tuple(w for w in WORDS if w not in NEVER and read(w))
    assert len(found) > len(WORDS) * 0.7, len(found)
    return found


INSERT = "INSERT INTO t ({}, b) SELECT a FROM u;"
MERGE = "MERGE INTO t USING s ON t.a = s.a WHEN NOT MATCHED THEN INSERT ({}, b) VALUES (s.a);"
INDEX_COLUMN = "CREATE TABLE t (a INT, INDEX ix ({}, a));"
INDEX_NAME = "CREATE TABLE t (a INT, INDEX {} (a));"


def cased(keyword_case: str, preset: str = "house"):
    return replace(preset_style(preset), keyword_case=keyword_case)


def check(sql: str, dialect: str, style, fragments: list[str]) -> None:
    """The statement lays out, holds each fragment as written and is a fixed point."""
    result = format_sql(sql, dialect, style)
    assert not result.declines, result.declines
    flat = re.sub(r"\s*,\s*", ", ", " ".join(result.text.split())).replace("( ", "(")
    for fragment in fragments:
        assert fragment in flat, fragment
    assert format_sql(result.text, dialect, style).text == result.text


def listed(names) -> str:
    return f"({', '.join(names)}"


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("dialect", DIALECTS)
def test_every_keyword_as_an_insert_column(dialect, keyword_case):
    names = words(INSERT, dialect)
    check(f"INSERT INTO t ({', '.join(names)}) SELECT a FROM u;", dialect, cased(keyword_case),
          [listed(names)])


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("dialect", DIALECTS)
def test_every_keyword_as_a_merge_insert_column(dialect, keyword_case):
    names = [w for w in words(MERGE, dialect) if w not in NOT_IN_MERGE]
    check("MERGE INTO t USING s ON t.a = s.a WHEN NOT MATCHED THEN INSERT "
          f"({', '.join(names)}) VALUES (s.a);", dialect, cased(keyword_case), [listed(names)])


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_every_keyword_as_an_inline_index_column(keyword_case):
    names = words(INDEX_COLUMN, "tsql")
    check(f"CREATE TABLE t (a INT, INDEX ix ({', '.join(names)}));", "tsql", cased(keyword_case),
          [listed(names)])


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_every_keyword_as_an_inline_index_name(keyword_case):
    names = words(INDEX_NAME, "tsql")
    items = ", ".join(f"INDEX {w} (a)" for w in names)
    check(f"CREATE TABLE t (a INT, {items});", "tsql", cased(keyword_case),
          [f" {w} (a)" for w in names])


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("preset", PRESETS)
@pytest.mark.parametrize(("sql", "names", "dialect"), [
    *[("INSERT INTO t (Exclude, Date, Filter) SELECT a, b, c FROM u;", "(Exclude, Date, Filter)", d)
      for d in DIALECTS],
    ("CREATE TABLE t (Date INT, INDEX Date (Date, Exclude));", " Date (Date, Exclude)", "tsql"),
])
def test_every_preset(sql, names, dialect, preset, keyword_case):
    check(sql, dialect, cased(keyword_case, preset), [names])


def test_inline_index_repro():
    out = format_sql("CREATE TABLE t (Date INT, INDEX Date (Date));", "tsql", HOUSE).text
    assert out == "CREATE TABLE t (\n    Date INT\n  , INDEX Date (Date)\n);"


def test_table_variable_inline_index():
    out = format_sql("DECLARE @t TABLE (a INT, INDEX Date (Date));", "tsql", HOUSE).text
    assert out == "DECLARE @t TABLE (a INT, INDEX Date (Date));"


def test_insert_repro():
    sql = "INSERT INTO t (exclude, b) SELECT exclude, b FROM u;"
    out = format_sql(sql, "postgres", HOUSE).text
    assert out == "INSERT INTO t (exclude, b)\nSELECT exclude\n     , b\nFROM u;"


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("dialect", DIALECTS)
def test_unique_constraint_column(dialect, keyword_case):
    check("CREATE TABLE t (a INT, UNIQUE (Exclude));", dialect, cased(keyword_case),
          ["(Exclude)"])


@pytest.mark.parametrize("dialect", [d for d in DIALECTS if d in identifiercase.FOLDS])
def test_identifier_case_folds_a_keyword_named_column(dialect):
    case = identifiercase.FOLDS[dialect]
    style = replace(HOUSE, identifier_case=case)
    out = format_sql("INSERT INTO t (Exclude, Unique) VALUES (1, 2);", dialect, style).text
    assert f"({identifiercase.fold('exclude', case)}, {identifiercase.fold('unique', case)})" \
        in out


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("sql", [
    "INSERT INTO t (SELECT a FROM u);",
    "INSERT INTO t VALUES (1);",
    "INSERT INTO t (a) SELECT a FROM u;",
])
def test_insert_without_a_name_list_still_lays_out(sql, keyword_case):
    result = format_sql(sql, "postgres", replace(HOUSE, keyword_case=keyword_case))
    assert not result.declines, result.declines


@pytest.mark.parametrize(("sql", "dialect", "names"), [
    ("CREATE TABLE t (a INT, UNIQUE (lower(a)));", "postgres", "(LOWER(a))"),
    ('INSERT INTO t ("Order", b) VALUES (1, 2);', "postgres", '("Order", b)'),
    ("INSERT INTO t ([Order], b) VALUES (1, 2);", "tsql", "([Order], b)"),
])
def test_a_column_that_is_not_one_bare_word_still_lays_out(sql, dialect, names):
    check(sql, dialect, HOUSE, [names])


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("index", [
    "INDEX Date (Date) WITH (FILLFACTOR = 80)",
    "INDEX Date NONCLUSTERED (Date)",
    "INDEX Date UNIQUE CLUSTERED (Date DESC) WITH (FILLFACTOR = 80) ON [PRIMARY]",
    "INDEX Date UNIQUE NONCLUSTERED (Date ASC, a DESC)",
    'INDEX Date (a, "Date")',
    "INDEX Date (a, [Date])",
    "INDEX Date (Date) ON [PRIMARY]",
])
def test_every_form_of_inline_index(index, keyword_case):
    result = format_sql(f"CREATE TABLE t (a INT, {index});", "tsql", cased(keyword_case))
    assert not result.declines, result.declines
    assert index.casefold() in result.text.casefold()
    assert len(re.findall("Date", result.text)) == index.count("Date")
    assert format_sql(result.text, "tsql", cased(keyword_case)).text == result.text


def test_two_inline_indexes_of_different_forms_are_written_alike():
    sql = ("CREATE TABLE t (a INT, b INT, INDEX ix_a (a), "
           "INDEX ix_b (b) WITH (DATA_COMPRESSION = ROW));")
    assert format_sql(sql, "tsql", HOUSE).text == (
        "CREATE TABLE t (\n    a INT\n  , b INT\n  , INDEX ix_a (a)\n"
        "  , INDEX ix_b (b) WITH (DATA_COMPRESSION = ROW)\n);")


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
def test_insert_of_a_table_query_is_declined_as_before(dialect):
    """sqlglot 30.40 reads `(TABLE u)` as a query, not a column list."""
    if not hasattr(sqlglot.parser.Parser, "_is_table_query"):
        pytest.skip("this sqlglot has no TABLE query")
    result = format_sql("INSERT INTO t (TABLE u);", dialect, HOUSE)
    assert [d.reason for d in result.declines] == ["layout abandoned: TABLE would be respelt"]


@pytest.mark.parametrize(("sql", "dialect", "names"), [
    # The partition scheme's column is a name; the table's items and `UNIQUE CLUSTERED` are not.
    ("CREATE TABLE t (a INT, UNIQUE CLUSTERED (a)) ON ps (exclude)", "tsql", ["exclude"]),
    # The `INSERT` list and the `TRANSFORM` output list, not `TRANSFORM`'s arguments.
    ("INSERT INTO t (a, b) SELECT TRANSFORM (x, y) USING 'cat' AS (exclude, d) FROM u",
     "databricks", ["a", "b", "exclude", "d"]),
])
def test_only_a_column_list_is_read_as_names(sql, dialect, names, monkeypatch):
    """Which words the parser takes as names; what these statements print is another matter."""
    parser = type(parse_dialect(dialect).parser())
    read = parser._parse_listed_name
    taken = []

    def spy(self):
        found = read(self)
        taken.extend([found.this] if found else [])
        return found

    monkeypatch.setattr(parser, "_parse_listed_name", spy)
    sqlglot.parse_one(sql, read=parse_dialect(dialect))
    assert taken == names


@pytest.mark.parametrize("item", ["1", "'a'"])
def test_an_inline_index_column_is_a_name(item):
    """A list holding anything else is left to sqlglot."""
    tree = sqlglot.parse_one(f"CREATE TABLE t (a INT, INDEX ix ({item}))",
                             read=parse_dialect("tsql"))
    assert not list(tree.find_all(sqlglot.exp.IndexColumnConstraint))
