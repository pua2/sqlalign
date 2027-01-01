"""Line endings: the engine reads and writes LF, the file keeps its own.

`read` turns CRLF text into LF text and remembers which ending each line break
had; `Source.restore` puts endings back on the formatted text. A file's endings
are not one fact. A string literal or a block comment can hold a different
ending from the lines around it, and that ending is data: it is part of the
literal. So the rules are:

* a break inside a string (one in a template included), quoted name, dollar quote
  or block comment keeps the ending it was written with;
* a line that came through unchanged keeps its own ending, so a mixed file that
  is already formatted is a fixed point, and `--lines` leaves every line outside
  the range byte-identical;
* every other break takes the file's ending, which is CRLF when any break
  outside a literal or comment is CRLF (or the `--line-ending` choice).

The regions are `scan.regions`, so this and the parser agree on
where a literal ends. The layout never reorders them, so the k-th literal of a
text is the k-th of the formatted one.
"""

from __future__ import annotations

import difflib
import re
from collections import Counter, deque
from collections.abc import Sequence
from typing import NamedTuple

from sqlalign import templating
from sqlalign.scan import DOLLAR_TAG, opens_body, regions, scan_rules

CRLF = "\r\n"
LONE_CR = "lone CR line endings — passed through untouched"
CHANGED_ENDING = "a line ending inside a string would change — passed through untouched"
# The letters before a string's quote (`r`, `E`, `U&`): keyword casing may change them.
_PREFIX = re.compile(r"""[A-Za-z&]+(?=['"])""")
_COMMENT_OPENERS = ("--", "/*", "//", "#")
# A string in a template: Jinja's takes backslash escapes, an `@macro`'s does not.
_JINJA_STRING = re.compile(r"""'(?:\\.|[^'\\])*'|"(?:\\.|[^"\\])*\"""", re.DOTALL)
_MACRO_STRING = re.compile(r"""'[^']*'|"[^"]*\"""")


def _key(token: str) -> str:
    """A region's text, its string prefix in one case: how it is found again."""
    return _PREFIX.sub(lambda m: m.group().lower(), token, count=1) \
        if _PREFIX.match(token) else token


class Scan(NamedTuple):
    """The breaks of an LF text: `owner[k]` is the index in `tokens` of the
    innermost opaque region break `k` sits in, or -1 outside every region.
    `tokens` are `(text, first break, last break + 1, is a body of SQL)`, outer
    before inner: a dollar-quoted body is a region whose own literals and
    comments are regions inside it, since a laid-out body moves its own lines
    and not its literals."""
    owner: list[int]
    tokens: list[tuple[str, int, int, bool]]


def _view(text: str, dialect: str, mask: bool) -> tuple[str, dict[int, int]]:
    """`text` with each template expression made a placeholder of its own width
    (its line breaks kept): a `{# it's #}` is not an unclosed string. And where
    the strings of those expressions are, as `{start: end}`: they are strings too."""
    if not mask:
        return text, {}
    try:
        masked, replacements = templating.mask(text, dialect, [])
    except ValueError:
        return text, {}
    if masked == text or len(masked) != len(text):
        return text, {}
    view = ["\n" if c == "\n" else m for c, m in zip(text, masked, strict=True)]
    strings: dict[int, int] = {}
    for placeholder, original in replacements.items():
        if "\n" not in original or not original.startswith(("{{", "{%", "@")):
            continue
        at = masked.find(placeholder)
        pattern = _MACRO_STRING if original.startswith("@") else _JINJA_STRING
        found = {at + m.start(): at + m.end() for m in pattern.finditer(original)}
        strings.update(found)
        # A template on a row of its own is masked as a line comment, which would
        # hide where its first such string opens.
        if found and placeholder.startswith("--"):
            view[at:at + 2] = "__"
    return "".join(view), strings


def scan(text: str, dialect: str, mask: bool = False) -> Scan:
    owner: list[int] = []
    tokens: list[tuple[str, int, int, bool]] = []
    view, strings = _view(text, dialect, mask)
    _walk(view, text, scan_rules(dialect), strings, 0, owner, tokens)
    return Scan(owner, tokens)


def _walk(view: str, text: str, rules, strings: dict[int, int], base: int,
          owner: list[int], tokens: list) -> None:
    """Append the breaks of `view` to `owner` and its regions to `tokens`. `text`
    is the same span, unmasked: what a region's text is. `base` is where the span
    starts in the whole text, which `strings`, the templates' own, counts from."""
    opaque = regions(view, rules)
    if strings:
        opaque = {**opaque, **{s - base: e - base for s, e in strings.items() if s >= base}}
    # The last code words, as many as `opens_body` reads, and where the code resumes.
    said: deque[str] = deque(maxlen=3)
    i, code, n = 0, 0, len(view)
    while i < n:
        end = opaque.get(i)
        if end is None:
            if view[i] == "\n":
                owner.append(-1)
            i += 1
            continue
        said.extend(view[code:i].replace(";", " ; ").upper().split())
        index = len(tokens)
        tokens.append(("", len(owner), len(owner), False))
        tag = DOLLAR_TAG.match(view, i) if view[i] == "$" else None
        body = False
        if tag:
            body = opens_body(" ".join(said).rpartition(";")[2].split())
            close = tag.group(0)
            width = len(close)
            closed = end - i >= 2 * width and view.endswith(close, i, end)
            stop = end - width if closed else end
            first = len(owner)
            _walk(view[i + width:stop], text[i + width:stop], rules, strings,
                  base + i + width, owner, tokens)
            # The body's own breaks are the region's, except where a literal or
            # comment inside it claims them.
            owner[first:] = [index if o < 0 else o for o in owner[first:]]
        else:
            owner.extend([index] * view.count("\n", i, end))
        if not view.startswith(_COMMENT_OPENERS, i):
            said.append("'")
        tokens[index] = (text[i:end], tokens[index][1], len(owner), body)
        i = code = end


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
        # A literal or comment keeps its own breaks when it is found again: the n-th
        # of its text is the n-th. Dollar quotes are counted together, since a laid-out
        # body's text is new, and may be what a later body was written as.
        written: dict[str, list[tuple[str, int]]] = {}
        for text, first, _, _ in self.scan.tokens:
            written.setdefault(_group(text), []).append((_key(text), first))
        seen: Counter[str] = Counter()
        for text, first, last, _ in out.tokens:
            group = _group(text)
            for key, before in written.get(group, [])[seen[group]:seen[group] + 1]:
                if key == _key(text):
                    endings[first:last] = own[before:before + last - first]
            seen[group] += 1
        if ending == "auto":
            self._keep_unchanged_lines(endings, own, formatted, out.owner)
        self._keep_regions(endings, own, formatted, kept)
        pieces = formatted.split("\n")
        out_text = [pieces[0]]
        for k, piece in enumerate(pieces[1:]):
            out_text += [endings[k], piece]
        return "".join(out_text)

    def strings_kept(self, restored: str) -> bool:
        """Whether the strings of the source that hold a line break stand in `restored`,
        in order, with the endings they were written with. A `$$` body's strings are read
        on their own; the body itself is laid out, so it is not compared."""
        after = read(restored, self.dialect, self.mask)
        return after is not None and _strings(self) == _strings(after)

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


def _group(token: str) -> str:
    """What a region is counted with: every dollar quote, or those of its own text."""
    return "$" if token.startswith("$") else _key(token)


def _strings(source: Source) -> list[tuple[str, tuple[bool, ...]]]:
    """Each string of `source` that holds a line break, with its endings, in order."""
    return [(_key(text), tuple(source.crlf[first:last]))
            for text, first, last, body in source.scan.tokens
            if last > first and not body and not text.startswith(_COMMENT_OPENERS)]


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
