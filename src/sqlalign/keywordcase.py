"""Keyword casing (`Style.keyword_case`) — driven by the AST, not a word list.

House style renders every keyword, built-in function name, and type name in upper
case; a function the author wrote keeps its spelling (`sqlalign.builtins` says
which names are built-in). `lower` renders them in lower case, which is what most
published SQL style guides and the dbt ecosystem use.

**Why this is AST-driven.** The obvious implementation: lowercase any word that
appears in a keyword list: is both unsafe and incomplete:

* *Unsafe*: `COMMENT`, `END`, `FILTER`, `FORMAT`, `RANGE` and `ROWS` are all real
  column names AND tokenizer keywords. Lowercasing an identifier changes it, which
  the safety net then rejects, passing the whole file through unformatted.
* *Incomplete*: `BY`, `CAST`, `GROUP`, `ORDER`, `PRIMARY` and `KEY` are keywords
  that are NOT in sqlglot's single-word keyword set, so a list-based pass leaves
  them upper while lowering everything around them.

The parse tree already knows precisely which words are identifiers. So the rule
inverts: lowercase every bare word EXCEPT the ones the AST names as identifiers.
That is complete by construction (anything the formatter emitted that is not your
identifier is something sqlalign chose to write) and safe by construction (an
identifier is never touched, whatever it is called).

Casing never changes a string's width, so no alignment column moves.
"""
import re
from collections import deque
from typing import NamedTuple

from sqlglot import exp
from sqlglot.tokens import TokenType

from sqlalign import dateparts, grantwords, keywordvalues, spelling, sqlcache
from sqlalign.casing import LISTED_NAME, parse_dialect
from sqlalign.scan import DOLLAR_TAG, opens_body, regions, scan_rules
from sqlalign.sourcecase import (
    listed_name_spans,
    misparsed_table_names,
    raw_names,
    user_call_names,
    user_call_spans,
)

# A bare word: identifier-shaped, and UNICODE-aware on purpose. `apply` enters
# this pattern on any `ch.isalpha()`, which is true of `é`: an ASCII-only
# pattern then fails to match there and crashes the pass, which formatter's
# catch-all turns into an "internal error" passthrough for the whole statement.
# `[^\W\d]\w*` is exactly `[A-Za-z_][A-Za-z0-9_]*` over ASCII, so nothing else
# changes: it only extends the same shape to non-ASCII letters (`café` is one
# word, matching the Identifier the parse tree recorded, so it is preserved).
_WORD = re.compile(r"[^\W\d]\w*")
# A number with letters in it (`0xAbC`, `0O17`, `1E5`), which keeps its case.
_LETTERED_NUMBER = re.compile(
    r"(?:0x[0-9a-f_]*|0o[0-7_]+|0b[01_]+|\d[\d_]*(?:\.[\d_]*)?e[+-]?\d[\d_]*)\b", re.IGNORECASE)


def identifier_names(statement: str, dialect: str) -> set[str]:
    """Every identifier the parse tree knows about in `statement`.

    A dollar-quoted plpgsql body parses as one opaque string, so its identifiers
    are invisible here — the body's own statements are parsed separately and
    folded in, otherwise a variable inside a procedure would be treated as a
    keyword and lowered.

    A listed name (`casing.LISTED_NAME`) is left out: it can be spelled like any
    keyword, and `user_calls` shields it where it stands.
    """
    names: set[str] = set()
    # A GRANT read as raw text has no identifiers in its parse: its names are the
    # words that are not its own, whatever they spell like.
    for start, end, is_keyword in grantwords.classify(statement, dialect) or ():
        if not is_keyword:
            names.add(statement[start:end])
    try:
        trees = [t for t in sqlcache.parse(statement, read=parse_dialect(dialect))
                 if t is not None]
    except sqlcache.PARSE_FAILURES:
        return names

    for tree in trees:
        valued = {id(n) for n in keywordvalues.values(tree, dialect)}
        for ident in tree.find_all(exp.Identifier):
            if id(ident) in valued:         # `OUTPUT Inserted.id`: a keyword, not a name
                continue
            if LISTED_NAME in ident.meta:   # `v (null, b)` must not shield a `NOT NULL`
                continue
            # Only bare identifiers. A quoted one renders inside quotes, which
            # `apply`'s scanner never enters -- adding its text here did nothing
            # for it and immunised every KEYWORD spelled the same way, so
            # `SELECT a AS "FROM"` left the real FROM upper in a lowercase file.
            if not ident.args.get("quoted") and not dateparts.is_unit(ident, dialect):
                names.add(ident.this)
        names |= misparsed_table_names(tree, dialect)       # `ANALYZE t (a, b)`
        names |= raw_names(tree, dialect)
        for var in tree.find_all(exp.Var):                  # `datepart(Unit_Col, x)`: a name
            if (isinstance(var.this, str) and dateparts.unit_position(var, dialect)
                    and not dateparts.is_unit(var, dialect)
                    and not dateparts.extract_unit(var)):
                names.add(var.this)
        for collate in tree.find_all(exp.Collate):          # `collate Latin1_General_CI_AS`
            if isinstance(collate.expression, exp.Var) and isinstance(collate.expression.this, str):
                names.add(collate.expression.this)
        for heredoc in tree.find_all(exp.Heredoc):        # plpgsql body
            body = heredoc.this
            if isinstance(body, str):
                names |= _body_identifiers(body, dialect)[0]
    return names


def body_words(statement: str, dialect: str) -> set[str]:
    """The bare words of the clauses of `statement`'s `$$` body that the parse cannot read
    (`RAISE`, `GET DIAGNOSTICS`, `:=`, a `MERGE ... RETURNING`): any of them may be a name,
    so none is cased inside a body (`apply`'s `body_names`), and none shields a word of the
    statement outside it (the header's `AS`)."""
    words: set[str] = set()
    try:
        trees = [t for t in sqlcache.parse(statement, read=parse_dialect(dialect))
                 if t is not None]
    except sqlcache.PARSE_FAILURES:
        return words
    for tree in trees:
        for heredoc in tree.find_all(exp.Heredoc):
            if isinstance(heredoc.this, str):
                words |= _body_identifiers(heredoc.this, dialect)[1]
    return words


class UserCalls(NamedTuple):
    """The author's own function calls, as `apply` needs to find them."""

    spans: frozenset[tuple[int, int]] = frozenset()     # name offsets in the text cased,
                                                        # listed names' among them
    body_unqualified: frozenset[str] = frozenset()      # names inside `$$` bodies,
    body_qualified: frozenset[str] = frozenset()        # which have no offsets here


def user_calls(statement: str, formatted: str, dialect: str) -> UserCalls:
    """The author's own calls (see `sourcecase.user_call_names`) in `formatted`,
    the text about to be cased, and in the `$$` bodies of `statement`. The spans
    hold its listed names too (`casing.LISTED_NAME`).

    A body is one string to the parse of `formatted`, so its calls are known by
    name and shape only, where the rest are known by the offset of their name."""
    from sqlalign.plpgsql import body_clauses, strip_struct

    unqualified: set[str] = set()
    qualified: set[str] = set()
    try:
        trees = [t for t in sqlcache.parse(statement, read=parse_dialect(dialect))
                 if t is not None]
    except sqlcache.PARSE_FAILURES:
        trees = []
    for tree in trees:
        for heredoc in tree.find_all(exp.Heredoc):
            body = heredoc.this
            if not isinstance(body, str):
                continue
            for clause in body_clauses(body, dialect):
                try:
                    parsed = sqlcache.parse(
                        strip_struct(clause, dialect), read=parse_dialect(dialect))
                except sqlcache.PARSE_FAILURES:
                    continue
                for inner in parsed:
                    if inner is not None:
                        u, q = user_call_names(inner, dialect)
                        unqualified |= u
                        qualified |= q
    return UserCalls(frozenset(user_call_spans(formatted, dialect))
                     | _snowflake_name_spans(formatted, dialect)
                     | listed_name_spans(formatted, dialect),
                     frozenset(unqualified), frozenset(qualified))


_WORDLIKE = re.compile(r"[^\W\d]\w*\Z")
STAGE_PUNCT = frozenset({TokenType.SLASH, TokenType.DOT, TokenType.DASH, TokenType.MOD,
                         TokenType.TILDE, TokenType.STAR})


def _snowflake_name_spans(text: str, dialect: str) -> frozenset[tuple[int, int]]:
    """Where `text` writes a Snowflake path key (`v:Name.sub`, `v:a[1]:b`), a bind name
    (`:Bind`) or a word of a stage reference (`@Stage/Path`), as (start, end) offsets.
    Each is a name the author spelt, and is found by where it stands, never by how it
    is spelt: `v:Order` must not shield an `ORDER BY`, and a key written as a string
    is inside quotes, which the pass does not enter."""
    if dialect != "snowflake":
        return frozenset()
    try:
        tokens = sqlcache.tokens(text, dialect)
    except sqlcache.PARSE_FAILURES:
        return frozenset()
    spans: set[tuple[int, int]] = set()

    def word(i: int) -> bool:
        return i < len(tokens) and _WORDLIKE.match(text[tokens[i].start:tokens[i].end + 1]) \
            is not None

    def take(i: int) -> None:
        spans.add((tokens[i].start, tokens[i].end + 1))

    i = 0
    while i < len(tokens):
        kind = tokens[i].token_type
        if kind is TokenType.COLON and word(i + 1):
            take(i + 1)
            i += 2
            while i + 1 < len(tokens) and tokens[i].token_type is TokenType.DOT and word(i + 1):
                take(i + 1)
                i += 2
        elif (kind is TokenType.DOT and i and tokens[i - 1].token_type is TokenType.R_BRACKET
              and word(i + 1)):               # `v:a[i].b`: the key after a subscript
            take(i + 1)
            i += 2
        elif kind is getattr(TokenType, "STAGE_PATH", None):   # newer sqlglot: one token
            for found in _WORD.finditer(text, tokens[i].start, tokens[i].end + 1):
                spans.add(found.span())
            i += 1
        elif kind is TokenType.PARAMETER:
            i += 1
            while i < len(tokens) and tokens[i].start == tokens[i - 1].end + 1 and (
                    word(i) or tokens[i].token_type in STAGE_PUNCT):
                if word(i):
                    take(i)
                i += 1
        else:
            i += 1
    return frozenset(spans)


def _body_identifiers(body: str, dialect: str) -> tuple[set[str], set[str]]:
    """The identifiers of `body`'s clauses, and the bare words of the clauses that do not
    parse."""
    from sqlalign.plpgsql import body_clauses, strip_struct

    names: set[str] = set()
    unread: set[str] = set()
    for clause in body_clauses(body, dialect):
        try:
            parsed = sqlcache.parse(strip_struct(clause, dialect), read=dialect)
        except sqlcache.PARSE_FAILURES:
            # An unparseable clause (RAISE, GET DIAGNOSTICS, `:=`) contributes its
            # bare words defensively: better to leave a keyword upper than to
            # lower a variable name.
            # A type's name is not one: `Total_N INT` declares a variable, and
            # shielding `INT` left the header's `INT` upper on the first pass and
            # lower on the second.
            unread |= {word for word in _WORD.findall(clause)
                       if spelling._cast_type(word, dialect) in (
                           None, exp.DataType.Type.USERDEFINED)}
            continue
        for tree in parsed:
            if tree is None:
                continue
            for ident in tree.find_all(exp.Identifier):
                # `v INT`, a declaration, parses as `v AS INT`: the type is not a name.
                declared_type = (isinstance(ident.parent, exp.Alias)
                                 and ident.arg_key == "alias"
                                 and spelling._cast_type(ident.this, dialect) not in (
                                     None, exp.DataType.Type.USERDEFINED))
                if not ident.args.get("quoted") and not declared_type:
                    names.add(ident.this)
    return names, unread


def apply(text: str, names: set[str], case: str, dialect: str,
          calls: UserCalls | None = None,
          body_names: frozenset[str] | set[str] = frozenset()) -> str:
    """Case every bare word outside strings, quoted identifiers, comments and
    dollar-quote delimiters, leaving anything in `names` exactly as written.

    `calls` are the author's own function calls. A word is left alone only where
    one writes its name, by offset; matching the spelling would let `dbo.Left(a)`
    shield the `LEFT` of a `LEFT JOIN`, and `KEY(1)` the `key` of `primary key`.
    Inside a `$$` body only the name and shape are known: followed by `(`, and
    preceded by `.` when qualified.

    `body_names` are the words of the `$$` body's statements the layout kept as written:
    they shield a word only inside a body, so a `CREATE FUNCTION`'s own `AS` is cased even
    when a kept statement of the body has an `AS` of its own.
    """
    if case == "upper":
        return text                       # what the handlers already emit
    calls = calls or UserCalls()
    rules = scan_rules(dialect)
    out: list[str] = []
    opaque = regions(text, rules)
    i, n = 0, len(text)
    open_tags: list[str] = []            # delimiters of the `$$` bodies around the scan
    # The last code words, as many as `opens_body` reads: empty only at the start.
    said: deque[str] = deque(maxlen=3)
    while i < n:
        ch = text[i]
        if ch == "$" and rules.dollar != "bare" and (m := DOLLAR_TAG.match(text, i)):
            # (A bare `$$...$$` is not a body of SQL: a string in Snowflake, a
            # Python body in Databricks. The whole region is copied by
            # the regions below.)
            #
            # A dollar-quote delimiter is not a keyword. Its case is part of the
            # delimiter -- Postgres matches `$BODY$` against `$BODY$` and not
            # against `$body$` -- so lowering it respells the author's text, and
            # neither safety layer could object: sqlglot's `exp.Heredoc` does not
            # record the tag, and the token census emits the body's content with
            # the tag excluded. It came out silently as `$body$` at both ends
            # under `keyword_case = "lower"`, which the `dbt` preset sets.
            #
            # Only the delimiter is skipped, not the region: a `$$` body's own
            # statements are SQL and are cased like any other. That is why this
            # is checked before the regions, which would skip the whole body.
            # A dollar quote that is no body is a string, copied whole.
            end = m.end()
            if open_tags[-1:] == [m.group(0)]:
                open_tags.pop()
            elif opens_body(list(said)):
                open_tags.append(m.group(0))
            else:
                close = text.find(m.group(0), end)
                end = n if close < 0 else close + len(m.group(0))
            out.append(text[i:end])
            said.append(m.group(0))
            i = end
        elif (end := opaque.get(i)) is not None:
            # A string, quoted identifier (`"..."`, T-SQL `[...]`) or comment:
            # copied as written. A T-SQL `[Order Id]` is one Identifier, so its
            # inner words must not be cased one by one either.
            out.append(text[i:end])
            if not text.startswith(("--", "/*", "//"), i):
                said.append(ch)
            i = end
        elif ch.isdigit() and (
                i == 0 or not (text[i - 1].isalnum() or text[i - 1] in "_@#$")) and (
                number := _LETTERED_NUMBER.match(text, i)):
            out.append(number.group(0))
            said.append(number.group(0))
            i = number.end()
        elif ch.isalpha() or ch == "_":
            word = _WORD.match(text, i).group(0)
            said.append(word.upper())
            # A word right after `@` is a variable (T-SQL `@Date`): a name the
            # author spelled, not a keyword, so it keeps its case.
            out.append(word if word in names or (open_tags and word in body_names)
                       or (i, i + len(word)) in calls.spans
                       or (i > 0 and text[i - 1] == "@")
                       or _is_body_call(text, i, word, calls)
                       else word.lower())
            i += len(word)
        else:
            out.append(ch)
            if not ch.isspace():
                said.append(ch)
            i += 1
    return "".join(out)


def _is_body_call(text: str, start: int, word: str, calls: UserCalls) -> bool:
    """Whether `word`, at `start` in `text`, looks like a call to a function a
    `$$` body defines or calls: the name of one, followed by `(`."""
    end = start + len(word)
    while end < len(text) and text[end].isspace():
        end += 1
    if end >= len(text) or text[end] != "(":
        return False
    return word in (calls.body_qualified if start and text[start - 1] == "."
                    else calls.body_unqualified)
