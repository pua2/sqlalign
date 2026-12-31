"""Each tool's off/on markers are a family of their own (#388): only an `on` of the
family that opened a region closes it, and what is kept is the union of every
family's regions."""
import random
from itertools import groupby

import pytest

from sqlalign.formatter import format_sql
from sqlalign.offregions import kept_lines, off_spans
from sqlalign.style import PRESETS, SUPPORTED_DIALECTS, Style, preset_style

DIALECTS = sorted(SUPPORTED_DIALECTS)
OTHERS = Style(other_off_markers=True)
FAMILIES = {
    "sqlalign": ("-- sqlalign: off", "-- sqlalign: on"),
    "fmt": ("-- fmt: off", "-- fmt: on"),
    "sql-prompt": ("-- SQL Prompt formatting off", "--  sql  prompt  FORMATTING  on"),
    "sql-formatter": ("/* sql-formatter-disable */", "/* SQL-Formatter-enable */"),
    "sql-parser-cst": ("/* sql-parser-cst-disable */", "/* sql-parser-cst-enable */"),
}
ALWAYS_READ = ("sqlalign", "fmt")
RAW = "select   x,y from   z;\n"


def stable(sql, style=OTHERS, dialect="postgres", **kwargs):
    out = format_sql(sql, dialect, style, **kwargs).text
    assert format_sql(out, dialect, style, **kwargs).text == out
    return out


def fmt(sql, style=OTHERS, dialect="postgres"):
    return format_sql(sql, dialect, style).text


@pytest.mark.parametrize("outer", FAMILIES)
@pytest.mark.parametrize("inner", FAMILIES)
def test_an_on_of_another_family_does_not_close_the_region(outer, inner):
    if outer == inner:
        pytest.skip("one family")
    off, on = FAMILIES[outer]
    src = f"{RAW}{off}\n{RAW}{FAMILIES[inner][1]}\n{RAW}{on}\n{RAW}"
    assert stable(src) == f"{fmt(RAW)}{off}\n{RAW}{FAMILIES[inner][1]}\n{RAW}{on}\n{fmt(RAW)}"
    assert len(off_spans(src, "postgres", others=True)) == 1


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("dialect", DIALECTS)
def test_overlapping_regions_keep_their_union(preset, dialect):
    style = preset_style(preset)
    head = f"-- sqlalign: off\n{RAW}-- fmt: off\n{RAW}-- sqlalign: on\n{RAW}-- fmt: on\n"
    out = stable(head + RAW, style, dialect)
    assert out.startswith(head)
    assert out[len(head):].lstrip("\n") == fmt(RAW, style, dialect)
    assert off_spans(head + RAW, dialect) == [(0, len(head))]


def test_nested_regions_are_one_span():
    src = f"-- fmt: off\n-- sqlalign: off\n{RAW}-- sqlalign: on\n{RAW}-- fmt: on\n{RAW}"
    assert off_spans(src, "postgres") == [(0, len(src) - len(RAW))]


def test_touching_regions_stay_two():
    one = f"-- fmt: off\n{RAW}-- fmt: on\n"
    two = f"-- sqlalign: off\n{RAW}-- sqlalign: on\n"
    assert off_spans(one + two, "postgres") == [(0, len(one)), (len(one), len(one + two))]


@pytest.mark.parametrize("off, on", [("-- sqlalign: off", "-- fmt: on"),
                                     ("-- fmt: off", "-- sqlalign: on")])
def test_closing_with_another_tools_marker_keeps_the_rest_of_the_file(off, on):
    src = f"{off}\n{RAW}{on}\n{RAW}{RAW}"
    assert stable(src, Style()) == src


def test_other_families_are_not_read_without_the_setting():
    src = f"-- fmt: off\n-- SQL Prompt formatting off\n{RAW}-- fmt: on\n{RAW}"
    assert stable(src, Style()).endswith(f"-- fmt: on\n{fmt(RAW, Style())}")
    assert stable(src) == src


def test_report_counts_every_statement_of_the_union():
    src = f"-- sqlalign: off\n-- fmt: off\n{RAW}-- sqlalign: on\n{RAW}-- fmt: on\n{RAW}"
    result = format_sql(src)
    assert result.statements == 3
    assert [d.reason for d in result.declines] == ["-- sqlalign: off region"] * 2
    assert result.outcomes == ("formatted",)


def test_linter_lines_are_the_union():
    src = f"-- sqlalign: off\n-- fmt: off\n{RAW}-- sqlalign: on\n{RAW}-- fmt: on\n{RAW}"
    assert kept_lines(src, "postgres") == frozenset(range(1, 7))


def test_lines_range_over_a_merged_region():
    src = f"-- sqlalign: off\n-- fmt: off\n{RAW}-- sqlalign: on\n{RAW}-- fmt: on\n{RAW}{RAW}"
    out = stable(src, Style(), lines=((1, 7),))
    assert out == src.replace(f"-- fmt: on\n{RAW}", f"-- fmt: on\n{fmt(RAW)}")


def test_skip_inside_a_region_stays_as_written():
    src = f"-- fmt: off\n-- sqlalign: skip\n{RAW}-- sqlalign: on\n{RAW}-- fmt: on\n{RAW}"
    assert stable(src).startswith(src[:-len(RAW)])


def test_skip_file_inside_a_region():
    src = f"-- fmt: off\n-- sqlalign: skip-file\n-- sqlalign: on\n-- fmt: on\n{RAW}"
    assert stable(src) == src


@pytest.mark.parametrize("dialect", DIALECTS)
def test_region_from_one_statement_into_another(dialect):
    head = "select a,b\n-- sqlalign: off\n  from   t;\n-- fmt: off\nselect c,d\n"
    src = f"{head}-- sqlalign: on\n  from   u;\n-- fmt: on\n{RAW}"
    out = stable(src, dialect=dialect)
    assert out.replace("\n\n", "\n").startswith(src[:-len(RAW)])
    assert out.endswith(fmt(RAW, dialect=dialect))


@pytest.mark.parametrize("opener", ["-- sqlalign: off", "-- fmt: off"])
def test_markers_of_two_families_in_a_dollar_body(opener):
    family = opener.split()[1]
    other = "-- fmt: on" if family == "sqlalign:" else "-- sqlalign: on"
    src = ("create function f() returns void language plpgsql as $$\nbegin\n"
           f"{opener}\n  delete   from t;\n{other}\n  delete   from u;\nend;\n$$;\n{RAW}")
    assert stable(src) == src


def test_tsql_body_with_go():
    body = ("create procedure p as\nbegin\n-- sqlalign: off\n  select   1;\n-- fmt: on\n"
            "  select   2;\nend\nGO\n")
    src = f"{body}{RAW}-- sqlalign: on\n{RAW}"
    out = stable(src, dialect="tsql")
    assert out.startswith(src[:-len(RAW)])
    assert out.endswith(fmt(RAW, dialect="tsql"))


def test_crlf_and_tabs():
    src = ("\t-- sqlalign:\toff\r\n-- fmt:off\r\nselect\tx from\tz;\r\n\t-- sqlalign: on\r\n"
           "select\ty from\tz;\r\n-- fmt: on\r\n")
    assert stable(src + RAW.replace("\n", "\r\n")).startswith(src)


@pytest.mark.parametrize("hidden", ["select '\n-- fmt: off\n' as a;\n",
                                    "/* /* \n-- fmt: off\n */ */\n"])
def test_marker_in_a_string_or_nested_comment_opens_nothing(hidden):
    src = f"{hidden}-- sqlalign: off\n{RAW}-- sqlalign: on\n{RAW}"
    assert stable(src).endswith(f"-- sqlalign: on\n{fmt(RAW)}")


def reference(lines, others):
    """The rule, a line at a time: is each line kept?"""
    marks = {text: (family, verb) for family, pair in FAMILIES.items()
             if others or family in ALWAYS_READ
             for verb, text in zip((True, False), pair, strict=True)}
    opened, kept = set(), []
    for line in lines:
        family, off = marks.get(line.strip(), (None, None))
        if off:
            opened.add(family)
        kept.append(bool(opened))
        if off is False:
            opened.discard(family)
    return kept


@pytest.mark.parametrize("seed", range(120))
def test_random_mixed_families_match_the_reference(seed):
    rng = random.Random(seed)
    others = seed % 4 != 0
    style = Style(other_off_markers=others)
    dialect = DIALECTS[seed % len(DIALECTS)]
    markers = [text for pair in FAMILIES.values() for text in pair]
    lines = [rng.choice(markers) if rng.random() < 0.5 else f"select   a{n},b from t{n};"
             for n in range(rng.randint(2, 16))]
    kept = reference(lines, others)
    expected = "".join(
        line + "\n" if keep or not line.startswith("select") else fmt(line + "\n", style, dialect)
        for line, keep in zip(lines, kept, strict=True))
    src = "".join(line + "\n" for line in lines)
    out = stable(src, style, dialect)
    # The join may add a blank line between statements, never inside a kept run of lines.
    assert [row for row in out.splitlines() if row] == expected.splitlines()
    for keep, run in groupby(zip(kept, lines, strict=True), key=lambda pair: pair[0]):
        if keep:
            assert "".join(line + "\n" for _, line in run) in out
    spanned = {n for lo, hi in off_spans(src, dialect, others)
               for n in range(src.count("\n", 0, lo) + 1, src.count("\n", 0, hi) + 1)}
    assert spanned == {n for n, keep in enumerate(kept, 1) if keep}
