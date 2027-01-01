"""#363 (1.8): a `$$` body is indented and packed by default.

Owner decision 2026-12-10. Statements sit one `indent_width` in from `BEGIN` and `END`,
and again for each nested block; a declaration sits one step under `DECLARE`; no blank
line separates the elements of the body or follows `AS $$`; `IF c THEN` and `ELSIF c THEN`
keep `THEN` on the condition's line. 1.7's look stays reachable with `body_indent = 0`,
`body_blank_lines = 1` and `then_placement = "own_line"`, and `OLD` below is that triple:
the tests that hold it to 1.7's own output are at the end.
"""
import collections
import dataclasses
import hashlib
import itertools
import json
import pathlib
import re

import pytest
import sqlglot
from conftest import DIALECTS, FIXTURES, SAMPLES

from sqlalign.config import Width
from sqlalign.formatter import ast_equal, format_sql
from sqlalign.style import HOUSE, PRESETS, Style, preset_style

OLD = {"body_indent": 0, "body_blank_lines": 1, "then_placement": "own_line"}
TESTS = pathlib.Path(__file__).resolve().parent
DOLLAR = re.compile(r"\$[A-Za-z_]*\$")


def fmt(sql: str, dialect: str = "postgres", **settings) -> str:
    result = format_sql(sql, dialect, Style(**settings))
    assert result.warnings == [], result.warnings
    return result.text.rstrip("\n") + "\n"


# ---- the defaults ----------------------------------------------------------------------

def test_the_defaults():
    assert HOUSE.body_blank_lines == 0
    assert HOUSE.body_indent is None
    assert HOUSE.then_placement == "inline"
    assert HOUSE.body_step == 2
    assert Style(indent_width=4).body_step == 4
    assert Style(indent_width=4, body_indent=0).body_step == 0


def test_a_bad_then_placement_is_refused():
    with pytest.raises(ValueError, match="then_placement"):
        Style(then_placement="below")


TICKET_OLD = """CREATE FUNCTION f(a INT, x INT)
RETURNS INT
LANGUAGE plpgsql
AS $$

DECLARE x INT;

BEGIN

x := 1;

IF a > 0
  THEN RETURN a + 1;
END IF;

RETURN x;

END;
$$;
"""

TICKET_NEW = """CREATE FUNCTION f(a INT, x INT)
RETURNS INT
LANGUAGE plpgsql
AS $$
DECLARE
  x INT;
BEGIN
  x := 1;
  IF a > 0 THEN
    RETURN a + 1;
  END IF;
  RETURN x;
END;
$$;
"""


def test_the_ticket_example():
    assert fmt(TICKET_OLD) == TICKET_NEW
    assert fmt(TICKET_NEW) == TICKET_NEW


def test_the_old_look_is_three_settings():
    assert fmt(TICKET_NEW, **OLD) == TICKET_OLD
    assert fmt(TICKET_OLD, **OLD) == TICKET_OLD


# ---- the layout ------------------------------------------------------------------------

WIDE = ("a > 0 and some_long_function_name(a, b, c) > "
        "another_long_function_name(d, e, f, g, h, i, j, k, l, m, n) and zzzzzz")

NESTED = """create or replace procedure p(a int) language plpgsql as $$
declare
  n int;
begin
  begin
    declare m int := 1; k text;
    begin
      m := 2;
    end;
  end;
  while n < 10 loop n := n + 1; end loop;
  for r in select id from t where id > 1 loop perform g(r.id); end loop;
  if a > 1 then -- big
    insert into log select 1;
  elsif WIDE_LOWER then
    null;
  elsif x then -- why
    n := 1;
  else -- other
    n := 3;
    n := 4;
  end if;
  if a -- c
  then n := 6; end if;
exception
  when unique_violation then
    n := 7;
  when others then
    raise;
end;
$$;
"""

NESTED_DEFAULT = """CREATE OR REPLACE PROCEDURE p(a INT)
LANGUAGE plpgsql
AS $$
DECLARE
  n INT;
BEGIN
  BEGIN
    DECLARE
      m INT := 1;
      k TEXT;
    BEGIN
      m := 2;
    END;
  END;
  WHILE n < 10 LOOP
    n := n + 1;
  END LOOP;
  FOR r IN
    SELECT id
    FROM t
    WHERE id > 1
  LOOP
    PERFORM g(r.id);
  END LOOP;
  IF a > 1 THEN -- big
    INSERT INTO log
    SELECT 1;
  ELSIF a > 0
        AND WIDE_COMPARISON
        AND zzzzzz THEN
    NULL;
  ELSIF x THEN -- why
    n := 1;
  ELSE -- other
    n := 3;
    n := 4;
  END IF;
  IF a -- c
  THEN
    n := 6;
  END IF;
EXCEPTION
  WHEN unique_violation THEN
    n := 7;
  WHEN OTHERS THEN
    RAISE;
END;
$$;
"""

NESTED = NESTED.replace("WIDE_LOWER", WIDE)
NESTED_DEFAULT = NESTED_DEFAULT.replace(
    "WIDE_COMPARISON", "some_long_function_name(a, b, c) > "
    "another_long_function_name(d, e, f, g, h, i, j, k, l, m, n)")


def test_every_block_steps_in_one_level():
    assert fmt(NESTED) == NESTED_DEFAULT


def test_the_new_layout_is_a_fixed_point():
    assert fmt(NESTED_DEFAULT) == NESTED_DEFAULT


def test_indent_width_sets_the_step():
    out = fmt(NESTED, indent_width=4)
    assert "\n    n INT;\n" in out
    assert "\n    BEGIN\n        DECLARE\n" in out
    assert "\n        WHILE n < 10 LOOP\n" not in out        # BEGIN is at 4, WHILE at 4
    assert "\n    WHILE n < 10 LOOP\n        n := n + 1;\n    END LOOP;\n" in out
    assert "\nEXCEPTION\n    WHEN unique_violation THEN\n        n := 7;\n" in out
    assert fmt(out, indent_width=4) == out


def test_a_set_body_indent_wins_over_indent_width():
    out = fmt(NESTED, body_indent=3)
    assert "\nBEGIN\n   BEGIN\n" in out
    assert "\n   WHILE n < 10 LOOP\n     n := n + 1;\n   END LOOP;\n" in out
    assert fmt(out, body_indent=3) == out


@pytest.mark.parametrize("width", [2, 4])
def test_tabs_lead_and_padding_is_spaces(width):
    out = fmt(NESTED, indent_style="tabs", indent_width=width)
    body = out.split("AS $$\n", 1)[1].rsplit("$$;", 1)[0]
    for row in body.splitlines():
        assert not re.match(r"\t* +\t", row), repr(row)         # never a space ahead of a tab
    assert "\n\tBEGIN\n\t\tDECLARE\n\t\t\tm INT := 1;\n" in out
    assert "\n\tWHILE n < 10 LOOP\n\t\tn := n + 1;\n" in out
    assert "\nEXCEPTION\n\tWHEN unique_violation THEN\n\t\tn := 7;\n" in out
    assert fmt(out, indent_style="tabs", indent_width=width) == out


def test_a_lone_declaration_takes_a_row_under_declare():
    out = fmt("create function f() returns int language plpgsql as $$ declare n int; "
              "begin return n; end; $$;")
    assert "AS $$\nDECLARE\n  n INT;\nBEGIN\n  RETURN n;\nEND;\n$$;" in out


def test_a_flush_body_keeps_a_lone_declaration_on_the_declare_line():
    out = fmt("create function f() returns int language plpgsql as $$ declare n int; "
              "begin return n; end; $$;", body_indent=0)
    assert "AS $$\nDECLARE n INT;\nBEGIN\nRETURN n;\nEND;\n$$;" in out


def test_a_sql_language_body_is_indented_too():
    sql = "create function f(a int) returns int language sql as $$ select a + 1; $$;"
    assert fmt(sql) == ("CREATE FUNCTION f(a INT)\nRETURNS INT\nLANGUAGE sql\nAS $$\n"
                        "  SELECT a + 1;\n$$;\n")
    assert fmt(sql, **OLD) == ("CREATE FUNCTION f(a INT)\nRETURNS INT\nLANGUAGE sql\nAS $$\n\n"
                               "SELECT a + 1;\n$$;\n")


def test_a_multi_line_statement_moves_whole():
    sql = ("create function f() returns int language plpgsql as $$ begin "
           "return query select a\n  from t\n  where b = 1; end; $$;")
    out = fmt(sql)
    assert "BEGIN\n  RETURN QUERY\n    SELECT a\n    FROM t\n    WHERE b = 1;\nEND;" in out
    assert fmt(out) == out


INSERT = "insert into audit (a, b, c) values ('close', now(), current_user, 'payload_xxxxxx')"
UPDATE = ("update audit set first_column = 'close', second_column = now(), "
          "third_column = current_user where id = 1 and kind = 'payload_xxxxxx'")


def _nested(statement: str, depth: int) -> str:
    """`statement` inside `depth` IFs of a procedure."""
    opens = "if a then " * depth
    closes = " end if;" * depth
    return (f"create procedure p() language plpgsql as $$ begin {opens}{statement};"
            f"{closes} end; $$;")


@pytest.mark.parametrize("depth", [0, 1, 2, 3])
@pytest.mark.parametrize(("style", "step"), [("spaces", 2), ("spaces", 4), ("tabs", 4)])
@pytest.mark.parametrize("statement", [INSERT, UPDATE], ids=["insert", "update"])
def test_a_statement_is_laid_out_in_the_width_left_at_its_own_depth(statement, style, step,
                                                                    depth):
    """A row never passes the width, however deep the statement sits (a tab is
    `indent_width` columns), where the margin's width is all a flush body gets."""
    out = fmt(_nested(statement, depth), width=Width(60), indent_style=style, indent_width=step)
    rows = [row.expandtabs(step) for row in out.splitlines()]
    assert max(len(row) for row in rows) <= 60, out
    assert fmt(out, width=Width(60), indent_style=style, indent_width=step) == out


def test_a_flush_body_keeps_the_whole_width_at_every_depth():
    """1.7's layout is a byte-for-byte promise: `body_indent = 0` does not narrow a statement."""
    out = fmt(_nested(INSERT, 3), width=Width(60), body_indent=0)
    assert max(len(row) for row in out.splitlines()) > 60


# ---- THEN ------------------------------------------------------------------------------

def test_then_stays_on_the_condition_row_and_the_arms_step_in():
    sql = ("create procedure p() language plpgsql as $$ begin if a then x := 1; "
           "elsif b then x := 2; else x := 3; end if; end; $$;")
    expected = ("CREATE PROCEDURE p()\nLANGUAGE plpgsql\nAS $$\nBEGIN\n  IF a THEN\n    x := 1;\n"
                "  ELSIF b THEN\n    x := 2;\n  ELSE\n    x := 3;\n  END IF;\nEND;\n$$;\n")
    assert fmt(sql) == expected


def test_then_own_line_is_1_7s_form_one_step_in():
    sql = ("create procedure p() language plpgsql as $$ begin if a then x := 1; "
           "elsif b then x := 2; else x := 3; end if; end; $$;")
    assert fmt(sql, then_placement="own_line") == (
        "CREATE PROCEDURE p()\nLANGUAGE plpgsql\nAS $$\nBEGIN\n  IF a\n    THEN x := 1;\n"
        "  ELSIF b\n    THEN x := 2;\n    ELSE x := 3;\n  END IF;\nEND;\n$$;\n")


def test_a_condition_too_wide_for_then_leaves_it_on_a_row_of_its_own():
    def body(name: str) -> str:
        return ("create procedure p() language plpgsql as $$ begin "
                f"if {name} then\ny := 1;\nend if; end; $$;")

    fits, over = "x" * 70, "x" * 71            # "  IF " + name + " THEN" is 80 columns for 70
    assert f"  IF {fits} THEN\n    y := 1;\n" in fmt(body(fits), width=Width(80))
    assert f"  IF {over}\n  THEN\n    y := 1;\n" in fmt(body(over), width=Width(80))
    assert f"  IF {over}\n  THEN\n    y := 1;\n" not in fmt(body(over), width=Width(0))
    assert f"  IF {over} THEN\n    y := 1;\n" in fmt(body(over), width=Width(0))


def test_a_comment_after_then_stays_after_it_and_a_line_comment_ends_the_row():
    sql = ("create procedure p() language plpgsql as $$ begin if a -- why\n then x := 1; "
           "end if; if b then -- yes\n x := 2; end if; end; $$;")
    out = fmt(sql)
    assert "  IF a -- why\n  THEN\n    x := 1;\n  END IF;\n" in out
    assert "  IF b THEN -- yes\n    x := 2;\n  END IF;\n" in out
    assert fmt(out) == out


def test_an_if_written_on_one_line_stays_on_one_line_when_it_fits():
    sql = "create procedure p() language plpgsql as $$ begin if a then x := 1; end if; end; $$;"
    assert "BEGIN\n  IF a THEN x := 1; END IF;\nEND;" in fmt(sql)
    assert "BEGIN\n  IF a THEN x := 1; END IF;\nEND;" in fmt(sql, then_placement="own_line")


# ---- blank lines -----------------------------------------------------------------------

def test_blank_lines_go_after_as_dollars_and_between_the_elements_when_asked_for():
    one = fmt(TICKET_NEW, body_blank_lines=1)
    assert one.startswith(TICKET_NEW.split("AS $$\n")[0] + "AS $$\n\nDECLARE\n  x INT;\n\nBEGIN\n\n"
                          "  x := 1;\n\n  IF a > 0 THEN\n    RETURN a + 1;\n  END IF;\n\n"
                          "  RETURN x;\n\nEND;\n$$;")
    two = fmt(TICKET_NEW, body_blank_lines=2)
    assert "AS $$\n\n\nDECLARE\n  x INT;\n\n\nBEGIN\n\n\n  x := 1;\n" in two
    assert fmt(one, body_blank_lines=1) == one
    assert fmt(two, body_blank_lines=2) == two


# ---- every setting at once -------------------------------------------------------------

STYLES = [
    {**p, "indent_width": w, "indent_style": s, "keyword_case": c}
    for p, w, s, c in itertools.product(
        [{"preset": name} for name in PRESETS] + [{"preset": "house", **OLD}],
        (2, 4), ("spaces", "tabs"), ("upper", "lower"))]


def _style(spec: dict) -> Style:
    spec = dict(spec)
    return preset_style(spec.pop("preset"), **spec)


def _body_goldens():
    return [sid for sid in SAMPLES
            if DOLLAR.search((FIXTURES / "input" / f"{sid}.sql").read_text())]


def _label(spec: dict) -> str:
    return "-".join(str(v) for v in spec.values())


def _sources():
    """Every golden with a body, and the bodies above."""
    yield from ((sid, (FIXTURES / "input" / f"{sid}.sql").read_text(),
                 DIALECTS.get(sid, "postgres")) for sid in _body_goldens())
    yield "nested", NESTED, "postgres"
    yield "ticket", TICKET_OLD, "postgres"
    yield "docs", (FIXTURES / "docs" / "plpgsql.sql").read_text(), "postgres"


@pytest.mark.parametrize("spec", STYLES, ids=_label)
def test_every_body_is_idempotent_keeps_its_meaning_and_is_not_declined(spec):
    """Whatever the preset, case, indent width and style, a body is laid out (no decline
    that the same body under 1.7's settings did not have), means what it meant, and a second
    run changes nothing."""
    style = _style(spec)
    flush = dataclasses.replace(style, **OLD)
    for name, source, dialect in _sources():
        first = format_sql(source, dialect, style)
        old = collections.Counter(d.reason for d in format_sql(source, dialect, flush).declines)
        assert not collections.Counter(d.reason for d in first.declines) - old, (
            name, first.warnings)
        assert ast_equal(source, first.text, dialect), name
        assert format_sql(first.text, dialect, style).text == first.text, name


# ---- 1.7's look, byte for byte ---------------------------------------------------------

def _kept(sid: str) -> str:
    """The golden as 1.7 wrote it: the copy in `expected_1_7` where #363 moved it."""
    moved = FIXTURES / "expected_1_7" / f"{sid}.sql"
    return (moved if moved.exists() else FIXTURES / "expected" / f"{sid}.sql").read_text()


def _old_look(dialect: str) -> Style:
    """The three settings, except in T-SQL: a T-SQL body is not a `$$` body, its default
    did not change, and an explicit `body_indent = 0` still flushes it, as it did in 1.7."""
    return HOUSE if dialect == "tsql" else Style(**OLD)


@pytest.mark.parametrize("sid", SAMPLES)
def test_the_old_settings_reproduce_every_1_7_golden(sid):
    source = (FIXTURES / "input" / f"{sid}.sql").read_text()
    dialect = DIALECTS.get(sid, "postgres")
    assert format_sql(source, dialect, _old_look(dialect)).text == _kept(sid)


def test_only_goldens_with_a_body_moved():
    moved = {p.stem for p in (FIXTURES / "expected_1_7").glob("*.sql")}
    assert moved
    assert moved <= set(_body_goldens())
    for sid in moved:
        assert (FIXTURES / "expected" / f"{sid}.sql").read_text() != _kept(sid)


CORPUS = TESTS / "corpus"
RECORDED = json.loads((TESTS / "fixtures" / "corpus_1_7.json").read_text())
HASHES = RECORDED["sha1"]
# Two postgres-regress files hold two multi-line statements with no blank line between
# them, left as written in 1.7 because neither was laid out; the between-statements rule
# applies to every pair now (#339). For those the hash is of the 1.7 text without its blank
# lines, so everything but the gap is still held to 1.7.
WITHOUT_BLANK_LINES = RECORDED["sha1_without_blank_lines"]


def without_blank_lines(text: str, dialect: str) -> str:
    """`text` without its blank lines, except those inside a string, a quoted name, a comment
    or a `$$` body, which are data and are held as written."""
    from sqlalign.scan import regions, scan_rules

    top: list[tuple[int, int]] = []
    for a, b in sorted(regions(text, scan_rules(dialect)).items()):
        if not top or a >= top[-1][1]:          # one a string holds (`''`) is not a region
            top.append((a, b))
    opaque = top
    kept, at = [], 0
    for line in text.split("\n"):
        inside = any(a < at < b for a, b in opaque)
        if line.strip() or inside:
            kept.append(line)
        at += len(line) + 1
    return "\n".join(kept)
CORPUS_DIALECTS = {"sql-server-samples": "tsql", "amazon-redshift-utils": "redshift",
                   "postgres-regress": "postgres", "jaffle-shop": "postgres",
                   "dbt-expectations": "postgres"}


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_the_old_settings_reproduce_1_7_on_the_corpus(preset):
    """`corpus_1_7.json` is a hash of each corpus file with a body, formatted by 1.7 under
    this preset (the files of up to 20 KB; the larger ones are held by
    `tools/differential.py --baseline 1.7.0`). The hashes were taken under the locked
    sqlglot: another version prints other text outside the bodies too, so only the locked one
    is compared (the goldens above run under every version). Some entries are deliberate
    exceptions. `dbt:postgres-regress/create_procedure.sql`, re-hashed for #349: 1.7 kept
    `ROW(1, 2)` and `row(...)`, a built-in function name, which now follows the case
    settings. `dbt:amazon-redshift-utils/StoredProcedures__sp_analyze_minimal.sql` and
    `...__sp_check_primary_key.sql`, re-hashed for #367: 1.7 wrote the header's `AS` (and
    the `OR` of `create OR replace`) in upper case under `keyword_case = "lower"` and the
    second run lowered it, so the first run now writes what the second did.
    `postgres-regress/copy.sql` and `create_function_sql.sql` under every preset, re-hashed for
    #372: 1.7 left `stdin`, `stdout` and the `EXPLAIN (verbose, costs off)` option words as
    written, and they now follow `keyword_case`; the letters are the only change.
    `dbt:sql-server-samples/...__pds270-ins-app-systemparameters.sql`, re-hashed for #393: 1.7
    wrote the `N` of each `N'...'` in lower case under `keyword_case = "lower"`, and it is now
    kept as written; the prefix letters are the only change.
    `postgres-regress/create_function_sql.sql` and `create_procedure.sql` under every preset,
    re-hashed for #408 and #409: 1.7 passed through each function whose `LANGUAGE SQL` was in
    upper case, and each `begin transaction isolation level ...`, `for share` and
    `alter table ... drop` body statement; they are laid out now, so the words are the same
    and only their layout and case differ. `dbt:postgres-regress/transactions.sql` likewise: its
    `begin transaction isolation level ...` lines are keywords now and follow the preset's
    keyword case. The same file again for #428: its `READ ONLY`, `READ WRITE` and `DEFERRABLE`
    transaction statements are cased too. `create_function_sql.sql`, `create_procedure.sql` and
    `transactions.sql` under every preset, re-hashed for #500: 1.7 left the type of an argument
    with no name as written beside upper case keywords (`inverse(int)`), and it now follows
    the case settings; the letters are the only change.
    `amazon-redshift-utils/AdminViews__v_generate_external_tbl_ddl.sql` under every preset,
    re-hashed for #570: 1.7 passed through its view, which holds a `$$...$$` string; it is
    laid out now.
    """
    if sqlglot.__version__ != RECORDED["sqlglot"]:
        pytest.skip(f"hashes were taken under sqlglot {RECORDED['sqlglot']}")
    for key in sorted(k for k in HASHES if k.startswith(preset + ":")):
        relative = key.split(":", 1)[1]
        dialect = CORPUS_DIALECTS[relative.split("/", 1)[0]]
        style = preset_style(preset, **({} if dialect == "tsql" else OLD))
        text = format_sql((CORPUS / relative).read_text(encoding="utf-8", errors="replace"),
                          dialect, style).text
        if key in WITHOUT_BLANK_LINES:
            text = without_blank_lines(text, dialect)
            assert hashlib.sha1(text.encode()).hexdigest() == WITHOUT_BLANK_LINES[key], key
        else:
            assert hashlib.sha1(text.encode()).hexdigest() == HASHES[key], key
