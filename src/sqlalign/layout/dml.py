"""DML layout: INSERT, UPDATE, DELETE, MERGE.

Each statement's clauses start at the anchor column. An INSERT or MERGE column
list (and a MERGE VALUES tuple) stays on one line while it fits the width; a
longer one takes the CREATE TABLE column block: the paren opens the line, items
stack with the first at anchor+4 and leading commas at anchor+2, and the closing
paren sits alone at the anchor. UPDATE/MERGE `SET` assignments right-align `=`
(`kind="op"`) exactly like a WHERE comparison, with the assignment target at
anchor+4 (after `SET `) and leading commas at anchor+2. WHERE and the MERGE
`ON` block reuse `conditions.condition_block`; the SELECT inside an INSERT
and every UPDATE ... FROM source reuse `layout_statement` and the SELECT's
FROM/JOIN block.

Anything outside the modeled shape (ON CONFLICT, RETURNING, DELETE...USING, a
conditional `WHEN MATCHED AND ...`, ...) raises `Unsupported` -> byte-identical
passthrough, so the tool never half-renders a DML statement.
"""
import itertools

from sqlglot import exp

from sqlalign.casing import render_expr
from sqlalign.commas import COMMA_KIND
from sqlalign.ir import Line, Seg, comment_seg
from sqlalign.layout import (
    Unsupported,
    attach_comments,
    block_item_head,
    clause_head,
    comma_clause,
    guard_args,
    head_comments,
    layout_statement,
    source_tokens,
    table_alias,
    table_hints,
    table_name,
)
from sqlalign.layout.conditions import condition_block
from sqlalign.layout.fromjoin import from_join_lines

_INSERT_OK = {"this", "expression", "conflict", "returning", "default", "overwrite"}
_UPDATE_OK = {"this", "expressions", "where", "from_", "returning"}
_DELETE_OK = {"this", "where", "using", "returning", "tables"}
_MERGE_OK = {"this", "using", "on", "whens"}


def dml_lines(node, dialect, width, anchor=0):
    if isinstance(node, exp.Insert):
        return _insert_lines(node, dialect, width, anchor)
    if isinstance(node, exp.Update):
        return _update_lines(node, dialect, width, anchor)
    if isinstance(node, exp.Delete):
        return _delete_lines(node, dialect, width, anchor)
    if isinstance(node, exp.Merge):
        return _merge_lines(node, dialect, width, anchor)
    raise Unsupported(type(node).__name__)


def values_lines(node, dialect, anchor):
    """An INSERT's `VALUES` rows: one tuple per line, stacked with leading commas
    two columns before the tuple: the same geometry the select list uses, and
    `VALUES ` happens to be the same width as `SELECT `, so the commas land in
    the house column without any special case.

        VALUES (1, 'a')
             , (2, 'b');

    A single row stays inline. The tuples themselves are rendered as-is; their
    contents are data, not a structure this layer models, so nothing inside a
    tuple is aligned across rows.
    """
    guard_args(node, {"expressions"}, "VALUES")
    rows = node.expressions
    if not rows or not all(isinstance(r, exp.Tuple) for r in rows):
        raise Unsupported("VALUES: unexpected row shape")
    return comma_clause("VALUES", [render_expr(r, dialect) for r in rows], anchor)


def _verb_line(keyword, anchor, *rest):
    """A DML verb's own line. Goes through `clause_head` so `UPDATE`/`SET`/
    `WHERE` form a river together when one is asked for, instead of the verb
    sitting flush left while its WHERE right-aligns."""
    kw_anchor, kw_text = clause_head(keyword, anchor)
    return Line(kw_anchor, [Seg(kw_text), *rest])


def _table_with_alias(table, dialect):
    """`schema.name alias` — a table reference in UPDATE/DELETE/MERGE, with the
    alias spelled per `Style.table_alias_style`."""
    alias = table_alias(table, dialect)
    name = table_name(table, dialect)
    hints = table_hints(table, dialect)
    return " ".join(part for part in (name, alias, hints) if part is not None)


def _paren_list(head, items, indent, anchor, width):
    """A parenthesised list after `head` (segments already on the row, possibly
    none): `(a, b)` on that row while the whole row fits the width, otherwise
    the CREATE TABLE column block.

        INSERT INTO z (
            id
          , name
        )

    `indent` is the head row's own column and `anchor` the column the block's
    commas and closing paren hang from; they differ only under a river.
    """
    inline = "(" + ", ".join(items) + ")"
    row = " ".join([*(seg.text for seg in head), inline])
    if indent + len(row) <= width.limit(anchor):
        return [Line(indent, [*head, Seg(inline)])]
    lines = [Line(indent, [*head, Seg("(")])]
    for i, text in enumerate(items):
        lines.append(Line(anchor, [block_item_head(i), Seg(text)]))
    lines.append(Line(anchor, [Seg(")")]))
    return lines


def _set_lines(eqs, anchor, scope, dialect, *, flush=False):
    """`SET target = value` assignments: target at anchor+4, leading commas at
    anchor+2, `=` right-aligned across every assignment (`kind="op"`). `flush`
    keeps `SET` at the anchor under a river too, for a MERGE branch whose other
    rows sit there."""
    kw_anchor, kw_text = (anchor, "SET") if flush else clause_head("SET", anchor)
    # The comma keeps sitting two columns before the target, wherever SET put it.
    comma_lead = " " * (kw_anchor + len(kw_text) + 1 - anchor - 2)
    lines = []
    for i, eq in enumerate(eqs):
        head = Seg(kw_text) if i == 0 else Seg(comma_lead + ",", kind=COMMA_KIND)
        row = Line(kw_anchor if i == 0 else anchor, [
            head,
            Seg(render_expr(eq.this, dialect)),
            Seg("=", scope=scope, kind="op"),
            Seg(render_expr(eq.expression, dialect)),
        ])
        lines += attach_comments([row], eq, anchor, lines)
    return lines


def _insert_verb(node, dialect) -> str:
    """`INSERT INTO`, or Databricks `INSERT OVERWRITE`, with `TABLE` after it
    when the statement writes one (Databricks allows `INTO TABLE t`; the
    node does not record it)."""
    verb = "INSERT OVERWRITE" if node.args.get("overwrite") else "INSERT INTO"
    # The head's own INTO/OVERWRITE: the first in the statement.
    pairs = itertools.pairwise(source_tokens(dialect))
    head = next(((a, b) for a, b in pairs if a[0] in ("INTO", "OVERWRITE")), None)
    return verb + " TABLE" if head and head[1][0] == "TABLE" else verb


def _insert_lines(node, dialect, width, anchor):
    guard_args(node, _INSERT_OK)
    this = node.this
    if isinstance(this, exp.Schema):
        table, cols = this.this, this.expressions
    else:
        table, cols = this, []
    target = render_expr(table, dialect)
    if table.args.get("partition") is not None:
        # The house space before a keyword's paren, as `PARTITIONED BY (` has.
        target = target.replace(" PARTITION(", " PARTITION (", 1)
    verb = _verb_line(_insert_verb(node, dialect), anchor, Seg(target))
    if cols:
        lines = _paren_list(verb.segs, [render_expr(c, dialect) for c in cols],
                            verb.indent, anchor, width)
    else:
        lines = [verb]
    # `INSERT INTO t DEFAULT VALUES`: one row, every column its default. There
    # is no body at all, which is why the body check below rejected it.
    if node.args.get("default"):
        lines.append(Line(anchor, [Seg("DEFAULT VALUES")]))
        return lines + _returning_lines(node, dialect, anchor)
    if _returning_first(dialect):
        lines += _returning_lines(node, dialect, anchor)
    body = node.expression
    if body is None or not isinstance(body, (exp.Select, exp.SetOperation, exp.Values)):
        raise Unsupported("INSERT body")
    query = layout_statement(body, dialect, width, anchor, blank_after_ctes=False)
    head_comments(lines, query, body)
    lines += query
    conflict = node.args.get("conflict")
    if conflict is not None:
        lines += _conflict_lines(conflict, dialect, anchor)
    if _returning_first(dialect):
        return lines
    return lines + _returning_lines(node, dialect, anchor)


def _conflict_lines(conflict, dialect, anchor):
    """`ON CONFLICT ... DO NOTHING` / `... DO UPDATE SET ...` (Postgres upsert).

        ON CONFLICT (customer_id) DO UPDATE
        SET email      = EXCLUDED.email
          , updated_at = NOW()

    The assignments reuse the UPDATE geometry: the same `SET`/leading-comma
    stack with the `=` column aligned — because they are the same construct in
    the same statement, and having them differ would be a wart a reader notices
    immediately.
    """
    guard_args(conflict, {"action", "conflict_keys", "constraint", "expressions", "where"},
               "ON CONFLICT")
    target = ""
    if conflict.args.get("constraint") is not None:
        target = f" ON CONSTRAINT {render_expr(conflict.args['constraint'], dialect)}"
    elif conflict.args.get("conflict_keys"):
        keys = ", ".join(render_expr(k, dialect) for k in conflict.args["conflict_keys"])
        target = f" ({keys})"

    action = conflict.args.get("action")
    if action is None:
        raise Unsupported("ON CONFLICT: no action")
    action_text = render_expr(action, dialect).upper()

    head = f"ON CONFLICT{target} {action_text}"
    lines = [Line(anchor, [Seg(head)])]
    assignments = conflict.args.get("expressions")
    if assignments:
        lines += _set_lines(assignments, anchor, f"conflict@{id(conflict)}", dialect)
    where = conflict.args.get("where")
    if where is not None:
        lines += condition_block("WHERE", where.this, f"conflictwhere@{id(conflict)}",
                                 anchor, dialect, None)
    return lines


def _returning_lines(node, dialect, anchor):
    """`RETURNING a, b` / `RETURNING *`, or T-SQL's `OUTPUT inserted.a`.

    Rendered whole by sqlglot rather than rebuilt from its expressions, so `*`
    and a column list spell themselves the same way they do anywhere else.

    The two spellings share the `returning` arg but NOT their position, which is
    why every caller asks `_returning_first` where to put it: Postgres closes the
    statement with RETURNING, while T-SQL's OUTPUT comes BEFORE the body it
    describes. Emitting it last under T-SQL produced `INSERT INTO t (a) SELECT …
    OUTPUT inserted.a`, which SQL Server rejects, and `ast_equal` cannot see
    it, because sqlglot reads its own lenient output back without complaint.
    """
    returning = node.args.get("returning")
    if returning is None:
        return []
    return [Line(anchor, [Seg(render_expr(returning, dialect))])]


def _returning_first(dialect) -> bool:
    """Whether the returning clause precedes the statement body."""
    return dialect == "tsql"


def _update_lines(node, dialect, width, anchor):
    guard_args(node, _UPDATE_OK)
    lines = [_verb_line("UPDATE", anchor, Seg(_table_with_alias(node.this, dialect)))]
    set_lines = _set_lines(node.expressions, anchor, f"set@{id(node)}", dialect)
    set_lines[0].above = [*node.meta.get("sqlalign_open_above", ()), *set_lines[0].above]
    lines += set_lines
    if _returning_first(dialect):
        lines += _returning_lines(node, dialect, anchor)
    # `UPDATE t SET ... FROM u WHERE u.i = t.i`: Postgres's join-in-an-update,
    # the same shape DELETE's USING has. It sits between SET and the WHERE that
    # references it, which is also where it is written.
    from_ = node.args.get("from_")
    if from_ is not None:
        lines += _update_from_lines(from_, dialect, width, anchor)
    where = node.args.get("where")
    if where is not None:
        lines += condition_block("WHERE", where.this, f"where@{id(node)}", anchor, dialect, width)
    lines += _below_lines(node, anchor)
    if _returning_first(dialect):
        return lines
    return lines + _returning_lines(node, dialect, anchor)


def _below_lines(node, anchor):
    """Own-line comments after the statement's last row (comments.py): rows of
    their own, since nothing follows to sit above."""
    return [Line(anchor, [comment_seg(c)]) for c in node.meta.get("sqlalign_below", ())]


def _update_from_lines(from_, dialect, width, anchor):
    """An UPDATE's FROM: one source stays a plain `FROM t x` row; several
    sources or a join take the SELECT's FROM/JOIN block, so the aliases, ON
    columns and join keywords line up exactly as they do in a query.

    sqlglot hangs `FROM a, b` and `FROM a JOIN b` off the first source's own
    `joins` arg rather than the UPDATE's, so rendering that source whole prints
    the joins inline and the layout below would lose them. They are moved onto a
    stand-in SELECT, which is all `from_join_lines` reads.
    """
    source = from_.this
    joins = source.args.get("joins")
    if not joins and isinstance(source, exp.Table):
        return [Line(anchor, [Seg("FROM"), Seg(_table_with_alias(source, dialect))])]
    base = source.copy()
    base.set("joins", None)
    stand_in = exp.Select(from_=exp.From(this=base),
                          joins=[join.copy() for join in joins or []])
    return from_join_lines(stand_in, anchor, dialect, width)


def _delete_lines(node, dialect, width, anchor):
    guard_args(node, _DELETE_OK)
    tables = node.args.get("tables")
    if tables and dialect != "tsql":
        raise Unsupported("Delete arg: tables")
    if tables:
        # T-SQL's `DELETE t FROM dbo.t t JOIN u ON ...`: the verb names what is
        # deleted from, and the FROM that follows is the join that finds the rows.
        names = ", ".join(render_expr(t, dialect) for t in tables)
        lines = [_verb_line("DELETE", anchor, Seg(names))]
        lines += _update_from_lines(exp.From(this=node.this.copy()), dialect, width, anchor)
    else:
        lines = [_verb_line("DELETE FROM", anchor, Seg(_table_with_alias(node.this, dialect)))]
    # `DELETE FROM t USING u WHERE ...`: Postgres's join-in-a-delete. It is one
    # clause line of table references, the same shape MERGE's USING already had,
    # and it sits between the verb and the WHERE that references it.
    using = node.args.get("using")
    if using:
        refs = using if isinstance(using, list) else [using]
        lines.append(Line(anchor, [Seg("USING"),
                                   Seg(", ".join(_table_with_alias(r, dialect)
                                                 for r in refs))]))
    where = node.args.get("where")
    if where is not None:
        lines += condition_block("WHERE", where.this, f"where@{id(node)}", anchor, dialect, width)
    lines += _below_lines(node, anchor)
    if _returning_first(dialect):
        return lines
    return lines + _returning_lines(node, dialect, anchor)


def _guard_merge_spelling(dialect):
    """`MERGE t` (no INTO) and `WHEN NOT MATCHED BY TARGET` parse to the same tree
    as the spellings printed here, so the tree cannot say they were written and
    printing the other form would respell the statement."""
    words = [text for _, text in source_tokens(dialect)]
    if words[:1] == ["MERGE"] and words[1:2] != ["INTO"]:
        raise Unsupported("MERGE without INTO")
    if any(a == "BY" and b == "TARGET" for a, b in itertools.pairwise(words)):
        raise Unsupported("MERGE ... BY TARGET")


def _merge_lines(node, dialect, width, anchor):
    guard_args(node, _MERGE_OK)
    _guard_merge_spelling(dialect)
    lines = [
        _verb_line("MERGE INTO", anchor, Seg(_table_with_alias(node.this, dialect))),
        Line(anchor, [Seg("USING"), Seg(_table_with_alias(node.args["using"], dialect))]),
    ]
    lines += condition_block("ON", node.args["on"], f"on@{id(node)}", anchor + 2, dialect, width)
    for wh in node.args["whens"].expressions:
        if wh.args.get("condition") is not None:
            raise Unsupported("MERGE conditional WHEN")
        keyword = "WHEN MATCHED" if wh.args.get("matched") else "WHEN NOT MATCHED"
        if wh.args.get("source"):
            # Databricks `WHEN NOT MATCHED BY SOURCE`: rows only in the target,
            # the other side of the merge from a bare NOT MATCHED. (A written
            # `BY TARGET` parses as no qualifier at all, so it is declined.)
            keyword += " BY SOURCE"
        then = wh.args.get("then")
        # The branch's own keywords share its first row; whatever the action
        # carries (SET, a column list, VALUES) hangs two columns under it.
        under = anchor + 2
        if isinstance(then, exp.Update) and not isinstance(then.expressions, list):
            raise Unsupported("MERGE THEN UPDATE without SET")
        if isinstance(then, exp.Update) and any(isinstance(e, exp.Star) for e in then.expressions):
            # Databricks `UPDATE SET *`: every column from the source row. The
            # star renders whole, so `* EXCEPT (c)` keeps its list.
            if len(then.expressions) != 1:
                raise Unsupported("MERGE UPDATE SET * with assignments")
            star = render_expr(then.expressions[0], dialect)
            lines.append(Line(anchor, [Seg(f"{keyword} THEN UPDATE SET {star}")]))
        elif isinstance(then, exp.Insert) and isinstance(then.this, exp.Star):
            star = render_expr(then.this, dialect)
            lines.append(Line(anchor, [Seg(f"{keyword} THEN INSERT {star}")]))
        elif isinstance(then, exp.Update):
            lines.append(Line(anchor, [Seg(f"{keyword} THEN UPDATE")]))
            lines += _set_lines(then.expressions, under, f"mset@{id(wh)}", dialect,
                                flush=True)
        elif isinstance(then, exp.Insert):
            lines.append(Line(anchor, [Seg(f"{keyword} THEN INSERT")]))
            if then.expression is None:
                # sqlglot reads `INSERT DEFAULT VALUES` as a column named
                # `default`, so there is no tree to lay out faithfully.
                raise Unsupported("MERGE INSERT without VALUES")
            cols = then.this.expressions if hasattr(then.this, "expressions") else []
            if cols:
                lines += _paren_list([], [render_expr(c, dialect) for c in cols],
                                     under, under, width)
            vals = then.expression.expressions
            lines += _paren_list([Seg("VALUES")], [render_expr(v, dialect) for v in vals],
                                 under, under, width)
        elif isinstance(then, exp.Var) and str(then.this).upper() == "DELETE":
            # `WHEN MATCHED THEN DELETE`: the whole action is the keyword, and
            # sqlglot keeps it as a Var carrying the case it was written in, so
            # it needs casing here rather than a render (`THEN delete`).
            lines.append(Line(anchor, [Seg(f"{keyword} THEN DELETE")]))
        else:
            raise Unsupported("MERGE THEN " + type(then).__name__)
    return lines
