"""The second pass: resolve the alignment columns of the laid-out rows and write them."""

import unicodedata
from collections.abc import Iterator
from typing import NamedTuple

from sqlalign import templating
from sqlalign.commas import COMMA_KIND
from sqlalign.config import Width
from sqlalign.ir import (
    RIGHT_ALIGNED,
    Col,
    Line,
    Seg,
    comment_seg,
    is_line_comment,
    leading,
    nest,
    split_block_then_line,
    split_trailing_comments,
    step_in,
)
from sqlalign.style import ALIGN_TARGETS, ALL_ALIGN_TARGETS


def display_width(text: str) -> int:
    """Display columns of `text`: East Asian wide and fullwidth characters take two."""
    if text.isascii():
        return len(text)
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in text)


def _width(text: str) -> int:
    """Display columns of `text` as a column of padded segments counts them, so it lines
    up on screen and not just by character count. A Jinja block tag takes none
    (`templating.hidden`)."""
    return display_width(text) - templating.hidden(text)


def apply_align_targets(lines: list[Line], targets: frozenset[str]) -> list[Line]:
    """Untag every segment whose alignment target is disabled.

    One mechanism serves all of them: a segment only participates in alignment
    when it carries BOTH a scope and a kind (see `_resolve_targets`), so
    switching a target off is just clearing those two fields. The column then
    collapses to render()'s ordinary single space -- no separate code path, and
    no way for a disabled target to still influence a column.
    """
    if targets == ALL_ALIGN_TARGETS:
        return lines
    enabled = frozenset().union(*(ALIGN_TARGETS[t] for t in targets)) if targets else frozenset()
    for line in lines:
        for seg in line.segs:
            if seg.kind is not None and seg.scope is not None and seg.kind not in enabled:
                seg.scope = seg.kind = None
    return lines


def tag_trailing_comments(lines: list[Line], terminated: bool) -> bool:
    """Put the trailing comments of consecutive rows in one alignment scope, so the
    resolver pads them to a shared column (`trailing_comments`).

    A run is rows that each end in a comment after some code, with no row between them
    that has none: a row of its own, a blank one, or one that ends in code breaks it. A
    comment that spans rows has no column and breaks the run too. The rest is the
    ordinary resolver: the column is the first one every row of the run can reach, and a
    run whose padding would put a row past the width gets none, like any other scope.

    The statement's `;` goes before a comment that ends the last row, so that row's
    comment sits one column further right than the resolver put it. When `terminated` and
    that row is in a run, the `;` is written into the row here, where the resolver counts
    it, and the result is True: the caller does not add it again. A last row that ends in
    a block comment is not in a run: the `;` goes after a block comment, not before it.
    """
    run: list[Seg] = []
    runs: list[list[Seg]] = [run]
    last = len(lines) - 1
    for n, line in enumerate(lines):
        note = _note(line, terminated and n == last)
        if note is not None:
            run.append(note)
        elif run:
            run = []
            runs.append(run)
    for n, members in enumerate(runs):
        if len(members) > 1:
            for seg in members:
                seg.scope = f"tcomment@{n}"
    ends_run = (bool(lines) and bool(runs[-1]) and len(runs[-1]) > 1
                and _note(lines[-1], terminated) is runs[-1][-1])
    if terminated and ends_run:
        split_trailing_comments(lines[-1].segs)[0][-1].text += ";"
        return True
    return False


def _note(line: Line, terminated: bool) -> Seg | None:
    """The comment of `line` that has a column: the `--` note that ends a row of code.
    Block comments in front of it stay where the code puts them: the note is split off
    them into a segment of its own. A row that ends in a block comment alone has that
    comment aligned. Neither is done on the last row of a terminated statement, where
    the `;` goes after a block comment, not before it."""
    content, comments = split_trailing_comments(line.segs)
    if not content or not comments or "\n" in comments[-1].text:
        return None
    seg = comments[-1]
    if is_line_comment(seg.text):
        return seg
    parts = split_block_then_line(seg.text)
    if parts is None:
        return None if terminated else comments[0]
    if terminated:
        return None
    seg.text = parts[0]
    note = comment_seg(parts[1])
    line.segs.append(note)
    return note


def _placed(line: Line) -> list[Seg]:
    """The segments of `line` that actually occupy a column.

    A zero-width segment is dropped unless it is TAGGED. The distinction is real:
    a handler emits `Seg("", scope, kind=...)` deliberately, to hold a column with
    nothing in it: fromjoin.py heads a trailing-boolean continuation that way so
    the resolver right-aligns its zero-width end into the ON column. An UNTAGGED
    empty segment holds no column and renders nothing, yet the one-space
    inter-segment separator would still emit a space in front of it.

    Those are not two separate cases: `apply_align_targets` turns the first into
    the second by clearing scope and kind, so a disabled target leaves no
    phantom space where its column was and `align_targets=frozenset()` agrees
    with `align=False`.

    Both passes below must filter identically, or the resolver counts a separator
    the emitter does not write and every target shifts by one.
    """
    return [seg for seg in line.segs if seg.text or (seg.scope and seg.kind)]


class _GapTargets(dict):
    """Targets under `align_max_gap`: the column of each group, and `floors`, the narrowest
    position of the rows that column holds. A member row narrower than its floor is an
    outlier of the other side and is not padded."""

    def __init__(self, columns=(), floors=None):
        super().__init__(columns)
        self.floors: dict[tuple[str, str], int] = floors or {}

    def __eq__(self, other):
        return dict.__eq__(self, other) and self.floors == getattr(other, "floors", None)

    __hash__ = None


def _gap_limited(seen: list[tuple[int, bool]], max_gap: int) -> tuple[int, int]:
    """The window `(narrowest, column)` a group takes under `align_max_gap`.

    `seen` holds where each row of the group would land with no padding of its own, and
    whether the row is a real member: a segment that follows something on its row. A
    continuation row that starts at the column (the `AND` under an `ON`) never sets or
    limits the column; a group of nothing else is judged by all of them.

    The column is set by the largest set of members whose positions are within `max_gap`
    of each other. Of two such sets, the one that pads fewer spaces in all wins, then the
    leftmost. The column is the widest position in the set; a member outside it, wider or
    narrower, is an outlier: it does not set the column and is not padded, so it sits one
    space after what comes before it. With no outlier that is the ordinary column."""
    members = sorted(p for p, real in seen if real) or sorted(p for p, _ in seen)
    best = None
    for low in sorted(set(members)):
        inside = [p for p in members if low <= p <= low + max_gap]
        high = max(inside)
        rank = (-len(inside), sum(high - p for p in inside), low)
        if best is None or rank < best[0]:
            best = (rank, low, high)
    return best[1], best[2]


def _resolve_targets(lines: list[Line], max_gap: int | None = None
                     ) -> dict[tuple[str, str], int] | None:
    """Per (scope, kind) group, find the target column, dependency-aware.

    A tag's target is the max, over the group's segments, of where that segment
    *lands*: its start column for a left-aligned kind, its end column for a
    RIGHT_ALIGNED one. Landing is not the same as the segment's naive
    single-space position: an EARLIER tagged segment on the same line may itself
    be padded rightward (out to its own group target) in the emit pass, which
    shifts everything after it. So a tag's position depends on the targets of
    the tags to its left, which is why a single left-to-right sweep (as the
    original resolver did) under-computes a column whenever two dependent tagged
    columns share a line and their maxima are driven by different rows.

    We iterate to a fixpoint. Each sweep recomputes every target by replaying
    the emit pass's padding with the *previous* sweep's targets: when the
    running column reaches a tagged segment, place it at
    `max(natural, targets_so_far)` and advance past the placed (not natural)
    position. Targets are monotonically non-decreasing across sweeps and bounded
    by total line length, so the iteration converges; we stop as soon as a full
    sweep changes nothing.

    Convergence is exact and cheap for the common case: the FIRST sweep starts
    from all-zero targets, so every `max(natural, 0)` is just `natural` and the
    result is byte-identical to the original single-sweep resolver. A second
    sweep only raises a target when some tagged segment actually sat behind an
    earlier padded tagged segment on its line; lines with at most one tagged
    column (01/02/04 and every non-FROM/JOIN scope) never trigger that, so they
    fix in one sweep at exactly the original targets. The enhancement can only
    raise an under-computed column, never lower or alter a correct one.
    """
    if max_gap is not None:
        return _resolve_gap_limited(lines, max_gap)
    targets: dict[tuple[str, str], int] = {}
    num_keys = len({(s.scope, s.kind) for ln in lines for s in ln.segs
                    if s.scope and s.kind})
    # Monotone, bounded targets converge; this cap only guards a logic error.
    cap = len(lines) * num_keys + 8
    for _ in range(cap):
        swept: dict[tuple[str, str], int] = {}
        for _row in _emit(lines, targets, swept):
            pass
        if swept == targets:
            return targets
        targets = swept
    raise AssertionError("alignment resolver did not converge to a fixpoint")


def _resolve_gap_limited(lines: list[Line], max_gap: int
                         ) -> dict[tuple[str, str], int] | None:
    """`_resolve_targets` under `align_max_gap`.

    A column's target is no longer the largest position over its rows, so it is not
    monotone from one sweep to the next: each sweep takes every group's positions as
    the previous sweep's targets leave them and settles the column afresh. A cycle is
    possible in principle (a column that moves a later one back and forth); it is
    detected, and the answer is None: the caller writes the lines with no alignment,
    which is always valid and still within the gap.
    """
    targets = _GapTargets()
    history: list[_GapTargets] = []
    for _ in range(len(lines) * 4 + 8):
        seen: dict[tuple[str, str], list[tuple[int, bool]]] = {}
        for _row in _emit(lines, targets, seen=seen):
            pass
        windows = {key: _gap_limited(positions, max_gap) for key, positions in seen.items()}
        settled = _GapTargets({key: high for key, (_, high) in windows.items()},
                              {key: low for key, (low, _) in windows.items()})
        if settled == targets:
            return targets
        if settled in history:
            return None
        history.append(targets)
        targets = settled
    return None


class _Row(NamedTuple):
    """One emitted line: its text, its display width, and the scopes whose
    padding is in it."""
    text: str
    width: int
    padded: frozenset[str]


def _blank_comma(seg: Seg) -> bool:
    """Whether `seg` is a comma that `commas.apply_comma_position` blanked."""
    return seg.kind == COMMA_KIND and not seg.text.strip()


def placed_columns(lines: list[Line], max_gap: int | None = None,
                   align: bool = True) -> dict[int, int] | None:
    """Where each segment of `lines` starts once they are rendered (aligned, or with
    `align` False one space apart), by `id(seg)`; None when the columns cannot be
    resolved. A layout that must know the column a condition is printed in asks this
    of the rows around it, and lays out again."""
    placed: dict[int, int] = {}
    if not align:
        copies: dict[int, Seg] = {}
        for _row in _emit(_untagged(lines, copies), {}, placed=placed):
            pass
        return {seg_id: placed[id(copy)] for seg_id, copy in copies.items()}
    targets = _resolve_targets(lines, max_gap)
    if targets is None:
        return None
    for _row in _emit(lines, targets, placed=placed):
        pass
    return placed


def _emit(lines: list[Line], targets: dict[tuple[str, str], int],
          swept: dict[tuple[str, str], int] | None = None,
          tabs: bool = False,
          seen: dict[tuple[str, str], list[tuple[int, bool]]] | None = None,
          placed: dict[int, int] | None = None
          ) -> Iterator[_Row]:
    """Place every segment, padding tagged ones out to `targets`.

    The one place column arithmetic lives: the resolver replays it with
    `swept` to raise the targets, and the final emit runs it with the settled
    ones, so the two cannot disagree about where a segment lands. A row that
    hangs from a segment (`Line.hang`) starts where that segment was placed. With
    `seen`, each group collects where each of its rows lands before its own padding
    (`align_max_gap` settles a column from those).
    """
    starts: dict[int, int] = {}
    floors = getattr(targets, "floors", None)     # set only under `align_max_gap`
    last: dict[tuple[str, str], int] = {}         # where a group's latest member was placed
    for line in lines:
        indent = line.indent
        if line.hang is not None and id(line.hang[0]) in starts:
            anchor, offset = starts[id(line.hang[0])], line.hang[1]
            # A column a word was placed at says nothing of steps, so the offset's own
            # lead the row only from column 0 (`nest`).
            indent = anchor + offset if isinstance(anchor, Col) else nest(anchor, offset)
        segs = _placed(line)
        if tabs and isinstance(indent, Col) and len(segs) > 1 and _blank_comma(segs[0]):
            # A trailing-comma row: the room the comma left joins the indent, so a
            # completed step is written as its tab. The head still marks where it was.
            starts[id(segs[0])] = indent
            indent = step_in(indent, len(segs[0].text) + 1, indent.unit)
            segs = segs[1:]
        buf, col, padded = [leading(indent, tabs)], indent, set()
        for i, seg in enumerate(segs):
            if i and not segs[i - 1].glue:
                buf.append(" ")
                col += 1
            size = _width(seg.text)
            if seg.scope and seg.kind:
                key = (seg.scope, seg.kind)
                member = i > 0 and bool(seg.text)
                natural = col + size if seg.kind in RIGHT_ALIGNED else col
                if seen is not None:
                    seen.setdefault(key, []).append((natural, member))
                goal = targets.get(key, 0)
                if floors is not None:
                    if not member and key in last:
                        goal = last[key]        # a continuation: under its own row's column
                    elif member and natural < floors.get(key, 0):
                        goal = 0                # narrower than the window: not padded
                if seg.kind in RIGHT_ALIGNED:
                    end = max(col + size, goal)
                    if swept is not None:
                        swept[key] = max(swept.get(key, 0), end)
                    pad = end - size - col
                else:
                    start = max(col, goal)
                    if swept is not None:
                        swept[key] = max(swept.get(key, 0), start)
                    pad = start - col
                if pad > 0:
                    buf.append(" " * pad)
                    col += pad
                    padded.add(seg.scope)
                    if i == 0:
                        # Padded out to a column, the row's whole lead is alignment.
                        buf[0] = " " * indent
                        col = int(col)       # no step leads this row: a row hung from it is spaces
                if floors is not None and member:
                    last[key] = col + size if seg.kind in RIGHT_ALIGNED else col
            starts[id(seg)] = col
            if placed is not None:
                placed[id(seg)] = int(col)
            buf.append(seg.text)
            col += size
        yield _Row("".join(buf), col, frozenset(padded))


def _capped_scopes(lines: list[Line], rows: list[_Row], width: Width,
                   reserve: int = 0) -> set[str]:
    """The scopes whose padding put a row past the width: the all-or-nothing cap.

    One rule, no partial padding: a scope is padded in every row or in none.
    A row is judged against the width, but never against less than the room its
    indent leaves for `floor` columns, the same allowance a break decision gets.
    `reserve` is what the statement's terminator adds to its last row.
    """
    if width.width == width.OFF:
        return set()
    over = set()
    for n, (line, row) in enumerate(zip(lines, rows, strict=True)):
        size = row.width + (reserve if n == len(rows) - 1 else 0)
        if row.padded and size > width.reach(line.indent):
            over |= row.padded
    return over


def _unpad(lines: list[Line], scopes: set[str]) -> None:
    for line in lines:
        for seg in line.segs:
            if seg.scope in scopes:
                seg.scope = seg.kind = None


def render(lines: list[Line], align: bool = True, width: Width | None = None,
           reserve: int = 0, tabs: bool = False, max_gap: int | None = None) -> str:
    """Emit `lines` as text. With `align` False the column-resolution pass is
    skipped entirely and segments are emitted one space apart: line breaks and
    indents are already fixed by the layout handlers, so this yields the same
    line structure without the alignment padding (Style.align).

    every empty segment is dropped here, including a tagged one: a stronger rule
    than `_placed`'s, and deliberately so. A handler emits `Seg("", kind="on")`
    purely to hold a column (fromjoin.py heads a trailing-boolean continuation
    that way), and with alignment off there are no columns for it to hold. Joining
    it like any other segment contributed a separator space with no text in front
    of it, so an unaligned continuation indented THREE where the structure calls
    for two.

    With `width`, a scope whose padding would put any of its rows past the width
    is not padded at all (`_capped_scopes`); `reserve` is the room the statement's
    terminator takes after the last row. With `tabs`, the whole steps that lead a
    row are written as tabs (`Style.indent_style`); every column is still counted in
    columns, so nothing above this line knows. With `max_gap`, no row is padded more
    than that many spaces (`_gap_limited`)."""
    if not align:
        return _render_rows(lines, _emit(_untagged(lines), {}, tabs=tabs))

    # Pass 1: per (scope, kind) group, find the target column (dependency-aware).
    # A scope the cap releases is untagged and the columns are resolved again, so
    # the others settle against the text that is left.
    while True:
        targets = _resolve_targets(lines, max_gap)
        if targets is None:
            return _render_rows(lines, _emit(_untagged(lines), {}, tabs=tabs))
        rows = list(_emit(lines, targets, tabs=tabs))
        over = _capped_scopes(lines, rows, width, reserve) if width is not None else set()
        if not over:
            break
        _unpad(lines, over)
    return _render_rows(lines, iter(rows))


def _untagged(lines: list[Line], copies: dict[int, Seg] | None = None) -> list[Line]:
    """`lines` with every empty segment dropped and no alignment tags, which
    `_emit` then places one space apart. `copies`, when given, receives each segment's
    copy by the `id` of the original."""
    copies = {} if copies is None else copies
    copies.update({id(seg): Seg(seg.text, glue=seg.glue)
                   for line in lines for seg in line.segs if seg.text})
    return [Line(line.indent, [copies[id(seg)] for seg in line.segs if seg.text], line.above,
                 None if line.hang is None or id(line.hang[0]) not in copies
                 else (copies[id(line.hang[0])], line.hang[1]), line.blank) for line in lines]


def _render_rows(lines: list[Line], rows) -> str:
    text = (_with_above(line, row.text) for line, row in zip(lines, rows, strict=True))
    return "\n".join(text) + "\n"


def _with_above(line: Line, row: str) -> str:
    """`row`, trimmed, preceded by the own-line comments `line` carries, each at
    the column the row's text starts."""
    row = row.rstrip()
    pad = row[:len(row) - len(row.lstrip())]
    return "\n".join([*[""] * line.blank, *(pad + c for c in line.above), row])
