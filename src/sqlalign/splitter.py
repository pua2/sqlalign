"""Statement splitting: the one place a file is cut into statements.

Every split here is LOSSLESS: the returned parts concatenate back to the input
byte for byte, whitespace and comments included, because a statement the
engine declines is emitted from its part verbatim, so a part that lost
a character would corrupt the passthrough.
"""
import re
from functools import cache
from typing import NamedTuple

import sqlglot

# Dollar-quote tag: bare `$$`, or `$tag$` where tag starts with a letter/underscore
# and may contain digits thereafter (e.g. `$fn1$`): matches Postgres's identifier
# rules for dollar-quote tags, which allow digits after the first character.
# Public because plpgsql.py splits the same bodies and must agree exactly.
# A dollar-quote delimiter: bare `$$` or `$tag$`. Postgres says a tag follows
# the rules for an unquoted identifier, and those are NOT ASCII-only -- `$café$`
# and `$ñ$` are legal tags. `[^\W\d]` is "a word character that is not a digit",
# which is a Unicode letter or underscore, so the leading-character rule holds
# for every alphabet rather than just the Latin one.
#
# Getting this wrong is not a cosmetic miss. A tag this does not recognise is a
# region nobody treats as opaque, so the file is cut at a `;` INSIDE the literal
# and the fragments are formatted as if they were SQL -- `<>` inside a
# `$ñ$ ... $ñ$` string came back as `!=`, changing stored data, with the
# warnings still saying "passthrough".
#
# A digit cannot lead, which is what keeps a positional parameter (`$1`, `$2`)
# from ever being read as a quote opener.
DOLLAR_TAG = re.compile(r"\$(?:[^\W\d]\w*)?\$")

_IDENT_CHARS = re.compile(r"[A-Za-z0-9_]")


# A T-SQL batch separator: a line whose entire content is `GO`, optionally with a
# repeat count. It is a client-tool directive, not SQL: sqlglot cannot parse it,
# and worse, it SWALLOWS the following statement into the GO command as a string
# literal (`GO\nSELECT 2` parses as one Command). Batches must therefore be split
# before anything is parsed.
_GO_LINE = re.compile(r"^[ \t]*GO(?:[ \t]+\d+)?[ \t]*$", re.IGNORECASE | re.MULTILINE)


def split_statements(text: str, dialect: str = "postgres") -> list[str]:
    """Split on top-level semicolons; lossless (parts concatenate to the input).

    Under T-SQL a standalone `GO` line additionally ends a batch, and is returned
    as its own part so the caller can pass it through verbatim.
    """
    if dialect != "tsql":
        return _split_on_semicolons(text, scan_rules(dialect))
    # `GO` ends a batch before anything else is decided: a routine never spans
    # one, and the SSMS header (`SET ANSI_NULLS ON` / `GO` / ...) is its own
    # batches, not the start of the procedure below it.
    parts: list[str] = []
    pos = 0
    for start, end in go_lines(text):
        parts.extend(_split_tsql_batch(text[pos:start]))
        parts.append(text[start:end])   # the GO line itself
        pos = end
    parts.extend(_split_tsql_batch(text[pos:]))
    return parts


class ScanRules(NamedTuple):
    """What opens an opaque region in a dialect, as its tokenizer defines it.

    `backslash`: `\\'` escapes a quote in an ordinary string (Redshift,
    Snowflake, Databricks). `brackets`: `[...]` quotes an identifier (T-SQL).
    `backtick`: a backtick quotes an identifier (Databricks). `dq_string`:
    `"..."` is a string, not an identifier (Databricks). `slash_comment`: `//`
    starts a line comment (Snowflake). `nested_comments`: `/* /* */ */` nests
    (not in Snowflake). `dollar`: `"tagged"` for `$$` and `$tag$` (Postgres,
    Redshift), `"bare"` for `$$` only (Snowflake: `a$x$b` is one name there;
    Databricks's function bodies, see `_PARSER_DOLLAR_BODIES`), `""` for none
    (T-SQL). `raw_strings`: `r'...'` takes no
    escapes (Databricks).
    """
    backslash: bool
    brackets: bool
    backtick: bool
    dq_string: bool
    slash_comment: bool
    nested_comments: bool
    dollar: str
    raw_strings: bool


# Dialects whose `$$ ... $$` function bodies sqlglot reads in the parser
# (`Parser._parse_heredoc`) rather than the tokenizer, so the tokenizer's
# tables do not show them: Databricks's `LANGUAGE PYTHON AS $$ ... $$`.
_PARSER_DOLLAR_BODIES = frozenset({"databricks"})


@cache
def scan_rules(dialect: str) -> ScanRules:
    """The dialect's region rules, read from sqlglot's tokenizer so the splitter
    and the parser cannot disagree about where a string, name or comment ends."""
    tok = sqlglot.Dialect.get_or_raise(dialect).tokenizer_class
    identifiers = list(tok.IDENTIFIERS)
    return ScanRules(
        backslash=backslash_escapes(dialect),
        brackets=any(isinstance(ident, tuple) and ident[0] == "[" for ident in identifiers),
        backtick="`" in identifiers,
        dq_string='"' in tok.QUOTES and '"' not in identifiers,
        slash_comment="//" in tok.COMMENTS,
        nested_comments=tok.NESTED_COMMENTS,
        dollar=("tagged" if "$" in tok.HEREDOC_STRINGS
                else "bare" if "$$" in tok.RAW_STRINGS or dialect in _PARSER_DOLLAR_BODIES
                else ""),
        raw_strings=any(isinstance(raw, tuple) and raw[0][:1] in "rR" for raw in tok.RAW_STRINGS)
        and not tok.STRING_ESCAPES_ALLOWED_IN_RAW_STRINGS,
    )


@cache
def backslash_escapes(dialect: str) -> bool:
    """Whether a backslash escapes a quote inside an ordinary `'...'` string.

    Redshift says yes and Postgres says no (standard_conforming_strings), so
    `'it\\'s'` is one string in the first and a closed string plus a stray
    quote in the second. Asked of sqlglot's tokenizer rather than listed here, so
    the splitter and the parser cannot disagree about where a string ends.
    """
    return "\\" in sqlglot.Dialect.get_or_raise(dialect).tokenizer_class.STRING_ESCAPES


def go_lines(text: str) -> list[tuple[int, int]]:
    """`(start, end)` of every T-SQL `GO` line that is not inside a string,
    quoted identifier or comment.

    SQL Agent job steps and dynamic SQL carry whole multi-batch scripts in
    `N'...'` literals, `GO` lines included. A line-anchored regex over the raw
    text cut the file there, and the blank-line rule between the fragments then
    added newlines inside the literal: changed data. The splitter and the
    safety check both ask this function, so neither can see a `GO` the other
    does not.
    """
    spans: list[tuple[int, int]] = []
    i, n = 0, len(text)
    while i < n:
        end = _region_end(text, i, scan_rules("tsql"))
        if end is not None:
            i = end
            continue
        if (i == 0 or text[i - 1] == "\n") and (match := _GO_LINE.match(text, i)):
            spans.append(match.span())
            i = match.end()
            continue
        i += 1
    return spans


# The statements that must start a T-SQL batch and run to its end: everything
# after `CREATE PROCEDURE` up to the next `GO` is the procedure, `;` or not.
# CREATE VIEW has the same rule but no `;` inside, so the plain scan already
# keeps it whole.
_ROUTINE_START = re.compile(
    r"CREATE\s+(?:OR\s+ALTER\s+)?(?:PROCEDURE|PROC|FUNCTION|TRIGGER)\b", re.IGNORECASE)


def _split_tsql_batch(batch: str) -> list[str]:
    """Split one T-SQL batch. A routine is the rest of its batch.

    That is how SQL Server reads it, and it is the only reading that does not
    need to know where the body ends: an `END` that empties a BEGIN stack is
    not it (`AS BEGIN TRY ... END TRY BEGIN CATCH ... END CATCH` has no outer
    BEGIN), and neither is any `;`. The comments above the routine stay with
    it, as they do with any statement, so `-- sqlalign: skip` covers it.
    """
    start = _routine_start(batch)
    if start is None:
        return _split_on_semicolons(batch, rules=scan_rules("tsql"))
    before = _split_on_semicolons(batch[:start], rules=scan_rules("tsql"))
    if before and not _has_semicolon(before[-1]):
        start -= len(before.pop())   # only comments: they lead the routine
    return [*before, batch[start:]]


def _routine_start(batch: str) -> int | None:
    """Where a statement opening with `CREATE PROCEDURE|FUNCTION|TRIGGER`
    starts in the batch, or None.

    Only at the start of a statement -- after the batch start or a `;`, with
    nothing but whitespace and comments between -- so `GRANT CREATE PROCEDURE`
    is not one, and neither is the phrase inside a comment or a string.
    """
    at_start = True
    i, n = 0, len(batch)
    while i < n:
        end = _region_end(batch, i, scan_rules("tsql"))
        if end is not None:
            if not batch.startswith(("--", "/*"), i):
                at_start = False   # a string or quoted name is statement text
            i = end
            continue
        ch = batch[i]
        if ch == ";":
            at_start = True
        elif not ch.isspace():
            if at_start and _ROUTINE_START.match(batch, i):
                return i
            at_start = False
        i += 1
    return None


def _has_semicolon(text: str) -> bool:
    """Whether `text` holds a `;` outside strings, quoted names and comments."""
    i, n = 0, len(text)
    while i < n:
        end = _region_end(text, i, scan_rules("tsql"))
        if end is not None:
            i = end
        elif text[i] == ";":
            return True
        else:
            i += 1
    return False


def _region_end(text: str, i: int, rules: ScanRules) -> int | None:
    """Index just past the string, quoted identifier, comment or dollar quote
    that opens at `i`, or None when nothing opaque opens there. An unterminated
    region runs to the end of the text.

    The one definition of where these regions are, so splitting on `;`, finding
    `GO` lines and finding a routine's `END` all agree. `rules` (`scan_rules`)
    says which quotes and comments the dialect has; an `E'...'` string honours
    backslash escapes in every dialect. `[` opens a quoted identifier only in
    T-SQL: elsewhere it is an array subscript or constructor, and `a[b[1]]`
    would read `]]` as an escape.
    """
    n = len(text)
    ch = text[i]
    backslash = rules.backslash
    if (rules.raw_strings and ch in "rR" and i + 1 < n and text[i + 1] in "'\""
            and not (i > 0 and _IDENT_CHARS.match(text[i - 1]))):
        # Databricks `r'C:\'`: a raw string, where a backslash escapes nothing.
        close = text.find(text[i + 1], i + 2)
        return n if close == -1 else close + 1
    if ch == "'":                          # standard or E-prefixed string
        # Only treat a preceding e/E as the E-prefix if it isn't itself the
        # tail of a longer identifier (e.g. `CASE'x'` is CASE, not E'x').
        prev2 = text[i - 2] if i > 1 else ""
        escapes = backslash or (i > 0 and text[i - 1] in "eE"
                                and not _IDENT_CHARS.match(prev2))
        i += 1
        while i < n:
            if escapes and text[i] == "\\" and i + 1 < n:
                i += 2
                continue
            if text[i] == "'" and not (i + 1 < n and text[i + 1] == "'"):
                return i + 1
            i += 2 if text[i] == "'" else 1
        return n
    if ch == '"' and rules.dq_string:      # Databricks: a string, and `\"` escapes
        i += 1
        while i < n:
            if backslash and text[i] == "\\" and i + 1 < n:
                i += 2
                continue
            if text[i] == '"' and not (i + 1 < n and text[i + 1] == '"'):
                return i + 1
            i += 2 if text[i] == '"' else 1
        return n
    if ch == '"':                          # quoted identifier
        close = text.find('"', i + 1)
        return n if close == -1 else close + 1
    if ch == "`" and rules.backtick:       # Databricks quoted identifier; `` escapes
        i += 1
        while i < n:
            if text[i] == "`":
                if i + 1 < n and text[i + 1] == "`":
                    i += 2
                    continue
                return i + 1
            i += 1
        return n
    if ch == "[" and rules.brackets:
        # T-SQL bracket-quoted identifier: [my col], and `]]` escapes a literal
        # `]` inside one. Without this a bracketed name containing a semicolon
        # (`[my;col]`) splits mid-identifier: lossless, so the file survives,
        # but every fragment then fails to parse and the file goes unformatted.
        i += 1
        while i < n:
            if text[i] == "]":
                if i + 1 < n and text[i + 1] == "]":   # ]] -> escaped
                    i += 2
                    continue
                return i + 1
            i += 1
        return n
    if text.startswith("--", i) or (rules.slash_comment and text.startswith("//", i)):
        nl = text.find("\n", i)
        return n if nl == -1 else nl
    if text.startswith("/*", i) and not rules.nested_comments:
        close = text.find("*/", i + 2)
        return n if close == -1 else close + 2
    if text.startswith("/*", i):
        depth, i = 1, i + 2
        while i < n and depth:
            if text.startswith("/*", i):
                depth, i = depth + 1, i + 2
            elif text.startswith("*/", i):
                depth, i = depth - 1, i + 2
            else:
                i += 1
        return i
    if ch == "$" and rules.dollar and (m := DOLLAR_TAG.match(text, i)) and (
            rules.dollar == "tagged" or m.group(0) == "$$"):
        tag = m.group(0)
        end = text.find(tag, m.end())
        return n if end == -1 else end + len(tag)
    return None


def _split_on_semicolons(text: str, rules: ScanRules) -> list[str]:
    parts: list[str] = []
    start = i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        opaque_end = _region_end(text, i, rules)
        if opaque_end is not None:
            i = opaque_end
        elif ch == ";":
            i += 1
            while i < n and text[i] in " \t":   # keep same-line trailer with the statement
                i += 1
            if i < n and (text.startswith("--", i)
                          or (rules.slash_comment and text.startswith("//", i))):
                nl = text.find("\n", i)
                i = n if nl == -1 else nl + 1
            parts.append(text[start:i])
            start = i
        else:
            i += 1
    if start < n:
        remainder = text[start:]
        # Trailing whitespace after the last `;` belongs to the statement before
        # it, not to a part of its own: a whitespace-only part parses to nothing
        # and would be emitted as a spurious empty statement.
        if remainder.strip() or not parts:
            parts.append(remainder)
        else:
            parts[-1] += remainder
    return parts
