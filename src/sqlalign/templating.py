"""Template-expression protection (Jinja / dbt).

A dbt model is not valid SQL — `select * from {{ ref('orders') }}` does not parse,
so sqlalign could not format one at all: it declined and passed the file through.
This module masks each template expression with a placeholder, lets the normal
engine format the result, then puts the original text back.

**Placeholders are LENGTH-PRESERVING, and that is the whole design.** sqlalign
computes alignment columns from rendered text widths, so a placeholder shorter or
longer than what it stands for would produce columns that are wrong the moment the
original is restored: every alias in a `FROM` block shifted by the difference
between `{{ ref('orders') }}` and whatever replaced it. Masking to the exact same
character count means every column is computed against the real width and survives
restoration untouched.

A template too narrow for the `_sqla_tpl_` stem (`@this_model`, `{table}`) gets a
shorter placeholder of its width (`_mask_for`). One that no placeholder can stand
for costs its own statement, not the file: it stays in the text, `mask` reports
where, and the formatter passes that statement through byte-identical.

Besides Jinja this masks Python-format `{name}` placeholders and sqlmesh `@macro`
calls (not under T-SQL or Snowflake, where `@x` is a variable or a stage), and
leaves alone anything inside a string literal or a comment, which the layout never
touches.

The safety net compares the MASKED input against the MASKED output, not the raw
text: raw templated SQL does not parse, so there would be nothing to compare.
Since the mask is a pure bijection over the same character positions, equality of
the masked forms is equality of the originals.
"""
import contextvars
import re
from bisect import bisect_right
from contextlib import contextmanager
from itertools import pairwise
from typing import NamedTuple

from sqlalign import spelling, sqlcache
from sqlalign.scan import scan_comments, scan_rules

# Jinja statement/expression/comment forms, in the order they must be tried.
DEFAULT_PATTERNS = (
    r"\{\{.*?\}\}",      # {{ ref('orders') }}
    r"\{%.*?%\}",        # {% if ... %}
    r"\{#.*?#\}",        # {# comment #}
)

# A Python-format placeholder: `{table}`, `{params.min_id}`, `{n!r}`, `{d:%Y}`. Airflow
# DAG queries are parameterised this way. Tried after Jinja, which also starts with `{`.
_PLACEHOLDER = re.compile(r"\{\w+(?:\.\w+)*(?:![rsa])?(?::[^{}\s'\"]*)?\}")
_JINJA = re.compile("|".join(f"(?:{p})" for p in DEFAULT_PATTERNS), re.DOTALL)
_NAME = re.compile(r"[A-Za-z_]\w*")
_UNIT = re.compile(r"\w+|\{\w+\}")
# Where a template, a literal or a comment can start; everything between is plain SQL.
_INTERESTING = re.compile(r"['\"`]|--|/\*|\{|@")

_PREFIX = "_sqla_tpl_"
_MIN_WIDTH = len(_PREFIX) + 2        # prefix + at least one index digit + one pad
_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"


def _base36(n: int) -> str:
    out = ""
    while True:
        n, r = divmod(n, 36)
        out = _DIGITS[r] + out
        if not n:
            return out


def _mask_for(index: int, width: int) -> str | None:
    """A placeholder of exactly `width` characters that lexes as one identifier.

    A long one is `_sqla_tpl_<n>_xxx`. The `_` closing the stem is load-bearing: it
    keeps no placeholder a prefix of another (`_sqla_tpl_1_...` vs
    `_sqla_tpl_11_...`). One too narrow for that stem (`@this_model`, `{table}`:
    the usual macro and placeholder) is `_` plus the index in base 36, padded with
    `q`, which leaves 36 of the two-character ones and over a thousand of three.
    """
    stem = f"{_PREFIX}{index}_"
    if width >= len(stem):
        return stem + "x" * (width - len(stem))
    if width >= _MIN_WIDTH:
        return None
    digits = _base36(index)
    if width < 2 or len(digits) > width - 1:
        return None
    return "_" + digits.rjust(width - 1, "q")


_JINJA_OPEN = re.compile(r"\{\{|\{%|\{#")
_QUOTES = "'\"`"
# What can end an operator, and so glue itself to a following `@`: `a<@b` is the
# contained-by operator, not `a < @b`.
_OPERATOR_CHARS = frozenset("<>=~!#%^&|+-*/?")


def _quoted(text: str, start: int) -> tuple[int, list[tuple[int, int]]]:
    """The end of the string, quoted name or backtick name opening at `start`
    (a doubled quote is a quote), and the Jinja spans inside it that hold a quote
    of their own: `'{{ var('x') }}'` must have that expression masked, or the
    literal ends in the middle of it. A span is skipped whole, not scanned."""
    quote = text[start]
    i, spans = start + 1, []
    while True:
        close = text.find(quote, i)
        opening = _JINJA_OPEN.search(text, i, len(text) if close < 0 else close)
        if opening is None:
            if close < 0:
                return len(text), spans
            if text.startswith(quote * 2, close):
                i = close + 2
                continue
            return close + 1, spans
        span = _JINJA.match(text, opening.start())
        if span is None:
            i = opening.end()
            continue
        if any(q in span.group() for q in _QUOTES):
            spans.append((span.start(), span.end()))
        i = span.end()


def _call_end(text: str, start: int) -> int | None:
    """The index just past the `)` closing the `(` at `start`, or None."""
    depth, i = 0, start
    while i < len(text):
        ch = text[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if not depth:
                return i + 1
        elif ch in "'\"":
            close = text.find(ch, i + 1)
            if close < 0:
                return None
            i = close
        i += 1
    return None


def _macro_end(text: str, start: int) -> int | None:
    """The end of the sqlmesh macro `@name`, `@name(...)` or `@{name}_suffix` at
    `start`, or None. Not `@@` (a system variable), not the middle of a word and not
    the end of an operator (`a<@b`)."""
    if start and (text[start - 1] == "@" or text[start - 1].isalnum()
                  or text[start - 1] in "_$" or text[start - 1] in _OPERATOR_CHARS):
        return None
    i = start + 1
    first = _NAME.match(text, i) if text[i:i + 1] != "{" else None
    if first is None and not _PLACEHOLDER.match(text, i):
        return None
    while (unit := _UNIT.match(text, i)):
        i = unit.end()
    if text[i:i + 1] == "(":
        return _call_end(text, i)
    return i


def _template_end(text: str, i: int, dialect: str) -> int | None:
    """The end of the template expression starting at `i`, or None."""
    if text[i] == "@":
        # T-SQL's `@x` is a variable and Snowflake's a stage; sqlmesh models are
        # written for the others.
        return None if dialect in ("tsql", "snowflake") else _macro_end(text, i)
    found = _JINJA.match(text, i) or _PLACEHOLDER.match(text, i)
    return found.end() if found else None


def _ends_its_line(text: str, end: int) -> bool:
    """Whether nothing but blanks follows `end` on its line."""
    line_end = text.find("\n", end)
    return not text[end:len(text) if line_end < 0 else line_end].strip()


def _between_statements(text: str, at: int, stood: set[int]) -> bool:
    """Whether nothing but blanks, whole-line `--` comments and standing templates
    (`stood`: where each ends) separates `at` from the start of the file or a `;`.
    Reaching the end of a standing template answers it: that one stands by this same
    rule, so the text before it is not walked again. A template after a
    `;` on the same line stands as much as one on a line of its own: the second
    pass reads it that way once the layout has moved it."""
    j = at
    while True:
        while j and text[j - 1] in " \t\r\n":
            j -= 1
        if not j or text[j - 1] == ";" or j in stood:
            return True
        line_start = text.rfind("\n", 0, j) + 1
        if not text[line_start:j].lstrip().startswith("--"):
            return False
        j = line_start


def stands_once_alone(masked: str, stmt: str, at: int) -> bool:
    """Whether the statement `stmt`, at `at` in `masked`, is one template expression
    that will stand (see `mask`) once the code after it on its row moves to the next:
    the T-SQL split without `;` cuts `{{ m }} select 1` into two statements."""
    name = stmt.rstrip().rsplit("\n", 1)[-1].strip()
    return (name in _STANDABLE.get()
            and _between_statements(masked, at + stmt.rfind(name), set()))


_BLOCK_WORD = re.compile(r"\{%[-+]?\s*(\w+)")
_SET_ASSIGN = re.compile(r"\{%[-+]?\s*set\s+[\w.,\s]+?=(?!=)")
STRUCTURAL = frozenset({"if", "elif", "else", "endif", "for", "endfor"})
_FOR_TAG = re.compile(r"\{%[-+]?\s*(for|endfor)\b")


def block_kind(original: str) -> str | None:
    """What a Jinja tag does to the SQL around it, when it does nothing else:
    one of `STRUCTURAL` (it chooses or repeats text), `"set"`, `"do"` and
    `"comment"` (it renders nothing), or None for any other tag, which stays a
    name (`{% call %}`, `{% macro %}`, `{% include %}`, a `{% set x %}` block)."""
    if original.startswith("{#"):
        return "comment"
    word = _BLOCK_WORD.match(original)
    if word is None:
        return None
    name = word.group(1)
    if name in STRUCTURAL or name == "do":
        return name
    return "set" if name == "set" and _SET_ASSIGN.match(original) else None


# What can be the end of one token or the start of the next: removing or adding
# whitespace between two of these changes what the text says.
_STICKY = frozenset("_$\"'`]}.:@") | _OPERATOR_CHARS


def _sticky(ch: str) -> bool:
    return ch.isalnum() or ch in _STICKY


def _block_fits(text: str, i: int, end: int, original: str) -> bool:
    """Whether the tag at `text[i:end]` can be a comment: not when the text
    around it is glued across it (`a{% if x %}b` renders `ab`, and a comment lets
    the layout part the two). A side the tag strips (`{%-`, `-%}`) joins as well."""
    left, right = original[2:3] == "-", original[-3:-2] == "-"
    before = text[i - 1] if i else ""
    after = text[end] if end < len(text) else ""
    if not ((left or (before and not before.isspace()))
            and (right or (after and not after.isspace()))):
        return True
    j, k = i, end
    while left and j and text[j - 1].isspace():
        j -= 1
    while right and k < len(text) and text[k].isspace():
        k += 1
    return not (j and k < len(text) and _sticky(text[j - 1]) and _sticky(text[k]))


def _for_end(text: str, start: int) -> int | None:
    """The end of the `{% endfor %}` closing the `{% for %}` at `start`, or None."""
    depth = 0
    for tag in _FOR_TAG.finditer(text, start):
        depth += 1 if tag.group(1) == "for" else -1
        if not depth:
            close = _JINJA.match(text, tag.start())
            return close.end() if close else None
    return None


def mask(text: str, dialect: str = "postgres",
         opaque: list[int] | None = None, blocks: list[str] | None = None,
         units: bool = False,
         columns: dict[str, int] | None = None) -> tuple[str, dict[str, str]]:
    """Replace every template expression with a same-width placeholder.

    Returns `(masked_text, {placeholder: original})`. A template inside a string
    literal or a comment is left alone: nothing there is laid out, so it needs no
    mask. An expression that cannot be masked (no placeholder of its width is
    free) raises `ValueError`, or, when `opaque` is a list, stays in the text and
    has its offset appended there, so the caller can pass just that statement
    through rather than the file.

    A block tag inside a statement (`{% if %}`, `{% for %}`, `{% set %}`, `{# #}`:
    see `block_kind`) is masked as a COMMENT, so the layout places it the way it
    places a comment: on a row of its own when it was on one, after the code it
    followed when it was written inline. Each such placeholder is appended to
    `blocks`, for `tokenguard.positions_change` to check where the layout put it. With `units`,
    a `{% for %}` block is masked whole, as one name, for a loop whose body is not
    SQL of its own (`{{ col }}{% if not loop.last %},{% endif %}`).
    """
    replacements: dict[str, str] = {}
    out: list[str] = []
    pos = copied = 0
    # The next index to try, per width of placeholder: the narrow ones are few, and
    # the long ones share one run of indices so none is a prefix of another.
    counters: dict[int, int] = {}

    def _free(placeholder: str) -> bool:
        return not (placeholder in text
                    or any(placeholder in other or other in placeholder
                           for other in replacements))

    stood: set[int] = set()         # where each standing template ends

    def place(i: int, end: int, comment: bool = False, block: str | None = None) -> bool:
        """Mask `text[i:end]`. As a `comment` the placeholder opens with `--`, so a
        template standing on its own between statements is a comment of its own
        and the statement after it is not merged into it. A `block` is `"--"` or
        `"/*"`: a block tag, masked as that kind of comment; it returns False, and
        masks nothing, when no comment of that width is free."""
        nonlocal copied
        original = text[i:end]
        lead, tail = ("--", "") if comment or block == "--" else (
            ("/*", "*/") if block else ("", ""))
        placeholder = None
        group = min(len(original), _MIN_WIDTH)
        while counters.get(group, 0) < 10**6:
            candidate = _mask_for(counters.get(group, 0), len(original) - len(lead + tail))
            counters[group] = counters.get(group, 0) + 1
            if candidate is None:
                break
            candidate = lead + candidate + tail
            if _free(candidate):
                placeholder = candidate
                break
        if placeholder is None:
            if block:
                return False
            if opaque is None:
                raise ValueError(f"cannot mask template expression: {original!r}")
            opaque.append(i)
            return True
        replacements[placeholder] = original
        if block and blocks is not None:
            blocks.append(placeholder)
        out.append(text[copied:i])
        out.append(placeholder)
        copied = end
        return True

    while (m := _INTERESTING.search(text, pos)):
        i = m.start()
        if m.group() in _QUOTES:
            pos, spans = _quoted(text, i)
            for span in spans:
                place(*span)
            continue
        if m.group() in ("--", "/*"):
            close = text.find("\n" if m.group() == "--" else "*/", i + 2)
            pos = len(text) if close < 0 else close + 1
            continue
        end = _template_end(text, i, dialect)
        if end is None:
            pos = i + 1
            continue
        standing = (text.startswith(("{{", "{%", "{#"), i) and _ends_its_line(text, end)
                    and _between_statements(text, i, stood))
        if standing:
            stood.add(end)
            place(i, end, True)
            pos = end
            continue
        original = text[i:end]
        kind = block_kind(original)
        if units and kind == "for" and (stop := _for_end(text, i)) is not None \
                and ";" not in text[i:stop]:
            place(i, stop)
            if columns is not None:
                columns[out[-1]] = i - (text.rfind("\n", 0, i) + 1)
            pos = stop
            continue
        if kind and _block_fits(text, i, end, original):
            line_alone = ("\n" not in original and _ends_its_line(text, end)
                          and not text[text.rfind("\n", 0, i) + 1:i].strip())
            if place(i, end, block="--" if line_alone else "/*"):
                pos = end
                continue
        place(i, end)
        pos = end
    out.append(text[copied:])
    return "".join(out), replacements


def unmask(text: str, replacements: dict[str, str]) -> str:
    """Put the original template expressions back."""
    for placeholder in sorted(replacements, key=len, reverse=True):
        text = text.replace(placeholder, replacements[placeholder])
    return text


_AFTER_HEADER = re.compile(r"\s*;?[ \t]*(?:--[^\n]*)?\s*")
_HEADER = re.compile(r"(?:MODEL|AUDIT)\s*\(", re.IGNORECASE)


def is_header(statement: str) -> bool:
    """Whether `statement` (its leading comments already taken off) is a sqlmesh
    `MODEL (...)` or `AUDIT (...)` block: a call, in no SQL dialect, whose
    contents are properties rather than SQL. It is carried through as written."""
    opening = _HEADER.match(statement)
    if opening is None:
        return False
    end = _call_end(statement, opening.end() - 1)
    return end is not None and _AFTER_HEADER.fullmatch(statement, end) is not None


# ---- the block tags of a statement: where did the layout put them? ----------------

def significant(text: str, dialect: str) -> tuple:
    """The tokens of `text` as the guards compare them: letter case does not count,
    nothing else does not (an `AS` or a `!=` is the author's word)."""
    return tuple(token.text if token.token_type in spelling.LITERAL_TOKENS else token.text.lower()
                 for token in sqlcache.guard_tokens(text, dialect))


# What a block placeholder looks like: a comment of a mask name. Found by shape first, then
# looked up, so a statement is scanned once however many tags the file holds.
_PLACEHOLDER_SHAPE = re.compile(r"(?:--|/\*)_\w*(?:\*/)?")

# Block tags one statement may hold. The comment engine is not linear in the number of
# comments it places, and a statement with more than this is not a model's query but a
# generated file, left as written.
MAX_BLOCK_TAGS = 200


def blocks_in(text: str, blocks: frozenset[str]) -> frozenset[str]:
    """The placeholders of `blocks` that stand in `text`."""
    return frozenset(m.group() for m in _PLACEHOLDER_SHAPE.finditer(text) if m.group() in blocks)


def block_count(text: str, blocks: frozenset[str]) -> int:
    """How many block placeholders stand in `text`."""
    return sum(m.group() in blocks for m in _PLACEHOLDER_SHAPE.finditer(text))


_STRIPS_LEFT = ("{{-", "{%-", "{#-")


def left_strippers(templates: dict[str, str]) -> frozenset[str]:
    """The placeholders of templates that strip the whitespace before them."""
    return frozenset(p for p, original in templates.items() if original.startswith(_STRIPS_LEFT))


def strips_after_line_comment(masked: str, strippers: frozenset[str], templates: dict[str, str],
                              dialect: str) -> bool:
    """Whether a template in `masked` strips whitespace (`{%-`) that follows a line
    comment. Rendered, the strip joins the next line to the comment, and how much of
    the code the comment then swallows depends on where the layout broke the lines."""
    found = [m.start() for p in strippers if p in masked
             for m in re.finditer(re.escape(p), masked)]
    if not found:
        return False
    ends = sorted(c.end for c in scan_comments(masked, scan_rules(dialect))
                  if c.style == "line" and c.verbatim not in templates)
    for at in found:
        k = bisect_right(ends, at) - 1
        if k >= 0 and masked[ends[k]:at].isspace():
            return True
    return False


def block_pattern(blocks: frozenset[str]) -> re.Pattern:
    """The placeholders `blocks` holds, as one pattern."""
    return re.compile("|".join(re.escape(p) for p in sorted(blocks, key=len, reverse=True)))



# ---- branches that are not one statement together ---------------------------------

class Branches(NamedTuple):
    """The statement once for each branch of one `{% if %}` chain, with the text
    of the others taken out (their tags stay), and for each branch the tags that
    open and close it."""

    variants: list[str]
    edges: list[tuple[str, str]]
    opener: str


def alternatives(stmt: str, templates: dict[str, str], blocks: frozenset[str],
                 done: frozenset[str] = frozenset()) -> Branches | None:
    """The outermost chain of `stmt` with an `{% else %}` or `{% elif %}` whose
    opener is not in `done`, as one variant per branch. Where the branches are
    whole clauses (`where a` or `where b`), the statement holding all of them is
    not SQL, but each variant is."""
    found = list(block_pattern(blocks).finditer(stmt))
    stack: list[tuple[str, list[int]]] = []
    chains: list[list[int]] = []
    for i, tag in enumerate(found):
        kind = block_kind(templates[tag.group()])
        if kind in ("if", "for"):
            stack.append((kind, [i]))
        elif kind in ("elif", "else") and stack:
            stack[-1][1].append(i)
        elif kind in ("endif", "endfor") and stack:
            opened, at = stack.pop()
            if opened != kind[3:]:
                return None
            at.append(i)
            if opened == "if" and len(at) > 2 and found[at[0]].group() not in done:
                chains.append(at)
    if not chains:
        return None
    at = min(chains, key=lambda c: c[0])
    spans = [(found[a].end(), found[b].start()) for a, b in pairwise(at)]
    variants = []
    for keep in range(len(spans)):
        text, last = [], 0
        for k, (lo, hi) in enumerate(spans):
            text.append(stmt[last:lo])
            text.append(stmt[lo:hi] if k == keep else "\n" if "\n" in stmt[lo:hi] else " ")
            last = hi
        text.append(stmt[last:])
        variants.append("".join(text))
    edges = [(found[a].group(), found[b].group()) for a, b in pairwise(at)]
    return Branches(variants, edges, found[at[0]].group())


def merge(branches: Branches, outputs: list[str]) -> str | None:
    """The output of the first variant with each other branch's lines, as the
    layout wrote them in its own variant, put between the tags that hold them.
    None where a tag is missing or repeated."""
    merged = outputs[0]
    for (opening, closing), output in zip(branches.edges[1:], outputs[1:], strict=True):
        if any(t.count(p) != 1 for t in (merged, output) for p in (opening, closing)):
            return None
        lo, hi = output.index(opening) + len(opening), output.index(closing)
        start, end = merged.index(opening) + len(opening), merged.index(closing)
        if lo > hi or start > end:
            return None
        merged = merged[:start] + output[lo:hi] + merged[end:]
    return merged


# ---- where the layout writes a tag --------------------------------------------

_HIDDEN: contextvars.ContextVar[re.Pattern | None] = contextvars.ContextVar(
    "sqlalign_block_tags", default=None)


@contextmanager
def tags_hidden(blocks: frozenset[str]):
    """While active, `hidden` counts the characters of these placeholders."""
    token = _HIDDEN.set(block_pattern(blocks) if blocks else None)
    try:
        yield
    finally:
        _HIDDEN.reset(token)


_MASKS: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "sqlalign_masks", default=frozenset())
# Those of them that stand as a comment when alone on a row between statements (`mask`).
_STANDABLE: contextvars.ContextVar[frozenset[str]] = contextvars.ContextVar(
    "sqlalign_standable", default=frozenset())


@contextmanager
def masks_active(placeholders: dict[str, str]):
    """While active, `active_masks` names these placeholders: the words a template
    expression was replaced with, which stand for text that is not known here."""
    token = _MASKS.set(frozenset(placeholders))
    standable = _STANDABLE.set(frozenset(
        name for name, original in placeholders.items()
        if original.startswith(("{{", "{%", "{#"))))
    try:
        yield
    finally:
        _STANDABLE.reset(standable)
        _MASKS.reset(token)


def active_masks() -> frozenset[str]:
    """The placeholders standing for template expressions in the text being formatted."""
    return _MASKS.get()


def hidden(text: str) -> int:
    """The characters of `text` that are block tags: they stand for template text
    that is not SQL, so a column is not made wider by one."""
    pattern = _HIDDEN.get()
    return sum(len(m.group()) for m in pattern.finditer(text)) if pattern else 0


def align_closers(text: str, templates: dict[str, str], blocks: frozenset[str]) -> str:
    """`text` with each `{% else %}`, `{% elif %}`, `{% endif %}` and `{% endfor %}`
    that stands on a row of its own at the indent of the `{% if %}` or `{% for %}` it
    belongs to, when that one stands on a row of its own too. The comment engine
    writes a comment after the last clause at the margin."""
    pattern = block_pattern(blocks)
    rows = text.split("\n")
    stack: list[int | None] = []
    for n, row in enumerate(rows):
        found = pattern.findall(row)
        own = len(found) == 1 and row.strip() == found[0]
        for tag in found:
            kind = block_kind(templates[tag])
            if kind in ("if", "for"):
                stack.append(len(row) - len(row.lstrip()) if own else None)
            elif kind in ("elif", "else", "endif", "endfor") and stack:
                indent = stack[-1] if kind in ("elif", "else") else stack.pop()
                if own and indent is not None:
                    rows[n] = " " * indent + row.strip()
    return "\n".join(rows)


def shifted(original: str, delta: int) -> str:
    """`original`, a loop carried whole, with the rows after its first moved by
    `delta` columns: it was written at one column and the layout put it at another.
    A row that starts inside a tag or a string is not touched, nor is one indented
    with tabs."""
    if not delta or "\n" not in original:
        return original
    out: list[str] = []
    i, n = 0, len(original)
    while i < n:
        ch = original[i]
        if ch == "\n":
            out.append(ch)
            i += 1
            j = i
            while j < n and original[j] in " \t":
                j += 1
            if j < n and original[j] not in "\r\n" and "\t" not in original[i:j]:
                out.append(" " * max(0, j - i + delta))
                i = j
            continue
        end = None
        if ch == "{" and (tag := _JINJA.match(original, i)):
            end = tag.end()
        elif ch in "'\"":
            end = i + 1
            while end < n and not (original[end] == ch and original[end + 1:end + 2] != ch):
                end += 2 if original[end] == ch else 1
            end = min(n, end + 1)
        if end is None:
            out.append(ch)
            i += 1
        else:
            out.append(original[i:end])
            i = end
    return "".join(out)
