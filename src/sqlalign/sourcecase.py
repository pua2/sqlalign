"""Case a statement's keywords without rebuilding it from its syntax tree.

The layout engine renders by handing nodes to sqlglot's generator. For most
statements that is right and it is what makes the columnar style possible. For a
handful it is lossy: two spellings collapse to one node, so the generator prints
whichever it prefers and the author's is gone. `ALTER COLUMN x TYPE text` comes
back as `SET DATA TYPE`, `ADD COLUMN c integer array` loses the `ARRAY`, and
`SET search_path TO public` has its `TO` respelt as `=`.

Since 1.2 those are caught and passed through rather than shipped changed, which
is honest but means they do not format at all. This module formats them the only
way that cannot lose a spelling: by starting from the source text and changing
nothing but the case of its keywords.

**Telling a keyword from an identifier is the whole problem.** The tokenizer
alone cannot: it types `add`, `to` and `local` as `VAR` in the statements above,
and a column genuinely named `year` the same way. Uppercasing every word that
appears in the keyword table turns `ADD COLUMN year INT` into `ADD COLUMN YEAR
INT`.

The parse tree answers it. Every identifier, literal and bare `Var` the author
wrote is a node in the tree; the grammar words around them -- `ADD`, `COLUMN`,
`TO`, `SET DATA TYPE` -- are not, because they live in sqlglot's generator
rather than on any node. So a source word absent from the tree's content is
grammar, and a word present in it is the author's and is left alone. A statement
that uses one word both ways keeps both as written, which is the safe direction.

This needs a parse. `exp.Command` -- sqlglot's fallback for syntax it cannot
model -- carries raw text and no content nodes, so every word in it would read
as grammar and a role name would be uppercased. Those still pass through.
"""
from __future__ import annotations

import re
from contextvars import ContextVar
from functools import cached_property

import sqlglot
from sqlglot import exp
from sqlglot.tokens import TokenType

from sqlalign import dateparts, keywordvalues, sqlcache

# Tokens that are content by their type alone, whatever the tree says. A quoted
# identifier is the point: `"Order"` is a name the engine stores case-sensitively
# and casing it changes which column is meant.
_CONTENT_TOKENS = frozenset({
    TokenType.STRING, TokenType.IDENTIFIER, TokenType.NUMBER,
    TokenType.HEREDOC_STRING, TokenType.RAW_STRING, TokenType.NATIONAL_STRING,
    TokenType.BYTE_STRING, TokenType.HEX_STRING, TokenType.UNICODE_STRING,
    TokenType.PARAMETER, TokenType.SESSION_PARAMETER,
})


def renders_from_source(node: exp.Expression) -> bool:
    """Whether `node` can be cased this way at all.

    A `Command` is raw text with no content nodes to protect, so every word in
    it would be taken for grammar.
    """
    return not isinstance(node, exp.Command) and node.find(exp.Command) is None




_NAMES = (exp.Identifier, exp.Var, exp.Literal, exp.JSONPathKey)


def content_words(node: exp.Expression, dialect: str) -> set[str]:
    """Casefolded words the author wrote as names or values, not as grammar.

    A listed name (`casing.LISTED_NAME`) is left out: it can be spelled like any keyword,
    and `listed_name_spans` shields it where it stands."""
    from sqlalign.casing import LISTED_NAME

    words = set()
    for child in node.walk():
        if LISTED_NAME in child.meta:
            continue
        if dialect.lower() in dateparts.BARE_UNIT_DIALECTS and dateparts.is_unit(child, dialect):
            continue            # elsewhere `date_part(Month, d)` has a column, which the tree
            #                     cannot tell from `EXTRACT(Month FROM d)`: both are kept
        if isinstance(child, _NAMES) and isinstance(child.this, str):
            if ((isinstance(child, exp.Var) and child.find_ancestor(exp.ForClause) is not None)
                    or keywordvalues.is_value(child, dialect.lower())):
                continue            # `FOR XML raw(...)`, `OUTPUT inserted`: keywords
            words.add(child.this.casefold())
    return words | {name.casefold() for name in misparsed_table_names(node)
                    if not _shielded_by_place(name, dialect)}


def misparsed_table_names(node: exp.Expression, dialect: str | None = None) -> set[str]:
    """Table names sqlglot parsed as a call: `ANALYZE t (a, b)` reads `t (a, b)`
    as a function `t` with arguments, and the name is a bare string rather than
    an Identifier, so nothing else knows it is the author's.

    With `dialect`, a call in a FROM or JOIN that names one of its built-ins
    (`string_split(...)`, `openquery(...)`) is a function and is left out: the
    layout cases it like any built-in call, and so must the guards."""
    from sqlalign.casing import is_builtin_in_from

    return {table.this.this for table in node.find_all(exp.Table)
            if isinstance(table.this, exp.Anonymous) and isinstance(table.this.this, str)
            and not (dialect and _shielded_by_place(table.this.this, dialect))
            and not (dialect and isinstance(table.parent, (exp.From, exp.Join))
                     and is_builtin_in_from(table.this.this, dialect))}


def _shielded_by_place(name: str, dialect: str) -> bool:
    """Whether `name` is kept by where it stands alone (`_is_table_name`), not by its
    spelling: a T-SQL built-in's name, which the statement may also call (`SELECT Log(x)
    FROM Log (NOLOCK)`), and shielding every `Log` would decline that call's case."""
    from sqlalign.casing import is_builtin_function

    return dialect.lower() == "tsql" and is_builtin_function(name, "tsql")


_WORD = re.compile(r"[^\W\d]\w*")


def _alter_drop(command: exp.Command) -> bool:
    """Whether `command` is the `DROP` action of an `ALTER TABLE` (`alter table t drop a`)."""
    return isinstance(command.this, str) and command.this.casefold() == "drop"


def raw_names(node: exp.Expression, dialect: str) -> set[str]:
    """The words of `node` that the parse cannot tell from names, so none may change case:
    every word of a raw command inside the statement (the `DROP session` action of an
    `ALTER TABLE`, which sqlglot hands back as text), the bare word a `SET` gives a
    setting or a variable (`SET @a = Session`), which the layout never cases, and the column
    of `date_part(Month, d)` where the dialect takes one there (Postgres). A raw
    command that IS the statement is read by its shape (`sqlalign.verbatimcase`)."""
    words: set[str] = set()
    for command in node.find_all(exp.Command):
        if command is not node:
            # The `DROP` that opens an `ALTER TABLE` action is the grammar's word.
            verb = "" if _alter_drop(command) else f"{command.this} "
            words.update(_WORD.findall(f"{verb}{command.text('expression')}"))
    for item in node.find_all(exp.SetItem):
        value = item.this.args.get("expression") if isinstance(item.this, exp.EQ) else None
        if (isinstance(value, exp.Var) and isinstance(value.this, str)
                and value.this.casefold() not in ("on", "off")):      # `SET NOCOUNT ON`
            words.add(value.this)
    for call in node.find_all(exp.Extract):
        if isinstance(call.this, exp.Var) and not dateparts.part_is_unit(call, dialect):
            words.add(call.name)
    return words


def user_call_names(node: exp.Expression, dialect: str) -> tuple[set[str], set[str]]:
    """Spellings of the calls in `node` the author owns, as (unqualified,
    qualified): a schema-qualified call is always the author's, an unqualified
    one only when it is not a built-in of `dialect`.

    Such a name is a node's bare string rather than an Identifier, so nothing
    else marks it as the author's.
    """
    unqualified: set[str] = set()
    qualified: set[str] = set()
    for call in _own_calls(node, dialect):
        if _is_qualified(call):
            qualified.add(call.this)
        else:
            unqualified.add(call.this)
    return unqualified, qualified


def user_call_spans(sql: str, dialect: str) -> set[tuple[int, int]]:
    """Where in `sql` each of the author's own calls writes its name, as
    (start, end) offsets. Position, not spelling, is what protects a name: a
    call to `dbo.Left(a)` must not shield a `LEFT JOIN`, nor `KEY(1)` a
    `primary key`."""
    from sqlalign.casing import parse_dialect

    try:
        trees = sqlcache.parse(sql, read=parse_dialect(dialect))
    except sqlcache.PARSE_FAILURES:
        return set()
    return {call.meta["sqlalign_name_span"]
            for tree in trees if tree is not None
            for call in _own_calls(tree, dialect) if "sqlalign_name_span" in call.meta}


def listed_name_spans(sql: str, dialect: str) -> set[tuple[int, int]]:
    """Where `sql` writes each of its listed names (`casing.LISTED_NAME`), as (start, end)
    offsets."""
    from sqlalign.casing import LISTED_NAME, parse_dialect

    try:
        trees = sqlcache.parse(sql, read=parse_dialect(dialect))
    except sqlcache.PARSE_FAILURES:
        return set()
    return {(name.meta["start"], name.meta["end"] + 1)
            for tree in trees if tree is not None
            for name in tree.find_all(exp.Identifier) if LISTED_NAME in name.meta}


def is_merge_values(call) -> bool:
    """Whether `call` is the `VALUES` of a Redshift MERGE branch's `INSERT VALUES (a)`.
    With no column list the parse reads it as a column list holding a call named
    `values`, so the case the word was written in is in the tree."""
    column_list = call.parent
    insert = column_list.parent if column_list is not None else None
    return (isinstance(call, exp.Anonymous) and isinstance(call.this, str)
            and call.this.casefold() == "values"
            and isinstance(column_list, exp.Tuple) and len(column_list.expressions) == 1
            and isinstance(insert, exp.Insert) and insert.this is column_list
            and isinstance(insert.parent, exp.When) and not insert.expression)


def _own_calls(node: exp.Expression, dialect: str):
    from sqlalign.casing import is_builtin_function, is_partition_method

    for call in node.find_all(exp.Anonymous):
        if isinstance(call.this, str) and not is_partition_method(call) and (
                not is_merge_values(call)) and (
                _is_qualified(call) or not is_builtin_function(call.this, dialect)
                or _is_table_name(call)):
            yield call


def _is_table_name(call: exp.Anonymous) -> bool:
    """Whether `call` is a built-in's name where a table stands (`FROM a, Log (NOLOCK)`,
    which the parse reads as a call): no scalar function returns rows, so it is a table's
    name, the author's whatever it is spelled like."""
    from sqlalign.casing import TABLE_NAME

    return bool(call.meta.get(TABLE_NAME))


def _is_qualified(call: exp.Anonymous) -> bool:
    parent = call.parent
    return isinstance(parent, exp.Dot) and call is parent.expression


def _merge_delete_spans(node: exp.Expression, tokens) -> set[tuple[int, int]]:
    """Where in `sql` each MERGE branch writes its `THEN DELETE`: `DELETE` there is a grammar
    word, though sqlglot keeps it as a `Var` carrying the case it was written in, which reads
    as a name. Position decides it: the `DELETE` right after a `THEN` that stands outside
    every `CASE` (a MERGE branch's own, since nothing else outside a `CASE` has a `THEN`), so
    a `CASE WHEN ... THEN delete END` in a branch's condition or values, or a column called
    `delete`, is not taken. The tree and the tokens must agree on how many there are, or none
    is taken."""
    wanted = sum(1 for var in node.find_all(exp.Var)
                 if isinstance(var.parent, exp.When)
                 and isinstance(var.this, str) and var.this.casefold() == "delete")
    if not wanted:
        return set()
    spans = set()
    cases = 0
    for k, token in enumerate(tokens[:-1]):
        if token.token_type is TokenType.CASE:
            cases += 1
        elif token.token_type is TokenType.END:
            cases -= 1
        elif (token.token_type is TokenType.THEN and cases == 0
              and tokens[k + 1].token_type is TokenType.DELETE):
            spans.add((tokens[k + 1].start, tokens[k + 1].end + 1))
    return spans if len(spans) == wanted else set()


class Source:
    """The text of a statement that is being laid out, with its keywords cased. A row with a
    comment inside it is printed as written, and takes its words from here: cased once, and
    each word judged by where it stands in the statement, which its row alone does not say."""

    def __init__(self, node: exp.Expression, dialect: str):
        self.node, self.dialect = node, dialect
        self._cased: dict[tuple[str, str], str] = {}

    @cached_property
    def renders_from_source(self) -> bool:
        return renders_from_source(self.node)

    def cased(self, text: str, keyword_case: str) -> str:
        if (text, keyword_case) not in self._cased:
            self._cased[text, keyword_case] = recase(text, self.node, self.dialect, keyword_case)
        return self._cased[text, keyword_case]


_SHARED: ContextVar[Source | None] = ContextVar("sqlalign_source", default=None)


def shared_source(node: exp.Expression, dialect: str) -> Source:
    """The `Source` of the statement `node` that is being laid out, kept until another
    statement is asked for. Laying out renames nothing, so it stays true of the tree."""
    source = _SHARED.get()
    if source is None or source.node is not node or source.dialect != dialect:
        source = Source(node, dialect)
        _SHARED.set(source)
    return source


def recase(sql: str, node: exp.Expression, dialect: str, keyword_case: str) -> str:
    """`sql` with its grammar words cased, byte-identical everywhere else.

    Whitespace, comments and every content token come through from the source
    untouched -- only the spans the tokenizer reported for grammar words are
    rewritten, and only in case. That is what makes this safe to reach for when
    the generator would have respelt something: there is nothing here that can
    change a statement's meaning, only its capitalisation.
    """
    from sqlalign.grammarwords import INTERVAL_FIELDS
    from sqlalign.tokenguard import grammar_words

    fold = str.upper if keyword_case == "upper" else str.lower
    words = content_words(node, dialect)
    by_place = user_call_spans(sql, dialect) | listed_name_spans(sql, dialect)
    tokens = sqlcache.class_tokens(sql, sqlglot.Dialect.get_or_raise(dialect).tokenizer_class)
    out: list[str] = []
    cursor = 0
    texts = [sql[t.start:t.end + 1] for t in tokens]
    units = dateparts.unit_flags(texts, dialect)
    merge_deletes = _merge_delete_spans(node, tokens)
    # `NULLS LAST` beside a name `LAST`, and the `DAY` of `INTERVAL '1' DAY`, which `words` has.
    proven = grammar_words(sql, [node], dialect, INTERVAL_FIELDS)
    for k, token in enumerate(tokens):
        out.append(sql[cursor:token.start])
        span = texts[k]
        placed = (token.start, token.end + 1) in by_place
        unit = units[k]
        grammar = unit or token.start in proven or (
            token.start, token.end + 1) in merge_deletes or (
            token.token_type not in _CONTENT_TOKENS
            and span.casefold() not in words and not placed)
        out.append(fold(span) if grammar else span)
        cursor = token.end + 1
    out.append(sql[cursor:])
    return "".join(out)
