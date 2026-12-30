"""Row breaks the settings ask for beyond what the width does: `keep_line_breaks` and the
`*_layout = "expanded"` switches.

Both work on a laid-out statement and only ever replace the space between two tokens with a
line break (and, under `leading_comma_space = false`, the space after a comma that now
leads its row): no token is added, dropped, respelt or reordered. A new row hangs from a
word already on the page, and the separator goes where its setting puts it
(`comma_position`, `boolean_operator_position`, `operator_position`). The rows the layout
already broke are left as they are, so a second run finds nothing left to do.

A gap that holds a comment is never touched.
"""
from __future__ import annotations

import bisect
from typing import NamedTuple

from sqlglot.errors import TokenError
from sqlglot.tokens import TokenType

from sqlalign import sqlcache

_T = TokenType
_OPENERS = {_T.L_PAREN: _T.R_PAREN, _T.L_BRACKET: _T.R_BRACKET, _T.CASE: _T.END}
_CLOSERS = {v: k for k, v in _OPENERS.items()}
_BOOLEAN = (_T.AND, _T.OR)
_ARITHMETIC = (_T.DPIPE, _T.PLUS, _T.DASH, _T.STAR, _T.SLASH, _T.MOD)
_ENDS_OPERAND = (_T.R_PAREN, _T.R_BRACKET, _T.END, _T.NUMBER, _T.STRING, _T.IDENTIFIER, _T.VAR)
# What follows a `*` that is every column, on the row the layout gives it. (A clause word after
# it starts a row of its own, which `_Text.broken` sees.)
_AFTER_A_LIST = (_T.R_PAREN, _T.COMMA)
# The words that open a window's frame.
FRAME_WORDS = frozenset({"ROWS", "RANGE", "GROUPS"})
# The words an operand of a chain starts after.
_CHAIN_HEADS = frozenset({
    ",", "WHERE", "ON", "HAVING", "QUALIFY", "WHEN", "THEN", "ELSE", "IF", "ELSIF", "ELSEIF",
    "WHILE", "UNTIL", "SELECT", "DISTINCT", "SET", "RETURN", "CHECK", "BY", "ORDER BY",
    "GROUP BY", "PARTITION BY",
})
# The words a comma list's first item follows.
_LIST_HEADS = frozenset({
    "SELECT", "DISTINCT", "BY", "ORDER BY", "GROUP BY", "PARTITION BY", "SET", "VALUES",
    "TABLE", "VIEW", "ON", "FROM", "TO", "GRANT", "REVOKE", "RETURNING", "INTO", "WHERE",
    "DECLARE", "WITH", "RECURSIVE", "EXISTS", "IN", "WINDOW",
})


class _Text:
    """A statement's tokens, their rows and columns, and which bracket closes which."""

    def __init__(self, text: str, dialect: str, tab: int):
        self.text, self.tab = text, tab
        self.tokens = sqlcache.guard_tokens(text, dialect)
        self.kinds = [t.token_type for t in self.tokens]
        self.words = [text[t.start:t.end + 1].upper() for t in self.tokens]
        self.starts = [0] + [i + 1 for i, ch in enumerate(text) if ch == "\n"]
        self.rows = [bisect.bisect_right(self.starts, t.start) - 1 for t in self.tokens]
        self.partner: dict[int, int] = {}
        open_at: list[int] = []
        for i, kind in enumerate(self.kinds):
            if kind in _OPENERS:
                open_at.append(i)
            elif kind in _CLOSERS and open_at and self.kinds[open_at[-1]] is _CLOSERS[kind]:
                j = open_at.pop()
                self.partner[i], self.partner[j] = j, i

    def column(self, i: int) -> int:
        start = self.starts[self.rows[i]]
        return len(self.text[start:self.tokens[i].start].expandtabs(self.tab))

    def gap(self, i: int) -> str:
        """What stands before token `i`."""
        return self.text[self.tokens[i - 1].end + 1 if i else 0:self.tokens[i].start]

    def first(self, i: int) -> bool:
        """Whether token `i` is the first on its row."""
        return i == 0 or self.rows[i - 1] != self.rows[i]

    def broken(self, i: int) -> bool:
        """Whether the layout already starts a row at the separator `i` or right after it.
        A break on its other side would leave it alone on a row."""
        return self.first(i) or (i + 1 < len(self.tokens) and self.first(i + 1))

    def one_row(self, a: int, b: int) -> bool:
        return "\n" not in self.text[self.tokens[a].start:self.tokens[b].end + 1]

    def inside(self, open_at: int):
        """The tokens directly inside the bracket or `CASE` at `open_at`."""
        i, end = open_at + 1, self.partner[open_at]
        while i < end:
            yield i
            i = self.partner[i] + 1 if self.kinds[i] in _OPENERS and i in self.partner else i + 1

    def head(self, i: int, heads: frozenset[str]) -> int:
        """The first token of the item, operand or list that token `i` (an operator or
        a comma) follows: after the bracket or the word of `heads` it stands in, or the
        first of the nearest row."""
        j = i - 1
        while j >= 0:
            if self.kinds[j] in _CLOSERS and j in self.partner:
                j = self.partner[j]
            elif self.kinds[j] in _OPENERS or self.words[j] in heads:
                return j + 1
            if self.first(j):
                leads = self.kinds[j] in _BOOLEAN or self.kinds[j] is _T.COMMA or (
                    self.kinds[j] in _ARITHMETIC and j > 0 and _binary(self, j))
                return j + 1 if leads else j
            j -= 1
        return 0


class _Break(NamedTuple):
    token: int                  # the token that starts the new row
    column: int
    gap_after: str | None = None    # the space after it, when that changes too


class _Settings(NamedTuple):
    comma: str
    comma_space: bool
    boolean: str
    operator: str


def _between_ands(t: _Text) -> dict[int, int]:
    """`{the AND of a BETWEEN: the BETWEEN}`."""
    found = {}
    for b, kind in enumerate(t.kinds):
        if kind is not _T.BETWEEN:
            continue
        i = b + 1
        while i < len(t.kinds) and t.kinds[i] not in (_T.R_PAREN, _T.R_BRACKET):
            if t.kinds[i] is _T.AND:
                found[i] = b
                break
            i = t.partner.get(i, i) + 1 if t.kinds[i] in _OPENERS else i + 1
    return found


def _is_frame(t: _Text, between: int) -> bool:
    return between > 0 and t.words[between - 1] in FRAME_WORDS


def _operator(t: _Text, i: int, position: str) -> list[_Break]:
    """The break that puts each operand of a chain on its own row at operator `i`, none
    when the chain is already broken there."""
    head = t.head(i, _CHAIN_HEADS)
    if head >= i or i + 1 >= len(t.tokens) or t.broken(i):
        return []
    col = t.column(head)
    if position == "trailing":
        return [_Break(i + 1, col)]
    # Inside brackets the layout hangs an operator under the first operand; after a
    # clause word it ends one space before it.
    bracketed = head and t.kinds[head - 1] in (_T.L_PAREN, _T.L_BRACKET)
    left = col if bracketed else col - 1 - len(t.words[i])
    return [_Break(i, left if left >= 0 else col)]


def _comma(t: _Text, i: int, first: int, settings: _Settings) -> list[_Break]:
    """The break at comma `i` of a list whose first item stands at token `first`."""
    col = t.column(first)
    if i + 1 >= len(t.tokens) or t.broken(i):
        return []
    if settings.comma == "trailing":
        return [_Break(i + 1, col)]
    return [_Break(i, max(col - (2 if settings.comma_space else 1), 0),
                   " " if settings.comma_space else "")]


def _stacked(t: _Text, open_at: int, commas: list[int], base: int,
             settings: _Settings) -> list[_Break]:
    """A bracketed list with one item to a row, four columns in from `base`, the closing
    bracket at `base`."""
    col = base + 4
    breaks = [_Break(open_at + 1, col)]
    for c in commas:
        if settings.comma == "trailing":
            breaks.append(_Break(c + 1, col))
        else:
            breaks.append(_Break(c, col - (2 if settings.comma_space else 1),
                                 " " if settings.comma_space else ""))
    breaks.append(_Break(t.partner[open_at], base))
    return breaks


def _expand_case(t: _Text, i: int, settings) -> list[_Break]:
    if t.kinds[i] is not _T.CASE or i not in t.partner or not t.one_row(i, t.partner[i]):
        return []
    whens = [j for j in t.inside(i) if t.kinds[j] is _T.WHEN]
    if not whens:
        return []
    col = t.column(whens[0])
    rows = whens[1:] + [j for j in t.inside(i) if t.kinds[j] is _T.ELSE]
    return [*(_Break(j, col) for j in sorted(rows)), _Break(t.partner[i], t.column(i))]


def _expand_in_list(t: _Text, i: int, settings) -> list[_Break]:
    if t.kinds[i] is not _T.IN or i + 1 >= len(t.tokens) or t.kinds[i + 1] is not _T.L_PAREN:
        return []
    o = i + 1
    if o not in t.partner or not t.one_row(i, t.partner[o]) or t.words[o + 1] in (
            "SELECT", "WITH", "VALUES"):
        return []
    commas = [j for j in t.inside(o) if t.kinds[j] is _T.COMMA]
    if not commas:
        return []
    start = i - 1 if i and t.kinds[i - 1] is _T.NOT else i
    head = t.head(start, _CHAIN_HEADS)
    return _stacked(t, o, commas, t.column(head), settings)


def _expand_column_list(t: _Text, i: int, settings) -> list[_Break]:
    """A bracketed list of two or more bare column names that follows the object it lists
    the columns of: `INSERT INTO t (a, b)`, `CREATE VIEW v (a, b)`, `WITH c (a, b) AS`,
    `REFERENCES t (a, b)`, `PRIMARY KEY (a, b)`."""
    if t.kinds[i] is not _T.L_PAREN or not i or i not in t.partner:
        return []
    end = t.partner[i]
    if not t.one_row(i, end):
        return []
    items: list[list[int]] = [[]]
    commas = []
    for j in range(i + 1, end):
        if t.kinds[j] is _T.COMMA:
            commas.append(j)
            items.append([])
        else:
            items[-1].append(j)
    if not commas or not all(_is_name(t, item) for item in items):
        return []
    j = i - 1
    if t.words[j] not in ("INSERT", "KEY", "PRIMARY KEY", "FOREIGN KEY", "UNIQUE"):
        while j > 1 and t.kinds[j - 1] is _T.DOT:
            j -= 2
        before = t.words[j - 1] if j else ""
        cte = (end + 2 < len(t.tokens) and t.words[end + 1] == "AS"
               and t.kinds[end + 2] is _T.L_PAREN and before in ("WITH", "RECURSIVE", ","))
        if not (cte or before in ("INTO", "VIEW", "TABLE", "REFERENCES", "EXISTS")):
            return []
    row = t.starts[t.rows[i]]
    line = t.text[row:].split("\n", 1)[0]
    base = len(line[:len(line) - len(line.lstrip())].expandtabs(t.tab))
    return _stacked(t, i, commas, base, settings)


def _is_name(t: _Text, item: list[int]) -> bool:
    """Whether the tokens of `item` are one name, qualified or not."""
    if not item or len(item) % 2 == 0:
        return False
    for n, j in enumerate(item):
        if n % 2:
            if t.kinds[j] is not _T.DOT:
                return False
        elif not (t.kinds[j] is _T.IDENTIFIER or t.words[j].isidentifier()):
            return False
    return True


def _expand_between(t: _Text, i: int, settings, ands: dict[int, int]) -> list[_Break]:
    if i not in ands or _is_frame(t, ands[i]) or t.broken(i):
        return []
    return [_Break(i, t.column(ands[i]) + len("BETWEEN") - len("AND"))]


def _expand_boolean(t: _Text, i: int, settings, ands: dict[int, int]) -> list[_Break]:
    if t.kinds[i] not in _BOOLEAN or i in ands or (
            i + 1 < len(t.words) and t.words[i + 1] in ("CHAIN", "NO")):
        return []
    return _operator(t, i, settings.boolean)


def _kept(t: _Text, k: int, settings: _Settings, ands: dict[int, int]) -> list[_Break]:
    """The break for the one the author wrote between tokens `k - 1` and `k`, when they
    stand between two items of a list or a clause; none elsewhere."""
    before, after = k - 1, k
    for i in (before, after):
        if t.kinds[i] is _T.COMMA:
            first = t.head(i, _LIST_HEADS)
            return _comma(t, i, first, settings) if first < i else []
    if after in ands:
        return _expand_between(t, after, settings, ands)
    for i in (before, after):
        if t.kinds[i] in _BOOLEAN and i not in ands:
            return _operator(t, i, settings.boolean)
        if t.kinds[i] in _ARITHMETIC and i and _binary(t, i):
            return _operator(t, i, settings.operator)
    if t.first(after):
        return []
    if t.kinds[after] in (_T.WHEN, _T.ELSE, _T.THEN, _T.END):
        return _kept_in_case(t, after)
    if t.words[after] in ("ORDER BY", "PARTITION BY", "ORDER", "PARTITION", *FRAME_WORDS):
        opened = _enclosing(t, after)
        if opened is not None and opened and t.words[opened - 1] == "OVER" \
                and opened + 1 < after:
            return [_Break(after, t.column(opened + 1))]
    return []


def _enclosing(t: _Text, i: int) -> int | None:
    j = i - 1
    while j >= 0:
        if t.kinds[j] in _CLOSERS and j in t.partner:
            j = t.partner[j] - 1
            continue
        if t.kinds[j] in _OPENERS:
            return j
        j -= 1
    return None


def _kept_in_case(t: _Text, i: int) -> list[_Break]:
    case = t.partner.get(i) if t.kinds[i] is _T.END else _enclosing(t, i)
    if case is None or t.kinds[case] is not _T.CASE or case not in t.partner:
        return []
    if t.kinds[i] is _T.END:
        return [_Break(i, t.column(case))]
    whens = [j for j in t.inside(case) if t.kinds[j] is _T.WHEN]
    if not whens or i <= whens[0]:
        return []
    if t.kinds[i] is _T.THEN:
        when = max(j for j in whens if j < i)
        return [_Break(i, t.column(when) + 2)]
    return [_Break(i, t.column(whens[0]))]


def _binary(t: _Text, i: int) -> bool:
    """Whether the operator at token `i` has an operand on both sides: a `*` that stands
    for every column ends a list, or follows a clause word."""
    if i + 1 >= len(t.kinds) or t.kinds[i + 1] in _AFTER_A_LIST:
        return False
    if t.kinds[i - 1] in _ENDS_OPERAND:
        return True
    word = t.words[i - 1]
    return word.isidentifier() and word not in _CHAIN_HEADS | {"AND", "OR", "NOT", "CASE"}


def _indent(t: _Text, row: int, column: int) -> str:
    """The whitespace that puts a row broken off `row` at `column`."""
    line = t.text[t.starts[row]:].split("\n", 1)[0]
    lead = line[:len(line) - len(line.lstrip())]
    width = len(lead.expandtabs(t.tab))
    return lead + " " * (column - width) if column >= width else " " * column


def _apply(t: _Text, found: dict[int, list[_Break]]) -> str:
    """The text with each row's breaks made, the last row first so that the offsets of
    the rows above still hold. A word the row had padded into a column stays in it, and
    the rows of a bracket the row leaves open move with its opener."""
    text = t.text
    for row in sorted(found, reverse=True):
        start = t.starts[row]
        end = t.starts[row + 1] - 1 if row + 1 < len(t.starts) else len(t.text)
        breaks = {b.token: b for b in found[row]}
        members = [i for i in range(len(t.tokens)) if t.rows[i] == row]
        out, at, column, moved = "", start, 0, {}
        after_gap = None
        broken = False
        for i in members:
            token = t.tokens[i]
            between = t.text[at:token.start]
            if after_gap is not None and not between.strip():
                between = after_gap
            after_gap = None
            if i in breaks:
                b = breaks[i]
                between = "\n" + _indent(t, row, b.column)
                after_gap = b.gap_after
                column, broken = b.column, True
            else:
                if broken and len(between) > 1 and not between.strip():
                    want = t.column(i) - column
                    if want > len(between):
                        between, broken = " " * want, False
                column += len(between.expandtabs(t.tab))
            out += between
            # A bracket or CASE left open hangs its rows from where it stands, unless it
            # ends its row: those below it are then indented as a block.
            if (i in t.partner and t.partner[i] > i and t.rows[t.partner[i]] > row
                    and t.rows[i + 1] == row):
                moved[i] = column - t.column(i)
            word = t.text[token.start:token.end + 1]
            out += word
            column += len(word)
            at = token.end + 1
        out += t.text[at:end] if at < end else ""
        rest = text[end:]
        for opener, delta in moved.items():
            rows = rest.split("\n")
            for n in range(1, t.rows[t.partner[opener]] - row + 1):
                if delta and n < len(rows) and rows[n].strip() and _starts_code(t, row + n):
                    lead = rows[n][:len(rows[n]) - len(rows[n].lstrip())]
                    width = max(len(lead.expandtabs(t.tab)) + delta, 0)
                    rows[n] = " " * width + rows[n].lstrip()
            rest = "\n".join(rows)
        text = text[:start] + out + rest
    return text


def _starts_code(t: _Text, row: int) -> bool:
    """Whether `row` begins between tokens, not inside a string or a comment."""
    at = t.starts[row]
    n = bisect.bisect_right([tok.start for tok in t.tokens], at) - 1
    if n >= 0 and t.tokens[n].end >= at:
        return False
    gap = t.text[t.tokens[n].end + 1 if n >= 0 else 0:at]
    return gap.rfind("/*") <= gap.rfind("*/")


def _run(text: str, dialect: str, tab: int, finder) -> str:
    """`finder`'s breaks made until it finds none: a row's first construct each round."""
    for _ in range(200):
        t = _Text(text, dialect, tab)
        found: dict[int, list[_Break]] = {}
        seen: set[int] = set()
        for i in range(len(t.tokens)):
            row = t.rows[i]
            if row in seen:
                continue
            breaks = [b for b in finder(t, i) if not t.gap(b.token).strip()
                      and "\n" not in t.gap(b.token)]
            if not breaks:
                continue
            rows = {t.rows[b.token] for b in breaks}
            if len(rows) > 1 or rows & seen:
                continue
            (at,) = rows
            seen.update((row, at))
            found[at] = breaks
        if not found:
            break
        text = _apply(t, found)
    return text


def apply(source: str, laid: str, dialect: str, style) -> str:
    """`laid`, the layout of `source`, with the breaks `style` asks for."""
    expanders = [rule for name, rule in (
        ("case_layout", _expand_case), ("in_list_layout", _expand_in_list),
        ("column_list_layout", _expand_column_list)) if getattr(style, name) == "expanded"]
    between = style.between_layout == "expanded"
    boolean = style.boolean_layout == "expanded"
    if not (expanders or between or boolean or style.keep_line_breaks):
        return laid
    settings = _Settings(style.comma_position, style.leading_comma_space,
                         style.boolean_operator_position, style.operator_position)
    tab = style.indent_width
    try:
        text = laid

        def expand(t: _Text, i: int) -> list[_Break]:
            ands = _between_ands(t)
            for rule in expanders:
                if breaks := rule(t, i, settings):
                    return breaks
            if between and (breaks := _expand_between(t, i, settings, ands)):
                return breaks
            return _expand_boolean(t, i, settings, ands) if boolean else []

        if expanders or between or boolean:
            text = _run(text, dialect, tab, expand)
        if style.keep_line_breaks:
            text = _keep(source, text, dialect, tab, settings)
        return text
    except TokenError:
        return laid


def _keep(source: str, laid: str, dialect: str, tab: int, settings: _Settings) -> str:
    """`laid` with the breaks `source` has between two items of a list or clause."""
    written = _Text(source, dialect, tab)
    printed = _Text(laid, dialect, tab)
    n = len(printed.kinds)
    if written.kinds[:n] != printed.kinds or len(written.kinds) - n > 1:
        return laid             # the two do not line up word for word
    wanted = {k for k in range(1, n)
              if "\n" in written.gap(k) and not written.gap(k).strip()}
    if not wanted:
        return laid

    def find(t: _Text, i: int) -> list[_Break]:
        return _kept(t, i, settings, _between_ands(t)) if i in wanted else []

    return _run(laid, dialect, tab, find)
