"""#365 and #236 (1.8): the plpgsql constructs a `$$` body used to decline or leave on one row.

A CASE statement, a `<<label>>`, FOREACH, `SELECT ... INTO a, b`, `RETURN QUERY SELECT ...`,
`FOR r IN SELECT ... LOOP` and a long IF/ELSIF condition are laid out like the rest of a body,
under the #363 defaults, and FOR and WHILE loops, EXCEPTION blocks and an INOUT parameter are
pinned here with a generic repro each. Every case also holds the invariants of the project:
a fixed point, no decline, and the same under both keyword cases, every preset and tabs.
All SQL is generic.
"""
import re
import time

import pytest

from sqlalign import bodycase, plpgsql, plpgsqltext
from sqlalign.config import Width
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, PRESETS, Style, preset_style

DIALECTS = ["postgres", "redshift"]
OLD = {"body_indent": 0, "body_blank_lines": 1, "then_placement": "own_line"}


def proc(*statements: str, declare: str = "declare x int; y int; ") -> str:
    return ("create or replace procedure a.p() language plpgsql as $$ " + declare + "begin\n"
            + "\n".join(statements) + "\nend; $$;")


def run(sql: str, dialect: str = "postgres", style=HOUSE):
    """The result, after checking the output is a fixed point of the same style."""
    result = format_sql(sql, dialect, style)
    assert format_sql(result.text, dialect, style).text == result.text, "not idempotent"
    return result


def laid(sql: str, dialect: str = "postgres", **settings) -> str:
    """The text of a run that declined nothing and warned of nothing."""
    result = run(sql, dialect, Style(**settings))
    assert result.warnings == [], result.warnings
    assert result.declines == (), result.declines
    return result.text


def inside(text: str) -> str:
    """The rows between the outer BEGIN and its END."""
    return re.search(r"(?:BEGIN|begin)\n(.*)\n(?:END|end);\n\$\$;", text, re.DOTALL).group(1)


# ---- CASE statement -------------------------------------------------------------------

def test_a_simple_case_statement_is_laid_out():
    out = laid(proc("case x when 1 then y := 1; when 2, 3 then y := 2; else y := 3; end case;"))
    assert inside(out) == (
        "  CASE x\n    WHEN 1 THEN\n      y := 1;\n    WHEN 2, 3 THEN\n      y := 2;\n"
        "    ELSE\n      y := 3;\n  END CASE;")


def test_a_searched_case_statement_without_else_is_laid_out():
    out = laid(proc("case when x > 1 then y := 1; when x > 0 then y := 2; end case;"))
    assert inside(out) == (
        "  CASE\n    WHEN x > 1 THEN\n      y := 1;\n    WHEN x > 0 THEN\n      y := 2;\n"
        "  END CASE;")


def test_a_case_statement_holds_queries_ifs_and_cases():
    out = laid(proc("case x when 1 then insert into t select 1; "
                    "when 2 then case y when 1 then null; end case; "
                    "else if x > 1 then null; end if; end case;"))
    assert inside(out) == (
        "  CASE x\n    WHEN 1 THEN\n      INSERT INTO t\n      SELECT 1;\n    WHEN 2 THEN\n"
        "      CASE y\n        WHEN 1 THEN\n          NULL;\n      END CASE;\n    ELSE\n"
        "      IF x > 1 THEN NULL; END IF;\n  END CASE;")


def test_a_case_statement_under_then_placement_own_line():
    out = laid(proc("case x when 1 then y := 1; else y := 2; end case;"),
               then_placement="own_line")
    assert inside(out) == (
        "  CASE x\n    WHEN 1\n      THEN y := 1;\n      ELSE y := 2;\n  END CASE;")


def test_the_words_of_a_case_statement_follow_keyword_case():
    out = laid(proc("CASE X WHEN 1 THEN Y := 1; ELSE NULL; END CASE;"), keyword_case="lower")
    assert inside(out) == (
        "  case X\n    when 1 then\n      Y := 1;\n    else\n      null;\n  end case;")


def test_a_comment_above_a_case_arm_and_above_the_case_stays_put():
    out = laid(proc("-- pick\ncase x\nwhen 1 then y := 1;\n-- the rest\nelse y := 2; end case;"))
    assert inside(out) == (
        "  -- pick\n  CASE x\n    WHEN 1 THEN\n      y := 1;\n    -- the rest\n    ELSE\n"
        "      y := 2;\n  END CASE;")


def test_a_comment_in_the_operand_of_a_case_declines_the_body_by_name():
    result = run(proc("case x -- why\nwhen 1 then y := 1; end case;"))
    assert [d.reason for d in result.declines] == ["plpgsql CASE: comment in the operand"]


def test_a_case_expression_in_an_assignment_is_not_a_case_statement():
    out = laid(proc("y := case when x > 1 then 1 else 2 end;"))
    assert "y := CASE WHEN x > 1 THEN 1 ELSE 2 END;" in out


# ---- labels ---------------------------------------------------------------------------

def test_a_loop_label_takes_its_own_row_above_the_loop():
    out = laid(proc("<<outer>> loop exit outer when x > 1; x := x + 1; end loop outer;"))
    assert inside(out) == ("  <<outer>>\n  LOOP\n    EXIT outer WHEN x > 1;\n    x := x + 1;\n"
                           "  END LOOP outer;")


def test_a_label_before_for_and_while_and_foreach():
    out = laid(proc("<<a>> for i in 1..3 loop continue a when i = 2; end loop a;",
                    "<<b>> while x > 1 loop x := x - 1; end loop b;",
                    "<<c>> foreach y in array arr loop null; end loop c;",
                    declare="declare x int; y int; arr int[]; "))
    for expected in ("  <<a>>\n  FOR i IN 1..3 LOOP\n    CONTINUE a WHEN i = 2;\n  END LOOP a;",
                     "  <<b>>\n  WHILE x > 1 LOOP\n    x := x - 1;\n  END LOOP b;",
                     "  <<c>>\n  FOREACH y IN ARRAY arr LOOP\n    NULL;\n  END LOOP c;"):
        assert expected in out


def test_a_block_label_and_the_name_after_its_end():
    out = laid(proc("<<blk>> begin x := 1; end blk;"))
    assert inside(out) == "  <<blk>>\n  BEGIN\n    x := 1;\n  END blk;"


def test_a_label_before_declare_stands_above_it():
    out = laid(proc("<<blk>> declare z int := 1; begin x := z; end blk;"))
    assert inside(out) == (
        "  <<blk>>\n  DECLARE\n    z INT := 1;\n  BEGIN\n    x := z;\n  END blk;")


def test_the_label_of_the_whole_body_stands_above_its_first_word():
    out = laid("create procedure a.p() language plpgsql as $$ <<main>> declare n int; "
               "begin n := 1; end main; $$;")
    assert "AS $$\n<<main>>\nDECLARE\n  n INT;\nBEGIN\n  n := 1;\nEND main;\n$$;" in out


def test_a_label_is_kept_as_written_in_any_case():
    out = laid(proc("<<Outer>> loop exit Outer; end loop Outer;"), keyword_case="lower")
    assert "<<Outer>>" in out and "end loop Outer;" in out and "exit Outer;" in out


def test_a_label_named_like_a_keyword_keeps_its_case():
    out = laid(proc("<<Outer>> loop exit; end loop;"), keyword_case="lower")
    assert "  <<Outer>>\n  loop\n    exit;\n  end loop;" in out


def test_a_label_before_an_if_declines_the_body_by_name():
    result = run(proc("<<l>> if x > 1 then null; end if;"))
    assert [d.reason for d in result.declines] == [
        "plpgsql: a label before something other than a block or a loop"]


def test_a_label_with_a_comment_after_it_declines_the_body_by_name():
    result = run(proc("<<l>> -- why\nloop null; end loop;"))
    assert [d.reason for d in result.declines] == ["plpgsql: a label with a comment after it"]


# ---- FOREACH --------------------------------------------------------------------------

def test_foreach_is_laid_out_with_and_without_a_slice():
    out = laid(proc("foreach y in array arr loop raise notice '%', y; end loop;",
                    "foreach y slice 1 in array arr loop null; end loop;",
                    declare="declare y int; arr int[]; "))
    assert ("  FOREACH y IN ARRAY arr LOOP\n    RAISE NOTICE '%', y;\n  END LOOP;\n"
            "  FOREACH y SLICE 1 IN ARRAY arr LOOP\n    NULL;\n  END LOOP;") in out


# ---- queries inside a statement -------------------------------------------------------

def test_select_into_several_targets_gets_the_query_layout():
    out = laid(proc("select a, b into x, y from t where c = 1 and d = 2;"))
    assert inside(out) == ("  SELECT a\n       , b INTO x, y\n  FROM t\n  WHERE c = 1\n"
                           "    AND d = 2;")


def test_select_into_strict_keeps_its_word_and_its_targets():
    out = laid(proc("select a, b into strict x, y from t;"))
    assert inside(out) == "  SELECT a\n       , b INTO STRICT x, y\n  FROM t;"
    lower = laid(proc("select a, b into strict x, y from t;"), keyword_case="lower")
    assert inside(lower) == "  select a\n       , b into strict x, y\n  from t;"


def test_select_into_after_a_with_clause():
    out = laid(proc("with c as (select 1 as a) select a, a into x, y from c;"))
    assert "INTO x, y" in out and "WITH c AS" in out
    assert out.splitlines()[out.splitlines().index("BEGIN") + 1:][:4] == [
        "  WITH c AS (",
        "    SELECT 1 AS a",
        "  )",
        "",
    ]
    assert out.splitlines()[out.splitlines().index("BEGIN") + 5:][:3] == [
        "  SELECT a",
        "       , a INTO x, y",
        "  FROM c;",
    ]


@pytest.mark.parametrize("target", ["Comment", "Session", "Rows"])
def test_the_targets_of_an_into_keep_their_case_whatever_they_spell_like(target):
    sql = proc(f"select a, b into {target}, y from t;", declare=f"declare {target} int; y int; ")
    for case in ("upper", "lower"):
        assert f"INTO {target}, y".replace("INTO", "INTO" if case == "upper" else "into") in (
            laid(sql, keyword_case=case))


def test_a_target_the_statement_also_uses_as_a_stand_in_name_is_not_confused():
    out = laid(proc("select q, qq into x, y from t;", declare="declare x int; y int; "))
    assert "INTO x, y" in out and "SELECT q" in out


def test_return_query_has_its_query_a_step_under_it():
    out = laid(proc("return query select a, b from t where c = 1;"))
    assert inside(out) == ("  RETURN QUERY\n    SELECT a\n         , b\n    FROM t\n"
                           "    WHERE c = 1;")


def test_return_query_execute_is_not_a_query_to_lay_out():
    out = laid(proc("return query execute 'select 1';"))
    assert "RETURN QUERY EXECUTE 'select 1';" in out


def test_return_query_under_semicolon_on_its_own_row():
    out = laid(proc("return query select a from t where c = 1;"), semicolon_placement="own_line")
    assert "  RETURN QUERY\n    SELECT a\n    FROM t\n    WHERE c = 1\n  ;\nEND;" in out


def test_for_in_select_has_its_query_a_step_in_and_loop_on_its_own_row():
    out = laid(proc("for r in select a, b from t where c = 1 loop raise notice '%', r; "
                    "end loop;", declare="declare r record; "))
    assert inside(out) == (
        "  FOR r IN\n    SELECT a\n         , b\n    FROM t\n    WHERE c = 1\n  LOOP\n"
        "    RAISE NOTICE '%', r;\n  END LOOP;")


def test_for_in_select_keeps_a_comment_on_its_loop_row():
    out = laid(proc("for r in select a from t loop -- each\n null;\nend loop;",
                    declare="declare r record; "))
    assert "  LOOP -- each\n    NULL;" in out


@pytest.mark.parametrize("head", ["FOR i IN 1..3", "FOR i IN REVERSE 3..1 BY 2",
                                  "FOR r IN EXECUTE 'select 1'", "FOR r IN c1(1)"])
def test_a_loop_that_has_no_query_in_its_head_stays_on_one_row(head):
    out = laid(proc(f"{head.lower()} loop null; end loop;", declare="declare r record; i int; "))
    assert inside(out) == f"  {head} LOOP\n    NULL;\n  END LOOP;"


def test_a_query_that_does_not_parse_is_left_as_it_was():
    result = run(proc("for r in select a from from loop null; end loop;",
                      declare="declare r record; "))
    assert "for r in select a from from LOOP" in result.text


def test_the_width_a_query_has_is_the_width_left_at_its_depth():
    where = " and ".join(f"column_number_{n} = {n}" for n in range(1, 7))
    out = laid(proc(f"if x > 1 then for r in select a from t where {where} loop null; "
                    "end loop; end if;", declare="declare r record; x int; "),
               width=Width(width=60))
    assert all(len(row) <= 60 for row in out.splitlines())


# ---- long conditions ------------------------------------------------------------------

LONG = ("aaaaaaaaaaaaaaaaaaaa = 1 and bbbbbbbbbbbbbbbbbbbbbbb = 2 and cccccccccccccccccccccccc = 3 "
        "and dddddddddddddddddddd = 4")


def test_a_long_if_condition_breaks_before_its_and():
    out = laid(proc(f"if {LONG} then x := 1; end if;"))
    assert inside(out) == (
        "  IF aaaaaaaaaaaaaaaaaaaa = 1\n     AND bbbbbbbbbbbbbbbbbbbbbbb = 2\n"
        "     AND cccccccccccccccccccccccc = 3\n     AND dddddddddddddddddddd = 4 THEN\n"
        "    x := 1;\n  END IF;")


def test_a_long_elsif_condition_breaks_under_its_first_operand():
    out = laid(proc(f"if x = 0 then null; elsif {LONG.replace(' and ', ' or ')} then x := 2; "
                    "end if;"))
    assert ("  ELSIF aaaaaaaaaaaaaaaaaaaa = 1\n        OR bbbbbbbbbbbbbbbbbbbbbbb = 2\n"
            "        OR cccccccccccccccccccccccc = 3\n        OR dddddddddddddddddddd = 4 THEN"
            ) in out


def test_a_long_condition_follows_the_operator_position():
    out = laid(proc(f"if {LONG} then x := 1; end if;"), boolean_operator_position="trailing")
    assert inside(out).startswith(
        "  IF aaaaaaaaaaaaaaaaaaaa = 1 AND\n     bbbbbbbbbbbbbbbbbbbbbbb = 2 AND\n"
        "     cccccccccccccccccccccccc = 3 AND\n     dddddddddddddddddddd = 4 THEN\n")


def test_a_long_condition_breaks_at_the_loosest_operator_only():
    out = laid(proc(f"if {LONG} or eeeeeeeeeeeeeeeeeeee = 5 then x := 1; end if;"))
    assert inside(out).startswith(
        f"  IF {LONG.replace(' and ', ' AND ')}\n     OR eeeeeeeeeeeeeeeeeeee = 5 THEN\n")


def test_the_and_of_a_between_does_not_break_a_condition():
    out = laid(proc("if aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa between 1 and 2 and "
                    "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb between 3 and 4 and "
                    "cccccccccccccccccccccccccc = 5 then x := 1; end if;"))
    assert inside(out) == (
        "  IF aaaaaaaaaaaaaaaaaaaaaaaaaaaaaa BETWEEN 1 AND 2\n"
        "     AND bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb BETWEEN 3 AND 4\n"
        "     AND cccccccccccccccccccccccccc = 5 THEN\n    x := 1;\n  END IF;")


def test_a_bracketed_or_a_case_is_one_part():
    out = laid(proc("if (aaaaaaaaaaaaaaaaaaaaaaaaa = 1 or bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb = 2) and "
                    "case when cccccccccccccccccccccccc = 3 and d = 4 then true else false end "
                    "and eeeeeeeeeeeeeeeeeeeeee = 5 then x := 1; end if;"))
    rows = inside(out).splitlines()
    assert rows[1].startswith("     AND CASE WHEN") and rows[2].startswith("     AND eeee")


def test_a_condition_that_fits_is_one_row():
    out = laid(proc("if a = 1 and b = 2 then\nx := 1;\nend if;"))
    assert "  IF a = 1 AND b = 2 THEN\n    x := 1;" in out


def test_a_long_condition_with_no_operator_is_left_whole():
    cond = ("some_function_name(aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa, "
            "bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb, cccccc)")
    out = laid(proc(f"if {cond} then x := 1; end if;"))
    assert f"  IF {cond}\n  THEN\n    x := 1;" in out


def test_a_long_condition_with_a_comment_is_left_as_written():
    out = laid(proc(f"if {LONG} -- why\nthen x := 1; end if;"))
    assert "-- why" in out and "\n     AND" not in out


def test_a_long_condition_stays_whole_with_the_width_off():
    out = laid(proc(f"if {LONG} then x := 1; end if;"), width=Width(width=0))
    assert f"  IF {LONG.replace(' and ', ' AND ')} THEN" in out


def test_a_long_condition_under_then_placement_own_line():
    out = laid(proc(f"if {LONG} then x := 1; end if;"), then_placement="own_line")
    assert inside(out).startswith(
        "  IF aaaaaaaaaaaaaaaaaaaa = 1\n     AND bbbbbbbbbbbbbbbbbbbbbbb = 2\n"
        "     AND cccccccccccccccccccccccc = 3\n     AND dddddddddddddddddddd = 4\n"
        "    THEN x := 1;")


def test_a_long_when_of_a_case_statement_breaks_too():
    out = laid(proc(f"case when {LONG} then x := 1; end case;"))
    assert ("    WHEN aaaaaaaaaaaaaaaaaaaa = 1\n         AND bbbbbbbbbbbbbbbbbbbbbbb = 2\n") in out


# ---- #236: FOR and WHILE loops, EXCEPTION blocks and INOUT parameters -----------------

@pytest.mark.parametrize("dialect", DIALECTS)
def test_236_for_loop_over_a_query(dialect):
    out = laid(proc("for r in select a from t loop raise notice 'x'; end loop;",
                    declare="declare r record; "), dialect)
    assert inside(out) == ("  FOR r IN\n    SELECT a\n    FROM t\n  LOOP\n"
                           "    RAISE NOTICE 'x';\n  END LOOP;")


@pytest.mark.parametrize("dialect", DIALECTS)
def test_236_while_loop(dialect):
    out = laid(proc("while x > 1 loop x := x - 1; end loop;"), dialect)
    assert inside(out) == "  WHILE x > 1 LOOP\n    x := x - 1;\n  END LOOP;"


@pytest.mark.parametrize("dialect", DIALECTS)
def test_236_exception_block(dialect):
    out = laid(proc("begin delete from a.t; exception when others then raise notice 'x'; end;"),
               dialect)
    assert inside(out) == ("  BEGIN\n    DELETE FROM a.t;\n  EXCEPTION\n    WHEN OTHERS THEN\n"
                           "      RAISE NOTICE 'x';\n  END;")


def test_236_inout_parameter_in_redshift():
    out = laid("create or replace procedure d.p(p_id inout varchar(32)) as $$ begin "
               "p_id := md5('x'); end; $$ language plpgsql;", "redshift")
    assert out.startswith("CREATE OR REPLACE PROCEDURE d.p(p_id INOUT VARCHAR(32))\nAS $$\nBEGIN\n")
    assert "  p_id := MD5('x');" in out


def test_236_inout_parameter_in_postgres_order():
    out = laid("create or replace procedure d.p(inout p_id varchar(32)) as $$ begin "
               "p_id := md5('x'); end; $$ language plpgsql;")
    assert out.startswith("CREATE OR REPLACE PROCEDURE d.p(INOUT p_id VARCHAR(32))\n")


# ---- every setting --------------------------------------------------------------------

ALL = proc(
    "<<outer>> for r in select a, b from t where a > 1 and b < 2 loop",
    "  case r.a when 1 then x := 1; when 2, 3 then x := 2; else null; end case;",
    "  select a, b into strict x, y from t where a = r.a;",
    "  return query select a from t where b = r.b;",
    "  if aaaaaaaaaaaaaaaaaaaa = 1 and bbbbbbbbbbbbbbbbbbbbbbb = 2 and cccccccccccccccccccccccc = 3"
    " and dddddddddddddddddddd = 4 then x := 1; end if;",
    "  <<inner>> while x > 1 loop x := x - 1; exit outer when x = 5; end loop inner;",
    "end loop outer;",
    declare="declare r record; x int; y int; ")


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("case", ["upper", "lower", "preserve", "capitalize"])
@pytest.mark.parametrize("name", sorted(PRESETS))
def test_every_construct_under_every_preset_and_case(dialect, case, name):
    style = preset_style(name, keyword_case=case)
    result = run(ALL, dialect, style)
    assert result.warnings == [] and result.declines == (), (result.warnings, result.declines)
    assert "<<outer>>" in result.text and "CASE" in result.text.upper()


@pytest.mark.parametrize("settings", [
    {"indent_style": "tabs"}, {"indent_style": "tabs", "indent_width": 4}, {"indent_width": 4},
    {"then_placement": "own_line"}, {"boolean_operator_position": "trailing"},
    {"semicolon_placement": "own_line"}, {"body_blank_lines": 1}, {"width": Width(width=60)},
    {"width": Width(width=0)},
    {"identifier_case": "lower"}])
def test_every_construct_under_the_body_settings(settings):
    result = run(ALL, "postgres", Style(**settings))
    assert result.warnings == [] and result.declines == (), (result.warnings, result.declines)


def test_tabs_indent_every_new_row_with_tabs():
    out = laid(ALL, indent_style="tabs")
    assert not any(row.startswith(" ") for row in out.splitlines()), "a row leads with a space"


def test_the_1_7_look_leaves_the_new_constructs_as_they_were():
    """`body_indent` set is 1.7's look: it has none of the new layouts, and what 1.7 declined
    it still declines, by the same name."""
    style = Style(**OLD)
    result = format_sql(proc("<<outer>> loop null; end loop;"), "postgres", style)
    assert result.text == proc("<<outer>> loop null; end loop;")
    assert [d.kind for d in result.declines] == ["unsupported"]
    flat = format_sql(proc("for r in select a from t loop null; end loop;",
                           declare="declare r record; "), "postgres", style)
    assert "FOR r IN SELECT a FROM t LOOP" in flat.text
    long = ("create or replace function a.f(p_status text, p_count int, p_seen timestamp) "
            "returns int language plpgsql as $$\nbegin\nif p_status = 'active' and p_count > 0 "
            "and p_seen > now() - interval '30 days' and p_count < 1000000 then\nreturn 1;\n"
            "end if;\nreturn 0;\nend; $$;")
    rows = format_sql(long, "postgres", Style(**OLD)).text.splitlines()
    assert any(r.startswith("IF p_status") and r.endswith("< 1000000") for r in rows)
    named = proc("for i in 1..2 loop x := i; end loop foo;")
    kept = format_sql(named, "postgres", Style(**OLD))
    assert kept.text == named
    assert [d.reason for d in kept.declines] == ["plpgsql loop: END LOOP form"]
    block = proc("<<b>> declare z int; begin z := 1; end b;")
    assert format_sql(block, "postgres", Style(**OLD)).text == block


@pytest.mark.parametrize("sql", [
    "if aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa = 1 and bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb = 2"
    " and then null; end if;",
    "if aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa = 1 and and bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
    " = 2 then null; end if;"])
def test_a_condition_ending_in_an_operator_never_raises_under_trailing(sql):
    result = format_sql(proc(sql), "postgres", Style(boolean_operator_position="trailing"))
    assert result.text
    assert [d for d in result.declines if d.kind == "error"] == []


def test_a_case_whose_operand_is_a_case_expression_is_declined_by_name():
    sql = proc("case case when x > 1 then 1 else 2 end when 1 then y := 1; else y := 2; "
               "end case;")
    result = format_sql(sql, "postgres", HOUSE)
    assert result.text == sql
    assert [d.reason for d in result.declines] == [
        "plpgsql CASE: a CASE expression as the operand"]


# ---- the safety net -------------------------------------------------------------------

def test_a_changed_query_in_a_for_loop_is_refused_by_the_tree_check():
    from sqlalign.formatter import ast_equal

    source = proc("for r in select a from t where b = 1 loop null; end loop;")
    same = proc("for r in select a\nfrom t\nwhere b = 1 loop null; end loop;")
    other = proc("for r in select a from t where b = 2 loop null; end loop;")
    assert ast_equal(source, same, "postgres")
    assert not ast_equal(source, other, "postgres")


def test_changed_targets_of_an_into_are_refused_by_the_tree_check():
    from sqlalign.formatter import ast_equal

    source = proc("select a, b into x, y from t;")
    assert ast_equal(source, proc("select a\n, b into x, y from t;"), "postgres")
    assert not ast_equal(source, proc("select a, b into y, x from t;"), "postgres")
    assert not ast_equal(source, proc("select a, c into x, y from t;"), "postgres")


def test_a_changed_return_query_is_refused_by_the_tree_check():
    from sqlalign.formatter import ast_equal

    assert ast_equal(proc("return query select a from t;"),
                     proc("return query\nselect a\nfrom t;"), "postgres")
    assert not ast_equal(proc("return query select a from t;"),
                         proc("return query select b from t;"), "postgres")


def test_compare_pieces_cuts_a_clause_at_the_words_the_layout_leaves_alone():
    assert plpgsql.compare_pieces("for r in select 1 loop null", "postgres") == [
        ("skeleton", "for r in "), ("tree", "select 1 "), ("skeleton", "loop"), ("tree", "null")]
    assert plpgsql.compare_pieces("return query select 1", "postgres") == [
        ("skeleton", "return query "), ("tree", "select 1")]
    assert plpgsql.compare_pieces("select a into x, y from t", "postgres") == [
        ("tree", f"select a into {plpgsql.INTO_STAND_IN} from t"), ("skeleton", "x, y")]
    assert plpgsql.compare_pieces("<<l>> loop null", "postgres") == [
        ("skeleton", "<<l>>"), ("skeleton", "loop"), ("tree", "null")]


def test_operator_starts_reads_the_top_level_operators_only():
    cond = "a = 1 and (b = 2 or c = 3) and d between 1 and 2 and case when e then f and g end"
    assert [cond[at:at + 3] for at in bodycase.operator_starts(cond, "postgres")] == [
        "and", "and", "and"]
    assert len(bodycase.operator_starts(cond.replace("and (", "or ("), "postgres")) == 1
    assert bodycase.operator_starts("a = 1", "postgres") == []


# ---- a regular expression that reads text of any length -------------------------------

@pytest.mark.parametrize("text", ["<<" + " " * 20000, "<<" + "a" * 20000, '<<"' + '""' * 10000,
                                  "<< " * 7000, "<<\t" + "x" * 20000 + " >"])
def test_label_scanning_is_linear_on_adversarial_text(text):
    start = time.perf_counter()
    plpgsqltext.heads(text)
    assert time.perf_counter() - start < 1.0
