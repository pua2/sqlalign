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
each tree rather than running once per directory (see below).

**There is no dialect auto-detection.** sqlalign will not sniff your file, and
naming the wrong dialect is not covered by the safety guarantee: that guarantee
is scoped to the dialect you asked for, and the layout handlers emit *that*
dialect's keywords. Name the engine the file will run on.

**Declare it once, in the config.** Guessing and declaring are different acts:

```toml
# redshift-warehouse/.sqlalign.toml
dialect = "redshift"
```

The dialect is then resolved per file, from the config nearest it, so one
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

The default, and the dialect the style was designed against. Thirty of the
forty-four golden fixtures are Postgres: selects, joins, `WHERE` with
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

Both cast forms survive as written, at every nesting depth, and sqlalign will not
unify them for you:

```console
$ sqlalign --stdout casts.sql
SELECT x::NUMERIC      AS v
     , CAST(y AS DATE) AS d
FROM t;
```

Redshift behaves identically here. T-SQL does not, because it has no `::`
operator at all (see below).

### Dollar-quoted bodies

A `$$ … $$` plpgsql body is parsed and formatted with the same engine as
top-level SQL, not treated as an opaque string:

```console
$ sqlalign --stdout function.sql
CREATE OR REPLACE FUNCTION get_customer_ltv(p_customer_id INT)
RETURNS NUMERIC
LANGUAGE plpgsql
AS $$
DECLARE
  v_ltv NUMERIC;
BEGIN
  SELECT SUM(total) INTO v_ltv
  FROM orders
  WHERE customer_id = p_customer_id
    AND status      = 'complete';
  IF v_ltv IS NULL THEN v_ltv := 0; END IF;
  RETURN v_ltv;
END;
$$;
```

Three rules keep a body as it was written. `LANGUAGE`, `STABLE` and the other
properties stay on the side of the body where you put them: after the closing
`$$` (`$$` newline `LANGUAGE plpgsql;`) or before `AS $$`. An `IF` you wrote on
one line (`IF x THEN y; END IF;`) with one arm, no `ELSE` and one single-line
statement stays on one line when it fits the width; written over several lines,
or with `ELSE`, it is laid out on three. And `body_indent` sets how far the
statements between `BEGIN` and `END` sit in (unset: one `indent_width`; nested
constructs step in by `indent_width`, 2 unless set, either way).

`--no-format-bodies` leaves every `$$` body byte-identical if you would rather it
did not.

A body is laid out statement by statement, each one through the same checks as a
statement at top level. One the engine cannot lay out (a comment in a position with no row, a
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

A `CASE` statement is laid out like an `IF`: each `WHEN` a step in, its statements a step further, `ELSE` as
a `WHEN`, `END CASE;` under the `CASE`, and `then_placement` says where `THEN` goes.

```sql
CASE x
  WHEN 1 THEN
    y := 1;
  WHEN 2, 3 THEN
    y := 2;
  ELSE
    y := 3;
END CASE;
```

A long `IF`, `ELSIF` or `WHEN` condition breaks before its `OR`s, or its `AND`s when it has no
`OR`, each part under the first one, and after them under `boolean_operator_position = "trailing"`.
A bracketed operator, the `AND` of a `BETWEEN` and a `CASE ... END` do not break it, a part too
long for its row stays one row (a known limit: it is not broken any deeper), and a condition with
a comment in it is kept as written.

```sql
IF aaaaaaaaaaaaaaaaaaaa = 1
   AND bbbbbbbbbbbbbbbbbbbbbbb = 2
   AND cccccccccccccccccccccccc = 3 THEN
```

A structure the layout does not read (a label before something other than a block or a loop, a
comment inside a `CASE`'s operand) declines the procedure by name.

`LANGUAGE sql` bodies format too. They are a bare statement list rather than a
DECLARE/BEGIN/END block, so they get their own branch, but each statement goes
through the same renderer a plpgsql body's statements do, so the two cannot
drift apart. A body in a language that is not SQL at all (`plpythonu`,
`plperl`) is declined at the header.

### Loops, `EXECUTE ... INTO` and `psql` commands

`FOR`, `FOREACH`, `WHILE` and a bare `LOOP` in a plpgsql body are laid out with the
header and `LOOP` on one row, the body a step in and `END LOOP;` under the header:

```sql
WHILE n > 1 LOOP
  n := n - 1;
END LOOP;
```

The query of a `FOR r IN SELECT ...` loop gets the layout a query has anywhere else, a step
under the `FOR`, with `LOOP` on a row of its own under it. `RETURN QUERY SELECT ...` and
`SELECT ... INTO a, b FROM ...` get it too, the query a step under `RETURN QUERY`, the `INTO`
targets exactly as written:

```sql
FOR r IN
  SELECT a
  FROM t
LOOP
  RETURN QUERY
    SELECT b
    FROM u
    WHERE u.a = r.a;
END LOOP;
```

A `<<label>>` goes on a row of its own above its block or loop (above `DECLARE` for a block that has
one), and the name after `END` or `END LOOP` stays as written. `EXECUTE '...' INTO n` is laid out like
any other body statement. A body with `body_indent` set keeps 1.7's look: the layouts of this
section are not applied to it. A `psql` command on
its own line (`\set ON_ERROR_STOP on`, `\c db`) is a statement of its own, kept as written.

### Kept as written

`CREATE ROLE`, `CREATE USER`, `CREATE GROUP`, `CREATE SCHEMA ... AUTHORIZATION` and
`ALTER TABLE ... APPEND FROM` have no layout. They are kept as written without a warning,
and are not counted as declines.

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
silently: `SELECT * FROM t PIVOT(...)` comes back as `SELECT * FROM t`, the
whole thing gone. So declining is the only safe answer, and the re-parse guard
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
list of dialects, so if sqlglot ever grows Postgres support, this stops
declining on its own.

Run `sqlalign --report --check` over your own SQL rather than trusting this
list. It counts what actually declined, ranked, so you can see whether any of
it matters to you. `--check` is what keeps it a survey: `--report` adds output
without changing the mode, so on its own it would rewrite the files it counted.

The legacy comma join (`FROM a, b`) formats, and is worth a note because it
was once declined. It parses as a join with no condition, exactly like
`CROSS JOIN` does, and rebuilding it through the join keyword would emit
`FROM a JOIN b`, which Postgres rejects: a bare `JOIN` requires a condition.
The re-parse check cannot catch that either, because sqlglot reads its own
lenient output back without complaint. The option that was missed is the
obvious one: emit the comma, which is both valid and what the author wrote:

```sql
SELECT 1
FROM a x
   , b y
WHERE x.id = y.id;
```

## Redshift

Use `--dialect redshift` for Redshift DDL in particular: the column encodings
and table attributes get their own aligned columns and clause lines:

```console
$ sqlalign --stdout --dialect redshift fact_orders.sql
CREATE TABLE fact_orders (
    order_id    BIGINT NOT NULL
  , customer_id BIGINT NOT NULL ENCODE AZ64
  , order_date  DATE   NOT NULL ENCODE AZ64
  , total       NUMERIC(12, 2)  ENCODE AZ64
  , channel     VARCHAR(32)     ENCODE LZO
)
DISTSTYLE KEY DISTKEY (customer_id)
COMPOUND SORTKEY (order_date, customer_id);
```

Two details worth noting in that output. The `ENCODE` keyword and its value are
cased as keywords (`az64` becomes `AZ64` under upper, `AZ64` becomes `az64` under lower),
as are `STORED AS`, `USING` and `OUTPUT inserted` values; a word that is not on the
dialect's own list keeps its case. And the constraint alignment is per kind: the `NOT NULL` column pads
over only the lines that carry `NOT NULL`, and the `ENCODE` column pads over only
the lines that carry `ENCODE`, so a row with no nullability constraint does not
drag the encoding column right.

Type names print as you wrote them, as they do under every dialect: `int`
stays `INT` although sqlglot's Redshift generator prints `INTEGER`, and
`decimal` stays `DECIMAL`, and `numeric` stays `NUMERIC`.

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
DECLARE
  v_rows INT;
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

### Redshift DDL and procedures

`EXTERNAL TABLE ... STORED AS ... LOCATION`, `IDENTITY(1, 1)` with `ENCODE`, and
`BACKUP` / `AUTO REFRESH` on a materialized view are laid out, the `YES` and `NO` as written.
A procedure with parameters written `name INOUT type` and `NONATOMIC` is laid out with the
modes in front of the names and `NONATOMIC` on its own line.

### Other Redshift declines

| Construct | What happens |
|---|---|
| `UNLOAD ('…') TO 's3://…'` | left as written and counted as verbatim: sqlglot cannot parse it |
| Python/Perl UDFs (`LANGUAGE plpythonu`) | `unsupported construct, passed through`: the body is not SQL |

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

### Paths, stages and binds

A semi-structured path, a stage reference and a bind are names, and they keep
their spelling under every case setting, found by where they stand and not by
how they are spelt (`v:Order` does not stop the `ORDER BY` beside it from
following `keyword_case`): `v:Name` is case-sensitive in Snowflake,
and `@Stage/Path` and `:Bind` are yours. The keywords and the built-in types
around them follow `keyword_case` and `type_case`:

```sql
select v:Name::string as n, v:a.B[0], v:"Quoted" from @Stage/Path where x = :Bind
```

becomes, under `keyword_case = "lower"`:

```sql
select v:Name::string as n
     , v:a.B[0]
     , v:"Quoted"
from @Stage/Path
where x = :Bind
```

A path is written back as you wrote it (`v : a . b` comes out `v:a.b`; sqlglot
would print `GET_PATH(v, 'a.b')`, which is a different spelling), and `?` and
`:1` binds and `$1` columns pass through. A name spelled like a keyword
(`v:Order`, `:Date`, `@stage/select`) is still a name, and a column index
(`v:a[i]`, `v:a[1 + 2]`) is laid out as the expression it is.

### What Snowflake declines

Each of these is left as written, cased only or untouched, never rewritten:

- **A statement that writes both `TOP` and `LIMIT`:** passed through. Each alone
  is laid out as written, as are `MINUS`, `OFFSET … ROWS FETCH NEXT …` and
  `x NOT IN (subquery)` (which sqlglot reads as `x <> ALL (…)`).
- **`JOIN LATERAL FLATTEN(...)` and `TABLE(FLATTEN(...))`:** the first is cased only,
  the second passed through. `LATERAL FLATTEN(...)` after a comma is laid out.
- **A cast to an array type in a path (`v:a::array[0]`):** passed through.
  sqlglot cannot round-trip it.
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
USING DELTA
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

- **`NOT RLIKE`:** cased only.
- **`OPTIMIZE … ZORDER BY`, a comment on a `LATERAL VIEW` line:** passed
  through.
- **`CREATE TABLE … OPTIONS (...)`, `STORED AS`, two `TBLPROPERTIES` clauses:**
  passed through or cased only.
- **A function clause other than `RETURNS`, `COMMENT` and `LANGUAGE`**
  (`DETERMINISTIC`, …), or a Python body with an apostrophe in it (sqlglot
  cannot tokenize it): passed through.

## Scripting bodies

Snowflake Scripting, Databricks SQL scripting and Postgres `DO $$` blocks are passed
through by default (a Databricks `BEGIN ... END` has each statement inside it laid out
at column 0, with the block's own lines left behind). `--format-script-bodies`
(`format_script_bodies = true`) lays them out the way a plpgsql `$$` body is laid out
([Dollar-quoted bodies](#dollar-quoted-bodies)): the statements `body_indent` (unset: one
`indent_width`) in from `BEGIN` and `END`, `body_blank_lines` between the elements, a
nested block one `indent_width` further, every SQL statement through the engine and each
word that is not SQL cased in your layout, under `keyword_case`. Letter case and layout
only. It is a setting of its own, off by default, so a file formatted without it comes
back as before; whether it should follow `format_dollar_bodies` is open.

```sql
-- Snowflake
CREATE OR REPLACE PROCEDURE p(x INT)
RETURNS INT
LANGUAGE SQL
AS $$
DECLARE
  total INT DEFAULT 0;
BEGIN
  IF (x > 1) THEN
    INSERT INTO t
    VALUES (1);
  ELSEIF (x = 0) THEN
    LET y := 2;
  END IF;
  FOR i IN 1 TO x DO
    total := total + i;
  END FOR;
  RETURN total;
END;
$$;
```

| Construct | Dialect | Laid out | Stays as written |
|---|---|---|---|
| `CREATE PROCEDURE ... AS $$ ... $$` | Snowflake | the body, in `LANGUAGE SQL` (or none named) | the header (its keywords cased); a JavaScript, Python, Java or Scala body |
| `EXECUTE IMMEDIATE $$ ... $$` | Snowflake | a body that opens with `DECLARE` or `BEGIN` | a single statement; a `USING` clause |
| `BEGIN ... END` | Databricks | a compound statement at the top of a script | one with a label (`lbl: BEGIN`) |
| `CREATE PROCEDURE ... BEGIN ... END` | Databricks | the body, in `LANGUAGE SQL` (or none named) | the header (its keywords cased) |
| `DO [LANGUAGE plpgsql] $$ ... $$` | Postgres | the body | another language |

`IF`, `ELSEIF`, `CASE`, `FOR ... DO`, `WHILE ... DO`, `LOOP`, nested `BEGIN ... END`, `EXCEPTION`
handlers, `LET`, `SET` and `DECLARE` are read; `LET x CURSOR FOR ...`, `REPEAT ... UNTIL`,
`DECLARE ... HANDLER`, a labelled block and a comment in a position with no row decline the
statement, which stays exactly as written and is named in the warning. Redshift and T-SQL
have no such construct (a T-SQL `BEGIN ... END` is [laid out already](#begin-end-procedures)),
so the setting changes nothing there.

## SQL Server (T-SQL)

`--dialect tsql` covers ordinary queries and DDL, plus three T-SQL specifics:
`TOP` with bracketed identifiers, `AS BEGIN … END` routines (procedures, functions
and triggers), and `GO` batches.
It is the narrowest of the five, which is why the declines below are longer than
the other dialects'.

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
layout handler emitted `LIMIT n`, valid SQL to sqlglot but rejected by SQL Server.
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
- A comment after `AS`, between statements, before an `ELSE`, before the
  statement of an `IF`, `ELSE` or `WHILE`, or at the end of a `BEGIN` / `END`
  line stays where it is.
- A function written without `AS` gains none. An empty statement (`;`) keeps a
  row of its own, and several in a row share one.
- A routine is read to the next `GO`, also when the statement before it has no
  `;`, and it ends before the head of a routine that follows it with no `GO`.
- Blank lines in a body follow one rule. A blank line goes between two
  statements when either is multi-line, and between a multi-line statement and
  a following `IF` or `WHILE`; an `IF` or `WHILE` is multi-line, so a statement,
  `IF` or `WHILE` after one has a blank line before it (unless it ends in a
  `BEGIN ... END`); two one-line statements
  stay together, a one-line statement stays against the `IF` after it, a label
  stays with the statement after it, and a blank line you wrote stays (as one).
  A block (`BEGIN ... END`, `TRY` / `CATCH`) gets no blank line it was not
  written with.
- Indentation uses spaces unless `indent_style` is `tabs`: `body_indent` columns per level (default `indent_width`, 2), and a
  leading tab on a line of a statement kept as written, whether it moves with the body or stays where it was, becomes that many spaces (`indent_width` of them under `indent_style = "tabs"`),
  so a body written with tabs does not end up mixing the two. A tab inside a
  string or a comment is never touched.
- `SET NOCOUNT ON` and the other `SET <option> ON|OFF` statements are cased
  whole.

A body statement sqlalign cannot lay out (a cursor, a statement sqlglot cannot
parse) stays exactly as you wrote it, inside a body that is otherwise formatted,
and `--report` counts it as a decline under its own name. `PRINT`, `RAISERROR`,
`THROW`, `SAVE TRAN`, `DENY`, `EXEC` and `WAITFOR` stay as written too, but by
decision: they are counted as verbatim, not as declines. A
body whose structure cannot be read (an `END` with no `BEGIN`, an `IF` with no
statement under it) declines the whole procedure, byte for byte, and says which. A
comment in the header keeps the header as written and the body is still formatted;
a block comment after a statement (`SELECT b FROM u /* tail */`,
`CHECKPOINT /* flush */`) stays on that statement's row.

### Functions and triggers

`CREATE [OR ALTER] FUNCTION` and `ALTER FUNCTION` go through the same path as a
procedure: scalar (`RETURNS int`), inline (`RETURNS TABLE AS RETURN (...)`) and
multi-statement (`RETURNS @r TABLE (...)`). The header is laid out with
`RETURNS ...` and each `WITH ...` clause (`SCHEMABINDING`, `EXECUTE AS`) on a line of
its own, the parameters one to a row past the width, and the body is cut and formatted
as a procedure's is. The query of an inline function is laid out inside `RETURN (` ... `)`
like a derived table (one that holds a comment, or a bare `RETURN SELECT ...`, stays as written
after its `RETURN`). A
`CREATE [OR ALTER] TRIGGER` keeps its header (`ON t AFTER INSERT, UPDATE`) as you wrote
it, cased only in the keywords that open it, and its body is laid out as a procedure's.

### Script-level `IF`, `WHILE` and `BEGIN`

Outside a routine, in a plain script, an `IF`, `ELSE`, `WHILE`, `BEGIN ... END` and
`BEGIN TRY` / `BEGIN CATCH` block is laid out by the rules above: `BEGIN` and `END`
on lines of their own, the body one level in, a one-statement body under its `IF`.
`IF <test> DROP <object>` stays one line. A block does not run past a `GO` line.

```console
$ sqlalign --stdout --dialect tsql script.sql
IF @a = 1
BEGIN
  SELECT a
  FROM t

  print 'one'
END
ELSE
BEGIN
  raiserror ('none', 16, 1)
END
```

`SET IDENTITY_INSERT t ON|OFF` is a `SET` option and is cased whole. A word after
`ROLLBACK TRAN` is the transaction's name, as SQL Server reads it (`ROLLBACK TRAN throw`
is one statement); end the `ROLLBACK` with `;` before a `THROW`.

A Postgres `$$` body (since 1.8) is laid out the same way: statements one
`indent_width` in from `BEGIN` and `END`, nested blocks one step further, no
blank lines between them.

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
`GO 5` (with a repeat count) is recognised, and so are `GO -- comment` and `go;`: the
count, the `;` and the comment stay as written and only the word `GO` changes case.
A column named `go` alone on a line and followed by a comment (`select a,` newline `go -- the go column` newline `from t`) is read as a separator, as sqlcmd reads it. A file with lone `CR` line endings is passed through untouched (see the FAQ). A `GO` line inside a string literal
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

### Clauses that are laid out

`FOR XML ...` and `FOR JSON ...` at the end of a query, `MERGE` without `INTO` and with
`OUTPUT`, `TEXTIMAGE_ON` after `ON [filegroup]`, join hints (`INNER LOOP JOIN`,
`INNER HASH JOIN`), a view's `WITH SCHEMABINDING`, `WITH (DATA_COMPRESSION =
PAGE)` on a table or a constraint, a CTE column list (`WITH c (a, b) AS (...)`, in
every dialect) and `CREATE INDEX ... ON partition_scheme (col)` format. The options of
a `WITH (...)` list keep your spelling and are spelled the same way on a second run.
A `MERGE` target keeps its table hint before its alias (`MERGE INTO t WITH
(HOLDLOCK) AS x`); written without `AS`, sqlglot cannot parse it.

### T-SQL that sqlglot cannot parse

Valid T-SQL that sqlglot has no grammar for stays a decline, byte for byte, and the
warning says so: `parse error near 'x' (valid T-SQL: sqlglot cannot parse <name>),
passed through`. `--report` counts it as `sqlglot cannot parse <name>`. Nothing here is
a mistake in your SQL. Each is a gap in sqlglot, declined by decision (#307) rather
than worked around in sqlalign:

| Name in the warning | Example |
|---|---|
| a temporary table name that starts with a digit | `select a from #100Match` |
| a `db..table.*` select item | `select db1..t.* from db1..t` |
| PARSE ... USING culture | `select parse('1' as int using 'en-US')` |
| the !< and !> operators | `where a !< 1` |
| SET TRANSACTION ISOLATION LEVEL SNAPSHOT | `set transaction isolation level snapshot` |
| a SPARSE column | `create table t (a int sparse null)` |
| a ROWGUIDCOL column | `a uniqueidentifier rowguidcol not null` |
| a compound assignment (+=, -=, ...) | `set @i += 1` |
| WITH XMLNAMESPACES | `with xmlnamespaces ('u' as ns) select ...` |
| OPENXML ... WITH | `select a from openxml(@h, '/r', 1) with (a int)` |

Four more are read by sqlglot but come back as an opaque command, so they decline with
`sqlglot cannot round-trip this statement` or `unsupported construct (unparsed
statement)`: `CREATE TYPE`, `CREATE SYNONYM`, `ALTER INDEX ...
REBUILD` and `UPDATE STATISTICS`. A statement that sits after one of them is cut and
formatted on its own.

### Other T-SQL declines

| Construct | Example |
|---|---|
| A `CREATE PROCEDURE`, `FUNCTION` or `TRIGGER` body whose structure cannot be read | an `END` with no `BEGIN`: the whole routine is declined, naming what is wrong |

It passes through byte-identical with a warning and exit code `0`. In an inline function, a bare
`RETURN SELECT ...`, or a query with a comment right after its `(`, keeps the rows it was
written on, with its keywords cased and no warning.

## Adding a dialect is more than registering a parser

`SUPPORTED_DIALECTS` is a whitelist of five, and it is not the list of dialects
sqlglot can parse (sqlglot parses many more). It is the list whose *emitted
keywords* have been audited against a real engine.

The distinction is not theoretical. It shipped once. The chain:

1. sqlglot parses T-SQL `SELECT TOP 10 id FROM users` into the same `Limit` node
   it uses for Postgres `LIMIT 10`.
2. The layout handler emitted its hard-coded `LIMIT` keyword. Handlers are
   dialect-agnostic, which is true for Postgres and Redshift (they share the
   syntax) and false for SQL Server.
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
A passthrough would be the wrong response: an unsupported dialect is a caller
error, not an unmodelled statement, so it fails where you can see it rather than
silently mid-file.

If you want a sixth dialect, the work is: audit every keyword the layout
handlers emit against that engine's grammar, hunt for parse-time collapses whose
two spellings are not synonyms (the `REAL`/`NTEXT` class), and add byte-exact
golden fixtures pinning the result. Registering the parser is the easy part.

## See also

- [Configuration](configuration.md): the config keys, and why `dialect` is not one
- [Command-line reference](cli.md): every flag and the exit codes
- [Architecture](architecture.md): the safety model and the decline contract in full
- [FAQ](faq.md): why a statement did not get formatted, and what to do about it
