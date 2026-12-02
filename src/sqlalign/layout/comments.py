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
idempotent placement: on a row of its own it re-parses as trailing the row
above, and would move on a second run.
"""
import re
from collections import Counter
from dataclasses import dataclass

from sqlglot import exp

from sqlalign.layout import Unsupported
from sqlalign.splitter import ScanRules, _region_end, scan_rules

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

    Regions are the splitter's (`_region_end`, under the dialect's `rules`), so
    a `--` inside a string, a quoted identifier or a dollar quote is not a
    comment here exactly when it is not one there.
    """
    out: list[Comment] = []
    i, n = 0, len(text)
    while i < n:
        end = _region_end(text, i, rules)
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
    if not attached:
        return

    rules = scan_rules(dialect)
    scanned = scan_comments(source, rules)
    # Cross-check against sqlglot: the scanned inner texts and the attached texts
    # must be the same multiset. A mismatch means a comment sits somewhere the
    # scan and sqlglot disagree about (or one dropped it): decline rather than
    # risk a wrong reproduction.
    if Counter(c.text for c in scanned) != Counter(attached):
        raise Unsupported("comment recovery mismatch")

    spans = _query_spans(node, source, rules)
    if spans is None:
        raise Unsupported("comments outside a plain SELECT")
    for c in scanned:
        if not any(lo <= c.start and c.end <= hi for _select, lo, hi in spans):
            raise Unsupported("comment outside a modelled clause")
    for select, lo, hi in spans:
        _attach(select, source[lo:hi], rules)
    for n in node.walk():
        n.comments = None


def _attach(select: exp.Select, source: str, rules: ScanRules) -> None:
    """Annotate `select`'s rows with the comments in `source`, its own text."""
    scanned = scan_comments(source, rules)
    if not scanned:
        return
    groups = _comment_groups(select, source, rules)

    lead: dict[int, str] = {}
    trail: dict[int, str] = {}
    for c in scanned:
        slots, targets, label = _group_of(c, groups)
        if slots is None:
            raise Unsupported("comment outside a modelled clause")
        idx = _slot_of(c, slots)
        before = _only_trivia(source, slots[idx][0], c.start, scanned)
        after = _only_trivia(source, c.end, slots[idx][1], scanned)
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
        for i, target in enumerate(targets):
            if (label, i) in lead:
                target.meta["sqlalign_lead"] = lead[(label, i)]
            if (label, i) in trail:
                target.meta["sqlalign_trail"] = trail[(label, i)]


def _query_spans(node, source: str, rules: ScanRules):
    """`[(select, start, end)]`: each SELECT the layout owns in `node` and the
    span of `source` that is its text, or None when the statement is not one
    this engine models (a VALUES insert, a set operation, a WITH on an INSERT)."""
    if isinstance(node, exp.Select):
        return _select_spans(node, source, 0, len(source), rules)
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
        return _select_spans(query, source, start, len(source), rules)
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
            groups.append((slots, terms, arg))

    # FROM is one row per table reference, split on commas and on the START of a
    # join clause: at `LEFT`, not at `JOIN`, so a comment written before
    # `LEFT JOIN` stays with the row above it rather than jumping a line.
    refs = _from_refs(node)
    # With a LATERAL VIEW the FROM text runs on past the last join, and a
    # comment at the end of a LATERAL VIEW line would read as trailing the last
    # table: no FROM rows are offered, so such a comment declines.
    if refs and not node.args.get("laterals"):
        slots = _from_slots(source, rules)
        if len(slots) == len(refs):
            groups.append((slots, refs, "from"))
    return groups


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
    end = _region_end(source, i, rules)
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
        elif source.startswith(("--", "//", "/*"), i) and (end := _region_end(source, i, rules)):
            # A line comment's region stops at its newline, which the next
            # round skips as whitespace.
            i = end
        else:
            break
    return i
