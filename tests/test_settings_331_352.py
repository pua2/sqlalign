"""Settings of #331 and #352: `body_tabs`, `align_within_width`, `leading_comma_space`,
`blank_lines_between_clauses`, `semicolon_placement` and `other_off_markers`.

Each is opt-in: its default is today's output byte for byte, its other value is pinned
here, and the output is a fixed point that means what the input meant.
"""
import pytest
from conftest import DIALECTS, SAMPLES, load_pair

from sqlalign.cli import main
from sqlalign.config import Width
from sqlalign.formatter import ast_equal, format_sql
from sqlalign.sqlfluffconfig import sqlfluff_config
from sqlalign.style import Style

OPT_INS = {"body_tabs": "keep", "align_within_width": False, "leading_comma_space": False,
           "blank_lines_between_clauses": 1, "semicolon_placement": "own_line",
           "other_off_markers": True}


def fmt(sql, style=None, dialect="postgres"):
    result = format_sql(sql, dialect, style or Style())
    assert not result.warnings, result.warnings
    return result.text if result.text.endswith("\n") else result.text + "\n"


def stable(sql, style, dialect="postgres", ast=True):
    """The output, which a second run leaves alone and which means what `sql` did (`ast`
    False for a script holding a statement sqlglot reads as raw text, which has no tree)."""
    out = fmt(sql, style, dialect)
    assert fmt(out, style, dialect) == out
    assert not ast or ast_equal(sql, out, dialect)
    return out


# ---- body_tabs --------------------------------------------------------------------

KEPT = ("create function dbo.f (@a int) returns int as begin\n declare @x int\n"
        "\texec @x = dbo.g @a,\n\t\t@b\n\treturn @x\nend\n")
TABBED = ("create procedure dbo.p as\nbegin\n\tSET NOCOUNT ON;\n\tFETCH NEXT FROM c\n"
          "\t\tINTO @a, @b;\n\tSELECT a\n\tFROM t;\nend\n")
PG_TABBED = ("create function f() returns int language plpgsql as $$\nbegin\n"
             "\tperform a_call(1,\n\t\t2);\n\tdo_thing\n\t\t(1);\nend $$;")


@pytest.mark.parametrize("sql,dialect", [(KEPT, "tsql"), (TABBED, "tsql"),
                                         (PG_TABBED, "postgres")])
def test_body_tabs_spaces_is_the_default_and_leaves_no_tab(sql, dialect):
    out = stable(sql, Style(body_tabs="spaces"), dialect, ast=sql is not TABBED)
    assert out == fmt(sql, Style(), dialect)
    assert "\t" not in out


@pytest.mark.parametrize("sql,dialect", [(KEPT, "tsql"), (TABBED, "tsql"),
                                         (PG_TABBED, "postgres")])
def test_body_tabs_keep_leaves_the_tabs_of_a_kept_statement(sql, dialect):
    out = stable(sql, Style(body_tabs="keep"), dialect, ast=sql is not TABBED)
    assert "\t" in out
    assert out != fmt(sql, Style(), dialect)


def test_body_tabs_keep_mixes_tabs_with_the_laid_out_lines():
    out = fmt(TABBED, Style(body_tabs="keep"), "tsql")
    assert "\tFETCH NEXT FROM c\n\t\tINTO @a, @b;\n" in out
    assert "  SET NOCOUNT ON;\n" in out


def test_body_tabs_keep_is_the_1_7_output_for_a_body_without_tabs():
    sql = ("create procedure dbo.p as\nbegin\n  select 1 as a\n  fetch next from c\n"
           "    into @a\nend\n")
    assert fmt(sql, Style(body_tabs="keep"), "tsql") == fmt(sql, Style(), "tsql")


def test_body_tabs_refuses_an_unknown_value():
    with pytest.raises(ValueError, match="body_tabs"):
        Style(body_tabs="tabs")


# ---- align_within_width -----------------------------------------------------------

NARROW = ("select c.id as k, c.created_at as created, o.total_amount_paid_in_full as paid_amount "
          "from customers c join orders o on o.customer_id = c.id where c.active = true;")
NARROW_WIDTH = Width(width=44)


def test_align_within_width_true_does_not_pad_past_the_width():
    out = stable(NARROW, Style(width=NARROW_WIDTH))
    assert "SELECT c.id AS k\n     , c.created_at AS created\n" in out
    assert out == fmt(NARROW, Style(width=NARROW_WIDTH, align_within_width=True))


def test_align_within_width_false_pads_to_the_widest_row_whatever_the_width():
    out = stable(NARROW, Style(width=NARROW_WIDTH, align_within_width=False))
    assert "SELECT c.id                        AS k\n" in out
    assert max(len(row) for row in out.splitlines()) > NARROW_WIDTH.width


def test_align_within_width_false_is_the_default_output_where_the_width_holds():
    assert fmt(NARROW, Style(align_within_width=False)) == fmt(NARROW)


def test_align_within_width_false_releases_a_wide_create_table_column_less():
    sql = ("create table accounts (id bigint not null, holder_name_that_is_rather_long "
           "varchar(200) collate \"C\" not null default 'unknown', b int);")
    narrow = Width(width=60)
    held = stable(sql, Style(width=narrow))
    wide = stable(sql, Style(width=narrow, align_within_width=False))
    assert held != wide


def test_align_within_width_with_align_off_changes_nothing():
    assert fmt(NARROW, Style(align=False, align_within_width=False)) == fmt(
        NARROW, Style(align=False))


def test_align_within_width_must_be_a_bool():
    with pytest.raises(ValueError, match="align_within_width"):
        Style(align_within_width="no")


# ---- leading_comma_space ----------------------------------------------------------

LISTS = ("select a as x, b, sum(c) over (partition by d, e order by f, g) as s from t, u "
         "where a = 1 group by a, b order by a, b;\n"
         "create table t (id int, b int not null, c text);\n"
         "insert into t (a, b) values (1, 2), (3, 4);\n"
         "with x as (select 1), y as (select 2) select * from x, y;\n"
         "select a, /* c */ b, -- n\n c from t;")


def test_leading_comma_space_true_is_the_default():
    out = stable(LISTS, Style(leading_comma_space=True))
    assert out == fmt(LISTS)
    assert "\n     , b\n" in out


def test_leading_comma_space_false_writes_the_comma_against_its_item():
    out = stable(LISTS, Style(leading_comma_space=False))
    assert "SELECT a                                             AS x\n      ,b\n" in out
    assert "\n    ,u\n" in out
    assert "\n   ,b  INT NOT NULL\n" in out
    assert "\n      ,/* c */ b -- n\n      ,c\n" in out
    assert not any(r.lstrip().startswith(", ") for r in out.splitlines())


def test_leading_comma_space_false_keeps_every_item_in_its_column():
    spaced = fmt(LISTS).splitlines()
    tight = fmt(LISTS, Style(leading_comma_space=False)).splitlines()
    assert len(spaced) == len(tight)
    for a, b in zip(spaced, tight, strict=True):
        if a.lstrip().startswith(", "):
            assert b.lstrip().startswith(",") and not b.lstrip().startswith(", ")
            # the item has not moved; a comma at the margin has nowhere to go right
            assert a.index(", ") + 2 == b.index(",") + (1 if a.index(", ") else 2)


def test_leading_comma_space_does_nothing_under_trailing_commas():
    assert fmt(LISTS, Style(comma_position="trailing", leading_comma_space=False)) == fmt(
        LISTS, Style(comma_position="trailing"))


def test_leading_comma_space_false_without_alignment_and_in_a_river():
    for style in (Style(align=False), Style(clause_keyword_align="river")):
        tight = Style(**{**style.__dict__, "leading_comma_space": False})
        out = stable(LISTS, tight)
        assert ",b" in out


# ---- blank_lines_between_clauses --------------------------------------------------

CLAUSES = ("select a, b from t join u on t.i = u.i -- c\n-- own\nwhere a = 1 group by a "
           "having count(*) > 1 order by a limit 3;\nupdate t set a = 1 where b = 2;\n"
           "select x from (select y from z where q) s where r;\nselect 1 union all select 2;")


def test_blank_lines_between_clauses_zero_is_the_default():
    assert fmt(CLAUSES, Style(blank_lines_between_clauses=0)) == fmt(CLAUSES)


def test_blank_lines_between_clauses_one_separates_every_clause():
    out = stable(CLAUSES, Style(blank_lines_between_clauses=1))
    assert ("SELECT a\n     , b\n\nFROM t\nJOIN u ON t.i = u.i -- c\n\n-- own\nWHERE a = 1\n\n"
            "GROUP BY a\n\nHAVING COUNT(*) > 1\n\nORDER BY a\n\nLIMIT 3;\n") in out
    assert "UPDATE t\n\nSET a = 1\n\nWHERE b = 2;" in out
    assert "(SELECT y\n      FROM z\n      WHERE q\n     ) s\n\nWHERE r;" in out
    assert "SELECT 1\n\nUNION ALL\n\nSELECT 2;" in out        # the house blank row, no more


def test_blank_lines_between_clauses_two_writes_two():
    out = stable("select a from t where a = 1;", Style(blank_lines_between_clauses=2))
    assert out == "SELECT a\n\n\nFROM t\n\n\nWHERE a = 1;\n"


def test_blank_lines_between_clauses_holds_with_a_river_trailing_commas_and_kept_blanks():
    for style in (Style(clause_keyword_align="river"), Style(align=False),
                  Style(comma_position="trailing", keep_blank_lines_in_statement=True)):
        style = Style(**{**style.__dict__, "blank_lines_between_clauses": 1})
        assert "\n\n" in stable(CLAUSES, style)


def test_blank_lines_between_clauses_cannot_exceed_max_blank_lines():
    with pytest.raises(ValueError, match="max_blank_lines"):
        Style(blank_lines_between_clauses=2, max_blank_lines=1)
    Style(blank_lines_between_clauses=1, max_blank_lines=1)


def test_blank_lines_between_clauses_refuses_a_negative_count():
    with pytest.raises(ValueError, match="blank_lines_between_clauses"):
        Style(blank_lines_between_clauses=-1)


def test_blank_lines_between_clauses_leaves_a_one_row_statement_alone():
    assert fmt("select 1;", Style(blank_lines_between_clauses=1)) == "SELECT 1;\n"


# ---- semicolon_placement ----------------------------------------------------------

def test_semicolon_inline_is_the_default():
    assert fmt(CLAUSES, Style(semicolon_placement="inline")) == fmt(CLAUSES)


def test_semicolon_own_line_moves_the_terminator_of_a_multi_row_statement_only():
    out = stable("select a from t where b = 1;\nselect 1;\nupdate t set a = 1;",
                 Style(semicolon_placement="own_line"))
    assert out == "SELECT a\nFROM t\nWHERE b = 1\n;\nSELECT 1;\nUPDATE t\nSET a = 1\n;\n"


def test_semicolon_own_line_reads_its_own_output_back_and_a_semicolon_already_alone():
    sql = "select a\nfrom t\n;\n"
    out = stable(sql, Style(semicolon_placement="own_line"))
    assert out.endswith("FROM t\n;\n")
    assert stable("select a, b from t;", Style(semicolon_placement="own_line")).endswith("\n;\n")


def test_semicolon_own_line_in_a_create_table_and_a_cte():
    out = stable("create table t (id int, b text);\nwith x as (select 1) select * from x;",
                 Style(semicolon_placement="own_line"))
    assert "\n);" not in out and "\n)\n;" in out


def test_semicolon_own_line_and_the_generated_sqlfluff_config_agree():
    own = sqlfluff_config(Style(semicolon_placement="own_line"), "postgres")
    assert "[sqlfluff:rules:convention.terminator]\nmultiline_newline = True" in own
    assert "convention.terminator" not in sqlfluff_config(Style(), "postgres")


def test_blank_lines_between_clauses_raises_the_sqlfluff_inside_limit():
    keys = sqlfluff_config(Style(blank_lines_between_clauses=2), "postgres")
    assert "maximum_empty_lines_inside_statements = 2" in keys


def test_semicolon_placement_refuses_an_unknown_value():
    with pytest.raises(ValueError, match="semicolon_placement"):
        Style(semicolon_placement="newline")


# ---- other_off_markers ------------------------------------------------------------

MARKED = {
    "sql-prompt": ("-- SQL Prompt formatting off\n", "-- SQL Prompt formatting on\n"),
    "sql-formatter": ("/* sql-formatter-disable */\n", "/* sql-formatter-enable */\n"),
    "sql-parser-cst": ("/* sql-parser-cst-disable */\n", "/* sql-parser-cst-enable */\n"),
}


@pytest.mark.parametrize("tool", MARKED)
def test_other_off_markers_fence_a_region_only_when_asked(tool):
    off, on = MARKED[tool]
    sql = f"select   a  from t;\n{off}select   b  from t;\n{on}select  c from t;\n"
    default = fmt(sql)
    assert "select   b  from t;" not in default
    out = stable(sql, Style(other_off_markers=True))
    assert f"{off}select   b  from t;\n{on}" in out
    assert out.startswith("SELECT a\nFROM t;\n")
    assert out.endswith("SELECT c\nFROM t;\n")


def test_other_off_markers_need_the_comment_alone_on_its_line():
    sql = "select 1; /* sql-formatter-disable */ select   h   from t;\n"
    assert fmt(sql, Style(other_off_markers=True)) == fmt(sql)


def test_other_off_markers_leave_the_sqlalign_and_sqlfmt_markers_always_on():
    sql = "-- fmt: off\nselect   b  from t;\n-- fmt: on\n"
    assert fmt(sql) == sql == fmt(sql, Style(other_off_markers=True))


def test_other_off_markers_inside_a_string_are_text():
    sql = "select '-- SQL Prompt formatting off' as a;\nselect   b  from t;\n"
    assert fmt(sql, Style(other_off_markers=True)) == fmt(sql)


def test_other_off_markers_must_be_a_bool():
    with pytest.raises(ValueError, match="other_off_markers"):
        Style(other_off_markers="yes")


# ---- everything on, over the goldens ----------------------------------------------

@pytest.mark.parametrize("sid", SAMPLES)
def test_with_every_opt_in_on_a_golden_input_formats_to_a_fixed_point(sid):
    dialect = DIALECTS.get(sid, "postgres")
    sql = load_pair(sid)[0]
    style = Style(**OPT_INS)
    result = format_sql(sql, dialect, style)
    assert not result.warnings, result.warnings
    again = format_sql(result.text, dialect, style)
    assert again.text == result.text
    assert not again.warnings
    assert ast_equal(sql, result.text, dialect)


@pytest.mark.parametrize("sid", SAMPLES)
def test_with_every_opt_in_at_its_default_a_golden_is_byte_identical(sid):
    dialect = DIALECTS.get(sid, "postgres")
    sql, expected = load_pair(sid)
    defaults = Style(body_tabs="spaces", align_within_width=True, leading_comma_space=True,
                     blank_lines_between_clauses=0, semicolon_placement="inline",
                     other_off_markers=False)
    assert format_sql(sql, dialect, defaults).text == expected


# ---- the config file, the flags and --show-config ---------------------------------

FLAGS = [
    (["--body-tabs", "keep"], 'body_tabs = "keep"'),
    (["--no-align-within-width"], "align_within_width = false"),
    (["--no-leading-comma-space"], "leading_comma_space = false"),
    (["--blank-lines-between-clauses", "1"], "blank_lines_between_clauses = 1"),
    (["--semicolon-placement", "own_line"], 'semicolon_placement = "own_line"'),
    (["--other-off-markers"], "other_off_markers = true"),
]


@pytest.mark.parametrize("flag,shown", FLAGS)
def test_each_flag_reaches_show_config(tmp_path, capsys, flag, shown):
    sql = tmp_path / "q.sql"
    sql.write_text("select a, b from t where x = 1;\n")
    assert main(["--show-config", *flag, str(sql)]) == 0
    assert shown in capsys.readouterr().out


@pytest.mark.parametrize("flag,shown", FLAGS)
def test_each_key_is_read_from_a_config_file(tmp_path, capsys, flag, shown):
    sql = tmp_path / "q.sql"
    sql.write_text("select a, b from t where x = 1;\n")
    (tmp_path / ".sqlalign.toml").write_text(shown + "\n")
    assert main(["--show-config", str(sql)]) == 0
    assert shown in capsys.readouterr().out


def test_the_flags_change_what_a_file_is_formatted_to(tmp_path):
    sql = tmp_path / "q.sql"
    sql.write_text("select a, b from t where x = 1;\n")
    assert main(["--semicolon-placement", "own_line", "--blank-lines-between-clauses", "1",
                 "--no-leading-comma-space", str(sql)]) == 0
    assert sql.read_text() == "SELECT a\n      ,b\n\nFROM t\n\nWHERE x = 1\n;\n"


def test_a_config_value_of_the_wrong_type_is_refused(tmp_path, capsys):
    sql = tmp_path / "q.sql"
    sql.write_text("select 1;\n")
    (tmp_path / ".sqlalign.toml").write_text('leading_comma_space = "no"\n')
    assert main([str(sql)]) != 0
    assert "leading_comma_space must be true or false" in capsys.readouterr().err


# ---- review fixes: clauses outside parentheses only, $$ routines, a CTE's comma ----------

def gapped(sql, dialect="postgres", **style):
    return stable(sql, Style(blank_lines_between_clauses=1, **style), dialect)


def test_blank_lines_between_clauses_leaves_a_window_inside_its_parentheses_alone():
    out = gapped("select a, row_number() over (partition by customer_identifier_long, "
                 "product_identifier_long, region_identifier_long order by order_timestamp_value "
                 "desc, order_identifier_value) as rn from t order by a;")
    assert "region_identifier_long\n                          ORDER BY order_timestamp" in out
    assert out.count("\n\n") == 2                      # above FROM and above ORDER BY


def test_blank_lines_between_clauses_leaves_a_merge_branch_alone():
    out = gapped("merge into t using s on t.id=s.id when matched then update set a=s.a "
                 "when not matched then insert (a) values (s.a);")
    assert "\n\n" not in out.strip()


def test_blank_lines_between_clauses_leaves_a_subquery_and_a_cte_alone():
    out = gapped("with a as (select 1 x from t where x = 1) select * from a "
                 "where a.x in (select c from d where e = 1) order by 1;")
    assert "SELECT 1 x\n  FROM t\n  WHERE x = 1\n)" in out
    assert "IN (SELECT c\n" in out and "\n\nFROM a\n\nWHERE a.x IN" in out
    assert out.rstrip().endswith("\n\nORDER BY 1;")


def test_blank_lines_between_clauses_still_gaps_the_statements_own_clauses_in_a_river():
    out = gapped("update t set a = 1 where b = 2 returning a;", clause_keyword_align="river")
    assert out == "UPDATE t\n\n   SET a = 1\n\n WHERE b = 2\n\nRETURNING a;\n"


# the generated .sqlfluff must pass sqlfluff over the output
ROUTINES = ("create function f() returns int language plpgsql as $$ begin return 1; end; $$;\n"
            "create procedure g() language sql as $$ select 1; select 2 $$;\n"
            "create or replace function h(a int) returns table (x int) language plpgsql as $$\n"
            "begin\n  return query select a from t where a > 1;\nend;\n$$;\n"
            "select a, b from t where x = 1;\nselect 1;\n")


def test_semicolon_own_line_applies_to_a_dollar_routine_too():
    style = Style(semicolon_placement="own_line")
    out = stable(ROUTINES, style, ast=False)
    assert "END;\n$$\n;\n" in out
    assert "SELECT 2\n$$\n;\n" in out
    assert "\n$$;" not in out
    assert fmt(ROUTINES, Style()).count("$$;") == 3


def test_semicolon_own_line_output_lints_clean_under_the_generated_sqlfluff(tmp_path):
    pytest.importorskip("sqlfluff")
    import subprocess
    import sys
    style = Style(semicolon_placement="own_line")
    (tmp_path / "out.sql").write_text(fmt(ROUTINES, style))
    (tmp_path / ".sqlfluff").write_text(sqlfluff_config(style, "postgres"))
    run = subprocess.run([sys.executable, "-m", "sqlfluff", "lint", "out.sql"], cwd=tmp_path,
                         capture_output=True, text=True, check=False)
    assert run.returncode == 0, run.stdout + run.stderr


def test_leading_comma_space_false_keeps_a_ctes_comma_at_the_margin():
    out = stable("with a as (select 1), b as (select 2) select 1;",
                 Style(leading_comma_space=False))
    assert "\n)\n\n,b AS (\n" in out
    assert "\n ,b" not in out
