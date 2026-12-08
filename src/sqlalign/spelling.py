"""The spellings sqlalign is allowed to change, derived rather than listed.

The safety net compares sqlalign's output against its input as a syntax tree.
That cannot see a rewrite sqlglot's own parser performs, because both sides go
through the same parser and collapse to the same tree: `ALTER COLUMN x TYPE
text` and `ALTER COLUMN x SET DATA TYPE text` are one node, so printing the
second for the first is invisible to `ast_equal`.

Comparing the TOKENS either side of formatting closes that. The difficulty is
that some token differences are intended — sqlalign is a formatter, and three of
its settings exist precisely to choose between spellings. Those have to be
normalized away or every formatted file would be reported as rewritten.

Everything here is asked of sqlglot rather than written down. A hand-kept list of
"allowed differences" is the shape of thing this project has now watched rot
four times: it is correct on the day it is written, silently wrong afterwards,
and wrong in the direction of hiding bugs. Deriving it means a new dialect, or a
sqlglot release that renames a type, is followed rather than disagreed with.
"""
from __future__ import annotations

import collections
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

# `AS` before a table alias is `Style.table_alias_style`, which exists to add or
# remove exactly this token. It carries no meaning of its own -- `FROM t a` and
# `FROM t AS a` are the same tree -- so it is dropped from both sides rather
# than compared.
# `;` joins it for the same reason: the formatter terminates a statement that
# arrived without one in a `LANGUAGE sql` body, so counting terminators reports
# every such statement as rewritten.
# Losing one cannot hide here: it changes where statements begin and end, and
# both the splitter and the per-statement tree comparison see that.
_OPTIONAL = frozenset({"AS", ";"})

# Spellings a setting chooses between: `!=` / `<>` is `Style.neq_style`, and
# `NUMERIC` / `DECIMAL` is `Style.decimal_style` -- but only when that setting
# asks for one of the two; under "preserve" a swap is a respelling like any
# other. Every other type spelling is compared as written: the renderer prints
# the author's (`casing.written_type`), so a respelling here is one to catch.
_NEQ_CANON = {"!=": "!=", "<>": "!="}
_DECIMAL_CANON = {"NUMERIC": "DECIMAL", "DECIMAL": "DECIMAL"}


def _canon() -> dict[str, str]:
    from sqlalign.casing import active_style
    style = active_style()
    canon = {} if style.neq_style == "preserve" else dict(_NEQ_CANON)
    if style.decimal_style != "preserve":
        canon.update(_DECIMAL_CANON)
    return canon


# The words SQL uses inside a multi-word type name the parser assembles
# (`timestamp without time zone`, `time with local time zone`); `double
# precision` and `character varying` are single tokens already. Only these may
# extend a type: sqlglot's CAST reads `int default` and `date not null` as
# types too, quietly dropping the clause, so "whatever still parses" over-reaches.
_TYPE_CONTINUATION = frozenset({"WITH", "WITHOUT", "TIME", "ZONE", "LOCAL",
                                "VARYING", "PRECISION"})
_TYPE_WORDS_MAX = 4          # `timestamp without time zone`


@functools.cache
def _cast_type(text: str, dialect: str) -> exp.DataType.Type | None:
    """The type `text` names, when all of it is one type and nothing else.

    Parsed as a cast target rather than with `DataType.build`, which reads a
    type off the front and ignores the rest: `integer from t` built as INT.
    """
    try:
        node = sqlglot.parse_one(f"CAST(x AS {text})", read=dialect)
    except sqlglot.errors.SqlglotError:
        return None
    return node.to.this if isinstance(node, exp.Cast) else None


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
    Redshift: a `'...'` literal holding a doubled quote (`'it''s'`), which its
    generator prints with a backslash (`'it\\'s'`). A value the statement writes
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
    if dialect == "redshift":
        return {text: raw for text, (raw, *more) in raws.items()
                if not more and raw.startswith("'") and "''" in raw}
    return {text: raw for text, (raw, *more) in raws.items()
            if not more and raw.startswith(_OTHER_QUOTES)}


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
            for key, text in literal_spellings(token.text, dialect).items():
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


def significant_tokens(sql: str, dialect: str) -> list[str]:
    """`sql` as the tokens that carry the author's intent.

    Case is normalized for syntax because `Style.keyword_case` chooses it,
    optional `AS` is dropped, and the two pairs a setting chooses between are
    folded together. Content -- string literals, quoted identifiers, `$$` bodies
    -- is compared as written, since nothing sqlalign does may change a byte
    inside one. What survives is what sqlalign has no licence to change.
    """
    canon = _canon()
    tokens = []
    previous = None
    for token in sqlcache.class_tokens(sql, sqlglot.Dialect.get_or_raise(dialect).tokenizer_class):
        if (token.token_type is TokenType.STRING
                and previous is TokenType.COMMAND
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
        if not word or word in _OPTIONAL:
            continue
        tokens.append(canon.get(word, word))
    return tokens
