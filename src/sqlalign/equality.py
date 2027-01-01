"""Do these two texts say the same? The checks a statement's output must pass against its
source: the syntax tree (`ast_equal`), the comments and where each sits
(`comments_equal`), string literals and comments over the whole file
(`file_opaque_equal`) and the author's spelling (`spelling_equal`). Beside them, what
puts the author's own literal prefixes back before the two are compared.

`sqlalign.tokenguard` is the check token by token; `sqlalign.formatter` runs them all
and decides what a failure declines.
"""

import contextlib
import textwrap
from collections.abc import Mapping
from functools import lru_cache
from types import MappingProxyType
from typing import NamedTuple

import sqlglot
from sqlglot import exp
from sqlglot.errors import TokenError
from sqlglot.tokens import TokenType

from sqlalign import (
    dateparts,
    grantwords,
    keywords,
    keywordvalues,
    plpgsql,
    plpgsqltext,
    scripting,
    sourcecase,
    spelling,
    sqlcache,
    tokenguard,
    verbatimcase,
)
from sqlalign.casing import (
    LOOSER_THAN_CAST,
    active_style,
    house_trees,
    is_builtin_function,
    is_partition_method,
    is_table_hint,
    parse_dialect,
)
from sqlalign.layout import comments as _comments
from sqlalign.scan import (
    opens_body,
    scan_comments,
    scan_rules,
    split_prefix,
)
from sqlalign.splitter import (
    go_lines,
    split_statements,
)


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
    an expression are both renderer bugs, but they are not the same bug. `where`
    names the comment's place when it says more than that one changed.
    """

    def __init__(self, message: str, where: str = ""):
        super().__init__(message)
        self.where = where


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
    exp.Join: ("hint",),
    exp.ColumnPosition: ("position",),     # `ADD COLUMN a INT FIRST`, `AFTER b`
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
    # `EXTRACT(month FROM d)` and T-SQL's `DATEPART(month, d)`: the unit is a word of
    # the grammar from a closed set, kept as a Var in the case it was written in.
    exp.Extract: ("this",),
    # A COPY option and its word value (`csv`, `ignoreheader`, `format as parquet`): grammar
    # words, cased with the statement. sqlglot pairs the words of a run of options oddly
    # (`csv ignoreheader`, then `1 format`), so both sides of a pair can be one.
    exp.CopyParameter: ("this", "expression"),
    exp.Credentials: ("iam_role",),         # `iam_role default`: DEFAULT is the keyword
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


def _command_words(text: str, dialect: str) -> str:
    """A `Command`'s raw text as the tokenizer reads it: keywords and names
    casefolded, strings, quoted names and numbers exact with their quote and
    prefix kind, and only the whitespace that changes the reading kept (see
    `sqlcache.stream`). The layout now breaks a statement sqlglot cannot parse
    across lines (`CREATE TABLE ... TABLESPACE x`), which is no change of meaning.
    Text the tokenizer rejects is compared as written, case aside."""
    try:
        words = sqlcache.stream(text, dialect, lambda toks, k: False)
    except sqlcache.PARSE_FAILURES:
        return _casefold_outside_quotes(text)
    return " ".join(f"{kind}:{shown if kind in sqlcache.EXACT_KINDS else shown.casefold()}"
                    f"{'~' + gap if gap else ''}" for kind, shown, gap in words)


def _grant_words(command: exp.Command, dialect: str) -> bool:
    """Set a `GRANT` or `REVOKE` read as raw text to its words, the statement's own
    folded and every name exact: a table called `Comment` is not the keyword, so
    printing it `COMMENT` is a change. False for any other command."""
    this, rest = command.args.get("this"), command.args.get("expression")
    if not isinstance(this, str) or not (rest is None or isinstance(rest, str)):
        return False
    text = f"{this} {rest or ''}"
    try:
        flags = grantwords.keyword_flags(text, dialect)
        words = sqlcache.stream(text, dialect, lambda toks, k: False)
    except sqlcache.PARSE_FAILURES:
        return False
    if flags is None:
        return False
    command.set("this", " ".join(
        f"{kind}:{shown.casefold() if flag else shown}{'~' + gap if gap else ''}"
        for flag, (kind, shown, gap) in zip(flags, words, strict=True)))
    command.set("expression", "")
    return True


def _respelt_call(call: exp.Anonymous, dialect: str) -> bool:
    """Whether the formatter may change the case of `call`'s name: it is an
    unqualified built-in of `dialect`, a partition method or a table hint."""
    parent = call.parent
    return (isinstance(call.this, str)
            and not (isinstance(parent, exp.Dot) and call is parent.expression)
            and (is_builtin_function(call.this, dialect) or is_partition_method(call)
                 or is_table_hint(call)))


# Databricks reads an option's word by its case unless it is one of these fixed switch words.
_SWITCH_WORDS = keywordvalues.WITH_VALUES | {"AUTO"}


def _fold_option_words(prop: exp.Property, dialect: str) -> None:
    """Fold the `Var` name and value of `prop` that `keyword_case` may change. Postgres,
    Redshift and Snowflake fold an unquoted word themselves, so any keyword is one of them.
    A T-SQL value can name an object (`filestream_on = Off`), so only its option says it is
    a keyword (`keywordvalues.is_value`, which `_normalize` asks of every word). Databricks
    keeps a key's case, and a value's unless it is a switch."""
    words = keywords.KEYWORDS[dialect]
    names = frozenset() if dialect == "databricks" else words
    values = {"databricks": _SWITCH_WORDS, "tsql": frozenset()}.get(dialect, words)
    for arg_name, foldable in (("this", names), ("value", values)):
        part = prop.args.get(arg_name)
        if (isinstance(part, exp.Var) and isinstance(part.this, str)
                and part.this.upper() in foldable):
            part.set("this", part.this.casefold())


def _normalize(node, dialect: str, options_exact: bool = False):
    for ident in keywordvalues.unnamed_types(node, dialect):    # `F(INT)`: a type's case
        ident.set("this", ident.this.casefold())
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
        if isinstance(e, exp.Cast) and isinstance(e.this, exp.Paren) and isinstance(
                e.this.this, LOOSER_THAN_CAST):
            # `mod(a, b)::int` prints `(a % b)::INT`: the parentheses `::` needs
            # around an operator are not in the tree that came from `MOD(...)`.
            e.set("this", e.this.this)
        if (isinstance(e, exp.Properties) and isinstance(e.parent, exp.Create)
                and isinstance(e.parent.this, exp.UserDefinedFunction)):
            # A routine's `STABLE`, `LANGUAGE` and `RETURNS` have no order that
            # means anything: Redshift's docs put `STABLE` before the body and
            # `LANGUAGE` after it, and the header is printed `LANGUAGE`, then
            # `STABLE`, then `AS`.
            e.set("expressions", sorted(e.expressions, key=repr))
        if isinstance(e, (exp.BackupProperty, exp.AutoRefreshProperty)) and isinstance(
                e.this, exp.Var):
            e.this.set("this", e.this.name.casefold())     # `BACKUP NO`: YES and NO are words
        if isinstance(e, exp.Reference) and e.args.get("options"):
            e.set("options", [o.casefold() if isinstance(o, str) else o
                              for o in e.args["options"]])    # `ON DELETE CASCADE`: words
        if isinstance(e, exp.ColumnDef) and isinstance(e.args.get("output"), str):
            e.set("output", e.args["output"].casefold())    # `OUTPUT`, `output`: one word
        if isinstance(e, exp.ForClause):
            for word in e.find_all(exp.Var):            # `FOR XML PATH`: option words
                word.set("this", word.name.casefold())
        if isinstance(e, exp.WithTableHint):
            for word in e.expressions:                  # `WITH (NOLOCK, SNAPSHOT)`: hint words
                if isinstance(word, exp.Var) and isinstance(word.this, str):
                    word.set("this", word.this.casefold())
        if keywordvalues.is_value(e, dialect):          # `ENCODE az64`, `USING delta`
            e.set("this", e.this.casefold())
        if isinstance(e, exp.LanguageProperty):
            # `LANGUAGE plpgsql` and `LANGUAGE 'plpgsql'` are semantically
            # identical (the quotes are optional legacy syntax) but parse to a
            # Var vs a Literal. Canonicalize to a casefolded Var so the house
            # form (bare, lowercase: ) compares equal to a quoted input.
            name = e.this.name if e.this is not None else ""
            e.set("this", exp.var(name.casefold()))
            continue
        if isinstance(e, exp.Command):
            if _grant_words(e, dialect):
                continue
            for arg_name in ("this", "expression"):
                value = e.args.get(arg_name)
                if isinstance(value, str):
                    e.set(arg_name, _command_words(value, dialect))
            continue
        if isinstance(e, exp.Property) and isinstance(e.parent, exp.CopyParameter):
            for arg_name in ("this", "value"):               # `(type=csv)`: option words
                part = e.args.get(arg_name)
                if isinstance(part, exp.Var) and isinstance(part.this, str):
                    part.set("this", part.this.casefold())
            continue
        if type(e) is exp.Property and not options_exact:    # `(autovacuum_enabled=OFF)`
            _fold_option_words(e, dialect)
        if dateparts.is_unit(e, dialect):
            unit = e.this
            if isinstance(e.parent, exp.TimeUnit):      # `Q` is spelt out, `q` is not
                unit = exp.TimeUnit.UNABBREVIATED_UNIT_NAME.get(unit.upper(), unit)
            e.set("this", unit.casefold())              # `month`, `MONTH`: the same unit
            continue
        if dialect == "tsql" and tokenguard.is_session_option(e):
            # `SET NOCOUNT ON`: sqlglot reads the option as a column and `ON` as
            # a value, so the case it was written in is in the tree. It is a
            # keyword, and sqlalign cases it like one.
            for part in (e.this.this.this, e.this.expression):
                part.set("this", part.this.casefold())
            continue
        if sourcecase.is_merge_values(e):
            e.set("this", e.this.casefold())        # `INSERT VALUES (a)`: a keyword
            continue
        if isinstance(e, exp.Limit) and _is_limit_all(e):
            e.expression.this.set("this", "all")        # a keyword the parse reads as a name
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


def _is_limit_all(limit: exp.Limit) -> bool:
    """`LIMIT ALL` where the dialect's parse reads `ALL` as a column name."""
    column = limit.expression
    return (isinstance(column, exp.Column) and not column.table
            and isinstance(column.this, exp.Identifier) and not column.this.args.get("quoted")
            and isinstance(column.this.this, str) and column.this.this.casefold() == "all")


def _statements(sql: str, dialect: str, options_exact: bool = False) -> tuple:
    """The normalized statements of `sql`, for comparison.

    `exp.Semicolon` is dropped. It is what sqlglot yields for an empty statement
    -- and, crucially, for a comment that follows the final `;`, which it hangs
    on one of these. `_normalize` strips comments, so such a node normalizes to
    nothing at all; counting it would make `SELECT a;: note` unequal to
    `select a: note ;` purely because the comment moved to the other side of
    the terminator. Since a terminator has to precede a line comment (a `;` after
    one is INSIDE it), that difference is unavoidable and it is not semantics.
    """
    return _normalized(_with_own_words_upper(sql, dialect), dialect, options_exact)


@lru_cache(maxsize=16)
def _normalized(sql: str, dialect: str, options_exact: bool) -> tuple:
    """`_statements` of a text whose own words are in upper case already. The answer is
    kept, so the input and an output that differs from it only in those words are read
    once: `same_trees`, their one reader, changes nothing."""
    return tuple(_normalize(e, dialect, options_exact)
                 for e in sqlcache.parse(sql, read=dialect)
                 if e is not None and not isinstance(e, exp.Semicolon))


def _with_own_words_upper(sql: str, dialect: str) -> str:
    """`sql` with the own words of each statement kept as written in upper case
    (`sqlalign.verbatimcase`). `keyword_case` moves them, and a lone `checkpoint`
    reads as a column in T-SQL, so the tree alone would call that a renamed name."""
    parts = split_statements(sql, dialect)
    out = []
    for part in parts:
        prefix, rest = split_prefix(part)
        out.append(prefix + verbatimcase.recase(rest, "upper", dialect))
    return "".join(out)


def _raw_ast_equal(a: str, b: str, dialect: str, options_exact: bool = False) -> bool:
    nodes_a = _statements(a, dialect, options_exact)
    try:
        nodes_b = _statements(b, dialect, options_exact)
    except sqlcache.PARSE_FAILURES:
        return False  # unparseable output is by definition not semantically equal
    if not same_trees(nodes_a, nodes_b):
        return False
    return dialect.lower() != "tsql" or _call_spellings_agree(a, b)


def _written_units(sql: str, dialect: str) -> list[str]:
    """The date-function units `sql` writes, case aside."""
    texts = [sql[token.start:token.end + 1] for token in sqlcache.tokens(sql, dialect)]
    return [text.upper() for text, unit in
            zip(texts, dateparts.unit_flags(texts, dialect), strict=True) if unit]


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


@lru_cache(maxsize=64)
def _call_spellings(sql: str, dialect: str) -> Mapping[str, tuple[str, ...]]:
    """Each call name in `sql` that is not a T-SQL built-in, by casefolded name,
    with the spellings it is written in. Read with the house T-SQL parse, which
    keeps such a call as a call by name; the stock parse turns `Split(a, b)`
    into a node that has lost its spelling."""
    spellings: dict[str, list[str]] = {}
    for tree in house_trees(sql, dialect):
        for call in tree.find_all(exp.Anonymous) if tree is not None else ():
            if isinstance(call.this, str) and not _respelt_call(call, dialect):
                spellings.setdefault(call.this.casefold(), []).append(call.this)
    return MappingProxyType({name: tuple(sorted(found)) for name, found in spellings.items()})


def _call_spellings_agree(a: str, b: str) -> bool:
    """Whether a user-defined function the two sides of a T-SQL pair both call is
    spelt the same.

    A name only one side has is not judged here: the tree comparison already
    decided whether the two statements mean the same, and a generator that
    prints a name the author did not write is caught by the spelling check."""
    try:
        calls_a, calls_b = _call_spellings(a, "tsql"), _call_spellings(b, "tsql")
    except sqlcache.PARSE_FAILURES:
        return False
    return all(calls_a[name] == calls_b[name] for name in calls_a.keys() & calls_b.keys())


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
        node = _first_expression(sqlcache.parse(text, read=dialect))
    except sqlcache.PARSE_FAILURES:
        return None
    return parts if plpgsqltext.is_dollar_create(node, dialect) else None


def comment_text(sql: str, dialect: str) -> list[str]:
    """Every comment in `sql`, in order, exactly as written: marker (`--`, `/* */`) and
    the spacing inside it included, a line comment without the blanks that end its row.
    A comment is not compared by what it says but by its bytes: `--x` is not `/* x */`.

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
    comments = _written_comments(sql, dialect)
    for token in sqlcache.class_tokens(sql, sqlglot.Dialect.get_or_raise(dialect).tokenizer_class):
        if _body_token(token, sql, dialect) and _maybe_comment(token.text):
            comments += comment_text(token.text, dialect)
    return comments


def _written_comments(sql: str, dialect: str) -> list[str]:
    """The comments of `sql` outside a `$$` body, as written (see `comment_text`)."""
    return [c.verbatim.rstrip() for c in scan_comments(sql, scan_rules(dialect))]


def _maybe_comment(text: str) -> bool:
    """Whether `text` is worth tokenizing a second time to look for comments.

    Descending into every body doubled the tokenizing work for every procedure
    in a tree, and most bodies hold no comment at all. Two substring scans
    decide it: a body with neither marker cannot contain one, and a body with a
    marker is tokenized properly rather than pattern-matched, so a `--` inside a
    string literal still does not count as a comment.
    """
    return "--" in text or "/*" in text


def restore_hex_literals(source: str, text: str, dialect: str) -> str:
    """`text` with each quoteless hex literal (`0X1F`, `0xAbC`) spelled as `source` wrote it:
    T-SQL's generator prints the prefix `0x`. The literals are paired in order, and only
    when both sides hold the same number of them."""
    def hexes(sql: str):
        return [t for t in sqlcache.guard_tokens(sql, dialect)
                if t.token_type is TokenType.HEX_STRING
                and sql[t.start:t.start + 2].lower() == "0x"]

    try:
        before, after = hexes(source), hexes(text)
    except TokenError:
        return text
    if not before or len(before) != len(after):
        return text
    out, at = [], 0
    for old, new in zip(before, after, strict=True):
        out += [text[at:new.start], source[old.start:old.end + 1]]
        at = new.end + 1
    return "".join(out) + text[at:]


def _body_token(token, sql: str, dialect: str) -> bool:
    """Whether `token` is a body sqlalign lays out as SQL, so its comments and literals are
    compared in turn: a `$$` heredoc, or in Snowflake a `$$` string that opens a scripting
    block (`sqlalign.scripting`). Its text is shorter than `sql`: the statement is more than
    the body."""
    if len(token.text) >= len(sql):
        return False
    if token.token_type is TokenType.HEREDOC_STRING:
        return True
    return (dialect == "snowflake" and token.token_type is TokenType.RAW_STRING
            and active_style().format_script_bodies
            and sql.startswith("$$", token.start) and scripting.opens_block(token.text, dialect)
            and _scripting_statement_around(token, sql, dialect))


def _scripting_statement_around(token, sql: str, dialect: str) -> bool:
    """Whether the `$$` string `token` is the body of a statement `sqlalign.scripting` lays
    out, rather than a string that happens to open with `BEGIN`: `select $$begin x'a'; end$$`
    is a string, and its literals and comments are the engine's to compare as it always has."""
    start = sql.rfind(";", 0, token.start) + 1
    end = sql.find(";", token.end + 1)
    _, rest = split_prefix(sql[start:len(sql) if end < 0 else end + 1],
                            slash=scan_rules(dialect).slash_comment)
    return scripting.applies(rest, dialect)


def _national_strings(sql: str, dialect: str, base: int = 0) -> list[tuple[int, int]]:
    """Where each national string of `sql` stands, as (start, end) offsets: a `$$` body's too,
    tokenized in turn."""
    spans = []
    for token in sqlcache.guard_tokens(sql, dialect):
        if _body_token(token, sql, dialect):
            body_at = sql.find(token.text, token.start)
            if body_at >= 0:
                with contextlib.suppress(TokenError):     # another language: none to read
                    spans += _national_strings(token.text, dialect, base + body_at)
        elif token.token_type is TokenType.NATIONAL_STRING:
            spans.append((base + token.start, base + token.end + 1))
    return spans


def restore_national_prefixes(source: str, text: str, dialect: str) -> str:
    """`text` with the `N` of each national string (`N'x'`, `n'x'`) as `source` wrote it,
    whatever the style's `keyword_case`: the generator prints it upper case, and a lower
    case `n'x'` is a column `n` and a string to sqlfluff, so neither case is the style's
    to choose. The literals (a `$$` body's included) are paired in order, and only when
    both sides hold the same number of them."""
    try:
        before, after = _national_strings(source, dialect), _national_strings(text, dialect)
    except TokenError:
        return text
    if not before or len(before) != len(after):
        return text
    out, at = [], 0
    for (old, _), (new, _end) in zip(before, after, strict=True):
        cut = tokenguard.LITERAL_PREFIX.match(source[old:]).end()
        out += [text[at:new], source[old:old + cut]]
        at = new + tokenguard.LITERAL_PREFIX.match(text[new:]).end()
    return "".join(out) + text[at:]


def case_literal_prefixes(text: str, keyword_case: str, dialect: str) -> str:
    """`text` with the letter before each string literal's quote (`E'x'`, `n'y'`, `b'1'`,
    `U&'a'`) in the style's case, and nothing else changed. A quoteless `0x` hex literal
    has no such letter and is left as written, and so is the `N` of a national string
    (`N'x'`, `n'x'`): sqlfluff reads a lower case `n'x'` as a column `n` and a string."""
    fold = str.upper if keyword_case == "upper" else str.lower
    edits: list[tuple[int, int, str]] = []        # (start, end, text) of each prefix to case
    found = sqlcache.guard_tokens(text, dialect)
    for k, token in enumerate(found):
        if _body_token(token, text, dialect):
            if token.token_type is TokenType.HEREDOC_STRING and not opens_body(
                    [text[t.start:t.end + 1].upper() for t in found[max(0, k - 3):k]]):
                continue                      # a string: nothing inside it is cased
            # A `$$` body is one token; its statements hold literals of their own.
            body_at = text.find(token.text, token.start)
            if body_at < 0:
                continue
            try:
                cased = tokenguard.restore_skipped(
                    token.text, case_literal_prefixes(token.text, keyword_case, dialect), dialect)
            except TokenError:
                continue
            edits.append((body_at, body_at + len(token.text), cased))
            continue
        if token.token_type not in spelling.LITERAL_TOKENS \
                or token.token_type is TokenType.NATIONAL_STRING:
            continue
        raw = text[token.start:token.end + 1]
        match = tokenguard.LITERAL_PREFIX.match(raw)
        if match.group().lower() == "0x" or not match.end():
            continue
        edits.append((token.start, token.start + match.end(), fold(match.group())))
    if not any(text[start:end] != new for start, end, new in edits):
        return text
    try:
        kept = tokenguard.nested_command_spans(
            text, sqlcache.parse(text, read=parse_dialect(dialect)))
    except sqlcache.PARSE_FAILURES:
        kept = []
    kept += tokenguard.skipped_spans(text, dialect)
    out, at = [], 0
    for start, end, new in edits:
        if any(a <= start < b for a, b in kept):
            continue                                  # in a statement kept as written
        out += [text[at:start], new]
        at = end
    return "".join(out) + text[at:]


def opaque_text(sql: str, dialect: str) -> tuple[list[str], list[str]]:
    """Every string literal and every comment in `sql`, in order, exactly as
    written, comments with their markers (`comment_text`). Only a literal's prefix
    letter is case-folded, because keyword casing may legitimately turn `e'x'` into
    `E'x'`; a national string's `N` is kept as written, so it is compared as written.

    A `$$` body is laid out by the formatter, so it is not compared whole: its
    own literals and comments are, by tokenizing the body in turn. A body that
    does not tokenize (another language) counts as one opaque item, equal on
    both sides when both fail.
    """
    literals: list[str] = []
    comments = _written_comments(sql, dialect)
    for token in sqlcache.guard_tokens(sql, dialect):
        if _body_token(token, sql, dialect):
            try:
                inner = opaque_text(token.text, dialect)
            except TokenError:
                inner = (["<untokenizable body>"], [])
            literals += inner[0]
            comments += inner[1]
        elif token.token_type in spelling.LITERAL_TOKENS:
            raw = sql[token.start:token.end + 1]
            quote = tokenguard.LITERAL_PREFIX.match(raw).end()
            literals.append(raw if token.token_type is TokenType.NATIONAL_STRING
                            else raw[:quote].upper() + raw[quote:])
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
    inline: tuple | None = None          # (previous token, next token, same row), see `_inline_key`
    keyword: str = ""                    # the clause keyword or JOIN it follows, if any
    clause: tuple[str, int] | None = None    # see `comments._clause_it_ends`


def comment_placement(sql: str, dialect: str) -> list[Placement]:
    """A `Placement` for every comment `sql` holds, a `$$` body's after the rest.

    A comment on its own line introduces the code AFTER it; a trailing one
    annotates the code BEFORE it. The two read opposite ways, so output that
    swaps them has changed what the comment says even when every word survives.
    So has output that moves it to a different token, which is why the subject
    is named by position among its spelling's occurrences and not by spelling
    (see `layout.comments.placements`).
    """
    found = [Placement(*p) for p in _comments.placements(sql, scan_rules(dialect))]
    for token in sqlcache.class_tokens(sql, sqlglot.Dialect.get_or_raise(dialect).tokenizer_class):
        if _body_token(token, sql, dialect) and _maybe_comment(token.text):
            found += comment_placement(token.text, dialect)
    return found


def _placement_kept(a: list[Placement], b: list[Placement]) -> bool:
    """Whether every comment in `b` still says what its counterpart in `a` said:
    the same words about the same token, and a comment that led the code after
    it still does. A comment that trailed may come out heading its row (a
    comment after `SELECT` reads as a header), but only about the same token. One
    that sat right after a clause keyword may come out above it (the first item
    shares the keyword's row), never the reverse. One that ended the keyword's row may
    take the row below, still between the keyword and its first item."""
    return len(a) == len(b) and all(
        x.text == y.text and (y.leads or not x.leads)
        and (x.subject == y.subject or (y.leads and x.clause is not None
                                        and y.subject == x.clause))
        and (x.after_keyword or not y.after_keyword
             or (x.inline is None and x.keyword == y.keyword and x.keyword not in ("", "join")))
        and _inline_kept(x, y)
        for x, y in zip(a, b, strict=True))


_BODY_OPENERS = frozenset(("begin", "declare", "then", "else", "loop"))


def _inline_kept(x: Placement, y: Placement) -> bool:
    """Whether a comment written inside a row's code still sits between the same
    two tokens on the same row. Four moves are allowed. The token AFTER it may go
    to the next row (`IF a /* c */ THEN` printed with `THEN` below): the comment
    then ends its row, still right after the same token. And after a clause keyword
    whose items take rows of their own, the row break between the keyword and the
    comment may come or go: `select /* c */ a` and `/* c */ a` below `select` are
    the comment in one place, between the same keyword and the same item. So is the break
    after a word that opens a list of statements or declarations: `begin /* c */ return a;`
    printed with `/* c */ RETURN a;` below `BEGIN`. And a `THEN` or `LOOP` on the row below
    a comment may come up after it (`IF a /* c */ THEN`)."""
    if x.inline == y.inline:
        return True
    if (x.inline is not None and y.inline is not None and x.inline[:2] == y.inline[:2]
            and x.inline[0] is not None and x.inline[0][0] in _BODY_OPENERS):
        return x.subject == y.subject
    if (x.keyword and x.keyword != "join" and x.inline is not None and y.inline is not None
            and x.inline[:2] == y.inline[:2]):
        return x.subject == y.subject
    if (x.inline is None and not x.leads and y.inline is not None and y.inline[2]
            and y.inline[0] == y.subject        # no comma or `AND` came in between
            and y.inline[1] is not None and y.inline[1][0] in ("then", "loop")):
        return x.subject == y.subject
    return (y.inline is None and x.inline is not None and x.inline[2]
            and x.inline[0] is not None and x.inline[0][0] not in {",", "and", "or", ";"}
            and x.subject == y.subject)


def comment_loss(a: str, b: str, dialect: str, snippet: str) -> CommentLoss:
    """The `CommentLoss` for output `b` that `comments_equal` refused against `a`, saying
    so when every comment that lost its place followed a clause keyword or a JOIN: the
    layout has no row that keeps it there."""
    where = ""
    try:
        before, after = comment_placement(a, dialect), comment_placement(b, dialect)
    except TokenError:
        before, after = [], []
    if len(before) == len(after):
        lost = [x for x, y in zip(before, after, strict=True) if not _placement_kept([x], [y])]
        if lost and all(x.keyword for x in lost):
            where = " after a clause keyword"
    return CommentLoss(f"formatting changed a comment near: {snippet}", where)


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
        node = sqlcache.parse_one(sql, dialect=dialect)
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
    """Whether `a` and `b` mean the same: `trees_equal`, and the same units.

    The trees name a unit in full (`M` and `MINUTE` alike), which is not what every
    dialect means by the short word: the units must also be the words written."""
    return (trees_equal(a, b, dialect)
            and _written_units(a, dialect) == _written_units(b, dialect))


def trees_equal(a: str, b: str, dialect: str) -> bool:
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
    return _clauses_ast_equal(body_a, body_b, dialect)


def _clauses_ast_equal(body_a: str, body_b: str, dialect: str) -> bool:
    """Whether two `$$` bodies, cut at their `;`, carry the same statements clause for
    clause: skeleton words as text, statements as trees."""
    clauses_a = plpgsql.body_clauses(body_a, dialect)
    clauses_b = plpgsql.body_clauses(body_b, dialect)
    if len(clauses_a) != len(clauses_b):
        return False
    for x, y in zip(clauses_a, clauses_b, strict=False):
        # Skeleton/plain statements differ only by keyword case + whitespace.
        if plpgsqltext.norm_skeleton(x) == plpgsqltext.norm_skeleton(y):
            continue
        # Otherwise it is a reformatted SQL statement (token-level changes such
        # as `<>`→`!=`): the control words glued to its front (`IF c THEN`,
        # `ELSE`, `BEGIN`) are compared as skeleton text, the statement after
        # them as ASTs (`plpgsql.compare_pieces`).
        pieces_x = plpgsql.compare_pieces(x, dialect)
        pieces_y = plpgsql.compare_pieces(y, dialect)
        if len(pieces_x) == len(pieces_y) and all(
                kind_x == kind_y and (
                    plpgsqltext.norm_skeleton(text_x) == plpgsqltext.norm_skeleton(text_y)
                    if kind_x == "skeleton" else _raw_ast_equal(text_x, text_y, dialect))
                for (kind_x, text_x), (kind_y, text_y) in zip(pieces_x, pieces_y, strict=True)):
            continue
        return False
    return True
