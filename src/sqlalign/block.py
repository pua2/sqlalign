"""Block (indent-based) layout: `Style.layout_style = "block"`.

The hanging layout already breaks a query into rows at the right places (one item,
predicate or clause per row). This pass keeps those rows, adds the breaks a block
style needs (a clause's contents under its keyword, a parenthesis or CASE that
spans rows opened and closed on rows of their own, a subquery always) and
recomputes every row's indent from the nesting. It moves whitespace only: every
token and comment is written back as it was, in order, so it cannot change what
the statement says.
"""
import sqlglot
from sqlglot import exp
from sqlglot.errors import TokenError

from sqlalign.config import Width
from sqlalign.indent import indent_text
from sqlalign.layout import altered_view_query
from sqlalign.scan import scan_comments, scan_rules
from sqlalign.style import Style

# The statements with clauses of their own, laid out in block style with CREATE TABLE.
_QUERIES = (exp.Query, exp.Insert, exp.Update, exp.Delete, exp.Merge)
# The statements with no clauses: their rows and brackets are indented, and the
# subqueries in them opened. One-row commands keep the hanging layout.
_LISTS = (exp.Alter, exp.Grant, exp.Revoke, exp.Declare)

# Clause keywords that stand alone on their row, their contents a step in.
_HEADS = {("SELECT",), ("FROM",), ("WHERE",), ("GROUP", "BY"), ("HAVING",),
          ("ORDER", "BY"), ("QUALIFY",), ("WINDOW",), ("SET",), ("RETURNING",)}
# Clauses that open a row and keep their contents on it.
_LINE_CLAUSES = {("VALUES",), ("LIMIT",), ("OFFSET",), ("FETCH",), ("UNION",), ("INTERSECT",),
                 ("EXCEPT",), ("MINUS",), ("ON", "CONFLICT"), ("LATERAL", "VIEW"), ("PIVOT",),
                 ("UNPIVOT",), ("FOR",), ("OPTION",), ("INTO",)}
_JOIN_WORDS = {"NATURAL", "LEFT", "RIGHT", "FULL", "INNER", "OUTER", "CROSS", "SEMI", "ANTI",
               "ASOF", "HASH", "LOOP", "MERGE", "REMOTE", "STRAIGHT_JOIN"}
# The clause words an operand in brackets can follow.
_OPERAND_CLAUSES = {"line UNION", "line INTERSECT", "line EXCEPT", "line MINUS"}


class _Item:
    """A token or a comment: its text, the gap written before it, and whether it
    starts a row."""

    def __init__(self, text: str, gap: str, comment: bool):
        self.text, self.gap, self.comment = text, gap, comment
        self.word = "" if comment else " ".join(text.upper().split())
        self.rows = gap.count("\n")         # line breaks before it; 0 rides the row
        self.match: int | None = None       # the other bracket, or CASE's END
        self.expand = False                 # the bracket or CASE opens a block
        self.merge: str | None = None       # a MERGE's own USING, WHEN, THEN or OUTPUT


def _items(text: str, dialect: str) -> list[_Item] | None:
    """`text` as tokens and comments, or None where the two do not cover it (the
    caller then keeps the hanging layout)."""
    try:
        tokens = sqlglot.Dialect.get_or_raise(dialect).tokenize(text)
    except TokenError:
        return None
    comments = scan_comments(text, scan_rules(dialect))
    spans = sorted([(c.start, c.end, True) for c in comments]
                   + [(t.start, t.end + 1, False) for t in tokens])
    items, pos = [], 0
    for start, end, is_comment in spans:
        gap = text[pos:start]
        if start < pos or gap.strip():
            return None
        items.append(_Item(text[start:end].rstrip(), gap, is_comment))
        pos = start + len(items[-1].text)
    return None if text[pos:].strip() else items


def _pair(items: list[_Item]) -> None:
    """Link each `(`/`[` to its closer and each CASE to its END."""
    stack: list[int] = []
    for n, item in enumerate(items):
        if item.word in ("(", "[") or (item.word == "CASE" and not _named(items, n)):
            stack.append(n)
        elif stack and (item.word, items[stack[-1]].word) in (
                (")", "("), ("]", "["), ("END", "CASE")) and not _named(items, n):
            opener = stack.pop()
            items[opener].match, item.match = n, opener


# The words that may follow each of a MERGE's own.
_AFTER = {"USING": ("WHEN",), "WHEN": ("THEN",), "THEN": ("WHEN", "OUTPUT"), "OUTPUT": ()}
# After these a column or a value comes, never a clause.
_BEFORE_A_VALUE = frozenset((",", "SET", "=", "+", "-", "*", "/", "%"))


def _names_output(items: list[_Item], n: int, dialect: str) -> bool:
    """Whether the OUTPUT at `n` is a column (`SET output = 1`), not T-SQL's clause."""
    if dialect != "tsql":
        return True
    after = items[n + 1].word if n + 1 < len(items) else ""
    return items[n - 1].word in _BEFORE_A_VALUE or after in ("=", ".", ",")


def _mark_merge(items: list[_Item], dialect: str) -> None:
    """Note a MERGE's own USING, the WHEN and THEN of its branches and its OUTPUT: a
    CASE, a subquery or a join writes the same words inside an expression."""
    n, wanted = 0, ("USING",)
    while n < len(items):
        item = items[n]
        if item.word in ("(", "[", "CASE") and item.match is not None:
            n = item.match
        elif item.word in wanted and not _named(items, n) and not (
                item.word == "OUTPUT" and _names_output(items, n, dialect)):
            item.merge = item.word
            wanted = _AFTER[item.word]
        n += 1


def _named(items: list[_Item], n: int) -> bool:
    """Whether the word at `n` is a name (`t.case`, `AS set`), not a keyword."""
    return n > 0 and items[n - 1].word in (".", "AS")


def _next_token(items: list[_Item], n: int) -> int | None:
    return next((i for i in range(n + 1, len(items)) if not items[i].comment), None)


def _words(items: list[_Item], n: int, count: int) -> list[str]:
    """Up to `count` token words from `n`, comments skipped."""
    found = []
    while n is not None and len(found) < count:
        found += items[n].word.split()
        n = _next_token(items, n)
    return found[:count]


def _clause(items: list[_Item], n: int, previous: str, updating: bool) -> str | None:
    """`head`, `line` or `join` when the token at `n` opens a clause of a query,
    `previous` being the token word before it."""
    word = items[n].word.split()[:1]
    # `AS SELECT` opens a view's query; after `.` or `AS` any other word is a name.
    if not word or previous == "." or (previous == "AS" and word[0] != "SELECT"):
        return None
    following = _next_token(items, n)
    if following is not None and items[following].word in (".", ","):
        return None
    ahead = _words(items, n, 4)
    if ahead[0] == "JOIN" or ahead[0] in _JOIN_WORDS:
        rest = iter(ahead)
        for w in rest:
            if w in ("JOIN", "APPLY", "STRAIGHT_JOIN"):
                return None if previous in _JOIN_WORDS else "join"
            if w not in _JOIN_WORDS:
                return None
        return None
    for kind, clauses in (("head", _HEADS), ("line", _LINE_CLAUSES)):
        for clause in clauses:
            if tuple(ahead[:len(clause)]) != clause:
                continue
            if clause == ("FROM",) and previous in ("DISTINCT", "DELETE"):
                return None
            if clause == ("SET",) and not updating:
                return None
            if clause == ("INTO",) and previous in ("INSERT", "MERGE"):
                return None
            if clause in (("PIVOT",), ("UNPIVOT",)) and ahead[1:2] not in (
                    ["("], ["INCLUDE"], ["EXCLUDE"]):
                return None
            return kind
    return None


def _head_end(items: list[_Item], n: int) -> int:
    """The last token of the clause keyword opening at `n`: `GROUP BY`, or `SELECT`
    with its `DISTINCT [ON (...)]` or `TOP n`, which stay on its row."""
    end = n
    if items[n].word in ("GROUP", "ORDER"):
        return _next_token(items, n)
    if items[n].word != "SELECT":
        return end
    while (after := _next_token(items, end)) is not None:
        word = items[after].word
        if word in ("DISTINCT", "ALL", "PERCENT"):
            end = after
        elif word == "ON" and items[end].word == "DISTINCT":
            end = items[_next_token(items, after)].match or end
        elif word == "TOP":
            value = _next_token(items, after)
            end = items[value].match if items[value].word == "(" else value
        elif word == "WITH" and _words(items, after, 2)[1:] == ["TIES"]:
            end = _next_token(items, after)
        else:
            break
    return end


def _is_query(items: list[_Item], n: int) -> bool:
    """Whether the parenthesis opening at `n` holds a query."""
    first = _next_token(items, n)
    while first is not None and items[first].word == "(":
        first = _next_token(items, first)
    return first is not None and items[first].word in ("SELECT", "WITH")


def _expand(items: list[_Item]) -> None:
    """Mark the brackets and CASEs that open a block: a subquery, any that spans
    rows, and DISTINCT ON's (LT14 takes SELECT as alone on its row only then, but
    for a file's first statement)."""
    for n, item in enumerate(items):
        if item.match is None or item.match < n:
            continue
        inside = items[n + 1:item.match + 1]
        item.expand = (any(i.rows for i in inside)
                       or (item.word == "(" and (_is_query(items, n) or [
                           i.word for i in items[max(n - 2, 0):n]] == ["DISTINCT", "ON"])))


def _break(items: list[_Item], n: int | None) -> None:
    """Start a row at `n`, unless it already does."""
    if n is not None and not items[n].rows:
        items[n].rows = 1


def _rides(items: list[_Item], n: int) -> bool:
    """Whether a comment follows the token at `n` on its row. No break goes
    after such a token: it would change what the comment is about."""
    return n + 1 < len(items) and items[n + 1].comment and not items[n + 1].rows


def _break_after(items: list[_Item], n: int) -> None:
    """Start a row after `n`, unless a comment rides its row."""
    if n + 1 < len(items) and not _rides(items, n):
        _break(items, n + 1)


class _Frame:
    """An open block: the indent of its opening row, that of the rows inside, and
    for a query the clause they are in."""

    def __init__(self, kind: str, opener: int, base: int, closer: int | None):
        self.kind, self.opener, self.base, self.closer = kind, opener, base, closer
        self.clause: str | None = None
        self.depth = 0          # brackets left inline inside this block
        self.updating = False
        self.conflicting = False        # inside ON CONFLICT ... DO UPDATE
        self.limit: int | None = None   # where the LIMIT clause opens
        self.then_row = False           # the CASE arm's THEN starts its row
        self.listing = False            # in the rows of a VALUES that stands alone
        self.acting = False             # in the action of a MERGE branch


def _enter_clause(items: list[_Item], n: int, previous: str, frame: _Frame) -> str | None:
    """The kind of clause the token at `n` opens in `frame`, noting an UPDATE and
    where a MERGE's action starts."""
    word = items[n].word
    if items[n].merge:
        frame.acting = items[n].merge == "THEN"
        if frame.acting:
            return None
        # An OUTPUT list of several rows goes under its keyword.
        wraps = items[n].merge == "OUTPUT" and any(i.rows for i in items[n + 1:])
        return "head" if wraps else "line"
    frame.updating |= word == "UPDATE"
    frame.conflicting |= word == "UPDATE" and previous == "DO"
    kind = _clause(items, n, previous, frame.updating)
    if kind and word == "SET" and _words(items, n, 2)[1:] == ["*"]:
        return "line"                       # MERGE's `UPDATE SET *`
    # The WHERE of DO UPDATE keeps its condition on its row.
    return "line" if kind and word == "WHERE" and frame.conflicting else kind


def _has_several_rows(items: list[_Item], n: int) -> bool:
    """Whether the VALUES at `n` lists more than one row of values."""
    first = _next_token(items, n)
    if first is None or items[first].word != "(" or items[first].match is None:
        return False
    comma = _next_token(items, items[first].match)
    return comma is not None and items[comma].word == ","


def _join_offset(items: list[_Item], limit: int, offset: int) -> bool:
    """Put OFFSET on LIMIT's row, unless a block stands between. A comment there
    has already kept the whole statement as written."""
    between = items[limit + 1:offset + 1]
    if any(item.expand for item in between):
        return False
    for item in between:
        item.rows = 0
    return True


def _break_then(items: list[_Item], n: int, dialect: str) -> None:
    """A MERGE action starts a row. T-SQL's THEN goes with it, the others' stays
    with the WHEN: where sqlfluff expects each."""
    if dialect == "tsql":
        _break(items, n)
    else:
        _break_after(items, n)


def _join_insert(items: list[_Item], n: int, width: Width, level: int) -> None:
    """Put the column list opening at `n` on its INSERT's row, as `UPDATE SET` is one
    row. It opens a block where that row, `level` indent columns in, would pass `width`."""
    bracket = items[n:items[n].match + 1]
    items[n].rows = 0
    row = level + len("INSERT") + sum(len(i.text) + bool(i.gap or i is bracket[0])
                                      for i in bracket)
    if width.width != width.OFF and row > width.width and not items[n].expand:
        items[n].expand = True


def _add_breaks(items: list[_Item], dialect: str, trailing: bool, root: str,
                width: Width, indent: int) -> None:
    """The rows a block layout has and the hanging one does not; `root` is the kind of
    the statement's own frame and `indent` the columns of one level."""
    queries = [_Frame(root, 0, 0, None)]
    for n, item in enumerate(items):
        if item.comment:
            continue
        frame = queries[-1]
        if frame.acting and item.word == "(" and items[n - 1].word == "INSERT":
            _join_insert(items, n, width, indent)
        if item.word == "VALUES" and _has_several_rows(items, n):
            _break_after(items, n)
        if item.expand:
            _break_after(items, n)
            _break(items, item.match)
            if item.word == "CASE":
                _break_case(items, n)
            else:
                queries.append(_Frame("query" if _is_query(items, n) else "paren",
                                      0, 0, item.match))
                continue
        elif item.word in ("(", "["):
            frame.depth += 1
        elif item.word in (")", "]"):
            if n == frame.closer:
                queries.pop()
            else:
                frame.depth -= 1
        if frame.kind != "query" or frame.depth:
            continue
        previous = next((i.word for i in reversed(items[:n]) if not i.comment), "")
        kind = _enter_clause(items, n, previous, frame)
        if item.merge == "THEN":
            _break_then(items, n, dialect)
        elif frame.acting and item.word == "SET" and items[n - 1].word == "UPDATE":
            item.rows = 0                   # `UPDATE SET` is the action's keyword
        if (frame.clause or "").startswith("join") and not _rides(items, n):
            _break_wrapped_on(items, n, previous)
        if kind:
            last = _head_end(items, n) if kind == "head" else n
            if item.word == "LIMIT":
                frame.limit = n
            joined = (item.word == "OFFSET" and frame.limit is not None
                      and _join_offset(items, frame.limit, n))
            joined |= frame.acting and item.word == "SET" and previous == "UPDATE"
            if previous and not joined:
                _break(items, n)
            frame.clause = f"{kind} {item.word.split()[0]}"
            if kind == "head":
                _break_after(items, last)
        elif item.word == "," and frame.clause == "head SELECT":
            if trailing:
                _break_after(items, n)
            else:
                _break(items, n)


def _break_wrapped_on(items: list[_Item], n: int, previous: str) -> None:
    """A join's ON goes to its own row when its condition takes more than one."""
    if items[n].word != "ON" or previous == "DISTINCT":
        return
    i = n + 1
    while i < len(items):
        item = items[i]
        if item.word == ")" or (not item.comment and _clause(items, i, "", False)):
            return
        end = item.match if item.word in ("(", "[", "CASE") and item.match else i
        if any((t.rows or t.expand) and not t.comment for t in items[i:end + 1]):
            _break(items, n)
            return
        i = end + 1


def _break_case(items: list[_Item], n: int) -> None:
    """Every WHEN and ELSE of the CASE at `n` on a row of its own. A WHEN whose
    condition takes several rows stands alone, the condition and THEN under it. A
    THEN or ELSE value that wraps outside brackets starts under its keyword."""
    end, i, when = items[n].match, n + 1, None
    while i < end:
        item = items[i]
        if item.word == "CASE" and item.match is not None:
            i = item.match
        elif item.word in ("WHEN", "ELSE") and not _named(items, i):
            _break(items, i)
            when = i if item.word == "WHEN" else None
        elif item.word == "THEN" and when is not None and not _named(items, i):
            if any(t.rows for t in items[when + 1:i] if not t.comment):
                _break_after(items, when)
                if not _rides(items, i - 1):
                    _break(items, i)
            when = None
        if item.word in ("THEN", "ELSE") and not _named(items, i) and _wraps(items, i, end):
            _break_after(items, i)
        i += 1


def _wraps(items: list[_Item], n: int, end: int) -> bool:
    """Whether the CASE value after the THEN or ELSE at `n` breaks outside brackets."""
    i = _next_token(items, n)
    while i is not None and i < end and items[i].word not in ("WHEN", "ELSE"):
        item = items[i]
        if item.rows:
            return True
        opens = item.word in ("(", "[", "CASE") and item.match is not None
        i = _next_token(items, item.match if opens else i)
    return False


def _indents(items: list[_Item], dialect: str, root: str, base: int,
             alter: bool) -> dict[int, int]:
    """The indent level of the row each item that starts one is on. `root` is the
    kind of the statement's own frame and `base` the level of its later rows; `alter`
    says it is a Databricks ALTER."""
    frames = [_Frame(root, 0, base, None)]
    levels: dict[int, int] = {}
    level, pending = 0, []
    for n, item in enumerate(items):
        starts = item.rows > 0 or n == 0
        frame = frames[-1]
        if item.comment:
            if starts:
                pending.append(n)
            continue
        previous = next((i.word for i in reversed(items[:n]) if not i.comment), "")
        kind = None
        if frame.kind == "query" and not frame.depth:
            kind = _enter_clause(items, n, previous, frame)
            if kind:
                frame.clause, frame.listing = f"{kind} {item.word.split()[0]}", False
        if starts or (pending and pending[-1] == n - 1):    # or after a comment on its row
            level = _level(frame, n, item, kind, dialect) if n else 0
            if starts:
                levels[n] = level
                if n and alter and len(frames) == 1:
                    frame.clause = "action"
            for i in pending:
                levels[i] = level
            pending = []
        if item.word == "VALUES":
            frame.listing = n + 1 < len(items) and items[n + 1].rows > 0
        if frame.kind == "case" and item.word in ("WHEN", "THEN", "ELSE"):
            frame.then_row = item.word == "THEN" and starts
        if n == frame.closer:
            frames.pop()
        elif item.expand:
            inner = "case" if item.word == "CASE" else (
                "query" if _is_query(items, n) else "paren")
            frames.append(_Frame(inner, level, level + 1, item.match))
        elif item.word in ("(", "["):
            frame.depth += 1
        elif item.word in (")", "]"):
            frame.depth -= 1
    return levels | dict.fromkeys(pending, 0)


def _level(frame: _Frame, n: int, item: _Item, kind: str | None, dialect: str) -> int:
    """The indent of a row whose first token is `item`, at `n`, inside `frame`;
    `kind` is that of the clause it opens. These are the levels sqlfluff's LT02 expects."""
    if n == frame.closer:
        return frame.opener
    if frame.kind == "case":
        if item.word in ("WHEN", "ELSE"):
            return frame.base
        return frame.base + 1 + (frame.then_row and item.word != "THEN")
    if frame.listing:
        return frame.base + 1
    if frame.kind == "paren" or frame.clause is None:
        # What wraps under a Databricks ALTER action sits a step inside it.
        return frame.base + (frame.clause == "action" and item.word != ",")
    # DO UPDATE's SET and WHERE sit inside ON CONFLICT.
    # A MERGE action's clauses sit inside its WHEN.
    nest = ((frame.conflicting and frame.clause.endswith((" SET", " WHERE")))
            or (frame.acting and (kind is not None or frame.clause.endswith(" SET"))))
    if kind:
        # T-SQL reads OFFSET and FETCH as part of ORDER BY.
        return frame.base + nest + (dialect == "tsql" and item.word in ("OFFSET", "FETCH"))
    # A MERGE branch's condition stays level with its WHEN.
    if frame.clause == "line WHEN" and not frame.acting:
        return frame.base
    if frame.clause.startswith("head"):
        # A comma-joined table's leading comma stands at FROM.
        return frame.base + (not (item.word == "," and frame.clause == "head FROM")) + nest
    if item.word == "," or (item.word == "(" and frame.clause in _OPERAND_CLAUSES):
        return frame.base
    return frame.base + 1


def reflow(text: str, node: exp.Expression, dialect: str, style: Style) -> str:
    """`text`, a statement in the hanging layout, in the block layout; unchanged
    for a statement that has none (`applies`)."""
    items = _items(text, dialect) if applies(node) else None
    if not items:
        return text
    _pair(items)
    _expand(items)
    if isinstance(node, exp.Merge):
        _mark_merge(items, dialect)
    root = "paren" if isinstance(node, _LISTS) and altered_view_query(node) is None else "query"
    # A declaration list sits a step in, as do Databricks ALTER actions; other
    # dialects' ALTER and every GRANT keep their rows level with the verb.
    alter = root == "paren" and isinstance(node, exp.Alter) and dialect == "databricks"
    # A declaration that wraps goes under DECLARE, as a list of them does (LT02).
    if isinstance(node, exp.Declare) and _wraps(items, 0, len(items)):
        _break(items, _next_token(items, 0))
    _add_breaks(items, dialect, style.comma_position == "trailing", root, style.width,
                style.indent_width)
    levels = _indents(items, dialect, root, int(alter or isinstance(node, exp.Declare)),
                      alter)
    out = []
    for n, item in enumerate(items):
        if n in levels:
            out.append("\n" * item.rows + indent_text(levels[n]))
        elif out:
            added = item.comment and not item.gap
            out.append(" " if added else " " * min(len(item.gap), 1))
        out.append(item.text)
    return "".join(out)


def applies(node: exp.Expression) -> bool:
    """Whether the statement `node` has a block layout: a query, a DML statement,
    ALTER, GRANT, REVOKE, DECLARE or a CREATE TABLE that is not a partition (its
    `FOR VALUES FROM` is no query clause), with no comment between the words of an
    expression. Such an expression keeps the rows it was written on
    (`sqlalign_verbatim`), which would be the block rows the next time, so the output
    would not be a fixed point."""
    table = (isinstance(node, exp.Create) and node.kind == "TABLE"
             and not node.find(exp.PartitionedOfProperty))
    query = node.expression if isinstance(node, exp.Create) else node
    return ((table or isinstance(query, _QUERIES) or isinstance(node, _LISTS))
            and not any("sqlalign_verbatim" in part.meta for part in node.walk()))
