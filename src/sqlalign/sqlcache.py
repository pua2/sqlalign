"""Every call of sqlglot's parser, and tokens computed once per distinct text.

A statement is tokenized many times on its way through: the layout reads its
tokens for source spellings, and each guard tokenizes it again. sqlglot does each
from scratch, and tokenizing is most of what parsing costs, so the same text was
tokenized about ten times.

Keyed by the text and the dialect (or tokenizer class), so a hit is exactly what
a fresh call would have returned. Tokens come back as a tuple and are read only.

Parse trees are deliberately not cached here. Callers stamp, normalize and respell
the trees they get, so a cache would have to hand out a copy, and copying a tree
costs about as much as parsing it for a text that is parsed only once or twice:
measured on a plpgsql body it was slower than not caching.

`parse` and `parse_one` are the only calls of sqlglot's parser in the package. It can
fail on a text with any exception, not only its own `ParseError` (`date_trunc(a)` in
Snowflake raises an `AttributeError` on 30.14), and these turn such a crash into a
`ParserCrash`, so it is handled wherever a parse failure is. The tokenizer needs
nothing: it raises `TokenError` for whatever goes wrong inside it.
"""
import traceback
from functools import cache, lru_cache

import sqlglot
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
                parser(sql, **{**options, key: house.__mro__[1]})
            except MemoryError:
                raise
            except Exception:
                return False
            return True
    return False


def _guard_crash(parser, sql: str, options: dict):
    try:
        return parser(sql, **options)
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


def parse(sql: str, **options) -> list:
    """`sqlglot.parse(sql, **options)`, a crash in it raised as `ParserCrash`."""
    return _guard_crash(sqlglot.parse, sql, _reading(options))


def parse_one(sql: str, **options):
    """`sqlglot.parse_one(sql, **options)`, a crash in it raised as `ParserCrash`."""
    return _guard_crash(sqlglot.parse_one, sql, _reading(options))

_SIZE = 512


@lru_cache(maxsize=_SIZE)
def tokens(sql: str, dialect) -> tuple:
    """`sqlglot.Dialect.get_or_raise(dialect).tokenize(sql)`."""
    return tuple(sqlglot.Dialect.get_or_raise(dialect).tokenize(sql))


@lru_cache(maxsize=_SIZE)
def class_tokens(sql: str, tokenizer_class) -> tuple:
    """`tokenizer_class().tokenize(sql)`: a dialect's tokenizer class, or the
    guard tokenizer built from it."""
    return tuple(tokenizer_class().tokenize(sql))


@cache
def guard_tokenizer(dialect: str):
    """The dialect's tokenizer with no COMMANDS.

    After a command keyword (`EXEC`, `CALL`, `GO`, `VACUUM`...) sqlglot hands
    the rest of the statement over as one quoteless STRING token, so the
    literals and comments inside it are not tokens at all. That is where a
    T-SQL job step's `N'...'` lives. Without commands, those words are ordinary
    tokens and everything after them is tokenized like any other SQL.
    """
    base = sqlglot.Dialect.get_or_raise(dialect).tokenizer_class

    def tokenize(self, sql: str) -> list:
        return _split_loop_variable(base.tokenize(self, sql), sql)

    return type(f"Guard{base.__name__}", (base,), {"COMMANDS": set(), "tokenize": tokenize})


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
