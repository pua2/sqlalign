"""T-SQL routines that were passed through whole for a small detail are laid out (#496):
a comment after `AS`, a function with no `AS`, a comment before the statement of an `IF`,
`ELSE` or `WHILE` or around `END`, an empty statement, and an `IF` before a statement the
reader does not know."""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import KEYWORD_CASES, PRESETS, preset_style

_BLOCK = "begin\n  select a from t;\nend;\n"


def _format(sql, style=None):
    style = style or preset_style("house")
    result = format_sql(sql, "tsql", style)
    again = format_sql(result.text, "tsql", style)
    assert again.text == result.text
    # Layout, spacing and letter case only.
    assert "".join(result.text.split()).casefold() == "".join(sql.split()).casefold()
    return result


def _laid_out(sql, expected):
    result = _format(sql)
    assert not result.warnings
    assert result.text == expected


@pytest.mark.parametrize("head", ["create", "alter"])
@pytest.mark.parametrize("written,printed", [
    ("-- note\n", "AS -- note\n"),
    ("/* note */\n", "AS /* note */\n"),
    ("/* note */ ", "AS /* note */\n"),
    ("\n-- note\n", "AS\n-- note\n"),
    ("\n/* note */ ", "AS\n/* note */ "),
])
def test_a_comment_after_as(head, written, printed):
    result = _format(f"{head} procedure p as {written}{_BLOCK}")
    assert not result.warnings
    assert result.text == (f"{head.upper()} PROCEDURE p {printed}BEGIN\n  SELECT a\n"
                           "  FROM t;\nEND;\n")


@pytest.mark.parametrize("head", ["create", "alter"])
@pytest.mark.parametrize("sql,expected", [
    ("function f(@a int) returns int\nbegin\n  return @a;\nend;\n",
     "FUNCTION f(@a INT)\nRETURNS INT\nBEGIN\n  RETURN @a;\nEND;\n"),
    ("function f() returns table return (select a from t);\n",
     "FUNCTION f()\nRETURNS TABLE\nRETURN (\n  SELECT a\n  FROM t\n);\n"),
    ("function f() returns table return select a as b from t;\n",
     "FUNCTION f()\nRETURNS TABLE\nRETURN SELECT a AS b FROM t;\n"),
    ("function f() returns @r table (a int) begin\n  return;\nend;\n",
     "FUNCTION f()\nRETURNS @r TABLE (a INT)\nBEGIN\n  RETURN;\nEND;\n"),
    ("function f() returns int with execute as caller begin return 1; end;\n",
     "FUNCTION f()\nRETURNS INT\nWITH EXECUTE AS CALLER\nBEGIN\n  RETURN 1;\nEND;\n"),
    ("function f() returns int -- c\nbegin\n  return 1;\nend;\n",
     "FUNCTION f()\nRETURNS INT -- c\nBEGIN\n  RETURN 1;\nEND;\n"),
])
def test_a_function_without_as_gains_none(head, sql, expected):
    _laid_out(f"{head} {sql}", f"{head.upper()} {expected}")


def test_a_marker_above_the_body_of_a_function_without_as():
    result = _format("create function f() returns int\n-- sqlalign: skip\nbegin\n"
                     "  select  1;\n  return 1;\nend;\n")
    assert "begin\n  select  1;\n  return 1;\nend;\n" in result.text


@pytest.mark.parametrize("sql,expected", [
    ("if @a = 1 /* c */ select 1;", "IF @a = 1 /* c */\n  SELECT 1;"),
    ("if @a = 1 /* c */ /* d */ select 1;", "IF @a = 1 /* c */ /* d */\n  SELECT 1;"),
    ("if @a = 1\n/* c */ select 1;", "IF @a = 1\n  /* c */ SELECT 1;"),
    ("while @a = 1 /* c */ set @a = 2;", "WHILE @a = 1 /* c */\n  SET @a = 2;"),
    ("if @a = 1\n  select 1;\nelse /* c */ select 2;",
     "IF @a = 1\n  SELECT 1;\nELSE /* c */\n  SELECT 2;"),
    ("if @a = 1\n/* c */ begin\n  select 1;\nend;",
     "IF @a = 1\n/* c */ BEGIN\n  SELECT 1;\nEND;"),
    ("if @a = 1 begin\n  select 1;\nend /* c */ else select 2;",
     "IF @a = 1\nBEGIN\n  SELECT 1;\nEND /* c */\nELSE\n  SELECT 2;"),
    ("if @a = 1\n  select 0;\n/* c */ else select 2;",
     "IF @a = 1\n  SELECT 0;\n/* c */\nELSE\n  SELECT 2;"),
    ("begin\n  select 1;\nend /* c */;", "BEGIN\n  SELECT 1;\nEND /* c */;"),
])
def test_a_comment_around_a_body_or_end(sql, expected):
    _laid_out(f"create procedure p as\n{sql}\n", f"CREATE PROCEDURE p AS\n{expected}\n")


@pytest.mark.parametrize("sql,expected", [
    ("begin\n  /* d */ /* e */ set @a = 1;\nend;", "BEGIN\n  /* d */ /* e */ SET @a = 1;\nEND;"),
    ("if @a = 1\n/* d */ /* e */ set @a = 1;", "IF @a = 1\n  /* d */ /* e */ SET @a = 1;"),
])
def test_two_comments_in_front_of_a_statement(sql, expected):
    _laid_out(f"create procedure p as\n{sql}\n", f"CREATE PROCEDURE p AS\n{expected}\n")


def test_a_declined_statement_behind_a_comment_stays_put():
    _format("create procedure p as\nbegin\n  /* z */ select a,\n  b form t;\nend;\n")


@pytest.mark.parametrize("sql,expected", [
    ("select 1;;\nselect 2;", "SELECT 1;\n;\nSELECT 2;"),
    ("select 1;\n;\nselect 2;", "SELECT 1;\n;\nSELECT 2;"),
    (";\nselect 2;", ";\nSELECT 2;"),
    ("select 1;; -- c\nselect 2;", "SELECT 1;\n;-- c\nSELECT 2;"),
    ("select 1; -- c\n;\nselect 2;", "SELECT 1; -- c\n;\nSELECT 2;"),
    ("select 1;;;\nselect 2;", "SELECT 1;\n;;\nSELECT 2;"),
    ("select a from t;;\nselect 2;", "SELECT a\nFROM t;\n;\n\nSELECT 2;"),
])
def test_an_empty_statement(sql, expected):
    _laid_out(f"create procedure p as\nbegin\n{sql}\nend;\n",
              "CREATE PROCEDURE p AS\nBEGIN\n"
              + "".join(f"  {row}".rstrip() + "\n" for row in expected.split("\n")) + "END;\n")


@pytest.mark.parametrize("statement", [
    "get conversation group @g from q;",
    "move conversation @h to @g;",
    "add signature to p by certificate c;",
    "add counter signature to p by certificate c;",
])
def test_an_if_before_a_statement_that_is_not_read(statement):
    result = _format(f"create procedure p as\nif @a = 1 {statement}\n")
    assert result.text == f"CREATE PROCEDURE p AS\nIF @a = 1\n  {statement}\n"
    assert all("IF with no statement" not in w for w in result.warnings)


@pytest.mark.parametrize("case", KEYWORD_CASES)
@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_every_style(preset, case):
    style = preset_style(preset, keyword_case=case)
    for sql in (f"create procedure p as -- n\n{_BLOCK}",
                f"create function f() returns int {_BLOCK}",
                "create procedure p as\nif @a = 1 /* c */ select a, b from t;;\n"):
        assert not _format(sql, style).warnings


@pytest.mark.parametrize("sql,reason", [
    ("create function f() returns int external name a.b.c;\n", "no AS before the body"),
    ("create procedure p as\nbegin try\n  select 1;\nend /* c */ try\nbegin catch\n"
     "  select 2;\nend catch\n", "BEGIN and END of different kinds"),
    ("create procedure p as\nif @a = 1 /* a\n b */ select 1;\n", "comment"),
    ("create procedure p as\nif @a = 1 select 1;;\nelse select 2;\n", "ELSE without an IF"),
    ("create procedure p as\nif @a = 1\n  select 1;\nelse ;\nselect 2;\n", "with no statement"),
    ("create procedure p begin select 1; end;\n", "no AS before the body"),
])
def test_shapes_still_passed_through(sql, reason):
    result = _format(sql)
    assert result.text == sql
    assert any(reason in warning for warning in result.warnings)


@pytest.mark.parametrize("sql,expected", [
    ("begin\n  begin tran;\n  /* c */ exec q\n@a = 1,\n@b = 2;\nend;",
     "BEGIN\n  BEGIN TRAN;\n\n  /* c */\n  EXEC q\n  @a = 1,\n  @b = 2;\nEND;"),
    ("begin\n  begin tran;\n  /* c */ exec q @a = 1 -- t\n;\nend;",
     "BEGIN\n  BEGIN TRAN;\n\n  /* c */\n  EXEC q @a = 1 -- t\n  ;\nEND;"),
    ("begin\n  select 1;\n  /* c */ /* d */\nend;",
     "BEGIN\n  SELECT 1;\n  /* c */\n  /* d */\nEND;"),
    ("begin\n  select 1;\n  /* a\n b */ select a from t;\nend;",
     "BEGIN\n  SELECT 1;\n\n  /* a\n b */\n  SELECT a\n  FROM t;\nEND;"),
])
def test_a_comment_keeps_its_own_row_where_nothing_needs_it_kept(sql, expected):
    _laid_out(f"create procedure p as\n{sql}\n", f"CREATE PROCEDURE p AS\n{expected}\n")


@pytest.mark.parametrize("sql,expected", [
    # A comment before `;;`: the first `;` stays the `END`'s.
    ("create procedure p as\nbegin\n  select 1;\nend /* e */;;\n",
     "CREATE PROCEDURE p AS\nBEGIN\n  SELECT 1;\nEND /* e */;\n;\n"),
    # A kept row elsewhere keeps no other comment from its own row, as a second run would.
    ("create procedure p as\nif @a = 1 /* x */ select 2;\n/* c */ /* d */ begin\n"
     "  select 1;\nend;\n",
     "CREATE PROCEDURE p AS\nIF @a = 1 /* x */\n  SELECT 2;\n/* c */\n/* d */\nBEGIN\n"
     "  SELECT 1;\nEND;\n"),
    ("create procedure p as -- n\nselect 1;; -- c\nselect 2;\n",
     "CREATE PROCEDURE p AS -- n\nSELECT 1;\n; -- c\nSELECT 2;\n"),
])
def test_what_the_second_way_leaves_is_stable(sql, expected):
    _laid_out(sql, expected)


def test_two_comments_on_a_row_stay_there_where_the_end_needs_the_second_way():
    _laid_out("create procedure p as\nbegin\n  /* c */ /* d */\nend /* e */;\n",
              "CREATE PROCEDURE p AS\nBEGIN\n  /* c */ /* d */\nEND /* e */;\n")
