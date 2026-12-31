"""`Style.indent_width` and `Style.indent_style` (#335).

One step of indentation is how far a nested construct sits in from the one that
holds it: a CTE or subquery body, a stacked list, an own-line ON, a wrapped
continuation. A column that hangs from a word (the select list under `SELECT `, a
leading comma, `AND` under `WHERE`) is alignment and does not move with it.

`indent_style = "tabs"` writes each whole step that leads a line as one tab. A tab
is worth `indent_width` columns everywhere the formatter counts (`width`, the
alignment columns), so the one property that carries most of this file is: a
tab-indented output, with each leading tab read as `indent_width` spaces, is the
space-indented output byte for byte.

What does not change is pinned too: the defaults are today's output, `select_indent`
and `river_gutter` keep their own meaning, and the generated `.sqlfluff` does not
map either setting (LT02 cannot agree with a hanging layout).
"""
import logging
import re

import pytest
from conftest import DIALECTS, SAMPLES, fmt, load_pair

from sqlalign import configfile
from sqlalign.config import Width
from sqlalign.formatter import ast_equal, format_sql
from sqlalign.sqlfluffconfig import sqlfluff_config
from sqlalign.style import HOUSE, PRESETS, Style, preset_style

logging.disable(logging.CRITICAL)        # sqlglot's own fallback chatter

W4 = Style(indent_width=4)
TABS2 = Style(indent_style="tabs")
TABS4 = Style(indent_style="tabs", indent_width=4)
TABS3 = Style(indent_style="tabs", indent_width=3)


def detabbed(text, width):
    """`text` with each tab that leads a line as `width` spaces."""
    return re.sub(r"(?m)^\t+", lambda m: " " * (width * len(m.group())), text)


# ---- the setting ------------------------------------------------------------

def test_the_defaults_are_todays_two_spaces():
    assert HOUSE.indent_width == 2
    assert HOUSE.indent_style == "spaces"
    assert Style(indent_width=2, indent_style="spaces") == HOUSE


@pytest.mark.parametrize("bad", [0, -1, 1.5, "4", True, None])
def test_indent_width_is_a_positive_integer(bad):
    with pytest.raises(ValueError, match="indent_width must be a positive integer"):
        Style(indent_width=bad)


@pytest.mark.parametrize("bad", ["tab", "Tabs", "", None, 1])
def test_indent_style_is_spaces_or_tabs(bad):
    with pytest.raises(ValueError, match="indent_style must be 'spaces' or 'tabs'"):
        Style(indent_style=bad)


# ---- every indented line follows indent_width -------------------------------

def test_a_cte_body_steps_in_by_the_width():
    assert fmt("with a as (select 1 as x) select * from a;", W4) == (
        "WITH a AS (\n"
        "    SELECT 1 AS x\n"
        ")\n"
        "\n"
        "SELECT *\n"
        "FROM a;"
    )


def test_a_stacked_column_list_puts_its_comma_a_step_in_and_its_items_two_past_it():
    sql = "create table t (id int not null, name text, primary key (id));"
    assert fmt(sql, W4) == (
        "CREATE TABLE t (\n"
        "      id   INT NOT NULL\n"
        "    , name TEXT\n"
        "    , PRIMARY KEY (id)\n"
        ");"
    )
    assert fmt(sql, HOUSE) == (
        "CREATE TABLE t (\n"
        "    id   INT NOT NULL\n"
        "  , name TEXT\n"
        "  , PRIMARY KEY (id)\n"
        ");"
    )


def test_an_own_line_on_steps_in_by_the_width():
    own = fmt("select * from a join b on a.id = b.id and a.k = 1;",
              Style(indent_width=4, on_placement="own_line"))
    assert own == (
        "SELECT *\n"
        "FROM a\n"
        "JOIN b\n"
        "     ON a.id = b.id\n"
        "    AND a.k  = 1;"
    )


def test_alter_table_actions_step_in_by_the_width():
    assert fmt("alter table t add column a int, add column b int;", W4) == (
        "ALTER TABLE t\n"
        "      ADD COLUMN a INT\n"
        "    , ADD COLUMN b INT;"
    )


def test_a_stacked_insert_column_list_steps_in_by_the_width():
    sql = ("insert into t (aaaaaaaaaaaaaaaa, bbbbbbbbbbbbbbbbbbbb, cccccccccccccccccccc, "
           "dddddddddddddddd) values (1,2,3,4);")
    assert fmt(sql, Style(indent_width=4, width=Width(40))) == (
        "INSERT INTO t (\n"
        "      aaaaaaaaaaaaaaaa\n"
        "    , bbbbbbbbbbbbbbbbbbbb\n"
        "    , cccccccccccccccccccc\n"
        "    , dddddddddddddddd\n"
        ")\n"
        "VALUES (1, 2, 3, 4);"
    )


def test_a_subquery_in_an_on_opens_on_its_row_and_its_body_sits_under_the_select():
    sql = ("select * from a left join b on a.id = b.id and b.aaaaaaaaaaaaaaaaaaaaaaaa = "
           "(select max(x) from c where cccccccccccccccc = 1);")
    for style in (Style(indent_width=4, width=Width(80)), Style(width=Width(80))):
        lines = fmt(sql, style).splitlines()
        at = next(n for n, line in enumerate(lines) if "(SELECT MAX" in line)
        select_col = lines[at].index("(") + 1
        assert [len(line) - len(line.lstrip()) for line in lines[at + 1:]] == [select_col] * 2
        assert lines[-1].endswith("= 1);")


def test_a_wrapped_on_condition_drops_a_step_in():
    sql = ("select * from customers c inner join orders o on o.customer_id = c.customer_id "
           "and o.created_at between c.signup_date and c.cancellation_date_or_far_future;")
    for width in (2, 4):
        out = fmt(sql, Style(indent_width=width, width=Width(60)))
        assert ast_equal(sql, out, "postgres")


def test_a_dropped_on_keeps_its_trailing_boolean_continuation_under_the_condition():
    sql = ("select * from customers c inner join orders_with_a_long_name o on "
           "o.customer_id = c.customer_id and o.status = 'shipped' where c.x = 1;")
    for step in (2, 4):
        out = fmt(sql, Style(indent_width=step, width=Width(50),
                             boolean_operator_position="trailing"))
        assert out.splitlines()[3:5] == [
            " " * step + "ON o.customer_id = c.customer_id AND",
            " " * (step + 3) + "o.status = 'shipped'",
        ]


def test_a_t_sql_body_steps_in_by_the_width_and_body_indent_wins_when_set():
    sql = "create procedure dbo.p @a int as begin select 1; if @a > 1 begin select 2; end end"
    out = fmt(sql, W4, "tsql")
    assert "\n    SELECT 1;\n    IF @a > 1\n    BEGIN\n        SELECT 2;\n    END\nEND" in out
    explicit = fmt(sql, Style(indent_width=4, body_indent=3), "tsql")
    assert "\n   SELECT 1;\n   IF @a > 1\n   BEGIN\n      SELECT 2;\n   END\nEND" in explicit


DOLLAR = ("create function f(a int) returns int language plpgsql as $$\nbegin\n"
          "  if a > 1 then\n    return 1;\n  end if;\n  return 0;\nend $$;")


def test_a_dollar_body_steps_in_by_the_width_and_body_indent_wins_when_set():
    out = fmt(DOLLAR, W4)
    assert "\nBEGIN\n    IF a > 1 THEN\n        RETURN 1;\n    END IF;\n    RETURN 0;\n" in out
    assert "\nBEGIN\n      IF a > 1 THEN\n          RETURN 1;\n      END IF;" in fmt(
        DOLLAR, Style(indent_width=4, body_indent=6))
    flush = Style(indent_width=4, body_indent=0, body_blank_lines=1, then_placement="own_line")
    assert "\nBEGIN\n\nIF a > 1\n    THEN RETURN 1;\nEND IF;\n\nRETURN 0;\n" in fmt(DOLLAR, flush)


# ---- interplay with the settings that already indent ------------------------

def test_select_indent_is_its_own_width_and_indent_width_does_not_move_it():
    sql = "select a, b from t;"
    own = {"select_placement": "own_line"}
    assert fmt(sql, Style(indent_width=4, **own)) == fmt(sql, Style(**own))
    assert fmt(sql, Style(indent_width=4, select_indent=6, **own)) == (
        "SELECT\n"
        "      a\n"
        "    , b\n"
        "FROM t;"
    )


def test_river_gutter_is_alignment_and_indent_width_does_not_move_it():
    sql = "select a from t join u on t.id = u.id where a = 1;"
    river = {"clause_keyword_align": "river", "river_gutter": 8}
    assert fmt(sql, Style(indent_width=4, **river)) == fmt(sql, Style(**river))


def test_body_indent_unset_follows_indent_width_in_a_t_sql_body_only():
    assert Style().body_step == 2
    assert Style(indent_width=4).body_step == 4
    assert Style(indent_width=4, body_indent=3).body_step == 3
    assert Style(indent_width=4, body_indent=0).body_step == 0


def test_the_width_counts_a_tab_as_indent_width_columns():
    """The same statement wraps the same under tabs as under spaces of that width: a
    row's indent costs `indent_width` columns whichever way it is written."""
    sql = ("with a as (select aaaaaaaaaa, bbbbbbbbbb, cccccccccc from t "
           "where dddddddddd = eeeeeeeeee and ffffffffff = gggggggggg) select * from a;")
    for width in (40, 50, 60, 100):
        spaced = fmt(sql, Style(indent_width=4, width=Width(width)))
        tabbed = fmt(sql, Style(indent_style="tabs", indent_width=4, width=Width(width)))
        assert detabbed(tabbed, 4) == spaced, width


# ---- tabs --------------------------------------------------------------------

def test_a_cte_body_is_one_tab_and_what_hangs_after_it_stays_spaces():
    assert fmt("with a as (select x, y from t) select * from a;", TABS4) == (
        "WITH a AS (\n"
        "\tSELECT x\n"
        "\t     , y\n"
        "\tFROM t\n"
        ")\n"
        "\n"
        "SELECT *\n"
        "FROM a;"
    )


def test_a_stacked_list_is_a_tab_then_the_comma_and_two_columns_of_spaces():
    out = fmt("create table t (id int not null, name text);", TABS2)
    assert out == (
        "CREATE TABLE t (\n"
        "\t  id   INT NOT NULL\n"
        "\t, name TEXT\n"
        ");"
    )


def test_a_subquery_that_hangs_from_a_word_is_spaces_not_tabs():
    out = fmt("select * from t where x in (select a from u where b = 1);", TABS4)
    assert "\t" not in out


def test_a_row_padded_out_to_a_column_is_spaces_from_its_first_character():
    out = fmt("select * from a join b on a.id = b.id and a.k = 1;", TABS4)
    assert "\t" not in out


def test_an_own_line_select_list_is_tabs_for_each_whole_step_of_select_indent():
    out = fmt("select a, b from t;", Style(indent_style="tabs", indent_width=2,
                                           select_placement="own_line", select_indent=4,
                                           comma_position="trailing"))
    assert out == "SELECT\n\t\ta,\n\t\tb\nFROM t;"
    odd = fmt("select a, b from t;", Style(indent_style="tabs", indent_width=2,
                                           select_placement="own_line", select_indent=3,
                                           comma_position="trailing"))
    assert odd == "SELECT\n\t a,\n\t b\nFROM t;"


def test_a_t_sql_body_is_a_tab_per_level():
    sql = "create procedure dbo.p @a int as begin select 1; if @a > 1 begin select 2; end end"
    out = fmt(sql, TABS4, "tsql")
    assert "\n\tSELECT 1;\n\tIF @a > 1\n\tBEGIN\n\t\tSELECT 2;\n\tEND\nEND" in out


def test_a_dollar_body_nests_by_a_tab_per_step():
    out = fmt(DOLLAR, Style(indent_style="tabs", body_indent=2))
    assert "\n\tIF a > 1 THEN\n\t\tRETURN 1;\n\tEND IF;" in out


def test_a_body_step_that_is_not_a_whole_tab_is_spaces_until_it_adds_up_to_one():
    sql = "create procedure dbo.p @a int as begin select 1; if @a > 1 begin select 2; end end"
    out = fmt(sql, Style(indent_style="tabs", indent_width=4, body_indent=2), "tsql")
    assert "\n  SELECT 1;\n  IF @a > 1\n  BEGIN\n\tSELECT 2;\n  END\nEND" in out


def test_a_tab_leads_a_line_and_is_never_inside_one():
    for sid in SAMPLES:
        sql, _ = load_pair(sid)
        out = fmt_lenient(sql, TABS4, DIALECTS.get(sid, "postgres"))
        for line in out.splitlines():
            assert "\t" not in line.lstrip("\t") or "\t" in sql, (sid, line)


def fmt_lenient(sql, style, dialect):
    return format_sql(sql, dialect, style).text


# ---- tabs read back as indent_width spaces are the spaces output -------------

@pytest.mark.parametrize("lower", [False, True], ids=["upper", "lower"])
@pytest.mark.parametrize("style", [TABS2, TABS4, TABS3], ids=["tab2", "tab4", "tab3"])
@pytest.mark.parametrize("sid", SAMPLES)
def test_tabs_are_the_spaces_output_with_each_tab_a_step(sid, style, lower):
    sql, _ = load_pair(sid)
    dialect = DIALECTS.get(sid, "postgres")
    keyword_case = "lower" if lower else "upper"
    kw = {"indent_width": style.indent_width, "keyword_case": keyword_case}
    spaced = format_sql(sql, dialect, Style(**kw))
    tabbed = format_sql(sql, dialect, Style(indent_style="tabs", **kw))
    assert tabbed.warnings == spaced.warnings
    assert detabbed(tabbed.text, style.indent_width) == detabbed(spaced.text,
                                                                 style.indent_width)


# ---- every golden input: idempotent, and the guard holds ---------------------

@pytest.mark.parametrize("lower", [False, True], ids=["upper", "lower"])
@pytest.mark.parametrize("style", [W4, TABS2, TABS4, TABS3],
                         ids=["spaces4", "tabs2", "tabs4", "tabs3"])
@pytest.mark.parametrize("sid", SAMPLES)
def test_every_golden_input_is_idempotent_and_declines_nothing_new(sid, style, lower):
    sql, _ = load_pair(sid)
    dialect = DIALECTS.get(sid, "postgres")
    case = {"keyword_case": "lower" if lower else "upper"}
    styled = Style(indent_width=style.indent_width, indent_style=style.indent_style, **case)
    first = format_sql(sql, dialect, styled)
    default = format_sql(sql, dialect, Style(**case))
    assert first.declines == default.declines
    assert len(first.warnings) == len(default.warnings)
    again = format_sql(first.text, dialect, styled)
    assert again.text == first.text
    assert ast_equal(sql, first.text, dialect)


@pytest.mark.parametrize("width, indent_style", [(2, "tabs"), (4, "spaces"), (4, "tabs")],
                         ids=["tabs2", "spaces4", "tabs4"])
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("sid", SAMPLES)
def test_every_preset_on_every_golden_input_settles_at_each_width_and_style(
        sid, preset, width, indent_style):
    sql, _ = load_pair(sid)
    dialect = DIALECTS.get(sid, "postgres")
    plain = preset_style(preset)
    styled = preset_style(preset, indent_width=width, indent_style=indent_style)
    first = format_sql(sql, dialect, plain)
    out = format_sql(sql, dialect, styled)
    assert out.declines == first.declines
    assert format_sql(out.text, dialect, styled).text == out.text
    assert ast_equal(sql, out.text, dialect)


def test_a_wrapped_list_keeps_its_rows_under_the_first_item_with_trailing_commas():
    sql = ("select * from t where x = 1 and d = some_function_name(alpha_value, beta_value, "
           "gamma_value, delta_value, epsilon_value, zeta_value);")
    out = fmt(sql, Style(comma_position="trailing", width=Width(70)))
    rows = out.splitlines()
    open_at = rows[3].index("(") + 1
    assert [r.index(r.lstrip()) for r in rows[4:8]] == [open_at] * 4


def test_the_body_of_a_function_settles_with_an_own_line_select_under_tabs():
    sql = ("create function f() returns int language plpgsql as $$ begin "
           "select sum(total) into v from orders where a = 1; end; $$;")
    style = Style(select_placement="own_line", indent_style="tabs")
    once = fmt(sql, style)
    assert "\n\t\tSUM(total) INTO v\n" in once
    assert fmt(once, style) == once


BODIED = [sid for sid in SAMPLES
          if any(word in load_pair(sid)[0].lower() for word in ("$$", "begin"))]


def space_before_tab(text, source):
    """Lines of `text` whose leading whitespace puts a space ahead of a tab, other
    than a line a string or comment carries over from `source` as written."""
    return [line.replace("\t", "->") for line in text.splitlines()
            if re.match(r"\t* +\t", line) and line not in source]


@pytest.mark.parametrize("select_indent", [2, 4])
@pytest.mark.parametrize("body_indent", [None, 0, 3, 4, 5])
@pytest.mark.parametrize("width", [2, 3, 4])
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("sid", BODIED)
def test_under_tabs_no_space_comes_before_a_tab_in_a_body(
        sid, preset, width, body_indent, select_indent):
    sql, _ = load_pair(sid)
    style = preset_style(preset, indent_width=width, indent_style="tabs",
                         body_indent=body_indent, select_indent=select_indent)
    out = format_sql(sql, DIALECTS.get(sid, "postgres"), style).text
    assert space_before_tab(out, sql) == []


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("sid", SAMPLES)
def test_under_tabs_no_space_comes_before_a_tab_in_any_golden(sid, preset):
    sql, _ = load_pair(sid)
    style = preset_style(preset, indent_width=3, indent_style="tabs",
                         body_indent=4, select_indent=4)
    out = format_sql(sql, DIALECTS.get(sid, "postgres"), style).text
    assert space_before_tab(out, sql) == []


@pytest.mark.parametrize("sql, dialect", [
    ("create function f() returns int language plpgsql as $$ begin "
     "select sum(total) into v from orders where a = 1; end; $$;", "postgres"),
    ("create procedure p as begin select a, b from t where a = 1 end;", "tsql"),
])
def test_a_body_pad_is_composed_with_the_columns_of_the_line_it_leads(sql, dialect):
    style = Style(select_placement="own_line", select_indent=4, indent_width=3,
                  body_indent=4, indent_style="tabs")
    out = fmt(sql, style, dialect)
    assert space_before_tab(out, sql) == []
    assert fmt(out, style, dialect) == out


@pytest.mark.parametrize("width, body_indent", [(3, None), (3, 4), (4, 5), (2, 3)])
def test_a_nested_body_and_its_handler_lead_with_tabs_then_spaces(width, body_indent):
    sql = ("create function f(a int) returns int language plpgsql as $$ declare x int; "
           "begin if a > 1 then select 1 into x from t where q = 1 and r = 2; "
           "if x = 2 then x := 3; else x := 4; end if; end if; "
           "begin x := 1; exception when others then x := 2; end; return x; end; $$;")
    style = Style(select_placement="own_line", select_indent=4, indent_width=width,
                  body_indent=body_indent, indent_style="tabs")
    out = fmt(sql, style)
    assert space_before_tab(out, sql) == []
    assert fmt(out, style) == out


# ---- config, CLI, --show-config, --init --------------------------------------

def test_the_config_file_sets_both(tmp_path):
    cfg = tmp_path / ".sqlalign.toml"
    cfg.write_text('indent_width = 4\nindent_style = "tabs"\n')
    style, _, _ = configfile.resolve(tmp_path / "q.sql", explicit=cfg)
    assert (style.indent_width, style.indent_style) == (4, "tabs")


@pytest.mark.parametrize("line, message", [
    ('indent_width = "4"', "indent_width must be an integer"),
    ("indent_width = 0", "indent_width must be a positive integer"),
    ("indent_width = 1.5", "indent_width must be an integer"),
    ('indent_style = "tab"', "indent_style must be 'spaces' or 'tabs'"),
])
def test_a_bad_value_names_the_key(tmp_path, line, message):
    cfg = tmp_path / ".sqlalign.toml"
    cfg.write_text(line + "\n")
    with pytest.raises(configfile.ConfigError, match=message):
        configfile.resolve(tmp_path / "q.sql", explicit=cfg)


def test_show_config_round_trips(tmp_path):
    style = Style(indent_width=3, indent_style="tabs")
    text = configfile.describe(style)
    assert "indent_width = 3" in text
    assert 'indent_style = "tabs"' in text
    cfg = tmp_path / ".sqlalign.toml"
    cfg.write_text(text + "\n")
    again, _, _ = configfile.resolve(tmp_path / "q.sql", explicit=cfg)
    assert again == style


def test_show_config_names_the_body_step_it_will_use():
    assert "unset: 4 (indent_width) in a body" in configfile.describe(Style(indent_width=4))
    assert "unset: 2 (indent_width) in a body" in configfile.describe(HOUSE)


def test_the_starter_config_lists_both():
    starter = configfile.starter(HOUSE)
    assert "# indent_width = 2" in starter
    assert '# indent_style = "spaces"' in starter


def test_the_flags_override_the_file(tmp_path, capsys):
    from sqlalign.cli import main

    cfg = tmp_path / ".sqlalign.toml"
    cfg.write_text("indent_width = 4\n")
    sql = tmp_path / "q.sql"
    sql.write_text("with a as (select 1) select * from a;\n")
    assert main(["--config", str(cfg), "--stdout", str(sql)]) == 0
    assert "\n    SELECT 1\n" in capsys.readouterr().out
    assert main(["--config", str(cfg), "--indent-width", "2", "--indent-style", "tabs",
                 "--stdout", str(sql)]) == 0
    assert "\n\tSELECT 1\n" in capsys.readouterr().out


# ---- the seam for body tabs (#331) and the sqlfluff mapping (#336) ------------

def test_tab_width_is_the_width_of_a_tab_in_text_read_back():
    """Under `tabs` the tabs this tool writes are `indent_width` wide, so that is what
    one is read back as. Under `spaces` it is the body step, as before (#331 adds the
    setting that keeps tabs in a kept body; its hook is this property)."""
    assert Style().tab_width == 2
    assert Style(body_indent=4).tab_width == 4
    assert Style(indent_width=4).tab_width == 4
    assert Style(indent_width=4, body_indent=3).tab_width == 3
    assert Style(indent_width=4, body_indent=3, indent_style="tabs").tab_width == 4


def test_the_sqlfluff_config_does_not_map_indentation_under_the_hanging_layout():
    plain = sqlfluff_config(HOUSE, "postgres")
    assert sqlfluff_config(Style(indent_width=4, indent_style="tabs"), "postgres") == plain
    assert "exclude_rules = layout" in plain
    assert "tab_space_size" not in plain and "indent_unit" not in plain
