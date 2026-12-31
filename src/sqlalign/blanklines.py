"""`keep_blank_lines_in_statement`: a blank line written inside one statement survives the layout.

The layout builds a statement's rows from its tree, so a blank line in the source has nowhere
to ride. This puts it back afterwards, from the tokens: the source and its layout hold the same
tokens in the same order (the token guard holds the layout to that), so the gap between two
source tokens corresponds to the gap between the same two tokens of the layout. A blank line
written in a gap is written again at the row break where its token landed:

* `select a,\\n\\n  b` : the blank line sits before the row `b` starts, whichever way the commas
  are placed (a leading comma is part of the row it leads, so the blank goes above the comma);
* the same for `AND` and `OR`;
* a gap the layout wrote on one row has no row break to hold it, so the blank line is dropped.

A comment in the gap keeps its place relative to the blank line when the layout has the same
comments there, and otherwise the blank line goes directly above the row.
"""
from __future__ import annotations

from sqlglot.errors import TokenError

from sqlalign import sqlcache
from sqlalign.scan import outermost, scan_rules

_SEPARATORS = frozenset({",", "and", "or"})


def _segments(text: str, a: int, b: int, rules) -> list[tuple[int, str]]:
    """`text[a:b]` cut at its comments: `(offset, whitespace)` for each stretch between them."""
    gap = text[a:b]
    out, at = [], 0
    for start, end in outermost(gap, rules):
        out.append((a + at, gap[at:start]))
        at = end
    out.append((a + at, gap[at:]))
    return out


def _blanks(segment: str) -> int:
    return max(segment.count("\n") - 1, 0)


def keep(source: str, formatted: str, dialect: str, tokenizer, cap: int | None) -> str:
    """`formatted` with the blank lines `source` held between two of its tokens written
    again, at most `cap` in a row (`None`: as many as were written)."""
    if not _has_blank(source):
        return formatted
    try:
        before = sqlcache.class_tokens(source, tokenizer)
        after = sqlcache.class_tokens(formatted, tokenizer)
    except TokenError:
        return formatted
    if len(before) != len(after) or any(
            x.text.lower() != y.text.lower() for x, y in zip(before, after, strict=True)):
        return formatted
    rules = scan_rules(dialect)
    count = len(before)

    def gap_of(tokens, text, k):             # the segments between token k - 1 and token k
        return _segments(text, tokens[k - 1].end + 1, tokens[k].start, rules)

    row_start = [False] * count
    for k in range(1, count):
        row_start[k] = any("\n" in seg for _, seg in gap_of(after, formatted, k))

    inserts: dict[int, int] = {}
    for k in range(count - 1):
        wanted = gap_of(before, source, k + 1)
        blanks = [_blanks(seg) for _, seg in wanted]
        top = max(blanks)
        if not top:
            continue
        top = top if cap is None else min(top, cap)
        if not top:
            continue
        candidates = []
        if before[k].text.lower() in _SEPARATORS and k >= 1:
            candidates.append(k)
        candidates.append(k + 1)
        if before[k + 1].text.lower() in _SEPARATORS and k + 2 < count:
            candidates.append(k + 2)
        target = next((c for c in candidates if row_start[c]), None)
        if target is None:
            continue
        written = gap_of(after, formatted, target)
        prefer = blanks.index(max(blanks)) if target == k + 1 and len(written) == len(wanted) \
            else None
        holders = [i for i, (_, seg) in enumerate(written) if "\n" in seg]
        if not holders:
            continue
        chosen = prefer if prefer in holders else holders[-1]
        offset, seg = written[chosen]
        at = offset + seg.index("\n") + 1
        extra = top - _blanks(seg)
        if extra > 0:
            inserts[at] = max(inserts.get(at, 0), extra)
    for at in sorted(inserts, reverse=True):
        formatted = formatted[:at] + "\n" * inserts[at] + formatted[at:]
    return formatted


def _has_blank(text: str) -> bool:
    """Whether `text` holds a line with nothing on it but blanks, between two others."""
    lines = text.split("\n")
    return any(not line.strip() for line in lines[1:-1])

