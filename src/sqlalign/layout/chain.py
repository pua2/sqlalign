"""Over-width operator chains in a select item.

A select item that is a chain of one kind of operator -- `a AND b AND c`,
`a + b - c`, `a || b || c` -- and whose flat row passes the width breaks before
every operator after the first operand. The operands share a column, the item
column, and each operator hangs in the columns to the left of it, ending where
the leading comma does. That is the geometry WHERE gives its AND family, with
the select list's comma column standing in for the clause keyword:

    SELECT a
         , is_x
       AND is_y
       AND is_z AS ok
         , SUM(b)
         - SUM(c) AS net

An alias goes on the last row, in the select list's alias column like any other
item's, so the column is set by that row and not by the width of the whole
chain.

One operand to a row, whatever its length. An operand that is itself a CASE and
passes the width takes the CASE layout at the item column (a wrapper around one
CASE takes `expr.py`'s break); anything else stays on its row.

Under `operator_position = "trailing"` an arithmetic or `||` operator ends the row above
its operand instead, and the operands share the item column.

The pieces are DERIVED, never hand-built: every operand is rendered on its own
and the chain is only broken if its operands and operators, joined by single
spaces, are exactly what the flat render says. A dialect whose generator
rewrites the chain (`||` as `CONCAT(...)`) fails that check and stays one line.

Where the lead-in is too narrow to hang an operator in, two columns clear of
the clause (`AND` under a `select_indent` of 4) each operator leads its row at
the item column, ahead of its operand, and the operands are no longer in one
column; a CASE operand then stays on its row, since its own rows are placed from
the item column.
"""
from dataclasses import replace

from sqlglot import exp

from sqlalign.casing import active_style, render_expr
from sqlalign.ir import Line, Seg, split_trailing_comments
from sqlalign.layout import select_item_col, trailing_alias
from sqlalign.layout.case import case_lines
from sqlalign.layout.conditions import joiner_head, split_conjunction
from sqlalign.layout.expr import nested_break_body

_OPERATORS = {exp.Add: "+", exp.Sub: "-", exp.Mul: "*", exp.Div: "/", exp.Mod: "%",
              exp.DPipe: "||"}

# The least an operator may be indented from the clause column: any less and
# `AND` stands where `SELECT` and `FROM` do.
_MIN_HANG = 2

# Operators that bind alike chain together: `a + b - c` is one chain, but `a + b * c`
# is a sum whose second term is a product, and breaks only at the sum.
_FAMILIES = ((exp.Add, exp.Sub), (exp.Mul, exp.Div, exp.Mod), (exp.DPipe,))


def chain_body(item, anchor, dialect, width):
    """The chain's `list[Line]` (line 0's indent is `anchor`, ready for
    select.py's `_multiline_item_lines` to put the lead-in and the alias on), or
    None when `item` is not an over-width chain this module can break."""
    value = item.this if isinstance(item, exp.Alias) else item
    pairs = _operands(value)
    # An item a comment rides stays on its row: the comment has to sit somewhere
    # on a row that is no longer one, and which row is a decision nothing here
    # makes.
    if pairs is None or item.meta.get("sqlalign_lead") or item.meta.get("sqlalign_trail"):
        return None
    flat = render_expr(value, dialect)
    item_col = select_item_col(anchor)
    end = item_col + len(flat)
    alias = trailing_alias(item, dialect)
    if alias is not None:
        end += 1 + len(alias)
    if end <= width.limit(item_col):
        return None
    texts = [render_expr(node, dialect) for _, node in pairs]
    rebuilt = " ".join(part for (op, _), text in zip(pairs, texts, strict=True)
                       for part in (op, text) if part)
    # Only an operator's own case can differ: the operands are the very text the
    # flat render is made of.
    if rebuilt.lower() != flat.lower():
        return None
    op_width = max(len(op) for op, _ in pairs)
    # Hung to the left of the operands when the lead-in leaves room, which is what
    # keeps them in one column. Under a narrow `select_indent` there is none (an
    # operator in the clause's own column would read as a clause), and
    # each operator then leads its row at the item column, ahead of its operand.
    hung = item_col - 1 - op_width >= anchor + _MIN_HANG
    hang = item_col - 1 - op_width if hung else item_col
    # Once the chain is broken a row is held to the width itself, grace and all
    # the alias included: the grace excuses a line that cannot be helped, and a
    # CASE operand can be.
    tight = replace(width, grace=0)
    tails = [0] * (len(pairs) - 1) + [0 if alias is None else 1 + len(alias)]
    lines = []
    trailing = (pairs[1][0] not in ("AND", "OR")
                and active_style().operator_position == "trailing")
    for (op, node), text, tail in zip(pairs, texts, tails, strict=True):
        body = (_operand_lines(node, text, tail, anchor, item_col, dialect, tight)
                if hung or trailing else [Line(anchor, [Seg(text)])])
        if op and trailing:
            # The operator ends the row above, ahead of any comment there, and every
            # operand stands in the item column.
            content, comments = split_trailing_comments(lines[-1].segs)
            content[-1].text += " " + op
            lines[-1].segs[:] = [*content, *comments]
            body[0].indent = item_col
        elif op:
            if op in ("AND", "OR"):
                head = joiner_head(op, op_width, lines[-1].segs)
            else:
                head = Seg(op.rjust(op_width))
            if hung or head.text.strip():
                body[0].segs.insert(0, head)
            body[0].indent = hang
        lines.extend(body)
    return lines


def _operands(value):
    """`[(operator, operand)]` for a chain of one kind of operator, the first
    operator empty, or None for anything else."""
    if isinstance(value, (exp.And, exp.Or)):
        nodes, joiner = split_conjunction(value)
        return [("", nodes[0]), *((joiner, node) for node in nodes[1:])]
    family = next((f for f in _FAMILIES if isinstance(value, f)), None)
    if family is None:
        return None
    pairs = []
    node = value
    while isinstance(node, family):
        pairs.append((_OPERATORS[type(node)], node.expression))
        node = node.this
    pairs.append(("", node))
    pairs.reverse()
    return pairs


def _operand_lines(node, text, tail, anchor, item_col, dialect, width):
    """One operand's rows, line 0 at `anchor` so the caller can put whatever
    leads it in front: its flat text, unless it is a CASE or a call around one
    CASE and passes the width from the item column. `tail` is what follows it on
    its row (the alias, for the last)."""
    if item_col + len(text) + tail > width.limit(item_col):
        if isinstance(node, exp.Case):
            return case_lines(node, anchor, dialect, width)
        broken = nested_break_body(node, anchor, dialect, width, tail)
        if broken is not None:
            return broken
    return [Line(anchor, [Seg(text)])]
