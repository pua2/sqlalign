"""The river preset starts `MERGE t` where it starts `MERGE INTO t` (#526).

`MERGE` alone is shorter than `SELECT`, and was right-aligned to its width: a
leading space when first on its row, and after a comment or a statement on its
row one column more on every run.
"""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import KEYWORD_CASES, PRESETS, preset_style

BODY = "t using s on t.a = s.a when matched then update set b = 1"
# (name, what stands before the MERGE on its row, what follows it, dialects)
ALL = ("postgres", "redshift", "snowflake", "databricks", "tsql")
PLACES = [
    ("first", "", ";", ALL),
    ("a comment", "/* c */ ", ";", ALL),
    ("a statement", "select 1; ", ";", ALL),
    ("no semicolon", "select 1 ", ";", ("tsql",)),
    ("a block", "begin ", "; end;", ("tsql",)),
    ("a routine", "create procedure p as begin ", "; end;", ("tsql",)),
    ("after a CTE", "with c as (select 1 as a) ", ";", ("postgres", "tsql")),
]
CASES = [(f"{name}-{dialect}", before, after, dialect)
         for name, before, after, dialects in PLACES for dialect in dialects]


def _merge_column(text):
    row = next(r for r in text.split("\n") if "merge " in r.lower())
    return row.lower().index("merge ")


@pytest.mark.parametrize("case", KEYWORD_CASES)
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize(("before", "after", "dialect"), [c[1:] for c in CASES],
                         ids=[c[0] for c in CASES])
def test_merge_starts_where_merge_into_does(before, after, dialect, preset, case):
    style = preset_style(preset, keyword_case=case)
    bare = format_sql(f"{before}merge {BODY}{after}\n", dialect, style).text
    into = format_sql(f"{before}merge into {BODY}{after}\n", dialect, style).text
    assert format_sql(bare, dialect, style).text == bare
    assert _merge_column(bare) == _merge_column(into)
    assert bare.lower().split() == [w for w in into.lower().split() if w != "into"]


def test_river_merge_is_flush_with_its_rows():
    out = format_sql(f"merge {BODY};\n", "tsql", preset_style("river")).text
    assert out.startswith("MERGE t\nUSING s\n")
