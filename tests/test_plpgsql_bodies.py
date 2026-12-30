"""plpgsql procedure bodies, statement by statement (#216, #221, #231, #238).

A body is cut at its `;`, the control words (`BEGIN`/`END`, `IF`/`ELSIF`/`ELSE`/
`END IF`) are read as structure, and every statement between them goes through
the pipeline a top-level statement does, checks included. One the engine cannot
lay out stays exactly as written, inside a body that is otherwise laid out, and
is reported under its own name. These pin the layout, what stays as written, what
declines the whole body, and that nothing the structure code does can drop, move
or rewrite a statement.
"""
import re
from dataclasses import replace
from pathlib import Path

import pytest

from sqlalign import plpgsql, plpgsqltext
from sqlalign.formatter import format_sql
from sqlalign.splitter import split_statements
from sqlalign.style import HOUSE as DEFAULT

# These tests hold a body's layout as 1.7 wrote it: statements flush with BEGIN, a blank line
# between the elements, `THEN` on a row of its own. #363 made that look three settings and
# changed the default; `tests/test_body_layout_363.py` holds the new default.
HOUSE = replace(DEFAULT, body_indent=0, body_blank_lines=1, then_placement="own_line")
LOWER = replace(HOUSE, keyword_case="lower")


def proc(body: str) -> str:
    return f"create or replace procedure a.p() language plpgsql as $$ begin\n{body}\nend; $$;"


def fmt(sql, style=HOUSE, dialect="postgres"):
    result = format_sql(sql, dialect, style)
    again = format_sql(result.text, dialect, style)
    assert again.text == result.text, "not idempotent"
    return result


def body_of(result) -> str:
    """The laid-out statements between the outer `BEGIN` and its `END;`."""
    inside = re.search(r"(?:BEGIN|begin)\n+(.*?)\n+(?:END|end);\n\$\$;", result.text, re.DOTALL)
    return inside.group(1)


# ---- #216: a decline is a statement's, not the procedure's -----------------

D01 = proc("create temporary table tmp as (\n  select a\n       , b -- keep\n  from t\n);\n"
           "insert into a.t select a from tmp;")


def test_a_comment_inside_one_statement_keeps_that_statement_and_formats_the_rest():
    result = fmt(D01)
    assert body_of(result) == (
        "create temporary table tmp as (\n  select a\n       , b -- keep\n  from t\n);\n\n"
        "INSERT INTO a.t\nSELECT a\nFROM tmp;")
    assert result.text.startswith("CREATE OR REPLACE PROCEDURE a.p()\nLANGUAGE plpgsql\nAS $$")
    assert [d.kind for d in result.declines] == ["unsupported"]
    assert not any("procedural clause" in d.reason for d in result.declines)
    assert any("create temporary table tmp" in w for w in result.warnings)


def test_a_declined_statement_is_counted_against_its_own_name():
    result = fmt(D01)
    assert result.statements == 3                    # the procedure and its two statements
    assert result.outcomes == ("formatted", "formatted")


def test_a_comment_after_a_statements_clause_in_a_branch_keeps_only_that_statement():
    result = fmt(proc("if x then\n  insert into a.t (b, -- why\n  c) values (1, 2);\n"
                      "  delete from a.t;\nend if;"))
    assert "    insert into a.t (b, -- why\n    c) values (1, 2);\n" in result.text, result.text
    assert "    DELETE FROM a.t;" in result.text
    assert len(result.declines) == 1


def test_a_plain_statement_with_a_comment_inside_it_stays_as_written_and_is_named():
    result = fmt(proc("raise notice /* why */ 'x';\ndelete from a.t;"))
    assert "raise notice /* why */ 'x';" in result.text
    assert [d.reason for d in result.declines] == ["comment inside a plpgsql statement"]
    assert "DELETE FROM a.t;" in result.text


def test_a_respelling_inside_a_body_is_a_statements_not_the_procedures():
    result = fmt(proc("insert into a.t select a from s where d >= date '2026-09-01';\n"
                      "delete from a.t where x = 1;"))
    assert not result.declines
    assert "DELETE FROM a.t\nWHERE x = 1;" in result.text


def test_a_statement_whose_layout_would_change_its_meaning_stays_as_written(monkeypatch):
    """A renderer bug in one statement costs that statement, named, and not the
    procedure."""
    from sqlalign import formatter

    real = formatter._format_statement

    def broken(stmt, dialect, style):
        out = real(stmt, dialect, style)
        return out.replace("FROM s", "FROM z") if "FROM s" in out else out

    monkeypatch.setattr(formatter, "_format_statement", broken)
    result = format_sql(proc("insert into a.t select a from s;\ndelete from a.t where x = 1;"),
                        "postgres", HOUSE)
    assert "insert into a.t select a from s;" in result.text
    assert "DELETE FROM a.t\nWHERE x = 1;" in result.text
    assert [d.reason for d in result.declines] == ["output would differ semantically"]


# ---- #221: a CREATE TABLE ... AS in a body is laid out ----------------------

CTAS = "create temp table t as select a, b from x join y on y.id = x.id where a = 1;"


def test_a_body_ctas_takes_the_top_level_layout():
    top = format_sql(CTAS, "postgres").text.strip()
    inside = body_of(fmt(proc(CTAS + "\ninsert into z select a, b from t where b > 2;")))
    assert inside.startswith(top)
    assert top == ("CREATE TEMP TABLE t AS\nSELECT a\n     , b\nFROM x\n"
                   "JOIN y ON y.id = x.id\nWHERE a = 1;")


def test_a_parenthesised_body_ctas_is_laid_out_too():
    out = body_of(fmt(proc("create temp table t as (select a, b from x where a = 1);")))
    assert out == "CREATE TEMP TABLE t AS (\n  SELECT a\n       , b\n  FROM x\n  WHERE a = 1\n);"


@pytest.mark.parametrize("statement", [
    "drop table if exists q;",
    "create temp table q (a int, b text);",
    "alter table q add column c int;",
    "truncate table q;",
    "create index i on q (a);",
])
def test_the_ddl_a_body_builds_its_tables_with_is_laid_out_as_at_top_level(statement):
    top = format_sql(statement, "postgres").text.strip()
    assert body_of(fmt(proc(statement))) == top


def test_a_body_statement_the_engine_declines_stays_as_written_and_is_named():
    result = fmt(proc("insert into a.t -- cols\n(x)\nselect 1;\n"
                      "delete from a.t where x = 1;"))
    assert "insert into a.t -- cols\n(x)\nselect 1;" in result.text
    assert "DELETE FROM a.t\nWHERE x = 1;" in result.text
    assert [d.kind for d in result.declines] == ["unsupported"]
    assert any("insert into a.t" in w for w in result.warnings)


# ---- #231: IF with any number of statements, ELSIF, nested blocks -----------

def test_the_one_statement_branch_keeps_the_golden_geometry():
    out = body_of(fmt(proc("if x > 1 then raise notice 'a'; else raise notice 'b'; end if;")))
    assert out == "IF x > 1\n  THEN RAISE NOTICE 'a';\n  ELSE RAISE NOTICE 'b';\nEND IF;"


def test_a_branch_of_several_statements_takes_the_keyword_alone_and_one_level_in():
    out = body_of(fmt(proc("if x > 1 then delete from a.t; insert into a.t select 1; end if;")))
    assert out == ("IF x > 1\n  THEN\n    DELETE FROM a.t;\n\n    INSERT INTO a.t\n"
                   "    SELECT 1;\nEND IF;")


def test_a_branch_of_one_multi_line_statement_does_too():
    out = body_of(fmt(proc("if x > 1 then insert into a.t select 1; end if;")))
    assert out == "IF x > 1\n  THEN\n    INSERT INTO a.t\n    SELECT 1;\nEND IF;"


def test_elsif_arms_and_else():
    out = body_of(fmt(proc("if x > 1 then raise notice 'a'; elsif x > 0 then raise notice 'b'; "
                           "else raise notice 'c'; end if;")))
    assert out == ("IF x > 1\n  THEN RAISE NOTICE 'a';\nELSIF x > 0\n  THEN RAISE NOTICE 'b';\n"
                   "  ELSE RAISE NOTICE 'c';\nEND IF;")


def test_elseif_keeps_the_spelling_written():
    out = body_of(fmt(proc("if x then null; elseif y then null; end if;")))
    assert "\nELSEIF y\n" in out


def test_a_nested_block_in_a_branch_is_laid_out_one_level_in():
    out = body_of(fmt(proc("if x > 1 then begin delete from a.t; end; end if;")))
    assert out == "IF x > 1\n  THEN\n    BEGIN\n      DELETE FROM a.t;\n    END;\nEND IF;"


def test_a_block_with_its_own_declarations_nests():
    out = body_of(fmt(proc("declare v int; begin v := 1; end;")))
    assert out == "DECLARE v INT;\nBEGIN\n  v := 1;\nEND;"


def test_an_if_in_an_if_in_an_else():
    out = body_of(fmt(proc("if x then null; else if y then\n delete from a.t; end if; end if;")))
    assert out == ("IF x\n  THEN NULL;\n  ELSE\n    IF y\n      THEN DELETE FROM a.t;\n"
                   "    END IF;\nEND IF;")


def test_a_condition_is_cased_and_joined_with_a_then_inside_a_string_or_case_left_alone():
    out = body_of(fmt(proc("if case when x then 1 else 2 end = 1 and y = 'then' then "
                           "delete from a.t;\nend if;")))
    assert out.startswith("IF CASE WHEN x THEN 1 ELSE 2 END = 1 AND y = 'then'\n  THEN")


def test_comments_around_the_structure_stay_where_they_are():
    out = body_of(fmt(proc(
        "-- top\nif x > 1 then -- why\n  -- lead\n  delete from a.t; -- tail\n"
        "  -- before elsif\nelsif x > 0 then raise notice 'b'; -- b\n-- before else\nelse\n"
        "  raise notice 'c';\n-- before end if\nend if; -- done")))
    assert out == (
        "-- top\nIF x > 1\n  THEN -- why\n    -- lead\n    DELETE FROM a.t; -- tail\n"
        "-- before elsif\nELSIF x > 0\n  THEN RAISE NOTICE 'b'; -- b\n-- before else\n"
        "  ELSE RAISE NOTICE 'c';\n-- before end if\nEND IF; -- done")


def test_a_comment_inside_a_condition_keeps_the_condition_as_written_and_is_not_a_decline():
    result = fmt(proc("if x > 1 -- c\n  and y then delete from a.t; end if;"))
    assert "IF x > 1 -- c\n  and y\n  THEN DELETE FROM a.t;" in result.text
    assert not result.declines


def test_blank_lines_between_branch_statements_follow_body_blank_lines():
    style = replace(HOUSE, body_blank_lines=0)
    out = body_of(fmt(proc("if x then delete from a.t; insert into a.t select 1; end if;"), style))
    assert "\n\n" not in out


@pytest.mark.parametrize(("body", "reason"), [
    ("if x then delete from a.t;", "plpgsql IF: no END IF"),
    ("if x delete from a.t; end if;", "plpgsql IF: no THEN"),
    ("else delete from a.t;", "plpgsql: ELSE without its block"),
    ("delete from a.t; end if;", "plpgsql: expected END"),
    ("if x then delete from a.t; else null; elsif y then null; end if;", "plpgsql IF: no END IF"),
    ("for r in select 1 loop null;", "plpgsql loop: END LOOP form"),
    ("<<outer>> if x then null; end if;",
     "plpgsql: a label before something other than a block or a loop"),
    ("<<outer>> -- why\nloop null; end loop;", "plpgsql: a label with a comment after it"),
])
def test_a_structure_it_cannot_read_declines_the_procedure_by_name(body, reason):
    source = proc(body)
    result = format_sql(source, "postgres")
    assert result.text == source, "not passed through byte-identical"
    assert [d.reason for d in result.declines] == [reason]


# ---- #238: casing ----------------------------------------------------------

LOWER_BODY = proc("create temp table t as (select a, b from x where a = 1);\n"
                  "drop table if exists q;\ncreate temp table q (a int, b text);")


def test_every_keyword_and_type_in_a_body_is_cased_upper():
    out = body_of(fmt(LOWER_BODY))
    assert "IF EXISTS" in out and "a INT" in out and "b TEXT" in out
    assert "SELECT a" in out and "(select" not in out


def test_and_lower_under_keyword_case_lower():
    shouted = proc("CREATE TEMP TABLE t AS (SELECT a, b FROM x WHERE a = 1);\n"
                   "DROP TABLE IF EXISTS q;\nCREATE TEMP TABLE q (a INT, b TEXT);")
    out = body_of(fmt(shouted, LOWER))
    assert out == ("create temp table t as (\n  select a\n       , b\n  from x\n"
                   "  where a = 1\n);\n\ndrop table if exists q;\n\n"
                   "create temp table q (\n    a int\n  , b text\n);")


def test_plain_statements_case_a_word_beside_punctuation():
    out = body_of(fmt(proc("x := (select count(*) from t);\nraise notice 'a%', x::int;")))
    assert out == "x := (SELECT COUNT(*) FROM t);\n\nRAISE NOTICE 'a%', x::INT;"


def test_declared_types_are_cased_with_their_arguments():
    result = fmt("create procedure p() language plpgsql as $$ declare v varchar(10); "
                 "begin v := 'a'; end; $$;")
    assert "DECLARE v VARCHAR(10);" in result.text


def test_a_users_call_named_like_a_keyword_keeps_its_spelling():
    out = body_of(fmt(proc("perform cube(1);"), LOWER))
    assert "perform cube(1);" in out


def test_a_dollar_quoted_string_in_a_body_is_not_cased():
    out = body_of(fmt(proc("x := $q$ select from text $q$;")))
    assert "$q$ select from text $q$" in out


def test_lower_case_keeps_nothing_upper_in_a_body():
    source = proc("get diagnostics n = row_count;\nif n = 0 then raise notice 'x'; "
                  "elsif n > 1 then delete from a.t; end if;")
    out = body_of(fmt(source, LOWER))
    assert out == ("get diagnostics n = row_count;\n\nif n = 0\n  then raise notice 'x';\n"
                   "elsif n > 1\n  then delete from a.t;\nend if;")


# ---- the report -------------------------------------------------------------

def test_every_body_statement_is_an_outcome_or_a_decline():
    result = fmt(proc("if x then delete from a.t; raise notice 'a'; end if;\n"
                      "insert into a.t (b, -- why\n  c) values (1, 2);"))
    assert result.outcomes == ("formatted", "cased", "cased")
    assert result.statements == 4
    assert len(result.declines) == 1


# ---- it cannot drop, move or rewrite a statement ----------------------------

def test_reordering_the_statements_of_a_branch_is_declined(monkeypatch):
    real = plpgsql._Reader.nodes
    monkeypatch.setattr(plpgsql._Reader, "nodes",
                        lambda self, nodes, col: real(self, list(reversed(nodes)), col))
    source = proc("if x then delete from a.t; insert into a.t select 1; end if;")
    result = format_sql(source, "postgres")
    assert result.text == source
    assert result.declines


def test_changing_a_condition_is_declined(monkeypatch):
    monkeypatch.setattr(plpgsql._Reader, "condition", lambda self, cond: cond + " and z")
    source = proc("if x then delete from a.t; end if;")
    result = format_sql(source, "postgres")
    assert result.text == source
    assert result.declines


def test_dropping_a_branch_is_declined(monkeypatch):
    real = plpgsql._Reader.render_if

    def lossy(self, node, col):
        node.other = None
        return real(self, node, col)

    monkeypatch.setattr(plpgsql._Reader, "render_if", lossy)
    source = proc("if x then delete from a.t; else delete from b.t; end if;")
    result = format_sql(source, "postgres")
    assert result.text == source
    assert result.declines


# ---- every fixture statement, wrapped, is a fixed point ---------------------

_INPUT = sorted((Path(__file__).parent / "fixtures" / "input").glob("*.sql"))
_WRAPS = {
    "body": "create procedure p() language plpgsql as $$\nbegin\n{s};\nend;\n$$;\n",
    "if": "create procedure p() language plpgsql as $$\nbegin\nif a = 1 then\n{s};\n"
          "end if;\nend;\n$$;\n",
    "if-else": "create procedure p() language plpgsql as $$\nbegin\nif a = 1 then\n{s};\n{s};\n"
               "elsif a = 2 then\n{s};\nelse\n{s};\nend if;\nend;\n$$;\n",
    "nested": "create procedure p() language plpgsql as $$\nbegin\nif a = 1 then\nbegin\n{s};\n"
              "end;\nend if;\nend;\n$$;\n",
}


def _fixture_statements():
    out = []
    for path in _INPUT:
        if path.stem == "42":       # Redshift-only DDL (`IDENTITY`, `ENCODE`): Postgres declines it
            continue
        for stmt in split_statements(path.read_text()):
            text = stmt.strip().rstrip(";")
            if text and "$$" not in text and not text.upper().startswith(
                    ("CREATE FUNCTION", "CREATE OR REPLACE FUNCTION", "CREATE PROCEDURE",
                     "CREATE OR REPLACE PROCEDURE")):
                out.append(text)
    return out


@pytest.mark.parametrize("style", [HOUSE, LOWER], ids=["upper", "lower"])
@pytest.mark.parametrize("wrap", sorted(_WRAPS))
def test_every_wrapped_fixture_statement_is_a_fixed_point(wrap, style):
    bad, declined = [], []
    for stmt in _fixture_statements():
        result = format_sql(_WRAPS[wrap].format(s=stmt), "postgres", style)
        if format_sql(result.text, "postgres", style).text != result.text:
            bad.append(stmt[:60])
        declined += [stmt[:60] for d in result.declines
                     if d.kind in ("safety", "error", "upstream")]
    assert not bad, bad
    assert not declined, declined


# ---- the structural check reads the control words and the statement apart ---

_BRANCHED = proc("if x > 1 then delete from a.t; insert into a.t select a, b from s; end if;")


@pytest.mark.parametrize(("other", "equal"), [
    (proc("IF x > 1 THEN\n  DELETE FROM a.t;\n  INSERT INTO a.t\n  SELECT a\n       , b\n"
          "  FROM s;\nEND IF;"), True),
    (proc("if x > 2 then delete from a.t; insert into a.t select a, b from s; end if;"), False),
    (proc("if x > 1 then delete from a.t; insert into a.t select a, c from s; end if;"), False),
    (proc("if x > 1 then begin delete from a.t; insert into a.t select a, b from s; end if;"),
     False),
], ids=["layout", "condition", "statement", "head"])
def test_the_structural_check_compares_heads_as_text_and_statements_as_trees(other, equal):
    from sqlalign.formatter import ast_equal
    assert ast_equal(_BRANCHED, other, "postgres") is equal


def test_heads_are_split_from_the_statement_behind_them():
    assert plpgsqltext.split_heads("if (a) then if b then delete from t", "postgres") == (
        "if (a) then if b then ", "delete from t")
    assert plpgsqltext.split_heads("else begin x := 1", "postgres") == ("else begin ", "x := 1")
    assert plpgsqltext.split_heads("-- c\nelsif a = 'then' then x := 1", "postgres") == (
        "-- c\nelsif a = 'then' then ", "x := 1")
    assert plpgsqltext.split_heads("declare v int", "postgres") == ("declare ", "v int")
    assert plpgsqltext.split_heads("insert into t select 1", "postgres") == (
        "", "insert into t select 1")


# ---- review fixes -----------------------------------------------------------

def test_the_report_adds_up_when_a_condition_is_kept_as_written():
    result = fmt(proc("if x > 1 -- why\n and y then delete from t; end if;"))
    assert result.statements == 1 + len(result.outcomes) + len(result.declines) - 1
    assert (result.statements, len(result.outcomes), len(result.declines)) == (2, 2, 0)


@pytest.mark.parametrize("body", [
    "delete from t where a = 1; -- sqlalign: skip",
    "-- sqlalign: skip\ndelete from t where a = 1;",
])
def test_a_skip_directive_on_a_body_statement_is_honoured(body):
    result = fmt(proc(body + "\nselect 1;"))
    assert "delete from t where a = 1;" in result.text
    assert [d.kind for d in result.declines] == ["skipped"]
    assert not result.warnings


@pytest.mark.parametrize("style", [HOUSE, LOWER], ids=["upper", "lower"])
def test_a_statement_kept_as_written_is_byte_identical_in_either_case(style):
    kept = "insert into t values (1) RETURNING id INTO n;"
    result = fmt(proc(kept + "\ndelete from t where a = 1;"), style)
    assert kept in result.text
    assert result.declines


def test_a_kept_statement_moves_as_a_block_under_its_branch():
    result = fmt(proc("if x then\ncreate temporary table tmp as (\n  select a\n"
                      "       , b -- keep\n  from t\n);\nend if;"))
    assert ("    create temporary table tmp as (\n      select a\n           , b -- keep\n"
            "      from t\n    );") in result.text


EXC = ("begin delete from a.t; exception when others then raise notice 'x'; "
       "insert into log select 1; when no_data_found then null; end;")


@pytest.mark.parametrize("style", [HOUSE, LOWER], ids=["upper", "lower"])
def test_exception_handler_statements_sit_under_their_when(style):
    expected = ("BEGIN\n  DELETE FROM a.t;\nEXCEPTION\n  WHEN OTHERS THEN\n"
                "    RAISE NOTICE 'x';\n\n    INSERT INTO log\n    SELECT 1;\n"
                "  WHEN no_data_found THEN\n    NULL;\nEND;")
    out = body_of(fmt(proc(EXC), style))
    assert out == (expected if style is HOUSE else expected.lower())


def test_a_procedures_own_exception_section():
    out = body_of(fmt(proc("delete from a.t;\nexception when others then raise notice 'x';")))
    assert out == "DELETE FROM a.t;\n\nEXCEPTION\n  WHEN OTHERS THEN\n    RAISE NOTICE 'x';"


def test_execute_into_is_laid_out_with_the_statements_around_it():
    result = fmt(proc("execute 'select 1' into n;\ndelete from t where a = 1;"))
    assert "EXECUTE 'select 1' INTO n;" in result.text
    assert "DELETE FROM t\nWHERE a = 1;" in result.text
    assert not result.declines


def test_keywords_in_plain_statements_that_were_missed():
    out = body_of(fmt(proc("return query select 1;\ngrant select on t to u;\nx := 1;")))
    assert "RETURN QUERY SELECT 1;" in out
    assert "GRANT SELECT ON t TO u;" in out
    declared = fmt("create procedure p() language plpgsql as $$ declare a t.c%type; "
                   "b t%rowtype; begin null; end; $$;").text
    assert "a t.c%TYPE;" in declared and "b t%ROWTYPE;" in declared
