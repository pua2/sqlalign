"""Format-off regions and the file marker.

`-- sqlalign: off` ... `-- sqlalign: on` (and sqlfmt's `-- fmt: off` / `-- fmt: on`)
fence a region that comes back byte-identical. `-- sqlalign: skip-file` in the
comment block at the top of a file leaves the whole file as written.

A marker is a comment that is alone on its line. Each tool's markers are a family:
`sqlalign`, `fmt`, and the three of `other_off_markers`. A region runs from the start
of its `off` line to the end of the `on` line of the same family, or to the end of the
file when there is none; a second `off` of an open family, or an `on` of a family that
is not open, changes nothing. What is kept is the union of the regions. A marker is
found wherever the dialect's own scanner finds a comment, which includes a `$$` body of
SQL, but never inside a string. A Snowflake `$$` body is a string to the scanner, so it
is searched only where it is laid out (`sqlalign.scripting`).

A region that starts or ends inside a statement keeps that whole statement as
written: half a statement does not parse, and a formatter may not move a word.
`cut` is where that is decided.
"""

from __future__ import annotations

import re
from itertools import pairwise
from typing import NamedTuple

from sqlalign import plpgsql, scripting
from sqlalign.scan import DOLLAR_TAG, ScanRules, leading_trivia, regions, scan_rules
from sqlalign.splitter import script_statements, split_statements

# `--` or `//` (Snowflake), then the marker, then nothing else on the line. Each of the
# three patterns captures the family and then the word that opens or closes it.
_MARKER = re.compile(r"(?:--|//)[ \t]*(sqlalign|fmt):[ \t]*(off|on)[ \t\r]*", re.IGNORECASE)
# The markers of other formatters, read only under `other_off_markers`. Each is a comment alone
# on its line, as the `sqlalign` one is. Redgate SQL Prompt: `-- SQL Prompt formatting off`
# (https://www.red-gate.com/hub/product-learning/sql-prompt/how-to-apply-non-standard-sql-formatting-using-sql-prompt/);
# sql-formatter: `/* sql-formatter-disable */` (https://github.com/sql-formatter-org/sql-formatter);
# prettier-plugin-sql-cst: `/* sql-parser-cst-disable */`
# (https://github.com/nene/prettier-plugin-sql-cst).
_OTHER_LINE = re.compile(r"--[ \t]*SQL[ \t]+(Prompt)[ \t]+formatting[ \t]+(off|on)[ \t\r]*",
                         re.IGNORECASE)
_OTHER_BLOCK = re.compile(
    r"/\*[ \t]*(sql-formatter|sql-parser-cst)-(disable|enable)[ \t]*\*/[ \t\r]*",
    re.IGNORECASE)
_OTHER_KIND = {"disable": "off", "enable": "on"}
# A routine whose `$$` body is SQL sqlalign formats: the header names the language.
_ROUTINE = re.compile(r"(?:CREATE\s+(?:OR\s+REPLACE\s+)?(?:FUNCTION|PROCEDURE)|DO)\b",
                      re.IGNORECASE)
_LANGUAGE = re.compile(r"\bLANGUAGE\s+'?(\w+)'?", re.IGNORECASE)
_SKIP_FILE = re.compile(r"(?:--|//)[ \t]*sqlalign:[ \t]*skip-file[ \t\r]*", re.IGNORECASE)
# In every marker that opens a region: a text without it has none to read.
_MAY_OPEN = re.compile(r"off|disable", re.IGNORECASE)


def file_skipped(text: str, dialect: str) -> bool:
    """Whether `-- sqlalign: skip-file` sits in the comment block before the
    file's first token."""
    _, comments = leading_trivia(text.removeprefix("\ufeff"), scan_rules(dialect).slash_comment)
    return any(_SKIP_FILE.fullmatch(c) for c in comments)


def off_spans(text: str, dialect: str, others: bool = False,
              script_bodies: bool = False) -> list[tuple[int, int]]:
    """The `(start, end)` of every off region in `text`, in order. With `others`, the
    markers of other formatters fence a region too (`Style.other_off_markers`). With
    `script_bodies`, the Snowflake script bodies are laid out, so their markers count."""
    rules = scan_rules(dialect)
    marks: list[tuple[int, int, str, str]] = []
    openers = _body_openers(text, dialect, script_bodies)
    _find(text, 0, len(text), regions(text, rules), rules, openers, marks, others)
    spans: list[tuple[int, int]] = []
    opened: dict[str, int] = {}     # family -> where its open region starts
    for line_start, line_end, family, kind in marks:
        if kind == "off":
            opened.setdefault(family, line_start)
        elif family in opened:
            spans.append((opened.pop(family), line_end))
    spans.extend((start, len(text)) for start in opened.values())
    return _merged(spans)


def _merged(spans: list[tuple[int, int]]) -> list[tuple[int, int]]:
    """`spans` in order, those that overlap made one. Two that only touch stay two."""
    out: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if out and start < out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        else:
            out.append((start, end))
    return out


def region_changed(source: str, output: str, dialect: str, others: bool,
                   script_bodies: bool) -> bool:
    """Whether an off region of `source` is not byte for byte in `output`, the line end
    that closes it apart. Each side is read for itself: nothing of the cut is trusted."""
    if not _MAY_OPEN.search(source):
        return False

    def fenced(text: str) -> list[str]:
        return [text[a:b].rstrip("\r\n")
                for a, b in off_spans(text, dialect, others, script_bodies)]

    before = fenced(source)
    return bool(before) and fenced(output) != before


def _body_openers(text: str, dialect: str, script_bodies: bool) -> frozenset[int]:
    """Where the `$$` body of every routine whose body is SQL opens. Any other
    dollar quote is a string (or a Python or JavaScript body): a marker inside it
    is text, not a marker. The same bodies sqlalign lays out as SQL."""
    slash = scan_rules(dialect).slash_comment
    found: set[int] = set()
    pos = 0
    for piece in split_statements(text, dialect):
        start, pos = pos, pos + len(piece)
        code = leading_trivia(piece, slash)[0]
        if script_bodies and dialect == "snowflake":
            # A `$$` body is a string here, unless it is one of the bodies laid out.
            if (shape := scripting.split(piece[code:].rstrip(), dialect)) is not None:
                found.add(start + code + len(shape.header) - len("$$"))
            continue
        routine = _ROUTINE.match(piece, code)
        if routine is None:
            continue
        parts = plpgsql.split_body(piece, dialect)
        if parts is None:
            continue
        header, _, tail = parts
        language = _LANGUAGE.search(header) or _LANGUAGE.search(tail)
        # `DO` names no language when it is plpgsql.
        name = (language.group(1).lower() if language
                else "plpgsql" if routine.group().upper() == "DO" else "")
        if name in ("plpgsql", "sql"):
            found.add(start + len(header) - len(DOLLAR_TAG.match(tail).group(0)))
    return frozenset(found)


def _find(text: str, lo: int, hi: int, opaque: dict[int, int], rules: ScanRules,
          openers: frozenset[int], marks: list[tuple[int, int, str, str]],
          others: bool = False) -> None:
    """Append every marker line in `text[lo:hi]` to `marks` as `(line start, line
    end, family, kind)`. A dollar-quoted body is searched only when it is SQL (`openers`),
    with its own strings and comments told apart."""
    i = lo
    while i < hi:
        end = opaque.get(i)
        if end is None:
            i += 1
            continue
        if text.startswith("--", i) or (rules.slash_comment and text.startswith("//", i)):
            line_start = text.rfind("\n", 0, i) + 1
            found = _MARKER.fullmatch(text, i, end)
            if others and not found:
                found = _OTHER_LINE.fullmatch(text, i, end)
            if found and not text[line_start:i].strip():
                family, word = found.group(1).lower(), found.group(2).lower()
                marks.append((line_start, min(end + 1, len(text)), family, word))
        elif others and text.startswith("/*", i):
            eol = text.find("\n", i)
            eol = len(text) if eol < 0 else eol
            found = _OTHER_BLOCK.fullmatch(text, i, eol)
            if found and not text[text.rfind("\n", 0, i) + 1:i].strip():
                family, word = found.group(1).lower(), found.group(2).lower()
                marks.append((text.rfind("\n", 0, i) + 1, min(eol + 1, len(text)),
                              family, _OTHER_KIND[word]))
        elif i in openers and (tag := DOLLAR_TAG.match(text, i)):
            width = len(tag.group(0))
            closed = end - i >= 2 * width and text.endswith(tag.group(0), i, end)
            inner = end - width if closed else end
            _find(text, i + width, inner, opaque, rules, frozenset(), marks, others)
        i = end


class Piece(NamedTuple):
    """One cut of the script. `text` is its bytes; `kind` is `format` (goes through
    the formatter), `keep` (a statement left as written, counted as one), `region`
    (comments and blank lines inside a region, as written) or `trivia` (comments
    and blank lines outside one, as written)."""
    text: str
    kind: str


def cut(stmts: list[str], spans: list[tuple[int, int]], slash: bool) -> list[Piece]:
    """`stmts` (consecutive, covering the script) with the off regions applied.

    A region that touches a statement's code keeps the whole statement. One that
    lies in the comments ahead of its code splits that statement at the region's
    edges: the region and the comments outside it stay as written and the code
    is formatted as usual.
    """
    out: list[Piece] = []
    pos = 0
    for stmt in stmts:
        end = pos + len(stmt)
        hits = [(a, b) for a, b in spans if a < end and b > pos]
        code = pos + leading_trivia(stmt, slash)[0]
        if not hits:
            out.append(Piece(stmt, "format"))
        elif any(b > code for _, b in hits) and code < end:
            # The line breaks ahead of it stay trivia, so the blank-line rule
            # between statements has nothing of the region's edge to adjust.
            lead = len(stmt) - len(stmt.lstrip("\n"))
            if lead:
                out.append(Piece(stmt[:lead], "trivia"))
            out.append(Piece(stmt[lead:], "keep"))
        else:
            edges = sorted({pos, end, *(x for a, b in hits for x in (a, b) if pos < x < end)})
            for lo, hi in pairwise(edges):
                inside = any(a <= lo and hi <= b for a, b in hits)
                kind = ("region" if inside
                        else "format" if hi == end and code < end else "trivia")
                out.append(Piece(stmt[lo - pos:hi - pos], kind))
        pos = end
    return out


def kept_lines(text: str, dialect: str, others: bool = False,
               scripting: bool = False) -> frozenset[int]:
    """The 1-based lines of `text` that sit in an off region or in a statement a
    region touches: the lines a linter must not report on. `scripting` is
    `Style.format_script_bodies`, which decides where a Databricks block ends."""
    stmts = script_statements(text, dialect, scripting)
    spans = off_spans(text, dialect, others, scripting)
    pieces = cut(stmts, spans, scan_rules(dialect).slash_comment)
    lines: set[int] = set()
    pos = 0
    for piece, kind in pieces:
        if kind in ("keep", "region"):
            body = piece.strip("\n")
            first = pos + piece.index(body) if body else pos
            lines.update(range(text.count("\n", 0, first) + 1,
                               text.count("\n", 0, first + len(body)) + 2))
        pos += len(piece)
    return frozenset(lines)
