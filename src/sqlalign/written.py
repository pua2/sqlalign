"""Spellings sqlglot erases at parse time, kept on the node they belong to.

A parse collapses several spellings into one tree: `DATE '2026-09-01'` and
`CAST('2026-09-01' AS DATE)`, `LEN(x)` and `LENGTH(x)`, `UNION` and `UNION
DISTINCT`, `x ~~* y` and `x ILIKE y`, `c NULLS LAST` and `c` (when the dialect
sorts nulls last anyway), a bare `IDENTITY`, `s.p()` and `s.p`, `1 x` and `1 AS
x`. Each generator then prints its own choice, and the token guard declines the
statement because its tokens changed.

The parser half stamps the node with the spelling at the one point where the
tokens are still in hand; the generator half prints it back. A stamp is only
ever read when it is there, so a node built any other way prints exactly as
sqlglot prints it, and the generator half is a no-op for it.

A call whose arguments are set apart by words (`EXTRACT(a FROM b)`,
`SUBSTRING(a FROM 1 FOR 2)`, `POSITION(a IN b)`) keeps those words, or its
commas, when the generator would print the other.

A call the generator would print as something else (`date(a)` as `a::DATE`,
`array(a)` as `ARRAY[a]`) is read as a call by name, which prints as written.
A function written as a bare word (`current_user`), an alias written as a string
(`a AS 'x'`) and the words that add a column (`ADD`, `ADD COLUMN`) are stamped.

`$$` bodies are parsed statement by statement with the same parser, so a body
gets the same stamps.
"""
from __future__ import annotations

import contextvars
import functools
import itertools
import re
import sys
from typing import NamedTuple

import sqlglot
from sqlglot import exp
from sqlglot.tokens import TokenType

from sqlalign import dateparts, sqlcache
from sqlalign.spelling import LITERAL_TOKENS, respells_string

TYPED_LITERAL = "sqlalign_typed_literal"   # Cast: `DATE '...'`, not `CAST('...' AS DATE)`
CALL = "sqlalign_call"                     # a function: its name as written, upper case
LIKE_OPERATOR = "sqlalign_like_operator"   # Like, ILike: `~~`, `~~*`, `!~~`, `!~~*`
DISTINCT = "sqlalign_distinct"             # SetOperation: `UNION DISTINCT`
NULLS = "sqlalign_nulls"                   # Ordered: the `FIRST` or `LAST` after NULLS
KEYWORD = "sqlalign_keyword"               # a column constraint written as a bare keyword
NEQ = "sqlalign_neq"                       # a not-equal's right operand: `<>` or `!=`
BARE_ALIAS = "sqlalign_bare_alias"         # Alias: written without AS
EQ_ALIAS = "sqlalign_eq_alias"             # Alias: T-SQL `alias = expr`, not `expr AS alias`
PREFIX_NOT = "sqlalign_prefix_not"          # Not: `NOT x IS NULL`, not `x IS NOT NULL`
AS_TABLE_ALIAS = "sqlalign_as_table_alias"  # TableAlias: written with an `AS`
VARIANT_PATH = "sqlalign_variant_path"      # JSONExtract: Snowflake `:a.b[0]`, not GET_PATH(...)
CALL_FORM = "sqlalign_call_form"            # a `_WORDED` call: its `CallForm`
HINTS_BEFORE_ALIAS = "sqlalign_hints_before_alias"  # WithTableHint: written before the alias
BARE_WORD = "sqlalign_bare_word"           # a function without parentheses: (name, offset)
STRING_NAME = "sqlalign_string_name"       # Identifier: written as a string literal
ADD_WORDS = "sqlalign_add_words"           # ColumnDef of an ALTER: `ADD COLUMN`, `ADD` or ""
WRITTEN_STRING = "sqlalign_written_string"  # a literal node: (value, source text)

_BARE_CONSTRAINTS = frozenset({"IDENTITY", "AUTO_INCREMENT", "AUTOINCREMENT"})
_TRIMS = frozenset({"LTRIM", "RTRIM", "BTRIM"})
_NEQ_OPERATORS = frozenset({"<>", "!="})
_LIKE_OPERATORS = frozenset({"~~", "~~*"})
_CALL_NAME = re.compile(r"[A-Za-z_]\w*(?=\()")
# The calls SQL writes with words between the arguments, or with commas.
_WORDED = (exp.Extract, exp.Substring, exp.Trim, exp.StrPosition, exp.Overlay)
_SEPARATORS = frozenset({",", "FROM", "FOR", "IN", "PLACING"})
_TRIM_SIDES = frozenset({"LEADING", "TRAILING", "BOTH"})


class CallForm(NamedTuple):
    """The words of a call that are not its arguments, upper case but for the date
    part, which is as written."""

    side: str | None                # TRIM's `LEADING`, `TRAILING` or `BOTH`
    separators: tuple[str, ...]     # `,`, `FROM`, `FOR`, ... in the order written
    part: str | None                # EXTRACT's date part
    opens: bool                     # whether anything stands before the first separator

    def words(self) -> tuple:
        """The form with the date part in one case: what two spellings of a call differ by."""
        return self._replace(part=self.part and self.part.upper())


def call_form(sql: str, tokens, node: exp.Expr) -> CallForm:
    """The `CallForm` of the call `node` that `tokens` spell, name first, in `sql`."""
    separators: list[str] = []
    pieces: list[list] = [[]]
    depth = 0
    for token in tokens[1:]:
        kind = token.token_type
        if kind in (TokenType.R_PAREN, TokenType.R_BRACKET):
            depth -= 1
            if depth == 0:
                break
        word = token.text.upper()
        if depth == 1 and word in _SEPARATORS and kind not in (
                TokenType.STRING, TokenType.IDENTIFIER):
            separators.append(word)
            pieces.append([])
        elif depth:
            pieces[-1].append(token)
        if kind in (TokenType.L_PAREN, TokenType.L_BRACKET):
            depth += 1
    first = pieces[0]
    side = part = None
    if isinstance(node, exp.Trim) and first and first[0].text.upper() in _TRIM_SIDES:
        side, first = first[0].text.upper(), first[1:]
    if isinstance(node, exp.Extract) and len(first) == 1:
        part = sql[first[0].start:first[0].end + 1]
    return CallForm(side, tuple(separators), part, bool(first))


def _stamp_like(parse):
    """A RANGE_PARSERS entry for LIKE or ILIKE that records an operator spelled
    with symbols. The parser has just matched the operator, and a `!` before it
    was matched as the NOT of `NOT LIKE`."""
    def parse_like(self, this):
        operator = self._prev
        before = self._tokens[self._index - 2] if self._index >= 2 else None
        node = parse(self, this)
        text = operator.text
        if text in _LIKE_OPERATORS:
            if (before is not None and before.token_type is TokenType.NOT
                    and before.text == "!" and before.end + 1 == operator.start):
                text = "!" + text
            like = node.this if isinstance(node, exp.Escape) else node
            if isinstance(like, (exp.Like, exp.ILike)):
                like.meta[LIKE_OPERATOR] = text
        return node
    return parse_like


def _stamp_prefix_not(parse):
    """A UNARY_PARSERS entry for a NOT written in front of its operand. The
    infix `x NOT IN (...)` and `x IS NOT NULL` build the same `Not` in some
    dialects, so this is the only place the two can be told apart."""
    def parse_not(self):
        node = parse(self)
        if isinstance(node, exp.Not):
            node.meta[PREFIX_NOT] = True
        return node
    return parse_not


# The calls being tried as a call by name, and the one the parse is to read that way.
# The length of the call being tried (`_prints_only_by_name`), else no limit.
_TRYING: contextvars.ContextVar[int] = contextvars.ContextVar(
    "sqlalign_trying_call", default=sys.maxsize)
_BY_NAME: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "sqlalign_call_by_name", default=None)
_PROBE = "SELECT "         # what a call is read behind, on its own
_STRING_TOKENS = frozenset({TokenType.STRING, TokenType.NATIONAL_STRING})
# What stands at the top level of a call that is a plain list (`_is_plain_list`).
_PLAIN_TOKENS = frozenset({
    TokenType.VAR, TokenType.IDENTIFIER, TokenType.STRING, TokenType.NUMBER, TokenType.DOT,
    TokenType.COMMA, TokenType.L_PAREN, TokenType.R_PAREN})
_QUOTED_TOKENS = LITERAL_TOKENS | {TokenType.IDENTIFIER, TokenType.HEREDOC_STRING}
_STAMPED_TOKENS = LITERAL_TOKENS | {TokenType.HEREDOC_STRING}
_ACTIONS = "\x00actions"   # where an ALTER's columns go while the generator prints around them


def _cased(token, sql: str) -> str:
    """`token` as two calls are compared: in upper case with one space between its words
    (`ORDER  BY`), but for what is quoted or literal, which is as written."""
    text = sql[token.start:token.end + 1]
    return text if token.token_type in _QUOTED_TOKENS else " ".join(text.upper().split())


def _called_by_name(dialect: str, call: str) -> bool:
    """Whether `call`, a `_call_shape`, prints as written only when it is read as a call by
    name. While one call is tried, only shorter ones are (those it holds): itself and
    whatever longer its printed form holds are read as sqlglot reads them. Without that, a
    generator that writes a call inside itself (T-SQL's `ISNULL(JSON_QUERY(..), ..)`)
    would be tried without end."""
    return len(call) < _TRYING.get() and _prints_only_by_name(dialect, call)


# The answer depends on the call and the dialect alone, and is kept for exactly them.
@functools.lru_cache(maxsize=4096)
def _prints_only_by_name(dialect: str, call: str) -> bool:
    from sqlalign.casing import parse_dialect, reset_source, set_source

    text = _PROBE + call
    trying = _TRYING.set(len(call))
    source = set_source(text, dialect)
    try:
        read = parse_dialect(dialect)
        node = sqlcache.parse_one(text, read=read).selects[0]
        if isinstance(node, exp.Anonymous) or _prints_as(node, text, dialect):
            return False
        forced = _BY_NAME.set(text)
        try:
            named = sqlcache.parse_one(text, read=read).selects[0]
        finally:
            _BY_NAME.reset(forced)
        return _prints_as(named, text, dialect)
    except (sqlglot.errors.SqlglotError, *sqlcache.PARSE_FAILURES, AttributeError):
        return False                      # no reading of it on its own: left to sqlglot
    finally:
        reset_source(source)
        _TRYING.reset(trying)


def _prints_as(node: exp.Expr, text: str, dialect: str) -> bool:
    """Whether `node`, the one item of the select `text`, prints as the words written."""
    from sqlalign.casing import render_expr

    written = text[len(_PROBE):]
    try:
        out = render_expr(node, dialect)
        a, b = ([_cased(token, sql) for token in sqlcache.tokens(sql, dialect)]
                for sql in (out, written))
        return a == b
    except (sqlglot.errors.SqlglotError, *sqlcache.PARSE_FAILURES, AttributeError, KeyError):
        return False                      # the generator cannot print it at all


def _stamp_written_string(parse):
    """`parse` (a string literal's), stamping the node with its own source text where the
    generator would print it otherwise. A value one statement writes two ways (`"x"` and
    `'x'`) has no one spelling to look up, so each literal keeps its own."""
    def stamped(self, token):
        node = parse(self, token)
        raw = self.sql[token.start:token.end + 1]
        if isinstance(node, exp.Literal) and node.is_string and node.this == token.text:
            if respells_string(getattr(self, "DIALECT_NAME", ""), raw):
                node.meta[WRITTEN_STRING] = (node.this, raw)
        elif isinstance(node, exp.UnicodeString) or (
                isinstance(node, exp.ByteString) and raw[:2].lower() == "e'"):
            # Every `E'...'` and `U&'...'`: the generator can respell what is inside (`\'`
            # as `''`), and on sqlglot 30.14 drops a backslash or the double of a quote.
            node.meta[WRITTEN_STRING] = (node.this, raw)
        elif isinstance(node, exp.National):
            if respells_string(getattr(self, "DIALECT_NAME", ""), raw[1:]):
                node.meta[WRITTEN_STRING] = (node.this, raw)
        elif (isinstance(node, exp.RawString) and raw.startswith("$")
                and getattr(self, "DIALECT_NAME", "") in ("postgres", "redshift", "snowflake")):
            # Their generators print `$$ab$$` as `'ab'`, which reads back as another node.
            node.meta[WRITTEN_STRING] = (node.this, raw)
        return node
    return stamped


def _stamp_hex(parse):
    """`parse` (a hex literal's), stamping a node written `0x1F` with its source text: a
    generator prints it `X'1F'`, or with its own case of the prefix."""
    def stamped(self, token):
        node = parse(self, token)
        raw = self.sql[token.start:token.end + 1]
        if isinstance(node, exp.HexString) and raw[:2].lower() == "0x":
            node.meta[WRITTEN_STRING] = (node.this, raw)
        return node
    return stamped


def written_string(literal: exp.Expr) -> str | None:
    """The source text the parser stamped on `literal`, while it still holds that value."""
    value, raw = literal.meta.get(WRITTEN_STRING) or (None, None)
    return raw if value == literal.this else None


class WrittenParser:
    """Parser mixin: stamps what the tree would otherwise lose."""

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        for table in ("PRIMARY_PARSERS", "STRING_PARSERS"):
            parsers = getattr(cls, table, None)
            if parsers:
                setattr(cls, table, {
                    **parsers, **{kind: _stamp_written_string(parsers[kind])
                                  for kind in _STAMPED_TOKENS if kind in parsers}})
        for table in ("PRIMARY_PARSERS", "NUMERIC_PARSERS"):
            parsers = getattr(cls, table, None)
            if parsers and TokenType.HEX_STRING in parsers:
                setattr(cls, table, {**parsers, TokenType.HEX_STRING:
                                     _stamp_hex(parsers[TokenType.HEX_STRING])})
        unary = getattr(cls, "UNARY_PARSERS", None)
        if unary and TokenType.NOT in unary:
            cls.UNARY_PARSERS = {**unary, TokenType.NOT: _stamp_prefix_not(unary[TokenType.NOT])}
        ranges = getattr(cls, "RANGE_PARSERS", None)
        if ranges:
            cls.RANGE_PARSERS = {
                **ranges,
                **{kind: _stamp_like(ranges[kind])
                   for kind in (TokenType.LIKE, TokenType.ILIKE) if kind in ranges}}

    def _parse_type(self, *args, **kwargs):
        start = self._index
        node = super()._parse_type(*args, **kwargs)
        if (isinstance(node, exp.Cast) and isinstance(node.this, exp.Literal)
                and node.this.is_string and start < self._index
                and self._tokens[start].token_type in self.TYPE_TOKENS
                and self._tokens[self._index - 1].token_type is TokenType.STRING):
            node.meta[TYPED_LITERAL] = True
        return node

    def _parse_function_call(self, functions=None, anonymous=False, optional_parens=True,
                             any_token=False):
        start = self._index
        token = self._curr
        if (self._next is not None and self._next.token_type is TokenType.DOT
                and (token.token_type in self.NO_PAREN_FUNCTIONS
                     or token.text.upper() in self.NO_PAREN_FUNCTION_PARSERS)):
            return None                   # `current_user.a`: a table of that name
        if self._is_named_call():
            # Some calls are read by name ahead of `anonymous` (Hive's `TRANSFORM`), by a
            # table only `optional_parens` reaches.
            anonymous, optional_parens = True, False
        node = super()._parse_function_call(functions, anonymous, optional_parens, any_token)
        if (isinstance(node, exp.Func) and not isinstance(node, exp.Anonymous)
                and self._index == start + 1
                and token.token_type not in (TokenType.IDENTIFIER, TokenType.STRING)):
            node.meta[BARE_WORD] = (token.text.upper(), token.start)
        if (isinstance(node, exp.Func) and not isinstance(node, exp.Anonymous)
                and token is not None and start + 1 < len(self._tokens)
                and self._tokens[start + 1].token_type is TokenType.L_PAREN
                and token.token_type is not TokenType.IDENTIFIER):
            node.meta[CALL] = token.text.upper()
            if isinstance(node, _WORDED):
                node.meta[CALL_FORM] = call_form(self.sql, self._tokens[start:self._index], node)
        return node

    def _is_named_call(self) -> bool:
        """Whether a call starts here that only a call by name prints as written."""
        dialect = getattr(self, "DIALECT_NAME", "")
        token, after = self._curr, self._next
        if (not dialect or token is None or after is None
                or after.token_type is not TokenType.L_PAREN
                or token.token_type in (TokenType.IDENTIFIER, TokenType.STRING)):
            return False
        name = token.text.upper()
        # A call with a grammar of its own (`CAST(a AS t)`, `CONVERT(t, a)`) holds words
        # and types, which a call by name would take for names and never case: it is tried
        # only where it writes none. Any other name sqlglot does not know is read as a
        # call by name already.
        grammared = name in self.FUNCTION_PARSERS or name in self.NO_PAREN_FUNCTION_PARSERS
        if not (self._is_plain_list() if grammared else name in self.FUNCTIONS):
            return False
        if token.start == len(_PROBE) and self.sql == _BY_NAME.get():
            return True
        shape = self._call_shape()
        return shape is not None and _called_by_name(dialect, shape)

    def _is_plain_list(self) -> bool:
        """Whether the call starting here holds nothing but names, literals and calls
        between its commas, and no clause follows it. A name sqlglot reads with a grammar
        of its own is then an ordinary call: Databricks's `TRANSFORM(a, b, c)` is read as
        the function of an array and a lambda, which drops `c`, unless it is the query
        clause, `TRANSFORM(a) USING ...`."""
        tokens, depth = self._tokens, 0
        for at in range(self._index + 1, len(tokens)):
            kind = tokens[at].token_type
            if depth == 1 and kind not in _PLAIN_TOKENS:
                return False
            depth += (kind is TokenType.L_PAREN) - (kind is TokenType.R_PAREN)
            if depth == 0:
                after = tokens[at + 1].text.upper() if at + 1 < len(tokens) else ""
                return after not in ("USING", "ROW", "RECORDWRITER")
        return False

    def _call_shape(self) -> str | None:
        """The call starting here, `name(...)`, as it is tried: its tokens with one space
        between them, in upper case but for what is quoted, so both letter cases of a call
        and any spacing are answered alike (sqlglot spells the unit `Q` out and leaves
        `q`; its generator spaces a call its own way, and that reading is the same call),
        and with `c1`, `c2` and on for the arguments that are plain column names, so calls
        that differ only in those are tried once. A date or time function keeps its words: a
        unit reads like a name. None if it never closes, or an index follows: how `f(a)[1]`
        counts is for sqlglot's own node to say."""
        tokens, depth = self._tokens, 0
        out = []
        dated = any(part in self._curr.text.upper() for part in ("DATE", "TIME"))
        for at in range(self._index, len(tokens)):
            token = tokens[at]
            kind = token.token_type
            depth += (kind is TokenType.L_PAREN) - (kind is TokenType.R_PAREN)
            text = _cased(token, self.sql)
            if (not dated and kind is TokenType.VAR and depth and at + 1 < len(tokens)
                    and tokens[at - 1].token_type in (TokenType.L_PAREN, TokenType.COMMA)
                    and tokens[at + 1].token_type in (TokenType.COMMA, TokenType.R_PAREN)):
                text = f"c{at - self._index}"
            out.append(text)
            if depth == 0 and at > self._index:
                indexed = at + 1 < len(tokens) and tokens[at + 1].token_type is TokenType.L_BRACKET
                return None if indexed else " ".join(out)
        return None

    def _parse_id_var(self, *args, **kwargs):
        return self._stamp_string_name(super()._parse_id_var(*args, **kwargs))

    def _parse_string_as_identifier(self):
        return self._stamp_string_name(super()._parse_string_as_identifier())

    def _stamp_string_name(self, node):
        """A name written as a string (`a AS 'x'`, `N'x'`) is stamped with the literal:
        sqlglot keeps only its text, and prints it in the quotes of a name."""
        token = self._prev
        if (isinstance(node, exp.Identifier) and token is not None
                and token.token_type in _STRING_TOKENS
                and node.meta.get("start") == token.start):
            node.meta[STRING_NAME] = self.sql[token.start:token.end + 1]
        return node

    def _parse_bracket(self, this=None):
        """`array(a)::int[1]` is an index on a cast. sqlglot takes a cast's name to be that
        of what it holds, and then reads the brackets as the constructor `ARRAY[1]`."""
        if not isinstance(this, exp.Cast) or this.name.upper() not in self.ARRAY_CONSTRUCTORS:
            return super()._parse_bracket(this)
        held = this.this
        this.set("this", exp.Null())
        try:
            return super()._parse_bracket(this)
        finally:
            this.set("this", held)

    def _parse_join(self, *args, **kwargs):
        """A comma between tables is no `CROSS JOIN`. Databricks, where the two bind alike,
        marks it as one, and the generator then printed those words for the comma."""
        comma = self._curr is not None and self._curr.token_type is TokenType.COMMA
        node = super()._parse_join(*args, **kwargs)
        if comma and node is not None:
            node.set("kind", None)
        return node

    def _parse_column_def_with_exists(self):
        before = self._prev.text.upper() if self._prev else ""
        column = self._curr is not None and self._curr.token_type is TokenType.COLUMN
        if before == "COLUMNS":
            before = "ADD COLUMNS"
        node = super()._parse_column_def_with_exists()
        if isinstance(node, exp.ColumnDef) and before in ("ADD", "ADD COLUMNS", ","):
            node.meta[ADD_WORDS] = " ".join(filter(None, (
                "" if before == "," else before, "COLUMN" if column else "")))
        return node

    def parse_set_operation(self, this, *args, **kwargs):
        start = self._index
        node = super().parse_set_operation(this, *args, **kwargs)
        if isinstance(node, exp.SetOperation) and node is not this:
            at = start
            while at < self._index and self._tokens[at].token_type not in self.SET_OPERATIONS:
                at += 1
            if (at + 1 < len(self._tokens)
                    and self._tokens[at + 1].token_type is TokenType.DISTINCT):
                node.meta[DISTINCT] = True
        return node

    def _parse_ordered(self, *args, **kwargs):
        node = super()._parse_ordered(*args, **kwargs)
        if isinstance(node, exp.Ordered) and self._index >= 2:
            nulls, side = self._tokens[self._index - 2:self._index]
            if nulls.text.upper() == "NULLS" and side.text.upper() in ("FIRST", "LAST"):
                node.meta[NULLS] = side.text.upper()
        return node

    def _parse_column_constraint(self, *args, **kwargs):
        start = self._index
        node = super()._parse_column_constraint(*args, **kwargs)
        kind = node.args.get("kind") if isinstance(node, exp.ColumnConstraint) else node
        if (isinstance(kind, exp.AutoIncrementColumnConstraint)
                and self._tokens[start].text.upper() in _BARE_CONSTRAINTS
                and self._tokens[start + 1].token_type is not TokenType.L_PAREN):
            kind.meta[KEYWORD] = self._tokens[start].text.upper()
        return node

    def _stamped_operand(self, parse, *args, **kwargs):
        """The operand after `<>` or `!=` is stamped with that operator: the
        parser has just matched it, and no node records which was written."""
        operator = self._prev
        node = parse(*args, **kwargs)
        if (node is not None and operator is not None
                and operator.token_type is TokenType.NEQ and operator.text in _NEQ_OPERATORS):
            node.meta[NEQ] = operator.text
        return node

    def _parse_comparison(self, *args, **kwargs):
        return self._stamped_operand(super()._parse_comparison, *args, **kwargs)

    def _parse_bitwise(self, *args, **kwargs):
        # Spark's grammar reads the operand of a comparison here, not above.
        return self._stamped_operand(super()._parse_bitwise, *args, **kwargs)

    def _parse_table_alias(self, *args, **kwargs):
        written_as = self._curr is not None and self._curr.token_type is TokenType.ALIAS
        node = super()._parse_table_alias(*args, **kwargs)
        if written_as and isinstance(node, exp.TableAlias):
            node.meta[AS_TABLE_ALIAS] = True
        return node

    def _parse_alias(self, this, *args, **kwargs):
        start = self._index
        node = super()._parse_alias(this, *args, **kwargs)
        if (isinstance(node, exp.Alias) and node is not this and start < len(self._tokens)
                and self._tokens[start].token_type is not TokenType.ALIAS):
            node.meta[BARE_ALIAS] = True
        return node


def variant_path_segments(sql: str, tokens) -> list[str]:
    """The `:path` texts in `tokens`, one per variant extraction, in source order.

    A segment starts at a `:` outside brackets and parentheses and runs to the next
    `::` or the end (a second `:` in it, `v:a[1]:b`, continues the one path). A `::type`
    between two paths is a cast, not a path. A bracket that holds anything but one number,
    string or `*` (`v:a[i]`) is not part of a path: sqlglot builds it as a subscript of the
    path so far, so the segment ends before it, and a `.b` after it is a segment of its
    own. Each token is written back as the source spelt it, so `v : "Q" . b` reads `:"Q".b`
    and a path segment keeps its case."""
    tokens = list(tokens)
    segments: list[str] = []
    depth = 0
    path: list[str] | None = None
    subscripted = False             # the last thing read was a subscript the path stops at
    i = 0
    while i < len(tokens):
        token = tokens[i]
        kind = token.token_type
        text = sql[token.start:token.end + 1]
        if depth == 0 and path is not None and kind is TokenType.L_BRACKET:
            close = _closing(tokens, i)
            inner = tokens[i + 1:close]
            if close is None or not (
                    len(inner) == 1 and inner[0].token_type in _LITERAL_INDEX):
                path, subscripted = None, True
                i = len(tokens) if close is None else close + 1
                continue
        if kind in (TokenType.L_PAREN, TokenType.L_BRACKET):
            depth += 1
        elif kind in (TokenType.R_PAREN, TokenType.R_BRACKET):
            depth -= 1
        if depth == 0 and kind is TokenType.DCOLON:
            path, subscripted = None, False
        elif depth == 0 and path is None and (
                kind is TokenType.COLON or (subscripted and kind is TokenType.DOT)):
            path, subscripted = [text], False
            segments.append(text)
        elif path is not None:
            path.append(text)
            segments[-1] = "".join(path)
        i += 1
    return segments


_LITERAL_INDEX = (TokenType.NUMBER, TokenType.STRING, TokenType.STAR)


def _closing(tokens, at: int) -> int | None:
    """The index of the `]` that closes the `[` at `at`, or None."""
    depth = 0
    for i in range(at, len(tokens)):
        if tokens[i].token_type is TokenType.L_BRACKET:
            depth += 1
        elif tokens[i].token_type is TokenType.R_BRACKET:
            depth -= 1
            if depth == 0:
                return i
    return None


def variant_path(node: exp.Expr) -> str | None:
    """The `:path` a variant extraction was written with, or None."""
    return node.meta.get(VARIANT_PATH) if isinstance(node, exp.JSONExtract) else None


def typed_literal_sql(generator, expression: exp.Cast) -> str | None:
    """`DATE '2026-09-01'` for a cast written that way, else None."""
    if expression.meta.get(TYPED_LITERAL):
        return f"{generator.sql(expression, 'to')} {generator.sql(expression, 'this')}"
    return None


def like_operator(node: exp.Expr, default: str) -> str:
    """The operator `node` was written with, or `default`. A negated pattern is
    written as one operator (`!~~*`), so a stamp is used only when it agrees with
    the node's own negation: `b not ~~ 'x'` and `b ! ~~ 'x'` print as `NOT LIKE`
    (`default`) rather than lose the NOT."""
    written = node.meta.get(LIKE_OPERATOR)
    if written and bool(node.args.get("negate")) == written.startswith("!"):
        return written
    return default


def table_alias_with_as(node: exp.Expr) -> bool:
    """Whether the author wrote an `AS` before a table alias: the parser stamps it, and
    the alias is printed as written. `node` is the table or derived table that owns the
    alias."""
    alias = node.args.get("alias")
    return alias is not None and bool(alias.meta.get(AS_TABLE_ALIAS))


_NEGATABLE = (exp.Is, exp.In, exp.Between, exp.Like, exp.ILike, exp.SimilarTo)


def is_prefix_not(node: exp.Expr) -> bool:
    """Whether `node` is a `NOT <predicate>` the author wrote with the NOT in
    front (`NOT x IN (1)`), as opposed to `x NOT IN (1)`. Printed as written."""
    return (isinstance(node, exp.Not) and isinstance(node.this, _NEGATABLE)
            and bool(node.meta.get(PREFIX_NOT)))


def neq_operator(node: exp.Expr, default: str) -> str:
    """The operator a not-equal was written with, or `default`."""
    return node.expression.meta.get(NEQ, default) if node.expression is not None else default


class WrittenGenerator:
    """Generator mixin: prints what `WrittenParser` stamped."""

    def sql(self, expression, key=None, comment=True):
        if key is not None or not (
                isinstance(expression, exp.Expr) and expression.meta.get(CALL_FORM)):
            return self._sql_as_written(expression, key, comment)
        # A worded call is printed once for each generator, which lives for one render:
        # the generator's print of a call takes its arguments' text again (`LTRIM`, a
        # call no words fit), so nested calls would otherwise cost 2^depth. The entry
        # holds the node, so no other node can take its id.
        printed = self.__dict__.setdefault("_worded_texts", {})
        found = printed.get((id(expression), comment))
        if found is None:
            found = printed[id(expression), comment] = (
                expression, self._sql_as_written(expression, key, comment))
        return found[1]

    def hexstring_sql(self, expression, *args, **kwargs):
        return written_string(expression) or super().hexstring_sql(expression, *args, **kwargs)

    def bytestring_sql(self, expression):
        return written_string(expression) or super().bytestring_sql(expression)

    def unicodestring_sql(self, expression):
        raw = written_string(expression)
        if not raw:
            return super().unicodestring_sql(expression)
        escape = self.sql(expression, "escape")
        return f"{raw} UESCAPE {escape}" if escape else raw

    def national_sql(self, expression, *args, **kwargs):
        return written_string(expression) or super().national_sql(expression, *args, **kwargs)

    def rawstring_sql(self, expression):
        return written_string(expression) or super().rawstring_sql(expression)

    def _sql_as_written(self, expression, key, comment):
        if key is None and isinstance(expression, exp.Expr) and expression.meta.get(BARE_WORD):
            word, _ = expression.meta[BARE_WORD]
            return self.maybe_comment(word, expression) if comment else word
        written = None
        if key is None and isinstance(expression, exp.Expr):
            written = expression.meta.get(CALL)
        form = expression.meta.get(CALL_FORM) if written else None
        if form is not None and form.words() != self._generator_form(expression).words():
            # Asked before the call is printed: Postgres prints `CHARINDEX` with a start
            # as a `CASE` that repeats its arguments, 2^depth when nested.
            worded = self._worded_call(expression, written, form)
            if worded is not None:
                return worded
        out = super().sql(expression, key, comment)
        return self._written_call(expression, written, out) if written else out

    def _generator_form(self, node: exp.Expr) -> CallForm:
        """The `CallForm` the generator prints for `node`, read from a call with a short
        name in place of each argument (but EXTRACT's date part)."""
        extract = isinstance(node, exp.Extract)
        stand_in = type(node)(**{
            key: value if not isinstance(value, exp.Expr)
            else value.copy() if extract and key == "this" else exp.var(f"a_{key}")
            for key, value in node.args.items()})
        out = super().sql(stand_in)
        return call_form(out, sqlcache.tokens(out, self.DIALECT), node)

    def _written_call(self, node: exp.Expr, written: str, out: str) -> str:
        """`out` with the function named as the author wrote it, when that call
        reads back as this same node. A name the generator keeps is untouched,
        and so is any call whose arguments the swap would change."""
        printed = _CALL_NAME.match(out)
        if isinstance(node, exp.Trim) and written in _TRIMS:
            args = [self.sql(node, "this"), self.sql(node, "expression")]
            candidates = [f"{written}({', '.join(a for a in args if a)})"]
            if args[1]:
                candidates.append(f"{written}({args[1]}, {args[0]})")
        elif printed is not None and printed.group(0) != written:
            candidates = [written + out[printed.end():]]
        else:
            return out
        return self._reads_back(node, candidates, out)

    def _worded_call(self, node: exp.Expr, written: str, form: CallForm) -> str | None:
        """The call in the words or commas it was written with, or None when no such
        call reads back as this node: the generator prints `DATE_PART(YEAR, d)` for
        `EXTRACT(year FROM d)` and `SUBSTRING(a, 1, 2)` for `SUBSTRING(a FROM 1 FOR
        2)`. The date part is the author's word, upper-cased when it is a unit the
        keyword case sets (`dateparts.UNIT_WORDS`)."""
        extract = isinstance(node, exp.Extract)
        part = form.part
        if part is not None and part.upper() in dateparts.UNIT_WORDS \
                and dateparts.part_is_unit(node, str(self.DIALECT)):
            part = part.upper()
        values = [self.sql(node, key) for key, value in node.args.items()
                  if isinstance(value, exp.Expr) and not (extract and key == "this")]
        slots = len(form.separators) + form.opens - (part is not None)

        def spelt(arguments):
            left = iter(arguments)
            text = (part or next(left)) if form.opens else ""
            for separator in form.separators:
                gap = separator if separator == "," or not text else f" {separator}"
                text = f"{text}{gap} {next(left)}"
            return f"{written}({' '.join(filter(None, (form.side, text)))})"

        return self._reads_back(node, map(spelt, itertools.permutations(values, slots)), None,
                                in_order=True)

    def _reads_back(self, node: exp.Expr, candidates, out: str | None,
                    in_order=False) -> str | None:
        """The first of `candidates` that parses to `node`, else `out`. With `in_order`,
        each argument must also keep its names' letters: `==` ignores the case of a
        name, so `POSITION(F(x) IN f(x))` would pass for `POSITION(f(x) IN F(x))`."""
        from sqlalign.casing import parse_dialect

        for candidate in candidates:
            try:
                parsed = sqlcache.parse_one(candidate, read=parse_dialect(self.DIALECT))
            except sqlglot.errors.SqlglotError:
                continue
            if parsed == node and (not in_order or all(
                    self._names(value) == self._names(parsed.args.get(key))
                    for key, value in node.args.items() if isinstance(value, exp.Expr)
                    # A date part is never moved, and is upper-cased as a unit.
                    and not (isinstance(node, exp.Extract) and key == "this"))):
                return candidate
        return out

    def _names(self, node: exp.Expr | None) -> list[str]:
        """Every word `node` holds, as written; a built-in's name, which the generator
        may print in another case, casefolded."""
        from sqlalign.casing import is_builtin_function

        return [] if node is None else [
            child.this.casefold()
            if isinstance(child, exp.Anonymous) and is_builtin_function(child.this, self.DIALECT)
            else child.this
            for child in node.walk() if isinstance(child.args.get("this"), str)]

    def jsonextract_sql(self, expression):
        path = variant_path(expression)
        if path is not None:
            return f"{self.sql(expression, 'this')}{path}"
        return super().jsonextract_sql(expression)

    def identifier_sql(self, expression):
        return expression.meta.get(STRING_NAME) or super().identifier_sql(expression)

    def add_column_sql(self, expression):
        words = expression.meta.get(ADD_WORDS)
        if words is None:
            return super().add_column_sql(expression)
        return f"{words} {self.sql(expression)}".lstrip()

    def alter_sql(self, expression):
        """The columns an ALTER adds under the words written before each: the generator
        adds `COLUMN` in one dialect and drops it in another. It prints the statement
        around a stand-in, and the columns take its place."""
        actions = expression.args.get("actions") or []
        if not (actions and isinstance(actions[0], exp.ColumnDef) and ADD_WORDS in actions[0].meta
                and not self.dialect.ALTER_TABLE_ADD_REQUIRED_FOR_EACH_COLUMN):
            return super().alter_sql(expression)
        around = expression.copy()
        around.set("actions", [exp.Var(this=_ACTIONS)])
        added = ", ".join(map(self.add_column_sql, actions))
        return super().alter_sql(around).replace(_ACTIONS, added)

    def cast_sql(self, expression, safe_prefix=None):
        return (typed_literal_sql(self, expression)
                or super().cast_sql(expression, safe_prefix=safe_prefix))

    def like_sql(self, expression):
        return self._written_like(expression, super().like_sql(expression))

    def ilike_sql(self, expression):
        return self._written_like(expression, super().ilike_sql(expression))

    def _written_like(self, expression, out: str) -> str:
        written = like_operator(expression, "")
        if not written:
            return out
        return f"{self.sql(expression, 'this')} {written} {self.sql(expression, 'expression')}"

    def set_operation(self, expression):
        out = super().set_operation(expression)
        if (expression.meta.get(DISTINCT) and expression.args.get("distinct")
                and "DISTINCT" not in out):
            return re.sub(r"\b(UNION|INTERSECT|EXCEPT)\b", r"\1 DISTINCT", out, count=1)
        return out

    def ordered_sql(self, expression):
        out = super().ordered_sql(expression)
        written = expression.meta.get(NULLS)
        if written and self.NULL_ORDERING_SUPPORTED is not False and "NULLS" not in out:
            return f"{out} NULLS {written}"
        return out

    def autoincrementcolumnconstraint_sql(self, expression):
        return expression.meta.get(KEYWORD) or super().autoincrementcolumnconstraint_sql(
            expression)

    def alias_sql(self, expression):
        if expression.meta.get(EQ_ALIAS):
            return f"{self.sql(expression, 'alias')} = {self.sql(expression, 'this')}"
        alias = self.sql(expression, "alias") if expression.meta.get(BARE_ALIAS) else ""
        if alias:
            return f"{self.sql(expression, 'this')} {alias}"
        return super().alias_sql(expression)

    def pivot_sql(self, expression):
        """A PIVOT or UNPIVOT alias is a table alias: it takes an AS if it was written
        with one."""
        out = super().pivot_sql(expression)
        alias = self.sql(expression, "alias")
        suffix = f" AS {alias}"
        if (alias and not table_alias_with_as(expression)
                and out.endswith(suffix)):
            return f"{out[:-len(suffix)]} {alias}"
        return out
