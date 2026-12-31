"""`identifier_case` in a routine's `$$` body (#420, #429): one case for every name, in the
declaration, the targets and the expressions, and no name declines the whole routine."""
from __future__ import annotations

import re
from dataclasses import replace

import pytest
import sqlglot

from sqlalign import formatter, scripting, tokenguard
from sqlalign.formatter import format_sql
from sqlalign.layout import Unsupported
from sqlalign.style import Style, preset_style

PRESETS = ("compact", "dbt", "gitlab", "house", "river", "trailing")
KEYWORD_CASES = ("upper", "lower", "capitalize", "preserve")
FOLDING = ("postgres", "redshift")


def run(sql, dialect="postgres", preset="house", **settings):
    style = replace(preset_style(preset), identifier_case="lower", **settings)
    out = format_sql(sql, dialect, style)
    assert format_sql(out.text, dialect, style).text == out.text
    return out


def proc(body, declare="Foo int; Bar int;"):
    return (f"create procedure p(Pa int) as $$ declare {declare} begin {body} end; $$ "
            "language plpgsql;")


# Every way #420 and #429 name a variable or a relation.
STATEMENTS = (
    "select 1 into Foo;",
    "select 1, 2 into Foo, Bar;",
    "select 1 into strict Foo;",
    "select 1 into Foo from Tab;",
    "select Foo into Bar from Tab;",
    "select A into Bar from Foo;",
    "fetch next from Cur into Foo, Bar;",
    "execute 'select 1' into Foo;",
    "Foo := 1; Bar := Foo + Pa;",
    "if exists (select 1 from Tab where Id = Foo) then Bar := 1; end if;",
    "for Bar in select Id from Tab loop Foo := Bar; end loop;",
    "return query select Foo;",
    "raise notice 'Foo %', Foo;",
    "insert into Tab (A) values (Foo); update Tab set A = Foo where B = Bar;",
)

# What a body may still write with a capital: its strings and its comments.
_QUOTED = re.compile(r"'[^']*'|--[^\n]*|/\*.*?\*/", re.DOTALL)


def body_words(text):
    body = _QUOTED.sub(" ", text.split("$$")[1])
    return set(re.findall(r"[A-Za-z_]\w*", body))


@pytest.mark.parametrize("statement", STATEMENTS)
@pytest.mark.parametrize("dialect", FOLDING)
def test_420_a_name_has_one_case_everywhere(dialect, statement):
    out = run(proc(statement), dialect)
    assert not out.declines, out.declines
    assert not {"Foo", "Bar", "Tab", "Pa", "Cur", "Id"} & body_words(out.text), out.text


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("preset", PRESETS)
@pytest.mark.parametrize("dialect", FOLDING)
def test_420_every_preset_and_keyword_case(dialect, preset, keyword_case):
    out = run(proc(" ".join(STATEMENTS)), dialect, preset, keyword_case=keyword_case)
    assert not out.declines, out.declines
    assert not {"Foo", "Bar", "Tab", "Pa", "Cur", "Id"} & body_words(out.text), out.text


@pytest.mark.parametrize("sql", (
    "create function f() returns void as $$ declare b int; begin select Foo into b from t; "
    "end $$ language plpgsql;",
    "create function f() returns void as $$ declare b int; begin select a into b from Foo; "
    "end $$ language plpgsql;",
    "create function f() returns int as $$ select Foo from T $$ language sql;",
))
def test_429_a_capitalized_body_name_lays_the_function_out(sql):
    out = run(sql)
    assert not out.declines, out.declines
    assert "foo" in out.text and "Foo" not in out.text


@pytest.mark.parametrize("sql", (
    "do $$ declare Foo int; begin select 1 into Foo; select A into Foo from Tab; end $$;",
))
def test_429_a_do_block_folds_too(sql):
    out = run(sql, format_script_bodies=True)
    assert not out.declines, out.declines
    assert not {"Foo", "Tab", "A"} & body_words(out.text), out.text


def test_a_snowflake_scripting_block_folds_up_and_a_path_key_stays():
    sql = ("execute immediate $$ declare Foo int; begin select a into :Foo from t; "
           "select v:Name into :Foo from t; return Foo; end $$;")
    style = Style(identifier_case="upper", format_script_bodies=True)
    out = format_sql(sql, "snowflake", style)
    assert not out.declines, out.declines
    assert "FOO INT" in out.text and ":FOO" in out.text and "RETURN FOO" in out.text
    assert ":Name" in out.text, out.text
    assert format_sql(out.text, "snowflake", style).text == out.text


def test_a_type_a_call_and_a_quoted_name_keep_their_case():
    out = run(proc('X My_Type; perform Do_It("Mixed", cast(Foo as My_Type)); '
                   "Foo := Foo::My_Type;".replace("X My_Type; ", ""),
                   declare="Foo int; X My_Type; Y Tab.Col%TYPE;"))
    assert not out.declines, out.declines
    for kept in ("x My_Type", "Do_It(", '"Mixed"', "::My_Type", "tab.col%"):
        assert kept in out.text, (kept, out.text)


@pytest.mark.parametrize("statement", (
    "\n-- sqlalign: skip\n Select Foo From Tab;\n",
    "Select Foo from Tab where exists (select 1 from T for update of T nowait) and ??? ;",
))
def test_a_statement_kept_as_written_keeps_its_names(statement):
    out = run(proc(statement + " Bar := 1;"))
    assert "Foo" in out.text and "bar := 1;" in out.text, (out.text, out.declines)


def test_preserve_leaves_a_body_as_it_was():
    out = format_sql(proc("select 1 into Foo;"), "postgres", Style())
    assert "INTO Foo" in out.text and "Foo INT" in out.text


def test_a_language_that_is_not_sql_is_not_touched():
    sql = "create function f() returns void as $$ return Foo $$ language plpythonu;"
    assert format_sql(sql, "postgres", Style(identifier_case="lower")).text == sql


def test_a_colon_word_the_body_does_not_declare_is_not_a_variable():
    sql = "execute immediate $$ declare Foo int; begin return :Foo + :Elsewhere; end $$;"
    out = format_sql(sql, "snowflake", Style(identifier_case="upper", format_script_bodies=True))
    assert ":FOO" in out.text and ":Elsewhere" in out.text, (out.text, out.declines)


@pytest.mark.parametrize("statement", (
    "if exists (select Option from Tab) then Bar := 1; end if;",
    "for Bar in select Option from Tab loop Foo := Bar; end loop;",
))
def test_a_name_spelled_like_a_keyword_in_a_query_inside_a_clause(statement):
    out = run(proc(statement))
    assert not out.declines, out.declines
    assert "option" in out.text and "Option" not in out.text, out.text


def test_a_statement_with_a_comment_the_layout_cannot_place_keeps_its_names():
    out = run(proc("raise notice /* c */ '%', Foo; Bar := 1;"))
    assert out.declines, out.text
    assert "'%', Foo" in out.text and "bar := 1;" in out.text, out.text


def test_a_statement_the_engine_declines_keeps_its_names(monkeypatch):
    # No statement is known to be declined alone inside a body, so one is made to be.
    real = formatter._format_statement

    def decline(stmt, *args):
        if "Kept" in stmt and "$$" not in stmt:
            raise Unsupported("made to decline")
        return real(stmt, *args)

    monkeypatch.setattr(formatter, "_format_statement", decline)
    out = run(proc("select Kept from Tab; Bar := 1;"))
    assert [d.reason for d in out.declines] == ["made to decline"], out.declines
    assert "select Kept from Tab" in out.text and "bar := 1;" in out.text, out.text


def snowflake(body, declare="v variant; w int;"):
    style = Style(identifier_case="upper", format_script_bodies=True)
    out = format_sql(f"execute immediate $$ declare {declare} begin {body} end; $$;",
                     "snowflake", style)
    assert format_sql(out.text, "snowflake", style).text == out.text
    return out


@pytest.mark.parametrize("body,kept", (
    ("return v:info.code;", "V:info.code"),
    ("return v[0].name;", "V[0].name"),
    ("IF (v:info.status = 'ok') THEN return 1; END IF;", "V:info.status"),
    ("v := v['a'].Code;", "V['a'].Code"),
    ("w := v:a[0].B:c.d;", "V:a[0].B:c.d"),
    ("return (select v:a.b[0].c from t);", "V:a.b[0].c"),
    ("return parse_json(v):Info.Code;", ":Info.Code"),
))
def test_no_key_of_a_snowflake_path_is_folded(body, kept):
    out = snowflake(body)
    assert not out.declines and kept in out.text, (out.text, out.declines)


def test_a_path_key_at_the_top_level_keeps_its_case_after_a_bracket():
    out = format_sql("select v['a'].Code, v:Info.Code from t", "snowflake",
                     Style(identifier_case="upper"))
    assert "V['a'].Code" in out.text and "V:Info.Code" in out.text, out.text


def test_a_let_variable_is_one_case_after_its_colon():
    out = snowflake("let bar varchar := 'x'; return :bar;")
    assert "LET BAR" in out.text and ":BAR" in out.text, (out.text, out.declines)


@pytest.mark.parametrize("statement", (
    "return w::Sch.My_Type;",
    "x := cast(w as Sch.My_Type); return (select 1 as Foo);",
))
def test_a_dotted_type_keeps_its_case_in_a_body(statement):
    out = run(proc(statement))
    assert out.text.startswith("CREATE PROCEDURE p(pa INT)"), (out.text, out.declines)
    assert "Sch.My_Type" in out.text, (out.text, out.declines)


# Variables spelled like keywords: one case, a fixed point, and nothing declined.
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("dialect", FOLDING)
@pytest.mark.parametrize("name", ("fEtch", "oPen", "cLose", "rAise", "eXit", "vAlue", "tYpe"))
def test_a_variable_spelled_like_a_keyword_has_one_case(dialect, keyword_case, name):
    sql = (f"create function f() returns int as $$ declare {name} int; begin {name} := 1; "
           f"select 1 into {name}; return {name}; end $$ language plpgsql;")
    out = run(sql, dialect, keyword_case=keyword_case)
    assert not out.declines, out.declines
    assert name not in out.text and len(re.findall(rf"\b{name.lower()}\b", out.text)) == 4, out.text


@pytest.mark.parametrize("name", ("lOcaltime", "tRue"))
def test_a_variable_the_parse_reads_as_a_word_is_folded_in_a_parsed_statement(name):
    out = run(proc(f"select a into Foo from t where b = {name};", declare=f"{name} int;"))
    assert not out.declines and name not in out.text, (out.text, out.declines)


def guard(sql, after, **settings):
    style = Style(identifier_case="lower", **settings)
    return tokenguard.first_change(sql, after, "postgres", style,
                                   sqlglot.parse(sql, read="postgres"))


@pytest.mark.parametrize("sql", (
    "create function f() returns void as $$ return Foo $$ language plpython3u;",
    "create function f() returns void as $$ begin\n-- sqlalign: skip\nselect Foo;\nend $$ "
    "language plpgsql;",
))
def test_the_guard_refuses_a_fold_where_nothing_was_laid_out(sql):
    assert guard(sql, sql.replace("Foo", "foo")) is not None


@pytest.mark.parametrize("body,word", (
    ("return :Foo;", "Foo"),
    ("return a::Sch.Foo;", "Foo"),
    ("return Foo(1);", "Foo"),
    ("Return 1;", "Return"),
))
def test_the_guard_refuses_a_word_of_a_body_that_is_no_name(body, word):
    sql = f"create function f() returns int as $$ begin {body} end $$ language plpgsql;"
    assert guard(sql, sql.replace(word, word.lower())) is not None


def test_the_guard_refuses_a_fold_in_a_statement_the_layout_kept():
    sql = "create function f() returns int as $$ begin return Foo; end $$ language plpgsql;"
    after = sql.replace("Foo", "foo")
    assert guard(sql, after) is None
    assert tokenguard.first_change(sql, after, "postgres", Style(identifier_case="lower"),
                                   sqlglot.parse(sql, read="postgres"),
                                   ["return Foo;"]) is not None


def test_the_guard_refuses_a_path_key_of_a_snowflake_body():
    sql = "execute immediate $$ begin return v:info.code; end; $$"
    for key in ("info", "code"):
        after = sql.replace(key, key.upper())
        assert scripting.first_change(sql, after, "snowflake", "upper") is not None, key


@pytest.mark.parametrize("statement,word,changed", (
    ("execute 'select A from T';", "'select A from T'", "'select a from t'"),
    ("Foo := 'Abc';", "'Abc'", "'abc'"),
    ("raise notice 'Hello';", "'Hello'", "'hello'"),
    ('Foo := "Abc";', '"Abc"', '"abc"'),
    ("Foo := E'Abc';", "E'Abc'", "e'abc'"),
))
def test_the_guard_never_folds_a_string_or_a_quoted_name(statement, word, changed):
    sql = f"create function f() returns void as $$ begin {statement} end $$ language plpgsql;"
    assert guard(sql, sql.replace(word, changed)) is not None


@pytest.mark.parametrize("keyword_case", ("upper", "lower"))   # the others decline on main too
@pytest.mark.parametrize("name,loop", (
    ("key", "for key in select a from t for key share"),
    ("key", "for key in select a from t for no key update"),
    ("Share", "for Share in select a from t for share"),
    ("no", "for no in select a from t for no key update"),
))
def test_a_lock_clause_beside_a_variable_of_its_name(keyword_case, name, loop):
    sql = (f"create function f() returns void as $$ declare {name} record; begin {loop} "
           "loop null; end loop; end $$ language plpgsql;")
    out = run(sql, keyword_case=keyword_case)
    assert not out.declines, out.declines
    assert out.text.lower().startswith("create function f()\nreturns void"), out.text


@pytest.mark.parametrize("keyword_case", ("upper", "lower"))
@pytest.mark.parametrize("name", ("Key", "Share", "No"))
def test_a_loop_variable_named_as_a_lock_word_is_folded(keyword_case, name):
    sql = (f"create function f() returns void as $$ declare {name} record; begin for {name} "
           f"in select a from t loop b := {name}.a; end loop; end $$ language plpgsql;")
    out = run(sql, keyword_case=keyword_case)
    assert not out.declines, out.declines
    assert not re.search(rf"\b{name}\b", out.text), out.text


@pytest.mark.parametrize("keyword_case", ("upper", "lower"))
@pytest.mark.parametrize("dialect,case,sql", (
    ("postgres", "lower",
     "create function f() returns int as $$ declare V$Count int; begin V$Count := 1; "
     "select a into V$Count from T$X; return V$Count; end $$ language plpgsql;"),
    ("snowflake", "upper",
     "execute immediate $$ declare v$count int; begin v$count := 1; "
     "select a into :v$count from t$x; return v$count; end $$;"),
))
def test_a_name_with_a_dollar_is_folded_and_nothing_declines(keyword_case, dialect, case, sql):
    style = replace(Style(), identifier_case=case, keyword_case=keyword_case,
                    format_script_bodies=True)
    first = format_sql(sql, dialect, style)
    assert not first.declines, first.declines
    fold = str.lower if case == "lower" else str.upper
    names = re.findall(r"(?i)\b[vt]\$\w+", first.text)
    assert len(names) == sql.lower().count("v$") + sql.lower().count("t$"), first.text
    assert all(name == fold(name) for name in names), first.text
    assert format_sql(first.text, dialect, style).text == first.text


def cursor_function(body, declared="Cur CURSOR (P int) FOR select a from t where b = P;"):
    return (f"create function f() returns void as $$ declare {declared} R record; X int; "
            f"begin {body} end $$ language plpgsql;")


def spellings(body, **declared):
    style = replace(Style(), identifier_case="lower")
    first = format_sql(cursor_function(body, **declared), "postgres", style)
    assert format_sql(first.text, "postgres", style).text == first.text
    return set(re.findall(r"(?i)\bcur\b", first.text)), first


@pytest.mark.parametrize("body", (
    "open Cur(1); close Cur;",
    "OPEN Cur (1); fetch Cur into X;",
    "open Cur(P := 1);",
    "open Cur; fetch next from Cur into X;",
    "fetch forward 2 in Cur into X;",
    "move forward all in Cur;",
    "for R in Cur(1) loop null; end loop;",
    "for R in Cur loop X := R.a; end loop;",
    "if true then open Cur(1); end if;",
    "perform 1; open Cur(1); exception when others then close Cur;",
))
def test_a_cursor_has_one_spelling_at_every_use(body):
    found, out = spellings(body)
    assert not out.declines, out.declines
    assert found == {"cur"}, out.text


@pytest.mark.parametrize("declared", (
    "Cur SCROLL CURSOR (P int) FOR select 1;",
    "Cur NO SCROLL CURSOR (P int) FOR select 1;",
))
def test_a_scroll_cursor_is_a_cursor(declared):
    found, out = spellings("open Cur(1);", declared=declared)
    assert not out.declines, out.declines
    assert found == {"cur"}, out.text


@pytest.mark.parametrize("body", (
    "open Cur(1); update t set a = 1 where current of Cur;",   # a statement not read
    "open /* c */ Cur(1); close Cur;",                          # a use not read
))
def test_a_cursor_with_a_use_not_read_keeps_every_spelling(body):
    found, out = spellings(body)
    assert found == {"Cur"}, out.text


def test_a_function_named_as_a_cursor_keeps_its_case():
    _, out = spellings("X := Cur(1); open Cur(1);")
    assert "Cur(1)" in out.text, out.text
