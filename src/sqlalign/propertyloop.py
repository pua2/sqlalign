"""Stops sqlglot 30.14 and 30.15 looping on a function property that cannot finish.

`CREATE FUNCTION` and `CREATE PROCEDURE` read properties after the header in a loop.
Four property words (`COPY GRANTS`, `PARTITION OF`, `AUTO REFRESH`, `CALLED ON NULL
INPUT`) put the cursor back and return nothing when the word that completes them is
missing, and the loop then reads the same word for ever: `create function f partition`
and `CREATE PROCEDURE p @a INT COPY AS SELECT 1` never return. sqlglot 30.16 raises a
`ParseError` for a property that parsed to nothing; this gives the same result on the
two releases that loop, for the one case that is certain to loop (the cursor did not
move), so a statement passes through with the decline every other parse error gets.

Scope: only `_parse_function_properties` on sqlglot's base parser, only below 30.16,
and only a parse that would never have returned. It is the one method behind the loop in
every dialect, so every dialect's parser gets it. On 30.16 and later nothing is
installed. A method whose source can be read and differs from the one copied here is left
alone. Where the source cannot be read (an install without its `.py` files) it is replaced:
both releases below 30.16 have the same method.
"""
import hashlib
import inspect

import sqlglot
from sqlglot import exp
from sqlglot.helper import ensure_list
from sqlglot.parser import Parser
from sqlglot.tokens import TokenType

FIXED_IN = (30, 16)


def _version(text: str) -> tuple:
    """The leading numbers of a version string: `30.14.0` is `(30, 14, 0)`."""
    numbers = []
    for part in text.split("."):
        digits = "".join(ch for ch in part if ch.isdigit())
        if not digits or not part.startswith(digits):
            break
        numbers.append(int(digits))
    return tuple(numbers)


def _parse_function_properties(self) -> exp.Properties | None:
    """sqlglot 30.14's method, plus the stop: a property keyword whose parser left the
    cursor where it found it can only be read again for ever, so it is a parse error."""
    properties = []
    while True:
        start = self._index
        if self._match_texts(self.PROPERTY_PARSERS):
            keyword = self._prev.text.upper()
            prop = self.PROPERTY_PARSERS[keyword](self)
        elif self._match(TokenType.DEFAULT) and self._match_texts(self.PROPERTY_PARSERS):
            keyword = self._prev.text.upper()
            prop = self.PROPERTY_PARSERS[keyword](self, default=True)
        else:
            break
        if not prop and self._index == start:
            self.raise_error(f"Failed to parse property '{keyword}'")
            break
        for p in ensure_list(prop):
            properties.append(p)

    return self.expression(exp.Properties(expressions=properties)) if properties else None


# sha256 of sqlglot's source for the method, identical on 30.14.0 and 30.15.0
STOCK = "da229d7373843427d7b11635ba5036f73b9544289e282477694f8ddb11a71c55"


def _is_stock() -> bool:
    """False when the base parser's method can be read and is not the one this module
    copied. Where its source cannot be read (an install without its
    `.py` files) the version gate decides."""
    try:
        source = inspect.getsource(Parser.__dict__["_parse_function_properties"].__code__)
    except (OSError, TypeError, AttributeError):
        return True
    return hashlib.sha256(source.encode()).hexdigest() == STOCK


def install() -> bool:
    """Patch the parser when the installed sqlglot loops; True when it did."""
    if _version(sqlglot.__version__) >= FIXED_IN or not _is_stock():
        return False
    Parser._parse_function_properties = _parse_function_properties
    return True


install()
