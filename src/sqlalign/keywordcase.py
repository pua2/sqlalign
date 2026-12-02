"""Keyword casing (`Style.keyword_case`) — driven by the AST, not a word list.

House style renders every keyword, function name, and type name in upper case.
`lower` renders them in lower case, which is what most published SQL style guides
and the dbt ecosystem use.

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

import sqlglot
from sqlglot import exp

from sqlalign.sourcecase import misparsed_table_names
from sqlalign.splitter import DOLLAR_TAG, _region_end, scan_rules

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


def _body_identifiers(body: str, dialect: str) -> set[str]:
    from sqlalign.plpgsql import body_clauses, strip_struct

    names: set[str] = set()
    for clause in body_clauses(body, dialect):
        try:
            parsed = sqlglot.parse(strip_struct(clause), read=dialect)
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


def apply(text: str, names: set[str], case: str, dialect: str) -> str:
    """Case every bare word outside strings, quoted identifiers, comments and
    dollar-quote delimiters, leaving anything in `names` exactly as written.

    The regions are the splitter's (`splitter._region_end`), so this pass and
    the statement splitter agree on where a string or comment ends: backslash
    escapes per dialect (Redshift's `'it\\'s'`), `[...]` only in T-SQL, nested
    `/* */`. With its own scanner it closed `'it\\'s OK'` at the backslash
    and lowered `OK` inside the literal.
    """
    if case == "upper":
        return text                       # what the handlers already emit
    rules = scan_rules(dialect)
    out: list[str] = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch == "$" and rules.dollar != "bare" and (m := DOLLAR_TAG.match(text, i)):
            # (A bare `$$...$$` is not a body of SQL: a string in Snowflake, a
            # Python body in Databricks. The whole region is copied by
            # `_region_end` below.)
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
            # is checked before `_region_end`, which would skip the whole body.
            out.append(m.group(0))
            i = m.end()
        elif (end := _region_end(text, i, rules)) is not None:
            # A string, quoted identifier (`"..."`, T-SQL `[...]`) or comment:
            # copied as written. A T-SQL `[Order Id]` is one Identifier, so its
            # inner words must not be cased one by one either.
            out.append(text[i:end])
            i = end
        elif ch.isalpha() or ch == "_":
            word = _WORD.match(text, i).group(0)
            out.append(word if word in names else word.lower())
            i += len(word)
        else:
            out.append(ch)
            i += 1
    return "".join(out)
