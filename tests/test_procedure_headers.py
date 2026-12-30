"""Procedure header properties and multi-entry DECLARE.

A property that says how a function runs (`STABLE`, `SECURITY DEFINER`, T-SQL
`WITH EXECUTE AS`) or a DECLARE section with more than one variable declined
the whole procedure, body and all.
"""
import pytest

from sqlalign.formatter import format_sql


def fmt(sql, dialect="postgres"):
    result = format_sql(sql, dialect)
    assert result.declines == (), result.warnings
    assert set(result.outcomes) <= {"formatted", "cased", "unchanged"}
    assert format_sql(result.text, dialect).text == result.text, "not idempotent"
    return result.text


@pytest.mark.parametrize(("props", "lines"), [
    ("stable", "STABLE"),
    ("immutable security definer", "IMMUTABLE\nSECURITY DEFINER"),
    ("volatile security invoker", "VOLATILE\nSECURITY INVOKER"),
])
def test_function_properties_follow_language(props, lines):
    out = fmt(f"create function f() returns int language plpgsql {props} as $$"
              " begin return 1; end $$;\n")
    assert f"LANGUAGE plpgsql\n{lines}\nAS $$" in out


def test_several_declarations_are_a_block():
    out = fmt("create function f() returns int language plpgsql as $$\ndeclare\n  a int;\n"
              "  -- the label\n  b text := 'x'; -- trailing\nbegin\n  return 1;\nend;\n$$;\n")
    assert "DECLARE\n  a INT;\n  -- the label\n  b TEXT := 'x'; -- trailing\n" in out


def test_one_declaration_takes_a_row_under_declare():
    out = fmt("create function f() returns int language plpgsql as $$\ndeclare n int;\n"
              "begin\n  return n;\nend;\n$$;\n")
    assert "DECLARE\n  n INT;" in out


def test_tsql_procedure_options_and_or_alter():
    out = fmt("CREATE OR ALTER PROCEDURE dbo.p @a INT WITH EXECUTE AS OWNER, RECOMPILE AS\n"
              "BEGIN\n  SELECT @a;\nEND\n", "tsql")
    assert out.startswith("CREATE OR ALTER PROCEDURE dbo.p @a INT\n"
                          "WITH EXECUTE AS OWNER, RECOMPILE AS\nBEGIN\n")


def test_tsql_as_stays_on_the_line_it_was_written_on():
    own = fmt("CREATE PROCEDURE dbo.p @a INT\nAS\nBEGIN\n  select @a, b from t;\nEND\n", "tsql")
    assert own.startswith("CREATE PROCEDURE dbo.p @a INT\nAS\nBEGIN\n")
    same = fmt("CREATE PROCEDURE dbo.p @a INT AS\nBEGIN\n  select @a, b from t;\nEND\n", "tsql")
    assert same.startswith("CREATE PROCEDURE dbo.p @a INT AS\nBEGIN\n")


def test_tsql_proc_keeps_the_spelling_the_author_wrote():
    assert fmt("create proc dbo.p as select 1", "tsql").startswith("CREATE PROC dbo.p AS\n")
    assert fmt("create procedure dbo.p as select 1", "tsql").startswith(
        "CREATE PROCEDURE dbo.p AS\n")


def test_a_comment_above_begin_stays_above_begin():
    out = fmt("create function f() returns int language plpgsql as $$\ndeclare\n  x int;\n"
              "  -- c\nbegin\n  return 1;\nend;\n$$;\n")
    assert "DECLARE\n  x INT;\n-- c\nBEGIN\n" in out
