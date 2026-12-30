"""Which T-SQL calls are the author's own, where sqlglot has a rule for the name.

sqlglot's parser holds rules for functions other dialects have (`CEIL(a TO MONTH)`,
`DECODE(...)`), which make a built-in of the author's T-SQL function, or refuse its
arguments. A name outside Microsoft's list (`sqlalign.builtins`) is read by its rule only
where the call writes that rule's words; else it is a call by name. The layout's parse
(`casing._HouseTSQLParser`) and the comparison parses (`sqlcache.parse`) both read it so.
"""
from __future__ import annotations

from typing import ClassVar

from sqlglot import exp
from sqlglot.dialects.tsql import TSQL
from sqlglot.parser import Parser
from sqlglot.tokens import TokenType

from sqlalign import builtins

# The words sqlglot's rules for other dialects' functions read between a call's brackets, by
# the function. Without them the call is the author's own.
_FOREIGN_WORDS = {
    "CEIL": frozenset({"TO"}),
    "CHR": frozenset({"USING"}),
    "EXTRACT": frozenset({"FROM"}),
    "GAP_FILL": frozenset({"TABLE"}),
    "JSON_TABLE": frozenset({"COLUMNS"}),
    "OVERLAY": frozenset({"PLACING", "FROM", "FOR"}),
    "POSITION": frozenset({"IN"}),
    "SAFE_CAST": frozenset({"AS"}),
    "WEIGHT_STRING": frozenset({"AS"}),
    "XMLELEMENT": frozenset({"NAME", "EVALNAME"}),
    "XMLTABLE": frozenset({"PASSING", "COLUMNS"}),
}
# The words of those that open the brackets, with what they name after them.
_LEADING_WORDS = frozenset({"NAME", "EVALNAME", "TABLE"})


def _joins(tokens, at: int) -> bool:
    """Whether the word at `tokens[at]` stands as a rule's word and not as an argument or
    part of one: `NAME`, `EVALNAME` and `TABLE` before what they name, any other word
    after a value and not after a bracket, a comma, a dot or an operator."""
    if tokens[at].text.upper() in _LEADING_WORDS:
        after = tokens[at + 1] if at + 1 < len(tokens) else None
        return after is not None and (
            after.token_type in (TokenType.STRING, TokenType.IDENTIFIER, TokenType.L_PAREN)
            or after.text[:1].isalnum() or after.text[:1] in "_@")
    before = tokens[at - 1]
    return (before.token_type in (TokenType.STRING, TokenType.IDENTIFIER)
            or before.text[-1:].isalnum() or before.text[-1:] in ")]_")


class OwnCallsMixin:
    """Parser mixin: a call of the author's own is not read by another dialect's rule."""

    def _parse_function_call(self, functions=None, anonymous=False, optional_parens=True,
                             any_token=False):
        anonymous = anonymous or self._is_own_call()
        return super()._parse_function_call(functions, anonymous, optional_parens, any_token)

    def _is_own_call(self) -> bool:
        """Whether a call starts here that a rule of another dialect's would take."""
        token, after = self._curr, self._next
        if token is None or after is None or after.token_type is not TokenType.L_PAREN:
            return False
        name = token.text.upper()
        return (name in self.FUNCTION_PARSERS and name not in builtins.TSQL
                and not self._writes_grammar(name))

    def _writes_grammar(self, name: str) -> bool:
        """Whether the call starting here, to `name`, writes the words of its rule: one
        of `_FOREIGN_WORDS` between its own brackets, standing between two parts of
        the call and not as an argument (`Xmlelement(name, b)` names a column). `MATCH`
        writes `AGAINST` after them, or a graph pattern's `-(` inside (T-SQL's own
        search condition, which the rule passes through)."""
        words = _FOREIGN_WORDS.get(name, frozenset())
        tokens, depth = self._tokens, 0
        for at in range(self._index + 1, len(tokens)):
            kind = tokens[at].token_type
            if kind is TokenType.L_PAREN:
                if name == "MATCH" and tokens[at - 1].text.endswith("-"):
                    return True
                depth += 1
            elif kind is TokenType.R_PAREN:
                depth -= 1
                if depth == 0:
                    return (name == "MATCH" and at + 1 < len(tokens)
                            and tokens[at + 1].text.upper() == "AGAINST")
            elif depth == 1 and tokens[at].text.upper() in words and _joins(tokens, at):
                return True
        return False


class ReturnsTypeMixin:
    """Parser mixin: `RETURNS [MyType]` and `RETURNS dbo.MyType` are types of the author's.
    sqlglot takes the first word for the name of a table variable, `@t TABLE`."""

    def _parse_returns(self):
        first, after = self._curr, self._next
        named = first and (first.token_type is TokenType.IDENTIFIER
                           or (after and after.token_type is TokenType.DOT))
        if named and not (after and after.token_type is TokenType.TABLE):
            return Parser._parse_returns(self)
        return super()._parse_returns()


def written_call(name: str):
    """A T-SQL function kept as the call the author wrote. sqlglot reads `SPACE(n)`
    as a node that prints `REPLICATE(' ', n)`, `DATEDIFF` as one that swaps
    its arguments and wraps them in casts, and `DATENAME` as one that reads the unit
    as a format: none re-parses to the tree it came from."""
    return lambda args: exp.Anonymous(this=name, expressions=list(args))


# Read as written by the comparison too: sqlglot spells the unit `S` out as `SECOND` but
# leaves `s`, so `DATEDIFF(s, a, b)` was unequal to itself in another case.
WRITTEN_DATE_CALLS = {name: written_call(name)
                      for name in ("DATEDIFF", "DATEDIFF_BIG", "DATENAME")}


class _ReadingParser(ReturnsTypeMixin, OwnCallsMixin, TSQL.Parser):
    FUNCTIONS: ClassVar[dict] = {**TSQL.Parser.FUNCTIONS, **WRITTEN_DATE_CALLS}


class TSQLReading(TSQL):
    """The stock T-SQL dialect, reading your own calls as calls."""

    Parser = _ReadingParser
