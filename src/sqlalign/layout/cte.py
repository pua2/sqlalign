"""WITH-clause (CTE) layout.

`WITH name AS (` opens the first CTE at column 0 (`, next AS (` for every CTE
after the first); the CTE body is a full statement, laid out via
`layout_statement` at `anchor=2`; the closing `)` returns to column 0. A blank
line follows every CTE's `)` -- both the ones before the next `, name AS (` and
the one before the final query, which is itself a full statement laid out via
`layout_statement` at `anchor=0` on a `with_`-stripped copy of `node`. The one
before the final query is dropped (`blank_before_query=False`) where the WITH
belongs to a CREATE ... AS or an INSERT: there the query is the statement's
body, and a blank line would make one statement read as two. `blank_after_with`
overrides both: `drop` writes none anywhere, `add` one everywhere.

`layout_with` lays out from column 0 and takes no anchor of its own:
`layout_statement` moves its lines to the caller's anchor. So a WITH nested
anywhere -- inside a subquery's parentheses, a derived table, or another CTE's
body -- lands at the column the enclosing layout gives it.
"""
from sqlglot import exp

from sqlalign.casing import active_style, render_expr
from sqlalign.commas import COMMA_KIND
from sqlalign.indent import step
from sqlalign.ir import Line, Seg
from sqlalign.layout import Unsupported, clause_notes, cte_name


def layout_with(node: exp.Expression, dialect: str, width,
                blank_before_query: bool = True) -> list[Line]:
    from sqlalign.layout import layout_statement

    with_ = node.args["with_"]
    _guard(with_)

    keyword = "WITH RECURSIVE" if with_.args.get("recursive") else "WITH"
    style = active_style()
    trailing = style.comma_position == "trailing"
    # `blank_after_with`: `keep` is the caller's rule, the others override it.
    if style.blank_after_with != "keep":
        blank_before_query = style.blank_after_with == "add"
    lines: list[Line] = []
    for i, cte in enumerate(with_.expressions):
        # `AS MATERIALIZED (` / `AS NOT MATERIALIZED (`: Postgres's optimiser
        # fence: one keyword between `AS` and the paren. It changes planning,
        # so dropping it would change how the query runs.
        materialized = cte.args.get("materialized")
        hint = "" if materialized is None else (
            "MATERIALIZED " if materialized else "NOT MATERIALIZED ")
        # `.alias` returns the identifier's NAME, unquoted, so `WITH "cte" AS`
        # came out as bare `WITH cte AS` -- a different relation in Postgres, and
        # a syntax error whenever the name needs quoting at all. The re-parse
        # guard caught it and passed the statement through, which is the silent
        # decline `column_alias` and `table_alias` document one node type over.
        columns = cte.args["alias"].args.get("columns") if cte.args.get("alias") else None
        names = f" ({', '.join(render_expr(c, dialect) for c in columns)})" if columns else ""
        body = f"{cte_name(cte, dialect)}{names} AS {hint}("
        # This site applies comma position itself rather than going through
        # commas.py's generic pass (like window.py). That pass blanks the comma
        # while KEEPING its width, which is right where the comma head is as wide
        # as the first item's head (`SELECT` vs `     ,`), but a CTE's head is
        # a bare `,` against a `WITH ...` opener, so blanking would indent every
        # later CTE by two columns instead of leaving it at column 0.
        if i == 0:
            segs = [Seg(f"{keyword} {body}")]
        elif trailing:
            segs = [Seg(body)]                     # comma went on the `)` above
        else:
            segs = [Seg(",", kind=COMMA_KIND), Seg(body)]
        lines += clause_notes(cte, "head", [Line(0, segs)])
        lines += layout_statement(cte.this, dialect, width, anchor=step(0))
        close = ")" + ("," if trailing and i < len(with_.expressions) - 1 else "")
        lines += clause_notes(cte, "close", [Line(0, [Seg(close)])])
        if blank_before_query or i < len(with_.expressions) - 1:
            lines.append(Line(0, []))

    query = node.copy()
    query.set("with_", None)
    lines += layout_statement(query, dialect, width, anchor=0)
    return lines


def _guard(with_: exp.With) -> None:
    if with_.args.get("search"):
        raise Unsupported("WITH ... SEARCH")
    if with_.comments:
        raise Unsupported("embedded comment")
    for cte in with_.expressions:
        if cte.comments:
            raise Unsupported("embedded comment")
        if cte.args.get("key_expressions"):
            raise Unsupported("WITH ... CYCLE")
