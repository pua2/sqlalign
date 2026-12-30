"""Numbers sqlglot's tokenizer takes apart.

Postgres 16 writes `1_000`, `0o17` and `0b101` for numbers. sqlglot reads the first two as a
number and a name, which is then the number's alias and prints apart: `1 _000`, another value.
Newer releases read `1_000` as `1000` and `0x1F` as `31`, which is not what was written either.
The other dialects do read `1_000` as `1 AS _000`, so theirs are left alone. In every dialect
`.5` is read as a dot and a number, which prints as `0.5`, and `0x`, the empty binary value, as
a quoted name.

The layout's parse and the comparison parses both read them here (`quotedtypes`).
"""
from __future__ import annotations

import re

from sqlglot.tokens import Token, TokenType

_DIGITS = r"\d(?:_?\d)*"
_NUMBER = re.compile(
    rf"0x[0-9a-f_]*|0o(?:_?[0-7])+|0b(?:_?[01])+|(?:{_DIGITS})?(?:\.(?:{_DIGITS})?)?(?:e[+-]?{_DIGITS})?",
    re.IGNORECASE)

_VALUES = frozenset({TokenType.NUMBER, TokenType.BIT_STRING, TokenType.HEX_STRING})
_NAME_OR_VALUE = frozenset({TokenType.VAR, TokenType.IDENTIFIER, TokenType.NUMBER,
                            TokenType.R_PAREN, TokenType.R_BRACKET})


def joined(tokens: list, sql: str, postgres: bool) -> list:
    """`tokens`, those of `sql`, with each number as one token."""
    out: list = []
    at = 0
    while at < len(tokens):
        first, last = tokens[at], at
        empty = (first.token_type is TokenType.IDENTIFIER
                 and sql[first.start:first.end + 1].lower() == "0x")
        if empty and not postgres:
            out.append(_token(TokenType.HEX_STRING, "", [first]))
        elif _leading_dot(tokens, at, sql) or (
                postgres and (empty or first.token_type in _VALUES)):
            stop = _NUMBER.match(sql, first.start).end()      # no token past it can be part
            while (last + 1 < len(tokens) and tokens[last + 1].end < stop
                   and (postgres or last == at)):
                last += 1
            while last > at and not (_NUMBER.fullmatch(sql[first.start:tokens[last].end + 1])
                                     and not sql.startswith("..", tokens[last].end)):
                last -= 1                     # `1_0..2_0`: the bounds of a loop
            text = sql[first.start:tokens[last].end + 1]
            whole = _NUMBER.fullmatch(text) and (
                first.token_type is not TokenType.NUMBER or first.text != text)
            out.append(_token(TokenType.NUMBER, text, tokens[at:last + 1]) if whole else first)
        else:
            out.append(first)
        at = last + 1
    return out


def _leading_dot(tokens: list, at: int, sql: str) -> bool:
    """Whether the dot at `at` starts a number (`.5`): not a name's (`t.5`) or a loop's
    bounds (`1..5`)."""
    if (tokens[at].token_type is not TokenType.DOT or at + 1 >= len(tokens)
            or tokens[at + 1].token_type is not TokenType.NUMBER
            or tokens[at + 1].start != tokens[at].end + 1):
        return False
    if at and tokens[at - 1].token_type in _NAME_OR_VALUE:      # `t .5`, read as `t.5`
        return False
    before = sql[tokens[at].start - 1:tokens[at].start] if tokens[at].start else ""
    return not (before.isalnum() or before in tuple("_.)]}\"'`$@#?"))


def _token(kind: TokenType, text: str, parts: list) -> Token:
    """One token of `kind` in place of `parts`."""
    first, last = parts[0], parts[-1]
    return Token(kind, text, line=last.line, col=last.col, start=first.start, end=last.end,
                 comments=[comment for part in parts for comment in part.comments or []])
