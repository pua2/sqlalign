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
import functools
import itertools

import sqlglot
from sqlglot import exp

from sqlalign import sqlcache
from sqlalign.casing import active_style, neq_operator, render_expr, source_sql
from sqlalign.ir import Line, Seg, comment_seg, is_line_comment, split_trailing_comments
from sqlalign.layout import Unsupported, block_item_head
from sqlalign.written import like_operator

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
    for i, (kw, cond) in enumerate(zip(keywords, conditions, strict=False)):
        segs, extra = _render_condition(cond, scope, body_col, group_counter, dialect, width)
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
    return lines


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
    if body_col + len(f"{lhs} {op} {render_expr(subquery, dialect)}") <= width.limit(body_col):
        return None
    try:
        guard_subquery(subquery, allow_alias=False)
        open_col = body_col + len(lhs) + 1 + len(op) + 1
        open_segs, trailing = subquery_body(subquery.this, dialect, width, open_col + 1)
    except Unsupported:
        return None
    return [Seg(lhs), Seg(op), *open_segs], trailing


def in_list_parts(cond, dialect):
    """`(lhs, keyword, values)` for a plain `lhs [NOT] IN (a, b, ...)` of two or
    more values, in the text the generator prints them, or None."""
    negation = ""
    node = cond
    if isinstance(cond, exp.Not) and isinstance(cond.this, exp.In):
        node, negation = cond.this, "NOT "
    if (not isinstance(node, exp.In) or node.args.get("query") is not None
            or any(node.args.get(k) for k in ("unnest", "field"))):
        return None
    values = [render_expr(e, dialect) for e in node.args.get("expressions", [])]
    if len(values) < 2:
        return None
    return render_expr(node.this, dialect), negation + "IN", values


def stacked_value_rows(values, col):
    """The values of a stacked list, one per row at `col` (first four in, later
    ones behind a leading comma), and the closing `)` alone at `col`."""
    rows = [Line(col, [block_item_head(i), Seg(text)]) for i, text in enumerate(values)]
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
    if body_col + len(f"{lhs} {keyword} ({', '.join(values)})") <= width.limit(body_col):
        return None
    return ([Seg(lhs), Seg(keyword, scope=scope, kind="op"), Seg("(")],
            stacked_value_rows(values, body_col))


def on_condition(cond, scope, col, indent, dialect, width):
    """`(inline_segs, trailing_rows)` for one condition of a JOIN's ON.

    `predicate_segs`, unless the row passes the width and the condition is a long
    `IN (...)` list, a scalar subquery or an `IN (SELECT ...)`. The ON column is
    set by the resolver at render time, so nothing here can hang from the
    condition's own column: these hang from the row's `indent` instead, the list's
    values or the subquery's body four columns in from the closing `)`, which is
    four in from the row.

        JOIN b ON b.k = a.k
              AND b.x = (
                      SELECT MAX(y)
                      FROM c
                  )

    `col` is where the condition starts unpadded: the estimate the width is judged
    by. A subquery the layout declines keeps its one line (or, for `IN (SELECT
    ...)`, declines the statement as before).
    """
    from sqlalign.layout import layout_statement
    from sqlalign.layout.subquery import guard_subquery

    hang = indent + 4
    limit = width.limit(indent)
    parts = in_list_parts(cond, dialect)
    if parts is not None:
        lhs, keyword, values = parts
        if col + len(f"{lhs} {keyword} ({', '.join(values)})") > limit:
            return ([Seg(lhs), Seg(keyword, scope=scope, kind="op"), Seg("(")],
                    stacked_value_rows(values, hang))
    subquery, lhs, keyword = None, None, None
    if type(cond) in _SCALAR_OPS and isinstance(cond.expression, exp.Subquery):
        subquery, lhs = cond.expression, render_expr(cond.this, dialect)
        keyword = neq_operator(cond) if isinstance(cond, exp.NEQ) else _CMP_OP[type(cond)]
        too_long = col + len(f"{lhs} {keyword} {render_expr(subquery, dialect)}") > limit
    elif isinstance(cond, exp.In) and cond.args.get("query") is not None and not any(
            cond.args.get(k) for k in ("unnest", "field")):
        subquery, lhs, keyword = cond.args["query"], render_expr(cond.this, dialect), "IN"
        too_long = len(f"{lhs} IN {render_expr(subquery, dialect)}") > width.limit(0) // 2
    if subquery is not None and too_long:
        try:
            guard_subquery(subquery, allow_alias=False)
            body = layout_statement(subquery.this, dialect, width, anchor=hang + 4)
        except Unsupported:
            if keyword == "IN":
                raise
        else:
            return ([Seg(lhs), Seg(keyword, scope=scope, kind="op"), Seg("(")],
                    [*body, Line(hang, [Seg(")")])])
    return predicate_segs(cond, scope, dialect), []


@functools.cache
def _not_in_reads_as_all(dialect: str) -> bool:
    """Whether `dialect`'s parser reads `x NOT IN (SELECT ...)` as
    `x <> ALL (SELECT ...)` (Snowflake does, on purpose). Asked of sqlglot
    rather than listed, so it follows the parser if that changes."""
    node = sqlglot.parse_one("SELECT 1 WHERE x NOT IN (SELECT 1)", read=dialect)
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


def _render_in_subquery(cond, body_col, dialect, width, negation=""):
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
    lhs = render_expr(cond.this, dialect)
    keyword = negation + "IN"
    lead = [Seg(lhs), Seg(keyword)]
    open_col = body_col + len(lhs) + 1 + len(keyword) + 1
    open_segs, trailing = subquery_body(subquery.this, dialect, width, open_col + 1)
    return lead + open_segs, trailing


def _render_exists(cond, body_col, dialect, width):
    """`EXISTS (SELECT ...)`. Verified empirically
    (pinned sqlglot v30.14): `exp.Exists.this` is the bare inner `Select` --
    unlike `IN`'s `query` arg, there is no `exp.Subquery` wrapper to guard.
    """
    from sqlalign.layout.subquery import subquery_body

    if cond.args.get("expression") is not None:
        raise Unsupported("EXISTS: expression arg")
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

    seg0, trail0 = _render_condition(conditions[0], scope, key_col, group_counter, dialect, width)
    inline = [_prefixed(seg0[0], "("), *seg0[1:]]     # first condition hugs "("
    lines = list(trail0)
    for cond in conditions[1:]:
        segs, trailing = _render_condition(cond, scope, body_col, group_counter, dialect, width)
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


@functools.cache
def _keeps_negated_is_apart(dialect: str) -> bool:
    """Whether `dialect` still distinguishes `x IS NOT NULL` from `NOT x IS NULL`.

    Postgres parses the first as `Is(negate=True)` and the second as
    `Not(Is(...))`, so a `Not(Is(...))` is the author's `NOT ... IS NULL`, and
    printing it as `IS NOT NULL` rewrites SQL they did not write. T-SQL and
    Redshift collapse both spellings onto `Not(Is(...))`; the distinction is gone
    before the layout sees it, and the idiomatic spelling is then the only
    sensible choice.

    The probe uses the NULL spelling and its answer applies ONLY to a NULL (or
    UNKNOWN, which sqlglot folds to NULL) right-hand side. The boolean forms
    collapse even in Postgres -- `x IS NOT TRUE` and `NOT x IS TRUE` are one
    tree -- so for those the idiomatic spelling is the only sensible choice in
    every dialect, and treating them like NULL rewrote `x IS NOT TRUE` into
    `NOT x IS TRUE` with nothing able to notice.

    Probed rather than listed against dialect names, so a parser change upstream
    is followed instead of silently disagreed with.
    """
    where = sqlglot.parse_one("SELECT 1 FROM t WHERE x IS NOT NULL",
                              dialect=dialect).args["where"].this
    return isinstance(where, exp.Is)


def predicate_segs(cond, scope, dialect):
    """Split one predicate into [lhs, op(tagged), rhs] segments.

    Public: also used by fromjoin.py to render ON conditions, which share this
    module's operator-comparison vocabulary (=, !=, BETWEEN, IN, IS, ...) but lay
    out their keyword/joiner column very differently (block-global, alias-driven
    rather than `condition_block`'s anchor-relative keyword rjust).
    """
    if isinstance(cond, exp.Not) and isinstance(cond.this, exp.Is):
        # `x IS NOT NULL` is one shape in postgres (Is with negate=True, handled
        # below) and ANOTHER in T-SQL, which wraps it: Not(Is(...)). Without this
        # the single most common predicate in SQL declined for T-SQL only.
        # Deliberately narrow: only a Not directly wrapping an Is. Every other
        # Not stays declined, which `test_not_exists_passes_through` depends on.
        inner = cond.this
        inner_negated = bool(inner.args.get("negate"))
        if _keeps_negated_is_apart(dialect) and isinstance(inner.expression, exp.Null):
            # Here -- and only here -- the tree still says which spelling the
            # author wrote: `x IS NOT NULL` parses to Is(negate), so a Not
            # wrapping an Is is their `NOT ... IS [NOT] NULL` and is preserved.
            # The inner negate rides along; dropping it turned
            # `NOT x IS NOT NULL` into its logical inverse, which only the
            # re-parse guard stopped from shipping.
            rhs = ("NOT " if inner_negated else "") + render_expr(inner.expression, dialect)
            return [Seg("NOT " + render_expr(inner.this, dialect)),
                    Seg("IS", scope=scope, kind="op"),
                    Seg(rhs)]
        if not inner_negated:
            # One tree serves both spellings here (T-SQL and Redshift for NULL,
            # every dialect for the boolean forms), so which comes out is
            # sqlalign's to pick, and `IS NOT x` is the idiomatic pick.
            lhs = render_expr(inner.this, dialect)
            rhs = "NOT " + render_expr(inner.expression, dialect)
            return [Seg(lhs), Seg("IS", scope=scope, kind="op"), Seg(rhs)]
        # Not(Is(negate)) in a dialect that collapses the spellings has no
        # faithful single-IS rendering; fall through to the decline paths.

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
