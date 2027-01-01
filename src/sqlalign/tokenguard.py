"""The token guard: the output's tokens are the input's tokens.

`ast_equal` compares two sqlglot trees, so anything sqlglot reads the same way
on both sides passes it: a next statement's first word read as an alias, a user
function's name in another case, `"text"` printed as `[text]` for T-SQL. This is
the backstop for that whole class. After a statement is laid out, both texts are
tokenized once with the guards' tokenizer, whitespace and comments dropped, and
the streams must match token for token, in order, exactly and case-sensitively.

The only difference allowed is letter case: the closed list below (`PAIR_ALLOWANCES`)
says which words may change case and where. Every other word, every punctuation mark,
`AS` and `;` included, is compared as written: sqlalign changes layout, spacing and
letter case, never which words or punctuation are written or their order. Anything
else is reported as the first differing pair and the statement is declined. A routine's `$$` body
is one token to the tokenizer, so the comparison descends into it: a body
statement is laid out by the same engine and is held to the same rule.

What the parse knows (which word is an identifier, which token is an alias, which
is a call to the author's own function) it knows by OFFSET in the text it parsed,
so a word is judged where it is written and not by how it is spelt.
"""
from __future__ import annotations

import bisect
import functools
import re
from collections.abc import Callable
from itertools import pairwise
from typing import NamedTuple

from sqlglot import exp
from sqlglot.dialects.tsql import TSQL
from sqlglot.errors import TokenError
from sqlglot.parser import Parser
from sqlglot.tokens import TokenType

from sqlalign import (
    bodycase,
    carried,
    dateparts,
    grammarwords,
    grantwords,
    identifiercase,
    keywordcase,
    keywordvalues,
    offregions,
    plpgsql,
    plpgsqltext,
    scripting,
    spelling,
    sqlcache,
    templating,
    verbatimcase,
)
from sqlalign.breaks import FRAME_WORDS
from sqlalign.casing import (
    TSQL_TABLE_HINTS,
    is_builtin_function,
    is_builtin_in_from,
    is_hinted_table,
    is_table_hint,
    parse_dialect,
)
from sqlalign.keywords import KEYWORDS
from sqlalign.literalcase import LITERAL_KINDS, NAME_BEFORE
from sqlalign.plpgsql import is_engine_node, strip_struct
from sqlalign.scan import DOLLAR_TAG, SKIP_RE, opens_body, split_prefix
from sqlalign.sourcecase import (
    _own_calls,
    misparsed_table_names,
    raw_names,
    user_call_spans,
)
from sqlalign.splitter import split_statements
from sqlalign.style import capitalized, recased_only
from sqlalign.written import BARE_WORD

# The masks `templating.mask` puts over template expressions: the same text on
# both sides by construction, so any difference at all is a change.
_MASK_PREFIX = "_sqla_tpl_"

# What may precede a literal's body: the letters before an opening quote (`n'`,
# `E'`, `r"`, `U&'`), or T-SQL's quoteless hex prefix (`0XFF`, which T-SQL's
# generator prints `0xFF`). `"..."` and `$$...$$` have none.
LITERAL_PREFIX = re.compile(r"0[xX]|[A-Za-z&]*")

# A word after one of these is a name and keeps its spelling whatever it spells like:
# a qualified name (`t.value`), a variable (`@Mode`), a JSON path key (`v:name`).
# A word before `:=` is a variable too (`Name := 'x'`).
_NAME_AFTER = frozenset({TokenType.DOT, TokenType.PARAMETER, TokenType.COLON})

# What may stand before a variable that is assigned to (`Name := 'x'`); after a word
# the `:=` belongs to a declaration (`n int := 0`), and the word is a type.
_STATEMENT_START = frozenset({"", ";", "(", ",", ".", "BEGIN", "THEN", "ELSE", "LOOP"})

# Words that are names anywhere else and keywords only after these (`WITH NO DATA`,
# `DISTSTYLE KEY`, `FOR NO KEY UPDATE`, `NOT MATCHED BY SOURCE`).
_KEYWORD_AFTER = {
    "DATA": ("NO", "WITH", "SET"),
    "LEVEL": ("ISOLATION",),
    "VALUE": ("NEXT",),
    "KEY": ("DISTSTYLE", "PRIMARY", "FOREIGN", "UNIQUE", "NO"),
    "SOURCE": ("BY",),
    "TARGET": ("BY",),
}

# Grouping keywords that are also names the author may give a function.
_GROUPING = frozenset({TokenType.CUBE, TokenType.ROLLUP})


def is_session_option(node: exp.Expression) -> bool:
    """Whether `node` is the item of T-SQL's `SET <option> ON|OFF`. sqlglot
    reads the option as a column and `ON` as its value; both are keywords, and
    sqlalign cases them like any other."""
    item = node.this if isinstance(node, exp.SetItem) else None
    return (isinstance(item, exp.EQ)
            and isinstance(item.this, exp.Column) and isinstance(item.this.this, exp.Identifier)
            and not item.this.this.quoted and isinstance(item.this.this.this, str)
            and isinstance(item.expression, exp.Var) and isinstance(item.expression.this, str)
            and item.expression.this.casefold() in ("on", "off"))


class Tok(NamedTuple):
    """One token as the guard compares it, with what stands around it."""

    kind: TokenType
    raw: str                 # as written, quotes and prefix included
    start: int               # offset in the text it came from
    prev: TokenType | None   # the type of the token before it
    after: TokenType | None  # the type of the token after it
    before: str = ""         # the text of the token before it
    earlier: str = ""        # the text of the token before that
    unit: bool = False       # the unit of a date function (`month` in `DATEPART(month, d)`)
    span: int = 0            # the length of the text it came from, whitespace included
    staged: bool = False     # a word of a Snowflake stage reference (`@Stage/Path`)
    named: bool = False      # T-SQL: a name whatever it spells (`_tokens`)
    operand: bool = False    # a word of the name after an expression's `FROM`
    qualifier: bool = False  # a word a `.` and the rest of a name follow (`Name.Kind`)


def _fixed_arguments(node: exp.Expression) -> set[str]:
    """The words, upper case, that sqlglot writes before `=>` for `node` itself: they are
    no argument's name, and are recased like any keyword."""
    if isinstance(node, exp.HistoricalData):                # `AT (TIMESTAMP => ...)`
        kind = node.args.get("kind")
        return {str(kind).upper()} if kind else set()
    if isinstance(node, exp.Generator):
        return {"ROWCOUNT", "TIMELIMIT"}
    if isinstance(node, exp.Changes):
        return {"INFORMATION"}
    if isinstance(node, exp.Table) and (node.args.get("format") or node.args.get("pattern")):
        return {"FILE_FORMAT", "PATTERN"}                   # a stage's options
    return set()


def _index_methods(tree: exp.Expression) -> set[str]:
    """The index methods `tree` names (`USING Hash (a)`), as written."""
    return {using.name for node in tree.find_all(exp.IndexParameters)
            if isinstance(using := node.args.get("using"), exp.Var)}


class Facts:
    """What the parse says about one text, the statement or one `$$` body, by
    offset in that text."""

    def __init__(self, nodes: list[tuple[exp.Expression, int]], dialect: str,
                 own_calls: set[int] | None = None):
        self.options: set[int] = set()    # `SET NOCOUNT ON`: the option, a keyword
        self.certain: set[int] = set()    # `WITH (HOLDLOCK)`, `CURRENT ROW`: placed by the tree
        self.copy_options: set[str] = set()  # `COPY ... csv ignoreheader 1`: option names, folded
        self.for_words: set[str] = set()  # `FOR XML PATH('')`: the clause's option words, folded
        self.values: set[str] = set()     # `ENCODE az64`, `OUTPUT inserted`: keyword values
        self.arguments: set[str] = set()  # `flatten(INPUT => v)`: names the tree keeps as written
        self.names: set[str] = set()      # identifiers the parse did not place by offset
        self.spelled: set[str] = set()    # every identifier's text, wherever it stands
        self.offsets: set[int] = set()    # identifiers
        # An index's method (`USING Hash (a)`): a name.
        self.methods = {name for tree, _ in nodes for name in _index_methods(tree)}
        self.unquoted: set[int] = set()   # the identifier nodes of the parse, none of them quoted
        self.bare: set[int] = set()       # `current_user`: the functions without parentheses
        self.unnamed: set[int] = set()    # `F(INT)`: the words of an unnamed argument's type
        self.placed: set[int] = set()     # `NULLS FIRST`: proven by its neighbours
        self.tables: set[int] = set()     # table aliases
        self.hinted: set[int] = set()     # T-SQL `FROM t (NOLOCK)`: the table's name
        self.calls = own_calls
        self.verbatim: list[tuple[int, int]] = []   # `nested_command_spans`, set by the guard
        spans: list[tuple[int, int]] = []   # where a built-in type's words are written
        fixed: set[str] = set()   # words sqlglot prints itself before `=>`
        for tree, base in nodes:
            valued = {id(n) for n in keywordvalues.values(tree, dialect)}
            for node in tree.walk():
                if id(node) in valued:
                    self.values.add(node.this.casefold())
                    continue
                if (isinstance(node, exp.DataType) and "sqlalign_type_span" in node.meta
                        and node.this is not exp.DataType.Type.USERDEFINED):
                    start, end = node.meta["sqlalign_type_span"]
                    spans.append((base + start, base + end))
                if BARE_WORD in node.meta:
                    self.bare.add(base + node.meta[BARE_WORD][1])
                if isinstance(node, exp.Kwarg) and isinstance(node.this, exp.Var):
                    self.arguments.add(node.this.this)
                fixed |= _fixed_arguments(node)
                if isinstance(node, exp.CopyParameter):
                    for part in (node.this, node.args.get("expression")):
                        if isinstance(part, exp.Var) and isinstance(part.this, str):
                            self.copy_options.add(part.this.casefold())
                elif isinstance(node, exp.Property) and isinstance(node.parent, exp.CopyParameter):
                    for part in (node.this, node.args.get("value")):
                        if isinstance(part, exp.Var) and isinstance(part.this, str):
                            self.copy_options.add(part.this.casefold())
                elif (isinstance(node, exp.Collate) and isinstance(node.expression, exp.Var)
                      and isinstance(node.expression.this, str)):
                    self.names.add(node.expression.this)         # a collation is a name
                elif isinstance(node, exp.ForClause):
                    self.for_words.update(
                        word for var in node.find_all(exp.Var)
                        for word in var.name.casefold().split())
                elif (isinstance(node, exp.SetItem) and is_session_option(node)
                      and dialect not in verbatimcase.RAW_VALUE_DIALECTS):
                    option = node.this.this.this
                    if "start" in option.meta:
                        self.options.add(base + option.meta["start"])
                elif isinstance(node, exp.Identifier) and not node.args.get("quoted"):
                    self.spelled.add(node.this)
                    if "start" in node.meta:
                        self.offsets.add(base + node.meta["start"])
                        if not identifiercase.in_type(node):
                            self.unquoted.add(base + node.meta["start"])
                    else:
                        self.names.add(node.this)
                elif isinstance(node, exp.TableAlias):
                    self._add(self.tables, node.this, base)
                elif (dialect == "tsql" and isinstance(node, exp.Anonymous)
                      and "start" in node.meta and is_hinted_table(node)):
                    self.hinted.add(base + node.meta["start"])
                elif (isinstance(node, exp.DataType) and node.is_type(exp.DataType.Type.USERDEFINED)
                      and isinstance(node.args.get("kind"), str)):
                    # A type the author defined: a name the parse does not mark as one.
                    self.names.add(node.args["kind"])
            for ident in keywordvalues.unnamed_types(tree, dialect):
                if "start" in ident.meta:
                    start, end = base + ident.meta["start"], base + ident.meta["end"] + 1
                    spans.append((start, end))
                    self.unnamed.add(start)
            self.names |= misparsed_table_names(tree, dialect) | raw_names(tree, dialect)
        merged: list[list[int]] = []
        for start, end in sorted(spans):
            if merged and start < merged[-1][1]:
                merged[-1][1] = max(merged[-1][1], end)
            else:
                merged.append([start, end])
        self._type_starts = [start for start, _ in merged]
        self._type_ends = [end for _, end in merged]
        # Such a word is the style's to case, whoever else has an argument of that name.
        self.arguments = {name for name in self.arguments if name.upper() not in fixed}

    def in_type(self, at: int) -> bool:
        """Whether the word at offset `at` is one of a built-in type's words
        (`timestamp`, `with`, `time`, `zone`), by where the parse read the type."""
        i = bisect.bisect_right(self._type_starts, at) - 1
        return i >= 0 and at < self._type_ends[i]

    @staticmethod
    def _add(into: set[int], ident, base: int) -> None:
        if isinstance(ident, exp.Identifier) and "start" in ident.meta:
            into.add(base + ident.meta["start"])

    def is_identifier(self, token: Tok) -> bool:
        return token.start in self.offsets or token.raw in self.names


def nested_command_spans(text: str, trees: list) -> list[tuple[int, int]]:
    """Where, in `text`, the statements inside a block that sqlglot reads as raw text
    stand (`alter database x modify file (...)` in an `IF ... BEGIN`): they are kept as
    written, and a literal in one has no prefix letter of the style's to take. A statement
    that is raw text itself is read by its shape (`sqlalign.verbatimcase`) instead."""
    spans: list[tuple[int, int]] = []
    for tree in trees:
        if tree is None or isinstance(tree, exp.Command):
            continue
        for command in tree.find_all(exp.Command):
            written = command.text("expression").strip()
            at = text.find(written) if written else -1
            while at >= 0:
                spans.append((at, at + len(written)))
                at = text.find(written, at + 1)
    return spans


class Context(NamedTuple):
    """The settings, and what is known about the INPUT statement."""

    dialect: str
    keyword_case: str
    descend: bool                               # the statement is a routine with a `$$` body
    facts: Callable[[str | None], Facts]        # for the statement (None) or a body's text
    own_call: Callable[[Tok, str | None], bool]
    keywords: Callable[[], frozenset[str]]      # the dialect's keywords
    plan: Callable[[str], bodycase.Plan] | None = None   # a `$$` body's keyword positions
    function_case: str = "keyword"              # `Style.function_case`
    type_case: str = "keyword"                  # `Style.type_case`
    identifier_case: str = "preserve"           # `Style.identifier_case`
    literal_case: str = "follow"                # `Style.literal_case`
    extra_keywords: tuple[str, ...] = ()        # `Style.extra_keywords`
    extra_functions: tuple[str, ...] = ()       # `Style.extra_functions`
    laid_out: bool = True      # the routine's body is in a language that is laid out
    # Of a `$$` body: the stretches of the statements kept as written, and its variables.
    kept: Callable[[str], list[tuple[int, int]]] = lambda _: []
    declared: Callable[[str], set[str]] = lambda _: set()


def _tokens(sql: str, dialect: str) -> list[Tok]:
    found = sqlcache.guard_tokens(sql, dialect)
    kinds = [t.token_type for t in found]
    units = dateparts.unit_flags([sql[t.start:t.end + 1] for t in found], dialect)
    staged = _stage_words(sql, found, dialect)
    named = _output_names(sql, found, dialect)
    operands = _operand_names(sql, found)
    tokens = [Tok(t.token_type, _spaced(sql[t.start:t.end + 1]), t.start,
                kinds[i - 1] if i else None, kinds[i + 1] if i + 1 < len(kinds) else None,
                sql[found[i - 1].start:found[i - 1].end + 1] if i else "",
                sql[found[i - 2].start:found[i - 2].end + 1] if i > 1 else "", units[i],
                t.end + 1 - t.start, staged[i], i in named, i in operands,
                kinds[i + 1:i + 2] == [TokenType.DOT]
                and kinds[i + 2:i + 3] not in ([TokenType.DOT], [TokenType.NUMBER]))
            for i, t in enumerate(found)]
    if dialect == "tsql":
        for i in _openxml_names(tokens):
            tokens[i] = tokens[i]._replace(named=True)
    return tokens


def _list_items(tokens: list[Tok], at: int):
    """The indexes of each item of the comma list whose `(` stands just before `at`."""
    depth, item = 1, []
    for i in range(at, len(tokens)):
        kind = tokens[i].kind
        depth += (kind is TokenType.L_PAREN) - (kind is TokenType.R_PAREN)
        if depth == 0 or (depth == 1 and kind is TokenType.COMMA):
            yield item
            item = []
            if depth == 0:
                return
        else:
            item.append(i)


def _with_list(tokens: list[Tok], at: int) -> bool:
    """Whether `WITH (` stands at `at`."""
    return (at + 1 < len(tokens) and tokens[at].raw.upper() == "WITH"
            and tokens[at + 1].kind is TokenType.L_PAREN)


def _openxml_names(tokens: list[Tok]) -> list[int]:
    """The indexes of the names in `OPENXML(...) WITH (...)`: T-SQL takes a table there, or
    a column list, and never a hint, whatever the word spells. Each item opens with the
    table's name or a column's."""
    found: list[int] = []
    for i in range(len(tokens) - 1):
        if tokens[i].raw.upper() != "OPENXML" or tokens[i + 1].kind is not TokenType.L_PAREN:
            continue
        depth = 0
        for j in range(i + 1, len(tokens)):
            depth += (tokens[j].kind is TokenType.L_PAREN) - (tokens[j].kind is TokenType.R_PAREN)
            if depth == 0:
                if _with_list(tokens, j + 1):
                    found.extend(item[0] for item in _list_items(tokens, j + 3) if item)
                break
    return found


# The functions that write a `FROM` between their parentheses (`EXTRACT(YEAR FROM d)`).
_FROM_CALLS = frozenset(("EXTRACT", "OVERLAY", "SUBSTR", "SUBSTRING", "TRIM"))


def _operand_names(sql: str, found) -> set[int]:
    """The indexes of the words of each name that follows the `FROM` of an expression:
    `IS [NOT] DISTINCT FROM`, or one between the parentheses of a `_FROM_CALLS` call and
    not after a `SELECT` there. Every other `FROM` is a table's (`SELECT DISTINCT FROM
    f()`, a subquery's). Read from the tokens alone, so it holds where nothing parses."""
    names: set[int] = set()
    calls = [False]                # for each open bracket: whether a `FROM` in it is its own
    for i, token in enumerate(found):
        kind = token.token_type
        if kind is TokenType.L_PAREN:
            calls.append(_word_at(sql, found, i - 1) in _FROM_CALLS)
        elif kind is TokenType.R_PAREN and len(calls) > 1:
            calls.pop()
        elif kind is TokenType.SELECT:
            calls[-1] = False
        elif kind is TokenType.FROM and (calls[-1] or _distinct_from(sql, found, i)):
            at = i + 1
            names.add(at)
            while at + 2 < len(found) and found[at + 1].token_type is TokenType.DOT:
                at += 2
                names.add(at)
    return names


def _distinct_from(sql: str, found, at: int) -> bool:
    """Whether the `FROM` at `at` ends `IS DISTINCT FROM` or `IS NOT DISTINCT FROM`."""
    if _word_at(sql, found, at - 1) != "DISTINCT":
        return False
    before = at - 2
    if _word_at(sql, found, before) == "NOT":
        before -= 1
    return _word_at(sql, found, before) == "IS"


# T-SQL's `OUTPUT` is a keyword only where it starts the clause of an `INSERT`, `UPDATE`,
# `DELETE` or `MERGE`, or marks a parameter of a procedure or of an `EXEC`. Anywhere else it
# is a name (`SELECT Output FROM t`), and it is judged so whatever the parse knows of it.
_DML = frozenset(("INSERT", "UPDATE", "DELETE", "MERGE"))
# The words and marks after which a name or a value comes, never the clause.
_BEFORE_A_NAME = frozenset((
    "(", ",", "=", "+", "-", "*", "/", "%", "&", "|", "^", "~", "<", ">", "<=", ">=", "<>",
    "!=", "SELECT", "SET", "BY", "AS", "FROM", "JOIN", "INTO", "UPDATE", "INSERT", "MERGE",
    "USING", "TABLE", "WHERE", "AND", "OR", "NOT", "ON", "CASE", "WHEN", "THEN", "ELSE",
    "EXEC", "EXECUTE"))
# The words and marks that can only follow a name. Anything else may start the clause's
# list (`-inserted.a`, `0x01`, `$action`, a call), so the word before it is the keyword.
_AFTER_A_NAME = frozenset((
    TokenType.COMMA, TokenType.R_PAREN, TokenType.EQ, TokenType.SEMICOLON, TokenType.SLASH,
    TokenType.MOD, TokenType.GT, TokenType.LT, TokenType.GTE, TokenType.LTE, TokenType.NEQ,
    TokenType.AMP, TokenType.PIPE, TokenType.CARET))
_WORDS_AFTER_A_NAME = frozenset((
    "FROM", "WHERE", "USING", "VALUES", "SELECT", "SET", "AS", "ON", "WHEN", "AND", "OR",
    "IS", "IN", "LIKE", "BETWEEN", "ORDER BY", "GROUP BY", "INNER", "JOIN", "OPTION",
    "EXEC", "EXECUTE", "WITH", "ASC", "DESC", "THEN", "ELSE", "END", "FOR", "UNION",
    # `inserted.a Output into @log`, and the next statement after a list's last alias.
    "INTO", "DEFAULT", "INSERT", "UPDATE", "DELETE", "MERGE", "DECLARE", "PRINT", "IF",
    "WHILE", "BEGIN", "RETURN", "COMMIT", "ROLLBACK", "SAVE", "RAISERROR", "GOTO",
    "WAITFOR", "TRUNCATE", "CREATE", "ALTER", "DROP", "GO"))
# A clause's `OUTPUT` comes before any of these in its own statement.
_PAST_THE_CLAUSE = frozenset((
    "SELECT", "WHERE", "JOIN", "ON", "ORDER BY", "GROUP BY", "HAVING",
    "EXEC", "EXECUTE", "DECLARE", "PRINT", "RETURN", "IF", "WHILE", "ALTER", "CREATE",
    "DROP", "TRUNCATE"))
# The words and marks after which a parameter's `OUTPUT` cannot stand.
_BEFORE_AN_ARGUMENT = frozenset(("(", ",", "=", "EXEC", "EXECUTE"))
# The words that open a statement, for finding the one a parameter's `OUTPUT` stands in.
_HEADS = _DML | frozenset(("SELECT", "SET", "DECLARE", "PRINT", "RETURN", "IF", "WHILE",
                           "EXEC", "EXECUTE", "PROC", "PROCEDURE"))
_PARAMETER_HEADS = frozenset(("EXEC", "EXECUTE", "PROC", "PROCEDURE"))
# The tokens a column's or a variable's name may be, and the words among them that no type
# can follow: what comes next is a call, a table or another object.
_NAME_TOKENS = TSQL.Parser.ID_VAR_TOKENS | {TokenType.VAR, TokenType.IDENTIFIER}
_BEFORE_NO_TYPE = frozenset((
    "TOP", "CASE", "RETURN", "PRINT", "IF", "WHILE", "SET", "EXEC", "EXECUTE", "UPDATE",
    "DELETE", "MERGE", "TABLE", "VIEW", "INDEX", "PROC", "PROCEDURE", "FUNCTION",
    "REFERENCES", "DEFAULT"))


def _output_names(sql: str, found, dialect: str) -> set[int]:
    """The indexes of the words `OUTPUT` of a T-SQL text that are no keyword."""
    if dialect != "tsql":
        return set()
    return {i for i, t in enumerate(found)
            if sql[t.start:t.end + 1].upper() == "OUTPUT"
            and not (_type_argument(sql, found, i) or _output_clause(sql, found, i)
                     or _parameter_mode(sql, found, i))}


def _word_at(sql: str, found, i: int) -> str:
    """The token at `i` in upper case, or "" outside the text."""
    return sql[found[i].start:found[i].end + 1].upper() if 0 <= i < len(found) else ""


def _type_argument(sql: str, found, at: int) -> bool:
    """Whether the word at `at` is one of the arguments of a type (`varchar(output)`): no
    column stands there, so its case is the type's (sqlglot 30.41 reads any word so)."""
    if at + 1 >= len(found) or found[at + 1].token_type not in (TokenType.COMMA,
                                                                TokenType.R_PAREN):
        return False
    j = at - 1
    while j > 1 and found[j].token_type is TokenType.COMMA:
        j -= 2                                  # past the argument before it
    # The type by its text, so a quoted one counts: `[varchar](output)`.
    return (j > 0 and found[j].token_type is TokenType.L_PAREN
            and TSQL.Tokenizer.KEYWORDS.get(found[j - 1].text.upper()) in Parser.TYPE_TOKENS
            and _type_stands_at(sql, found, j - 1))


def _type_stands_at(sql: str, found, at: int) -> bool:
    """Whether a type stands at `at`, not a call or a table that shares its name
    (`char(x)`, `INSERT INTO dbo.text (a)`): it follows a name, a variable or `AS`, or
    opens `CONVERT`'s arguments. The `AS` of a computed column (`b AS char(x)`) is
    followed by a call."""
    j = at - 1
    while j > 0 and found[j].token_type is TokenType.DOT:
        j -= 2                                  # past `sys.`
    if j < 0:
        return False
    if found[j].token_type is TokenType.L_PAREN:
        return _word_at(sql, found, j - 1) in ("CONVERT", "TRY_CONVERT")
    if found[j].token_type is TokenType.ALIAS:
        return not _names_a_column(sql, found, j - 1)
    if _names_a_column(sql, found, j):
        return True
    return (found[j].token_type in _NAME_TOKENS
            and _word_at(sql, found, j) not in _BEFORE_NO_TYPE)


def _names_a_column(sql: str, found, at: int) -> bool:
    """Whether the word at `at`, reserved or not, stands where a column's name does: after
    `ADD`, or first in an item of a table's column list."""
    if _word_at(sql, found, at - 1) == "ADD":
        return True
    if _word_at(sql, found, at - 1) not in ("(", ","):
        return False
    depth = 0
    for j in range(at - 1, -1, -1):
        depth += ((found[j].token_type is TokenType.L_PAREN)
                  - (found[j].token_type is TokenType.R_PAREN))
        if depth == 1:
            break
    else:
        return _in_added_list(sql, found, at)
    j -= 1
    while j >= 0 and _word_at(sql, found, j) != "TABLE" and (
            found[j].token_type in _NAME_TOKENS
            or found[j].token_type in (TokenType.DOT, TokenType.HASH)):
        j -= 1                                  # past the table's name
    return _word_at(sql, found, j) == "TABLE"


def _in_added_list(sql: str, found, at: int) -> bool:
    """Whether the word at `at`, outside any parentheses, is in the list of an `ADD`."""
    for j in range(at - 1, -1, -1):
        word = _word_at(sql, found, j)
        if word == "ADD":
            return True
        if word in _HEADS or found[j].token_type is TokenType.SEMICOLON:
            break
    return False


def _name_follows(sql: str, found, at: int) -> bool:
    """Whether what follows the word at `at` can only follow a name, never the clause's
    word."""
    following = found[at + 1].token_type
    qualifier = at + 2 < len(found) and found[at + 2].token_type is TokenType.DOT
    if following in _AFTER_A_NAME or (          # `OUTPUT go.a`: a table's alias, not `GO`
            not qualifier and _word_at(sql, found, at + 1) in _WORDS_AFTER_A_NAME):
        return True
    return following is TokenType.DOT and not (          # `OUTPUT .5`, not `Output.a`
        at + 2 < len(found) and found[at + 2].token_type is TokenType.NUMBER)


def _output_clause(sql: str, found, at: int) -> bool:
    """Whether the `OUTPUT` at `at` starts the clause: it does not stand where a name
    must, and its own statement is a data statement that has not passed the clause's
    place."""
    before = _word_at(sql, found, at - 1)
    if at > 1 and found[at - 2].token_type in _NAME_AFTER:
        before = ""                             # `@where`, `t.on`: a name, not that word
    if before in _BEFORE_A_NAME:
        return False
    if before == "DELETE" and _word_at(sql, found, at - 2) != "THEN":
        return False                            # `DELETE Output`: the table
    if at + 1 >= len(found):
        # The text ends here (`DELETE FROM t OUTPUT`, not yet finished): the clause's word,
        # unless the list already began and this is its last alias.
        if any(_word_at(sql, found, j) == "OUTPUT" for j in range(at)):
            return False
    elif _name_follows(sql, found, at):
        return False
    depth = 0
    for j in range(at - 1, -1, -1):
        kind = found[j].token_type
        if kind is TokenType.SEMICOLON:
            return False
        depth += (kind is TokenType.R_PAREN) - (kind is TokenType.L_PAREN)
        if depth < 0:
            return False                        # inside parentheses with no data statement
        if depth or (j and found[j - 1].token_type in _NAME_AFTER):
            continue
        word = _word_at(sql, found, j)
        if word in _DML:
            return True
        if word in _PAST_THE_CLAUSE or (word == "FROM" and not _deletes_from(sql, found, j)):
            return False
    return False


def _deletes_from(sql: str, found, at: int) -> bool:
    """Whether the `FROM` at `at` is `DELETE [TOP (n) [PERCENT]] FROM`, the one the clause
    comes after."""
    j = at - 1
    if _word_at(sql, found, j) == "PERCENT":
        j -= 1
    if _word_at(sql, found, j) == ")":
        while j > 0 and found[j].token_type is not TokenType.L_PAREN:
            j -= 1
        j -= 2                                  # past `TOP` and its `(`
    return _word_at(sql, found, j) == "DELETE"


def _parameter_mode(sql: str, found, at: int) -> bool:
    """Whether the `OUTPUT` at `at` marks a parameter: a variable comes before it in an
    `EXEC` (the word may be left out of a batch's first call) or a procedure's header,
    and it does not stand where a value or a name must."""
    if _word_at(sql, found, at - 1) in _BEFORE_AN_ARGUMENT:
        return False
    variable = False
    for j in range(at - 1, -1, -1):
        if found[j].token_type is TokenType.SEMICOLON:
            break
        if found[j].token_type is TokenType.PARAMETER:
            variable = True
        elif (_word_at(sql, found, j) in _HEADS
              and (not j or found[j - 1].token_type not in _NAME_AFTER)):
            return variable and _word_at(sql, found, j) in _PARAMETER_HEADS
    return variable


def _stage_words(sql: str, found, dialect: str) -> list[bool]:
    """Which tokens are words of a Snowflake stage reference: the run written with no
    space after an `@` (`@Stage/Path`, `@%t`, `@db.s.st/a-b`). A stage path is one
    name, so no word of it is a keyword, whatever it is spelled like. By position,
    not by spelling: `@x/select` must not make the `select` of another statement a name."""
    flags = [False] * len(found)
    if dialect != "snowflake":
        return flags
    run = False
    for i, t in enumerate(found):
        if t.token_type is TokenType.PARAMETER:
            run = True
            continue
        run = run and t.start == found[i - 1].end + 1 and (
            t.token_type in keywordcase.STAGE_PUNCT or sql[t.start:t.end + 1].isidentifier())
        flags[i] = run
    return flags


def _spaced(raw: str) -> str:
    """`raw` with the whitespace inside a multi-word keyword (`group  by`,
    `order\\nby`) made one space: the tokenizer reads such a keyword as one
    token, and whitespace is not compared. A string or a quoted name has quotes
    among its words and is left as written."""
    if not any(c.isspace() for c in raw):
        return raw
    words = raw.split()
    return " ".join(words) if words and all(w.isidentifier() for w in words) else raw


def _fold(word: str, ctx: Context) -> str:
    """`word` in `keyword_case`: as written under `preserve`."""
    if ctx.keyword_case == "preserve":
        return word
    if ctx.keyword_case == "capitalize":
        return capitalized(word)
    return word.upper() if ctx.keyword_case == "upper" else word.lower()


class Side(NamedTuple):
    """Which text a comparison is over: the statement (`body` None) or the text
    of one `$$` body."""

    body: str | None


# ---- the allowances that respell one token --------------------------------
# Each takes the input token and the output token and says whether the pair is
# a difference its setting asks for.

def _keyword_case(a: Tok, b: Tok, ctx: Context, side: Side) -> bool:
    """`Style.keyword_case`, `function_case` and `type_case`: a keyword of the dialect, a
    built-in type name or a built-in function called as a function is printed in the case
    its setting names (`_expected`), and a function or a type under `function_case` or
    `type_case` in that case and no other. Never an identifier, a call to the author's
    own function, a qualified name, a template mask, or a word that is none of those
    (`MyType`, a window name, a collation, a JSON key)."""
    return (a.raw != b.raw and b.raw == _expected(a, ctx, side)
            and keyword_position(a, ctx, side))


def _expected(a: Tok, ctx: Context, side: Side) -> str:
    """How the style writes the word `a`, which stands where a keyword, a function name
    or a type name does (`word_kind`): in the case of its kind, or as written under
    `preserve`."""
    if ctx.function_case == ctx.type_case == "keyword":
        return _fold(a.raw, ctx)
    kind = word_kind(a, ctx, side)
    choice = ctx.function_case if kind == "function" else (
        ctx.type_case if kind == "type" else "keyword")
    if choice == "preserve":
        return a.raw
    if choice == "keyword":
        return _fold(a.raw, ctx)
    if choice == "capitalize":
        return capitalized(a.raw)
    return a.raw.upper() if choice == "upper" else a.raw.lower()


# A name a built-in function shares with a clause: `EXISTS (...)`, `FILTER (WHERE ...)`
# and the operators the registry lists beside the functions.
_CLAUSE_CALLS = frozenset({"AND", "OR", "LIKE", "ILIKE", "RLIKE", "EXISTS", "CASE", "FILTER"})

# The words that are a function called without parentheses (`CURRENT_DATE`).
_BARE_FUNCTIONS = frozenset({
    TokenType.CURRENT_DATE, TokenType.CURRENT_DATETIME, TokenType.CURRENT_TIME,
    TokenType.CURRENT_TIMESTAMP, TokenType.CURRENT_USER, TokenType.CURRENT_ROLE,
    TokenType.CURRENT_SCHEMA, TokenType.CURRENT_CATALOG, TokenType.LOCALTIME,
    TokenType.LOCALTIMESTAMP, TokenType.SESSION_USER})


def _interval_literal(a: Tok) -> bool:
    """`Interval '1 day'`: a typed literal, the prefix of which is the type's name like
    `timestamp '2020-01-01'`'s. (`INTERVAL 1 DAY`, with no string after it, is an
    operator and stays a keyword.)"""
    return a.kind is TokenType.INTERVAL and a.after is TokenType.STRING


_INTERVAL_UNITS = frozenset(("YEAR", "MONTH", "DAY", "HOUR", "MINUTE", "SECOND"))


def _interval_unit(a: Tok) -> bool:
    """`day` in `INTERVAL 1 DAY` and `INTERVAL '1' DAY TO SECOND`: an interval's unit is a
    keyword, though `day` is also the name of a function."""
    return ((a.earlier.upper() == "INTERVAL" and a.prev in (TokenType.NUMBER, TokenType.STRING))
            or (a.before.upper() == "TO" and a.earlier.upper() in _INTERVAL_UNITS))


def _extract_unit(a: Tok) -> bool:
    """`epoch` in `EXTRACT(epoch FROM d)`: the word there is a unit whatever it is spelled
    like (`extract(value from d)`), and the layout prints it as one."""
    return (a.after is TokenType.FROM and a.prev is TokenType.L_PAREN
            and a.earlier.upper() == "EXTRACT" and a.raw.isidentifier())


def _type_size(a: Tok, ctx: Context) -> bool:
    """`max` in T-SQL's `nvarchar(max)`: part of the type, so `type_case` sets it."""
    return (ctx.dialect == "tsql" and a.raw.upper() == "MAX" and a.before == "("
            and a.earlier.upper() in bodycase.LENGTH_TYPES)


def word_kind(a: Tok, ctx: Context, side: Side) -> str:
    """What the word `a`, which stands where a keyword does (`keyword_position`), is:
    `type` (a built-in type's name, or a word of it: `timestamp with time zone`),
    `function` (a built-in function's name, called or bare) or `keyword`. By position,
    never by spelling: the parse says where a type is written, and a call is judged as
    `keyword_position` judges it. In a `$$` body, the statements the engine does not
    lay out are read by `sqlalign.bodycase`."""
    if side.body is not None:
        plan = ctx.plan(side.body)
        if not plan.in_engine(a.start):
            return plan.kinds.get(a.start, "keyword")
    facts = ctx.facts(side.body)
    if a.start in facts.options or a.unit or _interval_unit(a) or _extract_unit(a):
        return "keyword"
    if a.start in facts.bare:
        return "function"
    if facts.in_type(a.start) or _interval_literal(a) or _type_size(a, ctx):
        return "type"
    if a.after is TokenType.L_PAREN:
        if (a.raw.upper() not in _CLAUSE_CALLS and is_builtin_function(a.raw, ctx.dialect)
                and not (a.raw.upper() == "INSERT" and a.before.upper() == "THEN")):
            return "function"
    elif a.kind in _BARE_FUNCTIONS or (a.kind is TokenType.VAR and _bare_built_in(a, ctx, side)):
        return "function"
    return "keyword"


def grammar_words(text: str, trees: list, dialect: str,
                  names: frozenset[str] = frozenset(), facts: Facts | None = None) -> set[int]:
    """`grammarwords.placed` of `text`, a statement whose parse is `trees`: the offsets of its
    keywords that a name of it, or one of `names`, is spelled like. `facts` is what the parse
    says, when the caller has it. A word of a type is not asked of: where the parse reads one
    for certain is `_release`'s to say. Nothing for a text the tokenizer cannot read."""
    trees = [tree for tree in trees if tree is not None]
    facts = facts or Facts([(tree, 0) for tree in trees], dialect)
    calls = {call.meta["sqlalign_name_span"][0] for tree in trees
             for call in _own_calls(tree, dialect) if "sqlalign_name_span" in call.meta}
    try:
        found = grammarwords.placed(text, _tokens(text, dialect),
                                    facts.spelled | facts.names | names, facts.offsets | calls,
                                    dialect)
    except TokenError:
        return set()
    return {at for at in found if not facts.in_type(at)}


# Two words the tokenizer reads as one keyword that can as well be two names, a column or a
# table and its alias (`select File Format`, `from Semantic View`), and the words a
# command's object follows, where the two are the keyword (`CREATE FILE FORMAT`).
_NAME_PAIRS = frozenset(("FILE FORMAT", "SEMANTIC VIEW"))
_BEFORE_OBJECT = frozenset(("CREATE", "REPLACE", "TEMP", "TEMPORARY", "TRANSIENT", "VOLATILE",
                            "SECURE", "ALTER", "DROP", "UNDROP", "DESC", "DESCRIBE", "ON", "IN"))


def names_by_neighbour(a: Tok) -> bool:
    """Whether `a` is a name by what stands beside it, whatever it is spelled like: the
    schema of a `::` cast's type or of an operator (the `Name` of `a::Name.Kind` and
    `OPERATOR(Name.+)`), or a pair of `_NAME_PAIRS` that no command names as its object.
    Not every qualifier: T-SQL's `inserted.id` is the dialect's word."""
    if a.qualifier:
        return (a.prev is TokenType.DCOLON
                or (a.prev is TokenType.L_PAREN and a.earlier.upper() == "OPERATOR"))
    return a.raw.upper() in _NAME_PAIRS and a.before.upper() not in _BEFORE_OBJECT


def _name_pair(a: Tok) -> bool:
    """Whether `a` is two words of `_NAME_PAIRS` read as two names, which the parse places
    no identifier at."""
    return not a.qualifier and names_by_neighbour(a)


def name_pair_spans(text: str, dialect: str) -> list[tuple[int, int]]:
    """`(start, end)` of each `_name_pair` of `text`."""
    try:
        return [(t.start, t.start + t.span) for t in _tokens(text, dialect) if _name_pair(t)]
    except TokenError:
        return []


def recased_names(text: str, dialect: str, fold) -> list[Tok]:
    """The names of `text`, found by their neighbours or as an index's method may be, that
    are not in the case `fold` gives: a layout that cased them as keywords would be
    refused, so one that keeps them is new, and is held to being a fixed point."""
    try:
        tokens = _tokens(text, dialect)
    except TokenError:
        return []
    return [t for t in tokens if t.raw != fold(t.raw) and (
        names_by_neighbour(t) or (t.before.upper() == "USING" and t.after is TokenType.L_PAREN))]


def index_method(a: Tok, methods: set[str]) -> bool:
    """Whether `a` is the method of an index, one of `methods`: a name."""
    return a.after is TokenType.L_PAREN and a.before.upper() == "USING" and a.raw in methods


def keyword_position(a: Tok, ctx: Context, side: Side) -> bool:
    """Whether the word `a` stands where a keyword does, so that its case is the style's
    to set: judged by position, never by how the word is spelt. In a `$$` body the
    statements the engine does not lay out are read by `sqlalign.bodycase`, which says
    which of their words are keywords; the others by the parse."""
    words = a.raw.split()
    dollar = a.raw[:1] == "$" and a.raw[1:].isidentifier()      # T-SQL's `$action`
    if (not words or not (dollar or all(w.isidentifier() for w in words))
            or a.raw.startswith(_MASK_PREFIX) or a.prev in _NAME_AFTER or a.staged
            or names_by_neighbour(a)
            or (a.after is TokenType.COLON_EQ and a.before.upper() in _STATEMENT_START)):
        return False
    if a.after is TokenType.FARROW and a.raw in ctx.facts(side.body).arguments:
        return False                            # the parse compares it letter for letter
    if index_method(a, ctx.facts(side.body).methods):
        return False
    if a.start in ctx.facts(side.body).placed:
        return True
    if side.body is not None:
        plan = ctx.plan(side.body)
        if not plan.in_engine(a.start):
            return a.start in plan.keywords
    if len(words) > 1:
        return a.kind is not TokenType.VAR          # `group by`, `character varying`
    if a.named:
        return False
    if side.body is None and a.start in ctx.facts(None).unnamed:
        return True                                  # the parse calls it a name
    facts = ctx.facts(side.body)
    word = a.raw
    if a.start in facts.options or a.start in facts.bare or a.unit or _extract_unit(a):
        return True
    if word.upper() == "ALL" and a.before.upper() == "LIMIT":
        return True                                  # read as a column name; it is the keyword
    if facts.is_identifier(a):
        return False
    called = a.after is TokenType.L_PAREN
    # Before the built-in check: a body's `Cube(1)` may be the author's own. At
    # the top level every name that can be a call is looked up, as only the parse knows:
    # the author's own function, and a built-in's name where the parse reads a table
    # (`FROM a, Log (NOLOCK)`).
    if (called and (side.body is not None or a.kind in Parser.FUNC_TOKENS)
            and ctx.own_call(a, side.body)):
        return False
    if (called and a.prev in _TABLE_POSITION and not a.operand and word.upper() != "LATERAL"
            and not is_builtin_in_from(word, ctx.dialect)):
        return False         # `from Hash(1)`: the author's own function, not the dialect's
    if called and is_builtin_function(word, ctx.dialect):
        return True
    if (called and a.kind in _GROUPING and a.prev not in (
            TokenType.GROUP_BY, TokenType.COMMA, TokenType.L_PAREN)):
        return False         # `perform Cube(1)`: a call the house parse cannot read
    if a.kind is TokenType.VAR:
        return (word.upper() in ctx.keywords()
                or word.casefold() in facts.copy_options
                or word.casefold() in facts.for_words
                or word.casefold() in facts.values
                or a.before.upper() in _KEYWORD_AFTER.get(word.upper(), ())
                # json_object('k' value v)
                or (word.upper() == "VALUE" and a.before[:1] in ("'", '"'))
                or spelling._cast_type(word, ctx.dialect) not in (
                    None, exp.DataType.Type.USERDEFINED)
                or _bare_built_in(a, ctx, side)
                or _type_length(a, ctx, side))
    return True


# The words after which a name is the author's whatever it is spelled like: a type, a
# collation, or the object a command names.
_NAMED_AFTER = frozenset({"AS", "COLLATE", "PREPARE", "EXECUTE", "EXEC", "VACUUM", "TYPE"})

# What stands before a table source.
_TABLE_POSITION = frozenset({TokenType.FROM, TokenType.JOIN})


def _bare_built_in(a: Tok, ctx: Context, side: Side) -> bool:
    """A built-in's name where it is not called (`sysdate`, a `string_split` table
    function). The parse knows the identifiers there (`select count from t` is a
    column); it does not know a type, a collation, an argument name or a command's
    object, so none of those is cased, and a `$$` body's other clauses are not parsed,
    so a bare name in one (`IF Count > 1`) stays the author's."""
    return (side.body is None and is_builtin_function(a.raw, ctx.dialect)
            and not (a.raw.upper() == "ENCODE" and a.after is TokenType.VAR)   # `ENCODE zstd`
            and a.raw.upper() != "IF"                                           # `IF NOT EXISTS`
            and a.prev is not TokenType.DCOLON and a.after is not TokenType.FARROW
            and a.before.upper() not in _NAMED_AFTER
            and a.prev not in (TokenType.VAR, TokenType.IDENTIFIER)    # a declared name's type
            and a.earlier != "@"                                       # `declare @x Count`
            and not (a.prev is TokenType.L_PAREN
                     and a.earlier.upper() in ("CONVERT", "TRY_CONVERT")))


def _type_length(a: Tok, ctx: Context, side: Side) -> bool:
    """`MAX` in `varchar(max)`: the length of a type that takes one, unless the body
    has a parameter, a variable or a column of that name."""
    return (a.raw.upper() == "MAX" and a.prev is TokenType.L_PAREN and a.after is TokenType.R_PAREN
            and a.earlier.upper() in bodycase.LENGTH_TYPES
            and a.raw not in ctx.facts(side.body).spelled)


def _literal_prefix_case(a: Tok, b: Tok, ctx: Context, side: Side) -> bool:
    """`Style.keyword_case` again, for the letter before a literal's quote:
    `e'x'` is printed `E'x'`. The quoted text is compared as written. The `N` of a national
    string is not the style's to case: it is kept as written."""
    if (a.kind not in spelling.LITERAL_TOKENS or a.kind is not b.kind
            or a.kind is TokenType.NATIONAL_STRING):
        return False
    cut_a, cut_b = (LITERAL_PREFIX.match(t.raw).end() for t in (a, b))
    if a.raw[:cut_a].casefold() == "0x":
        return False                        # a hex literal is a literal: kept as written
    if any(start <= a.start < end for start, end in ctx.facts(side.body).verbatim):
        return False                        # in a statement kept as written
    return (cut_a == cut_b and a.raw[cut_a:] == b.raw[cut_b:]
            and b.raw[:cut_b] == _fold(a.raw[:cut_a], ctx))


# What may stand before a word that is not a name of the parse's: a bind parameter, a JSON
# path key, a cast's type.
_NOT_A_NAME_AFTER = frozenset({TokenType.PARAMETER, TokenType.COLON, TokenType.DCOLON})


def _identifier_case(a: Tok, b: Tok, ctx: Context, side: Side) -> bool:
    """`Style.identifier_case`: an unquoted name of the statement, as the parse places it
    by offset, or of a `$$` body, as `body_names` reads it, is printed in the case its
    dialect folds it to (`sqlalign.identifiercase`). Never a quoted name, a keyword, a
    unit, a bind parameter or a word with a template placeholder in it."""
    if (ctx.identifier_case == "preserve" or a.raw == b.raw
            or identifiercase.FOLDS.get(ctx.dialect) != ctx.identifier_case
            or not identifiercase.foldable(a.raw)
            or b.raw != identifiercase.fold(a.raw, ctx.identifier_case)):
        return False
    if side.body is not None:
        return _name_in_body(a, ctx, side)
    if a.prev in _NOT_A_NAME_AFTER or a.unit:
        return False
    facts = ctx.facts(None)
    return (a.start in facts.unquoted and a.start not in facts.options
            and a.start not in facts.unnamed)


# The types a `::` or the words a variable's `:` stands after, read backwards.
_CAST_BEFORE = re.compile(r"::\s*(?:\w+\s*\.\s*)*$")
_VARIABLE_COLON = re.compile(
    r"(?:^|[(,=+\-*/<>|]|\b(?:return|into|then|and|or|not|select|set|values|in|if)(?=\s))\s*:$",
    re.IGNORECASE)
_STEP_BEFORE = re.compile(r"\w+$")
# The words after which a name before a bracket is a table's or a CTE's, not a call.
_RELATION_BEFORE = re.compile(
    r"\b(?:into|table|exists|references|on|update|from|join|with|recursive)\s+(?:\w+\.)*$",
    re.IGNORECASE)


def _path_key_behind(text: str) -> bool:
    """Whether the word after `text` is a key of a Snowflake path: `:key` after a value, or
    `.key` after such a key or a `[...]`."""
    text = text.rstrip()
    stepped = False
    while text.endswith("."):
        text = text[:-1].rstrip()
        if text.endswith("]"):
            return True
        text = _STEP_BEFORE.sub("", text).rstrip()
        stepped = True
    if not text.endswith(":") or text.endswith("::"):
        return False
    return stepped or _VARIABLE_COLON.search(text) is None


def _name_in_body(a: Tok, ctx: Context, side: Side) -> bool:
    """Whether the word `a` of a `$$` body may be folded. The guard's own reading, not the
    list the fold works from (`body_names`), so each checks the other: only in a body of a
    language that is laid out and a statement that was, and never a bind parameter, a cast's
    type, a path's key, a call of the author's own or a keyword no variable is spelled as."""
    body = side.body
    if not ctx.laid_out or any(start <= a.start < end for start, end in ctx.kept(body)):
        return False
    if _name_pair(a):
        return True
    if not identifiercase.is_word(a.raw):   # a word: never a string, a quoted name or a number
        return False
    behind = body[:a.start]
    if (a.unit or a.prev is TokenType.PARAMETER or _CAST_BEFORE.search(behind)
            or (ctx.dialect == "snowflake" and _path_key_behind(behind))
            or (a.prev is TokenType.COLON and a.raw.casefold() not in ctx.declared(body))
            or (a.after is TokenType.L_PAREN
                and (a.operand or not _RELATION_BEFORE.search(behind))
                and not (_OPENS_CURSOR.search(behind)
                         and a.raw.casefold() in _cursors(body, ctx.dialect)))):
        return False
    return (not keyword_position(a, ctx, side) or a.start in ctx.plan(body).bare
            or a.raw.casefold() in ctx.declared(body))


def body_name_check(body: str, dialect: str, as_written: list[str]) -> Callable[[Tok], bool]:
    """`_name_in_body` for a scripting statement's body, which no `$$` token holds."""
    facts = _body_facts(body, dialect)
    plan = bodycase.plan(body, dialect)
    kept = [*_stretches(body, as_written), *skipped_stretches(body, dialect)]
    declared = _variables(body, dialect)
    ctx = Context(dialect, "upper", False, lambda _: facts,
                  lambda token, _: token.start in facts.calls, lambda: KEYWORDS[dialect],
                  plan=lambda _: plan, kept=lambda _: kept, declared=lambda _: declared)
    return lambda token: _name_in_body(token, ctx, Side(body))


def body_case_check(body: str, dialect: str, style,
                    identifier_case: str) -> Callable[[Tok, Tok], bool]:
    """The `keyword_case` allowances of a `$$` body (`_keyword_case`, a literal's prefix
    letter) for a `DO` block's body, which no `$$` token holds: what the guard knows of the
    same body in a `CREATE FUNCTION` (`_build`), a block having no header whose names to
    add. Narrower than the function's: never a word that is a name by what follows it
    (`Name.Kind`, `Name => 1`) or a word called after `USING`."""
    facts = _body_facts(body, dialect)
    plan = bodycase.plan(body, dialect, frozenset(facts.spelled | facts.names))
    ctx = Context(dialect, style.keyword_case, False, lambda _: facts,
                  lambda token, _: token.start in facts.calls, lambda: KEYWORDS[dialect],
                  plan=lambda _: plan, function_case=style.function_case,
                  type_case=style.type_case, identifier_case=identifier_case)
    side = Side(body)

    def allowed(a: Tok, b: Tok) -> bool:
        if (a.after in (TokenType.DOT, TokenType.FARROW)
                or (a.after is TokenType.L_PAREN and a.before.upper() == "USING")):
            return False
        return _keyword_case(a, b, ctx, side) or _literal_prefix_case(a, b, ctx, side)

    return allowed


def _named(a: Tok) -> bool:
    """Whether the word `a` is part of a name by what stands beside it (`t.true`, `v:null`)."""
    return a.before.upper() in NAME_BEFORE or a.after is TokenType.DOT


def _literal_case(a: Tok, b: Tok, ctx: Context, side: Side) -> bool:
    """`Style.literal_case`: `TRUE`, `FALSE` or `NULL` in the case it asks for, apart from
    `keyword_case`. Under `preserve` that is the input's own spelling, which a block laid
    out in another case is given back."""
    if a.kind not in LITERAL_KINDS or _named(a) or not recased_only(a.raw, b.raw):
        return False
    if ctx.literal_case == "preserve":
        return True
    if ctx.literal_case not in ("upper", "lower"):
        return False
    return b.raw == (a.raw.upper() if ctx.literal_case == "upper" else a.raw.lower())


def _extra_word(a: Tok, b: Tok, ctx: Context, side: Side) -> bool:
    """`Style.extra_functions` and `extra_keywords`: a listed word, as a call of the author's
    own function in the function case or elsewhere in the keyword case. Never a quoted or
    qualified name, a table (`INTO foo (a)`) or another name the parse places."""
    word = a.raw.casefold()
    if a.raw == b.raw or not recased_only(a.raw, b.raw) or _named(a):
        return False
    if a.named:
        return False
    if a.after is TokenType.L_PAREN:
        if word not in {w.casefold() for w in ctx.extra_functions} \
                or not ctx.own_call(a, side.body) or a.start in ctx.facts(side.body).hinted:
            return False
        choice = ctx.function_case
    elif word in {w.casefold() for w in ctx.extra_keywords}:
        if a.start in ctx.facts(side.body).unquoted:
            return False
        choice = "keyword"
    else:
        return False
    if choice == "keyword":
        return b.raw == _fold(a.raw, ctx)
    if choice == "capitalize":
        return b.raw == capitalized(a.raw)
    return choice != "preserve" and b.raw == (a.raw.upper() if choice == "upper"
                                              else a.raw.lower())


# Each is letter case only: the pair differs in case and in nothing else.
PAIR_ALLOWANCES: dict[str, Callable[[Tok, Tok, Context, Side], bool]] = {
    "keyword_case": _keyword_case,
    "keyword_case (literal prefix)": _literal_prefix_case,
    "identifier_case": _identifier_case,
    "literal_case": _literal_case,
    "extra_keywords and extra_functions": _extra_word,
}


def _first_difference(a: list[Tok], b: list[Tok], ctx: Context, side: Side) -> str | None:
    """The first difference between two token lists, in order, or None."""
    skipped = skipped_stretches(side.body, ctx.dialect) if side.body is not None else []
    i = j = 0
    while i < len(a) and j < len(b):
        x, y = a[i], b[j]
        if x.raw == y.raw or (not any(start <= x.start < end for start, end in skipped)
                              and any(r(x, y, ctx, side) for r in PAIR_ALLOWANCES.values())):
            i, j = i + 1, j + 1
            continue
        if x.kind is TokenType.HEREDOC_STRING and y.kind is TokenType.HEREDOC_STRING \
                and ctx.descend and side.body is None:
            inner = _compare_bodies(x, y, ctx)
            if inner is not None:
                return inner
            i, j = i + 1, j + 1
            continue
        return f"token changed: {x.raw!r} -> {y.raw!r}"
    if i < len(a):
        return f"token dropped: {a[i].raw!r}"
    if j < len(b):
        return f"token added: {b[j].raw!r}"
    return None


def _retarget(a: list[Tok], b: list[Tok], text: str, ctx: Context, side: Side,
              only: set[int] | None = None) -> str:
    """`text`, whose tokens are `b`, with the words of `a` (the input's tokens) that are
    a function's or a type's name in the case the style asks for. `text` as it is when
    the two lists are not the same length. With `only`, the words at those offsets alone."""
    if len(a) != len(b):
        return text
    edits: list[tuple[int, int, str]] = []
    for x, y in zip(a, b, strict=True):
        if x.kind is TokenType.HEREDOC_STRING and y.kind is TokenType.HEREDOC_STRING \
                and ctx.descend and side.body is None and only is None:
            tag_x, tag_y = DOLLAR_TAG.match(x.raw), DOLLAR_TAG.match(y.raw)
            if tag_x is None or tag_y is None or tag_x.group(0) != tag_y.group(0):
                continue
            cut = len(tag_x.group(0))
            body_x, body_y = x.raw[cut:-cut], y.raw[cut:-cut]
            try:
                inner = _retarget(_tokens(body_x, ctx.dialect), _tokens(body_y, ctx.dialect),
                                  body_y, ctx, Side(body_x))
            except TokenError:
                continue             # a body the tokenizer cannot read is compared exactly
            inner = restore_skipped(body_y, inner, ctx.dialect)
            if inner != body_y:
                edits.append((y.start + cut, y.start + y.span - cut, inner))
            continue
        if (not x.raw[:1].isalpha() or x.raw.casefold() != y.raw.casefold()
                or (only is not None and x.start not in only)
                or not keyword_position(x, ctx, side)
                or word_kind(x, ctx, side) == "keyword"):
            continue
        want = _expected(x, ctx, side).split()
        written = text[y.start:y.start + y.span]
        parts = re.split(r"(\s+)", written)
        if len(want) != len(parts[::2]):
            continue
        parts[::2] = want
        if "".join(parts) != written:
            edits.append((y.start, y.start + y.span, "".join(parts)))
    for start, end, replacement in reversed(edits):
        text = text[:start] + replacement + text[end:]
    return text


_POSITIONAL = re.compile(r"\$(\d+)")


def _compare_bodies(a: Tok, b: Tok, ctx: Context) -> str | None:
    """Two `$$` bodies, token for token. The delimiter is compared as written:
    Postgres matches `$BODY$` against `$BODY$` and not `$body$`."""
    tag_a, tag_b = DOLLAR_TAG.match(a.raw), DOLLAR_TAG.match(b.raw)
    if tag_a is None or tag_b is None or tag_a.group(0) != tag_b.group(0):
        return f"token changed: {a.raw[:20]!r} -> {b.raw[:20]!r}"
    cut = len(tag_a.group(0))
    body_a, body_b = a.raw[cut:-cut], b.raw[cut:-cut]
    try:
        return _first_difference(_tokens(body_a, ctx.dialect), _tokens(body_b, ctx.dialect), ctx,
                        Side(body_a))
    except TokenError:
        pass
    # sqlglot 30.14 cannot tokenize `$1,$2` (no space between a positional
    # parameter and the next `$`). A stand-in name for each `$n` lets the body be
    # compared, token for token, as it is on later releases. The stand-in's stem
    # is chosen to be in neither body, so no name the author wrote can equal one.
    stem = "sqlalign_positional_"
    while stem in body_a or stem in body_b:
        stem += "x"
    masked_a, masked_b = (_POSITIONAL.sub(rf"{stem}\1", body_a),
                          _POSITIONAL.sub(rf"{stem}\1", body_b))
    try:
        return _first_difference(_tokens(masked_a, ctx.dialect), _tokens(masked_b, ctx.dialect),
                                 ctx, Side(masked_a))
    except TokenError:
        # Another language, or one the tokenizer cannot read: it is not laid
        # out, so it must be the same text.
        return None if body_a == body_b else "token changed: a `$$` body"


def first_change(stmt: str, formatted: str, dialect: str, style, trees: list,
                 as_written: list[str] = ()) -> str | None:
    """A message naming the first token that `formatted` changes from `stmt`
    beyond the allowances, or None when there is no such token. Raises
    `TokenError` when the output cannot be tokenized.

    `trees` is the parse of `stmt` the formatter already holds, and `as_written` the body
    statements the layout kept as written.
    """
    if change := region_change(stmt, formatted, dialect, style.other_off_markers,
                               style.format_script_bodies and style.format_dollar_bodies):
        return change
    ctx, raw = _build(stmt, dialect, style, trees, as_written)
    if raw is not None:
        # Raw text: the parse names no identifier in it, so a word may change case only
        # where a shape of its own says it is a keyword (`GRANT`, `LOCK`, `VACUUM`, ...);
        # text that fits no shape is compared exactly.
        return first_change_frame(stmt, formatted, dialect, style, raw)
    return _first_difference(_tokens(stmt, dialect), _tokens(formatted, dialect), ctx, Side(None))


def region_change(source: str, output: str, dialect: str, others: bool,
                  script_bodies: bool = False) -> str | None:
    """A message when `output` changes anything inside an off region of `source`: a
    letter, a space or a blank line."""
    if offregions.region_changed(source, output, dialect, others, script_bodies):
        return "text changed inside an off region"
    return None


def retarget(stmt: str, formatted: str, dialect: str, style, trees: list) -> str:
    """`formatted` with the built-in function names and type names in the case
    `Style.function_case` and `Style.type_case` ask for, nothing else changed.

    The layout and every casing pass write all of a statement's words in
    `keyword_case`; this is the one place that sets the case of the other two
    kinds, so the laid-out statements, those cased from their source and the
    statements of a `$$` body cannot disagree. A word is a function or a type by
    where it stands (`word_kind`), the same judgment the guard holds the result to.
    Returned as it is when there is nothing to set or the two texts do not line
    up token for token, which the guard then reports.
    """
    alone = style.function_case == style.type_case == "keyword"  # for the unnamed types only
    if not style.retargets or (alone and not keywordvalues.may_hold_unnamed(stmt, dialect)):
        return formatted
    ctx, raw = _build(stmt, dialect, style, trees)
    if raw is not None:
        return formatted               # no parse: every word is a keyword or a name
    try:
        only = ctx.facts(None).unnamed if alone else None
        return _retarget(_tokens(stmt, dialect), _tokens(formatted, dialect), formatted, ctx,
                         Side(None), only)
    except TokenError:
        return formatted


# Words that open a table-level item (`INDEX ix (c)`, `UNIQUE (a)`): the parse may read
# one with the word after it as a column of that type (`INDEX DATE NONCLUSTERED (DATE)`),
# so a type word right after one is a name and stays as it was.
_TABLE_LEVEL = frozenset({"INDEX", "KEY", "UNIQUE", "PRIMARY", "CONSTRAINT", "PERIOD",
                          "CHECK", "FOREIGN"})


def _placed_keywords(stmt: str, trees: list, dialect: str) -> set[int]:
    """The offsets of the words a keyword the parse places for certain is written as,
    though they are spelled like names: the words of a table hint (`FROM t WITH (NOLOCK,
    HOLDLOCK, INDEX(ix))`) and the `CURRENT ROW` of a window frame. A hint word the parse
    reads as a variable carries no offset, so it is found in the `WITH (...)` that holds it,
    as one item of its own, and only when the tree has a table hint of that word."""
    trees = [t for t in trees if t is not None]
    hints = {word for word in _listed_words(trees) if _is_hint_word(word, dialect)}
    found = {e.meta["start"] for t in trees for h in t.find_all(exp.WithTableHint)
             for e in h.expressions if is_table_hint(e) and "start" in e.meta}
    framed = any(spec.args.get(side) == "CURRENT ROW"
                 for t in trees for spec in t.find_all(exp.WindowSpec) for side in ("start", "end"))
    # `GRANT INSERT ON INSERT`: the privilege is the keyword, whatever the table is called.
    # `PUBLIC` and its like are principals the parse reads as names, so they stay as they were.
    found.update(start for start, end, is_keyword in grantwords.classify(stmt, dialect) or ()
                 if is_keyword and stmt[start:end].upper() not in grantwords.SPECIAL_PRINCIPALS)
    if not (hints or found or framed):
        return found
    try:
        tokens = _tokens(stmt, dialect)
    except TokenError:
        return found
    for i, token in enumerate(tokens):
        if framed and token.raw.upper() == "ROW" and token.before.upper() == "CURRENT" \
                and _frame_bound(tokens, i - 1):
            found.update((token.start, tokens[i - 1].start))
        if hints and _with_list(tokens, i):
            found.update(_hint_words(tokens, i + 2, hints))
    return found


def _frame_bound(tokens: list[Tok], at: int) -> bool:
    """Whether the `CURRENT` at `at` is a bound of a window frame: it follows `ROWS`,
    `RANGE` or `GROUPS`, or `BETWEEN` / `AND` of the `BETWEEN` that does (`a BETWEEN 1 AND
    CURRENT ROW` is a name in a test, not a frame)."""
    if at < 1:
        return False
    before = tokens[at - 1].raw.upper()
    if before in FRAME_WORDS:
        return True
    if before == "BETWEEN":
        return at >= 3 and tokens[at - 2].raw.upper() in FRAME_WORDS
    if before != "AND":
        return False
    depth = 0
    for j in range(at - 2, 0, -1):
        if tokens[j].kind is TokenType.R_PAREN:
            depth += 1
        elif tokens[j].kind is TokenType.L_PAREN:
            depth -= 1
        elif depth == 0 and tokens[j].raw.upper() == "BETWEEN":
            return tokens[j - 1].raw.upper() in FRAME_WORDS
    return False


def _hint_words(tokens: list[Tok], at: int, words: set[str]) -> set[int]:
    """The offsets of the items of one `WITH (...)` that are a single word of `words` and
    no name by position."""
    return {tokens[item[0]].start for item in _list_items(tokens, at)
            if len(item) == 1 and not tokens[item[0]].named
            and tokens[item[0]].raw.upper() in words}


def _listed_words(trees: list) -> set[str]:
    """The lone words the parse read in a `WITH (...)` as table hints, upper-cased."""
    return {e.name.upper() for t in trees if t is not None
            for h in t.find_all(exp.WithTableHint)
            for e in h.expressions if isinstance(e, exp.Var)}


def _is_hint_word(word: str, dialect: str) -> bool:
    return dialect != "tsql" or word.casefold() in TSQL_TABLE_HINTS


def _unhinted_words(stmt: str, trees: list, dialect: str) -> set[int]:
    """The offsets of the words of a T-SQL `WITH (...)` that the parse read as a table hint
    and that are none: a name (or a mistake), so it keeps its case."""
    words = {word for word in _listed_words(trees) if not _is_hint_word(word, dialect)}
    if not words:
        return set()
    try:
        tokens = _tokens(stmt, dialect)
    except TokenError:
        return set()
    return {at for i in range(len(tokens)) if _with_list(tokens, i)
            for at in _hint_words(tokens, i + 2, words)}


def case_keywords(stmt: str, formatted: str, dialect: str, style, trees: list,
                  calls: keywordcase.UserCalls, body_names: frozenset[str] | set[str]) -> str:
    """`formatted` in `style.keyword_case`: every bare word cased, but those the parse
    names an identifier (`keywordcase.identifier_names`, by spelling), and then the words
    that are no keyword by position written back (`keep_names`).

    A name spelled like a keyword anywhere in the statement is kept as written everywhere by
    that first pass, which shields a word that is the keyword or type at its own place
    (`RETURNS INT` in `f(Int INT)`), so `_release` then judges such a word by position.
    Any doubt, including a layout that does not line up with the statement word for word,
    leaves the word as the shield had it."""
    spelled = identifiercase.apply(stmt, dialect, style.identifier_case)
    cased = keep_names(stmt, keywordcase.apply(
        formatted, keywordcase.identifier_names(spelled, dialect), style.keyword_case, dialect,
        calls, body_names), dialect, style, trees)
    return _release(stmt, formatted, cased, dialect, style, trees)


def _release(stmt: str, formatted: str, cased: str, dialect: str, style, trees: list) -> str:
    """`cased`, with each word the shield kept as written cased when it is no name where it
    stands: a built-in type, a table hint or a frame's `CURRENT ROW` the parse places for
    certain, a word only the grammar can have written there (`sqlalign.grammarwords`: the
    `OVER` of a window beside a column called `OVER`), or a word of a routine's header that is
    spelled like a name of its `$$` body alone."""
    ctx, _ = _build(stmt, dialect, style, trees)
    try:
        written, laid, kept = (_tokens(text, dialect) for text in (stmt, formatted, cased))
    except TokenError:
        return cased
    if not len(written) == len(laid) == len(kept):
        return cased
    facts = ctx.facts(None)
    shut = _table_level_items(written)
    names = _names_like_units(trees, dialect) if any(x.unit for x in written) else ()
    named = {name.casefold() for name in facts.spelled | facts.names}
    for i, (x, y, k) in reversed(list(enumerate(zip(written, laid, kept, strict=True)))):
        body = x.kind is TokenType.HEREDOC_STRING and y.kind is TokenType.HEREDOC_STRING
        if not body and x.raw.casefold() != y.raw.casefold():
            return cased                 # the lists only count alike
        if (x.start in facts.certain or x.start in facts.bare
                or (x.unit and x.start not in names)     # `datepart(week, Week)`: the first
                or (facts.in_type(x.start) and _sized_alike(written, i) and i not in shut
                    and keyword_position(x, ctx, Side(None)))
                or x.start in facts.placed
                or (ctx.descend and x.raw.casefold() not in named
                    and keyword_position(x, ctx, Side(None)))):
            cased = cased[:k.start] + y.raw.lower() + cased[k.start + k.span:]
    return cased


def _names_like_units(trees: list, dialect: str) -> set[int]:
    """The offsets of the date-unit words the parse reads as names: the columns of a table
    called like a date function (`CREATE TABLE extract (Year, Month)`)."""
    return {e.meta["start"] for t in trees if t is not None for e in t.find_all(exp.Identifier)
            if "start" in e.meta and e.name.upper() in dateparts.UNIT_WORDS
            and not dateparts.unit_position(e, dialect)}


def _table_level_items(tokens: list[Tok]) -> set[int]:
    """The indexes of the words a table-level item holds after its leading word (`INDEX
    DATE NONCLUSTERED (DATE)`, `UNIQUE DATE (DATE)`): the parse may read the word after it
    as a column of that type, and the words in the parentheses that follow it as its
    size, so none of them is a certain type."""
    shut: set[int] = set()
    for i in range(1, len(tokens)):
        if tokens[i - 1].raw.upper() not in _TABLE_LEVEL:
            continue
        shut.add(i)
        if i + 1 < len(tokens) and tokens[i + 1].kind is TokenType.L_PAREN:
            depth = 0
            for j in range(i + 1, len(tokens)):
                kind = tokens[j].kind
                depth += (kind is TokenType.L_PAREN) - (kind is TokenType.R_PAREN)
                shut.add(j)
                if depth == 0:
                    break
    return shut


def _sized_alike(tokens: list[Tok], at: int) -> bool:
    """Whether the type word at `at` is bare or takes a size (`int`, `varchar(10)`,
    `varchar(max)`): a word of a type that holds a name (`index date (date)`, which the
    parse reads as a type) is not a certain type."""
    if at + 1 >= len(tokens) or tokens[at + 1].kind is not TokenType.L_PAREN:
        return True
    for token in tokens[at + 2:]:
        if token.kind is TokenType.R_PAREN:
            break
        if token.kind not in (TokenType.NUMBER, TokenType.COMMA) and token.raw.upper() != "MAX":
            return False
    return True


def keep_names(stmt: str, formatted: str, dialect: str, style, trees: list) -> str:
    """`formatted` with each word that `keyword_case` changed and that is no keyword by
    position (`keyword_position`) written as `stmt` has it, nothing else changed.

    `keywordcase.apply` cases every bare word the parse does not name an identifier, and the
    parse names few: a type of the author's (`@id tSessionId`), an option word the dialect
    has no keyword for (`DISTRIBUTION = ROUND_ROBIN`), a function it reads as another
    (`UNNEST(x)` in T-SQL). The layout leaves those words as written under `upper`, so under
    the other cases it must, or the layouts differ in more than keyword case and the guard,
    which holds the result to this same judgment, declines the statement. The words of a
    plpgsql routine's `$$` body are read the way the guard reads them, by the body's own
    plan (a body in another language, or one the tokenizer cannot read, is not touched).
    Returned as it is for a statement that is raw text, and when the two texts do not line
    up token for token (the guard then reports it).
    """
    ctx, raw = _build(stmt, dialect, style, trees)
    if raw is not None:
        return formatted
    try:
        written, laid = _tokens(stmt, dialect), _tokens(formatted, dialect)
    except TokenError:
        return formatted
    return _keep(written, laid, formatted, ctx, Side(None))


def keep_neighbour_names(stmt: str, formatted: str, dialect: str) -> str:
    """`formatted` with each name `names_by_neighbour` finds in `stmt` written as `stmt`
    has it: under `upper` too the layout writes some in capitals (`a::NAME.Kind`), where
    `keep_names` is not run. A `$$` body's statements are each put through this as they
    are laid out. As it is when the two texts do not line up token for token, which the
    guard then reports."""
    try:
        written, laid = _tokens(stmt, dialect), _tokens(formatted, dialect)
    except TokenError:
        return formatted
    if len(written) != len(laid):
        return formatted
    text = formatted
    for x, y in reversed(list(zip(written, laid, strict=True))):
        if x.raw != y.raw and x.raw.casefold() == y.raw.casefold() and names_by_neighbour(x):
            parts = re.split(r"(\s+)", text[y.start:y.start + y.span])
            parts[::2] = x.raw.split()
            text = text[:y.start] + "".join(parts) + text[y.start + y.span:]
    return text


def _keep(written: list[Tok], laid: list[Tok], text: str, ctx: Context, side: Side) -> str:
    """`text`, whose tokens are `laid`, with each word of `written` (the input's tokens)
    that `keep_names` writes back, the words of a `$$` body included. `text` as it is
    when the two lists are not the same length. The edits need not keep a token's length (a dotted
    capital I changes it), so they are made from the last to the first."""
    if len(written) != len(laid):
        return text
    for x, y in reversed(list(zip(written, laid, strict=True))):
        if (x.kind is TokenType.HEREDOC_STRING and y.kind is TokenType.HEREDOC_STRING
                and ctx.descend and side.body is None):
            tag_x, tag_y = DOLLAR_TAG.match(x.raw), DOLLAR_TAG.match(y.raw)
            if tag_x is None or tag_y is None or tag_x.group(0) != tag_y.group(0):
                continue
            cut = len(tag_x.group(0))
            body_x, body_y = x.raw[cut:-cut], y.raw[cut:-cut]
            try:
                inner = _keep(_tokens(body_x, ctx.dialect), _tokens(body_y, ctx.dialect),
                              body_y, ctx, Side(body_x))
            except TokenError:
                continue             # a body the tokenizer cannot read is compared exactly
            text = text[:y.start + cut] + inner + text[y.start + y.span - cut:]
        elif (x.raw != y.raw and identifiercase.is_word(x.raw)
                and x.raw.casefold() == y.raw.casefold() and not keyword_position(x, ctx, side)):
            text = text[:y.start] + x.raw + text[y.start + y.span:]
    return text


def _stretches(body: str, texts) -> list[tuple[int, int]]:
    """Where each of `texts` stands in `body`."""
    return [(at, at + len(text)) for text in texts if text
            for at in (m.start() for m in re.finditer(re.escape(text), body))]


# The words a clause opens with that a layout reads itself: no statement is under a comment
# above one.
_CONSTRUCT_WORDS = frozenset(("begin", "case", "else", "elseif", "elsif", "end", "exception",
                              "for", "foreach", "if", "loop", "repeat", "until", "when",
                              "while"))


def _clause_heads(piece: str, dialect: str) -> tuple[list, int]:
    """`plpgsqltext.heads` of `piece`, read on past a `DECLARE` with nothing declared."""
    heads, cut = plpgsqltext.heads(piece, dialect)
    while heads and heads[-1].name == "declare" and plpgsql._first_word(
            piece[plpgsqltext._skip_trivia(piece, cut, dialect):]) == "begin":
        more, end = plpgsqltext.heads(piece[cut:], dialect)
        heads += [head._replace(start=head.start + cut, end=head.end + cut) for head in more]
        cut += end
    return heads, cut


def _skip_glued_to_code(text: str, dialect: str) -> str:
    """`text` from the block comment it opens with on the row of its code, when that
    comment says `sqlalign: skip`; "" otherwise. A layout reads no control word behind such
    a comment, so the whole of it is one statement, but for an `END`."""
    code = plpgsqltext._own_line_comments(text)[1].lstrip()
    if not code.startswith("/*") or plpgsql._COMMENT_BEFORE_END.match(code):
        return ""
    return code if SKIP_RE.search(code[:plpgsqltext._skip_trivia(code, 0, dialect)]) else ""


def skipped_stretches(body: str, dialect: str) -> list[tuple[int, int]]:
    """Where each statement the layout of the body `body` leaves alone under
    `-- sqlalign: skip` stands in it, the control words glued to its front (`BEGIN`,
    `IF c THEN`) left out. Nothing in one is recased. The comment stands on a row of its
    own above the statement, or inside it. A construct (`IF`, a loop, `END`) and a
    `DECLARE` section are laid out all the same. Empty for T-SQL, whose bodies are no
    strings: `tsqlbody.kept_spans` reads those."""
    found: list[tuple[int, int]] = []
    if dialect == "tsql":
        return found
    pieces = [(piece, at, *_clause_heads(piece, dialect))
              for piece, at in plpgsql._body_pieces_at(body, dialect)]
    # A `DECLARE` opens a section where a `BEGIN` closes one. In Databricks, and in a body
    # of plain SQL, it is a statement like any other.
    sectioned = dialect != "databricks" and any(
        head.name == "begin" for _, _, heads, _ in pieces for head in heads)
    declaring = False
    for piece, at, heads, cut in pieces:
        end, glued = 0, ""
        for head in heads:
            if glued := _skip_glued_to_code(piece[end:], dialect):
                break
            if head.name == "begin":
                declaring = False
            elif head.name == "declare":
                if not sectioned:
                    cut = end
                    break
                declaring = True
            end = head.end
        else:
            glued = _skip_glued_to_code(piece[end:], dialect)
        if declaring:
            continue
        if glued:
            found.append((at + len(piece) - len(glued), at + len(piece)))
            continue
        rest = piece[cut:].lstrip()
        start = at + len(piece) - len(rest)
        code = plpgsqltext._skip_trivia(rest, 0, dialect)
        if plpgsql._first_word(rest[code:]) in _CONSTRUCT_WORDS:
            continue
        for mark in SKIP_RE.finditer(rest):
            row = body[:start + mark.start()].rpartition("\n")[2]
            if mark.start() >= code or not re.sub(r"/\*.*?(\*/|$)", "", row).strip():
                found.append((start, at + len(piece)))
                break
    return found


def skipped_spans(text: str, dialect: str) -> list[tuple[int, int]]:
    """`skipped_stretches` of the body of the statement `text`, as offsets in `text`."""
    if (split := plpgsql.split_body(text, dialect)) is not None:
        body, at = split[1], len(split[0])
    elif (shape := scripting.parts_of(text, dialect)) is not None:
        body, at = shape.body, text.find(shape.header + shape.body) + len(shape.header)
    else:
        return []
    return [(at + start, at + end) for start, end in skipped_stretches(body, dialect)]


def restore_skipped(body: str, cased: str, dialect: str) -> str:
    """`cased`, which is the body `body` with letters recased, with each statement under
    `-- sqlalign: skip` as `body` has it."""
    for start, end in skipped_stretches(body, dialect):
        cased = cased[:start] + body[start:end] + cased[end:]
    return cased


def _build(stmt: str, dialect: str, style, trees: list,
           as_written: list[str] = ()) -> tuple[Context, frozenset[int] | None]:
    """What the guard knows of `stmt`: its Context, and, for a statement that is raw
    text (the parse names no identifier in it), the offsets of its keywords."""
    memo: dict = {}
    first = next((t for t in trees if t is not None), None)
    raw = first is None or isinstance(first, exp.Command)
    explained = (_explained(stmt, dialect) or _fragment(stmt, dialect)) if raw else None
    carried_facts = carried.facts_for(stmt, dialect) if explained is None else None
    if raw and carried_facts is not None and carried_facts[0] is not None:
        explained = carried_facts          # the statement with its carried clauses left out
    descend = first is not None and plpgsqltext.is_dollar_create(first, dialect)

    def facts(body: str | None) -> Facts:
        if body is None:
            if "top" not in memo:
                memo["top"] = Facts(explained[0] if explained else
                                    [(t, 0) for t in trees if t is not None], dialect)
                memo["top"].verbatim = nested_command_spans(stmt, trees)
                memo["top"].certain = _placed_keywords(stmt, trees, dialect)
                memo["top"].options.update(memo["top"].certain)
                memo["top"].offsets.update(_unhinted_words(stmt, trees, dialect))
                if explained:
                    memo["top"].options.update(explained[1])
                if carried_facts is not None:
                    memo["top"].options.update(carried_facts[1])
                # A GRANT read as raw text: its own words are keywords and the rest
                # names, whatever they spell like.
                for start, _, is_keyword in grantwords.classify(stmt, dialect) or ():
                    (memo["top"].options if is_keyword else memo["top"].offsets).add(start)
                # A statement kept as written has its own words cased by position, whatever
                # its indent.
                lead = len(split_prefix(stmt)[0])
                lead += len(stmt[lead:]) - len(stmt[lead:].lstrip())
                memo["top"].options.update(
                    lead + start for start, _ in verbatimcase.spans(stmt[lead:], dialect))
                memo["top"].offsets.update(
                    lead + at for at in verbatimcase.raw_value_words(stmt[lead:], dialect))
                memo["top"].offsets.update(_language_names(stmt, dialect))
                if dialect == "tsql":
                    # `RETURN`, `SET IDENTITY_INSERT t ON`: the words the engine cases
                    # without laying the statement out (`tsqlbody.kept_statement`).
                    from sqlalign import tsqlbody
                    memo["top"].options.update(
                        lead + at for at in tsqlbody.kept_offsets(stmt[lead:]))
                if not raw:
                    memo["top"].placed = grammar_words(stmt, trees, dialect, facts=memo["top"])
                elif explained and explained[0]:        # one statement, inside the raw text
                    tree, base = explained[0][0]
                    memo["top"].placed = {
                        base + at for at in grammar_words(explained[2], [tree], dialect)}
            return memo["top"]
        if body not in memo:
            header = facts(None)                      # with its parameters
            memo[body] = _body_facts(body, dialect, frozenset(header.names | header.spelled))
            memo[body].names |= header.names
            memo[body].spelled |= header.spelled
        return memo[body]

    def own_call(token: Tok, body: str | None) -> bool:
        """The author's own calls are only in the house parse, which keeps a
        call's name as written."""
        if body is not None:
            return token.start in facts(body).calls
        if "calls" not in memo:
            memo["calls"] = {start for start, _ in user_call_spans(stmt, dialect)}
        return token.start in memo["calls"]

    def plan(body: str) -> bodycase.Plan:
        key = ("plan", body)
        if key not in memo:
            memo[key] = bodycase.plan(body, dialect,
                                      frozenset(facts(None).spelled | facts(None).names))
        return memo[key]

    def kept(body: str) -> list[tuple[int, int]]:
        key = ("kept", body)
        if key not in memo:
            memo[key] = [*_stretches(body, as_written), *skipped_stretches(body, dialect)]
        return memo[key]

    def declared(body: str) -> set[str]:
        key = ("declared", body)
        if key not in memo:
            memo[key] = _variables(body, dialect)
        return memo[key]

    ctx = Context(dialect, style.keyword_case, descend,
                  facts, own_call, lambda: KEYWORDS[dialect], plan=plan,
                  function_case=style.function_case, type_case=style.type_case,
                  identifier_case=style.identifier_case, literal_case=style.literal_case,
                  extra_keywords=style.extra_keywords, extra_functions=style.extra_functions,
                  kept=kept, declared=declared,
                  laid_out=descend and plpgsqltext.body_language(first) is not None)
    if explained is None and (first is None or any(
            isinstance(t, exp.Command) or (isinstance(t, exp.Set) and t.find(exp.Command))
            for t in trees)):
        return ctx, frozenset(facts(None).options)
    return ctx, None


def _language_names(stmt: str, dialect: str) -> set[int]:
    """The offsets of the language names of a routine's header (`LANGUAGE SQL`): a name, so
    `keyword_case` leaves it as written whatever it spells like. Only a `CREATE ... FUNCTION`
    or `PROCEDURE` has one, and only an unquoted word after a `LANGUAGE` outside the parameter
    list and the `$$` body (one token) counts, so a column or alias called `language`
    (`select a as language from t`) names nothing."""
    try:
        tokens = _tokens(stmt, dialect)
    except TokenError:
        return set()
    head = [token.raw.upper() for token in tokens[:8]]
    if not head or head[0] != "CREATE" or not {"FUNCTION", "PROCEDURE"} & set(head):
        return set()
    found: set[int] = set()
    depth = 0
    for token in tokens:
        depth += (token.kind is TokenType.L_PAREN) - (token.kind is TokenType.R_PAREN)
        if (depth == 0 and token.before.upper() == "LANGUAGE" and token.raw.isidentifier()
                and token.earlier.upper() not in ("AS", ".", ",")):
            found.add(token.start)
    return found


def region_keywords(text: str, start: int, end: int, tree: exp.Expression, base: int,
                    dialect: str) -> dict[int, str]:
    """The words in `text[start:end]` that stand where a keyword does, by offset in
    `text`, each as `word_kind` reads it (`keyword`, `function` or `type`), given
    `tree`, the parse of that stretch (its offsets are `base` apart from `text`'s).
    The same judgment the guard makes of a statement the parse reads, so a statement
    kept as raw text with a query or an expression inside it is cased by what the
    parse knows of that part and not by a list of words."""
    calls = {base + call.meta["sqlalign_name_span"][0] for call in _own_calls(tree, dialect)
             if "sqlalign_name_span" in call.meta}
    facts = Facts([(tree, base)], dialect, calls)
    facts.offsets.update(_unhinted_words(text, [tree], dialect))
    ctx = Context(dialect, "upper", False, lambda _: facts,
                  lambda token, _: token.start in calls, lambda: KEYWORDS[dialect])
    return {t.start: word_kind(t, ctx, Side(None)) for t in _tokens(text, dialect)
            if start <= t.start < end and keyword_position(t, ctx, Side(None))}


# What is known of a statement that sqlglot reads as raw text: the parse of the part of it that
# is a statement, by the offset it starts at; the offsets of the words around that part; and
# the text of the part.
Explained = tuple[list[tuple[exp.Expression, int]], set[int], str]

# The piece of a T-SQL block that follows a `;` inside it (`set @i += 1;` then `end`): the
# splitter cuts at every top-level `;`, so the words that close or open the block arrive as a
# piece of their own, which sqlglot reads as raw text.
_BLOCK_WORDS = re.compile(
    r"\s*(?P<k>END(?:\s+(?:TRY|CATCH))?|BEGIN\s+(?:TRY|CATCH)|ELSE)\s*;?\s*$", re.IGNORECASE)


def _fragment(stmt: str, dialect: str) -> Explained | None:
    """A T-SQL piece of nothing but `END` / `ELSE` / `BEGIN TRY`: those words are the
    keywords, by position. The same shape of result as `_explained`."""
    closing = _BLOCK_WORDS.match(stmt) if dialect == "tsql" else None
    if closing is None:
        return None
    return [], {closing.start("k") + word.start()
                for word in re.finditer(r"[A-Za-z]+", closing.group("k"))}, ""


def _explained(stmt: str, dialect: str) -> Explained | None:
    """`EXPLAIN [ANALYZE] [(options)] SELECT ...`, which sqlglot reads as one raw command:
    the parse of the query after the words, by offset in `stmt`, and the offsets of the
    words (the formatter lays the query out and cases the words). None when `stmt` is not
    one."""
    from sqlalign.formatter import _EXPLAIN_QUERY, explain_word_spans  # lazy: cycle

    if dialect == "tsql":
        return None
    lead = len(split_prefix(stmt)[0])
    head = _EXPLAIN_QUERY.match(stmt[lead:])
    if head is None:
        return None
    base = lead + head.end()
    try:
        trees = sqlcache.parse(stmt[base:], read=parse_dialect(dialect))
    except sqlcache.PARSE_FAILURES:
        return None
    words = {lead + start for start, _ in explain_word_spans(head.group(0))}
    return [(t, base) for t in trees if t is not None], words, stmt[base:]


def first_change_frame(source: str, output: str, dialect: str, style,
                       keywords: frozenset[int],
                       kinds: dict[int, str] | None = None) -> str | None:
    """A message naming the first token `output` changes from `source` beyond the
    allowances, when only the words at the offsets `keywords` (in `source`) may change
    case: the frame a layout writes itself (a T-SQL routine's `AS`, `BEGIN`, `IF`, a
    trigger's header), where no parse says which words are names. Raises `TokenError`
    when either text cannot be tokenized."""
    facts = Facts([], dialect)
    plan = bodycase.Plan(keywords, (), kinds or {})
    ctx = Context(dialect, style.keyword_case, False, lambda _: facts, lambda token, _: False,
                  lambda: KEYWORDS[dialect], plan=lambda _: plan,
                  function_case=style.function_case, type_case=style.type_case,
                  literal_case=style.literal_case, extra_keywords=style.extra_keywords,
                  extra_functions=style.extra_functions)
    return _first_difference(_tokens(source, dialect), _tokens(output, dialect), ctx,
                             Side(source))


def _body_facts(body: str, dialect: str, header: frozenset[str] = frozenset()) -> Facts:
    """What the SQL statements of a `$$` body say, by offset in the body. The
    other clauses (`DECLARE n int`, `RAISE NOTICE`) contribute nothing: their
    keywords are read by `sqlalign.bodycase`. `header` is the names of the routine's own
    header."""
    tokens = _tokens(body, dialect)
    variables = _declared_words(tokens)
    declared = frozenset(token.raw for token in variables)
    known = declared | header
    placed: set[int] = set()
    read: list[tuple[int, int]] = []
    nodes: list[tuple[exp.Expression, int]] = []
    calls: set[int] = set()
    pos = 0
    for part in split_statements(body, dialect):
        start, pos = pos, pos + len(part)
        clause = part.strip()
        if not clause:
            continue
        origin = start + len(part) - len(part.lstrip())
        if clause.endswith(";"):
            clause = clause[:-1].strip()
        bare = strip_struct(clause, dialect)
        origin += len(clause) - len(bare)
        if bare[:7].lower() == "perform":
            bare = "select " + bare[7:]                  # the same length: offsets hold
        try:
            parsed = sqlcache.parse(bare, read=parse_dialect(dialect))
        except sqlcache.PARSE_FAILURES:
            continue
        if any(node is not None and is_engine_node(node, dialect) for node in parsed):
            read.append((origin, origin + len(bare)))
            placed.update(origin + at for at in grammar_words(bare, parsed, dialect, known))
        for node in parsed:
            if node is None or not is_engine_node(node, dialect):
                continue
            nodes.append((node, origin))
            for call in _own_calls(node, dialect):
                if "sqlalign_name_span" in call.meta:
                    calls.add(origin + call.meta["sqlalign_name_span"][0])
    found = Facts(nodes, dialect, calls)
    found.names |= declared
    placed.update(grammarwords.lock_words(tokens))
    for start, end in _query_stretches(tokens, read, len(body)):
        placed.update(start + at for at in _query_grammar_words(body[start:end], dialect, known))
    # `declare from int` parses, as a query from a table `int`: the variable is no keyword.
    found.placed = placed - {token.start for token in variables}
    return found


@functools.lru_cache(maxsize=256)
def _query_grammar_words(query: str, dialect: str, names: frozenset[str]) -> frozenset[int]:
    """`grammar_words` of a query inside a clause of a `$$` body."""
    try:
        trees = sqlcache.parse(query, read=parse_dialect(dialect))
    except sqlcache.PARSE_FAILURES:
        return frozenset()
    return frozenset(grammar_words(query, trees, dialect, names))


# The words that start a query: after a `FOR` (`c CURSOR FOR SELECT ...`, `OPEN c FOR
# EXECUTE ...`) they are keywords, never the variable of a loop.
_QUERY_STARTS = frozenset(("SELECT", "WITH", "VALUES", "TABLE", "INSERT", "UPDATE", "DELETE",
                           "MERGE", "EXECUTE", "EXPLAIN", "SHOW"))


# The words that open a row lock clause (`FOR SHARE`, `FOR NO KEY UPDATE`): after a `FOR` they
# are not the variable of a loop. (`FOR KEY SHARE` is read by `grammarwords.lock_words`.)
_LOCK_WORDS = frozenset(("SHARE", "NO"))


def _declared_names(body: str, dialect: str) -> set[str]:
    """The variables a `$$` body declares or loops over (`_declared_words`)."""
    return {token.raw for token in _declared_words(_tokens(body, dialect))}


def _declared_words(tokens: list[Tok]) -> list[Tok]:
    """Where a `$$` body names a variable: the first word of each declaration between
    `DECLARE` and `BEGIN`, and the word after `FOR` or `FOREACH` unless it starts a query or a
    row lock clause. Such a name is the author's whatever it spells like."""
    found: list[Tok] = []
    locks = grammarwords.lock_words(tokens)
    declaring = starts = False
    previous = ""
    for token in tokens:
        word = token.raw.upper()
        if word == "BEGIN":
            declaring = starts = False
        elif word == "DECLARE":
            declaring = starts = True
        elif declaring and starts and identifiercase.is_word(token.raw):
            found.append(token)
            starts = False
        elif token.kind is TokenType.SEMICOLON:
            starts = declaring
        elif (previous in ("FOR", "FOREACH") and identifiercase.is_word(token.raw)
              and word not in _QUERY_STARTS
              and word not in _LOCK_WORDS and token.start not in locks):
            found.append(token)
        previous = word
    return found


# What stands before a bound cursor given arguments: `OPEN c(1)`, `FOR r IN c(1) LOOP`.
_OPENS_CURSOR = re.compile(r"(?:\bopen|\bfor\s+[\w$]+\s+in)\s+\Z", re.IGNORECASE)


def _cursors(body: str, dialect: str) -> set[str]:
    """The names a `$$` body declares as bound cursors (`c [[NO] SCROLL] CURSOR`), folded."""
    words = [token.raw for token in _tokens(body, dialect)]
    found = set()
    for i, word in enumerate(words):
        if word.upper() != "CURSOR":
            continue
        at = i - 1
        while at >= 0 and words[at].upper() in ("NO", "SCROLL"):
            at -= 1
        if at >= 0 and identifiercase.is_word(words[at]):
            found.add(words[at].casefold())
    return found


def _variables(body: str, dialect: str) -> set[str]:
    """The variables of a `$$` body, folded: `_declared_names` and Snowflake's `LET x`."""
    lets = {b.raw for a, b in pairwise(_tokens(body, dialect)) if a.raw.upper() == "LET"}
    return {name.casefold() for name in _declared_names(body, dialect) | lets}


def body_names(body: str, dialect: str, header: frozenset[str] = frozenset()) -> frozenset[int]:
    """The offsets of the words of a `$$` body that `identifier_case` folds: every unquoted
    name, wherever it stands, so a variable has one case in its declaration, its targets and
    its expressions. A statement the engine lays out is read as a top-level one is
    (`identifiercase.spans`). In the rest, a word is a name when it is no keyword, type or
    called function, and either is not spelled like a keyword or is spelled like a name the
    body declares or a statement of it names. `header` is the routine's own names."""
    facts = _body_facts(body, dialect)
    facts.spelled |= header
    plan = bodycase.plan(body, dialect, header)
    ctx = Context(dialect, "upper", False, lambda _: facts,
                  lambda token, _: token.start in facts.calls, lambda: KEYWORDS[dialect],
                  plan=lambda _: plan)
    tokens = _tokens(body, dialect)
    declared = _variables(body, dialect) | {name.casefold() for name in header}
    known = declared | {name.casefold() for name in facts.spelled | facts.names}
    placed: set[int] = set()
    parsed: list[tuple[int, int]] = []      # the stretches whose names the parse places
    for start, end in plan.engine:
        spans = identifiercase.spans(body[start:end], dialect)
        placed.update(start + at for at, _ in spans)
        if spans:
            parsed.append((start, end))
    for at, end in _query_stretches(tokens, parsed, len(body)):
        placed.update(at + s for s, _ in identifiercase.spans(body[at:end], dialect))
    cursors = _cursors(body, dialect)
    types = _declared_type_words(tokens) | _cast_type_words(tokens)
    keys = identifiercase.path_keys(body, dialect)
    found: set[int] = set()
    for token in tokens:
        if token.start in keys or token.start in types:
            continue
        if token.start in placed or _name_pair(token):
            found.add(token.start)
            continue
        if (not identifiercase.is_word(token.raw) or token.unit
                or not identifiercase.foldable(token.raw) or token.prev is TokenType.PARAMETER
                or token.before == "%"):
            continue
        if token.after is TokenType.L_PAREN and not (          # a called function
                token.raw.casefold() in cursors and _OPENS_CURSOR.search(body[:token.start])):
            continue
        variable = token.raw.casefold() in declared
        if token.prev is TokenType.COLON:            # a path's key was left above
            if variable:
                found.add(token.start)
            continue
        if _lock_clause(token) and not _opens_loop(token, body):
            continue
        if any(start <= token.start < end for start, end in parsed):
            # What the parse places no name at is none, but for a variable spelled like a
            # keyword, which it may read as that word.
            if not (variable and token.raw.upper() in KEYWORDS[dialect]):
                continue
        elif not (token.raw.casefold() in known or token.raw.upper() not in KEYWORDS[dialect]):
            continue
        if (not keyword_position(token, ctx, Side(body))
                or (variable and token.start in plan.bare)):
            found.add(token.start)
    return frozenset(found)


def _query_stretches(tokens: list[Tok], parsed: list[tuple[int, int]],
                     size: int) -> list[tuple[int, int]]:
    """Where a query stands inside a clause the parse does not read whole (`IF EXISTS
    (SELECT ...)`, `FOR r IN SELECT ... LOOP`, `RETURN QUERY SELECT ...`): from its first
    word to the bracket that closes around it, the `LOOP` or `;` after it."""
    found = []
    for i, token in enumerate(tokens):
        if (token.raw.upper() not in ("SELECT", "WITH")
                or any(start <= token.start < end for start, end in parsed)):
            continue
        depth, end = 0, size
        for other in tokens[i + 1:]:
            depth += (other.kind is TokenType.L_PAREN) - (other.kind is TokenType.R_PAREN)
            if depth < 0 or (depth == 0 and (other.kind is TokenType.SEMICOLON
                                            or other.raw.upper() == "LOOP")):
                end = other.start
                break
        found.append((token.start, end))
    return found


def _lock_clause(token: Tok) -> bool:
    """A word of `FOR KEY SHARE` or `FOR NO KEY UPDATE`, never a variable there."""
    word, before = token.raw.upper(), token.before.upper()
    return ((word in ("KEY", "SHARE", "NO", "UPDATE") and before == "FOR")
            or (word == "SHARE" and before == "KEY")
            or (word == "KEY" and before == "NO" and token.earlier.upper() == "FOR"))


_LOOP_OVER = re.compile(r"\s+(?:in|slice)\b", re.IGNORECASE)


def _opens_loop(token: Tok, body: str) -> bool:
    """Whether the word is a loop's variable (`FOR key IN`, `FOREACH no SLICE 1 IN`),
    which is no word of a lock clause."""
    return _LOOP_OVER.match(body, token.start + token.span) is not None


def _cast_type_words(tokens: list[Tok]) -> set[int]:
    """The offsets of the words of a type after `::` or in `CAST(x AS ...)`, dotted ones
    whole (`Sch.My_Type`)."""
    found: set[int] = set()
    for i, token in enumerate(tokens):
        if token.kind is TokenType.DCOLON:
            chain, j = [], i + 1
            while j < len(tokens) and identifiercase.is_word(tokens[j].raw):
                chain.append(tokens[j].start)
                if j + 1 >= len(tokens) or tokens[j + 1].kind is not TokenType.DOT:
                    break
                j += 2
            found.update(chain)
        elif token.raw.upper() == "AS" and _in_cast(tokens, i):
            chain, j = [], i + 1
            while j < len(tokens) and identifiercase.is_word(tokens[j].raw):
                chain.append(tokens[j].start)
                j += 2 if (j + 1 < len(tokens) and tokens[j + 1].kind is TokenType.DOT) else 1
            if chain and j < len(tokens) and tokens[j].kind is TokenType.R_PAREN:
                found.update(chain)
    return found


def _in_cast(tokens: list[Tok], at: int) -> bool:
    """Whether the `AS` at `at` is the one of a `CAST(x AS ...)`."""
    depth = 0
    for i in range(at - 1, 0, -1):
        depth += (tokens[i].kind is TokenType.R_PAREN) - (tokens[i].kind is TokenType.L_PAREN)
        if depth < 0:
            return tokens[i - 1].raw.upper() in ("CAST", "TRY_CAST")
    return False


def _declared_type_words(tokens: list[Tok]) -> set[int]:
    """The offsets of the words of the types a `$$` body declares (`v My_Type`): a type's
    name is not a name `identifier_case` folds, built in or not. The variable or column of
    `x%TYPE` is one."""
    found: set[int] = set()
    declaring = False
    part: list[Tok] = []          # the declaration being read
    for token in tokens:
        word = token.raw.upper()
        if word == "DECLARE":
            declaring, part = True, []
        elif word == "BEGIN":
            declaring = False
        elif declaring and token.kind is TokenType.SEMICOLON:
            typed = part[1:]
            stop = next((i for i, t in enumerate(typed) if t.kind is TokenType.COLON_EQ
                         or t.kind is TokenType.EQ
                         or t.raw.upper() in ("DEFAULT", "CURSOR", "ALIAS")), len(typed))
            typed = typed[:stop]
            if not any(t.raw == "%" for t in typed):
                found.update(t.start for t in typed)
            part = []
        elif declaring:
            part.append(token)
    return found


def fold_body_names(stmt: str, laid: str, dialect: str, case: str,
                    header: frozenset[str], as_written: list[str]) -> str:
    """`laid`, a routine or a block with its `$$` body laid out, with the names of that body
    (`body_names`, read from `stmt`) in `case`. A statement in `as_written` (skipped or
    passed through) keeps its text. `laid` as it is when the two do not line up."""
    try:
        written, out = _tokens(stmt, dialect), _tokens(laid, dialect)
    except TokenError:
        return laid
    bodies, laid_bodies = (                                    # Snowflake's is a string
        [t for k, t in enumerate(found) if DOLLAR_TAG.match(t.raw)
         and opens_body([b.raw.upper() for b in found[max(0, k - 3):k]])]
        for found in (written, out))
    if len(bodies) != len(laid_bodies):
        return laid
    for x, y in reversed(list(zip(bodies, laid_bodies, strict=True))):
        cut = len(DOLLAR_TAG.match(x.raw).group(0))
        before, after = x.raw[cut:-cut], laid[y.start + cut:y.start + y.span - cut]
        try:
            names = body_names(before, dialect, header)
            a, b = _tokens(before, dialect), _tokens(after, dialect)
        except TokenError:
            continue
        if len(a) != len(b):
            continue
        kept = _stretches(before, as_written)
        folding = {s.start for s in a if s.start in names
                   and not any(start <= s.start < end for start, end in kept)}
        # A cursor keeps one spelling: where a use cannot be folded, none of them is.
        cursors = _cursors(before, dialect)
        unfolded = {s.raw.casefold() for s in a if s.raw.casefold() in cursors
                    and s.start not in folding and s.raw != identifiercase.fold(s.raw, case)}
        for s, t in reversed(list(zip(a, b, strict=True))):
            if (s.start in folding and s.raw.casefold() == t.raw.casefold()
                    and s.raw.casefold() not in unfolded):
                after = (after[:t.start] + identifiercase.fold(t.raw, case)
                         + after[t.start + t.span:])
        laid = laid[:y.start + cut] + after + laid[y.start + y.span - cut:]
    return laid


def positions_change(source: str, laid: str, blocks: frozenset[str], dialect: str) -> str | None:
    """Why a block tag of `laid` stands somewhere else among the tokens than it
    did in `source`, or None. The tags are masked as comments, which the token
    guard drops, so each is put back as a token here: the same tokens, in the same
    order, must lie between the same tags. Not even a comma may cross one: it is
    the author's punctuation, and where it stands against a tag decides what each
    rendering of the model says."""
    pattern = templating.block_pattern(blocks)
    tags = [pattern.findall(t) for t in (source, laid)]
    if tags[0] != tags[1]:
        return "a template tag was moved or repeated"
    try:
        streams = [[(i, token) for i, part in enumerate(pattern.split(text))
                    for token in templating.significant(part, dialect)]
                   for text in (source, laid)]
    except TokenError:
        return "a template tag sits where the text cannot be read"
    return None if streams[0] == streams[1] else "a template tag moved past SQL"
