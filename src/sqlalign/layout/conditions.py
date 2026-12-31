"""WHERE / HAVING / ON / QUALIFY geometry.

A boolean predicate is flattened at its top level into one condition per line.
The clause keyword and the AND/OR joiners form a right-aligned family (all end at
the same column); the operator of each condition is tagged `kind="op"` so the
resolver right-aligns operators too. Parenthesized groups recurse under a child
scope so their operator column is independent of the parent's.

Column model (all columns absolute, 0-based):
  key_col the block keyword starts here (== Line.indent for every row)
  body_col  = key_col + max_kw + 1, where max_kw is the widest keyword in the
            family (clause keyword and joiners). Each condition body begins here,
            so the keyword occupies [key_col, body_col-2] and one space follows.
A group hangs its first condition directly off "(" (that condition begins at the
group's key_col, hugging the paren) while later conditions get the joiner + body.

`IN (SELECT ...)` and `EXISTS (SELECT ...)` are two more shapes
`_render_condition` special-cases before falling through to `predicate_segs`:
like a group, both recurse a nested body off `body_col`/`key_col` and can
produce `trailing_lines` — but via subquery.py's `layout_statement` recursion
(the subquery's own `SELECT`/FROM/WHERE), not another flattened conjunction —
and both close inline, unlike a group's own `)`. Unlike every
other operator in this module, `IN`'s keyword in this shape is deliberately
UNTAGGED (no scope/kind): excluded from the operator right-alignment family
— matching `EXISTS`, which was always untagged. See `_render_in_subquery`'s
docstring and subquery.py's module docstring for why: the recursed body's
line indents are baked in from `IN`'s NATURAL column, so a resolver-padded
`IN` would silently detach the body from its own `(`. Plain `IN (list)`
(`predicate_segs`, below) is a different code path and still right-aligns.
"""
import contextlib
import contextvars
import functools
import itertools
import sys
from copy import deepcopy
from dataclasses import replace
from typing import NamedTuple

import sqlglot
from sqlglot import exp

from sqlalign import breaks, sqlcache
from sqlalign.align import render
from sqlalign.casing import active_style, neq_operator, render_expr, source_sql
from sqlalign.indent import item_col, step
from sqlalign.ir import Line, Seg, comment_seg, is_line_comment, split_trailing_comments
from sqlalign.layout import Unsupported, block_item_head, verbatim_rows, verbatim_text
from sqlalign.layout.wrap import wrap_overlong
from sqlalign.written import is_prefix_not, like_operator

# Binary comparison / pattern operators whose left and right operands both render
# cleanly via render_expr; the value here is the operator token laid out as the
# right-aligned `op` segment.
# NEQ canonicalizes to "!=" (the house form): sqlglot erases the "!=" vs "<>"
# source spelling at parse (both -> exp.NEQ), so "kept as written" is impossible
# through the AST; "!=" is what every in-house sample uses. Zero semantic
# difference, so this stays ast_equal-safe.
_CMP_OP = {
    exp.EQ: "=", exp.NEQ: "!=", exp.GT: ">", exp.GTE: ">=",
    exp.LT: "<", exp.LTE: "<=", exp.Like: "LIKE", exp.ILike: "ILIKE",
    # The null-safe pair. They are comparison operators like any other: the
    # only reason they declined is that they were missing from this table, and
    # `IS DISTINCT FROM` is the standard way to compare nullable columns.
    exp.NullSafeNEQ: "IS DISTINCT FROM", exp.NullSafeEQ: "IS NOT DISTINCT FROM",
    # Pattern matching beyond LIKE. `!~` / `!~*` are `Not` wrapping these two,
    # handled below: sqlglot prints those as `NOT b ~ 'x'`, but the author
    # wrote an operator and it belongs in the operator column.
    exp.SimilarTo: "SIMILAR TO", exp.RegexpLike: "~", exp.RegexpILike: "~*",
}
_SCALAR_OPS = frozenset({exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE})
_NEGATED_OP = {exp.RegexpLike: "!~", exp.RegexpILike: "!~*"}
# `~` is Postgres's and Redshift's. Elsewhere a regex match is written
# `RLIKE`/`REGEXP` (Snowflake, Databricks) or not at all (T-SQL).
_TILDE_DIALECTS = frozenset({"postgres", "redshift"})


@functools.cache
def _regex_word(sql: str, dialect: str) -> str | None:
    """The one infix word `sql` writes for a regex match (`RLIKE` or `REGEXP`),
    or None when it writes none or both. sqlglot reads both as one node and
    prints neither (`REGEXP_LIKE(a, 'x')`), so the source has to say."""
    words = {t.text.upper() for t in sqlcache.tokens(sql, dialect)
             if t.token_type is sqlglot.TokenType.RLIKE}
    return words.pop() if len(words) == 1 else None


def _regex_op(cond, dialect) -> str | None:
    """The operator for a regex predicate under `dialect`; None to render it
    whole as an expression."""
    if dialect in _TILDE_DIALECTS:
        return _CMP_OP[type(cond)]
    if isinstance(cond, exp.RegexpLike) and cond.args.get("flag") is None:
        # A flags argument (`REGEXP_LIKE(a, 'x', 'i')`) has no infix form.
        return _regex_word(source_sql() or "", dialect)
    return None


# The columns a subquery hung from its `(` needs to its right to stay readable.
_BODY_ROOM = 30


class Tail(NamedTuple):
    """What a condition's last row prints after the condition itself."""

    joiner: str | None = None            # a trailing AND/OR
    comments: tuple[str, ...] = ()
    terminator: int = 0                  # the `;`
    note: int = 0                        # a comment after the `;` on its row


class Opening(NamedTuple):
    """How far a condition's own layout may be opened up to make room for its `Tail`."""

    stack: bool = False                  # a list or a comparison that fits one row does not
    drop: bool = False                   # a subquery's body drops below its condition


_CLOSED = Opening()
_OPENING: contextvars.ContextVar[Opening] = contextvars.ContextVar(
    "sqlalign_opening", default=_CLOSED)
# The conditions already laid out, while tails are counted (`counting_tails`); None while
# they are not. A condition is opened by trying it, and a nested one would be tried again
# for every trial of those around it: three to the power of the depth.
_LAID: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "sqlalign_tails_counted", default=None)
# `(clause tag, terminator, note)`: the clause the statement's `;` follows.
_TERMINATOR: contextvars.ContextVar[tuple[int, int, int] | None] = contextvars.ContextVar(
    "sqlalign_terminator", default=None)
# Holds True once a condition with a list or a subquery in it is laid out (`noting_openable`).
_OPENABLE: contextvars.ContextVar[list | None] = contextvars.ContextVar(
    "sqlalign_openable", default=None)
# `meta` key naming a node, so `_LAID` knows it again in a copy of the tree (`layout.cte`).
_NODE_TAG = "sqlalign_node"
# `meta` key naming a clause's condition, which a copy of the tree keeps (`layout.cte`).
_CLAUSE_TAG = "sqlalign_clause"


@contextlib.contextmanager
def _opening(opening):
    token = _OPENING.set(opening)
    try:
        yield
    finally:
        _OPENING.reset(token)


@contextlib.contextmanager
def noting_openable():
    """Yield a list, left empty when nothing laid out inside this block has a list or a
    subquery in a condition: there is then nothing `counting_tails` could open."""
    found: list[bool] = []
    token = _OPENABLE.set(found)
    try:
        yield found
    finally:
        _OPENABLE.reset(token)


@contextlib.contextmanager
def counting_tails():
    """Inside this block a condition's row counts what follows it (`make_room`). The
    formatter lays a statement out this way when it prints a row past the width without."""
    token = _LAID.set({})
    try:
        yield
    finally:
        _LAID.reset(token)


def counting_terminator(lay_out, root, terminator, note, width) -> list[Line]:
    """`lay_out()`, the rows of the statement `root`; while tails are counted, again with
    its `;` and the note after it counted after the condition the statement ends on, which
    shows only once the statement is laid out."""
    laid = _LAID.get()
    if laid is None:
        return lay_out()
    for tag, child in enumerate(root.walk()):
        child.meta[_NODE_TAG] = tag
    for tag, clause in enumerate(root.find_all(exp.Where, exp.Having, exp.Qualify)):
        clause.this.meta[_CLAUSE_TAG] = tag
    laid.clear()
    lines = lay_out()
    end = lines[-1].ends
    if not terminator or end is None or width.width == width.OFF:
        return lines
    token = _TERMINATOR.set((end, terminator, note))
    try:
        return lay_out()
    finally:
        _TERMINATOR.reset(token)


def _printed_widths(indent, head, segs, rows, tail, dialect, width) -> list[int]:
    """The width of each row of one condition as it will be printed: its tail attached, a
    row the wrap pass can break broken, and alignment padding given up where it would pass
    the width."""
    lines = deepcopy([Line(indent, [*head, *segs]), *rows])
    if tail.joiner:
        content, comments = split_trailing_comments(lines[-1].segs)
        content[-1].text += " " + tail.joiner
        lines[-1].segs = [*content, *comments]
    lines[-1].segs.extend(comment_seg(comment) for comment in tail.comments)
    lines = wrap_overlong(lines, dialect, width, tail.terminator)
    style = active_style()
    after = tail.terminator + tail.note
    text = render(lines, align=style.align,
                  width=width if style.align_within_width else None,
                  reserve=after, max_gap=style.align_max_gap)
    # The rows the `*_layout = "expanded"` knobs will break.
    text = breaks.apply(text, text, dialect, replace(style, keep_line_breaks=False))
    widths = [len(row) for row in text.rstrip("\n").split("\n")]
    widths[-1] += after
    return widths


def make_room(cond, lay_out, counter, indent, head, tail, dialect, width):
    """`lay_out()`, the `(segs, rows)` of the condition `cond`, which follows `head` on a
    row at `indent`; `counter` numbers the groups it holds. While tails are counted, a
    condition whose tail takes its last row past the width is opened up (`Opening`) as far
    as it takes for every row to fit; where nothing fits, it stays. Comments alone open
    only a subquery already over several rows, as in a JOIN's ON."""
    laid = _LAID.get()
    if laid is None:
        openable = _OPENABLE.get()
        if openable is not None and not openable and cond.find(exp.In, exp.Query):
            openable.append(True)
        return lay_out()
    key = (cond.meta.get(_NODE_TAG, id(cond)), indent, " ".join(seg.text for seg in head),
           tail, counter[0])
    if key not in laid:
        result = _made_room(lay_out, indent, head, tail, dialect, width)
        laid[key] = (cond, result, counter[0])           # `cond` kept, so its id is
    _, result, counter[0] = laid[key]
    return deepcopy(result)


def _made_room(lay_out, indent, head, tail, dialect, width):
    with _opening(_CLOSED):         # not what opens the condition around this subquery
        laid = lay_out()
    if not any(tail):
        return laid
    limit = width.limit(indent)

    def last_row(after):
        return _printed_widths(indent, head, *laid, after, dialect, width)[-1]

    if last_row(tail) <= limit:
        return laid
    if ((tail.comments or tail.note)
            and last_row(tail._replace(comments=(), note=0)) <= limit):
        openings = [Opening(drop=True)]
    else:
        openings = [Opening(stack=True), Opening(stack=True, drop=True)]
    for opening in openings:
        with _opening(opening):
            opened = lay_out()
        if max(_printed_widths(indent, head, *opened, tail, dialect, width)) <= limit:
            return opened
    return laid


def condition_block(keyword, node, scope, anchor, dialect, width):
    """Lay out the predicate `node` introduced by `keyword` at column `anchor`."""
    conditions, joiner = split_conjunction(node)
    keywords = [keyword] + ([joiner] * (len(conditions) - 1) if joiner else [])
    max_kw = max(len(k) for k in keywords)
    style = active_style()
    # In a river the whole keyword family right-aligns to the gutter rather than
    # to its own widest member, so WHERE/AND land in the same column FROM and
    # SELECT do. A JOIN's ON is not a root clause and keeps its local geometry.
    if style.clause_keyword_align == "river" and keyword in ("WHERE", "HAVING"):
        max_kw = max(max_kw, style.river_gutter)
    # `body_col` is identical under either boolean position: only the AND/OR
    # moves; see `joiner_head`.
    body_col = anchor + max_kw + 1
    group_counter = [0]
    lines = []
    trailing = style.boolean_operator_position == "trailing"
    terminator = _TERMINATOR.get()
    for i, (kw, cond) in enumerate(zip(keywords, conditions, strict=False)):
        written = verbatim_text(cond, dialect)
        if written is not None:
            first = Seg(written[0], written=True)
            segs, extra = [first], verbatim_rows(first, written[1], body_col)
        else:
            last = i == len(conditions) - 1
            tail = Tail(
                joiner if trailing and not last else None,
                _comments_behind(cond, None if last else conditions[i + 1]),
                *(terminator[1:] if last and terminator
                  and terminator[0] == node.meta.get(_CLAUSE_TAG) else ()))
            start = group_counter[0]

            def lay_out(cond=cond, start=start):
                group_counter[0] = start
                return _render_condition(cond, scope, body_col, group_counter, dialect, width)

            before = cond.meta.get("sqlalign_lead")
            head = [Seg(kw.rjust(max_kw))]
            if before is not None and not ("\n" in before or is_line_comment(before)):
                head.append(comment_seg(before))
            segs, extra = make_room(cond, lay_out, group_counter, anchor, head, tail, dialect,
                                    width)
        # Comments the engine attached to this condition (comments.py). Same
        # placement rule the select list uses, and for the same reason: a `--`
        # or multi-line comment cannot share a row with content that follows it,
        # so it takes the END of the row above, which is also where the author
        # wrote it, and the only idempotent spelling.
        lead = cond.meta.get("sqlalign_lead")
        above = list(cond.meta.get("sqlalign_above", ()))
        if lead is not None and ("\n" in lead or is_line_comment(lead)):
            if lines:
                lines[-1].segs.append(comment_seg(lead))
            else:
                above.insert(0, lead)
            lead = None
        head = Seg(kw.rjust(max_kw)) if i == 0 else joiner_head(kw, max_kw, lines[-1].segs)
        row = [head, *([comment_seg(lead)] if lead is not None else []), *segs]
        lines.append(Line(anchor, row, above))
        lines.extend(extra)
        trail = cond.meta.get("sqlalign_trail")
        if trail is not None:
            lines[-1].segs.append(comment_seg(trail))
    lines[-1].ends = node.meta.get(_CLAUSE_TAG)
    return lines


def _comments_behind(cond, following) -> tuple[str, ...]:
    """The comments `condition_block` writes after `cond`'s last row: its own trailing one
    and, moved up from the condition that follows, a `--` or many-line one that leads it."""
    lead = following.meta.get("sqlalign_lead") if following is not None else None
    if lead is not None and not ("\n" in lead or is_line_comment(lead)):
        lead = None
    return tuple(c for c in (cond.meta.get("sqlalign_trail"), lead) if c is not None)


def joiner_head(joiner, max_kw, prev_segs):
    """The head segment of a continuation (AND/OR) row, right-justified to
    `max_kw` so every keyword in the family ends at the same column.

    With trailing booleans the joiner instead rides the END of the preceding
    row (`prev_segs`, appended to in place) and the head becomes blank of the
    same width, so the condition column is identical in both modes: only the
    operator moves. `prev_segs` must be the segs of whatever row ACTUALLY
    precedes this one, never the block's keyword row: a condition that itself
    spans rows (a group, an `IN (SELECT ...)`) leaves its own last row on top,
    and that is where the joiner belongs.

    Public: also used by case.py, whose long-form WHEN/AND/OR family is this
    same geometry with "WHEN" standing in for the clause keyword.
    """
    if active_style().boolean_operator_position == "trailing":
        # Before any trailing comment, never after it: a `--` runs to end of
        # line, so a joiner appended past one is INSIDE it and the condition
        # below loses its AND/OR entirely.
        content, comments = split_trailing_comments(prev_segs)
        content[-1].text += " " + joiner
        prev_segs[:] = [*content, *comments]
        return Seg(" " * max_kw)
    return Seg(joiner.rjust(max_kw))


def _render_condition(cond, scope, body_col, group_counter, dialect, width):
    """Return (inline_segs, trailing_lines) for one condition.

    `inline_segs` are placed on the current row (after this block's keyword);
    `trailing_lines` are any additional full rows (groups, and
    `IN (SELECT ...)` / `EXISTS (SELECT ...)`, produce them). `body_col` is the
    absolute column the inline content will start at — used to place the "("
    of a nested group, or of an IN/EXISTS subquery's body (subquery.py).
    """
    if isinstance(cond, exp.Paren):
        return _render_group(cond, scope, body_col, group_counter, dialect, width)
    if isinstance(cond, exp.In) and cond.args.get("query") is not None:
        return _render_in_subquery(cond, body_col, dialect, width)
    if isinstance(cond, exp.Exists):
        return _render_exists(cond, body_col, dialect, width)
    # The subquery forms of the same negation. They are peeled HERE rather than
    # in `predicate_segs` because both emit trailing lines whose indents are
    # baked in from the natural column, so `NOT ` has to widen `body_col` by
    # its own length or the body detaches from its `(`.
    if isinstance(cond, exp.Not) and isinstance(cond.this, exp.Exists):
        segs, trailing = _render_exists(cond.this, body_col + len("NOT "), dialect, width)
        return [Seg("NOT"), *segs], trailing
    if _written_not_in(cond, dialect):
        # Snowflake reads `x NOT IN (SELECT ...)` as `x <> ALL (SELECT ...)`,
        # on purpose (its NOT IN semantics). Laid out as the NOT IN written.
        written = exp.In(this=cond.this, query=exp.Subquery(this=cond.expression.this))
        return _render_in_subquery(written, body_col, dialect, width, negation="NOT ")
    if (isinstance(cond, exp.Not) and isinstance(cond.this, exp.In)
            and cond.this.args.get("query") is not None):
        # `x NOT IN (SELECT ...)`, not `NOT x IN (SELECT ...)`: both are valid
        # and mean the same thing, but only one is how anyone writes it. not
        # goes on the keyword, which is also what keeps the body under its own
        # paren, since the keyword's own width feeds `open_col`.
        if is_prefix_not(cond):
            return _render_in_subquery(cond.this, body_col, dialect, width, lhs_prefix="NOT ")
        return _render_in_subquery(cond.this, body_col, dialect, width, negation="NOT ")
    for shaped in (_render_scalar_comparison, _render_in_list):
        rendered = shaped(cond, scope, body_col, dialect, width)
        if rendered is not None:
            return rendered
    return predicate_segs(cond, scope, dialect), []


def _render_scalar_comparison(cond, scope, body_col, dialect, width):
    """`lhs <op> (SELECT ...)` whose one-line row passes the width: the subquery
    is laid out like any query, one column past its `(`.

        WHERE x = (SELECT MAX(y)
                   FROM b
                   WHERE b.k = a.k)

    The operator is deliberately UNTAGGED, for the reason `IN (SELECT ...)`'s is
    (see `_render_in_subquery`): the body's indents are fixed here, from the
    natural column of its `(`, so an operator the resolver padded would detach
    it. Only a subquery on the right of `=`, `!=`, `>`, `>=`, `<` or `<=` is
    laid out; any other shape, or a subquery the layout declines, keeps its one
    line. Returns None for those.
    """
    from sqlalign.layout.subquery import guard_subquery, subquery_body

    if type(cond) not in _SCALAR_OPS or not isinstance(cond.expression, exp.Subquery):
        return None
    subquery = cond.expression
    op = neq_operator(cond) if isinstance(cond, exp.NEQ) else _CMP_OP[type(cond)]
    lhs = render_expr(cond.this, dialect)
    one_row = f"{lhs} {op} {render_expr(subquery, dialect)}"
    opening = _OPENING.get()
    if not opening.stack and body_col + len(one_row) <= width.limit(body_col):
        return None
    try:
        guard_subquery(subquery, allow_alias=False)
        if opening.drop and (dropped := _dropped_if_opened(
                [Seg(lhs), Seg(op)], subquery.this, body_col, dialect, width)):
            return dropped
        open_col = body_col + len(lhs) + 1 + len(op) + 1
        open_segs, trailing = subquery_body(subquery.this, dialect, width, open_col + 1)
    except Unsupported:
        return None
    return [Seg(lhs), Seg(op), *open_segs], trailing


def in_list_parts(cond, dialect):
    """`(lhs, keyword, values)` for a plain `lhs [NOT] IN (a, b, ...)` of two or
    more values, in the text the generator prints them, or None."""
    negation = prefix = ""
    node = cond
    if isinstance(cond, exp.Not) and isinstance(cond.this, exp.In):
        node = cond.this
        if is_prefix_not(cond):
            prefix = "NOT "
        else:
            negation = "NOT "
    if (not isinstance(node, exp.In) or node.args.get("query") is not None
            or any(node.args.get(k) for k in ("unnest", "field"))):
        return None
    values = [render_expr(e, dialect) for e in node.args.get("expressions", [])]
    if len(values) < 2:
        return None
    return prefix + render_expr(node.this, dialect), negation + "IN", values


def stacked_value_rows(values, col):
    """The values of a stacked list, one per row a step in from `col` (the first
    two past the comma that leads the later ones), and the closing `)` alone at
    `col`."""
    rows = [Line(step(col), [block_item_head(i), Seg(text)]) for i, text in enumerate(values)]
    rows.append(Line(col, [Seg(")")]))
    return rows


def _render_in_list(cond, scope, body_col, dialect, width):
    """`lhs [NOT] IN (a, b, ...)` whose one-line row passes the width: the list
    is stacked one value per line, the way an INSERT's column list is, so the
    values hang from the condition and not from the operator column (which the
    resolver pads later, and would detach them from their own `(`).

        WHERE c IN (
                  'a'
                , 'b'
              )

    The row is judged unpadded, the same estimate every width decision here
    makes. Returns None when the list fits, has one value, or is not a plain
    list, which `predicate_segs` then lays out as before.
    """
    parts = in_list_parts(cond, dialect)
    if parts is None:
        return None
    lhs, keyword, values = parts
    one_row = f"{lhs} {keyword} ({', '.join(values)})"
    if not _OPENING.get().stack and body_col + len(one_row) <= width.limit(body_col):
        return None
    return ([Seg(lhs), Seg(keyword, scope=scope, kind="op"), Seg("(")],
            stacked_value_rows(values, body_col))


_FROM_THE_ROW: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "sqlalign_on_from_the_row", default=False)


@contextlib.contextmanager
def lay_on_from_the_row():
    """Inside this block `on_condition` hangs nothing from its condition: a long list or
    subquery is laid out from the join row, the layout a statement had before
    conditions hung. The formatter lays a statement out this way again when the hung
    layout prints a row wider than this one does (`formatter._format_statement`). The
    hung layout is judged by estimates (the column a condition prints in, what follows
    its last row), and a row it shortens can keep a later fallback from firing."""
    token = _FROM_THE_ROW.set(True)
    try:
        yield
    finally:
        _FROM_THE_ROW.reset(token)


def on_condition(cond, scope, col, indent, dialect, width, probe=None, reserve=0):
    """`(inline_segs, trailing_rows)` for one condition of a JOIN's ON.

    `predicate_segs`, unless the row passes the width and the condition is a long
    `IN (...)` list, a scalar subquery or an `IN (SELECT ...)`. The ON column is
    set by the resolver at render time, so the rows below the condition hang from
    its first segment (`_hung`) and follow whatever column that segment is given.
    They are laid out for `col`, where the condition starts once printed: the
    caller measures it (`fromjoin.from_join_lines`) and calls again until the
    two agree. `probe`, a list, receives `(first segment, col)` for each condition
    whose shape depends on its column. `reserve` is what follows the condition's last
    row on its line (a trailing `AND`, comments), which that row's width includes.

        JOIN b ON b.k = a.k
              AND b.x = (SELECT MAX(y)
                         FROM c)

    A list stacks as it does in a WHERE, one value per row four columns in from the
    condition, `)` under it. A subquery opens on the condition's row and its body
    hangs from the `(`; too far right for that, the body sits four columns in from
    the condition and the `)` stands under it (`_render_in_subquery`). Its `IN` or
    operator is untagged, as there, so the `(` stays where the body was laid out. A
    subquery the layout declines keeps its one line (or, for `IN (SELECT ...)`,
    declines the statement as before). Under `lay_on_from_the_row` nothing hangs: a
    list or subquery that does not fit is laid out from the join row.
    """
    from sqlalign.layout import layout_statement
    from sqlalign.layout.subquery import guard_subquery, subquery_body

    from_the_row = _FROM_THE_ROW.get()
    if from_the_row:
        probe, reserve = None, 0
    limit = width.limit(indent)         # the row's own, as the wrap pass judges it
    parts = in_list_parts(cond, dialect)
    if parts is not None:
        lhs, keyword, values = parts
        head = Seg(lhs)
        if col + len(f"{lhs} {keyword} ({', '.join(values)})") + reserve > limit:
            if probe is not None:
                probe.append((head, col))
            room = width.width if width.width != width.OFF else sys.maxsize
            rows = stacked_value_rows(values, col)
            if from_the_row or (_widest(rows, active_style(), reserve) + 1 > room
                                and col > item_col(indent)):
                # Too far right to stack under the condition: from the row, as main did.
                return ([head, Seg(keyword, scope=scope, kind="op"), Seg("(")],
                        stacked_value_rows(values, item_col(indent)))
            return ([head, Seg(keyword, scope=scope, kind="op"), Seg("(")],
                    [_hung(row, head, col) for row in rows])
    subquery, lhs, keyword = None, None, None
    written_not_in = _written_not_in(cond, dialect)
    read = (exp.In(this=cond.this, query=exp.Subquery(this=cond.expression.this))
            if written_not_in else cond)
    if type(cond) in _SCALAR_OPS and isinstance(cond.expression, exp.Subquery):
        subquery, lhs = cond.expression, render_expr(cond.this, dialect)
        keyword = neq_operator(cond) if isinstance(cond, exp.NEQ) else _CMP_OP[type(cond)]
        too_long = col + len(f"{lhs} {keyword} {render_expr(subquery, dialect)}") + reserve > limit
    elif isinstance(inner := (read.this if isinstance(read, exp.Not) else read), exp.In) and (
            inner.args.get("query") is not None and not any(
                inner.args.get(k) for k in ("unnest", "field"))):
        written_in_front = is_prefix_not(read)
        negation = "NOT " if (inner is not read or written_not_in) and not written_in_front else ""
        subquery = inner.args["query"]
        lhs = ("NOT " if written_in_front else "") + render_expr(inner.this, dialect)
        keyword = negation + "IN"
        too_long = len(f"{lhs} {keyword} {render_expr(subquery, dialect)}") > width.limit(0) // 2
    if subquery is not None and too_long:
        head = Seg(lhs)
        try:
            guard_subquery(subquery, allow_alias=False)
            open_col = col + len(lhs) + 1 + len(keyword) + 1
            style = active_style()
            room = width.width if width.width != width.OFF else sys.maxsize
            if not from_the_row and open_col + _BODY_ROOM <= limit:
                body = layout_statement(subquery.this, dialect, width, anchor=open_col + 1)
                if _widest(body, style, reserve) + 2 <= room:     # the `)` and a `;` after it
                    lead, rows = subquery_body(subquery.this, dialect, width, open_col + 1)
                    return _hung_result(head, keyword, lead, rows, col, probe)
            if not from_the_row:
                body = layout_statement(subquery.this, dialect, width, anchor=item_col(col))
                close = Line(col, [Seg(")")])
                if (_widest(body, style) + 1 <= room
                        and _widest([close], style, reserve) + 1 <= room):
                    return _hung_result(head, Seg(keyword), [Seg("(")], [*body, close], col, probe)
            # Nothing hung from the condition fits: from the row, as a long list does.
            hang = item_col(indent)
            body = layout_statement(subquery.this, dialect, width, anchor=item_col(hang))
            if probe is not None:
                probe.append((head, col))
            return ([head, Seg(keyword, scope=scope, kind="op"), Seg("(")],
                    [*body, Line(hang, [Seg(")")])])
        except Unsupported:
            if keyword.endswith("IN"):
                raise
    segs = predicate_segs(cond, scope, dialect)
    if probe is not None and (parts is not None or subquery is not None):
        probe.append((segs[0], col))
    return segs, []


def _hung_result(head, keyword, lead, rows, col, probe):
    """`(segs, rows)` for a subquery hung from `head`, the condition's first segment."""
    if probe is not None:
        probe.append((head, col))
    word = keyword if isinstance(keyword, Seg) else Seg(keyword)
    return [head, word, *lead], [_hung(row, head, col) for row in rows]


def _widest(lines, style, tail=0) -> int:
    """The widest row of `lines` once aligned, as laid out where they stand, with
    `tail` columns more on the last row (what follows it on its line)."""
    from sqlalign.align import render
    text = render([Line(line.indent, [Seg(seg.text, seg.scope, seg.kind) for seg in line.segs])
                   for line in lines], align=style.align)
    *rows, last = (len(row) for row in text.rstrip("\n").split("\n"))
    return max([*rows, last + tail])


def _hung(line, head, col):
    """`line`, laid out for a condition starting at column `col`, hung from `head`,
    the segment the condition really starts with. The alignment column that holds
    the condition is settled at render time, so a body written at `col` would sit
    left of its own `(`; hung, it moves with the condition. A row that already
    hangs from a segment of its own keeps that."""
    if line.hang is None:
        line.hang = (head, int(line.indent) - int(col))
    return line


@functools.cache
def _not_in_reads_as_all(dialect: str) -> bool:
    """Whether `dialect`'s parser reads `x NOT IN (SELECT ...)` as
    `x <> ALL (SELECT ...)` (Snowflake does, on purpose). Asked of sqlglot
    rather than listed, so it follows the parser if that changes."""
    node = sqlcache.parse_one("SELECT 1 WHERE x NOT IN (SELECT 1)", read=dialect)
    return isinstance(node.args["where"].this, exp.NEQ)


def _written_not_in(cond, dialect) -> bool:
    """Whether `cond` is a `<> ALL (SELECT ...)` the statement wrote as
    `NOT IN`, in a dialect whose parser makes one of the other. Elsewhere a
    `<> ALL` node was written `<> ALL`. A statement that writes both forms gets
    NOT IN for every such node, and the token census falls it back to cased."""
    if not (isinstance(cond, exp.NEQ) and isinstance(cond.expression, exp.All)
            and isinstance(cond.expression.this, exp.Select)
            and _not_in_reads_as_all(dialect)):
        return False
    tokens = sqlcache.tokens(source_sql() or "", dialect)
    kinds = [t.token_type for t in tokens]
    return any(a is sqlglot.TokenType.NOT and b is sqlglot.TokenType.IN
               for a, b in itertools.pairwise(kinds))


def _render_in_subquery(cond, body_col, dialect, width, negation="", lhs_prefix=""):
    """`lhs IN (SELECT ...)`. `body_col` is where
    `lhs` itself starts; the subquery's body recurses one column past its own
    "(", which — per the natural (unpadded) flow every segment here composes
    under, see subquery.py's module docstring — sits at
    `body_col + len(lhs) + 1 (space) + len("IN") + 1 (space)`.

    The `IN` keyword is deliberately emitted UNTAGGED (no scope/kind), unlike
    every other WHERE/HAVING operator: the derived-table exclusion
    analogue. If `IN` were tagged into the shared `op` scope, a sibling
    condition with a longer LHS would pad it rightward at render time, but
    the subquery body's line indents are baked in here from the NATURAL
    (unpadded) open-paren column (see subquery.py's module docstring on why
    that's unavoidable) — so a padded `IN` would silently detach the body
    from its own `(`. Leaving `IN` untagged keeps its natural column equal to
    its rendered column, so the two can never diverge. Plain `IN (list)`
    (`predicate_segs`, above) is unaffected and still right-aligns.
    """
    from sqlalign.layout.subquery import guard_subquery, subquery_body

    if any(cond.args.get(k) for k in ("unnest", "field")):
        raise Unsupported("IN (non-list, non-query)")
    subquery = cond.args["query"]
    guard_subquery(subquery, allow_alias=False)
    lhs = lhs_prefix + render_expr(cond.this, dialect)
    keyword = negation + "IN"
    lead = [Seg(lhs), Seg(keyword)]
    open_col = body_col + len(lhs) + 1 + len(keyword) + 1
    if _OPENING.get().drop and (dropped := _dropped_if_opened(
            lead, subquery.this, body_col, dialect, width)):
        return dropped
    if open_col + _BODY_ROOM > width.limit(body_col):
        # The `(` sits too far right for the body to hang from it.
        return _dropped(lead, subquery.this, body_col, dialect, width)
    open_segs, trailing = subquery_body(subquery.this, dialect, width, open_col + 1)
    return lead + open_segs, trailing


def _dropped(lead, select, col, dialect, width):
    """A subquery whose body does not hang from its `(`: `(` ends the condition's row,
    the body sits four columns in from the condition, `)` under the condition."""
    from sqlalign.layout import layout_statement

    body = layout_statement(select, dialect, width, anchor=item_col(col))
    return [*lead, Seg("(")], [*body, Line(col, [Seg(")")])]


def _dropped_if_opened(lead, select, col, dialect, width):
    """`_dropped`, or None for a subquery on one row, which only a condition that may
    also stack is turned into several."""
    segs, rows = _dropped(lead, select, col, dialect, width)
    return (segs, rows) if len(rows) > 2 or _OPENING.get().stack else None


def _render_exists(cond, body_col, dialect, width):
    """`EXISTS (SELECT ...)`. Verified empirically
    (pinned sqlglot v30.14): `exp.Exists.this` is the bare inner `Select` --
    unlike `IN`'s `query` arg, there is no `exp.Subquery` wrapper to guard.
    """
    from sqlalign.layout.subquery import subquery_body

    if cond.args.get("expression") is not None:
        raise Unsupported("EXISTS: expression arg")
    if _OPENING.get().drop and (dropped := _dropped_if_opened(
            [Seg("EXISTS")], cond.this, body_col, dialect, width)):
        return dropped
    open_col = body_col + len("EXISTS") + 1
    open_segs, trailing = subquery_body(cond.this, dialect, width, open_col + 1)
    return [Seg("EXISTS"), *open_segs], trailing


def _render_group(paren, parent_scope, open_col, group_counter, dialect, width):
    """Lay out a parenthesized group opening at column `open_col`.

    The group's operators get their own child scope so they align independently
    of the enclosing block.
    """
    scope = f"{parent_scope}.g{group_counter[0]}"
    group_counter[0] += 1
    conditions, joiner = split_conjunction(paren.this)
    key_col = open_col + 1                       # first char after "("
    keywords = [""] + ([joiner] * (len(conditions) - 1) if joiner else [])
    max_kw = max(len(k) for k in keywords)
    body_col = key_col + max_kw + 1

    # Only the group's last condition shares its row with what follows the group.
    opening = _OPENING.get()
    with _opening(opening if len(conditions) == 1 else _CLOSED):
        seg0, trail0 = _render_condition(conditions[0], scope, key_col, group_counter, dialect,
                                         width)
    inline = [_prefixed(seg0[0], "("), *seg0[1:]]     # first condition hugs "("
    lines = list(trail0)
    for n, cond in enumerate(conditions[1:], 1):
        with _opening(opening if n == len(conditions) - 1 else _CLOSED):
            segs, trailing = _render_condition(cond, scope, body_col, group_counter, dialect,
                                               width)
        # The group's first condition lives INLINE on the caller's row, so the
        # boolean for the first continuation belongs on that row: hence
        # `inline` when no rows of our own exist yet.
        head = joiner_head(joiner, max_kw, lines[-1].segs if lines else inline)
        lines.append(Line(key_col, [head, *segs]))
        lines.extend(trailing)

    if lines:
        lines[-1].segs[-1].text += ")"
    else:
        inline[-1].text += ")"
    return inline, lines


def predicate_segs(cond, scope, dialect):
    """Split one predicate into [lhs, op(tagged), rhs] segments.

    Public: also used by fromjoin.py to render ON conditions, which share this
    module's operator-comparison vocabulary (=, !=, BETWEEN, IN, IS, ...) but lay
    out their keyword/joiner column very differently (block-global, alias-driven
    rather than `condition_block`'s anchor-relative keyword rjust).
    """
    if is_prefix_not(cond):
        # `NOT x IS NULL`, `NOT x IN (...)`, `NOT x BETWEEN ...`, `NOT x LIKE ...`:
        # the NOT was written in front of the operand, so it stays there, in
        # every dialect. The operator keeps its column.
        segs = predicate_segs(cond.this, scope, dialect)
        return [_prefixed(segs[0], "NOT "), *segs[1:]]

    if (isinstance(cond, exp.Not) and isinstance(cond.this, exp.Is)
            and not cond.this.args.get("negate")):
        # `x IS NOT NULL` is one shape in postgres (Is with negate=True, handled
        # below) and ANOTHER elsewhere, which wraps it: Not(Is(...)). Without this
        # the single most common predicate in SQL declined for T-SQL only.
        # Deliberately narrow: only a Not directly wrapping an Is. Every other
        # Not stays declined, which `test_not_exists_passes_through` depends on.
        inner = cond.this
        lhs = render_expr(inner.this, dialect)
        rhs = "NOT " + render_expr(inner.expression, dialect)
        return [Seg(lhs), Seg("IS", scope=scope, kind="op"), Seg(rhs)]

    # `NOT IN (...)` and `NOT BETWEEN ... AND ...`: sqlglot wraps the inner
    # predicate in a `Not`, so peeling it here puts NOT on the operator, where a
    # reader looks for it and where the aligned operator column holds it.
    negation = ""
    if isinstance(cond, exp.Not) and isinstance(cond.this, (exp.In, exp.Between)):
        cond, negation = cond.this, "NOT "

    # `b !~ 'x'` is its own operator, not a negated one, so it keeps the
    # operator column to itself rather than growing a `NOT ` prefix.
    if (isinstance(cond, exp.Not) and type(cond.this) in _NEGATED_OP
            and dialect in _TILDE_DIALECTS):
        inner = cond.this
        return [Seg(render_expr(inner.this, dialect)),
                Seg(_NEGATED_OP[type(inner)], scope=scope, kind="op"),
                Seg(render_expr(inner.expression, dialect))]

    if isinstance(cond, exp.Between):
        # `BETWEEN SYMMETRIC 2 AND 1` means the same as `BETWEEN 1 AND 2` --
        # the bounds may be given in either order. It is one keyword on the
        # operator, and dropping it would change the meaning, which is why it
        # declined rather than being ignored.
        symmetric = " SYMMETRIC" if cond.args.get("symmetric") else ""
        lhs = render_expr(cond.this, dialect)
        low = render_expr(cond.args["low"], dialect)
        high = render_expr(cond.args["high"], dialect)
        return [Seg(lhs), Seg(negation + "BETWEEN" + symmetric, scope=scope,
                              kind="op"),
                Seg(f"{low} AND {high}")]

    if _written_not_in(cond, dialect):
        negation = "NOT "
        cond = exp.In(this=cond.this, query=exp.Subquery(this=cond.expression.this))
    if isinstance(cond, exp.In) and cond.args.get("query") is not None:
        # Reached from a JOIN's ON, whose condition column is set at render time
        # by alignment, so a subquery body cannot hang under its own `(` the way
        # WHERE's does (`_render_in_subquery`). A short one, at most half the
        # width, stays on its row, leaving the other half for the join, alias
        # and ON before it; a longer one declines rather than run past the width.
        lhs = render_expr(cond.this, dialect)
        query = render_expr(cond.args["query"], dialect)
        if len(f"{lhs} {negation}IN {query}") > active_style().width.limit(0) // 2:
            raise Unsupported("IN (subquery) too long for its row")
        return [Seg(lhs), Seg(negation + "IN", scope=scope, kind="op"), Seg(query)]

    if isinstance(cond, exp.In):
        if any(cond.args.get(k) for k in ("unnest", "field")):
            raise Unsupported("IN (non-list)")
        lhs = render_expr(cond.this, dialect)
        vals = ", ".join(render_expr(e, dialect) for e in cond.args.get("expressions", []))
        return [Seg(lhs), Seg(negation + "IN", scope=scope, kind="op"), Seg(f"({vals})")]

    if isinstance(cond, exp.Is):
        lhs = render_expr(cond.this, dialect)
        rhs = ("NOT " if cond.args.get("negate") else "") + render_expr(cond.expression, dialect)
        return [Seg(lhs), Seg("IS", scope=scope, kind="op"), Seg(rhs)]

    if isinstance(cond, exp.Escape):
        # `b LIKE 'x%' ESCAPE '!'` parses as Escape(Like(...)). The escape rides
        # the right-hand segment rather than taking the operator column: it
        # qualifies the pattern, and in the operator column it would align
        # `ESCAPE` under a bare `=`.
        inner = predicate_segs(cond.this, scope, dialect)
        escape = render_expr(cond.expression, dialect)
        return [*inner[:-1], Seg(f"{inner[-1].text} ESCAPE {escape}")]

    op = _CMP_OP.get(type(cond))
    if isinstance(cond, (exp.RegexpLike, exp.RegexpILike)):
        op = _regex_op(cond, dialect)
    if op is None:
        # A predicate with no comparison operator to hold a column: a bare
        # boolean column (`WHERE flag`), a literal (`WHERE false`), a call
        # returning boolean (`WHERE my_check(a)`), a negated group
        # (`WHERE NOT (a AND b)`). There is nothing to tag, so it is one
        # untagged segment that does not participate in the operator column --
        # the same treatment an unaliased table gets in the alias column.
        return [Seg(negation + render_expr(cond, dialect))]
    if isinstance(cond, exp.NEQ):
        op = neq_operator(cond)             # `!=` (house), `<>` or as written -- see casing.py
    if isinstance(cond, (exp.Like, exp.ILike)):
        # `x NOT LIKE 'a'` is one node carrying a flag, not a wrapped `Not`.
        # A symbol spelling (`~~*`, `!~~*`) is printed as written.
        op = like_operator(cond, "NOT " + op if cond.args.get("negate") else op)
    lhs = render_expr(cond.this, dialect)
    rhs = render_expr(cond.expression, dialect)
    return [Seg(lhs), Seg(op, scope=scope, kind="op"), Seg(rhs)]


def split_conjunction(node):
    """Flatten a top-level AND/OR chain into (conditions, joiner).

    Public: shared with fromjoin.py for flattening ON conditions.
    """
    if isinstance(node, exp.And):
        return _flatten(node, exp.And), "AND"
    if isinstance(node, exp.Or):
        return _flatten(node, exp.Or), "OR"
    return [node], None


def _flatten(node, cls):
    out = []
    for side in (node.left, node.right):
        out.extend(_flatten(side, cls) if isinstance(side, cls) else [side])
    return out


def _prefixed(seg, prefix):
    """A copy of `seg` with `prefix` glued to the front of its text."""
    return Seg(prefix + seg.text, scope=seg.scope, kind=seg.kind)
