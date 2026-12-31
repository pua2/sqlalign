"""#417 (1.8): cursor declarations and `EXECUTE IMMEDIATE` in a routine body were cased on their
first word only, or not at all, with nothing said.

`CURSOR`, `FOR`, `IS`, `SCROLL`, `NO SCROLL`, `IMMEDIATE` and the cursor's query follow the
keyword case; names keep theirs; a shape the reader has no grammar for stays as written and is
declined by name. The string of an `EXECUTE IMMEDIATE` is never touched.
"""
import re

import pytest
from test_internal_errors_396 import words

from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, preset_style

CASES = ["upper", "lower", "capitalize", "preserve"]
EVERY = [(name, case) for name in sorted(PRESETS) for case in CASES]
ON = {"format_script_bodies": True}


def run(sql: str, dialect: str, name: str = "house", case: str = "upper"):
    style = preset_style(name, keyword_case=case, **ON)
    result = format_sql(sql, dialect, style)
    assert not [d for d in result.declines if d.kind in ("error", "safety")], result.warnings
    assert format_sql(result.text, dialect, style).text == result.text, "not idempotent"
    assert words(result.text) == words(sql), "a word was added, dropped or moved"
    return result


def pg(declarations: str, body: str = "x := 1;") -> str:
    return (f"create function f() returns void as $$ declare {declarations} "
            f"begin {body} end $$ language plpgsql;")


def sf(body: str, declarations: str = "") -> str:
    head = f"declare {declarations} " if declarations else ""
    return (f"create procedure p() returns int language sql as $$ {head}begin {body} "
            "return 1; end; $$;")


def dbx(body: str) -> str:
    return f"begin {body} end;"


def in_case(row: str, keywords: str, case: str) -> str:
    """`row`, written lower case, with `keywords` (space separated) in `case`."""
    fold = {"upper": str.upper, "lower": str.lower, "capitalize": str.capitalize,
            "preserve": str}[case]
    wanted = set(keywords.split())
    return re.sub(r"(?<![\w$:'])[A-Za-z_]+(?![\w'])",
                  lambda m: fold(m.group()) if m.group() in wanted else m.group(), row)


# (dialect, script, the row as written, its keywords)
ROWS = [
    ("postgres", pg("c cursor (k int) for select a from t where b = k;"),
     "c cursor (k int) for select a from t where b = k;",
     "cursor int for select from where"),
    ("postgres", pg("d cursor is select 1;"), "d cursor is select 1;", "cursor is select"),
    ("postgres", pg("e scroll cursor for select Name from Tab;"),
     "e scroll cursor for select Name from Tab;", "scroll cursor for select from"),
    ("postgres", pg("g no scroll cursor for select a from t;"),
     "g no scroll cursor for select a from t;", "no scroll cursor for select from"),
    ("redshift", "create procedure f() as $$ declare c cursor for select a from t; begin "
     "x := 1; end $$ language plpgsql;", "c cursor for select a from t;",
     "cursor for select from"),
    ("snowflake", sf("let c cursor for select a from t;"), "let c cursor for select a from t;",
     "let cursor for select from"),
    ("snowflake", sf("let d cursor for Res;"), "let d cursor for Res;", "let cursor for"),
    ("snowflake", sf("", "c1 cursor for select Name from t where x = ?;"),
     "c1 cursor for select Name from t where x = ?;", "cursor for select from where"),
    ("databricks", dbx("declare c cursor for select a from t;"),
     "declare c cursor for select a from t;", "declare cursor for select from"),
    ("snowflake", sf("execute immediate 'select a from t';"),
     "execute immediate 'select a from t';", "execute immediate"),
    ("snowflake", sf("execute immediate :Q using (a, b);"),
     "execute immediate :Q using (a, b);", "execute immediate using"),
    ("snowflake", sf("execute immediate $q;"), "execute immediate $q;", "execute immediate"),
    ("databricks", dbx("execute immediate 'select 1';"), "execute immediate 'select 1';",
     "execute immediate"),
    ("databricks", dbx("execute immediate Stmt into v using 1 as x;"),
     "execute immediate Stmt into v using 1 as x;", "execute immediate into using as"),
    ("postgres", pg("y int;", "execute immediate 'select 1';"), "execute immediate 'select 1';",
     "execute immediate"),
]


@pytest.mark.parametrize("name, case", EVERY)
@pytest.mark.parametrize("dialect, sql, row, keywords", ROWS,
                         ids=[f"{r[0]}-{r[2]}" for r in ROWS])
def test_cased_whole(dialect, sql, row, keywords, name, case):
    result = run(sql, dialect, name, case)
    assert not result.warnings, result.warnings
    out = " ".join(result.text.split())
    assert in_case(row, keywords, case) in out, result.text


@pytest.mark.parametrize("dialect, sql, row", [
    ("postgres", pg("c insensitive cursor for select 1;"),
     "c insensitive cursor for select 1;"),
    ("databricks", dbx("declare c asensitive cursor for select a from t;"),
     "declare c asensitive cursor for select a from t;"),
    ("databricks", dbx("declare c cursor for select a from t for read only;"),
     "declare c cursor for select a from t for read only;"),
    ("snowflake", sf("let c cursor for execute immediate 'x';"),
     "let c cursor for execute immediate 'x';"),
    ("snowflake", sf("", "r resultset default (execute immediate :q);"),
     "r resultset default (execute immediate :q);"),
])
@pytest.mark.parametrize("case", ["upper", "capitalize"])
def test_unread_is_kept_whole_and_named(dialect, sql, row, case):
    result = run(sql, dialect, case=case)
    assert row in result.text, result.text
    assert [w for w in result.warnings if "in a body not read" in w], result.warnings
    assert any("in a body not read" in d.reason for d in result.declines)


@pytest.mark.parametrize("statement", [
    "immediate := 1;", "execute immediate;", "execute immediate || ' x';",
    "execute immediate using 1;"])
def test_a_variable_called_immediate_keeps_its_name(statement):
    result = run(pg("immediate text;", statement), "postgres")
    assert not result.warnings, result.warnings
    assert "EXECUTE " + statement.split(" ", 1)[1] in result.text.replace("USING", "using") \
        or statement in result.text, result.text


def test_a_variable_in_the_query_keeps_its_name():
    result = run(pg("session int; c cursor for select a from t where b = session;"), "postgres")
    assert "b = session" in result.text, result.text


def test_the_string_is_never_touched():
    result = run(sf("execute immediate 'select a from t where b is null';"), "snowflake")
    assert "'select a from t where b is null'" in result.text


def test_a_variable_called_fetch_in_the_query_keeps_its_name():
    result = run(pg("fetch int; c cursor for select fetch from t;"), "postgres")
    assert "c CURSOR FOR SELECT fetch FROM t;" in result.text, result.text


def test_a_cursor_argument_type_is_left_to_the_cursor_reader_in_lower_case():
    result = run(pg("C CURSOR (K INT, N TEXT) FOR SELECT 1;"), "postgres", case="lower")
    assert "C cursor (K int, N text) for select 1;" in result.text, result.text


@pytest.mark.parametrize("dialect, sql, row", [
    ("postgres", pg("b boolean := Cursor is null; n int := 0;"), "b BOOLEAN := Cursor IS NULL;"),
    ("databricks", dbx("declare v boolean default Cursor is null;"),
     "DECLARE v BOOLEAN DEFAULT Cursor IS NULL;"),
    ("snowflake", sf("let x int := cursor(1);"), "LET x INT := cursor(1);"),
    ("postgres", pg("b boolean = Cursor is null;"), "b BOOLEAN = Cursor IS NULL;"),
    ("postgres", pg("b boolean default Cursor is null;"), "b BOOLEAN DEFAULT Cursor IS NULL;"),
    ("postgres", pg("cursor int := 1; n int := cursor + 1;"), "n INT := cursor + 1;"),
    ("snowflake", sf("", "v int default (select cursor from t);"),
     "v INT DEFAULT (SELECT cursor FROM t);"),
])
def test_cursor_in_a_value_is_a_name(dialect, sql, row):
    result = run(sql, dialect)
    assert not result.warnings, result.warnings
    assert row in result.text, result.text


def test_an_unread_value_naming_cursor_is_not_declined():
    result = run(pg("v int := (select cursor from t for read only);"), "postgres")
    assert not result.warnings, result.warnings


UNREAD = "Rs resultset default (execute immediate :Stmt using (ColA));"


@pytest.mark.parametrize("head, line", [
    (f"declare {UNREAD}\nNum number default 1;", 2),
    (f"declare\n{UNREAD}\nNum number default 1;", 3),
    (f"declare\nNum number default 1;\n\n{UNREAD}", 5),
])
def test_an_unread_declaration_is_named_on_its_own_row_and_kept_under_identifier_case(head, line):
    sql = (f"create procedure P() returns string language sql as $$\n{head}\n"
           "begin\nselect ColB from MyTab where ColC = :Num;\nreturn 'x';\nend $$;")
    style = preset_style("house", format_script_bodies=True, identifier_case="upper")
    result = format_sql(sql, "snowflake", style)
    assert [w.split(":")[0] for w in result.warnings] == [f"line {line}"], result.warnings
    assert UNREAD in result.text, result.text
    assert "SELECT COLB" in result.text, result.text
    assert format_sql(result.text, "snowflake", style).text == result.text
