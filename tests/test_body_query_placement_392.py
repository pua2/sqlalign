"""`body_query_placement` (#392): where the query of a `$$` body's `FOR r IN SELECT` and
`RETURN QUERY SELECT` starts. `stepped`, the default, puts it a step under those words;
`inline` puts it on their row and hangs the rest of it from there."""
import dataclasses
import itertools

import pytest

from sqlalign import configfile
from sqlalign.cli import main
from sqlalign.config import Width
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, PRESETS, Style, preset_style

VALUES = ("stepped", "inline")
FOR = "for r in select a, b from t where c = 1 loop raise notice 'x'; end loop;"
RETURN = "return query select a, b from t where c = 1;"
INTO = "select a, b into x, y from t where c = 1;"


def proc(body: str) -> str:
    return f"create or replace procedure a.p() language plpgsql as $$ begin {body} end; $$;"


def laid(sql: str, style: Style, dialect: str = "postgres") -> str:
    """`sql` formatted, checked: nothing declined, no token changed, a fixed point."""
    result = format_sql(sql, dialect, style)
    assert not result.warnings and not result.declines, (result.warnings, result.declines)
    assert "".join(result.text.split()).lower() == "".join(sql.split()).lower()
    assert format_sql(result.text, dialect, style).text == result.text
    return result.text


def fmt(sql: str, placement: str = "inline", dialect: str = "postgres", **settings) -> str:
    return laid(sql, Style(body_query_placement=placement, **settings), dialect)


def inside(out: str) -> str:
    return out.split("BEGIN\n", 1)[1].rsplit("\nEND;\n$$", 1)[0]


def switches(sql: str, style: Style, dialect: str = "postgres") -> None:
    """Each placement's output, formatted under the other, is that other's output."""
    styles = [dataclasses.replace(style, body_query_placement=v) for v in VALUES]
    outs = [laid(sql, s, dialect) for s in styles]
    assert laid(outs[1], styles[0], dialect) == outs[0]
    assert laid(outs[0], styles[1], dialect) == outs[1]


def test_stepped_is_the_default():
    assert HOUSE.body_query_placement == "stepped"
    sql = proc(FOR + RETURN + INTO)
    assert laid(sql, Style()) == fmt(sql, "stepped")


def test_a_bad_value_is_refused():
    with pytest.raises(ValueError, match="body_query_placement"):
        Style(body_query_placement="own_line")


def test_for_loop_query_inline():
    assert inside(fmt(proc(FOR))) == (
        "  FOR r IN SELECT a\n"
        "                , b\n"
        "           FROM t\n"
        "           WHERE c = 1\n"
        "  LOOP\n"
        "    RAISE NOTICE 'x';\n"
        "  END LOOP;")


def test_return_query_inline():
    assert inside(fmt(proc(RETURN))) == (
        "  RETURN QUERY SELECT a\n"
        "                    , b\n"
        "               FROM t\n"
        "               WHERE c = 1;")


def test_select_into_starts_on_its_own_row_either_way():
    assert fmt(proc(INTO)) == fmt(proc(INTO), "stepped")
    assert inside(fmt(proc(INTO))).startswith("  SELECT a\n       , b INTO x, y\n")


@pytest.mark.parametrize("query", [
    "with w as (select 1 as a) select a, a as b from w",
    "select a from t union all select b from u",
])
def test_with_and_union_hang_from_the_row(query):
    out = inside(fmt(proc(f"return query {query};")))
    assert out.startswith(f"  RETURN QUERY {query.split()[0].upper()} ")
    assert all(row.startswith(" " * 15) for row in out.split("\n")[1:] if row.strip())
    switches(proc(f"return query {query}; for r in {query} loop null; end loop;"), HOUSE)


def test_a_semicolon_on_its_own_row_stays_under_the_statement():
    out = inside(fmt(proc(RETURN), semicolon_placement="own_line"))
    assert out.endswith("WHERE c = 1\n  ;")


@pytest.mark.parametrize("body", [
    "return query (select a from t) union all (select b from u);",
    "return query values (1), (2);",
    "return query execute 'select 1';",
    "return query select 1;",
    "return query select  1+1;",                     # one row: nothing to hang
    "for r in execute 'select 1' loop null; end loop;",
    "for r in (select a, b from t) loop null; end loop;",
    "for r in values (1), (2) loop null; end loop;",
    "for r in c loop null; end loop;",
    "for i in 1..10 loop null; end loop;",
])
def test_a_head_without_a_hanging_query_is_as_under_stepped(body):
    assert fmt(proc(body)) == fmt(proc(body), "stepped")
    switches(proc(body), HOUSE)


@pytest.mark.parametrize("body", [
    "return query -- why\nselect a, b from t;",
    "for r in -- why\nselect a, b from t loop null; end loop;",
])
def test_a_comment_before_the_query_is_as_under_stepped(body):
    outs = [format_sql(proc(body), "postgres", Style(body_query_placement=v)).text for v in VALUES]
    assert outs[0] == outs[1]


def test_a_comment_above_the_statement_is_kept_above_it():
    assert "  -- why\n  RETURN QUERY SELECT a\n" in fmt(proc("null;\n-- why\n" + RETURN))


@pytest.mark.parametrize("width", [60, 80, 100, 0])
@pytest.mark.parametrize("length", range(10, 90, 3))
def test_no_row_runs_past_the_width_where_stepped_would_wrap_it(width, length):
    name = "n" * length
    sql = proc(f"if x then return query select {name}, b from t where {name} = 1 and b = 2; "
               f"end if; for r in select a, {name} from t loop null; end loop;")
    out = fmt(sql, width=Width(width))
    if width:
        stepped = fmt(sql, "stepped", width=Width(width))
        widest = max(map(len, stepped.split("\n")))
        assert max(map(len, out.split("\n"))) <= max(width, widest)
    switches(sql, Style(width=Width(width)))


def test_a_query_too_wide_to_hang_stays_stepped():
    name = "n" * 50
    sql = proc(f"return query select {name}, b from t;")
    assert fmt(sql, width=Width(60)) == fmt(sql, "stepped", width=Width(60))


@pytest.mark.parametrize("preset,case", list(itertools.product(
    sorted(PRESETS), ("upper", "lower", "capitalize", "preserve"))))
def test_every_preset_and_case_switches_both_ways(preset, case):
    body = (f"{FOR} {RETURN} {INTO} for r in select a from t loop for s in select b from u "
            "loop return query select r.a, s.b; end loop; end loop; "
            "if a or b then return query select a from t where b and c; end if;")
    style = preset_style(preset, keyword_case=case)
    switches(proc(body), style)
    out = laid(proc(body), dataclasses.replace(style, body_query_placement="inline"))
    assert "return query select" in out.lower()


@pytest.mark.parametrize("settings", [
    {"indent_style": "tabs", "indent_width": 4}, {"layout_style": "block"},
    {"boolean_operator_position": "trailing"}, {"semicolon_placement": "own_line"},
    {"then_placement": "own_line"},
])
def test_other_settings_switch_both_ways(settings):
    switches(proc(f"if x then {RETURN} end if; {FOR}"), Style(**settings))


def test_a_function_and_a_do_body():
    function = ("create function f() returns table (a int, b int) language plpgsql as $$ begin "
                f"{RETURN} end; $$;")
    assert "  RETURN QUERY SELECT a\n" in fmt(function)
    switches(function, HOUSE)
    do = f"do $$ begin {FOR} end $$;"
    assert "  FOR r IN SELECT a\n" in fmt(do, format_script_bodies=True)
    switches(do, Style(format_script_bodies=True))


def test_redshift():
    switches(proc(FOR), HOUSE, "redshift")
    assert "  FOR r IN SELECT a\n" in fmt(proc(FOR), dialect="redshift")


@pytest.mark.parametrize("sql", [
    "select a, b from t where c = 1;", "explain select a from t;",
    "insert into t (a) select a from u;",
])
def test_statements_outside_a_body_are_unchanged(sql):
    assert fmt(sql) == fmt(sql, "stepped")


def test_the_1_7_look_is_not_touched():
    old = {"body_indent": 0, "body_blank_lines": 1, "then_placement": "own_line"}
    assert fmt(proc(FOR + RETURN), **old) == fmt(proc(FOR + RETURN), "stepped", **old)


def test_config_and_flag(tmp_path, capsys):
    assert 'body_query_placement = "stepped"' in configfile.starter(HOUSE)
    path = tmp_path / "q.sql"
    path.write_text(proc(RETURN), encoding="utf-8")
    args = [str(path), "--dialect", "postgres", "--isolated", "--no-cache", "--stdout"]
    main([*args, "--body-query-placement", "inline"])
    assert "RETURN QUERY SELECT a" in capsys.readouterr().out
    (tmp_path / ".sqlalign.toml").write_text('body_query_placement = "inline"\n', encoding="utf-8")
    main([str(path), "--dialect", "postgres", "--no-cache", "--stdout"])
    assert "RETURN QUERY SELECT a" in capsys.readouterr().out


def test_a_row_that_ends_at_the_width_still_hangs():
    sql = proc("return query select " + "n" * 60 + ", b from t;")
    widest = max(map(len, fmt(sql, width=Width(0)).split("\n")))
    assert fmt(sql, width=Width(widest)) == fmt(sql, width=Width(0))
    assert fmt(sql, width=Width(widest - 1)) == fmt(sql, "stepped", width=Width(widest - 1))


def test_the_query_is_laid_out_in_the_width_left_past_the_words():
    sql = proc("return query select a from t where b in (100001, 200002, 300003, 400004, 500005);")
    out = fmt(sql, width=Width(60))
    assert "  RETURN QUERY SELECT a\n" in out
    assert max(map(len, out.split("\n"))) <= 60


def test_with_the_width_off_a_long_query_hangs():
    sql = proc("return query select " + "n" * 200 + ", b from t;")
    assert "  RETURN QUERY SELECT " in fmt(sql, width=Width(0))
