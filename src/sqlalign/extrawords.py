"""`extra_keywords` and `extra_functions`: a project's own words to case, a vendor's option
value the dialect's grammar does not know (`hudi`, `kafka`), or a function of its own.

By position, never by spelling alone, since the same word is often a column's name. A word
of `extra_keywords` is cased where the parse reads it as a bare value word (`exp.Var`) of
the statement, and never where the parse reads a name. A word of `extra_functions` is cased
where the parse reads a call of that name. A string, a quoted name and a comment are other
tokens altogether. A statement or clause the parse reads as raw text names no positions, so
nothing in it is touched. Only letter case changes.
"""
from collections.abc import Sequence

from sqlglot import exp
from sqlglot.errors import TokenError
from sqlglot.tokens import TokenType

from sqlalign import sqlcache
from sqlalign.casing import is_hinted_table, parse_dialect
from sqlalign.literalcase import NAME_BEFORE
from sqlalign.scan import DOLLAR_TAG, opens_body
from sqlalign.sourcecase import user_call_spans
from sqlalign.splitter import split_statements
from sqlalign.style import Style, recased_only


def _value_words(sql: str, dialect: str, words: frozenset[str]) -> frozenset[str]:
    """The words of `words` that the parse of `sql` reads as a value somewhere, and none
    of those that stand for a name a value position holds (a collation)."""
    try:
        trees = [t for t in sqlcache.parse(sql, read=parse_dialect(dialect)) if t is not None]
    except sqlcache.PARSE_FAILURES:
        return frozenset()
    values, names = set(), set()
    for tree in trees:
        if isinstance(tree, exp.Command):
            continue
        for var in tree.find_all(exp.Var):
            if not isinstance(var.this, str):
                continue
            named = isinstance(var.parent, (exp.Collate, exp.SetItem)) or (
                isinstance(var.parent, exp.EQ) and var.parent.expression is var)
            (names if named else values).add(var.this.casefold())
    return frozenset((values - names) & words)


def _name_offsets(sql: str, dialect: str) -> tuple[set[int], set[str]]:
    """Where `sql` has an identifier, and the spellings of those the parse does not place."""
    offsets, unplaced = set(), set()
    try:
        trees = [t for t in sqlcache.parse(sql, read=parse_dialect(dialect)) if t is not None]
    except sqlcache.PARSE_FAILURES:
        return offsets, unplaced
    for tree in trees:
        for name in tree.find_all(exp.Identifier):
            if "start" in name.meta:
                offsets.add(name.meta["start"])
            else:
                unplaced.add(name.this.casefold())
    return offsets, unplaced


def _hinted_tables(sql: str, dialect: str) -> set[int]:
    """Where `sql` writes a table name that the parse reads as a call, for its hint."""
    if dialect != "tsql":
        return set()
    try:
        trees = sqlcache.parse(sql, read=parse_dialect(dialect))
    except sqlcache.PARSE_FAILURES:
        return set()
    return {call.meta["start"] for tree in trees if tree is not None
            for call in tree.find_all(exp.Anonymous)
            if "start" in call.meta and is_hinted_table(call)}


def _cased(sql: str, dialect: str, style: Style, kept: Sequence[tuple[int, int]] = ()) -> str:
    """One statement's text with the extra words cased, outside the `kept` spans."""
    keywords = frozenset(w.casefold() for w in style.extra_keywords)
    functions = frozenset(w.casefold() for w in style.extra_functions)
    try:
        tokens = sqlcache.guard_tokens(sql, dialect)
    except TokenError:
        return sql
    text = [sql[t.start:t.end + 1] for t in tokens]
    present = {w.casefold() for w in text} & (keywords | functions)
    if not present:
        return sql
    values = _value_words(sql, dialect, keywords)
    offsets, unplaced = _name_offsets(sql, dialect) if values else (set(), set())
    calls = set()
    if functions:
        calls = {start for start, _ in user_call_spans(sql, dialect)}
        calls -= _hinted_tables(sql, dialect)
    edits = []
    for i, (token, word) in enumerate(zip(tokens, text, strict=True)):
        folded = word.casefold()
        if not word.isidentifier():
            continue
        if any(a <= token.start < b for a, b in kept):
            continue
        before = text[i - 1].upper() if i else ""
        after = text[i + 1] if i + 1 < len(text) else ""
        if folded in functions and token.start in calls and after == "(" and before != ".":
            kind = "function"
        elif (folded in values and token.start not in offsets and folded not in unplaced
              and before not in NAME_BEFORE and after not in (".", "(")):
            kind = "keyword"
        else:
            continue
        new = style.fold(kind)(word)
        if new != word and recased_only(word, new):
            edits.append((token.start, token.end + 1, new))
    for start, end, new in reversed(edits):
        sql = sql[:start] + new + sql[end:]
    return sql


def apply(sql: str, dialect: str, style: Style, bodies: bool,
          kept: Sequence[tuple[int, int]] = ()) -> str:
    """`sql`, a formatted statement, with the extra words in their case, those inside its
    `$$` body included when `bodies` (each statement of the body read on its own)."""
    from sqlalign.plpgsql import strip_struct

    if not (style.extra_keywords or style.extra_functions):
        return sql
    sql = _cased(sql, dialect, style, kept)
    if not bodies:
        return sql
    try:
        tokens = sqlcache.guard_tokens(sql, dialect)
    except TokenError:
        return sql
    for k, token in reversed(list(enumerate(tokens))):
        if token.token_type is not TokenType.HEREDOC_STRING or not opens_body(
                [sql[t.start:t.end + 1].upper() for t in tokens[max(0, k - 3):k]]) or any(
                a <= token.start < b for a, b in kept):
            continue
        written = sql[token.start:token.end + 1]
        if not (tag := DOLLAR_TAG.match(written)):
            continue
        cut = len(tag.group())
        parts = []
        for part in split_statements(written[cut:-cut], dialect):
            clause = part.strip()
            bare = strip_struct(clause.removesuffix(";"), dialect)
            new = _cased(bare, dialect, style) if bare else bare
            parts.append(part.replace(bare, new, 1) if new != bare else part)
        sql = sql[:token.start + cut] + "".join(parts) + sql[token.end + 1 - cut:]
    return sql
