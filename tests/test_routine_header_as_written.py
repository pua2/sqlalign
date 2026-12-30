"""A `$$` routine's header is printed as it was written (#333).

Until 1.8 the header was rebuilt from the parse, so it was rewritten: a comment in it
changed marker and spacing (`--first` became `/* first */`), the properties were put in
one fixed order whatever order the author used, and a `;` was added to the last
statement of a `LANGUAGE sql` body and to a `CREATE FUNCTION` with none. sqlalign changes
layout, spacing and letter case, never which words or punctuation are written or their
order, so each of those is now as written. (sqlfluff's CV06 is the rule that requires a
terminator.)
"""
import pytest
from test_no_rewrite import PRESET_STYLES, first_difference

from sqlalign.equality import comment_text
from sqlalign.formatter import file_opaque_equal, format_sql
from sqlalign.style import Style

BODY = "$$ begin return 1; end; $$"
LAID_OUT = "$$\nBEGIN\n  RETURN 1;\nEND;\n$$"


def fmt(sql, dialect="postgres", style=None):
    result = format_sql(sql, dialect, style) if style else format_sql(sql, dialect)
    assert not result.declines, [d.reason for d in result.declines]
    return result.text


# ---- the properties keep the order they were written in -----------------------------------

@pytest.mark.parametrize(("written", "before", "after"), [
    (f"returns int stable language plpgsql as {BODY};",
     "RETURNS INT\nSTABLE\nLANGUAGE plpgsql\nAS ", ";"),
    (f"language plpgsql returns int as {BODY};", "LANGUAGE plpgsql\nRETURNS INT\nAS ", ";"),
    (f"stable returns int language plpgsql as {BODY};",
     "STABLE\nRETURNS INT\nLANGUAGE plpgsql\nAS ", ";"),
    (f"security definer language plpgsql immutable as {BODY};",
     "SECURITY DEFINER\nLANGUAGE plpgsql\nIMMUTABLE\nAS ", ";"),
    (f"as {BODY} immutable language plpgsql security definer;",
     "AS ", "\nIMMUTABLE\nLANGUAGE plpgsql\nSECURITY DEFINER;"),
    (f"returns int as {BODY} language plpgsql stable;",
     "RETURNS INT\nAS ", "\nLANGUAGE plpgsql\nSTABLE;"),
    (f"language plpgsql as {BODY} returns int;", "LANGUAGE plpgsql\nAS ", "\nRETURNS INT;"),
])
def test_the_properties_are_printed_in_the_order_written(written, before, after):
    assert fmt(f"create function f(a int) {written}") == (
        f"CREATE FUNCTION f(a INT)\n{before}{LAID_OUT}{after}")


def test_a_function_named_like_a_property_does_not_move_it():
    out = fmt(f"create function stable(language int) language plpgsql returns int as {BODY};")
    assert out.startswith("CREATE FUNCTION stable(language INT)\nLANGUAGE plpgsql\nRETURNS INT\n")


def test_redshift_nonatomic_stays_after_the_parameters():
    out = fmt(f"create or replace procedure p(a inout int) nonatomic as {BODY} language plpgsql;",
              "redshift")
    assert out.startswith("CREATE OR REPLACE PROCEDURE p(a INOUT INT)\nNONATOMIC\nAS $$")
    assert out.endswith("$$\nLANGUAGE plpgsql;")


# ---- a terminator is printed only where one was written -----------------------------------

@pytest.mark.parametrize(("written", "expected"), [
    ("create function f() returns int as $$ select 1 $$ language sql;",
     "CREATE FUNCTION f()\nRETURNS INT\nAS $$\n  SELECT 1\n$$\nLANGUAGE sql;"),
    ("create function f() returns int as $$ select 1; $$ language sql;",
     "CREATE FUNCTION f()\nRETURNS INT\nAS $$\n  SELECT 1;\n$$\nLANGUAGE sql;"),
    ("create function f() returns int as $$ select 1; select 2 $$ language sql;",
     "CREATE FUNCTION f()\nRETURNS INT\nAS $$\n  SELECT 1;\n  SELECT 2\n$$\nLANGUAGE sql;"),
    ("create function f() returns int as $$ select 1; $$ language sql",
     "CREATE FUNCTION f()\nRETURNS INT\nAS $$\n  SELECT 1;\n$$\nLANGUAGE sql"),
    ("create function f() returns int as $$ select 1 $$ language sql",
     "CREATE FUNCTION f()\nRETURNS INT\nAS $$\n  SELECT 1\n$$\nLANGUAGE sql"),
    ("create function f() returns int language sql as $$ select 1 $$",
     "CREATE FUNCTION f()\nRETURNS INT\nLANGUAGE sql\nAS $$\n  SELECT 1\n$$"),
])
def test_no_terminator_is_added(written, expected):
    assert fmt(written) == expected


def test_a_terminated_statement_in_a_plpgsql_body_keeps_its_terminator():
    out = fmt("create function f() returns int language plpgsql as $$ begin "
              "insert into t select 1; return 1; end; $$;")
    assert "INSERT INTO t\n  SELECT 1;" in out and "RETURN 1;" in out


def test_a_commented_statement_is_not_terminated_into_its_comment():
    assert "SELECT 1 -- why\n$s$" in fmt(
        "create function f() returns int as $s$\nselect 1 -- why\n$s$ language sql;")


# ---- a comment in the header comes back byte for byte -------------------------------------

HEADERS = [
    ("create or replace procedure p(\n  a int --first\n  , b int\n) as $$ begin null; end; $$ "
     "language plpgsql;", ["--first"]),
    ("create function f(a int /*x*/, b int) returns int language plpgsql as " + BODY + ";",
     ["/*x*/"]),
    ("create function f(a int) --after paren\nreturns int language plpgsql as " + BODY + ";",
     ["--after paren"]),
    ("create function f(a int /*  two  spaces  */) returns int language plpgsql as " + BODY + ";",
     ["/*  two  spaces  */"]),
    ("create function f(a int) returns int /*a*/ language plpgsql /*b*/ as " + BODY + ";",
     ["/*a*/", "/*b*/"]),
    ("create function f(a int) returns int as " + BODY + " language plpgsql; -- done",
     ["-- done"]),
    ("create function f(a int) returns int as " + BODY + " /* last */ language plpgsql;",
     ["/* last */"]),
]


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
@pytest.mark.parametrize(("source", "comments"), HEADERS)
@pytest.mark.parametrize("label", sorted(PRESET_STYLES))
def test_a_header_comment_is_as_written_under_every_preset(source, comments, dialect, label):
    result = format_sql(source, dialect, PRESET_STYLES[label])
    assert comment_text(result.text, dialect) == comments, result.text
    assert first_difference(source, result.text, dialect) is None, result.text


def test_a_commented_header_is_cased_and_its_body_is_laid_out():
    out = fmt(HEADERS[0][0])
    assert out == ("CREATE OR REPLACE PROCEDURE p(\n  a INT --first\n  , b INT\n) AS $$\n"
                   "BEGIN\n  NULL;\nEND;\n$$ LANGUAGE plpgsql;")
    assert fmt(out) == out


def test_a_commented_header_in_lower_case():
    out = fmt(HEADERS[1][0], style=Style(keyword_case="lower"))
    assert out.startswith("create function f(a int /*x*/, b int) returns int language plpgsql "
                          "as $$\nbegin\n  return 1;\nend;\n$$;")


def test_a_commented_header_keeps_the_case_of_its_names():
    out = fmt("create function Mixed_Case(Arg int /* Note */) returns int language plpgsql "
              "as " + BODY + ";")
    assert "Mixed_Case(Arg INT /* Note */)" in out


# ---- the guards compare a comment with its marker -----------------------------------------

@pytest.mark.parametrize(("before", "after"), [
    ("select 1 --x", "select 1 /* x */"),
    ("select 1 /*x*/", "select 1 /* x */"),
    ("create function f(a int --first\n) returns int as $$ select 1 $$ language sql;",
     "create function f(a int /* first */) returns int as $$ select 1 $$ language sql;"),
    ("create function f() returns int as $$ select 1 --why\n$$ language sql;",
     "create function f() returns int as $$ select 1 /* why */\n$$ language sql;"),
])
def test_the_file_check_refuses_a_comment_with_another_marker(before, after):
    assert not file_opaque_equal(before, after, "postgres")


def test_a_comment_rewritten_by_the_layout_declines_the_statement(monkeypatch):
    """A layout that rewrote a header comment is caught, whatever the layout: the
    statement is passed through as written."""
    from sqlalign import plpgsql
    real = plpgsql.format_create

    def rewriting(*args, **kwargs):
        text, report = real(*args, **kwargs)
        return text.replace("--first", "/* first */"), report

    monkeypatch.setattr(plpgsql, "format_create", rewriting)
    result = format_sql(HEADERS[0][0], "postgres")
    assert result.text == HEADERS[0][0]
    assert len(result.declines) == 1
