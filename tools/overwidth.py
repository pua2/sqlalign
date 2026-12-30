"""Count the output lines that sqlalign made longer than the width.

    uv run python tools/overwidth.py [--width N] [--list]

Formats every input of the golden suite (`tests/fixtures/input`), the two field-test
files and `samples/queries.sql`, and counts the output lines past the width whose
content was not already a line of the input. A statement that was one long line
in the input and stays one is not a defect of the layout, so it is not counted:
the class test in `tests/test_line_length.py` holds the same rule.

The field-test inputs are written inside the test files, so they are recorded by
running those files under pytest with `format_sql` wrapped.
"""
from __future__ import annotations

import argparse
import contextlib
import io
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from conftest import DIALECTS  # noqa: E402

from sqlalign import cli, formatter  # noqa: E402

FIELD_TESTS = ("test_field_trial_pg_redshift.py", "test_field_audit_tsql.py")


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip().lower()


def code_of(line: str) -> str:
    """`line` without a trailing `--` comment: a comment cannot be wrapped, so it
    is not held to the width."""
    return re.sub(r"\s--.*$", "", line)


def made_over(source: str, output: str, width: int) -> list[str]:
    """Lines of `output` past `width` whose code is not text of one line of
    `source` (blanks squashed, case ignored, a leading comma or boolean word
    dropped): content the formatter left unbroken was already that long, on one
    line of the input."""
    written = [squash(ln) for ln in source.splitlines()]
    return [ln for ln in output.splitlines()
            if len(code_of(ln)) > width and not _in_source(ln, written)]


def _in_source(line: str, written: list[str]) -> bool:
    """Whether the line's code is text of ONE input line: a row built by joining
    input lines is the formatter's doing, however it reads."""
    text = re.sub(r"^(,|and\b|or\b)\s*", "", squash(code_of(line)))
    return any(text in one for one in written)


class _Recorder:
    """A pytest plugin: wraps `format_sql` so every statement text the tests format is kept."""

    def __init__(self) -> None:
        self.seen: dict[tuple[str, str], None] = {}

    def pytest_configure(self, config) -> None:
        real = formatter.format_sql

        def recording(text, dialect="postgres", *args, **kwargs):
            self.seen[(dialect, text)] = None
            return real(text, dialect, *args, **kwargs)

        formatter.format_sql = recording
        cli.format_sql = recording


def _field_inputs() -> list[tuple[str, str, str]]:
    import pytest

    recorder = _Recorder()
    real = formatter.format_sql
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            pytest.main(["-q", "-p", "no:cacheprovider", "--runxfail", "--no-header", "--tb=no",
                     *(str(ROOT / "tests" / name) for name in FIELD_TESTS)],
                        plugins=[recorder])
    finally:
        formatter.format_sql = real
        cli.format_sql = real
    return [(f"field:{i}", d, t) for i, (d, t) in enumerate(recorder.seen)]


def inputs() -> list[tuple[str, str, str]]:
    found = []
    for path in sorted((ROOT / "tests" / "fixtures" / "input").glob("*.sql")):
        found.append((f"golden:{path.stem}", DIALECTS.get(path.stem, "postgres"), path.read_text()))
    queries = (ROOT / "samples" / "queries.sql").read_text()
    found.append(("samples/queries.sql", "postgres", queries))
    return found + _field_inputs()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--width", type=int, default=100)
    parser.add_argument("--list", action="store_true", help="print every counted line")
    args = parser.parse_args()
    total = made = 0
    for name, dialect, text in inputs():
        out = formatter.format_sql(text, dialect).text
        total += sum(len(code_of(ln)) > args.width for ln in out.splitlines())
        bad = made_over(text, out, args.width)
        made += len(bad)
        if args.list:
            for ln in bad:
                print(f"{name}\t{len(ln)}\t{ln.strip()[:90]}")
    print(f"over {args.width}: {total} output lines, {made} not already that long in the input")
    return 1 if made else 0


if __name__ == "__main__":
    raise SystemExit(main())
