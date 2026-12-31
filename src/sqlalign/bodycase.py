"""Which words of a plpgsql `$$` body are keywords, read by position.

The engine lays out the queries and DML of a body as it does at the top level, and
the parse says which of their words are names. The rest of a body has no parse:
`RAISE`, `RETURN`, `:=`, `EXECUTE`, a `DECLARE`, the condition of an `IF`, the head
of a loop, and the commands (`LOCK`, `SET`, `DROP IF EXISTS` and the like) sqlglot
reads as raw text. Their words used to be cased by a list of keyword spellings, and
a table called `Comment` or a variable called `Session` became `COMMENT` and
`SESSION`. Here each statement kind has its grammar, and a word is cased only where
the grammar puts a keyword: the names, strings, numbers and variables between them
are matched and never touched. Where the grammar embeds a query or an expression,
that part is read by the parse and judged as the token guard judges any statement
(`tokenguard.region_keywords`).

A statement that fits no shape stays exactly as written, whole, so it is cased in
every keyword or in none, never in some. The layout casing the words and the token
guard allowing the change both read the same offsets, from the text as the author
wrote it, so the guard holds on its own.
"""
from __future__ import annotations

import re
from collections.abc import Mapping
from types import MappingProxyType
from typing import NamedTuple

import sqlglot
from sqlglot import exp
from sqlglot.tokens import TokenType

from sqlalign import grantwords, plpgsqltext, sqlcache, verbatimcase
from sqlalign.casing import parse_dialect
from sqlalign.keywords import COMMON, KEYWORDS
from sqlalign.splitter import split_statements


class Plan(NamedTuple):
    """The words of a body whose case may move, and the stretches the parse reads."""

    keywords: frozenset[int]                  # offsets in the body of the words to case
    engine: tuple[tuple[int, int], ...]       # statements laid out by the engine
    # Of those words, the ones that are a built-in function's name or a type's, by offset
    # (`function` or `type`); any other is a keyword.
    kinds: Mapping[int, str] = MappingProxyType({})
    # Of the keywords, the words the expression parse took for a bare name (`RETURN fetch`):
    # where the body declares that name, it is the variable.
    bare: frozenset[int] = frozenset()

    def in_engine(self, at: int) -> bool:
        return any(start <= at < end for start, end in self.engine)


_POSITIONAL = re.compile(r"\$(\d+)")
# After these, at the same bracket depth, a `GROUP BY` list is over: no later item of the
# list's could follow (`ORDER BY a, cube(2)`, `RETURNING a, cube(2)`, the next query's list).
_AFTER_GROUP_BY = frozenset({"ORDER", "ORDER BY", "RETURNING", "SELECT", "UNION", "EXCEPT",
                             "INTERSECT"})


class _NoShape(Exception):
    """The statement is none of the shapes this module knows."""


class _Word(NamedTuple):
    start: int
    end: int
    up: str
    kind: TokenType
    depth: int
    word: bool


_STRINGS = frozenset(k for k in TokenType if k.name.endswith("STRING"))
_OPENS = (TokenType.L_PAREN, TokenType.L_BRACKET)
_CLOSES = (TokenType.R_PAREN, TokenType.R_BRACKET)
_LEVELS = ("EXCEPTION", "NOTICE", "WARNING", "INFO", "LOG", "DEBUG")
_DIRECTIONS = ("NEXT", "PRIOR", "FIRST", "LAST", "ABSOLUTE", "RELATIVE", "FORWARD", "BACKWARD")
_ASSIGN = (TokenType.COLON_EQ, TokenType.EQ)


class _Reading:
    """One statement as words, and the offsets of those read as keywords."""

    def __init__(self, code: str, dialect: str) -> None:
        # A positional parameter (`$1`) is read as a name of its width: sqlglot cannot
        # tokenize `$1,$2` on every release it supports, and no keyword is made of one.
        self.code, self.dialect = _POSITIONAL.sub(r"_\1", code), dialect
        code = self.code
        self.marks: dict[int, int] = {}
        self.kinds: dict[int, str] = {}       # of the marks, those that are not keywords
        self.bare: set[int] = set()           # marks the expression parse made of a bare word
        depth, words = 0, []
        for t in sqlcache.guard_tokens(code, dialect):
            if t.token_type is TokenType.SEMICOLON:
                continue
            if t.token_type in _CLOSES:
                depth = max(depth - 1, 0)
            text = " ".join(code[t.start:t.end + 1].split())      # `GROUP\nBY`: one token
            # `$` is a name's character after its first (`v$count`); leading, it is a
            # dollar quote or T-SQL's `$action`
            name = (text[0] + text[1:].replace("$", "a")).replace("_", "a").replace(" ", "")
            words.append(_Word(t.start, t.end + 1, text.upper(), t.token_type,
                               depth, name.isalnum() and not text[0].isdigit()))
            if t.token_type in _OPENS:
                depth += 1
        self.w = words
        self.n = len(words)

    # -- one word --

    def at(self, i: int) -> str:
        return self.w[i].up if 0 <= i < self.n else ""

    def kw(self, i: int, *words: str) -> int:
        """Word `i` is a keyword (one of `words`, when named): the index after it."""
        if i >= self.n or not self.w[i].word or (words and self.w[i].up not in words):
            raise _NoShape
        self.marks[self.w[i].start] = self.w[i].end
        return i + 1

    def opt(self, i: int, *words: str) -> int:
        return self.kw(i) if self.at(i) in words and self.w[i].word else i

    def name(self, i: int) -> int:
        """One name, dotted if need be: the index after it."""
        if i >= self.n or not (self.w[i].word or self.w[i].kind is TokenType.IDENTIFIER):
            raise _NoShape
        i += 1
        while self.at(i) == "." and i + 1 < self.n:
            i += 2
        return i

    def target(self, i: int) -> int:
        """One `SELECT INTO` target: a name, or Snowflake's `:name` bind (a space after the
        colon is allowed: the engine closes it, so a comparison reads the target without)."""
        return self.name(i + 1 if i < self.n and self.w[i].kind is TokenType.COLON else i)

    def close(self, i: int) -> int:
        """The index of the bracket that closes the one opened at `i`."""
        found = next((k for k in range(i + 1, self.n) if self.w[k].kind is TokenType.R_BRACKET
                      and self.w[k].depth == self.w[i].depth), None)
        if found is None:
            raise _NoShape
        return found

    def element(self, i: int) -> int:
        """One `INTO` target of a statement the engine does not lay out (`EXECUTE`, `FETCH`):
        a `target` with the subscripts and fields of an array element or a record's
        (`arr[1]`, `rec.f[2]`)."""
        i = self.target(i)
        while i < self.n and self.w[i].kind is TokenType.L_BRACKET:
            i = self.close(i) + 1
            if self.at(i) == "." and i + 1 < self.n:
                i = self.name(i + 1)
        return i

    def names(self, i: int, stop: int, *, targets: bool = False) -> int:
        """A comma list of names (`targets`: of `INTO` targets) ending at `stop`."""
        while True:
            i = self.element(i) if targets else self.name(i)
            if i < stop and self.w[i].kind is TokenType.COMMA:
                i += 1
                continue
            break
        if i != stop:
            raise _NoShape
        return i

    def find(self, lo: int, hi: int, *words: str) -> int | None:
        """The first word of `words` between `lo` and `hi`, outside brackets."""
        return next((i for i in range(lo, hi)
                     if self.w[i].up in words and self.w[i].depth == 0 and self.w[i].word), None)

    def end(self, i: int) -> int:
        return self.w[i].start

    # -- a query or an expression inside the statement --

    def expr(self, lo: int, hi: int, *, query: bool = False,
             blank: tuple[int, int] | None = None, prefix: str | None = None) -> None:
        """Tokens `lo` to `hi` are an expression (`query`: a whole query) the parse
        reads; its keywords are marked. `blank` is a span of the statement left out
        of what is parsed (the `INTO` target of a `SELECT INTO`)."""
        if lo >= hi:
            raise _NoShape
        self.chars(self.w[lo].start, self.w[hi - 1].end, query=query, blank=blank, prefix=prefix)

    def chars(self, start: int, end: int, *, query: bool = False,
              blank: tuple[int, int] | None = None, prefix: str | None = None) -> None:
        from sqlalign import tokenguard  # lazy: breaks the import cycle

        text = self.code[start:end]
        if blank is not None:
            text = (text[:blank[0] - start] + " " * (blank[1] - blank[0])
                    + text[blank[1] - start:])
        if prefix is None:
            prefix = "" if query else "select "
        # sqlglot reads `cube` and `rollup` before a bracket as the words of a `GROUP BY` and
        # cannot parse a call of that name, so a call is read under a stand-in of its width.
        groupings, calls = self.grouping_named(start, end)
        for at, stop in calls.items():
            text = text[:at - start] + "_" * (stop - at) + text[stop - start:]
        try:
            trees = [t for t in sqlcache.parse(prefix + text, read=parse_dialect(self.dialect))
                     if t is not None]
            if len(trees) != 1 or trees[0].find(exp.Command) is not None:
                raise _NoShape
            seen = self.code if blank is None else (
                self.code[:blank[0]] + " " * (blank[1] - blank[0]) + self.code[blank[1]:])
            found = tokenguard.region_keywords(seen, start, end, trees[0],
                                               start - len(prefix), self.dialect)
        except sqlcache.PARSE_FAILURES as exc:
            raise _NoShape from exc
        found = {at: kind for at, kind in found.items() if at not in calls}
        if calls:       # the parse of a stand-in may miss one (`DISTINCT cube(a)`)
            found.update(dict.fromkeys(groupings, "keyword"))
        spans = {w.start: w.end for w in self.w if w.start in found}
        self.marks.update(spans)
        self.kinds.update({at: kind for at, kind in found.items()
                           if at in spans and kind != "keyword"})
        shift = start - len(prefix)
        named = {i.meta["start"] + shift for i in trees[0].find_all(exp.Identifier)
                 if "start" in i.meta}
        self.bare.update(at for at, kind in found.items()
                         if at in spans and kind == "keyword"
                         and (at in named or self.code[at:spans[at]].upper() == "FETCH"))

    def grouping_named(self, start: int, end: int) -> tuple[list[int], dict[int, int]]:
        """The words `cube` and `rollup` before a bracket, between `start` and `end`: where
        `GROUP BY`'s own start, and the start and end of those that call a function. One is
        `GROUP BY`'s own where it opens an item of that list, `GROUPING SETS` included."""
        groupings: list[int] = []
        calls: dict[int, int] = {}
        grouping = [False]      # per open bracket: whether it holds a `GROUP BY` list
        words = [w for w in self.w if start <= w.start < end]
        before = opener = ""    # the word before, and the one before that
        for k, w in enumerate(words):
            up = w.up
            if up in ("(", "["):
                grouping.append(grouping[-1] and before == "GROUPING SETS")
            elif up in (")", "]"):
                if len(grouping) > 1:
                    grouping.pop()
            elif w.word and up == "GROUP BY":
                grouping[-1] = True
            elif w.word and up in _AFTER_GROUP_BY and before != ".":
                grouping[-1] = False
            elif (w.word and up in ("CUBE", "ROLLUP") and k + 1 < len(words)
                  and words[k + 1].up == "("):
                item = grouping[-1] and (before in ("GROUP BY", ",", "(") or (
                    before in ("ALL", "DISTINCT") and opener == "GROUP BY"))
                if item:
                    groupings.append(w.start)
                else:
                    calls[w.start] = w.end
            before, opener = up, before
        return groupings, calls

    def spans(self) -> list[tuple[int, int]]:
        return sorted(self.marks.items())


# ---- the statements read word by word ----

def _raise(r: _Reading) -> None:
    i = r.opt(r.kw(0, "RAISE"), *_LEVELS)
    using = r.find(i, r.n, "USING")
    stop = r.n if using is None else using
    if i < stop:
        if r.w[i].kind in _STRINGS:
            r.expr(i, stop)
        elif r.at(i) == "SQLSTATE" and i + 2 == stop and r.w[i + 1].kind in _STRINGS:
            r.kw(i)
        elif i + 1 != stop:
            raise _NoShape
        else:
            r.name(i)                                   # a condition name
    if using is not None:
        r.kw(using)
        i = using + 1
        while True:
            comma = next((k for k in range(i, r.n)
                          if r.w[k].kind is TokenType.COMMA and r.w[k].depth == 0), r.n)
            if r.at(i + 1) not in ("=", ":="):
                raise _NoShape
            r.kw(i)
            r.expr(i + 2, comma)
            if comma >= r.n:
                break
            i = comma + 1


def _return(r: _Reading) -> None:
    i = r.kw(0, "RETURN")
    if i >= r.n:
        return
    if r.at(i) == "NEXT":
        i = r.kw(i)
        if i < r.n:
            r.expr(i, r.n)
    elif r.at(i) == "QUERY":
        i = r.kw(i)
        if r.at(i) == "EXECUTE":
            _execute_rest(r, r.kw(i))
        else:
            r.expr(i, r.n, query=True)
    else:
        r.expr(i, r.n)


def _execute(r: _Reading) -> None:
    i = r.kw(0, "EXECUTE")
    if r.at(i) == "IMMEDIATE" and _runs_immediately(r, i + 1):
        i = r.kw(i)
    _execute_rest(r, i)


def _runs_immediately(r: _Reading, i: int) -> bool:
    """Whether the `IMMEDIATE` before word `i` is the keyword of `EXECUTE IMMEDIATE`. The
    scripting dialects have no other `EXECUTE`; in plpgsql `immediate` is a variable unless
    a string follows it."""
    if i >= r.n:
        return False
    if r.dialect in _SCRIPT_HANDLERS:
        return r.at(i) not in ("INTO", "USING")
    return r.w[i].kind in _STRINGS


def _execute_rest(r: _Reading, i: int) -> None:
    """`expr [INTO [STRICT] targets] [USING exprs]`, the clauses in either order."""
    marks = sorted((k, r.w[k].up) for k in range(i, r.n)
                   if r.w[k].up in ("INTO", "USING") and r.w[k].depth == 0 and r.w[k].word)
    r.expr(i, marks[0][0] if marks else r.n)
    for at, (k, word) in enumerate(marks):
        stop = marks[at + 1][0] if at + 1 < len(marks) else r.n
        j = r.kw(k)
        if word == "INTO":
            r.names(r.opt(j, "STRICT"), stop, targets=True)
        else:
            r.expr(j, stop)


def _exit(r: _Reading) -> None:
    i = r.kw(0, "EXIT", "CONTINUE")
    if i < r.n and r.at(i) != "WHEN":
        i = r.name(i)
    if i < r.n:
        r.expr(r.kw(i, "WHEN"), r.n)


def _assert(r: _Reading) -> None:
    r.expr(r.kw(0, "ASSERT"), r.n)


def _null(r: _Reading) -> None:
    if r.kw(0, "NULL") != r.n:
        raise _NoShape


def _perform(r: _Reading) -> None:
    r.expr(r.kw(0, "PERFORM"), r.n)


def _call(r: _Reading) -> None:
    r.expr(r.kw(0, "CALL"), r.n)


def _open(r: _Reading) -> None:
    i = r.name(r.kw(0, "OPEN"))
    i = r.opt(i, "NO")
    i = r.opt(i, "SCROLL")
    if r.at(i) == "FOR":
        i = r.kw(i)
        if r.at(i) == "EXECUTE":
            _execute_rest(r, r.kw(i))
        else:
            _query_into(r, i)
    elif i < r.n:
        r.expr(i, r.n)                                 # a bound cursor's arguments


def _fetch(r: _Reading) -> None:
    i = r.kw(0, "FETCH", "MOVE")
    if r.at(i) in _DIRECTIONS:
        i = r.kw(i)
        if r.at(i) == "ALL":
            i = r.kw(i)
        elif i < r.n and r.w[i].kind is TokenType.DASH:
            i += 2 if i + 1 < r.n and r.w[i + 1].kind is TokenType.NUMBER else 1
        elif i < r.n and r.w[i].kind is TokenType.NUMBER:
            i += 1
    i = r.opt(i, "FROM", "IN")
    i = r.name(i)
    if i < r.n:
        r.names(r.kw(i, "INTO"), r.n, targets=True)


def _transaction(r: _Reading) -> None:
    """`SAVEPOINT name`, `RELEASE [SAVEPOINT] name`, and `ROLLBACK` or `COMMIT` with a
    `WORK`, a `TO SAVEPOINT` or an `AND [NO] CHAIN`."""
    word = r.at(0)
    i = r.kw(0, "SAVEPOINT", "RELEASE", "ROLLBACK", "COMMIT")
    if word == "SAVEPOINT":
        i = r.name(i)
    elif word == "RELEASE":
        i = r.name(r.opt(i, "SAVEPOINT"))
    else:
        i = r.opt(i, "WORK", "TRANSACTION", "TRAN")
        if r.at(i) == "AND":
            i = r.kw(r.opt(r.kw(i), "NO"), "CHAIN")
        elif word == "ROLLBACK" and i < r.n:
            i = r.name(r.opt(r.kw(i, "TO"), "SAVEPOINT"))
    if i != r.n:
        raise _NoShape


def _diagnostics(r: _Reading) -> None:
    i = r.opt(r.kw(0, "GET"), "CURRENT", "STACKED")
    i = r.kw(i, "DIAGNOSTICS")
    while True:
        i = r.name(i)
        if r.at(i) not in ("=", ":="):
            raise _NoShape
        i = r.kw(i + 1)
        if i < r.n and r.w[i].kind is TokenType.COMMA:
            i += 1
            continue
        break
    if i != r.n:
        raise _NoShape


def _query(r: _Reading) -> None:
    """A query or DML the engine did not take (`SELECT ... INTO v`): the parse reads
    all of it but the `INTO` target."""
    _query_into(r, 0)


def _query_into(r: _Reading, lo: int) -> None:
    into = next((k for k in range(lo, r.n)
                 if r.w[k].up == "INTO" and r.w[k].depth == 0 and r.w[k].word
                 and r.at(k - 1) not in ("INSERT", "MERGE")), None)
    if into is None:
        r.expr(lo, r.n, query=True)
        return
    j = r.opt(into + 1, "STRICT")
    stop = r.target(j)
    while r.at(stop) == ",":
        stop = r.target(stop + 1)
    r.kw(into)
    r.expr(lo, r.n, query=True, blank=(r.w[into].start, r.w[stop - 1].end))


def _assignment(r: _Reading) -> None:
    """`target := expression`, the target made of names, dots and subscripts."""
    k = next((i for i in range(1, r.n) if r.w[i].kind in _ASSIGN and r.w[i].depth == 0), None)
    if k is None or (not r.w[0].word and r.w[0].kind is not TokenType.IDENTIFIER):
        raise _NoShape
    i = r.name(0)
    while i < k:
        if r.w[i].kind is TokenType.L_BRACKET:
            i = r.close(i) + 1
        elif r.at(i) == ".":
            i = r.name(i + 1)
        else:
            raise _NoShape
    if i != k:
        raise _NoShape
    r.expr(k + 1, r.n)


def _value_tail(r: _Reading, i: int) -> None:
    """The type and the value of a variable: `[type] [{:= | = | DEFAULT} value]` from word
    `i`, a type the dialect ships cased whole (`_declared_type`)."""
    stop = next((k for k in range(i, r.n)
                 if r.w[k].depth == 0 and (r.w[k].kind in _ASSIGN or r.at(k) == "DEFAULT")), r.n)
    if stop > i:
        _declared_type(r, i, stop, frozenset())
    if stop < r.n:
        if r.w[stop].kind in _ASSIGN:
            r.expr(stop + 1, r.n)
        else:
            r.expr(r.kw(stop, "DEFAULT"), r.n)
    elif stop == i:
        raise _NoShape


_CURSOR_OPTIONS = ("BINARY", "ASENSITIVE", "INSENSITIVE", "NO", "SCROLL")


def _cursor_word(r: _Reading, i: int) -> int | None:
    """The `CURSOR` of a cursor declaration whose name ends before word `i`, or None.
    It follows the name and the cursor's options only: further on, in a value, `cursor`
    is a name."""
    k = i
    while r.at(k) in _CURSOR_OPTIONS:
        k += 1
    return k if r.at(k) == "CURSOR" and r.at(k + 1) in ("(", "FOR", "IS") else None


def _cursor(r: _Reading, i: int, k: int) -> None:
    """`[[NO] SCROLL] CURSOR [(name type, ...)] {FOR | IS} {query | name}` from word `i`,
    `CURSOR` being word `k`. A name alone is a Snowflake result set."""
    if r.opt(r.opt(i, "NO"), "SCROLL") != k:
        raise _NoShape
    j = r.kw(k)
    if r.at(j) == "(":
        level = r.w[j].depth
        shut = next((x for x in range(j + 1, r.n)
                     if r.w[x].kind is TokenType.R_PAREN and r.w[x].depth == level), None)
        if shut is None:
            raise _NoShape
        commas = [x for x in range(j + 1, shut)
                  if r.w[x].kind is TokenType.COMMA and r.w[x].depth == level + 1]
        for lo, hi in zip([j, *commas], [*commas, shut], strict=True):
            _declared_type(r, r.name(lo + 1), hi, frozenset())
        j = shut + 1
    r.expr(r.kw(j, "FOR", "IS"), r.n, query=True)    # a result set's name has no keyword


def _let(r: _Reading) -> None:
    """Snowflake `LET name := value`, `LET name type {DEFAULT | :=} value` and `LET name
    CURSOR FOR ...`. A result set is not read and the statement stays as written."""
    i = r.name(r.kw(0, "LET"))
    k = _cursor_word(r, i)
    if k is None:
        _value_tail(r, i)
    else:
        _cursor(r, i, k)


def _declare_variable(r: _Reading) -> None:
    """Databricks `DECLARE [OR REPLACE] [VARIABLE] name [type] [DEFAULT value]` and
    `DECLARE name CURSOR FOR query`."""
    i = r.kw(0, "DECLARE")
    if r.at(i) == "OR":
        i = r.kw(r.kw(i), "REPLACE")
    i = r.name(r.opt(i, "VARIABLE", "VAR"))
    k = _cursor_word(r, i)
    if k is None:
        _value_tail(r, i)
    else:
        _cursor(r, i, k)


def _set_variable(r: _Reading) -> None:
    """Databricks `SET [VAR | VARIABLE] name = value`."""
    i = r.name(r.opt(r.kw(0, "SET"), "VAR", "VARIABLE"))
    if i >= r.n or r.w[i].kind is not TokenType.EQ:
        raise _NoShape
    r.expr(i + 1, r.n)


def _leave(r: _Reading) -> None:
    """Snowflake `BREAK [label]`; Databricks `LEAVE label` and `ITERATE label`."""
    i = r.kw(0, "BREAK", "LEAVE", "ITERATE")
    if i < r.n:
        i = r.name(i)
    if i != r.n or (r.at(0) != "BREAK" and r.n == 1):
        raise _NoShape


def _cancel(r: _Reading) -> None:
    """Snowflake `CANCEL name` (a result set) and Databricks `RESIGNAL`, alone."""
    i = r.kw(0, "CANCEL", "RESIGNAL")
    if (r.at(0) == "CANCEL") != (i < r.n) or (i < r.n and r.name(i) != r.n):
        raise _NoShape


# The statements of a scripting dialect that no other has: read only there, so a variable a
# plpgsql body names `let` or `set` is still an assignment.
_SCRIPT_HANDLERS = {
    "snowflake": {"LET": _let, "BREAK": _leave, "CANCEL": _cancel},
    "databricks": {"DECLARE": _declare_variable, "SET": _set_variable, "LEAVE": _leave,
                   "ITERATE": _leave, "RESIGNAL": _cancel},
}

_HANDLERS = {
    "RAISE": _raise, "RETURN": _return, "EXECUTE": _execute, "EXIT": _exit, "CONTINUE": _exit,
    "ASSERT": _assert, "NULL": _null, "PERFORM": _perform, "CALL": _call, "OPEN": _open,
    "FETCH": _fetch, "MOVE": _fetch, "SAVEPOINT": _transaction, "RELEASE": _transaction,
    "ROLLBACK": _transaction, "COMMIT": _transaction, "GET": _diagnostics, "SELECT": _query,
    "INSERT": _query, "UPDATE": _query, "DELETE": _query, "WITH": _query, "MERGE": _query,
    "VALUES": _query,
}

# ---- the commands sqlglot reads as raw text ----

_S, _NAME, _NAMES = verbatimcase._S, verbatimcase._NAME, verbatimcase._NAMES
_END, _STRING, _NUMBER = verbatimcase._END, verbatimcase._STRING, verbatimcase._NUMBER
_VALUE = rf"(?:{_STRING}|{_NUMBER}|{_NAME})"
_SHAPES = tuple(re.compile(p, re.IGNORECASE | re.DOTALL) for p in (
    # SET [LOCAL | SESSION] ROLE name | NONE ; SET [LOCAL | SESSION] name { TO | = } values
    rf"(?P<k1>SET){_S}(?:(?P<k2>LOCAL|SESSION){_S})?(?P<k3>ROLE){_S}(?:(?P<k4>NONE)|{_NAME}|{_STRING}){_END}",
    rf"(?P<k1>SET){_S}(?:(?P<k2>LOCAL|SESSION){_S})?{_NAME}(?:{_S}(?P<k3>TO)(?:{_S}|(?=')|(?=\d))|\s*=\s*)"
    rf"(?:(?P<k4>DEFAULT)|{_VALUE}(?:\s*,\s*{_VALUE})*){_END}",
    # ANALYZE [VERBOSE] [name [(columns)]]
    rf"(?P<k1>ANALYZE|ANALYSE)(?:{_S}(?P<k2>VERBOSE))?(?:{_S}{_NAME}(?:\s*\(\s*{_NAMES}\s*\))?)?{_END}",
    # NOTIFY name [, 'payload'] ; UNLISTEN name | *
    rf"(?P<k1>NOTIFY){_S}{_NAME}(?:\s*,\s*{_STRING})?{_END}",
    rf"(?P<k1>UNLISTEN){_S}(?:{_NAME}|\*){_END}",
    # DROP kind [CONCURRENTLY] [IF EXISTS] names [CASCADE | RESTRICT]
    rf"(?P<k1>DROP){_S}(?P<k2>(?:TEMP|TEMPORARY){_S}TABLE|MATERIALIZED{_S}VIEW|FOREIGN{_S}TABLE"
    rf"|TABLE|VIEW|INDEX|SCHEMA|SEQUENCE|TYPE|DOMAIN|EXTENSION|ROLE|USER|GROUP|DATABASE){_S}"
    rf"(?:(?P<k3>CONCURRENTLY){_S})?(?:(?P<k4>IF{_S}EXISTS){_S})?{_NAMES}"
    rf"(?:{_S}(?P<k5>CASCADE|RESTRICT))?{_END}",
    # TRUNCATE [TABLE] [ONLY] names [RESTART | CONTINUE IDENTITY] [CASCADE | RESTRICT]
    rf"(?P<k1>TRUNCATE){_S}(?:(?P<k2>TABLE){_S})?(?:(?P<k3>ONLY){_S})?{_NAMES}"
    rf"(?:{_S}(?P<k4>RESTART|CONTINUE){_S}(?P<k5>IDENTITY))?(?:{_S}(?P<k6>CASCADE|RESTRICT))?{_END}",
    # CREATE EXTENSION [IF NOT EXISTS] name [WITH] [SCHEMA name] [VERSION v] [CASCADE]
    rf"(?P<k1>CREATE){_S}(?P<k2>EXTENSION){_S}(?:(?P<k3>IF{_S}NOT{_S}EXISTS){_S})?{_NAME}"
    rf"(?:{_S}(?P<k4>WITH)(?![\w$]))?(?:{_S}(?P<k5>SCHEMA){_S}{_NAME})?"
    rf"(?:{_S}(?P<k6>VERSION){_S}{_VALUE})?(?:{_S}(?P<k7>CASCADE))?{_END}",
    # ALTER EXTENSION name UPDATE [TO v]
    rf"(?P<k1>ALTER){_S}(?P<k2>EXTENSION){_S}{_NAME}{_S}(?P<k3>UPDATE)"
    rf"(?:{_S}(?P<k4>TO){_S}{_VALUE})?{_END}",
    # REFRESH MATERIALIZED VIEW [CONCURRENTLY] name [WITH [NO] DATA]
    rf"(?P<k1>REFRESH){_S}(?P<k2>MATERIALIZED){_S}(?P<k3>VIEW){_S}(?:(?P<k4>CONCURRENTLY){_S})?{_NAME}"
    rf"(?:{_S}(?P<k5>WITH){_S}(?:(?P<k6>NO){_S})?(?P<k7>DATA))?{_END}",
    # COMMENT ON kind name IS 'text' | NULL
    rf"(?P<k1>COMMENT){_S}(?P<k2>ON){_S}(?P<k3>TABLE|COLUMN|VIEW|MATERIALIZED{_S}VIEW|INDEX|SCHEMA"
    rf"|SEQUENCE|TYPE|DOMAIN|EXTENSION|ROLE|DATABASE){_S}{_NAME}{_S}(?P<k4>IS){_S}"
    rf"(?:{_STRING}|(?P<k5>NULL)){_END}",
    # END [IF | LOOP | CASE] [label]
    rf"(?P<k1>END)(?:{_S}(?P<k2>IF|LOOP|CASE))?(?:{_S}{_NAME})?{_END}",
))


_TRIGGER = re.compile(
    rf"(?P<k1>CREATE|ALTER)(?:{_S}(?P<k2>OR){_S}(?P<k3>ALTER))?{_S}(?P<k4>TRIGGER){_S}{_NAME}{_S}"
    rf"(?P<k5>ON){_S}{_NAME}(?:{_S}(?P<k6>WITH){_S}(?P<k7>ENCRYPTION|EXECUTE{_S}AS)"
    rf"(?:{_S}(?:CALLER|SELF|OWNER|{_STRING}))?)?{_S}(?P<k8>FOR|AFTER|INSTEAD{_S}OF){_S}"
    rf"(?P<k9>INSERT|UPDATE|DELETE)(?:\s*,\s*(?P<k10>INSERT|UPDATE|DELETE))*"
    rf"(?:{_S}(?P<k11>WITH){_S}(?P<k12>APPEND))?(?:{_S}(?P<k13>NOT){_S}(?P<k14>FOR){_S}"
    rf"(?P<k15>REPLICATION))?{_END}", re.IGNORECASE | re.DOTALL)


# A DDL or logon trigger: `ON {ALL SERVER | DATABASE} FOR event [, event]`, the events being
# the grammar's own words (`CREATE_TABLE`, `DDL_DATABASE_LEVEL_EVENTS`, `LOGON`).
_TRIGGER_DDL = re.compile(
    rf"(?P<k1>CREATE|ALTER)(?:{_S}(?P<k2>OR){_S}(?P<k3>ALTER))?{_S}(?P<k4>TRIGGER){_S}{_NAME}{_S}"
    rf"(?P<k5>ON){_S}(?P<k6>ALL{_S}SERVER|DATABASE)(?:{_S}(?P<k7>WITH){_S}(?P<k8>ENCRYPTION|EXECUTE{_S}AS)"
    rf"(?:{_S}(?:CALLER|SELF|OWNER|{_STRING}))?)?{_S}(?P<k9>FOR|AFTER){_S}"
    rf"(?P<k10>\w+(?:\s*,\s*\w+)*){_END}", re.IGNORECASE | re.DOTALL)


def trigger_header_spans(header: str) -> list[tuple[int, int]] | None:
    """Keyword spans of a T-SQL trigger's header (`CREATE TRIGGER t ON u AFTER INSERT`,
    before its `AS`): the author's names as written. None when it is not that shape."""
    spans = verbatimcase.shape_spans((_TRIGGER, _TRIGGER_DDL), header)
    return spans or None


_EXECUTE_IMMEDIATE = re.compile(r"\s*EXECUTE\s+IMMEDIATE\b", re.IGNORECASE)

_Found = tuple[dict[int, int], dict[int, str], frozenset[int]]


def _statement(code: str, dialect: str) -> _Found | None:
    """The `{start: end}` of each keyword of the statement `code`, which has no `;`
    and no leading control word, the `{start: kind}` of those that are a function's or a
    type's name, and the starts of those the expression parse took for a bare word; None
    when it is none of the shapes known."""
    # T-SQL's `EXEC name args` shape would read `IMMEDIATE` as a procedure's name.
    found = {} if _EXECUTE_IMMEDIATE.match(code) else dict(
        verbatimcase.transaction_spans(code, dialect) or verbatimcase.spans(code))
    if found:
        return found, {}, frozenset()
    found = dict(verbatimcase.shape_spans(_SHAPES, code))
    if found:
        return found, {}, frozenset()
    classified = grantwords.classify(code, dialect)
    if classified is not None:
        return {s: e for s, e, is_keyword in classified if is_keyword}, {}, frozenset()
    try:
        r = _Reading(code, dialect)
        if not r.n:
            return None
        handler = (_SCRIPT_HANDLERS.get(dialect, {}).get(r.w[0].up)
                   or _HANDLERS.get(r.w[0].up, _assignment))
        if handler is not _assignment and r.at(1) in ("=", ":=", "[", "."):
            # A variable named like a statement (`open := 1`, `arr[1] := 2`) is assigned.
            try:
                _assignment(r)
                return dict(r.marks), dict(r.kinds), frozenset(r.bare)
            except _NoShape:
                r = _Reading(code, dialect)
        handler(r)
    except (_NoShape, sqlglot.errors.TokenError):
        return None
    return dict(r.marks), dict(r.kinds), frozenset(r.bare)


def needs_casing(code: str, dialect: str, fold, taken: frozenset[str],
                 statement: bool = True) -> bool:
    """Whether a word of `code` that is a keyword of `dialect` and not a declared name
    (`taken`; a statement's own first word never is one) would change under `fold`: an
    unread statement that has none is written as `fold` would write it, and there is
    nothing to decline."""
    keywords = KEYWORDS.get(dialect, COMMON)
    first = len(code) - len(code.lstrip()) if statement else -1
    try:
        words = _Reading(code, dialect).w
    except sqlglot.errors.TokenError:
        return True
    return any(fold(text) != text
               and (_opens(words, keywords) if statement and not k else
                    text.upper() in keywords and (w.start <= first or text not in taken)
                    and not _name_here(words, k))
               for k, w in enumerate(words)
               if w.word and w.kind not in _STRINGS and (text := code[w.start:w.end]))


_COMPARES = (TokenType.EQ, TokenType.NEQ, TokenType.LT, TokenType.LTE, TokenType.GT,
             TokenType.GTE, TokenType.COLON_EQ)
# Words that stand before a bracket as keywords; any other word before one is a call.
_BEFORE_BRACKET = frozenset(("IN", "VALUES", "AS", "ON", "USING", "AND", "OR", "NOT", "EXISTS",
                             "ANY", "ALL", "SOME", "WHEN", "THEN", "ELSE", "WHERE", "SELECT",
                             "FROM", "INTO", "BETWEEN", "LIKE", "CASE", "DISTINCT", "SET", "BY",
                             "OVER", "FILTER", "WITH", "RETURNING", "JOIN", "UNION", "HAVING",
                             "TABLE", "ONLY", "ARRAY", "ROW", "LATERAL"))


def _name_here(words: list[_Word], k: int) -> bool:
    """Whether word `k` stands where a name does and a keyword does not: before or after a
    `.`, before a comparison (`owner = 'x'`) or before a bracket as a call (`cube(1)`)."""
    after = words[k + 1] if k + 1 < len(words) else None
    before = words[k - 1] if k else None
    if ((after is not None and (after.up == "." or after.kind in _COMPARES))
            or (before is not None and before.up == ".")):
        return True
    return (after is not None and after.kind is TokenType.L_PAREN
            and words[k].up not in _BEFORE_BRACKET)


def _opens(words: list[_Word], keywords: frozenset[str]) -> bool:
    """Whether a statement's first word is its own: a keyword of the dialect, or a word the
    reader has a grammar for (`PERFORM`). A bracket after it does not make it a call, since no
    statement opens with one (`lock (t)`); a `.` or a comparison makes it a name."""
    after = words[1] if len(words) > 1 else None
    if after is not None and (after.up == "." or after.kind in _COMPARES):
        return False
    return words[0].up in keywords or words[0].up in _HANDLERS


def _first_word(code: str) -> str:
    try:
        first = next(iter(sqlglot.tokenize(code)), None)
    except sqlglot.errors.TokenError:
        return ""
    return first.text.upper() if first is not None else ""


# A statement of these kinds is laid out when it is read, so one that is not is always named.
_LAID_OUT = ("SELECT", "WITH", "INSERT", "UPDATE", "DELETE", "MERGE", "VALUES")


def must_name(code: str, dialect: str, fold, taken: frozenset[str]) -> bool:
    """Whether an unread statement is declined: one the engine would lay out if it were read
    always (`SELECT` and `WITH` were named from the start), any other when `needs_casing`."""
    return _first_word(code) in _LAID_OUT or needs_casing(code, dialect, fold, taken)


def unread_reason(code: str, dialect: str) -> str:
    """What a statement the reader cannot place is declined as: the statement kind when
    it has a grammar here (`UPDATE in a body not read`), `statement` for any other, so a
    name the author chose never stands in the reason."""
    word = _first_word(code)
    if word in ("SELECT", "WITH"):
        return "SELECT in a body not read: INTO target or clause"
    known = word in _HANDLERS or word in _SCRIPT_HANDLERS.get(dialect, {})
    return f"{word if known else 'statement'} in a body not read"


def closed_binds(text: str, dialect: str) -> str:
    """`text` (the targets of a `SELECT INTO`) with the space after each `:` bind colon
    closed, found by token: a colon inside a quoted name, a string or a comment is left
    as written."""
    try:
        r = _Reading(text, dialect)
    except sqlglot.errors.TokenError:
        return text
    out, at = [], 0
    for i, word in enumerate(r.w[:-1]):
        if word.kind is TokenType.COLON:
            out.append(text[at:word.end])
            at = r.w[i + 1].start
    return "".join(out) + text[at:]


def statement_spans(code: str, dialect: str) -> list[tuple[int, int]] | None:
    """`(start, end)` of the keywords of a body statement the engine does not lay out
    (`code` without its `;` and its comments), or None when it fits no shape: it is
    then kept as written, every word."""
    found = _statement(code, dialect)
    return None if found is None else sorted(found[0].items())


def recase_statement(code: str, dialect: str, fold, taken: frozenset[str] = frozenset()) -> str:
    """`code` with its keywords in `fold`'s case; as written when it fits no shape. A bare word
    the expression parse took for a keyword, spelt as a variable the body declares (`taken`),
    is that name and keeps its case; a word the grammar placed (`RETURN QUERY`) or a call
    never is one, and neither is the statement's own first word."""
    found = _statement(code, dialect)
    if found is None:
        return code
    first = len(code) - len(code.lstrip())
    return folded(code, sorted((s, e) for s, e in found[0].items()
                               if s <= first or s not in found[2] or code[s:e] not in taken),
                  fold)


def folded(text: str, spans: list[tuple[int, int]] | None, fold) -> str:
    """`text` with `fold` applied to each of `spans`, which are in order and do not
    overlap."""
    out, at = [], 0
    for start, end in spans or ():
        out += [text[at:start], fold(text[start:end])]
        at = end
    out.append(text[at:])
    return "".join(out)


# ---- the parts of a body that are not statements ----

def _exception_condition(r: _Reading) -> None:
    """`WHEN a OR SQLSTATE '23505' OR OTHERS`: the conditions are names but `OTHERS`
    and `SQLSTATE`."""
    i = 0
    while True:
        if r.at(i) == "SQLSTATE" and i + 1 < r.n and r.w[i + 1].kind in _STRINGS:
            r.kw(i)
            i += 2
        elif r.at(i) == "OTHERS" and r.at(i + 1) in ("OR", ""):
            i = r.kw(i)
        else:
            i = r.name(i)
        if i >= r.n:
            return
        i = r.kw(i, "OR")


def _loop(r: _Reading) -> None:
    """`FOR v IN query`, `FOR i IN [REVERSE] a .. b [BY s]`, `FOR r IN EXECUTE e
    [USING ..]`, `FOREACH v [SLICE n] IN ARRAY e` and `WHILE c`."""
    first = r.at(0)
    if first == "WHILE":
        r.expr(r.kw(0), r.n)
        return
    i = r.kw(0, "FOR", "FOREACH")
    stop = r.find(i, r.n, "IN", "AS") if r.dialect == "databricks" else r.find(i, r.n, "IN")
    if stop is None:
        raise _NoShape
    if first == "FOREACH":
        slice_at = r.find(i, stop, "SLICE")
        r.names(i, stop if slice_at is None else slice_at)
        if slice_at is not None:
            r.kw(slice_at)
        i = r.kw(stop)
        r.expr(r.kw(i, "ARRAY"), r.n)
        return
    r.names(i, stop)
    i = r.opt(r.kw(stop), "REVERSE")
    if i >= r.n:
        return                                          # the words before a query laid out apart
    if r.at(i) == "EXECUTE":
        _execute_rest(r, r.kw(i))
    elif r.at(i) in ("SELECT", "WITH", "VALUES", "TABLE", "INSERT", "UPDATE", "DELETE", "MERGE"):
        r.expr(i, r.n, query=True)
    elif r.dialect == "snowflake" and (to := r.find(i, r.n, "TO")) is not None:
        r.expr(i, to)                                   # `1 TO n`
        r.expr(r.kw(to), r.n)
    elif (cut := _range_cut(r, i)) is not None:
        step = r.find(i, r.n, "BY")
        r.chars(r.w[i].start, cut)
        past = r.w[step].start if step is not None else r.w[r.n - 1].end
        r.chars(cut + 2, past)
        if step is not None:
            r.expr(r.kw(step), r.n)
    else:
        r.expr(i, r.n)


def loop_query(head: str, dialect: str) -> int | None:
    """Where the query of a loop head `FOR v IN SELECT ...` (or `WITH`) begins in `head`
    (the text before `LOOP`); None for any other head, a range, a cursor or a dynamic
    query among them."""
    try:
        r = _Reading(head, dialect)
        if r.at(0) != "FOR":
            return None
        stop = r.find(1, r.n, "IN", "AS") if dialect == "databricks" else r.find(1, r.n, "IN")
        if stop is None or r.at(stop + 1) not in ("SELECT", "WITH"):
            return None
        r.names(1, stop)
    except (_NoShape, sqlglot.errors.TokenError):
        return None
    return r.w[stop + 1].start


def return_query(code: str, dialect: str) -> int | None:
    """Where the query of `RETURN QUERY SELECT ...` (or `WITH`) begins in `code`; None for
    any other statement, `RETURN QUERY EXECUTE` among them."""
    try:
        r = _Reading(code, dialect)
    except sqlglot.errors.TokenError:
        return None
    if r.at(0) == "RETURN" and r.at(1) == "QUERY" and r.at(2) in ("SELECT", "WITH"):
        return r.w[2].start
    return None


def into_target(code: str, dialect: str) -> tuple[int, int, bool] | None:
    """The `INTO [STRICT] targets` of a `SELECT` (or `WITH`) statement as the span of
    what follows `INTO` in `code` (the `STRICT` included), and whether there is one; None
    for any other statement and one without an `INTO`."""
    try:
        r = _Reading(code, dialect)
        if r.at(0) not in ("SELECT", "WITH"):
            return None
        into = next((k for k in range(r.n) if r.w[k].up == "INTO" and r.w[k].depth == 0
                     and r.w[k].word), None)
        if into is None:
            return None
        strict = r.at(into + 1) == "STRICT"
        first = into + 1 + strict
        stop = r.target(first)
        while r.at(stop) == ",":
            stop = r.target(stop + 1)
    except (_NoShape, sqlglot.errors.TokenError):
        return None
    return r.w[into + 1].start, r.w[stop - 1].end, strict


def operator_starts(cond: str, dialect: str) -> list[int]:
    """Where, in the condition `cond`, the operators begin that join its top-level parts: its
    `OR`s when it has any, else its `AND`s. A bracketed `AND`, the one in `BETWEEN a AND b`
    and those of a `CASE ... END` do not join parts. Empty when the condition has no such
    operator or cannot be read."""
    try:
        r = _Reading(cond, dialect)
    except sqlglot.errors.TokenError:
        return []
    found: dict[str, list[int]] = {"OR": [], "AND": []}
    cases = 0
    between = False
    for k, word in enumerate(r.w):
        if word.depth or not word.word:
            continue
        if word.up == "CASE":
            cases += 1
        elif word.up == "END" and cases:
            cases -= 1
        elif cases:
            continue
        elif word.up == "BETWEEN":
            between = True
        elif word.up == "AND" and between:
            between = False
        elif word.up in found and k:
            found[word.up].append(word.start)
    return found["OR"] or found["AND"]


def _range_cut(r: _Reading, i: int) -> int | None:
    """Where the `..` of a range loop is, outside strings and brackets."""
    masked = list(r.code)
    for w in r.w:
        if w.kind in _STRINGS:
            masked[w.start:w.end] = " " * (w.end - w.start)
    depth = 0
    start = r.w[i].start
    for at in range(start, len(masked) - 1):
        if masked[at] in "([":
            depth += 1
        elif masked[at] in ")]":
            depth -= 1
        if depth == 0 and masked[at] == masked[at + 1] == ".":
            return at
    return None


def _case_head(r: _Reading) -> None:
    """What stands between `CASE` and the first `THEN`: `[operand] WHEN values`."""
    when = r.find(0, r.n, "WHEN")
    if when is None:
        raise _NoShape
    if when:
        r.expr(0, when)
    r.expr(r.kw(when), r.n)


def condition_spans(text: str, kind: str, dialect: str) -> list[tuple[int, int]] | None:
    """Keyword spans of the text a control word asks for: `kind` `if` or `while`
    (a condition), `when` (an exception's conditions, or a CASE statement's values),
    `case` (a CASE statement's operand and first `WHEN`) or `loop` (a loop's head with
    its own `FOR` or `WHILE`). None when it is none of those shapes."""
    read = _condition(text, kind, dialect)
    return None if read is None else read.spans()


def _condition(text: str, kind: str, dialect: str) -> _Reading | None:
    try:
        r = _Reading(text, dialect)
        if not r.n:
            return r
        if kind == "when":
            try:
                _exception_condition(r)
            except _NoShape:
                # A CASE statement's `WHEN 1, 2` and `WHEN x > 1`: values and conditions.
                r = _Reading(text, dialect)
                r.expr(0, r.n)
        elif kind == "case":
            _case_head(r)
        elif kind == "loop":
            _loop(r)
        else:
            r.expr(0, r.n)
    except (_NoShape, sqlglot.errors.TokenError):
        return None
    return r


_TRIGGER_UPDATE = re.compile(r"\b(?:update|columns_updated)(?=\s*\()", re.IGNORECASE)


def predicate_spans(text: str, dialect: str) -> list[tuple[int, int]] | None:
    """Keyword spans of a condition that is a predicate (a T-SQL `IF` or `WHILE`), read
    as the `WHERE` of a query. None when the parse cannot read it."""
    read = _predicate(text, dialect)
    return None if read is None else read.spans()


def predicate_kinds(text: str, dialect: str) -> dict[int, str]:
    """Of those words, the offsets of the ones that are a function's or a type's name."""
    read = _predicate(text, dialect)
    return {} if read is None else dict(read.kinds)


def query_spans(text: str, dialect: str) -> tuple[list[tuple[int, int]], dict[int, str]]:
    """Keyword spans of `text`, a whole query (an inline function's `RETURN SELECT ...`), and
    which of those words are a function's or a type's name; none when the parse cannot read
    it."""
    try:
        r = _Reading(text, dialect)
        if not r.n:
            return [], {}
        r.expr(0, r.n, query=True)
    except (_NoShape, sqlglot.errors.TokenError):
        return [], {}
    return r.spans(), dict(r.kinds)


def _predicate(text: str, dialect: str) -> _Reading | None:
    """A trigger's `UPDATE(col)` and `COLUMNS_UPDATED()` are the author's own calls to
    the parse's eyes once their names are masked, the width kept."""
    try:
        r = _Reading(_TRIGGER_UPDATE.sub(lambda m: m.group()[:-1] + "_", text), dialect)
        if not r.n:
            return None
        r.expr(0, r.n, prefix="select 1 where ")
    except (_NoShape, sqlglot.errors.TokenError):
        return None
    return r


def recase_predicate(text: str, dialect: str, fold,
                     folds: Mapping[str, object] | None = None) -> str:
    """`text`, a predicate, with its keywords in `fold`'s case, and its function and type
    names in the case of `folds["function"]` and `folds["type"]` when those are given;
    as written when the parse cannot read it."""
    read = _predicate(text, dialect)
    if read is None:
        return text
    out, at = [], 0
    for start, end in read.spans():
        out += [text[at:start], (folds or {}).get(read.kinds.get(start), fold)(text[start:end])]
        at = end
    out.append(text[at:])
    return "".join(out)


def recase_condition(text: str, kind: str, dialect: str, fold) -> str:
    """`text` with the keywords of a condition or a loop head in `fold`'s case; as
    written when it fits no shape."""
    return folded(text, condition_spans(text, kind, dialect), fold)


_TYPE_TAIL = re.compile(r"%\s*(?:ROW)?TYPE\b", re.IGNORECASE)


def declared(body: str, dialect: str) -> frozenset[str]:
    """The variables a body declares or loops over: names, whatever they spell like."""
    from sqlalign import tokenguard  # lazy: breaks the import cycle

    return frozenset(tokenguard._declared_names(_POSITIONAL.sub(r"_\1", body), dialect))


# The types whose length may be `MAX`.
LENGTH_TYPES = frozenset({"VARCHAR", "NVARCHAR", "VARBINARY"})


def declaration_spans(decl: str, dialect: str,
                      taken: frozenset[str] = frozenset()) -> list[tuple[int, int]] | None:
    """Keyword spans of one declaration, `name [CONSTANT] type [COLLATE c] [NOT NULL]
    [{:= | = | DEFAULT} value]`, `name ALIAS FOR n` or a cursor's (`_cursor`), the name
    and the type of the author's own as written. None when it is not one of those."""
    read = _declaration(decl, dialect, taken)
    return None if read is None else read.spans()


def _declaration(decl: str, dialect: str, taken: frozenset[str]) -> _Reading | None:
    try:
        r = _Reading(decl, dialect)
        if r.n < 2:
            raise _NoShape
        i = r.name(0)
        if (k := _cursor_word(r, i)) is not None:
            _cursor(r, i, k)
            # A variable the query reads, spelt like a keyword, is that name.
            for at in r.bare:
                if r.code[at:r.marks[at]] in taken:
                    del r.marks[at]
            return r
        if r.at(i) == "CONSTANT" and r.at(i + 1) not in (".", "%"):
            i = r.kw(i)                      # `x Constant.y%type` is a name, not the keyword
        if r.at(i) == "ALIAS":
            r.kw(r.kw(i), "FOR")
            return r
        stop = next((k for k in range(i, r.n)
                     if r.w[k].depth == 0 and (r.w[k].kind in _ASSIGN or r.at(k) in (
                         "DEFAULT", "COLLATE", "NOT"))), r.n)
        _declared_type(r, i, stop, taken)
        if r.at(stop) == "COLLATE":
            stop = r.name(r.kw(stop))
        if r.at(stop) == "NOT":
            stop = r.kw(r.kw(stop), "NULL")
        if stop < r.n:
            if r.w[stop].kind in _ASSIGN:
                r.expr(stop + 1, r.n)
            else:
                r.expr(r.kw(stop, "DEFAULT"), r.n)
    except (_NoShape, sqlglot.errors.TokenError):
        return None
    return r


def unread_declaration(code: str, dialect: str, fold, taken: frozenset[str]) -> bool:
    """Whether a declaration with no grammar here is declined: a cursor's or one that runs
    `EXECUTE IMMEDIATE`, which `fold` would change. Any other is kept as written."""
    if declaration_spans(code, dialect, taken) is not None:
        return False
    try:
        r = _Reading(code, dialect)
        cursor = _cursor_word(r, r.name(0)) is not None
    except (_NoShape, sqlglot.errors.TokenError):
        return False
    runs = any(r.at(i) == "EXECUTE" and r.at(i + 1) == "IMMEDIATE" for i in range(r.n))
    return (cursor or runs) and needs_casing(code, dialect, fold, taken)


def _declared_type(r: _Reading, lo: int, hi: int, taken: frozenset[str]) -> None:
    """A type the dialect knows is cased whole (`double precision`, `varchar(10)`); a
    type the author defined, a `table.column%TYPE` and a record's are names, and so are
    its words: none is cased."""
    if lo >= hi:
        raise _NoShape
    text = r.code[r.w[lo].start:r.w[hi - 1].end]
    found = _TYPE_TAIL.search(text)
    if found is not None and found.end() == len(text):
        tail = [k for k in range(lo, hi) if r.w[k].up in ("TYPE", "ROWTYPE")]
        if not tail or r.at(tail[-1] - 1) != "%":
            raise _NoShape
        r.kw(tail[-1])
        return
    if text.upper() == "RECORD":
        r.kw(lo)
        return
    if text.upper() == "REFCURSOR" or text.upper().endswith("CURSOR"):
        r.kw(lo)
        return
    try:
        node = sqlcache.parse_one(f"select cast(null as {text})", read=parse_dialect(r.dialect))
    except sqlcache.PARSE_FAILURES:
        return
    cast = node.find(exp.Cast)
    # A type the dialect does not ship (`My_Type`, `public.Money_T`, `My_Type[]`, an
    # extension's `citext`) is a name the author defined and keeps its spelling whatever
    # `keyword_case` says. (`is_type(USERDEFINED)` is False for one: it compares the
    # whole node.)
    if cast is None or any(t.this is exp.DataType.Type.USERDEFINED
                           for t in cast.to.find_all(exp.DataType)):
        return
    for k in range(lo, hi):
        if r.w[k].word and r.w[k].depth == r.w[lo].depth:    # not a length's or a modifier's
            r.kw(k)
            r.kinds[r.w[k].start] = "type"
        elif (r.at(k) == "MAX" and r.at(k - 1) == "(" and r.at(k + 1) == ")"
              and r.at(k - 2) in LENGTH_TYPES and r.code[r.w[k].start:r.w[k].end] not in taken):
            r.kw(k)                                    # `varchar(max)`, unless a name is `max`


# ---- a whole body, for the guard ----

def plan(body: str, dialect: str, taken: frozenset[str] = frozenset()) -> Plan:
    """The keyword positions of `body`, read from the text as written: the control
    words, the conditions and loop heads, the declarations and the statements the
    engine does not lay out, each by its own grammar. The statements the engine lays
    out are named by range, for the parse to judge."""
    from sqlalign import plpgsql  # lazy: breaks import cycle

    taken = taken | declared(body, dialect)
    keywords: set[int] = set()
    kinds: dict[int, str] = {}
    engine: list[tuple[int, int]] = []
    bare: set[int] = set()
    declaring = False
    pos = 0
    for part in split_statements(body, dialect):
        start, pos = pos, pos + len(part)
        clause = part.strip()
        if not clause:
            continue
        origin = start + len(part) - len(part.lstrip())
        if clause.endswith(";"):
            clause = clause[:-1].rstrip()
        found, cut = plpgsqltext.heads(clause, dialect)
        for head in found:
            if head.name == "label":
                continue                                # the author's own name
            keywords.add(origin + head.start)
            if head.stop is not None:
                kind = ("when" if head.name == "when" else "case" if head.name == "case" else
                        "if" if head.name in ("if", "elsif", "elseif") else "loop")
                lead = head.start if kind == "loop" else head.arg
                text = clause[lead:head.stop]
                read = _condition(text, kind, dialect)
                for s, _ in read.spans() if read else ():
                    keywords.add(origin + lead + s)
                kinds.update({origin + lead + at: what for at, what in (
                    read.kinds if read else {}).items()})
                keywords.add(origin + head.stop)
        rest = clause[cut:]
        base = origin + cut
        if any(h.name == "begin" for h in found):
            declaring = False
        if any(h.name == "declare" for h in found):
            declaring = True
        lead_ws = plpgsqltext._skip_trivia(rest, 0, dialect)
        rest, base = rest[lead_ws:].strip(), base + lead_ws
        if not rest:
            continue
        code = _without_trailing_comment(rest)
        if declaring:
            read = _declaration(code, dialect, taken)
            for s, _ in read.spans() if read else ():
                keywords.add(base + s)
            kinds.update({base + at: what for at, what in (read.kinds if read else {}).items()})
        elif plpgsql._engine_statement(code, dialect):
            engine.append((base, base + len(rest)))
        else:
            found_at = _statement(code, dialect)
            for s in found_at[0] if found_at else ():
                keywords.add(base + s)
            bare.update(base + at for at in (found_at[2] if found_at else ()))
            kinds.update({base + at: what
                          for at, what in (found_at[1] if found_at else {}).items()})
    return Plan(frozenset(keywords), tuple(engine), MappingProxyType(kinds), frozenset(bare))


def _without_trailing_comment(text: str) -> str:
    try:
        return plpgsqltext._split_comment(text)[0].rstrip().rstrip(";").rstrip()
    except plpgsqltext.Unsupported:
        return text
