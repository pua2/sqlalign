"""Scripting bodies: `DO $$ ... $$`, Snowflake Scripting and Databricks SQL scripting.

`Style.format_script_bodies` lays these out the way a plpgsql `$$` body is laid out
(`sqlalign.plpgsql`): the statements `body_indent` in from `BEGIN` and `END`,
`body_blank_lines` between the elements, every statement through the engine, and what is
not SQL cased in the author's layout. This module finds the three shapes and hands each
body to that reader; it adds no reader of its own.

* Postgres `DO [LANGUAGE plpgsql] $$ ... $$`. Any other language is not SQL and stays as
  written.
* Snowflake `EXECUTE IMMEDIATE $$ ... $$` and `CREATE PROCEDURE ... AS $$ ... $$` in
  `LANGUAGE SQL`. The `CREATE` header is kept as written, its keywords cased: sqlglot reads
  the body as one string, and the header has no layout of its own in this dialect.
* Databricks `BEGIN ... END` compound statements (`compound_statements`), at the top of a
  script and as the body of `CREATE PROCEDURE`.

Whatever the reader does not model declines the whole statement to a byte-identical
passthrough, named, as it does for a `$$` body.
"""
import re
from functools import cache
from typing import NamedTuple

import sqlglot

from sqlalign import bodycase, plpgsql, plpgsqltext, sourcecase, sqlcache
from sqlalign.casing import parse_dialect
from sqlalign.layout import Unsupported
from sqlalign.scan import regions, scan_rules, split_prefix
from sqlalign.splitter import NOT_COMPOUND, compound_words
from sqlalign.style import Style


class Shape(NamedTuple):
    """A statement cut at its body: what is written before it (through the opening
    delimiter), the body, and what follows (from the closing delimiter). The three
    concatenate to the statement."""

    header: str
    body: str
    tail: str


_LANGUAGE = r"(?:\s+LANGUAGE\s+(?:'(?P<{q}>\w+)'|(?P<{b}>\w+)))?"
_DO_HEAD = re.compile(r"DO" + _LANGUAGE.format(q="hq", b="hb") + r"\s*(?P<tag>\$(?:[^\W\d]\w*)?\$)",
                      re.IGNORECASE)
_DO_TAIL = re.compile(r"(?P<tag>\$(?:[^\W\d]\w*)?\$)" + _LANGUAGE.format(q="tq", b="tb")
                      + r"\s*(?P<semi>;?)", re.IGNORECASE)
_EXECUTE_HEAD = re.compile(r"EXECUTE\s+IMMEDIATE\s*\$\$", re.IGNORECASE)
_BARE_TAIL = re.compile(r"\$\$\s*(?P<semi>;?)")
_CREATE_PROC = re.compile(
    r"CREATE\s+(?:OR\s+REPLACE\s+)?(?:SECURE\s+)?PROCEDURE\b[^$]*?\bAS\s*\$\$",
    re.IGNORECASE | re.DOTALL)
_WORD = re.compile(r"[^\W\d]\w*")


def _split_bare(stmt: str, dialect: str) -> Shape | None:
    """`stmt` cut at its first `$$` outside strings, names and comments, and the `$$`
    after it. None when there is no pair."""
    opaque = regions(stmt, scan_rules(dialect))
    i, n = 0, len(stmt)
    while i < n:
        if stmt.startswith("$$", i):
            close = stmt.find("$$", i + 2)
            return None if close < 0 else Shape(stmt[:i + 2], stmt[i + 2:close], stmt[close:])
        end = opaque.get(i)
        i = i + 1 if end is None else end
    return None


def opens_block(body: str, dialect: str) -> bool:
    """Whether `body`, after any comments, opens with a declaration section or `BEGIN`:
    a body that is one statement (`EXECUTE IMMEDIATE $$ select 1 $$`) is not a block."""
    word = _WORD.match(body, plpgsqltext._skip_trivia(body, 0, dialect))
    return word is not None and word.group().upper() in ("DECLARE", "BEGIN")


def split(stmt: str, dialect: str) -> Shape | None:
    """`stmt` cut at the body of a scripting statement this module lays out, or None
    for any other statement. `stmt` has no leading comment and no trailing space."""
    if dialect == "postgres" and stmt[:2].upper() == "DO":
        parts = plpgsql.split_body(stmt, dialect)
        shape = Shape(*parts) if parts else None
        if shape is None or _DO_HEAD.fullmatch(shape.header) is None:
            return None
        return shape if _DO_TAIL.fullmatch(shape.tail) else None
    if dialect == "databricks":
        return _split_compound(stmt)
    if dialect == "snowflake":
        shape = _split_bare(stmt, dialect)
        if shape is None or not _BARE_TAIL.fullmatch(shape.tail):
            return None
        if _EXECUTE_HEAD.fullmatch(shape.header):
            return shape if opens_block(shape.body, dialect) else None
        if _CREATE_PROC.fullmatch(shape.header) and opens_block(shape.body, dialect):
            return shape if _sql_language(shape.header) else None
    return None


_DBX_CREATE = re.compile(r"CREATE\s+(?:OR\s+REPLACE\s+)?PROCEDURE\b", re.IGNORECASE)


def _split_compound(stmt: str) -> Shape | None:
    """A Databricks compound statement cut at its `BEGIN`: nothing before it for a
    `BEGIN ... END` of its own, the `CREATE PROCEDURE` header for a procedure's body. The
    body runs to the end of the statement, `END` and its `;` included."""
    words = compound_words(stmt, "databricks")
    begin_at = next((k for k, (word, _, depth) in enumerate(words)
                     if word == "BEGIN" and depth == 0), None)
    if begin_at is None:
        return None
    begin = words[begin_at][1]
    if begin_at + 1 < len(words) and words[begin_at + 1][0] in NOT_COMPOUND:
        return None                 # `BEGIN TRANSACTION`, `BEGIN ATOMIC`: not a compound statement
    header = stmt[:begin]
    if header.strip():
        if _DBX_CREATE.match(header) is None or not _sql_language(header):
            return None
    elif words[0][0] != "BEGIN":
        return None
    return Shape(header, stmt[begin:], "")


def _sql_language(header: str) -> bool:
    """Whether a Snowflake procedure header names `LANGUAGE SQL` or no language."""
    named = re.search(r"\bLANGUAGE\s+(\w+)", plpgsql._blank(header), re.IGNORECASE)
    return named is None or named.group(1).upper() == "SQL"


def applies(stmt: str, dialect: str) -> bool:
    """Whether `stmt` (no leading comment) is a scripting statement `split` reads."""
    return split(stmt.rstrip(), dialect) is not None


def laid_out(stmt: str, dialect: str, style, line: int):
    """`stmt` (no leading comment) with its body laid out, and the `BodyReport` of the
    statements in it. Raises `Unsupported` for a body the reader does not model."""
    core = stmt.rstrip()
    trailing = stmt[len(core):]
    shape = split(core, dialect)
    if shape is None:
        raise Unsupported("scripting: not a scripting body")
    fold = str.lower if style.keyword_case == "lower" else str.upper
    if dialect == "databricks":
        return _compound_laid_out(core, trailing, shape, dialect, style, line)
    semicolon_text = ("\n;" if style.semicolon_placement == "own_line" else ";")
    if dialect == "postgres":
        head, tail, semi = _do_frame(shape, fold)
    elif _EXECUTE_HEAD.fullmatch(shape.header):
        head, tail, semi = fold("EXECUTE IMMEDIATE") + " $$", "$$", _BARE_TAIL.fullmatch(
            shape.tail).group("semi")
    else:
        head, tail, semi = _create_frame(core, shape, dialect, style), "$$", _BARE_TAIL.fullmatch(
            shape.tail).group("semi")
    report = plpgsql.BodyReport()
    body_line = line + core.count("\n", 0, len(shape.header))
    body = plpgsql.layout_body(shape.body, dialect, style, "plpgsql", report, body_line)
    gap = "\n" * (style.body_blank_lines + 1)
    closing = tail + (semicolon_text if semi else "")
    return f"{head}{gap}{body}\n{closing}{trailing}", report


def _compound_laid_out(core: str, trailing: str, shape: Shape, dialect: str, style, line: int):
    """A Databricks compound statement: its header (a procedure's) as written with its
    keywords cased, then the block, each on rows of its own."""
    report = plpgsql.BodyReport()
    body = plpgsql.layout_body(shape.body, dialect, style, "plpgsql", report,
                               line + core.count("\n", 0, len(shape.header)))
    if not shape.header.strip():
        return body + trailing, report
    head = _create_frame(core, shape, dialect, style, " BEGIN END")
    return f"{head}{chr(10) * (style.body_blank_lines + 1)}{body}{trailing}", report


def _do_frame(shape: Shape, fold) -> tuple[str, str, str]:
    """The `DO` header and the closing line, `LANGUAGE` (which may stand on either side
    of the body) kept on the side it was written. Only plpgsql is SQL."""
    opening, closing = _DO_HEAD.fullmatch(shape.header), _DO_TAIL.fullmatch(shape.tail)
    before = opening.group("hq") or opening.group("hb")
    after = closing.group("tq") or closing.group("tb")
    if before and after:
        raise Unsupported("scripting: LANGUAGE twice")
    language = before or after
    if language and language.lower() != "plpgsql":
        raise Unsupported(f"scripting: DO language {language!r}")
    quoted = (opening.group("hq") or closing.group("tq")) is not None
    name = f"'{language}'" if quoted else language
    tag = opening.group("tag")
    if tag != closing.group("tag"):
        raise Unsupported("scripting: DO tags differ")
    head = fold("DO") + (f" {fold('LANGUAGE')} {name}" if before else "") + " " + tag
    tail = tag + (f" {fold('LANGUAGE')} {name}" if after else "")
    return head, tail, closing.group("semi")


def _create_frame(core: str, shape: Shape, dialect: str, style, body: str | None = None) -> str:
    """A `CREATE PROCEDURE` header as written, its keywords cased. `body` stands in for the
    real one when sqlglot cannot read that whole (a Databricks block with a `DECLARE`)."""
    text = core if body is None else shape.header.rstrip() + body
    try:
        house = sqlcache.parse_one(text, read=parse_dialect(dialect))
    except sqlcache.PARSE_FAILURES as exc:
        raise Unsupported("scripting: CREATE PROCEDURE header") from exc
    cased = sourcecase.recase(text, house, dialect, style.keyword_case)
    if len(cased) != len(text):
        raise Unsupported("scripting: CREATE PROCEDURE header case")
    return _header_words(cased[:len(shape.header.rstrip())],
                         str.lower if style.keyword_case == "lower" else str.upper)


# Words of a procedure header that the parse reads as names and `sourcecase` leaves as they
# were written, and that a linter reads as keywords (sqlfluff's CP01): the language `SQL`,
# `EXECUTE AS OWNER | CALLER` and `RETURNS TABLE`.
_HEADER_WORDS = re.compile(
    r"\bLANGUAGE\s+(?P<a>SQL)\b|\bEXECUTE\s+AS\s+(?:RESTRICTED\s+)?(?P<b>OWNER|CALLER)\b"
    r"|\bRETURNS\s+(?P<c>TABLE)\b", re.IGNORECASE)


def _header_words(header: str, fold) -> str:
    """`header` with those words in `fold`'s case."""
    out, at = [], 0
    for found in _HEADER_WORDS.finditer(plpgsql._blank(header)):
        group = next(name for name in "abc" if found.group(name))
        start, end = found.span(group)
        out += [header[at:start], fold(header[start:end])]
        at = end
    return "".join(out) + header[at:]


def parts_of(text: str, dialect: str) -> Shape | None:
    """The cut of a statement before or after the layout (`split`, with the leading
    comments and trailing space it expects left out)."""
    return split(split_prefix(text)[1].rstrip(), dialect)


def _several_word_keyword(raw: str) -> bool:
    """Whether the token `raw` is one keyword of several words (`group by`, `partition by`)."""
    parts = raw.split()
    return len(parts) > 1 and all(part.isidentifier() for part in parts)


_OPENING = re.compile(r"\$(?:[^\W\d]\w*)?\$\s*\Z")
_CLOSING = re.compile(r"\A\$(?:[^\W\d]\w*)?\$")


def first_change(source: str, output: str, dialect: str, identifier_case: str = "preserve",
                 as_written: list[str] = (), style: Style | None = None) -> str | None:
    """A message naming the first token `output` changes from `source` beyond letter
    case, or None. Each side is read in its three parts (header, body, tail): the
    delimiters are left out, a delimiter being a string to the tokenizer. A word may
    change case only where it is one the dialect's grammar is written in (a keyword, a
    built-in function or type, and whatever the same body in a `CREATE FUNCTION` reads
    as one, in the case `style` asks for it: `ORDER BY`, `NOT MATCHED BY
    SOURCE`, the `E` of `E'x'`), or, under `identifier_case`, where it is a name (the
    header's, and in the body as `tokenguard` judges a `$$` body's, outside the statements
    `as_written`); every other token is compared exactly."""
    from sqlalign import identifiercase
    from sqlalign.casing import is_builtin_function
    from sqlalign.keywords import KEYWORDS
    from sqlalign.tokenguard import (
        _body_facts,
        _tokens,
        body_case_check,
        body_name_check,
        index_method,
        names_by_neighbour,
        region_change,
        skipped_stretches,
    )

    a, b = parts_of(source, dialect), parts_of(output, dialect)
    if a is None or b is None:
        return "scripting: the body is no longer found in the output"
    if change := region_change(source, output, dialect,
                               style is not None and style.other_off_markers, True):
        return change
    keywords = KEYWORDS[dialect]
    # The words of the body its own grammar reads as keywords (`RAISE`, `PERFORM`, `LET`),
    # by offset in the body as written.
    positions = bodycase.plan(a.body, dialect).keywords
    skipped = skipped_stretches(a.body, dialect)
    methods = cache(lambda: _body_facts(a.body, dialect).methods)     # parses the body
    named_in_body = None
    header_names: set[int] = set()
    if identifier_case != "preserve":
        named_in_body = body_name_check(a.body, dialect, as_written)
        header_names = {at for at, _ in identifiercase.spans(source, dialect)}
    # Read only for a word the rules above it do not place: it parses the body.
    judge = cache(lambda: body_case_check(a.body, dialect, style or Style(), identifier_case))
    for x, y in ((_OPENING.sub("", a.header), _OPENING.sub("", b.header)),
                 (a.body, b.body), (_CLOSING.sub("", a.tail), _CLOSING.sub("", b.tail))):
        try:
            left, right = _tokens(x, dialect), _tokens(y, dialect)
        except sqlglot.errors.TokenError:
            return "scripting: output does not tokenize"
        for s, t in zip(left, right, strict=False):
            if s.raw == t.raw:
                continue
            word = s.raw[:1].isalpha() and s.raw.casefold() == t.raw.casefold()
            # The header is cased by `sourcecase`, which knows its own words; the body is
            # held to the grammar's.
            named = (identifier_case != "preserve" and word
                     and t.raw == identifiercase.fold(s.raw, identifier_case)
                     and (named_in_body(s) if x is a.body else s.start in header_names))
            several = dialect != "postgres" and _several_word_keyword(s.raw)
            # A name by its neighbours, or a word of a skipped statement.
            held = x is a.body and (names_by_neighbour(s)
                                    or (s.before.upper() == "USING" and index_method(s, methods()))
                                    or any(lo <= s.start < hi for lo, hi in skipped))
            if not (named or (word and not held and (x is not a.body or s.raw.upper() in keywords
                                                     or several
                                                     or is_builtin_function(s.raw, dialect)
                                                     or s.start in positions
                                                     or judge()(s, t)))):
                return f"token changed: {s.raw!r} -> {t.raw!r}"
        if len(left) != len(right):
            extra = left[len(right)] if len(left) > len(right) else right[len(left)]
            return f"token {'dropped' if len(left) > len(right) else 'added'}: {extra.raw!r}"
    return None
