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
expression, not a statement, and nothing here parses one.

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
import re

import sqlglot
from sqlglot import exp

from sqlalign import keywordcase
from sqlalign.bodyindent import indented
from sqlalign.casing import parse_dialect, reset_source, set_source
from sqlalign.layout import Unsupported
from sqlalign.layout.ddl import procedure_header
from sqlalign.splitter import (
    _TSQL_WORD,
    _cut_point,
    _split_at_leading_words,
    condition_end,
    else_start,
    regions,
    scan_rules,
    tsql_pieces,
)

_PROC_HEAD = re.compile(r"CREATE\s+(?:OR\s+ALTER\s+)?(PROCEDURE|PROC)\b", re.IGNORECASE)

# `BEGIN` followed by one of these starts a statement, not a block.
_NOT_A_BLOCK = frozenset(("TRAN", "TRANSACTION", "DISTRIBUTED", "DIALOG", "CONVERSATION"))

# Reserved words that appear in a condition, cased as keywords. None can be an
# unquoted name, so casing one outside a string or quoted name is safe.
_CONDITION_WORDS = frozenset(("AND", "OR", "NOT", "IS", "NULL", "IN", "EXISTS", "LIKE", "BETWEEN"))

# A statement a keyword word that is complete as written: nothing to lay out, and
# not a gap, so it is kept (its keyword cased) without being declined.
_KEPT_WORDS = frozenset(("RETURN", "THROW", "BREAK", "CONTINUE"))


_FIRST_WORD = re.compile(r"[A-Za-z]+\b")


def _placeholder(index: int) -> str:
    """What stands for statement `index` in the skeleton: distinct per statement,
    so a swap or a reorder shows."""
    return f"\0{index}\0"


def is_procedure(stmt: str) -> bool:
    """Whether `stmt` is a `CREATE [OR ALTER] PROC[EDURE]`, after its comments."""
    from sqlalign.formatter import _split_prefix

    return bool(_PROC_HEAD.match(_split_prefix(stmt)[1]))


# ---- reading the body ----

class Unit:
    """One piece of a body: a comment, a statement, or a structural word.

    `kind`: comment, stmt, begin, end, if, while, else. `text` is the comment,
    the statement or the condition. `label` is TRY or CATCH on a block's
    `BEGIN`/`END`. `trail` is a comment on the same line after a structural
    word. `blank` says the source had a blank line before it. `start` is where
    it begins in the body.
    """

    __slots__ = ("blank", "kind", "label", "semi", "start", "text", "trail")

    def __init__(self, kind: str, text: str, start: int, blank: bool) -> None:
        self.kind, self.text, self.start, self.blank = kind, text, start, blank
        self.label = self.trail = ""
        self.semi = False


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


def _take_trail(text: str, i: int) -> tuple[str, int]:
    """The comment that follows on the same line, and where it ends."""
    j = i
    while j < len(text) and text[j] in " \t":
        j += 1
    if text.startswith("--", j):
        end = regions(text, scan_rules("tsql"))[j]
        return text[j:end].rstrip(), end
    if text.startswith("/*", j):
        end = regions(text, scan_rules("tsql"))[j]
        line_end = text.find("\n", end)
        rest = text[end:len(text) if line_end == -1 else line_end]
        if "\n" not in text[j:end] and not rest.strip():
            return text[j:end], end
    return "", i


def _next_word(text: str, i: int) -> tuple[str, int]:
    """The upper-cased word after `i` (spaces skipped) and where it ends."""
    j = i
    while j < len(text) and text[j] in " \t\r\n":
        j += 1
    match = _TSQL_WORD.match(text, j)
    if not match or match.group()[0] in "@#":
        return "", i
    return match.group().upper(), match.end()


def _lex(body: str) -> list[Unit]:
    units: list[Unit] = []
    base = 0
    nl = 0
    for piece in tsql_pieces(body):
        nl = _lex_piece(piece, base, nl, units)
        base += len(piece)
    merged: list[Unit] = []
    for unit in units:
        # `;WITH c AS ...`: the `;` belongs to the statement it touches.
        before = merged[-1] if merged else None
        if (before is not None and before.kind == unit.kind == "stmt" and before.text == ";"
                and unit.start == before.start + 1):
            unit.text, unit.start, unit.blank = ";" + unit.text, before.start, before.blank
            merged[-1] = unit
        else:
            merged.append(unit)
    return merged


def _lex_piece(text: str, base: int, nl: int, units: list[Unit]) -> int:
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
                units.append(Unit("comment", comment, base + i, nl >= 2))
                i, nl = end, 0
            else:
                break
        if i >= n:
            return nl
        blank = nl >= 2
        match = _TSQL_WORD.match(text, i)
        word = match.group().upper() if match and match.group()[0] not in "@#" else ""
        if word == "END":
            unit = Unit("end", "", base + i, blank)
            j = match.end()
            nxt, after = _next_word(text, j)
            if nxt in ("TRY", "CATCH"):
                unit.label, j = nxt, after
            k = j
            while k < n and text[k] in " \t":
                k += 1
            if text.startswith(";", k):
                unit.semi, j = True, k + 1
            unit.trail, i = _take_trail(text, j)
        elif word == "ELSE":
            unit = Unit("else", "", base + i, blank)
            unit.trail, i = _take_trail(text, match.end())
        elif word == "BEGIN" and _next_word(text, match.end())[0] not in _NOT_A_BLOCK:
            unit = Unit("begin", "", base + i, blank)
            j = match.end()
            nxt, after = _next_word(text, j)
            if nxt in ("TRY", "CATCH"):
                unit.label, j = nxt, after
            unit.trail, i = _take_trail(text, j)
        elif word in ("IF", "WHILE"):
            start = match.end()
            stop = condition_end(text, start)
            if stop is None:
                raise Unsupported(f"{word} with no statement after its condition")
            end = start + _code_end(text[start:stop])
            cond = text[start:end].strip()
            if not cond:
                raise Unsupported(f"{word} with no condition")
            unit = Unit(word.lower(), cond, base + i, blank)
            unit.trail, i = _take_trail(text, end)
        else:
            first = _split_at_leading_words(text[i:])[0]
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

    def sequence(self, inside_block: bool) -> list:
        out: list = []
        while self.i < len(self.units):
            unit = self.units[self.i]
            if unit.kind == "comment":
                out.append(unit)
                self.i += 1
            elif unit.kind == "end":
                if not inside_block:
                    raise Unsupported("END without a BEGIN")
                return out
            elif unit.kind == "else":
                raise Unsupported("ELSE without an IF")
            else:
                out.append(self.node())
        if inside_block:
            raise Unsupported("BEGIN without an END")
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
                raise Unsupported("BEGIN and END of different kinds")
            block.end = end
            self.i += 1
            return block
        if unit.kind == "if":
            node = _If(unit)
            node.body_lead, node.body = self.body()
            found = self.i
            lead: list[Unit] = []
            while found < len(self.units) and self.units[found].kind == "comment":
                lead.append(self.units[found])
                found += 1
            if found < len(self.units) and self.units[found].kind == "else":
                node.else_lead, node.else_unit = lead, self.units[found]
                self.i = found + 1
                node.else_body_lead, node.else_body = self.body()
            return node
        node = _While(unit)
        node.body_lead, node.body = self.body()
        return node

    def body(self) -> tuple[list[Unit], object]:
        lead: list[Unit] = []
        while self.i < len(self.units) and self.units[self.i].kind == "comment":
            lead.append(self.units[self.i])
            self.i += 1
        if self.i >= len(self.units) or self.units[self.i].kind in ("end", "else"):
            raise Unsupported("IF, ELSE or WHILE with no statement")
        return lead, self.node()


# ---- laying it out ----

def _indented(text: str, level: int, mode: str = "first", column: int = 0) -> list[str]:
    """`text` as lines at `level` (`sqlalign.bodyindent.indented`)."""
    return indented(text, 2 * level, "tsql", mode, column)


_SUBQUERY = re.compile(r"\(\s*(?:SELECT|WITH)\b", re.IGNORECASE)


def _case_condition(cond: str, fold) -> str:
    """The operator words of a condition cased, nothing else touched. A
    condition that holds a subquery is left exactly as written: casing its
    operators and not its `select` would be half a job."""
    if _SUBQUERY.search(cond):
        return cond
    rules = scan_rules("tsql")
    out: list[str] = []
    opaque = regions(cond, rules)
    i, n = 0, len(cond)
    while i < n:
        end = opaque.get(i)
        if end is not None:
            out.append(cond[i:end])
            i = end
            continue
        match = _TSQL_WORD.match(cond, i)
        if not match:
            out.append(cond[i])
            i += 1
            continue
        word = match.group()
        around = (cond[i - 1] if i else "", cond[match.end()] if match.end() < n else "")
        out.append(fold(word) if word.upper() in _CONDITION_WORDS and "." not in around else word)
        i = match.end()
    return "".join(out)


def _trail(unit: Unit) -> str:
    """The same-line comment after a structural word, with its space."""
    return " " + unit.trail if unit.trail else ""


def _blank_of(elem) -> bool:
    """Whether the source had a blank line before `elem`."""
    if isinstance(elem, Unit):
        return elem.blank
    return (elem.begin if isinstance(elem, _Block) else elem.unit).blank


class _Layout:
    """Renders a parsed body. `texts` gives each statement's text by unit index;
    the second run, with a placeholder for every statement, is the skeleton."""

    def __init__(self, fold, texts: dict[int, tuple[str, str, int]]) -> None:
        self.fold, self.texts = fold, texts

    def kw(self, words: str) -> str:
        return self.fold(words)

    def comment(self, unit: Unit, level: int) -> list[str]:
        return _indented(unit.text, level)

    def sequence(self, elems: list, level: int) -> list[str]:
        lines: list[str] = []
        prev_stmt = prev_multi = False
        i = 0
        while i < len(elems):
            first_blank = _blank_of(elems[i])
            chunk: list[str] = []
            while i < len(elems) and isinstance(elems[i], Unit):
                if chunk and elems[i].blank:
                    chunk.append("")
                chunk += self.comment(elems[i], level)
                i += 1
            node_lines: list[str] = []
            is_stmt = multi = False
            if i < len(elems):
                node = elems[i]
                i += 1
                node_lines = self.node(node, level)
                is_stmt = isinstance(node, _Stmt)
                multi = len(node_lines) > 1
                if chunk and _blank_of(node):
                    chunk.append("")
            force = prev_stmt and is_stmt and (prev_multi or multi)
            if lines and (first_blank or force):
                lines.append("")
            lines += chunk + node_lines
            prev_stmt, prev_multi = is_stmt, multi
        return lines

    def node(self, node, level: int) -> list[str]:
        pad = "  " * level
        if isinstance(node, _Stmt):
            text, mode, column = self.texts[node.index]
            return _indented(text, level, mode, column)
        if isinstance(node, _Block):
            label = " " + self.kw(node.begin.label) if node.begin.label else ""
            tail = (";" if node.end.semi else "") + _trail(node.end)
            opening = pad + self.kw("BEGIN") + label + _trail(node.begin)
            closing = pad + self.kw("END") + (
                " " + self.kw(node.end.label) if node.end.label else "") + tail
            return [opening, *self.sequence(node.children, level + 1), closing]
        if isinstance(node, _If):
            return self.conditional(node, level, "IF")
        return self.header(node.unit, level, "WHILE") + self.body(node.body_lead, node.body, level)

    def header(self, unit: Unit, level: int, word: str) -> list[str]:
        cond = _case_condition(unit.text, self.fold)
        if cond.casefold() != unit.text.casefold():
            raise Unsupported("condition changed")
        return ["  " * level + self.kw(word) + " " + cond + _trail(unit)]

    def body(self, lead: list[Unit], node, level: int) -> list[str]:
        at = level if isinstance(node, _Block) else level + 1
        lines = [line for unit in lead for line in self.comment(unit, at)]
        return lines + self.node(node, at)

    def conditional(self, node: _If, level: int, word: str) -> list[str]:
        lines = self.header(node.unit, level, word) + self.body(node.body_lead, node.body, level)
        if node.else_unit is None:
            return lines
        lines += [line for unit in node.else_lead for line in self.comment(unit, level)]
        inner = node.else_body
        if isinstance(inner, _If) and not node.else_body_lead and not node.else_unit.trail:
            return lines + self.conditional(inner, level, "ELSE IF")
        else_line = "  " * level + self.kw("ELSE") + _trail(node.else_unit)
        return [*lines, else_line, *self.body(node.else_body_lead, inner, level)]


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
    """`text` with whitespace and `;` gone and case folded: what a skeleton
    comparison looks at."""
    return re.sub(r"[\s;]", "", text).casefold()


# ---- the header ----

def _header_as(core: str, start: int) -> int:
    """Where the `AS` that ends a procedure's header begins in `core`, past
    `start`. Not the `AS` of `WITH EXECUTE AS`, nor of a parameter written
    `@name AS type`."""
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
                return i
            prev = raw
            i = match.end()
            continue
        i += 1
    raise Unsupported("CREATE PROCEDURE: no AS before the body")


def _has_comment(text: str) -> bool:
    opaque = regions(text, scan_rules("tsql"))
    i, n = 0, len(text)
    while i < n:
        end = opaque.get(i)
        if end is not None:
            if text.startswith(("--", "/*"), i):
                return True
            i = end
        else:
            i += 1
    return False


def _header(core: str, head: re.Match, as_at: int, dialect: str, style) -> list[str]:
    """The header lines, from the syntax tree, checked against the source."""
    from sqlalign.formatter import _check_tokens, ast_equal, spelling_equal

    source = core[:as_at].rstrip()
    if _has_comment(source):
        raise Unsupported("CREATE PROCEDURE: comment in the header")
    # The tree has one spelling of the keyword; the author's is put back below.
    normal = source[:head.start(1)] + "PROCEDURE" + source[head.end(1):] + " AS SELECT 1"
    literals = set_source(normal, dialect)
    try:
        try:
            parsed = sqlglot.parse(normal, read=dialect)
        except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
            raise Unsupported("CREATE PROCEDURE: header sqlglot cannot read") from None
        node = parsed[0] if len(parsed) == 1 else None
        kind = str(node.args.get("kind") or "").upper() if isinstance(node, exp.Create) else ""
        if kind != "PROCEDURE":
            raise Unsupported("CREATE PROCEDURE: header sqlglot cannot read")
        lines = procedure_header(
            sqlglot.parse_one(normal, read=parse_dialect(dialect)), dialect, "PROCEDURE")
        rendered = "\n".join(lines) + " AS SELECT 1"
        if style.keyword_case != "upper":
            rendered = keywordcase.apply(
                rendered, keywordcase.identifier_names(normal, dialect), style.keyword_case,
                dialect, keywordcase.user_calls(normal, rendered, dialect))
        if not (ast_equal(normal, rendered, dialect) and spelling_equal(normal, rendered, dialect)):
            raise Unsupported("CREATE PROCEDURE: header would change")
        _check_tokens(normal, rendered, dialect, style, parsed)
    finally:
        reset_source(literals)
    lines = rendered[:-len(" AS SELECT 1")].split("\n")
    if head.group(1).upper() == "PROC":
        word = _PROC_HEAD.match(lines[0])
        lines[0] = lines[0][:word.start(1)] + (
            "PROC" if style.keyword_case == "upper" else "proc") + lines[0][word.end(1):]
    return lines


# ---- the procedure ----

def format_procedure(stmt: str, dialect: str, style, line: int, written: str | None = None):
    """Lay out one `CREATE PROC[EDURE]`. Returns the text, the warnings and
    declines its body statements raised, and the outcome of each body statement;
    raises when the procedure as a whole cannot be laid out safely. `written` is
    the procedure as the author wrote it when `stmt` has its templates masked, so
    the lines a body statement names are the real ones."""
    from sqlalign.formatter import CommentLoss, _split_prefix, attempt_statement, comments_equal

    written = stmt if written is None else written
    prefix, rest = _split_prefix(stmt)
    core = rest.rstrip()
    trailing = rest[len(core):]
    head = _PROC_HEAD.match(core)
    as_at = _header_as(core, head.end())
    header = _header(core, head, as_at, dialect, style)
    own_line = core[:as_at].rstrip(" \t").endswith("\n")
    body_at = as_at + 2
    body = core[body_at:]
    if not body.strip():
        raise Unsupported("CREATE PROCEDURE: no body")
    fold = str.upper if style.keyword_case == "upper" else str.lower

    elems = _Parser(_lex(body)).sequence(False)
    statements = list(_statements(elems))
    lead = len(stmt) - len(stmt.lstrip())
    where = len(prefix) + body_at
    texts: dict[int, tuple[str, str, int]] = {}
    warnings: list[str] = []
    declines: list = []
    inner: list[str | None] = []
    for node in statements:
        unit = node.unit
        source = unit.text
        if source == ";":
            texts[node.index] = (source, "first", 0)
            continue
        first = _FIRST_WORD.match(source)
        if first and first.group().upper() in _KEPT_WORDS:
            kept = fold(first.group()) + source[first.end():]
            texts[node.index] = (kept, "first", 0)
            inner.append("cased" if kept != source else "unchanged")
            continue
        at = where + unit.start
        result = attempt_statement(
            source, dialect, style, line + written[lead:at].count("\n"),
            written[at:at + len(source)])
        warnings += result.warnings
        declines += result.declines
        inner.append(result.outcome)
        mode = {"formatted": "whole", "cased": "dedent", "unchanged": "dedent"}.get(
            result.outcome if result.is_statement else None, "first")
        start = body.rfind("\n", 0, unit.start) + 1
        column = unit.start - start if not body[start:unit.start].strip() else 0
        texts[node.index] = (result.text.strip(), mode, column)

    layout = _Layout(fold, texts)
    header_text = "\n".join(header)
    as_word = fold("AS")
    text = (header_text + ("\n" + as_word if own_line else " " + as_word) + "\n"
            + "\n".join(layout.sequence(elems, 0)))
    formatted = prefix + text + trailing

    blanked = _Layout(fold, {i: (_placeholder(i), "first", 0) for i in texts})
    skeleton_out = _squash("\n".join(blanked.sequence(elems, 0)))
    skeleton_src = body
    for node in sorted(statements, key=lambda n: -n.unit.start):
        unit = node.unit
        skeleton_src = (skeleton_src[:unit.start] + _placeholder(node.index)
                        + skeleton_src[unit.start + len(unit.text):])
    if _squash(skeleton_src) != skeleton_out:
        raise Unsupported("T-SQL body: layout would change the structure")
    if not comments_equal(stmt, formatted, dialect):
        raise CommentLoss("formatting changed a comment near: " + " ".join(stmt.split())[:40])
    return formatted, tuple(warnings), tuple(declines), tuple(inner)

