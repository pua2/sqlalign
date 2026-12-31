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

from sqlalign.casing import active_style, render_expr
from sqlalign.commas import COMMA_KIND
from sqlalign.indent import item_col, step
from sqlalign.ir import Line, Seg, comment_seg
from sqlalign.layout import (
    InvalidInput,
    Unsupported,
    arg_phrase,
    attach_comments,
    block_item_head,
    clause_head,
    clause_notes,
    comma_clause,
    construct_name,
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
from sqlalign.layout.subquery import derived_from_lines
from sqlalign.written import HINTS_BEFORE_ALIAS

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
    raise Unsupported(construct_name(node, dialect))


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
    texts = [render_expr(r, dialect) for r in rows]
    lines = comma_clause("VALUES", texts, anchor)
    style = active_style()
    if style.align and "values" in style.align_targets:
        _align_cells(lines, rows, texts, dialect, f"values@{id(node)}")
    return lines


def _align_cells(lines, rows, texts, dialect, scope):
    """Tag the cells of each `VALUES` row so the alignment pass puts each column of the
    list in one place (`align_targets` `values`):

        VALUES (1,  'ann', 10.5)
             , (22, 'bo',  7)

    Only a list of two or more rows that all have the same number of cells, each cell a
    single row of text that prints back to the tuple as it was. Anything else keeps its
    one segment. The first cell is not tagged: it starts where the row's lead puts it.
    """
    cells = [[render_expr(cell, dialect) for cell in row.expressions] for row in rows]
    width = len(cells[0])
    if (len(rows) < 2 or width < 2 or len(lines) != len(rows)
            or any(len(row) != width or any("\n" in c for c in row) for row in cells)
            or any(text != "(" + ", ".join(row) + ")" for text, row in zip(texts, cells,
                                                                          strict=True))
            or any(not line.segs or line.segs[-1].text != text
                   for line, text in zip(lines, texts, strict=True))):
        return
    for line, row in zip(lines, cells, strict=True):
        pieces = [f"({row[0]},", *(f"{c}," for c in row[1:-1]), f"{row[-1]})"]
        line.segs[-1:] = [Seg(piece, scope=f"{scope}.{j}", kind="cell") if j else Seg(piece)
                          for j, piece in enumerate(pieces)]


def _verb_line(keyword, anchor, *rest):
    """A DML verb's own line. Goes through `clause_head` so `UPDATE`/`SET`/
    `WHERE` form a river together when one is asked for, instead of the verb
    sitting flush left while its WHERE right-aligns."""
    kw_anchor, kw_text = clause_head(keyword, anchor)
    return Line(kw_anchor, [Seg(kw_text), *rest])


def _table_with_alias(table, dialect):
    """`schema.name alias` — a table reference in UPDATE/DELETE/MERGE, with the
    alias as written, and the hint on the side of it the author wrote."""
    alias = table_alias(table, dialect)
    name = table_name(table, dialect)
    hints = table_hints(table, dialect)
    parts = (name, alias, hints)
    if hints is not None and table.args["hints"][0].meta.get(HINTS_BEFORE_ALIAS):
        parts = (name, hints, alias)
    return " ".join(part for part in parts if part is not None)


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
        lines.append(Line(step(anchor), [block_item_head(i), Seg(text)]))
    lines.append(Line(anchor, [Seg(")")]))
    return lines


def _set_lines(eqs, anchor, scope, dialect, width=None, *, flush=False):
    """`SET target = value` assignments: target at anchor+4, leading commas at
    anchor+2, `=` right-aligned across every assignment (`kind="op"`). `flush`
    keeps `SET` at the anchor under a river too, for a MERGE branch whose other
    rows sit there.

    A value that is a subquery passing the width is laid out like any query, its
    body four columns in from the target and its `)` under the target.
    """
    kw_anchor, kw_text = (anchor, "SET") if flush else clause_head("SET", anchor)
    # The comma keeps sitting two columns before the target, wherever SET put it.
    target_col = kw_anchor + len(kw_text) + 1
    comma_lead = " " * (target_col - anchor - 2)
    lines = []
    for i, eq in enumerate(eqs):
        head = Seg(kw_text) if i == 0 else Seg(comma_lead + ",", kind=COMMA_KIND)
        if eq.expression is None:
            star = isinstance(eq, exp.Star)     # Databricks' `SET *`, valid in a MERGE
            raise (Unsupported if star else InvalidInput)("SET without a value")
        target = render_expr(eq.this, dialect)
        value = render_expr(eq.expression, dialect)
        row = Line(kw_anchor if i == 0 else anchor, [
            head,
            Seg(target),
            Seg("=", scope=scope, kind="op"),
            Seg(value),
        ])
        rows = [row]
        if (width is not None and isinstance(eq.expression, exp.Subquery)
                and target_col + len(f"{target} = {value}") > width.limit(anchor)):
            rows = _set_subquery_rows(row, eq.expression, target_col, dialect, width) or rows
        lines += attach_comments(rows, eq, anchor, lines)
    return lines


def _set_subquery_rows(row, subquery, col, dialect, width):
    """`row` with its value opening a laid-out subquery, or None when the
    layout declines the subquery (it then stays on its row)."""
    from sqlalign.layout import layout_statement
    from sqlalign.layout.subquery import guard_subquery

    try:
        guard_subquery(subquery, allow_alias=False)
        body = layout_statement(subquery.this, dialect, width, anchor=item_col(col))
    except Unsupported:
        return None
    row.segs[-1] = Seg("(")
    return [row, *body, Line(col, [Seg(")")])]


def _insert_verb(node, dialect) -> str:
    """`INSERT INTO`, or Databricks `INSERT OVERWRITE`, with `TABLE` after it
    when the statement writes one (Databricks allows `INTO TABLE t`; the
    node does not record it)."""
    verb = "INSERT OVERWRITE" if node.args.get("overwrite") else "INSERT INTO"
    # The head's own INTO/OVERWRITE: the first in the statement.
    tokens = source_tokens(dialect)
    pairs = itertools.pairwise(tokens)
    head = next(((a, b) for a, b in pairs if a[0] in ("INTO", "OVERWRITE")), None)
    at = next((i for i, (_, text) in enumerate(tokens) if text.upper() == "INSERT"), None)
    if dialect == "tsql" and at is not None and at + 1 < len(tokens) and (
            tokens[at + 1][1].upper() not in ("INTO", "OVERWRITE")):
        return "INSERT"                      # T-SQL: `INSERT @r SELECT ...`, as written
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
    close: list[Line] = []
    if isinstance(body, exp.Subquery) and not cols and isinstance(
            body.this, (exp.Select, exp.SetOperation)) and not body.args.get("alias"):
        # `INSERT INTO t (SELECT ...)`: the parentheses are the author's and stay; the
        # query sits inside them, a CTAS `AS (` laid out the same way.
        lines[-1].segs.append(Seg("("))
        close = [Line(anchor, [Seg(")")])]
        body, inner = body.this, step(anchor)
    else:
        inner = anchor
    if body is None or not isinstance(body, (exp.Select, exp.SetOperation, exp.Values)):
        raise Unsupported("INSERT body")
    query = layout_statement(body, dialect, width, inner, blank_after_ctes=False)
    head_comments(lines, query, body)
    lines += [*query, *close]
    conflict = node.args.get("conflict")
    if conflict is not None:
        lines += _conflict_lines(conflict, dialect, width, anchor)
    if _returning_first(dialect):
        return lines
    return lines + _returning_lines(node, dialect, anchor)


def _conflict_lines(conflict, dialect, width, anchor):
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
        raise InvalidInput("ON CONFLICT: no action")
    action_text = render_expr(action, dialect).upper()

    head = f"ON CONFLICT{target} {action_text}"
    lines = [Line(anchor, [Seg(head)])]
    assignments = conflict.args.get("expressions")
    if assignments:
        lines += _set_lines(assignments, anchor, f"conflict@{id(conflict)}", dialect)
    where = conflict.args.get("where")
    if where is not None:
        lines += condition_block("WHERE", where.this, f"conflictwhere@{id(conflict)}",
                                 anchor, dialect, width)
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
    if not node.expressions:
        raise InvalidInput("UPDATE without SET")
    lines = clause_notes(node, "verb", [
        _verb_line("UPDATE", anchor, Seg(_table_with_alias(node.this, dialect)))])
    set_lines = _set_lines(node.expressions, anchor, f"set@{id(node)}", dialect, width)
    set_lines[0].above = [*node.meta.get("sqlalign_open_above", ()), *set_lines[0].above]
    lines += set_lines
    if _returning_first(dialect):
        lines += _returning_lines(node, dialect, anchor)
    # `UPDATE t SET ... FROM u WHERE u.i = t.i`: Postgres's join-in-an-update,
    # the same shape DELETE's USING has. It sits between SET and the WHERE that
    # references it, which is also where it is written.
    from_ = node.args.get("from_")
    if from_ is not None:
        lines += clause_notes(node, "from", _update_from_lines(from_, dialect, width, anchor))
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
        raise Unsupported(arg_phrase("DELETE", "tables"))
    if tables:
        # T-SQL's `DELETE t FROM dbo.t t JOIN u ON ...`: the verb names what is
        # deleted from, and the FROM that follows is the join that finds the rows.
        # With no FROM at all (`DELETE t WHERE ...`) the verb and the name are the
        # whole head; adding a FROM would add a token.
        names = ", ".join(render_expr(t, dialect) for t in tables)
        lines = [_verb_line("DELETE", anchor, Seg(names))]
        if _returning_first(dialect):
            lines += _returning_lines(node, dialect, anchor)
        if node.this:
            lines += _update_from_lines(exp.From(this=node.this.copy()), dialect, width, anchor)
    else:
        lines = clause_notes(node, "verb", [
            _verb_line("DELETE FROM", anchor, Seg(_table_with_alias(node.this, dialect)))])
        if _returning_first(dialect):
            lines += _returning_lines(node, dialect, anchor)
    # `DELETE FROM t USING u WHERE ...`: Postgres's join-in-a-delete. It is one
    # clause line of table references, the same shape MERGE's USING already had,
    # and it sits between the verb and the WHERE that references it.
    using = node.args.get("using")
    if using:
        lines += clause_notes(node, "using", [Line(anchor, [
            Seg("USING"), Seg(", ".join(_using_sources(using, dialect)))])])
    where = node.args.get("where")
    if where is not None:
        lines += condition_block("WHERE", where.this, f"where@{id(node)}", anchor, dialect, width)
    lines += _below_lines(node, anchor)
    if _returning_first(dialect):
        return lines
    return lines + _returning_lines(node, dialect, anchor)


def _merge_verb(dialect):
    """`MERGE INTO` or `MERGE`, as written: `MERGE t` and `MERGE INTO t` parse to the
    same tree, so the tree cannot say which was written and printing the other form
    would respell the statement. `WHEN NOT MATCHED BY TARGET` is the same, and is
    declined."""
    tokens = source_tokens(dialect)
    words = [text for _, text in tokens]
    if any(a == "BY" and b == "TARGET" for a, b in itertools.pairwise(words)):
        raise Unsupported("MERGE ... BY TARGET")
    start = _merge_token(tokens)
    return "MERGE INTO" if tokens[start + 1:start + 2] == (("INTO", "INTO"),) else "MERGE"


def _merge_token(tokens):
    """Where the statement's own `MERGE` is: the first token, or after a WITH clause the
    `MERGE` that follows the parenthesis closing the last CTE. A CTE may itself be named
    `merge` (`WITH merge AS (...)`), so the spelling alone does not say; a name follows
    `WITH`, `RECURSIVE` or a comma, and the verb follows a `)`."""
    if not tokens or tokens[0][0] != "WITH":
        return 0
    depth = 0
    for k, (kind, _) in enumerate(tokens):
        if kind == "L_PAREN":
            depth += 1
        elif kind == "R_PAREN":
            depth -= 1
        elif depth == 0 and kind == "MERGE" and tokens[k - 1][0] == "R_PAREN":
            return k
    return 0


def _using_sources(using, dialect):
    """The table references of a DELETE's `USING a x, b y`. sqlglot hangs every
    source after the first on the first one's own `joins`, as comma joins. A source
    with a real `JOIN` in it keeps those joins inline, as one reference."""
    sources = []
    for ref in using if isinstance(using, list) else [using]:
        joins = ref.args.get("joins") or []
        if any(set(join.args) - {"this"} or not isinstance(join.this, exp.Table)
               for join in joins):
            sources.append(_table_with_alias(ref, dialect))
            continue
        first = ref.copy()
        first.set("joins", None)         # a source renders its own joins inline
        sources.append(_table_with_alias(first, dialect))
        sources.extend(_table_with_alias(join.this, dialect) for join in joins)
    return sources


def _using_lines(using, dialect, width, anchor):
    """A MERGE's `USING source`: one row, unless the source is a subquery that
    passes the width, which is laid out like a derived table in a FROM."""
    row = [Line(anchor, [Seg("USING"), Seg(_table_with_alias(using, dialect))])]
    if (isinstance(using, exp.Subquery)
            and anchor + len(row[0].segs[0].text) + 1 + len(row[0].segs[1].text)
            > width.limit(anchor)):
        try:
            return derived_from_lines(exp.From(this=using), anchor, dialect, width,
                                      keyword="USING")
        except Unsupported:
            return row
    return row


def _merge_insert_parts(then):
    """The column list and the values of a MERGE branch's `INSERT [(cols)] VALUES (...)`.

    sqlglot reads that statement two ways. Most of the time the values are a tuple
    in `expression` and the columns, if any, a tuple in `this`. Redshift's parser,
    with no column list, reads `INSERT VALUES (a)` as a column list holding a call
    to a function named `values`, and leaves `expression` False. `INSERT DEFAULT
    VALUES` has no tree that says so (a column named `default`, or in Redshift that
    aliased `values`), and `INSERT ROW` is BigQuery's: both are declined by name."""
    values, target = then.expression, then.this
    if isinstance(values, exp.Tuple):
        return (target.expressions if isinstance(target, exp.Tuple) else []), values.expressions
    if isinstance(target, exp.Var) and str(target.this).upper() == "ROW":
        raise Unsupported("MERGE INSERT ROW")
    if (isinstance(target, exp.Tuple) and len(target.expressions) == 1
            and isinstance(target.expressions[0], exp.Anonymous)
            and str(target.expressions[0].this).upper() == "VALUES"):
        return [], target.expressions[0].expressions
    raise Unsupported("MERGE INSERT without VALUES")


def _merge_lines(node, dialect, width, anchor):
    guard_args(node, _MERGE_OK | ({"returning"} if dialect == "tsql" else set()))
    verb = _merge_verb(dialect)
    # No `_verb_line`: a river would pad a bare `MERGE`, which starts where `MERGE INTO`
    # does, at the column of its own `USING` and `WHEN` rows.
    lines = clause_notes(node, "verb", [
        Line(anchor, [Seg(verb), Seg(_table_with_alias(node.this, dialect))])])
    lines += clause_notes(node, "using", _using_lines(node.args["using"], dialect, width, anchor))
    lines += clause_notes(node, "on", condition_block(
        "ON", node.args["on"], f"on@{id(node)}", step(anchor), dialect, width))
    for n, wh in enumerate(node.args["whens"].expressions):
        branch = len(lines)
        keyword = "WHEN MATCHED" if wh.args.get("matched") else "WHEN NOT MATCHED"
        if wh.args.get("source"):
            # Databricks `WHEN NOT MATCHED BY SOURCE`: rows only in the target,
            # the other side of the merge from a bare NOT MATCHED. (A written
            # `BY TARGET` parses as no qualifier at all, so it is declined.)
            keyword += " BY SOURCE"
        if wh.args.get("condition") is not None:
            # `WHEN MATCHED AND cond THEN ...`: the condition rides the branch's row.
            keyword += f" AND {render_expr(wh.args['condition'], dialect)}"
        then = wh.args.get("then")
        # The branch's own keywords share its first row; whatever the action
        # carries (SET, a column list, VALUES) hangs two columns under it.
        under = step(anchor)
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
            lines += _set_lines(then.expressions, under, f"mset@{id(wh)}", dialect, width,
                                flush=True)
        elif isinstance(then, exp.Insert):
            cols, vals = _merge_insert_parts(then)
            lines.append(Line(anchor, [Seg(f"{keyword} THEN INSERT")]))
            if cols:
                lines += _paren_list([], [render_expr(c, dialect) for c in cols],
                                     under, under, width)
            lines += _paren_list([Seg("VALUES")], [render_expr(v, dialect) for v in vals],
                                 under, under, width)
        elif isinstance(then, exp.Var) and str(then.this).upper() == "DELETE":
            # `WHEN MATCHED THEN DELETE`: the whole action is the keyword, and
            # sqlglot keeps it as a Var carrying the case it was written in, so
            # it needs casing here rather than a render (`THEN delete`).
            lines.append(Line(anchor, [Seg(f"{keyword} THEN DELETE")]))
        else:
            raise Unsupported("MERGE: a THEN action other than INSERT, UPDATE or DELETE")
        clause_notes(node, f"when{n}", lines[branch:])
    # T-SQL's `OUTPUT` closes a MERGE (it opens an INSERT, UPDATE or DELETE).
    return lines + (_returning_lines(node, dialect, anchor) if dialect == "tsql" else [])
