"""`literal_case`: the case of the literals `TRUE`, `FALSE` and `NULL`, apart from the
keywords around them.

It is set from the finished output of a statement, by token. A literal is found by what
stands before it, never by its spelling: the `NULL` of a column constraint (`x INT NULL`,
`NOT NULL`, `ON DELETE SET NULL`) is a keyword of its clause, which follows
`keyword_case` like its neighbours, and sqlfluff judges it by CP01, not CP04. A quoted
name, a string and a comment are not these tokens at all. Only letter case changes, so no
column moves.
"""
from sqlglot.errors import TokenError
from sqlglot.tokens import TokenType

from sqlalign import sqlcache
from sqlalign.scan import DOLLAR_TAG, opens_body
from sqlalign.style import recased_only

LITERAL_KINDS = frozenset({TokenType.NULL, TokenType.TRUE, TokenType.FALSE})

# What stands before a `NULL` that is a value. After anything else (a type, a `)`, a
# default's value, `SET`, `ON`, `RETURNS`) it belongs to a clause.
_BEFORE_VALUE = frozenset({
    "IS", "=", "==", "!=", "<>", "<", ">", "<=", ">=", "<=>", "(", ",", "[", "+", "-", "*", "/",
    "%", "||", ":=", "THEN", "ELSE", "WHEN", "CASE", "RETURN", "SELECT", "ALL", "DEFAULT",
    "AND", "OR", "LIKE", "BETWEEN", "WHERE", "HAVING", "BY", "VALUES", "IN", "PRINT", "DISTINCT",
})
# A word after one of these is part of a name (`t.true`, `v:null`, `@false`, `x AS true`).
NAME_BEFORE = frozenset({".", ":", "@", "$", "AS"})


def _negated(text: list[str], i: int) -> bool:
    """Whether the `NOT` before the `NULL` at `i` is an operator on a value. In a column
    constraint it follows the column's type or default; `IS NOT NULL` is a test."""
    earlier = text[i - 2].upper() if i > 1 else ""
    return i == 1 or earlier in _BEFORE_VALUE | {"NOT"}


def _tokens(sql: str, dialect: str) -> list:
    return sqlcache.guard_tokens(sql, dialect)


def _words(sql: str, dialect: str, bodies: bool, base: int = 0) -> list[tuple[int, str, bool]]:
    """`(offset, word, is a value)` for each `TRUE` / `FALSE` / `NULL` of `sql`, in order,
    those inside a `$$` body included when `bodies`."""
    tokens = _tokens(sql, dialect)
    text = [sql[t.start:t.end + 1] for t in tokens]
    found: list[tuple[int, str, bool]] = []
    for i, token in enumerate(tokens):
        if bodies and token.token_type is TokenType.HEREDOC_STRING \
                and (tag := DOLLAR_TAG.match(text[i])):
            if not opens_body([t.upper() for t in text[max(0, i - 3):i]]):
                continue                  # a string: nothing inside it is cased
            cut = len(tag.group())
            found += _words(text[i][cut:-cut], dialect, bodies, base + token.start + cut)
            continue
        if token.token_type not in LITERAL_KINDS:
            continue
        before = text[i - 1].upper() if i else ""
        earlier = text[i - 2].upper() if i > 1 else ""
        after = tokens[i + 1].token_type if i + 1 < len(tokens) else None
        if before in NAME_BEFORE or after is TokenType.DOT:
            value = False
        elif token.token_type is not TokenType.NULL:
            value = True
        elif after is TokenType.STRING:
            value = False                       # `COPY ... (NULL 'x')`: an option
        else:
            value = (not i or before in _BEFORE_VALUE
                     or (before == "NOT" and _negated(text, i))
                     or (before == "FROM" and earlier == "DISTINCT")
                     or (earlier == "TOP" and tokens[i - 1].token_type is TokenType.NUMBER))
        found.append((base + token.start, text[i], value))
    return found


def apply(source: str, output: str, dialect: str, case: str, bodies: bool,
          kept: list[tuple[int, int]] | None = None) -> str:
    """`output` with its literals in `case` (`upper`, `lower`, or `preserve`: as `source`
    wrote each). `bodies` says whether `$$` bodies are SQL to be cased; `kept` are spans
    of `output` left as written. `output` as it is when the two cannot be read or do not
    hold the same literals."""
    try:
        written = _words(source, dialect, bodies)
        printed = _words(output, dialect, bodies)
    except TokenError:
        return output
    if [w.casefold() for _, w, _ in written] != [w.casefold() for _, w, _ in printed]:
        return output
    for (_, was, value), (at, now, _) in zip(reversed(written), reversed(printed), strict=True):
        if not value or any(lo <= at < hi for lo, hi in kept or ()):
            continue
        new = was if case == "preserve" else now.upper() if case == "upper" else now.lower()
        if case != "preserve" and not recased_only(now, new):   # `preserve` restores
            continue
        output = output[:at] + new + output[at + len(now):]
    return output
