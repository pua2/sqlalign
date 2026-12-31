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
import dataclasses
import functools
import itertools
import re

import sqlglot
from sqlglot import exp

from sqlalign import grantwords, keywordvalues, sqlcache
from sqlalign.casing import active_style, render_expr, source_sql
from sqlalign.commas import COMMA_KIND
from sqlalign.indent import indent_text, item_pad, step
from sqlalign.ir import COMMENT_KIND, Line, Seg
from sqlalign.layout import (
    InvalidInput,
    Unsupported,
    altered_view_query,
    attach_comments,
    block_item_head,
    clause_notes,
    construct_name,
    guard_args,
    head_comments,
    layout_statement,
    property_phrase,
    source_tokens,
    wrap,
)
from sqlalign.scan import regions, scan_rules, split_prefix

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
        text = _written_with(render_expr(_copy_with_as(node, dialect), dialect), dialect)
        return [Line(anchor, [Seg(text)])]
    raise Unsupported(construct_name(node, dialect))


def _written_with(text: str, dialect: str) -> str:
    """The rendered `COPY` with the `WITH` and parentheses the author wrote, and
    only those: Postgres reads `COPY t FROM 'f' (format csv)` and `... csv header`
    as `WITH (...)`, and printing the keyword would respell the statement."""
    words = [word.upper() for _, word in source_tokens(dialect)]
    marker = " WITH ("
    if dialect != "postgres" or "WITH" in words or marker not in text:
        return text
    head, _, options = text.partition(marker)
    file_at = max((i for i, w in enumerate(words) if w in ("FROM", "TO")), default=-1)
    after = [w for w in words[file_at + 2:] if w != ";"]
    if after[:1] == ["("]:
        return f"{head} ({options}"
    return f"{head} {options[:-1]}" if options.endswith(")") else text


# The words an option's value can be: grammar, where any other word is a name.
_COPY_VALUES = frozenset({
    "CSV", "TEXT", "BINARY", "JSON", "AVRO", "ORC", "PARQUET", "TRUE", "FALSE", "ON", "OFF",
    "DEFAULT", "AUTO", "GZIP", "BZIP2", "LZOP", "ZSTD", "MANIFEST", "ESCAPE", "QUOTE",
    "REMOVEQUOTES", "IGNOREHEADER", "TRUNCATECOLUMNS", "FILLRECORD", "EMPTYASNULL",
    "BLANKSASNULL", "ACCEPTINVCHARS", "ROUNDEC", "ACCEPTANYDATE", "NOLOAD", "COMPUPDATE",
    "STATUPDATE", "ENCRYPTED", "SHAPEFILE", "NULL", "HEADER", "FREEZE", "STDIN", "STDOUT",
    "PROGRAM", "ALL", "NONE", "PRESERVE", "RAW", "DELTA", "LZO", "BYTEDICT", "RUNLENGTH",
    # an option's own name can land in a value (`csv delimiter as ','` pairs them so)
    "DELIMITER", "FORMAT", "ENCODING", "REGION", "MAXERROR", "DATEFORMAT", "TIMEFORMAT",
    "FORCE_QUOTE", "FORCE_NOT_NULL", "FORCE_NULL", "ON_ERROR", "TYPE", "FIELD_DELIMITER",
    "AS", "IAM_ROLE", "CREDENTIALS", "FIXEDWIDTH", "READRATIO",
    # Snowflake `ON_ERROR = continue`
    "CONTINUE", "ABORT_STATEMENT", "SKIP_FILE"})


def _copy_with_as(node, dialect):
    """`node` with the `AS` the author wrote between a COPY option and its value
    (`FORMAT AS PARQUET`) put back: the generator drops it, and both spellings
    parse to one tree, so the source says. The option's name carries it, the way
    sqlglot's own `FORMAT AS JSON` does. Options keep the case the author wrote
    (see `ddl_lines`), so the `AS` is cased like the name it follows and the
    clause reads in one case."""
    words = [text for _, text in source_tokens(dialect)]
    fold = str.upper if active_style().keyword_case == "upper" else str.lower
    node = node.copy()
    credentials = node.args.get("credentials")
    role = credentials.args.get("iam_role") if credentials is not None else None
    if isinstance(role, exp.Var) and isinstance(role.this, str):
        credentials.set("iam_role", exp.var(fold(role.this)))      # `iam_role default`
    for param in node.args.get("params") or ():
        for prop in param.args.get("expressions") or ():       # Snowflake `(type=csv)`
            if isinstance(prop, exp.Property) and isinstance(prop.this, exp.Var):
                prop.set("this", exp.var(fold(prop.this.name)))
                value = prop.args.get("value")
                if isinstance(value, exp.Var) and value.name.upper() in _COPY_VALUES:
                    prop.set("value", exp.var(fold(value.name)))
        name = param.this.this if isinstance(param.this, exp.Var) else None
        if not isinstance(name, str):
            continue
        spelled = fold(name)
        if (param.args.get("expression") is not None
                and any(words[i:i + 2] == [name.upper(), "AS"] for i in range(len(words)))):
            spelled = f"{spelled} {fold('AS')}"
        param.set("this", exp.var(spelled))
        # The words of the options are grammar, cased with the rest of the statement
        # whatever the author wrote (`csv ignoreheader 1`).
        value = param.args.get("expression")
        if (isinstance(value, exp.Var) and isinstance(value.this, str)
                and value.this.upper() in _COPY_VALUES):
            param.set("expression", exp.var(fold(value.this)))
    return node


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
            raise Unsupported(f"CREATE FUNCTION: {property_phrase(prop)}")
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
    text, rules = source_sql() or "", scan_rules(dialect)
    opaque = regions(text, rules)
    i = 0
    while i < len(text):
        end = opaque.get(i)
        if end is not None and text.startswith("$$", i):
            return text[i:end]
        i = i + 1 if end is None else end
    raise Unsupported("CREATE FUNCTION: no $$ body in the source")


def procedure_header(node, dialect, word, width=None):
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
    overlong = width is not None and len(head) > width.limit(0)
    split = wrap.split_parameters(head, dialect) if overlong else None
    if split is not None:
        # Past the width the parameters take a row each, under the name, in the
        # house's leading-comma list (the columns an ALTER TABLE's actions use).
        name, params = split
        if active_style().comma_position == "trailing":
            lines = [name, *(f"{item_pad()}{param}," for param in params[:-1]),
                     f"{item_pad()}{params[-1]}"]
        else:
            lines = [name, f"{item_pad()}{params[0]}",
                     *(f"{indent_text()}, {param}" for param in params[1:])]
    for prop in _properties(node):
        if not isinstance(prop, exp.WithProcedureOptions):
            raise Unsupported(f"CREATE PROCEDURE: {property_phrase(prop)}")
        lines.append(render_expr(prop, dialect))
    return lines


# What a T-SQL function header may hold besides its name, parameters and `RETURNS`: `WITH
# SCHEMABINDING` (read as a view's attribute) and `WITH EXECUTE AS ...`.
_FUNCTION_HEADER_PROPS = (exp.ReturnsProperty, exp.ViewAttributeProperty, exp.WithProcedureOptions)


def function_header(node, dialect, word, width=None):
    """The header lines of a T-SQL `CREATE [OR ALTER] FUNCTION name(params)`: the head,
    then `RETURNS ...` and each `WITH ...` clause on a line of its own. Past the width the
    parameters take a row each, and so do the columns of a table the function returns.
    The body is not here: `sqlalign.tsqlbody` lays it out.

    Any other header property declines rather than being dropped.
    """
    guard_args(node, _PROCEDURE_OK, "CREATE FUNCTION")
    function = node.this
    if not isinstance(function, exp.UserDefinedFunction) or not isinstance(
            function.this, exp.Expression):
        raise Unsupported("CREATE FUNCTION: unrecognised name")
    head = "CREATE " + (_replace_clause(dialect, "FUNCTION") + " " if node.args.get("replace")
                        else "") + f"{word} "
    name = render_expr(function.this, dialect)
    params = [render_expr(param, dialect) for param in function.expressions]
    one_line = f"{name}({', '.join(params)})"
    if render_expr(function, dialect) != one_line or not function.args.get("wrapped"):
        raise Unsupported("CREATE FUNCTION: parameters sqlglot spells differently")
    limit = width.limit(0) if width is not None else None
    if limit is not None and len(head + one_line) > limit and params:
        lines = [head + name + "(", *_column_rows(params), ")"]
    else:
        lines = [head + one_line]
    for prop in _properties(node):
        if not isinstance(prop, _FUNCTION_HEADER_PROPS):
            raise Unsupported(f"CREATE FUNCTION: {property_phrase(prop)}")
        rendered = render_expr(prop, dialect)
        lines.extend(_returns_rows(prop, rendered, dialect, limit))
    return lines


def _column_rows(items):
    """`items` one to a row, a step in, in the house comma position: the first item
    sits where the others do, two columns past the comma that leads them."""
    if active_style().comma_position == "trailing":
        return [f"{item_pad()}{item}," for item in items[:-1]] + [f"{item_pad()}{items[-1]}"]
    return [f"{item_pad()}{items[0]}", *(f"{indent_text()}, {item}" for item in items[1:])]


def _returns_rows(prop, rendered, dialect, limit):
    """`RETURNS @t TABLE (a INT, b INT)` as written on one row, or past the width with
    each column on a row of its own."""
    schema = prop.this if isinstance(prop, exp.ReturnsProperty) else None
    if limit is None or len(rendered) <= limit or not isinstance(schema, exp.Schema):
        return [rendered]
    items = [render_expr(item, dialect) for item in schema.expressions]
    opening = rendered.find("(")
    if opening < 0 or rendered[opening:] != f"({', '.join(items)})":
        return [rendered]
    return [rendered[:opening + 1], *_column_rows(items), ")"]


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
    rendered = sqlcache.parse_one(
        f"CREATE OR REPLACE {kind} x AS SELECT 1", dialect=dialect).sql(dialect)
    return "OR ALTER" if "OR ALTER" in rendered.upper() else "OR REPLACE"


# `TEMP` or `TEMPORARY`: one TemporaryProperty either way, so the source says.
# Matched at the statement's start, after its leading comments, so a comment or
# a body mentioning the other spelling cannot answer for it.
_TEMP_WORD = re.compile(r"CREATE\s+(?:OR\s+REPLACE\s+)?(?:(?:LOCAL|GLOBAL)\s+)?"
                        r"(TEMPORARY|TEMP)\b", re.IGNORECASE)


def _named_temporary(node) -> bool:
    """Whether the object's name itself says it is temporary: T-SQL's `#t`, which
    sqlglot also reports as a TEMPORARY property the author never wrote."""
    target = node.this.this if isinstance(node.this, exp.Schema) else node.this
    name = target.this if isinstance(target, exp.Table) else None
    return isinstance(name, exp.Identifier) and bool(name.args.get("temporary"))


def _create_head(node, kind, dialect):
    """`CREATE [OR REPLACE] [TEMP] [MATERIALIZED] <kind> [IF NOT EXISTS]`."""
    parts = ["CREATE"]
    if node.args.get("replace"):
        parts.append(_replace_clause(dialect, kind))
    if _has_property(node, exp.TemporaryProperty) and not _named_temporary(node):
        slash = scan_rules(dialect).slash_comment
        written = _TEMP_WORD.match(split_prefix(source_sql() or "", slash=slash)[1].lstrip())
        parts.append(written.group(1).upper() if written else "TEMPORARY")
    if _has_property(node, exp.UnloggedProperty):
        parts.append("UNLOGGED")
    if _has_property(node, exp.ExternalProperty):
        parts.append("EXTERNAL")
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
    if body is None:
        # Databricks takes a data source for one: `CREATE TEMPORARY VIEW v USING csv`.
        invalid = kind == "VIEW" and dialect != "databricks"
        raise (InvalidInput if invalid else Unsupported)(f"CREATE {kind} without a query")
    if isinstance(body, exp.Subquery):
        # `AS ( SELECT ... ) ORDER BY ...` puts clauses outside the parens that
        # this layout has nowhere to put.
        guard_args(body, {"this"}, "CREATE ... AS ( query )")
        # `AS ( SELECT ... )`: the parentheses are the author's and stay; the
        # query is laid out inside them the way a CTE's is.
        query = layout_statement(body.this, dialect, width, step(anchor), blank_after_ctes=False)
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
_HEAD_PROPERTIES = (exp.TemporaryProperty, exp.UnloggedProperty, exp.ExternalProperty,
                    exp.MaterializedProperty, exp.WithDataProperty)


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
            rows = [Line(step(anchor), [head, *_column_segs(d, scope, encode_mode, dialect)])]
        else:                                    # table-level constraint (PRIMARY KEY, ...)
            text = render_expr(d, dialect)
            if isinstance(d, exp.LikeProperty):
                text = text[1:-1]                # `LIKE t`: the generator wraps it in parens
            rows = _constraint_lines(head, _options_as_written(text, dialect),
                                     anchor, width, dialect)
        lines += attach_comments(rows, d, anchor, lines)
    lines += clause_notes(node, "close", [Line(anchor, [Seg(")")])])
    lines += _table_attributes(node, dialect, anchor)
    if not active_style().align:
        return _wrap_unaligned_columns(lines, scope, anchor, width, dialect,
                                       node.find(exp.Command) is None)
    return _wrap_wide_columns(lines, scope, anchor, width)


def _bound(width, anchor):
    """The column a row may not pass: the width itself, without its grace."""
    return width.reach(anchor)


def _constraint_lines(head, text, anchor, width, dialect):
    """A table-level constraint, on one row unless that passes the width: then
    its key list, `WITH (...)` options and filegroup each take a row of their
    own under the constraint's name, and an options list still too wide wraps
    at its commas."""
    row = step(anchor)
    text_col = row + 2                          # where the row's text starts: past `, `
    bound = _bound(width, anchor)
    if text_col + len(text) <= bound:
        return [Line(row, [head, Seg(text)])]
    pieces = _constraint_pieces(text, dialect)
    if len(pieces) == 1:
        return [Line(row, [head, Seg(text)])]
    lines = [Line(row, [head, Seg(pieces[0])])]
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
    """A column row too wide has its constraints (`COLLATE ... NOT NULL`) moved to
    a row of their own, under the type.

    Decided in two steps, after the cap. With the type column padded, a row whose
    constraints pass the width moves them, and the padding stays if no row is then
    past the width. If one still is, the cap will release the scope, so the rows
    are judged again as they are written, unpadded: only a row that is itself too
    wide moves its constraints, to a row hanging from its type."""
    from sqlalign.align import _capped_scopes, _emit, _resolve_targets, _unpad

    bound = _bound(width, anchor)
    gap = active_style().align_max_gap
    resolved = _resolve_targets(lines, gap)
    column = None if resolved is None else resolved.get((scope, "constraint"))
    if column is None:
        return lines
    padded = []
    for line in lines:
        seg = _constraint_seg(line, scope)
        if seg is None or column + len(seg.text) <= bound:
            padded.append(line)
            continue
        # An empty tagged segment stays behind to hold the constraint column,
        # which every other row's constraints are placed by.
        padded += [Line(line.indent, [*line.segs[:line.segs.index(seg)],
                                      Seg("", scope=scope, kind="constraint")]),
                   Line(line.indent, [Seg(seg.text, scope=scope, kind="type")])]
    resolved = _resolve_targets(padded, gap)
    if resolved is None:
        return lines
    rows = list(_emit(padded, resolved))
    if not active_style().align_within_width or scope not in _capped_scopes(padded, rows, width):
        return padded
    out = []
    for line in lines:
        seg = _constraint_seg(line, scope)
        kept = [s for s in line.segs if s is not seg and s.text]
        size = line.indent + sum(len(s.text) for s in kept) + len(kept) - 1
        if seg is None or size + 1 + len(seg.text) <= bound:
            out.append(line)
            continue
        hang, _ = _constraint_hang(line, kept, seg, scope, bound)
        out += [Line(line.indent, [s for s in line.segs if s is not seg]),
                Line(line.indent, [Seg(seg.text)], hang=hang)]
    _unpad(out, {scope})                 # the cap's verdict, taken here so the hang follows it
    return out


def _wrap_unaligned_columns(lines, scope, anchor, width, dialect, wrappable):
    """`_wrap_wide_columns` for a style that aligns nothing: a column row too wide, the
    comma a trailing-comma list adds counted, has its constraints moved to a row of their
    own, and that row is wrapped. A comment after the definition goes to its last row.

    The wrap is done here, not left to the pass over the whole statement, which knows
    neither the comma to come nor how to wrap a row that carries a comment."""
    bound = _bound(width, anchor)
    trailing = active_style().comma_position == "trailing"
    out = []
    for i, line in enumerate(lines):
        seg = _constraint_seg(line, scope)
        comments = [s for s in line.segs if s.kind == COMMENT_KIND]
        code = [s for s in line.segs if s.text and s not in comments]
        rest = lines[i + 1].segs if i + 1 < len(lines) else []
        comma = int(trailing and bool(rest) and rest[0].kind == COMMA_KIND)
        if seg is None or line.indent + len(" ".join(s.text for s in code)) + comma <= bound:
            out.append(line)
            continue
        hang, column = _constraint_hang(line, code, seg, scope, bound)
        rows = [Line(column, [Seg(seg.text)], hang=hang)]
        if wrappable:
            rows = wrap.wrap_overlong(rows, dialect, width, comma)
        rows[-1].segs.extend(comments)
        kept = [s for s in line.segs if s is not seg and s not in comments]
        out += [dataclasses.replace(line, segs=kept), *rows]
    return out


def _constraint_hang(line, kept, seg, scope, bound):
    """Where the constraints `seg` of `line` hang on a row of their own, and the column
    that is: under the type; when that column leaves no room (the next column's comma may
    follow the row), two columns in from the name."""
    type_seg = next(s for s in kept if s.scope == scope and s.kind == "type")
    before_type = kept[:kept.index(type_seg)]
    type_col = line.indent + sum(len(s.text) + 1 for s in before_type)
    if type_col + len(seg.text) + 1 <= bound:
        return (type_seg, 0), type_col
    return (before_type[-1], 2), type_col - len(before_type[-1].text) - 1 + 2


def _constraint_seg(line, scope):
    return next((x for x in line.segs if x.scope == scope and x.kind == "constraint"), None)


def _column_segs(col, scope, encode_mode, dialect):
    name = render_expr(col.this, dialect)
    constraints = list(col.args.get("constraints", []))
    if col.args.get("kind") is None:
        # A T-SQL computed column (`[c] AS (expr) PERSISTED`) has no type: its `AS (...)`
        # stands in the type column, and the constraints after it stay in theirs.
        computed = constraints[:1]
        if encode_mode or not computed or not isinstance(
                computed[0].args.get("kind"), exp.ComputedColumnConstraint):
            raise Unsupported("column without a type")
        type_text = render_expr(computed[0], dialect)
        constraints = constraints[1:]
    else:
        type_text = render_expr(col.args["kind"], dialect)
    segs = [Seg(name), Seg(type_text, scope=scope, kind="type")]
    if encode_mode:
        nul, enc = _split_redshift_constraints(col, dialect)
        if nul:
            segs.append(Seg(nul, scope=scope, kind="nul"))
        if enc:
            segs.append(Seg(enc, scope=scope, kind="enc"))
    else:
        text = " ".join(_options_as_written(render_expr(c, dialect), dialect)
                        for c in constraints)
        if text:
            segs.append(Seg(text, scope=scope, kind="constraint"))
    return segs


def _has_encode(col):
    return any(isinstance(c.args.get("kind"), exp.EncodeColumnConstraint)
               for c in col.args.get("constraints", []))


def _split_redshift_constraints(col, dialect):
    """Redshift's two constraint columns: (identity and nullability, ENCODE)."""
    nul, enc = [], ""
    for c in col.args.get("constraints", []):
        k = c.args.get("kind")
        if isinstance(k, exp.NotNullColumnConstraint):
            nul.append("NULL" if k.args.get("allow_null") else "NOT NULL")
        elif isinstance(k, exp.GeneratedAsIdentityColumnConstraint) and k.args.get("start"):
            nul.append(render_expr(c, dialect))             # `IDENTITY(1, 1)`
        elif isinstance(k, exp.EncodeColumnConstraint):
            enc = render_expr(c, dialect)
        else:
            raise Unsupported(f"column constraint: {property_phrase(k)}")
    return " ".join(nul), enc


# Databricks table attributes laid out one per line, in the order written.
_DATABRICKS_TABLE_PROPS = (exp.FileFormatProperty, exp.PartitionedByProperty,
                           exp.ClusterProperty, exp.LocationProperty,
                           exp.SchemaCommentProperty)


def _table_attributes(node, dialect, anchor,
                      skip=(exp.TemporaryProperty, exp.UnloggedProperty, exp.ExternalProperty)):
    """Table attributes after the closing paren (before AS on a CTAS): Redshift
    DISTSTYLE + DISTKEY share one line and SORTKEY takes the next; T-SQL's
    `ON [PRIMARY]` filegroup takes its own; Databricks's `USING`, `PARTITIONED
    BY`, `CLUSTER BY`, `LOCATION`, `COMMENT` and `TBLPROPERTIES` take one line
    each, in the order written. `skip` are the properties the CREATE line spells
    itself; any other property declines rather than being dropped."""
    props = node.args.get("properties")
    if props is None:
        return []
    diststyle = distkey = sortkey = filegroup = backup = refresh = None
    storage: list[str] = []                 # `WITH (fillfactor = 70, oids = false)`
    external: list[str] = []                # Redshift Spectrum: `STORED AS`, `LOCATION`
    spectrum = dialect == "redshift" and _has_property(node, exp.ExternalProperty)
    # Databricks, in source order: a string per attribute, and a list for a run
    # of `'k' = 'v'` pairs, which sqlglot flattens out of their TBLPROPERTIES.
    databricks: list[str | list[str]] = []
    # T-SQL's `WITH SCHEMABINDING, VIEW_METADATA` after a view's name, and `WITH
    # (DATA_COMPRESSION = PAGE)` after a table's columns: one clause each, in the order
    # written, whatever number of properties sqlglot split it into.
    view_attributes: list[str] = []
    table_options: list[str] = []
    for p in props.expressions:
        if isinstance(p, skip):
            continue
        if dialect == "tsql" and isinstance(p, exp.ViewAttributeProperty):
            view_attributes.append(str(p.this))
            continue
        if dialect == "tsql" and type(p) is exp.Property:
            table_options.append(render_expr(p, dialect))
            continue
        if dialect == "databricks" and isinstance(p, exp.FileFormatProperty):
            if p.args.get("hive_format"):
                # `STORED AS parquet` is a Hive SerDe table, not the data-source
                # table `USING parquet` makes.
                raise Unsupported("table property: STORED AS")
            # The format as written (`delta`): the property's generator would
            # uppercase it, rendering the format alone does not.
            if p.this is None:
                raise InvalidInput("table property: USING without a format")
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
        elif spectrum and isinstance(p, exp.FileFormatProperty) and p.args.get(
                "hive_format") and isinstance(p.this, exp.Var):
            external.append(f"STORED AS {render_expr(p.this, dialect)}")
        elif spectrum and isinstance(p, exp.LocationProperty):
            external.append(f"LOCATION {render_expr(p.this, dialect)}")
        elif type(p) is exp.Property and dialect in ("postgres", "redshift"):
            value = render_expr(p.args["value"], dialect)
            storage.append(f"{render_expr(p.this, dialect)} = {value}")
        elif isinstance(p, exp.OnProperty):
            filegroup = render_expr(p, dialect)
        elif isinstance(p, (exp.BackupProperty, exp.AutoRefreshProperty)) and dialect == "redshift":
            # Redshift's `BACKUP { YES | NO }` and `AUTO REFRESH { YES | NO }`.
            words = ("BACKUP",) if isinstance(p, exp.BackupProperty) else ("AUTO", "REFRESH")
            if p.this is None:
                raise InvalidInput(f"table property: {' '.join(words)} without a value")
            text = " ".join((*words, p.this.name.upper()))
            if isinstance(p, exp.BackupProperty):
                backup = text
            else:
                refresh = text
        elif (isinstance(p, (exp.DistStyleProperty, exp.DistKeyProperty, exp.SortKeyProperty))
              and dialect != "redshift"):
            # Redshift's attributes, which every dialect parses but only
            # Redshift's generator prints: the others raised on a SORTKEY list.
            raise Unsupported(f"table property: {property_phrase(p)} outside Redshift")
        elif isinstance(p, exp.DistStyleProperty):
            diststyle = "DISTSTYLE " + str(p.this).upper()
        elif isinstance(p, exp.DistKeyProperty):
            distkey = _space_before_paren(render_expr(p, dialect))
        elif isinstance(p, exp.SortKeyProperty):
            sortkey = _space_before_paren(render_expr(p, dialect))
        else:
            raise Unsupported(f"table property: {property_phrase(p)}")
    lines = [Line(anchor, [Seg(backup)])] if backup else []
    lines += [Line(anchor, [Seg(text)]) for text in external]
    lines += [Line(anchor, [Seg(item if isinstance(item, str)
                               else f"TBLPROPERTIES ({', '.join(item)})")])
             for item in databricks]
    if view_attributes:
        lines.append(Line(anchor, [Seg("WITH " + ", ".join(view_attributes))]))

    if diststyle or distkey:
        lines += clause_notes(node, "dist", [
            Line(anchor, [Seg(" ".join(x for x in (diststyle, distkey) if x))])])
    if sortkey:
        lines += clause_notes(node, "sort", [Line(anchor, [Seg(sortkey)])])
    if filegroup:
        lines.append(Line(anchor, [Seg(filegroup)]))
    if table_options:
        lines.append(Line(anchor, [Seg(_options_as_written(
            f"WITH ({', '.join(table_options)})", dialect))]))
    if storage:
        lines.append(Line(anchor, [Seg(f"WITH ({', '.join(storage)})")]))
    if refresh:
        lines.append(Line(anchor, [Seg(refresh)]))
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
    words = [text for _, text in source_tokens(dialect)]
    verb = "TRUNCATE TABLE" if words[1:2] == ["TABLE"] else "TRUNCATE"     # as written
    lines = [Line(anchor, [Seg(f"{verb} {tables}")])]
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
            lines += [Line(step(anchor), [block_item_head(i), Seg(c)])
                      for i, c in enumerate(columns)]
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
            return text[:found[1] - len(generated)] + _option_words(options) + text[found[1]:]
    return text


_OPTION_PAIR = re.compile(r"\b(?P<name>[A-Za-z_]\w*)(?P<eq>\s*=\s*)(?P<value>[A-Za-z_]\w*)?")


def _option_words(options: str) -> str:
    """`options`, a `WITH (a = b, ...)` group as written, with the option names and value
    words that are keywords (`sqlalign.keywordvalues`) in the style's case."""
    fold = str.upper if active_style().keyword_case == "upper" else str.lower

    def case(found: re.Match) -> str:
        name, value = found.group("name"), found.group("value")
        if name.upper() not in keywordvalues.WITH_OPTIONS:
            return found.group(0)
        out = fold(name) + found.group("eq")
        if value is not None:
            out += fold(value) if value.upper() in keywordvalues.WITH_VALUES else value
        return out

    return _OPTION_PAIR.sub(case, options)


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


_INDEX_CLAUSES = ("INCLUDE ", "WITH ", "TABLESPACE ", "PARTITION BY ", "ON ")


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
    if not cuts or cuts[0] != 0:
        return None
    parts = [rest[a + 1:b] for a, b in zip(cuts, [*cuts[1:], len(rest)], strict=True)]
    return parts if " ".join(parts) == rest[1:] else None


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
    keyword, preserve identifiers. A GRANT or REVOKE is read by `grantwords`, which
    knows its keywords from its names."""
    from sqlglot.tokens import Tokenizer
    keywords = {kw for kw in Tokenizer(dialect=dialect).KEYWORDS if " " not in kw}
    keywords |= _GRANT_KEYWORDS
    raw = " ".join(f"{command.this} {command.args.get('expression', '')}".split())
    spans = grantwords.classify(raw, dialect)
    if spans is not None:
        # A GRANT or REVOKE: its own words are cased, every name as written.
        out, at = [], 0
        for start, end, is_keyword in spans:
            out.append(raw[at:start])
            out.append(raw[start:end].upper() if is_keyword else raw[start:end])
            at = end
        return "".join(out) + raw[at:]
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
    if node.this is None:
        # `ALTER SESSION SET ...` names no object sqlglot models: declined by name.
        raise Unsupported("ALTER: unparsed target")
    if any(isinstance(action, exp.Command) for action in actions):
        # An action sqlglot kept as raw text has no parse to tell its keywords from its
        # names, and a list of actions that `sqlalign.verbatimcase` does not read cannot be
        # half cased: the statement is declined, by name, and stays as written.
        raise Unsupported("ALTER: unparsed action")

    exists = " IF EXISTS" if node.args.get("exists") else ""
    only = " ONLY" if node.args.get("only") else ""
    head = f"ALTER {kind.upper()}{exists}{only} {render_expr(node.this, dialect)}"
    query = altered_view_query(node)
    if query is not None:
        rows = layout_statement(query, dialect, width, anchor, blank_after_ctes=False)
        lines = [Line(anchor, [Seg(f"{head} AS")])]
        head_comments(lines, rows, query)
        return lines + rows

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
            lines.append(Line(step(anchor) + 2, [Seg(tail)]))
        else:
            lines.append(Line(step(anchor), [Seg(",", kind=COMMA_KIND), Seg(tail)]))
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


def _declaration_starts(words):
    """Where each declaration of the statement's list begins: after `DECLARE` and
    after a `,` outside parentheses. A default's own `@a AS x` is not one."""
    depth = 0
    for i, word in enumerate(words):
        if word == "(":
            depth += 1
        elif word == ")":
            depth -= 1
        elif depth == 0 and (word == "DECLARE" or word == ","):
            yield i + 1


def _declare_with_as(tail, item, dialect):
    """`tail`, one declaration, with the `AS` the author wrote between the
    variable and its type (`DECLARE @a AS int`): both spellings parse to one
    tree, so the source says."""
    # Only T-SQL's `@a` is a Parameter; Databricks names the variable by an identifier,
    # with no `@` and no `AS` to restore.
    name = item.this[0] if isinstance(item.this, list) and item.this else None
    variable = name.this.this if isinstance(name, exp.Parameter) else None
    if not isinstance(variable, str):
        return tail
    words = [text for _, text in source_tokens(dialect)]
    written = any(words[i:i + 3] == ["@", variable.upper(), "AS"]
                  for i in _declaration_starts(words))
    prefix = f"@{variable}"
    if written and tail.startswith(prefix + " "):
        return f"{prefix} AS{tail[len(prefix):]}"
    return tail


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
        tails.append(_declare_with_as(whole[len(head) + 1:], item, dialect))

    if len(tails) == 1:
        return [Line(anchor, [Seg(head), Seg(tails[0])])]
    lines = [Line(anchor, [Seg(head)])]
    for i, tail in enumerate(tails):
        lines.append(Line(step(anchor) + 2, [Seg(tail)]) if i == 0
                     else Line(step(anchor), [Seg(",", kind=COMMA_KIND), Seg(tail)]))
    return lines
