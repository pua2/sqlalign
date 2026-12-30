"""T-SQL stored procedures: the header from the syntax tree, the body statement
by statement.

sqlglot has no grammar for most of a procedure body (`IF ... ELSE`, `TRY ...
CATCH`, `WHILE`, a body with no `BEGIN`), and returns the part it cannot read as
raw text or not at all. So the procedure is not parsed whole. It is cut the way
a script is cut (`splitter.tsql_pieces`: `;` or not), the control-flow words are
read as structure (`BEGIN`, `END`, `IF`, `ELSE`, `WHILE`, `TRY`, `CATCH`), and
every other statement goes through the same pipeline a top-level statement does,
safety checks included (`formatter.attempt_statement`). One it declines stays
exactly as written, in a body that is otherwise laid out, and is reported as a
decline under its own name.

What is laid out is the structure and the statements. An `IF` or `WHILE`
condition is kept as written, with only its operator words cased: it is an
expression, not a statement, and nothing here parses one. Under
`layout_style = "block"` each subquery in it is a statement, and is opened; the rows of
such a condition are then indented as sqlfluff's LT02 has them.

The layout: `BEGIN` and `END` on lines of their own with the body one level in,
`IF`, `ELSE IF`, `ELSE` and `WHILE` on a line with a one-statement body one
level in under it, `AS` where the author put it, no `BEGIN` or `END` that the
source did not have. A statement the layout cannot place is not guessed at: the
procedure is declined by name.

Two checks beyond the per-statement ones. The header is compared with its source
as a tree. And the skeleton, the procedure with every statement blanked out, must
be what the source's skeleton was, so a statement cannot be dropped, repeated or
reordered by the structure code without the whole procedure being declined.
"""
import dataclasses
import re
import threading
from collections.abc import Callable
from typing import NamedTuple

import sqlglot
from sqlglot import exp

from sqlalign import block, bodycase, keywordcase, sqlcache, templating, tokenguard
from sqlalign.bodyindent import (
    dedented,
    detabbed,
    indented,
    inside_lines,
    under,
    whitespace,
)
from sqlalign.casing import parse_dialect, reset_source, set_source
from sqlalign.equality import (
    SafetyError,
    comment_loss,
    comments_equal,
    restore_hex_literals,
    restore_national_prefixes,
)
from sqlalign.layout import InvalidInput, Unsupported
from sqlalign.layout.ddl import function_header, procedure_header
from sqlalign.scan import (
    SKIP_RE,
    outermost,
    regions,
    scan_rules,
    split_prefix,
    split_trailing_comment,
)
from sqlalign.splitter import (
    _TSQL_WORD,
    NOT_A_BLOCK,
    _cut_point,
    _split_at_leading_words,
    block_depth,
    condition_end,
    else_start,
    tsql_pieces,
)

# The head of a routine; comments may stand between its words (the header is then one with a
# comment, which stays as written). Not after the `ALTER` of an `ALTER FUNCTION` or `ALTER
# TRIGGER`: that whole statement is passed through.
_GAP = r"(?:\s|--[^\n]*\n|/\*(?:[^*]|\*(?!/))*\*/)+"
_CREATE = rf"CREATE{_GAP}(?:OR{_GAP}ALTER{_GAP})?"
_PROC_HEAD = re.compile(rf"(?:{_CREATE}|ALTER{_GAP})(PROCEDURE|PROC)\b", re.IGNORECASE)
_TRIGGER_HEAD = re.compile(rf"(?:{_CREATE}|ALTER\s+)(TRIGGER)\b", re.IGNORECASE)
_FUNC_HEAD = re.compile(rf"(?:{_CREATE}|ALTER\s+)(FUNCTION)\b", re.IGNORECASE)

# A statement a keyword word that is complete as written: nothing to lay out, and
# not a gap, so it is kept (its keyword cased) without being declined.
_KEPT_WORDS = frozenset(("RETURN", "THROW", "BREAK", "CONTINUE"))


_FIRST_WORD = re.compile(r"[A-Za-z]+\b")


_BARE_QUERY = re.compile(r"\s*(?:SELECT|WITH)\b", re.IGNORECASE)
_QUERY_START = re.compile(r"\s*\(\s*(?:SELECT|WITH)\b", re.IGNORECASE)


def _returned_query(rest: str, commented: bool = False) -> tuple[str, str, str] | None:
    """`rest`, what follows `RETURN`, when it is one parenthesised query and at most a `;`
    (and, with `commented`, comments): the text before the `(`, the query inside, and what
    follows the `)`. None otherwise."""
    match = re.match(r"(\s*)\(\s*((?:SELECT|WITH)\b)", rest, re.IGNORECASE)
    if not match:
        return None
    opaque = regions(rest, scan_rules("tsql"))
    depth, i = 0, match.end(1)
    while i < len(rest):
        end = opaque.get(i)
        if end is not None:
            i = end
            continue
        if rest[i] == "(":
            depth += 1
        elif rest[i] == ")":
            depth -= 1
            if depth == 0:
                break
        i += 1
    else:
        return None
    tail = rest[i + 1:]
    after = tail.lstrip()
    if tail.strip() not in ("", ";") and not (
            commented and _NOTHING_MORE.fullmatch(after[1:] if after.startswith(";") else after)):
        return None
    inner = rest[match.end(1) + 1:i].strip()
    return match.group(1) or " ", inner, tail.strip()


def _placeholder(index: int) -> str:
    """What stands for statement `index` in the skeleton: distinct per statement,
    so a swap or a reorder shows."""
    return f"\0{index}\0"


def is_procedure(stmt: str) -> bool:
    """Whether `stmt` is a `CREATE [OR ALTER] PROC[EDURE]` or `ALTER PROC[EDURE]`,
    after its comments."""
    return bool(_PROC_HEAD.match(split_prefix(stmt)[1].lstrip()))


_PART = r'(?:"[^"]*"|\[[^\]]*\]|[\w$#@]+)'
_IDENTITY_INSERT = re.compile(
    rf"(SET)\s+(IDENTITY_INSERT)\s+({_PART}(?:\s*\.\s*{_PART})*)\s+(ON|OFF)\b(;?)",
    re.IGNORECASE)
_STATISTICS = re.compile(
    r"SET\s+STATISTICS\s+(?:IO|TIME|PROFILE|XML)(?:\s*,\s*(?:IO|TIME|PROFILE|XML))*\s+(?:ON|OFF)\b;?",
    re.IGNORECASE)
# Only comments and blanks. Each alternative ends at a character the other cannot start with,
# so a long run of dashes cannot be split in many ways (the first form of this was exponential).
_NOTHING_MORE = re.compile(r"\s*(?:--[^\n]*(?:\n\s*|\Z)|/\*(?:[^*]|\*(?!/))*\*/\s*)*")


def kept_statement(rest: str, style) -> str | None:
    """`rest`, a statement whose first words are all there is to lay out, with those
    words cased: `RETURN`, `BREAK` and `CONTINUE` (what follows is left as written),
    and `SET IDENTITY_INSERT <table> ON|OFF`, a session option whose table keeps its
    spelling. None for any other statement."""
    fold = str.upper if style.keyword_case == "upper" else str.lower
    text = rest.lstrip()
    word = _FIRST_WORD.match(text)
    if word and word.group().upper() in _KEPT_WORDS - {"THROW"}:
        return fold(word.group()) + text[word.end():]
    found = _IDENTITY_INSERT.match(text)
    if found and _NOTHING_MORE.fullmatch(text[found.end():]):
        head = f"{fold('SET')} {fold('IDENTITY_INSERT')} {found.group(3)} {fold(found.group(4))}"
        return head + found.group(5) + text[found.end():]
    found = _STATISTICS.match(text)
    if found and _NOTHING_MORE.fullmatch(text[found.end():]):
        return re.sub(r"[A-Za-z]+", lambda m: fold(m.group()), found.group()) + text[found.end():]
    return None


def is_trigger(stmt: str) -> bool:
    """Whether `stmt` is a `CREATE [OR ALTER] TRIGGER` or `ALTER TRIGGER`, after its
    comments."""
    return bool(_TRIGGER_HEAD.match(split_prefix(stmt)[1].lstrip()))


def is_function(stmt: str) -> bool:
    """Whether `stmt` is a `CREATE [OR ALTER] FUNCTION` or `ALTER FUNCTION`, after its
    comments."""
    return bool(_FUNC_HEAD.match(split_prefix(stmt)[1].lstrip()))


def is_block(stmt: str) -> bool:
    """Whether `stmt` opens as an `IF`, `ELSE`, `WHILE` or `BEGIN` block, after its comments."""
    word = _FIRST_WORD.match(split_prefix(stmt)[1].lstrip())
    return bool(word) and word.group().upper() in ("IF", "ELSE", "WHILE", "BEGIN")


def kept_offsets(rest: str) -> frozenset[int]:
    """The offsets in `rest` of the words `kept_statement` cases: none when it keeps no
    statement of this shape, which is how the token guard asks."""
    text = rest.lstrip()
    lead = len(rest) - len(text)
    word = _FIRST_WORD.match(text)
    if word and word.group().upper() in _KEPT_WORDS - {"THROW"}:
        return frozenset({lead})
    found = _IDENTITY_INSERT.match(text)
    if found and _NOTHING_MORE.fullmatch(text[found.end():]):
        return frozenset(lead + found.start(group) for group in (1, 2, 4))
    found = _STATISTICS.match(text)
    if found and _NOTHING_MORE.fullmatch(text[found.end():]):
        return frozenset(lead + m.start() for m in re.finditer(r"[A-Za-z]+", found.group()))
    return frozenset()


# ---- reading the body ----

class Unit:
    """One piece of a body: a comment, a statement, or a structural word.

    `kind`: comment, stmt, begin, end, if, while, else. `text` is the comment,
    the statement or the condition. `label` is TRY or CATCH on a block's
    `BEGIN`/`END`. `trail` is the comments on the same line after a structural
    word or a lone `;`, and `mid` those between a `BEGIN`/`END` and its `;`.
    `glued` marks a comment with code after it on its row, and `lead` is where the first
    comment glued to a unit begins (`start` when none is). `blank` says the source had a
    blank line before it. `start` is where
    it begins in the body and `stop` where it ends, its comment included.
    """

    __slots__ = ("blank", "empty", "glued", "kind", "label", "lead", "mid", "semi", "start", "stop",
                 "text", "trail")

    def __init__(self, kind: str, text: str, start: int, blank: bool) -> None:
        self.kind, self.text, self.start, self.blank = kind, text, start, blank
        self.stop = start + len(text)
        self.lead = start
        self.label = self.mid = self.trail = ""
        self.empty = self.glued = self.semi = False


def _code_end(text: str) -> int:
    """Just past the last code character of `text`: strings and quoted names are
    code, comments and whitespace are not. 0 when there is none."""
    rules = scan_rules("tsql")
    end = 0
    opaque = regions(text, rules)
    i, n = 0, len(text)
    while i < n:
        stop = opaque.get(i)
        if stop is not None:
            if not text.startswith(("--", "/*"), i):
                end = stop
            i = stop
        else:
            if not text[i].isspace():
                end = i + 1
            i += 1
    return end


def _take_trail(text: str, i: int, keep_rows: bool) -> tuple[str, int]:
    """The comment that follows on the same line, and where it ends: a `--` comment, or a
    block comment of one line with nothing after it. With `keep_rows`, all the comments
    there, whatever follows them."""
    opaque = regions(text, scan_rules("tsql"))
    start = end = None
    j = i
    while True:
        while j < len(text) and text[j] in " \t":
            j += 1
        if not text.startswith(("--", "/*"), j) or "\n" in text[j:opaque[j]].rstrip():
            break
        if not keep_rows:
            stop = text.find("\n", opaque[j])
            after = text[opaque[j]:len(text) if stop == -1 else stop]
            if text.startswith("/*", j) and after.strip():
                break
        start = j if start is None else start
        end = j = opaque[j]
    return ("", i) if end is None else (text[start:end].rstrip(), end)


def _take_semi(unit: Unit, text: str, i: int, keep_rows: bool) -> int:
    """Note the `;` of the `BEGIN` or `END` that ends at `i`, and the comments between
    them (with `keep_rows`); where to read on for the comments that trail it."""
    comment, k = _take_trail(text, i, keep_rows)
    while k < len(text) and text[k] in " \t":
        k += 1
    if not text.startswith(";", k):
        return i
    unit.semi, unit.mid = True, comment
    return k + 1


def _glued(text: str, end: int) -> bool:
    """Whether something follows on the row of the comment that ends at `end`."""
    while end < len(text) and text[end] in " \t\r":
        end += 1
    return end < len(text) and text[end] != "\n"


def _next_word(text: str, i: int) -> tuple[str, int]:
    """The upper-cased word after `i` (spaces skipped) and where it ends."""
    j = i
    while j < len(text) and text[j] in " \t\r\n":
        j += 1
    match = _TSQL_WORD.match(text, j)
    if not match or match.group()[0] in "@#":
        return "", i
    return match.group().upper(), match.end()


_SAME_ROW_COMMENT = re.compile(r"[ \t]*(?:--|/\*)")
_RETURNS_TABLE = re.compile(r"\bRETURNS\s+TABLE\b", re.IGNORECASE)


def _lex(body: str, inline_function: bool = False, keep_rows: bool = False) -> list[Unit]:
    units: list[Unit] = []
    base = 0
    nl = 0
    for piece in tsql_pieces(body, inline_function):
        nl = _lex_piece(piece, base, nl, units, inline_function, keep_rows)
        base += len(piece)
    merged: list[Unit] = []
    for unit in units:
        # `;WITH c AS ...`: the `;` belongs to the statement it touches.
        before = merged[-1] if merged else None
        if (before is not None and before.kind == unit.kind == "stmt" and before.text == ";"
                and not unit.empty and unit.start == before.start + 1):
            unit.text, unit.start, unit.blank = ";" + unit.text, before.start, before.blank
            unit.lead = before.lead
            merged[-1] = unit
        else:
            if before is not None and before.glued:
                unit.lead = before.lead
            merged.append(unit)
    return merged


def _lex_piece(text: str, base: int, nl: int, units: list[Unit],
               inline_function: bool = False,
               keep_rows: bool = False) -> int:
    """Append the units of `text`, which starts at `base` in the body, to
    `units`. `nl` is how many line breaks have passed since the last unit; the
    return value is the same count at the end of the piece."""
    opaque = regions(text, scan_rules("tsql"))
    i, n = 0, len(text)
    while True:
        while i < n:                                   # whitespace and comments
            if text[i] == "\n":
                nl += 1
                i += 1
            elif text[i].isspace():
                i += 1
            elif text.startswith(("--", "/*"), i):
                end = opaque[i]
                comment = text[i:end].rstrip() if text.startswith("--", i) else text[i:end]
                unit = Unit("comment", comment, base + i, nl >= 2)
                # It leads its row (or follows one that does) and code follows it there.
                before = units[-1] if units else None
                leads = nl > 0 or bool(before and before.glued)
                unit.glued = keep_rows and leads and _glued(text, end)
                units.append(unit)
                i, nl = end, 0
            else:
                break
        if i >= n:
            return nl
        blank = nl >= 2
        match = _TSQL_WORD.match(text, i)
        word = match.group().upper() if match and match.group()[0] not in "@#" else ""
        if word == "END" and _next_word(text, match.end())[0] != "CONVERSATION":
            unit = Unit("end", "", base + i, blank)
            j = match.end()
            nxt, after = _next_word(text, j)
            if nxt in ("TRY", "CATCH"):
                unit.label, j = nxt, after
            unit.trail, i = _take_trail(text, _take_semi(unit, text, j, keep_rows), keep_rows)
        elif word == "ELSE":
            unit = Unit("else", "", base + i, blank)
            unit.trail, i = _take_trail(text, match.end(), keep_rows)
        elif word == "BEGIN" and _next_word(text, match.end())[0] not in NOT_A_BLOCK:
            unit = Unit("begin", "", base + i, blank)
            j = match.end()
            nxt, after = _next_word(text, j)
            if nxt in ("TRY", "CATCH"):
                unit.label, j = nxt, after
            unit.trail, i = _take_trail(text, _take_semi(unit, text, j, keep_rows), keep_rows)
        elif word in ("IF", "WHILE"):
            start = match.end()
            stop = condition_end(text, start)
            if stop is None:
                raise Unsupported(f"{word} with no statement after its condition")
            end = start + _code_end(text[start:stop])
            cond = text[start:end].strip()
            if not cond:
                raise InvalidInput(f"{word} with no condition")
            unit = Unit(word.lower(), cond, base + i, blank)
            unit.trail, i = _take_trail(text, end, keep_rows)
        elif keep_rows and text[i] == ";":
            unit = Unit("stmt", ";", base + i, blank)         # an empty statement
            unit.empty = True
            unit.trail, i = _take_trail(text, i + 1, keep_rows)
        else:
            first = _split_at_leading_words(text[i:], inline_function)[0]
            cut = else_start(first)
            if cut is not None:
                first = first[:cut]
            first = first[:_cut_point(first, _code_end(first))]
            if not first.strip():
                raise Unsupported("T-SQL body: a statement could not be cut")
            unit = Unit("stmt", first.strip(), base + i, blank)
            i += len(first)
            nl = 1 if first.endswith("\n") else 0
            units.append(unit)
            continue
        unit.stop = base + i
        units.append(unit)
        nl = 0


# ---- the structure ----

class _Stmt:
    def __init__(self, unit: Unit, index: int) -> None:
        self.unit, self.index = unit, index


class _Block:
    def __init__(self, begin: Unit) -> None:
        self.begin, self.end = begin, begin
        self.children: list = []


class _If:
    def __init__(self, unit: Unit) -> None:
        self.unit = unit
        self.body_lead: list[Unit] = []
        self.body = None
        self.else_lead: list[Unit] = []
        self.else_unit: Unit | None = None
        self.else_body_lead: list[Unit] = []
        self.else_body = None


class _While:
    def __init__(self, unit: Unit) -> None:
        self.unit = unit
        self.body_lead: list[Unit] = []
        self.body = None


class _Parser:
    def __init__(self, units: list[Unit]) -> None:
        self.units, self.i = units, 0

    def unbalanced(self, reason: str, sign: int) -> Unsupported:
        """The decline for a `BEGIN` or `END` with no partner: invalid SQL when the words
        are unequal in number that way too. When they are not, this reader took one into
        a statement (a `MERGE` with no `;`), and may have misread valid SQL."""
        # A structural word is its unit's kind; the text of one is its condition.
        words = "\n".join(unit.kind if unit.kind in ("begin", "end") else unit.text
                          for unit in self.units)
        return (InvalidInput if block_depth(words) * sign > 0 else Unsupported)(reason)

    def sequence(self, inside_block: bool) -> list:
        out: list = []
        while self.i < len(self.units):
            unit = self.units[self.i]
            if unit.kind == "comment":
                out.append(unit)
                self.i += 1
            elif unit.kind == "end":
                if not inside_block:
                    raise self.unbalanced("END without a BEGIN", -1)
                return out
            elif unit.kind == "else":
                # An `ELSE` after an `IF` can be valid SQL this reader lost the
                # thread of (a `;` on its own row), so only one with no `IF` is certain.
                seen_if = any(u.kind == "if" for u in self.units[:self.i])
                raise (Unsupported if seen_if else InvalidInput)("ELSE without an IF")
            else:
                out.append(self.node())
        if inside_block:
            raise self.unbalanced("BEGIN without an END", 1)
        return out

    def node(self):
        unit = self.units[self.i]
        self.i += 1
        if unit.kind == "stmt":
            return _Stmt(unit, self.i - 1)
        if unit.kind == "begin":
            block = _Block(unit)
            block.children = self.sequence(True)
            end = self.units[self.i]
            if end.label != unit.label:
                raise InvalidInput("BEGIN and END of different kinds")
            block.end = end
            self.i += 1
            return block
        if unit.kind == "if":
            node = _If(unit)
            node.body_lead, node.body = self.body(unit)
            found = self.i
            lead: list[Unit] = []
            while found < len(self.units) and self.units[found].kind == "comment":
                lead.append(self.units[found])
                found += 1
            if found < len(self.units) and self.units[found].kind == "else":
                node.else_lead, node.else_unit = lead, self.units[found]
                self.i = found + 1
                node.else_body_lead, node.else_body = self.body(unit)
            return node
        node = _While(unit)
        node.body_lead, node.body = self.body(unit)
        return node

    def body(self, head: Unit) -> tuple[list[Unit], object]:
        lead: list[Unit] = []
        while self.i < len(self.units) and self.units[self.i].kind == "comment":
            lead.append(self.units[self.i])
            self.i += 1
        if (self.i >= len(self.units) or self.units[self.i].kind in ("end", "else")
                or self.units[self.i].empty):
            # `IF (@a = 1) (SELECT 1)`: the statement can be read into the condition.
            kind = Unsupported if head.text.endswith(")") else InvalidInput
            raise kind("IF, ELSE or WHILE with no statement")
        return lead, self.node()


# ---- `-- sqlalign: skip` ----

def _noted(text: str) -> bool:
    """Whether the comment `text` is the skip marker, as the top level reads it."""
    return bool(SKIP_RE.search(text))


def _ends_in_try(node) -> bool:
    """Whether `node` ends in a `BEGIN TRY` block, whose `CATCH` then follows it."""
    while isinstance(node, (_If, _While)):
        node = node.else_body if isinstance(node, _If) and node.else_unit else node.body
    return isinstance(node, _Block) and node.begin.label == "TRY"


def _kept_whole(elems: list, body: str, marked: bool = False) -> list:
    """`elems` with every statement under `-- sqlalign: skip` as one statement holding its
    own text, a block, `IF` or `WHILE` with all that is in it, a `TRY` with its `CATCH`.
    The marker is read in the comments above the statement, in its trailing comment, or at
    the end of the `BEGIN`, `ELSE`, `IF` or `WHILE` row above it (`marked`: the first
    statement here is under one)."""
    out: list = []
    i = 0
    while i < len(elems):
        elem = elems[i]
        i += 1
        if isinstance(elem, Unit):
            marked = marked or _noted(elem.text)
            out.append(elem)
            continue
        catch, k = None, i
        if _ends_in_try(elem):
            while k < len(elems) and isinstance(elems[k], Unit):
                k += 1
            if k < len(elems) and isinstance(elems[k], _Block) and elems[k].begin.label == "CATCH":
                catch = elems[k]
        node, took = _kept_node(elem, marked, body, catch)
        out.append(node)
        if catch is not None:
            if not took:
                catch.children = _kept_whole(catch.children, body, _noted(catch.begin.trail))
                out += [*elems[i:k], catch]
            i = k + 1
        marked = False
    return out


def _kept_node(node, marked: bool, body: str, catch=None) -> tuple[object, bool]:
    """`node` as `_kept_whole` keeps it, and whether `catch`, the `CATCH` of the `TRY` it
    ends in, went into a kept statement with that `TRY`. `marked` when the marker stands
    above `node`."""
    last = node if catch is None else catch
    if isinstance(last, _Stmt):
        trailing = split_trailing_comment(last.unit.text, dialect="tsql")[1]
    elif isinstance(last, _Block) and last.end.semi:
        trailing = last.end.trail
    else:
        trailing = ""
    if marked or _noted(trailing):
        first = _ends(node)[0]
        text = body[first.start:_ends(last)[1].stop].rstrip()
        # Past every unit's index, so no statement shares it.
        unit = Unit("skip", text, first.start, first.blank)
        return _Stmt(unit, len(body) + first.start), catch is not None
    took = False
    if isinstance(node, _Block):
        node.children = _kept_whole(node.children, body, _noted(node.begin.trail))
    elif isinstance(node, (_If, _While)):
        under = _noted(node.unit.trail) or any(_noted(u.text) for u in node.body_lead)
        chained = isinstance(node, _If) and node.else_unit is not None
        node.body, took = _kept_node(node.body, under, body, None if chained else catch)
        if chained:
            under = (_noted(node.else_unit.trail)
                     or any(_noted(u.text) for u in node.else_body_lead))
            node.else_body, took = _kept_node(node.else_body, under, body, catch)
    return node, took


def kept_spans(text: str) -> list[tuple[int, int]]:
    """Where the statements under `-- sqlalign: skip` stand in `text`, a T-SQL routine or
    block as written or as laid out: read from its structure, so that no other text like
    one of them is taken for it. Empty for any other statement, and for one that cannot be
    read (which is not laid out either)."""
    if not SKIP_RE.search(text):
        return []
    prefix, rest = split_prefix(text)
    at = len(prefix) + len(rest) - len(rest.lstrip())
    core = rest.strip()
    inline = False
    try:
        for check, head, what in ((is_procedure, _PROC_HEAD, "PROCEDURE"),
                                  (is_function, _FUNC_HEAD, "FUNCTION"),
                                  (is_trigger, _TRIGGER_HEAD, "TRIGGER")):
            if check(text):
                as_at, body_at = _header_end(core, head.match(core).end(), what)
                inline = what == "FUNCTION" and bool(_RETURNS_TABLE.search(core[:as_at]))
                at, core = at + body_at, core[body_at:]
                break
        else:
            if not is_block(text):
                return []
        elems = _kept_whole(_Parser(_lex(core, inline, True)).sequence(False), core)
    except Unsupported:
        return []
    return [(at + node.unit.start, at + node.unit.start + len(node.unit.text))
            for node in _statements(elems) if node.unit.kind == "skip"]


def kept_texts(text: str) -> list[str]:
    """The statements of `text` under `-- sqlalign: skip`, as they stand in it."""
    return [text[a:b] for a, b in kept_spans(text)]


def _unkept_markers(body: str, elems: list) -> list[int]:
    """Where in `body` a `-- sqlalign: skip` comment stands that keeps no statement of
    `elems`: it is neither inside a kept one nor above it with nothing but comments
    between."""
    kept = {n.unit.start: n.unit.start + len(n.unit.text)
            for n in _statements(elems) if n.unit.kind == "skip"}
    opaque = regions(body, scan_rules("tsql"))
    found: list[int] = []
    pending: list[int] = []                 # markers with no code after them yet
    i = 0
    while i < len(body):
        if i in kept:
            pending.clear()
            i = kept[i]
            continue
        end = opaque.get(i)
        if end is not None and body.startswith(("--", "/*"), i):
            if _noted(body[i:end]):
                pending.append(i)
        elif not body[i].isspace():
            found += pending
            pending.clear()
        i = i + 1 if end is None else end
    return found + pending


def _ends(node) -> tuple[Unit, Unit]:
    """The first and last unit of `node`."""
    if isinstance(node, _Stmt):
        return node.unit, node.unit
    if isinstance(node, _Block):
        return node.begin, node.end
    if isinstance(node, _If) and node.else_unit is not None:
        return node.unit, _ends(node.else_body)[1]
    return node.unit, _ends(node.body)[1]


# ---- laying it out ----

def _detabbed(text: str, tab: int | None) -> str:
    """`text` with each leading tab of a line as `tab` spaces, but in no string or
    comment. `tab` None leaves them (`body_tabs = "keep"`)."""
    if "\t" not in text or tab is None:
        return text
    inside = inside_lines(text, "tsql")
    return "\n".join(line if k in inside else detabbed(line, tab)
                     for k, line in enumerate(text.split("\n")))


def _shifts_whole(text: str, indent: str, column: int) -> bool:
    """Whether every line of `text` can move by one amount: its first line is
    indented with spaces only (unless it follows code on its line), and each later
    line has at least `column` characters of indentation to give back, and no tab
    among its indentation."""
    if indent.strip():
        return True     # after an `IF` on its line: it moves to a line of its own, whole
    if "\t" in indent:
        return False
    inside = inside_lines(text, "tsql")
    for k, line in enumerate(text.split("\n")[1:], 1):
        if line.strip() and k not in inside:
            lead = line[:len(line) - len(line.lstrip())]
            if len(lead) < column or "\t" in lead:
                return False
    return True


def _indented(text: str, level: int, mode: str = "first", unit: int = 2,
              tabs: int | None = None, keep_tabs: bool = False) -> list[str]:
    """`text` as lines at `level` (`sqlalign.bodyindent.indented`). `whole` also
    drops the trailing space of a line the layout carried over from a comment, as
    a second run does when it reads that comment on its own. `exact`: `text` as
    it is, its own indentation on every line, a leading tab taken as `unit` spaces
    (never one inside a string or comment). `tabs` is the width of the tab the
    indent is written with, or None for spaces (`Style.indent_style`). `keep_tabs` leaves a
    leading tab as it is (`Style.body_tabs`)."""
    tab = None if keep_tabs else unit or 2
    if mode == "exact":
        return _detabbed(text, tab).split("\n")
    lines = indented(text, unit * level, "tsql", mode, tab=tab, unit=tabs)
    if mode == "whole" and len(lines) > 0:
        kept = inside_lines("\n".join(lines), "tsql")
        lines = [line if k in kept or k + 1 in kept else line.rstrip()
                 for k, line in enumerate(lines)]
    return lines


def _trail(unit: Unit) -> str:
    """The same-line comment after a structural word, with its space."""
    return " " + unit.trail if unit.trail else ""


def _semi(unit: Unit) -> str:
    """The `;` of a `BEGIN` or `END`, after the comments written before it."""
    return (" " + unit.mid if unit.mid else "") + (";" if unit.semi else "")


def _blank_of(elem) -> bool:
    """Whether the source had a blank line before `elem`."""
    if isinstance(elem, Unit):
        return elem.blank
    return (elem.begin if isinstance(elem, _Block) else elem.unit).blank


_LABEL = re.compile(r"[^\W\d][\w$@#]*\s*:")


def _ends_in_block(node) -> bool:
    """Whether an `IF` or `WHILE` ends in a `BEGIN ... END`, which gets no blank line it
    was not written with."""
    last = node
    while isinstance(last, (_If, _While)):
        last = last.else_body if isinstance(last, _If) and last.else_unit else last.body
    return isinstance(last, _Block)


class _Layout:
    """Renders a parsed body. `texts` gives each statement's text by unit index;
    the second run, with a placeholder for every statement, is the skeleton."""

    def __init__(self, fold, texts: dict[int, tuple[str, str]], unit: int = 2,
                 tabs: int | None = None, folds: dict | None = None,
                 blank: int | None = None, keep_tabs: bool = False,
                 leads: frozenset[int] = frozenset(),
                 opened: Callable[[str, str, str], str] | None = None) -> None:
        # `folds` set the case of the function and type names in a condition. `blank` is
        # `tsql_body_blank_lines`: the blank lines between the elements of a sequence, or
        # None for the house rule. `leads` are the statements that are a template which
        # stands alone once laid out (`templating.stands_once_alone`). `opened` gives what
        # follows `IF` or `WHILE` when subqueries are opened: it takes the condition, the
        # word and the whitespace of the word's row.
        self.opened = opened
        self.fold, self.texts, self.unit, self.tabs = fold, texts, unit, tabs
        self.folds, self.blank, self.keep_tabs, self.leads = folds, blank, keep_tabs, leads

    def pad(self, level: int) -> str:
        """The whitespace of a row `level` steps in: tabs under `indent_style`."""
        return whitespace(self.unit * level, self.tabs)

    def kw(self, words: str) -> str:
        return self.fold(words)

    def comment(self, unit: Unit, level: int) -> list[str]:
        return _indented(unit.text, level, unit=self.unit, tabs=self.tabs,
                         keep_tabs=self.keep_tabs)

    @staticmethod
    def follow(lines: list[str], more: list[str], glued: bool) -> None:
        """Add `more` under `lines`, its first row on the last of `lines` when the
        comment there is `glued` to it."""
        if glued:
            lines[-1] += " " + more[0].lstrip()
            more = more[1:]
        lines += more

    def led(self, lead: list[Unit], lines: list[str], level: int) -> list[str]:
        """`lines` under the comments `lead`."""
        out: list[str] = []
        glued = False
        for unit in lead:
            self.follow(out, self.comment(unit, level), glued)
            glued = unit.glued
        self.follow(out, lines, glued)
        return out

    def sequence(self, elems: list, level: int) -> list[str]:
        lines: list[str] = []
        prev_stmt = prev_multi = prev_label = prev_try = False
        i = 0
        while i < len(elems):
            first_blank = _blank_of(elems[i])
            chunk: list[str] = []
            glued = False
            while i < len(elems) and isinstance(elems[i], Unit):
                if chunk and elems[i].blank:
                    chunk.append("")
                self.follow(chunk, self.comment(elems[i], level), glued)
                glued = elems[i].glued
                i += 1
            node_lines: list[str] = []
            is_stmt = multi = branch = False
            label = None
            node = None
            if i < len(elems):
                node = elems[i]
                i += 1
                node_lines = self.node(node, level)
                is_stmt = isinstance(node, _Stmt)
                branch = isinstance(node, (_If, _While))
                multi = len(node_lines) > 1
                label = is_stmt and _LABEL.fullmatch(self.texts[node.index][0].strip())
                leads = (is_stmt and node.index in self.leads
                         and i < len(elems) and isinstance(elems[i], _Stmt))
                if (label or leads) and i < len(elems) and not isinstance(elems[i], Unit):
                    # A label belongs to the statement after it: that one decides. So does
                    # it for a template the next run reads as that statement's comment.
                    multi = len(self.node(elems[i], level)) > 1
                if chunk and _blank_of(node):
                    chunk.append("")
            if is_stmt and node.unit.empty:
                # An empty statement takes its row and changes nothing around it.
                if lines and first_blank and self.blank is None:
                    lines.append("")
                self.follow(chunk, node_lines, glued)
                lines += chunk
                continue
            force = prev_stmt and not prev_label and (
                (is_stmt and (prev_multi or multi)) or (branch and prev_multi))
            # A label stays with its statement, and `END TRY` with its `BEGIN CATCH`, as in
            # the house rule.
            catch = (isinstance(node, _Block) and node.begin.label == "CATCH" and not chunk
                     and prev_try)
            if lines and self.blank is not None:
                if not prev_label and not catch:
                    lines += [""] * self.blank
            elif lines and (first_blank or force):
                lines.append("")
            if node_lines:
                self.follow(chunk, node_lines, glued)
            lines += chunk
            prev_stmt, prev_multi, prev_label = is_stmt or (
                branch and not _ends_in_block(node)), multi, bool(label)
            prev_try = isinstance(node, _Block) and node.end.label == "TRY"
        return lines

    def node(self, node, level: int) -> list[str]:
        pad = self.pad(level)
        if isinstance(node, _Stmt):
            text, mode = self.texts[node.index]
            if mode == "skip":      # as written; after code on its row, moved to a row
                return text.split("\n") if text[:1].isspace() else (pad + text).split("\n")
            lines = _indented(text, level, mode, self.unit, self.tabs, self.keep_tabs)
            if node.unit.text == ";":
                lines[-1] += _trail(node.unit)
            return lines
        if isinstance(node, _Block):
            label = " " + self.kw(node.begin.label) if node.begin.label else ""
            tail = _semi(node.end) + _trail(node.end)
            opening = (pad + self.kw("BEGIN") + label + _semi(node.begin)
                       + _trail(node.begin))
            closing = pad + self.kw("END") + (
                " " + self.kw(node.end.label) if node.end.label else "") + tail
            return [opening, *self.sequence(node.children, level + 1), closing]
        if isinstance(node, _If):
            return self.conditional(node, level, "IF")
        return self.header(node.unit, level, "WHILE") + self.body(node.body_lead, node.body, level)

    def header(self, unit: Unit, level: int, word: str) -> list[str]:
        cond = bodycase.recase_predicate(unit.text, "tsql", self.fold, self.folds)
        rest = self.opened(cond, word, self.pad(level)) if self.opened else " " + cond
        return [self.pad(level) + self.kw(word) + rest + _trail(unit)]

    def body(self, lead: list[Unit], node, level: int) -> list[str]:
        at = level if isinstance(node, _Block) else level + 1
        return self.led(lead, self.node(node, at), at)

    def conditional(self, node: _If, level: int, word: str) -> list[str]:
        lines = self.header(node.unit, level, word) + self.body(node.body_lead, node.body, level)
        if node.else_unit is None:
            return lines
        inner = node.else_body
        if isinstance(inner, _If) and not node.else_body_lead and not node.else_unit.trail:
            return lines + self.led(node.else_lead,
                                    self.conditional(inner, level, "ELSE IF"), level)
        else_line = self.pad(level) + self.kw("ELSE") + _trail(node.else_unit)
        rest = [else_line, *self.body(node.else_body_lead, inner, level)]
        return lines + self.led(node.else_lead, rest, level)


def _statements(elems: list):
    """Every `_Stmt` under `elems`, in source order."""
    for elem in elems:
        if isinstance(elem, _Stmt):
            yield elem
        elif isinstance(elem, _Block):
            yield from _statements(elem.children)
        elif isinstance(elem, _If):
            yield from _statements([elem.body])
            if elem.else_unit is not None:
                yield from _statements([elem.else_body])
        elif isinstance(elem, _While):
            yield from _statements([elem.body])


def _squash(text: str) -> str:
    """`text` with whitespace gone and case folded: what a skeleton comparison looks at.
    A `;` is kept: one written and not printed, or printed and not written, is a change."""
    return re.sub(r"\s", "", text).casefold()


# ---- the header ----

def _header_end(core: str, start: int, what: str = "PROCEDURE") -> tuple[int, int]:
    """Where a routine's header ends in `core`, past `start`, and where its body
    begins: around the `AS`, which is not the `AS` of `WITH EXECUTE AS`, nor of a
    parameter written `@name AS type`. A function may have no `AS`: its header then
    ends with the last code before `BEGIN` or `RETURN`."""
    rules = scan_rules("tsql")
    depth = 0
    prev = ""
    opaque = regions(core, rules)
    i, n = start, len(core)
    while i < n:
        end = opaque.get(i)
        if end is not None:
            if not core.startswith(("--", "/*"), i):
                prev = '"'
            i = end
            continue
        if core[i] == "(":
            depth += 1
        elif core[i] == ")":
            depth = max(depth - 1, 0)
        match = _TSQL_WORD.match(core, i) if not core[i].isspace() else None
        if match:
            raw = match.group()
            ends_header = prev.upper() != "EXECUTE" and not prev.startswith("@")
            if raw.upper() == "AS" and depth == 0 and ends_header:
                return i, i + 2
            if (what == "FUNCTION" and depth == 0 and ends_header
                    and raw.upper() in ("BEGIN", "RETURN")):
                end = _code_end(core[:i])
                return end, end
            prev = raw
            i = match.end()
            continue
        i += 1
    raise Unsupported(f"CREATE {what}: no AS before the body")


def _comment_at(text: str) -> int:
    """Where the first comment in `text` begins, or -1 when it has none."""
    return next((start for start, _ in outermost(text, scan_rules("tsql"))
                 if text.startswith(("--", "/*"), start)), -1)


def _header(core: str, head: re.Match, as_at: int, dialect: str, style,
            kind: str = "PROCEDURE") -> list[str]:
    """The header lines, from the syntax tree, checked against the source."""
    from sqlalign.formatter import (
        _check_tokens,
        _guard_parse,
        ast_equal,
        named_case,
        spelling_equal,
    )

    source = core[:as_at].rstrip()
    # The tree has one spelling of the keyword; the author's is put back below. An
    # `ALTER` is read as the `CREATE` sqlglot has a tree for, and printed as it was.
    alter = head.group(0)[:5].upper() == "ALTER"
    lead_in = "CREATE " if alter else source[:head.start(1)]
    normal = lead_in + kind + source[head.end(1):] + " AS SELECT 1"
    literals = set_source(normal, dialect)
    try:
        try:
            parsed = sqlcache.parse(normal, read=dialect)
        except sqlcache.PARSE_FAILURES:
            raise Unsupported(f"CREATE {kind}: header sqlglot cannot read") from None
        node = parsed[0] if len(parsed) == 1 else None
        found = str(node.args.get("kind") or "").upper() if isinstance(node, exp.Create) else ""
        if found != kind:
            raise Unsupported(f"CREATE {kind}: header sqlglot cannot read")
        tree = sqlcache.parse_one(normal, read=parse_dialect(dialect))
        for param in tree.find_all(exp.ColumnDef):
            if isinstance(param.args.get("output"), str):       # `OUTPUT` / `OUT` / `READONLY`
                param.set("output", param.args["output"].upper())
        lines = (procedure_header if kind == "PROCEDURE" else function_header)(
            tree, dialect, kind, style.width)
        rendered = "\n".join(lines) + " AS SELECT 1"
        if style.keyword_case != "upper":
            rendered = tokenguard.case_keywords(
                normal, rendered, dialect, style, _guard_parse(normal, dialect, parsed),
                keywordcase.user_calls(normal, rendered, dialect), frozenset())
        rendered = restore_hex_literals(normal, rendered, dialect)
        rendered = restore_national_prefixes(normal, rendered, dialect)
        if not (ast_equal(normal, rendered, dialect) and spelling_equal(normal, rendered, dialect)):
            raise Unsupported(f"CREATE {kind}: header would change")
        rendered = named_case(normal, rendered, dialect, style, parsed)
        _check_tokens(normal, rendered, dialect, style, parsed)
    finally:
        reset_source(literals)
    lines = rendered[:-len(" AS SELECT 1")].split("\n")
    if head.group(1).upper() == "PROC":
        word = _PROC_HEAD.match(lines[0])
        lines[0] = lines[0][:word.start(1)] + (
            "PROC" if style.keyword_case == "upper" else "proc") + lines[0][word.end(1):]
    if alter:
        first = lines[0].split(None, 1)
        lines[0] = ("ALTER" if style.keyword_case == "upper" else "alter") + " " + first[1]
    return lines


# ---- the body ----

def _frame_units(elems: list):
    """Every structural unit under `elems` (`BEGIN`, `END`, `IF`, `ELSE`, `WHILE`), in
    source order."""
    for elem in elems:
        if isinstance(elem, _Block):
            yield elem.begin
            yield from _frame_units(elem.children)
            yield elem.end
        elif isinstance(elem, _If):
            yield elem.unit
            yield from _frame_units([elem.body])
            if elem.else_unit is not None:
                yield elem.else_unit
                yield from _frame_units([elem.else_body])
        elif isinstance(elem, _While):
            yield elem.unit
            yield from _frame_units([elem.body])


def _slot(index: int) -> str:
    """What stands for statement `index` where the frame alone is compared. The space
    keeps two statements with nothing between them (`select 1\n;select 2`, whose second
    begins with the `;`) from reading as one word."""
    return f"sqlalign_slot_{index} "


def _frame_source(body: str, elems: list,
                  statements: list) -> tuple[str, frozenset[int], dict[int, str]]:
    """`body` with each statement a slot, the offsets in that text of the words the
    layout writes itself (the structural words, a block's `TRY` or `CATCH`, and the
    keywords of a condition as the parse reads it; every other word is the author's),
    and which of those are a function's or a type's name."""
    cuts = sorted((n.unit.start, len(n.unit.text), n.index) for n in statements)
    out, at = [], 0
    for start, length, index in cuts:
        out += [body[at:start], _slot(index)]
        at = start + length
    out.append(body[at:])

    def moved(old: int) -> int:
        return old - sum(length - len(_slot(index)) for start, length, index in cuts
                         if start + length <= old)

    marks: set[int] = set()
    kinds: dict[int, str] = {}
    for unit in _frame_units(elems):
        word = _TSQL_WORD.match(body, unit.start)
        marks.add(moved(unit.start))
        after = word.end()
        if unit.label:
            label = _TSQL_WORD.match(body, after + len(body[after:]) - len(body[after:].lstrip()))
            if label:
                marks.add(moved(label.start()))
        if unit.kind in ("if", "while"):
            at = body.find(unit.text, after)
            if at >= 0 and not body[after:at].strip():
                marks.update(moved(at + s) for s, _ in bodycase.predicate_spans(
                    unit.text, "tsql") or ())
                kinds.update({moved(at + s): kind for s, kind in bodycase.predicate_kinds(
                    unit.text, "tsql").items()})
    return "".join(out), frozenset(marks), kinds


def _kept_words(text: str, first: re.Match, fold, folds: dict) -> tuple[str, frozenset[int], dict]:
    """A statement kept as written after its first word (`RETURN`, `BREAK`, `CONTINUE`): that
    word cased, and what follows `RETURN` read as a condition is, its keywords and its
    function and type names cased and the author's own words left. Returns the text, the
    offsets of the words it cased and which of those are function or type names."""
    word = first.group().upper()
    marks, kinds, rest = {first.start()}, {}, text[first.end():]
    spans, found, base = [], {}, 0
    if word == "RETURN":
        if _BARE_QUERY.match(rest):
            spans, found = bodycase.query_spans(rest, "tsql")
        elif (inside := _returned_query(rest, True)) is not None:     # `RETURN (SELECT ...)`
            base = rest.index(inside[1], len(inside[0]))
            spans, found = bodycase.query_spans(inside[1], "tsql")
    if spans:                                   # an inline function's `RETURN SELECT ...`
        marks.update(first.end() + base + start for start, _ in spans)
        kinds = {first.end() + base + at: kind for at, kind in found.items()}
        out, at = [], 0
        for start, end in spans:
            out += [rest[at:base + start],
                    folds.get(found.get(start), fold)(rest[base + start:base + end])]
            at = base + end
        rest = "".join(out) + rest[at:]
    elif (word == "RETURN" and not _QUERY_START.match(rest)     # (a query is laid out or kept)
            and (spans := bodycase.predicate_spans(rest, "tsql"))):
        marks.update(first.end() + start for start, _ in spans)
        kinds = {first.end() + at: kind
                 for at, kind in bodycase.predicate_kinds(rest, "tsql").items()}
        rest = bodycase.recase_predicate(rest, "tsql", fold, folds)
    return fold(first.group()) + rest, frozenset(marks), kinds


# The rows of each body statement of the routine last laid out, in order: its first row, its
# last row and whether it was left as written (`whitespace.tidy` keeps those rows whole).
# It is per thread: `format_sql` runs on the GUI's worker thread beside the main one.
_LOCAL = threading.local()


def body_rows() -> list[tuple[str, str, bool]]:
    """This thread's list of body rows."""
    if not hasattr(_LOCAL, "rows"):
        _LOCAL.rows = []
    return _LOCAL.rows


def declined_rows() -> list[tuple[str, str]]:
    """This thread's list of the first and last row of each body statement that declined."""
    if not hasattr(_LOCAL, "declined"):
        _LOCAL.declined = []
    return _LOCAL.declined


def _note_rows(text: str, outcome: str | None) -> None:
    rows = [row.strip() for row in text.split("\n") if row.strip()]
    if rows:
        body_rows().append((rows[0], rows[-1], outcome != "formatted"))
        if outcome is None:
            declined_rows().append((rows[0], rows[-1]))


def _laid_query(result, text: str) -> bool:
    """Whether `result`, the attempt at `text`, a query in brackets, can stand on rows of its
    own inside them. Rows already laid out, or but for their case, may be at the wrong
    column, so those are placed again."""
    return ((result.outcome == "formatted"
             or (result.outcome in ("cased", "unchanged") and "\n" in text))
            and not result.declines and result.is_statement)


_SET_OPERATORS = frozenset(("UNION", "INTERSECT", "EXCEPT"))


def _subqueries(items: list) -> list[tuple[int, int]]:
    """Which of `items`, a condition's tokens and comments, are the brackets of each
    outermost subquery."""
    found, n = [], 0
    while n < len(items):
        item = items[n]
        if item.word == "(" and item.match is not None and item.match > n:
            first = block._next_token(items, n)
            query = items[first].word in ("SELECT", "WITH")
            if items[first].word == "(" and items[first].match is not None:
                # `((SELECT ...) UNION (SELECT ...))`, not `((SELECT ...) > 0)`.
                then = block._next_token(items, items[first].match)
                query = then is not None and items[then].word.split()[0] in _SET_OPERATORS
            if query:
                found.append((n, item.match))
                n = item.match
        n += 1
    return found


def _stands_alone(items: list, spans: list[tuple[int, int]]) -> bool:
    """Whether the `IF` above the condition `items`, whose subqueries are at `spans`, has its
    row to itself, as LT02 wants: unless the condition begins with a bracket that a subquery
    opens, or has no row of its own besides its subqueries'."""
    first = next(n for n, item in enumerate(items) if not item.comment)
    if items[first].word != "(" or items[first].match is None:
        return True
    closer = items[first].match
    if any(first <= opener < closer for opener, _ in spans):
        return False
    inside = {n for opener, end in spans for n in range(opener + 1, end + 1)}
    return any("\n" in item.gap for n, item in enumerate(items) if n not in inside)


def _condition_rows(items: list, spans: list[tuple[int, int]], columns: int, step: int,
                    tabs: int | None, alone: bool) -> str:
    """The condition `items` make up, each later row outside its subqueries `columns` in,
    and a step more for each bracket and `CASE` open around it. With `alone`, comments it
    begins with stay after the `IF` and the code under them starts a row."""
    first = next(n for n, item in enumerate(items) if not item.comment)
    inside = {n for opener, closer in spans for n in range(opener + 1, closer + 1)}
    out, depth = [], 0
    for n, item in enumerate(items):
        gap = item.gap
        if item.match is not None and item.match < n:
            depth -= 1
        if ("\n" in gap or (alone and n == first and n)) and n not in inside:
            gap = gap[:gap.rfind("\n") + 1] or "\n"
            gap += whitespace(columns + depth * step, tabs)
        if item.match is not None and item.match > n:
            depth += 1
        out += [gap, item.text]
    return "".join(out)


def _open_condition(cond: str, word: str, pad: str, dialect: str, style, line: int) -> str:
    """What follows `word` (`IF`, `ELSE IF` or `WHILE`, on a row that leads with `pad`):
    a space and `cond`, or, where a subquery of it is opened, `cond` with its rows where
    sqlfluff's LT02 has them: under `IF` and `ELSE IF` mostly a step in, from a row of its
    own (`_stands_alone`), and under `WHILE` level with it. A comment after the word stays
    there."""
    items = block._items(cond, "tsql")
    if not items:
        return " " + cond
    block._pair(items)
    spans = _subqueries(items)
    if not spans:
        return " " + cond
    tabs = style.indent_width if style.indent_style == "tabs" else None
    alone = word != "WHILE" and _stands_alone(items, spans)
    columns = len(pad.expandtabs(tabs or 1)) + (style.body_step if alone else 0)
    rows = _condition_rows(items, spans, columns, style.body_step, tabs, alone)
    base = whitespace(columns, tabs)
    opened = _open_subqueries(rows, base, dialect, style, line)
    if opened is None:
        return " " + cond
    return ("\n" + base if alone and not items[0].comment else " ") + opened


def _open_subqueries(cond: str, pad: str, dialect: str, style, line: int) -> str | None:
    """`cond`, a condition whose first row leads with `pad`, with each subquery on rows of
    its own, a step inside the row its `(` is on, laid out as a statement is. One the engine
    declines or warns about or has no block layout for, one holding `-- sqlalign: skip`, and
    one whose `(` has a comment beside it, stay as written; None when every one does."""
    from sqlalign.formatter import attempt_statement

    items = block._items(cond, "tsql")
    block._pair(items)
    starts, at = [], 0
    for item in items:
        starts.append(at + len(item.gap))
        at = starts[-1] + len(item.text)
    spans = [(starts[a], starts[b]) for a, b in _subqueries(items)]
    tabs = style.indent_width if style.indent_style == "tabs" else None
    inside = inside_lines(cond, dialect)
    out, done, scanned, row = [], 0, 0, 0
    for opener, closer in spans:
        # The whitespace of the row the `(` is on: `pad` on the first, else what that row
        # leads with (a row inside a literal or comment has none of its own).
        while (end := cond.find("\n", scanned, opener)) >= 0:
            scanned = end + 1
            row += 1
            if row not in inside and not done > end:
                pad = cond[scanned:len(cond) - len(cond[scanned:].lstrip(" \t"))]
        raw = cond[opener + 1:closer]
        content = raw.lstrip()
        if (_noted(raw) or ("\n" not in raw[:len(raw) - len(content)]
                and content.startswith(("--", "/*")))):
            continue
        text = _detabbed(content.rstrip(), style.body_tab)
        # The column the query began at, which its later rows are written from.
        head = raw[:len(raw) - len(content)]
        column = (len(head.rsplit("\n", 1)[-1].expandtabs(style.tab_width)) if "\n" in head
                  else opener + 1 + len(head) - scanned + (0 if scanned else len(pad)))
        text = dedented(text, column, "tsql")
        columns = len(pad.expandtabs(tabs or 1)) + style.body_step
        narrow = style if style.width.width == style.width.OFF else dataclasses.replace(
            style, width=dataclasses.replace(
                style.width, width=max(style.width.width - columns, 1)))
        result = attempt_statement(text, dialect, narrow, line, text)
        if not _laid_query(result, text) or result.warnings:
            continue
        if _comment_at(text) >= 0 and result.text == attempt_statement(
                text, dialect, dataclasses.replace(narrow, layout_style="hanging"), line,
                text).text:
            continue    # no block layout: a comment sits between the words of an expression
        rows = indented(result.text.strip(), style.body_step, dialect, "whole", unit=tabs)
        kept = inside_lines(result.text.strip(), dialect)
        rows = [r if k in kept or not r else under(pad, r, tabs) for k, r in enumerate(rows)]
        out += [cond[done:opener + 1], "\n", "\n".join(rows), "\n", pad]
        done = closer
    if not out:
        return None
    out.append(cond[done:])
    return "".join(out)


def _lay_out(elems: list, body: str, where: int, stmt: str, written: str, line: int,
             dialect: str, style, fold):
    """Lay out `elems`, the structure read from `body`, from column 0. `where` is
    where `body` begins in `stmt`, which is the routine or block as it was cut, and
    `written` the same text as the author wrote it (they differ by masked templates).
    Returns the elements read, the lines, and the warnings, declines and outcomes of the
    statements; raises when the structure cannot be laid out without changing it."""
    from sqlalign.formatter import ABANDONED, Decline, attempt_statement

    elems = _kept_whole(elems, body)
    statements = list(_statements(elems))
    tabs = style.indent_width if style.indent_style == "tabs" else None
    folds = {kind: style.fold(kind) for kind in ('function', 'type')}
    lead = len(stmt) - len(stmt.lstrip())
    warnings: list[str] = [
        f"line {line + written[lead:where + at].count(chr(10))}: -- sqlalign: skip keeps no "
        "statement here; put it on the row above one" for at in _unkept_markers(body, elems)]
    declines: list = []
    texts: dict[int, tuple[str, str]] = {}
    inner: list[str | None] = []
    body_rows().clear()
    for node in statements:
        unit = node.unit
        if unit.text == ";":
            texts[node.index] = (unit.text, "first")
            continue
        if unit.kind == "skip":
            start = body.rfind("\n", 0, unit.start) + 1
            indent = body[start:unit.start]
            texts[node.index] = (("" if indent.strip() else indent) + unit.text, "skip")
            declines.append(Decline("skipped", "-- sqlalign: skip"))
            inner.append(None)
            # (Kept whole by `kept_spans`; noted so a later row is looked for after it.)
            body_rows().append((unit.text, unit.text, False))
            continue
        # `;WITH c AS ...`: the `;` belongs to the statement it touches, which is laid
        # out without it and has it put back in front.
        semi = ";" if unit.text.startswith(";") else ""
        raw = unit.text[len(semi):]
        # Indentation is spaces from here on: a leading tab, outside any string or
        # comment, is `tab` spaces, so what moves, shifts and is kept has one kind of
        # indentation and a second run finds what the first left.
        tab = style.body_tab
        source = _detabbed(raw, tab)
        at = where + unit.start + len(semi)
        # The indentation of its row, which may begin with a comment (`unit.lead`).
        start = body.rfind("\n", 0, unit.lead) + 1
        indent = (body[start:unit.lead] if tab is None
                  else detabbed(body[start:unit.lead], tab))
        column = len(indent) + len(semi) if not indent.strip() else 0
        moved = dedented(source, column, "tsql")
        first = _FIRST_WORD.match(source)
        if first and first.group().upper() in _KEPT_WORDS:
            # Complete as written: nothing to lay out, and not a gap.
            kept, kept_words, kept_kinds = _kept_words(moved, first, fold, folds)
            _frame_guard(moved, kept, kept_words, style, kept_kinds)
            inner.append("cased" if kept != moved else "unchanged")
            result_text, laid_out, mode = kept, False, "shift"
            query = _returned_query(moved[first.end():]) if first.group().upper() == "RETURN" \
                else None
            if query is not None:
                # An inline function's `RETURN (SELECT ...)`: the query is laid out inside
                # its parentheses, as a derived table is.
                head, text, tail = query
                at_query = moved.index(text, first.end())
                row = moved.rfind("\n", 0, at_query) + 1
                text = dedented(text, at_query - row, dialect)
                result = attempt_statement(
                    text, dialect, style, line + written[lead:at].count("\n"), text)
                if _laid_query(result, text):
                    body_lines = indented(result.text.strip(), style.body_step, dialect,
                                          "whole", unit=tabs)
                    result_text = "\n".join([fold(first.group()) + head + "(", *body_lines,
                                             ")" + tail])
                    warnings += result.warnings
                    inner[-1] = "formatted"
                    laid_out, mode = True, "whole"
        else:
            result = attempt_statement(
                moved, dialect, style, line + written[lead:at].count("\n"),
                written[at:at + len(raw)])
            warnings += result.warnings
            declines += result.declines
            inner.append(result.outcome)
            laid_out = result.is_statement and result.outcome in (
                "formatted", "cased", "unchanged", ABANDONED)
            result_text = result.text.strip()
            mode = "whole" if result.outcome == "formatted" else "shift"
        if not laid_out and "\n" in source and not _shifts_whole(source, indent, column):
            # Left as written, and not movable by one amount: every line stays put.
            if first and first.group().upper() in _KEPT_WORDS:
                # `RETURN (...)` left as written: its keyword cased and its first row at the
                # level of the body, every later row where it was.
                texts[node.index] = (semi + _kept_words(source, first, fold, folds)[0], "first")
            else:
                texts[node.index] = ((indent if column else "") + semi + source, "exact")
            _note_rows(texts[node.index][0], inner[-1])
            continue
        texts[node.index] = (semi + result_text, mode)
        _note_rows(texts[node.index][0], inner[-1])
    for node in statements:
        written_semi = node.unit.text.startswith(";") and (node.unit.empty
                                                            or node.unit.text != ";")
        if written_semi != texts[node.index][0].lstrip().startswith(";"):
            raise Unsupported("T-SQL body: layout would drop or add a `;`")

    unit = style.body_step
    leads = frozenset(n.index for n in statements
                      if templating.stands_once_alone(stmt, n.unit.text, where + n.unit.start))
    opened = None
    if style.layout_style == "block":
        def opened(cond: str, word: str, pad: str) -> str:
            return _open_condition(cond, word, pad, dialect, style, line)
    lines = _Layout(fold, texts, unit, tabs, folds, style.tsql_body_blank_lines,
                    style.body_tabs == "keep", leads, opened).sequence(elems, 0)
    blanked = _Layout(fold, {i: (_placeholder(i), "first") for i in texts}, unit, tabs, folds,
                      style.tsql_body_blank_lines)
    skeleton_out = _squash("\n".join(blanked.sequence(elems, 0)))
    skeleton_src = body
    for node in sorted(statements, key=lambda n: -n.unit.start):
        unit = node.unit
        skeleton_src = (skeleton_src[:unit.start] + _placeholder(node.index)
                        + skeleton_src[unit.start + len(unit.text):])
    if _squash(skeleton_src) != skeleton_out:
        raise Unsupported("T-SQL body: layout would change the structure")
    # The frame is the layout's own text: no statement's parse says which of its words are
    # names, so the token guard is told which it writes (see `_frame_source`).
    frame_text, frame_words, frame_kinds = _frame_source(body, elems, statements)
    step = style.body_step
    slots = _Layout(fold, {i: (_slot(i), "first") for i in texts}, step, tabs, folds,
                    style.tsql_body_blank_lines)
    _frame_guard(frame_text, "\n".join(slots.sequence(elems, 0)), frame_words, style,
                 frame_kinds)
    return elems, lines, tuple(warnings), tuple(declines), tuple(inner)


def _frame_guard(source: str, output: str, words: frozenset[int], style,
                 kinds: dict[int, str] | None = None) -> None:
    """Refuse the layout when `output` changes anything of `source` but the case of the
    `words` (offsets in `source`) the layout writes itself; `kinds` says which of them
    are a function's or a type's name."""
    try:
        change = tokenguard.first_change_frame(source, output, "tsql", style, words, kinds)
    except sqlglot.errors.TokenError:
        change = "output does not tokenize"
    if change:
        raise Unsupported(f"T-SQL body: layout would change the frame ({change})")


class _Routine(NamedTuple):
    """A routine cut after its header: what comes before the header (comments), the
    header and body as written, where the header ends and the body begins (the `AS`, if
    any, between them), and the header lines when they stay as written (a comment in
    them)."""

    prefix: str
    base: int
    core: str
    trailing: str
    opening: re.Match
    as_at: int
    body_at: int
    written: str
    warnings: list
    declines: list
    header: list[str] | None


def _routine(stmt: str, line: int, written: str | None, what: str, head: re.Pattern) -> _Routine:
    from sqlalign.formatter import Decline

    prefix, rest = split_prefix(stmt)
    base = len(prefix) + len(rest) - len(rest.lstrip())
    core = rest.strip()
    opening = head.match(core)
    as_at, body_at = _header_end(core, opening.end(), what)
    warnings: list[str] = []
    declines: list = []
    header = None
    commented = _comment_at(core[:as_at])
    if commented >= 0:
        # A comment in the header (between parameters, after a name) has no
        # place in the rebuilt one: the header stays as written, named, and the
        # body is still laid out.
        header = core[:as_at].rstrip().split("\n")
        row = line + stmt[len(stmt) - len(stmt.lstrip()):base + commented].count("\n")
        reason = f"CREATE {what}: comment in the header"
        warnings.append(f"line {line}: unsupported construct ({reason}; comment on line {row}), "
                        f"header passed through: {' '.join(header[0].split())[:40]}")
        declines.append(Decline("unsupported", reason))
    return _Routine(prefix, base, core, rest[len(rest.rstrip()):], opening, as_at, body_at,
                    stmt if written is None else written, warnings, declines, header)


def _rows_as_needed(lay_out, stmt: str, dialect: str, style, line: int,
                    written: str | None = None):
    """What `lay_out` makes of `stmt` with each comment in front of code on a row of its
    own, so that a layout which needs no kept row does not change. Where that cannot be
    laid out, such comments stay on the row of that code (`keep_rows`); what comes of it is
    then laid out the first way if it can be, as a second run would."""
    try:
        return lay_out(stmt, dialect, style, line, written, False)
    except (Unsupported, SafetyError):
        kept = lay_out(stmt, dialect, style, line, written, True)
    if kept is None:
        return None
    try:
        again = lay_out(kept[0], dialect, style, line, None, False)
    except (Unsupported, SafetyError):
        return kept
    if again is None:
        return kept
    if not comments_equal(stmt, again[0], dialect):
        raise comment_loss(stmt, again[0], dialect, " ".join(stmt.split())[:40])
    return (again[0], *kept[1:])


def _assemble(stmt: str, dialect: str, style, line: int, routine: _Routine, header: list[str],
              what: str, keep_rows: bool):
    """The routine's text: `header`, its `AS` if it has one, and the body laid out.
    Checked against its source for lost comments."""
    core, as_at, prefix = routine.core, routine.as_at, routine.prefix
    body_at = routine.body_at
    # A procedure's `AS` stays where the author put it; a function's header is one clause
    # to a row, so its `AS` has a row of its own.
    own_line = what == "FUNCTION" or core[:as_at].rstrip(" \t").endswith("\n")
    body = core[body_at:]
    if not body.strip():
        # SQL Server is reported to take a procedure with no body: not certain.
        kind = InvalidInput if what == "FUNCTION" else Unsupported
        raise kind(f"CREATE {what}: no body")
    fold = str.upper if style.keyword_case == "upper" else str.lower
    inline = what == "FUNCTION" and bool(_RETURNS_TABLE.search(core[:as_at]))
    _, lines, body_warnings, body_declines, inner = _lay_out(
        _Parser(_lex(body, inline, keep_rows)).sequence(False), body, routine.base + body_at, stmt,
        routine.written, line, dialect, style, fold)
    head = "\n".join(header)
    if body_at > as_at:
        _frame_guard(core[as_at:body_at], fold("AS"), frozenset({0}), style)
        head += ("\n" if own_line else " ") + fold("AS")
    # A comment on the row the header ends on stays there.
    text = head + (" " if keep_rows and _SAME_ROW_COMMENT.match(body) else "\n") + "\n".join(lines)
    formatted = prefix + text + routine.trailing
    if not comments_equal(stmt, formatted, dialect):
        raise comment_loss(stmt, formatted, dialect, " ".join(stmt.split())[:40])
    return (formatted, (*routine.warnings, *body_warnings), (*routine.declines, *body_declines),
            inner)


def format_procedure(stmt: str, dialect: str, style, line: int, written: str | None = None):
    """Lay out one `CREATE PROC[EDURE]`. Returns the text, the warnings and
    declines its body statements raised, and the outcome of each body statement;
    raises when the procedure as a whole cannot be laid out safely. `written` is
    the procedure as the author wrote it when `stmt` has its templates masked, so
    the lines a body statement names are the real ones."""
    return _rows_as_needed(_procedure, stmt, dialect, style, line, written)


def _procedure(stmt: str, dialect: str, style, line: int, written: str | None, keep_rows: bool):
    routine = _routine(stmt, line, written, "PROCEDURE", _PROC_HEAD)
    header = routine.header or _header(routine.core, routine.opening, routine.as_at, dialect, style)
    return _assemble(stmt, dialect, style, line, routine, header, "PROCEDURE", keep_rows)


def format_function(stmt: str, dialect: str, style, line: int, written: str | None = None):
    """Lay out one `CREATE [OR ALTER] FUNCTION` or `ALTER FUNCTION`, scalar, inline or
    multi-statement: the header from the syntax tree (one clause to a row), the body as a
    procedure's is. A header sqlglot cannot read stays as written, named, and the body is
    still laid out."""
    return _rows_as_needed(_function, stmt, dialect, style, line, written)


def _function(stmt: str, dialect: str, style, line: int, written: str | None, keep_rows: bool):
    from sqlalign.formatter import Decline

    routine = _routine(stmt, line, written, "FUNCTION", _FUNC_HEAD)
    header = routine.header
    if header is None:
        try:
            header = _header(routine.core, routine.opening, routine.as_at, dialect, style,
                             "FUNCTION")
        except Unsupported as exc:
            header = routine.core[:routine.as_at].rstrip().split("\n")
            routine.warnings.append(
                f"line {line}: unsupported construct ({exc}), header passed through: "
                f"{' '.join(header[0].split())[:40]}")
            routine.declines.append(Decline("unsupported", str(exc)))
    return _assemble(stmt, dialect, style, line, routine, header, "FUNCTION", keep_rows)


def format_trigger(stmt: str, dialect: str, style, line: int, written: str | None = None):
    """Lay out one `CREATE [OR ALTER] TRIGGER` or `ALTER TRIGGER`: the body as a
    procedure's is. The header (`ON t AFTER INSERT, UPDATE`) is what the author wrote,
    word for word, but for the keywords that open it: sqlglot has no grammar for it, and it
    is a list of words with no layout to compute."""
    return _rows_as_needed(_trigger, stmt, dialect, style, line, written)


def _trigger(stmt: str, dialect: str, style, line: int, written: str | None, keep_rows: bool):
    routine = _routine(stmt, line, written, "TRIGGER", _TRIGGER_HEAD)
    header = routine.header
    if header is None:
        fold = str.upper if style.keyword_case == "upper" else str.lower
        written = routine.core[:routine.as_at].rstrip()
        spans = bodycase.trigger_header_spans(written)
        cased = bodycase.folded(written, spans, fold)
        _frame_guard(written, cased, frozenset(start for start, _ in spans or ()), style)
        header = cased.split("\n")
    return _assemble(stmt, dialect, style, line, routine, header, "TRIGGER", keep_rows)


def format_block(stmt: str, dialect: str, style, line: int, written: str | None = None):
    """Lay out an `IF`, `ELSE`, `WHILE` or `BEGIN` block outside any routine, as the same
    structure is inside one. None when `stmt` is not one to lay out here: not a block, or
    the `IF <test> DROP <object>` guard, which is one line of its own."""
    if not is_block(stmt):
        return None
    return _rows_as_needed(_block, stmt, dialect, style, line, written)


def _block(stmt: str, dialect: str, style, line: int, written: str | None, keep_rows: bool):
    prefix, rest = split_prefix(stmt)
    base = len(prefix) + len(rest) - len(rest.lstrip())
    core = rest.strip()
    trailing = rest[len(rest.rstrip()):]
    elems = _Parser(_lex(core, keep_rows=keep_rows)).sequence(False)
    if _is_drop_guard(elems) or not any(isinstance(e, (_If, _While, _Block)) for e in elems):
        return None
    fold = str.upper if style.keyword_case == "upper" else str.lower
    _, lines, warnings, declines, inner = _lay_out(
        elems, core, base, stmt, stmt if written is None else written, line, dialect,
        style, fold)
    formatted = prefix + "\n".join(lines) + trailing
    if not comments_equal(stmt, formatted, dialect):
        raise comment_loss(stmt, formatted, dialect, " ".join(stmt.split())[:40])
    return formatted, warnings, declines, inner


def _is_drop_guard(elems: list) -> bool:
    """Whether `elems` is one `IF <test> DROP <object>` with no `ELSE`."""
    return (len(elems) == 1 and isinstance(elems[0], _If) and elems[0].else_unit is None
            and not elems[0].body_lead and isinstance(elems[0].body, _Stmt)
            and elems[0].body.unit.text[:5].upper() == "DROP ")
