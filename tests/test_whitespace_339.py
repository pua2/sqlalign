"""Whitespace hygiene and blank-line settings (#339).

Trailing whitespace goes (after a `;`, on a blank line, after a comment), the rule between
statements holds whether or not a statement was laid out, and five settings steer the rest:
`strip_trailing_whitespace`, `final_newline`, `max_blank_lines`,
`keep_blank_lines_in_statement` and `tsql_body_blank_lines`.

Whitespace inside a string, in a block comment's own lines and in a statement left as written
stays exactly as written; each test of a setting also checks that, in every dialect, under both
keyword cases, with tabs and with indent_width 4, and that the result is a fixed point.
"""
import re
import sys

import pytest

from sqlalign.cli import main
from sqlalign.config import Width
from sqlalign.configfile import build_style, describe, load_settings, starter
from sqlalign.formatter import ast_equal, format_sql
from sqlalign.gui import CONTROLS, default_settings, style_from
from sqlalign.sqlfluffconfig import sqlfluff_config
from sqlalign.style import HOUSE, PRESETS, Style

DIALECT_NAMES = ("postgres", "redshift", "snowflake", "tsql", "databricks")
STYLES = {
    "upper": {},
    "lower": {"keyword_case": "lower"},
    "tabs": {"indent_style": "tabs"},
    "width4": {"indent_width": 4},
    **{f"preset-{name}": {"preset": name} for name in sorted(PRESETS)},
}


def style_of(kwargs, **more) -> Style:
    kwargs = {**kwargs, **more}
    preset = kwargs.pop("preset", None)
    return build_style({}, {"preset": preset, **kwargs}) if preset else Style(**kwargs)


def run(text, dialect="postgres", style=None):
    result = format_sql(text, dialect, style or HOUSE)
    assert result.warnings == [], result.warnings
    return result.text


def trailing(text):
    """The lines that end in a blank."""
    return [line for line in text.split("\n") if line != line.rstrip(" \t")]


def blank_runs(text):
    runs, count = [], 0
    for line in text.split("\n")[:-1]:
        if line.strip():
            if count:
                runs.append(count)
            count = 0
        else:
            count += 1
    return runs + ([count] if count else [])


# ---- trailing whitespace ----------------------------------------------------------------

AFTER_SEMI = "select a from t;   \n\n   \nselect b from u;\t\n"


@pytest.mark.parametrize("dialect", DIALECT_NAMES)
@pytest.mark.parametrize("name", STYLES)
def test_whitespace_after_a_semicolon_and_on_blank_lines_goes(dialect, name):
    style = style_of(STYLES[name])
    out = run(AFTER_SEMI, dialect, style)
    assert trailing(out) == []
    assert run(out, dialect, style) == out
    assert ast_equal(AFTER_SEMI, out, dialect)


@pytest.mark.parametrize("dialect", DIALECT_NAMES)
@pytest.mark.parametrize("name", ["upper", "lower", "tabs", "width4"])
def test_whitespace_after_a_comment_goes_but_a_comments_own_lines_stay(dialect, name):
    style = style_of(STYLES[name])
    text = ("select a from t; -- note   \n"
            "/* kept   \n   text */   \n"
            "-- own line   \n"
            "select b from u;\n")
    out = run(text, dialect, style)
    assert "; -- note\n" in out
    assert "/* kept   \n   text */\n" in out
    assert "-- own line\n" in out
    assert run(out, dialect, style) == out


@pytest.mark.parametrize("dialect", DIALECT_NAMES)
def test_a_string_literal_keeps_the_whitespace_inside_it(dialect):
    text = "select 'a   \n   b  ' as c   from t;  \n"
    out = format_sql(text, dialect).text       # some dialects keep this one as written
    assert "'a   \n   b  '" in out
    assert trailing(out) == ["SELECT 'a   "]
    assert out.endswith(";\n")
    assert format_sql(out, dialect).text == out


def test_a_quoted_name_and_an_escape_string_keep_theirs():
    out = format_sql('select e\'x   \n  y  \' as "a  \n b  " from t;   \n', "postgres").text
    assert "e'x   \n  y  '" in out.lower()
    assert '"a  \n b  "' in out
    assert not out.rstrip("\n").endswith(" ")


def test_a_skipped_statement_is_byte_identical_whitespace_after_it_included():
    text = ("-- sqlalign: skip\n"
            "select a   ,\n"
            "   b   \n"
            "  from t ;   \n"
            "\n"
            "select 1;\n")
    out = run(text)
    assert out.startswith("-- sqlalign: skip\nselect a   ,\n   b   \n  from t ;   \n")


def test_a_declined_statement_keeps_its_rows_but_not_what_follows_its_semicolon():
    text = "vacuum   \n  t  ;   \n\n  \nselect 1;\n"
    out = format_sql(text, "postgres").text
    assert out.startswith("VACUUM   \n  t  ;\n")
    assert trailing(out) == ["VACUUM   "]


def test_an_off_region_is_not_touched_at_all():
    text = ("select 1;   \n-- sqlalign: off\nselect   2 ;   \n  \n-- sqlalign: on\nselect 3;   \n")
    out = run(text)
    assert "select   2 ;   \n  \n" in out
    assert out.endswith("SELECT 3;\n")


def test_lines_outside_the_range_are_byte_identical():
    text = "select 1;   \n\nselect 2;   \n"
    out = format_sql(text, "postgres", HOUSE, lines=((3, 3),)).text
    assert out.startswith("select 1;   \n")
    assert out.endswith("SELECT 2;\n")


def test_the_setting_off_leaves_it_as_written():
    style = Style(strip_trailing_whitespace=False)
    assert run(AFTER_SEMI, "postgres", style) == "SELECT a\nFROM t;   \n\nSELECT b\nFROM u;\t\n"
    assert run(run(AFTER_SEMI, "postgres", style), "postgres", style) == run(
        AFTER_SEMI, "postgres", style)


def test_crlf_input_loses_its_trailing_whitespace_and_keeps_crlf():
    text = "select a from t;   \r\n   \r\nselect b from u;  \r\n"
    out = run(text)
    assert out == "SELECT a\r\nFROM t;\r\n\r\nSELECT b\r\nFROM u;\r\n"
    assert run(out) == out


# ---- the final newline ------------------------------------------------------------------

@pytest.mark.parametrize("dialect", DIALECT_NAMES)
@pytest.mark.parametrize("name", ["upper", "lower", "tabs", "width4"])
@pytest.mark.parametrize("ending", ["", "\n", "\n\n\n\n", "   \n  \n"])
def test_ensure_ends_the_file_with_exactly_one_line_break(dialect, name, ending):
    style = style_of(STYLES[name], final_newline="ensure")
    out = run("select a from t;" + ending, dialect, style)
    assert out.endswith(";\n") and not out.endswith("\n\n")
    assert run(out, dialect, style) == out


def test_keep_leaves_the_ending_as_it_was_written():
    assert run("select 1;") == "SELECT 1;"
    assert run("select 1;\n\n\n\n") == "SELECT 1;\n\n\n\n"
    assert run("select 1;  \n  \n\n") == "SELECT 1;\n\n\n"


def test_ensure_adds_the_line_break_after_a_comment_and_to_crlf_files():
    ensure = Style(final_newline="ensure")
    assert run("select 1; -- end", "postgres", ensure) == "SELECT 1; -- end\n"
    assert run("select 1;\r\nselect 2;", "postgres", ensure) == "SELECT 1;\r\nSELECT 2;\r\n"


def test_ensure_leaves_an_empty_file_and_an_unterminated_literal_alone():
    ensure = Style(final_newline="ensure")
    assert format_sql("", "postgres", ensure).text == ""
    open_string = "select 'abc   \n"
    assert format_sql(open_string, "postgres", ensure).text.endswith("'abc   \n")
    assert format_sql("select 'abc", "postgres", ensure).text.endswith("'abc")
    assert format_sql("select 1; /* open", "postgres", ensure).text.endswith("/* open")


# ---- max_blank_lines --------------------------------------------------------------------

RUNS = "select 1;\n\n\n\n\nselect 2;\n\n\nselect 3;\n"


@pytest.mark.parametrize("dialect", DIALECT_NAMES)
@pytest.mark.parametrize("name", ["upper", "lower", "tabs", "width4"])
@pytest.mark.parametrize("cap", [0, 1, 2])
def test_a_longer_run_is_cut_to_the_cap(dialect, name, cap):
    style = style_of(STYLES[name], max_blank_lines=cap)
    out = run(RUNS, dialect, style)
    assert blank_runs(out) == ([cap, cap] if cap else [])
    assert run(out, dialect, style) == out


def test_unset_leaves_a_run_as_long_as_it_was():
    assert blank_runs(run(RUNS)) == [4, 2]


def test_a_cap_removes_the_blank_lines_a_file_begins_with():
    out = run("\n\n  \nselect 1;\n", "postgres", Style(max_blank_lines=1))
    assert out == "SELECT 1;\n"
    assert run("\n\nselect 1;\n") == "\n\nSELECT 1;\n"


def test_a_cap_does_not_touch_blank_lines_in_a_string_or_a_kept_statement():
    text = "select 'a\n\n\n\nb' as c;\n-- sqlalign: skip\nselect 1,\n\n\n\n2;\n"
    out = run(text, "postgres", Style(max_blank_lines=1))
    assert "'a\n\n\n\nb'" in out
    assert "select 1,\n\n\n\n2;" in out


def test_a_cap_below_a_count_the_style_forces_is_refused():
    with pytest.raises(ValueError, match="max_blank_lines"):
        Style(max_blank_lines=1, blank_lines_between_statements=2)
    with pytest.raises(ValueError, match="max_blank_lines"):
        Style(max_blank_lines=0, body_blank_lines=1)
    with pytest.raises(ValueError, match="max_blank_lines"):
        Style(max_blank_lines=1, tsql_body_blank_lines=2)


# ---- the rule between statements applies to every pair ----------------------------------

PAIR = "SELECT a\nFROM t;{gap}SELECT b\nFROM u;\n"


@pytest.mark.parametrize("dialect", DIALECT_NAMES)
@pytest.mark.parametrize("gap", ["\n", "\n\n", "\n\n\n\n\n", "\n   \n  \n", "\n\t\n"])
def test_two_multi_line_statements_get_one_blank_line_however_they_were_written(dialect, gap):
    text = PAIR.format(gap=gap)
    out = run(text, dialect)
    assert out == PAIR.format(gap="\n\n")
    assert run(out, dialect) == out


def test_check_fails_for_a_file_with_no_blank_line_and_one_with_four():
    for gap in ("\n", "\n\n\n\n\n"):
        assert format_sql(PAIR.format(gap=gap), "postgres").text != PAIR.format(gap=gap)


def test_a_forced_count_is_exact_whatever_whitespace_the_gap_holds():
    text = "select a from t;\n   \n\t\nselect b from u;\n"
    assert run(text, "postgres", Style(blank_lines_between_statements=0)) == (
        "SELECT a\nFROM t;\nSELECT b\nFROM u;\n")
    assert run(text, "postgres", Style(blank_lines_between_statements=1)) == (
        "SELECT a\nFROM t;\n\nSELECT b\nFROM u;\n")


def test_a_one_line_pair_still_keeps_the_adjacency_it_had():
    assert run("select 1;\nselect 2;\n") == "SELECT 1;\nSELECT 2;\n"
    assert run("select 1;\n\nselect 2;\n") == "SELECT 1;\n\nSELECT 2;\n"


# ---- keep_blank_lines_in_statement ------------------------------------------------------

BLANKS = ("select a,\n\n\n b,\n -- c\n\n d\n\nfrom t\n\nwhere x = 1\n\n  and y = 2\n\n"
          "order by a;\n")


@pytest.mark.parametrize("dialect", DIALECT_NAMES)
@pytest.mark.parametrize("name", ["upper", "lower", "tabs", "width4"])
@pytest.mark.parametrize("comma", ["leading", "trailing"])
def test_a_blank_line_between_two_rows_is_kept(dialect, name, comma):
    style = style_of(STYLES[name], keep_blank_lines_in_statement=True, comma_position=comma)
    out = run(BLANKS, dialect, style)
    assert blank_runs(out) == [2, 1, 1, 1, 1, 1], out
    assert run(out, dialect, style) == out
    assert ast_equal(BLANKS, out, dialect)


def test_the_blank_line_goes_above_a_leading_comma_and_above_a_trailing_ones_item():
    leading = run("select a,\n\n b from t;", "postgres",
                  Style(keep_blank_lines_in_statement=True))
    assert leading == "SELECT a\n\n     , b\nFROM t;\n".rstrip("\n")
    trailing_ = run("select a,\n\n b from t;", "postgres",
                    Style(keep_blank_lines_in_statement=True, comma_position="trailing"))
    assert trailing_ == "SELECT a,\n\n       b\nFROM t;"


def test_and_or_work_the_same_way():
    text = ("select 1 from t where aaaaaaaaaaaaaa = 1 and\n\n bbbbbbbbbbbbbbbbb = 2 or\n\n"
            " ccccccccccccccc = 3 and dddddddddddddd = 4;")
    expected = {
        "leading": ("SELECT 1\nFROM t\nWHERE aaaaaaaaaaaaaa = 1\n\n"
                    "      AND bbbbbbbbbbbbbbbbb = 2\n"
                    "\n   OR ccccccccccccccc = 3\n      AND dddddddddddddd = 4;"),
        "trailing": ("SELECT 1\nFROM t\nWHERE aaaaaaaaaaaaaa = 1 AND\n\n          "
                     "bbbbbbbbbbbbbbbbb = 2 OR\n\n      ccccccccccccccc = 3 AND\n          "
                     "dddddddddddddd = 4;")}
    for position, want in expected.items():
        style = Style(keep_blank_lines_in_statement=True, boolean_operator_position=position,
                      width=Width(width=40))
        out = run(text, "postgres", style)
        assert out == want
        assert run(out, "postgres", style) == out


def test_a_gap_the_layout_writes_on_one_row_has_no_row_break_to_keep():
    out = run("select f(a,\n\n b) from t;", "postgres", Style(keep_blank_lines_in_statement=True))
    assert out == "SELECT f(a, b)\nFROM t;"


def test_the_cap_limits_a_kept_run():
    style = Style(keep_blank_lines_in_statement=True, max_blank_lines=1)
    out = run("select a,\n\n\n\n b from t;", "postgres", style)
    assert blank_runs(out) == [1]


def test_off_by_default_drops_them_as_ever():
    assert run("select a,\n\n b\n\nfrom t;") == "SELECT a\n     , b\nFROM t;"


def test_a_blank_line_inside_a_string_is_not_one():
    style = Style(keep_blank_lines_in_statement=True)
    out = run("select 'a\n\n\nb' as c, d from t;", "postgres", style)
    assert out == "SELECT 'a\n\n\nb' AS c\n     , d\nFROM t;"


def test_a_blank_line_in_a_t_sql_body_statement_is_kept_inside_it():
    text = ("create procedure p as begin\nselect a,\n\n b from t;\nselect 1;\nend\n")
    style = Style(keep_blank_lines_in_statement=True)
    out = run(text, "tsql", style)
    assert "a\n\n" in out.replace(",", "")
    assert run(out, "tsql", style) == out


# ---- tsql_body_blank_lines --------------------------------------------------------------

TSQL_BODY = ("create procedure p as\nbegin\nselect 1;\nselect 2;\n\nselect a, b\nfrom t\n"
             "where x = 1;\nselect 3;\nend\n")


def test_unset_keeps_the_house_rule_in_a_t_sql_body():
    assert blank_runs(run(TSQL_BODY, "tsql")) == [1, 1]


@pytest.mark.parametrize("count", [0, 1, 2])
@pytest.mark.parametrize("name", ["upper", "lower", "tabs", "width4"])
def test_an_integer_puts_exactly_that_many_between_every_pair(count, name):
    style = style_of(STYLES[name], tsql_body_blank_lines=count)
    out = run(TSQL_BODY, "tsql", style)
    assert blank_runs(out) == ([count] * 3 if count else [])
    assert run(out, "tsql", style) == out
    assert ast_equal(TSQL_BODY, out, "tsql")


@pytest.mark.parametrize("sql,gaps", [
    ("create function dbo.f(@a int) returns int as begin declare @x int; set @x = 1; "
     "return @x; end\n", 2),
    ("create trigger tr on t after insert as begin select 1; select 2; end\n", 1),
    ("begin\nselect 1;\nselect 2;\nend\n", 1)], ids=["function", "trigger", "script block"])
@pytest.mark.parametrize("count", [0, 2])
def test_functions_triggers_and_script_blocks_take_it_too(sql, gaps, count):
    style = Style(tsql_body_blank_lines=count)
    out = run(sql, "tsql", style)
    assert blank_runs(out) == ([count] * gaps if count else [])
    assert run(out, "tsql", style) == out
    if not sql.startswith("create function"):       # sqlglot reads a function body as text
        assert ast_equal(sql, out, "tsql")


def test_the_dollar_body_setting_does_not_reach_a_t_sql_body_and_the_reverse():
    pg = ("create function f() returns int language plpgsql as $$\nbegin\nselect 1;\n"
          "return 2;\nend;\n$$;")
    assert run(pg, "postgres", Style(tsql_body_blank_lines=2)) == run(pg, "postgres")
    assert run(TSQL_BODY, "tsql", Style(body_blank_lines=2)) == run(TSQL_BODY, "tsql")


# ---- plumbing ---------------------------------------------------------------------------

def test_defaults():
    assert HOUSE.strip_trailing_whitespace is True
    assert HOUSE.final_newline == "keep"
    assert HOUSE.max_blank_lines is None
    assert HOUSE.keep_blank_lines_in_statement is False
    assert HOUSE.tsql_body_blank_lines is None


@pytest.mark.parametrize("kwargs", [
    {"strip_trailing_whitespace": "yes"}, {"keep_blank_lines_in_statement": 1},
    {"final_newline": "always"}, {"max_blank_lines": -1}, {"max_blank_lines": True},
    {"tsql_body_blank_lines": -1}, {"tsql_body_blank_lines": 1.5}])
def test_invalid_values_are_refused(kwargs):
    with pytest.raises(ValueError):
        Style(**kwargs)


def test_config_file_keys_reach_the_style(tmp_path):
    path = tmp_path / ".sqlalign.toml"
    path.write_text("strip_trailing_whitespace = false\nfinal_newline = \"ensure\"\n"
                    "max_blank_lines = 2\nkeep_blank_lines_in_statement = true\n"
                    "tsql_body_blank_lines = 1\n")
    style = build_style(load_settings(path)[0])
    assert (style.strip_trailing_whitespace, style.final_newline, style.max_blank_lines,
            style.keep_blank_lines_in_statement, style.tsql_body_blank_lines) == (
        False, "ensure", 2, True, 1)


@pytest.mark.parametrize("kwargs", [
    {}, {"max_blank_lines": 2, "tsql_body_blank_lines": 1, "final_newline": "ensure",
         "strip_trailing_whitespace": False, "keep_blank_lines_in_statement": True}])
def test_show_config_round_trips(tmp_path, kwargs):
    path = tmp_path / ".sqlalign.toml"
    path.write_text(describe(Style(**kwargs)))
    assert build_style(load_settings(path)[0]) == Style(**kwargs)


def test_init_lists_every_new_setting():
    text = starter(HOUSE)
    for name in ("strip_trailing_whitespace", "final_newline", "max_blank_lines",
                 "keep_blank_lines_in_statement", "tsql_body_blank_lines"):
        assert f"# {name} =" in text


def test_flags_reach_the_run(tmp_path):
    sql = tmp_path / "q.sql"
    sql.write_text("select a from t;   \n\n\n\n\nselect b from u;")
    assert main(["--max-blank-lines", "1", "--final-newline", "ensure", str(sql)]) == 0
    assert sql.read_text() == "SELECT a\nFROM t;\n\nSELECT b\nFROM u;\n"
    sql.write_text("select a from t;   \n")
    assert main(["--no-strip-trailing-whitespace", str(sql)]) == 0
    assert sql.read_text() == "SELECT a\nFROM t;   \n"
    sql.write_text("select a,\n\n b from t;\n")
    assert main(["--keep-blank-lines-in-statement", str(sql)]) == 0
    assert sql.read_text() == "SELECT a\n\n     , b\nFROM t;\n"
    sql.write_text("create procedure p as begin select 1; select 2; end\n")
    assert main(["--dialect", "tsql", "--tsql-body-blank-lines", "2", str(sql)]) == 0
    assert "SELECT 1;\n\n\n  SELECT 2;" in sql.read_text()


def test_check_flags_a_file_that_differs_only_in_trailing_whitespace(tmp_path):
    sql = tmp_path / "q.sql"
    sql.write_text("SELECT 1;   \n")
    assert main(["--check", str(sql)]) == 1
    sql.write_text("SELECT 1;\n")
    assert main(["--check", str(sql)]) == 0


def test_the_settings_panel_has_a_control_for_each():
    names = {control["name"] for control in CONTROLS}
    assert {"strip_trailing_whitespace", "final_newline", "max_blank_lines",
            "keep_blank_lines_in_statement", "tsql_body_blank_lines"} <= names
    panel = style_from(default_settings())
    assert (panel.strip_trailing_whitespace, panel.final_newline, panel.max_blank_lines,
            panel.keep_blank_lines_in_statement, panel.tsql_body_blank_lines) == (
        True, "keep", None, False, None)


def test_the_generated_sqlfluff_config_sets_the_blank_line_limits():
    default = sqlfluff_config(HOUSE, "postgres")
    assert "layout.newlines" not in default
    capped = sqlfluff_config(Style(max_blank_lines=2), "postgres")
    assert re.search(r"\[sqlfluff:rules:layout.newlines\]\n"
                     r"maximum_empty_lines_between_statements = 2\n"
                     r"maximum_empty_lines_between_batches = 2\n"
                     r"maximum_empty_lines_inside_statements = 0\n", capped)
    assert "maximum_empty_lines_inside_statements = 1" in sqlfluff_config(
        Style(max_blank_lines=2), "tsql")
    kept = sqlfluff_config(Style(max_blank_lines=2, keep_blank_lines_in_statement=True),
                           "postgres")
    assert "maximum_empty_lines_inside_statements = 2" in kept
    forced = sqlfluff_config(Style(blank_lines_between_statements=1), "postgres")
    assert ("minimum_empty_lines_between_statements = 1\n"
            "maximum_empty_lines_between_statements = 1") in forced


# ---- sqlfluff agrees --------------------------------------------------------------------

def _lint_whitespace_rules(tmp_path, text, style, dialect="postgres"):
    """What sqlfluff's LT01, LT12, LT13 and LT15 say about `text` under the config sqlalign
    generates for `style`, with the `layout` group switched back on."""
    import json
    import subprocess
    import sys

    pytest.importorskip("sqlfluff")
    config = sqlfluff_config(style, dialect)
    config = "\n".join(line for line in config.split("\n")
                       if not line.startswith("exclude_rules"))
    (tmp_path / ".sqlfluff").write_text(config)
    (tmp_path / "q.sql").write_text(text)
    done = subprocess.run(
        [sys.executable, "-m", "sqlfluff", "lint", "--rules", "LT01,LT12,LT13,LT15",
         "--format", "json", "q.sql"], capture_output=True, text=True, cwd=tmp_path)
    return [(v["code"], v["start_line_no"]) for f in json.loads(done.stdout)
            for v in f["violations"]]


MESSY = ("\n\nselect 1;   \n\n\n\n\nselect a,\n\n\n b\nfrom t\n\nwhere x = 1;  \n\n\n\n"
         "select 3 -- c   \n;\n")


@pytest.mark.parametrize("kwargs", [
    {"final_newline": "ensure", "max_blank_lines": 1},
    {"final_newline": "ensure", "max_blank_lines": 2, "keep_blank_lines_in_statement": True},
    {"final_newline": "ensure", "max_blank_lines": 1, "blank_lines_between_statements": 1},
    {"final_newline": "ensure", "max_blank_lines": 0},
])
def test_sqlfluffs_whitespace_rules_agree_with_the_output(tmp_path, kwargs):
    """With the limits set, LT01, LT12, LT13 and LT15 find nothing in the output; without
    `max_blank_lines` a file may keep the blank lines it began with (LT13) and runs past
    sqlfluff's own limit (LT15), which is what the setting is for."""
    style = Style(**kwargs)
    out = run(MESSY, "postgres", style)
    assert _lint_whitespace_rules(tmp_path, out, style) == []


# ---- review of #373 --------------------------------------------------------------------

ENSURE = Style(final_newline="ensure")


@pytest.mark.parametrize("sql", [
    "select 'it''s' as x from t;\n\n\n",
    "select 1 -- it's\n;\n\n\n",
    "select 1; -- it's\n\n\n",
    "create function f() returns int as $$ begin return 1; end $$ language plpgsql;\n\n\n",
    'select "a""b" from t;\n\n',
    "select 1;\n\n\n",
], ids=["doubled quote", "apostrophe comment", "apostrophe trailing comment", "dollar body",
        "doubled quoted name", "plain"])
def test_ensure_ends_a_file_whose_strings_nest_quotes(sql):
    out = run(sql, "postgres", ENSURE)
    assert out.endswith("\n") and not out.endswith("\n\n")
    assert run(out, "postgres", ENSURE) == out


def test_ensure_leaves_a_file_that_ends_inside_a_string_or_comment():
    assert format_sql("select 'abc", "postgres", ENSURE).text == "select 'abc"
    assert format_sql("select 1; /* open", "postgres", ENSURE).text.endswith("/* open")


def test_ensure_applies_after_a_skipped_last_statement():
    assert run("-- sqlalign: skip\nselect   2;\n\n\n", "postgres", ENSURE) == (
        "-- sqlalign: skip\nselect   2;\n")
    assert run("-- sqlalign: skip\nselect   2;   \n\n", "postgres", ENSURE) == (
        "-- sqlalign: skip\nselect   2;   \n")


def test_ensure_trims_only_newlines_and_leaves_the_last_rows_own_blanks_to_strip():
    kept = Style(final_newline="ensure", strip_trailing_whitespace=False)
    assert run("select 1; -- c   ", "postgres", kept) == "SELECT 1; -- c   \n"
    assert run("select 1;\nGO   ", "tsql", ENSURE) == "SELECT 1;\nGO   \n"
    assert run("select 1; -- c   ", "postgres", ENSURE) == "SELECT 1; -- c\n"


BULK = ("CREATE PROCEDURE p AS\nBEGIN\n    SELECT a FROM t;\n    BULK INSERT t FROM 'x'\n"
        "      \n\n\n     WITH (FIELDTERMINATOR = ',');\nEND;\n")


@pytest.mark.parametrize("style", [Style(), Style(max_blank_lines=0), Style(max_blank_lines=1),
                                   Style(tsql_body_blank_lines=0)])
def test_a_declined_statement_in_a_body_keeps_its_own_rows(style):
    out = format_sql(BULK, "tsql", style).text
    assert "FROM 'x'\n      \n\n\n" in out
    assert format_sql(out, "tsql", style).text == out


def test_the_rule_between_statements_follows_a_comment_block():
    a, b = "SELECT a\n     , b\nFROM t;\n", "SELECT c\n     , d\nFROM u;\n"
    for gap in ("-- note\n", "\n\n\n\n-- note\n", "/* c */\n"):
        out = run(a + gap + b)
        assert out[len(a) - 1:].startswith("\n\n" + gap.lstrip("\n"))
    # What sits between the comment block and its statement is kept, up to the cap.
    assert run(a + "-- note\n\n\n\n" + b).count("\n\n\n\nSELECT c") == 1
    assert "\n\n-- note\n\nSELECT c" in run(a + "-- note\n\n\n\n" + b, "postgres",
                                               Style(max_blank_lines=1))
    assert run(a + "-- note\n" + b, "postgres", Style(blank_lines_between_statements=2))[
        len(a) - 1:].startswith("\n\n\n-- note\n")


def test_blank_lines_around_a_batch_separator_are_the_same_whatever_was_written():
    a, b = "SELECT a\n     , b\nFROM t;\n", "SELECT c\n     , d\nFROM u;\n"
    plain = run(a + "GO\n" + b, "tsql")
    assert run(a + "\n\n\nGO\n" + b, "tsql") == plain
    assert run(a + "GO\n\n\n\n" + b, "tsql") == plain
    forced = Style(blank_lines_between_statements=2)
    assert run(a + "\n\n\nGO\n\n" + b, "tsql", forced) == run(a + "GO\n" + b, "tsql", forced)


def test_a_tsql_body_count_keeps_a_label_and_its_statement_and_try_with_catch_together():
    sql = ("create procedure p as\nbegin\nbegin try\nselect 1;\nend try\nbegin catch\n"
           "select 2;\nend catch\nlbl:\nselect 3;\nselect 4;\nend;\n")
    for count in (0, 2):
        out = run(sql, "tsql", Style(tsql_body_blank_lines=count))
        assert "END TRY\n  BEGIN CATCH" in out
        assert "lbl:\n  SELECT 3" in out.replace("LBL:", "lbl:")
        assert run(out, "tsql", Style(tsql_body_blank_lines=count)) == out


@pytest.mark.parametrize("tag", ["{% set x = 1 %}", "{{ config(materialized='table') }}",
                                 "{% if true %}", "{# note #}"])
def test_whitespace_after_a_template_tag_goes_like_any_line_end(tag):
    sql = f"{tag}   \nselect a,\n b from t\n{{% endif %}}   \n"
    out = run(sql, "snowflake", Style())
    assert all(line == line.rstrip() for line in out.split("\n")), repr(out)
    assert tag in out
    kept = run(sql, "snowflake", Style(strip_trailing_whitespace=False))
    assert f"{tag}   " in kept


def test_a_cap_of_zero_with_a_blank_after_with_is_refused():
    with pytest.raises(ValueError, match=r"blank_after_with.*max_blank_lines"):
        Style(max_blank_lines=0, blank_after_with="add")
    Style(max_blank_lines=1, blank_after_with="add")
    Style(max_blank_lines=0, blank_after_with="drop")


SQLFLUFF_INPUTS = [
    ("tsql", "CREATE PROCEDURE p AS\nBEGIN\n SELECT a, b FROM t;\n SELECT c FROM u;\nEND;\n"),
    ("tsql", "select 1;\nGO\nselect 2;\n"),
    ("tsql", "select 1;\n\n\n\nGO\n\n\nselect 2;\n"),
    ("postgres", "select a,\n\n\n b from t;\n"),
    ("tsql", "select a,\n\n\n b from t;\nGO\nselect 1;\n"),
    ("postgres", "select 1;\n\n\n\nselect 2;\n\n\nselect 3;\n"),
    ("postgres", "select a,\n b from t;\n-- c\n\n\n\nselect c,\n d from u;\n"),
    ("tsql", "select a,\n b from t;\n-- c\n\n\n\nselect c,\n d from u;\n"),
]


def test_sqlfluffs_blank_line_rules_agree_with_every_combination_of_the_settings():
    import itertools

    pytest.importorskip("sqlfluff")
    from sqlfluff.core import FluffConfig, Linter

    checked = 0
    for cap, between, keep, body in itertools.product(
            (None, 0, 1, 2), (None, 0, 1, 2), (False, True), (None, 0, 1, 2)):
        if (cap, between, keep, body) == (None, None, False, None):
            continue                    # no setting in use: no section, sqlfluff's own limits
        if cap is not None and any(v is not None and v > cap for v in (between, body)):
            continue
        style = Style(max_blank_lines=cap, blank_lines_between_statements=between,
                      keep_blank_lines_in_statement=keep, tsql_body_blank_lines=body,
                      final_newline="ensure")
        for dialect, sql in SQLFLUFF_INPUTS:
            config = "\n".join(line for line in sqlfluff_config(style, dialect).split("\n")
                               if not line.startswith("exclude_rules"))
            linter = Linter(config=FluffConfig.from_string(
                config, overrides={"rules": "LT01,LT12,LT13,LT15"}))
            out = format_sql(sql, dialect, style).text
            found = [(v.rule_code(), v.line_no) for v in linter.lint_string(out).get_violations()]
            assert not found, (style, dialect, sql, out, found)
            checked += 1
    assert checked > 200


# ---- second review of #373 ---------------------------------------------------------------

COPY_DATA = [
    ("copy t from stdin;\nab;cd  \n\n\nef;  \n\\.\n", "ab;cd  \n\n\nef;  \n\\."),
    ("copy t (a, b) from stdin with (format csv, delimiter ';');\n1;x;  \n\n\n2;y;  \n\\.\n",
     "1;x;  \n\n\n2;y;  \n\\."),
]


@pytest.mark.parametrize("case", ["upper", "lower"])
@pytest.mark.parametrize("sql,data", COPY_DATA, ids=["semicolons", "delimiter"])
@pytest.mark.parametrize("style", [{}, {"max_blank_lines": 0}, {"max_blank_lines": 1},
                                   {"blank_lines_between_statements": 0}])
def test_copy_data_is_never_touched(sql, data, style, case):
    out = format_sql(sql, "postgres", Style(keyword_case=case, **style)).text
    assert data in out
    assert format_sql(out, "postgres", Style(keyword_case=case, **style)).text == out


def test_a_second_copy_straight_after_the_first_ones_data_keeps_its_data_too():
    sql = ("copy t from stdin;\na;b  \n\\.\ncopy u from stdin;\nc;d  \n\n\n\\.\n"
           "select a,\n b from t;\nselect c,\n d from u;\n")
    out = format_sql(sql, "postgres", Style(max_blank_lines=0)).text
    assert "a;b  \n\\.\n" in out and "c;d  \n\n\n\\.\n" in out
    assert "\ncopy u from stdin;\nc;d" in out


@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_comment_that_says_copy_is_not_a_copy(case):
    sql = ("select a,\n b from t; -- like copy t from stdin;\nselect c,\n d from u;   \n\n\n\n"
           "select 1;\n")
    out = format_sql(sql, "postgres", Style(keyword_case=case, max_blank_lines=1)).text
    assert out.lower() == ("select a\n     , b\nfrom t; -- like copy t from stdin;\n\n"
                           "select c\n     , d\nfrom u;\n\nselect 1;\n")


def test_with_blank_lines_between_statements_the_comment_gap_follows_it():
    sql = "select a,\n b from t;\n-- c\n\n\n\nselect c,\n d from u;\n"
    for count in (0, 1, 2):
        out = format_sql(sql, "postgres", Style(blank_lines_between_statements=count)).text
        between = out.split("-- c\n")[1].split("SELECT c")[0]
        assert between.count("\n") == count
        assert out.split("-- c")[0].endswith(";" + "\n" * (count + 1))


def test_format_sql_gives_the_same_result_on_every_thread():
    import threading

    style = Style(max_blank_lines=0)
    other = "CREATE PROCEDURE q AS\nBEGIN\n    SELECT 1;\nEND;\n"
    want = format_sql(BULK, "tsql", style).text
    bad: list[int] = []
    stop = threading.Event()

    def worker():
        for _ in range(60):
            if format_sql(BULK, "tsql", style).text != want:
                bad.append(1)

    def noise():
        while not stop.is_set():
            format_sql(other, "tsql", style)

    old = sys.getswitchinterval()
    sys.setswitchinterval(1e-6)
    try:
        threads = [threading.Thread(target=worker), threading.Thread(target=noise)]
        for thread in threads:
            thread.start()
        threads[0].join()
        stop.set()
        threads[1].join()
    finally:
        sys.setswitchinterval(old)
    assert not bad
