"""Which words of a statement are its grammar's, though a name of it is spelled like them.

A column named like a keyword shields its spelling from `keyword_case` in the whole statement
(`keywordcase.identifier_names`), and the parse alone cannot lift that: it places the names it
reads, but it also reads many a name as a keyword (`t ANTI JOIN u`, where Postgres has no such
join; `SELECT INTERVAL FROM t ORDER BY INTERVAL`). So the word is put to a test. The statement
is read again with a plain name in the word's place: where that is still a statement, and the
name is a name in it, the author's own word may be one too, and it stays as written. Where a
plain name is a syntax error (`SUM(a) x (PARTITION BY b)`, `FROM t x 5`), only the grammar's
word can stand.

The layout (`tokenguard._release`), the token guard (`tokenguard.keyword_position`) and the
recase of a kept statement (`sourcecase.recase`) all ask here, of the same text, so they agree.
"""
from __future__ import annotations

import re
from functools import cache, lru_cache

from sqlglot import exp
from sqlglot.errors import ParseError
from sqlglot.tokens import TokenType

from sqlalign import sqlcache
from sqlalign.breaks import FRAME_WORDS
from sqlalign.casing import is_builtin_function, parse_dialect
from sqlalign.keywords import KEYWORDS
from sqlalign.keywordvalues import DATA_SOURCES, ENCODINGS, FILE_FORMATS

# After one of these a word is a name or a type, whatever it is spelled like.
_NAME_AFTER = frozenset({TokenType.DOT, TokenType.PARAMETER, TokenType.COLON, TokenType.DCOLON})

# The words before `JOIN` that every dialect's documentation reserves, so none of them is the
# alias of the table before it (`FROM t LEFT JOIN u`), which a plain name there would be.
# T-SQL has no `NATURAL`.
_JOINS = frozenset({"LEFT", "RIGHT", "FULL", "INNER", "CROSS"})
_AFTER_JOINS = frozenset({"JOIN", "OUTER", "APPLY", "LATERAL", "SEMI", "ANTI"})

# The units of `INTERVAL '1' DAY` that each dialect's own documentation lists, singular only: any
# other word there may be an alias. Snowflake writes the unit inside the string.
#   postgresql.org/docs/current/datatype-datetime.html (8.5, `fields`)
#   docs.aws.amazon.com/redshift/latest/dg/r_interval_data_types.html (qualifiers)
#   docs.databricks.com/aws/en/sql/language-manual/data-types/interval-type (and `INTERVAL 1 DAY`)
INTERVAL_FIELDS = frozenset({"YEAR", "MONTH", "DAY", "HOUR", "MINUTE", "SECOND"})
_UNITS = {"postgres": INTERVAL_FIELDS, "redshift": INTERVAL_FIELDS, "databricks": INTERVAL_FIELDS}
_BARE_NUMBER = re.compile(r"'\s*-?\d+(\.\d+)?\s*'")

# A word called after one of these is a table of rows: the author's function, or a built-in's.
_TABLE_POSITION = frozenset({TokenType.FROM, TokenType.JOIN})

# The words that follow each of these as its value, in the dialects whose documentation has
# them: a plain name there is read as a value too. Where the word is a name (`MERGE INTO t USING
# delta ON`, `SELECT encode raw`) the parse places it.
_SAMPLES = frozenset({"BERNOULLI", "SYSTEM"})
_VALUE_AFTER = {
    ("redshift", "ENCODE"): ENCODINGS,
    ("redshift", "DISTSTYLE"): frozenset({"AUTO", "EVEN", "KEY", "ALL"}),
    ("databricks", "USING"): DATA_SOURCES,
    ("postgres", "TABLESAMPLE"): _SAMPLES,
    ("snowflake", "TABLESAMPLE"): _SAMPLES,
    ("tsql", "XML"): frozenset({"RAW", "AUTO", "EXPLICIT", "PATH"}),
}

# How many readings a statement gets, one or two for each kind of place a word stands in, the
# commonest places first: a fixed number, so the time stays in step with the statement's length.
# The words past that are kept.
_READINGS = 24


def placed(text: str, tokens: list, names: set[str], taken: set[int],
           dialect: str) -> frozenset[int]:
    """The offsets of the words of `text` spelled like one of `names` that only the grammar can
    have written. `tokens` are `text`'s (`tokenguard.Tok`), and `taken` the offsets where the
    parse places a name."""
    spelled = {name.casefold() for name in names}
    places: dict[tuple, list[int]] = {}
    for i, token in enumerate(tokens):
        words = token.raw.casefold().split()
        if (spelled.isdisjoint(words) or token.start in taken or token.named
                or token.prev in _NAME_AFTER
                or token.after is TokenType.DOT or not all(w.isidentifier() for w in words)):
            continue
        places.setdefault(_place(tokens, i, dialect), []).append(i)
    found = lock_words(tokens)
    if not places:
        return found
    twice = 2 * len(places) <= _READINGS
    for at in sorted(places.values(), key=len, reverse=True)[:_READINGS]:
        probes = {at[0], at[-1]} if twice else {at[0]}
        if all(_is_grammar(text, tokens, i, dialect) for i in probes):
            found |= {tokens[i].start for i in at}
    return found


def lock_words(tokens: list) -> frozenset[int]:
    """The offsets of the words after `FOR` in `FOR KEY SHARE` and `FOR NO KEY UPDATE`. No name
    can stand in either, so they are found beside no like-named word too: a statement of a `$$`
    body attempted alone does not know that the body has a variable called `key`, and must
    judge the word as the whole body does."""
    words = [_word(token) for token in tokens]
    return frozenset(
        token.start for i, word in enumerate(words) if word == "FOR"
        for lock in (("KEY", "SHARE"), ("NO", "KEY", "UPDATE"))
        if tuple(words[i + 1:i + 1 + len(lock)]) == lock
        for token in tokens[i + 1:i + 1 + len(lock)])


def _place(tokens: list, i: int, dialect: str) -> tuple:
    """What stands around the word `i`: itself, three tokens before it and two after, each
    keyword as itself and every name, number and string as its kind. Two words with the same
    of these stand in the same place of the grammar."""
    return (_word(tokens[i]),
            *(_shape(tokens[k], dialect) if 0 <= k < len(tokens) else None
              for k in range(i - 3, i + 3) if k != i))


def _word(token) -> str:
    """The word in capitals; one space in a keyword of several words (`PARTITION BY`)."""
    return " ".join(token.raw.upper().split())


def _shape(token, dialect: str) -> str:
    word = _word(token)
    if token.kind in (TokenType.STRING, TokenType.NUMBER, TokenType.IDENTIFIER):
        return token.kind.name
    if word.isidentifier() and word not in KEYWORDS[dialect]:
        return "name"
    return word


def _is_grammar(text: str, tokens: list, i: int, dialect: str) -> bool:
    """Whether no name can stand where the word `i` does."""
    if _is_known(tokens, i, dialect):
        return True
    token = tokens[i]
    called = " " in _word(token) or (                      # `PRIMARY KEY (a)` is no one's function
        token.after is TokenType.L_PAREN and token.prev not in _TABLE_POSITION
        and (i < 2 or _word(tokens[i - 2]) != "FORCESEEK")     # `FORCESEEK (ix (a))`: an index
        and is_builtin_function(token.raw, dialect))
    read = _with_a_name(text, token.start, token.start + token.span, dialect)
    return read == "grammar" or (read == "call" and called)


def _is_known(tokens: list, i: int, dialect: str) -> bool:
    """Whether the word `i` is the grammar's where a plain name could stand too, by what the
    dialect's own documentation says of it."""
    def at(k: int) -> str:
        return _word(tokens[k]) if 0 <= k < len(tokens) else ""

    word, units = at(i), _UNITS.get(dialect, frozenset())
    if word in _JOINS or (word == "NATURAL" and dialect != "tsql"):
        return at(i + 1) in _AFTER_JOINS
    if word in _VALUE_AFTER.get((dialect, at(i - 1)), ()) or (
            word in FILE_FORMATS and (at(i - 2), at(i - 1)) == ("STORED", "AS")):
        return True
    if (at(i - 1), word) in (("DELETE", "FROM"), ("INSERT", "INTO"), ("MERGE", "INTO")):
        return True
    if word in ("DELETE", "UPDATE"):                    # `REFERENCES u (a) ON DELETE CASCADE`
        return at(i - 1) == "ON" and at(i + 1) in ("CASCADE", "RESTRICT", "SET", "NO")
    if word in ("ROLLUP", "CUBE"):
        return at(i - 1) == "GROUP BY" and at(i + 1) == "("
    if word == "EXISTS":
        return (at(i - 2), at(i - 1)) == ("IF", "NOT") or (
            at(i + 1) == "(" and at(i + 2) in ("SELECT", "WITH"))
    if word in ("BOTH", "LEADING", "TRAILING"):
        return (at(i - 2), at(i - 1)) == ("TRIM", "(")
    if word == "UNBOUNDED":                             # not `x PRECEDING`, a bound by value
        return at(i + 1) in ("PRECEDING", "FOLLOWING") and (
            at(i - 1) in ("BETWEEN", "AND", *FRAME_WORDS))
    if word not in units:
        return False
    if at(i - 1) == "TO" and at(i - 2) in units:        # `YEAR TO MONTH`
        return at(i - 4) == "INTERVAL"
    return at(i - 2) == "INTERVAL" and tokens[i - 2].prev is not TokenType.DOT and (
        (dialect == "databricks" and tokens[i - 1].kind is TokenType.NUMBER)
        or _BARE_NUMBER.fullmatch(at(i - 1)) is not None
        or (at(i + 1) == "TO" and at(i + 2) in units))


@lru_cache(maxsize=1024)
def _with_a_name(text: str, start: int, end: int, dialect: str) -> str:
    """How `text` reads with a plain name in place of `text[start:end]`: `name` when it is the
    same statement with that name in it, `call` when the name is that of a function called
    there, and `grammar` when it is no statement, or another."""
    name = "plain_name"
    while name in text:
        name += "_"
    kinds = _kinds(text, dialect)
    if not kinds:
        return "name"                       # nothing is known of a text that is not read
    trees = _read(f"{text[:start]}{name}{text[end:]}", dialect)
    if trees is None or [type(t) for t in trees] != kinds:
        return "grammar"
    calls = 0
    for tree in trees:
        for node in tree.walk() if tree is not None else ():
            for value in node.args.values():
                for part in value if isinstance(value, list) else (value,):
                    if isinstance(part, str) and name in part.lower():
                        if (not isinstance(node, exp.Anonymous)
                                or isinstance(node.parent, exp.Table)):     # `ANALYZE t (a)`
                            return "name"
                        calls += 1
    return "call" if calls else "grammar"


@lru_cache(maxsize=256)
def _kinds(text: str, dialect: str) -> list[type]:
    return [type(tree) for tree in _read(text, dialect) or ()]


def _read(text: str, dialect: str) -> list | None:
    """The parse of `text`, or None when it does not parse, or only as raw text."""
    try:
        return sqlcache.parse(text, read=_strict(dialect)())
    except sqlcache.PARSE_FAILURES:
        return None


@cache
def _strict(dialect: str) -> type:
    """The house dialect, failing where sqlglot would fall back to raw text."""
    house = type(parse_dialect(dialect))

    def refuse(self) -> None:
        raise ParseError("not a statement sqlglot reads")

    parser = type(f"_Strict{house.Parser.__name__}", (house.Parser,), {"_warn_unsupported": refuse})
    return type(f"_Strict{house.__name__}", (house,),
                {"Parser": parser, "Tokenizer": house.Tokenizer})
