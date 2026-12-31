"""Four opt-in settings (#340): `align_max_gap`, `if_layout`, `explain_placement` and
`blank_after_with`.

Each default is today's output byte for byte; each other value moves whitespace only. Every
case below is also held to the guarantees: no decline, the same text on a second pass, and the
same words and comments (`first_difference`).
"""
import dataclasses
import re
import unicodedata

import pytest
from conftest import DIALECTS, SAMPLES, load_pair
from test_no_rewrite import first_difference

from sqlalign import configfile
from sqlalign.cli import main
from sqlalign.config import Width
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, PRESETS, SETTING_SUMMARIES, Style, preset_style

DIALECT_NAMES = ("postgres", "redshift", "snowflake", "tsql", "databricks")
CASES = ("upper", "lower")
LAYOUTS = (("spaces", 2), ("spaces", 4), ("tabs", 4))


def fmt(sql: str, dialect: str = "postgres", **kw) -> str:
    return stable(sql, dialect, Style(**kw))


def stable(sql: str, dialect: str, style: Style) -> str:
    """The output, after checking it was not declined, is idempotent, and kept every word."""
    result = format_sql(sql, dialect, style)
    assert not result.warnings and not result.declines, (result.warnings, result.declines)
    assert format_sql(result.text, dialect, style).text == result.text
    assert first_difference(sql, result.text, dialect) is None
    return result.text


def rows(text: str) -> list[str]:
    return text.rstrip("\n").split("\n")


# ---- the defaults are today's output ----------------------------------------------------------

def test_the_defaults():
    assert (HOUSE.align_max_gap, HOUSE.if_layout, HOUSE.explain_placement,
            HOUSE.blank_after_with) == (None, "fit", "own_line", "keep")


@pytest.mark.parametrize("sid", SAMPLES)
def test_the_goldens_do_not_move(sid):
    source, expected = load_pair(sid)
    dialect = DIALECTS.get(sid, "postgres")
    assert format_sql(source, dialect, HOUSE).text == expected
    spelled = Style(align_max_gap=None, if_layout="fit", explain_placement="own_line",
                    blank_after_with="keep")
    assert format_sql(source, dialect, spelled).text == expected


def test_the_summaries_name_every_new_setting():
    for name in ("align_max_gap", "if_layout", "explain_placement", "blank_after_with"):
        assert name in SETTING_SUMMARIES


@pytest.mark.parametrize(("name", "value"), [
    ("align_max_gap", -1), ("align_max_gap", True), ("align_max_gap", "3"),
    ("if_layout", "never"), ("explain_placement", "above"), ("blank_after_with", "yes")])
def test_a_bad_value_is_refused(name, value):
    with pytest.raises(ValueError, match=name):
        Style(**{name: value})


# ---- align_max_gap -----------------------------------------------------------------------------

OUTLIER = ("select a as x, bb as y, cccccccccccccccccccccccccccc as z, d as w, ee as v "
           "from t;")


def test_one_wide_item_no_longer_sets_the_column():
    assert fmt(OUTLIER, align_max_gap=3) == (
        "SELECT a  AS x\n     , bb AS y\n     , cccccccccccccccccccccccccccc AS z\n"
        "     , d  AS w\n     , ee AS v\nFROM t;")


def test_the_default_pads_to_the_widest():
    assert fmt(OUTLIER) == (
        "SELECT a                            AS x\n     , bb                           AS y\n"
        "     , cccccccccccccccccccccccccccc AS z\n     , d                            AS w\n"
        "     , ee                           AS v\nFROM t;")


@pytest.mark.parametrize("gap", [0, 1, 2, 3, 5, 12])
def test_no_row_is_padded_more_than_the_gap(gap):
    out = fmt(OUTLIER, align_max_gap=gap)
    for row in rows(out):
        before_as = row.split(" AS ")[0]
        assert len(before_as) - len(before_as.rstrip(" ")) <= gap, row


def test_a_gap_of_zero_pads_nothing():
    assert fmt(OUTLIER, align_max_gap=0) == fmt(OUTLIER, align=False)


def test_a_gap_past_every_row_is_the_default():
    assert fmt(OUTLIER, align_max_gap=500) == fmt(OUTLIER)


def test_the_largest_set_within_the_gap_sets_the_column():
    """a, bb, ccc, then an outlier: the column is where `ccc` ends when 2 spaces reach it."""
    out = fmt("select a as x, bb as y, ccc as z, dddddddddddddddd as w from t;", align_max_gap=2)
    assert rows(out)[:3] == ["SELECT a   AS x", "     , bb  AS y", "     , ccc AS z"]
    assert rows(out)[3] == "     , dddddddddddddddd AS w"


def test_one_narrow_row_does_not_switch_alignment_off_for_the_rest():
    sql = ("select aaaaaaaaaaaaaaaaaaaaaa as x, bbbbbbbbbbbbbbbbbbbbbbb as y, "
           "cccccccccccccccccccccc as z, d as w from t;")
    assert fmt(sql, align_max_gap=4) == (
        "SELECT aaaaaaaaaaaaaaaaaaaaaa  AS x\n     , bbbbbbbbbbbbbbbbbbbbbbb AS y\n"
        "     , cccccccccccccccccccccc  AS z\n     , d AS w\nFROM t;")


def test_of_two_sets_the_one_that_pads_fewer_spaces_wins_then_the_leftmost():
    # a, bb (pad 1) against two equal long rows (pad 0): the long pair sets the column.
    long = "cccccccccccccccccccccc"
    other = "d" * 22
    out = rows(fmt(f"select a as x, bb as y, {long} as z, {other} as w from t;",
                   align_max_gap=3))
    assert out[0] == "SELECT a AS x" and out[1] == "     , bb AS y"
    assert out[2] == f"     , {long} AS z" and out[3] == f"     , {other} AS w"
    # equal padding on both sides (one space each): the left set wins
    out = rows(fmt(f"select a as x, bb as y, {long} as z, {long}c as w from t;",
                   align_max_gap=3))
    assert out[0] == "SELECT a  AS x" and out[1] == "     , bb AS y"
    assert out[2] == f"     , {long} AS z" and out[3] == f"     , {long}c AS w"


JOINS = ("select 1 from t1 x join t2 yy on x.id = yy.id and x.k = yy.k "
         "join a_very_long_table_name_here v on v.id = x.id;")


def test_a_join_block_with_an_outlier_keeps_its_continuation_in_the_on_column():
    out = fmt(JOINS, align_max_gap=3)
    on = [row.index(" ON ") for row in rows(out) if " ON " in row]
    assert len(on) == 2 and on[0] < on[1]    # the outlier does not set the column
    assert "JOIN a_very_long_table_name_here v ON" in out
    assert any(row.lstrip().startswith("AND") for row in rows(out))


@pytest.mark.parametrize("gap", [0, 2])
def test_the_and_rows_of_an_outlier_join_sit_under_its_own_on(gap):
    sql = ("select a.x from a join b on b.id = a.id and b.k = a.k "
           "left outer join cccccccccccccccccccc c on c.id = a.id and c.k = a.k and c.z = 1;")
    out = rows(fmt(sql, align_max_gap=gap))
    own = out[4].index(" ON ") + 1
    assert own > 30
    assert out[5].index("AND") + 3 == own + 2 and out[6].index("AND") + 3 == own + 2
    assert out[3].index("AND") < 10                    # the first join's, under its own


def test_create_table_columns_take_the_gap_too():
    sql = ("create table t (a int not null, bbbb varchar(10), "
           "c_very_long_column_name_here timestamp);")
    out = fmt(sql, align_max_gap=4)
    assert rows(out)[1:4] == ["    a    INT NOT NULL", "  , bbbb VARCHAR(10)",
                              "  , c_very_long_column_name_here TIMESTAMP"]
    assert fmt(sql, align_max_gap=0) == fmt(sql, align=False)


@pytest.mark.parametrize("dialect", DIALECT_NAMES)
@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize(("style", "step"), LAYOUTS)
def test_the_gap_holds_in_every_dialect_case_and_indent(dialect, case, style, step):
    sql = OUTLIER + "\nselect 1 from t1 x join t2 yy on x.id = yy.id;"
    kw = {"align_max_gap": 2, "keyword_case": case, "indent_style": style, "indent_width": step}
    stable(sql, dialect, Style(**kw))
    stable(sql, dialect, Style(width=Width(40), **kw))


ALIGNING_PRESETS = [name for name, spec in PRESETS.items() if spec.get("align", True)]


@pytest.mark.parametrize("preset", ALIGNING_PRESETS)
def test_the_gap_aligns_what_it_can_under_every_aligning_preset(preset):
    base = preset_style(preset)
    sql = "select a as x, bb as y, cccccccccccccccccccccccccccc as z, d as w from t;"
    plain = stable(sql, "postgres", base)
    out = stable(sql, "postgres", dataclasses.replace(base, align_max_gap=2))
    if "AS" in plain and "  AS" in plain:        # a preset that aligns the alias column
        assert plain != out
        before = [row.split(" AS ")[0] for row in rows(out) if " AS " in row]
        assert max(len(b) - len(b.rstrip()) for b in before) <= 2
        assert any("c AS z" in row and row.strip().count("  ") == 0 for row in rows(out))
    stable(OUTLIER + "\n" + JOINS, "postgres", dataclasses.replace(base, align_max_gap=0))


@pytest.mark.parametrize("preset", [n for n in sorted(PRESETS) if n not in ALIGNING_PRESETS])
@pytest.mark.parametrize("gap", [0, 2, 6])
def test_a_preset_that_does_not_align_has_nothing_for_the_gap_to_limit(preset, gap):
    base = preset_style(preset)
    sql = OUTLIER + "\n" + JOINS
    assert stable(sql, "postgres", dataclasses.replace(base, align_max_gap=gap)) == stable(
        sql, "postgres", base)


def test_the_gap_leaves_alignment_off_alone():
    assert fmt(OUTLIER, align=False, align_max_gap=3) == fmt(OUTLIER, align=False)


# ---- if_layout ---------------------------------------------------------------------------------

FUNCTION = ("create function f(a int) returns int language plpgsql as $$\nbegin\n"
            "if a > 1 then return 1; end if;\nif a > 2 then\nreturn 2;\nend if;\n"
            "return 0;\nend;\n$$;")


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
def test_fit_keeps_a_one_line_if_and_expanded_does_not(dialect):
    fit = fmt(FUNCTION, dialect)
    expanded = fmt(FUNCTION, dialect, if_layout="expanded")
    assert re.search(r"IF a > 1 THEN RETURN 1; END IF;", fit)
    assert not re.search(r"THEN [^\n]*END IF", expanded)
    assert fit == fmt(FUNCTION, dialect, if_layout="fit")
    assert len(rows(expanded)) == len(rows(fit)) + 2
    assert re.sub(r"\s+", " ", fit) == re.sub(r"\s+", " ", expanded)


def test_expanded_follows_then_placement():
    inline = fmt(FUNCTION, if_layout="expanded")
    assert "  IF a > 1 THEN\n    RETURN 1;\n  END IF;" in inline
    own = fmt(FUNCTION, if_layout="expanded", then_placement="own_line")
    assert "  IF a > 1\n    THEN RETURN 1;\n  END IF;" in own


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize(("style", "step"), LAYOUTS)
@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
def test_expanded_holds_for_every_case_and_indent(case, style, step, dialect):
    out = fmt(FUNCTION, dialect, if_layout="expanded", keyword_case=case, indent_style=style,
              indent_width=step)
    assert "end if;" in out.lower()
    assert not re.search(r"then [^\n]*end if", out, re.I)
    for body in (0, None, 4):
        fmt(FUNCTION, dialect, if_layout="expanded", body_indent=body, keyword_case=case)


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_expanded_holds_under_every_preset(preset):
    stable(FUNCTION, "postgres", dataclasses.replace(preset_style(preset), if_layout="expanded"))


def test_expanded_with_the_other_arms_and_a_comment():
    sql = ("create function f(a int) returns int language plpgsql as $$\nbegin\n"
           "if a > 1 then return 1; end if; -- one\n"
           "if a > 2 then x := 1; else return 2; end if;\nreturn 0;\nend;\n$$;")
    out = fmt(sql, if_layout="expanded")
    assert "-- one" in out and not re.search(r"THEN [^\n]*END IF", out)


def test_tsql_has_no_one_line_if_to_expand():
    sql = "create procedure p as begin\nif @a > 1 select 1;\nelse select 2;\nend;"
    out = fmt(sql, "tsql")
    assert "IF @a > 1\n" in out and "ELSE\n" in out
    assert fmt(sql, "tsql", if_layout="expanded") == out


@pytest.mark.parametrize("dialect", ["snowflake", "databricks"])
def test_a_body_these_dialects_pass_through_is_not_moved_by_the_setting(dialect):
    sql = ("create procedure p() returns int language sql as $$ begin "
           "if (a > 1) then return 1; end if; end; $$;")
    result = format_sql(sql, dialect, HOUSE)
    assert format_sql(sql, dialect, Style(if_layout="expanded")).text == result.text


def test_a_tsql_if_is_always_on_rows():
    sql = "create procedure p as begin if @a > 1 select 1; end;"
    out = fmt(sql, "tsql")
    assert "IF @a > 1\n" in out
    assert fmt(sql, "tsql", if_layout="expanded") == out


# ---- explain_placement -------------------------------------------------------------------------

EXPLAINS = ("explain analyze select a, b from t where x = 1;\n"
            "explain (format json) with c as (select 1 a) select a from c;\n"
            "explain select a from t;")


def test_own_line_is_the_default():
    assert fmt(EXPLAINS).startswith("EXPLAIN ANALYZE\nSELECT a\n")
    assert fmt(EXPLAINS) == fmt(EXPLAINS, explain_placement="own_line")


def test_inline_starts_the_query_on_the_explain_row():
    assert fmt(EXPLAINS, explain_placement="inline") == (
        "EXPLAIN ANALYZE SELECT a\n                     , b\n                FROM t\n"
        "                WHERE x = 1;\n\n"
        "EXPLAIN (FORMAT JSON) WITH c AS (\n                        SELECT 1 a\n"
        "                      )\n\n                      SELECT a\n"
        "                      FROM c;\n\n"
        "EXPLAIN SELECT a\n        FROM t;")


@pytest.mark.parametrize("dialect", ["postgres", "redshift", "snowflake", "databricks"])
@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize(("style", "step"), LAYOUTS)
def test_inline_holds_in_every_dialect_case_and_indent(dialect, case, style, step):
    out = fmt(EXPLAINS, dialect, explain_placement="inline", keyword_case=case,
              indent_style=style, indent_width=step)
    assert re.match(r"explain analyze select|EXPLAIN ANALYZE SELECT", out, re.I)


def test_tsql_is_unchanged_because_it_has_no_explain():
    assert fmt("select 1;", "tsql", explain_placement="inline") == fmt("select 1;", "tsql")


def test_the_query_is_laid_out_in_the_width_that_is_left():
    sql = ("explain analyze select aaaaaaaaaaaaaaaa, bbbbbbbbbbbbbbbbbb, cccccccccccccccc "
           "from t where aaaaaaaaaaaaaaaa = 1 and bbbbbbbbbbbbbbbbbb = 2 and c in (1, 2, 3);")
    out = fmt(sql, explain_placement="inline", width=Width(50))
    assert max(len(row) for row in rows(out)) <= 55
    assert out.startswith("EXPLAIN ANALYZE SELECT")
    assert fmt(sql, explain_placement="inline", width=Width(0)).startswith("EXPLAIN ANALYZE SELECT")


def test_a_multi_line_literal_is_not_moved():
    sql = "explain select 'one\ntwo' as a, b from t;"
    out = fmt(sql, explain_placement="inline")
    assert "'one\ntwo'" in out


def test_options_written_over_several_rows_fall_back_to_their_own_row():
    sql = "explain (analyze,\n  buffers) select a from t;"
    assert fmt(sql, explain_placement="inline") == fmt(sql)


def test_a_query_that_does_not_format_is_left_as_written_either_way():
    sql = "explain select a from t order by a using <;"
    for placement in ("own_line", "inline"):
        result = format_sql(sql, "postgres", Style(explain_placement=placement))
        assert result.text == sql


def test_the_hang_counts_wide_characters_as_two_columns():
    out = rows(fmt("/* 中文注释 */ explain select a, b from t;", explain_placement="inline"))
    start = out[0].index("SELECT")
    assert wide(out[0][:start]) == 23
    assert out[1].index(",") == 28 and out[2].index("FROM") == 23


def wide(text: str) -> int:
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


@pytest.mark.parametrize(("sql", "lead"), [
    ("/* note */ explain select a, b from t;", "/* note */ EXPLAIN SELECT a"),
    ("{% if x %}explain select a, b from t;{% endif %}", "{% if x %}EXPLAIN SELECT a"),
    ("explain\tanalyze select a, b from t;", "EXPLAIN ANALYZE SELECT a"),
    ("select 1; /* x */ explain select a, b from t;", "/* x */ EXPLAIN SELECT a")])
def test_the_hang_is_measured_from_the_real_column(sql, lead):
    out = rows(fmt(sql, explain_placement="inline"))
    first = next(row for row in out if "EXPLAIN" in row)
    assert lead in first
    start = first.index("SELECT")
    assert out[out.index(first) + 1].index(",") == start + 5
    assert out[out.index(first) + 2].index("FROM") == start


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_inline_holds_under_every_preset(preset):
    stable(EXPLAINS, "postgres", dataclasses.replace(preset_style(preset),
                                                    explain_placement="inline"))


# ---- blank_after_with --------------------------------------------------------------------------

WITHS = ("with a as (select 1 x) select x from a;\n"
         "create table t2 as with a as (select 1 x) select x from a;\n"
         "insert into t with a as (select 1 x) select x from a;\n"
         "with a as (select 1 x) insert into t select x from a;\n"
         "with a as (select 1 x), b as (select 2 y) select x from a, b;")


BASIC_WITH = ("with a as (select 1 x), b as (select 2 y)\n"
              "select a.x from a join b on a.x = b.y;")


def blank_after_close(text: str) -> list[bool]:
    """For each CTE-closing `)` row that a query follows: whether a blank row comes after it."""
    lines = rows(text)
    return [lines[k + 1] == "" for k, row in enumerate(lines[:-1])
            if row == ")" and k + 2 < len(lines) and lines[k + 2] != ", b AS ("
            and not lines[k + 1].startswith(",")]


def test_keep_is_the_house_rule():
    out = fmt(WITHS)
    assert out == fmt(WITHS, blank_after_with="keep")
    assert blank_after_close(out) == [True, False, False, False, True]


def test_drop_writes_none_anywhere_but_keeps_the_ones_between_ctes():
    out = fmt(WITHS, blank_after_with="drop")
    assert blank_after_close(out) == [False] * 5
    assert "  SELECT 1 x\n)\n\n, b AS (" in out


def test_add_writes_one_everywhere():
    out = fmt(WITHS, blank_after_with="add")
    assert blank_after_close(out) == [True] * 5
    assert "INSERT INTO t\nWITH a AS (\n  SELECT 1 x\n)\n\nSELECT x" in out
    assert "WITH a AS (\n  SELECT 1 x\n)\n\nINSERT INTO t" in out


def test_a_subquery_with_follows_the_setting_too():
    sql = "select * from (with a as (select 1 x) select x from a) q;"
    assert "      )\n\n      SELECT x" in fmt(sql)
    assert "      )\n      SELECT x" in fmt(sql, blank_after_with="drop")


@pytest.mark.parametrize("mode", ["keep", "drop", "add"])
@pytest.mark.parametrize("dialect", DIALECT_NAMES)
@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize(("style", "step"), LAYOUTS)
def test_every_mode_holds_in_every_dialect_case_and_indent(mode, dialect, case, style, step):
    sql = BASIC_WITH if dialect in ("tsql", "databricks") else WITHS
    stable(sql, dialect, Style(blank_after_with=mode, keyword_case=case, indent_style=style,
                               indent_width=step))


@pytest.mark.parametrize("mode", ["drop", "add"])
@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_every_mode_holds_under_every_preset(mode, preset):
    stable(WITHS, "postgres", dataclasses.replace(preset_style(preset), blank_after_with=mode))


def test_a_comment_after_the_last_cte_is_kept():
    sql = "with a as (select 1 x)\n-- the query\nselect x from a;"
    tail = "  SELECT 1 x\n)"
    assert fmt(sql, blank_after_with="keep").endswith(tail + "\n\n-- the query\nSELECT x\nFROM a;")
    assert fmt(sql, blank_after_with="drop").endswith(tail + "\n-- the query\nSELECT x\nFROM a;")
    assert fmt(sql, blank_after_with="add").endswith(tail + "\n\n-- the query\nSELECT x\nFROM a;")


def test_keep_writes_a_blank_line_wherever_a_with_precedes_its_query():
    update = "with a as (select 1 x) update t set y = 1 where x in (select x from a);"
    assert "\n)\n\nUPDATE t" in fmt(update)
    assert "\n)\nUPDATE t" in fmt(update, blank_after_with="drop")
    assert "\n)\n\nUPDATE t" in fmt(update, blank_after_with="add")
    sub = "select * from (with a as (select 1 x) select x from a) s;"
    assert "      )\n\n      SELECT x" in fmt(sub, blank_after_with="keep")
    assert "      )\n      SELECT x" in fmt(sub, blank_after_with="drop")
    assert "      )\n\n      SELECT x" in fmt(sub, blank_after_with="add")


# ---- config, command line, starter file --------------------------------------------------------

def test_a_config_file_sets_each(tmp_path):
    (tmp_path / ".sqlalign.toml").write_text(
        'align_max_gap = 4\nif_layout = "expanded"\nexplain_placement = "inline"\n'
        'blank_after_with = "drop"\n')
    style, _, _ = configfile.resolve(tmp_path / "x.sql")
    assert (style.align_max_gap, style.if_layout, style.explain_placement,
            style.blank_after_with) == (4, "expanded", "inline", "drop")


@pytest.mark.parametrize("line", ['align_max_gap = "3"', "align_max_gap = true",
                                  "align_max_gap = -2", 'if_layout = "never"',
                                  'explain_placement = "above"', 'blank_after_with = "no"'])
def test_a_config_file_refuses_a_bad_value(tmp_path, line):
    (tmp_path / ".sqlalign.toml").write_text(line + "\n")
    with pytest.raises(configfile.ConfigError):
        configfile.resolve(tmp_path / "x.sql")


def test_show_config_and_init_round_trip(tmp_path):
    style = Style(align_max_gap=4, if_layout="expanded", explain_placement="inline",
                  blank_after_with="add")
    shown = configfile.describe(style)
    for line in ("align_max_gap = 4", 'if_layout = "expanded"',
                 'explain_placement = "inline"', 'blank_after_with = "add"'):
        assert line in shown
    (tmp_path / ".sqlalign.toml").write_text(shown)
    again, _, _ = configfile.resolve(tmp_path / "x.sql")
    assert again == dataclasses.replace(style, width=again.width)
    unset = configfile.describe(HOUSE)
    assert "# align_max_gap is unset" in unset
    assert "# align_max_gap =" in configfile.starter(HOUSE)
    assert 'explain_placement = "own_line"' in configfile.starter(HOUSE)


def test_the_flags(tmp_path, capsys):
    path = tmp_path / "q.sql"
    path.write_text(OUTLIER + "\nexplain select a from t;\n" + FUNCTION + "\n" + WITHS + "\n")
    base = ["--isolated", "--stdout", "--dialect", "postgres"]
    assert main([*base, str(path)]) == 0
    plain = capsys.readouterr().out
    assert main([*base, "--align-max-gap", "3", "--explain-placement", "inline",
                 "--blank-after-with", "drop", "--if-layout", "expanded", str(path)]) == 0
    out = capsys.readouterr().out
    assert "SELECT a  AS x" in out and "EXPLAIN SELECT a" in out
    assert "IF a > 1 THEN RETURN 1; END IF;" in plain
    assert "IF a > 1 THEN RETURN 1; END IF;" not in out and "IF a > 1 THEN\n    RETURN 1;" in out
    assert "\n)\n\nSELECT x" in plain and "\n)\n\nSELECT x" not in out
    assert main([*base, "--blank-after-with", "add", str(path)]) == 0
    assert "INSERT INTO t\nWITH a AS (\n  SELECT 1 x\n)\n\nSELECT x" in capsys.readouterr().out
    assert main(["--isolated", "--show-config", "--align-max-gap", "3",
                 "--explain-placement", "inline", "--blank-after-with", "drop",
                 "--if-layout", "expanded"]) == 0
    shown = capsys.readouterr().out
    for line in ("align_max_gap = 3", 'explain_placement = "inline"',
                 'blank_after_with = "drop"', 'if_layout = "expanded"'):
        assert line in shown
