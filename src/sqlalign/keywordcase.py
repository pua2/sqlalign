"""Keyword casing (`Style.keyword_case`) — driven by the AST, not a word list.

House style renders every keyword, built-in function name, and type name in upper
case; a function the author wrote keeps its spelling (`sqlalign.builtins` says
which names are built-in). `lower` renders them in lower case, which is what most
published SQL style guides and the dbt ecosystem use.

**Why this is AST-driven.** The obvious implementation: lowercase any word that
appears in a keyword list: is both unsafe and incomplete:

* *Unsafe*: `COMMENT`, `END`, `FILTER`, `FORMAT`, `RANGE` and `ROWS` are all real
  column names AND tokenizer keywords. Lowercasing an identifier changes it, which
  the safety net then rejects, passing the whole file through unformatted.
* *Incomplete*: `BY`, `CAST`, `GROUP`, `ORDER`, `PRIMARY` and `KEY` are keywords
  that are NOT in sqlglot's single-word keyword set, so a list-based pass leaves
  them upper while lowering everything around them.

The parse tree already knows precisely which words are identifiers. So the rule
inverts: lowercase every bare word EXCEPT the ones the AST names as identifiers.
That is complete by construction (anything the formatter emitted that is not your
identifier is something sqlalign chose to write) and safe by construction (an
identifier is never touched, whatever it is called).

Casing never changes a string's width, so no alignment column moves.
"""
import re
from typing import NamedTuple

import sqlglot
from sqlglot import exp

from sqlalign.casing import parse_dialect
from sqlalign.sourcecase import misparsed_table_names, user_call_names, user_call_spans
from sqlalign.splitter import DOLLAR_TAG, regions, scan_rules

# A bare word: identifier-shaped, and UNICODE-aware on purpose. `apply` enters
# this pattern on any `ch.isalpha()`, which is true of `é`: an ASCII-only
# pattern then fails to match there and crashes the pass, which formatter's
# catch-all turns into an "internal error" passthrough for the whole statement.
# `[^\W\d]\w*` is exactly `[A-Za-z_][A-Za-z0-9_]*` over ASCII, so nothing else
# changes: it only extends the same shape to non-ASCII letters (`café` is one
# word, matching the Identifier the parse tree recorded, so it is preserved).
_WORD = re.compile(r"[^\W\d]\w*")


def identifier_names(statement: str, dialect: str) -> set[str]:
    """Every identifier the parse tree knows about in `statement`.

    A dollar-quoted plpgsql body parses as one opaque string, so its identifiers
    are invisible here — the body's own statements are parsed separately and
    folded in, otherwise a variable inside a procedure would be treated as a
    keyword and lowered.
    """
    names: set[str] = set()
    try:
        trees = [t for t in sqlglot.parse(statement, read=dialect) if t is not None]
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
        return names

    for tree in trees:
        for ident in tree.find_all(exp.Identifier):
            # Only bare identifiers. A quoted one renders inside quotes, which
            # `apply`'s scanner never enters -- adding its text here did nothing
            # for it and immunised every KEYWORD spelled the same way, so
            # `SELECT a AS "FROM"` left the real FROM upper in a lowercase file.
            if not ident.args.get("quoted"):
                names.add(ident.this)
        names |= misparsed_table_names(tree)                # `ANALYZE t (a, b)`
        for heredoc in tree.find_all(exp.Heredoc):        # plpgsql body
            body = heredoc.this
            if isinstance(body, str):
                names |= _body_identifiers(body, dialect)
    return names


class UserCalls(NamedTuple):
    """The author's own function calls, as `apply` needs to find them."""

    spans: frozenset[tuple[int, int]] = frozenset()     # name offsets in the text cased
    body_unqualified: frozenset[str] = frozenset()      # names inside `$$` bodies,
    body_qualified: frozenset[str] = frozenset()        # which have no offsets here


def user_calls(statement: str, formatted: str, dialect: str) -> UserCalls:
    """The author's own calls (see `sourcecase.user_call_names`) in `formatted`,
    the text about to be cased, and in the `$$` bodies of `statement`.

    A body is one string to the parse of `formatted`, so its calls are known by
    name and shape only, where the rest are known by the offset of their name."""
    from sqlalign.plpgsql import body_clauses, strip_struct

    unqualified: set[str] = set()
    qualified: set[str] = set()
    try:
        trees = [t for t in sqlglot.parse(statement, read=parse_dialect(dialect))
                 if t is not None]
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
        trees = []
    for tree in trees:
        for heredoc in tree.find_all(exp.Heredoc):
            body = heredoc.this
            if not isinstance(body, str):
                continue
            for clause in body_clauses(body, dialect):
                try:
                    parsed = sqlglot.parse(
                        strip_struct(clause, dialect), read=parse_dialect(dialect))
                except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
                    continue
                for inner in parsed:
                    if inner is not None:
                        u, q = user_call_names(inner, dialect)
                        unqualified |= u
                        qualified |= q
    return UserCalls(frozenset(user_call_spans(formatted, dialect)),
                     frozenset(unqualified), frozenset(qualified))


def _body_identifiers(body: str, dialect: str) -> set[str]:
    from sqlalign.plpgsql import body_clauses, strip_struct

    names: set[str] = set()
    for clause in body_clauses(body, dialect):
        try:
            parsed = sqlglot.parse(strip_struct(clause, dialect), read=dialect)
        except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
            # An unparseable clause (RAISE, GET DIAGNOSTICS, `:=`) contributes its
            # bare words defensively: better to leave a keyword upper than to
            # lower a variable name.
            names |= set(_WORD.findall(clause))
            continue
        for tree in parsed:
            if tree is None:
                continue
            for ident in tree.find_all(exp.Identifier):
                if not ident.args.get("quoted"):
                    names.add(ident.this)
    return names


def apply(text: str, names: set[str], case: str, dialect: str,
          calls: UserCalls | None = None) -> str:
    """Case every bare word outside strings, quoted identifiers, comments and
    dollar-quote delimiters, leaving anything in `names` exactly as written.

    `calls` are the author's own function calls. A word is left alone only where
    one writes its name, by offset; matching the spelling would let `dbo.Left(a)`
    shield the `LEFT` of a `LEFT JOIN`, and `KEY(1)` the `key` of `primary key`.
    Inside a `$$` body only the name and shape are known: followed by `(`, and
    preceded by `.` when qualified.
    """
    if case == "upper":
        return text                       # what the handlers already emit
    calls = calls or UserCalls()
    rules = scan_rules(dialect)
    out: list[str] = []
    opaque = regions(text, rules)
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "$" and rules.dollar != "bare" and (m := DOLLAR_TAG.match(text, i)):
            # (A bare `$$...$$` is not a body of SQL: a string in Snowflake, a
            # Python body in Databricks. The whole region is copied by
            # the regions below.)
            #
            # A dollar-quote delimiter is not a keyword. Its case is part of the
            # delimiter -- Postgres matches `$BODY$` against `$BODY$` and not
            # against `$body$` -- so lowering it respells the author's text, and
            # neither safety layer could object: sqlglot's `exp.Heredoc` does not
            # record the tag, and the token census emits the body's content with
            # the tag excluded. It came out silently as `$body$` at both ends
            # under `keyword_case = "lower"`, which the `dbt` preset sets.
            #
            # Only the delimiter is skipped, not the region: a `$$` body's own
            # statements are SQL and are cased like any other. That is why this
            # is checked before the regions, which would skip the whole body.
            out.append(m.group(0))
            i = m.end()
        elif (end := opaque.get(i)) is not None:
            # A string, quoted identifier (`"..."`, T-SQL `[...]`) or comment:
            # copied as written. A T-SQL `[Order Id]` is one Identifier, so its
            # inner words must not be cased one by one either.
            out.append(text[i:end])
            i = end
        elif ch.isalpha() or ch == "_":
            word = _WORD.match(text, i).group(0)
            # A word right after `@` is a variable (T-SQL `@Date`): a name the
            # author spelled, not a keyword, so it keeps its case.
            out.append(word if word in names or (i, i + len(word)) in calls.spans
                       or (i > 0 and text[i - 1] == "@")
                       or _is_body_call(text, i, word, calls)
                       else word.lower())
            i += len(word)
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _is_body_call(text: str, start: int, word: str, calls: UserCalls) -> bool:
    """Whether `word`, at `start` in `text`, looks like a call to a function a
    `$$` body defines or calls: the name of one, followed by `(`."""
    end = start + len(word)
    while end < len(text) and text[end].isspace():
        end += 1
    if end >= len(text) or text[end] != "(":
        return False
    return word in (calls.body_qualified if start and text[start - 1] == "."
                    else calls.body_unqualified)
