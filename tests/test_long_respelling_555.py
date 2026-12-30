"""#555 (1.8): the word a "layout abandoned" warning names is found in linear time.

Two whole statements were compared token by token, which took 19 seconds for a T-SQL list of
500 `a::int` and eight times that for each doubling.
"""
import difflib

import pytest

from sqlalign import spelling
from sqlalign.formatter import format_sql
from sqlalign.style import preset_style


@pytest.mark.parametrize("before", [0, 5, 3000])
def test_a_long_statement_is_compared_near_its_first_difference(before, monkeypatch):
    lengths = []
    matcher = difflib.SequenceMatcher

    def spy(junk, x, y, **options):
        lengths.append(max(len(x), len(y)))
        return matcher(junk, x, y, **options)

    monkeypatch.setattr(spelling.difflib, "SequenceMatcher", spy)
    items = ["b"] * before + ["a::int"] * 1000
    result = format_sql(f"select {', '.join(items)} from t;", "tsql", preset_style("compact"))
    assert [d.reason for d in result.declines] == ["layout abandoned: :: would be respelt"]
    assert lengths and max(lengths) <= spelling._COMPARED


@pytest.mark.parametrize("before", [0, 90, 700])
def test_the_end_of_the_compared_part_is_not_named(before):
    """One word is added early: what the cut leaves over at the end is no difference."""
    items = ", ".join(["b"] * before)
    tail = ", ".join(["c = 1"] * 500)
    a = f"select {items or 'b'} from t offset 10 where {tail}"
    b = f"select {items or 'b'} from t offset 10 rows where {tail}"
    assert spelling.first_respelling(a, b, "tsql") == "OFFSET"
