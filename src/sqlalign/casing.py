"""Rendering an expression as the author wrote it: the dialects' parsers and generators,
and the render style in force."""

import contextvars
import itertools
import re
from contextlib import contextmanager
from functools import cache, lru_cache
from typing import ClassVar, NamedTuple

import sqlglot
from sqlglot import exp
from sqlglot.dialects.databricks import Databricks
from sqlglot.dialects.postgres import Postgres
from sqlglot.dialects.redshift import Redshift
from sqlglot.dialects.snowflake import Snowflake
from sqlglot.dialects.tsql import TSQL
from sqlglot.generator import Generator
from sqlglot.parser import Parser
from sqlglot.tokens import TokenType

from sqlalign import builtins, dateparts, keywordvalues, sqlcache
from sqlalign.quotedtypes import QuotedTypesMixin
from sqlalign.scan import split_prefix
from sqlalign.style import HOUSE, Style
from sqlalign.tsqlcalls import (
    WRITTEN_DATE_CALLS,
    OwnCallsMixin,
    ReturnsTypeMixin,
    written_call,
)
from sqlalign.written import (
    CALL,
    EQ_ALIAS,
    HINTS_BEFORE_ALIAS,
    VARIANT_PATH,
    WrittenGenerator,
    WrittenParser,
    is_prefix_not,
    table_alias_with_as,
    typed_literal_sql,
    variant_path,
    variant_path_segments,
    written_string,
)
from sqlalign.written import neq_operator as neq_stamp

# The ambient render style. `render_expr` is called from ~57 sites across every
# layout handler, which care only about LAYOUT knobs (width), so the style is read from
# here rather than threaded through every handler signature. `format_sql` sets it once
# per call; nesting and recursion are safe because the token is reset on exit.
_RENDER_STYLE: contextvars.ContextVar[Style] = contextvars.ContextVar("sqlalign_render_style")


def active_style() -> Style:
    """The style in effect for rendering; HOUSE when nothing set it."""
    return _RENDER_STYLE.get(HOUSE)


@contextmanager
def render_style(style: Style):
    token = _RENDER_STYLE.set(style)
    try:
        yield
    finally:
        _RENDER_STYLE.reset(token)


class Source(NamedTuple):
    """The statement being rendered, as the author wrote it."""

    sql: str
    dialect: str
    literals: dict[str, str]        # uppercase form -> spelling, see `as_written`
    types: dict                     # DataType.Type -> spelling, see `written_type`
    quoted: dict[str, str]          # value -> source text, see `written_quoted`


# What sqlglot normalised away is still in the source, and this is how the
# renderer reaches it. `INTERVAL '14 days'` parses to `Var(this=DAYS)`, so the
# author's spelling is gone by the time the generator runs; `SET x TO y` has no
# node recording that `TO` was written rather than `=`.
#
# Ambient for the same reason the style is: the generator is reached through
# ~57 `render_expr` sites, none of which have the source to pass down.
_SOURCE: contextvars.ContextVar[Source | None] = contextvars.ContextVar(
    "sqlalign_source", default=None)


def set_source(sql: str, dialect: str):
    """Make `sql` the statement `as_written` and `source_sql` answer for.

    A set/reset pair rather than a context manager: the caller is the
    per-statement loop in `_format_all`, which already has the `finally` that
    advances its position, and threading a `with` through that block would
    reindent it without making anything clearer.
    """
    from sqlalign.spelling import literal_spellings, quoted_spellings, type_spellings
    return _SOURCE.set(Source(sql, dialect, literal_spellings(sql, dialect),
                              type_spellings(sql, dialect), quoted_spellings(sql, dialect)))


def reset_source(token) -> None:
    _SOURCE.reset(token)


def source_sql() -> str | None:
    """The source of the statement being rendered, when one is set."""
    source = _SOURCE.get()
    return source.sql if source is not None else None


def written_quoted(value: str) -> str | None:
    """The source text of the string literal `value`, when the statement writes
    it in a quote other than `'` and writes it one way."""
    source = _SOURCE.get()
    return None if source is None else source.quoted.get(value)


def written_type(kind: exp.DataType.Type) -> str | None:
    """How the statement being rendered spells the type `kind`, if it says."""
    source = _SOURCE.get()
    return None if source is None else source.types.get(kind)


@cache
def _written_neq(sql: str, dialect: str) -> str | None:
    """The one spelling `sql` writes for not-equal (`<>` or `!=`), or None when
    it writes none or both."""
    spellings = {t.text for t in sqlcache.tokens(sql, dialect)
                 if t.token_type is TokenType.NEQ}
    return spellings.pop() if len(spellings) == 1 else None


def neq_operator(node: exp.NEQ) -> str:
    """How `node` spells not-equal: the operator the parser stamped on it. A node without
    a stamp (a comparison the parser wrapped) takes the statement's one spelling, else
    `!=`, and the token guard falls a statement that guessed wrong back to cased."""
    source = _SOURCE.get()
    return neq_stamp(node, (source and _written_neq(source.sql, source.dialect)) or "!=")


def as_written(literal: str) -> str:
    """`literal` respelt as the source spelt it, when the source spelt it.

    Case only: the lookup is by uppercase form, so a literal the source does not
    contain comes back unchanged and a substitution can never introduce content
    that was not written. A statement writing one literal two ways offers
    neither spelling, so this returns such a literal unchanged.
    """
    source = _SOURCE.get()
    return literal if source is None else source.literals.get(literal.upper(), literal)


# Cast-form discriminator (v30.14, version-pinned; revisit on sqlglot upgrade):
# `::` sources parse to a Cast node carrying only {'this', 'to'}. CAST()/
# TRY_CAST() sources always carry these four CAST-specific keys too, even
# when their values are None. Key PRESENCE: not len(node.args) and not
# truthiness is the reliable discriminator. Under the redshift dialect
# every Cast node (including `::`-form ones) additionally carries an
# incidental 'join_mark' key, which breaks a raw `len(args) <= 2` check.
_CAST_FORM_KEYS = ("format", "safe", "action", "default")


@cache
def _registry_names(dialect: str) -> frozenset[str]:
    """Lower-case names sqlglot's parser recognises for `dialect`: its function
    registry plus its special-form parsers (`CAST`, `TRIM`, ...), which include
    the house `DATE_TRUNC`/`DATE_SUB` overrides below."""
    parser = sqlglot.Dialect.get_or_raise(dialect).parser_class
    return frozenset(n.lower() for n in {*parser.FUNCTIONS, *parser.FUNCTION_PARSERS})


# The table hints SQL Server also takes without `WITH` (`FROM t (NOLOCK)`), from Microsoft's
# "Table hints" page, and `HOLDLOCK`, the older spelling of `SERIALIZABLE`.
_BARE_HINTS = frozenset((
    "HOLDLOCK", "NOEXPAND", "NOLOCK", "NOWAIT", "PAGLOCK", "READCOMMITTED", "READPAST",
    "READUNCOMMITTED", "REPEATABLEREAD", "ROWLOCK", "SERIALIZABLE", "SNAPSHOT", "TABLOCK",
    "TABLOCKX", "UPDLOCK", "XLOCK"))

# Stamped on a T-SQL call that is a table's name (`_HouseTSQLParser`): a mark on the node, not
# a look at its parent, because the layout renders an APPLY's call on its own.
TABLE_NAME = "sqlalign_table_name"


def is_table_function(name: str, dialect: str) -> bool:
    """Whether `name` is a built-in that returns rows, so a call to it in `FROM` is
    the dialect's and not the author's own function."""
    return name.upper() in builtins.TABLE_FUNCTIONS and is_builtin_function(name, dialect)


def is_builtin_in_from(name: str, dialect: str) -> bool:
    """Whether a call to `name` in `FROM` is the dialect's own, cased as any call to it is:
    one that returns rows, or one that returns a value, which every dialect but T-SQL takes
    there as a table of one row (`from abs(1)`)."""
    return is_table_function(name, dialect) or (
        dialect.lower() != "tsql" and name.lower() in _registry_names(dialect.lower()))


def is_builtin_function(name: str, dialect: str) -> bool:
    """Whether `name` is a function `dialect` ships.

    Only these are respelt in the house case; any other name is the author's own
    function, kept as written. T-SQL answers from Microsoft's list alone, because
    a case-sensitive collation resolves the name by exact spelling and sqlglot's
    registry holds other dialects' names (`SPLIT`). The other dialects are
    case-insensitive, so they accept sqlglot's registry plus the vendor
    names it misses. See `sqlalign.builtins`.
    """
    dialect = dialect.lower()
    if dialect == "tsql":
        return name.upper() in builtins.TSQL
    return name.lower() in _registry_names(dialect) | builtins.SUPPLEMENT.get(dialect, frozenset())


def is_partition_method(call: exp.Expression) -> bool:
    """Whether `call` is the method of `PARTITION BY RANGE (a)` / `HASH (a)`, which the parse
    reads as a call to a function of that name: it is a keyword."""
    parent = call.parent
    return (isinstance(call, exp.Anonymous) and isinstance(call.this, str)
            and isinstance(parent, exp.PartitionedByProperty) and call is parent.this
            and call.this.casefold() in ("range", "hash"))


# The T-SQL table hints: a word alone (`NOLOCK`), `INDEX(ix)` or `FORCESEEK(...)`, or
# `INDEX = ix`. `FASTFIRSTROW` went with SQL Server 2012 and still stands in older code.
TSQL_TABLE_HINTS = frozenset({
    "fastfirstrow", "force_ann_only", "forcescan", "forceseek", "holdlock", "ignore_constraints",
    "ignore_triggers", "index", "keepdefaults", "keepidentity", "noexpand", "nolock", "nowait",
    "paglock", "readcommitted", "readcommittedlock", "readpast", "readuncommitted",
    "repeatableread", "rowlock", "serializable", "snapshot", "spatial_window_max_cells",
    "tablock", "tablockx", "updlock", "xlock",
})


def is_table_hint(call: exp.Expression) -> bool:
    """Whether `call` is a T-SQL table hint that takes arguments (`INDEX(ix)`,
    `FORCESEEK(ix (c))`), which the parse reads as a call to a function of that name: it is
    a keyword. The name inside it (`ix (c)`) is the author's and stays a call, and so is any
    word before a bracket that is no hint."""
    return (isinstance(call, exp.Anonymous) and isinstance(call.this, str)
            and isinstance(call.parent, exp.WithTableHint)
            and call.this.casefold() in TSQL_TABLE_HINTS)


def is_hinted_table(call: exp.Anonymous) -> bool:
    """Whether the T-SQL parse read `call` where a table stands (`FROM`, a comma, `JOIN`,
    `APPLY`) with nothing but table hints in its brackets: `FROM t (NOLOCK)` is the table
    `t` with an old-style hint, not a call to a function `t`."""
    def hint(arg: exp.Expression) -> bool:
        if isinstance(arg, exp.EQ):
            arg = arg.this
        if isinstance(arg, exp.Column) and not arg.table:
            name = arg.name
        else:
            name = arg.this if isinstance(arg, exp.Anonymous) else ""
        return isinstance(name, str) and name.casefold() in TSQL_TABLE_HINTS

    return (isinstance(call.parent, (exp.Table, exp.Lateral))
            and bool(call.expressions) and all(map(hint, call.expressions)))


# What `::` would take over in part if it followed the operand bare.
LOOSER_THAN_CAST = (exp.Binary, exp.Neg, exp.Not, exp.BitwiseNot, exp.Between, exp.In, exp.Is)


class _HouseCastMixin:
    """Cast/type-name house rules, applied at every AST nesting depth.

    Mixed into dialect-specific Generator subclasses (below) so the dialect's
    own cast_sql/datatype_sql overrides (e.g. Postgres's superfluous-DIV()-
    cast unwrap, Redshift's JSON-cast noop and TEXT->VARCHAR(MAX)) still run
    via super(), with the house rules layered on top.
    """

    def cast_sql(self, expression: exp.Cast, safe_prefix: str | None = None) -> str:
        if any(key in expression.args for key in _CAST_FORM_KEYS):
            return super().cast_sql(expression, safe_prefix=safe_prefix)
        operand = self.sql(expression, "this")
        if isinstance(expression.this, LOOSER_THAN_CAST) and variant_path(
                expression.this) is None:
            # `::` binds tighter than any operator: `a + b::INT` casts `b`. A Snowflake
            # path (`v:Name::INT`) reads left to right with it and takes no parentheses.
            operand = f"({operand})"
        return f"{operand}::{self.sql(expression, 'to')}"

    def datatype_sql(self, expression: exp.DataType) -> str:
        """The type as the author spelt it, its parameters as the generator does.

        sqlglot parses every spelling of a type to one node, and each dialect's
        generator prints its own choice: `int` came back `INTEGER` in Redshift,
        `character varying` as `VARCHAR`, T-SQL `timestamp` as `ROWVERSION`. The
        name is swapped for the source's; parameters and nesting are the
        generator's, so `varchar(max)` and `int[]` still print through it.
        """
        # Read before `super()`: Redshift's generator rewrites the node in place
        # (TEXT becomes VARCHAR(MAX)), so afterwards it names a type that was
        # never written.
        kind = expression.this
        sql = super().datatype_sql(expression)
        # The node's own spelling (#187), else the statement's one spelling.
        written = expression.meta.get("sqlalign_written") or written_type(kind)
        if written is not None:
            bare = super().datatype_sql(exp.DataType(this=kind))
            # A parameter goes after the name (`character varying(10)`), except
            # in the time-zone phrases, where SQL puts the precision after the
            # first word: `timestamp(3) with time zone` would come out
            # `TIMESTAMP WITH TIME ZONE(3)`. Those keep the generator's form,
            # and the census decides.
            if sql.startswith(bare) and (
                    sql == bare or not written.upper().endswith("TIME ZONE")):
                # A bracketed name (`[int]`) is quoted: kept exactly as written.
                name = written if written.startswith("[") else written.upper()
                sql = name + sql[len(bare):]
        return sql

    def anonymous_sql(self, expression: exp.Anonymous) -> str:
        """A call sqlglot has no node for: upper-cased only when it is a built-in.

        The stock generator upper-cases every unqualified name. A user-defined
        function (`fn_Split(...)`) is not the dialect's to respell, and on a
        case-sensitive collation the respelt name no longer resolves. A
        schema-qualified call is kept as written by `super()`.
        """
        name = expression.this
        known = (is_builtin_in_from if isinstance(expression.parent, exp.Table)
                 else is_builtin_function)
        if (isinstance(name, str) and not is_partition_method(expression)
                and (expression.meta.get(TABLE_NAME) or not known(name, self.DIALECT))):
            return self.func(name, *expression.expressions, normalize=False)
        return super().anonymous_sql(expression)

    def interval_sql(self, expression: exp.Interval) -> str:
        """`INTERVAL '14 days'`, not `INTERVAL '14 DAYS'`.

        sqlglot uppercases the unit while parsing, so rendering from the node
        alone always respells a lowercase interval. Since 1.2's token census
        compares string literals byte-for-byte, that respelling is caught -- and
        `interval '14 days'` is common enough that catching it means the whole
        statement stops formatting. The source spelling is put back instead.
        """
        sql = super().interval_sql(expression)
        head, quote, rest = sql.partition("'")
        if not quote:
            return sql
        body, quote, tail = rest.rpartition("'")
        return f"{head}'{as_written(body)}'{tail}"

    def neq_sql(self, expression: exp.NEQ) -> str:
        # sqlglot erases the source `<>`/`!=` spelling at parse; the parser stamps it
        # and `neq_operator` prints it back. conditions.py's laid-out path does the same.
        return self.binary(expression, neq_operator(expression))

    # Each negatable predicate and the word NOT goes after, as the layout prints
    # it in WHERE (`conditions.predicate_segs`).
    _NEGATED = ((exp.Is, " IS ", " IS NOT "), (exp.In, " IN ", " NOT IN "),
                (exp.Between, " BETWEEN ", " NOT BETWEEN "),
                (exp.Like, " LIKE ", " NOT LIKE "), (exp.ILike, " ILIKE ", " NOT ILIKE "),
                (exp.SimilarTo, " SIMILAR TO ", " NOT SIMILAR TO "))

    def not_sql(self, expression: exp.Not) -> str:
        """`x IS NOT NULL` and `x NOT IN (...)`, not `NOT x IS NULL`.

        sqlglot prints every negation as a NOT prefix, and Redshift and T-SQL
        parse `x IS NOT NULL` to that same tree, so a CASE condition or an index
        predicate the layout does not own came out `NOT x IS NULL`. This puts
        NOT where the author put it: a `NOT x IS NULL` written with the NOT in
        front keeps it there (`written.is_prefix_not`), in every dialect.
        """
        inner = expression.this
        if is_prefix_not(expression) or (isinstance(inner, exp.Is) and inner.args.get("negate")):
            return super().not_sql(expression)
        for node_type, plain, negated in self._NEGATED:
            if isinstance(inner, node_type):
                lhs, full = self.sql(inner, "this"), self.sql(inner)
                if full.startswith(lhs + plain):
                    return lhs + negated + full[len(lhs) + len(plain):]
        return super().not_sql(expression)

    def exists_sql(self, expression: exp.Exists) -> str:
        """`EXISTS (`, with the space the layout gives it in WHERE."""
        return f"EXISTS {self.wrap(expression)}"

    def table_sql(self, expression: exp.Table, sep: str = " AS ") -> str:
        """A FROM or JOIN table's alias with the `AS` it was written with.

        The layout prints those itself (`layout.table_alias`); this covers the
        ones it does not own, inside a subquery in an expression. Only under
        FROM or JOIN: Postgres requires the AS in `INSERT INTO t AS x`.
        """
        return super().table_sql(expression, sep=self._alias_sep(expression, sep))

    def subquery_sql(self, expression: exp.Subquery, sep: str = " AS ") -> str:
        return super().subquery_sql(expression, sep=self._alias_sep(expression, sep))

    @staticmethod
    def _alias_sep(expression: exp.Expression, sep: str) -> str:
        if sep == " AS " and isinstance(expression.parent, (exp.From, exp.Join)):
            return " AS " if table_alias_with_as(expression) else " "
        return sep


# Every name sqlglot reads as `CurrentTimestamp` in some supported dialect.
_CURRENT_TIME_NAMES = frozenset({"CURRENT_TIMESTAMP", "NOW", "GETDATE", "SYSTIMESTAMP",
                                 "LOCALTIMESTAMP", "SYSDATETIME"})


# A name after these is a table or column (`INSERT INTO now (a)`, `t.now`),
# even with a `(` after it.
_NAME_BEFORE = frozenset({TokenType.INTO, TokenType.TABLE, TokenType.DOT})


@cache
def _written_current_time(sql: str, dialect: str) -> str | None:
    """The one way `sql` spells the current timestamp (`NOW()`, `GETDATE()`,
    `CURRENT_TIMESTAMP`), or None when it writes none or more than one.

    A name counts as a call only when `(` follows it, and not when it is quoted
    or follows INTO, TABLE or a dot; a bare word counts only for the keyword
    forms. So a table or column named `now` is not a spelling."""
    tokens = sqlcache.tokens(sql, dialect)
    spellings = set()
    for i, token in enumerate(tokens):
        name = token.text.upper()
        if name not in _CURRENT_TIME_NAMES:
            continue
        call = (i + 1 < len(tokens) and tokens[i + 1].token_type is TokenType.L_PAREN
                and token.token_type is not TokenType.IDENTIFIER
                and not (i and tokens[i - 1].token_type in _NAME_BEFORE))
        if call or token.token_type in (TokenType.CURRENT_TIMESTAMP, TokenType.LOCALTIMESTAMP):
            spellings.add(name + ("()" if call else ""))
    return spellings.pop() if len(spellings) == 1 else None


def _current_time_as_written(generator_cls):
    """A `TRANSFORMS` entry for `CurrentTimestamp`, one node for `NOW()`,
    `GETDATE()`, `SYSTIMESTAMP()`, `CURRENT_TIMESTAMP` with or without `()`, and
    more. Each generator prints its own choice (Postgres `CURRENT_TIMESTAMP`,
    T-SQL `GETDATE()`); this prints the statement's own spelling when it has
    exactly one. Otherwise the generator's stands and the census decides."""
    original = generator_cls.TRANSFORMS.get(exp.CurrentTimestamp)

    def transform(self, expression):
        if not expression.args.get("this") and not expression.args.get("sysdate"):
            if call := expression.meta.get(CALL):
                return f"{call}()"
            written = _written_current_time(source_sql() or "", self.DIALECT)
            if written is not None:
                return written
        return original(self, expression) if original else self.function_fallback_sql(expression)
    return transform


_BARE_NAME = re.compile(r"[A-Za-z_][A-Za-z_0-9$]*")


class _AsWrittenNameMixin:
    """A name written unquoted stays unquoted. Redshift's generator quotes one
    that is on its reserved list (`e.raw` came back `e."raw"`), which is a token
    the author never wrote, and the statement then declined."""

    def identifier_sql(self, expression: exp.Identifier) -> str:
        name = expression.this
        if (not expression.args.get("quoted") and isinstance(name, str)
                and _BARE_NAME.fullmatch(name)):
            return name
        return super().identifier_sql(expression)


def _plain_round(generator_cls):
    """A `TRANSFORMS` entry printing `ROUND(10.00, 2)` as written. The Postgres
    generator wraps the first argument in `CAST(... AS DECIMAL)` when it is not
    typed (`round(double precision, int)` does not exist there), which adds
    tokens the author never wrote; Redshift's inherits it."""
    original = generator_cls.TRANSFORMS.get(exp.Round)

    def transform(self, expression):
        if expression.args.get("truncate") is not None and original is not None:
            return original(self, expression)
        return self.func("ROUND", expression.this, expression.args.get("decimals"))
    return transform


def _colon_placeholder(generator_cls):
    """A `TRANSFORMS` entry printing `:name` as written. sqlglot reads `:name` and
    `%(name)s` into one node, told apart only by a plain string against an
    identifier, and prints both the second way."""
    original = generator_cls.TRANSFORMS.get(exp.Placeholder)

    def transform(self, expression):
        if isinstance(expression.this, str):
            return f":{expression.this}"
        return original(self, expression) if original else self.placeholder_sql(expression)
    return transform


class _HousePostgresGenerator(WrittenGenerator, _AsWrittenNameMixin, _HouseCastMixin,
                              Postgres.Generator):
    DIALECT = "postgres"
    TRANSFORMS: ClassVar[dict] = {
        **Postgres.Generator.TRANSFORMS,
        exp.Round: _plain_round(Postgres.Generator),
        exp.Placeholder: _colon_placeholder(Postgres.Generator),
        exp.CurrentTimestamp: _current_time_as_written(Postgres.Generator)}


@cache
def _writes_call(sql: str, dialect: str, keyword: TokenType) -> bool:
    """Whether `sql` writes `keyword(` (`CURRENT_TIMESTAMP(`, `CURRENT_DATE(`)
    as code, read from tokens so a comment or string that mentions it does not
    count."""
    tokens = sqlcache.tokens(sql, dialect)
    return any(a.token_type is keyword and b.token_type is TokenType.L_PAREN
               for a, b in itertools.pairwise(tokens))


@cache
def _bare_interval_numbers(sql: str, dialect: str) -> frozenset[str]:
    """The numbers `sql` writes unquoted right after INTERVAL (`INTERVAL 1 HOUR`),
    less any value it also writes quoted there (`INTERVAL '1' DAY`)."""
    tokens = sqlcache.tokens(sql, dialect)
    after = [(b.token_type, b.text) for a, b in itertools.pairwise(tokens)
             if a.token_type is TokenType.INTERVAL]
    numbers = {text for kind, text in after if kind is TokenType.NUMBER}
    return frozenset(numbers - {text for kind, text in after if kind is TokenType.STRING})


class _HouseQuotesMixin:
    """String literals in the quotes the author used. Snowflake's and
    Databricks's generators print every string as `'...'`, so `$$Hi$$`,
    `"Hi"` and `r'a\\b'` came back respelt; Redshift's prints a doubled quote
    as `\\'`. The source text is printed instead whenever the statement writes
    that value one way (`written_quoted`)."""

    def literal_sql(self, expression: exp.Literal) -> str:
        if expression.is_string and (raw := written_string(expression)
                                     or written_quoted(expression.this)):
            return raw
        return super().literal_sql(expression)

    def rawstring_sql(self, expression: exp.RawString) -> str:
        if raw := written_quoted(expression.this):
            return raw
        return super().rawstring_sql(expression)


class _HouseRedshiftGenerator(WrittenGenerator, _HouseQuotesMixin, _AsWrittenNameMixin,
                              _HouseCastMixin, Redshift.Generator):
    DIALECT = "redshift"
    TRANSFORMS: ClassVar[dict] = {
        **Redshift.Generator.TRANSFORMS,
        exp.Round: _plain_round(Redshift.Generator),
        exp.Placeholder: _colon_placeholder(Redshift.Generator),
        exp.CurrentTimestamp: _current_time_as_written(Redshift.Generator)}


class _HouseCurrentDateMixin:
    """`CURRENT_DATE()` where the author wrote the call. One node either way,
    which the generators print bare."""

    def currentdate_sql(self, expression: exp.CurrentDate) -> str:
        if not expression.args.get("this") and _writes_call(
                source_sql() or "", self.DIALECT, TokenType.CURRENT_DATE):
            return "CURRENT_DATE()"
        return super().currentdate_sql(expression)


class _HouseSnowflakeGenerator(WrittenGenerator, _HouseCurrentDateMixin, _HouseQuotesMixin,
                               _HouseCastMixin, Snowflake.Generator):
    DIALECT = "snowflake"
    TRANSFORMS: ClassVar[dict] = {
        **Snowflake.Generator.TRANSFORMS,
        exp.CurrentTimestamp: _current_time_as_written(Snowflake.Generator),
        # `FILTER (WHERE ...)` as written. The stock generator rewrites it into an `IFF`
        # inside the call, and on 30.14 crashes on a call it has no node for.
        exp.Filter: Generator.filter_sql}


class _HouseDatabricksGenerator(WrittenGenerator, _HouseCurrentDateMixin, _HouseQuotesMixin,
                                _HouseCastMixin, Databricks.Generator):
    DIALECT = "databricks"
    TRANSFORMS: ClassVar[dict] = {
        **Databricks.Generator.TRANSFORMS,
        exp.CurrentTimestamp: _current_time_as_written(Databricks.Generator)}

    def datatype_sql(self, expression: exp.DataType) -> str:
        """A `CHAR` or `VARCHAR` with a length under the words it was written with
        (`CHARACTER(2)`, not `CHAR(2)`): the generator's bare name for either is
        `STRING`, so `_HouseCastMixin` cannot swap it."""
        sql = super().datatype_sql(expression)
        words = expression.meta.get(_LENGTHED_WORDS)
        return sql if words is None else words.upper() + sql[sql.index("("):]

    def interval_sql(self, expression: exp.Interval) -> str:
        """`INTERVAL 1 HOUR` as written: the parser stores every interval number
        as a string, which prints `INTERVAL '1' HOUR`."""
        this, unit = expression.this, expression.args.get("unit")
        if (isinstance(this, exp.Literal) and this.is_string and unit is not None
                and this.name in _bare_interval_numbers(source_sql() or "", self.DIALECT)):
            return f"INTERVAL {this.name} {self.sql(unit)}"
        return super().interval_sql(expression)


@lru_cache(maxsize=8)
def _identifier_tokens(body: str) -> dict[tuple[int, int], tuple[str, str]]:
    """The quoted identifiers `body` writes: (start, end) of the token, which is
    the span the parser stamps on its node, -> (source text, unescaped name)."""
    return {(t.start, t.end): (body[t.start:t.end + 1], t.text)
            for t in sqlcache.tokens(body, "tsql") if t.token_type is TokenType.IDENTIFIER}


def _written_identifier(node: exp.Identifier) -> str | None:
    """The source text of the quoted identifier `node`, or None when it cannot be
    vouched for. The parser stamps each node with its token's span in the text it
    parsed, which is the statement less its leading trivia (`split_prefix`). The
    text is used only when that exact span is one quoted-identifier token of the
    same text, written in `"` or `[` delimiters, whose unescaped name is the
    node's own; anything else falls back to sqlglot's output."""
    sql = source_sql()
    start, end = node.meta.get("start"), node.meta.get("end")
    if sql is None or start is None or end is None:
        return None
    found = _identifier_tokens(split_prefix(sql)[1]).get((start, end))
    if found is None or found[1] != node.name or found[0][0] not in '"[':
        return None
    return found[0]


# Marks the `Identifier` `_parse_listed_name` reads. It must not shield its spelling from
# `keyword_case`: it is shielded by where it stands (`sourcecase.listed_name_spans`).
LISTED_NAME = "sqlalign_listed_name"

# The `ASC` or `DESC` an inline index column was written with, on its `Identifier`.
_INDEX_ORDER = "sqlalign_index_order"


class _HouseTSQLGenerator(WrittenGenerator, _HouseCastMixin, TSQL.Generator):
    """T-SQL wants the mixin's neq/decimal handling but NOT its cast form.

    `_HouseCastMixin.cast_sql` emits the `::` shorthand when the source used it —
    correct for postgres/redshift, and INVALID T-SQL, which has no `::` operator at
    all. Restoring the dialect's own cast_sql means every cast renders as
    `CAST(x AS T)`, the only form SQL Server accepts. There is correspondingly no
    "preserve the source cast form" behaviour here: T-SQL only has one form.
    """

    DIALECT = "tsql"
    TRANSFORMS: ClassVar[dict] = {
        **TSQL.Generator.TRANSFORMS,
        exp.CurrentTimestamp: _current_time_as_written(TSQL.Generator)}

    def identifier_sql(self, expression: exp.Identifier) -> str:
        """A quoted name in the delimiters it was written with. T-SQL reads `"x"`
        and `[x]` as the same identifier under QUOTED_IDENTIFIER ON, but under
        OFF `"x"` is a string, so printing every name in brackets can change what
        a statement means. The parser records where each token sits; the source
        text there is printed when it still spells this name."""
        if expression.quoted and (raw := _written_identifier(expression)):
            return raw
        return super().identifier_sql(expression)

    def indexcolumnconstraint_sql(self, expression: exp.IndexColumnConstraint) -> str:
        """An inline index in T-SQL's order, as `_parse_inline_index` reads it."""
        columns = ", ".join(
            " ".join(filter(None, (self.sql(c), c.meta.get(_INDEX_ORDER))))
            for c in expression.expressions)
        parts = ("INDEX", self.sql(expression, "this"), expression.args.get("index_type"),
                 f"({columns})", *(self.sql(c) for c in expression.args.get("options") or ()))
        return " ".join(filter(None, parts))

    def cast_sql(self, expression: exp.Cast, safe_prefix: str | None = None) -> str:
        return (typed_literal_sql(self, expression)
                or TSQL.Generator.cast_sql(self, expression, safe_prefix=safe_prefix))


# dialect name (lowercase) -> (Dialect class, house Generator class)
_HOUSE_GENERATORS = {
    "postgres": (Postgres, _HousePostgresGenerator),
    "redshift": (Redshift, _HouseRedshiftGenerator),
    "tsql": (TSQL, _HouseTSQLGenerator),
    "snowflake": (Snowflake, _HouseSnowflakeGenerator),
    "databricks": (Databricks, _HouseDatabricksGenerator),
}


def _house_date_trunc(args):
    """DATE_TRUNC('unit', expr) -> exp.Anonymous, not exp.TimestampTrunc.

    Empirically (pinned sqlglot v30.14): TimestampTrunc's base mixin, TimeUnit,
    unconditionally re-cases its `unit` arg to an uppercase exp.Var the instant
    the node is CONSTRUCTED (TimeUnit.__init__) -- 'month'/'MONTH'/'Month' all
    collapse to Var(this=MONTH), destroying the source spelling before any
    renderer ever sees the node. House style is "identifiers, aliases, string
    literals: untouched", so parsing DATE_TRUNC as a plain function
    call instead sidesteps TimeUnit entirely: the unit stays the literal
    sqlglot tokenized, case intact, and render_expr's normal Anonymous path
    renders it verbatim (the function name itself is hardcoded upper here,
    matching house function-name casing regardless of source spelling).

    Used only by `parse_dialect`'s house dialects, which formatter.py's
    `_format_statement` uses for the ONE parse that builds the layout tree.
    The plain "postgres"/"redshift" dialect strings used elsewhere (ast_equal,
    CLI, tests) are untouched: both sides of an ast_equal comparison still
    parse DATE_TRUNC the stock (TimestampTrunc) way, so case-insensitive unit
    equivalence there is unaffected either way.
    """
    return exp.Anonymous(this="DATE_TRUNC", expressions=list(args))


# The nodes sqlglot wraps a call in: `f(a) OVER ()`, `FILTER`, `WITHIN GROUP`, `IGNORE NULLS`.
_CALL_WRAPPERS = (exp.Window, exp.Filter, exp.WithinGroup, exp.IgnoreNulls, exp.RespectNulls)


class _WrittenTypesMixin(WrittenParser):
    """Stamps each DataType the layout parse builds with its own spelling.

    `type_spellings` maps a type to one spelling per statement, which cannot
    serve `decimal` and `numeric` in one table: one kind, two spellings, so
    neither was offered and the statement fell back to cased (#187). Each
    node now carries the spelling that starts at its first token, read by the
    same `spelling.type_spelling_at`; `datatype_sql` prefers it."""

    DIALECT_NAME = ""          # the stock dialect `_cast_type` checks against

    def _parse_function_call(self, *args, **kwargs):
        """Stamp a call sqlglot has no node for with where its name is written,
        so casing the statement's own text can tell this call's name from a
        keyword that happens to be spelt the same (`KEY(1)` and `primary key`). A call
        that a window or a `FILTER` wraps comes back inside that node."""
        token = self._curr
        node = super()._parse_function_call(*args, **kwargs)
        call = node
        while isinstance(call, _CALL_WRAPPERS):
            call = call.this
        if isinstance(call, exp.Anonymous) and token is not None:
            call.meta["sqlalign_name_span"] = (token.start, token.end + 1)
        return node

    def _parse_types(self, *args, **kwargs):
        from sqlalign.spelling import POSTGRES_EXTENSION_TYPES, type_spelling_at

        start = self._index
        node = super()._parse_types(*args, **kwargs)
        if (self.DIALECT_NAME == "postgres" and isinstance(node, exp.DataType)
                and start < len(self._tokens)):
            # An extension's type (`Hstore`, `Hstore[]`, `Geometry(Point, 4326)`) is a name,
            # as `citext` is: read as one, spelt as written.
            token = self._tokens[start]
            for kind in node.find_all(exp.DataType):
                if kind.this in POSTGRES_EXTENSION_TYPES:
                    kind.set("this", exp.DataType.Type.USERDEFINED)
                    kind.set("kind", exp.Identifier(this=self.sql[token.start:token.end + 1]))
        if (isinstance(node, exp.DataType) and node.this is exp.DataType.Type.USERDEFINED
                and start < len(self._tokens)):
            self._keep_quoted_name(node, start)
        if isinstance(node, exp.DataType) and start < len(self._tokens):
            found = type_spelling_at(self.sql, self._tokens, start, self.DIALECT_NAME)
            # The spelling names the type its first token starts, which for
            # `int[]` is the element, not the ARRAY around it: stamp the node
            # of that kind, walking into the element types.
            target = node
            while found is not None and target is not None and target.this != found[0]:
                inner = target.expressions[0] if target.expressions else None
                target = inner if isinstance(inner, exp.DataType) else None
            if found is not None:
                stamped = node if target is None else target
                # Where the type's words are in the text, for `tokenguard` to tell a
                # type's name from a keyword or a function by position. They are a type's
                # whatever kind they read as alone: Databricks reads `char(n)` as STRING
                # in a cast and as CHAR in a column definition.
                stamped.meta["sqlalign_type_span"] = (
                    self._tokens[start].start, self._tokens[found[2]].end + 1)
                stamped.meta["sqlalign_type_text"] = self.sql
                if target is not None:
                    target.meta["sqlalign_written"] = found[1]
            if target is not None or found is None:
                self._restamp_inner(node, start)
                self._keep_type_params(node, start)
        return node

    def _parse_insert(self, *args, **kwargs):
        return self._with_name_list(super()._parse_insert, *args, **kwargs)

    def _parse_unique(self):
        return self._with_name_list(super()._parse_unique)

    # A view's or CTAS's columns, the columns of a `REFERENCES`, a `COPY` or a `PARTITIONED BY`,
    # and the column of a T-SQL partition scheme (`ON ps (a)`).
    def _parse_create(self):
        return self._with_name_list(super()._parse_create)

    def _parse_alter(self):
        return self._with_name_list(super()._parse_alter)

    def _parse_references(self, *args, **kwargs):
        return self._with_name_list(super()._parse_references, *args, **kwargs)

    def _parse_copy(self):
        return self._with_name_list(super()._parse_copy)

    def _parse_partitioned_by(self):
        return self._with_name_list(super()._parse_partitioned_by)

    def _parse_on_property(self):
        return self._with_name_list(super()._parse_on_property)

    def _with_name_list(self, parse, *args, **kwargs):
        """`parse`, with the first bracketed list it reads taken as a list of names."""
        outer, self._name_list = getattr(self, "_name_list", False), True
        try:
            return parse(*args, **kwargs)
        finally:
            self._name_list = outer

    def _parse_schema(self, this=None):
        """A list `_with_name_list` asked for holds names, whatever they are spelled like:
        sqlglot reads `exclude` there as a constraint, which prints in upper case."""
        target, self._name_list = getattr(self, "_name_list", False), False
        start = self._index
        if not (target and self._match(TokenType.L_PAREN)):
            return super()._parse_schema(this)
        table_query = getattr(self, "_is_table_query", None)     # sqlglot 30.40 has it
        if self._curr and (self._curr.token_type in self.SELECT_START_TOKENS
                           or (table_query and table_query())):
            self._retreat(start)
            return this
        names = self._parse_csv(lambda: self._parse_listed_name() or self._parse_constraint()
                                or self._parse_field_def())
        self._match_r_paren()
        return self.expression(exp.Schema(this=this, expressions=names))

    def _parse_listed_name(self) -> exp.Identifier | None:
        """The bare word that is a whole item of a list, as a name; None if the item is
        anything else."""
        token = self._curr
        if not (token and _BARE_NAME.fullmatch(token.text) and self._next
                and self._next.token_type in (TokenType.COMMA, TokenType.R_PAREN)
                and token.token_type not in (TokenType.STRING, TokenType.IDENTIFIER)):
            return None
        self._advance()
        name = exp.Identifier(this=token.text, quoted=False)
        name.update_positions(token)
        name.meta[LISTED_NAME] = True
        return self.validate_expression(name)

    def _keep_quoted_name(self, node: exp.DataType, start: int) -> None:
        """The author's type in brackets or quotes (`[dbo].[MyType]`, `"OrderStatus"`)
        is kept with them: sqlglot holds the bare name."""
        parts = [start]
        while (parts[-1] + 2 < len(self._tokens)
               and self._tokens[parts[-1] + 1].token_type is TokenType.DOT):
            parts.append(parts[-1] + 2)
        if any(self._tokens[i].token_type is TokenType.IDENTIFIER for i in parts):
            node.set("kind", exp.Var(this=self._written_path(start)))

    def _restamp_inner(self, node: exp.DataType, start: int) -> None:
        """A type inside the parentheses of another (`Vector(Int, 3)` in Snowflake) that
        sqlglot builds by parsing its own text again carries the spelling and the offsets
        of that text: stamp it with where its words stand in this one."""
        from sqlalign.spelling import type_spelling_at

        for inner in node.find_all(exp.DataType):
            owner = inner.meta.get("sqlalign_type_text")
            if inner is node or owner is None or owner == self.sql:
                continue
            for i in range(start + 1, self._index):
                found = type_spelling_at(self.sql, self._tokens, i, self.DIALECT_NAME)
                if found is not None and found[0] == inner.this:
                    inner.meta["sqlalign_written"] = found[1]
                    inner.meta["sqlalign_type_span"] = (
                        self._tokens[i].start, self._tokens[found[2]].end + 1)
                    inner.meta["sqlalign_type_text"] = self.sql
                    break
            else:
                for key in ("sqlalign_written", "sqlalign_type_span", "sqlalign_type_text"):
                    inner.meta.pop(key, None)

    def _keep_type_params(self, node: exp.DataType, start: int) -> None:
        """The words in the parentheses of a type the author named (`Geometry(Point, 4326)`,
        `Foo(Bar)`) are the author's: a modifier the dialect does not know is a name, so no
        setting recases it, in any path. Read as names, spelt as written."""
        if (node.this is not exp.DataType.Type.USERDEFINED or not node.expressions
                or not any(isinstance(p.this, exp.Var) for p in node.expressions
                           if isinstance(p, exp.DataTypeParam))):
            return
        items: list[list] = []
        depth = 0
        for token in self._tokens[start:self._index]:
            if token.token_type is TokenType.L_PAREN:
                depth += 1
                if depth == 1:
                    items.append([])
                    continue
            elif token.token_type is TokenType.R_PAREN:
                depth -= 1
                if depth == 0:
                    break
            if depth == 1 and token.token_type is TokenType.COMMA:
                items.append([])
            elif depth >= 1:
                items[-1].append(token)
        if len(items) != len(node.expressions):
            return
        for param, tokens in zip(node.expressions, items, strict=True):
            if isinstance(param, exp.DataTypeParam) and isinstance(param.this, exp.Var) \
                    and len(tokens) == 1:
                param.set("this", exp.Identifier(this=self.sql[tokens[0].start:tokens[0].end + 1]))


class _HousePostgresParser(_WrittenTypesMixin, QuotedTypesMixin, Postgres.Parser):
    DIALECT_NAME = "postgres"
    FUNCTIONS: ClassVar[dict] = {**Postgres.Parser.FUNCTIONS, "DATE_TRUNC": _house_date_trunc}


class _HouseRedshiftParser(_WrittenTypesMixin, QuotedTypesMixin, Redshift.Parser):
    DIALECT_NAME = "redshift"
    FUNCTIONS: ClassVar[dict] = {**Redshift.Parser.FUNCTIONS, "DATE_TRUNC": _house_date_trunc}


class _HouseSnowflakeParser(_WrittenTypesMixin, QuotedTypesMixin, Snowflake.Parser):
    DIALECT_NAME = "snowflake"
    FUNCTIONS: ClassVar[dict] = {**Snowflake.Parser.FUNCTIONS, "DATE_TRUNC": _house_date_trunc}
    # The stock parser writes Snowflake's default `(38, 0)` into a bare
    # NUMERIC/DECIMAL, a parameter the author never wrote. The comparison
    # parses (stock) still add it to both sides.
    TYPE_CONVERTERS: ClassVar[dict] = {}

    def _parse_colon_as_variant_extract(self, this):
        """Stamp each `v:path` with the path as written: the generator prints
        `GET_PATH(v, 'Name')`, which respells the statement."""
        start = self._index
        result = super()._parse_colon_as_variant_extract(this)
        if self._index == start:
            return result
        segments = variant_path_segments(self.sql, self._tokens[start:self._index])
        chain = []
        node = result
        while node is not None and node is not this:
            if isinstance(node, exp.JSONExtract) and node.args.get("variant_extract"):
                chain.append(node)
            node = node.this if isinstance(node, (exp.JSONExtract, exp.Cast)) or (
                isinstance(node, exp.Bracket) and node.args.get("json_access")) else None
        if len(chain) == len(segments):
            for found, path in zip(reversed(chain), segments, strict=True):
                found.meta[VARIANT_PATH] = path
        return result

    def _parse_lateral(self):
        """A `LATERAL FLATTEN`'s alias as written. The stock parser gives it the six
        output columns (`f(SEQ, KEY, ...)`), or the name `_flattened` when there is none,
        which the generator then prints: words the author never wrote. What was written
        carries its position in the text; what the parser made up does not."""
        lateral = super()._parse_lateral()
        alias = lateral.args.get("alias") if lateral else None
        if alias is None or not isinstance(lateral.this, exp.Explode):
            return lateral
        if not any(column.meta for column in alias.columns):
            alias.set("columns", None)
        if alias.this is not None and not alias.this.meta and not alias.columns:
            lateral.set("alias", None)
        return lateral


def _house_date_sub(args):
    """DATE_SUB(d, n) as a plain call. The stock parser builds
    `TsOrDsAdd(d, n * -1)`, which prints `DATE_ADD(d, n * -1)`. Layout parse
    only; the comparison parses still normalise both sides the stock way."""
    return exp.Anonymous(this="DATE_SUB", expressions=list(args))


# The words a `CHAR` or `VARCHAR` with a length is written with (`char varying`), on its node.
_LENGTHED_WORDS = "sqlalign_lengthed_words"


class _DatabricksLengthParser(Databricks.Parser):
    """Keeps the length of a `CHAR` or `VARCHAR` outside a column definition.

    Hive's `_parse_types`, which Databricks inherits, reads one as STRING there and drops
    the length: right for transpiling, but the output would then respell the type, so the
    statement was passed through. sqlglot's base parse is called instead, and Hive's
    reading is kept for a type with no length. Under `_WrittenTypesMixin`, whose `super()`
    this has to be."""

    def _parse_types(self, check_func: bool = False, schema: bool = False,
                     allow_identifiers: bool = True,
                     with_collation: bool = False) -> exp.Expr | None:
        start = self._index
        node = Parser._parse_types(self, check_func=check_func, schema=schema,
                                   allow_identifiers=allow_identifiers,
                                   with_collation=with_collation)
        if node is None:
            return node
        if not schema:
            for kind in node.find_all(exp.DataType):
                if kind.is_type("char", "varchar") and not _has_length(kind):
                    kind.set("this", exp.DataType.Type.TEXT)
                    kind.set("expressions", None)
        # A back-quoted type is one token, parentheses and all: it holds no words to stamp.
        if (isinstance(node, exp.DataType) and node.is_type("char", "varchar")
                and _has_length(node)
                and self._tokens[start].token_type is not TokenType.IDENTIFIER):
            words = []
            for token in self._tokens[start:self._index]:
                if token.token_type is TokenType.L_PAREN:
                    break
                words.append(token.text)
            node.meta[_LENGTHED_WORDS] = " ".join(words)
        return node


def _has_length(kind: exp.DataType) -> bool:
    """Whether `kind` is written with one plain number in its parentheses. `(max)`, `(0x3)`,
    `(3 char)` and `(3, 4)` are not."""
    if len(kind.expressions) != 1:
        return False
    param = kind.expressions[0]
    number = param.this
    return (param.args.get("expression") is None and isinstance(number, exp.Literal)
            and not number.is_string and number.name.isdigit())


class _HouseDatabricksParser(_WrittenTypesMixin, QuotedTypesMixin, _DatabricksLengthParser):
    DIALECT_NAME = "databricks"
    FUNCTIONS: ClassVar[dict] = {**Databricks.Parser.FUNCTIONS, "DATE_TRUNC": _house_date_trunc,
                                 "DATE_SUB": _house_date_sub}

    def _parse_transform(self):
        """The first bracketed list `TRANSFORM` reads is its output columns, after `AS`."""
        return self._with_name_list(super()._parse_transform)


# Each names the stock tokenizer class. Left unnamed, sqlglot gives a dialect subclass a
# tokenizer subclass of its own, and on 30.14 a subclass of Postgres's does not keep the
# backslash escape of an E-string.
class _HousePostgresParseDialect(Postgres):
    Parser = _HousePostgresParser
    Tokenizer = Postgres.Tokenizer


class _HouseSnowflakeParseDialect(Snowflake):
    Parser = _HouseSnowflakeParser
    Tokenizer = Snowflake.Tokenizer


class _HouseDatabricksParseDialect(Databricks):
    Parser = _HouseDatabricksParser
    Tokenizer = Databricks.Tokenizer


class _HouseRedshiftParseDialect(Redshift):
    Parser = _HouseRedshiftParser
    Tokenizer = Redshift.Tokenizer


def _is_string(node) -> bool:
    return isinstance(node, exp.Literal) and node.is_string


class _HouseTSQLParser(ReturnsTypeMixin, OwnCallsMixin, _WrittenTypesMixin, QuotedTypesMixin,
                       TSQL.Parser):
    DIALECT_NAME = "tsql"
    # sqlglot's registry holds every dialect's functions, so `Split(a, b)` parses
    # to its `Split` node and prints `SPLIT(...)`. Only Microsoft's own functions
    # keep a node; any other call is the author's function and stays a call by
    # name, which the generator prints as written (`is_builtin_function`).
    FUNCTIONS: ClassVar[dict] = {
        **{name: build for name, build in TSQL.Parser.FUNCTIONS.items() if name in builtins.TSQL},
        "SPACE": written_call("SPACE"), **WRITTEN_DATE_CALLS}

    def _parse_table_part(self, schema: bool = False):
        """A built-in's name in a table position that is no call to it stays a call by
        name. `FROM a, Log (NOLOCK)` is the table `Log` with an old-style hint, which
        sqlglot reads as the scalar `LOG(NOLOCK)`: a node that prints its own name, so the
        author's `Log` came back `LOG`. No scalar function stands in a FROM, and no table
        function takes a hint word as its arguments (`String_Split (NOLOCK)`), so the name
        is the author's, as any other unknown name is. After `INSERT INTO` and the like
        (`schema`) a bracket after a name is a column list, not a call."""
        if not schema and self._names_a_table():
            return self._named_table(
                self._parse_function(anonymous=True, optional_parens=False))
        return super()._parse_table_part(schema=schema)

    def _parse_function(self, *args, **kwargs):
        """The same after `APPLY`, which sqlglot reads without `_parse_table_part`: the
        word before the name, past any `schema.` in front of it, says so."""
        at = self._index
        while at >= 2 and self._tokens[at - 1].token_type is TokenType.DOT:
            at -= 2
        if (at >= 1 and self._tokens[at - 1].token_type is TokenType.APPLY
                and self._names_a_table()):
            kwargs["anonymous"] = True
            return self._named_table(super()._parse_function(*args, **kwargs))
        return super()._parse_function(*args, **kwargs)

    def _names_a_table(self) -> bool:
        """Whether what starts here as a call to a built-in is a table's name: the built-in
        returns no rows, or the brackets hold only table hints."""
        token, after = self._curr, self._next
        return (token is not None and after is not None
                and after.token_type is TokenType.L_PAREN
                and is_builtin_function(token.text, "tsql")
                and (not is_table_function(token.text, "tsql") or self._hints_only()))

    def _hints_only(self) -> bool:
        """Whether the brackets after the word here hold bare hint words and nothing else. A
        quoted one (`[nolock]`, `'nolock'`) is a column or a string, so an argument."""
        at = self._index + 2
        while at + 1 < len(self._tokens):
            word, after = self._tokens[at], self._tokens[at + 1].token_type
            if (word.token_type in (TokenType.IDENTIFIER, TokenType.STRING)
                    or word.text.upper() not in _BARE_HINTS):
                return False
            if after is not TokenType.COMMA:
                return after is TokenType.R_PAREN
            at += 2
        return False

    @staticmethod
    def _named_table(node):
        if node is not None:
            node.meta[TABLE_NAME] = True
        return node

    def _parse_projections(self):
        """T-SQL's `alias = expr` select items, as sqlglot reads them (an alias
        in place of the `=`), stamped as written so the layout keeps the form.
        Differs from sqlglot's reading in three ways, each so the tree still
        says what the author wrote: a qualified `a.b = 1` is no alias and stays
        a comparison, the alias always wraps its value (sqlglot sets a subquery's
        alias on the subquery itself, where no layout looks), and the comments
        written around the item stay with it."""
        projections = []
        for item in self._parse_expressions():
            if isinstance(item, exp.EQ) and isinstance(item.this, exp.Column) \
                    and not item.this.table:
                comments = [*(item.comments or []), *(item.this.comments or []),
                            *(item.this.this.comments or [])]
                item.this.this.comments = item.this.comments = None
                item = exp.Alias(this=item.expression, alias=item.this.this)
                item.add_comments(comments)
                item.meta[EQ_ALIAS] = True
            elif isinstance(item, exp.EQ) and (isinstance(item.this, exp.National)
                                               or _is_string(item.this)):
                # `'Total' = a` and `N'Total' = a`: a string literal names a
                # column too, and a comparison cannot stand alone in a T-SQL
                # select list, so it is the same alias.
                comments = [*(item.comments or []), *(item.this.comments or [])]
                item.this.comments = None
                item = exp.Alias(this=item.expression, alias=item.this)
                item.add_comments(comments)
                item.meta[EQ_ALIAS] = True
            projections.append(item)
        return projections, None


    def _parse_table_hints(self):
        """A `MERGE` target writes its hint before its alias (`t WITH (HOLDLOCK) AS x`),
        a table anywhere else after it: the tree holds both as one table, so the order
        is stamped on the hint."""
        hints = super()._parse_table_hints()
        if hints and self._curr and self._curr.token_type is TokenType.ALIAS:
            hints[0].meta[HINTS_BEFORE_ALIAS] = True
        return hints

    def _parse_constraint(self):
        return self._parse_inline_index() or super()._parse_constraint()

    def _parse_inline_index(self) -> exp.IndexColumnConstraint | None:
        """`INDEX name [UNIQUE] [CLUSTERED | NONCLUSTERED] (columns) [...]` in a table's
        column list. sqlglot reads it as a column called `INDEX` of a type called `name`,
        which cases the names as type words. A form with no list of column names is left
        to sqlglot; the clauses after the list are read as sqlglot reads a column's."""
        start = self._index
        if self._curr and self._curr.token_type is TokenType.INDEX:
            self._advance()
            name = self._parse_id_var(any_token=True)
            words = [self._prev.text.upper() for texts in (("UNIQUE",),
                     ("CLUSTERED", "NONCLUSTERED")) if self._match_texts(texts)]
            if name and self._match(TokenType.L_PAREN):
                columns = self._parse_csv(self._parse_index_column)
                if columns and self._match(TokenType.R_PAREN):
                    return self.expression(exp.IndexColumnConstraint(
                        this=name, index_type=" ".join(words), expressions=columns,
                        options=list(iter(self._parse_column_constraint, None))))
        self._retreat(start)
        return None

    def _parse_index_column(self) -> exp.Identifier | None:
        """One column of an inline index, quoted or not, and its `ASC` or `DESC`."""
        if not self._curr or self._curr.token_type in (TokenType.STRING, TokenType.NUMBER):
            return None
        column = self._parse_id_var(any_token=True)
        if column and self._match_texts(("ASC", "DESC")):
            column.meta[_INDEX_ORDER] = self._prev.text.upper()
        return column


class _HouseTSQLParseDialect(TSQL):
    Parser = _HouseTSQLParser
    Tokenizer = TSQL.Tokenizer


# dialect name (lowercase) -> house Dialect class carrying parse-time overrides
_HOUSE_PARSE_DIALECTS = {
    "postgres": _HousePostgresParseDialect,
    "redshift": _HouseRedshiftParseDialect,
    "snowflake": _HouseSnowflakeParseDialect,
    "databricks": _HouseDatabricksParseDialect,
    "tsql": _HouseTSQLParseDialect,
}


def parse_dialect(dialect: str):
    """Resolve a plain dialect string to the house Dialect instance that
    carries parse-time house rules (see `_house_date_trunc`) on top of the
    stock dialect's own parsing. Falls back to the bare string for any
    dialect without a house override, so
    `sqlglot.parse(text, read=parse_dialect(d))` is always a safe drop-in for
    `sqlglot.parse(text, read=d)`.
    """
    cls = _HOUSE_PARSE_DIALECTS.get(dialect.lower())
    return cls() if cls is not None else dialect


@lru_cache(maxsize=8)
def house_trees(sql: str, dialect: str) -> tuple:
    """The house parse of `sql`, for a caller that only reads the trees: they are kept and
    given to the next one, as the guards and the casing ask for one statement's again and
    again. The layout's parse is its own, since it writes in the trees it gets."""
    return tuple(sqlcache.parse(sql, read=parse_dialect(dialect)))


# Generator settings both render paths below must share: function names upper,
# never add quotes an identifier did not have, and no sqlglot line breaking --
# layout owns every newline.
_RENDER_OPTIONS = {"normalize_functions": "upper", "identify": False, "pretty": False}


def _upper_reference_options(node: exp.Expression, dialect: str = "") -> exp.Expression:
    """A copy of `node` with the actions of every `REFERENCES` (`ON delete CASCADE`), the
    option words of every `FOR XML` / `FOR JSON` (`path`, `type`) and the keyword values
    (`ENCODE az64`, `USING delta`, `OUTPUT inserted.id`: `sqlalign.keywordvalues`) in upper
    case: sqlglot keeps them as written, but they are all keywords."""
    found = keywordvalues.values(node, dialect)
    if not found and not any(isinstance(child, exp.ForClause)
                             or (isinstance(child, exp.Reference) and child.args.get("options"))
                             for child in node.walk()):
        return node
    copy = node.copy()
    for clause in copy.find_all(exp.ForClause):
        for word in clause.find_all(exp.Var):
            word.set("this", word.name.upper())
    for child in copy.find_all(exp.Reference):
        options = child.args.get("options")
        if options:
            child.set("options", [o.upper() if isinstance(o, str) else o for o in options])
    if found:
        chosen = {id(n) for n in found}
        for old, new in zip(node.walk(), copy.walk(), strict=True):
            if id(old) in chosen:
                new.set("this", old.this.upper())
    return copy


def render_expr(node: exp.Expression, dialect: str) -> str:
    """Render an inline expression with house casing; layout does NOT re-wrap this."""
    node = _upper_reference_options(dateparts.upper_units(node, dialect), dialect.lower())
    house = _HOUSE_GENERATORS.get(dialect.lower())
    if house is not None:
        dialect_cls, generator_cls = house
        generator = generator_cls(dialect=dialect_cls(), **_RENDER_OPTIONS)
        return generator.generate(node, copy=True)

    # Any dialect without a house Generator (none ship today) still renders,
    # just without the cast/decimal/neq house rules.
    return node.sql(dialect=dialect, **_RENDER_OPTIONS)
