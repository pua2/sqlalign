import contextvars
import itertools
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
from sqlglot.tokens import TokenType

from sqlalign import builtins, sqlcache
from sqlalign.style import HOUSE, Style
from sqlalign.written import EQ_ALIAS, WrittenGenerator, WrittenParser, typed_literal_sql
from sqlalign.written import neq_operator as neq_stamp

# The ambient render style. `render_expr` is called from ~57 sites across every
# layout handler, all of which care only about LAYOUT knobs (width), so the two
# pure OUTPUT-SPELLING knobs (neq_style, decimal_style) are read from here rather
# than threaded through every handler signature. `format_sql` sets it once per
# call; nesting and recursion are safe because the token is reset on exit.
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
    """How `node` spells not-equal: `Style.neq_style`, or under "preserve" the
    operator the parser stamped on it. A node without a stamp (a comparison the
    parser wrapped) takes the statement's one spelling, else `!=`, and the token
    guard falls a statement that guessed wrong back to cased."""
    style = active_style().neq_style
    if style != "preserve":
        return style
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
        return f"{self.sql(expression, 'this')}::{self.sql(expression, 'to')}"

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
        # DECIMAL and NUMERIC are exact synonyms in postgres/redshift. "preserve"
        # (the default) keeps the author's; NUMERIC or DECIMAL makes it uniform.
        target = active_style().decimal_style
        if target != "preserve":
            for name in ("DECIMAL", "NUMERIC"):
                if sql == name or sql.startswith(name + "("):
                    return target + sql[len(name):]
        return sql

    def anonymous_sql(self, expression: exp.Anonymous) -> str:
        """A call sqlglot has no node for: upper-cased only when it is a built-in.

        The stock generator upper-cases every unqualified name. A user-defined
        function (`fn_Split(...)`) is not the dialect's to respell, and on a
        case-sensitive collation the respelt name no longer resolves. A
        schema-qualified call is kept as written by `super()`.
        """
        name = expression.this
        if isinstance(name, str) and not is_builtin_function(name, self.DIALECT):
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
        # sqlglot erases the source `<>`/`!=` spelling at parse, so a form must be
        # chosen when printing: Style.neq_style (house: `!=`). conditions.py's
        # laid-out path reads the same knob, so both stay consistent.
        return self.binary(expression, neq_operator(expression))

    # Each negatable predicate and the word NOT goes after, as the layout prints
    # it in WHERE (`conditions.predicate_segs`).
    _NEGATED = ((exp.Is, " IS ", " IS NOT "), (exp.In, " IN ", " NOT IN "),
                (exp.Between, " BETWEEN ", " NOT BETWEEN "),
                (exp.Like, " LIKE ", " NOT LIKE "), (exp.ILike, " ILIKE ", " NOT ILIKE "))

    def not_sql(self, expression: exp.Not) -> str:
        """`x IS NOT NULL` and `x NOT IN (...)`, not `NOT x IS NULL`.

        sqlglot prints every negation as a NOT prefix, and Redshift and T-SQL
        parse `x IS NOT NULL` to that same tree, so a CASE condition or an index
        predicate the layout does not own came out `NOT x IS NULL`. This puts
        NOT where the layout puts it in WHERE. One exception, also the layout's:
        Postgres keeps `NOT x IS NULL` as its own tree, so there it is what the
        author wrote and is left alone.
        """
        from sqlalign.layout.conditions import _keeps_negated_is_apart

        inner = expression.this
        if isinstance(inner, exp.Is) and (
                inner.args.get("negate") or (isinstance(inner.expression, exp.Null)
                                             and _keeps_negated_is_apart(self.DIALECT))):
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
        """A FROM or JOIN table's alias per `Style.table_alias_style`.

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
            return " AS " if active_style().table_alias_style == "as" else " "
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
            written = _written_current_time(source_sql() or "", self.DIALECT)
            if written is not None:
                return written
        return original(self, expression) if original else self.function_fallback_sql(expression)
    return transform


class _HousePostgresGenerator(WrittenGenerator, _HouseCastMixin, Postgres.Generator):
    DIALECT = "postgres"
    TRANSFORMS: ClassVar[dict] = {
        **Postgres.Generator.TRANSFORMS,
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
        if expression.is_string and (raw := written_quoted(expression.this)):
            return raw
        return super().literal_sql(expression)

    def rawstring_sql(self, expression: exp.RawString) -> str:
        if raw := written_quoted(expression.this):
            return raw
        return super().rawstring_sql(expression)


class _HouseRedshiftGenerator(WrittenGenerator, _HouseQuotesMixin, _HouseCastMixin,
                              Redshift.Generator):
    DIALECT = "redshift"
    TRANSFORMS: ClassVar[dict] = {
        **Redshift.Generator.TRANSFORMS,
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
        exp.CurrentTimestamp: _current_time_as_written(Snowflake.Generator)}


class _HouseDatabricksGenerator(WrittenGenerator, _HouseCurrentDateMixin, _HouseQuotesMixin,
                                _HouseCastMixin, Databricks.Generator):
    DIALECT = "databricks"
    TRANSFORMS: ClassVar[dict] = {
        **Databricks.Generator.TRANSFORMS,
        exp.CurrentTimestamp: _current_time_as_written(Databricks.Generator)}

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
            for t in TSQL().tokenize(body) if t.token_type is TokenType.IDENTIFIER}


def _written_identifier(node: exp.Identifier) -> str | None:
    """The source text of the quoted identifier `node`, or None when it cannot be
    vouched for. The parser stamps each node with its token's span in the text it
    parsed, which is the statement less its leading trivia (`_split_prefix`). The
    text is used only when that exact span is one quoted-identifier token of the
    same text, written in `"` or `[` delimiters, whose unescaped name is the
    node's own; anything else falls back to sqlglot's output."""
    from sqlalign.formatter import _split_prefix  # lazy: breaks the import cycle

    sql = source_sql()
    start, end = node.meta.get("start"), node.meta.get("end")
    if sql is None or start is None or end is None:
        return None
    found = _identifier_tokens(_split_prefix(sql)[1]).get((start, end))
    if found is None or found[1] != node.name or found[0][0] not in '"[':
        return None
    return found[0]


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
        keyword that happens to be spelt the same (`KEY(1)` and `primary key`)."""
        token = self._curr
        node = super()._parse_function_call(*args, **kwargs)
        if isinstance(node, exp.Anonymous) and token is not None:
            node.meta["sqlalign_name_span"] = (token.start, token.end + 1)
        return node

    def _parse_types(self, *args, **kwargs):
        from sqlalign.spelling import type_spelling_at

        start = self._index
        node = super()._parse_types(*args, **kwargs)
        if isinstance(node, exp.DataType) and start < len(self._tokens):
            found = type_spelling_at(self.sql, self._tokens, start, self.DIALECT_NAME)
            # The spelling names the type its first token starts, which for
            # `int[]` is the element, not the ARRAY around it: stamp the node
            # of that kind, walking into the element types.
            target = node
            while found is not None and target is not None and target.this != found[0]:
                inner = target.expressions[0] if target.expressions else None
                target = inner if isinstance(inner, exp.DataType) else None
            if found is not None and target is not None:
                target.meta["sqlalign_written"] = found[1]
        return node


class _HousePostgresParser(_WrittenTypesMixin, Postgres.Parser):
    DIALECT_NAME = "postgres"
    FUNCTIONS: ClassVar[dict] = {**Postgres.Parser.FUNCTIONS, "DATE_TRUNC": _house_date_trunc}


class _HouseRedshiftParser(_WrittenTypesMixin, Redshift.Parser):
    DIALECT_NAME = "redshift"
    FUNCTIONS: ClassVar[dict] = {**Redshift.Parser.FUNCTIONS, "DATE_TRUNC": _house_date_trunc}


class _HouseSnowflakeParser(_WrittenTypesMixin, Snowflake.Parser):
    DIALECT_NAME = "snowflake"
    FUNCTIONS: ClassVar[dict] = {**Snowflake.Parser.FUNCTIONS, "DATE_TRUNC": _house_date_trunc}
    # The stock parser writes Snowflake's default `(38, 0)` into a bare
    # NUMERIC/DECIMAL, a parameter the author never wrote. The comparison
    # parses (stock) still add it to both sides.
    TYPE_CONVERTERS: ClassVar[dict] = {}


def _house_date_sub(args):
    """DATE_SUB(d, n) as a plain call. The stock parser builds
    `TsOrDsAdd(d, n * -1)`, which prints `DATE_ADD(d, n * -1)`. Layout parse
    only; the comparison parses still normalise both sides the stock way."""
    return exp.Anonymous(this="DATE_SUB", expressions=list(args))


class _HouseDatabricksParser(_WrittenTypesMixin, Databricks.Parser):
    DIALECT_NAME = "databricks"
    FUNCTIONS: ClassVar[dict] = {**Databricks.Parser.FUNCTIONS, "DATE_TRUNC": _house_date_trunc,
                                 "DATE_SUB": _house_date_sub}


class _HousePostgresParseDialect(Postgres):
    Parser = _HousePostgresParser


class _HouseSnowflakeParseDialect(Snowflake):
    Parser = _HouseSnowflakeParser


class _HouseDatabricksParseDialect(Databricks):
    Parser = _HouseDatabricksParser


class _HouseRedshiftParseDialect(Redshift):
    Parser = _HouseRedshiftParser


def _written_call(name: str):
    """A T-SQL function kept as the call the author wrote. sqlglot reads `SPACE(n)`
    as a node that prints `REPLICATE(' ', n)`, and `DATEDIFF` as one that swaps
    its arguments and wraps them in casts: neither re-parses to the tree it came
    from. Layout parse only; the comparison parses still read both sides the
    stock way."""
    return lambda args: exp.Anonymous(this=name, expressions=list(args))


def _is_string(node) -> bool:
    return isinstance(node, exp.Literal) and node.is_string


class _HouseTSQLParser(_WrittenTypesMixin, TSQL.Parser):
    DIALECT_NAME = "tsql"
    # sqlglot's registry holds every dialect's functions, so `Split(a, b)` parses
    # to its `Split` node and prints `SPLIT(...)`. Only Microsoft's own functions
    # keep a node; any other call is the author's function and stays a call by
    # name, which the generator prints as written (`is_builtin_function`).
    FUNCTIONS: ClassVar[dict] = {
        **{name: build for name, build in TSQL.Parser.FUNCTIONS.items() if name in builtins.TSQL},
        "SPACE": _written_call("SPACE"), "DATEDIFF": _written_call("DATEDIFF"),
        "DATEDIFF_BIG": _written_call("DATEDIFF_BIG")}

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


class _HouseTSQLParseDialect(TSQL):
    Parser = _HouseTSQLParser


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


# Generator settings both render paths below must share: function names upper,
# never add quotes an identifier did not have, and no sqlglot line breaking --
# layout owns every newline.
_RENDER_OPTIONS = {"normalize_functions": "upper", "identify": False, "pretty": False}


def render_expr(node: exp.Expression, dialect: str) -> str:
    """Render an inline expression with house casing; layout does NOT re-wrap this."""
    house = _HOUSE_GENERATORS.get(dialect.lower())
    if house is not None:
        dialect_cls, generator_cls = house
        generator = generator_cls(dialect=dialect_cls(), **_RENDER_OPTIONS)
        return generator.generate(node, copy=True)

    # Any dialect without a house Generator (none ship today) still renders,
    # just without the cast/decimal/neq house rules.
    return node.sql(dialect=dialect, **_RENDER_OPTIONS)
