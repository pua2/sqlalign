import re
import textwrap
from collections import namedtuple
from functools import cache
from typing import NamedTuple

import sqlglot
from sqlglot import exp
from sqlglot.errors import TokenError
from sqlglot.tokens import TokenType

from sqlalign import (
    aliasguard,
    carried,
    keywordcase,
    plpgsql,
    sourcecase,
    spelling,
    sqlcache,
    templating,
    tokenguard,
    tsqlbody,
    verbatim,
)
from sqlalign.align import apply_align_targets, render
from sqlalign.casing import (
    is_builtin_function,
    parse_dialect,
    render_style,
    reset_source,
    set_source,
)
from sqlalign.commas import apply_comma_position
from sqlalign.layout import Unsupported, Verbatim, layout_statement
from sqlalign.layout import comments as _comments
from sqlalign.splitter import go_lines, regions, scan_rules, split_statements
from sqlalign.style import HOUSE, SUPPORTED_DIALECTS, Style

# `statements` is every top-level statement seen; `declines` is one Decline per
# statement passed through unformatted; `outcomes` is one of OUTCOMES for every
# other statement. All three carry defaults so the two-field construction used
# throughout still works.
BOM = "﻿"
Decline = namedtuple("Decline", "kind reason")
FormatResult = namedtuple("FormatResult", "text warnings statements declines outcomes",
                          defaults=(0, (), ()))

# What happened to a statement that was not declined. Only "formatted" means
# the layout ran: a statement that only changed case, or came out exactly as it
# went in, is not one sqlalign formatted, and counting it as one made `--report`
# claim more coverage than the tool has. "verbatim" is a statement sqlalign
# leaves as written on purpose: a command sqlglot cannot parse (`VACUUM`,
# `SET ROLE`), or a body the style opts out of.
OUTCOMES = ("formatted", "cased", "unchanged", "verbatim")


def _outcome(stmt: str, formatted: str) -> str:
    """How `formatted` differs from `stmt`: not at all, in case only, or more."""
    if formatted == stmt:
        return "unchanged"
    if formatted.lower() == stmt.lower():
        return "cased"
    return "formatted"


def _laid_out(stmt: str, result) -> bool:
    """Whether the layout moved a line of `stmt`: more than its keyword case and
    the spaces between its words."""
    if result.outcome != "formatted":
        return False
    same_words = result.text.lower().split() == stmt.lower().split()
    return not same_words or result.text.strip().count("\n") != stmt.strip().count("\n")


def _name(stmt: str) -> str:
    """A statement as a warning names it: its first 40 characters on one line,
    so one warning is one line of stderr whatever the statement's layout."""
    return " ".join(stmt.split())[:40]

# `-- sqlalign: skip` passes the whole statement through byte-identical, with no
# parse and no warning. Recognised both in a statement's leading comment block
# and as a trailing same-line comment after the terminating ';'.
# Searched only in a statement's leading comments and its trailing comment, so
# `//` is a comment wherever it appears there (Snowflake).
_SKIP_RE = re.compile(r"(?:--|//)\s*sqlalign:\s*skip", re.IGNORECASE)

class SafetyError(RuntimeError):
    pass


class Rewrite(SafetyError):
    """The output spells something differently from the input.

    A sibling of `CommentLoss` for the same reason: it shares the
    upstream-round-trip branch while being reported as its own cause. Losing a
    comment, changing an expression, and respelling a construct are three
    different bugs.
    """


class CommentLoss(SafetyError):
    """The output does not carry the same comments as the input.

    A subclass so it shares the upstream-round-trip branch with the AST check
    while still being reported as its own cause: losing a comment and changing
    an expression are both renderer bugs, but they are not the same bug.
    """


# A lone T-SQL batch separator, once the splitter has isolated it.
_GO_ONLY = re.compile(r"GO(?:\s+\d+)?", re.IGNORECASE)

def _split_go_batches(text: str) -> tuple[list[str], list[str]]:
    """`(batches, separators)` for a T-SQL file. Separators are normalised so a
    reformatted `go` still matches a source `GO`, while a MISSING one does not.
    Cut where the splitter cuts (`go_lines`), so a `GO` inside a string literal
    is content on both sides of the comparison."""
    batches, separators, pos = [], [], 0
    for start, end in go_lines(text):
        batches.append(text[pos:start])
        separators.append(text[start:end].strip().upper())
        pos = end
    batches.append(text[pos:])
    return batches, separators


# Node/arg shapes (verified empirically against pinned sqlglot v30.14) that hold
# raw, case-preserved *keyword* text rather than user data, and are therefore safe
# to casefold before AST-equality comparison. Keyword casing is semantically inert
# in SQL; string/identifier casing is not, so those are deliberately excluded below.
#   - exp.Command: unsupported-syntax fallback (e.g. `GRANT ... ON ALL TABLES IN
#     SCHEMA ...` in postgres). Both `this` (the command keyword, e.g. "grant") and
#     `expression` (the entire remainder of the statement, verbatim) are plain str
#     holding the *raw, half-parsed source text*, which can itself embed quoted
#     identifiers (`"Analytics"`) or string literals (`'Admin'`) whose casing IS
#     semantically significant. Casefolding this wholesale would silently mask
#     real case changes inside those quoted regions, so it is handled separately
#     below via `_casefold_outside_quotes`, not through this str-arg table.
#   - exp.Var: generic keyword-value wrapper. Deliberately not casefolded here as
#     a blanket rule (see `_CASEFOLD_VAR_ARGS` below): a bare Var can also hold
#     semantically significant, case-preserved user data. For example
#     `SET search_path = "MySchema"` parses to `Var(this="MySchema")` with the
#     quotes stripped by the parser; folding all Var.this globally would make
#     that quoted-identifier case change invisible to ast_equal.
#   - exp.WindowSpec: frame clause, e.g. `ROWS BETWEEN UNBOUNDED PRECEDING AND
#     CURRENT ROW`. `kind` ("ROWS"/"RANGE") and `start_side`/`end_side`
#     ("PRECEDING"/"FOLLOWING") are plain str with source-preserved casing; `start`/
#     `end` are hardcoded-casing str (e.g. always "UNBOUNDED") or Literal nodes, and
#     `exclude` is an exp.Var (already covered), so none of those three need entries.
#   - exp.TruncateTable: `identity` (e.g. "RESTART") and `option` (e.g. "CASCADE")
#     are plain str with source-preserved casing.
#   - exp.Anonymous: a function sqlglot has no node for. Its `this` is the
#     function NAME as a case-preserved plain str. sqlalign cases a built-in's
#     name like any other keyword, so `my_func(x)` for a built-in sqlglot lacks a
#     node for renders as `MY_FUNC(x)` and the two strings differ; function names
#     are case-insensitive, so that is not a semantic change, but without this
#     entry ast_equal saw one and declined every such lowercase call. It is
#     applied by `_normalize` only to a built-in (`casing.is_builtin_function`):
#     a user-defined or schema-qualified name is never respelt, may be resolved
#     by exact spelling, and so is compared as written.
#   - exp.Comment: `kind` is the commented object's type ("TABLE" / "COLUMN") as
#     a case-preserved plain str, which sqlglot echoes back verbatim: so
#     `comment on table t` renders `COMMENT ON table t`, one lowercase keyword
#     stranded in an uppercased statement. Casing it is right; without this entry
#     the cased output compares unequal and the statement declines instead.
_CASEFOLD_STR_ARGS = {
    exp.WindowSpec: ("kind", "start_side", "end_side"),
    exp.TruncateTable: ("identity", "option"),
    exp.Comment: ("kind",),
}

# Narrow, node-scoped exception to the "no bare Var casefold" rule above.
# Empirically (pinned sqlglot v30.14), redshift `DISTSTYLE {KEY|EVEN|ALL|AUTO}`
# is the one Var shape found in this codebase's fixtures whose casing is both
# (a) source-preserved rather than parser-normalized (unlike, e.g.,
# `GrantPrivilege`'s Var, which sqlglot uppercases at parse time regardless of
# source case) and (b) drawn from a fixed, closed keyword set rather than
# arbitrary user data, so it is safe to casefold, but only when it appears as
# the named arg of one of these specific parent node types, never as a global
# Var.this rule. See test_ast_equal_rejects_quoted_var_case for the case this
# guards against.
_CASEFOLD_VAR_ARGS = {
    exp.DistStyleProperty: ("this",),
    # `WHEN MATCHED THEN DELETE`: the whole action is a keyword, and sqlglot
    # keeps it as a Var carrying the case it was written in. sqlalign cases it
    # like any other keyword, so without this the cased output compares unequal
    # and every MERGE with a DELETE branch declined.
    exp.When: ("then",),
}


def _casefold_outside_quotes(text: str) -> str:
    """Casefold `text`, leaving the contents of '...'- and "..."-quoted regions
    (with '' / "" doubling as the escape) untouched.

    Used for exp.Command's raw fallback text: unsupported-syntax statements
    keep their entire remainder as verbatim source text, which can itself
    contain quoted identifiers or string literals whose casing is
    semantically meaningful even though the surrounding keyword text isn't.
    """
    out = []
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in ("'", '"'):
            quote = ch
            out.append(ch)
            i += 1
            while i < n:
                out.append(text[i])
                if text[i] == quote:
                    if i + 1 < n and text[i + 1] == quote:  # doubled quote: escaped, stay inside
                        out.append(text[i + 1])
                        i += 2
                        continue
                    i += 1  # unescaped: closes the quoted region
                    break
                i += 1
        else:
            out.append(ch.casefold())
            i += 1
    return "".join(out)


def _respelt_call(call: exp.Anonymous, dialect: str) -> bool:
    """Whether the formatter may change the case of `call`'s name: it is an
    unqualified built-in of `dialect`."""
    parent = call.parent
    return (isinstance(call.this, str)
            and not (isinstance(parent, exp.Dot) and call is parent.expression)
            and is_builtin_function(call.this, dialect))


def _normalize(node, dialect: str):
    for e in node.walk():
        e.comments = None
        # `ast_equal` compares `repr`, which is stricter than sqlglot's own `==`
        #: deliberately, so a token-level difference cannot slip past. But
        # `repr` also reflects the args dict's INSERTION order, which is an
        # artefact of how a statement was written rather than what it means:
        # `GROUP BY ROLLUP(a, b), CUBE(c)` and `GROUP BY CUBE(c), ROLLUP(a, b)`
        # parse to `{rollup, cube}` and `{cube, rollup}`, and sqlglot itself
        # reports them equal. Sorting the keys removes exactly that sensitivity
        # and nothing else: the strictness stays, the false decline goes.
        e.args = dict(sorted(e.args.items()))
        if isinstance(e, exp.LanguageProperty):
            # `LANGUAGE plpgsql` and `LANGUAGE 'plpgsql'` are semantically
            # identical (the quotes are optional legacy syntax) but parse to a
            # Var vs a Literal. Canonicalize to a casefolded Var so the house
            # form (bare, lowercase: ) compares equal to a quoted input.
            name = e.this.name if e.this is not None else ""
            e.set("this", exp.var(name.casefold()))
            continue
        if isinstance(e, exp.Command):
            for arg_name in ("this", "expression"):
                value = e.args.get(arg_name)
                if isinstance(value, str):
                    e.set(arg_name, _casefold_outside_quotes(value))
            continue
        if dialect == "tsql" and tokenguard.is_session_option(e):
            # `SET NOCOUNT ON`: sqlglot reads the option as a column and `ON` as
            # a value, so the case it was written in is in the tree. It is a
            # keyword, and sqlalign cases it like one.
            for part in (e.this.this.this, e.this.expression):
                part.set("this", part.this.casefold())
            continue
        arg_names = _CASEFOLD_STR_ARGS.get(type(e))
        if isinstance(e, exp.Anonymous) and _respelt_call(e, dialect):
            arg_names = ("this",)
        if arg_names:
            for arg_name in arg_names:
                value = e.args.get(arg_name)
                if isinstance(value, str):
                    e.set(arg_name, value.casefold())
        var_arg_names = _CASEFOLD_VAR_ARGS.get(type(e))
        if var_arg_names:
            for arg_name in var_arg_names:
                value = e.args.get(arg_name)
                if isinstance(value, exp.Var) and isinstance(value.this, str):
                    value.set("this", value.this.casefold())
    return node


def _statements(sql: str, dialect: str):
    """The normalized statements of `sql`, for comparison.

    `exp.Semicolon` is dropped. It is what sqlglot yields for an empty statement
    -- and, crucially, for a comment that follows the final `;`, which it hangs
    on one of these. `_normalize` strips comments, so such a node normalizes to
    nothing at all; counting it would make `SELECT a;: note` unequal to
    `select a: note ;` purely because the comment moved to the other side of
    the terminator. Since a terminator has to precede a line comment (a `;` after
    one is INSIDE it), that difference is unavoidable and it is not semantics.
    """
    return [_normalize(e, dialect) for e in sqlglot.parse(sql, read=dialect)
            if e is not None and not isinstance(e, exp.Semicolon)]


def _raw_ast_equal(a: str, b: str, dialect: str) -> bool:
    nodes_a = _statements(a, dialect)
    try:
        nodes_b = _statements(b, dialect)
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
        return False  # unparseable output is by definition not semantically equal
    if not same_trees(nodes_a, nodes_b):
        return False
    return dialect.lower() != "tsql" or _call_spellings_agree(a, b)


def same_trees(trees_a, trees_b) -> bool:
    """Whether two lists of normalized trees are the same, node for node.

    This is what comparing `repr` of each tree decided, without rendering
    either tree to a string: `repr` is stricter than sqlglot's own `==` on
    purpose, so a token-level difference cannot slip past, and that strictness
    is kept exactly. Each node must be the same class with the same arguments
    in the same order (an empty list is no argument); a node's type
    and comments are arguments too; and a leaf is compared as `repr` shows it,
    which is as written for the text of a string literal or quoted name and
    otherwise without its outer newlines or common indent. Walked with a stack,
    since a long `AND` chain nests deeper than the interpreter recurses.
    """
    if len(trees_a) != len(trees_b):
        return False
    pending = [(x, y, False) for x, y in zip(trees_a, trees_b, strict=True)]
    while pending:
        x, y, as_written = pending.pop()
        if isinstance(x, exp.Expr):
            if type(x) is not type(y):
                return False
            shown_x, shown_y = _shown_args(x), _shown_args(y)
            if [key for key, _ in shown_x] != [key for key, _ in shown_y]:
                return False
            written = x.is_string or (isinstance(x, exp.Identifier) and bool(x.quoted))
            pending.extend((vx, vy, written)
                           for (_, vx), (_, vy) in zip(shown_x, shown_y, strict=True))
        elif isinstance(x, list):
            if not isinstance(y, list) or len(x) != len(y):
                return False
            pending.extend((vx, vy, False) for vx, vy in zip(x, y, strict=True))
        elif isinstance(y, (exp.Expr, list)) or (not (type(x) is type(y) and x == y) and (
                _leaf_lines(x, as_written) != _leaf_lines(y, as_written))):
            return False
    return True


def _shown_args(node) -> list[tuple[str, object]]:
    """The arguments `repr` shows for `node`, in order."""
    shown = [(key, value) for key, value in node.args.items()
             if value is not None and value != []]
    if node.type and not node.is_data_type:
        shown.append(("_type", node.type))
    if node.comments:
        shown.append(("_comments", node.comments))
    return shown


def _leaf_lines(value, as_written: bool) -> list[str]:
    if as_written and isinstance(value, str):
        value = repr(value)
    return textwrap.dedent(str(value).strip("\n")).splitlines()


def _call_spellings(sql: str, dialect: str) -> dict[str, list[str]]:
    """Each call name in `sql` that is not a T-SQL built-in, by casefolded name,
    with the spellings it is written in. Read with the house T-SQL parse, which
    keeps such a call as a call by name; the stock parse turns `Split(a, b)`
    into a node that has lost its spelling."""
    spellings: dict[str, list[str]] = {}
    for tree in sqlglot.parse(sql, read=parse_dialect(dialect)):
        for call in tree.find_all(exp.Anonymous) if tree is not None else ():
            if isinstance(call.this, str) and not _respelt_call(call, dialect):
                spellings.setdefault(call.this.casefold(), []).append(call.this)
    return {name: sorted(found) for name, found in spellings.items()}


def _call_spellings_agree(a: str, b: str, dialect: str = "tsql") -> bool:
    """Whether a user-defined function the two sides both call is spelt the same.

    A name only one side has is not judged here: the tree comparison already
    decided whether the two statements mean the same, and a generator that
    prints a name the author did not write is caught by the spelling check."""
    try:
        calls_a, calls_b = _call_spellings(a, dialect), _call_spellings(b, dialect)
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
        return False
    return all(calls_a[name] == calls_b[name] for name in calls_a.keys() & calls_b.keys())


def _round_trips(sql: str, dialect: str) -> bool:
    """Whether sqlglot's own generator output re-parses to the same tree.

    When it does not, `ast_equal` can never pass for that statement no matter
    what sqlalign emits, so the decline is upstream rather than a renderer bug.
    """
    try:
        parsed = sqlglot.parse_one(sql, read=dialect)
        return ast_equal(sql, parsed.sql(dialect), dialect)
    except Exception:
        return True          # cannot tell; assume the fault is ours


def _first_expression(parsed):
    """The first real expression of a `sqlglot.parse` result. sqlglot yields a
    `None` entry for a statement that is only a comment or whitespace, so the
    list can be all-None even when the parse itself succeeded."""
    return next((e for e in parsed if e is not None), None)


def _dollar_create_parts(text: str, dialect: str):
    """If `text` is a single dollar-quoted CREATE FUNCTION/PROCEDURE, return its
    `(header, body, tail)` split; else None. Gates the dollar-quote-aware path."""
    parts = plpgsql.split_body(text, dialect)
    if parts is None:
        return None
    try:
        node = _first_expression(sqlglot.parse(text, read=dialect))
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
        return None
    return parts if plpgsql.is_dollar_create(node, dialect) else None


def comment_text(sql: str, dialect: str) -> list[str]:
    """Every comment in `sql`, in order, stripped of surrounding whitespace.

    sqlglot hangs a comment off the token it precedes rather than putting it in
    the tree, which is why the AST check cannot see one:
    `ast_equal("SELECT a -- note", "SELECT a", ...)` is True.

    A `$$ ... $$` body is ONE token, so its comments are not among that token's
    own -- this returned `[]` for an entire procedure. `comments_equal` was then
    trivially true for anything inside one, and `DECLARE n int; -- count from
    the source table` shipped as `-- count FROM the source TABLE;`, keyword-cased
    with a semicolon inside the comment, no decline. Descending into the body
    puts those comments back under the guard.
    """
    comments = []
    for token in sqlcache.class_tokens(sql, sqlglot.Dialect.get_or_raise(dialect).tokenizer_class):
        comments += [c.strip() for c in (token.comments or [])]
        if (token.token_type is TokenType.HEREDOC_STRING
                and len(token.text) < len(sql)
                and _maybe_comment(token.text)):
            comments += comment_text(token.text, dialect)
    return comments


def _maybe_comment(text: str) -> bool:
    """Whether `text` is worth tokenizing a second time to look for comments.

    Descending into every body doubled the tokenizing work for every procedure
    in a tree, and most bodies hold no comment at all. Two substring scans
    decide it: a body with neither marker cannot contain one, and a body with a
    marker is tokenized properly rather than pattern-matched, so a `--` inside a
    string literal still does not count as a comment.
    """
    return "--" in text or "/*" in text


# String literal tokens, by every prefix sqlglot knows (`N'`, `E'`, `B'`, `X'`,
# `U&'`).
# What may precede a literal's body: the letters before an opening quote (`n'`,
# `E'`, `r"`, `U&'`), or T-SQL's quoteless hex prefix (`0XFF`, which T-SQL's
# generator prints `0xFF`). `"..."` and `$$...$$` have none.
_LITERAL_PREFIX = re.compile(r"0[xX]|[A-Za-z&]*")


@cache
def _guard_tokenizer(dialect: str):
    """The dialect's tokenizer with no COMMANDS.

    After a command keyword (`EXEC`, `CALL`, `GO`, `VACUUM`...) sqlglot hands
    the rest of the statement over as one quoteless STRING token, so the
    literals and comments inside it are not tokens at all. That is where a
    T-SQL job step's `N'...'` lives. Without commands, those words are ordinary
    tokens and everything after them is tokenized like any other SQL.
    """
    base = sqlglot.Dialect.get_or_raise(dialect).tokenizer_class
    return type(f"Guard{base.__name__}", (base,), {"COMMANDS": set()})


def opaque_text(sql: str, dialect: str) -> tuple[list[str], list[str]]:
    """Every string literal and every comment in `sql`, in order, exactly as
    written. Only a literal's prefix letter is case-folded, because keyword
    casing may legitimately turn `n'x'` into `N'x'`.

    A `$$` body is laid out by the formatter, so it is not compared whole: its
    own literals and comments are, by tokenizing the body in turn. A body that
    does not tokenize (another language) counts as one opaque item, equal on
    both sides when both fail.
    """
    literals: list[str] = []
    comments: list[str] = []
    for token in sqlcache.class_tokens(sql, _guard_tokenizer(dialect)):
        comments += [c.strip() for c in (token.comments or [])]
        if token.token_type is TokenType.HEREDOC_STRING and len(token.text) < len(sql):
            try:
                inner = opaque_text(token.text, dialect)
            except TokenError:
                inner = (["<untokenizable body>"], [])
            literals += inner[0]
            comments += inner[1]
        elif token.token_type in spelling.LITERAL_TOKENS:
            raw = sql[token.start:token.end + 1]
            quote = _LITERAL_PREFIX.match(raw).end()
            literals.append(raw[:quote].upper() + raw[quote:])
    return literals, comments


def file_opaque_equal(a: str, b: str, dialect: str) -> bool:
    """Whether `b` carries the same string literals and comments as `a`, the
    whole file at once.

    Every other check runs per statement, on the pieces the splitter cut. A
    wrong cut is invisible to all of them: both sides are cut at the same wrong
    place, and whatever the joiner then puts between the pieces is compared by
    nobody. That is how a `GO` inside a string literal shipped with blank lines
    added inside the literal. This one tokenizes the files whole, with sqlglot
    rather than with the splitter, so it does not share the splitter's mistakes.

    Input sqlglot cannot tokenize as a whole cannot be checked this way and is
    reported equal: the per-statement checks still apply to it.
    """
    try:
        before = opaque_text(a, dialect)
    except TokenError:
        return True
    try:
        return before == opaque_text(b, dialect)
    except TokenError:
        return False


class Placement(NamedTuple):
    """Where one comment sits: see `comment_placement`."""

    text: str
    leads: bool                          # introduces the code after it
    subject: tuple[str, int] | None      # the token it is about
    after_keyword: bool = False          # right after a clause keyword


def comment_placement(sql: str, dialect: str) -> list[Placement]:
    """A `Placement` for every comment `sql` holds outside a `$$` body, in order.

    A comment on its own line introduces the code AFTER it; a trailing one
    annotates the code BEFORE it. The two read opposite ways, so output that
    swaps them has changed what the comment says even when every word survives.
    So has output that moves it to a different token, which is why the subject
    is named by position among its spelling's occurrences and not by spelling
    (see `layout.comments.placements`).
    """
    return [Placement(*p) for p in _comments.placements(sql, scan_rules(dialect))]


def _placement_kept(a: list[Placement], b: list[Placement]) -> bool:
    """Whether every comment in `b` still says what its counterpart in `a` said:
    the same words about the same token, and a comment that led the code after
    it still does. A comment that trailed may come out heading its row (a
    comment after `SELECT` reads as a header), but only about the same token. One
    that sat right after a clause keyword may come out above it (the first item
    shares the keyword's row), never the reverse."""
    return len(a) == len(b) and all(
        x.text == y.text and x.subject == y.subject and (y.leads or not x.leads)
        and (x.after_keyword or not y.after_keyword)
        for x, y in zip(a, b, strict=True))


def comments_equal(a: str, b: str, dialect: str) -> bool:
    """Whether `b` carries the same comments as `a`, in the same order, each
    still own-line or trailing and each own-line one still above the same code.

    Text is compared, and placement only as far as it carries meaning. The
    layout deliberately MOVES a trailing comment to the end of the row above --
    where it sits is expected to change, what it says is not, and neither is
    whether it introduces the code below it or annotates the code above it.

    Comments inside a `$$` body are included: the body is one token to the
    tokenizer, and `comment_text` descends into it rather than leaving those
    comments to a structural check that casefolds them away.
    """
    try:
        return (comment_text(a, dialect) == comment_text(b, dialect)
                and _placement_kept(comment_placement(a, dialect), comment_placement(b, dialect)))
    except TokenError:
        # Unreachable through `format_sql`: input the tokenizer rejects fails to
        # parse first and is declined before this runs. Kept so a direct caller
        # gets a refusal rather than an exception -- if the comments cannot be
        # compared, the honest answer is that they were not verified.
        return False


def _overlaps(text: str, pos: int, stmt: str, lines: tuple[tuple[int, int], ...]) -> bool:
    """Whether `stmt`, sitting at `pos` in `text`, touches any of `lines`.

    Measured over the statement's content rather than the raw slice: a slice
    carries the blank lines that separated it from the one before, and counting
    those would make an empty line above a statement select it.
    """
    lead = len(stmt) - len(stmt.lstrip("\n"))
    body = stmt.strip("\n")
    if not body.strip():
        return False
    first = text.count("\n", 0, pos + lead) + 1
    last = first + body.count("\n")
    return any(start <= last and first <= end for start, end in lines)


def _cased_from_source(stmt: str, node, dialect: str, style, snippet: str) -> str:
    """The statement cased from its own source, or `Rewrite` if that is unsafe.

    Reached only when the render respelt something. The generator has already
    proved it cannot print this statement as written, so the choice is between
    passing it through untouched and formatting it the one way that cannot lose
    a spelling: from the source, changing nothing but keyword case.

    Every check the render had to pass is re-run here, because this output is
    not the one they were run against. A `Command` has no parse to tell grammar
    from content, so it is not eligible and falls straight through.
    """
    if _has_body(stmt, dialect) or not sourcecase.renders_from_source(node):
        # A body is excluded deliberately. Casing a whole procedure from source
        # would trade the layout of every clause in it for the one clause that
        # respelt, which is a worse outcome than passing it through.
        raise Rewrite(f"formatting respelled the statement near: {snippet}")
    # The house parse, which is what knows which calls are the author's own.
    house = _first_expression(sqlglot.parse(stmt, read=parse_dialect(dialect))) or node
    cased = sourcecase.recase(stmt, house, dialect, style.keyword_case)
    if (ast_equal(stmt, cased, dialect)
            and comments_equal(stmt, cased, dialect)
            and spelling_equal(stmt, cased, dialect)):
        return cased
    raise Rewrite(f"formatting respelled the statement near: {snippet}")


def _has_body(sql: str, dialect: str) -> bool:
    """Whether the statement carries a body sqlalign reformats internally.

    A `$$` body is one string literal to the tokenizer, and a `CREATE FUNCTION`
    with a `BEGIN ... END` body is the same shape spelled differently, so laying
    either out changes tokens for a reason that is not a rewrite. Both are
    already compared structurally. (A T-SQL procedure never comes here: its
    body statements are each checked on their own, `sqlalign.tsqlbody`.)
    """
    if plpgsql.split_body(sql, dialect) is not None:
        return True
    try:
        node = sqlglot.parse_one(sql, dialect=dialect)
    except Exception:
        return False
    return (isinstance(node, exp.Create)
            and str(node.args.get("kind") or "").upper() in {"PROCEDURE", "FUNCTION"})


def spelling_equal(a: str, b: str, dialect: str) -> bool:
    """Whether `b` spells everything the way `a` did.

    Compared after normalizing the three things sqlalign's settings choose --
    keyword case, optional `AS`, and synonym spellings -- so an ordinary
    reformat is equal and only a change the author did not ask for is not.
    """
    try:
        parts_a = plpgsql.split_body(a, dialect)
        parts_b = plpgsql.split_body(b, dialect)
        if parts_a is not None and parts_b is not None:
            return _plpgsql_spelling_equal(parts_a, parts_b, dialect)
        return (spelling.token_census(a, dialect)
                == spelling.token_census(b, dialect))
    except TokenError:
        return True     # unreadable input declines earlier; do not invent a reason


def _plpgsql_spelling_equal(parts_a, parts_b, dialect: str) -> bool:
    """The census for a statement with a `$$` body, clause against clause.

    A whole-statement census cannot do this. The tokenizer sees a body as one
    token, so it compares as opaque and sees nothing inside; descending into it
    compares a laid-out body against an unformatted one, and that differs for
    reasons which are not rewrites -- 102 tests said so. Clause by clause,
    against the clause it was rendered from, is the comparison that means
    something, and `body_clauses` splits both sides the same way by design.

    Until this existed, `_has_body` excluded these statements from the census
    outright, so a respelling inside a procedure had nothing catching it -- which
    is how `INTERVAL '14 days'` shipped as `'14 DAYS'` from inside one.
    """
    head_a, body_a, tail_a = parts_a
    head_b, body_b, tail_b = parts_b
    if (spelling.token_census(head_a + tail_a, dialect)
            != spelling.token_census(head_b + tail_b, dialect)):
        return False
    clauses_a = plpgsql.body_clauses(body_a, dialect)
    clauses_b = plpgsql.body_clauses(body_b, dialect)
    if len(clauses_a) != len(clauses_b):
        return False
    return all(spelling.token_census(x, dialect) == spelling.token_census(y, dialect)
               for x, y in zip(clauses_a, clauses_b, strict=False))


def ast_equal(a: str, b: str, dialect: str) -> bool:
    """AST-equality safety check. sqlglot sees a `$$…$$` body as one opaque
    string, so raw AST comparison would reject any body reformatting. When both
    sides are dollar-quoted function/procedure bodies, compare structurally
    instead: header+tail as AST, each embedded SQL statement as AST,
    and skeleton statements whitespace/case-insensitively."""
    if dialect == "tsql" and (go_lines(a) or go_lines(b)):
        # `GO` is a batch separator, not SQL, and sqlglot swallows the FOLLOWING
        # statement into it as a string literal, so a whole-file parse compares
        # nonsense. Compare batch by batch instead, and compare the separators
        # themselves so a dropped or added GO is still caught.
        batches_a, seps_a = _split_go_batches(a)
        batches_b, seps_b = _split_go_batches(b)
        if seps_a != seps_b or len(batches_a) != len(batches_b):
            return False
        return all(_raw_ast_equal(x, y, dialect)
                   for x, y in zip(batches_a, batches_b, strict=False))

    parts_a = _dollar_create_parts(a, dialect)
    parts_b = _dollar_create_parts(b, dialect)
    if parts_a is not None and parts_b is not None:
        return _plpgsql_ast_equal(parts_a, parts_b, dialect)
    return _raw_ast_equal(a, b, dialect)


def _plpgsql_ast_equal(parts_a, parts_b, dialect: str) -> bool:
    head_a, body_a, tail_a = parts_a
    head_b, body_b, tail_b = parts_b
    # header + tail form an empty-body CREATE that parses: compares signature,
    # RETURNS and LANGUAGE while ignoring the (reformatted) body.
    if not _raw_ast_equal(head_a + tail_a, head_b + tail_b, dialect):
        return False
    clauses_a = plpgsql.body_clauses(body_a, dialect)
    clauses_b = plpgsql.body_clauses(body_b, dialect)
    if len(clauses_a) != len(clauses_b):
        return False
    for x, y in zip(clauses_a, clauses_b, strict=False):
        # Skeleton/plain statements differ only by keyword case + whitespace.
        if plpgsql.norm_skeleton(x) == plpgsql.norm_skeleton(y):
            continue
        # Otherwise it is a reformatted SQL statement (token-level changes such
        # as `<>`→`!=`): the control words glued to its front (`IF c THEN`,
        # `ELSE`, `BEGIN`) are compared as skeleton text, the statement after
        # them as ASTs.
        head_x, rest_x = plpgsql.split_heads(x, dialect)
        head_y, rest_y = plpgsql.split_heads(y, dialect)
        if (plpgsql.norm_skeleton(head_x) == plpgsql.norm_skeleton(head_y)
                and _raw_ast_equal(rest_x, rest_y, dialect)):
            continue
        return False
    return True


def _split_prefix(text: str, *, slash: bool = False) -> tuple[str, str]:
    """Split leading trivia (whitespace + full comment lines/blocks) from the body.

    The prefix is everything before the first real SQL token; it is preserved
    verbatim across formatting so leading comments and blank lines survive --
    EXCEPT the horizontal whitespace immediately before that token, which the
    layout owns and re-creates. Keeping it made formatting non-idempotent for
    any style whose first line is indented: `clause_keyword_align="river"` emits
    `  SELECT`, and re-formatting that output preserved those two columns as
    prefix and then indented the river on top of them, two columns further right
    every pass. House output starts at column 0, which is why it never showed.
    """
    i, n = 0, len(text)
    while i < n:
        ch = text[i]
        if ch in " \t\r\n":
            i += 1
        elif text.startswith("--", i) or (slash and text.startswith("//", i)):
            nl = text.find("\n", i)
            i = n if nl == -1 else nl + 1
        elif text.startswith("/*", i):
            depth, i = 1, i + 2
            while i < n and depth:
                if text.startswith("/*", i):
                    depth, i = depth + 1, i + 2
                elif text.startswith("*/", i):
                    depth, i = depth - 1, i + 2
                else:
                    i += 1
        else:
            break
    # Give back the indent on the first token's own line: the layout re-creates
    # it, and keeping it here would compound it on every pass.
    # A space after a block comment on the same line is not an indent: it stays.
    indent = len(text[:i]) - len(text[:i].rstrip(" \t"))
    if indent and text[:i - indent] and not text[:i - indent].endswith("\n"):
        indent = 0
    return text[:i - indent], text[i - indent:]


def _split_trailing_comment(stmt: str, *, dialect: str) -> tuple[str, str]:
    """Split a trailing `; <comment>` suffix off `stmt`.

    Returns (head, suffix) where `head` runs through the terminating ';' and
    `suffix` is everything after it (whitespace + the same-line comment),
    preserved verbatim. If there is no such trailing comment, returns (stmt, "").
    Peeling the comment lets the statement body format cleanly instead of the
    comment (which parses as a stray node) tripping the safety net.

    The suffix is a `;` outside every string, quoted name and comment, then
    whitespace, then one `--` or `/* */` comment (`//` too where the dialect
    has it) that runs to the end of the statement. Found with the splitter's
    scanner, so a `; -- x` inside a string literal is not one.
    """
    rules = scan_rules(dialect)
    n = len(stmt)
    i = 0
    semi = -1
    opaque = regions(stmt, rules)
    while i < n:
        end = opaque.get(i)
        if end is None:
            if stmt[i] == ";":
                semi = i
            i += 1
            continue
        if (semi >= 0 and stmt[i] in "-/" and not stmt[end:].strip()
                and not stmt[semi + 1:i].strip()):
            return stmt[:semi + 1], stmt[semi + 1:]
        i = end
    return stmt, ""


def _format_statement(stmt: str, dialect: str, style: Style) -> str:
    """Lay out one statement. Raises Unsupported for constructs we pass through."""
    slash = scan_rules(dialect).slash_comment
    stmt_head, suffix = _split_trailing_comment(stmt, dialect=dialect)
    prefix, body = _split_prefix(stmt_head, slash=slash)
    # `parse_dialect` layers house parse-time overrides (e.g. DATE_TRUNC's
    # case-preserving unit: see casing.py) on top of the stock dialect; only
    # this one parse (which builds the tree layout_statement renders) uses it.
    node = _first_expression(sqlglot.parse(body, read=parse_dialect(dialect)))
    if node is None:
        return stmt

    # Comment pre-pass: recover each embedded comment's original
    # style+text from `body`, reattach it to the select-list item it authorially
    # leads/trails (annotating that item's `meta` for select.py to emit), and
    # strip every `node.comments` so render_expr can't re-emit sqlglot's
    # wrong-styled version. Declines (Unsupported) any comment position it does
    # not model -> whole-statement passthrough. A no-op when there are none.
    _comments.process(node, body, dialect)

    # Layout handlers take the Width knob only; `align` is a pure emit-time
    # choice, so it is applied in render() and never threaded through handlers.
    # Comma position is relocated on the IR (each separator comma is its own
    # tagged Seg) after layout and before render, so alignment resolves against
    # the final segment text: see commas.py for why this is not a text pass.
    lines = layout_statement(node, dialect, style.width)
    lines = apply_comma_position(lines, style.comma_position)
    lines = apply_align_targets(lines, style.align_targets)
    core = render(lines, align=style.align)
    if core.endswith("\n"):
        core = core[:-1]                       # render always appends one newline

    body_stripped = body.rstrip()
    trailing_ws = body[len(body_stripped):]
    terminator = ";" if body_stripped.endswith(";") else ""
    if terminator:
        # A `--` comment runs to end of line, so a terminator placed after one
        # is inside it and the statement is left unterminated.
        cut = _terminator_column(core, dialect)
        return prefix + core[:cut] + terminator + core[cut:] + trailing_ws + suffix
    return prefix + core + terminator + trailing_ws + suffix


def _check_tokens(stmt: str, formatted: str, dialect: str, style: Style, parsed) -> None:
    """Decline the statement when its tokens changed beyond the allowances."""
    try:
        change = tokenguard.first_change(stmt, formatted, dialect, style, parsed)
    except TokenError:
        change = "output does not tokenize"
    if change:
        raise Unsupported(change)


def _terminator_column(core: str, dialect: str) -> int:
    """Where the statement terminator belongs in `core` -- the end, unless the
    text ends INSIDE a line comment, in which case just before it."""
    from sqlalign.layout.comments import scan_comments

    for c in scan_comments(core, scan_rules(dialect)):
        if c.style == "line" and c.end >= len(core):
            return len(core[:c.start].rstrip())
    return len(core)


def _body_is_multiline(piece: str, *, slash: bool = False) -> bool:
    """Whether a statement's own body spans more than one line, ignoring any
    leading blank/comment lines (a single-line statement with a leading `--`
    header, or a Snowflake `//` one, is still single-line) and inline trailing
    comments."""
    headers = ("--", "/*", "//") if slash else ("--", "/*")
    lines = piece.split("\n")
    i = 0
    while i < len(lines) and (not lines[i].strip() or lines[i].lstrip().startswith(headers)):
        i += 1
    return sum(1 for line in lines[i:] if line.strip()) > 1


def _join_statements(entries, blanks=None):
    """Concatenate formatted statement pieces, normalizing the vertical gap
    between them. Inter-statement whitespace
    lives in each statement's own leading prefix (the splitter keeps the
    newline after a `;` with the *following* statement), so the gap before
    statement N is its leading run of newlines. Rule: put exactly one blank
    line between two statements only when BOTH are multi-line (#11's INSERT +
    UPDATE); otherwise preserve the input's adjacency — a single-line
    statement beside anything stays adjacent (#23–#25's grouped utility
    statements, incl. a single-line index next to a wrapped one). `entries` is
    `(text, is_statement, is_multiline, laid_out)`; trivia (comment-only/whitespace,
    `is_statement` False) neither carries spacing rules nor updates the
    previous-statement state.

    An explicit `Style.blank_lines_between_statements` (`blanks`) overrides that
    rule with a fixed count between EVERY pair, regardless of shape."""
    pieces = []
    prev_seen = False                              # a real statement has been emitted
    prev_ml = None                                 # multi-line-ness of the previous real statement
    last_is_stmt = False                           # the last piece emitted is a statement
    prev_laid = False                              # the previous real statement was laid out
    for text, is_stmt, is_ml, laid in entries:
        if is_stmt and prev_seen:
            lead = len(text) - len(text.lstrip("\n"))
            # The gap can sit on either side: a statement whose final line is
            # a trailing comment (`...; -- note`) ends with its own newline, and
            # the next one then starts with none. Counting only the next side
            # left such a pair without its blank line (#180). Only a statement's
            # own newline counts: a trivia piece (a `--lines` statement outside
            # the range) is emitted byte-identical, newline included.
            # Two statements written on one line (`select 1; select 2`) are a
            # gap of their own: each starts its own line, but only when one of
            # the two is laid out. Between statements the tool left as written
            # (verbatim, declined, skipped, case only) the text stays as written.
            same_line = (last_is_stmt and lead == 0 and not pieces[-1].endswith("\n")
                         and (laid or prev_laid))
            if lead > 0 or same_line or (last_is_stmt and pieces[-1].endswith("\n")):
                sep = ("\n" * (blanks + 1) if blanks is not None
                       else "\n\n" if prev_ml and is_ml else "\n" if same_line else None)
                if sep is not None:
                    # `\n` ends the previous line; each further one is a blank line.
                    pieces[-1] = pieces[-1].rstrip("\n" if not same_line else " \t")
                    text = sep + (text.lstrip(" \t") if same_line else text[lead:])
        pieces.append(text)
        last_is_stmt = is_stmt
        if is_stmt:
            prev_ml, prev_seen, prev_laid = is_ml, True, laid
    return "".join(pieces)


def format_sql(text: str, dialect: str = "postgres", style: Style = HOUSE,
               lines: tuple[tuple[int, int], ...] | None = None) -> FormatResult:
    """Format `text`. `style` carries every knob; it is also published as the
    ambient render style for the duration of the call so `render_expr` (called
    from ~57 handler sites) can read output-spelling knobs without every handler
    signature having to carry them.

    `lines` narrows the work to statements overlapping the given 1-based
    inclusive line ranges; everything else comes back byte-identical. Whole
    statements, because half a statement does not parse -- a range that starts
    mid-statement formats that statement entire.
    """
    if dialect not in SUPPORTED_DIALECTS:
        # Refuse rather than mis-format. The handlers emit keywords chosen for
        # the verified dialects, and the AST check cannot catch one that is
        # invalid for the target engine: see SUPPORTED_DIALECTS.
        raise ValueError(
            f"unsupported dialect {dialect!r}; sqlalign supports "
            f"{', '.join(sorted(SUPPORTED_DIALECTS))}")
    if text.startswith(BOM):
        # SSMS saves UTF-8 with a byte-order mark. Left in, it reaches the parser
        # as part of the first statement, which then fails to parse in every such
        # file. It is not SQL, so it is set aside and put back exactly as found.
        result = format_sql(text[len(BOM):], dialect, style, lines)
        return result._replace(text=BOM + result.text)
    with render_style(style):
        if not style.protect_templating:
            return _format_all(text, dialect, style, lines)
        # Templated SQL (dbt/Jinja, `{name}`, sqlmesh `@macro`) does not parse. Mask
        # each expression with a same-WIDTH placeholder so every alignment column is
        # computed against the real width, format normally, then restore. The whole
        # pipeline: layout, alignment, and the AST safety check: runs on the masked
        # text, which is ordinary SQL; masking is a bijection over identical
        # character positions, so equality of the masked forms is equality of the
        # originals.
        unmaskable: list[int] = []
        masked, replacements = templating.mask(text, dialect, unmaskable)
        if not replacements and not unmaskable:
            return _format_all(text, dialect, style, lines)
        # Masking replaces each template expression with a placeholder of the
        # same width, so character offsets are the same on both sides, and so are
        # line numbers unless a template spans lines.
        result = _format_all(masked, dialect, style, lines, tuple(unmaskable),
                             text, replacements)
        # Rebuilt for the unmasked text only; the counts ride through unchanged.
        # Dropping them blinded --report and --max-declines for every templated
        # file, which is most of a dbt project.
        # The warnings quote statements and tokens: they name the template, not
        # the placeholder that stood in for it.
        return FormatResult(templating.unmask(result.text, replacements),
                            [templating.unmask(w, replacements) for w in result.warnings],
                            result.statements, result.declines, result.outcomes)


class Attempt(NamedTuple):
    """What became of one statement: its output text, its outcome (one of
    OUTCOMES, or None when it was declined or skipped and the text is the
    source), whether it counts as a statement, whether its output still needs
    the file-level literal check, and the warnings and declines it raised."""

    text: str
    outcome: str | None
    is_statement: bool
    check: bool
    warnings: tuple[str, ...] = ()
    declines: tuple[Decline, ...] = ()
    inner: tuple[str | None, ...] = ()      # a procedure's body statements, by outcome


def _declined(stmt: str, snippet: str, exc: Exception, dialect: str, line: int) -> Attempt:
    """The attempt for a statement whose formatting raised `exc`: the statement
    as written, and the reason named, with the line the statement starts on.
    Verbatim by decision is not a decline."""
    if isinstance(exc, Verbatim):
        # A command left as written by decision (`VACUUM`, `SET ROLE`,
        # `CALL`): not a gap to warn about, count against --max-declines
        # or ask an issue for.
        return Attempt(stmt, "verbatim", True, False)
    if isinstance(exc, Unsupported):
        # The reason rides in the message so `--report` can name the
        # construct, not just count the declines.
        return Attempt(stmt, None, True, False,
                       (f"line {line}: unsupported construct ({exc}), passed through: {snippet}",),
                       (Decline("unsupported", str(exc)),))
    if isinstance(exc, SafetyError):
        # If sqlglot cannot round-trip the input through its own
        # generator, no formatter could satisfy the check and the fault
        # is upstream: report it as such rather than as a semantic
        # change, which means sqlalign's renderer is wrong.
        # A procedure is not parsed whole, so the round trip says nothing about it.
        whole_procedure = dialect == "tsql" and tsqlbody.is_procedure(stmt)
        if not whole_procedure and not _round_trips(stmt, dialect):
            return Attempt(stmt, None, True, False,
                           (f"line {line}: sqlglot cannot round-trip this statement, "
                            f"passed through unformatted: {snippet}",),
                           (Decline("upstream", "sqlglot round-trip is unstable"),))
        if isinstance(exc, Rewrite):
            warning = (f"line {line}: formatting would respell this statement, passed "
                       f"through unformatted: {snippet}")
            decline = Decline("safety", "output would respell the statement")
        elif isinstance(exc, CommentLoss):
            warning = (f"line {line}: formatting would change a comment, passed through "
                       f"unformatted: {snippet}")
            decline = Decline("safety", "output would change a comment")
        else:
            warning = (f"line {line}: formatting would change semantics (a sqlalign bug, "
                       f"please report), passed through unformatted: {snippet}")
            decline = Decline("safety", "output would differ semantically")
        return Attempt(stmt, None, True, False, (warning,), (decline,))
    # a real bug: surface it, but keep formatting the file
    return Attempt(stmt, None, True, False,
                   (f"line {line}: internal formatter error, passed through (please "
                    f"report): {type(exc).__name__}: {exc}",),
                   (Decline("error", type(exc).__name__),))


# What T-SQL looks like to another dialect's parser: a bracketed name, `TOP n`,
# or a `GO` line. Looked for outside strings and comments only.
_TSQL_SIGNS = re.compile(
    r"\[[A-Za-z_][\w ]*\]|\bselect\s+(?:distinct\s+)?top\s+[\d(]|^[ \t]*go[ \t]*$",
    re.IGNORECASE | re.MULTILINE)
_NOT_CODE = re.compile(r"'(?:[^']|'')*'|--[^\n]*|/\*.*?\*/", re.DOTALL)
# A word after which `[x]` is a name, not a subscript of what came before.
_BEFORE_A_NAME = frozenset({
    "select", "distinct", "from", "join", "into", "update", "table", "exec", "execute", "on",
    "and", "or", "where", "by", "as", "set", "with", "insert", "delete", "then", "else", "when",
    "case", "union", "all", "having", "exists", "in", "not", "is", "top", "view", "procedure",
    "proc", "function", "index", "values"})
_LAST_WORD = re.compile(r"(\w+)\s*$")


def _looks_like_tsql(stmt: str) -> bool:
    """Whether `stmt` uses what only T-SQL spells: `[name]` (not `arr[i]` or `arr [i]`,
    a subscript of what precedes it), `TOP n` or a `GO` line, outside any string."""
    code = _NOT_CODE.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), stmt)
    for m in _TSQL_SIGNS.finditer(code):
        if m.group()[0] != "[":
            return True
        before = code[:m.start()].rstrip()
        word = _LAST_WORD.search(before)
        if before and before[-1] in "])\"":
            continue                                    # a subscript of what precedes it
        if word is None or word.group(1).lower() in _BEFORE_A_NAME:
            return True
    return False


def _parse_failure(stmt: str, original: str, exc: Exception, dialect: str, line: int,
                   snippet: str) -> str:
    """The warning for a statement sqlglot could not parse: where it failed, and the
    token it failed on, which is not where the statement starts. `stmt` is what
    sqlglot read and `original` what was written (they differ by the masked
    templates, which may span lines). Under the default dialect, T-SQL's own
    spellings add a pointer to `--dialect tsql`."""
    errors = getattr(exc, "errors", None) or [{}]
    at, token = errors[0].get("line"), errors[0].get("highlight")
    if at:
        # sqlglot counts from the statement's own first line, blank ones included.
        reached = len("".join(stmt.splitlines(keepends=True)[:at - 1]))
        line += original[:reached].count("\n") - original[:len(original) - len(original.lstrip())
                                                         ].count("\n")
    near = f" near {token.strip()!r}" if token and token.strip() else ""
    hint = (", which looks like T-SQL: try --dialect tsql"
            if dialect == "postgres" and _looks_like_tsql(original) else "")
    return f"line {line}: parse error{near}{hint}, passed through: {snippet}"


# Characters an operator is made of: next to a template that starts or ends with one,
# they are one token (`<@b` is "contained by"), and a space between them changes it.
_GLUING = frozenset("<>=~!#%^&|+-*/?@")


def _template_edges_kept(masked: str, formatted: str, templates: dict[str, str]) -> bool:
    """Whether every template in `formatted` touches an operator character exactly
    where it did in `masked`, where its own first or last character is one."""
    pattern = re.compile("|".join(re.escape(p) for p in sorted(templates, key=len, reverse=True)))

    def edges(text: str) -> list[tuple[str, bool, bool]]:
        found = []
        for m in pattern.finditer(text):
            original = templates[m.group()]
            before = text[m.start() - 1] if m.start() else ""
            after = text[m.end()] if m.end() < len(text) else ""
            found.append((m.group(), original[0] in _GLUING and before in _GLUING,
                          original[-1] in _GLUING and after in _GLUING))
        return found

    return edges(masked) == edges(formatted)


def attempt_statement(stmt: str, dialect: str, style: Style, line: int,
                      original: str | None = None) -> Attempt:
    """The statement formatted, with a clause it cannot parse carried as written
    (`sqlalign.carried`) when the ordinary attempt declined."""
    result = _attempt(stmt, dialect, style, line, original)
    if result.outcome is None and result.declines and result.declines[0].kind != "skipped":
        carried_result = carried.attempt(stmt, dialect, style, line, result, attempt_statement)
        if carried_result is not None:
            return carried_result
    return result


def _attempt(stmt: str, dialect: str, style: Style, line: int,
             original: str | None = None) -> Attempt:
    """Format one statement and run every safety check on it. Nothing a single
    statement does may abort the file: an unsupported construct, a render that
    would change what the statement means, and an outright bug each degrade to
    the statement as written plus a warning. `line` is where it starts, which every
    warning names. `original` is the statement as written when `stmt` is the masked
    form of it, so a line number counts the lines of the template too. A T-SQL
    procedure's own body statements come through here too, one at a time
    (`sqlalign.tsqlbody`)."""
    slash = scan_rules(dialect).slash_comment
    prefix, rest = _split_prefix(stmt, slash=slash)
    _, skip_suffix = _split_trailing_comment(stmt, dialect=dialect)
    if _SKIP_RE.search(prefix) or _SKIP_RE.search(skip_suffix):
        # Skip directive: byte-identical, no parse, no layout, no warning.
        # Counted as a decline under its own `kind`, so a report can tell an
        # opt-out from a gap in the tool.
        return Attempt(stmt, None, True, False, (), (Decline("skipped", "-- sqlalign: skip"),))
    if verbatim.is_verbatim(rest, dialect):
        return Attempt(stmt, "verbatim", True, False)
    snippet = _name(stmt)
    if templating.is_header(rest):
        # sqlmesh's `MODEL (...)` / `AUDIT (...)` block holds properties, not SQL:
        # carried through as written, and the query after it is formatted.
        return Attempt(stmt, "verbatim", True, False)
    if dialect == "tsql" and tsqlbody.is_procedure(stmt):
        # sqlglot parses a procedure body it has no grammar for as raw text, or
        # not at all, so the procedure is not parsed whole: its header is, and
        # each body statement is formatted and checked on its own.
        try:
            formatted, warnings, declines, inner = tsqlbody.format_procedure(
                stmt, dialect, style, line, original)
        except Exception as exc:
            return _declined(stmt, snippet, exc, dialect, line)
        return Attempt(formatted, _outcome(stmt, formatted), True, True, warnings, declines, inner)
    try:
        parsed = sqlglot.parse(stmt, read=dialect)
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError) as exc:
        return Attempt(stmt, None, True, False,
                       (_parse_failure(stmt, original or stmt, exc, dialect, line, snippet),),
                       (Decline("parse", "parse error"),))
    if _first_expression(parsed) is None:
        return Attempt(stmt, "unchanged", False, False)   # comment-only: silent passthrough
    literals = None
    try:
        # Scoped to the statement: a spelling may only be restored from the
        # statement it was written in.
        literals = set_source(stmt, dialect)
        aliasguard.check(parsed, stmt, dialect, _guard_tokenizer(dialect))
        node0 = _first_expression(parsed)
        is_dollar = (plpgsql.is_dollar_create(node0, dialect)
                     and plpgsql.split_body(stmt, dialect) is not None)
        if is_dollar and not style.format_dollar_bodies:
            # Opted out (--no-format-bodies): leave the whole procedure
            # byte-identical. Not a decline, so no warning is emitted.
            return Attempt(stmt, "verbatim", True, False)
        body = None
        if is_dollar:
            formatted, body = plpgsql.format_create(stmt, node0, dialect, style, line)
        else:
            formatted = _format_statement(stmt, dialect, style)
        if style.keyword_case != "upper":
            formatted = keywordcase.apply(
                formatted,
                keywordcase.identifier_names(stmt, dialect) | (body.kept if body else set()),
                style.keyword_case, dialect,
                keywordcase.user_calls(stmt, formatted, dialect))
        if not ast_equal(stmt, formatted, dialect):
            raise SafetyError(f"formatting changed semantics near: {snippet}")
        # Comments are not in the AST, so the check above passes whether
        # or not they survived. Without this one, dropping a comment is
        # invisible to every safety check in the engine.
        if not comments_equal(stmt, formatted, dialect):
            raise CommentLoss(f"formatting changed a comment near: {snippet}")
        # The AST check cannot see a rewrite sqlglot's own parser makes:
        # both sides go through it and collapse to one tree, so
        # `ALTER COLUMN x TYPE t` printed as `SET DATA TYPE t` compares
        # equal. Comparing tokens catches it. A statement with a `$$`
        # body is compared clause by clause rather than as one token
        # stream -- see `_plpgsql_spelling_equal`.
        if not spelling_equal(stmt, formatted, dialect):
            formatted = _cased_from_source(stmt, node0, dialect, style, snippet)
        _check_tokens(stmt, formatted, dialect, style, parsed)
    except Exception as exc:
        return _declined(stmt, snippet, exc, dialect, line)
    finally:
        if literals is not None:
            reset_source(literals)
    if body is None:
        return Attempt(formatted, _outcome(stmt, formatted), True, True)
    return Attempt(formatted, _outcome(stmt, formatted), True, True, tuple(body.warnings),
                   tuple(body.declines), tuple(body.inner))


def _format_all(text: str, dialect: str, style: Style,
                lines: tuple[tuple[int, int], ...] | None = None,
                unmaskable: tuple[int, ...] = (), source: str | None = None,
                templates: dict[str, str] | None = None) -> FormatResult:
    """Format every statement of `text`. `unmaskable` holds the offsets of template
    expressions `templating.mask` could not stand a placeholder in for: the
    statement holding one is passed through as written, the rest is formatted.
    When `text` is masked, `source` is the original (same offsets, so its line
    numbers are the real ones) and `templates` maps each placeholder to what it
    stands for."""
    source = text if source is None else source
    warnings, out, declines, outcomes = [], [], [], []
    statements = 0
    pos = 0

    # For each formatted statement: its output entry, its source text and its
    # place in `outcomes`, so the file-level check below can undo just that one.
    formatted_at: list[tuple[int, str, int, int]] = []

    def emit(piece, is_statement, laid_out=False):
        out.append((piece, is_statement,
                    _body_is_multiline(piece, slash=scan_rules(dialect).slash_comment),
                    laid_out))

    for stmt in split_statements(text, dialect):
        if lines is not None and not _overlaps(text, pos, stmt, lines):
            # Outside the requested range: byte-identical, and not counted.
            # Emitted as trivia rather than as a statement so the blank-line
            # rule does not adjust the space around something the caller did
            # not ask to have touched.
            emit(stmt, False)
        elif not stmt.strip().rstrip(";").strip():
            emit(stmt, False)
        elif dialect == "tsql" and _GO_ONLY.fullmatch(stmt.strip()):
            emit(stmt, False)      # batch separator: trivia, preserved verbatim
        else:
            statements += 1
            content_off = len(stmt) - len(stmt.lstrip())
            line = source[: pos + content_off].count("\n") + 1
            if any(pos <= at < pos + len(stmt) for at in unmaskable):
                result = Attempt(
                    stmt, None, True, False,
                    (f"line {line}: templating not maskable, passed through: {_name(stmt)}",),
                    (Decline("unsupported", "templating not maskable"),))
            else:
                result = attempt_statement(stmt, dialect, style, line,
                                           source[pos:pos + len(stmt)])
                if (templates and result.outcome is not None and result.text != stmt
                        and not _template_edges_kept(stmt, result.text, templates)):
                    # The safety checks compare the masked forms, so a placeholder
                    # standing where text was glued to an operator is invisible to
                    # them. This one reads the edges of every template instead.
                    result = Attempt(
                        stmt, None, True, False,
                        (f"line {line}: a template sits inside an operator, passed through: "
                         f"{_name(stmt)}",),
                        (Decline("unsupported", "a template sits inside an operator"),))
            warnings.extend(result.warnings)
            declines.extend(result.declines)
            if result.outcome is not None:
                outcomes.append(result.outcome)
                if result.check:
                    formatted_at.append((len(out), stmt, len(outcomes) - 1, line))
            # A procedure's body statements count as statements of their own, so
            # `--report` adds up: each is an outcome or a decline.
            statements += len(result.inner)
            outcomes.extend(o for o in result.inner if o is not None)
            emit(result.text, result.is_statement, _laid_out(stmt, result))
        pos += len(stmt)
    joined = _join_statements(out, style.blank_lines_between_statements)
    if joined != text and not file_opaque_equal(text, joined, dialect):
        # Name the statement(s) whose own output changed a literal or comment
        # and pass just those through; the rest of the file keeps its format.
        # A file where no single statement is at fault (a wrong cut) is still
        # passed through whole.
        bad = [(at, stmt, idx, line) for at, stmt, idx, line in formatted_at
               if out[at][0] != stmt and not file_opaque_equal(stmt, out[at][0], dialect)]
        for at, stmt, idx, line in bad:
            out[at] = (stmt, True,
                       _body_is_multiline(stmt, slash=scan_rules(dialect).slash_comment), False)
            outcomes[idx] = None
            warnings.append(f"line {line}: formatting would change a string literal or "
                            f"comment, passed through unformatted (please report): {_name(stmt)}")
            declines.append(Decline("safety", "output would change a string literal or comment"))
        joined = _join_statements(out, style.blank_lines_between_statements)
        if not bad or not file_opaque_equal(text, joined, dialect):
            reason = "output would change a string literal or comment"
            warnings.append("line 1: formatting would change a string literal or comment, "
                            "file passed through unformatted (please report)")
            return FormatResult(text, warnings, statements,
                                (Decline("safety", reason),) * statements)
    return FormatResult(joined, warnings, statements, tuple(declines),
                        tuple(o for o in outcomes if o is not None))
