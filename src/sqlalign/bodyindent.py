"""Indenting a statement that sits inside a procedure body.

A body statement is laid out at column 0 by the engine and then moved under the
structure it belongs to. Moving it must never touch a line that belongs to a
literal: a string, a quoted name or a block comment can span lines, and a space
added inside one changes what it says. Both procedure grammars (T-SQL's and
plpgsql's) place statements this way, so they share it; only what opens a literal
differs, and that comes from the dialect's scan rules.
"""
from sqlalign.splitter import regions, scan_rules


def inside_lines(text: str, dialect: str) -> set[int]:
    """Indexes of the lines of `text` that start inside a string, quoted name or
    block comment: those lines belong to the literal and are never re-indented."""
    rules = scan_rules(dialect)
    inside: set[int] = set()
    opaque = regions(text, rules)
    i, n = 0, len(text)
    while i < n:
        end = opaque.get(i)
        if end is None:
            i += 1
            continue
        for k in range(i, end):
            if text[k] == "\n":
                inside.add(text.count("\n", 0, k) + 1)
        i = end
    return inside


def indented(text: str, width: int, dialect: str, mode: str = "first",
             column: int = 0) -> list[str]:
    """`text` as lines, `width` columns in.

    `whole`: a statement the engine laid out, indented all through. `dedent`:
    a statement that came back in the author's own layout (cased, or unchanged),
    whose later lines carry the indentation it was written at: `column`, where
    its first line began, is taken off them before the indent is put on, so a
    second run finds what the first left. `first`: one left as written, only its
    first line moves. A line inside a string or comment is never touched.
    """
    pad = " " * width
    lines = text.split("\n")
    protected = inside_lines(text, dialect) if mode != "first" and len(lines) > 1 else set()
    out = []
    for k, line in enumerate(lines):
        if k == 0:
            out.append(pad + line if line.strip() else line)
        elif mode == "first" or not line.strip() or k in protected:
            out.append(line)
        elif mode == "dedent":
            kept = line[min(column, len(line) - len(line.lstrip())):]
            out.append(pad + kept)
        else:
            out.append(pad + line)
    return out
