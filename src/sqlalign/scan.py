"""Where the strings, quoted names, comments and dollar quotes of a text are, under a
dialect's rules: the one reader of them, for the splitter and every module after it.

It imports nothing from sqlalign, so any module can import it at the top.
"""
import re
from collections.abc import Iterator
from dataclasses import dataclass
from functools import cache, lru_cache
from typing import NamedTuple

import sqlglot

# Dollar-quote tag: bare `$$`, or `$tag$` where tag starts with a letter/underscore
# and may contain digits thereafter (e.g. `$fn1$`): matches Postgres's identifier
# rules for dollar-quote tags, which allow digits after the first character.
# Public because every module that reads a `$$` body must agree with it exactly.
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


def opens_body(before: list[str]) -> bool:
    """Whether a dollar quote that follows the code `before` (words and signs, upper case,
    comments left out) is a body of SQL: after `AS`, `DO`, `DO LANGUAGE plpgsql` or
    `EXECUTE IMMEDIATE`, or at the start of a statement (a Snowflake block). Any other is
    a string, and nothing inside a string is cased."""
    words = " ".join(before).split()
    return (not words or words[-1] in ("AS", "DO") or words[-3:-1] == ["DO", "LANGUAGE"]
            or words[-2:] == ["EXECUTE", "IMMEDIATE"])

_IDENT_CHARS = re.compile(r"[A-Za-z0-9_]")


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

    `top`, not a region: `SELECT TOP n` is syntax (T-SQL, Snowflake, Redshift).
    """
    backslash: bool
    brackets: bool
    backtick: bool
    dq_string: bool
    slash_comment: bool
    nested_comments: bool
    dollar: str
    raw_strings: bool
    top: bool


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
        top="TOP" in tok.KEYWORDS,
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


def comment_end(text: str, i: int, *, slash: bool = False, nested: bool = True) -> int | None:
    """Where the comment opening at `i` ends, or None when none opens there. A line
    comment (`--`, and `//` with `slash`) ends at its newline; a block comment after
    its `*/`, nested ones counted with `nested`, as Postgres nests them. An unclosed
    one runs to the end of the text.
    """
    n = len(text)
    if text.startswith("--", i) or (slash and text.startswith("//", i)):
        nl = text.find("\n", i)
        return n if nl == -1 else nl
    if not text.startswith("/*", i):
        return None
    if not nested:
        close = text.find("*/", i + 2)
        return n if close == -1 else close + 2
    depth, i = 1, i + 2
    while i < n and depth:
        if text.startswith("/*", i):
            depth, i = depth + 1, i + 2
        elif text.startswith("*/", i):
            depth, i = depth - 1, i + 2
        else:
            i += 1
    return i


# Every character a region can open on: `_region_end` answers None for any other,
# so these are the only positions worth asking about.
_OPENERS = re.compile(r"""['"`\[$/-]""")
_OPENERS_RAW = re.compile(r"""['"`\[$/-]|[rR](?=['"])""")


@lru_cache(maxsize=256)
def regions(text: str, rules: ScanRules) -> dict[int, int]:
    """Where every opaque region in `text` opens, as `{start: end}`: the
    whole of `_region_end`'s answers, asked once per opening character instead
    of once per character per pass.

    Every position a region can open on is asked, including one inside another
    region, so a scan that lands anywhere gets the answer `_region_end` would
    have given it. Callers must not modify the dict.
    """
    found: dict[int, int] = {}
    for match in (_OPENERS_RAW if rules.raw_strings else _OPENERS).finditer(text):
        end = _region_end(text, match.start(), rules)
        if end is not None:
            found[match.start()] = end
    return found


def outermost(text: str, rules: ScanRules) -> Iterator[tuple[int, int]]:
    """`(start, end)` of each region of `text` that no other holds, in reading order:
    what a scan from the start of the text meets."""
    at = 0
    for start, end in regions(text, rules).items():      # ascending, as they are found
        if start >= at:
            yield start, end
            at = end


def blanked(text: str, rules: ScanRules) -> str:
    """`text` with every string, quoted name, comment and dollar quote written over with
    spaces, so only the code is left, each character at its offset."""
    out, at = [], 0
    for start, end in outermost(text, rules):
        out += [text[at:start], " " * (end - start)]
        at = end
    return "".join(out) + text[at:]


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
    end = comment_end(text, i, slash=rules.slash_comment, nested=rules.nested_comments)
    if end is not None:
        return end
    if ch == "$" and rules.dollar and (m := DOLLAR_TAG.match(text, i)) and (
            rules.dollar == "tagged" or m.group(0) == "$$"):
        tag = m.group(0)
        end = text.find(tag, m.end())
        return n if end == -1 else end + len(tag)
    return None


@dataclass(frozen=True)
class Comment:
    style: str      # "line" (`--`) | "block" (`/* */`)
    text: str       # inner text, delimiters stripped (matches sqlglot's node.comments)
    verbatim: str   # exact source form, e.g. "-- rounded for reporting"
    start: int      # source offset of the first delimiter char
    end: int        # source offset one past the comment


def scan_comments(text: str, rules: ScanRules) -> list[Comment]:
    """Every comment token in `text`, in source order, with style/text/verbatim.

    Regions are those of `regions` (under the dialect's `rules`), so
    a `--` inside a string, a quoted identifier or a dollar quote is not a
    comment here exactly when it is not one there.
    """
    out: list[Comment] = []
    for i, end in outermost(text, rules):
        # `//` opens a region only in a dialect whose tokenizer has it.
        if text.startswith(("--", "//"), i):
            out.append(Comment("line", text[i + 2:end], text[i:end], i, end))
        elif text.startswith("/*", i):
            out.append(Comment("block", text[i + 2:end - 2], text[i:end], i, end))
    return out


def leading_trivia(text: str, slash: bool = False) -> tuple[int, list[str]]:
    """Where the first token of `text` starts, and the line comments before it:
    everything ahead of that index is whitespace and comments.

    Block comments nest here under every dialect, Snowflake's included."""
    i, n = 0, len(text)
    comments: list[str] = []
    while i < n:
        if text[i] in " \t\r\n":
            i += 1
        elif (end := comment_end(text, i, slash=slash)) is not None:
            if not text.startswith("/*", i):
                comments.append(text[i:end])
            i = end
        else:
            break
    return i, comments


# `-- sqlalign: skip` passes the whole statement through byte-identical, with no
# parse and no warning. Recognised both in a statement's leading comment block
# and as a trailing same-line comment after the terminating ';' or as the note
# just before its ';'.
# Searched only in a statement's leading comments and its trailing comment, so
# `//` is a comment wherever it appears there (Snowflake).
SKIP_RE = re.compile(r"(?:--|//)\s*sqlalign:\s*skip(?!-file)", re.IGNORECASE)


def split_prefix(text: str, *, slash: bool = False) -> tuple[str, str]:
    """Split leading trivia (whitespace + full comment lines/blocks) from the body.

    The prefix is everything before the first real SQL token; it is preserved
    verbatim across formatting so leading comments and blank lines survive --
    EXCEPT the horizontal whitespace immediately before that token, which the
    layout owns and re-creates. Keeping it made formatting non-idempotent for
    any style whose first line is indented: `clause_keyword_align="river"` emits
    `  SELECT`, and re-formatting that output preserved those two columns as
    prefix and then indented the river on top of them, two columns further right
    every pass. House output starts at column 0, which is why it never showed.
    """
    i = leading_trivia(text, slash)[0]
    # Give back the indent on the first token's own line: the layout re-creates
    # it, and keeping it here would compound it on every pass.
    # A space after a block comment on the same line is not an indent: it stays.
    indent = len(text[:i]) - len(text[:i].rstrip(" \t"))
    if indent and text[:i - indent] and not text[:i - indent].endswith("\n"):
        indent = 0
    return text[:i - indent], text[i - indent:]


def split_trailing_comment(stmt: str, *, dialect: str) -> tuple[str, str]:
    """Split a trailing `; <comment>` suffix off `stmt`.

    Returns (head, suffix) where `head` runs through the terminating ';' and
    `suffix` is everything after it (whitespace + the same-line comment),
    preserved verbatim. If there is no such trailing comment, returns (stmt, "").
    Peeling the comment lets the statement body format cleanly instead of the
    comment (which parses as a stray node) tripping the safety net.

    The suffix is a `;` outside every string, quoted name and comment, then
    whitespace and `--` or `/* */` comments (`//` too where the dialect has it)
    to the end of the statement, one or more (`; /* a */ /* b */`). Found with
    this module's own scanner, so a `; -- x` inside a string literal is not one.

    A `--` comment that ends a row of code and comes directly before the `;`
    (`select a -- x\n;`) is that suffix too: it is the note the layout prints after
    the `;`, so it is laid out as one, not as a comment inside the row the `;` ends.
    Read the other way round, the row would be judged with the comment on it in one
    pass and without it, behind the `;`, in the next (#382). A comment on a row of its
    own, or one a statement continues past, stays where it is.
    """
    rules = scan_rules(dialect)
    n = len(stmt)
    i = 0
    semi = -1               # the last `;` with only whitespace and comments after it so far
    noted = False           # and whether there is such a comment
    opaque = regions(stmt, rules)
    while i < n:
        end = opaque.get(i)
        if end is not None and stmt[i] in "-/":
            noted = True
        elif stmt[i] == ";":
            semi, noted = i, False
        elif not stmt[i].isspace():
            semi = -1
        i = end or i + 1
    if semi >= 0 and noted:
        return stmt[:semi + 1], stmt[semi + 1:]
    return _note_before_terminator(stmt, rules) or (stmt, "")


def _note_before_terminator(stmt: str, rules) -> tuple[str, str] | None:
    """`(head, suffix)` when `stmt` ends in a `--` comment on a row of code, then
    the `;` and nothing else: the head ends in the `;`, the suffix is the comment
    after it and what follows the `;`."""
    comments = scan_comments(stmt, rules)
    if not comments or comments[-1].style != "line":
        return None
    note = comments[-1]
    after = stmt[note.end:].lstrip()
    if not after.startswith(";") or after[1:].strip():
        return None
    code = list(stmt[:note.start])
    for c in comments[:-1]:
        code[c.start:c.end] = " " * (c.end - c.start)
    if not "".join(code).rpartition("\n")[2].strip():
        return None
    return (stmt[:note.start].rstrip() + ";",
            " " + note.verbatim.rstrip() + after[1:])
