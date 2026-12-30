"""Set-operation (UNION / INTERSECT / EXCEPT) layout.

sqlglot parses `A op B op C` left-associatively into nested `SetOperation`
nodes: the outermost node's `this` is itself a `SetOperation` over the earlier
arms, and `expression` is the last arm. Recursing `layout_statement` over both
`this` and `expression` therefore naturally unrolls an N-way chain: each level
contributes one more (blank / OPERATOR / blank) separator between the arm it
adds and the ones already laid out, so a 3-way union comes out as
arm / blank / op / blank / arm / blank / op / blank / arm with no special-casing.

Each arm is formatted independently at the same `anchor` ; the operator line sits alone at `anchor`
between two blank lines.

A trailing `ORDER BY` / `LIMIT` / `OFFSET` belongs to the whole operation, not
to its last arm (sqlglot hoists it onto the outermost node, and a parenthesised
arm is the only way to scope one to a single arm). It follows the last arm at
the statement's anchor, with no blank line before it.
"""
from sqlglot import exp

from sqlalign.ir import Line, Seg
from sqlalign.layout import (
    Unsupported,
    arg_phrase,
    clause_notes,
    construct_name,
    guard_args,
    limit_as_top,
    source_tokens,
)
from sqlalign.layout.grouporder import option_lines, order_limit_lines
from sqlalign.written import DISTINCT

# op keyword per SetOperation subclass (verified empirically against pinned
# sqlglot v30.14). `distinct=True` is the default (no ALL) for all three;
# `distinct` is falsy only when the source said "... ALL".
_OP_KEYWORD = {exp.Union: "UNION", exp.Intersect: "INTERSECT", exp.Except: "EXCEPT"}

# SetOperation args this layer lays out. Any other truthy arg (by_name, side,
# kind, on, with_, ...) means "not yet handled" -> passthrough: a BY
# NAME/CORRESPONDING match or an ASOF-style ON is outside this layer's scope.
# `with_` is excluded here on purpose: it is intercepted earlier by
# layout/__init__.py's dispatch, so it would only appear here on a
# malformed/unexpected call.
_ALLOWED_ARGS = {"this", "expression", "distinct", "order", "limit", "offset", "options"}


def layout_setop(node: exp.SetOperation, dialect: str, width, anchor: int = 0) -> list[Line]:

    _guard(node, dialect)
    keyword = _op_text(node, dialect)

    left = _arm_lines(node.this, dialect, width, anchor)
    right = _arm_lines(node.expression, dialect, width, anchor)
    tail = [*order_limit_lines(node, anchor, dialect, width), *option_lines(node, anchor, dialect)]
    operator = clause_notes(node, "op", [Line(anchor, [Seg(keyword)])])
    return [*left, Line(anchor, []), *operator, Line(anchor, []), *right, *tail]


def _arm_lines(arm, dialect, width, anchor):
    """One side of a set operation.

    Usually a bare SELECT. It may also be PARENTHESISED, and there the parens
    are load-bearing rather than decorative: in
    `SELECT a FROM t1 UNION ALL (SELECT b FROM t2 ORDER BY 1)` they scope the
    ORDER BY to the second arm, where without them it orders the whole union.
    `layout_statement` has no case for `exp.Subquery`, so the parenthesised arm
    is laid out here.
    """
    from sqlalign.layout import layout_statement
    from sqlalign.layout.subquery import guard_subquery, subquery_body

    if not isinstance(arm, exp.Subquery):
        return layout_statement(arm, dialect, width, anchor)
    guard_subquery(arm, allow_alias=False)
    open_segs, trailing = subquery_body(arm.this, dialect, width, anchor + 1)
    return [Line(anchor, open_segs), *trailing]


def _op_text(node: exp.SetOperation, dialect: str) -> str:
    base = _OP_KEYWORD.get(type(node))
    if base is None:
        raise Unsupported(construct_name(node, dialect))
    if base == "EXCEPT":
        # Snowflake's `MINUS` is one node with EXCEPT; the source says which.
        written = {text for kind, text in source_tokens(dialect) if kind == "EXCEPT"}
        if written == {"MINUS"}:
            base = "MINUS"
    if not node.args.get("distinct"):
        return f"{base} ALL"
    return f"{base} DISTINCT" if node.meta.get(DISTINCT) else base


def _guard(node: exp.SetOperation, dialect: str) -> None:
    for name, value in node.args.items():
        if value in (None, [], False):
            continue
        if name not in _ALLOWED_ARGS:
            raise Unsupported(arg_phrase("set operation", name))
    if node.args.get("options") and dialect != "tsql":
        raise Unsupported(arg_phrase("set operation", "options"))
    if node.comments:
        raise Unsupported("embedded comment")
    # The row count of a T-SQL `TOP n` rides an arm's SELECT head; there is no
    # trailing LIMIT to print for a combined result, and printing one is SQL
    # SQL Server rejects.
    limit = node.args.get("limit")
    if limit is not None:
        if isinstance(limit, exp.Fetch):
            raise Unsupported("set operation FETCH")
        if not isinstance(limit, exp.Limit) or limit_as_top(dialect):
            raise Unsupported("set operation LIMIT")
        guard_args(limit, {"expression"}, "set operation LIMIT")
    if node.args.get("offset") is not None:
        # T-SQL's parser drops a combined `FETCH NEXT n ROWS ONLY` from the
        # tree altogether, so only the source can say it was written.
        if any(text == "FETCH" for _, text in source_tokens(dialect)):
            raise Unsupported("set operation FETCH")
        guard_args(node.args["offset"], {"expression"}, "set operation OFFSET")
    if node.args.get("order") is not None:
        guard_args(node.args["order"], {"expressions"}, "set operation ORDER BY")
