"""Identifier case (`Style.identifier_case`): fold the names a dialect folds.

An unquoted name is folded by the database, so writing it in the folded case says what the
database will read and nothing else:

* Postgres and Redshift fold an unquoted name to lower case: `Orders`, `ORDERS` and `orders`
  are one table.
* Snowflake folds it to upper case.
* T-SQL and Databricks do not fold: whether `Orders` and `orders` are one name depends on a
  collation (T-SQL) or a session setting and the catalog (Databricks), which a formatter
  cannot see. `identifier_case` is refused there rather than guessed at.

The setting must name the dialect's own fold (`lower` for Postgres and Redshift, `upper` for
Snowflake). The other direction does not change what the database reads either, but it writes
every name in the one case the database does not keep, and a name written `ORDERS` in
Postgres reads as a different table to the person who adds the quotes next week. A
formatter that changes case should leave the text agreeing with the catalog.

What changes is exactly the set of unquoted `Identifier` nodes the parse places by offset: a
column, a table, a schema, an alias, a CTE or a constraint name. Never:

* a quoted name (`"Order Id"`), a string, a comment, or a `$$` body that is not laid out (a
  Snowflake `$$` may be JavaScript, where case matters);
* a word that is not an `Identifier` of the parse: a keyword, a function's or a type's name
  (`function_case` and `type_case` own those), a JSON path key (`v:Name`), a stage path;
* a name after `@`, `:` or `::` (a variable, a bind parameter, a cast type);
* the unit of a date function (`EXTRACT(Year FROM d)`), which is a keyword;
* a name with a letter outside ASCII, which Postgres folds by the database's locale and
  Snowflake does not allow unquoted;
* a name that holds a template placeholder (`{{ prefix }}Orders`): what it is when the
  template renders is not known here.

A `$$` body that is laid out is one string to this parse, so its names are read by
`tokenguard.body_names`, which also covers the clauses no parse reads (a declaration, an
assignment, an `INTO` target).

Casing never changes a name's width, so no alignment column moves.

The token guard allows the same change and no other (`tokenguard._identifier_case`): a
word of the input the parse places as an unquoted identifier may come back in the dialect's
fold, and nothing else may change case under this setting.
"""
from __future__ import annotations

import re

import sqlglot
from sqlglot import exp
from sqlglot.tokens import TokenType

from sqlalign import dateparts, sqlcache, templating
from sqlalign.casing import parse_dialect
from sqlalign.keywords import KEYWORDS

# The case each dialect that folds unquoted names folds them to.
FOLDS: dict[str, str] = {"postgres": "lower", "redshift": "lower", "snowflake": "upper"}

# What stands right before a word that is a variable, a bind parameter or a cast's type.
_NOT_A_NAME_AFTER = frozenset("@:$#")


def refusal(case: str, dialect: str) -> str | None:
    """Why `identifier_case = case` cannot be used with `dialect`, or None."""
    if case == "preserve":
        return None
    fold = FOLDS.get(dialect)
    if fold is None:
        return (f"identifier_case = {case!r} cannot be used with the {dialect} dialect: "
                f"{_WHY[dialect]} Leave it at 'preserve'.")
    if case != fold:
        return (f"identifier_case = {case!r} cannot be used with the {dialect} dialect: it "
                f"folds an unquoted name to {fold} case, so the setting is 'preserve' or "
                f"{fold!r}.")
    return None


_WHY = {
    "tsql": ("whether two spellings of an unquoted name are one name depends on the "
             "database's collation, which a formatter cannot see."),
    "databricks": ("whether two spellings of a name are one name depends on the session's "
                   "case-sensitivity setting and on the catalog, which a formatter cannot see."),
}


_WORD = re.compile(r"[^\W\d][\w$]*")


def is_word(text: str) -> bool:
    """Whether `text` is one unquoted word: a letter or `_`, then letters, digits, `_` and
    `$` (`V$Count`)."""
    return _WORD.fullmatch(text) is not None


def foldable(word: str) -> bool:
    """Whether `word` may be folded: ASCII, and no template placeholder in it."""
    return word.isascii() and not any(mask in word for mask in templating.active_masks())


def fold(word: str, case: str) -> str:
    return word.upper() if case == "upper" else word.lower()


def in_type(ident: exp.Identifier) -> bool:
    """Whether `ident` is part of a type (`cast(b as MyType)`, a column's `MyType[]`,
    `My_Schema.MyType`): a user type is the author's name, as in `a::MyType`, which the
    word before it already protects."""
    return ident.find_ancestor(exp.DataType) is not None


# What a `:` before a variable stands after (`= :x`, `into :x`); right after a value or a
# name it opens a path into it (`v:Name`, `f(x):a`, `value:code`).
_BEFORE_A_VARIABLE = frozenset(" \t\r\n(,=+-*/<>|")
_ENDS_A_VALUE = frozenset({TokenType.R_PAREN, TokenType.R_BRACKET, TokenType.STRING,
                           TokenType.IDENTIFIER})


def path_keys(text: str, dialect: str) -> frozenset[int]:
    """The offsets of the keys of every Snowflake path into a semi-structured value
    (`v:a.b[0].c`, `v['a'].b`). A key's case is part of what it names, so none is folded.
    No other folding dialect reads a path this way."""
    if dialect != "snowflake":
        return frozenset()
    try:
        tokens = sqlglot.tokenize(text, read=dialect)
    except sqlglot.errors.TokenError:
        return frozenset()
    found: set[int] = set()

    def word(i: int) -> bool:
        return i < len(tokens) and is_word(tokens[i].text)

    def follow(i: int) -> None:
        """The keys after the step that ends before token `i`: `.key` and `[...]`."""
        while i < len(tokens):
            if tokens[i].token_type is TokenType.DOT and word(i + 1):
                found.add(tokens[i + 1].start)
                i += 2
            elif tokens[i].token_type is TokenType.L_BRACKET:
                depth = 0
                while i < len(tokens):
                    depth += (tokens[i].token_type is TokenType.L_BRACKET) - (
                        tokens[i].token_type is TokenType.R_BRACKET)
                    i += 1
                    if not depth:
                        break
            else:
                return

    for i, token in enumerate(tokens):
        if token.token_type is TokenType.R_BRACKET:
            follow(i + 1)
        elif token.token_type is TokenType.COLON and i and word(i + 1):
            before = tokens[i - 1]
            variable = (text[token.start - 1] in _BEFORE_A_VARIABLE
                        and before.token_type not in _ENDS_A_VALUE
                        and not (is_word(before.text)
                                 and before.text.upper() not in KEYWORDS[dialect]))
            if not variable:
                found.add(tokens[i + 1].start)
                follow(i + 2)
    return frozenset(found)


def spans(text: str, dialect: str) -> list[tuple[int, int]]:
    """`(start, end)` of every unquoted identifier of `text` that `identifier_case` may
    fold, in the text, ends exclusive."""
    try:
        trees = [t for t in sqlcache.parse(text, read=parse_dialect(dialect)) if t is not None]
    except sqlcache.PARSE_FAILURES:
        return []
    from sqlalign import tokenguard  # lazy: breaks import cycle

    found = set(tokenguard.name_pair_spans(text, dialect))
    keys = path_keys(text, dialect)
    for tree in trees:
        for ident in tree.find_all(exp.Identifier):
            start, end = ident.meta.get("start"), ident.meta.get("end")
            name = ident.this
            if (start is None or end is None or start in keys or ident.args.get("quoted")
                    or not isinstance(name, str) or not foldable(name)
                    or text[start:end + 1] != name
                    or (start and text[start - 1] in _NOT_A_NAME_AFTER)
                    or in_type(ident) or dateparts.is_unit(ident, dialect)):
                continue
            found.add((start, end + 1))
    return sorted(found)


def apply(text: str, dialect: str, case: str) -> str:
    """`text` with each unquoted identifier folded to `case`; `text` itself under
    `preserve`."""
    if case == "preserve":
        return text
    out: list[str] = []
    at = 0
    for start, end in spans(text, dialect):
        out.append(text[at:start])
        out.append(fold(text[start:end], case))
        at = end
    out.append(text[at:])
    return "".join(out)
