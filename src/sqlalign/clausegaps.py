"""`blank_lines_between_clauses`: blank rows between the clauses of a statement.

An IR pass over the finished layout, before it is rendered: a row that opens a clause of the
statement itself (`FROM`, `WHERE`, `GROUP BY`, `SET`, `VALUES`, ...) carries `Line.blank`
blank rows above it, and above any comment that stands on its own line over it. Only the
statement's own clauses count: a row inside parentheses (a window's `ORDER BY`, a subquery,
a CTE body) or indented under the statement (a `MERGE` branch's `SET` and `VALUES`) is part
of something else, and gets none. The first row of a statement never has any, a `JOIN`
belongs to its `FROM`, and a set operator (`UNION`) already stands between blank rows in the
house layout, so it has none added.

A clause is found by its first word, whatever its case and however the river aligned it.
"""
from __future__ import annotations

import re

from sqlalign.ir import Line

_CLAUSE = re.compile(
    r"(?:FROM|WHERE|GROUP\s+BY|HAVING|WINDOW|QUALIFY|ORDER\s+BY|LIMIT|OFFSET|FETCH|"
    r"VALUES|SET|RETURNING)\b", re.IGNORECASE)
# What hides a bracket from the count: a string, a quoted name, a comment.
_OPAQUE = re.compile(r"'(?:[^']|'')*'|\"[^\"]*\"|`[^`]*`|\[[^\]]*\]|/\*.*?\*/|--[^\n]*|//[^\n]*",
                     re.DOTALL)


def _depth(line: Line) -> int:
    """How many more brackets `line` opens than it closes."""
    text = _OPAQUE.sub("", " ".join(seg.text for seg in line.segs))
    return text.count("(") - text.count(")")


def apply_clause_gaps(lines: list[Line], count: int) -> list[Line]:
    """Put `count` blank rows above each clause row of the statement `lines` is. Mutates
    and returns them."""
    if not count or not lines:
        return lines
    margin, depth = lines[0].indent, _depth(lines[0])
    for line in lines[1:]:
        head = next((seg.text for seg in line.segs if seg.text), "")
        if depth == 0 and line.indent == margin and _CLAUSE.match(head.strip()):
            line.blank = count
        depth += _depth(line)
    return lines
