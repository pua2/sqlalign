"""No output line is longer than the width unless the same content was already
that long in the input.

The width is a limit for what the layout can break: an alignment scope is not
padded past it and a long expression wraps. What stays long is a line the
formatter had no place to break, an unbreakable token run copied from the input.
Run `tools/overwidth.py` for the same count over the field-test inputs too.
"""
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import DIALECTS, FIXTURES, SAMPLES

from sqlalign.formatter import format_sql

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

from overwidth import made_over

WIDTH = 100


@pytest.mark.parametrize("sid", SAMPLES)
def test_no_line_is_made_longer_than_the_width(sid):
    source = (FIXTURES / "input" / f"{sid}.sql").read_text()
    out = format_sql(source, DIALECTS.get(sid, "postgres")).text
    assert made_over(source, out, WIDTH) == []


def test_the_bound_is_tight_enough_to_see_a_long_line():
    source = "select a from t where " + " and ".join(f"c{i} = {i}" for i in range(40)) + "\n"
    long = "x" * 120
    assert made_over(source, long, WIDTH) == [long]
    assert made_over(source, format_sql(source).text, WIDTH) == []


def test_a_row_joined_from_input_lines_is_not_excused_by_the_input():
    """The squashed source holds the joined text; no single input line does."""
    source = ("select 1 from t where a_long_column_name_for_the_test\n"
              "  is distinct from another_long_column_name_for_the_test\n"
              "  and b > 1;\n")
    joined = ("WHERE a_long_column_name_for_the_test is distinct from "
              "another_long_column_name_for_the_test AND b > 1" + " " * 20 + "x")
    assert made_over(source, joined, WIDTH) == [joined]


def test_no_line_is_made_longer_than_the_width_in_any_recorded_input():
    """Every input: the goldens, `samples/queries.sql` and the statements the two
    field-test files format. `tools/overwidth.py` records the field inputs by
    running those files, so it runs in its own process."""
    tool = Path(__file__).resolve().parent.parent / "tools" / "overwidth.py"
    done = subprocess.run([sys.executable, str(tool), "--width", str(WIDTH), "--list"],
                          capture_output=True, text=True, timeout=600, check=False)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize("sid", SAMPLES)
def test_a_narrower_width_never_leaves_a_longer_line(sid):
    """The longest line the formatter made (not one copied from the input) only
    grows with the width."""
    import dataclasses

    from sqlalign.config import Width
    from sqlalign.style import HOUSE

    source = (FIXTURES / "input" / f"{sid}.sql").read_text()
    dialect = DIALECTS.get(sid, "postgres")
    longest = []
    for width in (40, 60, 80, 100, 120):
        out = format_sql(source, dialect, dataclasses.replace(HOUSE, width=Width(width))).text
        longest.append(max((len(ln) for ln in made_over(source, out, 0)), default=0))
    assert longest == sorted(longest), longest
