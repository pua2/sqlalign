"""Faithful comment engine.

sqlglot's AST is lossy for comments: it discards the `--` vs `/* */` **style**,
strips the delimiters from the text, and attaches every comment to a node by raw
source *proximity* rather than authorial position (#12's `/* legacy field … */`
binds to `signup_date` but authorially leads `ltv`). The safety net cannot catch
any of this: `ast_equal` excludes comments (equality.py `_normalize` sets
`comments=None`) — so a dropped, restyled, or relocated comment is INVISIBLE to
it and the golden byte-comparison is the only guard. This engine therefore
reproduces comments faithfully or DECLINES (`Unsupported` → byte-identical
passthrough); it never emits a best-effort comment.

`process(node, source, dialect)` runs once, before layout, as a pre-pass over the
parsed statement:

1. **Style/text recovery**: `scan.scan_comments` re-scans the RAW statement
   (over the regions the splitter reads) for every
   comment token in source order, capturing exact style (`line`|`block`), exact
   inner text, the verbatim rendered form, and source offsets. sqlglot is used
   only as a cross-check (its stored, delimiter-stripped texts must match the
   scanned inner texts as a multiset, else decline).
2. **Authorial reattachment** — instead of trusting sqlglot's proximity binding,
   each comment is placed against the SELECT list's own source geometry: the
   top-level (depth-0) commas partition the list into one slot per item, and a
   comment falls in exactly one slot. Within its slot a comment is **leading**
   (only whitespace/other-comments before it) or **trailing** (only
   whitespace/other-comments after it). This makes the `/* legacy … */` case
   fall in `ltv`'s slot (after `signup_date`'s comma, before `round(`), i.e.
   leading `ltv`, with no dependence on sqlglot's wrong binding.
3. **Emission map + strip** — each item node is annotated (`meta["sqlalign_lead"]`
   / `meta["sqlalign_trail"]` = the verbatim comment) and ALL `node.comments` are
   stripped, so `render_expr` can never re-emit sqlglot's wrong-styled version.
   select.py's `select_items` reads the meta and emits the comment Segs (leading
   before the expression: measured for the `AS` column; trailing after the alias
   — untagged, one space after content, never in an alignment column).

The same treatment now covers `WHERE`/`HAVING`/`QUALIFY`, because they have the
property that made the select list modellable at all: the source geometry lines
up with the layout. Depth-0 commas partition the select list into one slot per
item and the layout puts one ROW per item; depth-0 `AND`/`OR` partition a
predicate the same way, and `condition_block` puts one row per condition. So a
comment lands on the row the author wrote it against, and `_slots_from` takes
the separator as a parameter rather than the two being written twice.

`GROUP BY` / `ORDER BY` and `FROM` came next, each needing only its own
separator: commas for the first pair, and for FROM a comma OR the start of a
join clause: at `LEFT`, not at `JOIN`, so a comment written before `LEFT JOIN`
stays with the row above rather than jumping a line. GROUP BY and ORDER BY are
laid out from rendered TEXT rather than from nodes, so grouporder.py lifts the
annotations off and hands them to `comma_clause`.

What still raises: a comment BURIED inside an expression (it sits between two
things the layout renders as one segment, so there is no row for it), and a
POSITIONAL `GROUP BY 1, 2`, whose terms share a single line. As before, every
position this engine does not model raises `Unsupported`, so the tool only ever
claims positions it reproduces byte-exact.

The emission rule is the same everywhere and worth stating once: a `--` or
multi-line comment cannot share a row with content that FOLLOWS it, so it takes
the end of the row above. That is both where the author wrote it and the only
idempotent placement for a comment that was written at the end of a line.

A comment written on a line of its own is a different thing, and the geometry
above misreads it: it sits after the last token of one slot, so it looks like
the end of that row, but it introduces the code AFTER it. Moved onto the row
above it annotates the wrong code, and the words survive, so a check that
compares texts passes it. Such a comment is attached to the row it PRECEDES
(`meta["sqlalign_above"]`) and printed on a line of its own above that row. That
is also idempotent, for the opposite reason: on its own line it re-parses as
own-line, and the row it precedes is the same row. Where there is no row to put
it above (before `LIMIT`, at the end of a CTE body, before the terminator) the
statement declines by name: guessing a position is what this bug was. Right
after a clause keyword (`WHERE`, then the comment on the next line) the row is
the clause's first, so the comment goes above it, and `placements` names the
keyword as its subject.

The same geometry covers an UPDATE's `SET` and `WHERE`, a DELETE's `WHERE`, the
head of an INSERT or CREATE ... AS (a comment trailing its last row, or an
own-line one above the query), the first line of a CTE body, and the branches of
a CASE (`_case_home`: the keywords found in the text are the ones the tree has,
or the statement declines).

`equality.comment_placement` is the other half: it records, per comment, whether
it was own-line and which token follows an own-line one, so output that changes
either is refused whatever produced it.
"""
import re
from bisect import bisect_left, bisect_right
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, replace
from functools import cached_property, lru_cache

import sqlglot
from sqlglot import exp

from sqlalign import sqlcache
from sqlalign.ir import is_line_comment
from sqlalign.layout import Unsupported, _is_verbatim, altered_view_query
from sqlalign.scan import Comment, ScanRules, regions, scan_comments, scan_rules

_IDENT_CHARS = re.compile(r"[A-Za-z0-9_]")

# SELECT-list terminators: the first depth-0 occurrence of any of these (as a
# whole word) ends the select list. Bounds the last item's slot so a comment in
# a following clause is correctly seen as OUTSIDE the select list.
_CLAUSE_KEYWORDS = frozenset({
    "from", "where", "group", "having", "order", "limit", "offset", "window",
    "union", "intersect", "except", "fetch", "into", "qualify", "for",
})


@dataclass(frozen=True)
class Span:
    """The part of a statement's text one query owns: `node` is the SELECT (or
    UPDATE / DELETE) whose rows the comments in `source[lo:hi]` annotate.

    `end` says what follows the span, which decides where an own-line comment
    after its last row goes: `stmt` (the statement's end), `cte` (a CTE body's
    closing parenthesis) or `op` (a set operator, whose node is `after`).
    `before` is the set operation whose operator precedes the span."""

    node: exp.Expression
    lo: int
    hi: int
    end: str = "stmt"
    after: exp.Expression | None = None
    before: exp.Expression | None = None
    skip: tuple[tuple[int, int], ...] = ()   # derived tables inside, spans of their own


@dataclass(frozen=True)
class Gap:
    """The text between one CTE's closing parenthesis and the next CTE's body
    (or the main query): comments there belong to the CTE before or after it."""

    lo: int
    hi: int
    prev: exp.Expression
    head: exp.Expression | None      # the CTE whose header follows; None before the main query
    main: exp.Expression | None = None


def process(node: exp.Expression, source: str, dialect: str) -> None:
    """Recover, reattach, and strip `source`'s comments (see module docstring).

    Mutates `node`: annotates each select-list item with its leading/trailing
    verbatim comment via `meta`, then strips every `node.comments`. Raises
    `Unsupported` for any comment position this engine does not model, so the
    caller passes the whole statement through byte-identical.

    Every SELECT the layout owns is modelled on its own source span: the main
    query, each CTE body, and the query under an `INSERT` or a
    `CREATE TABLE ... AS` (`_query_spans`). A comment outside all of them (in a
    CTE header, an INSERT column list) still declines.
    """
    if not ("--" in source or "/*" in source or "//" in source):
        return
    if _is_verbatim(node):
        return      # a command kept as written: its comments are in the text kept

    rules = scan_rules(dialect)
    scanned = _Scanned(scan_comments(source, rules), source)
    if not scanned:
        return
    # Cross-check against sqlglot's tokenizer: the scanned inner texts and the
    # comments it read must be the same multiset. A mismatch means a comment
    # sits somewhere the scan and the tokenizer disagree about: decline rather
    # than risk a wrong reproduction. The tokens, not the tree: the parser
    # drops a comment before `WHEN`, after `(` and in other places it has no
    # node for, though the text is there to be placed.
    try:
        read = [c for token in sqlcache.tokens(source, dialect)
                for c in token.comments or ()]
    except sqlglot.errors.TokenError:
        raise Unsupported("comment recovery mismatch") from None
    if Counter(c.text for c in scanned) != Counter(read):
        raise Unsupported("comment recovery mismatch")

    found = _query_spans(node, source, rules)
    if found is None:
        raise Unsupported("comments outside a plain SELECT")
    spans, gaps, head_end = found
    spans = _with_derived(spans, source, rules)
    for c in scanned:
        try:
            if c.end <= head_end:
                _attach_head(altered_view_query(node) or node.expression, c, source, head_end,
                             scanned)
            elif any(span.lo <= c.start and c.end <= span.hi for span in spans):
                continue
            elif (gap := next((g for g in gaps if g.lo <= c.start < g.hi), None)) is not None:
                _gap_comment(c, gap, source, scanned, rules)
            else:
                raise Unsupported("comment outside a modelled clause")
        except Unsupported as exc:
            _name(exc, c.start)
            raise
    for span in spans:
        _attach(span, source, rules, dialect)
    for n in node.walk():
        n.comments = None


def _gap_comment(c: Comment, gap: Gap, source: str, scanned, rules: ScanRules) -> None:
    """File a comment between one CTE's closing parenthesis and what follows
    it: one trailing the `)` stays at the end of that row, one on a line of its
    own (or after the comma) goes above the next CTE's header, or above the main
    query. Anywhere else (between a name and its `AS`) there is no row for it."""
    prefix = leading_prefix(source, c.start, c.end)
    if prefix is None:
        if _only_trivia(source, gap.lo, c.start, scanned, ","):
            _file_trail(gap.prev, "close", c.verbatim)
            return
        raise Unsupported("comment outside a modelled clause")
    name = _skip_ws_comments(source, gap.lo, rules)
    while source.startswith(",", name):
        name = _skip_ws_comments(source, name + 1, rules)
    if c.end > name or not _only_trivia(source, c.end, name, scanned, ","):
        raise Unsupported("comment outside a modelled clause")
    if gap.head is not None:
        _file_above(gap.head, "head", c.verbatim)
    elif isinstance(gap.main, exp.Select):
        gap.main.meta.setdefault("sqlalign_open_above", []).append(c.verbatim)
    else:
        raise Unsupported("comment outside a modelled clause")


def _no_row(word: str) -> Unsupported:
    """The decline for an own-line comment above `word`, which has no row for it.
    A clause keyword is named; anything else is user text and is not quoted."""
    if word in _REGION_WORDS:
        return Unsupported(f"own-line comment before {word.upper()}")
    return Unsupported("own-line comment before a clause with no row")


def _name(exc: Unsupported, at: int) -> None:
    """Record on a decline the offset of the comment it is about, unless it
    already names one."""
    if exc.at is None:
        exc.at = at


def _attach_head(query, c: Comment, source: str, head_end: int, scanned) -> None:
    """A comment between an INSERT or CREATE ... AS head and its query: it
    trails the head's last row (code before it on its line) or sits on a line of
    its own above the query. Anywhere else in the head (inside the column list,
    before `AS`) there is no row for it, and the statement declines."""
    if not _only_trivia(source, c.end, head_end, scanned):
        raise Unsupported("comment outside a modelled clause")
    prefix = leading_prefix(source, c.start, c.end)
    if prefix is None:
        if query.meta.get("sqlalign_head_trail"):
            raise Unsupported("comment: multiple trailing comments")
        query.meta["sqlalign_head_trail"] = c.verbatim
    elif not prefix:
        query.meta.setdefault("sqlalign_head_above", []).append(c.verbatim)
    else:
        raise Unsupported("comment outside a modelled clause")


# What a row's first token may be preceded by on the comment's own line without
# the comment ceasing to lead the code after it: a separator the layout moves
# between rows, or a clause or join keyword that opens the row.
_ROW_SEPARATORS = frozenset({",", "and", "or"})
_LEADING_WORDS = _ROW_SEPARATORS | frozenset({
    "select", "distinct", "set", "from", "where", "group", "by", "order",
    "having", "qualify", "join", "left", "right", "inner", "outer", "full", "cross",
    "natural", "lateral"})
# The words after which an own-line comment is about the clause they open.
_CLAUSE_OPENERS = frozenset({"select", "set", "from", "where", "having", "qualify", "by"})
# T-SQL words that open a statement, for the comment guard.
_STATEMENT_LEAD = frozenset({
    "SELECT", "INSERT", "UPDATE", "DELETE", "MERGE", "SET", "DECLARE", "EXEC", "EXECUTE", "IF",
    "WHILE", "PRINT", "RETURN", "WITH"})
# Tokens that are not what a comment is about.
_SKIPPED = _ROW_SEPARATORS | {";"}
_WORD_OR_PUNCT = re.compile(r"\w+|[^\w\s]")


def leading_prefix(text: str, start: int, end: int) -> list[tuple[int, str]] | None:
    """`[(offset, word)]` for what precedes the comment at `text[start:end]` on
    its line when the comment LEADS the code after it, else None.

    A comment leads the next code when nothing follows it on its line and what
    precedes it is nothing (own line) or only separators and clause keywords:
    `, -- about b`, `AND -- c`, `left join -- c`. Such a comment is about what
    comes next. Any other line comment trails the code before it.
    """
    j = end
    while j < len(text) and text[j] in " \t\r":
        j += 1
    if j < len(text) and text[j] != "\n":
        return None
    line = text.rfind("\n", 0, start) + 1
    words = []
    for m in _WORD_OR_PUNCT.finditer(text, line, start):
        if m.group().casefold() not in _LEADING_WORDS:
            return None
        words.append((m.start(), m.group()))
    return words


def _token_end(text: str, i: int, rules: ScanRules) -> int:
    """Offset one past the token at `i`: a string or quoted identifier is one
    token, a word is a run of identifier characters, anything else one char."""
    end = regions(text, rules).get(i)
    if end is not None:
        return end
    end = i + 1
    if _IDENT_CHARS.match(text[i]):
        while end < len(text) and _IDENT_CHARS.match(text[end]):
            end += 1
    return end


def placements(text: str, rules: ScanRules) -> list[tuple]:
    """`(text, leads, subject, after_keyword, inline, keyword, clause)` for every comment
    in `text`, in order (`equality.Placement`).

    `leads` is whether the comment introduces the code after it (see
    `leading_prefix`) rather than annotating the code before it. `subject` is
    the token it is about, named by its spelling and which occurrence of that
    spelling it is (`("t", 1)` is the second `t`), never by spelling alone: a
    row's first token is often one spelling shared by every row. For a leading
    comment it is the first token of the row it leads: a keyword before it on
    its line, else the first token after it. For a trailing one it is the last
    token before it. Separators and `;` are not subjects, because layouts move
    them. None when there is no such token.
    """
    comments = _Scanned(scan_comments(text, rules), text)
    if not comments:
        return []
    starts = {c.start: c.end for c in comments}
    tokens: list[tuple[int, int, str]] = []
    keys: list[tuple[str, int]] = []
    seen: Counter = Counter()
    i = 0
    while i < len(text):
        if text[i].isspace():
            i += 1
        elif i in starts:
            i = starts[i]
        else:
            end = _token_end(text, i, rules)
            word = text[i:end].casefold()
            tokens.append((i, end, word))
            keys.append((word, seen[word]))
            seen[word] += 1
            i = end
    at = {t[0]: n for n, t in enumerate(tokens)}
    begins, ends = [t[0] for t in tokens], [t[1] for t in tokens]

    def first_after(pos: int):
        n = bisect_left(begins, pos)
        while n < len(tokens) and tokens[n][2] in _SKIPPED:
            n += 1
        return keys[n] if n < len(tokens) else None

    out = []
    for k, c in enumerate(comments):
        prefix = leading_prefix(text, *comments.runs[k])
        after_kw = False
        if prefix is not None:
            head = next((off for off, w in prefix if w.casefold() not in _ROW_SEPARATORS), None)
            subject = keys[at[head]] if head in at else (
                first_after(c.end) if head is None else None)
            # Right after a clause keyword it is about the clause: the keyword
            # is its subject, and `after` records that it sits after the
            # keyword rather than above it, so a layout may lift it above the
            # keyword's row (the first item shares that row) but never the
            # reverse.
            before = _word_before(tokens, ends, c.start, rules)
            if before is not None and tokens[before][2] in _CLAUSE_OPENERS:
                after_kw = True
                if not prefix:
                    # `GROUP BY` / `ORDER BY` are named by their first word.
                    subject = (keys[before - 1] if tokens[before][2] == "by" and before
                               else keys[before])
        else:
            n = bisect_right(ends, c.start) - 1
            while n >= 0 and tokens[n][2] in _SKIPPED:
                n -= 1
            n = _select_of(tokens, n, rules)
            subject = keys[n] if n >= 0 else None
        nxt, prev = bisect_left(begins, c.end), bisect_right(ends, c.start) - 1
        around = (prev if prev >= 0 else None, nxt if nxt < len(tokens) else None)
        starts = _starts_statement(text, c, tokens, around, rules)
        if prefix is None and _opens_query(text, c, tokens, ends, comments):
            # `( -- c` with the query on the next row: between the paren and the
            # query's first word, it leads the query as the same comment on a row of
            # its own does, and that is where the layout writes it.
            prefix, subject = [], first_after(c.end)
        if starts and prefix is None and starts == ";":
            # Between a `;` and the next statement on one line: it leads that one.
            prefix, subject = [], first_after(c.end)
        inline = None if starts == ";" else _inline_key(text, c, tokens, keys, around,
                                                        trails=starts == "word")
        before = _word_before(tokens, ends, c.start, rules)
        keyword = tokens[before][2] if before is not None else ""
        out.append((c.text.strip(), prefix is not None, subject, after_kw, inline,
                    keyword if keyword in _CLAUSE_OPENERS or keyword == "join" else "",
                    _clause_it_ends(text, c, tokens, keys, before) if prefix is None else None))
    return out


def _word_before(tokens, ends, pos: int, rules: ScanRules) -> int | None:
    """The index of the last token before `pos`, `SELECT` for the `DISTINCT` or the
    `TOP n` that is part of that keyword; None when there is none."""
    before = _select_of(tokens, bisect_right(ends, pos) - 1, rules)
    return before if before >= 0 else None


def _select_of(tokens, n: int, rules: ScanRules) -> int:
    """`n`, or the index of the `SELECT` whose `DISTINCT` or `TOP n [PERCENT] [WITH TIES]`
    ends at token `n`: all of it stands on the keyword's row, so what follows it
    follows the keyword."""
    k = n
    if rules.top:
        if k > 1 and tokens[k][2] == "ties" and tokens[k - 1][2] == "with":
            k -= 2
        if k > 0 and tokens[k][2] == "percent":
            k -= 1
        if k > 0 and tokens[k][2] == ")":
            depth = 0
            while k > 0:
                depth += {")": 1, "(": -1}.get(tokens[k][2], 0)
                if not depth:
                    break
                k -= 1
        elif k > 1 and tokens[k - 1][2] == ".":         # `TOP 12.5 PERCENT`
            k -= 2
        k = k - 2 if k > 1 and tokens[k - 1][2] == "top" else n
    if k > 0 and tokens[k][2] == "distinct":
        k -= 1
    return k if k >= 0 and tokens[k][2] == "select" else n


def _clause_it_ends(text, c, tokens, keys, before: int | None) -> tuple[str, int] | None:
    """`ORDER` or `GROUP` (the word a clause is named by) for a comment that ends the row
    of `ORDER BY` or `GROUP BY`, which may be written on a row above that clause."""
    end = text.find("\n", c.end)
    if (not before or tokens[before][2] != "by" or tokens[before - 1][2] not in ("order", "group")
            or text[c.end:end if end >= 0 else len(text)].strip()):
        return None
    return keys[before - 1]


class _Scanned(list):
    """The comments of `text` in source order, with what is asked of each of them worked out
    once: a statement may hold a thousand in a row, and each is read against the others."""

    def __init__(self, comments: Iterable[Comment], text: str):
        super().__init__(comments)
        self.text = text

    @cached_property
    def runs(self) -> list[tuple[int, int]]:
        """For each comment, `(start, end)` of the run of comments on one line it belongs to:
        each separated from the next by blanks alone. A run is read as one: `, /* a */ -- b`
        after a code line says what a single comment there would, and its parts must not be
        sorted into different places. A template tag's placeholder stands alone."""
        out: list[tuple[int, int]] = []
        first = 0
        masks = [_is_template_mask(c.verbatim) for c in self]
        for k, c in enumerate(self):
            if (k + 1 == len(self) or masks[k] or masks[k + 1]
                    or self.text[c.end:self[k + 1].start].strip(" \t\r")):
                out += [(self[first].start, c.end)] * (k + 1 - first)
                first = k + 1
        return out

    @cached_property
    def last_together(self) -> list[int]:
        """For each comment, the last one after it with only whitespace and comments between."""
        out = list(range(len(self)))
        for k in range(len(self) - 2, -1, -1):
            if not self.text[self[k].end:self[k + 1].start].strip():
                out[k] = out[k + 1]
        return out


def _opens_query(text, c, tokens, ends, comments) -> bool:
    """Whether the comment `c` stands right after a `(` that the next row's `SELECT`
    follows, with only comments and blanks between the paren and the query (the line
    break lies after `c`)."""
    prev = bisect_right(ends, c.start) - 1
    if prev < 0 or tokens[prev][2] != "(" or _is_template_mask(c.verbatim):
        return False
    nxt = prev + 1
    while nxt < len(tokens) and tokens[nxt][0] < c.end:
        nxt += 1
    return (nxt < len(tokens) and tokens[nxt][2] == "select" and "\n" in text[c.end:tokens[nxt][0]]
            and _only_trivia(text, tokens[prev][1], c.start, comments))


def _starts_statement(text, c, tokens, around, rules) -> str:
    """`";"` when code on the comment's line follows it right after a `;` (the
    comment leads the next statement), `"word"` when, in T-SQL where no `;` is
    needed, a word that starts a statement follows it (the comment trails the
    statement before), else "". `around` is the tokens before and after it, by index."""
    prev, nxt = around
    if nxt is None or prev is None or "\n" in text[c.end:tokens[nxt][0]]:
        return ""
    if tokens[prev][2] == ";":
        return ";"
    return ("word" if rules.brackets and tokens[nxt][2].upper() in _STATEMENT_LEAD
            and tokens[prev][2] not in ("(", ",") and tokens[prev][2] not in _ROW_SEPARATORS
            else "")


def _inline_key(text, c, tokens, keys, around, trails=False):
    """For a comment with code after it on its own line, `(previous token,
    next token, code before it on the line)`, each token named as `subject` is,
    separators included; None for any other comment. A layout may move a
    trailing or own-line comment to the row's end, but a comment written inside
    a row's code stays between the same two tokens on the row they were on, so a
    comma, `AND` or `;` crossing it, or a row break moving it, is a change."""
    prev, nxt = around
    if "\n" in c.text:
        return None             # a comment over several lines goes to the end of its row, by design
    if nxt is None or tokens[nxt][2] in _SKIPPED or "\n" in text[c.end:tokens[nxt][0]]:
        return None             # a separator after it moves to either row: it trails what is before
    line_start = text.rfind("\n", 0, c.start) + 1
    same_row = prev is not None and tokens[prev][1] > line_start
    if prev is not None and tokens[prev][2] in _ROW_SEPARATORS:
        same_row = True            # a layout may move a separator to either row
    # Before a statement's first word the comment trails the statement before it:
    # the next token may go to the next row, the comment may not leave its row.
    return (keys[prev] if prev is not None else None, None if trails else keys[nxt], same_row)


# The clauses an own-line comment can sit directly above, by the word that opens
# them, and the label of the group that lays the clause out.
_CLAUSE_GROUPS = {"from": "from", "where": "where", "having": "having",
                  "qualify": "qualify", "group": "group", "order": "order"}


def _own_line_home(source, slots, idx, label, groups, before, after, end, own, node,
                   dialect):
    """Where a comment that leads the code after it goes: `(label, row index)` of
    the row it precedes, `None` for the end of the statement (below its last
    row), or `OP` for the set operator that follows. `own` is whether it has its
    line to itself. Raises `Unsupported` where the layout has no row to put it
    above."""
    if before:
        # Only trivia between the clause keyword (or the previous separator) and
        # the comment. After a separator that is the row it leads. After the
        # clause keyword, on its line or the next, it heads the clause's first
        # row: printed above it, which in a preset with the keyword on its own
        # line is between the keyword and the item.
        if idx == 0:
            # `WHERE` then the comment on a line of its own: the clause's first
            # row shares the keyword's line, so the comment goes above that row.
            return label, 0
        if own and label == "from" and source[slots[idx][0] - 1] != ",":
            raise Unsupported("own-line comment inside a join clause head")
        return label, idx
    if not after:
        raise Unsupported("comment buried in expression")
    if idx + 1 < len(slots):
        return label, idx + 1
    stop = slots[idx][1]
    if stop >= len(source):
        return OP if end == "op" else None
    if source[stop] == ";":
        return None
    if source[stop] == ")" and isinstance(node, exp.Create):
        return CLAUSE, "close"
    word = re.match(r"\w*", source[stop:]).group().lower()
    wanted = _CLAUSE_GROUPS.get(word)
    if any(lab == wanted for _slots, _targets, lab in groups):
        return wanted, 0
    if (clause := _clause_label(node, word, dialect)) is not None:
        return CLAUSE, clause
    raise _no_row(word)


# What `_own_line_home` returns for a comment above the set operator that follows
# its span, and the first element of a pair for one above a clause that has no
# rows of its own to head.
OP = "op"
CLAUSE = "clause"


_MERGE_WORDS = ("merge", "using", "on", "when")


def _merge_label(words, at: int) -> str:
    """The label of the MERGE clause whose word is `words[at]`: `verb`, `using`,
    `on`, or `when0`, `when1`... for each branch in the order written."""
    word = words[at][1]
    if word == "merge":
        return "verb"
    if word == "when":
        return f"when{sum(1 for _off, w in words[:at] if w == 'when')}"
    return word


def _clause_label(node, word: str, dialect: str) -> str | None:
    """The label `layout` files comments under for the clause that `word` opens
    in `node`, when its layout reads them (`clause_notes`), else None. The
    statement's own verb has the label `verb`."""
    if isinstance(node, exp.Merge):
        return None          # read from the words around it: see `_merge_label`
    if isinstance(node, exp.Select):
        if word in ("limit", "offset", "fetch"):
            return "limit" if node.args.get("limit") or node.args.get("offset") else None
        if word == "into" and dialect == "tsql":
            return "into" if node.args.get("into") is not None else None
    elif isinstance(node, exp.Create):
        if word in ("diststyle", "distkey"):
            return "dist"
        if word == "sortkey":
            return "sort"
    elif isinstance(node, exp.Update) and word == "from":
        return "from" if node.args.get("from_") is not None else None
    elif isinstance(node, exp.Delete) and word == "using":
        return "using" if node.args.get("using") else None
    return None


def _note(node, label: str) -> dict:
    """The comments filed for `node`'s clause `label` (see `clause_notes`)."""
    return node.meta.setdefault("sqlalign_clause", {}).setdefault(label, {"above": []})


def _file_above(node, label: str, verbatim: str) -> None:
    _note(node, label)["above"].append(verbatim)


def _file_trail(node, label: str, verbatim: str) -> None:
    note = _note(node, label)
    note["trail"] = _joined(note.get("trail"), verbatim)


_TEMPLATE_MASK = re.compile(r"(?:/\*|--)(?:_sqla_tpl_\d+_x*|_q+[0-9a-z]+)(?:\*/)?")


def _is_template_mask(verbatim: str) -> bool:
    """Whether a comment is a template tag's placeholder (the exact form `templating.mask` writes).
    A tag stays where it was written relative to the code of its branch, so tags are
    never run together with other comments: a run of them declines as it always has."""
    return _TEMPLATE_MASK.fullmatch(verbatim) is not None


def _joined(trail: str | None, verbatim: str, kind: str = "trailing") -> str:
    """A row's comments of one kind as one: `/* a */ -- b`. Only the last may run
    to the end of the line, so a `--` comment cannot be followed by another, and a
    comment over several lines has no row to share."""
    if trail is None:
        return verbatim
    if kind == "leading" and (_is_template_mask(trail) or _is_template_mask(verbatim)):
        raise Unsupported(f"comment: multiple {kind} comments")
    if is_line_comment(trail) or "\n" in trail or "\n" in verbatim:
        raise Unsupported(f"comment: multiple {kind} comments")
    return f"{trail} {verbatim}"


def _attach(span: Span, source: str, rules: ScanRules, dialect: str) -> None:
    """Annotate `span.node`'s rows with the comments in `source[span.lo:span.hi]`,
    its own text. Whether a comment has its line to itself is read off the whole
    `source`, so a span cut mid-line cannot make a comment look like it does."""
    select, lo = span.node, span.lo
    full, source = source, source[span.lo:span.hi]
    scanned = _Scanned((c for c in scan_comments(source, rules)
                        if not any(a <= lo + c.start and lo + c.end <= b for a, b in span.skip)),
                       source)
    if not scanned:
        return
    groups = _comment_groups(select, source, rules)

    lead: dict[int, str] = {}
    trail: dict[int, str] = {}
    above: dict[tuple[str, int], list[str]] = {}
    below: list[str] = []
    opening: list[str] = []
    buried: dict[tuple[str, int], int] = {}
    for c in scanned:
        try:
            _attach_one(c, span, source, scanned, groups, lead, trail, above, below, opening,
                        buried, full, rules, dialect)
        except Unsupported as exc:
            _name(exc, lo + c.start)
            raise
    _commit(select, groups, source, full, lo, scanned, rules, lead, trail, above, below,
            opening, buried)


def _attach_one(c, span, source, scanned, groups, lead, trail, above, below, opening, buried,
                full, rules, dialect) -> None:
    """File one comment of `span`'s text (see `_attach`)."""
    select, lo = span.node, span.lo
    slots, targets, label = _group_of(c, groups)
    k = bisect_left(scanned, c.start, key=_start)
    run = scanned.runs[k]
    prefix = leading_prefix(full, lo + run[0], lo + run[1])
    if slots is None:
        # Before the SELECT keyword (the first line of a CTE body): it
        # leads the query, so it goes above the first row.
        opens = _clause_open(select, source, rules)
        if (prefix is None and not _is_template_mask(c.verbatim)
                and _ends_line(full, lo + run[1])
                and full[:lo].rstrip().endswith("(")
                and _only_trivia(source, 0, c.start, scanned)):
            # `( -- c` ahead of the query's first word: the comment still follows the
            # paren and still precedes the query, on a row of its own between them.
            prefix = []
        if (prefix == [] and opens is not None and c.end <= opens[0]
                and _only_trivia(source, c.end, opens[0], scanned)
                and any(lab == opens[1] for _s, _t, lab in groups)):
            opening.append(c.verbatim)
            return
        _between_clauses(c, span, source, scanned, groups, prefix, rules, dialect, above)
        return
    if targets is None:
        raise Unsupported("comment in a GROUP BY the parser reordered")
    idx = _slot_of(c, slots)
    before = _only_trivia(source, slots[idx][0], c.start, scanned)
    after = _only_trivia(source, c.end, slots[idx][1], scanned)
    ends_line = _ends_line(full, lo + run[1])
    if (prefix is None and idx > 0 and before and ends_line
            and _follows_separator(source, slots[idx][0])
            and "\n" not in source[slots[idx][0]:c.start]):
        # `a, /* about a */` with the next item on the next line: written on
        # the line of `a`, after its comma, it is about `a`. The trailing
        # comma and boolean presets print exactly this, so reading it as
        # leading `b` moved it on the second pass.
        idx -= 1
        before, after = False, True
    if (prefix is None and idx == 0 and before and label != "columns"
            and (ends_line or (label == "select" and "\n" in source[run[0]:run[1]]))):
        # Right after the clause keyword with the first item on the next
        # line (`... FROM t WHERE -- c`): the same comment `WHERE` followed
        # by a line break would be, so it heads the first row as that one
        # does, and a second pass reads what the first printed. So does one that
        # spans rows itself, which the item cannot follow on its last.
        prefix = [(0, "")]
    if not before and not after:
        if not _case_branch_comment(targets[idx], source, slots[idx], c, scanned, rules,
                                    full, lo):
            buried.setdefault((label, idx), lo + c.start)
        return
    if prefix is not None:
        home = _own_line_home(source, slots, idx, label, groups, before, after,
                              span.end, prefix == [], select, dialect)
        if home is None:
            below.append(c.verbatim)
        elif home == OP:
            _file_above(span.after, "op", c.verbatim)
        elif home[0] == CLAUSE:
            _file_above(select, home[1], c.verbatim)
        else:
            above.setdefault(home, []).append(c.verbatim)
        return
    # A Seg carrying a newline would corrupt align.py's column math, but
    # only where the comment sits inside a row's content. Both placements
    # this engine produces put it at the end of a row, after every segment
    # in an alignment column, so nothing measurable follows the newline.
    key = (label, idx)
    if before:
        if label == "from" and key in lead:
            # A FROM row has no place to write two comments ahead of its table.
            raise Unsupported("comment: multiple leading comments")
        lead[key] = _joined(lead.get(key), c.verbatim, "leading")
    elif after:
        trail[key] = _joined(trail.get(key), c.verbatim)
        if (ends_line and label == "select" and idx == len(slots) - 1
                and "\n" not in source[run[0]:run[1]]):
            select.meta["sqlalign_note_ends_row"] = True     # read by layout/select.py for INTO
    else:
        raise Unsupported("comment buried in expression")



def _commit(select, groups, source, full, lo, scanned, rules, lead, trail, above, below,
            opening, buried) -> None:
    """Put what `_attach_one` filed onto the nodes the layout reads."""
    for slots, targets, label in groups:
        for key in sorted(k for k in buried if k[0] == label):
            if label not in _VERBATIM_LABELS or targets is None:
                exc = Unsupported("comment buried in expression")
                _name(exc, buried[key])
                raise exc
            _keep_as_written(targets[key[1]], slots[key[1]], source, full, lo, scanned, rules)
    for _slots, targets, label in groups:
        if targets is None:
            if any(key[0] == label for d in (lead, trail, above) for key in d):
                raise Unsupported("comment in a GROUP BY the parser reordered")
            continue
        for i, target in enumerate(targets):
            if (label, i) in lead:
                target.meta["sqlalign_lead"] = lead[(label, i)]
            if (label, i) in trail:
                target.meta["sqlalign_trail"] = trail[(label, i)]
            if (label, i) in above:
                target.meta["sqlalign_above"] = above[(label, i)]
    if below:
        select.meta["sqlalign_below"] = below
    if opening:
        select.meta["sqlalign_open_above"] = opening


# The words that open a clause a comment can sit directly after or before.
_REGION_WORDS = frozenset({
    "update", "delete", "using", "from", "into", "limit", "offset", "fetch", "set", "where",
    "group", "having", "qualify", "order", "window", "for", "returning", "union",
    "intersect", "except", "minus", "with", "select", "values", "on", "diststyle", "distkey",
    "sortkey"})


@lru_cache(maxsize=16)      # each comment between two clauses asks for the same text
def _depth0_words(source: str, rules: ScanRules) -> tuple[tuple[int, str], ...]:
    """`(offset, lower-case word)` for every word at paren depth 0 in `source`,
    outside strings and comments."""
    out, depth, i = [], 0, 0
    while i < len(source):
        ch = source[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif (depth == 0 and _IDENT_CHARS.match(ch)
              and (i == 0 or not _IDENT_CHARS.match(source[i - 1]))):
            j = i
            while j < len(source) and _IDENT_CHARS.match(source[j]):
                j += 1
            out.append((i, source[i:j].lower()))
            i = j
            continue
        i = _advance(source, i, rules)
    return tuple(out)


def _between_clauses(c, span, source, scanned, groups, prefix, rules, dialect, above) -> None:
    """File a comment that sits between a statement's clauses, in none of the
    row groups: an own-line one goes above the clause that follows it, a
    trailing one at the end of the clause it follows. Declines where that clause
    has no row the layout can put it on."""
    select = span.node
    words = _depth0_words(source, rules)
    if prefix is None and span.before is not None and _only_trivia(source, 0, c.start, scanned):
        # `UNION ALL -- c` with the next query on the next line.
        _file_trail(span.before, "op", c.verbatim)
        return
    if prefix == []:
        word = next((w for off, w in words if off >= c.end), None)
        off = next((off for off, w in words if off >= c.end), None)
        if word is not None and _only_trivia(source, c.end, off, scanned):
            if isinstance(select, exp.Merge) and word in _MERGE_WORDS:
                _file_above(select, _merge_label(words, next(
                    n for n, (o, _w) in enumerate(words) if o == off)), c.verbatim)
                return
            wanted = _CLAUSE_GROUPS.get(word)
            if any(lab == wanted for _slots, _targets, lab in groups):
                above.setdefault((wanted, 0), []).append(c.verbatim)
                return
            if (clause := _clause_label(select, word, dialect)) is not None:
                _file_above(select, clause, c.verbatim)
                return
            raise _no_row(word)
    elif prefix is None:
        if isinstance(select, exp.Merge):
            at = next((n for n in range(len(words) - 1, -1, -1)
                       if words[n][0] < c.start and words[n][1] in _MERGE_WORDS), None)
            if at is not None:
                _file_trail(select, _merge_label(words, at), c.verbatim)
                return
            raise Unsupported("comment outside a modelled clause")
        region = next((w for off, w in reversed(words)
                       if off < c.start and w in _REGION_WORDS), None)
        clause = ("verb" if isinstance(select, (exp.Update, exp.Delete))
                  and (region in ("update", "delete")
                       or (region == "from" and isinstance(select, exp.Delete)))
                  else _clause_label(select, region, dialect))
        if clause is not None:
            _file_trail(select, clause, c.verbatim)
            return
    raise Unsupported("comment outside a modelled clause")


def _clause_open(node, source: str, rules: ScanRules):
    """`(offset, label)` of the keyword opening `node`'s first clause with rows
    (a SELECT's `SELECT`, an UPDATE's `SET`), or None."""
    if isinstance(node, exp.Update):
        at = _depth0_word(source, 0, len(source), ("set",), rules)
        return None if at is None else (at, "set")
    if isinstance(node, exp.Select):
        i = _skip_ws_comments(source, 0, rules)
        return (i, "select") if _word_at(source, i, "select") else None
    return None


def _follows_separator(source: str, start: int) -> bool:
    """Whether the slot beginning at `start` comes right after a `,` or an
    `AND` / `OR` (and not a join keyword, whose slot begins after `JOIN`)."""
    if source[start - 1] == ",":
        return True
    return re.search(r"(?<![A-Za-z0-9_])(?:and|or)$", source[:start], re.IGNORECASE) is not None


def _ends_line(text: str, end: int) -> bool:
    """Whether only blanks follow `text[end:]` on its line."""
    j = end
    while j < len(text) and text[j] in " \t\r":
        j += 1
    return j >= len(text) or text[j] == "\n"


# The groups whose rows can be kept as written, comments and all.
_VERBATIM_LABELS = frozenset({"select", "where", "having", "qualify"})


# How many pieces of text have been kept as written, ever: a count that moves while a
# statement is laid out says that statement holds one (`formatter._settled`).
_kept = 0


def kept_count() -> int:
    return _kept


def _keep_as_written(target, slot, source, full, lo, scanned, rules) -> None:
    """Mark a row that holds a comment between its own words, which the layout
    renders as one segment and so has no place for: its text stays as written
    (`verbatim_rows` lays it out), from its first token to its last, with its
    continuation lines hung at the same distance from its start. Declines when
    a string or comment in it runs over a line break, whose inner lines cannot
    be re-indented."""
    start = _skip_ws_comments(source, slot[0], rules)
    end = slot[1]
    while end > start:
        at = bisect_left(scanned, end, key=lambda c: c.start) - 1
        if at >= 0 and end <= scanned[at].end:
            end = scanned[at].start
        elif source[end - 1].isspace():
            end -= 1
        else:
            break
    opaque = regions(source, rules)
    i = start
    while i < end:
        stop = opaque.get(i)
        if stop is None:
            i += 1
            continue
        if "\n" in source[i:min(stop, end)] and not source.startswith("--", i):
            raise Unsupported("comment buried in expression")
        i = stop
    before = full[full.rfind("\n", 0, lo + start) + 1:lo + start]
    target.meta["sqlalign_verbatim"] = (full, lo + start, lo + end, before)
    global _kept
    _kept += 1


def _case_branch_comment(item, source, slot, c, scanned, rules, full, lo) -> bool:
    """Record a comment buried in a select item on its CASE branch's row and say
    so; False when it is anywhere else in the item, whose text then stays as
    written (`_keep_as_written`)."""
    home = _case_home(item, source, slot, c, scanned, rules, full, lo)
    if home is None:
        return False
    kind, where = home
    case = item.this if isinstance(item, exp.Alias) else item
    note = case.meta.setdefault("sqlalign_case", {"above": {}, "trail": {}})
    if kind == "trail":
        note["trail"][where] = _joined(note["trail"].get(where), c.verbatim)
    else:
        note["above"].setdefault(where, []).append(c.verbatim)
    return True


def _case_home(item, source, slot, c, scanned, rules, full, lo):
    """`("trail" | "above", row key)` for a comment inside a select item that is
    one CASE, where the row is a branch of its multi-line layout; None when it
    is anywhere else.

    A trailing comment belongs to the branch whose value precedes it
    (`THEN 2 -- two`, `ELSE 3 -- c`); an own-line comment goes above the
    `WHEN` / `ELSE` / `END` it precedes (never the first `WHEN`, which shares
    the item's row). Only a CASE written plainly is read: one at paren depth 0
    with no CASE nested at depth 0 and every branch keyword accounted for, so
    each keyword found in the text is the one the parse tree has.
    """
    case = item.this if isinstance(item, exp.Alias) else item
    if not isinstance(case, exp.Case):
        return None
    words = _case_words(source, slot, rules)
    names = [w for _, w in words]
    ifs = len(case.args["ifs"])
    default = case.args.get("default") is not None
    if (names[:1] != ["case"] or names.count("case") != 1 or names.count("end") != 1
            or names.count("when") != ifs or names.count("then") != ifs
            or names.count("else") != int(default)):
        return None
    prev = [w for off, w in words if off < c.start]
    after = next(((off, w) for off, w in words if off >= c.end), None)
    if (not prev or after is None or "end" in prev
            or not _only_trivia(source, c.end, after[0], scanned)):
        return None
    prefix = leading_prefix(full, lo + c.start, lo + c.end)
    if prefix is None:
        if prev[-1] not in ("then", "else") or after[1] not in ("when", "else", "end"):
            return None
        return "trail", (("else",) if prev[-1] == "else" else ("then", prev.count("then") - 1))
    if prefix:
        return None
    if after[1] == "when":
        n = prev.count("when")
        return ("above", ("when", n)) if n else None
    if after[1] in ("else", "end"):
        return "above", (after[1],)
    return None


_CASE_WORDS = frozenset({"case", "when", "then", "else", "end"})


@lru_cache(maxsize=16)      # each comment of a CASE asks for the same slot
def _case_words(source: str, slot: tuple[int, int],
                rules: ScanRules) -> tuple[tuple[int, str], ...]:
    """`(offset, word)` for each CASE keyword at paren depth 0 within `slot`."""
    out = []
    i, end, depth = slot[0], slot[1], 0
    while i < end:
        ch = source[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif (depth == 0 and _IDENT_CHARS.match(ch)
              and (i == 0 or not _IDENT_CHARS.match(source[i - 1]))):
            j = i
            while j < end and _IDENT_CHARS.match(source[j]):
                j += 1
            if source[i:j].lower() in _CASE_WORDS:
                out.append((i, source[i:j].lower()))
            i = j
            continue
        i = _advance(source, i, rules)
    return tuple(out)


def _derived_query(table):
    """The SELECT a FROM or JOIN entry is a derived table of, or None."""
    if isinstance(table, exp.Lateral):
        table = table.this
    if not isinstance(table, exp.Subquery):
        return None
    query = table.this
    if not isinstance(query, exp.Select) or query.args.get("with_"):
        return None
    return query


def _with_derived(spans, source, rules):
    """`spans` plus a span for each derived table (and LATERAL subquery) in a
    FROM or JOIN of one of them, so a comment in it is placed by the same rules
    as one in a CTE body, and the span it sits in leaves it alone. A SELECT whose
    derived tables cannot all be found in its text keeps them opaque."""
    out = []
    for span in spans:
        out.append(span)
        if not isinstance(span.node, exp.Select):
            continue
        tables = [span.node.args.get("from_"), *(span.node.args.get("joins") or [])]
        queries = [_derived_query(t.this) for t in tables if t is not None]
        queries = [q for q in queries if q is not None]
        if not queries:
            continue
        found = _derived_text(source, span.lo, span.hi, rules)
        if len(found) != len(queries):
            continue
        children = _with_derived([Span(q, lo, hi) for q, (lo, hi) in zip(queries, found,
                                                                          strict=True)],
                                 source, rules)
        out[-1] = replace(span, skip=tuple(found))
        out.extend(children)
    return out


def _derived_text(source, lo, hi, rules):
    """`(start, end)` of the text inside each parenthesised SELECT at depth 0 of
    `source[lo:hi]` that follows `FROM`, `JOIN`, `LATERAL` or a comma."""
    found, word, i = [], "", lo
    while i < hi:
        ch = source[i]
        if _IDENT_CHARS.match(ch):
            j = i
            while j < hi and _IDENT_CHARS.match(source[j]):
                j += 1
            word = source[i:j].lower()
            i = j
            continue
        if ch == "(":
            close = _matching_paren(source, i, rules)
            if close is None or close >= hi:
                return found
            opens = _word_at(source, _skip_ws_comments(source, i + 1, rules), "select")
            if opens and word in ("from", "join", "lateral", ","):
                found.append((i + 1, close))
            word = ""
            i = close + 1
            continue
        if ch == ",":
            word = ","
        elif not ch.isspace():
            word = ""
        i = _advance(source, i, rules)
    return found


def _query_spans(node, source: str, rules: ScanRules):
    """`(spans, gaps, head_end)`: each SELECT (or UPDATE / DELETE) the layout
    owns in `node` with the span of `source` that is its text, the stretches
    between CTEs, and where an INSERT's or CREATE ... AS's head ends and its
    query begins (0 elsewhere). None when the statement is not one this engine
    models (a VALUES insert, a WITH on an INSERT)."""
    if isinstance(node, (exp.Select, exp.SetOperation)):
        found = _query_parts(node, source, 0, len(source), rules)
        return None if found is None else (*found, 0)
    if isinstance(node, exp.Merge):
        return [Span(node, 0, len(source))], [], 0
    if isinstance(node, (exp.Update, exp.Delete)):
        # `RETURNING` follows the last row of its clause inside the same span,
        # so a comment at its end would be taken for that row's.
        if node.args.get("returning") or node.args.get("with_"):
            return None
        return [Span(node, 0, len(source))], [], 0
    if (isinstance(node, exp.Create) and isinstance(node.this, exp.Schema)
            and node.expression is None):
        return [Span(node, 0, len(source))], [], 0
    altered = altered_view_query(node)
    if altered is not None or isinstance(node, (exp.Insert, exp.Create)):
        query = altered or node.expression
        if not isinstance(query, exp.Select) or node.args.get("with_"):
            return None
        # A clause after the query (`RETURNING`, `ON CONFLICT`, `WITH [NO]
        # DATA`) is inside the span but no row of the query's: a comment at its
        # end would be taken for the query's last row and printed there.
        props = node.args.get("properties")
        if (node.args.get("conflict") or node.args.get("returning")
                or (props and any(isinstance(p, exp.WithDataProperty)
                                  for p in props.expressions))):
            return None
        # The query is the first depth-0 SELECT or WITH. A CTAS storage clause
        # (`WITH (fillfactor = 70)`) would be found first, but those tables
        # decline on the property before comments are looked at.
        start = _depth0_word(source, 0, len(source), ("select", "with"), rules)
        if start is None:
            return None
        found = _query_parts(query, source, start, len(source), rules)
        return None if found is None else (*found, start)
    return None


_SET_WORDS = ("union", "intersect", "except", "minus")


def _query_parts(query, source, start, end, rules):
    """`(spans, gaps)` for a query's text in `source[start:end]`, which begins
    at its WITH or SELECT: a span for each CTE body and each SELECT of the
    main query (one per arm of a set operation), a gap for each stretch between
    two CTEs and before the main query."""
    with_ = query.args.get("with_")
    spans: list[Span] = []
    gaps: list[Gap] = []
    i = start
    prev = None
    for cte in with_.expressions if with_ is not None else ():
        body = cte.this
        if not isinstance(body, exp.Select) or body.args.get("with_"):
            return None
        # `name [(cols)] AS [NOT] [MATERIALIZED] (body)`: the body is the first
        # parenthesis at depth 0 after the CTE's `AS`.
        as_at = _depth0_word(source, i, end, ("as",), rules)
        if as_at is None:
            return None
        open_ = _depth0_char(source, as_at + 2, end, "(", rules)
        if open_ is None:
            return None
        close = _matching_paren(source, open_, rules)
        if close is None:
            return None
        if prev is not None:
            gaps.append(Gap(i, open_ + 1, prev, cte))
        spans.append(Span(body, open_ + 1, close, "cte"))
        i = close + 1
        prev = cte
    main = _depth0_word(source, i, end, ("select",), rules)
    if main is None:
        return None
    if prev is not None:
        gaps.append(Gap(i, main, prev, None, query))
    if isinstance(query, exp.Select):
        spans.append(Span(query, main, end))
        return spans, gaps
    arms = _set_arms(query, source, main, end, rules)
    return None if arms is None else ([*spans, *arms], gaps)


def _set_arms(query, source, start, end, rules):
    """A span for each SELECT of the set operation `query`, in the order written,
    each ending where the operator after it begins. None for anything this does
    not read: an arm in parentheses, a clause on the whole operation, an
    operator it cannot find where the tree says it is."""
    arms: list[exp.Expression] = []
    ops: list[exp.Expression] = []

    def walk(n) -> bool:
        if isinstance(n, exp.SetOperation):
            if any(n.args.get(k) for k in ("order", "limit", "offset", "options")):
                return False
            if not walk(n.this):
                return False
            ops.append(n)
            return walk(n.expression)
        if not isinstance(n, exp.Select) or n.args.get("with_"):
            return False
        arms.append(n)
        return True

    if not walk(query):
        return None
    spans: list[Span] = []
    lo, i = start, start
    for k, arm in enumerate(arms):
        op_at = None
        if k < len(ops):
            op_at = _depth0_word(source, i, end, _SET_WORDS, rules)
            if op_at is None:
                return None
        hi = op_at if op_at is not None else end
        spans.append(Span(arm, lo, hi, "op" if k < len(ops) else "stmt",
                          ops[k] if k < len(ops) else None, ops[k - 1] if k else None))
        if op_at is not None:
            i = lo = _set_operator_end(source, op_at, end, rules)
    return spans


def _set_operator_end(source, at, end, rules) -> int:
    """Where the set operator that begins at `at` ends: past its word and the
    `ALL` or `DISTINCT` after it, if one follows."""
    i = at + len(re.match(r"\w+", source[at:]).group())
    j = _skip_ws_comments(source, i, rules)
    after = re.match(r"\w+", source[j:end])
    if after and after.group().lower() in ("all", "distinct"):
        return j + len(after.group())
    return i


@lru_cache(maxsize=64)      # each comment before an UPDATE's SET asks for that SET
def _depth0_word(source: str, i: int, end: int, words: tuple[str, ...] | frozenset[str],
                 rules: ScanRules) -> int | None:
    """Offset of the first of `words` (whole word, any case) at paren depth 0
    in `source[i:end]`, outside strings and comments; None if there is none."""
    depth = 0
    while i < end:
        ch = source[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif (depth == 0 and _IDENT_CHARS.match(ch)
              and (i == 0 or not _IDENT_CHARS.match(source[i - 1]))
              and any(_word_at(source, i, w) for w in words)):
            return i
        i = _advance(source, i, rules)
    return None


def _depth0_char(source, i, end, char, rules):
    """Offset of the first `char` at depth 0 in `source[i:end]`, outside
    strings and comments."""
    while i < end:
        if source[i] == char:
            return i
        if source[i] in "()":
            return None
        i = _advance(source, i, rules)
    return None


def _matching_paren(source, open_, rules):
    """Offset of the `)` closing the `(` at `open_`, skipping strings and
    comments; None if it never closes."""
    depth, i = 0, open_
    while i < len(source):
        if source[i] == "(":
            depth += 1
        elif source[i] == ")":
            depth -= 1
            if depth == 0:
                return i
        i = _advance(source, i, rules)
    return None


# The clauses whose rows a comment can be attached to. The select list splits on
# commas and the predicate clauses on their AND/OR boundaries: in both cases
# exactly the boundaries the layout puts one ROW per, which is what makes a
# comment reproducible: it lands on the row the author wrote it against.
_PREDICATE_CLAUSES = ("where", "having", "qualify")


def _comment_groups(node, source, rules):
    """`[(slots, target_nodes, label)]` for every clause a comment may sit in.

    A group is only offered when its slot count matches its node count. Where it
    does not, the source geometry and the parsed shape disagree and there is no
    safe mapping: the group is dropped, and a comment inside it then finds no
    home and declines, which is the whole contract of this module.
    """
    from sqlalign.layout.conditions import split_conjunction

    groups = []
    if isinstance(node, exp.Update):
        # `SET a = 1, b = 2`: one row per assignment, split on commas.
        slots = _set_slots(source, rules)
        if len(slots) == len(node.expressions):
            groups.append((slots, list(node.expressions), "set"))
    elif isinstance(node, exp.Create):
        # A CREATE TABLE's column list: one row per definition, split on the
        # commas inside the parentheses.
        slots = _column_slots(source, rules)
        if len(slots) == len(node.this.expressions):
            groups.append((slots, list(node.this.expressions), "columns"))
    elif isinstance(node, exp.Select):
        slots = _select_list_slots(source, rules)
        if len(slots) == len(node.expressions):
            groups.append((slots, list(node.expressions), "select"))

    for keyword in _PREDICATE_CLAUSES:
        clause = node.args.get(keyword)
        if clause is None:
            continue
        conditions, _joiner = split_conjunction(clause.this)
        slots = _where_slots(source, keyword, rules)
        if len(slots) == len(conditions):
            groups.append((slots, conditions, keyword))

    # GROUP BY / ORDER BY are comma lists like the select list. Their terms are
    # laid out from rendered TEXT rather than from nodes, so grouporder.py lifts
    # the annotations off and hands them to `comma_clause`: the nodes are
    # still where they are carried.
    for keyword, arg, terms in (
            ("group by", "group", _group_terms(node)),
            ("order by", "order", _order_terms(node))):
        if not terms:
            continue
        slots = _comma_clause_slots(source, keyword, rules)
        if len(slots) == len(terms):
            # Older sqlglot files a ROLLUP / CUBE / GROUPING SETS term apart
            # from the plain ones, so the layout prints it after them whatever
            # order it was written in. A slot then no longer lines up with the
            # term at its index: a comment there would go to the wrong row.
            ordered = arg != "group" or _written_order(source, slots, terms, rules)
            groups.append((slots, terms if ordered else None, arg))

    # FROM is one row per table reference, split on commas and on the START of a
    # join clause: at `LEFT`, not at `JOIN`, so a comment written before
    # `LEFT JOIN` stays with the row above it rather than jumping a line.
    refs = _from_refs(node) if isinstance(node, exp.Select) else []
    # With a LATERAL VIEW the FROM text runs on past the last join, and a
    # comment at the end of a LATERAL VIEW line would read as trailing the last
    # table: no FROM rows are offered, so such a comment declines.
    if refs and not node.args.get("laterals"):
        slots = _from_slots(source, rules)
        if len(slots) == len(refs):
            groups.append((slots, refs, "from"))
    return groups


_GROUP_FORMS = (("rollup", exp.Rollup), ("cube", exp.Cube), ("grouping", exp.GroupingSets))


def _written_order(source, slots, terms, rules) -> bool:
    """Whether `terms` (in layout order) are the GROUP BY's terms in the order
    they were written: each slot opens with the word that names its term."""
    for (start, end), term in zip(slots, terms, strict=True):
        word = re.match(r"\w*", source[_skip_ws_comments(source, start, rules):end]).group().lower()
        form = next((cls for name, cls in _GROUP_FORMS if word == name), None)
        if (form is None) == isinstance(term, tuple(cls for _, cls in _GROUP_FORMS)):
            return False
        if form is not None and not isinstance(term, form):
            return False
    return True


def _column_slots(source: str, rules: ScanRules) -> list[tuple[int, int]]:
    """Slots for a CREATE TABLE's definitions: what is between the first `(`
    and its `)`, split on depth-0 commas."""
    open_ = 0
    while open_ < len(source) and source[open_] != "(":
        open_ = _advance(source, open_, rules)
    close = _matching_paren(source, open_, rules) if open_ < len(source) else None
    if close is None:
        return []
    cuts, depth, i = [], 0, open_ + 1
    while i < close:
        if source[i] == "(":
            depth += 1
        elif source[i] == ")":
            depth -= 1
        elif source[i] == "," and depth == 0:
            cuts.append(i)
        i = _advance(source, i, rules)
    bounds = [open_ + 1, *(c + 1 for c in cuts)]
    return list(zip(bounds, [*cuts, close], strict=True))


def _set_slots(source: str, rules: ScanRules) -> list[tuple[int, int]]:
    """Slots for an UPDATE's `SET` assignments, split on depth-0 commas."""
    i = _depth0_word(source, 0, len(source), ("set",), rules)
    return [] if i is None else _slots_from(source, i + len("set"), _comma_split, rules)


def _from_refs(node):
    """The FROM clause's table references, in the order they are laid out."""
    frm = node.args.get("from_")
    if frm is None:
        return []
    return [frm.this, *(j.this for j in node.args.get("joins") or [])]


def _from_slots(source: str, rules: ScanRules) -> list[tuple[int, int]]:
    # At depth 0 only: a subquery's own FROM is not this SELECT's.
    i = _depth0_word(source, 0, len(source), ("from",), rules)
    return [] if i is None else _slots_from(source, i + len("from"), _join_split, rules)


def _group_terms(node):
    """A GROUP BY's terms in the order grouporder.py renders them: the plain
    expressions, then GROUPING SETS / CUBE / ROLLUP."""
    group = node.args.get("group")
    if group is None or group.args.get("all"):
        return []
    terms = list(group.expressions)
    for key in ("grouping_sets", "cube", "rollup"):
        terms += list(group.args.get(key) or [])
    return terms


def _order_terms(node):
    order = node.args.get("order")
    return list(order.expressions) if order is not None else []


def _comma_clause_slots(source: str, keyword: str, rules: ScanRules) -> list[tuple[int, int]]:
    """Slots for a two-word clause keyword (`GROUP BY` / `ORDER BY`), split on
    depth-0 commas."""
    head, tail = keyword.split()
    i = 0
    while (i := _depth0_word(source, i, len(source), (head,), rules)) is not None:
        j = _skip_ws_comments(source, i + len(head), rules)
        if _word_at(source, j, tail):
            return _slots_from(source, j + len(tail), _comma_split, rules)
        i += len(head)
    return []


def _group_of(c: Comment, groups):
    """The group whose slots contain `c`, or `(None, None, None)`."""
    for slots, targets, label in groups:
        if _slot_of(c, slots) is not None:
            return slots, targets, label
    return None, None, None


def _select_list_slots(source: str, rules: ScanRules) -> list[tuple[int, int]]:
    """Partition the SELECT list into (start, end) source ranges, one per item.

    Scans past the leading `SELECT` keyword, then walks to the first depth-0
    clause keyword (or `;`/end), splitting on depth-0 commas. String/quoted-id/
    comment/dollar-quote-aware so a comma inside a literal or nested call is not
    a boundary.
    """
    i = _skip_ws_comments(source, 0, rules)
    if not _word_at(source, i, "select"):
        return []
    start = _after_top(source, _after_distinct(source, i + len("select"), rules), rules)
    return _slots_from(source, start, _comma_split, rules)


def _after_distinct(source: str, i: int, rules: ScanRules) -> int:
    """`i` moved past a `DISTINCT [ON (...)]` that follows the SELECT keyword. It is
    part of the keyword, which the layout prints on the SELECT row,
    so a comment after it is a comment after the keyword. One between the two words
    is that too: `i` is then left where it is, or the comment would be in no slot. With
    one on both sides, the second would be inside the first item, where no row takes it."""
    j = _skip_ws_comments(source, i, rules)
    if not _word_at(source, j, "distinct"):
        return i
    between = source[i:j].strip()
    j += len("distinct")
    k = _skip_ws_comments(source, j, rules)
    if _word_at(source, k, "on"):
        k = _skip_ws_comments(source, k + 2, rules)
        close = _matching_paren(source, k, rules) if source[k:k + 1] == "(" else None
        if close is None:
            return i
        j, k = close + 1, _skip_ws_comments(source, close + 1, rules)
    if not between:
        return j
    if len(scan_comments(source[i:k], rules)) > len(scan_comments(between, rules)):
        raise Unsupported("comments before and after DISTINCT")
    return i


_TOP = re.compile(r"\s*top\b\s*(?:(?=(\())|[\d.]+)", re.IGNORECASE)
_TOP_OPTIONS = re.compile(r"(\s*percent\b)?(\s*with\s+ties\b)?", re.IGNORECASE)


def _after_top(source: str, i: int, rules: ScanRules) -> int:
    """`i` moved past a `TOP n`, part of the keyword as `DISTINCT` is."""
    top = _TOP.match(source, i) if rules.top else None
    if top is None:
        return i
    end = top.end()
    if top.group(1):
        close = _matching_paren(source, end, rules)
        if close is None:
            return i
        end = close + 1
    return _TOP_OPTIONS.match(source, end).end()


def _where_slots(source: str, keyword: str, rules: ScanRules) -> list[tuple[int, int]]:
    """The same partition for a `WHERE`/`HAVING`/`QUALIFY` clause, split on its
    depth-0 `AND`/`OR` boundaries instead of on commas.

    Those are exactly the boundaries `condition_block` lays out one row per, so
    a comment lands on the row the author wrote it against: the whole reason
    the select list could be modelled at all. The keyword is found at depth 0
    only: a subquery's own WHERE had been taken for this SELECT's, moving a
    comment inside the subquery onto the outer WHERE's row.
    """
    i = _depth0_word(source, 0, len(source), (keyword,), rules)
    return [] if i is None else _slots_from(source, i + len(keyword), _BooleanSplit(), rules)


# The words that may precede JOIN in a join clause. A comment written before
# `LEFT JOIN` belongs to the row ABOVE it, so the slot must break at `LEFT`,
# not at `JOIN`: otherwise the modifiers land in the previous slot and the
# comment lands on the wrong row.
_JOIN_MODIFIERS = frozenset({"natural", "cross", "inner", "outer",
                             "left", "right", "full", "lateral", "positional"})


def _join_split(source: str, i: int, depth: int, rules: ScanRules) -> int:
    """The width of a FROM-list separator at `i`: a comma, or the start of a
    join clause (its first modifier word, or `JOIN` itself)."""
    if depth:
        return 0
    if source[i] == ",":
        return 1
    if not _IDENT_CHARS.match(source[i]) or (i and _IDENT_CHARS.match(source[i - 1])):
        return 0
    j, words = i, 0
    while j < len(source):
        k = j
        while k < len(source) and _IDENT_CHARS.match(source[k]):
            k += 1
        word = source[j:k].lower()
        if word == "join":
            return k - i                       # consume through JOIN itself
        if word not in _JOIN_MODIFIERS or words > 3:
            return 0
        words += 1
        j = _skip_ws_comments(source, k, rules)
        if j == k:                             # no separator after the word
            return 0
    return 0


def _comma_split(source: str, i: int, depth: int, rules: ScanRules) -> int:
    """Length of the separator at `i`, or 0. Commas separate select items."""
    return 1 if depth == 0 and source[i] == "," else 0


class _BooleanSplit:
    """`AND` / `OR` at depth 0, as whole words, except the `AND` between a
    `BETWEEN`'s bounds: that one is part of its condition, not a boundary of it.
    One instance reads one clause, left to right."""

    def __init__(self) -> None:
        self.bounds = 0           # BETWEENs whose `AND` has not come yet

    def __call__(self, source: str, i: int, depth: int, rules: ScanRules) -> int:
        if depth or not _IDENT_CHARS.match(source[i]):
            return 0
        if i and _IDENT_CHARS.match(source[i - 1]):
            return 0
        if _word_at(source, i, "between"):
            self.bounds += 1
        elif _word_at(source, i, "and") and self.bounds:
            self.bounds -= 1
        else:
            for word in ("and", "or"):
                if _word_at(source, i, word):
                    return len(word)
        return 0


def _advance(source: str, i: int, rules: ScanRules) -> int:
    """Step past whatever token starts at `i`, skipping over strings, quoted
    identifiers, comments and dollar-quoted bodies as single units."""
    end = regions(source, rules).get(i)
    return i + 1 if end is None else end


def _slots_from(source, list_start, separator, rules):
    """Split `source[list_start:]` on `separator` until the first depth-0 clause
    keyword (or `;`/end), returning one (start, end) range per slot."""
    n = len(source)
    i = list_start
    depth = 0
    cuts: list[tuple[int, int]] = []          # (separator start, separator end)
    list_end = n
    while i < n:
        ch = source[i]
        if ch == "(":
            depth += 1
            i += 1
            continue
        if ch == ")":
            depth -= 1
            i += 1
            continue
        if depth == 0 and (ch == ";" or (_IDENT_CHARS.match(ch)
                                         and _clause_word_at(source, i))):
            list_end = i
            break
        width = separator(source, i, depth, rules)
        if width:
            cuts.append((i, i + width))
            i += width
            continue
        nxt = _advance(source, i, rules)
        i = nxt if nxt > i else i + 1

    bounds = [list_start, *(end for _, end in cuts)]
    ends = [*(start for start, _ in cuts), list_end]
    return list(zip(bounds, ends, strict=False))


def _clause_word_at(source: str, i: int) -> bool:
    """True iff a `_CLAUSE_KEYWORDS` word begins at `i` (whole-word, and `i` is
    itself a word start: the caller only reaches here at a fresh identifier
    char, but guard the left boundary too)."""
    if i > 0 and _IDENT_CHARS.match(source[i - 1]):
        return False
    j = i
    while j < len(source) and _IDENT_CHARS.match(source[j]):
        j += 1
    return source[i:j].lower() in _CLAUSE_KEYWORDS


def _word_at(source: str, i: int, word: str) -> bool:
    seg = source[i:i + len(word)]
    if seg.lower() != word:
        return False
    after = i + len(word)
    return after >= len(source) or not _IDENT_CHARS.match(source[after])


def _slot_of(c: Comment, slots: list[tuple[int, int]]) -> int | None:
    for idx, (s, e) in enumerate(slots):
        if s <= c.start < e:
            return idx
    return None


def _only_trivia(source: str, lo: int, hi: int, comments: _Scanned,
                 also: str = "") -> bool:
    """True iff `source[lo:hi]` is only whitespace and (other) comment spans,
    and any of the characters in `also`."""
    i = lo
    k = max(bisect_right(comments, lo, key=_start) - 1, 0)    # `comments` is in source order
    while i < hi:
        while k < len(comments) and comments[k].end <= i:
            k += 1
        if k < len(comments) and comments[k].start <= i:
            k = comments.last_together[k]
            i = comments[k].end
            continue
        if not source[i].isspace() and source[i] not in also:
            return False
        i += 1
    return True


def _start(comment: Comment) -> int:
    return comment.start


@lru_cache(maxsize=64)      # each comment of a statement asks from the same place
def _skip_ws_comments(source: str, i: int, rules: ScanRules) -> int:
    n = len(source)
    while i < n:
        if source[i] in " \t\r\n":
            i += 1
        elif source.startswith(("--", "//", "/*"), i) and (end := regions(source, rules).get(i)):
            # A line comment's region stops at its newline, which the next
            # round skips as whitespace.
            i = end
        else:
            break
    return i
