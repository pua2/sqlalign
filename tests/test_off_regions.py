"""`-- sqlalign: off` / `on`, `-- fmt: off` / `on` and `-- sqlalign: skip-file`:
a region comes back byte-identical, the statements around it format as usual, and
a region that touches a statement's code keeps that whole statement."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import SUPPORTED_DIALECTS

SRC = str(Path(__file__).parent.parent / "src")
MESSY = "select a,b from t where a=1;\n"
FMT = "SELECT a\n     , b\nFROM t\nWHERE a = 1;\n"
RAW = "select   x,y\n   from   z;\n"
DIALECTS = sorted(SUPPORTED_DIALECTS)


@pytest.mark.parametrize("off, on", [("-- sqlalign: off", "-- sqlalign: on"),
                                     ("-- fmt: off", "-- fmt: on"),
                                     ("--  SQLAlign:OFF  ", "-- sqlalign: ON")])
@pytest.mark.parametrize("dialect", DIALECTS)
def test_region_is_byte_identical_and_neighbours_format(off, on, dialect):
    src = f"{MESSY}{off}\n{RAW}{on}\n{MESSY}"
    out = format_sql(src, dialect).text
    assert out == f"{FMT}{off}\n{RAW}{on}\n{FMT}"
    assert format_sql(out, dialect).text == out


def test_region_keeps_blank_lines_and_comments_as_written():
    src = f"{MESSY}\n\n\n-- fmt: off\n\n  select   1  ;\n\n-- note\n-- fmt: on\n{MESSY}"
    out = format_sql(src).text
    assert out == f"{FMT}\n\n\n-- fmt: off\n\n  select   1  ;\n\n-- note\n-- fmt: on\n{FMT}"


def test_unclosed_off_runs_to_end_of_file():
    src = f"{MESSY}-- sqlalign: off\n{RAW}{MESSY}"
    assert format_sql(src).text == f"{FMT}-- sqlalign: off\n{RAW}{MESSY}"


def test_off_with_nothing_after_it():
    src = f"{MESSY}-- fmt: off\n"
    assert format_sql(src).text == f"{FMT}-- fmt: off\n"


def test_stray_on_and_repeated_off_change_nothing():
    src = f"-- fmt: on\n{MESSY}-- fmt: off\n{RAW}-- fmt: off\n{RAW}-- fmt: on\n{MESSY}"
    kept = f"-- fmt: off\n{RAW}-- fmt: off\n{RAW}-- fmt: on\n"
    assert format_sql(src).text == f"-- fmt: on\n{FMT}{kept}{FMT}"


def test_two_regions():
    src = f"-- fmt: off\n{RAW}-- fmt: on\n{MESSY}-- fmt: off\n{RAW}-- fmt: on\n"
    region = f"-- fmt: off\n{RAW}-- fmt: on\n"
    assert format_sql(src).text == f"{region}{FMT}{region}"


def test_region_starting_mid_statement_keeps_the_whole_statement():
    src = "select a,b\n-- fmt: off\n  from   t;\n-- fmt: on\n" + MESSY
    assert format_sql(src).text == "select a,b\n-- fmt: off\n  from   t;\n-- fmt: on\n" + FMT


def test_region_ending_mid_statement_keeps_the_whole_statement():
    src = "-- fmt: off\nselect 1;\nselect a,b\n-- fmt: on\n  from   t;\n" + MESSY
    kept = "-- fmt: off\nselect 1;\nselect a,b\n-- fmt: on\n  from   t;\n\n"
    assert format_sql(src).text == kept + FMT


def test_marker_must_be_alone_on_its_line():
    src = "select a,b from t; -- fmt: off\nselect c,d from u;\n"
    assert format_sql(src).text.startswith("SELECT a\n")
    assert "SELECT c\n" in format_sql(src).text


def test_marker_in_a_string_or_block_comment_is_not_one():
    src = "select '\n-- fmt: off\n' as x;\n/*\n-- fmt: off\n*/\nselect c,d from u;\n"
    assert "SELECT c\n     , d\nFROM u;" in format_sql(src).text


def test_marker_with_text_after_it_is_not_one():
    src = "-- fmt: off because\nselect c,d from u;\n"
    assert "SELECT c\n" in format_sql(src).text


def test_region_counts_as_skipped_not_formatted():
    result = format_sql(f"{MESSY}-- fmt: off\n{RAW}-- fmt: on\n")
    assert result.statements == 2
    assert [d.kind for d in result.declines] == ["skipped"]
    assert result.warnings == []


def test_region_text_that_does_not_parse_raises_no_warning():
    src = f"-- fmt: off\nselect from where )( group;\n-- fmt: on\n{MESSY}"
    result = format_sql(src)
    assert result.text == f"-- fmt: off\nselect from where )( group;\n-- fmt: on\n{FMT}"
    assert result.warnings == []


def test_slash_comment_markers_in_snowflake():
    src = f"{MESSY}// fmt: off\n{RAW}// fmt: on\n{MESSY}"
    assert format_sql(src, "snowflake").text == f"{FMT}// fmt: off\n{RAW}// fmt: on\n{FMT}"


def test_slash_marker_is_not_a_comment_elsewhere():
    src = f"// fmt: off\n{MESSY}"
    assert format_sql(src, "postgres").warnings != [] or format_sql(src, "postgres").text != src


PG_BODY = """create function f() returns int language plpgsql as $$
begin
  -- fmt: off
  select   1   into  x;
  -- fmt: on
  return   1;
end;
$$;
"""


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
def test_marker_inside_dollar_body_keeps_the_routine_as_written(dialect):
    src = f"{MESSY}{PG_BODY}{MESSY}"
    assert format_sql(src, dialect).text == f"{FMT}{PG_BODY}\n{FMT}"


def test_marker_in_a_body_string_is_not_a_marker():
    body = "create function f() returns text language sql as $$ select '\n-- fmt: off\n' $$;\n"
    assert format_sql(f"{body}{MESSY}").text.endswith(FMT)


TSQL_BODY = """CREATE PROCEDURE p
AS
BEGIN
    SET NOCOUNT ON;
    -- sqlalign: off
    select   1   as  x;
    -- sqlalign: on
    SELECT 2;
END;
"""


def test_marker_inside_tsql_body_keeps_the_procedure_as_written():
    src = f"{MESSY}GO\n{TSQL_BODY}GO\n{MESSY}"
    out = format_sql(src, "tsql").text
    assert TSQL_BODY in out
    assert out.startswith(FMT)
    assert out.endswith(FMT)


def test_tsql_region_around_go_batches():
    src = f"-- fmt: off\nselect  1\nGO\nselect  2\nGO\n-- fmt: on\n{MESSY}"
    out = format_sql(src, "tsql").text
    assert out == f"-- fmt: off\nselect  1\nGO\nselect  2\nGO\n-- fmt: on\n{FMT}"


def test_lines_range_and_regions_combine():
    src = f"{MESSY}-- fmt: off\n{RAW}-- fmt: on\n{MESSY}"
    out = format_sql(src, lines=((1, 1),)).text
    assert out == f"{FMT}-- fmt: off\n{RAW}-- fmt: on\n{MESSY}"
    out = format_sql(src, lines=((6, 6),)).text
    assert out == f"{MESSY}-- fmt: off\n{RAW}-- fmt: on\n{FMT}"


def test_region_keeps_crlf_and_lf_endings_as_written():
    region = "-- fmt: off\r\nselect  1\r\n  from t;\n-- fmt: on\r\n"
    src = "select a,b from t where a=1;\r\n" + region
    out = format_sql(src).text
    assert out.endswith(region)


def test_templated_region():
    src = "-- fmt: off\nselect  {{ x }}  from t;\n-- fmt: on\nselect a,b from {{ t }};\n"
    out = format_sql(src).text
    assert out.startswith("-- fmt: off\nselect  {{ x }}  from t;\n-- fmt: on\n")
    assert "SELECT a\n" in out


def test_idempotent_with_a_marker_after_a_formatted_statement():
    src = f"select a,b from t where a=1;\n\n-- fmt: off\n{RAW}-- fmt: on\n\n{MESSY}"
    once = format_sql(src).text
    assert format_sql(once).text == once


@pytest.mark.parametrize("dialect", DIALECTS)
def test_skip_file_leaves_everything_as_written(dialect):
    src = f"-- sqlalign: skip-file\n{MESSY}{RAW}select from )(\n"
    result = format_sql(src, dialect)
    assert result.text == src
    assert result.warnings == []
    assert [d.kind for d in result.declines] == ["skipped"]


def test_skip_file_after_other_header_comments_and_a_bom():
    src = "﻿-- licence\n/* header */\n\n-- SQLAlign: Skip-File\n" + MESSY
    assert format_sql(src).text == src


def test_skip_file_keeps_crlf_even_when_asked_to_convert():
    src = "-- sqlalign: skip-file\r\n" + MESSY.replace("\n", "\r\n")
    assert format_sql(src, line_ending="lf").text == src


def test_skip_file_below_the_first_statement_skips_only_that_statement_not_the_file():
    src = f"{MESSY}-- sqlalign: skip-file\n{MESSY}"
    out = format_sql(src).text
    assert out.startswith(FMT)
    assert "SELECT a\n     , b" in out


def test_skip_file_marker_does_not_trip_the_one_statement_marker():
    src = f"{MESSY}-- sqlalign: skip-file\nselect 1;\n"
    assert format_sql(src).text.startswith(FMT)


def _cli(args, cwd, stdin=None):
    env = dict(os.environ)
    return subprocess.run([sys.executable, "-m", "sqlalign", *args], capture_output=True, text=True,
                          cwd=cwd, input=stdin, env={**env, "PYTHONPATH": SRC})


def test_check_diff_and_cache_agree_with_a_region(tmp_path):
    f = tmp_path / "a.sql"
    f.write_text(f"-- fmt: off\n{RAW}-- fmt: on\n")
    cache = ["--cache-dir", str(tmp_path / "cache")]
    assert _cli(["--check", *cache, str(f)], tmp_path).returncode == 0
    assert _cli(["--diff", *cache, str(f)], tmp_path).stdout == ""
    f.write_text(f"-- fmt: off\n{RAW}-- fmt: on\n{MESSY}")
    for _ in range(2):                                  # cold, then from the cache
        checked = _cli(["--check", *cache, str(f)], tmp_path)
        assert checked.returncode == 1
        diff = _cli(["--diff", *cache, str(f)], tmp_path).stdout
        changed = [x for x in diff.splitlines() if x[:1] in "+-" and x[:3] not in ("+++", "---")]
        assert "+SELECT a" in changed and not any("select   x" in x for x in changed)
    assert _cli(["--cache-dir", str(tmp_path / "cache"), str(f)], tmp_path).returncode == 0
    assert f.read_text() == f"-- fmt: off\n{RAW}-- fmt: on\n{FMT}"
    assert _cli(["--check", *cache, str(f)], tmp_path).returncode == 0


def test_skip_file_check_passes_on_a_file_that_would_change(tmp_path):
    f = tmp_path / "a.sql"
    f.write_text(f"-- sqlalign: skip-file\n{MESSY}")
    assert _cli(["--check", "--no-cache", str(f)], tmp_path).returncode == 0


REGION_MIXED = "-- fmt: off\r\nselect  1\n  from t;\r\n-- fmt: on\n"


@pytest.mark.parametrize("ending", ["auto", "lf", "crlf"])
def test_region_keeps_its_own_endings_under_every_line_ending(ending):
    src = "select a,b from t;\r\n" + REGION_MIXED + "select c,d from u;\r\n"
    out = format_sql(src, line_ending=ending).text
    assert REGION_MIXED in out
    outside = out.replace(REGION_MIXED, "")
    if ending == "lf":
        assert "\r" not in outside
    else:
        assert outside.count("\n") == outside.count("\r\n")


@pytest.mark.parametrize("ending", ["lf", "crlf"])
def test_statement_kept_whole_keeps_its_endings_under_an_explicit_line_ending(ending):
    kept = "select a,b\r\n-- fmt: off\n  from   t;\r\n"
    src = f"{kept}-- fmt: on\n{MESSY}"
    assert kept in format_sql(src, line_ending=ending).text


def test_region_in_an_lf_file_stays_lf_when_crlf_is_asked_for():
    region = "-- fmt: off\nselect  1\n  from t;\n-- fmt: on\n"
    out = format_sql(f"{MESSY}{region}{MESSY}", line_ending="crlf").text
    assert region in out
    assert out.startswith(FMT.replace("\n", "\r\n"))


def test_templated_region_keeps_its_endings_under_crlf():
    region = "-- fmt: off\nselect  {{ x }}\n  from t;\n-- fmt: on\n"
    assert region in format_sql(f"{region}{MESSY}", line_ending="crlf").text


def _skipped(src, dialect="postgres"):
    return [d for d in format_sql(src, dialect).declines if d.kind == "skipped"]


@pytest.mark.parametrize("tag", ["$$", "$q$"])
def test_marker_inside_a_dollar_quoted_string_is_not_a_marker(tag):
    src = f"select   a from t;\nselect {tag}\n-- sqlalign: off\n{tag} as x;\nselect   c from v;\n"
    out = format_sql(src).text
    assert _skipped(src) == []
    assert "SELECT c\nFROM v;" in out


def test_marker_inside_a_snowflake_script_body_is_not_a_marker():
    body = ("create function f() returns varchar language javascript as $$\n"
            "// sqlalign: off\nreturn 'x';\n$$;\n")
    src = f"{body}select   c from v;\n"
    assert _skipped(src, "snowflake") == []
    assert "SELECT c\nFROM v;" in format_sql(src, "snowflake").text


def test_marker_inside_a_non_sql_body_is_not_a_marker():
    src = ("create function f() returns int language plpython3u as $$\n"
           "-- fmt: off\nreturn 1\n$$;\nselect   c from v;\n")
    assert _skipped(src) == []
    assert "SELECT c\nFROM v;" in format_sql(src).text


def test_marker_in_a_string_inside_a_plpgsql_body_is_not_a_marker():
    src = ("create function f() returns void language plpgsql as $$\nbegin\n"
           "  execute $q$\n-- fmt: off\n$q$;\nend;\n$$;\nselect   c from v;\n")
    assert [d for d in _skipped(src) if "region" in d.reason] == []
    assert "SELECT c\nFROM v;" in format_sql(src).text


def test_marker_inside_a_do_block_still_counts():
    src = ("do $$\nbegin\n  -- fmt: off\n  perform   1;\n  -- fmt: on\nend;\n$$;\n"
           "select   c from v;\n")
    assert len(_skipped(src)) == 1
    assert "SELECT c\nFROM v;" in format_sql(src).text
