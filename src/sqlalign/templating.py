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
import re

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


def _between_statements(text: str, at: int, alone: list[tuple[int, int]]) -> bool:
    """Whether nothing but blanks, whole-line `--` comments and standing templates
    (`alone`) separates `at` from the start of the file or a `;`. A template after a
    `;` on the same line stands as much as one on a line of its own: the second
    pass reads it that way once the layout has moved it."""
    j = at
    while True:
        while j and text[j - 1] in " \t\r\n":
            j -= 1
        if not j or text[j - 1] == ";":
            return True
        span = next((s for s in alone if s[1] == j), None)
        if span is not None:
            j = span[0]
            continue
        line_start = text.rfind("\n", 0, j) + 1
        if not text[line_start:j].lstrip().startswith("--"):
            return False
        j = line_start


def mask(text: str, dialect: str = "postgres",
         opaque: list[int] | None = None) -> tuple[str, dict[str, str]]:
    """Replace every template expression with a same-width placeholder.

    Returns `(masked_text, {placeholder: original})`. A template inside a string
    literal or a comment is left alone: nothing there is laid out, so it needs no
    mask. An expression that cannot be masked (no placeholder of its width is
    free) raises `ValueError`, or, when `opaque` is a list, stays in the text and
    has its offset appended there, so the caller can pass just that statement
    through rather than the file.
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

    alone: list[tuple[int, int]] = []

    def place(i: int, end: int, comment: bool = False) -> None:
        """Mask `text[i:end]`. As a `comment` the placeholder opens with `--`, so a
        template standing on its own between statements is a comment of its own
        and the statement after it is not merged into it."""
        nonlocal copied
        original = text[i:end]
        lead = "--" if comment else ""
        placeholder = None
        group = min(len(original), _MIN_WIDTH)
        while counters.get(group, 0) < 10**6:
            candidate = _mask_for(counters.get(group, 0), len(original) - len(lead))
            counters[group] = counters.get(group, 0) + 1
            if candidate is None:
                break
            candidate = lead + candidate
            if _free(candidate):
                placeholder = candidate
                break
        if placeholder is None:
            if opaque is None:
                raise ValueError(f"cannot mask template expression: {original!r}")
            opaque.append(i)
            return
        replacements[placeholder] = original
        out.append(text[copied:i])
        out.append(placeholder)
        copied = end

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
                    and _between_statements(text, i, alone))
        if standing:
            alone.append((i, end))
        place(i, end, standing)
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
