"""Clauses sqlglot cannot parse, carried as written around a laid-out core.

Some statements fail to parse (or fall back to an opaque `Command`) only
because of one clause the layout has nothing to say about: a Postgres table's
`TABLESPACE`, a T-SQL `UPDATE TOP (n)`. Each is taken out of the statement, the
rest is formatted as a statement of its own, with every safety check that
implies, and the clause goes back where it was, its keywords cased and the rest
as written.

This runs only after the ordinary path has declined, so a statement sqlglot
does parse is never touched by it. The assembled statement must tokenize to
the very tokens the source did, in the same order, or the original decline
stands: the clause is carried, never reinterpreted.
"""
import re
from collections.abc import Callable
from typing import NamedTuple

from sqlglot import exp
from sqlglot.errors import TokenError

from sqlalign import keywordvalues, sqlcache
from sqlalign.scan import scan_rules, split_prefix, split_trailing_comment

_CONTENT = frozenset(("IDENTIFIER", "STRING", "NATIONAL_STRING", "NUMBER", "PARAMETER"))
_PLACEHOLDER = "sqlalign_qualified_index_name"
_CLAUSE_WORDS = frozenset(("WITH", "NO", "DATA", "TABLESPACE", "TOP", "PERCENT", "OUTPUT", "INTO",
                           "ON", "COMMIT", "DROP", "DELETE", "PRESERVE", "ROWS", "NONATOMIC"))
_SKIPPED = frozenset(("OR", "REPLACE", "GLOBAL", "LOCAL", "TEMP", "TEMPORARY", "UNLOGGED",
                      "MATERIALIZED", "UNIQUE"))


class _Core(NamedTuple):
    """The statement without its clauses: `text` to format, and the clauses to
    put back, `head` between the name and `AS`, `tail` after everything."""

    text: str
    head: tuple[str, ...] = ()
    tail: tuple[str, ...] = ()
    stand_ins: tuple[tuple[str, str], ...] = ()     # (pattern of the stand-in, what it stood for)
    verb_clause: str | None = None                  # goes after the statement's first word
    own_line: str | None = None                     # goes on a line after the first
    whole: str | None = None                        # the statement itself, laid out by hand
    marks: tuple[int, ...] = ()                     # offsets in the body of the words cased by hand
    cut: tuple[tuple[int, int], ...] | None = None  # the spans of the body `text` leaves out


def _tokens(text: str, dialect: str):
    return sqlcache.tokens(text, dialect)


def _is_name(toks, k: int) -> bool:
    """Whether the word at `toks[k]` is a name: part of a dotted name, or the
    name a `TABLESPACE` takes. A name keeps its spelling whatever it spells."""
    kinds = [toks[j].token_type.name if 0 <= j < len(toks) else "" for j in (k - 1, k + 1)]
    after = toks[k - 1].text.upper() if k else ""
    return "DOT" in kinds or after == "TABLESPACE"


def _words(text: str, dialect: str) -> list[tuple[str, str, str]]:
    """The statement's tokens, for comparing a statement with its assembled
    form: a keyword by its upper-case spelling (the layout changes its case),
    a name or literal exactly as written, quotes and prefixes included, and the
    whitespace that changes how the text reads (see `sqlcache.stream`). Words that
    are no keyword token of their own (`NO`, `DATA`, `OUTPUT`) are keywords only
    where they are no name."""
    # A `$$` body is laid out by its own checks (`plpgsql`), so here it is one word.
    return [(kind, "$$" if kind == "HEREDOC_STRING" else shown, gap)
            for kind, shown, gap in sqlcache.stream(text, dialect, _is_keyword)]


def _is_keyword(toks, k: int) -> bool:
    kind = toks[k].token_type.name
    if kind in _CONTENT:
        return False
    if kind != "VAR":
        return True
    if k + 1 < len(toks) and toks[k + 1].token_type.name == "L_PAREN":
        return True                       # a function the layout cases: `count(*)`
    if any(t.text.upper() == "OUTPUT" for t in toks[:k]) and _output_value(
            toks, k, _OUTPUT_WORDS):
        return True                       # `OUTPUT inserted.id`
    return ((toks[k].text.upper() in _GRAMMAR and not _is_name(toks, k))
            or _is_with_option(toks, k) or _is_next_value(toks, k) or _is_max_size(toks, k))


def _is_max_size(toks, k: int) -> bool:
    """Whether `toks[k]` is the `MAX` of a sized type, `[varbinary](max)`."""
    return (toks[k].text.upper() == "MAX" and 1 < k < len(toks) - 1
            and toks[k - 1].token_type.name == "L_PAREN"
            and toks[k + 1].token_type.name == "R_PAREN"
            and toks[k - 2].text.upper() in ("VARCHAR", "NVARCHAR", "VARBINARY"))


def _is_next_value(toks, k: int) -> bool:
    """Whether `toks[k]` is the `NEXT` or the `VALUE` of `NEXT VALUE FOR sequence`, a default's
    source of values: `value` alone is as likely a column (`... FOR value`)."""
    if toks[k].token_type.name in _CONTENT:
        return False
    texts = [t.text.upper() for t in toks]
    return any(texts[at:at + 3] == ["NEXT", "VALUE", "FOR"] for at in range(max(k - 2, 0), k + 1))


def _is_with_option(toks, k: int) -> bool:
    """Whether `toks[k]` is an option of a `WITH (a = b, ...)` group, or the word its value
    takes, that is a keyword (`sqlalign.keywordvalues`)."""
    word = toks[k].text.upper()
    if toks[k].token_type.name in _CONTENT:
        return False
    name = None
    if word in keywordvalues.WITH_OPTIONS:
        name = k
    elif word in keywordvalues.WITH_VALUES and k >= 2 and toks[k - 1].token_type.name == "EQ" \
            and toks[k - 2].text.upper() in keywordvalues.WITH_OPTIONS:
        name = k - 2
    if name is None:
        return False
    depth = 0
    for j in range(name - 1, -1, -1):
        kind = toks[j].token_type.name
        if kind == "R_PAREN":
            depth += 1
        elif kind == "L_PAREN":
            if depth == 0:
                return j > 0 and toks[j - 1].text.upper() == "WITH"
            depth -= 1
    return False


def _group_end(toks, i: int) -> int | None:
    """The index of the `)` closing the `(` at `toks[i]`."""
    depth = 0
    for k in range(i, len(toks)):
        if toks[k].token_type.name == "L_PAREN":
            depth += 1
        elif toks[k].token_type.name == "R_PAREN":
            depth -= 1
            if depth == 0:
                return k
    return None


def _name_end(toks, i: int) -> int | None:
    """The index after a dotted name starting at `toks[i]`."""
    while i < len(toks):
        if toks[i].token_type.name in ("L_PAREN", "SEMICOLON", "DOT"):
            return None
        i += 1
        if i < len(toks) and toks[i].token_type.name == "DOT":
            i += 1
            continue
        return i
    return None


def _clauses(toks, lo: int, hi: int) -> list[tuple[int, int]] | None:
    """`toks[lo:hi]` as a run of `WITH (...)`, `TABLESPACE name` and `ON COMMIT
    {DROP | DELETE ROWS | PRESERVE ROWS}` clauses, each as its (first, last) token
    index; None if it is anything else."""
    found, i = [], lo
    while i < hi:
        word = toks[i].text.upper()
        if word == "WITH" and i + 1 < hi and toks[i + 1].token_type.name == "L_PAREN":
            end = _group_end(toks, i + 1)
        elif word == "TABLESPACE" and i + 1 < hi:
            end = i + 1
        elif word == "ON" and i + 2 < hi and toks[i + 1].text.upper() == "COMMIT":
            action = toks[i + 2].text.upper()
            if action == "DROP":
                end = i + 2
            elif (action in ("DELETE", "PRESERVE") and i + 3 < hi
                    and toks[i + 3].text.upper() == "ROWS"):
                end = i + 3
            else:
                return None
        else:
            return None
        if end is None or end >= hi:
            return None
        found.append((i, end))
        i = end + 1
    return found


def _all_in(text: str, words: frozenset[str]) -> bool:
    """Whether every word of the token `text` is in `words`: `FOREIGN KEY` is one token."""
    return all(word in words for word in text.upper().split())


def _output_value(toks, k: int, words: frozenset[str]) -> bool:
    """`inserted` in `OUTPUT inserted.id` and `$action`: keywords of the clause."""
    if words is not _OUTPUT_WORDS:
        return False
    text = toks[k].text.upper()
    if text == "$ACTION":
        return True
    return (text in keywordvalues.PSEUDO_TABLES and k + 1 < len(toks)
            and toks[k + 1].token_type.name == "DOT"
            and not (k and toks[k - 1].token_type.name == "DOT"))


def _written(body: str, toks, first: int, last: int, fold: Callable[[str], str],
             words: frozenset[str] = _CLAUSE_WORDS, marks: list[int] | None = None) -> str:
    """The clause as written, its keywords (outside any parentheses) cased; `marks`
    collects where, in the body, each one stands."""
    out, depth, prev = [], 0, None
    for k in range(first, last + 1):
        t = toks[k]
        if prev is not None:
            gap = body[prev.end + 1:t.start]
            out.append(gap if depth or gap.strip() else " " if gap else "")
        kind = t.token_type.name
        if kind == "R_PAREN":
            depth -= 1
        keyword = (depth == 0 and kind not in _CONTENT and _all_in(t.text, words)
                   and not _is_name(toks, k)) or _output_value(toks, k, words)
        if words is _ALTER_WORDS and depth > 0:
            # a key's `ASC`, and the options of `WITH (...)`
            keyword = keyword or kind in ("ASC", "DESC") or _is_with_option(toks, k)
        keyword = keyword or (words is _ALTER_WORDS and _is_next_value(toks, k))
        out.append(fold(t.text) if keyword else body[t.start:t.end + 1])
        if keyword and marks is not None:
            marks.append(t.start)
        if kind == "L_PAREN":
            depth += 1
        prev = t
    return "".join(out)


def _postgres_core(body: str, dialect: str, fold: Callable[[str], str]) -> _Core | None:
    toks = [t for t in _tokens(body, dialect) if t.token_type.name != "SEMICOLON"]
    if not toks or toks[0].text.upper() != "CREATE":
        return None
    i = 1
    while i < len(toks) and toks[i].text.upper() in _SKIPPED:
        i += 1
    if i >= len(toks):
        return None
    kind = toks[i].text.upper()
    i += 1
    if kind == "INDEX":
        return _qualified_index(body, toks, i)
    if kind not in ("TABLE", "VIEW"):
        return None
    if [t.text.upper() for t in toks[i:i + 3]] == ["IF", "NOT", "EXISTS"]:
        i += 3
    i = _name_end(toks, i)
    if i is None:
        return None
    if i < len(toks) and toks[i].token_type.name == "L_PAREN":
        i = (_group_end(toks, i) or len(toks)) + 1
    as_at = next((k for k in range(i, len(toks)) if toks[k].token_type.name == "ALIAS"), None)
    head_runs = _clauses(toks, i, as_at if as_at is not None else len(toks))
    if head_runs is None:
        return None
    end = len(toks)
    tail = ""
    marks: list[int] = []
    cuts: list[tuple[int, int]] = []
    if as_at is not None:
        # `WITH [NO] DATA` closes the query, which may itself end in anything.
        words = [t.text.upper() for t in toks[-3:]]
        cut = 3 if words == ["WITH", "NO", "DATA"] else 2 if words[1:] == ["WITH", "DATA"] else 0
        if cut:
            end = len(toks) - cut
            tail = _written(body, toks, end, len(toks) - 1, fold, marks=marks)
    if not head_runs and not tail:
        return None
    text = body
    if tail:
        text = text[:toks[end].start].rstrip()
        cuts.append((toks[end].start, len(body)))
    heads = tuple(_written(body, toks, a, b, fold, marks=marks) for a, b in head_runs)
    if head_runs and as_at is None:
        # Nothing to follow the name: these close the statement instead.
        cut_at = toks[head_runs[0][0]].start
        return _Core(body[:cut_at].rstrip(), (), heads, marks=tuple(marks),
                     cut=((cut_at, len(body)),))
    if head_runs:
        first, last = toks[head_runs[0][0]], toks[head_runs[-1][1]]
        text = text[:first.start].rstrip() + " " + text[last.end + 1:].lstrip()
        cuts.append((first.start, last.end + 1))
    return _Core(text, heads, (tail,) if tail else (), marks=tuple(marks), cut=tuple(cuts))


_MODES = frozenset(("IN", "OUT", "INOUT"))


def _redshift_core(body: str, dialect: str, fold: Callable[[str], str]) -> _Core | None:
    """`CREATE PROCEDURE p(name INOUT type) NONATOMIC AS $$ ... $$`: sqlglot reads a
    parameter's mode only in front of its name (`INOUT name type`, Postgres's order),
    and has no grammar for `NONATOMIC`. Each such parameter is laid out with its mode
    in front and put back as written; `NONATOMIC` takes the procedure's second line."""
    toks = [t for t in _tokens(body, dialect) if t.token_type.name != "SEMICOLON"]
    if not toks or toks[0].text.upper() != "CREATE":
        return None
    i = 1
    if [t.text.upper() for t in toks[i:i + 2]] == ["OR", "REPLACE"]:
        i += 2
    if i == len(toks) or toks[i].text.upper() not in ("PROCEDURE", "PROC"):
        return None
    opened = next((k for k in range(i, len(toks)) if toks[k].token_type.name == "L_PAREN"), None)
    closed = _group_end(toks, opened) if opened is not None else None
    if closed is None:
        return None
    edits: list[tuple[int, int, str]] = []          # (start, end, replacement) in the body
    stand_ins: list[tuple[str, str]] = []
    depth = 0
    for k in range(opened, closed):
        kind = toks[k].token_type.name
        depth += kind == "L_PAREN"
        depth -= kind == "R_PAREN"
        if (depth == 1 and toks[k - 1].token_type.name in ("L_PAREN", "COMMA")
                and k + 1 < closed and toks[k].text.upper() not in _MODES
                and toks[k + 1].text.upper() in _MODES):
            name, mode = toks[k], toks[k + 1]
            written = body[name.start:name.end + 1]          # a quoted name keeps its quotes
            edits.append((name.start, mode.end + 1, f"{mode.text} {written}"))
            stand_ins.append((rf"(?<![\w\"]){re.escape(mode.text.upper())}\s+"
                              rf"{re.escape(written)}(?![\w\"])", f"{written} {fold(mode.text)}"))
    nonatomic = (closed + 1 < len(toks) and toks[closed + 1].text.upper() == "NONATOMIC")
    if nonatomic:
        word = toks[closed + 1]
        edits.append((word.start, word.end + 1, ""))
    if not edits:
        return None
    text = body
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    return _Core(text, stand_ins=tuple(stand_ins), own_line=fold(toks[closed + 1].text)
                 if nonatomic else None)


_VERBS = ("UPDATE", "DELETE", "INSERT")
# The words of an `ALTER TABLE ... ADD <constraint>` that are grammar, not names.
_ALTER_WORDS = frozenset((
    "ALTER", "TABLE", "WITH", "CHECK", "NOCHECK", "ADD", "CONSTRAINT", "DEFAULT", "FOR",
    "PRIMARY", "KEY", "FOREIGN", "REFERENCES", "UNIQUE", "CLUSTERED", "NONCLUSTERED", "ASC",
    "DESC", "ALL", "ON", "DELETE", "UPDATE", "CASCADE"))
_ALTER_ADDS = frozenset(("CONSTRAINT", "DEFAULT", "CHECK", "PRIMARY", "FOREIGN", "UNIQUE"))
_OUTPUT_ENDS = ("FROM", "WHERE", "OPTION")
_OUTPUT_WORDS = frozenset(("OUTPUT", "INTO"))
_TABLE_TAILS = frozenset(("TEXTIMAGE_ON", "FILESTREAM_ON"))
_GRAMMAR = (_CLAUSE_WORDS | _ALTER_WORDS | _SKIPPED | frozenset(_OUTPUT_ENDS)
            | frozenset(("IF", "CONCURRENTLY", "ONLY", "WITHOUT", "ZONE", "VARYING", "PRECISION",
                         "INOUT", "OUT", "NONATOMIC", "LANGUAGE", "STABLE", "IMMUTABLE",
                         "VOLATILE", "SECURITY", "DEFINER", "INVOKER"))
            | _TABLE_TAILS)
_INSERT_EXEC = re.compile(
    r"(?P<insert>INSERT)(?:\s+(?P<into>INTO))?\s+(?P<target>[^\s(]+)\s*(?P<columns>\([^)]*\))?"
    r"\s*(?P<exec>EXEC(?:UTE)?\b.*)", re.IGNORECASE | re.DOTALL)


def _tsql_core(body: str, dialect: str, fold: Callable[[str], str]) -> _Core | None:
    toks = [t for t in _tokens(body, dialect) if t.token_type.name != "SEMICOLON"]
    if toks and toks[0].text.upper() == "ALTER":
        return _alter_constraint(body, toks, fold)
    if toks and toks[0].text.upper() == "CREATE":
        return _create_table(body, toks, dialect, fold)
    if len(toks) < 3 or toks[0].text.upper() not in _VERBS:
        return None
    verb = toks[0].text.upper()
    if verb == "INSERT":
        return _insert_exec(body, fold)
    if toks[1].text.upper() == "TOP" and toks[2].token_type.name == "L_PAREN":
        end = _group_end(toks, 2)
        if end is None:
            return None
        if end + 1 < len(toks) and toks[end + 1].text.upper() == "PERCENT":
            end += 1
        marks: list[int] = []
        clause = _written(body, toks, 1, end, fold, marks=marks)
        text = body[:toks[1].start].rstrip() + " " + body[toks[end].end + 1:].lstrip()
        return _Core(text, verb_clause=clause, marks=tuple(marks),
                     cut=((toks[1].start, toks[end].end + 1),))
    if verb == "DELETE":
        return _output_clause(body, toks, fold)
    return None


def _create_table(body: str, toks, dialect: str, fold: Callable[[str], str]) -> _Core | None:
    """`CREATE TABLE`, which sqlglot reads as an opaque command when it ends in
    `TEXTIMAGE_ON fg` or `FILESTREAM_ON fg` (the table is laid out without them, they
    close it as written) or holds an unnamed key (`_unnamed_keys`)."""
    tails = next((i for i, t in enumerate(toks) if t.text.upper() in _TABLE_TAILS), None)
    if (tails is None or [t.text.upper() for t in toks[:2]] != ["CREATE", "TABLE"]
            or (len(toks) - tails) % 2
            or any(toks[i].text.upper() not in _TABLE_TAILS for i in range(tails, len(toks), 2))):
        return _unnamed_keys(body, toks)
    marks: list[int] = []
    clauses = tuple(_written(body, toks, i, i + 1, fold, _TABLE_TAILS, marks)
                    for i in range(tails, len(toks), 2))
    text = body[:toks[tails].start].rstrip()
    try:
        inner = _unnamed_keys(text, [t for t in _tokens(text, dialect)
                                     if t.token_type.name != "SEMICOLON"])
    except TokenError:
        return None
    return (inner or _Core(text, cut=((toks[tails].start, len(body)),)))._replace(
        tail=clauses, marks=tuple(marks))


def _unnamed_keys(body: str, toks) -> _Core | None:
    """`CREATE TABLE t (..., PRIMARY KEY CLUSTERED (id))`: sqlglot reads a table
    key only after `CONSTRAINT name`. Each unnamed one is given a name while the
    table is laid out, and loses it again afterwards."""
    if [t.text.upper() for t in toks[:2]] != ["CREATE", "TABLE"]:
        return None
    opened = next((i for i, t in enumerate(toks) if t.token_type.name == "L_PAREN"), None)
    if opened is None:
        return None
    closed = _group_end(toks, opened)
    edits, depth = [], 0
    for i in range(opened, closed if closed is not None else len(toks)):
        kind = toks[i].token_type.name
        depth += kind == "L_PAREN"
        depth -= kind == "R_PAREN"
        if (depth == 1 and toks[i].text.upper() in ("PRIMARY KEY", "UNIQUE")
                and toks[i - 1].token_type.name in ("L_PAREN", "COMMA")
                and i + 1 < len(toks)
                and toks[i + 1].text.upper() in ("CLUSTERED", "NONCLUSTERED")):
            edits.append(toks[i].start)
    if not edits:
        return None
    text, stand_ins = body, []
    for n, at in reversed(list(enumerate(edits, 1))):
        name = f"zk{n}"
        text = text[:at] + f"CONSTRAINT {name} " + text[at:]
        stand_ins.append((rf"CONSTRAINT\s+{name}\s+", ""))
    return _Core(text, stand_ins=tuple(stand_ins))


def _alter_constraint(body: str, toks, fold: Callable[[str], str]) -> _Core | None:
    """The constraint forms SSMS scripts after a table, which sqlglot reads as an
    opaque command: `ADD DEFAULT (...) FOR c`, `WITH CHECK ADD CONSTRAINT ...`,
    `CHECK CONSTRAINT c`. One line, its keywords cased, the rest as written."""
    if len(toks) < 4 or toks[1].text.upper() != "TABLE":
        return None
    i = _name_end(toks, 2)
    if i is None or i >= len(toks):
        return None
    words = [t.text.upper() for t in toks[i:i + 3]]
    if words[:1] in (["CHECK"], ["NOCHECK"]):
        ok = words[1:2] == ["CONSTRAINT"]
    elif words[:1] == ["WITH"]:
        ok = words[1:2] in (["CHECK"], ["NOCHECK"]) and words[2:3] == ["ADD"]
    else:
        ok = words[:1] == ["ADD"] and len(toks) > i + 1 and toks[i + 1].text.upper() in _ALTER_ADDS
    if not ok:
        return None
    marks: list[int] = []
    return _Core("", whole=_written(body, toks, 0, len(toks) - 1, fold, _ALTER_WORDS, marks),
                 marks=tuple(marks))


def _output_clause(body: str, toks, fold: Callable[[str], str]) -> _Core | None:
    """`DELETE ... OUTPUT deleted.id [INTO @t]`, which sqlglot reads no further
    than the OUTPUT: the clause moves out while the rest is laid out."""
    at = next((i for i, t in enumerate(toks) if t.text.upper() == "OUTPUT"), None)
    if at is None:
        return None
    depth, end = 0, len(toks)
    for i in range(at + 1, len(toks)):
        kind = toks[i].token_type.name
        depth += kind == "L_PAREN"
        depth -= kind == "R_PAREN"
        if depth == 0 and toks[i].text.upper() in _OUTPUT_ENDS:
            end = i
            break
    marks: list[int] = []
    clause = _written(body, toks, at, end - 1, fold, _OUTPUT_WORDS, marks)
    stop = toks[end].start if end < len(toks) else len(body)
    text = body[:toks[at].start].rstrip() + " " + body[stop:].lstrip()
    return _Core(text.rstrip(), own_line=clause, marks=tuple(marks),
                 cut=((toks[at].start, stop),))


def _insert_exec(body: str, fold: Callable[[str], str]) -> _Core | None:
    """`INSERT INTO t [(cols)] EXEC proc ...`: the target on one line and the
    call, as written, on the next. There is no statement of ours to lay out."""
    found = _INSERT_EXEC.fullmatch(body)
    if found is None:
        return None
    head = " ".join(x for x in (fold("INSERT"), fold("INTO") if found["into"] else None,
                                found["target"], found["columns"]) if x)
    call = found["exec"]
    word = re.match(r"EXEC(?:UTE)?\b", call, re.IGNORECASE)
    marks = (found.start("insert"), *((found.start("into"),) if found["into"] else ()),
             *((found.start("exec"),) if word else ()))
    return _Core("", whole=f"{head}\n{fold(word[0])}{call[word.end():]}" if word
                 else f"{head}\n{call}", marks=marks)


def _qualified_index(body: str, toks, i: int) -> _Core | None:
    """`CREATE INDEX a.i ON ...`: Postgres names an index without a schema, so
    sqlglot declines the dotted name. It is swapped for a plain one while the
    rest is laid out, then put back."""
    if i < len(toks) and toks[i].text.upper() == "CONCURRENTLY":
        i += 1
    if [t.text.upper() for t in toks[i:i + 3]] == ["IF", "NOT", "EXISTS"]:
        i += 3
    end = _name_end(toks, i)
    if end is None or end - i < 3 or end >= len(toks) or toks[end].text.upper() != "ON":
        return None
    start, stop = toks[i].start, toks[end - 1].end + 1
    return _Core(body[:start] + _PLACEHOLDER + body[stop:], (), (),
                 ((re.escape(_PLACEHOLDER), body[start:stop]),))


def _assemble(formatted: str, prefix: str, core: _Core) -> str | None:
    """`formatted` (the core, laid out) with its clauses back in."""
    body = formatted.rstrip()
    trailing = formatted[len(body):]
    semicolon = body.endswith(";")
    if semicolon:
        body = body[:-1]
    for pattern, original in core.stand_ins:
        body, count = re.subn(pattern, lambda _, o=original: o, body, flags=re.IGNORECASE)
        if count != 1:
            return None
    lines = body.split("\n")
    if core.verb_clause or core.own_line:
        at = prefix.count("\n")
        if at >= len(lines):
            return None
        if core.verb_clause:
            lines[at] = re.sub(r"^(\s*\S+)", lambda m: m.group(1) + " " + core.verb_clause,
                               lines[at], count=1)
        else:
            lines.insert(at + 1, core.own_line)
    if core.head:
        at = prefix.count("\n")
        if at >= len(lines) or not re.search(r"\sAS$", lines[at], re.IGNORECASE):
            return None
        lines[at:at + 1] = [lines[at][:-2].rstrip(), *core.head, lines[at][-2:]]
    lines += core.tail
    return "\n".join(lines) + (";" if semicolon else "") + trailing


def _decompose(stmt: str, dialect: str, fold: Callable[[str], str]):
    """`stmt` cut into what `attempt` works on: its text without a trailing comment, its
    leading trivia, the body without its `;`, and the `_Core` (None when `stmt` has no
    carried clause). The cut is the same for the statement and for the guard that asks
    what the statement carries (`facts_for`)."""
    slash = scan_rules(dialect).slash_comment
    head, suffix = split_trailing_comment(stmt, dialect=dialect)
    prefix, rest = split_prefix(head, slash=slash)
    body = rest.rstrip()
    trailing = rest[len(body):]
    semicolon = ";" if body.endswith(";") else ""
    body = body[:len(body) - len(semicolon)].rstrip()
    try:
        cores = {"postgres": _postgres_core, "redshift": _redshift_core, "tsql": _tsql_core}
        core = cores.get(dialect, lambda *_: None)(body, dialect, fold)
    except TokenError:
        core = None
    return head, suffix, prefix, trailing, semicolon, body, core


def facts_for(stmt: str, dialect: str):
    """What the token guard may know of a statement that carries clauses, by offset in
    `stmt`: `(nodes, words, text)`, the words the layout cases by hand (`_written`) and, when the
    rest is a statement of its own with the clauses left out, its parse (`nodes`, read from
    `text`, the body with the clauses blanked, so every offset stands). `nodes` is None when the
    statement is laid out whole by hand. None when `stmt` carries no clause this module
    reads that way: a core that was rewritten to be laid out (`_unnamed_keys`, a stand-in
    name) has no offsets to give."""
    from sqlalign.casing import parse_dialect

    _, _, prefix, _, _, body, core = _decompose(stmt, dialect, str.upper)
    if core is None or (core.whole is None and core.cut is None):
        return None
    words = frozenset(len(prefix) + at for at in core.marks)
    if core.whole is not None:
        return None, words, ""
    blanked = body
    for start, end in core.cut:
        blanked = blanked[:start] + " " * (end - start) + blanked[end:]
    try:
        trees = [t for t in sqlcache.parse(blanked, read=parse_dialect(dialect)) if t is not None]
    except sqlcache.PARSE_FAILURES:
        return None
    if len(trees) != 1 or trees[0].find(exp.Command) is not None:
        return None
    return [(trees[0], len(prefix))], words, blanked


def attempt(stmt: str, dialect: str, style, line: int, declined, format_one):
    """The statement formatted around its carried clauses, or None.

    `declined` is the ordinary attempt, whose shape a hand-laid-out statement
    reuses; `format_one` formats a statement the usual way (`attempt_statement`).
    Where the token guard can be told what the statement carries (`facts_for`), the
    result is held to the guard as every other statement is, and refused when it does not
    pass: the statement is then as written, as the same guard run on the finished file
    would leave it."""
    from sqlalign.formatter import _guard_parse, _outcome

    fold = str.upper if style.keyword_case == "upper" else str.lower
    head, suffix, prefix, trailing, semicolon, _, core = _decompose(stmt, dialect, fold)
    if core is None:
        return None
    if core.whole is not None:
        text = prefix + core.whole + semicolon + trailing + suffix
        try:
            same = _words(text, dialect) == _words(head, dialect)
        except TokenError:
            return None
        if not same or not _guarded(stmt, text, dialect, style, _guard_parse):
            return None
        return declined._replace(text=text, outcome=_outcome(stmt, text), warnings=(),
                                 declines=(), check=True)
    result = format_one(prefix + core.text + semicolon + trailing, dialect, style, line)
    if result.outcome is None:
        return None
    assembled = _assemble(result.text, prefix, core)
    try:
        if assembled is None:
            return None
        if _words(assembled, dialect) != _words(head, dialect):
            return None
    except TokenError:
        return None
    assembled += suffix
    if not _guarded(stmt, assembled, dialect, style, _guard_parse):
        return None
    return result._replace(text=assembled, outcome=_outcome(stmt, assembled), check=True)


def _guarded(stmt: str, text: str, dialect: str, style, guard_parse) -> bool:
    """Whether the token guard passes `text` as `stmt`'s output; True when it has nothing
    to say of this statement (`facts_for`)."""
    from sqlalign import tokenguard

    if facts_for(stmt, dialect) is None:
        return True
    try:
        try:
            parsed = sqlcache.parse(stmt, read=dialect)
        except sqlcache.PARSE_FAILURES:
            parsed = []                  # raw text: the guard reads it by its shapes
        else:
            try:
                parsed = guard_parse(stmt, dialect, parsed)
            except sqlcache.ParserCrash:
                return False             # never guarded by less than the layout's parse
        return tokenguard.first_change(stmt, text, dialect, style, parsed) is None
    except TokenError:
        return False
