"""Every call of sqlglot's parser, and tokens computed once per distinct text.

A statement is tokenized many times on its way through: the layout reads its
tokens for source spellings, the parse reads them, and each guard reads them again.
sqlglot does each from scratch, and tokenizing is most of what parsing costs.

One cache holds the streams. It is keyed by the text and by how the tokenizer is set
up, not by its name: two tokenizers whose settings are equal give one stream
(`_alike`), so the parse, `tokens`, `class_tokens` and, for a text with no command
keyword in it, `guard_tokens` share an entry. A hit is exactly what a fresh call would
have returned. Cached tokens are read only and come back as a tuple; the parser,
which rewrites its list and moves comments between tokens, is given copies.

Parse trees are not cached here. Callers stamp, normalize and respell the trees they
get, so a cache would have to hand out a copy, and copying a tree costs about as much
as parsing it. A caller that only reads its trees may keep the answer it drew from
them (`equality`).

`parse` and `parse_one` are the only calls of sqlglot's parser in the package. It can
fail on a text with any exception, not only its own `ParseError` (`date_trunc(a)` in
Snowflake raises an `AttributeError` on 30.14), and these turn such a crash into a
`ParserCrash`, so it is handled wherever a parse failure is. The tokenizer needs
nothing: it raises `TokenError` for whatever goes wrong inside it.
"""
import traceback
from copy import copy
from functools import cache, lru_cache

import sqlglot
from sqlglot.dialects.dialect import Dialect
from sqlglot.tokens import Token, TokenType

from sqlalign import (  # noqa: F401  (each installs a sqlglot stop on import)
    notloop,
    propertyloop,
    versioningloop,
)
from sqlalign.quotedtypes import READINGS

# What sqlglot raises to say it cannot read a text.
_OWN_ERRORS = (sqlglot.errors.ParseError, sqlglot.errors.TokenError)

# What a function builder raises on a call with the wrong number of arguments
# (`var_map(a)`, `hashbytes()`), in the parser and in the generator alike.
BUILDER_CRASHES = (IndexError, ValueError, TypeError)

# What reading a text raises when it cannot be read, for a `try` around a parse and
# the work on its trees.
PARSE_FAILURES = (*_OWN_ERRORS, *BUILDER_CRASHES)


class ParserCrash(sqlglot.errors.ParseError):
    """sqlglot's parser failed with an error that is not its own. `raised` is that
    error's class. A parse failure to every caller, told apart for its warning."""

    def __init__(self, raised: type) -> None:
        super().__init__(f"sqlglot's parser raised {raised.__name__}")
        self.raised = raised


def raised_by_sqlglot(exc: BaseException) -> bool:
    """Whether `exc` is sqlglot's and not this package's: of the frames it passed
    through, the innermost that belongs to either one is sqlglot's. A function of
    this package that sqlglot calls back (a house parser rule) is this package's, and so
    is a crash `_house_fault` marked."""
    if getattr(exc, "sqlalign_fault", False):
        return False
    names = [frame.f_globals.get("__name__", "") for frame, _ in
             traceback.walk_tb(exc.__traceback__)]
    for name in reversed(names):
        package = name.partition(".")[0]
        if package in ("sqlglot", "sqlalign"):
            return package == "sqlglot"
    return False


def _house_fault(parser, sql: str, options: dict) -> bool:
    """Whether the stock dialect reads the text a house dialect of this package crashed
    on. The crash is then this package's, however deep in sqlglot it was raised: a house
    parser can hand sqlglot a state its own rules cannot take."""
    for key in ("read", "dialect"):
        house = type(options.get(key))
        if house.__module__.partition(".")[0] == "sqlalign":
            try:
                parser(sql, **_reading_cached({**options, key: house.__mro__[1]}))
            except MemoryError:
                raise
            except Exception:
                return False
            return True
    return False


def _guard_crash(parser, sql: str, options: dict):
    try:
        return parser(sql, **_reading_cached(options))
    except (*_OWN_ERRORS, RecursionError, MemoryError):
        raise                               # a deep statement is retried, not declined here
    except Exception as exc:
        if not raised_by_sqlglot(exc):
            raise
        if _house_fault(parser, sql, options):
            exc.sqlalign_fault = True
            raise
        raise ParserCrash(type(exc)) from exc


def _reading(options: dict) -> dict:
    """`options` with a dialect named to `quotedtypes.READINGS`, which reads a quoted type
    as a name and, in T-SQL, your own calls as calls."""
    return {key: READINGS.get(value, value) if key in ("read", "dialect") else value
            for key, value in options.items()}


def _reading_cached(options: dict) -> dict:
    """`options` for sqlglot, its dialect one whose tokenizing goes through the cache.
    The dialect is a copy: the caller's may be shared."""
    options = dict(options)
    read, dialect = options.pop("read", None), options.pop("dialect", None)
    reader = copy(Dialect.get_or_raise(read or dialect))
    tokenizer_class, dialect_class = reader.tokenizer_class, type(reader)

    def tokenize(sql: str, dialect=None) -> list:
        return [Token(t.token_type, t.text, t.line, t.col, t.start, t.end, t.comments.copy())
                for t in _tokens_of(sql, tokenizer_class, dialect_class)]

    reader.tokenize = tokenize
    return {**options, "read": reader}


def parse(sql: str, **options) -> list:
    """`sqlglot.parse(sql, **options)`, a crash in it raised as `ParserCrash`."""
    return _guard_crash(sqlglot.parse, sql, _reading(options))


def parse_one(sql: str, **options):
    """`sqlglot.parse_one(sql, **options)`, a crash in it raised as `ParserCrash`."""
    return _guard_crash(sqlglot.parse_one, sql, _reading(options))

_SIZE = 512

# The escape sets of a tokenizer's settings, each of which may hold a backslash.
_ESCAPES = ("string_escapes", "byte_string_escapes", "identifier_escapes")


def _settings(tokenizer, backslash: bool) -> dict:
    """What decides the stream `tokenizer` makes: everything its scanner is built from.
    For a text with no backslash in it, what only a backslash can reach is left out:
    the sequences it may unescape, and whether it is one of the escape characters."""
    core = tokenizer._core
    found = {name: getattr(core, name) for name in type(core).__slots__
             if not name.startswith("_") and name not in ("sql", "size", "tokens")}
    if not backslash:
        if all(key.startswith("\\") for key in found["unescaped_sequences"]):
            del found["unescaped_sequences"]
        for name in _ESCAPES:
            found[name] = set(found[name]) - {"\\"}
    found["tokenize"] = type(tokenizer).tokenize
    return found


_SEEN: list = []    # (settings, backslash, tokenizer class, dialect class), one per setup


@cache
def _alike(tokenizer_class, dialect_class, backslash: bool) -> tuple:
    """The first `(tokenizer class, dialect class)` seen that is set up as this one is."""
    settings = _settings(tokenizer_class(dialect=dialect_class()), backslash)
    for seen, with_backslash, *kind in _SEEN:
        if with_backslash is backslash and seen == settings:
            return tuple(kind)
    _SEEN.append((settings, backslash, tokenizer_class, dialect_class))
    return tokenizer_class, dialect_class


@lru_cache(maxsize=_SIZE)
def _tokenized(sql: str, tokenizer_class, dialect_class) -> tuple:
    return tuple(tokenizer_class(dialect=dialect_class()).tokenize(sql))


def _tokens_of(sql: str, tokenizer_class, dialect_class) -> tuple:
    """`tokenizer_class(dialect=dialect_class()).tokenize(sql)`, once per text and setup."""
    return _tokenized(sql, *_alike(tokenizer_class, dialect_class, "\\" in sql))


@cache
def _classes(dialect: str) -> tuple:
    named = Dialect.get_or_raise(dialect)
    return named.tokenizer_class, type(named)


def tokens(sql: str, dialect) -> tuple:
    """`sqlglot.Dialect.get_or_raise(dialect).tokenize(sql)`."""
    if isinstance(dialect, str):
        return _tokens_of(sql, *_classes(dialect))
    named = Dialect.get_or_raise(dialect)
    return _tokens_of(sql, named.tokenizer_class, type(named))


def class_tokens(sql: str, tokenizer_class) -> tuple:
    """`tokenizer_class().tokenize(sql)`: a dialect's tokenizer class, or the
    guard tokenizer built from it."""
    base = tokenizer_class.__dict__.get("GUARDED")
    if base is None:
        return _tokens_of(sql, tokenizer_class, Dialect)
    return _guarded(sql, base, tokenizer_class)


@cache
def guard_tokenizer(dialect: str):
    """The dialect's tokenizer with no COMMANDS.

    After a command keyword (`EXEC`, `CALL`, `GO`, `VACUUM`...) sqlglot hands
    the rest of the statement over as one quoteless STRING token, so the
    literals and comments inside it are not tokens at all. That is where a
    T-SQL job step's `N'...'` lives. Without commands, those words are ordinary
    tokens and everything after them is tokenized like any other SQL.
    """
    base = Dialect.get_or_raise(dialect).tokenizer_class

    def tokenize(self, sql: str) -> list:
        return _split_loop_variable(base.tokenize(self, sql), sql)

    # `BYTE_STRING_ESCAPES` is named because sqlglot 30.14 resets it in a subclass that
    # does not, to `STRING_ESCAPES`, which in Postgres has no backslash.
    return type(f"Guard{base.__name__}", (base,),
                {"BYTE_STRING_ESCAPES": base.BYTE_STRING_ESCAPES, "COMMANDS": set(),
                 "GUARDED": base, "tokenize": tokenize})


@cache
def _differs_in_commands_only(guard, base, backslash: bool) -> bool:
    """Whether `guard` reads as `base` does wherever `base` meets no command."""
    mine, theirs = (_settings(cls(), backslash) for cls in (guard, base))
    for settings in (mine, theirs):
        del settings["commands"], settings["tokenize"]
    return mine == theirs


def _meets_command(found: tuple, base) -> bool:
    """Whether COMMANDS can have made the stream `found` of `base` differ from one read
    without them. The scanner of `base` takes the rest of a statement as one string at a
    command that opens the text or follows one of COMMAND_PREFIX_TOKENS, and newer sqlglot
    releases join the two words of a keyword across a comment unless the first is a
    command. The tokens either is decided by all stay in the stream."""
    return any(
        token.token_type in base.COMMANDS and (
            k == 0 or found[k - 1].token_type in base.COMMAND_PREFIX_TOKENS
            or token.comments or (k + 1 < len(found) and found[k + 1].comments))
        for k, token in enumerate(found))


@lru_cache(maxsize=_SIZE)
def _guarded(sql: str, base, guard) -> tuple:
    """`guard().tokenize(sql)`. Where COMMANDS can have made no difference to the stream
    of `base` (`_meets_command`), it is the guard's too, before `_split_loop_variable`, and
    the text is not read twice."""
    if _differs_in_commands_only(guard, base, "\\" in sql):
        try:
            found = _tokens_of(sql, base, Dialect)
        except sqlglot.errors.TokenError:
            pass                            # the guard's own reading says what it raises
        else:
            if not _meets_command(found, base):
                return tuple(_split_loop_variable(found, sql))
    return tuple(guard().tokenize(sql))


def _split_loop_variable(tokens: list, sql: str) -> list:
    """`tokens` with the `FOR TIMESTAMP` or `FOR VERSION` of a loop head as its two words.
    sqlglot reads each pair as the one token of a time travel clause, so a loop variable of
    either name was no word to the reader; the clause is followed by `AS OF` and stays."""
    out: list = []
    for i, token in enumerate(tokens):
        parts = sql[token.start:token.end + 1].split()
        after = [t.text.upper() for t in tokens[i + 1:i + 3]]
        if (len(parts) != 2 or parts[0].upper() != "FOR"
                or parts[1].upper() not in ("TIMESTAMP", "VERSION")
                or not after or not (after[0] in ("IN", ",") or (
                    after[0] == "AS" and after[1:] != ["OF"]))):
            out.append(token)
            continue
        for kind, word, start in ((TokenType.FOR, parts[0], token.start),
                                  (TokenType.VAR, parts[1], token.end + 1 - len(parts[1]))):
            out.append(Token(kind, word, token.line, token.col, start, start + len(word) - 1,
                             token.comments if kind is TokenType.FOR else []))
    return out


def guard_tokens(sql: str, dialect: str) -> tuple:
    """The tokens of `sql` as the guards read it: `guard_tokenizer`'s."""
    return class_tokens(sql, guard_tokenizer(dialect))


# Token types whose text is a name or a value, never a word the layout may recase.
EXACT_KINDS = frozenset((
    "STRING", "NATIONAL_STRING", "IDENTIFIER", "HEREDOC_STRING", "RAW_STRING", "BIT_STRING",
    "HEX_STRING", "BYTE_STRING", "UNICODE_STRING", "NUMBER"))
_VARIABLE_NAMES = frozenset(("VAR", "IDENTIFIER", "STRING"))
_STRINGS = frozenset(EXACT_KINDS - {"IDENTIFIER", "NUMBER"})


def stream(sql: str, dialect, is_word=lambda toks, k: True) -> list[tuple[str, str, str]]:
    """The statement as the tokenizer reads it: `(type, text, gap)` per token.

    `text` is the source slice, so a quote and a prefix stay (`"order"`, `B'1'`,
    `:'v'` differ from their look-alikes); a word `is_word` accepts is upper-cased,
    since the layout changes its case. `gap` is the whitespace that changes how the
    text reads: none or some after a `$` (`$1` against `$ 1`), and a newline or not
    between two adjacent strings (Postgres joins those only across a newline).
    """
    toks = [t for t in tokens(sql, dialect) if t.token_type.name != "SEMICOLON"]
    out = []
    for k, t in enumerate(toks):
        kind = t.token_type.name
        raw = sql[t.start:t.end + 1]
        gap = ""
        if k:
            before = toks[k - 1]
            between = sql[before.end + 1:t.start]
            if before.token_type.name == "PARAMETER" or (
                    before.token_type.name == "COLON" and kind in _VARIABLE_NAMES):
                # `$1`, and psql's `:v`, `:'v'`, `:"v"`: substituted only when nothing
                # separates the sign from its name (`::` is its own token, DCOLON).
                gap = "adjacent" if not between else "apart"
            elif before.token_type.name in _STRINGS and kind in _STRINGS:
                gap = "newline" if "\n" in between else "same line"
        out.append((kind, raw.upper() if kind not in EXACT_KINDS and is_word(toks, k) else raw,
                    gap))
    return out
