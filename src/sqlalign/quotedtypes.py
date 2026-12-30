"""A quoted type is a name.

sqlglot reads the text inside the quotes again, so `"Date"` comes out as `DATE` and
`"Geometry"` as `geometry`: the layout would print another word, and the comparison parse
would call the two the same. Read as a name it is printed as written, and `"Date"` is
equal to nothing but `"Date"`. T-SQL's `[int]` is left as the built-in it names there.
The layout's parse (`casing`) and the comparison parses (`sqlcache.parse`) both read it so.
"""
from __future__ import annotations

from copy import copy

from sqlglot import exp
from sqlglot.dialects.databricks import Databricks
from sqlglot.dialects.postgres import Postgres
from sqlglot.dialects.redshift import Redshift
from sqlglot.dialects.snowflake import Snowflake
from sqlglot.errors import TokenError
from sqlglot.tokens import Token, TokenType

from sqlalign import joinednumbers
from sqlalign.tsqlcalls import TSQLReading

# What the parser sees in place of a quoted built-in: a name that is no type in any dialect.
_NAME = "_quoted_type"


class QuotedTypesMixin:
    """Parser mixin: a type written in double quotes or backticks is the author's own."""

    def parse(self, raw_tokens, sql):
        postgres = isinstance(self.dialect, Postgres) and not isinstance(self.dialect, Redshift)
        return super().parse(joinednumbers.joined(raw_tokens, sql, postgres), sql)

    def _parse_types(self, check_func: bool = False, *args, **kwargs):
        node = self._parse_quoted_types(check_func, *args, **kwargs)
        # `check_func`: an expression that may be a type (`select Date Array`, an alias).
        if (isinstance(node, exp.DataType) and not check_func and not self._curr
                and self._prev.token_type is TokenType.ARRAY and not node.args.get("nested")
                and node.this is not exp.DataType.Type.ARRAY):
            # `alter table t add a int array`: sqlglot drops an `ARRAY` that ends the statement,
            # which made the column equal to an `int` one.
            return exp.DataType(this=exp.DataType.Type.ARRAY, expressions=[node], nested=True)
        return node

    def _parse_quoted_types(self, *args, **kwargs):
        token, index = self._curr, self._index
        if token is None or not self._names_builtin(token):
            return super()._parse_types(*args, **kwargs)
        self._tokens[index] = Token(token.token_type, _NAME, line=token.line, col=token.col,
                                    start=token.start, end=token.end, comments=token.comments)
        self._advance(0)
        dialect = self.dialect
        if not dialect.SUPPORTS_USER_DEFINED_TYPES:     # a copy: the dialect may be shared
            self.dialect = copy(dialect)
            self.dialect.SUPPORTS_USER_DEFINED_TYPES = True
        try:
            node = super()._parse_types(*args, **kwargs)
        finally:
            self.dialect = dialect
            self._tokens[index] = token
            self._advance(0)
        for kind in node.find_all(exp.DataType) if node else ():
            name = kind.args.get("kind")        # a node or plain text, by dialect
            if _NAME in (name.sql() if isinstance(name, exp.Expression) else name or ""):
                kind.set("kind", exp.Var(this=self._written_path(index)))
        return node

    def _written_path(self, index: int) -> str:
        """The dotted name from token `index` as the source writes it, quotes and all."""
        parts = [self._tokens[index]]
        while (index + 2 < len(self._tokens)
               and self._tokens[index + 1].token_type is TokenType.DOT):
            parts.append(self._tokens[index + 2])
            index += 2
        return ".".join(self.sql[part.start:part.end + 1] for part in parts)

    def _names_builtin(self, token: Token) -> bool:
        """Whether sqlglot would read quoted `token` as a type of its own."""
        if token.token_type is not TokenType.IDENTIFIER or self.sql[token.start] == "[":
            return False
        try:
            inner = self.dialect.tokenize(token.text)
        except TokenError:      # `"Foo's"`, which sqlglot reads as a name too
            return False
        return bool(inner) and inner[0].token_type in self.TYPE_TOKENS


def _reading(dialect: type) -> type:
    """`dialect`, reading a quoted type as a name."""
    parser = type(f"_Quoted{dialect.__name__}Parser", (QuotedTypesMixin, dialect.Parser), {})
    return type(f"{dialect.__name__}Reading", (dialect,),
                {"Parser": parser, "Tokenizer": dialect.Tokenizer})


# The dialect each comparison parse reads with.
READINGS = {name: _reading(dialect) for name, dialect in (
    ("postgres", Postgres), ("redshift", Redshift), ("snowflake", Snowflake),
    ("databricks", Databricks), ("tsql", TSQLReading))}
