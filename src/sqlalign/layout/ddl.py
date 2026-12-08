"""DDL layout: CREATE TABLE / CTAS / VIEW / MATERIALIZED VIEW,
TRUNCATE, CREATE INDEX, GRANT.

CREATE TABLE columns align name -> type -> constraints. Postgres keeps every
constraint (NOT NULL / DEFAULT) in one column after the type; Redshift, which
can carry both a nullability and an ENCODE on one column, splits them into a
nullability column and an ENCODE column (per-kind alignment, ). All
column alignment is resolver-tagged (the fixpoint pass composes the dependent
name/type/constraint columns); no manual padding.

CTAS / CREATE [MATERIALIZED] VIEW render a `CREATE ... AS` header line then
reuse `layout_statement` for the SELECT body. TRUNCATE / CREATE INDEX / GRANT
are utility one-liners (INDEX breaks its partial `WHERE` when over width;
TRUNCATE drops its RESTART/CASCADE options to a second line).
"""
import functools
import itertools
import re

import sqlglot
from sqlglot import exp

from sqlalign import sqlcache
from sqlalign.casing import active_style, render_expr, source_sql
from sqlalign.commas import COMMA_KIND
from sqlalign.ir import Line, Seg
from sqlalign.layout import (
    Unsupported,
    block_item_head,
    guard_args,
    head_comments,
    layout_statement,
)
from sqlalign.splitter import scan_rules

_CREATE_TABLE_OK = {"this", "kind", "expression", "properties", "replace", "exists"}
_ALTER_OK = {"this", "kind", "actions", "exists", "only"}


def ddl_lines(node, dialect, width, anchor=0):
    if isinstance(node, exp.Create):
        return _create_lines(node, dialect, width, anchor)
    if isinstance(node, exp.TruncateTable):
        return _truncate_lines(node, dialect, anchor)
    if isinstance(node, (exp.Grant, exp.Revoke, exp.Command)):
        return _grant_lines(node, dialect, anchor)
    if isinstance(node, exp.Alter):
        return _alter_lines(node, dialect, width, anchor)
    if isinstance(node, exp.Drop):
        return _one_line(node, dialect, anchor)
    if isinstance(node, exp.Comment):
        return _comment_lines(node, dialect, anchor)
    if isinstance(node, exp.Declare):
        return _declare_lines(node, dialect, anchor)
    if isinstance(node, exp.Copy):
        # Redshift's bulk loader. One line, spelled by sqlglot, which uppercases
        # the structural keywords. Its options (`csv gzip ignoreheader 1`) are
        # bare Vars keeping the case the author wrote: casing them would need a
        # `_CASEFOLD_VAR_ARGS` entry, which makes the AST check blind to that
        # difference over a vocabulary far wider than this models.
        return _one_line(node, dialect, anchor)
    raise Unsupported(type(node).__name__)


# ---- CREATE dispatch -------------------------------------------------------

def _create_lines(node, dialect, width, anchor):
    kind = (node.args.get("kind") or "").upper()
    if kind in ("INDEX", "CLUSTERED INDEX", "NONCLUSTERED INDEX"):
        return _create_index_lines(node, dialect, width, anchor)
    if kind == "VIEW":
        return _create_as_lines(node, dialect, width, anchor)
    if kind == "TABLE":
        if node.args.get("expression") is not None:          # CREATE TABLE ... AS SELECT
            return _create_as_lines(node, dialect, width, anchor)
        return _create_table_lines(node, dialect, width, anchor)
    if kind == "FUNCTION" and dialect == "databricks":
        return _databricks_function_lines(node, dialect, anchor)
    if kind == "SCHEMA":
        return _one_line(node, dialect, anchor)
    raise Unsupported(f"CREATE {kind}")


_PROCEDURE_OK = {"this", "kind", "expression", "replace", "properties"}

_FUNCTION_OK = {"this", "kind", "expression", "replace", "properties"}
# The header clauses a Databricks function is laid out with, one per line.
_FUNCTION_PROPS = (exp.ReturnsProperty, exp.SchemaCommentProperty, exp.LanguageProperty)


def _databricks_function_lines(node, dialect, anchor):
    """Databricks `CREATE [OR REPLACE] FUNCTION f(args)`, its header clauses
    one per line in the order written, then the body: `RETURN expr` for a SQL
    function, or `AS $$ ... $$` for a Python one.

    A `$$` body is copied from the source byte for byte: sqlglot's own
    rendering of it drops the body's newlines, which are Python's syntax."""
    guard_args(node, _FUNCTION_OK, "CREATE FUNCTION")
    head = "CREATE " + ("OR REPLACE " if node.args.get("replace") else "")
    lines = [Line(anchor, [Seg(head + "FUNCTION " + render_expr(node.this, dialect))])]
    for prop in _properties(node):
        if not isinstance(prop, _FUNCTION_PROPS):
            raise Unsupported(f"CREATE FUNCTION property: {type(prop).__name__}")
        lines.append(Line(anchor, [Seg(render_expr(prop, dialect))]))
    body = node.expression
    if isinstance(body, exp.Return):
        lines.append(Line(anchor, [Seg("RETURN " + render_expr(body.this, dialect))]))
    elif isinstance(body, exp.Heredoc):
        lines.append(Line(anchor, [Seg("AS " + _dollar_body_source(dialect))]))
    else:
        raise Unsupported("CREATE FUNCTION body")
    return lines


def _dollar_body_source(dialect):
    """The statement's `$$ ... $$` region exactly as written."""
    from sqlalign.splitter import regions

    text, rules = source_sql() or "", scan_rules(dialect)
    opaque = regions(text, rules)
    i = 0
    while i < len(text):
        end = opaque.get(i)
        if end is not None and text.startswith("$$", i):
            return text[i:end]
        i = i + 1 if end is None else end
    raise Unsupported("CREATE FUNCTION: no $$ body in the source")


def procedure_header(node, dialect, word):
    """The header lines of a T-SQL `CREATE [OR ALTER] PROC[EDURE] name [params]`:
    the head, then one line for `WITH EXECUTE AS ...` / `WITH RECOMPILE`, which
    says how it runs rather than what it does. `word` is the spelling the author
    gave the keyword (`PROC` or `PROCEDURE`), which sqlglot does not record
    reliably. The body is not here: `sqlalign.tsqlbody` lays it out.

    Any other header property declines rather than being dropped.
    """
    guard_args(node, _PROCEDURE_OK, "CREATE PROCEDURE")
    if not isinstance(node.this, exp.Expression):
        raise Unsupported("CREATE PROCEDURE: unrecognised name")
    head = "CREATE " + (_replace_clause(dialect, "PROCEDURE") + " " if node.args.get("replace")
                        else "") + f"{word} {render_expr(node.this, dialect)}"
    lines = [head]
    for prop in _properties(node):
        if not isinstance(prop, exp.WithProcedureOptions):
            raise Unsupported(f"CREATE PROCEDURE property: {type(prop).__name__}")
        lines.append(render_expr(prop, dialect))
    return lines


@functools.cache
def _replace_clause(dialect: str, kind: str) -> str:
    """How `dialect` spells the `replace` flag for a CREATE of this kind.

    sqlglot records `CREATE OR REPLACE VIEW` and T-SQL's `CREATE OR ALTER VIEW`
    as the same `replace=True`, so the source spelling is not in the tree and
    printing a fixed "OR REPLACE" emitted Postgres syntax into a T-SQL file --
    valid-looking output the AST check cannot reject, because both spellings
    parse to that one flag.

    Asked of sqlglot's own generator rather than listed here, so a dialect whose
    spelling differs is followed rather than silently disagreed with.
    """
    rendered = sqlglot.parse_one(
        f"CREATE OR REPLACE {kind} x AS SELECT 1", dialect=dialect).sql(dialect)
    return "OR ALTER" if "OR ALTER" in rendered.upper() else "OR REPLACE"


# `TEMP` or `TEMPORARY`: one TemporaryProperty either way, so the source says.
# Matched at the statement's start, after its leading comments, so a comment or
# a body mentioning the other spelling cannot answer for it.
_TEMP_WORD = re.compile(r"CREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:LOCAL|GLOBAL)\s+)?"
                        r"(TEMPORARY|TEMP)\b", re.IGNORECASE)


def _create_head(node, kind, dialect):
    """`CREATE [OR REPLACE] [TEMP] [MATERIALIZED] <kind> [IF NOT EXISTS]`."""
    parts = ["CREATE"]
    if node.args.get("replace"):
        parts.append(_replace_clause(dialect, kind))
    if _has_property(node, exp.TemporaryProperty):
        from sqlalign.formatter import _split_prefix  # lazy: breaks the import cycle

        slash = scan_rules(dialect).slash_comment
        written = _TEMP_WORD.match(_split_prefix(source_sql() or "", slash=slash)[1])
        parts.append(written.group(1).upper() if written else "TEMPORARY")
    if _has_property(node, exp.MaterializedProperty):
        parts.append("MATERIALIZED")
    parts.append(kind)
    if node.args.get("exists"):
        parts.append("IF NOT EXISTS")
    return " ".join(parts)


def _create_as_lines(node, dialect, width, anchor):
    """CTAS / CREATE [OR REPLACE] [MATERIALIZED] VIEW name AS <select>."""
    kind = node.args.get("kind").upper()
    guard_args(node, _CREATE_TABLE_OK | {"no_schema_binding"}, f"CREATE {kind} AS")
    name = f"{_create_head(node, kind, dialect)} {render_expr(node.this, dialect)}"
    # Redshift's table attributes sit between the name and AS on a CTAS.
    attributes = _table_attributes(node, dialect, anchor, skip=_HEAD_PROPERTIES)
    body = node.args.get("expression")
    if isinstance(body, exp.Subquery):
        # `AS ( SELECT ... ) ORDER BY ...` puts clauses outside the parens that
        # this layout has nowhere to put.
        guard_args(body, {"this"}, "CREATE ... AS ( query )")
        # `AS ( SELECT ... )`: the parentheses are the author's and stay; the
        # query is laid out inside them the way a CTE's is.
        query = layout_statement(body.this, dialect, width, anchor + 2, blank_after_ctes=False)
        close = [Line(anchor, [Seg(")")])]
        open_ = "AS ("
    else:
        query = layout_statement(body, dialect, width, anchor, blank_after_ctes=False)
        close, open_ = [], "AS"
    if attributes:
        lines = [Line(anchor, [Seg(name)]), *attributes, Line(anchor, [Seg(open_)])]
    else:
        lines = [Line(anchor, [Seg(f"{name} {open_}")])]
    head_comments(lines, query, body.this if isinstance(body, exp.Subquery) else body)
    lines += [*query, *close]

    # `WITH DATA` / `WITH NO DATA` closes a CTAS, and `WITH NO DATA` creates an
    # empty table. Any other property declines rather than being dropped.
    for prop in _properties(node):
        if isinstance(prop, exp.WithDataProperty):
            lines.append(Line(anchor, [Seg("WITH NO DATA" if prop.args.get("no")
                                           else "WITH DATA")]))
    if node.args.get("no_schema_binding"):
        lines.append(Line(anchor, [Seg("WITH NO SCHEMA BINDING")]))     # Redshift late binding
    return lines


# Properties the CREATE line spells (`_create_head`) or the CTAS closes with.
_HEAD_PROPERTIES = (exp.TemporaryProperty, exp.MaterializedProperty, exp.WithDataProperty)


def _properties(node):
    props = node.args.get("properties")
    return props.expressions if props is not None else []


def _has_property(node, prop_type):
    return any(isinstance(p, prop_type) for p in _properties(node))


# ---- CREATE TABLE ----------------------------------------------------------

def _create_table_lines(node, dialect, width, anchor):
    guard_args(node, _CREATE_TABLE_OK, "CREATE TABLE")
    schema = node.this                                       # exp.Schema
    if not isinstance(schema, exp.Schema):
        # `CREATE TABLE t PARTITION OF p FOR VALUES IN (1)`: a partition
        # declares no columns of its own; it inherits the parent's. There is no
        # column list to align, so it is a one-liner spelled by sqlglot, whose
        # `properties` carry the PARTITION OF and the bound.
        if _has_property(node, exp.PartitionedOfProperty):
            return _one_line(node, dialect, anchor)
        raise Unsupported("CREATE TABLE without column list")
    table = render_expr(schema.this, dialect)
    defs = schema.expressions
    encode_mode = any(_has_encode(d) for d in defs if isinstance(d, exp.ColumnDef))

    lines = [Line(anchor, [Seg(f"{_create_head(node, 'TABLE', dialect)} {table} (")])]
    scope = f"ddlcol@{id(node)}"
    for i, d in enumerate(defs):
        head = block_item_head(i)
        if isinstance(d, exp.ColumnDef):
            lines.append(Line(anchor, [head, *_column_segs(d, scope, encode_mode, dialect)]))
        else:                                    # table-level constraint (PRIMARY KEY, ...)
            lines += _constraint_lines(head, _options_as_written(render_expr(d, dialect), dialect),
                                       anchor, width, dialect)
    lines.append(Line(anchor, [Seg(")")]))
    lines += _table_attributes(node, dialect, anchor)
    return _wrap_wide_columns(lines, scope, anchor, width)


def _bound(width, anchor):
    """The column a row may not pass: the width itself, without its grace."""
    return width.limit(anchor) - width.grace


def _constraint_lines(head, text, anchor, width, dialect):
    """A table-level constraint, on one row unless that passes the width: then
    its key list, `WITH (...)` options and filegroup each take a row of their
    own under the constraint's name, and an options list still too wide wraps
    at its commas."""
    text_col = anchor + 4                       # where the row's text starts
    bound = _bound(width, anchor)
    if text_col + len(text) <= bound:
        return [Line(anchor, [head, Seg(text)])]
    pieces = _constraint_pieces(text, dialect)
    if len(pieces) == 1:
        return [Line(anchor, [head, Seg(text)])]
    lines = [Line(anchor, [head, Seg(pieces[0])])]
    for piece in pieces[1:]:
        lines += [Line(text_col, [Seg(row)]) for row in _wrap_options(piece, text_col, bound)]
    return lines


def _constraint_pieces(text, dialect):
    """`text` cut before the key list and before each later `WITH` / `ON`."""
    toks = sqlcache.tokens(text, dialect)
    cuts, depth, keyed = [], 0, False
    for tok in toks:
        kind, word = tok.token_type.name, tok.text.upper()
        if depth == 0 and kind == "L_PAREN" and not keyed:
            keyed = True
            cuts.append(tok.start)
        elif depth == 0 and keyed and word in ("WITH", "ON"):
            cuts.append(tok.start)
        depth += kind == "L_PAREN"
        depth -= kind == "R_PAREN"
    return _cut(text, cuts)


def _wrap_options(piece, col, bound):
    """`WITH (a = b, c = d)` as rows no wider than `bound`: split at its commas,
    each continuation under the first option. Any other piece is one row."""
    if col + len(piece) <= bound or not piece.upper().startswith("WITH ("):
        return [piece]
    lead = piece[:piece.index("(") + 1]
    options = [o.strip() for o in piece[len(lead):piece.rindex(")")].split(",")]
    rows, row, fresh = [], lead, True
    for i, option in enumerate(options):
        item = option + ("," if i < len(options) - 1 else ")")
        if not fresh and col + len(row) + 1 + len(item) > bound:
            rows.append(row)
            row, fresh = " " * len(lead), True
        row += item if fresh else " " + item
        fresh = False
    return [*rows, row]


def _wrap_wide_columns(lines, scope, anchor, width):
    """A column row that, once its type column is padded, passes the width has
    its constraints (`COLLATE ... NOT NULL`) moved to a row of their own, under
    the type: the constraint column is, by then, too far right for them."""
    from sqlalign.align import _resolve_targets

    column = _resolve_targets(lines).get((scope, "constraint")) if active_style().align else None
    if column is None:
        return lines
    bound = _bound(width, anchor)
    out = []
    for line in lines:
        seg = next((x for x in line.segs if x.scope == scope and x.kind == "constraint"), None)
        if seg is None or column + len(seg.text) <= bound:
            out.append(line)
            continue
        # An empty tagged segment stays behind to hold the constraint column,
        # which every other row's constraints are placed by.
        out.append(Line(line.indent, [*line.segs[:line.segs.index(seg)],
                                      Seg("", scope=scope, kind="constraint")]))
        out.append(Line(line.indent, [Seg(seg.text, scope=scope, kind="type")]))
    return out


def _column_segs(col, scope, encode_mode, dialect):
    name = render_expr(col.this, dialect)
    if col.args.get("kind") is None:
        # A T-SQL computed column (`[c] AS (expr) PERSISTED`) has no type: the
        # type column the alignment is built on has nothing to hold.
        raise Unsupported("column without a type (computed column)")
    type_text = render_expr(col.args["kind"], dialect)
    segs = [Seg(name), Seg(type_text, scope=scope, kind="type")]
    if encode_mode:
        nul, enc = _split_redshift_constraints(col, dialect)
        if nul:
            segs.append(Seg(nul, scope=scope, kind="nul"))
        if enc:
            segs.append(Seg(enc, scope=scope, kind="enc"))
    else:
        text = " ".join(render_expr(c, dialect) for c in col.args.get("constraints", []))
        if text:
            segs.append(Seg(text, scope=scope, kind="constraint"))
    return segs


def _has_encode(col):
    return any(isinstance(c.args.get("kind"), exp.EncodeColumnConstraint)
               for c in col.args.get("constraints", []))


def _split_redshift_constraints(col, dialect):
    """Redshift's two constraint columns: (nullability, ENCODE)."""
    nul, enc = "", ""
    for c in col.args.get("constraints", []):
        k = c.args.get("kind")
        if isinstance(k, exp.NotNullColumnConstraint):
            nul = "NULL" if k.args.get("allow_null") else "NOT NULL"
        elif isinstance(k, exp.EncodeColumnConstraint):
            enc = render_expr(c, dialect)
        else:
            raise Unsupported(f"redshift column constraint: {type(k).__name__}")
    return nul, enc


# Databricks table attributes laid out one per line, in the order written.
_DATABRICKS_TABLE_PROPS = (exp.FileFormatProperty, exp.PartitionedByProperty,
                           exp.ClusterProperty, exp.LocationProperty,
                           exp.SchemaCommentProperty)


def _table_attributes(node, dialect, anchor, skip=(exp.TemporaryProperty,)):
    """Table attributes after the closing paren (before AS on a CTAS): Redshift
    DISTSTYLE + DISTKEY share one line and SORTKEY takes the next; T-SQL's
    `ON [PRIMARY]` filegroup takes its own; Databricks's `USING`, `PARTITIONED
    BY`, `CLUSTER BY`, `LOCATION`, `COMMENT` and `TBLPROPERTIES` take one line
    each, in the order written. `skip` are the properties the CREATE line spells
    itself; any other property declines rather than being dropped."""
    props = node.args.get("properties")
    if props is None:
        return []
    diststyle = distkey = sortkey = filegroup = None
    # Databricks, in source order: a string per attribute, and a list for a run
    # of `'k' = 'v'` pairs, which sqlglot flattens out of their TBLPROPERTIES.
    databricks: list[str | list[str]] = []
    for p in props.expressions:
        if isinstance(p, skip):
            continue
        if dialect == "databricks" and isinstance(p, exp.FileFormatProperty):
            if p.args.get("hive_format"):
                # `STORED AS parquet` is a Hive SerDe table, not the data-source
                # table `USING parquet` makes.
                raise Unsupported("table property: STORED AS")
            # The format as written (`delta`): the property's generator would
            # uppercase it, rendering the format alone does not.
            databricks.append(f"USING {render_expr(p.this, dialect)}")
        elif dialect == "databricks" and isinstance(p, _DATABRICKS_TABLE_PROPS):
            text = render_expr(p, dialect)
            # The house space before the column list of PARTITIONED BY and
            # CLUSTER BY only: a `(` inside a COMMENT or LOCATION string is the
            # author's.
            if isinstance(p, (exp.PartitionedByProperty, exp.ClusterProperty)):
                text = _space_before_paren(text)
            databricks.append(text)
        elif dialect == "databricks" and type(p) is exp.Property:
            if not databricks or not isinstance(databricks[-1], list):
                databricks.append([])
            databricks[-1].append(render_expr(p, dialect))
        elif isinstance(p, exp.OnProperty):
            filegroup = render_expr(p, dialect)
        elif (isinstance(p, (exp.DistStyleProperty, exp.DistKeyProperty, exp.SortKeyProperty))
              and dialect != "redshift"):
            # Redshift's attributes, which every dialect parses but only
            # Redshift's generator prints: the others raised on a SORTKEY list.
            raise Unsupported(f"table property: {type(p).__name__} outside Redshift")
        elif isinstance(p, exp.DistStyleProperty):
            diststyle = "DISTSTYLE " + str(p.this).upper()
        elif isinstance(p, exp.DistKeyProperty):
            distkey = _space_before_paren(render_expr(p, dialect))
        elif isinstance(p, exp.SortKeyProperty):
            sortkey = _space_before_paren(render_expr(p, dialect))
        else:
            raise Unsupported(f"table property: {type(p).__name__}")
    lines = [Line(anchor, [Seg(item if isinstance(item, str)
                               else f"TBLPROPERTIES ({', '.join(item)})")])
             for item in databricks]
    if diststyle or distkey:
        lines.append(Line(anchor, [Seg(" ".join(x for x in (diststyle, distkey) if x))]))
    if sortkey:
        lines.append(Line(anchor, [Seg(sortkey)]))
    if filegroup:
        lines.append(Line(anchor, [Seg(filegroup)]))
    return lines


def _space_before_paren(text, after=""):
    """Insert the house space between a keyword and its `(` — `DISTKEY (col)`,
    `SORTKEY (col)`, `ON orders (col)`, which the generator emits tight.

    `after` restricts the fix to the first `(` past that marker, so a paren
    earlier in the text (a CREATE INDEX name, say) is left alone.
    """
    start = text.find(after) if after else 0
    if start == -1:
        return text
    i = text.find("(", start)
    return text if i <= 0 or text[i - 1] == " " else text[:i] + " " + text[i:]


# ---- TRUNCATE / INDEX / GRANT ---------------------------------------------

def _truncate_lines(node, dialect, anchor):
    tables = ", ".join(render_expr(t, dialect) for t in node.args["expressions"])
    lines = [Line(anchor, [Seg(f"TRUNCATE TABLE {tables}")])]
    opts = []
    identity = node.args.get("identity")
    if identity:
        opts.append(f"{identity.upper()} IDENTITY")
    option = node.args.get("option")
    if option:
        opts.append(option.upper())
    if opts:
        lines.append(Line(anchor, [Seg(" ".join(opts))]))
    return lines


def _create_index_lines(node, dialect, width, anchor):
    """`CREATE [UNIQUE] INDEX name ON table (columns) [WHERE predicate]`.

    On one line while it fits; the partial-index WHERE drops to its own line as
    soon as the whole statement would pass the width. A head that passes it on
    its own breaks before `ON`, and an `ON` row that still passes it stacks the
    column list the way a CREATE TABLE's columns stack:

        CREATE UNIQUE INDEX some_index_name
        ON some_schema.some_table (
            a
          , b DESC NULLS LAST
        )
        WHERE is_current;

    Every piece is read off the tree and checked against the generator's own
    text, so a shape this does not predict stays on one line rather than being
    cut in the wrong place.
    """
    text = _options_as_written(render_expr(node, dialect), dialect)
    index = node.this
    params = index.args.get("params") if isinstance(index, exp.Index) else None
    where = params.args.get("where") if params is not None else None
    where_text = render_expr(where, dialect) if where is not None else ""
    if where_text and text.endswith(" " + where_text):
        text = text[:-len(where_text) - 1]
    else:
        where_text = ""
    # The ON that follows the index NAME: found after the rendered name, because
    # a quoted name may itself hold ` ON `.
    lead, on_row = _split_before_on(text, index, dialect)
    # Restore the house space between the indexed table and its column list
    # (`ON orders (cols)`), which the generator emits tight.
    on_row = None if on_row is None else _space_before_paren(on_row, "ON ")
    head = text if on_row is None else f"{lead} {on_row}"
    limit = width.limit(anchor)
    if anchor + len(head) <= limit or on_row is None:
        if where_text and (on_row is None or anchor + len(f"{head} {where_text}") > limit):
            return [Line(anchor, [Seg(head)]), Line(anchor, [Seg(where_text)])]
        return [Line(anchor, [Seg(f"{head} {where_text}" if where_text else head)])]
    lines = [Line(anchor, [Seg(lead)])]
    columns = [render_expr(c, dialect) for c in params.args.get("columns") or []]
    close = f"({', '.join(columns)})"
    at = on_row.find(close) if columns else -1
    if at == -1:
        lines.append(Line(anchor, [Seg(on_row)]))
    else:
        opening, tail = on_row[:at], _index_clauses(on_row[at + len(close):])
        if tail is None:
            opening, tail = on_row, []
            close = ""
        if close and anchor + len(opening) + len(close) > limit:
            lines.append(Line(anchor, [Seg(opening + "(")]))
            lines += [Line(anchor, [block_item_head(i), Seg(c)]) for i, c in enumerate(columns)]
            lines.append(Line(anchor, [Seg(")")]))
        else:
            lines.append(Line(anchor, [Seg(opening + close)]))
        lines += [Line(anchor, [Seg(clause)]) for clause in tail]
    if where_text:
        lines.append(Line(anchor, [Seg(where_text)]))
    return lines


def _cut(text, cuts):
    """`text` in the pieces its cut points leave, each stripped."""
    bounds = [0, *cuts, len(text)]
    return [text[a:b].strip() for a, b in itertools.pairwise(bounds)]


def _options_as_written(text, dialect):
    """`text` with its `WITH (a = b, ...)` options spelled as the statement
    wrote them: the generator prints `a=b`, and keeps neither the spaces round
    the `=` nor their case. Only when the two agree but for spaces; any other
    difference leaves the generator's text, and the safety checks decide. T-SQL
    only: the other dialects' tests pin the generator's `a=b`."""
    found = _with_group(text, dialect) if dialect == "tsql" else None
    if found is None:
        return text
    generated = text[found[0] + text[found[0]:].index("("):found[1]]
    compact = re.sub(r"\s+", "", generated).casefold()
    for written in _source_with_groups(dialect):
        options = " ".join(written[written.index("("):].split())
        if re.sub(r"\s+", "", options).casefold() == compact:
            return text[:found[1] - len(generated)] + options + text[found[1]:]
    return text


def _source_with_groups(dialect):
    """Every `WITH (...)` group of the statement being laid out, as written."""
    text = source_sql() or ""
    try:
        toks = sqlcache.tokens(text, dialect)
    except sqlglot.errors.TokenError:
        return []
    groups, opened, depth = [], [], 0
    for i, tok in enumerate(toks):
        kind = tok.token_type.name
        if kind == "L_PAREN":
            if i and toks[i - 1].text.upper() == "WITH":
                opened.append((toks[i - 1].start, depth))
            depth += 1
        elif kind == "R_PAREN":
            depth -= 1
            if opened and opened[-1][1] == depth:
                groups.append(text[opened.pop()[0]:tok.end + 1])
    return groups


def _with_group(text, dialect):
    """`(start, end, text)` of the first `WITH (...)` of `text` that is not
    inside another group, or None."""
    try:
        toks = sqlcache.tokens(text, dialect)
    except sqlglot.errors.TokenError:
        return None
    depth, start = 0, None
    for i, tok in enumerate(toks):
        kind = tok.token_type.name
        if (start is None and depth == 0 and kind == "L_PAREN" and i
                and toks[i - 1].text.upper() == "WITH"):
            start = toks[i - 1].start
        depth += kind == "L_PAREN"
        depth -= kind == "R_PAREN"
        if start is not None and depth == 0 and kind == "R_PAREN":
            return start, tok.end + 1, text[start:tok.end + 1]
    return None


def _split_before_on(text, index, dialect):
    """`(everything before ON, ON and what follows)` for an index statement, or
    `(None, None)` when the ON after the index's name is not where expected."""
    name = index.args.get("this") if isinstance(index, exp.Index) else None
    if name is None:
        at = text.find(" ON ")
    else:
        spelled = render_expr(name, dialect)
        at = text.find(f" {spelled} ON ")
        at = at + 1 + len(spelled) if at != -1 else -1
    return (text[:at], text[at + 1:]) if at != -1 else (None, None)


_INDEX_CLAUSES = ("INCLUDE ", "WITH ", "TABLESPACE ", "PARTITION BY ")


def _index_clauses(rest):
    """What follows an index's column list (`INCLUDE (...)`, `WITH (...)`,
    `TABLESPACE t`) as one string per clause, or None when `rest` is not made of
    those: cut only where a clause keyword begins outside quotes and brackets, and
    checked to rejoin to `rest` exactly."""
    if not rest:
        return []
    cuts, depth, quote = [], 0, None
    for i, ch in enumerate(rest):
        if quote:
            quote = None if ch == quote else quote
        elif ch in "'\"`":
            quote = ch
        elif ch == "[":
            quote = "]"
        elif ch in "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == " " and depth == 0 and rest[i + 1:].startswith(_INDEX_CLAUSES):
            cuts.append(i)
    parts = [rest[a + 1:b] for a, b in zip(cuts, [*cuts[1:], len(rest)], strict=True)]
    if not cuts or cuts[0] != 0 or " ".join(parts) != rest[1:]:
        return None
    return parts


def _grant_lines(node, dialect, anchor):
    """GRANT and REVOKE, one line each, spelled by sqlglot.

    REVOKE was reachable here for a year before it was routed in: it parses to
    its own node and renders on one line exactly as GRANT does, but was absent
    from the dispatch, so every REVOKE in a permissions script declined while
    the GRANT above it formatted.
    """
    if isinstance(node, exp.Command):
        return [Line(anchor, [Seg(_uppercase_keywords(node, dialect))])]
    return [Line(anchor, [Seg(render_expr(node, dialect))])]


# Keywords that appear in a GRANT ... ON ALL <objs> IN SCHEMA ... TO ...
# statement but that sqlglot's tokenizer does not list as single-word keywords
# (it has TABLE, not TABLES; no TO). Best-effort supplement for the Command path.
_GRANT_KEYWORDS = {"TO", "TABLES", "SEQUENCES", "FUNCTIONS", "PROCEDURES", "ROUTINES"}


def _uppercase_keywords(command, dialect):
    """Best-effort keyword uppercasing for a GRANT that sqlglot could only
    parse as an unsupported-syntax `Command` (e.g. `GRANT ... ON ALL TABLES IN
    SCHEMA ...`): uppercase every whitespace-separated word that is a known SQL
    keyword, preserve identifiers. ast_equal casefolds Command text, so this is
    safety-net-neutral."""
    from sqlglot.tokens import Tokenizer
    keywords = {kw for kw in Tokenizer(dialect=dialect).KEYWORDS if " " not in kw}
    keywords |= _GRANT_KEYWORDS
    raw = f"{command.this} {command.args.get('expression', '')}"
    return " ".join(w.upper() if w.upper() in keywords else w for w in raw.split())


# ---- ALTER -----------------------------------------------------------------

def _alter_lines(node, dialect, width, anchor):
    """`ALTER TABLE t ADD COLUMN c INT` and its relatives.

    One action rides the head line while the row fits the width; two or more
    stack under it in the house's leading-comma list, at the same item/comma
    columns a CREATE TABLE column list uses, and so does a lone action whose row
    passes the width. There is no list with one item, which is the whole reason
    for the split: a lone action has no column to hold unless it has to wrap.

    Each action's text is DERIVED, by rendering an ALTER that carries only that
    action and removing the head. A bare `ColumnDef` renders as `c INT`: the
    `ADD COLUMN` prefix lives in sqlglot's ALTER generator, not on the node, and
    the action vocabulary is wide enough (ADD COLUMN, DROP, RENAME TO, ALTER
    COLUMN ... SET/DROP, ADD CONSTRAINT, ...) that a prefix table here would
    fall behind. The head is computed and then CHECKED against what sqlglot
    actually produced, so a spelling this does not predict declines instead of
    being silently mangled.

    `kind` is None when sqlglot could not parse the action at all (`ALTER TABLE
    t OWNER TO bob` falls back to a Command), which `guard_args` cannot catch
    because the arg is simply absent.
    """
    guard_args(node, _ALTER_OK, label="ALTER")
    kind = node.args.get("kind")
    actions = node.args.get("actions") or []
    if not kind or not actions:
        raise Unsupported("ALTER: unparsed action")

    exists = " IF EXISTS" if node.args.get("exists") else ""
    only = " ONLY" if node.args.get("only") else ""
    head = f"ALTER {kind.upper()}{exists}{only} {render_expr(node.this, dialect)}"

    tails = []
    for action in actions:
        one = node.copy()
        one.set("actions", [action])
        whole = render_expr(one, dialect)
        if not whole.startswith(head + " "):
            raise Unsupported("ALTER: unexpected head spelling")
        tails.append(whole[len(head) + 1:])

    if len(tails) == 1 and anchor + len(head) + 1 + len(tails[0]) <= width.limit(anchor):
        return [Line(anchor, [Seg(head), Seg(tails[0])])]

    lines = [Line(anchor, [Seg(head)])]
    for i, tail in enumerate(tails):
        if i == 0:
            lines.append(Line(anchor + 4, [Seg(tail)]))
        else:
            lines.append(Line(anchor + 2, [Seg(",", kind=COMMA_KIND), Seg(tail)]))
    return lines


# ---- one-line utility statements -------------------------------------------

def _one_line(node, dialect, anchor):
    """A statement with no internal structure to align: `DROP TABLE IF EXISTS t
    CASCADE`, `CREATE SCHEMA s`. sqlglot's generator spells the whole thing, and
    there is nothing here for the resolver to hold a column for: laying it out
    by hand would only be a chance to get a keyword wrong.
    """
    return [Line(anchor, [Seg(render_expr(node, dialect))])]


def _comment_lines(node, dialect, anchor):
    """`COMMENT ON TABLE t IS 'x'`.

    Not `_one_line`, because sqlglot echoes the object kind in whatever case it
    was WRITTEN in: `comment on table t` renders `COMMENT ON table t`, with a
    keyword left lowercase in the middle of an uppercased statement. The kind is
    a keyword like any other, so it is cased here before rendering.
    """
    kind = node.args.get("kind")
    if isinstance(kind, str):
        node = node.copy()
        node.set("kind", kind.upper())
    return [Line(anchor, [Seg(render_expr(node, dialect))])]


def _declare_lines(node, dialect, anchor):
    """T-SQL `DECLARE @x INT = 5`.

    One declaration rides the head line; several stack in the house's
    leading-comma list, the same split `_alter_lines` makes for the same reason
   , there is no list with one item.

    Each declaration's text is DERIVED, by rendering a DECLARE that carries only
    it and removing the head, so the spelling of a type or a default is
    sqlglot's rather than reconstructed here.
    """
    items = node.expressions
    if not items:
        raise Unsupported("DECLARE without declarations")
    head = "DECLARE"
    tails = []
    for item in items:
        one = node.copy()
        one.set("expressions", [item])
        whole = render_expr(one, dialect)
        if not whole.startswith(head + " "):
            raise Unsupported("DECLARE: unexpected head spelling")
        tails.append(whole[len(head) + 1:])

    if len(tails) == 1:
        return [Line(anchor, [Seg(head), Seg(tails[0])])]
    lines = [Line(anchor, [Seg(head)])]
    for i, tail in enumerate(tails):
        lines.append(Line(anchor + 4, [Seg(tail)]) if i == 0
                     else Line(anchor + 2, [Seg(",", kind=COMMA_KIND), Seg(tail)]))
    return lines
