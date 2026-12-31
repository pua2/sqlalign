"""Wrapping one over-long piece of text across rows.

Layout handlers render an expression to its flat text and put it in one segment.
A row whose flat text passes the width is wrapped here, after layout and before
alignment (`wrap_overlong`). The text is read as sqlglot's tokens, grouped by
brackets and `CASE ... END`, and only the whitespace between tokens is ever
changed: no token is added, dropped or respelled, so the wrapped text means what
the flat text did. A statement sqlglot reads, even in part, as raw text is never
wrapped (`formatter.py` skips it).

The rules, in the order they are tried on a piece that does not fit its row:

1. A chain of one operator at the top level breaks before each operator, the way
   an AND/OR chain does in a WHERE: `OR` before `AND` before `||`, `+` and `-`.
   Each operand then wraps by the same rules if it still does not fit.
2. A list of names at the top level, with no brackets, goes one to a row, each
   behind a leading comma two columns before the first: `DROP TABLE a, b, c`,
   `PARTITION BY a, b`.
3. Otherwise the groups: the first bracket group that does not fit breaks
   inside, and what follows it rides its last row.
   - a function call or list with commas puts one item to a row, the first right
     after the bracket and the others behind a leading comma two columns before
     it (the select list's own geometry; `commas.py` moves them for trailing
     commas);
   - an `OVER (...)` puts `PARTITION BY`, `ORDER BY` and the frame on rows of
     their own;
   - a `CASE` puts each `WHEN` and `ELSE` on a row of their own, and the `END`;
   - anything else (a parenthesised expression, `FILTER (WHERE ...)`) wraps its
     contents by these rules.

A piece breaks only when its row passes `Width.limit` for its column; the rows it
is broken into are held to the width itself (the ceiling: the width, or the room
`floor` columns past the indent when that is more), so the grace excuses a line
that cannot be helped and not one that can.

Text left as the author wrote it (`Seg.written`) also holds comments, and clause
words mid-row. Each comment stays with the word it followed, and the keys of a list
a clause word heads (`ORDER BY a DESC, b`) hang under the first key.
"""
import itertools
from dataclasses import dataclass, field, replace

from sqlglot import TokenType
from sqlglot.errors import TokenError

from sqlalign import sqlcache
from sqlalign.breaks import FRAME_WORDS
from sqlalign.casing import active_style
from sqlalign.commas import COMMA_KIND
from sqlalign.config import Width
from sqlalign.indent import item_col as _items_at
from sqlalign.indent import step
from sqlalign.ir import COMMENT_KIND, Line, Seg

_T = TokenType
_MATCH = (_T.LIKE, _T.ILIKE, _T.SIMILAR_TO, _T.RLIKE)    # `NOT` before one is part of its operator
_COMPARE = (_T.EQ, _T.NEQ, _T.LT, _T.GT, _T.LTE, _T.GTE, *_MATCH)
_ADDITIVE = (_T.DPIPE, _T.PLUS, _T.DASH, _T.ARROW, _T.DARROW, _T.HASH_ARROW, _T.DHASH_ARROW)
_LEVELS = ((_T.OR,), (_T.AND,), _COMPARE, _ADDITIVE)
_CONCAT_AND_SUMS = (_T.DPIPE, _T.PLUS, _T.DASH)     # what `operator_position` moves
_BREAKING = frozenset(t for level in _LEVELS for t in level)
_SIDE = 25                # a comparison breaks only when each side is at least this long
# What stands before a `-` or `+` that makes it a sign and not an operator.
_SIGN_AFTER = frozenset({
    _T.PLUS, _T.DASH, _T.STAR, _T.SLASH, _T.DPIPE, _T.EQ, _T.NEQ, _T.LT, _T.GT, _T.LTE,
    _T.GTE, _T.AND, _T.OR, _T.NOT, _T.COMMA, _T.THEN, _T.WHEN, _T.ELSE, _T.IN, _T.IS,
    _T.LIKE, _T.ILIKE, _T.BETWEEN, _T.ON, _T.WHERE, _T.SELECT, _T.DCOLON, _T.CASE,
    _T.MOD, _T.PARTITION_BY, _T.ORDER_BY, _T.GROUP_BY,
})
_LIST_HEADS = frozenset({_T.PARTITION_BY, _T.ORDER_BY, _T.GROUP_BY})
# What heads a list in written text, and what ends such a list.
_KEY_HEADS = _LIST_HEADS | {_T.SELECT, _T.FROM, _T.CLUSTER_BY, _T.DISTRIBUTE_BY, _T.SORT_BY,
                            _T.WINDOW, _T.WITH}
# `WITH` heads a list only where it starts a query; elsewhere (a table hint) it ends none.
_CLAUSE_WORDS = (_KEY_HEADS - {_T.WITH}) | {_T.WHERE, _T.HAVING, _T.QUALIFY, _T.LIMIT, _T.UNION,
                                            _T.INTERSECT, _T.EXCEPT}
# What a column follows, and what follows one: a clause word there is a name.
_BEFORE_NAME = _LIST_HEADS | {_T.SELECT, _T.ALIAS, _T.COMMA, _T.DOT}
_AFTER_NAME = frozenset({_T.COMMA, _T.DOT})
_MIN_WRAPPABLE = 40       # a shorter segment is a keyword, a name or a head, not an expression
_CASE_INDENT = len("CASE ")
_CLAUSE_STARTS = frozenset({_T.FOREIGN_KEY, _T.REFERENCES, _T.PRIMARY_KEY, _T.UNIQUE})


@dataclass
class _Item:
    """One token, or one bracket group read as a unit."""
    text: str                   # a token's own text; a group's text, flat
    type: object                # the token's type; a group's opener type
    gap: str = ""               # the whitespace before it in the source
    inner: list | None = None   # a group's items
    open_text: str = ""
    close_text: str = ""        # the closer with the whitespace before it
    word: str = ""              # a token's text without the comments `text` carries
    heads_list: bool = False    # a clause word whose list follows it
    written: bool = False       # read from text the author wrote

    @property
    def is_group(self) -> bool:
        return self.inner is not None


@dataclass
class _Row:
    indent: int
    segs: list[Seg] = field(default_factory=list)

    def append(self, text: str) -> None:
        self.segs[-1].text += text

    def end(self) -> int:
        """The column just past the row's text."""
        return self.indent + sum(len(s.text) for s in self.segs) + len(self.segs) - 1


def _flat(items) -> str:
    return "".join((it.gap if i else "") + it.text for i, it in enumerate(items))


def _trails(kind) -> bool:
    """Whether the style puts the separator of token type `kind` at the end of a row."""
    style = active_style()
    if kind is _T.COMMA:
        return style.comma_position == "trailing"
    if kind in (_T.AND, _T.OR):
        return style.boolean_operator_position == "trailing"
    return kind in _CONCAT_AND_SUMS and style.operator_position == "trailing"


def _attach(item: _Item, prev: _Item) -> None:
    """Give the comments in `item.gap` to a neighbour, so no row breaks between a
    comment and the word it followed. They stay with `prev`, except that after a
    separator or a `CASE` word they lead `item`, on the separator's row. A separator
    the style ends rows with is then not broken at: the break would fall between it
    and its comment."""
    comments = item.gap.rstrip()
    space = item.gap[len(comments):]
    if prev.type in (_T.L_PAREN, _T.L_BRACKET):
        prev.text += item.gap           # the items align past the comment
        item.gap = ""
    elif prev.type is _T.COMMA or prev.type in _BREAKING or prev.type in (_T.WHEN, _T.THEN,
                                                                         _T.ELSE):
        if _trails(prev.type):
            prev.type = _T.VAR
        start = comments.lstrip()
        item.text = start + space + item.text
        item.gap = comments[:-len(start)]
    else:
        prev.text += comments
        item.gap = space


def _read_names(items: list[_Item]) -> None:
    """Settle the clause words of written text by their place, once a list of items is
    whole: one standing where a column does is a name, and `WITH` heads a list only
    ahead of a CTE, not of a table hint or `ORDINALITY`."""
    for i, it in enumerate(items):
        before = items[i - 1].type if i else None
        after = items[i + 1] if i + 1 < len(items) else None
        if it.type in _KEY_HEADS | _CLAUSE_WORDS and (
                before in _BEFORE_NAME or (after and after.type in _AFTER_NAME)):
            it.type, it.heads_list = _T.VAR, False
        elif it.type is _T.WITH and (
                not after or after.is_group or after.word.upper() == "ORDINALITY"):
            it.heads_list = False


def _parse(text: str, dialect: str, written: bool = False) -> tuple[list[_Item], str, str] | None:
    """`text` as nested items, what closes it and the comments that end it, or None
    when it does not read back exactly or its brackets do not pair. A handler that
    closes a bracket the row opened glues the `)` onto the end of the text: those
    closers are the second value. Only `written` text may hold a comment."""
    try:
        tokens = sqlcache.tokens(text, dialect)
    except TokenError:
        return None
    closers = {_T.R_PAREN: _T.L_PAREN, _T.R_BRACKET: _T.L_BRACKET, _T.END: _T.CASE}
    stack: list[tuple[_Item | None, list[_Item]]] = [(None, [])]
    prev_end = -1
    closing = ""
    for tok in tokens:
        if closing:
            if tok.token_type is not _T.R_PAREN:
                return None
            closing += text[prev_end + 1:tok.end + 1]
            prev_end = tok.end
            continue
        if tok.token_type is _T.R_PAREN and len(stack) == 1:
            closing = text[prev_end + 1:tok.end + 1]
            prev_end = tok.end
            continue
        word = text[tok.start:tok.end + 1]
        item = _Item(word, tok.token_type, text[prev_end + 1:tok.start], word=word)
        prev_end = tok.end
        inner = stack[-1][1]
        prev = inner[-1] if inner else stack[-1][0]
        if written:
            item.written = True
            item.heads_list = item.type in _KEY_HEADS and not (
                (item.type is _T.FROM and prev and prev.type is _T.DISTINCT)
                or (item.type is _T.WITH and prev and prev.type is not _T.L_PAREN))
            if item.type in (_T.DISTINCT, _T.ALL) and prev and prev.heads_list:
                prev.heads_list, item.heads_list = False, True     # the keys follow this one
        if item.gap.strip():
            if not written:
                return None             # a comment between two words: the row is not wrapped
            if prev is None:            # it starts the row, and stays ahead of its first word
                lead = item.gap.lstrip()
                item.text, item.gap = lead + item.text, ""
            elif inner and prev.is_group:
                comments = item.gap.rstrip()
                prev.text += comments
                prev.close_text += comments
                item.gap = item.gap[len(comments):]
            else:
                _attach(item, prev)
        if tok.token_type in (_T.L_PAREN, _T.L_BRACKET, _T.CASE):
            stack.append((item, []))
        elif tok.token_type in closers:
            opener, inner = stack[-1]
            if opener is None or opener.type is not closers[tok.token_type]:
                return None
            stack.pop()
            if written:
                _read_names(inner)
            closer = item.gap + item.text
            group = _Item(opener.text + "".join(i.gap + i.text for i in inner) + closer,
                          opener.type, opener.gap, inner, opener.text, closer,
                          written=written)
            stack[-1][1].append(group)
        else:
            stack[-1][1].append(item)
    items = stack[0][1]
    if written:
        _read_names(items)
    note = text[prev_end + 1:].rstrip()
    if note and not written:
        return None
    if note and items and items[-1].type in (_T.COMMA, *_BREAKING) and not _trails(items[-1].type):
        items[-1].type = _T.VAR     # no row parts a separator from the comment after it
    if len(stack) != 1 or (_flat(items) + closing + note).strip() != text.strip():
        return None
    return items, closing, note


def wrap_overlong(lines: list[Line], dialect: str, width: Width, reserve: int = 0) -> list[Line]:
    """`lines` with every row whose flat text passes the width wrapped.

    One segment of a row is wrapped (its longest plain one) and what follows it
    on the row, an operator, a right-hand side or an alias, rides the last row it
    breaks into. Rows that a comment ends, or with a segment already holding a line
    break, are left as they are; comments above a row stay above the first it breaks into.
    `reserve` is the room the statement's terminator takes after its last row.
    """
    if width.width == width.OFF:
        return lines
    out: list[Line] = []
    for at, line in enumerate(lines):
        last = at == len(lines) - 1
        pending = [(line, False, reserve if last else 0)]
        while pending:
            current, strict, tail = pending.pop(0)
            out.append(current)
            made = _wrap_line(current, dialect, width, strict, tail)
            if made and strict is False and made[0][1] and made[0][0].segs[0].text == "ON":
                _detach_continuations(lines, at, line.indent)
            pending[:0] = [(row, held, tail if n == len(made) - 1 else 0)
                           for n, (row, held) in enumerate(made)]
    return out


def _detach_continuations(lines: list[Line], at: int, indent: int) -> None:
    """The AND/OR rows that follow a join row whose `ON` was dropped to a row of its
    own leave the `ON` column with it: they start where the `ON` does (a trailing
    boolean leaves its row head empty, so the condition stands under the first
    one)."""
    for line in itertools.takewhile(
            lambda x: x.indent == step(indent) and x.segs and x.segs[0].kind == "on",
            lines[at + 1:]):
        head, *rest = (_unscoped(s) for s in line.segs)
        line.segs[:] = [head if head.text else Seg(" " * len("ON")), *rest]


def _unscoped(seg: Seg) -> Seg:
    """`seg` out of its alignment scope, the same object: a row below the condition may
    hang from it (`Line.hang`), and a copy would leave that row where it was laid out."""
    seg.scope = None
    return seg


def _ceiling(line: Line, width: Width) -> int:
    """The last column a row at `line.indent` may reach: the width, or the room
    `floor` columns past its indent leave when that is more."""
    return width.reach(line.indent)


def _natural(line: Line) -> int:
    texts = [s.text for s in line.segs if s.text]
    return line.indent + sum(map(len, texts)) + max(0, len(texts) - 1)


def _wrap_line(line: Line, dialect: str, width: Width, strict: bool,
               reserve: int = 0) -> list[tuple[Line, bool]]:
    """The rows `line` continues on once its flat text is wrapped (`line` itself
    keeps the first), each with whether it is held to the width without the
    grace: a row this pass makes is, one a handler made is not."""
    segs = line.segs
    room = _ceiling(line, width) if strict else width.limit(line.indent)
    if (any(s.kind == COMMENT_KIND for s in segs)
            or _natural(line) + reserve <= room):
        return []
    dropped = _drop_on(line)
    if dropped:
        return [(row, True) for row in dropped]
    _join_comparison(segs)
    choices = [(len(s.text), i) for i, s in enumerate(segs)
               if s.kind is None and "\n" not in s.text and len(s.text) >= _MIN_WRAPPABLE]
    if not choices:
        return []
    k = max(choices)[1]
    seg = segs[k]
    parsed = _parse(seg.text, dialect, seg.written)
    if parsed is None:
        return []
    items, closing, note = parsed
    before = [s for s in segs[:k] if s.text]
    col = line.indent + sum(len(s.text) for s in before) + len(before)
    after = [s for s in segs[k + 1:] if s.text]
    tail = sum(len(s.text) for s in after) + len(after) + len(closing) + reserve
    rows = _lay(items, col, _ceiling(line, width), tail)
    if len(rows) < 2:
        return []
    # The comments that end the text are not counted: a row is not broken to make room.
    rows[-1].append(closing + note)
    seg.text = rows[0].segs[0].text
    rows[-1].segs.extend(segs[k + 1:])
    del segs[k + 1:]
    return [(Line(row.indent, row.segs, hang=(seg, row.indent - col)), False) for row in rows[1:]]


def _join_comparison(segs: list[Seg]) -> None:
    """`left <op> right` as one plain segment, so the whole comparison is read as
    one expression. The operator leaves its alignment column: the row is too long
    to line up with the rest."""
    for j in range(1, len(segs) - 1):
        left, op, right = segs[j - 1:j + 2]
        if (op.kind == "op" and left.kind is None and right.kind is None
                and "\n" not in left.text + right.text):
            # `left` itself becomes the comparison: a row hangs from the segment that starts
            # it (`Line.hang`), and a new segment would leave it hung from one that is no
            # longer on the row.
            left.text = f"{left.text} {op.text} {right.text}"
            left.scope = None
            segs[j - 1:j + 2] = [left]
            return


def _drop_on(line: Line) -> list[Line]:
    """A join row too long for its `ON`: the condition moves to a row of its own,
    a step in, and the row is wrapped again as it stands."""
    segs = line.segs
    for j, seg in enumerate(segs):
        if seg.kind == "on" and seg.scope and seg.text.upper() == "ON" and j:
            kept = segs[:j]
            # The row leaves the scope: its condition is too long to line up.
            rest = [Seg(seg.text), *(_unscoped(s) for s in segs[j + 1:])]
            segs[:] = kept
            return [Line(step(line.indent), rest)]
    return []


def _ends_in_own_separator(items: list[_Item]) -> bool:
    """Whether the row ends in the separator the style puts at the end of a row: a `,`
    under `comma_position = "trailing"`, an `AND` / `OR` under `boolean_operator_position =
    "trailing"`. Under the leading positions a separator that ends a row is the author's."""
    last = items[-1]
    style = active_style()
    if last.type is _T.COMMA:
        return style.comma_position == "trailing"
    if last.type in (_T.AND, _T.OR):
        return style.boolean_operator_position == "trailing" and not _closes_between(items)
    if last.type in _CONCAT_AND_SUMS:
        return style.operator_position == "trailing"
    return False


def _closes_between(items: list[_Item]) -> bool:
    """Whether the last item is the `AND` of a `BETWEEN` the row ends in the middle of:
    that `AND` is part of the operator, not a separator."""
    pending = False
    for it in items[:-1]:
        if it.type is _T.BETWEEN:
            pending = True
        elif it.type is _T.AND:
            pending = False
    return pending


def _lay(items: list[_Item], col: int, limit: int, tail: int) -> list[_Row]:
    """`items` as rows, the first starting at `col`, none past `limit` where it can
    be helped. `tail` is what follows the last row on its line."""
    if len(items) > 1 and _ends_in_own_separator(items):
        # A row a trailing `,` / `AND` / `OR` ends (the layout's own, or the author's): the
        # separator rides the last row and is not an element or operand with nothing after it.
        last = items[-1]
        rows = _lay(items[:-1], col, limit, tail + len(last.gap) + len(last.text))
        rows[-1].append(last.gap + last.text)
        return rows
    flat = _flat(items)
    if not items or col + len(flat) + tail <= limit:
        return [_Row(col, [Seg(flat)])]
    clauses = _constraint_clauses(items)
    if clauses is not None:
        return _lay_constraint(clauses, col, limit, tail)
    parts = _chain(items)
    if parts is not None:
        return _lay_chain(parts, col, limit, tail)
    listed = _list(items)
    if listed is not None:
        return _lay_list(listed, col, limit, tail)
    return _lay_groups(items, col, limit, tail)


def _chain(items: list[_Item]) -> list[tuple[str, list[_Item]]] | None:
    """`[(operator, operand)]` for the lowest-precedence operator that appears at
    the top level of `items` (the first operator is empty), or None. An operator
    inside one key of a list a clause word heads is not one of them."""
    keys = _in_keys(items)
    for level in _LEVELS:
        cuts = []                 # (index of the operator's first word, its word count)
        between = False
        for i, it in enumerate(items):
            if it.is_group or i in keys:
                continue
            if it.type is _T.AND and between:        # the AND of a BETWEEN's bounds
                between = False
                continue
            between = between or it.type is _T.BETWEEN
            if (n := _operator(items, i, level)) and i and _binary(items[i - 1], it) and (
                    level is not _COMPARE
                    or min(len(_flat(items[:i])), len(_flat(items[i + n:]))) >= _SIDE):
                cuts.append((i, n))
        if cuts:
            parts = [("", items[:cuts[0][0]])]
            for k, (i, n) in enumerate(cuts):
                end = cuts[k + 1][0] if k + 1 < len(cuts) else len(items)
                operand = _regap(items[i + n:end])
                if items[i + n - 1].type is _T.BETWEEN:      # `x AND y` stays one piece
                    operand = [_Item(_flat(operand), _T.VAR)]
                parts.append((" ".join(x.text for x in items[i:i + n]), operand))
            return parts
    return None


def _is_clause_word(items: list[_Item], i: int) -> bool:
    """Whether `items[i]` starts a clause: the `FROM` of `IS DISTINCT FROM` does not."""
    it = items[i]
    return it.type in _CLAUSE_WORDS and not (
        it.type is _T.FROM and i > 0 and items[i - 1].type is _T.DISTINCT)


def _in_keys(items: list[_Item]) -> set[int]:
    """The positions inside the lists of two or more keys that a clause word heads."""
    inside: set[int] = set()
    # Written text with no clause word ahead of its first comma carries a list on.
    head, several = (-1 if items and items[0].written else None), False
    for i, it in enumerate([*items, None]):
        if it is None or _is_clause_word(items, i):
            if head is not None and several:
                inside.update(range(head + 1, i))
            head, several = (i if it is not None and it.heads_list else None), False
        elif it.type is _T.COMMA:
            several = True
    return inside


def _operator(items: list[_Item], i: int, level) -> int:
    """How many tokens the operator of `level` that starts at `items[i]` has, or 0.

    `NOT LIKE`, `IS NOT DISTINCT FROM` and `AT TIME ZONE` are one operator each:
    a row never breaks inside one."""
    it = items[i]
    ahead = [x.type if not x.is_group else None for x in items[i + 1:i + 4]]
    if level is _COMPARE:
        if it.type in _MATCH or it.type is _T.BETWEEN:
            return 0 if i and items[i - 1].type is _T.NOT and not items[i - 1].is_group else 1
        if it.type is _T.NOT and ahead and (ahead[0] in _MATCH or ahead[0] is _T.BETWEEN):
            return 2
        if it.type is _T.IS:
            skip = 1 if ahead[:1] == [_T.NOT] else 0
            if ahead[skip:skip + 2] == [_T.DISTINCT, _T.FROM]:
                return skip + 3
        return 1 if it.type in _COMPARE else 0
    if level is _ADDITIVE:
        if (it.word.upper() == "AT" and ahead[:1] == [_T.TIME]
                and len(items) > i + 2 and items[i + 2].word.upper() == "ZONE"):
            return 3
        return 1 if it.type in _ADDITIVE else 0
    return 1 if it.type in level else 0


def _binary(prev: _Item, op: _Item) -> bool:
    if op.type not in (_T.PLUS, _T.DASH):
        return True
    return prev.is_group or prev.type not in _SIGN_AFTER


def _regap(items: list[_Item]) -> list[_Item]:
    """`items` with the first one's leading gap dropped, so it starts a row."""
    if not items or not items[0].gap:
        return items
    return [replace(items[0], gap=""), *items[1:]]


def _lay_chain(parts, col: int, limit: int, tail: int) -> list[_Row]:
    style = active_style()
    boolean = style.boolean_operator_position == "trailing"
    other = style.operator_position == "trailing"

    def trails(op: str) -> bool:
        return boolean if op in ("AND", "OR") else other and op in ("||", "+", "-")

    rows: list[_Row] = []
    for n, (op, operand) in enumerate(parts):
        last = n == len(parts) - 1
        # A trailing operator rides the end of the operand's last row: room for it.
        after = 0 if last or not trails(parts[n + 1][0]) else 1 + len(parts[n + 1][0])
        if not op:
            rows += _lay(operand, col, limit, tail if last else after)
            continue
        if trails(op) and op not in ("AND", "OR"):
            # The operands share a column, the chain's own.
            rows[-1].append(" " + op)
            rows += _lay(operand, col, limit, tail if last else after)
            continue
        sub = _lay(operand, col + len(op) + 1, limit, tail if last else after)
        sub[0].indent = col
        if trails(op):
            rows[-1].append(" " + op)
            sub[0].segs.insert(0, Seg(" " * len(op)))
        else:
            sub[0].segs.insert(0, Seg(op))
        rows += sub
    return rows


def _constraint_clauses(items: list[_Item]) -> list[list[_Item]] | None:
    """`ADD CONSTRAINT name FOREIGN KEY (...) REFERENCES t` cut before each of its
    clauses, or None for anything else."""
    if items[0].word.upper() not in ("ADD", "CONSTRAINT"):
        return None
    cuts = [i for i, it in enumerate(items) if i and not it.is_group and it.type in _CLAUSE_STARTS]
    if not cuts:
        return None
    bounds = [0, *cuts, len(items)]
    return [_regap(items[a:b]) for a, b in itertools.pairwise(bounds)]


def _lay_constraint(clauses, col: int, limit: int, tail: int) -> list[_Row]:
    rows: list[_Row] = []
    for n, clause in enumerate(clauses):
        at = col if n == 0 else _items_at(col)     # a constraint's clauses sit as list items do
        rows += _lay(clause, at, limit, tail if n == len(clauses) - 1 else 0)
    return rows


def _list(items: list[_Item]):
    """`(head, [element])` for a list at the top level of `items`, or None.

    The head is what comes before the first element: a `PARTITION BY`, or the words
    before the last word ahead of the first comma (`DROP TABLE IF EXISTS`). In
    written text it ends at a clause word (`... ORDER BY a + b DESC, c`), and is
    empty without one: the row carries on a list begun above it.
    """
    commas = [i for i, it in enumerate(items) if not it.is_group and it.type is _T.COMMA]
    if not commas:
        return None
    heads = [i for i, it in enumerate(items[:max(commas[0] - 1, 0)]) if it.heads_list]
    if heads:
        start = heads[-1] + 1
    elif items[0].written:
        if not commas[0]:
            return None                     # it starts with the comma: nothing to hang from
        start = 0
    elif items[0].type in _LIST_HEADS:
        start = 1
    else:
        start = commas[0] - 1
        while start > 0 and not items[start].gap:
            start -= 1
        if start <= 0:
            return None
    if items[0].written:
        # The list ends at the next clause word: the last element lays out what follows.
        end = next((i for i in range(commas[0], len(items)) if _is_clause_word(items, i)),
                   len(items))
        commas = [i for i in commas if i < end]
    bounds = [start, *commas, len(items)]
    elements = [_regap(items[a + (1 if n else 0):b])
                for n, (a, b) in enumerate(itertools.pairwise(bounds))]
    return items[:start], elements


def _lay_list(listed, col: int, limit: int, tail: int) -> list[_Row]:
    """`head` and the list's elements, the first beside the head's last row and the
    others behind a leading comma two columns before it. The head stays whole while
    every row fits; one that leaves a row past `limit` (`WHERE x IN (...) ORDER BY`)
    is wrapped first, so the elements hang from where it ends, when that leaves less
    past it. That is also what the next run does with a row that is too long."""
    head, elements = listed
    whole, over = _hang([_Row(col, [Seg(_flat(head))])], elements, limit, tail)
    if not over:
        return whole
    comma = _trailing_comma()
    longest = max(len(_flat(element)) + (tail if n == len(elements) - 1 else comma)
                  for n, element in enumerate(elements))
    head_rows = _lay(head, col, limit, 1 + longest)
    if len(head_rows) == 1:
        return whole            # the head fits as it is: the same layout, not laid twice
    wrapped, wrapped_over = _hang(head_rows, elements, limit, tail)
    return wrapped if wrapped_over < over else whole


def _trailing_comma() -> int:
    """The columns a separator comma takes at the end of a row, which `commas.py` adds
    after the rows are wrapped."""
    return int(active_style().comma_position == "trailing")


def _hang(rows: list[_Row], elements, limit: int, tail: int) -> tuple[list[_Row], int]:
    """`elements` hung from the end of `rows`' last row, and how far past `limit` the
    longest row goes once what follows it is added (the comma that ends an element, the
    `tail` after the last one)."""
    comma = _trailing_comma()
    space = " " if rows[-1].segs[-1].text else ""       # no head: the first element starts here
    item_col = rows[-1].end() + len(space)
    ends = {}                       # a row that ends an element -> what follows it
    for n, element in enumerate(elements):
        after = tail if n == len(elements) - 1 else comma
        sub = _lay(element, item_col, limit, after)
        if n:
            sub[0].indent = max(item_col - 2, 0)
            sub[0].segs.insert(0, Seg(",", kind=COMMA_KIND))
            rows += sub
        else:
            rows[-1].append(space + sub[0].segs[0].text)
            rows += sub[1:]
        ends[id(rows[-1])] = after
    over = max(row.end() + ends.get(id(row), 0) - limit for row in rows)
    return rows, max(0, over)


def _lay_groups(items: list[_Item], col: int, limit: int, tail: int) -> list[_Row]:
    """Tokens ride the row; the first group that does not fit its row breaks."""
    rows = [_Row(col, [Seg("")])]
    for n, it in enumerate(items):
        gap = it.gap if n else ""
        row = rows[-1]
        if not it.is_group:
            row.append(gap + it.text)
            continue
        rest = items[n + 1:]
        after = _until_group(rest)
        after += tail if not any(x.is_group and _breakable(x) for x in rest) else 0
        if row.end() + len(gap) + len(it.text) + after <= limit:
            row.append(gap + it.text)
            continue
        row.append(gap)
        sub = _lay_group(it, items[n - 1] if n else None, row.end(), limit, after, row.indent)
        row.append(sub[0].segs[0].text)
        rows += sub[1:]
    return rows


def _until_group(items: list[_Item]) -> int:
    """The width of what follows on the row before the first group that can break:
    tokens and groups that cannot, and that group's opener."""
    size = 0
    for it in items:
        if it.is_group and _breakable(it):
            return size + len(it.gap) + len(it.open_text)
        size += len(it.gap) + len(it.text)
    return size


def _breakable(group: _Item) -> bool:
    """Whether wrapping `group` puts anything on another row."""
    if group.type is _T.CASE:
        return True
    inner = group.inner
    return any((not it.is_group and (it.type is _T.COMMA or it.type in _BREAKING))
               or (it.is_group and _breakable(it)) for it in inner)


def _lay_group(group: _Item, before: _Item | None, col: int, limit: int, tail: int,
               base: int) -> list[_Row]:
    """A bracket group that does not fit: its opener sits at `col`, on a row
    that starts at `base`."""
    inner = group.inner
    if not inner:
        return [_Row(col, [Seg(group.text)])]              # `()` has nothing to break
    if group.type is _T.CASE:
        return _lay_case(group, col, limit)
    query = inner[0].type in (_T.SELECT, _T.WITH)
    if query and not any(it.heads_list for it in inner):
        return [_Row(col, [Seg(group.text)])]              # a subquery keeps its own layout
    close = group.close_text
    stacked = before is not None and before.type is _T.OVER
    if stacked:
        pieces = _clauses(inner)
    elif query:
        pieces = [inner]                # written text: no layout of its own to keep
    else:
        commas = [i for i, it in enumerate(inner) if not it.is_group and it.type is _T.COMMA]
        bounds = [-1, *commas, len(inner)]
        pieces = [_regap(inner[a + 1:b]) for a, b in itertools.pairwise(bounds)]
    inner_col = col + len(group.open_text)
    longest = max(len(_flat(piece)) for piece in pieces)
    hung = (inner_col + longest + len(close) > limit
            and _items_at(base) + longest < inner_col + longest
            # A comment after the bracket stays on the row of the item after it.
            and group.open_text.endswith(("(", "[")))
    if hung:
        # Aligned under the bracket there is no room left: the items start on the
        # next row, a step in (and two past the comma) from the row the bracket is on.
        return _lay_hung(group, pieces, stacked, limit, base)
    rows: list[_Row] = []
    for n, piece in enumerate(pieces):
        last = n == len(pieces) - 1
        sub = _lay(piece, inner_col, limit, len(close) + tail if last else 0)
        if n:
            if stacked:
                sub[0].indent = inner_col
            else:
                sub[0].indent = inner_col - 2
                sub[0].segs.insert(0, Seg(",", kind=COMMA_KIND))
        rows += sub
    rows[0].segs[0].text = group.open_text + rows[0].segs[0].text
    rows[0].indent = col
    rows[-1].append(close)
    return rows


def _lay_hung(group: _Item, pieces, stacked: bool, limit: int, base: int) -> list[_Row]:
    """The bracket, the items four columns in from `base` one to a row, and the
    closing bracket on a row of its own at `base`."""
    item_col = _items_at(base)
    rows = [_Row(0, [Seg(group.open_text)])]
    for n, piece in enumerate(pieces):
        sub = _lay(piece, item_col, limit, 0)
        if n and not stacked:
            sub[0].indent = item_col - 2
            sub[0].segs.insert(0, Seg(",", kind=COMMA_KIND))
        rows += sub
    rows.append(_Row(base, [Seg(group.close_text.strip())]))
    return rows


def _clauses(inner: list[_Item]) -> list[list[_Item]]:
    """A window's contents cut before `PARTITION BY`, `ORDER BY` and the frame."""
    cuts = [i for i, it in enumerate(inner)
            if i and not it.is_group and (it.type in (_T.PARTITION_BY, _T.ORDER_BY)
                                          or it.word.upper() in FRAME_WORDS)]
    bounds = [0, *cuts, len(inner)]
    return [_regap(inner[a:b]) for a, b in itertools.pairwise(bounds)]


def _lay_case(group: _Item, col: int, limit: int) -> list[_Row]:
    """`CASE` with each `WHEN` and `ELSE` on a row, and `END` on its own."""
    inner = group.inner
    cuts = [i for i, it in enumerate(inner)
            if not it.is_group and it.type in (_T.WHEN, _T.ELSE)]
    bounds = [0, *cuts, len(inner)]
    clauses = [_regap(inner[a:b]) for a, b in itertools.pairwise(bounds) if b > a]
    when_col = col + _CASE_INDENT
    rows: list[_Row] = [_Row(col, [Seg(group.open_text)])]
    operand = clauses[0][0].type not in (_T.WHEN, _T.ELSE) if clauses else False
    if operand:
        rows[0].append(" " + _flat(clauses.pop(0)))
    for n, clause in enumerate(clauses):
        sub = _lay_clause(clause, when_col, limit)
        if n == 0 and not operand:
            rows[0].append(" " + sub[0].segs[0].text)
            sub = sub[1:]
        rows += sub
    rows.append(_Row(col, [Seg(group.close_text.strip())]))
    return rows


def _lay_clause(clause: list[_Item], when_col: int, limit: int) -> list[_Row]:
    """One `WHEN ... THEN ...` or `ELSE ...`: a row if it fits, else the
    condition and the `THEN` on rows of their own."""
    flat = _flat(clause)
    if when_col + len(flat) <= limit:
        return [_Row(when_col, [Seg(flat)])]
    word = clause[0]
    cut = next((i for i, it in enumerate(clause)
                if not it.is_group and it.type is _T.THEN), None)
    pieces = [(word.text, clause[1:cut] if cut else clause[1:])]
    if cut is not None:
        pieces.append((clause[cut].text, clause[cut + 1:]))
    rows: list[_Row] = []
    for keyword, body in pieces:
        body_col = when_col + len(keyword) + 1
        sub = _lay(_regap(body), body_col, limit, 0)
        sub[0].indent = when_col
        sub[0].segs[0].text = keyword + " " + sub[0].segs[0].text
        rows += sub
    return rows


def split_parameters(text: str, dialect: str) -> tuple[str, list[str]] | None:
    """A procedure header cut into what comes before its parameters and each
    parameter (`CREATE PROCEDURE dbo.p`, `@a INT = 1`, ...), or None when it has
    none written without brackets."""
    parsed = _parse(text, dialect)
    if parsed is None or parsed[1]:
        return None
    items = parsed[0]
    first = next((i for i, it in enumerate(items)
                  if not it.is_group and it.type is _T.PARAMETER), None)
    if first is None or not first:
        return None
    rest = items[first:]
    commas = [i for i, it in enumerate(rest) if not it.is_group and it.type is _T.COMMA]
    bounds = [-1, *commas, len(rest)]
    params = [_flat(_regap(rest[a + 1:b])) for a, b in itertools.pairwise(bounds)]
    return _flat(items[:first]), params


def split_by_list(text: str, dialect: str) -> tuple[str, list[str]] | None:
    """`PARTITION BY a, b` / `ORDER BY x, y` as its keyword and its terms, cut at
    the commas outside brackets, or None for any other text."""
    parsed = _parse(text, dialect)
    if parsed is None or parsed[1] or parsed[0][0].type not in _LIST_HEADS:
        return None
    items = parsed[0]
    rest = items[1:]
    commas = [i for i, it in enumerate(rest) if not it.is_group and it.type is _T.COMMA]
    bounds = [-1, *commas, len(rest)]
    return items[0].text, [_flat(_regap(rest[a + 1:b])) for a, b in itertools.pairwise(bounds)]
