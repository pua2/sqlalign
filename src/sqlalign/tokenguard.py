"""The token guard: the output's tokens are the input's tokens.

`ast_equal` compares two sqlglot trees, so anything sqlglot reads the same way
on both sides passes it: a next statement's first word read as an alias, a user
function's name in another case, `"text"` printed as `[text]` for T-SQL. This is
the backstop for that whole class. After a statement is laid out, both texts are
tokenized once with the guards' tokenizer, whitespace and comments dropped, and
the streams must match token for token, in order, exactly and case-sensitively.

The only differences allowed are the closed list below, each named for the
setting or the documented behaviour that licenses it. Anything else is reported
as the first differing pair and the statement is declined. A routine's `$$` body
is one token to the tokenizer, so the comparison descends into it: a body
statement is laid out by the same engine and is held to the same rule.

What the parse knows (which word is an identifier, which token is an alias, which
is a call to the author's own function) it knows by OFFSET in the text it parsed,
so a word is judged where it is written and not by how it is spelt.
"""
from __future__ import annotations

import re
from collections.abc import Callable
from typing import NamedTuple

import sqlglot
from sqlglot import exp
from sqlglot.errors import TokenError
from sqlglot.parser import Parser
from sqlglot.tokens import TokenType

from sqlalign import spelling, sqlcache
from sqlalign.casing import is_builtin_function, parse_dialect
from sqlalign.keywords import KEYWORDS

# The masks `templating.mask` puts over template expressions: the same text on
# both sides by construction, so any difference at all is a change.
_MASK_PREFIX = "_sqla_tpl_"

# What may precede a literal's body: the letters before an opening quote (`n'`,
# `E'`, `r"`, `U&'`), or T-SQL's quoteless hex prefix.
_LITERAL_PREFIX = re.compile(r"0[xX]|[A-Za-z&]*")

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

_NEQ = frozenset({"<>", "!="})
_DECIMAL = frozenset({"numeric", "decimal"})

# The words that open one property of a `$$` function's header. `plpgsql`
# writes them in a fixed order whatever order the author used.
_PROPERTY_WORDS = frozenset({"RETURNS", "LANGUAGE", "STABLE", "IMMUTABLE", "VOLATILE",
                             "SECURITY", "AS"})

# The words a `$$` body's layout writes itself, which the tokenizer's keyword
# list does not hold.
_BODY_STRUCTURE = frozenset({"DECLARE", "IF", "ELSIF", "ELSE"})

# Grouping keywords that are also names the author may give a function.
_GROUPING = frozenset({TokenType.CUBE, TokenType.ROLLUP})

_NEGATABLE = frozenset({TokenType.IS, TokenType.IN, TokenType.BETWEEN})

# A negated predicate's operand is one operand: it ends before any of these, and
# a `NOT` in front of a longer expression is not moved.
_OPERAND_STOPS = frozenset({
    TokenType.AND, TokenType.OR, TokenType.NOT, TokenType.COMMA, TokenType.SEMICOLON,
    TokenType.SELECT, TokenType.FROM, TokenType.WHERE, TokenType.ON, TokenType.THEN,
    TokenType.WHEN, TokenType.ELSE, TokenType.END, TokenType.HAVING,
    TokenType.EQ, TokenType.NEQ, TokenType.LT, TokenType.LTE, TokenType.GT, TokenType.GTE,
    TokenType.PLUS, TokenType.DASH, TokenType.STAR, TokenType.SLASH, TokenType.MOD,
    TokenType.DPIPE, TokenType.LIKE, TokenType.ILIKE, TokenType.RLIKE, TokenType.CARET,
    TokenType.AMP, TokenType.PIPE, TokenType.DIV, TokenType.COLLATE})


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
    kind: TokenType
    raw: str                 # as written, quotes and prefix included
    start: int               # offset in the text it came from
    prev: TokenType | None   # the type of the token before it
    after: TokenType | None  # the type of the token after it
    before: str = ""         # the text of the token before it


class Facts:
    """What the parse says about one text, the statement or one `$$` body, by
    offset in that text."""

    def __init__(self, nodes: list[tuple[exp.Expression, int]], own_calls: set[int] | None = None):
        self.options: set[int] = set()    # `SET NOCOUNT ON`: the option, a keyword
        self.names: set[str] = set()      # identifiers the parse did not place by offset
        self.offsets: set[int] = set()    # identifiers
        self.tables: set[int] = set()     # table aliases
        self.calls = own_calls
        for tree, base in nodes:
            for node in tree.walk():
                if isinstance(node, exp.SetItem) and is_session_option(node):
                    option = node.this.this.this
                    if "start" in option.meta:
                        self.options.add(base + option.meta["start"])
                elif isinstance(node, exp.Identifier) and not node.args.get("quoted"):
                    if "start" in node.meta:
                        self.offsets.add(base + node.meta["start"])
                    else:
                        self.names.add(node.this)
                elif isinstance(node, exp.TableAlias):
                    self._add(self.tables, node.this, base)
                elif isinstance(node, exp.DataType) and node.is_type(exp.DataType.Type.USERDEFINED):
                    # A type the author defined: a name the parse does not mark as one.
                    if isinstance(node.args.get("kind"), str):
                        self.names.add(node.args["kind"])
                elif isinstance(node, exp.JSONPathKey) and isinstance(node.this, str):
                    self.names.add(node.this)
            from sqlalign.sourcecase import misparsed_table_names
            self.names |= misparsed_table_names(tree)

    @staticmethod
    def _add(into: set[int], ident, base: int) -> None:
        if isinstance(ident, exp.Identifier) and "start" in ident.meta:
            into.add(base + ident.meta["start"])

    def is_identifier(self, token: Tok) -> bool:
        return token.start in self.offsets or token.raw in self.names


class Context(NamedTuple):
    """The settings, and what is known about the INPUT statement."""

    dialect: str
    keyword_case: str
    neq_style: str
    decimal_style: str
    table_alias_style: str
    keeps_negated_is: bool                      # the dialect tells `NOT x IS NULL` apart
    descend: bool                               # the statement is a routine with a `$$` body
    facts: Callable[[str | None], Facts]        # for the statement (None) or a body's text
    own_call: Callable[[Tok, str | None], bool]
    keywords: Callable[[], frozenset[str]]      # the dialect's keywords


def _tokens(sql: str, dialect: str) -> list[Tok]:
    from sqlalign.formatter import _guard_tokenizer  # lazy: breaks the import cycle

    found = sqlcache.class_tokens(sql, _guard_tokenizer(dialect))
    kinds = [t.token_type for t in found]
    return [Tok(t.token_type, _spaced(sql[t.start:t.end + 1]), t.start,
                kinds[i - 1] if i else None, kinds[i + 1] if i + 1 < len(kinds) else None,
                sql[found[i - 1].start:found[i - 1].end + 1] if i else "")
            for i, t in enumerate(found)]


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
    return word.upper() if ctx.keyword_case == "upper" else word.lower()


class Side(NamedTuple):
    """Which text a comparison is over: the statement (`body` None) or the text
    of one `$$` body."""

    body: str | None


# ---- the allowances that respell one token --------------------------------
# Each takes the input token and the output token and says whether the pair is
# a difference its setting asks for.

def _keyword_case(a: Tok, b: Tok, ctx: Context, side: Side) -> bool:
    """`Style.keyword_case`: a keyword of the dialect, a built-in type name or a
    built-in function called as a function is printed in the style's case. Never
    an identifier, a call to the author's own function, a qualified name, a
    template mask, or a word that is none of those (`MyType`, a window name, a
    collation, a JSON key)."""
    words = a.raw.split()
    if (not words or not all(w.isidentifier() for w in words) or a.raw == b.raw
            or b.raw != _fold(a.raw, ctx) or a.raw.startswith(_MASK_PREFIX)
            or a.prev in _NAME_AFTER
            or (a.after is TokenType.COLON_EQ and a.before.upper() in _STATEMENT_START)):
        return False
    if len(words) > 1:
        return a.kind is not TokenType.VAR          # `group by`, `character varying`
    facts = ctx.facts(side.body)
    word = a.raw
    if a.start in facts.options:
        return True
    if facts.is_identifier(a):
        return False
    called = a.after is TokenType.L_PAREN
    # Before the built-in check: a body's `Cube(1)` may be the author's own. At
    # the top level a built-in's name is the formatter's to case, and any other
    # name that can be a call is looked up, as only the parse knows.
    if (called and (side.body is not None or (
            a.kind in Parser.FUNC_TOKENS and not is_builtin_function(word, ctx.dialect)))
            and ctx.own_call(a, side.body)):
        return False
    if called and is_builtin_function(word, ctx.dialect):
        return True
    if (called and a.kind in _GROUPING and a.prev not in (
            TokenType.GROUP_BY, TokenType.COMMA, TokenType.L_PAREN)):
        return False         # `perform Cube(1)`: a call the house parse cannot read
    if a.kind is TokenType.VAR:
        return (word.upper() in ctx.keywords()
                or a.before.upper() in _KEYWORD_AFTER.get(word.upper(), ())
                # json_object('k' value v)
                or (word.upper() == "VALUE" and a.before[:1] in ("'", '"'))
                or (side.body is not None and word.upper() in _BODY_STRUCTURE)
                or spelling._cast_type(word, ctx.dialect) not in (
                    None, exp.DataType.Type.USERDEFINED))
    return True


def _literal_prefix_case(a: Tok, b: Tok, ctx: Context, side: Side) -> bool:
    """`Style.keyword_case` again, for the letter before a literal's quote:
    `n'x'` is printed `N'x'`. The quoted text is compared as written."""
    if a.kind not in spelling.LITERAL_TOKENS or a.kind is not b.kind:
        return False
    cut_a, cut_b = (_LITERAL_PREFIX.match(t.raw).end() for t in (a, b))
    return (cut_a == cut_b and a.raw[cut_a:] == b.raw[cut_b:]
            and a.raw[:cut_a].upper() == b.raw[:cut_b].upper())


def _neq_style(a: Tok, b: Tok, ctx: Context, side: Side) -> bool:
    """`Style.neq_style`: `<>` and `!=` are printed as the setting says."""
    return a.raw in _NEQ and b.raw == ctx.neq_style


def _decimal_style(a: Tok, b: Tok, ctx: Context, side: Side) -> bool:
    """`Style.decimal_style`: `numeric` and `decimal` are printed as the setting
    says, unless it says "preserve"."""
    return (ctx.decimal_style != "preserve" and a.raw.casefold() in _DECIMAL
            and not ctx.facts(side.body).is_identifier(a)
            and b.raw == _fold(ctx.decimal_style, ctx))


# By the setting or documented behaviour that licenses each. The others are not
# pair rules and live in the comparison: `table_alias_style` (an `AS` before a
# table alias added or removed), `terminator` (a `;` the layout adds at the end
# of a statement that had none), `moved_negation` (`NOT x IS NULL` printed `x IS NOT NULL`, see
# `layout.conditions`), `get_diagnostics` (the item named in a body's `GET
# DIAGNOSTICS` is printed in upper case), and `dollar_header` (the properties of
# a `$$` function written in `plpgsql`'s fixed order).
PAIR_ALLOWANCES: dict[str, Callable[[Tok, Tok, Context, Side], bool]] = {
    "keyword_case": _keyword_case,
    "keyword_case (literal prefix)": _literal_prefix_case,
    "neq_style": _neq_style,
    "decimal_style": _decimal_style,
}


def _is_as(token: Tok) -> bool:
    return token.kind is TokenType.ALIAS and token.raw.upper() == "AS"


def _moved_negation(a: list[Tok], i: int, b: list[Tok], j: int, ctx: Context,
                    side: Side) -> tuple[int, int] | None:
    """Where both streams resume when `NOT <operand> IS ...` at `a[i]` is
    `<operand> IS NOT ...` at `b[j]`, or `NOT <operand> IN ...` is `<operand>
    NOT IN ...` (likewise BETWEEN), or None. `layout.conditions` puts the NOT on
    the operator, where a reader looks for it. The operand is a single operand:
    a NOT in front of `a = b IN (1)` binds differently from one in front of the
    IN. Postgres keeps `NOT x IS NULL` apart from `x IS NOT NULL` and prints
    what was written."""
    if a[i].kind is not TokenType.NOT:
        return None
    depth, k = 0, i + 1
    while k < len(a):
        kind = a[k].kind
        if kind is TokenType.L_PAREN:
            depth += 1
        elif kind is TokenType.R_PAREN:
            depth -= 1
            if depth < 0:
                return None
        elif depth == 0 and (kind in _NEGATABLE or kind in _OPERAND_STOPS):
            break
        k += 1
    if k == i + 1 or k >= len(a) or a[k].kind not in _NEGATABLE:
        return None
    operator = a[k]
    if (operator.kind is TokenType.IS and ctx.keeps_negated_is
            and k + 1 < len(a) and a[k + 1].kind is TokenType.NULL):
        return None
    operand = a[i + 1:k]
    n = len(operand)
    moved = [operator.kind, TokenType.NOT] if operator.kind is TokenType.IS \
        else [TokenType.NOT, operator.kind]
    if (len(b) < j + n + 2 or [t.kind for t in b[j + n:j + n + 2]] != moved
            or _first_difference(operand, b[j:j + n], ctx, side) is not None):
        return None
    return k + 1, j + n + 2


def _diagnostics_item(a: list[Tok], i: int, y: Tok, side: Side, ctx: Context) -> bool:
    """`GET DIAGNOSTICS n = row_count` in a `$$` body: the item name is a
    keyword and is printed in the style's case (`plpgsql._render_get_diagnostics`)."""
    cased = a[i].raw.lower() if ctx.keyword_case == "lower" else a[i].raw.upper()
    if (side.body is None or i < 2 or a[i - 1].kind is not TokenType.EQ
            or y.raw != cased):
        return False
    for earlier in reversed(a[:i - 1]):
        if earlier.kind is TokenType.SEMICOLON:
            return False
        if earlier.raw.upper() == "DIAGNOSTICS":
            return True
    return False


def _dollar_segments(tokens: list[Tok]) -> tuple[list[Tok], dict[str, list[list[Tok]]]] | None:
    """A `$$` function's tokens as its head (`CREATE FUNCTION f(...)`) and its
    properties by their opening word, or None when it is not one. A final `;`
    is left out."""
    head: list[Tok] = []
    segments: dict[str, list[list[Tok]]] = {}
    current, depth, body = head, 0, False
    for n, t in enumerate(tokens):
        if t.kind is TokenType.L_PAREN:
            depth += 1
        elif t.kind is TokenType.R_PAREN:
            depth -= 1
        word = t.raw.upper()
        if t.kind is TokenType.SEMICOLON and depth == 0 and n == len(tokens) - 1:
            break
        if (depth == 0 and word in _PROPERTY_WORDS
                and (word != "AS" or t.after is TokenType.HEREDOC_STRING)):
            current = [t]
            segments.setdefault(word, []).append(current)
            continue
        current.append(t)
        body = body or t.kind is TokenType.HEREDOC_STRING
    return (head, segments) if body and "AS" in segments else None


def _first_difference(a: list[Tok], b: list[Tok], ctx: Context, side: Side,
                      end: bool = False) -> str | None:
    """The first difference between two token lists, in order, or None. `end`:
    the lists are a whole statement or body, to which the layout may add a `;`."""
    i = j = 0
    facts = ctx.facts(side.body)
    while i < len(a) and j < len(b):
        x, y = a[i], b[j]
        if x.raw == y.raw or any(rule(x, y, ctx, side) for rule in PAIR_ALLOWANCES.values()):
            i, j = i + 1, j + 1
            continue
        if _diagnostics_item(a, i, y, side, ctx):
            i, j = i + 1, j + 1
            continue
        if x.kind is TokenType.HEREDOC_STRING and y.kind is TokenType.HEREDOC_STRING \
                and ctx.descend and side.body is None:
            inner = _compare_bodies(x, y, ctx)
            if inner is not None:
                return inner
            i, j = i + 1, j + 1
            continue
        if (_is_as(x) and ctx.table_alias_style == "bare" and i + 1 < len(a)
                and a[i + 1].start in facts.tables):
            i += 1
            continue
        bare = not (i and _is_as(a[i - 1]))
        if (_is_as(y) and bare and ctx.table_alias_style == "as"
                and x.start in facts.tables):
            j += 1
            continue
        if (resume := _moved_negation(a, i, b, j, ctx, side)) is not None:
            i, j = resume
            continue
        return f"token changed: {x.raw!r} -> {y.raw!r}"
    if i < len(a):
        return f"token dropped: {a[i].raw!r}"
    if j < len(b):
        if (end and len(b) - j == 1 and b[j].kind is TokenType.SEMICOLON
                and a and a[-1].kind is not TokenType.SEMICOLON):
            return None                               # the terminator a statement was given
        return f"token added: {b[j].raw!r}"
    return None


def _compare(a: list[Tok], b: list[Tok], ctx: Context, side: Side) -> str | None:
    """`_first_difference`, except that a `$$` function's properties may come in
    either order: `plpgsql` rebuilds the header from the parse, so `AS $$ ... $$
    LANGUAGE sql` is written `LANGUAGE sql AS $$ ... $$`."""
    if ctx.descend and side.body is None:
        seg_a, seg_b = _dollar_segments(a), _dollar_segments(b)
        if seg_a and seg_b:
            (head_a, props_a), (head_b, props_b) = seg_a, seg_b
            if (props_a.keys() == props_b.keys()
                    and all(len(props_a[k]) == len(props_b[k]) for k in props_a)
                    and (a[-1].kind is not TokenType.SEMICOLON
                         or b[-1].kind is TokenType.SEMICOLON)):
                pairs = [(head_a, head_b)] + [
                    (x, y) for k in props_a for x, y in zip(props_a[k], props_b[k], strict=True)]
                for x, y in pairs:
                    if (found := _first_difference(x, y, ctx, side)) is not None:
                        return found
                return None
    return _first_difference(a, b, ctx, side, end=True)


def _compare_bodies(a: Tok, b: Tok, ctx: Context) -> str | None:
    """Two `$$` bodies, token for token. The delimiter is compared as written:
    Postgres matches `$BODY$` against `$BODY$` and not `$body$`."""
    from sqlalign.splitter import DOLLAR_TAG

    tag_a, tag_b = DOLLAR_TAG.match(a.raw), DOLLAR_TAG.match(b.raw)
    if tag_a is None or tag_b is None or tag_a.group(0) != tag_b.group(0):
        return f"token changed: {a.raw[:20]!r} -> {b.raw[:20]!r}"
    cut = len(tag_a.group(0))
    body_a, body_b = a.raw[cut:-cut], b.raw[cut:-cut]
    try:
        return _compare(_tokens(body_a, ctx.dialect), _tokens(body_b, ctx.dialect), ctx,
                        Side(body_a))
    except TokenError:
        # Another language, or one the tokenizer cannot read: it is not laid
        # out, so it must be the same text.
        return None if body_a == body_b else "token changed: a `$$` body"


def first_change(stmt: str, formatted: str, dialect: str, style, trees: list) -> str | None:
    """A message naming the first token that `formatted` changes from `stmt`
    beyond the allowances, or None when there is no such token. Raises
    `TokenError` when the output cannot be tokenized.

    `trees` is the parse of `stmt` the formatter already holds.
    """
    from sqlalign import plpgsql
    from sqlalign.layout.conditions import _keeps_negated_is_apart
    from sqlalign.sourcecase import user_call_spans

    memo: dict = {}
    first = next((t for t in trees if t is not None), None)
    descend = first is not None and plpgsql.is_dollar_create(first, dialect)

    def facts(body: str | None) -> Facts:
        if body is None:
            if "top" not in memo:
                memo["top"] = Facts([(t, 0) for t in trees if t is not None])
            return memo["top"]
        if body not in memo:
            memo[body] = _body_facts(body, dialect)
            memo[body].names |= facts(None).names     # the header's parameters
        return memo[body]

    def own_call(token: Tok, body: str | None) -> bool:
        """The author's own calls are only in the house parse, which keeps a
        call's name as written."""
        if body is not None:
            return token.start in facts(body).calls
        if "calls" not in memo:
            memo["calls"] = {start for start, _ in user_call_spans(stmt, dialect)}
        return token.start in memo["calls"]

    ctx = Context(dialect, style.keyword_case, style.neq_style, style.decimal_style,
                  style.table_alias_style, _keeps_negated_is_apart(dialect), descend,
                  facts, own_call, lambda: KEYWORDS[dialect])
    return _compare(_tokens(stmt, dialect), _tokens(formatted, dialect), ctx, Side(None))


def _body_facts(body: str, dialect: str) -> Facts:
    """What the SQL statements of a `$$` body say, by offset in the body. The
    other clauses (`DECLARE n int`, `RAISE NOTICE`) contribute nothing, which is
    why a word in one is held to the keyword list."""
    from sqlalign.plpgsql import _ENGINE_TYPES, strip_struct
    from sqlalign.sourcecase import _own_calls
    from sqlalign.splitter import split_statements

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
            parsed = sqlglot.parse(bare, read=parse_dialect(dialect))
        except (sqlglot.errors.ParseError, TokenError):
            continue
        for node in parsed:
            if node is None or not isinstance(node, _ENGINE_TYPES):
                continue
            nodes.append((node, origin))
            for call in _own_calls(node, dialect):
                if "sqlalign_name_span" in call.meta:
                    calls.add(origin + call.meta["sqlalign_name_span"][0])
    found = Facts(nodes, calls)
    found.names |= _declared_names(body, dialect)
    return found


def _declared_names(body: str, dialect: str) -> set[str]:
    """The variables a `$$` body declares or loops over: the first word of each
    declaration between `DECLARE` and `BEGIN`, and the word after `FOR` or
    `FOREACH`. Such a name is the author's whatever it spells like."""
    names: set[str] = set()
    declaring = starts = False
    previous = ""
    for token in _tokens(body, dialect):
        word = token.raw.upper()
        if word == "BEGIN":
            declaring = starts = False
        elif word == "DECLARE":
            declaring = starts = True
        elif declaring and starts and token.raw.isidentifier():
            names.add(token.raw)
            starts = False
        elif token.kind is TokenType.SEMICOLON:
            starts = declaring
        elif previous in ("FOR", "FOREACH") and token.raw.isidentifier():
            names.add(token.raw)
        previous = word
    return names
