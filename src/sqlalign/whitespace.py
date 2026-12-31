"""Whitespace hygiene on a formatted file: trailing whitespace, runs of blank lines, the end.

The layout writes no whitespace at the end of a row it prints, but a file carries more than
the rows the layout prints: the text after a statement's `;`, the lines between statements,
the end of a comment, the end of the file, and every statement the tool left as written. This
pass is the one place those are settled, on the joined file, once, so what it does is the same
whichever way a statement was handled.

It changes whitespace and nothing else, and only whitespace that is not data:

* a string, a quoted name, a block comment and a `$$` body are never entered (`_locked`):
  whitespace in one is the value or the text of it;
* a statement left as written (declined, `-- sqlalign: skip`, `format_dollar_bodies` off, a
  case-only change) keeps every row of itself, from its first word to its last. The whitespace
  before it and after its `;` is the file's, and is settled like any other;
* an `-- sqlalign: off` region, and text outside `--lines`, are not touched at all.

Three settings drive it: `strip_trailing_whitespace`, `max_blank_lines` and
`final_newline`. With all three at their "leave it" values it returns the text it was given.
"""
from __future__ import annotations

from collections.abc import Sequence

from sqlalign.scan import outermost, regions, scan_rules
from sqlalign.style import Style


def _is_comment(text: str, start: int, rules) -> bool:
    return text.startswith(("--", "/*"), start) or (
        rules.slash_comment and text.startswith("//", start))


def code_span(piece: str, dialect: str,
              tags: frozenset[str] = frozenset()) -> tuple[int, int] | None:
    """`(first, past last)` of the code in `piece`: from its first character that is not
    whitespace or a comment to just after its last. None when it holds no code. A
    template tag masked as a comment (`tags`) is code."""
    rules = scan_rules(dialect)
    opaque = regions(piece, rules)
    comments = sorted((a, b) for a, b in opaque.items()
                      if _is_comment(piece, a, rules) and piece[a:b].rstrip() not in tags)
    n = len(piece)
    first = 0
    while first < n:
        if piece[first].isspace():
            first += 1
        elif first in dict(comments):
            first = dict(comments)[first]
        else:
            break
    if first >= n:
        return None
    ends = {b: a for a, b in comments}
    last = len(piece.rstrip())
    while last > first:
        if last in ends and ends[last] >= first:
            last = len(piece[:ends[last]].rstrip())
        else:
            break
    return first, last


def _locked(text: str, dialect: str, locks: Sequence[tuple[int, int, str]],
            tags: frozenset[str] = frozenset()):
    """Which characters of `text` must not change, as a bytearray with a 1 for each, and
    where the comments and template tags end: `(locked, line comment ends, block comment ends,
    tag ends)`."""
    rules = scan_rules(dialect)
    locked = bytearray(len(text) + 1)
    line_ends: set[int] = set()
    block_ends: set[int] = set()
    tag_ends: set[int] = set()
    for i, end in outermost(text, rules):
        # A template tag masked as a comment is code that ends its row: whitespace after its
        # closing delimiter goes when a line break follows, whitespace inside it stays.
        tag = text[i:end].rstrip() in tags
        if text.startswith("--", i) or (rules.slash_comment and text.startswith("//", i)):
            (tag_ends if tag else line_ends).add(end)
        else:
            if text.startswith("/*", i):
                (tag_ends if tag else block_ends).add(end)
            locked[i:end] = b"\x01" * (end - i)
    for start, end, kind in locks:
        piece = text[start:end]
        if isinstance(kind, tuple):
            # The rows of the statements a routine's body left as written: found in order.
            cursor = 0
            for first, last, left in kind[1]:
                a = piece.find(first, cursor)
                b = piece.find(last, a) if a >= 0 else -1
                if b < 0:
                    continue
                cursor = b + len(last)
                if left:
                    locked[start + a:start + cursor] = b"\x01" * (cursor - a)
            if dialect == "tsql":
                from sqlalign.tsqlbody import kept_spans  # lazy: breaks import cycle

                for a, b in kept_spans(piece):
                    locked[start + a:start + b] = b"\x01" * (b - a)
            continue
        if kind == "all":
            span = (0, len(piece))
        elif kind == "skip":
            # A skipped statement is byte-identical to the end of its last row; the blank
            # lines after it are the file's, not the statement's.
            span = (len(piece) - len(piece.lstrip("\n")), len(piece.rstrip("\n")))
        else:
            span = code_span(piece, dialect, tags)
        if span is not None and span[0] < span[1]:
            locked[start + span[0]:start + span[1]] = b"\x01" * (span[1] - span[0])
    return locked, line_ends, block_ends, tag_ends


def _open_at_end(text: str, dialect: str) -> bool:
    """Whether `text` ends inside a string, quoted name or comment left open."""
    n = len(text)
    return any(end > n for _, end in outermost(text + "\n", scan_rules(dialect)))


def tidy(text: str, dialect: str, style: Style,
         locks: Sequence[tuple[int, int, str]] = (), tags: frozenset[str] = frozenset()) -> str:
    """`text` with the whitespace settled the way `style` asks. `locks` are `(start, end,
    kind)` spans of pieces the tool left as written: `code` keeps the piece's code (its first
    word to its last) whole, `all` keeps the piece whole. `tags` are the placeholders the
    file's template expressions were masked with: one that stands as a comment is a template
    tag, which is code, not a comment."""
    strip = style.strip_trailing_whitespace
    cap = style.max_blank_lines
    ensure = style.final_newline == "ensure"
    if not (strip or ensure or cap is not None) or not text:
        return text
    locked, line_ends, block_ends, tag_ends = _locked(text, dialect, locks, tags)
    lines = text.split("\n")
    # Each line as `[start, end of text, has a break after it]`.
    spans: list[tuple[int, int, bool]] = []
    pos = 0
    for k, line in enumerate(lines):
        spans.append((pos, pos + len(line), k < len(lines) - 1))
        pos += len(line) + 1

    def free(a: int, b: int) -> bool:
        return locked.find(1, a, b) == -1

    out: list[str | None] = []
    blank: list[bool] = []
    for line, (start, end, broken) in zip(lines, spans, strict=True):
        body = line
        cut = end
        while cut > start and text[cut - 1] in " \t":
            cut -= 1
        whole = free(start, end + 1 if broken else end)
        if strip and cut < end and free(cut, end + 1 if broken else end) and (
                cut == start or text[cut - 1] == ";" or end in line_ends or cut in block_ends
                or ((end in tag_ends or cut in tag_ends) and broken)):
            body = text[start:cut]
        out.append(body)
        blank.append(whole and not body.strip(" \t"))

    if cap is not None:
        last_content = max((k for k, empty in enumerate(blank) if not empty), default=-1)
        seen, run = False, 0
        for k in range(last_content):
            if not blank[k]:
                seen, run = True, 0
            elif not seen:
                out[k] = None                       # blank lines the file begins with
            else:
                run += 1
                if run > cap:
                    out[k] = None
    result = "\n".join(line for line in out if line is not None)
    if ensure and not _open_at_end(text, dialect):
        # One line break ends the file, whatever blank lines were there: the last row keeps
        # its own whitespace (the strip setting's to take), and a final piece left as
        # written (an off region, text outside `--lines`) keeps its end.
        last = max((k for k, line in enumerate(lines) if line.strip(" \t")), default=-1)
        if last >= 0 and free(spans[last][1], len(text)):
            rows = result.split("\n")
            while rows and not rows[-1].strip(" \t"):
                rows.pop()
            result = "\n".join(rows) + "\n"
    return result
