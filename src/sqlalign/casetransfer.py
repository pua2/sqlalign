"""`keyword_case = "preserve"` and `"capitalize"`: the case of a keyword set from the output.

The layout writes every keyword it owns in one case, and a hundred places write them
(`fold = str.upper if ... else str.lower`). The two values that depend on something a
handler does not know (the case a word was written in; the word itself) are not a third
branch in each: the statement is formatted twice, once in upper case and once in lower
case, and the two outputs differ in exactly the words `keyword_case` governs. Everything
else (names, strings, comments, identifiers folded by `identifier_case`, functions and types
with a setting of their own) is the same text in both. Those words, and only those, are
then written again: from the statement as it was written (`preserve`), or capitalized
(`capitalize`).

Letter case never moves a column, so the two outputs have the same length and the same
tokens at the same offsets; anything else means the two runs laid the statement out
differently, and `transfer` returns None.
"""
from __future__ import annotations

import re

from sqlglot.errors import TokenError

from sqlalign import sqlcache
from sqlalign.scan import DOLLAR_TAG
from sqlalign.style import capitalized

# The `keyword_case` values that are set after the layout.
FROM_OUTPUT = ("preserve", "capitalize")

_POSITIONAL = re.compile(r"\$(\d+)")
_SPACE = re.compile(r"(\s+)")


def _spans(text: str, dialect: str) -> list[tuple[int, int, bool]]:
    """`(start, end, is a $$ body)` of each token of `text`. A body is known by its
    delimiter, not its token type: Postgres reads `$$...$$` as a heredoc, Snowflake as a
    raw string."""
    try:
        found = sqlcache.guard_tokens(text, dialect)
    except TokenError:
        # sqlglot 30.14 cannot tokenize `$1,$2` (no space between a positional parameter and
        # the next `$`). `_1` is the same width, and only offsets are read from the tokens.
        found = sqlcache.guard_tokens(_POSITIONAL.sub(r"_\1", text), dialect)
    return [(t.start, t.end + 1, DOLLAR_TAG.match(text, t.start) is not None) for t in found]


def transfer(source: str, upper: str, lower: str, dialect: str, mode: str) -> str | None:
    """`upper`, with each word the two runs write in different case set by `mode`:
    `preserve` takes its case from the same token of `source`, `capitalize` writes it
    capitalized. None when the texts do not line up token for token."""
    if upper == lower:
        return upper
    if len(upper) != len(lower) or upper.casefold() != lower.casefold():
        return None
    try:
        tokens_up, tokens_lo = _spans(upper, dialect), _spans(lower, dialect)
        tokens_src = _spans(source, dialect) if mode == "preserve" else None
    except TokenError:
        return None
    if tokens_up != tokens_lo or (tokens_src is not None and len(tokens_src) != len(tokens_up)):
        return None
    edits: list[tuple[int, int, str]] = []
    covered = bytearray(len(upper) + 1)
    for k, (start, end, body) in enumerate(tokens_up):
        a, b = upper[start:end], lower[start:end]
        if a == b:
            continue
        covered[start:end] = b"\x01" * (end - start)
        written = source[tokens_src[k][0]:tokens_src[k][1]] if tokens_src is not None else None
        new = _inner(a, b, written, dialect, mode) if body else _word(a, b, written, mode)
        if new is None:
            return None
        if new != a:
            edits.append((start, end, new))
    if any(x != y and not covered[i] for i, (x, y) in enumerate(zip(upper, lower, strict=True))):
        return None                 # a difference outside a token: a comment or a gap
    for start, end, new in reversed(edits):
        upper = upper[:start] + new + upper[end:]
    return upper


def _inner(a: str, b: str, written: str | None, dialect: str, mode: str) -> str | None:
    """A `$$` body, whose statements are cased like any other text: the delimiters are the
    author's and are compared as they stand."""
    tag = DOLLAR_TAG.match(a)
    if (tag is None or not b.startswith(tag.group()) or not a.endswith(tag.group())
            or (written is not None and not (written.startswith(tag.group())
                                             and written.endswith(tag.group())))):
        return None
    cut = len(tag.group())
    inner = transfer(written[cut:-cut] if written is not None else "", a[cut:-cut],
                     b[cut:-cut], dialect, mode)
    return None if inner is None else tag.group() + inner + tag.group()


def _word(a: str, b: str, written: str | None, mode: str) -> str | None:
    """The token `a` (upper-case run) set by `mode`: `b` is the same token in the lower-case
    run, `written` the input's. A word of several (`group by`) is set word by word, with the
    spacing of `a`; any other token (a literal with a prefix letter) character by character,
    only where the two runs differ."""
    if written is not None and written.casefold().split() != a.casefold().split():
        return None
    parts_a, parts_b = _SPACE.split(a), _SPACE.split(b)
    parts_w = _SPACE.split(written) if written is not None else None
    if len(parts_a) != len(parts_b) or (parts_w is not None and len(parts_w) != len(parts_a)):
        return None
    out: list[str] = []
    for k, (x, y) in enumerate(zip(parts_a, parts_b, strict=True)):
        if x == y:
            out.append(x)
        elif len(x) != len(y):
            return None
        elif parts_w is None:
            out.append(capitalized(x) if x.isidentifier() or x[:1] == "$" else _lift(x, y))
        else:
            w = parts_w[k]
            if len(w) != len(x) or w.casefold() != x.casefold():
                return None
            out.append(w if x.isidentifier() or x[:1] == "$" else _written(x, y, w))
    return "".join(out)


def _lift(x: str, y: str) -> str:
    """`x` with its letters upper case where the two runs differ and lower case elsewhere,
    for a token that is not a word: the prefix letter of a literal (`N'x'`)."""
    return "".join(c.upper() if c != d else c for c, d in zip(x, y, strict=True))


def _written(x: str, y: str, w: str) -> str:
    """`x` with the characters where the two runs differ taken from `w`."""
    return "".join(e if c != d else c for c, d, e in zip(x, y, w, strict=True))
