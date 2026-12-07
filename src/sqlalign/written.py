"""Spellings sqlglot erases at parse time, kept on the node they belong to.

A parse collapses several spellings into one tree: `DATE '2026-09-01'` and
`CAST('2026-09-01' AS DATE)`, `LEN(x)` and `LENGTH(x)`, `UNION` and `UNION
DISTINCT`, `x ~~* y` and `x ILIKE y`, `c NULLS LAST` and `c` (when the dialect
sorts nulls last anyway), a bare `IDENTITY`, `s.p()` and `s.p`, `1 x` and `1 AS
x`. Each generator then prints its own choice, and the token guard declines the
statement because its tokens changed.

The parser half stamps the node with the spelling at the one point where the
tokens are still in hand; the generator half prints it back. A stamp is only
ever read when it is there, so a node built any other way prints exactly as
sqlglot prints it, and the generator half is a no-op for it.

`$$` bodies are parsed statement by statement with the same parser, so a body
gets the same stamps.
"""
from __future__ import annotations

import re

import sqlglot
from sqlglot import exp
from sqlglot.tokens import TokenType

TYPED_LITERAL = "sqlalign_typed_literal"   # Cast: `DATE '...'`, not `CAST('...' AS DATE)`
CALL = "sqlalign_call"                     # a function: its name as written, upper case
LIKE_OPERATOR = "sqlalign_like_operator"   # Like, ILike: `~~`, `~~*`, `!~~`, `!~~*`
DISTINCT = "sqlalign_distinct"             # SetOperation: `UNION DISTINCT`
NULLS = "sqlalign_nulls"                   # Ordered: the `FIRST` or `LAST` after NULLS
KEYWORD = "sqlalign_keyword"               # a column constraint written as a bare keyword
NEQ = "sqlalign_neq"                       # a not-equal's right operand: `<>` or `!=`
BARE_ALIAS = "sqlalign_bare_alias"         # Alias: written without AS
EQ_ALIAS = "sqlalign_eq_alias"             # Alias: T-SQL `alias = expr`, not `expr AS alias`

_BARE_CONSTRAINTS = frozenset({"IDENTITY", "AUTO_INCREMENT", "AUTOINCREMENT"})
_TRIMS = frozenset({"LTRIM", "RTRIM", "BTRIM"})
_NEQ_OPERATORS = frozenset({"<>", "!="})
_LIKE_OPERATORS = frozenset({"~~", "~~*"})
_CALL_NAME = re.compile(r"[A-Za-z_]\w*(?=\()")


def _stamp_like(parse):
    """A RANGE_PARSERS entry for LIKE or ILIKE that records an operator spelled
    with symbols. The parser has just matched the operator, and a `!` before it
    was matched as the NOT of `NOT LIKE`."""
    def parse_like(self, this):
        operator = self._prev
        before = self._tokens[self._index - 2] if self._index >= 2 else None
        node = parse(self, this)
        text = operator.text
        if text in _LIKE_OPERATORS:
            if (before is not None and before.token_type is TokenType.NOT
                    and before.text == "!" and before.end + 1 == operator.start):
                text = "!" + text
            like = node.this if isinstance(node, exp.Escape) else node
            if isinstance(like, (exp.Like, exp.ILike)):
                like.meta[LIKE_OPERATOR] = text
        return node
    return parse_like


class WrittenParser:
    """Parser mixin: stamps what the tree would otherwise lose."""

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        ranges = getattr(cls, "RANGE_PARSERS", None)
        if ranges:
            cls.RANGE_PARSERS = {
                **ranges,
                **{kind: _stamp_like(ranges[kind])
                   for kind in (TokenType.LIKE, TokenType.ILIKE) if kind in ranges}}

    def _parse_type(self, *args, **kwargs):
        start = self._index
        node = super()._parse_type(*args, **kwargs)
        if (isinstance(node, exp.Cast) and isinstance(node.this, exp.Literal)
                and node.this.is_string and start < self._index
                and self._tokens[start].token_type in self.TYPE_TOKENS
                and self._tokens[self._index - 1].token_type is TokenType.STRING):
            node.meta[TYPED_LITERAL] = True
        return node

    def _parse_function_call(self, *args, **kwargs):
        start = self._index
        token = self._curr
        node = super()._parse_function_call(*args, **kwargs)
        if (isinstance(node, exp.Func) and not isinstance(node, exp.Anonymous)
                and token is not None and start + 1 < len(self._tokens)
                and self._tokens[start + 1].token_type is TokenType.L_PAREN
                and token.token_type is not TokenType.IDENTIFIER):
            node.meta[CALL] = token.text.upper()
        return node

    def parse_set_operation(self, this, *args, **kwargs):
        start = self._index
        node = super().parse_set_operation(this, *args, **kwargs)
        if isinstance(node, exp.SetOperation) and node is not this:
            at = start
            while at < self._index and self._tokens[at].token_type not in self.SET_OPERATIONS:
                at += 1
            if (at + 1 < len(self._tokens)
                    and self._tokens[at + 1].token_type is TokenType.DISTINCT):
                node.meta[DISTINCT] = True
        return node

    def _parse_ordered(self, *args, **kwargs):
        node = super()._parse_ordered(*args, **kwargs)
        if isinstance(node, exp.Ordered) and self._index >= 2:
            nulls, side = self._tokens[self._index - 2:self._index]
            if nulls.text.upper() == "NULLS" and side.text.upper() in ("FIRST", "LAST"):
                node.meta[NULLS] = side.text.upper()
        return node

    def _parse_column_constraint(self, *args, **kwargs):
        start = self._index
        node = super()._parse_column_constraint(*args, **kwargs)
        kind = node.args.get("kind") if isinstance(node, exp.ColumnConstraint) else node
        if (isinstance(kind, exp.AutoIncrementColumnConstraint)
                and self._tokens[start].text.upper() in _BARE_CONSTRAINTS
                and self._tokens[start + 1].token_type is not TokenType.L_PAREN):
            kind.meta[KEYWORD] = self._tokens[start].text.upper()
        return node

    def _stamped_operand(self, parse, *args, **kwargs):
        """The operand after `<>` or `!=` is stamped with that operator: the
        parser has just matched it, and no node records which was written."""
        operator = self._prev
        node = parse(*args, **kwargs)
        if (node is not None and operator is not None
                and operator.token_type is TokenType.NEQ and operator.text in _NEQ_OPERATORS):
            node.meta[NEQ] = operator.text
        return node

    def _parse_comparison(self, *args, **kwargs):
        return self._stamped_operand(super()._parse_comparison, *args, **kwargs)

    def _parse_bitwise(self, *args, **kwargs):
        # Spark's grammar reads the operand of a comparison here, not above.
        return self._stamped_operand(super()._parse_bitwise, *args, **kwargs)

    def _parse_alias(self, this, *args, **kwargs):
        start = self._index
        node = super()._parse_alias(this, *args, **kwargs)
        if (isinstance(node, exp.Alias) and node is not this and start < len(self._tokens)
                and self._tokens[start].token_type is not TokenType.ALIAS):
            node.meta[BARE_ALIAS] = True
        return node


def typed_literal_sql(generator, expression: exp.Cast) -> str | None:
    """`DATE '2026-09-01'` for a cast written that way, else None."""
    if expression.meta.get(TYPED_LITERAL):
        return f"{generator.sql(expression, 'to')} {generator.sql(expression, 'this')}"
    return None


def like_operator(node: exp.Expr, default: str) -> str:
    """The operator `node` was written with, or `default`. A negated pattern is
    written as one operator (`!~~*`), so a stamp is used only when it agrees with
    the node's own negation: `b not ~~ 'x'` and `b ! ~~ 'x'` print as `NOT LIKE`
    (`default`) rather than lose the NOT."""
    written = node.meta.get(LIKE_OPERATOR)
    if written and bool(node.args.get("negate")) == written.startswith("!"):
        return written
    return default


def neq_operator(node: exp.Expr, default: str) -> str:
    """The operator a not-equal was written with, or `default`."""
    return node.expression.meta.get(NEQ, default) if node.expression is not None else default


class WrittenGenerator:
    """Generator mixin: prints what `WrittenParser` stamped."""

    def sql(self, expression, key=None, comment=True):
        out = super().sql(expression, key, comment)
        if key is None and isinstance(expression, exp.Expr):
            written = expression.meta.get(CALL)
            if written:
                return self._written_call(expression, written, out)
        return out

    def _written_call(self, node: exp.Expr, written: str, out: str) -> str:
        """`out` with the function named as the author wrote it, when that call
        reads back as this same node. A name the generator keeps is untouched,
        and so is any call whose arguments the swap would change."""
        printed = _CALL_NAME.match(out)
        if isinstance(node, exp.Trim) and written in _TRIMS:
            args = [self.sql(node, "this"), self.sql(node, "expression")]
            candidates = [f"{written}({', '.join(a for a in args if a)})"]
            if args[1]:
                candidates.append(f"{written}({args[1]}, {args[0]})")
        elif printed is not None and printed.group(0) != written:
            candidates = [written + out[printed.end():]]
        else:
            return out
        from sqlalign.casing import parse_dialect

        for candidate in candidates:
            try:
                if sqlglot.parse_one(candidate, read=parse_dialect(self.DIALECT)) == node:
                    return candidate
            except sqlglot.errors.SqlglotError:
                continue
        return out

    def cast_sql(self, expression, safe_prefix=None):
        return (typed_literal_sql(self, expression)
                or super().cast_sql(expression, safe_prefix=safe_prefix))

    def like_sql(self, expression):
        return self._written_like(expression, super().like_sql(expression))

    def ilike_sql(self, expression):
        return self._written_like(expression, super().ilike_sql(expression))

    def _written_like(self, expression, out: str) -> str:
        written = like_operator(expression, "")
        if not written:
            return out
        return f"{self.sql(expression, 'this')} {written} {self.sql(expression, 'expression')}"

    def set_operation(self, expression):
        out = super().set_operation(expression)
        if (expression.meta.get(DISTINCT) and expression.args.get("distinct")
                and "DISTINCT" not in out):
            return re.sub(r"\b(UNION|INTERSECT|EXCEPT)\b", r"\1 DISTINCT", out, count=1)
        return out

    def ordered_sql(self, expression):
        out = super().ordered_sql(expression)
        written = expression.meta.get(NULLS)
        if written and self.NULL_ORDERING_SUPPORTED is not False and "NULLS" not in out:
            return f"{out} NULLS {written}"
        return out

    def autoincrementcolumnconstraint_sql(self, expression):
        return expression.meta.get(KEYWORD) or super().autoincrementcolumnconstraint_sql(
            expression)

    def alias_sql(self, expression):
        if expression.meta.get(EQ_ALIAS):
            return f"{self.sql(expression, 'alias')} = {self.sql(expression, 'this')}"
        alias = self.sql(expression, "alias") if expression.meta.get(BARE_ALIAS) else ""
        if alias:
            return f"{self.sql(expression, 'this')} {alias}"
        return super().alias_sql(expression)

    def pivot_sql(self, expression):
        """A PIVOT or UNPIVOT alias is a table alias: `table_alias_style` says
        whether it takes an AS."""
        from sqlalign.casing import active_style

        out = super().pivot_sql(expression)
        alias = self.sql(expression, "alias")
        suffix = f" AS {alias}"
        if alias and active_style().table_alias_style == "bare" and out.endswith(suffix):
            return f"{out[:-len(suffix)]} {alias}"
        return out
