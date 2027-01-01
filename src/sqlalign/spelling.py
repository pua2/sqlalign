"""The spellings sqlalign is allowed to change, derived rather than listed.

The safety net compares sqlalign's output against its input as a syntax tree.
That cannot see a rewrite sqlglot's own parser performs, because both sides go
through the same parser and collapse to the same tree: `ALTER COLUMN x TYPE
text` and `ALTER COLUMN x SET DATA TYPE text` are one node, so printing the
second for the first is invisible to `ast_equal`.

Comparing the TOKENS either side of formatting closes that. The difficulty is
that letter case may differ: `keyword_case` chooses it, so case is folded and nothing
else is. Every word and punctuation mark is counted as written.

Everything here is asked of sqlglot rather than written down. A hand-kept list of
"allowed differences" is the shape of thing this project has now watched rot
four times: it is correct on the day it is written, silently wrong afterwards,
and wrong in the direction of hiding bugs. Deriving it means a new dialect, or a
sqlglot release that renames a type, is followed rather than disagreed with.
"""
from __future__ import annotations

import collections
import difflib
import functools

import sqlglot
from sqlglot import exp
from sqlglot.tokens import TokenType

from sqlalign import sqlcache

# Tokens whose text is CONTENT rather than syntax: a string literal, a quoted
# identifier, a `$$ ... $$` body. Casefolding these before comparing made the
# census blind to a change inside one -- `INTERVAL '14 days'` came back as
# `INTERVAL '14 DAYS'` and every check passed, because sqlglot normalises the
# unit to `Var(DAYS)` in the tree (so `ast_equal` cannot see it either) and the
# census had uppercased both sides. Compared byte-for-byte instead.
_VERBATIM = frozenset({TokenType.STRING, TokenType.IDENTIFIER,
                       TokenType.HEREDOC_STRING, TokenType.RAW_STRING,
                       TokenType.NATIONAL_STRING, TokenType.BYTE_STRING,
                       TokenType.HEX_STRING, TokenType.UNICODE_STRING})

# The words SQL uses inside a multi-word type name the parser assembles
# (`timestamp without time zone`, `time with local time zone`); `double
# precision` and `character varying` are single tokens already. Only these may
# extend a type: sqlglot's CAST reads `int default` and `date not null` as
# types too, quietly dropping the clause, so "whatever still parses" over-reaches.
_TYPE_CONTINUATION = frozenset({"WITH", "WITHOUT", "TIME", "ZONE", "LOCAL",
                                "VARYING", "PRECISION"})
_TYPE_WORDS_MAX = 4          # `timestamp without time zone`


# The types sqlglot's Postgres reads that PostgreSQL itself does not ship: an extension's
# (hstore, PostGIS, pgvector), as `citext` and `ltree`, which sqlglot does not read, are. They
# are names the author installed, so no case setting reaches them in any path.
POSTGRES_EXTENSION_TYPES = frozenset({
    exp.DataType.Type.HSTORE, exp.DataType.Type.GEOMETRY, exp.DataType.Type.GEOGRAPHY,
    exp.DataType.Type.VECTOR})


@functools.cache
def _cast_type(text: str, dialect: str) -> exp.DataType.Type | None:
    """The type `text` names, when all of it is one type and nothing else.

    Parsed as a cast target rather than with `DataType.build`, which reads a
    type off the front and ignores the rest: `integer from t` built as INT.
    """
    try:
        node = sqlcache.parse_one(f"CAST(x AS {text})", read=dialect)
    except sqlglot.errors.SqlglotError:
        return None
    if not isinstance(node, exp.Cast):
        return None
    if dialect == "postgres" and node.to.this in POSTGRES_EXTENSION_TYPES:
        return exp.DataType.Type.USERDEFINED       # an extension's type is a name (below)
    return node.to.this


# The tokens a T-SQL bracketed type name follows: its column's name, or `AS`
# in a cast.
_BRACKET_TYPE_AFTER = frozenset({TokenType.IDENTIFIER, TokenType.VAR, TokenType.ALIAS})


def type_spellings(sql: str, dialect: str) -> dict[exp.DataType.Type, str]:
    """How `sql` spells each type it names, keyed by the type sqlglot parses.

    sqlglot erases the spelling at parse time: `int`, `integer` and `int4` are
    one node, which every dialect's generator prints its own way (Redshift
    `INTEGER`, Postgres `INT`, T-SQL `timestamp` as `ROWVERSION`). The renderer
    puts the author's spelling back from here.

    A type starts at a type token and takes the longest run of the type-name
    words after it (`_TYPE_CONTINUATION`) that sqlglot still reads as one type,
    so `timestamp without time zone` is one spelling and `int not null` is
    `int`. A `$$` body is one token here and is left out: each statement in it
    is rendered with its own text as the source (`plpgsql._attempt`),
    so a body's `int` and a header's `integer` are not one type spelled two
    ways. A type the statement spells two ways is left out: there is no
    telling which node was which, so the generator's spelling stands and the
    token census decides what happens to it.
    """

    try:
        tokens = sqlcache.class_tokens(sql, sqlglot.Dialect.get_or_raise(dialect).tokenizer_class)
    except sqlglot.errors.TokenError:
        return {}
    found: dict[exp.DataType.Type, str] = {}
    ambiguous: set[exp.DataType.Type] = set()

    def note(kind, text):
        if kind in found and found[kind].casefold() != text.casefold():
            ambiguous.add(kind)
        found.setdefault(kind, text)

    i = 0
    while i < len(tokens):
        found_at = type_spelling_at(sql, tokens, i, dialect)
        if found_at is None:
            i += 1
            continue
        kind, text, end = found_at
        note(kind, text)
        i = end + 1
    return {kind: text for kind, text in found.items() if kind not in ambiguous}


def type_spelling_at(sql, tokens, i, dialect):
    """`(kind, spelling, last token index)` for a type that starts at token `i`
    of `sql`, or None when none does. The one reading of a type's spelling:
    `type_spellings` takes it across a statement, and the layout parse stamps
    each DataType with its own (`casing._WrittenTypesMixin`)."""
    from sqlglot.parser import Parser

    token = tokens[i]
    if (token.token_type is TokenType.IDENTIFIER and sql[token.start] == "["
            and i and tokens[i - 1].token_type in _BRACKET_TYPE_AFTER):
        # SSMS writes types bracketed, `[id] [int]`: an identifier to the
        # tokenizer, a type to the parser. Only in type position (after a
        # column name or `AS`), so a column named `[date]` is not one.
        kind = _cast_type(token.text, dialect)
        if kind in (None, exp.DataType.Type.USERDEFINED):
            return None
        return kind, sql[token.start:token.end + 1], i
    if token.token_type not in Parser.TYPE_TOKENS:
        return None
    last = i
    while (last + 1 < len(tokens) and last + 1 - i < _TYPE_WORDS_MAX
           and sql[tokens[last].end + 1:tokens[last + 1].start].isspace()
           and tokens[last + 1].text.upper() in _TYPE_CONTINUATION):
        last += 1
    for end in range(last, i - 1, -1):
        text = " ".join(sql[token.start:tokens[end].end + 1].split())
        kind = _cast_type(text, dialect)
        if kind is not None:
            return kind, text, end
    return None


# Every token type that is a string literal of some kind.
LITERAL_TOKENS = frozenset({
    TokenType.STRING, TokenType.NATIONAL_STRING, TokenType.RAW_STRING,
    TokenType.BYTE_STRING, TokenType.HEX_STRING, TokenType.BIT_STRING,
    TokenType.UNICODE_STRING})

# Quotes a generator does not reproduce: Databricks `"..."` and `r'...'`,
# Snowflake `$$...$$`. Every string prints as `'...'` from those generators.
_OTHER_QUOTES = ('"', "$", "r", "R")


def quoted_spellings(sql: str, dialect: str) -> dict[str, str]:
    """`sql`'s string literals that sqlglot's generator would respell, keyed by
    their value, each mapped to its exact source text.

    Snowflake and Databricks: a literal written in a quote other than `'`.
    Snowflake and Redshift: a `'...'` literal holding a doubled quote (`'it''s'`), which
    their generators print with a backslash (`'it\\'s'`).
    All three: a `'...'` literal holding a backslash (`'\\d+'`), a newline or a tab,
    which their generators read as an escape or print as one. A value the statement writes
    two ways (`"a"` and `'a'`, or `N'a'`) is left out: either spelling would
    respell the other. Only those three read this (`casing._HouseQuotesMixin`);
    other dialects get an empty map without a tokenizing pass.
    """
    if dialect not in ("snowflake", "databricks", "redshift"):
        return {}
    raws: dict[str, set[str]] = {}
    for token in sqlcache.tokens(sql, dialect):
        if token.token_type in LITERAL_TOKENS:
            raws.setdefault(token.text, set()).add(sql[token.start:token.end + 1])
    return {text: raw for text, (raw, *more) in raws.items()
            if not more and respells_string(dialect, raw)}


def respells_string(dialect: str, raw: str) -> bool:
    """Whether sqlglot's generator would print the string literal written `raw` otherwise:
    what `quoted_spellings` puts back."""
    if dialect in ("redshift", "snowflake", "databricks") and raw.startswith("'"):
        # A doubled quote is Databricks's to keep as it is: it may be two joined strings.
        return (dialect != "databricks" and "''" in raw) or any(c in raw for c in "\\\n\t")
    return dialect in ("snowflake", "databricks") and raw.startswith(_OTHER_QUOTES)


def literal_spellings(sql: str, dialect: str) -> dict[str, str]:
    """`sql`'s string literals, keyed by their uppercase form.

    The renderer's way back to a spelling sqlglot normalised out of the tree.
    Uppercase keys because case is the only thing that can be recovered this
    way: two literals differing by anything else are different literals, and one
    of them must not be printed for the other.

    A statement that writes one literal two ways offers neither.
    """
    spellings: dict[str, str] = {}
    ambiguous: set[str] = set()
    for token in sqlcache.class_tokens(sql, sqlglot.Dialect.get_or_raise(dialect).tokenizer_class):
        if token.token_type is TokenType.STRING:
            key = token.text.upper()
            if spellings.setdefault(key, token.text) != token.text:
                # The same literal written two ways in one statement. There is
                # no spelling to restore -- either choice respells the other --
                # so neither is offered and sqlglot's own output stands. It
                # matters here because a `$$` body is exempt from the token
                # census, so a wrong substitution inside one has nothing
                # downstream to catch it.
                ambiguous.add(key)
        elif token.token_type is TokenType.HEREDOC_STRING:
            # A `$$ ... $$` body is ONE token here, so its own literals are
            # invisible from outside it -- and the statements inside a body are
            # laid out by the same engine, through the same generator, with the
            # same spelling to lose. Descend rather than tokenize the body
            # separately: the body is part of the statement, and its literals
            # are the statement's.
            # A body sqlglot cannot tokenise (a positional `$1,$2` on 30.14)
            # offers no spellings; its statements are laid out only when they parse.
            try:
                inner = literal_spellings(token.text, dialect)
            except sqlglot.errors.TokenError:
                continue
            for key, text in inner.items():
                if spellings.setdefault(key, text) != text:
                    ambiguous.add(key)
    for key in ambiguous:
        del spellings[key]
    return spellings


def token_census(sql: str, dialect: str) -> collections.Counter:
    """`sql`'s significant tokens counted, order discarded.

    Order is deliberately not compared, and the reason is that something else
    already compares it. `ast_equal` sees any reordering that changes meaning,
    because a different order is a different tree. What it cannot see is a token
    appearing or vanishing when sqlglot's parser collapsed two spellings -- a
    dropped `ARRAY`, a dropped `ROWS`, an invented `WITH`.

    So the two checks divide the space: the tree catches what moved, the census
    catches what was added or lost. Comparing order here as well would flag
    every benign normalisation sqlglot makes -- `GROUP BY ROLLUP(a, b), c`
    printed as `GROUP BY c, ROLLUP(a, b)` is the same grouping sets, and
    `NOT x IS NULL` printed as `x IS NOT NULL` is one tree in the dialects that
    cannot tell them apart -- and a check that fires on correct output is one
    that gets turned off.
    """
    return collections.Counter(significant_tokens(sql, dialect))


# The keywords after which sqlglot hands back the rest of the statement as one STRING
# (`LOCK` does since sqlglot 30.3x: `lock table a, b` is `LOCK` and one STRING; `FETCH` is
# one in a plpgsql body: `fetch c into x`).
_COMMANDS = frozenset((TokenType.COMMAND, TokenType.EXECUTE, TokenType.LOCK, TokenType.FETCH))


def significant_tokens(sql: str, dialect: str) -> list[str]:
    """`sql` as the tokens that carry the author's intent.

    Case is normalized for syntax because `Style.keyword_case` chooses it; every
    word and punctuation mark, `AS` and `;` included, is counted. Content -- string
    literals, quoted identifiers, `$$` bodies -- is compared as written, since
    nothing sqlalign does may change a byte inside one. What survives is what
    sqlalign has no licence to change.
    """
    tokens = []
    previous = None
    for token in sqlcache.class_tokens(sql, sqlglot.Dialect.get_or_raise(dialect).tokenizer_class):
        if (token.token_type is TokenType.STRING
                and previous in _COMMANDS
                and len(token.text) < len(sql)):
            # Not a literal. After a keyword it cannot parse -- `DECLARE`, `SET`
            # -- the tokenizer stops and hands back the rest of the statement as
            # one STRING, so `declare row_count int` arrives here as the "string"
            # `row_count int`. Comparing that as content made keyword casing look
            # like a rewrite, and every procedure with a DECLARE declined.
            # Tokenizing into it keeps real literals inside verbatim.
            tokens.extend(significant_tokens(token.text, dialect))
            previous = token.token_type
            continue
        previous = token.token_type
        if token.token_type in _VERBATIM:
            tokens.append(f"{token.token_type.name}:{token.text}")
            continue
        word = token.text.strip().upper()
        if not word:
            continue
        tokens.append(word)
    return tokens


def _spelled(token: str) -> str:
    """A token as a message names it: the word itself, and for a literal or a
    quoted name its kind, since what it holds is the author's and varies."""
    kind, _, _rest = token.partition(":")
    if kind == "STRING":
        return "a string literal"
    if kind == "IDENTIFIER":
        return "a quoted name"
    if token == "{":
        return "a {fn} escape"
    return token


# The keywords that words are added after to complete them.
_COMPLETED = frozenset({"ADD", "COPY", "IN", "INSERT", "OFFSET", "ON", "SET"})
# The words a name follows when the parentheses after it are not a call's.
_NAMES_FOLLOW = frozenset({"EXISTS", "INTO", "ON", "TABLE", "WITH"})


def _is_call(x: list[str], at: int) -> bool:
    """Whether `x[at]`, the word before a `(`, is called: not `CREATE TABLE s.t (` or
    `INSERT INTO t (`."""
    start = at
    while start >= 2 and x[start - 1] == ".":
        start -= 2
    return x[at][0].isalpha() and not (start and x[start - 1] in _NAMES_FOLLOW)


def _join_before(x: list[str], at: int) -> str | None:
    """The `JOIN` or `APPLY` a condition added before `x[at]` belongs to: the nearest one
    in the same parentheses."""
    depth = 0
    for token in reversed(x[:at]):
        if token == ")":
            depth += 1
        elif token == "(":
            if not depth:
                break
            depth -= 1
        elif not depth and token in ("JOIN", "APPLY"):
            return token
    return None


# The tokens `first_respelling` compares of a longer statement.
_COMPARED = 400


def first_respelling(a: str, b: str, dialect: str) -> str:
    """What `b` spells differently from `a`, as a short name for a message: the symbol or
    word that would change (`MOD`, `^`, `TOP`, `,`), the word whose parentheses would, or
    for an addition the word it is made to (`_added_to`). "the statement" when that word
    cannot be told: a message never names a word that is not at risk. The census says THAT
    they differ; this says where."""
    x, y = significant_tokens(a, dialect), significant_tokens(b, dialect)
    # The time the matcher takes grows with the cube of the length, so a long statement is
    # compared from just before its first difference, and no further than a message needs.
    base = 0
    if max(len(x), len(y)) > _COMPARED:
        differs = next((k for k, (p, q) in enumerate(zip(x, y, strict=False)) if p != q),
                       min(len(x), len(y)))
        base = max(0, differs - _COMPARED // 10)
    near = slice(base, base + _COMPARED)
    changes = [(base + i1, x[base + i1:base + i2], y[base + j1:base + j2])
               for tag, i1, i2, j1, j2
               in difflib.SequenceMatcher(None, x[near], y[near], autojunk=False).get_opcodes()
               if tag != "equal"]
    if len(changes) > 1 and changes[-1][0] + len(changes[-1][1]) == near.stop:
        changes.pop()                  # where the comparison stops, not where they differ
    for _at, lost, _new in changes:
        symbols = [t for t in lost if not any(c.isalnum() or c == "_" for c in t)
                   and t not in {"(", ")", ",", "."}]
        if symbols:
            return _spelled(symbols[0])
        words = [t for t in lost if t[0].isalpha() or t.startswith(("STRING:", "IDENTIFIER:"))]
        if words:
            return _spelled(words[0])
    for at, lost, _new in changes:
        if lost and lost[0] not in ("(", ")"):      # a comma, a number
            return _spelled(next((t for t in lost if t[0].isalnum()), lost[0]))
        if lost and at and x[at - 1][0].isalpha():  # `varchar(10)`, `current_timestamp()`
            return _spelled(x[at - 1])
    if changes:
        at, lost, added = changes[0]
        if not lost and (word := _added_to(x, at, added)) is not None:
            return _spelled(word)
    return "the statement"


def _added_to(x: list[str], at: int, added: list[str]) -> str | None:
    """The word of `x` that the tokens `added` before `x[at]` would respell, or None
    when that cannot be told. Being the word before is not enough: in `from a join b`
    given an `ON TRUE` it is an alias, and the join is what would change."""
    following = x[at] if at < len(x) else ""
    if (added, following) in ((["CROSS"], "JOIN"), (["SET", "DATA"], "TYPE")):
        return following
    if added == ["ON", "TRUE"]:
        return _join_before(x, at)
    # `current_user()`: an empty pair after a word, which the diff may give as one token.
    empty = added[:2] == ["(", ")"] or (added == ["("] and following == ")")
    if empty and at and x[at - 1][0].isalpha():
        return x[at - 1]
    depth = 0
    for k in range(at - 1, 0, -1):             # an argument added to a call
        if x[k] == ")":
            depth += 1
        elif x[k] == "(" and depth:
            depth -= 1
        elif x[k] == "(":
            if x[k + 1:k + 2] not in (["SELECT"], ["WITH"]) and _is_call(x, k - 1):
                return x[k - 1]
            break
    k = at - 1
    while k >= 0 and x[k].isdigit():            # `OFFSET 10` given `ROWS`
        k -= 1
    # `INSERT INTO`, `ADD COLUMN`: a keyword completed by words. Not `SELECT [a]` given
    # `ARRAY`, where the bracket is what changes.
    if k >= 0 and added[0].isalpha() and following not in ("[", "{") and x[k] in _COMPLETED:
        return x[k]
    return None
