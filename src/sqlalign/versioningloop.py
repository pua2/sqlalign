"""Stops sqlglot looping on an option inside `SYSTEM_VERSIONING (...)` or `DATA_DELETION (...)`.

Both properties read their parenthesised options in a `while` loop that tries each known
option and then steps over a comma. A token that is none of the known options moves the
cursor nowhere, so the loop reads it again for ever: `CREATE PROCEDURE p @a INT
SYSTEM_VERSIONING (x) AS SELECT 1` and `CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING =
ON (x))` never return. sqlglot has this on 30.14 through 30.41, the newest the
range allows. This gives both methods one added stop: an iteration that did not move the cursor
raises a `ParseError`, so the statement is passed through like any other that does not parse.

Scope: `sqlglot.parser.Parser._parse_system_versioning_property` and
`_parse_data_deletion_property`, the only classes that define them on 30.14.0 through 30.41.0,
where both are identical. Each is installed only if its source hashes to the pinned value.
The stop is skipped, silently (no warning at import), when stock's source cannot be read
or no longer matches the pinned hash: that method is left stock and the
statement behaves as on main, hanging on an unknown option. That is deliberate: patching a
changed upstream method with an old copy could change output, and the newest-sqlglot test
fails as soon as either method changes.
Each is the stock method with that one stop added, so every input that returned still
returns the same tree. Because it is the base class, the replacement reaches every
dialect's parser in the process once sqlalign first formats something.
"""
import hashlib
import inspect

from sqlglot import exp
from sqlglot.parser import Parser
from sqlglot.tokens import TokenType


def _parse_system_versioning_property(
    self, with_: bool = False
) -> exp.WithSystemVersioningProperty:
    """sqlglot's method, plus the stop: an option the loop did not move past is an error."""
    self._match(TokenType.EQ)
    prop = self.expression(exp.WithSystemVersioningProperty(on=True, with_=with_))

    if self._match_text_seq("OFF"):
        prop.set("on", False)
        return prop

    self._match(TokenType.ON)
    if self._match(TokenType.L_PAREN):
        while self._curr and not self._match(TokenType.R_PAREN):
            start = self._index
            if self._match_text_seq("HISTORY_TABLE", "="):
                prop.set("this", self._parse_table_parts())
            elif self._match_text_seq("DATA_CONSISTENCY_CHECK", "="):
                prop.set("data_consistency", self._advance_any() and self._prev.text.upper())
            elif self._match_text_seq("HISTORY_RETENTION_PERIOD", "="):
                prop.set("retention_period", self._parse_retention_period())

            self._match(TokenType.COMMA)
            if self._index == start:
                self.raise_error("Unknown SYSTEM_VERSIONING option")
                break

    return prop


def _parse_data_deletion_property(self) -> exp.DataDeletionProperty:
    """sqlglot's method, plus the stop: an option the loop did not move past is an error."""
    self._match(TokenType.EQ)
    on = self._match_text_seq("ON") or not self._match_text_seq("OFF")
    prop = self.expression(exp.DataDeletionProperty(on=on))

    if self._match(TokenType.L_PAREN):
        while self._curr and not self._match(TokenType.R_PAREN):
            start = self._index
            if self._match_text_seq("FILTER_COLUMN", "="):
                prop.set("filter_column", self._parse_column())
            elif self._match_text_seq("RETENTION_PERIOD", "="):
                prop.set("retention_period", self._parse_retention_period())

            self._match(TokenType.COMMA)
            if self._index == start:
                self.raise_error("Unknown DATA_DELETION option")
                break

    return prop


STOCK = {   # sha256 of sqlglot's source for each method, identical on 30.14.0 through 30.41.0
    "_parse_system_versioning_property":
        "1c1ed8f76cd639e77bf61b68e9a13c79f030035257875b3fdad25a3b9ffe8a40",
    "_parse_data_deletion_property":
        "c5e05c9bf7a8ba7d6c8745415ca7ca66a2bb93d10182c9418220c45135a4ceef",
}


def _is_stock(name: str) -> bool:
    """True when the base parser's method is the one this module copied. Where its source
    cannot be read or has changed, it is not, and the method is left alone."""
    try:
        source = inspect.getsource(Parser.__dict__[name].__code__)
    except (OSError, TypeError, KeyError, AttributeError):
        return False
    return hashlib.sha256(source.encode()).hexdigest() == STOCK[name]


def install() -> None:
    """Replace each method on sqlglot's base parser that is still the stock one."""
    for name in STOCK:
        if _is_stock(name):
            setattr(Parser, name, globals()[name])


install()
