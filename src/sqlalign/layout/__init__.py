"""Layout dispatch.

`layout_statement` is the single entry point every later task extends: it maps a
parsed sqlglot expression to a list of `Line`s (the alignment resolver then turns
those into text). Node types this layer does not yet lay out raise `Unsupported`,
which the formatter catches and turns into a byte-identical passthrough + warning.

Dispatch order matters: a `with_` arg (a CTE-bearing statement) can sit on either
a Select or a SetOperation (Union/Intersect/Except), so that check runs first and
routes to layout/cte.py, which strips `with_` and recurses back into this same
function for the bare query underneath. SetOperation is checked before Select
since Union et al. are not Select subclasses.

`Unsupported` and `guard_args` (the arg-level form of the same decline, shared by
ddl.py and dml.py) live here because declining is the contract every layout
module is written against, not a detail of any one of them.
"""
import functools
import re

import sqlglot
from sqlglot import exp

from sqlalign.casing import active_style, render_expr, source_sql
from sqlalign.commas import COMMA_KIND
from sqlalign.ir import Line, Seg, comment_seg, is_line_comment
from sqlalign.written import BARE_ALIAS, EQ_ALIAS


class Unsupported(Exception):
    """Raised for any construct this layout layer cannot render byte-exactly.

    Always caught by the formatter, which then passes the statement through
    verbatim. Raising it is therefore the safe way to *decline* a construct;
    never emit a partial/guessed layout for something we do not fully handle.
    """


class Verbatim(Unsupported):
    """A statement left as written by decision rather than as a gap.

    Passed through like any decline, but not reported as one: no warning, not
    counted against --max-declines, and `--report` names it verbatim.
    """


# Commands sqlglot cannot parse (`exp.Command`) that stay exactly as written
# (owner decision, 2026-12-01): session, maintenance and invocation statements
# with nothing to lay out. Any other Command is a gap, and declines with a warning.
_VERBATIM_COMMANDS = frozenset({
    "SET", "RESET", "VACUUM", "CALL", "EXPLAIN", "UNLOAD", "BEGIN", "END",
    "LISTEN", "NOTIFY", "DISCARD", "CHECKPOINT", "REINDEX", "CLUSTER"})
# T-SQL's `SET <option>[, <option>] ON|OFF`, with nothing in it but words.
_SESSION_OPTION = re.compile(
    r"SET\s+[A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*\s+(?:ON|OFF)", re.IGNORECASE)
_OWNER_TO = re.compile(r"\bOWNER\s+TO\b", re.IGNORECASE)


def _is_verbatim(node: exp.Expression) -> bool:
    if not isinstance(node, exp.Command):
        return False
    word = str(node.this).strip().upper()
    if word in _VERBATIM_COMMANDS:
        return True
    rest = node.args.get("expression")      # the unparsed remainder: a str or a Literal
    rest = rest.this if isinstance(rest, exp.Expression) else rest
    return word == "ALTER" and bool(_OWNER_TO.search(str(rest or "")))


def _is_drop_guard(node: exp.Expression) -> bool:
    """T-SQL's `IF <test> DROP <object>`, the existence guard SSMS scripts
    before every re-creatable object: one line with nothing to lay out."""
    branch = node.args.get("true") if isinstance(node, exp.IfBlock) else None
    return (isinstance(branch, exp.Block) and not node.args.get("false")
            and bool(branch.expressions)
            and all(isinstance(e, exp.Drop) for e in branch.expressions))


@functools.cache
def _tokens_of(sql: str, dialect: str) -> tuple[tuple[str, str], ...]:
    try:
        tokens = sqlglot.Dialect.get_or_raise(dialect).tokenize(sql)
    except sqlglot.errors.TokenError:
        return ()
    return tuple((t.token_type.name, t.text.upper()) for t in tokens)


def source_tokens(dialect: str) -> tuple[tuple[str, str], ...]:
    """The statement being rendered as `(token type, uppercase text)` pairs:
    where the tree has lost which of two spellings was written (`TOP` or
    `LIMIT`, `MINUS` or `EXCEPT`), the source still says."""
    return _tokens_of(source_sql() or "", dialect)


def limit_as_top(dialect: str) -> bool:
    """Whether the row limit is spelled `SELECT TOP n` rather than a trailing
    LIMIT: always in T-SQL, which has no LIMIT; in Snowflake when the statement
    writes TOP (one node either way). A statement writing both gets TOP for
    every limit, and the token census falls it back to cased."""
    if dialect == "tsql":
        return True
    return dialect == "snowflake" and any(kind == "TOP" for kind, _ in source_tokens(dialect))


def guard_args(node: exp.Expression, allowed: set[str], label: str | None = None) -> None:
    """Decline `node` if it carries any arg outside `allowed`.

    A statement's shape is modeled arg by arg, so an arg we do not read (INSERT
    ... ON CONFLICT, UPDATE ... FROM, a CREATE TABLE option, ...) would be
    silently dropped from the output. Raising instead turns it into a
    byte-identical passthrough. An arg that is present but empty (None/[]/False)
    carries nothing, so it never trips the guard. `label` names the construct in
    the message where the node type alone is too coarse (`CREATE TABLE` and
    `CREATE PROCEDURE` are both `Create`).
    """
    for name, value in node.args.items():
        if value not in (None, [], False) and name not in allowed:
            raise Unsupported(f"{label or type(node).__name__} arg: {name}")


# One-line statements with no layout to compute, cased from their own source.
# `SET` because its generator respells (`TO` as `=`); the transaction statements
# and `ANALYZE` because there is nothing to lay out and the source is already
# what the author meant (`BEGIN TRANSACTION`, `COMMIT WORK`, `END`).
_FROM_SOURCE = (exp.Set, exp.Transaction, exp.Commit, exp.Rollback, exp.Analyze)


def layout_statement(node: exp.Expression, dialect: str, width, anchor: int = 0,
                     blank_after_ctes: bool = True) -> list[Line]:
    """Lay out `node` at `anchor`. `blank_after_ctes` is False where the WITH is
    part of a CREATE ... AS or an INSERT, so the last CTE's `)` meets its query
    with no blank line between (a top-level WITH ... SELECT keeps it)."""
    from sqlalign.layout import cte as _cte
    from sqlalign.layout import ddl as _ddl
    from sqlalign.layout import dml as _dml
    from sqlalign.layout import select as _select
    from sqlalign.layout import setop as _setop

    if node.args.get("with_") is not None:
        # The CTE layout works from column 0; nested (a WITH inside a subquery's
        # parentheses) it moves to the caller's anchor with everything else.
        # Unshifted it printed at column 0 inside the parentheses (#150).
        lines = _cte.layout_with(node, dialect, width,
                                 blank_after_ctes and not isinstance(node, exp.Insert))
        for line in lines:
            line.indent += anchor
        return lines
    if isinstance(node, (exp.Create, exp.TruncateTable, exp.Grant, exp.Revoke,
                         exp.Alter, exp.Drop, exp.Comment, exp.Declare, exp.Copy)):
        return _ddl.ddl_lines(node, dialect, width, anchor)
    # A GRANT sqlglot could only parse as an unsupported-syntax Command
    # (e.g. GRANT ... ON ALL TABLES IN SCHEMA ...) still gets keyword casing.
    if isinstance(node, exp.Command) and str(node.this).upper() == "GRANT":
        return _ddl.ddl_lines(node, dialect, width, anchor)
    if isinstance(node, _FROM_SOURCE):
        return _source_lines(node, dialect, anchor)
    if isinstance(node, exp.Values):
        return _dml.values_lines(node, dialect, anchor)
    if isinstance(node, (exp.Insert, exp.Update, exp.Delete, exp.Merge)):
        return _dml.dml_lines(node, dialect, width, anchor)
    if isinstance(node, exp.SetOperation):
        return _setop.layout_setop(node, dialect, width, anchor)
    if isinstance(node, exp.Select):
        return _select.layout_select(node, dialect, width, anchor)
    if _is_verbatim(node) or _is_drop_guard(node):
        raise Verbatim(construct_name(node, dialect))
    raise Unsupported(construct_name(node, dialect))


def _source_lines(node, dialect: str, anchor: int):
    """A statement the generator cannot print as written, cased from its source.

    `SET x TO y` is the case this exists for: sqlglot records the assignment but
    not which spelling made it, so its generator always prints `=`, and under
    T-SQL it drops `LOCAL` and `SESSION` outright. There is no layout to
    compute either -- SET is one line -- so the statement is its own source
    with its keywords cased. The transaction statements and `ANALYZE` (see
    `_FROM_SOURCE`) take the same path: one line, nothing to lay out.

    Its own source is the statement without the comments around it: the
    caller keeps those and puts them back, so including them here printed
    them twice. A SET inside a procedure body has no source of its own (sqlglot
    records no span for it), so it is printed by the generator, which for the
    T-SQL forms a body holds (`SET NOCOUNT ON`, `SET @x = ...`) is what was
    written; the safety checks decline any case where it is not.

    Declines when the source is unavailable (nothing set it) or when the node is
    one `sourcecase` cannot separate grammar from content in.
    """
    from sqlalign import sourcecase
    from sqlalign.casing import source_sql
    from sqlalign.formatter import _split_prefix, _split_trailing_comment
    from sqlalign.splitter import scan_rules

    if node.parent is not None:
        return [Line(anchor, [Seg(render_expr(node, dialect))])]
    source = source_sql()
    if source is None or not sourcecase.renders_from_source(node):
        raise Unsupported(construct_name(node, dialect))
    slash = scan_rules(dialect).slash_comment
    own = _split_trailing_comment(_split_prefix(source, slash=slash)[1], dialect=dialect)[0]
    statement = own.strip().rstrip(";").strip()
    keyword_case = active_style().keyword_case
    if dialect == "tsql" and _SESSION_OPTION.fullmatch(statement):
        # `SET NOCOUNT ON`: the option is a keyword. sqlglot reads it as a
        # column compared with a variable, so every word looks like content.
        cased = statement.upper() if keyword_case == "upper" else statement.lower()
    else:
        cased = sourcecase.recase(statement, node, dialect, keyword_case)
    return [Line(anchor, [Seg(cased)])]


# A `CREATE` or `ALTER` sqlglot read as an opaque `Command` is not the construct
# `CREATE`: it is a definition (usually a procedure) its grammar could not parse.
_OPAQUE_DEFINITIONS = frozenset({"CREATE", "ALTER"})
_DEFINED_OBJECT = re.compile(r"(?:OR\s+(?:REPLACE|ALTER)\s+)?(PROC(?:EDURE)?|FUNCTION)\b",
                             re.IGNORECASE)
UNPARSED = "unparsed "


def _unparsed_name(node: exp.Command) -> str:
    rest = node.args.get("expression")
    rest = rest.this if isinstance(rest, exp.Expression) else rest
    found = _DEFINED_OBJECT.match(str(rest or "").lstrip())
    if found is None:
        return f"{UNPARSED}statement"
    return UNPARSED + ("procedure" if found.group(1).upper().startswith("PROC") else "function")


def construct_name(node, dialect: str) -> str:
    """What to call `node` in a decline the user reads.

    Both branches turn a sqlglot class name into something the user can find in
    their own file, which is what CONTRIBUTING asks of every decline.

    `exp.Command` is the catch-all for syntax sqlglot's parser does not model at
    all, so its class name is the same word for every unrelated statement that
    lands there: `SET ROLE reporting` and `RESET ROLE` both read as
    `unsupported construct (Command)`, which describes neither. The keyword
    sqlglot kept on the node is the statement's own name.

    Otherwise, a class named after a SQL keyword is reported as that keyword --
    `Set` as `SET`. Checked against the dialect's own vocabulary rather than a
    list here, so this uppercases `SET` and `PIVOT` while leaving a name that
    only looks like one (`Semicolon`, `Refresh`) alone.
    """
    if isinstance(node, exp.Command) and node.this:
        word = str(node.this).strip().upper()
        if word in _OPAQUE_DEFINITIONS:
            return _unparsed_name(node)
        return word
    name = type(node).__name__
    from sqlglot.tokens import Tokenizer
    if name.upper() in Tokenizer(dialect=dialect).KEYWORDS:
        return name.upper()
    return name


def join_keyword(join: exp.Join) -> str:
    """The join keyword rebuilt from `method`/`side`/`kind` ("NATURAL", "LEFT",
    "INNER", "LEFT OUTER"), ordered the way sqlglot's own generator orders it:
    method, side, kind, "JOIN" -- so `NATURAL LEFT JOIN` comes out in that order
    (verified empirically against pinned sqlglot v30.14).

    Lives here rather than in fromjoin.py because subquery.py needs it too and
    fromjoin.py already imports FROM subquery.py: a shared home is what breaks
    that cycle, and it previously cost a duplicated copy in each module.
    """
    parts = [join.args.get("method"), join.args.get("side"), join.args.get("kind"), "JOIN"]
    return " ".join(p for p in parts if p)


def apply_keyword(join) -> str | None:
    """T-SQL's `CROSS APPLY` / `OUTER APPLY`, which sqlglot holds as a join of
    a lateral table whose `cross_apply` says which; None for any other join."""
    lateral = join.this
    if not isinstance(lateral, exp.Lateral) or lateral.args.get("cross_apply") is None:
        return None
    return "CROSS APPLY" if lateral.args["cross_apply"] else "OUTER APPLY"


COMMA_ROW = object()          # sentinel: this row is the legacy comma form


def row_keyword(join):
    """The keyword that opens a join's row, or `COMMA_ROW` for the legacy form.

    `FROM a, b` parses as a join with no condition and no kind: structurally
    identical to `CROSS JOIN`, so rebuilding it through `join_keyword` would
    emit `FROM a JOIN b`, which Postgres rejects. sqlglot prints the comma form
    instead, and so do we: it is the author's own syntax, and the alternative is
    invalid SQL the re-parse check cannot catch (sqlglot reads its own lenient
    output back happily).

    `FROM a JOIN b` with no condition is itself a syntax error, so nothing that
    parses this way in practice is anything BUT the comma form.
    """
    apply = apply_keyword(join)
    if apply:
        return apply
    if (join.args.get("on") is None and not join.args.get("using")
            and not join.args.get("kind") and not join.args.get("method")):
        return COMMA_ROW
    return join_keyword(join)



def table_name(table: exp.Expression, dialect: str) -> str:
    """A table reference rendered WITHOUT its alias or hints, which the callers
    position themselves. Shared by select.py and fromjoin.py for the same
    cycle-breaking reason as `join_keyword`.

    A table with both its own alias and a PIVOT declines: the alias is written
    before the PIVOT (`FROM u AS u PIVOT(...)`), but the callers put it in the
    alias column after this text, where it would name the pivot result. A
    pivot's own alias (`PIVOT(...) AS p`) renders with the pivot and is fine.
    A TABLESAMPLE the same way, in the dialects that write the alias first
    (`FROM t AS x TABLESAMPLE SYSTEM (10)`); Databricks writes it after."""
    if table.args.get("alias") and table.args.get("pivots"):
        raise Unsupported("table alias with PIVOT")
    if (table.args.get("alias") and table.args.get("sample")
            and not sqlglot.Dialect.get_or_raise(dialect).ALIAS_POST_TABLESAMPLE):
        raise Unsupported("table alias before TABLESAMPLE")
    bare = table.copy()
    bare.set("alias", None)
    bare.set("hints", None)
    return render_expr(bare, dialect)


def table_hints(table: exp.Expression, dialect: str) -> str | None:
    """A table's T-SQL hints (`WITH (NOLOCK)`), which go AFTER its alias.

    Rendered with the name, they came before it (`t WITH (NOLOCK) x`), which
    T-SQL reads differently, so every such statement declined.
    """
    hints = table.args.get("hints") if isinstance(table, exp.Table) else None
    return " ".join(render_expr(h, dialect) for h in hints) if hints else None


def comma_clause(keyword, texts, anchor, comments=None):
    """Keyword + comma-stacked terms, one per line with a leading comma two
    columns before the term; a single term stays inline.

    Shared by grouporder.py (GROUP BY / ORDER BY) and dml.py (an INSERT's VALUES
    rows), which is why it lives here rather than in either: the same reason
    `join_keyword` and `table_name` do.

    `comments` is an optional `[(lead, trail, above)]`, one triple per term, from
    the comment engine. It is passed rather than read off the nodes because this
    function is handed rendered TEXT: the terms arrive as strings, which is
    exactly why comments in these clauses declined until the pair came with
    them.
    """
    kw_anchor, kw_text = clause_head(keyword, anchor)
    pairs = list(comments or [(None, None, ())] * len(texts))
    # Nothing precedes the FIRST term inside this clause, so an off-row comment
    # leading it takes the line above the keyword, at the keyword's own column
    # (a river's, not the anchor). Without this it rode the keyword row and a
    # `--` swallowed the term after it.
    lines = []
    first_lead = pairs[0][0]
    above = list(pairs[0][2])
    if _off_row(first_lead):
        above.insert(0, first_lead)
        first_lead = None
    head = Line(kw_anchor, [Seg(kw_text), *_lead_segs(first_lead), Seg(texts[0])], above)
    if len(texts) <= 1:
        return _with_trail([*lines, head], pairs[0][1], kw_anchor, first_lead)
    # The comma sits two columns before the term, wherever the keyword put it.
    term_col = kw_anchor + len(kw_text) + 1
    lead = " " * (term_col - anchor - 2)
    lines.append(head)
    lines = _with_trail(lines, pairs[0][1], kw_anchor, first_lead)
    for t, (item_lead, item_trail, item_above) in zip(texts[1:], pairs[1:], strict=False):
        # A `--` or multi-line comment cannot share a row with what follows it,
        # so it takes the end of the row above: the same rule select.py and
        # conditions.py use, and the only idempotent one.
        if _off_row(item_lead):
            lines[-1].segs.append(comment_seg(item_lead))
            item_lead = None
        # Comma as its own Seg (relocatable by commas.py); render's inter-seg
        # space reproduces the house `lead + ", " + term` exactly.
        lines.append(Line(anchor, [Seg(lead + ",", kind=COMMA_KIND),
                                   *_lead_segs(item_lead), Seg(t)], list(item_above)))
        lines = _with_trail(lines, item_trail, anchor, item_lead)
    return lines


def block_item_head(i: int) -> Seg:
    """The head of row `i` in a parenthesised list stacked one item per line
    (a CREATE TABLE's columns, an INSERT's column list, a long `IN (...)`).
    render()'s space after a three-character head puts the first item four
    columns in and a leading comma two."""
    return Seg(" " * 3) if i == 0 else Seg("  ,", kind=COMMA_KIND)


def attach_comments(lines, node, anchor, before=None):
    """Apply `node`'s comment-engine annotations to the rows just emitted.

    `lines` are this row's own lines; `before` is whatever precedes them, so an
    off-row comment can take the end of the row above: the placement every
    other site uses, and the only idempotent one. With nothing above, it takes a
    row of its own at `anchor`.
    """
    lead = node.meta.get("sqlalign_lead")
    trail = node.meta.get("sqlalign_trail")
    out = list(lines)
    out[0].above = list(node.meta.get("sqlalign_above", ()))
    if lead is not None:
        if _off_row(lead):
            if before:
                before[-1].segs.append(comment_seg(lead))
            else:
                out[0].above.insert(0, lead)
        else:
            out[0].segs.insert(1, comment_seg(lead))
    if trail is not None:
        out[-1].segs.append(comment_seg(trail))
    return out


def head_comments(head, query, node):
    """Apply the comments between a statement's head (`head`: an INSERT's rows
    up to its column list, a CREATE ... AS's header) and its query (`query`,
    laid out from `node`): one trailing the head's last row, any on a line of
    their own above the query's first."""
    trail = node.meta.get("sqlalign_head_trail")
    if trail is not None:
        head[-1].segs.append(comment_seg(trail))
    above = node.meta.get("sqlalign_head_above")
    if above:
        query[0].above = [*above, *query[0].above]


def _off_row(comment) -> bool:
    """Whether `comment` must take a row of its own rather than ride one."""
    return comment is not None and ("\n" in comment or is_line_comment(comment))


def _lead_segs(comment):
    return [comment_seg(comment)] if comment is not None else []


def _with_trail(lines, trail, anchor, lead_used):
    """Append a trailing comment to the row just emitted."""
    if trail is not None:
        lines[-1].segs.append(comment_seg(trail))
    return lines


def clause_head(keyword: str, anchor: int, *, hang: bool = False) -> tuple[int, str]:
    """`(line indent, keyword text)` for a ROOT clause keyword.

    Left-aligned (house) this is just `(anchor, keyword)`. In a river the
    keyword is right-aligned so its last character lands on the gutter, which
    puts every clause body in one column:

        SELECT a.foo
          FROM apple a
         WHERE a.id > 0

    Two things do not fit that, and they are not the same case:

    - A **JOIN** goes on the far side of the river, at `gutter + 1`, whatever its
      width (`hang=True`). This is Holywell's own documented rule, and it is
      about joins rather than about long keywords: a bare 4-character `JOIN`
      sitting in the gutter beside a hanging `LEFT JOIN` would read as a
      different clause.
    - An over-long **root** keyword: `GROUP BY` and `ORDER BY` are 8 against a
      gutter of 6: stays at the margin and overhangs the gutter. Sending those
      to the far side too would indent them past `WHERE`, which reads as though
      they were subordinate to it. They are not; they are root clauses, and no
      river guide prints them any other way.

    The gutter is FIXED rather than resolved from the widest keyword present.
    That matters: every clause handler computes its body column at layout time,
    so a resolver-determined keyword width would leave those columns stale --
    the detachment bug subquery.py's docstring records. A constant keeps the
    whole thing layout-time knowable.
    """
    style = active_style()
    if style.clause_keyword_align != "river":
        return anchor, keyword
    gutter = style.river_gutter
    if hang:
        return anchor + gutter + 1, keyword
    if len(keyword) > gutter:
        return anchor, keyword          # overhangs the gutter, stays a root clause
    return anchor, keyword.rjust(gutter)


def select_item_col(anchor: int) -> int:
    """The column every select item's own content starts at.

    Shared by case.py, window.py, expr.py and select.py, which all need the column
a select-list item starts at.
"""
    style = active_style()
    if style.select_placement == "own_line":
        return anchor + style.select_indent
    if style.clause_keyword_align == "river":
        return anchor + style.river_gutter + 1
    return anchor + len("SELECT ")


def column_alias(item: exp.Alias, dialect: str) -> str:
    """`item`'s alias as it should be PRINTED, quoting included, with the `AS`
    the author wrote and without one they did not.

    Same bug `table_alias` documents, one node type over and found much later:
    sqlglot's `.alias` returns the identifier's NAME, so `AS "Total Revenue"`
    came out as bare `AS Total Revenue`. Every quoted column alias: ordinary
    reporting SQL: was rejected by the re-parse guard and passed through
    untouched, which is a silent decline behind the safety net where the house
    rule is to decline explicitly or not at all.

    Quoting is not cosmetic here: unquoted, `Total Revenue` is a syntax error,
    and `"b"` and `b` are different columns in Postgres. The guard was right to
    reject the output; the renderer was the thing that was wrong.
    """
    name = render_expr(item.args["alias"], dialect)
    return name if item.meta.get(BARE_ALIAS) else f"AS {name}"


def is_eq_alias(item) -> bool:
    """Whether `item` is a T-SQL `alias = expr` select item: its alias leads."""
    return isinstance(item, exp.Alias) and bool(item.meta.get(EQ_ALIAS))


def trailing_alias(item: exp.Expr, dialect: str) -> str | None:
    """The alias that follows `item`'s value (`AS x` or a bare `x`), or None for
    an item with no alias or one written `x = value`, which leads."""
    if not isinstance(item, exp.Alias) or is_eq_alias(item):
        return None
    return column_alias(item, dialect)


def cte_name(cte: exp.CTE, dialect: str) -> str:
    """`cte`'s name as it should be PRINTED, quoting included.

    The third node type to have this bug, after `table_alias` and
    `column_alias`. `.alias` returns the identifier's NAME, so `WITH "cte" AS`
    came out as bare `WITH cte AS` -- and in Postgres those are two different
    relations, quite apart from the names that are a syntax error unquoted.

    Any tool that generates SQL tends to quote every identifier it emits --
    sqlglot's own optimizer does -- so this is not a rare spelling. It is what
    a whole class of machine-written SQL looks like.

    The name alone, not the whole `TableAlias`: rendering that node would splice
    a column list back in, and `WITH cte(a, b)` declines as unsupported before
    this point.
    """
    return render_expr(cte.args["alias"].this, dialect)


def table_alias(table: exp.Expression, dialect: str) -> str | None:
    """`table`'s alias as it should be PRINTED, or None if it has none.

    `FROM t AS a` and `FROM t a` parse to an identical AST, so which spelling
    comes out is sqlalign's decision rather than the author's -- see
    `Style.table_alias_style`. Every site that prints a table alias goes through
    here so the two spellings cannot drift apart between FROM, JOIN, a derived
    table, and the DML verbs.

    Rendered through `render_expr` rather than read off `.name`, which returns
    the identifier UNQUOTED: `FROM a "My Alias"` came out as bare `My Alias`, and
    the only thing that caught it was the re-parse guard noticing the quoting had
    changed: a silent decline behind the safety net, where the house rule is to
    decline explicitly or not at all. Rendering keeps the quotes, so those
    statements now format instead of passing through.

    Returning the `AS` inside the string (rather than as its own segment) keeps
    the alias column aligning on whatever actually starts the alias, which is
    what a reader tracks down the block.
    """
    alias = table.args.get("alias")
    if alias is None:
        return None
    if isinstance(alias, exp.TableAlias) and alias.this is None:
        return None
    # The whole TableAlias, not just its identifier, so `AS g(n)` keeps its
    # alias list, which `generate_series(1, 10) AS g(n)` and
    # `(VALUES (1, 2)) AS v(a, b)` both need.
    name = render_expr(alias, dialect) if isinstance(alias, exp.TableAlias) else \
        render_expr(alias.this, dialect)
    return f"AS {name}" if active_style().table_alias_style == "as" else name
