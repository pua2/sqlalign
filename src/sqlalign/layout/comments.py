"""Faithful comment engine.

sqlglot's AST is lossy for comments: it discards the `--` vs `/* */` **style**,
strips the delimiters from the text, and attaches every comment to a node by raw
source *proximity* rather than authorial position (#12's `/* legacy field … */`
binds to `signup_date` but authorially leads `ltv`). The safety net cannot catch
any of this: `ast_equal` excludes comments (formatter.py `_normalize` sets
`comments=None`) — so a dropped, restyled, or relocated comment is INVISIBLE to
it and the golden byte-comparison is the only guard. This engine therefore
reproduces comments faithfully or DECLINES (`Unsupported` → byte-identical
passthrough); it never emits a best-effort comment.

`process(node, source, dialect)` runs once, before layout, as a pre-pass over the
parsed statement:

1. **Style/text recovery**: `scan_comments` re-scans the RAW statement (a
   comment/string/dollar-quote-aware scanner mirroring splitter.py) for every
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

`formatter.comment_placement` is the other half: it records, per comment, whether
it was own-line and which token follows an own-line one, so output that changes
either is refused whatever produced it.
"""
import re
from collections import Counter
from dataclasses import dataclass

from sqlglot import exp

from sqlalign.layout import Unsupported
from sqlalign.splitter import ScanRules, regions, scan_rules

_IDENT_CHARS = re.compile(r"[A-Za-z0-9_]")

# SELECT-list terminators: the first depth-0 occurrence of any of these (as a
# whole word) ends the select list. Bounds the last item's slot so a comment in
# a following clause is correctly seen as OUTSIDE the select list.
_CLAUSE_KEYWORDS = frozenset({
    "from", "where", "group", "having", "order", "limit", "offset", "window",
    "union", "intersect", "except", "fetch", "into", "qualify", "for",
})


@dataclass(frozen=True)
class Comment:
    style: str      # "line" (`--`) | "block" (`/* */`)
    text: str       # inner text, delimiters stripped (matches sqlglot's node.comments)
    verbatim: str   # exact source form, e.g. "-- rounded for reporting"
    start: int      # source offset of the first delimiter char
    end: int        # source offset one past the comment


def scan_comments(text: str, rules: ScanRules) -> list[Comment]:
    """Every comment token in `text`, in source order, with style/text/verbatim.

    Regions are the splitter's (`regions`, under the dialect's `rules`), so
    a `--` inside a string, a quoted identifier or a dollar quote is not a
    comment here exactly when it is not one there.
    """
    out: list[Comment] = []
    opaque = regions(text, rules)
    i, n = 0, len(text)
    while i < n:
        end = opaque.get(i)
        if end is None:
            i += 1
            continue
        # `//` opens a region only in a dialect whose tokenizer has it.
        if text.startswith(("--", "//"), i):
            out.append(Comment("line", text[i + 2:end], text[i:end], i, end))
        elif text.startswith("/*", i):
            out.append(Comment("block", text[i + 2:end - 2], text[i:end], i, end))
        i = end
    return out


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
    attached = [c for n in node.walk() if n.comments for c in n.comments]
    if not attached and not ("--" in source or "/*" in source or "//" in source):
        return

    rules = scan_rules(dialect)
    scanned = scan_comments(source, rules)
    if not scanned and not attached:
        return
    # Cross-check against sqlglot: the scanned inner texts and the attached texts
    # must be the same multiset. A mismatch means a comment sits somewhere the
    # scan and sqlglot disagree about (or one dropped it): decline rather than
    # risk a wrong reproduction.
    if Counter(c.text for c in scanned) != Counter(attached):
        _check_dropped(scanned, attached, source, rules)

    found = _query_spans(node, source, rules)
    if found is None:
        raise Unsupported("comments outside a plain SELECT")
    spans, head_end = found
    for c in scanned:
        if c.end <= head_end:
            _attach_head(node.expression, c, source, head_end, scanned)
        elif not any(lo <= c.start and c.end <= hi for _select, lo, hi in spans):
            raise Unsupported("comment outside a modelled clause")
    for select, lo, hi in spans:
        _attach(select, source, lo, hi, rules)
    for n in node.walk():
        n.comments = None


# The words sqlglot's parser consumes a comment into without keeping it: a
# comment written before one of these is in the token stream but on no node.
_DROPPING_KEYWORDS = frozenset({"when", "else", "end", "set", "select", "with"})


def _check_dropped(scanned, attached, source, rules) -> None:
    """Accept scanned comments sqlglot did not attach, when each sits right
    before a keyword it is known to drop them at (`CASE ... -- c WHEN`).

    The scan sees every comment, so those are still reproduced faithfully (the
    CASE layout places them, or the statement declines). Anything else the two
    disagree about is a position this engine cannot vouch for.
    """
    extra = Counter(c.text for c in scanned) - Counter(attached)
    if Counter(attached) - Counter(c.text for c in scanned):
        raise Unsupported("comment recovery mismatch")
    for c in scanned:
        if c.text in extra:
            i = _skip_ws_comments(source, c.end, rules)
            word = re.match(r"\w*", source[i:]).group().lower()
            if word not in _DROPPING_KEYWORDS:
                raise Unsupported("comment recovery mismatch")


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
    words = [(line + m.start(), m.group())
             for m in _WORD_OR_PUNCT.finditer(text[line:start])]
    if any(w.casefold() not in _LEADING_WORDS for _, w in words):
        return None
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


def placements(text: str, rules: ScanRules) -> list[tuple[str, bool, tuple[str, int] | None, bool]]:
    """`(text, leads, subject)` for every comment in `text`, in order.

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
    comments = scan_comments(text, rules)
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

    def first_after(pos: int):
        n = next((n for n, t in enumerate(tokens) if t[0] >= pos), len(tokens))
        while n < len(tokens) and tokens[n][2] in _SKIPPED:
            n += 1
        return keys[n] if n < len(tokens) else None

    out = []
    for c in comments:
        prefix = leading_prefix(text, c.start, c.end)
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
            before = next((n for n in range(len(tokens) - 1, -1, -1)
                           if tokens[n][1] <= c.start), None)
            if before is not None and tokens[before][2] in _CLAUSE_OPENERS:
                after_kw = True
                if not prefix:
                    # `GROUP BY` / `ORDER BY` are named by their first word.
                    subject = (keys[before - 1] if tokens[before][2] == "by" and before
                               else keys[before])
        else:
            n = next((n for n in range(len(tokens) - 1, -1, -1)
                      if tokens[n][1] <= c.start and tokens[n][2] not in _SKIPPED), None)
            subject = keys[n] if n is not None else None
        out.append((c.text.strip(), prefix is not None, subject, after_kw))
    return out


# The clauses an own-line comment can sit directly above, by the word that opens
# them, and the label of the group that lays the clause out.
_CLAUSE_GROUPS = {"from": "from", "where": "where", "having": "having",
                  "qualify": "qualify", "group": "group", "order": "order"}


def _own_line_home(source, slots, idx, label, groups, before, after, statement_end,
                   own):
    """Where a comment that leads the code after it goes: `(label, row index)` of
    the row it precedes, or None for the end of the statement. `own` is whether
    it has its line to itself. Raises `Unsupported` where the layout has no row
    to put it above."""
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
        if statement_end:
            return None
        raise Unsupported("own-line comment at the end of a CTE body")
    if source[stop] == ";":
        raise Unsupported("own-line comment before the statement terminator")
    word = re.match(r"\w*", source[stop:]).group().lower()
    wanted = _CLAUSE_GROUPS.get(word)
    if any(lab == wanted for _slots, _targets, lab in groups):
        return wanted, 0
    raise Unsupported(f"own-line comment before {word.upper()}")


def _attach(select: exp.Select, source: str, lo: int, hi: int, rules: ScanRules) -> None:
    """Annotate `select`'s rows with the comments in `source[lo:hi]`, its own
    text. Whether a comment has its line to itself is read off the whole
    `source`, so a span cut mid-line cannot make a comment look like it does."""
    full, source = source, source[lo:hi]
    scanned = scan_comments(source, rules)
    if not scanned:
        return
    groups = _comment_groups(select, source, rules)

    lead: dict[int, str] = {}
    trail: dict[int, str] = {}
    above: dict[tuple[str, int], list[str]] = {}
    below: list[str] = []
    opening: list[str] = []
    for c in scanned:
        slots, targets, label = _group_of(c, groups)
        prefix = leading_prefix(full, lo + c.start, lo + c.end)
        if slots is None:
            # Before the SELECT keyword (the first line of a CTE body): it
            # leads the query, so it goes above the first row.
            opens = _clause_open(select, source, rules)
            if (prefix == [] and opens is not None and c.end <= opens[0]
                    and _only_trivia(source, c.end, opens[0], scanned)
                    and any(lab == opens[1] for _s, _t, lab in groups)):
                opening.append(c.verbatim)
                continue
            raise Unsupported("comment outside a modelled clause")
        if targets is None:
            raise Unsupported("comment in a GROUP BY the parser reordered")
        idx = _slot_of(c, slots)
        before = _only_trivia(source, slots[idx][0], c.start, scanned)
        after = _only_trivia(source, c.end, slots[idx][1], scanned)
        ends_line = _ends_line(full, lo + c.end)
        if (prefix is None and idx > 0 and before and ends_line
                and _follows_separator(source, slots[idx][0])
                and "\n" not in source[slots[idx][0]:c.start]):
            # `a, /* about a */` with the next item on the next line: written on
            # the line of `a`, after its comma, it is about `a`. The trailing
            # comma and boolean presets print exactly this, so reading it as
            # leading `b` moved it on the second pass.
            idx -= 1
            before, after = False, True
        if prefix is None and idx == 0 and before and ends_line:
            # Right after the clause keyword with the first item on the next
            # line (`... FROM t WHERE -- c`): the same comment `WHERE` followed
            # by a line break would be, so it heads the first row as that one
            # does, and a second pass reads what the first printed.
            prefix = [(0, "")]
        if not before and not after:
            _guard_after_distinct(source, slots[idx], label, idx, prefix, c, scanned)
            _case_branch_comment(targets[idx], source, slots[idx], c, scanned, rules,
                                 full, lo)
            continue
        if prefix is not None:
            home = _own_line_home(source, slots, idx, label, groups, before, after,
                                  hi == len(full), prefix == [])
            if home is None:
                below.append(c.verbatim)
            else:
                above.setdefault(home, []).append(c.verbatim)
            continue
        # A Seg carrying a newline would corrupt align.py's column math, but
        # only where the comment sits inside a row's content. Both placements
        # this engine produces put it at the end of a row, after every segment
        # in an alignment column, so nothing measurable follows the newline.
        key = (label, idx)
        if before:
            if key in lead:
                raise Unsupported("comment: multiple leading comments")
            lead[key] = c.verbatim
        elif after:
            if key in trail:
                raise Unsupported("comment: multiple trailing comments")
            trail[key] = c.verbatim
        else:
            raise Unsupported("comment buried in expression")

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


def _guard_after_distinct(source, slot, label, idx, prefix, c, scanned) -> None:
    """A comment between `DISTINCT` and the first item has no row: the keyword
    shares the SELECT row, so there is nowhere above the item to print it."""
    if label != "select" or idx != 0 or prefix is None:
        return
    m = re.match(r"\s*(distinct|all)\b", source[slot[0]:c.start], re.IGNORECASE)
    if m and _only_trivia(source, slot[0] + m.end(), c.start, scanned):
        raise Unsupported("comment after DISTINCT")


def _case_branch_comment(item, source, slot, c, scanned, rules, full, lo) -> None:
    """Record a comment buried in a select item on its CASE branch's row, or
    decline: it sits between things the layout renders as one segment."""
    home = _case_home(item, source, slot, c, scanned, rules, full, lo)
    if home is None:
        raise Unsupported("comment buried in expression")
    kind, where = home
    case = item.this if isinstance(item, exp.Alias) else item
    note = case.meta.setdefault("sqlalign_case", {"above": {}, "trail": {}})
    if kind == "trail":
        if where in note["trail"]:
            raise Unsupported("comment: multiple trailing comments")
        note["trail"][where] = c.verbatim
    else:
        note["above"].setdefault(where, []).append(c.verbatim)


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


def _case_words(source, slot, rules) -> list[tuple[int, str]]:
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
    return out


def _query_spans(node, source: str, rules: ScanRules):
    """`([(select, start, end)], head_end)`: each SELECT (or UPDATE / DELETE)
    the layout owns in `node` with the span of `source` that is its text, and
    where an INSERT's or CREATE ... AS's head ends and its query begins (0
    elsewhere). None when the statement is not one this engine models (a VALUES
    insert, a set operation, a WITH on an INSERT)."""
    if isinstance(node, exp.Select):
        spans = _select_spans(node, source, 0, len(source), rules)
        return None if spans is None else (spans, 0)
    if isinstance(node, (exp.Update, exp.Delete)):
        # `RETURNING` follows the last row of its clause inside the same span,
        # so a comment at its end would be taken for that row's.
        if node.args.get("returning") or node.args.get("with_"):
            return None
        return [(node, 0, len(source))], 0
    if isinstance(node, (exp.Insert, exp.Create)):
        query = node.expression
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
        spans = _select_spans(query, source, start, len(source), rules)
        return None if spans is None else (spans, start)
    return None


def _select_spans(select, source, start, end, rules):
    """The spans of `select` and each of its CTE bodies within
    `source[start:end]`, which begins at its WITH or SELECT."""
    with_ = select.args.get("with_")
    if with_ is None:
        return [(select, start, end)]
    spans = []
    i = start
    for cte in with_.expressions:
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
        spans.append((body, open_ + 1, close))
        i = close + 1
    main = _depth0_word(source, i, end, ("select",), rules)
    if main is None:
        return None
    spans.append((select, main, end))
    return spans


def _depth0_word(source, i, end, words, rules):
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
    return _slots_from(source, i + len("select"), _comma_split, rules)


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
    return [] if i is None else _slots_from(source, i + len(keyword), _boolean_split, rules)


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


def _boolean_split(source: str, i: int, depth: int, rules: ScanRules) -> int:
    """`AND` / `OR` at depth 0, as whole words."""
    if depth or not _IDENT_CHARS.match(source[i]):
        return 0
    if i and _IDENT_CHARS.match(source[i - 1]):
        return 0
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


def _only_trivia(source: str, lo: int, hi: int, comments: list[Comment]) -> bool:
    """True iff `source[lo:hi]` is only whitespace and (other) comment spans."""
    i = lo
    while i < hi:
        inside = next((c for c in comments if c.start <= i < c.end), None)
        if inside is not None:
            i = inside.end
            continue
        if not source[i].isspace():
            return False
        i += 1
    return True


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
