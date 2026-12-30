"""Line endings: the engine reads and writes LF, the file keeps its own.

`read` turns CRLF text into LF text and remembers which ending each line break
had; `Source.restore` puts endings back on the formatted text. A file's endings
are not one fact. A string literal or a block comment can hold a different
ending from the lines around it, and that ending is data: it is part of the
literal. So the rules are:

* a break inside a string, quoted name, dollar quote or block comment keeps the
  ending it was written with;
* a line that came through unchanged keeps its own ending, so a mixed file that
  is already formatted is a fixed point, and `--lines` leaves every line outside
  the range byte-identical;
* every other break takes the file's ending, which is CRLF when any break
  outside a literal or comment is CRLF (or the `--line-ending` choice).

The regions are `scan.regions`, so this and the parser agree on
where a literal ends.
"""

from __future__ import annotations

import difflib
from collections.abc import Sequence
from typing import NamedTuple

from sqlalign import templating
from sqlalign.scan import DOLLAR_TAG, regions, scan_rules

CRLF = "\r\n"
LONE_CR = "lone CR line endings — passed through untouched"


class Scan(NamedTuple):
    """The breaks of an LF text: `owner[k]` is the index in `tokens` of the
    innermost opaque region break `k` sits in, or -1 outside every region.
    `tokens` are `(text, first break, last break + 1, end of subtree)`, outer
    before inner: a dollar-quoted body is a region whose own literals and
    comments are regions inside it, since a laid-out body moves its own lines
    and not its literals."""
    owner: list[int]
    tokens: list[tuple[str, int, int, int]]


def _view(text: str, dialect: str, mask: bool) -> str:
    """`text` with each template expression made a placeholder of its own width
    (its line breaks kept): a `{# it's #}` is not an unclosed string."""
    if not mask:
        return text
    try:
        masked, _ = templating.mask(text, dialect, [])
    except ValueError:
        return text
    if masked == text or len(masked) != len(text):
        return text
    return "".join("\n" if c == "\n" else m for c, m in zip(text, masked, strict=True))


def scan(text: str, dialect: str, mask: bool = False) -> Scan:
    owner: list[int] = []
    tokens: list[tuple[str, int, int, int]] = []
    _walk(_view(text, dialect, mask), text, scan_rules(dialect), owner, tokens)
    return Scan(owner, tokens)


def _walk(view: str, text: str, rules, owner: list[int], tokens: list) -> None:
    """Append the breaks of `view` to `owner` and its regions to `tokens`. `text`
    is the same span, unmasked: what a region's text is."""
    opaque = regions(view, rules)
    i, n = 0, len(view)
    while i < n:
        end = opaque.get(i)
        if end is None:
            if view[i] == "\n":
                owner.append(-1)
            i += 1
            continue
        index = len(tokens)
        tokens.append(("", len(owner), len(owner), index))
        tag = DOLLAR_TAG.match(view, i) if view[i] == "$" else None
        if tag:
            close = tag.group(0)
            width = len(close)
            closed = end - i >= 2 * width and view.endswith(close, i, end)
            stop = end - width if closed else end
            first = len(owner)
            _walk(view[i + width:stop], text[i + width:stop], rules, owner, tokens)
            # The body's own breaks are the region's, except where a literal or
            # comment inside it claims them.
            owner[first:] = [index if o < 0 else o for o in owner[first:]]
        else:
            owner.extend([index] * view.count("\n", i, end))
        first = tokens[index][1]
        tokens[index] = (text[i:end], first, len(owner), len(tokens))
        i = end


class Source(NamedTuple):
    """`text` with LF endings, and what the original held: `crlf[k]` is whether
    its break `k` was CRLF, `scan` where the breaks sit."""
    text: str
    crlf: list[bool]
    scan: Scan
    dialect: str
    mask: bool

    def file_ending(self) -> str:
        """CRLF when any break outside a literal or comment was, else LF."""
        return CRLF if any(c for c, o in zip(self.crlf, self.scan.owner, strict=True)
                           if o < 0) else "\n"

    def restore(self, formatted: str, ending: str = "auto",
                kept: Sequence[str] = ()) -> str:
        """`formatted` (LF text made from `self.text`) with line endings put
        back. `ending` is `auto`, `lf` or `crlf`: what a break outside a literal
        or comment becomes. `kept` is the text an off region left as written: its
        breaks keep their own endings whatever `ending` says. An explicit choice converts every
        other such break; `auto` leaves the lines that came through unchanged as they were."""
        target = (self.file_ending() if ending == "auto"
                  else CRLF if ending == "crlf" else "\n")
        if not any(self.crlf) and target == "\n":
            return formatted
        out = scan(formatted, self.dialect, self.mask)
        own = [CRLF if c else "\n" for c in self.crlf]
        endings = [target] * len(out.owner)
        # A literal or comment keeps its own breaks when it is found again.
        written: dict[str, list[int]] = {}
        for k, (text, first, last, _) in enumerate(self.scan.tokens):
            if last > first:
                written.setdefault(text, []).append(k)
        used: set[int] = set()
        claimed = [False] * len(endings)
        for text, first, last, _ in out.tokens:
            if last == first or all(claimed[first:last]):
                continue
            found = [k for k in written.get(text, ()) if k not in used]
            if found:
                k = found[0]
                _, before, _, subtree = self.scan.tokens[k]
                used.update(range(k, subtree))
                endings[first:last] = own[before:before + last - first]
                claimed[first:last] = [True] * (last - first)
        if ending == "auto":
            self._keep_unchanged_lines(endings, own, formatted, out.owner)
        self._keep_regions(endings, own, formatted, kept)
        pieces = formatted.split("\n")
        out_text = [pieces[0]]
        for k, piece in enumerate(pieces[1:]):
            out_text += [endings[k], piece]
        return "".join(out_text)

    def _keep_regions(self, endings: list[str], own: list[str], formatted: str,
                      kept: Sequence[str]) -> None:
        """Give every break inside `kept` (found in the source and in `formatted`,
        in order) the ending it was written with."""
        src_at = out_at = 0
        for piece in kept:
            i, j = self.text.find(piece, src_at), formatted.find(piece, out_at)
            if j < 0:                   # the blank-line rule trims a statement's last breaks
                piece = piece.rstrip("\n")
                j = formatted.find(piece, out_at)
            if i < 0 or j < 0:
                continue
            count = piece.count("\n")
            before, after = self.text.count("\n", 0, i), formatted.count("\n", 0, j)
            endings[after:after + count] = own[before:before + count]
            src_at, out_at = i + len(piece), j + len(piece)

    def _keep_unchanged_lines(self, endings: list[str], own: list[str], formatted: str,
                              owner: list[int]) -> None:
        """Every line the formatter left as it was keeps its own ending: the
        lines are aligned, and an aligned line's break is carried over. Only a break
        outside every literal and comment is carried: an identical line inside a
        literal is not the code line it looks like."""
        def carry(src: int, dst: int) -> None:
            if src < len(own) and owner[dst] < 0 and self.scan.owner[src] < 0:
                endings[dst] = own[src]

        before, after = self.text.split("\n"), formatted.split("\n")
        head = 0
        while head < min(len(before), len(after)) - 1 and before[head] == after[head]:
            head += 1
        tail = 0
        while (tail < min(len(before), len(after)) - 1 - head
               and before[-2 - tail] == after[-2 - tail]):
            tail += 1
        for k in range(head):
            carry(k, k)
        for k in range(tail):
            carry(len(own) - 1 - k, len(endings) - 1 - k)
        low, high = head, len(before) - 1 - tail
        low_out, high_out = head, len(after) - 1 - tail
        matcher = difflib.SequenceMatcher(None, before[low:high], after[low_out:high_out])
        for i, j, size in matcher.get_matching_blocks():
            for k in range(size):
                carry(low + i + k, low_out + j + k)


def read(original: str, dialect: str, mask: bool = False) -> Source | None:
    """`original` as LF text with its endings remembered, or None when it holds
    a lone CR, an ending this tool does not model."""
    lines = original.split("\n")
    crlf = [line.endswith("\r") for line in lines[:-1]]
    cuts = [*crlf, False]
    text = "\n".join(line[:-1] if cut else line for line, cut in zip(lines, cuts, strict=True))
    if "\r" in text:
        return None
    return Source(text, crlf, scan(text, dialect, mask), dialect, mask)
