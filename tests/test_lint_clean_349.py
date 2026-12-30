"""sqlalign's output lints clean under the config it generates (#349).

What "clean" means, because sqlalign is a formatter and not a linter:

(a) the rules sqlalign decides, **layout and letter case of keywords and literals** (every `LT`
    rule, CP01 and CP04), find NOTHING in its output;
(b) every other rule the generated config leaves on (aliasing, ambiguous, convention, references,
    structure, templating, CP02, parse errors ...) finds nothing in the output that it does not
    also find in the input, compared per file by rule code and count: the findings are about the
    author's words, which sqlalign never changes, and it must cause none. (A file the input
    could not be parsed in is not compared for parse errors.)
CP03 and CP05 are off in the generated config (docs/guide/sqlfluff.md says why).

A statement sqlalign declines or leaves verbatim is its author's text byte for byte, so it is
left out of both sides; a file with one is compared statement by statement.

Inputs, each in its own dialect and (slow part) in every dialect: the golden inputs, the doc
fixtures, the kit of field constructs in `tests/fixtures/lint`, `samples/queries.sql` (in all five)
and, in the slow part, every SQL string of the field tests (`test_no_rewrite.FIELD`).

Cost, measured on a laptop: the fast part, 21 styles over each input in its own dialect, about
2.3 minutes; the slow part (marked `slow`; CI runs it as its own job and `scripts/local-ci.sh`
runs that job too), 4 styles over every golden in every dialect and the field strings, about
1.4 minutes.
"""
import hashlib
import json
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import NamedTuple

import pytest
from conftest import DIALECTS, FIXTURES, SAMPLES, load_pair

from sqlalign.formatter import format_sql
from sqlalign.splitter import script_statements
from sqlalign.sqlfluffconfig import sqlfluff_config
from sqlalign.style import PRESETS, Style, preset_style

pytest.importorskip("sqlfluff")

ROOT = Path(__file__).resolve().parent.parent
DIALECT_NAMES = ("postgres", "redshift", "tsql", "snowflake", "databricks")


def _decided_by_sqlalign(code: str) -> bool:
    """(a): a layout rule, or the case of a keyword (CP01) or a literal (CP04)."""
    return code.startswith("LT") or code in ("CP01", "CP04")


# Known gaps: a statement carrying one of these constructs keeps the findings of the listed codes
# that sqlfluff makes of it (in the input and in the output alike), and ONLY those: the gap
# excuses the statement's own lines, never a file and never another code. Each class is in the PR
# of #349 with a minimal repro; delete an entry when its class is fixed.
# (pattern on the statement as written, codes, dialects or None, why)
GAPS = [
    (r"--\s*noqa", {"AL01", "ST06"}, None,
     "splitting a subquery moves a `--noqa` comment off the line it silenced"),
    (r"^\s*grant\b", {"CP02"}, None,
     "`ROLE`, `USER` and `DATABASE ROLE` in a GRANT are keywords, and sqlfluff reads names"),
    (r"\bcopy\b.*\bformat\s+csv", {"CP02"}, {"postgres"},
     "`FORMAT CSV` in a COPY is a keyword, and sqlfluff reads `csv` as a name"),
    (r"varchar\(max\)", {"CP02"}, {"postgres"}, "`MAX` in a Postgres varchar(max) reads as a name"),
    (r"\bwith\s*\(\s*nolock", {"CP01"}, {"tsql"}, "the table hint `nolock` is kept"),
    (r"\b(datepart|datediff)\s*\(", {"CP01", "CP02"}, {"tsql", "redshift"},
     "date part units are kept where a column may share the name"),
    (r"\bdate_trunc\s*\(\s*[a-z]", {"CP01"}, {"redshift"},
     "DATE_TRUNC takes a string, so a bare word is a column, and sqlfluff reads it as a date part"),
    (r"\b(begin|end)\s+try\b|\bcreate_table\b|^\s*truncate\b", {"CP02"}, {"tsql"},
     "TRY, trigger event names and TRUNCATE are cased, and read as names in sqlfluff's T-SQL"),
]


def _written_for(name: str, dialect: str) -> bool:
    """Whether the input called `name` is SQL of `dialect`: CP02 compares names, and sqlfluff
    splits a name from a keyword differently in each dialect, so SQL written for another one
    is compared on everything else. `samples` and the field strings are compared everywhere."""
    if name.startswith("golden_"):
        return DIALECTS.get(name.removeprefix("golden_"), "postgres") == dialect
    if name.startswith("kit_"):
        return name.removeprefix("kit_") == dialect
    if name.startswith("docs_"):
        return dialect == "postgres"
    return True


def _excused(statement: str, code: str, dialect: str) -> bool:
    return any(re.search(pattern, statement, re.I | re.M | re.S) and code in codes
               and (dialects is None or dialect in dialects)
               for pattern, codes, dialects, _ in GAPS)


def _inputs(own_dialect_only: bool) -> dict[str, list[tuple[str, str]]]:
    """dialect -> [(file name, text)]."""
    found: dict[str, list[tuple[str, str]]] = {d: [] for d in DIALECT_NAMES}
    named = [(f"golden_{sid}", load_pair(sid)[0], DIALECTS.get(sid, "postgres"))
             for sid in SAMPLES]
    named += [(f"docs_{p.stem}", p.read_text(), "postgres")
              for p in sorted((FIXTURES / "docs").glob("*.sql"))]
    named += [(f"kit_{p.stem}", p.read_text(), p.stem)
              for p in sorted((FIXTURES / "lint").glob("*.sql"))]
    sample = (ROOT / "samples" / "queries.sql").read_text()
    for name, text, own in named:
        for dialect in ((own,) if own_dialect_only else DIALECT_NAMES):
            found[dialect].append((name, text))
    for dialect in DIALECT_NAMES:
        found[dialect].append(("samples", sample))
    return found


class Kept(NamedTuple):
    """What sqlalign formats of a file: the author's text and sqlalign's, of the same statements."""

    written: str
    formatted: str


def _kept(text: str, dialect: str, style: Style) -> Kept:
    """The whole file when sqlalign declines nothing in it, otherwise the statements it
    formats (a declined statement is the author's text byte for byte)."""
    whole = format_sql(text, dialect, style)
    if not whole.declines and "verbatim" not in whole.outcomes:
        return Kept(text, whole.text)
    ins, outs = [], []
    for statement in script_statements(text, dialect):
        result = format_sql(statement, dialect, style)
        if not result.declines and "verbatim" not in result.outcomes and result.text.strip():
            ins.append(statement.strip("\n"))
            outs.append(result.text.rstrip("\n"))
    return Kept("\n\n".join(ins) + "\n", "\n\n".join(outs) + "\n")


def _field_files(dialect: str, style: Style) -> list[tuple[str, Kept]]:
    """The SQL strings of the field tests written for `dialect`, one to a file."""
    from test_no_rewrite import FIELD

    found = []
    for _, own, sql in FIELD:
        if own != dialect:
            continue
        result = format_sql(sql, dialect, style)
        if not result.declines and "verbatim" not in result.outcomes and result.text.strip():
            written = sql.strip("\n").rstrip(";") + ";"
            found.append((f"field_{len(found)}", Kept(written + "\n",
                                                      result.text.rstrip("\n") + "\n")))
    return found


Finding = tuple[str, int]                  # (rule code, line)


def _lint(directory: Path, names: list[str]) -> dict[str, list[Finding]]:
    run = subprocess.run(
        [sys.executable, "-m", "sqlfluff", "lint", *names, "--format", "json", "--processes", "2"],
        cwd=directory, capture_output=True, text=True)
    assert run.returncode in (0, 1), run.stdout + run.stderr
    found: dict[str, list[Finding]] = {name: [] for name in names}
    for entry in json.loads(run.stdout or "[]"):
        for violation in entry["violations"]:
            found[Path(entry["filepath"]).name].append(
                (violation["code"], violation["start_line_no"]))
    return found


def _segments(text: str) -> list[tuple[int, int, str]]:
    """`(first line, last line, text)` of each `;`-ended piece of `text`: the innermost
    statements, so a T-SQL `IF ... BEGIN ... END` block is cut at the statements inside it."""
    found, start = [], 0
    for end in [m.end() for m in re.finditer(";", text)] + [len(text)]:
        piece = text[start:end]
        if piece.strip():
            first = text.count("\n", 0, start + len(piece) - len(piece.lstrip())) + 1
            found.append((first, first + piece.strip().count("\n"), piece))
        start = end
    return found


def _kept_findings(findings: list[Finding], text: str, dialect: str) -> Counter:
    """The findings by code, less those on lines whose innermost statements all carry a gap
    that excuses the code. A gap excuses the statement that holds it and nothing around it."""
    segments = _segments(text)
    counts: Counter = Counter()
    for code, line in findings:
        over = [piece for first, last, piece in segments if first <= line <= last]
        if not over or not all(_excused(piece, code, dialect) for piece in over):
            counts[code] += 1
    return counts


_INPUT_FINDINGS: dict[tuple[str, str], list[Finding]] = {}


def _input_findings(tmp: Path, dialect: str, texts: list[str]) -> list[list[Finding]]:
    """The findings of the input texts under the dialect's generated config (house style: the
    rules compared here do not depend on the style), each text linted once per session."""
    keys = [(dialect, hashlib.sha1(t.encode()).hexdigest()) for t in texts]
    todo = {k: t for k, t in zip(keys, texts, strict=True) if k not in _INPUT_FINDINGS}
    if todo:
        box = tmp / f"inputs_{dialect}"
        box.mkdir(exist_ok=True)
        (box / ".sqlfluff").write_text(sqlfluff_config(Style(), dialect))
        names = {}
        for key, text in todo.items():
            names[key] = f"{key[1]}.sql"
            (box / names[key]).write_text(text)
        found = _lint(box, list(names.values()))
        for key, name in names.items():
            _INPUT_FINDINGS[key] = found[name]
    return [_INPUT_FINDINGS[k] for k in keys]


def _problems(tmp_path: Path, style: Style, dialect: str,
              files: list[tuple[str, Kept]]) -> list[str]:
    box = tmp_path / f"out_{dialect}"
    box.mkdir(exist_ok=True)
    (box / ".sqlfluff").write_text(sqlfluff_config(style, dialect))
    for name, kept in files:
        (box / f"{name}.sql").write_text(kept.formatted)
    found = _lint(box, [f"{name}.sql" for name, _ in files])
    before = _input_findings(tmp_path, dialect, [kept.written for _, kept in files])
    problems = []
    for (name, kept), was in zip(files, before, strict=True):
        now = _kept_findings(found[f"{name}.sql"], kept.formatted, dialect)
        had = _kept_findings(was, kept.written, dialect)
        for code, n in sorted(now.items()):
            if _decided_by_sqlalign(code):
                problems.append(f"{dialect} {name}: {n} x {code} (must be none)")
            elif (code in ("PRS", "LXR") and had[code]) or (
                    code == "CP02" and not _written_for(name, dialect)):
                continue
            elif n > had[code]:
                problems.append(f"{dialect} {name}: {code} {had[code]} in the input, "
                                f"{n} in the output")
    return problems


def _check(tmp_path: Path, style: Style, per_dialect: dict) -> None:
    problems: list[str] = []
    for dialect, files in per_dialect.items():
        if files:
            problems += _problems(tmp_path, style, dialect, files)
    assert not problems, "\n".join(problems[:40])


STYLES = {"house-upper": preset_style("house", keyword_case="upper"),
          "house-lower": preset_style("house", keyword_case="lower"),
          "dbt-lower": preset_style("dbt", keyword_case="lower"),
          "dbt-upper": preset_style("dbt", keyword_case="upper")}
for _preset in PRESETS:                      # every preset as it ships
    if _preset not in ("house", "dbt"):
        STYLES[_preset] = preset_style(_preset)
for _preset in ("house", "dbt"):
    STYLES[f"{_preset}-tabs"] = preset_style(_preset, indent_style="tabs")
    STYLES[f"{_preset}-width4"] = preset_style(_preset, indent_width=4)
    STYLES[f"{_preset}-tabs-width4-lower-names"] = preset_style(
        _preset, indent_style="tabs", indent_width=4, function_case="lower", type_case="lower")
STYLES["house-upper-names"] = preset_style(
    "house", keyword_case="upper", function_case="upper", type_case="upper")
STYLES["dbt-lower-names"] = preset_style(
    "dbt", keyword_case="lower", function_case="lower", type_case="lower")
STYLES["house-preserved-names"] = preset_style(
    "house", function_case="preserve", type_case="preserve")
STYLES["dbt-upper-fn-lower-type-upper"] = preset_style(
    "dbt", keyword_case="upper", function_case="lower", type_case="upper")
SLOW_STYLES = ["house-upper", "dbt-lower", "house-tabs-width4-lower-names",
               "dbt-upper-fn-lower-type-upper"]


@pytest.mark.parametrize("name", list(STYLES))
def test_the_output_lints_clean_under_the_generated_config(tmp_path, name):
    style = STYLES[name]
    per_dialect = {}
    for dialect, files in _inputs(own_dialect_only=True).items():
        per_dialect[dialect] = [(file, _kept(text, dialect, style)) for file, text in files]
    _check(tmp_path, style, per_dialect)


@pytest.mark.slow
@pytest.mark.parametrize("name", SLOW_STYLES)
def test_every_golden_in_every_dialect_and_every_field_input_lint_clean(tmp_path, name):
    style = STYLES[name]
    per_dialect = {}
    for dialect, files in _inputs(own_dialect_only=False).items():
        per_dialect[dialect] = ([(file, _kept(text, dialect, style)) for file, text in files]
                                + _field_files(dialect, style))
    _check(tmp_path, style, per_dialect)


def test_the_test_can_fail(tmp_path):
    """Controls: a keyword in the wrong case is a finding of kind (a), and a finding the output
    has more of than the input is one of kind (b)."""
    assert _decided_by_sqlalign("CP01") and _decided_by_sqlalign("LT02")
    assert not _decided_by_sqlalign("AL01") and not _decided_by_sqlalign("CP02")
    (tmp_path / ".sqlfluff").write_text(sqlfluff_config(Style(), "postgres"))
    (tmp_path / "a.sql").write_text("SELECT a FROM t WHERE b IS null;\n")
    (tmp_path / "b.sql").write_text("SELECT a FROM t x JOIN u y ON x.i = y.i;\n")
    found = _lint(tmp_path, ["a.sql", "b.sql"])
    assert {code for code, _ in found["a.sql"]} & {"CP01", "CP04"}
    assert "AL01" in {code for code, _ in found["b.sql"]}


def _file(*pairs: tuple[str, str]) -> Kept:
    return Kept("\n".join(w for w, _ in pairs) + "\n", "\n".join(f for _, f in pairs) + "\n")


TRUNCATE = ("truncate table x;", "TRUNCATE TABLE x;")
HIVE = ("create table t (a int) using hive;", "CREATE TABLE t (a INT) USING HIVE;")


def test_a_gap_excuses_only_its_own_statement(tmp_path):
    """The first round's bug: a `truncate` anywhere in the file excused a respelled `HIVE`."""
    problems = _problems(tmp_path, Style(), "databricks", [("hive", _file(TRUNCATE, HIVE))])
    assert any("CP02" in p for p in problems), problems
    assert not any("CP02" in p for p in _problems(
        tmp_path, Style(), "databricks", [("alone", _file(TRUNCATE))]))


def test_a_gap_needs_its_dialect_and_its_code():
    assert _excused("select 1 --noqa", "AL01", "postgres")
    assert not _excused("select 1 --noqa", "CP02", "postgres")
    assert not _excused("create table t (a varchar(max))", "CP02", "redshift")
    assert _excused("create table t (a varchar(max))", "CP02", "postgres")
    assert _excused("x;\nselect a from t with (nolock)", "CP01", "tsql")


def test_a_gap_does_not_reach_across_a_t_sql_block(tmp_path):
    """A `grant` inside an `IF ... BEGIN ... END` block excused the whole block's CP01 and CP02."""
    block = "if 1 = 1\nbegin\n  update t set f3 = 1 from t with (index(1)) where a = 1;\nend"
    granted = block.replace("\nend", "\n  grant select on t to r;\nend")
    for text in (block, granted):
        kept = _kept(text, "tsql", Style())
        problems = _problems(tmp_path, Style(), "tsql", [("block", kept)])
        assert any("CP01" in p for p in problems), (text, kept.formatted, problems)
