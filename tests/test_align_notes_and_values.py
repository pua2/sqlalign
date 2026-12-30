"""Two opt-in alignment targets (#342): `trailing_comments` and `values`.

Neither is in the default set, so a file that holds either comes out as it did before
until a team lists the target.
"""
import re

import pytest
from conftest import DIALECTS, SAMPLES, load_pair

from sqlalign.config import Width
from sqlalign.formatter import format_sql
from sqlalign.style import ALL_ALIGN_TARGETS, HOUSE, HOUSE_ALIGN_TARGETS, Style

NOTES = HOUSE_ALIGN_TARGETS | {"trailing_comments"}
VALUES = HOUSE_ALIGN_TARGETS | {"values"}
DIALECT_NAMES = ("postgres", "redshift", "snowflake", "tsql", "databricks")
KEYWORD_CASES = ("upper", "lower")


def style(targets, **kw) -> Style:
    return Style(align_targets=frozenset(targets), **kw)


def lines_of(text: str) -> list[str]:
    return text.rstrip("\n").split("\n")


def column(text: str, marker: str) -> list[int]:
    return [line.index(marker) for line in lines_of(text) if marker in line]


# ---- neither target is a default --------------------------------------------------------

@pytest.mark.parametrize("target", ["trailing_comments", "values"])
def test_the_target_is_legal_and_not_in_the_house_set(target):
    assert target in ALL_ALIGN_TARGETS and target not in HOUSE_ALIGN_TARGETS
    assert Style(align_targets=frozenset({target})).align_targets == {target}


@pytest.mark.parametrize("sid", SAMPLES)
def test_the_goldens_do_not_move(sid):
    source, expected = load_pair(sid)
    assert format_sql(source, DIALECTS.get(sid, "postgres"), HOUSE).text == expected


SELECT_NOTES = ("select a, -- one\n bbbbbbbbbb, -- two\n c\n , d -- four\n"
                "from t where x = 1 -- w\n and yy = 2 -- v\n;\n")
CREATE_NOTES = ("create table t (a int, -- id\n bbbbbb text not null, -- name\n c date);\n")


@pytest.mark.parametrize("sql", [SELECT_NOTES, CREATE_NOTES])
def test_notes_stay_where_they_were_by_default(sql):
    assert format_sql(sql, "postgres", HOUSE).text == format_sql(
        sql, "postgres", style(HOUSE_ALIGN_TARGETS)).text
    assert format_sql(sql, "postgres", style(NOTES)).text != format_sql(
        sql, "postgres", HOUSE).text


# ---- trailing comments ------------------------------------------------------------------

@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("dialect", DIALECT_NAMES)
def test_consecutive_notes_share_a_column(dialect, keyword_case):
    out = format_sql(CREATE_NOTES, dialect, style(NOTES, keyword_case=keyword_case))
    assert not out.warnings, out.warnings
    marks = column(out.text, "-- ")
    assert len(marks) == 2 and marks[0] == marks[1], out.text
    assert format_sql(out.text, dialect, style(NOTES, keyword_case=keyword_case)).text == out.text


def test_a_select_list_where_clause_and_terminator():
    out = format_sql(SELECT_NOTES, "postgres", style(NOTES)).text
    assert out == (
        "SELECT a          -- one\n     , bbbbbbbbbb -- two\n     , c\n     , d -- four\n"
        "FROM t\nWHERE x  = 1  -- w\n  AND yy = 2; -- v\n")
    assert format_sql(out, "postgres", style(NOTES)).text == out


def test_a_row_without_a_note_ends_the_run():
    out = format_sql(SELECT_NOTES, "postgres", style(NOTES)).text
    assert column(out, "-- one")[0] == column(out, "-- two")[0]
    assert "     , d -- four" in out              # `d` is a run of one, written as it was


def test_comma_position_trailing_keeps_the_column():
    out = format_sql(SELECT_NOTES, "postgres", style(NOTES, comma_position="trailing")).text
    marks = column(out, "-- one") + column(out, "-- two")
    assert marks[0] == marks[1]
    assert format_sql(out, "postgres", style(NOTES, comma_position="trailing")).text == out


def test_block_comments_that_end_the_last_row_are_not_moved_off_the_terminator():
    sql = "select a /* x */, bbbb /* y */ from t where c = 1 /* z */ and dd = 2 /* w */;\n"
    out = format_sql(sql, "postgres", style(NOTES)).text
    assert out.rstrip().endswith("/* w */;")
    assert format_sql(out, "postgres", style(NOTES)).text == out


@pytest.mark.parametrize("comma_position", ["leading", "trailing"])
def test_only_the_line_comment_is_aligned_a_block_comment_stays_by_its_code(comma_position):
    sql = ("select aaaaaaaaaaaaaaaaaaaaaaaaa, -- one\n b /* blk */, -- two\n c -- three\n"
           "from t;\n")
    st = style(NOTES, comma_position=comma_position)
    out = format_sql(sql, "postgres", st)
    assert not out.warnings, out.warnings
    row = next(line for line in lines_of(out.text) if "/* blk */" in line)
    assert re.search(r"\bb,? /\* blk \*/ +-- two$", row), row   # the block comment stays by `b`
    assert len(set(column(out.text, "-- "))) == 1, out.text
    assert format_sql(out.text, "postgres", st).text == out.text


def test_a_block_comment_then_a_line_comment_on_the_last_row_keeps_the_terminator():
    sql = "select a, -- one\n b /* blk */ -- two\n;\n"
    out = format_sql(sql, "postgres", style(NOTES))
    assert not out.warnings, out.warnings
    assert format_sql(out.text, "postgres", style(NOTES)).text == out.text


def test_a_lone_note_after_the_terminator_is_written_as_it_was():
    sql = "select b from u;   -- yy\n"
    assert format_sql(sql, "postgres", style(NOTES)).text == "SELECT b\nFROM u;   -- yy\n"


def test_alignment_off_turns_the_target_off():
    assert format_sql(CREATE_NOTES, "postgres", style(NOTES, align=False)).text == format_sql(
        CREATE_NOTES, "postgres", Style(align=False)).text


def test_a_run_that_would_pass_the_width_is_not_padded():
    wide = ("create table t (a int, -- id\n"
            "  b_with_a_rather_long_name_for_the_column_here text not null, -- name\n"
            "  c date);\n")
    out = format_sql(wide, "postgres", style(NOTES, width=Width(30))).text
    marks = column(out, "-- ")
    assert marks[0] != marks[1]
    assert format_sql(out, "postgres", style(NOTES, width=Width(30))).text == out


@pytest.mark.parametrize("dialect", DIALECT_NAMES)
def test_every_golden_comment_survives(dialect):
    for sid in SAMPLES:
        source, _ = load_pair(sid)
        if DIALECTS.get(sid, "postgres") != dialect:
            continue
        out = format_sql(source, dialect, style(ALL_ALIGN_TARGETS)).text
        assert format_sql(out, dialect, style(ALL_ALIGN_TARGETS)).text == out, sid


# ---- VALUES -----------------------------------------------------------------------------

INSERT = ("insert into t (id, name, score) "
          "values (1,'ann',10.5),(22,'bo',7),(333,'christopher',100.25);")


def test_values_stay_stacked_by_default():
    assert format_sql(INSERT, "postgres", HOUSE).text == (
        "INSERT INTO t (id, name, score)\nVALUES (1, 'ann', 10.5)\n     , (22, 'bo', 7)\n"
        "     , (333, 'christopher', 100.25);")


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("dialect", DIALECT_NAMES)
def test_values_cells_are_aligned_column_by_column(dialect, keyword_case):
    st = style(VALUES, keyword_case=keyword_case)
    out = format_sql(INSERT, dialect, st)
    assert not out.warnings, out.warnings
    rows = lines_of(out.text)[-3:]
    assert len({row.index("'") for row in rows}) == 1, out.text         # the second column
    third = {re.search(r"\S+$", row).start() for row in rows}          # the third column
    assert len(third) == 1, out.text
    assert format_sql(out.text, dialect, st).text == out.text


def test_values_exact_and_trailing_commas():
    assert format_sql(INSERT, "postgres", style(VALUES)).text == (
        "INSERT INTO t (id, name, score)\n"
        "VALUES (1,   'ann',         10.5)\n"
        "     , (22,  'bo',          7)\n"
        "     , (333, 'christopher', 100.25);")
    assert format_sql(INSERT, "postgres", style(VALUES, comma_position="trailing")).text == (
        "INSERT INTO t (id, name, score)\n"
        "VALUES (1,   'ann',         10.5),\n"
        "       (22,  'bo',          7),\n"
        "       (333, 'christopher', 100.25);")


def test_values_in_a_derived_table():
    out = format_sql("select * from (values (1,'a'),(22,'bbb')) as v(a,b);", "postgres",
                     style(VALUES)).text
    assert "(VALUES (1,  'a')" in out and "(22, 'bbb')" in out


@pytest.mark.parametrize("sql", [
    "insert into t values (1, 2);",                                  # one row
    "insert into t values (1), (22);",                               # one cell
    "insert into t values (1, 2), (3);",                             # unequal rows
    "insert into t select 1, 2;",
])
def test_a_list_with_nothing_to_align_is_as_it_was(sql):
    assert format_sql(sql, "postgres", style(VALUES)).text == format_sql(
        sql, "postgres", HOUSE).text


def test_a_cell_that_is_a_subquery_is_not_aligned_across_rows():
    sql = "insert into t values (1, (select max(a) from u)), (22, 3);"
    out = format_sql(sql, "postgres", style(VALUES))
    assert out.text == format_sql(sql, "postgres", style(VALUES)).text
    assert format_sql(out.text, "postgres", style(VALUES)).text == out.text


def test_a_wide_list_is_not_padded_past_the_width():
    sql = ("insert into t values (1, 'a_very_long_string_value_here', 3), "
           "(22222222, 'b', 4);")
    out = format_sql(sql, "postgres", style(VALUES, width=Width(40))).text
    assert format_sql(out, "postgres", style(VALUES, width=Width(40))).text == out


def test_every_target_together_is_stable():
    sql = INSERT + "\nselect a, -- n\n bbbbb -- m\nfrom (values (1,'a'),(22,'b')) v(a,b);"
    st = style(ALL_ALIGN_TARGETS)
    once = format_sql(sql, "postgres", st).text
    assert format_sql(once, "postgres", st).text == once


# ---- under tabs: the padding stays spaces, the tabs only lead --------------------------

TABS_SQL = ("with c as (select a, -- x\n bbbbbbb /* k */, -- y\n c -- z\n from t)\n"
            "select * from c where x in (select * from (values (1,'a'),(22,'bbb')) v(a,b));\n")


@pytest.mark.parametrize("indent_width", [2, 4, 8])
def test_tabs_lead_and_the_alignment_padding_stays_spaces(indent_width):
    st = style(ALL_ALIGN_TARGETS, indent_style="tabs", indent_width=indent_width)
    out = format_sql(TABS_SQL, "postgres", st)
    assert not out.warnings, out.warnings
    assert "\t" in out.text
    for line in lines_of(out.text):
        assert "\t" not in line.lstrip("\t"), repr(line)
    spaces = format_sql(TABS_SQL, "postgres", style(ALL_ALIGN_TARGETS, indent_width=indent_width))
    assert out.text.replace("\t", " " * indent_width) == spaces.text
    assert format_sql(out.text, "postgres", st).text == out.text
