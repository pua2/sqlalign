"""A comment beside an IF/ELSIF/ELSE keeps its row (#242).

An own-line comment before an `IF` condition or before its `THEN` used to be glued
onto the `IF` row as a trailing comment, and a comment that sent the condition to
the decline path still had the row rebuilt around it. Every position, both comment
forms and both placements are checked: the comment stays on the same side of the
same two neighbouring words, on its own row or not as written, nothing declines
without a name, and a second pass changes nothing under every preset.
"""
import re

import pytest

from sqlalign import format_result
from sqlalign.style import PRESETS, preset_style

SKELETON = ("create function f(p int) returns int as $$\nbegin\n"
            "  if {0}p{1} > 1{2} then{3}\n    v := 1;\n"
            "  elsif {4}p{5} = 0{6} then{7}\n    v := 2;\n"
            "  else{8}\n    v := 3;\n"
            "  end if;\n  return v;\nend;\n$$ language plpgsql;")
SLOTS = {
    "before the condition": 0, "inside the condition": 1, "before THEN": 2, "after THEN": 3,
    "before the ELSIF condition": 4, "inside the ELSIF condition": 5,
    "before the ELSIF THEN": 6, "after the ELSIF THEN": 7, "after ELSE": 8,
}
FORMS = {
    "line, trailing": " -- cmt\n",
    "block, trailing": " /* cmt */ ",
    "line, own row": "\n-- cmt\n",
    "block, own row": "\n/* cmt */\n",
}
TOKEN = re.compile(r"--[^\n]*|/\*.*?\*/|[A-Za-z_]\w*|\d+|\S", re.S)
NAMED = {"comment inside a plpgsql condition", "comment inside a plpgsql statement"}


def wrap(body: str) -> str:
    return ("create function f(p int) returns int as $$\nbegin\n"
            f"  {body}\nend;\n$$ language plpgsql;")


def source(slot: int, form: str) -> str:
    parts = [""] * 9
    parts[slot] = form
    return SKELETON.format(*parts)


def where(sql: str) -> tuple[str | None, str | None, bool]:
    """The words either side of the marker comment, and whether it has a row to itself."""
    tokens = TOKEN.findall(sql)
    at = next(i for i, t in enumerate(tokens) if "cmt" in t)
    words = [t.casefold() for t in tokens]
    before = next((w for w in reversed(words[:at]) if "cmt" not in w), None)
    after = next((w for w in words[at + 1:] if w != ";"), None)
    start = sql.index(tokens[at])
    stop = sql.find("\n", start)
    line = sql[sql.rfind("\n", 0, start) + 1:len(sql) if stop < 0 else stop]
    return before, after, line.strip() == tokens[at]


@pytest.mark.parametrize("form", FORMS)
@pytest.mark.parametrize("slot", SLOTS)
def test_a_comment_beside_an_if_keeps_its_neighbours_and_its_row(slot, form):
    src = source(SLOTS[slot], FORMS[form])
    for preset in PRESETS:
        style = preset_style(preset, keyword_case="lower")
        result = format_result(src, dialect="postgres", style=style)
        assert result.text.count("cmt") == 1
        before, after, own = where(src)
        got = where(result.text)
        assert got[:2] == (before, after), result.text
        assert got[2] == own, result.text
        if result.declines:
            # A decline always means the statement stays exactly as written.
            assert {d.reason for d in result.declines} <= NAMED
            assert result.text == src, result.text
        again = format_result(result.text, dialect="postgres", style=style)
        assert again.text == result.text, preset


def test_an_own_row_comment_before_then_stays_between_the_condition_and_then():
    src = wrap("if p > 1\n  -- only when big\n  then\n    v := 1;\n  end if;")
    out = format_result(src, dialect="postgres").text
    assert "IF p > 1\n  -- only when big\n  THEN\n    v := 1;" in out


def test_an_own_row_comment_before_the_condition_stays_above_it_and_is_not_a_decline():
    src = wrap("if\n  -- why\n  p > 1 then\n    v := 1;\n  end if;")
    result = format_result(src, dialect="postgres")
    assert "IF\n  -- why\n  p > 1 THEN\n    v := 1;" in result.text
    assert not result.declines


def test_a_handler_condition_before_then_keeps_then_off_the_comment_row():
    src = wrap("null;\nexception\n  when others -- why\n  then\n    null;")
    result = format_result(src, dialect="postgres")
    assert "WHEN OTHERS -- why\n    THEN" in result.text
    assert format_result(result.text, dialect="postgres").text == result.text
