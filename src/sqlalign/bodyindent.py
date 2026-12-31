"""Indenting a statement that sits inside a procedure body.

A body statement is laid out at column 0 by the engine and then moved under the
structure it belongs to. Moving it must never touch a line that belongs to a
literal: a string, a quoted name or a block comment can span lines, and a space
added inside one changes what it says. Both procedure grammars (T-SQL's and
plpgsql's) place statements this way, so they share it; only what opens a literal
differs, and that comes from the dialect's scan rules.
"""
from sqlalign.scan import outermost, scan_rules


def inside_lines(text: str, dialect: str) -> set[int]:
    """Indexes of the lines of `text` that start inside a string, quoted name or
    block comment: those lines belong to the literal and are never re-indented."""
    rules = scan_rules(dialect)
    inside: set[int] = set()
    for start, end in outermost(text, rules):
        for k in range(start, end):
            if text[k] == "\n":
                inside.add(text.count("\n", 0, k) + 1)
    return inside


def detabbed(line: str, tab: int) -> str:
    """`line` with each tab in its leading whitespace as `tab` spaces."""
    body = line.lstrip(" \t")
    return line[:len(line) - len(body)].replace("\t", " " * tab) + body


def whitespace(columns: int, unit: int | None = None) -> str:
    """The whitespace that puts a line `columns` in: spaces, or with `unit` (the
    columns a tab is worth) a tab for each whole `unit` and spaces for the rest."""
    if unit is None:
        return " " * columns
    return "\t" * (columns // unit) + " " * (columns % unit)


def under(pad: str, line: str, unit: int | None) -> str:
    """`line` with `pad` put in front of its leading whitespace. Under tabs a line's
    whitespace is tabs and then spaces, never a space ahead of a tab, so the tabs
    the line leads with go in front of the spaces `pad` ends in; the columns are the
    same, since a tab is a step wherever it stands."""
    tabs = len(line) - len(line.lstrip("\t"))
    if not unit or not tabs or not pad.endswith(" "):
        return pad + line
    steps = pad.rstrip(" ")
    return steps + line[:tabs] + pad[len(steps):] + line[tabs:]


def dedented(text: str, column: int, dialect: str) -> str:
    """`text`, which began at `column` on its line, with up to `column` leading
    characters taken off each later line (never one inside a string, quoted name
    or block comment), so it reads as if it began at the margin."""
    if column == 0 or "\n" not in text:
        return text
    inside = inside_lines(text, dialect)
    lines = text.split("\n")
    for k in range(1, len(lines)):
        if lines[k].strip() and k not in inside:
            lines[k] = lines[k][min(column, len(lines[k]) - len(lines[k].lstrip())):]
    return "\n".join(lines)


def indented(text: str, width: int, dialect: str, mode: str = "first",
             column: int = 0, tab: int | None = 2, unit: int | None = None) -> list[str]:
    """`text` as lines, `width` columns in.

    `whole`: a statement the engine laid out, indented all through. `dedent`:
    a statement that came back in the author's own layout (cased, or unchanged),
    whose later lines carry the indentation it was written at: `column`, where
    its first line began, is taken off them before the indent is put on, so a
    second run finds what the first left. `first`: one left as written, only its
    first line moves. A line inside a string or comment is never touched, and a
    tab in the leading whitespace of any other line is `tab` spaces: a body is
    indented with spaces throughout, whatever it was written with (`tab` None leaves it).
    With `unit`
    (`Style.indent_style = "tabs"`, the columns a tab is worth) the indent put on is
    tabs of that width, and the tabs a line already leads with stay: they are the
    first run's own indentation, and a second run must find what the first left.
    """
    pad = whitespace(width, unit)
    lines = text.split("\n")
    protected = (inside_lines(text, dialect)
                 if (mode != "first" or "\t" in text) and len(lines) > 1 else set())
    settle = (lambda line: line) if unit or tab is None else (lambda line: detabbed(line, tab))
    out = []
    for k, line in enumerate(lines):
        if k == 0:
            out.append(under(pad, line, unit) if line.strip() else line)
        elif not line.strip() or k in protected:
            out.append(line)
        elif mode == "first":
            out.append(settle(line))
        elif mode == "dedent":
            kept = line[min(column, len(line) - len(line.lstrip())):]
            out.append(under(pad, settle(kept), unit))
        else:
            out.append(under(pad, line, unit))
    return out
