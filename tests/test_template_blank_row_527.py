"""A T-SQL template with code after it on its row gains no blank row on a second run (#527).

Without a `;` after the template, the statement split cuts `{{ m }} select 1` in two,
and the layout gives the code its own row. The next run reads the template, then
alone on its row, as that statement's comment, so the gap above it is the gap
between the statements on either side. The first run has to give that already.
"""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, preset_style

TAIL = "select 1 from t;\n"
# Statements after a `;` that the second run used to move.
MOVED = [
    ("after a statement", "select a from t;\n{{ m }} " + TAIL),
    ("on the statement's row", "select a from t; {{ m }} " + TAIL),
    ("a blank row already", "select a from t;\n\n{{ m }} " + TAIL),
    ("two blank rows", "select a from t;\n\n\n{{ m }} " + TAIL),
    ("after a note", "select a from t;\n-- c\n{{ m }} " + TAIL),
    ("after a standing template", "select a from t;\n{{ n }}\n{{ m }} " + TAIL),
    ("a block word as a comment", "select a from t;\n{# c #}\n{{ m }} " + TAIL),
    ("twice", "select a from t;\n{{ m }} select b from u;\n{{ n }} " + TAIL),
    ("one row follows", "select a from t;\n{{ m }} use db;\n"),
    ("one row before", "use db;\n{{ m }} " + TAIL),
    ("in a block", "begin\nselect a from t;\n{{ m }} " + TAIL + "end;\n"),
    ("in a block after one row", "begin\nuse db;\n{{ m }} " + TAIL + "end;\n"),
    ("in a routine", "create procedure p as\nuse db;\n{{ m }} " + TAIL + "go\n"),
    ("in an IF block", "if @a = 1 begin\nuse db;\n{{ m }} " + TAIL + "end\n"),
]
OTHER = [
    ("first in the file", "{{ m }} " + TAIL),
    ("several on a row", "select a from t;\n{{ m }} {{ n }} " + TAIL),
    ("an if tag", "select a from t;\n{% if x %} " + TAIL + "{% endif %}\n"),
    ("a jinja comment", "select a from t;\n{# c #} " + TAIL),
    ("after code", "select a from t; " + TAIL.replace(";", " {{ m }};")),
    ("no semicolon", "select a from t\n{{ m }} " + TAIL),
    ("a trailing note", "select a from t; -- n\n{{ m }} " + TAIL),
    ("first in a block", "begin\n{{ m }} " + TAIL + "end;\n"),
    ("before a branch", "begin\nuse db;\n{{ m }} if @a = 1 begin select 1 end\nend\n"),
    ("one row in a block", "begin\nselect a from t;\n{{ m }} use db;\nend\n"),
    ("the code is declined", "select a from t;\n{{ m }} select 1 from t pivot;\n"),
]


@pytest.mark.parametrize("dialect", ["tsql", "postgres", "redshift", "snowflake", "databricks"])
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("source", [s for _, s in MOVED + OTHER],
                         ids=[n for n, _ in MOVED + OTHER])
def test_first_run_is_a_fixed_point(source, preset, dialect):
    style = preset_style(preset)
    out = format_sql(source, dialect, style).text
    assert format_sql(out, dialect, style).text == out
    assert "".join(out.lower().split()) == "".join(source.lower().split())


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_one_blank_row_above_the_template_and_none_below(preset):
    out = format_sql("select a from t;\n{{ m }} " + TAIL, "tsql", preset_style(preset)).text
    assert ";\n\n{{ m }}\n" in out
    assert "{{ m }}\n\n" not in out


def test_a_one_row_statement_keeps_the_template_adjacent():
    out = format_sql("use db;\n{{ m }} " + TAIL, "tsql", preset_style("house")).text
    assert out.startswith("USE db;\n{{ m }}\nSELECT 1\n")


def test_a_set_count_of_blank_rows_is_kept():
    style = preset_style("house", blank_lines_between_statements=0)
    out = format_sql("select a from t;\n{{ m }} " + TAIL, "tsql", style).text
    assert out == "SELECT a\nFROM t;\n{{ m }}\nSELECT 1\nFROM t;\n"


# Stable as they were: the next run does not read these templates as a comment either,
# or the two statements are not parted.
UNCHANGED = [
    ("after a block comment", "/* n */\n{{ m }} " + TAIL, "/* n */\n{{ m }}\nSELECT 1\n"),
    ("not a template that stands", "{m} " + TAIL, "{m}\nSELECT 1\n"),
    ("the code stays on its row", "{{ m }} select 1\nfrom t pivot;\n",
     "{{ m }} select 1\nfrom t pivot;\n"),
]


@pytest.mark.parametrize(("tail", "below"), [c[1:] for c in UNCHANGED],
                         ids=[c[0] for c in UNCHANGED])
def test_no_blank_row_where_the_next_run_adds_none(tail, below):
    out = format_sql("select a\nfrom t;\n" + tail, "tsql", preset_style("house")).text
    assert out.startswith("SELECT a\nFROM t;\n" + below)
    assert format_sql(out, "tsql", preset_style("house")).text == out


def test_a_template_before_a_branch_in_a_block_follows_the_row_above():
    source = "begin\nuse db;\n{{ m }} if @a = 1 begin select 1 end\nend\n"
    out = format_sql(source, "tsql", preset_style("house")).text
    assert out.startswith("BEGIN\n  USE db;\n  {{ m }}\n  IF @a = 1\n")
