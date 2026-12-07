# Dialects

sqlalign parses and prints five dialects. Pick one with `--dialect`:

```sh
sqlalign query.sql                      # postgres (the default)
sqlalign --dialect redshift ddl.sql
sqlalign --dialect snowflake model.sql
sqlalign --dialect databricks notebook.sql
sqlalign --dialect tsql report.sql
```

| Dialect | Flag | Covers |
|---|---|---|
| Postgres | `--dialect postgres` (default) | Postgres SQL, including `$$`-quoted plpgsql function and procedure bodies |
| Redshift | `--dialect redshift` | Redshift SQL: `ENCODE`, `DISTSTYLE`/`DISTKEY`/`SORTKEY`, `LISTAGG … WITHIN GROUP`, plpgsql stored procedures |
| Snowflake | `--dialect snowflake` | Snowflake SQL: `QUALIFY`, `//` comments, `$$` strings, `MERGE`, `DATEADD`, `CREATE OR REPLACE` |
| Databricks | `--dialect databricks` | Databricks SQL: backticks, `"..."` strings, `USING delta`/`PARTITIONED BY`/`TBLPROPERTIES`, `GROUP BY ALL`, `MERGE … UPDATE SET *` |
| SQL Server | `--dialect tsql` | T-SQL: `TOP`, `[bracketed]` identifiers, `@variables`, `AS BEGIN … END` procedures, `GO` batches |

Three things to know before you read the per-dialect sections:

**The dialect can be declared in the config, or given as a flag.** `--dialect`
wins for a one-off run; `dialect` in `.sqlalign.toml` is what a repository
commits. If a repository holds SQL for more than one engine, put a config beside
each tree rather than running once per directory — see below.

**There is no dialect auto-detection.** sqlalign will not sniff your file, and
naming the wrong dialect is not covered by the safety guarantee — that guarantee
is scoped to the dialect you asked for, and the layout handlers emit *that*
dialect's keywords. Name the engine the file will run on.

**Declare it once, in the config.** Guessing and declaring are different acts:

```toml
# redshift-warehouse/.sqlalign.toml
dialect = "redshift"
```

The dialect is then resolved per file, from the config nearest it — so one
command, one editor action or one pre-commit hook can span a Postgres repository
and a Redshift one and be right in both, without anyone choosing correctly each
time. `--dialect` still overrides it for a one-off run, and an unknown value is
refused rather than attempted, exactly as the flag is.

That is not sniffing. It is the author naming the engine in a file their team
reviews, which is more explicit than a flag typed into an editor's tool settings
and never looked at again.

**A dialect outside these five is refused, not attempted.** The CLI rejects the
argument outright:

```console
$ sqlalign --dialect mysql q.sql
sqlalign: error: argument --dialect: invalid choice: 'mysql' (choose from databricks, postgres, redshift, snowflake, tsql)
```

and the Python API raises rather than producing output:

```console
ValueError: unsupported dialect 'oracle'; sqlalign supports databricks, postgres, redshift, snowflake, tsql
```

The reason that refusal is loud, rather than a best-effort attempt, is the
subject of the last section on this page.

## Postgres

The default, and the dialect the style was designed against. Twenty-four of the
thirty-three golden fixtures are Postgres: selects, joins, `WHERE` with
`AND`/`OR`/`IN`/`BETWEEN`/`LIKE`, aggregates, CTEs, subqueries, `CASE`, window
functions, set operations, `INSERT`/`UPDATE`/`DELETE`/`MERGE`, nested expressions
and comments, `CREATE TABLE`, CTAS, views and materialized views, `CREATE
FUNCTION` and `CREATE PROCEDURE`, `TRUNCATE`, `CREATE INDEX`, `GRANT` and `REVOKE`.

```console
$ sqlalign --stdout query.sql
SELECT cust.customer_id
     , cust.email
     , ord.order_id
     , ord.total
     , line_items.product_id
     , line_items.quantity
     , addr.city
FROM customers               cust
INNER JOIN orders            ord        ON ord.customer_id     = cust.customer_id
LEFT JOIN order_line_items   line_items ON line_items.order_id = ord.order_id
LEFT JOIN shipping_addresses addr       ON addr.order_id       = ord.order_id
                                       AND addr.address_type   = 'shipping'
WHERE ord.order_date >= '2026-07-01'
  AND cust.segment    = 'enterprise';
```

Both cast forms survive as written, at every nesting depth — sqlalign will not
unify them for you:

```console
$ sqlalign --stdout casts.sql
SELECT x::NUMERIC      AS v
     , CAST(y AS DATE) AS d
FROM t;
```

Redshift behaves identically here. T-SQL does not, because it has no `::`
operator at all — see below.

### Dollar-quoted bodies

A `$$ … $$` plpgsql body is parsed and formatted with the same engine as
top-level SQL, not treated as an opaque string:

```console
$ sqlalign --stdout function.sql
CREATE OR REPLACE FUNCTION get_customer_ltv(p_customer_id INT)
RETURNS NUMERIC
LANGUAGE plpgsql
AS $$

DECLARE v_ltv NUMERIC;

BEGIN

SELECT SUM(total) INTO v_ltv
FROM orders
WHERE customer_id = p_customer_id
  AND status      = 'complete';

IF v_ltv IS NULL
  THEN v_ltv := 0;
END IF;

RETURN v_ltv;

END;
$$;
```

`--no-format-bodies` leaves every `$$` body byte-identical if you would rather it
did not.

A body is laid out statement by statement, each one through the same checks as a
statement at top level. One the engine cannot lay out (a comment inside it, a
construct without a layout) stays exactly as written and is reported by name, and
the rest of the procedure still formats. `IF` takes any number of statements per
branch, `ELSIF` arms and nested `BEGIN ... END` blocks; a branch of one
single-line statement stays on its `THEN` line, and any other puts `THEN` alone
with its statements one level in:

```sql
IF x > 1
  THEN
    DELETE FROM a.t;

    INSERT INTO a.t
    SELECT 1;
ELSIF x > 0
  THEN RAISE NOTICE 'b';
  ELSE RAISE NOTICE 'c';
END IF;
```

A structure the layout does not read — `FOR` and `WHILE` loops, a labelled block,
a `CASE` statement — declines the procedure by name.

`LANGUAGE sql` bodies format too. They are a bare statement list rather than a
DECLARE/BEGIN/END block, so they get their own branch — but each statement goes
through the same renderer a plpgsql body's statements do, so the two cannot
drift apart. A body in a language that is not SQL at all (`plpythonu`,
`plperl`) is declined at the header.

### What Postgres declines

Anything without a layout handler passes through byte-identical with a warning.
`PIVOT` is a current example:

```console
$ sqlalign --stdout declines.sql
sqlalign: declines.sql: line 1: unsupported construct (PIVOT: this dialect has no such syntax), passed through: select * from t pivot (sum(x) for y in (
select * from t pivot (sum(x) for y in (1, 2)) p;
INSERT INTO staging
VALUES (1, 2);

INSERT INTO staging (a)
SELECT a
FROM source;
```

`PIVOT`/`UNPIVOT` declines **under Postgres only**, and not because it is hard:
Postgres has no such syntax. sqlglot's Postgres generator drops the clause
silently — `SELECT * FROM t PIVOT(...)` comes back as `SELECT * FROM t`, the
whole thing gone — so declining is the only safe answer, and the re-parse guard
is what noticed. Under `--dialect redshift` and `--dialect tsql`, which do have
it, `PIVOT` formats:

```sql
SELECT *
FROM (SELECT a
           , b
           , c
      FROM src
     ) s PIVOT(AVG(c) FOR b IN (1, 2)) AS p;
```

The check renders the node and looks at what comes out, rather than consulting a
list of dialects — so if sqlglot ever grows Postgres support, this stops
declining on its own.

Run `sqlalign --report --check` over your own SQL rather than trusting this
list — it counts what actually declined, ranked, so you can see whether any of
it matters to you. `--check` is what keeps it a survey: `--report` adds output
without changing the mode, so on its own it would rewrite the files it counted.

The legacy comma join — `FROM a, b` — formats, and is worth a note because it
was once declined. It parses as a join with no condition, exactly like
`CROSS JOIN` does, and rebuilding it through the join keyword would emit
`FROM a JOIN b`, which Postgres rejects: a bare `JOIN` requires a condition.
The re-parse check cannot catch that either, because sqlglot reads its own
lenient output back without complaint. The option that was missed is the
obvious one — emit the comma, which is both valid and what the author wrote:

```sql
SELECT 1
FROM a x
   , b y
WHERE x.id = y.id;
```

## Redshift

Use `--dialect redshift` for Redshift DDL in particular — the column encodings
and table attributes get their own aligned columns and clause lines:

```console
$ sqlalign --stdout --dialect redshift fact_orders.sql
CREATE TABLE fact_orders (
    order_id    BIGINT NOT NULL
  , customer_id BIGINT NOT NULL ENCODE az64
  , order_date  DATE   NOT NULL ENCODE az64
  , total       NUMERIC(12, 2)  ENCODE az64
  , channel     VARCHAR(32)     ENCODE lzo
)
DISTSTYLE KEY DISTKEY (customer_id)
COMPOUND SORTKEY (order_date, customer_id);
```

Two details worth noting in that output. The `ENCODE` keyword is uppercased but
its *value* is passed through as written — `az64` stays `az64`, and `AZ64` would
stay `AZ64`. And the constraint alignment is per kind: the `NOT NULL` column pads
over only the lines that carry `NOT NULL`, and the `ENCODE` column pads over only
the lines that carry `ENCODE`, so a row with no nullability constraint does not
drag the encoding column right.

Type names print as you wrote them, as they do under every dialect: `int`
stays `INT` although sqlglot's Redshift generator prints `INTEGER`, and
`decimal` stays `DECIMAL`. `--decimal-style NUMERIC` or `DECIMAL` makes the
`DECIMAL`/`NUMERIC` pair uniform if you want one spelling.

`LISTAGG(…) WITHIN GROUP (ORDER BY …)` formats, with a space before the keyword's
paren, the same family as `OVER (`:

```console
$ sqlalign --stdout --dialect redshift listagg.sql
SELECT customer_id
     , LISTAGG(channel, ',') WITHIN GROUP (ORDER BY channel) AS channels
FROM orders
GROUP BY customer_id;
```

Redshift stored procedures use the same `$$` body machinery as Postgres:

```console
$ sqlalign --stdout --dialect redshift proc.sql
CREATE OR REPLACE PROCEDURE refresh_totals()
LANGUAGE plpgsql
AS $$

DECLARE v_rows INT;

BEGIN

DELETE FROM daily_totals
WHERE report_date = CURRENT_DATE;

INSERT INTO daily_totals
SELECT order_date
     , SUM(total)
FROM orders
WHERE order_date = CURRENT_DATE
GROUP BY order_date;

END;
$$;
```

### `TEXT` stays `TEXT`

Redshift `TEXT` is an alias for `VARCHAR(256)`. sqlglot's Redshift generator
prints it as `VARCHAR(MAX)`, which is `VARCHAR(65535)`: a different column
width. sqlalign prints type names as you wrote them, so the width stays yours:

```console
$ sqlalign --stdout --dialect redshift table.sql
CREATE TABLE t (
    a TEXT NOT NULL
  , b INT
);
```

Before 1.4 this statement passed through unformatted: the rewrite was caught,
because `TEXT` and `VARCHAR(MAX)` parse to different nodes, but it could not be
avoided.

### Other Redshift declines

| Construct | What happens |
|---|---|
| `UNLOAD ('…') TO 's3://…'` | left as written and counted as verbatim: sqlglot cannot parse it |
| Python/Perl UDFs (`LANGUAGE plpythonu`) | `unsupported construct, passed through` — the body is not SQL |
| `TEXT` in a type position | `formatting would change semantics (a sqlalign bug, please report), passed through unformatted` |

## Snowflake

Use `--dialect snowflake`. `QUALIFY` gets a clause line of its own, after
`WHERE`, as Snowflake evaluates it:

```console
$ sqlalign --stdout --dialect snowflake top_order.sql
SELECT o.order_id
     , c.name
     , o.total
FROM orders         o
LEFT JOIN customers c ON c.id = o.customer_id
WHERE o.status IN ('open', 'paid')
  AND o.total   > 100
QUALIFY ROW_NUMBER() OVER (PARTITION BY c.id ORDER BY o.total DESC) = 1;
```

`//` is a line comment, the same as `--`, and `$$...$$` is a string, kept in
the quotes you wrote. A `$$` string is never laid out as a body, and keyword
casing does not reach inside it:

```console
$ sqlalign --stdout --dialect snowflake events.sql
CREATE TABLE IF NOT EXISTS events (
    id         NUMBER(38, 0) NOT NULL
  , payload    VARIANT
  , note       VARCHAR(200)  DEFAULT $$n/a$$
  , created_at TIMESTAMP_NTZ DEFAULT CURRENT_TIMESTAMP()
);

SELECT id // the key
     , note
     , payload
FROM events
WHERE created_at > DATEADD(HOUR, -1, CURRENT_TIMESTAMP)
  AND note   RLIKE '^[a-z]+$';
```

`CURRENT_DATE` and `CURRENT_TIMESTAMP` keep or drop their `()` as written, a
bare `NUMERIC` stays bare (sqlglot would add Snowflake's default `(38, 0)`),
and `DATE_TRUNC('month', …)` keeps the unit's case.

### What Snowflake declines

Each of these is left as written, cased only or untouched, never rewritten:

- **A statement that writes both `TOP` and `LIMIT`:** cased only. Each alone
  is laid out as written, as are `MINUS`, `OFFSET … ROWS FETCH NEXT …` and
  `x NOT IN (subquery)` (which sqlglot reads as `x <> ALL (…)`).
- **Semi-structured paths (`payload:user.name::string`) with `LATERAL FLATTEN`:**
  passed through. sqlglot cannot round-trip them yet.
- **`CREATE … CLONE` and `CREATE TRANSIENT TABLE`:** passed through.

## Databricks

Use `--dialect databricks`. Backtick names and `"..."` strings are kept as
written, and the table attributes of a Delta table take a line each, in the
order you wrote them:

```console
$ sqlalign --stdout --dialect databricks events.sql
CREATE TABLE IF NOT EXISTS events (
    id         BIGINT NOT NULL
  , payload    STRING
  , note       STRING COMMENT "free text"
  , created_at TIMESTAMP
)
USING delta
PARTITIONED BY (created_at)
TBLPROPERTIES ('delta.appendOnly'='true');
```

`DATE_SUB` stays `DATE_SUB`, `INTERVAL 1 HOUR` keeps its unquoted number,
`RLIKE` stays `RLIKE`, and `CURRENT_DATE()` and `CURRENT_TIMESTAMP()` keep their
parentheses:

```console
$ sqlalign --stdout --dialect databricks recent.sql
WITH events AS (
  SELECT `user id`              AS user_id
       , CAST(event_ts AS DATE) AS d
  FROM main.app.events
  WHERE event_ts >= DATE_SUB(CURRENT_DATE(), 30)
)

SELECT d
     , COUNT(DISTINCT user_id) AS users
FROM events
GROUP BY ALL
HAVING COUNT(*) > 10
ORDER BY d;

SELECT o.order_id
     , c.name
     , o.total
FROM orders         o
LEFT JOIN customers c ON c.id = o.customer_id
WHERE o.created_at > CURRENT_TIMESTAMP() - INTERVAL 1 HOUR
  AND o.status RLIKE '^(open|paid)$'
QUALIFY ROW_NUMBER() OVER (PARTITION BY c.id ORDER BY o.total DESC) = 1;
```

`LATERAL VIEW` rows take a line each after the `FROM` block, and `INSERT
OVERWRITE TABLE t PARTITION (…)` is laid out like `INSERT INTO`. `CREATE
FUNCTION` puts `RETURNS`, `COMMENT` and `LANGUAGE` on lines of their own; a
Python `$$ … $$` body is copied byte for byte, and keyword casing does not
reach inside it.

### What Databricks declines

Each of these is left as written, cased only or untouched, never rewritten:

- **`NOT RLIKE` and `named_struct`/`array`/`map` literals:** cased only.
- **`OPTIMIZE … ZORDER BY`, a comment on a `LATERAL VIEW` line:** passed
  through.
- **`CREATE TABLE … OPTIONS (...)`, `STORED AS`, two `TBLPROPERTIES` clauses:**
  passed through or cased only.
- **A function clause other than `RETURNS`, `COMMENT` and `LANGUAGE`**
  (`DETERMINISTIC`, …), or a Python body with an apostrophe in it (sqlglot
  cannot tokenize it): passed through.

## SQL Server (T-SQL)

`--dialect tsql` covers ordinary queries and DDL, plus three T-SQL specifics:
`TOP` with bracketed identifiers, `AS BEGIN … END` procedures, and `GO` batches.
It is the narrowest of the five — the declines below are longer than
the other dialects' for that reason.

### `TOP` and bracketed identifiers

`TOP n` rides the `SELECT` line; continuation commas keep their usual column, and
`[bracketed]` identifiers are preserved verbatim like every other identifier:

```console
$ sqlalign --stdout --dialect tsql orders.sql
SELECT TOP 10 [Order Id]
     , cust.[Full Name]
     , ord.total
FROM [Sales Orders]  ord
INNER JOIN customers cust ON cust.id = ord.customer_id
WHERE ord.status = 'complete'
  AND ord.total  > 100
ORDER BY ord.total DESC;
```

The statement splitter understands brackets, so a semicolon inside one
(`[my;col]`) does not cut the statement in half, and `]]` escapes a literal
bracket.

`TOP` is worth calling out because it is where the T-SQL support began. sqlglot
parses `TOP n` into the same `Limit` node Postgres uses, so a dialect-agnostic
layout handler emitted `LIMIT n` — valid SQL to sqlglot, rejected by SQL Server.
See [Adding a dialect](#adding-a-dialect-is-more-than-registering-a-parser)
below.

### `CREATE TABLE`

```console
$ sqlalign --stdout --dialect tsql daily_revenue.sql
CREATE TABLE daily_revenue (
    report_id   INT          NOT NULL
  , report_date DATE         NOT NULL
  , channel     NVARCHAR(50) NOT NULL
  , revenue     DECIMAL(12, 2)
  , PRIMARY KEY (report_id)
);
```

Type names keep the spelling you wrote (`INT`, `DECIMAL`), though sqlglot's
T-SQL generator would print `INTEGER` and `NUMERIC`; see [Type names keep your
spelling](#type-names-keep-your-spelling) below for why that matters more under
T-SQL than anywhere else.

### `BEGIN`/`END` procedures

sqlglot has no grammar for most of a procedure body (`IF` / `ELSE`, `TRY` /
`CATCH`, `WHILE`, a body with no `BEGIN`), so sqlalign does not parse the
procedure whole. The header is read as a tree; the body is cut into statements
the way a script is (with or without `;`), and each statement goes through the
same engine, and the same safety checks, as a statement at the top level:

```console
$ sqlalign --stdout --dialect tsql refresh_daily.sql
CREATE PROCEDURE refresh_daily @target DATE AS
BEGIN
  DELETE FROM daily_revenue
  WHERE report_date = @target;

  INSERT INTO daily_revenue (report_date, channel, revenue)
  SELECT order_date
       , channel
       , SUM(total)
  FROM orders
  WHERE order_date = @target
  GROUP BY order_date
         , channel;
END
```

The layout follows what you wrote:

- `AS` stays where it was. `WITH EXECUTE AS ...` and `WITH RECOMPILE` take a line
  of their own before it.
- `PROC` stays `PROC`, `PROCEDURE` stays `PROCEDURE`, and `CREATE OR ALTER` is
  kept.
- `BEGIN` and `END` are lines of their own with the body one level in. A body
  with no `BEGIN` gains none, and neither does the `END` gain a `;`: it keeps the
  terminator you gave it. `BEGIN TRY` / `END TRY` and `BEGIN CATCH` / `END CATCH`
  are blocks like any other.
- `IF`, `ELSE IF`, `ELSE` and `WHILE` are lines of their own. A one-statement
  body sits one level under them; a `BEGIN` block under one starts on its own
  line at the same level. A condition is kept as written, with `AND`, `OR`,
  `NOT`, `IS`, `NULL`, `IN`, `EXISTS`, `LIKE` and `BETWEEN` cased (a condition
  holding a subquery is left exactly as written).
- A comment after `AS`, between statements, before an `ELSE` or at the end of a
  `BEGIN` / `END` line stays where it is.
- A blank line separates a multi-line statement from its neighbour; two
  one-line statements stay together, and a blank line you wrote stays.
- `SET NOCOUNT ON` and the other `SET <option> ON|OFF` statements are cased
  whole.

A body statement sqlalign cannot lay out (`PRINT`, a cursor, a statement
sqlglot cannot parse) stays exactly as you wrote it, inside a body that is
otherwise formatted, and `--report` counts it as a decline under its own name.
`EXEC` and `WAITFOR` stay as written too, but by decision: they are counted as
verbatim, not as declines. A
body whose structure cannot be read (an `END` with no `BEGIN`, an `IF` with no
statement under it, a comment inside the header) declines the whole procedure,
byte for byte, and says which.

Under a Postgres `$$` body the layout is unchanged: statements at column 1,
separated by blank lines.

### `GO` batches

`GO` is a client directive, not SQL. sqlglot cannot parse it, and worse, it
swallows the following statement into the `GO` as a string literal. sqlalign
splits the file at `GO` lines before anything is parsed, formats each batch
independently, and passes the `GO` line through verbatim:

```console
$ sqlalign --stdout --dialect tsql batches.sql
TRUNCATE TABLE staging;
GO
INSERT INTO staging (a, b)
SELECT a
     , b
FROM source
WHERE a IS NOT NULL;
GO
```

The safety check is batch-aware too: it compares each batch's AST separately and
compares the separators themselves, so a dropped or added `GO` is still caught.
`GO 5` (with a repeat count) is recognised. A `GO` line inside a string literal
or a block comment (an SQL Agent job step, dynamic SQL) is part of that literal,
not a separator.

A `CREATE PROCEDURE`, `FUNCTION` or `TRIGGER` runs to the end of its batch, as
SQL Server reads it: everything up to the next `GO` is the routine, whatever
`;`, `END` or `END TRY` comes first.

### Type names keep your spelling

sqlglot collapses several T-SQL types to one node **at parse time**, and its
generator prints its own choice. Some of those pairs are not synonyms:

| You wrote | sqlglot's own spelling | Difference |
|---|---|---|
| `REAL` | `FLOAT` | `REAL` is `FLOAT(24)`, `FLOAT` is `FLOAT(53)`: widened precision |
| `NTEXT` | `VARCHAR(MAX)` | `NTEXT` is Unicode, the other is not |
| `timestamp` | `ROWVERSION` | the same type under its newer name |
| `int` | `INTEGER` | a synonym, but not what you wrote |

The AST safety net cannot see any of these: the distinction is gone before the
tree exists, so both sides of the comparison collapse the same way. sqlalign
therefore prints every type name as the statement spelled it, cased like a
keyword:

```console
$ sqlalign --stdout --dialect tsql types.sql
CREATE TABLE t (
    a REAL NOT NULL
  , b INT
);

SELECT CAST(x AS NTEXT)
FROM t;
```

A statement that spells one type two ways (`real` and `float` together) cannot
match each spelling to its node, so the token census sees the respelling and the
statement is cased from its source instead of laid out. It never comes out with
one spelling swapped for the other.

### Other T-SQL declines

| Construct | Example |
|---|---|
| `IF`/`WHILE` inside a procedure body | sqlglot does not parse it — part of the body comes back as raw text, and an `IF … ELSE` is indistinguishable from an `IF` without one, so laying out the tree would drop the ELSE |
| `TRY`/`CATCH` blocks | `create procedure q as begin begin try … end try begin catch … end catch end` |

All of these pass through byte-identical with a warning and exit code `0`.
Procedure bodies containing only DML and `SELECT` format; a body containing
control flow declines as a whole.

## Adding a dialect is more than registering a parser

`SUPPORTED_DIALECTS` is a whitelist of five, and it is not the list of dialects
sqlglot can parse — sqlglot parses many more. It is the list whose *emitted
keywords* have been audited against a real engine.

The distinction is not theoretical. It shipped once. The chain:

1. sqlglot parses T-SQL `SELECT TOP 10 id FROM users` into the same `Limit` node
   it uses for Postgres `LIMIT 10`.
2. The layout handler emitted its hard-coded `LIMIT` keyword. Handlers are
   dialect-agnostic, which is true for Postgres and Redshift — they share the
   syntax — and false for SQL Server.
3. sqlglot then parsed that `LIMIT` back *as T-SQL*, because its grammar accepts
   it, so `ast_equal` compared the two trees **equal** and reported nothing.

Valid SQL in, SQL Server rejects the output, no warning. Two of the twenty-six
keywords the handlers emit diverge for T-SQL (`LIMIT` and `OFFSET`); finding that
out required going through them.

The lesson generalises, and it is the one real limit on sqlalign's guarantee:
**the AST safety net cannot detect dialect-invalid output.** The round trip never
leaves sqlglot's permissive grammar, so a keyword that is valid to sqlglot and
invalid to your engine is invisible to the comparison. "sqlalign cannot change
what your SQL means" holds *within* a verified dialect.

That is why `format_sql` raises for an unlisted dialect instead of doing its best.
A passthrough would be the wrong response — an unsupported dialect is a caller
error, not an unmodelled statement, so it fails where you can see it rather than
silently mid-file.

If you want a sixth dialect, the work is: audit every keyword the layout
handlers emit against that engine's grammar, hunt for parse-time collapses whose
two spellings are not synonyms (the `REAL`/`NTEXT` class), and add byte-exact
golden fixtures pinning the result. Registering the parser is the easy part.

## See also

- [Configuration](configuration.md) — the config keys, and why `dialect` is not one
- [Command-line reference](cli.md) — every flag and the exit codes
- [Architecture](architecture.md) — the safety model and the decline contract in full
- [FAQ](faq.md) — why a statement did not get formatted, and what to do about it
