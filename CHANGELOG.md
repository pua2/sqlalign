# Changelog

## 1.8.1

1.8.1 fixes strings, line endings and speed. The layout rules, settings and defaults are those of 1.8.0.

**If your files have Windows line endings inside strings, upgrade.** 1.8.0 could change such a line ending with no warning: in a Databricks `r'...'` string, in two `$$` bodies holding the same string, and, with `line_ending` set to `lf` or `crlf`, in a string inside a template.

### Output changes

- A string keeps its line endings in the cases above (#571, #572).
- Statements that 1.8.0 left as written because of a string they hold are now formatted (#568, #570). 1.7 left most of them as written too, so this goes further than a patch release normally does (see [Stability](docs/guide/style.md#stability)). If `--check` gates your CI, run `sqlalign --diff .` before you upgrade.

### Fixed: two more ways a line ending inside a string could change (#572)

With no warning, these could happen:

- Two `$$` bodies holding the same string with different line endings could swap them.
- With `line_ending` set to `lf` or `crlf`, a line ending inside a string in a template, such as `{{ x('...') }}`, was converted.

Both strings now stay as written. Such a string also no longer counts when `auto` picks the file's line ending.

### Fixed: a Databricks raw string lost its carriage return (#571)

In a file with LF lines, changing the case of the `R` in `r'...'` rewrote a `\r\n` inside the string as `\n`, with no warning. The string now keeps its line endings, and a file in which any quoted string would change its line endings is left as written.

### Fixed: strings in Snowflake, Redshift, Databricks and `$$` (#570)

Statements holding these strings were left as written. They are now formatted, and each string keeps its own spelling:

- A doubled quote (`'it''s'`) in Snowflake, and `N'it''s'` in Redshift and Snowflake.
- A backslash in Snowflake, such as a regular expression: `regexp_replace(a, '\\d+', '')`, `'\d+'`, `like '%\_%' escape '\\'`. Also `'\x41'` and `N'\d+'`.
- A newline or a tab inside a string in Snowflake and Redshift, and with sqlglot 30.14.0 in Databricks (there a `'\d+'` too).
- A `$$...$$` or `$tag$...$tag$` string in Postgres and Redshift.

Nothing inside a `$$` string that is not a body of SQL takes your keyword case or `literal_case`.

### Fixed: E-strings and U&-strings (#568)

A Postgres or Redshift statement with an `E'...'` or `U&'...'` string could be left as written:

- `e'it\'s'` on Postgres: an internal error on sqlglot 30.14.0, a changed token on newer releases.
- `e'it''s'` and `e''` on Redshift, and any E-string holding a backslash there.
- `U&'it''s'`: an internal error on sqlglot 30.14.0.
- `U&'d\0061'` on Redshift with newer releases.

Such a string is now printed as you wrote it, and the statement is formatted. The case of its prefix follows your keyword case, as before.

### Faster: many comments in a row (#579)

No output changes. The time for comments in a row in one statement grew with the square of their number, because each was read against all the others. It now grows in step with them. For 1,000 such comments, CPU time went from 2.4 s to 0.09 s after a condition, and from 4.6 s to 0.16 s inside an expression.

### Faster: each text is read once (#564)

No output changes. A statement is tokenized once for the parse, the layout and the checks wherever their tokenizers are set up alike, and a parse whose trees are only read is made once.

Measured on the vendored corpus against 1.8.0, sqlglot 30.14.0:

- CPU time, best of 3: eight T-SQL files (125,049 characters) 1.62 s to 1.38 s, five Postgres files (104,658 characters) 1.57 s to 1.29 s. 1.7.0 takes 0.84 s and 0.87 s, and leaves more statements as written.
- Over those T-SQL files, characters tokenized went from 1,555,248 to 930,660 and characters parsed from 667,280 to 502,357.
- Peak memory over all 385 corpus files formatted twice in one process: 157 MB to 141 MB.

The release differential (`tools/differential.py`) now times both sides and fails when the checkout takes more than 1.5 times the baseline's CPU time.

## 1.8.0

1.8 changes output. It is the last release to change default layout outside the yearly style release (see [Stability](docs/guide/style.md#stability)). Run `sqlalign --diff .` on a repository before you commit the upgrade, and commit the reformat on its own.

### Summary

**Your output changes:**

- A `$$` procedure or function body is indented and packed, with `THEN` on the condition's row.
- A block of rows is no longer padded if the padding would push one of them past the width. Long expressions wrap.
- sqlalign now changes layout, spacing and letter case only. It no longer changes which words or punctuation are written, or their order.
- Trailing whitespace is removed, and two multi-line statements are separated by a blank line.
- Statements kept as written (`LOCK`, `VACUUM`, `EXEC` and the like) take your keyword case.
- A negation stays where you wrote it (`NOT x IS NULL` is not rewritten), and so does `LANGUAGE`.
- A Postgres number such as `1_000` stays one number. Every earlier release printed it as `1 _000`, which selects 1. See [Numbers](#numbers-552-to-554) if you ran one over Postgres 16 code.

**Settings removed:** `neq_style`, `table_alias_style`, `decimal_style` and their flags. A config or command line that names one fails.

**Settings added,** all off or unchanged by default except those behind the changes above: indentation width and tabs, a block layout, `preserve` and `capitalize` keyword case, separate case for functions, types, literals and names, expand switches, blank-line controls, laying out Snowflake and Databricks script bodies, and more.

**Command line:** `--jobs`, a result cache (on by default), `--quiet`, `--force-exclude`, `--print-sqlfluff-config --merge`, `python -m sqlalign`, and exit code `4` for a sqlfluff failure.

**No longer declined, among others:** plpgsql loops, `CASE` statements and labels; Jinja block tags inside a statement; comments between clauses and in `CREATE TABLE`; T-SQL functions, triggers, `ALTER PROCEDURE` and script-level blocks; many Postgres and Redshift DDL forms; Snowflake paths, stage references and `LATERAL FLATTEN`; UTF-16 files with a byte-order mark.

**Newly declined, so `--max-declines 0` can fail on a file 1.7.0 passed:** a statement the layout can only print by respelling it now counts as a decline, and so does a statement in a `$$` body that sqlalign cannot read.

### Output changes: layout defaults

#### `$$` bodies are indented and packed (#363)

This breaks 1.7 output on purpose. It applies to `CREATE FUNCTION` and `CREATE PROCEDURE` bodies in Postgres and Redshift (`LANGUAGE plpgsql` and `LANGUAGE sql`). Before:

```sql
AS $$

DECLARE x INT;

BEGIN

x := 1;

IF a > 0
  THEN RETURN a + 1;
END IF;

RETURN x;

END;
$$;
```

After:

```sql
AS $$
DECLARE
  x INT;
BEGIN
  x := 1;
  IF a > 0 THEN
    RETURN a + 1;
  END IF;
  RETURN x;
END;
$$;
```

- Statements step in one `indent_width` at each level (`body_indent` unset). A declaration sits one step under `DECLARE`. `EXCEPTION` stays level with its `BEGIN`.
- There are no blank lines between the elements of a body (`body_blank_lines = 0`, it was 1).
- `IF` and `ELSIF` keep `THEN` on the condition's row. A condition too wide for that, or ending in a line comment, puts `THEN` on its own row. A one-line `IF ... END IF;` stays on one line when it fits.
- A statement is laid out in the width left at its depth.
- For the 1.7 look set `body_indent = 0`, `body_blank_lines = 1` and `then_placement = "own_line"`. An explicit `body_indent = 0` also flushes a T-SQL body.

#### Alignment is capped and long rows wrap (#305; P1a to P1j, P8a to P8i, R17, R23)

- A select list, `FROM` block, `WHERE` or other scope is not padded at all if padding would push one of its rows past `--width`. Scopes that fit are unchanged. `align_within_width = false` pads as 1.7 did.
- A row past the width breaks where it can. Operator chains (`||`, `+`, JSON arrows, `AND` / `OR`) break before each operator. A call takes one argument per line. `PARTITION BY` and `ORDER BY` get their own lines inside `OVER (...)`. A `CASE` inside a call is laid out. `MERGE ... USING (SELECT ...)`, a long `IN (subquery)` and `IF EXISTS (subquery)` in a body are laid out as subqueries. Long name lists (`FOREIGN KEY ... REFERENCES`, `CREATE INDEX ... WITH`, procedure parameters, and `DROP TABLE a, b` where sqlglot parses it) go one per line.
- A row is held to the width exactly, its `;` included. `IS [NOT] DISTINCT FROM` and `AT TIME ZONE` are new break points. `NOT LIKE`, `NOT ILIKE`, `NOT BETWEEN` and `NOT SIMILAR TO` are never split.
- A `WHERE`, `HAVING`, `QUALIFY` or `MERGE ... ON` condition now counts its trailing `AND` / `OR`, comments and `;` when it decides whether a subquery or `IN` list must break.
- A subquery or a long `IN (...)` list in a `JOIN ... ON` is laid out as in a `WHERE` (#237).
- When an `ON` moves to its own row, its `AND` / `OR` rows move with it.
- In `compact`, `dbt` and `river`, or with `align = false`, a `CREATE TABLE` column past the width moves its constraints to the next row (#390).
- Rows kept as written for a comment in them now wrap when past the width, lists under their first key (#407, #385). A row with a `/* */` between two of its words is left whole.
- A row past the width wraps when a comment stands above it, as it does without one. Before, only the statement's first row did (#560). An expression with a comment inside it, such as a `CASE` with one between its branches, is still kept as written.
- Statements that sqlglot reads as raw text are never wrapped.

#### Whitespace and blank lines (#339)

- Trailing whitespace is removed (`strip_trailing_whitespace`, on by default; `--no-strip-trailing-whitespace`). Nothing inside a string, a quoted name, a `$$` body, a block comment or a statement left as written is touched.
- Two multi-line statements are separated by a blank line even when neither was laid out.
- In a T-SQL body a blank line separates two statements when either spans several rows. A label stays with the statement after it.

#### Style defaults (#311; R15, S6b, N11b, P6a to P6d, S2b, P8l)

- Statements kept as written take `keyword_case`: `LOCK`, `ALTER TABLE ... OWNER TO`, `REPLICA IDENTITY`, `APPEND FROM`, `VACUUM`, `FETCH`, `WAITFOR`, `RAISERROR ... WITH NOWAIT`, `EXEC`, `PRINT` and others. A statement is cased in every keyword or in none. A name that reads like a keyword keeps its case.
- `<>` and `!=` print as written. A table alias keeps its `AS` or lacks it, one alias at a time.
- A `NOT` written in front of `IS`, `IN`, `BETWEEN`, `LIKE`, `ILIKE` or `SIMILAR TO` stays in front, in every dialect. `x NOT LIKE` and its relatives are laid out instead of declined.
- `LANGUAGE`, `STABLE` and the other function properties stay on the side of the body you wrote them on.
- `EXPLAIN [ANALYZE] [VERBOSE] SELECT ...` lays out its query on the next line.
- A comma before `LATERAL (...)` or a derived table follows `comma_position = "trailing"`.

#### No word is rewritten (#333)

- No `;` is added: not to the last statement of a `LANGUAGE sql` body, not to a `CREATE FUNCTION` that had none, and not to a `$$` body's final `END`. A `;` at the end of a trailing comment is not read as a terminator (R2, which also happened under postgres).
- A function header's properties keep the order you wrote them in.
- A comment in a `CREATE FUNCTION` or `PROCEDURE` header comes back byte for byte, marker included.
- `OFFSET n LIMIT m` keeps its order. T-SQL `DECLARE @a AS type` and Redshift `COPY ... FORMAT AS PARQUET` keep their `AS`.
- The one thing that still moves: with a line comment in the way, a comma or `AND` / `OR` goes to the side `comma_position` or `boolean_operator_position` asks for.

### Output changes: letter case

sqlalign now decides a word's case by where it stands, not by how it is spelled. A keyword is cased in every place it stands, and a name keeps your case.

- **Names are not recased** in `$$` bodies, T-SQL routine headers, `GRANT`, `REVOKE`, `lock table Comment, Session` and the like (#329). A statement in a body that fits no grammar stays exactly as written.
- **Words that were left in your case are now cased:** codecs after Redshift `ENCODE`, formats after `STORED AS` and Databricks `USING`, T-SQL `inserted`, `deleted` and `$action` after `OUTPUT`, `EXPLAIN` option names, `COPY ... FROM STDIN` / `TO STDOUT`, `PARTITION BY RANGE` / `HASH`, T-SQL table and index `WITH (...)` options, `NEXT VALUE FOR`, date part units, every word of a `GRANT` or `COPY`, the whole `FOR XML` / `FOR JSON` clause, and every action of a multi-action `ALTER TABLE` (#349, #372, #348, #334; P8j, P8k, R14).
- **Extension types are names** (`hstore`, `geometry`, `geography` and `vector` in Postgres): they keep your spelling where 1.7.0 upper-cased them. So does a type of your own in a `$$` `DECLARE`, and the modifier of a named type (`Geometry(Point, 4326)`). Function names in a T-SQL `RETURN` expression now follow `keyword_case` (#332). See Known limits for function headers.
- **A quoted type is a name** (`"Date"`, `"Geometry"`): it is printed as written and never treated as the built-in type of that spelling (#534).
- **A multi-action `ALTER TABLE` without `COLUMN` or `CONSTRAINT` on every action** stays on one line as written, keywords cased. Any other `ALTER TABLE` with an action sqlglot keeps as raw text is declined by name (#348).
- **`SET` values** such as `DEFAULT`, `ON` and `OFF` are cased. User values and variables keep their case. On Databricks and Snowflake every value is kept as written, so `set my.flag = true` no longer prints `TRUE`.
- **Words that were upper-cased although they are names now keep your case:** a column or other name spelled like a keyword in an `INSERT`, `UNIQUE`, `CREATE VIEW`, `REFERENCES`, `COPY` or `PARTITIONED BY` column list, a T-SQL inline index (also now written `INDEX ix (a)` with a space), the table after `OPENXML ... WITH`, a table before an old-style hint (`FROM a, Log (NOLOCK)`), and your own function with `OVER`, `FILTER` or `WITHIN GROUP` (#422, #445, #383, #433, #507, #468).
- **T-SQL functions of your own** named `Decode`, `Ceil`, `Chr`, `Extract`, `Initcap`, `Normalize`, `Position`, `ArgMin`, `ArgMax`, `Min_By`, `Max_By` and a few more that sqlglot knows from other dialects keep their name and are laid out. `function_case` applies to them only through `extra_functions` (#498, #478).
- **A call keeps the form you wrote** (`SUBSTRING(x FROM n FOR m)` or with commas, `POSITION(a IN b)`, `TRIM`, `DATE_PART`, `STRPOS`, `CHARINDEX`, Snowflake `EXTRACT`), and such statements are laid out (#510). A T-SQL `MERGE INTO t WITH (HOLDLOCK) AS x` keeps that order (#513).
- **The `N` of a T-SQL national string** (`N'x'`, `n'x'`) is kept as written under every `keyword_case` and preset (#393). Other literal prefixes (`E'x'`, `B'1'`, `U&'a'`) follow `keyword_case`; a hex literal keeps `0x`.
- **An argument with no name** has its type cased like a named one in Postgres and Redshift: `F(int, x int)` is now `F(INT, x INT)` (#500, #421).
- **A `DELETE` after `THEN` in a `MERGE`** that is only cased is cased as a keyword (#405).
- **A column named like a keyword** no longer stops the real keyword from following `keyword_case`, wherever that keyword stands: with `keyword_case = "lower"`, `SELECT OVER, SUM(a) OVER (PARTITION BY b)` gives `select OVER, sum(a) over (partition by b)`. sqlalign checks whether a name could stand where the word does, and keeps your case where one could. In a statement with such words in more than 24 different kinds of place, the rest keep the case you wrote. Several statements that were declined for this reason are now laid out, as is `ALTER TABLE ... ADD COLUMN c INT FIRST` or `AFTER b` under every `keyword_case` (#482).
- **Built-ins after `IS DISTINCT FROM` or inside `EXTRACT`, `TRIM` and `SUBSTRING`** are cased again (#509). `for key share`, the modes of `BEGIN` and of `SET TRANSACTION`, and `[NOT] DEFERRABLE` are keywords (#408, #409, #428).
- **In a routine body,** cursor declarations, `EXECUTE IMMEDIATE`, calls of `cube` and `rollup`, `CREATE EXTENSION`, and declarations with a `$` in the name are cased (#417, #424, #449).
- **`LANGUAGE SQL` and `LANGUAGE PLPGSQL` keep the case you wrote** and the function is laid out instead of declined. A language name is not a keyword (#408). `LANGUAGE 'plpgsql'` in quotes still loses its quotes in a header.

### Output changes: numbers and common statements

#### Numbers (#552 to #554)

- **A Postgres number with underscores or a base** (`1_000`, `0o17`, `0b101`) is one number, in `$$` bodies too. 1.7.0 and earlier printed `select 1_000` as `SELECT 1 _000`, the number 1 under the name `_000`, with no warning. To find a file that was changed, search for a digit, a space and an underscore: `grep -rnE '[0-9] _[0-9]' --include='*.sql' .`. The other dialects read `1_000` as `1 AS _000`, and their output is unchanged.
- **A number that starts with a dot** (`.5`) no longer keeps its statement from being laid out, in any dialect.
- **A number written `1E5`** no longer stops the layout when keywords are lower case, as in the `dbt` preset.
- **A hex number** (`0x1F`, and the empty `0x`) is laid out as written in Databricks, Postgres and Snowflake, which passed most such statements through.

#### Statements sqlglot would respell (#531, #551)

These were passed through, or had only their keywords cased. They are laid out as written:

- a string as an alias (`select a as 'X'`), a short date unit (`dateadd(dd, 1, d)`), and a column named like its date unit (`datepart(week, Week)`);
- `ADD` with or without `COLUMN`;
- a value written as one word (`current_user`, `current_time`, `localtime`);
- a call sqlglot would print under another name (`date(a)`, `array(a)`, `log10(a)`, `mod(a, 7)`, `instr(a, b)`, T-SQL `DATENAME` and `EOMONTH`), or with fewer arguments (Databricks `transform(a, b, c)`, where the dropped name could also change case);
- a T-SQL type in brackets or quotes (`[dbo].[MyType]`), also after `RETURNS`, and `[varbinary](max)` in a table with `TEXTIMAGE_ON`;
- one string written in two quotes in one statement (`"x"` and `'x'`), a comma before a function in a Databricks `FROM`, and an index on a cast array (`array(a)::int[1]`).

`weekday` as a date unit takes the keyword case in every date function, as other units do. A word before a dot is a name and keeps your case (`Current_Date.a`).

#### `ALTER VIEW` (#558)

- `ALTER VIEW v AS SELECT ...` is laid out as `CREATE VIEW` is: the head on its row, the query under it, comments included. Every earlier release kept it on one row. A query that has no layout keeps that row.

#### Indented statements and blank rows (#547, #549, #546)

- An indent never decides whether a statement is laid out. An indented `CREATE STATISTICS`, or a `CREATE TEMP TABLE ... AS` over several rows, is laid out as it is at the margin.
- The gap above an indented T-SQL `CREATE PROCEDURE`, `FUNCTION` or `TRIGGER` is the one it has at the margin.
- `SET`, `LOCK TABLE` and `ALTER TABLE` with a comment inside a comment are cased, where the dialect nests comments.

### Output changes: comments and templates

#### Comments that declined a statement (#306; R11, R22, P4a to P4o, P7f to P7h, D08, D10)

- A comment is kept between clauses, before `UNION`, `FROM`, `WHERE`, `LIMIT`, a CTE, a `MERGE` branch or the `;`; in `CREATE TABLE`; in a function call, `IN` list, parenthesised predicate or operator chain (the expression stays as written); after `CASE`, window and scalar-subquery items; inside derived tables and `LATERAL`; after `DISTINCT`; and in a T-SQL procedure header.
- A run of comments on one line is read as one. A `--` note before the `;` no longer changes the output on the second run.
- A comment after `select` or another clause keyword, and `group by -- c` / `order by -- c`, no longer decline when the item moves to the next row. This holds in a CTE, a subquery, a body and an `IF` too, and after `SELECT DISTINCT` or `SELECT TOP n` (#559).
- **A comment at the start of a subquery in `FROM` or `JOIN`**, after its `(` or its `SELECT`, has a row of its own: the `(` ends its row, with the comment and the query below it (#559).
- A comment that cannot be placed declines its own statement, not the whole procedure, and the warning names the comment's line.

#### Jinja block tags inside a statement (#337)

`{% if %}`, `{% elif %}`, `{% else %}`, `{% for %}`, `{% set x = ... %}`, `{% do %}` and `{# #}` used to cause a parse error. They are now laid out like comments, each branch is formatted, and the template text is unchanged. A statement is still passed through when the layout would move SQL across a tag, when a tag is glued to the text around it, when a whitespace-stripping tag follows a line comment, or when it has more than 200 block tags. Under leading commas, a select list whose tag sits between an item and the next comma is kept as written; `comma_position = "trailing"` formats it.

#### Off regions, skip and line endings

- **New:** `-- sqlalign: off` / `on` and `-- fmt: off` / `on` keep a stretch of a file byte for byte, so a file that already holds `-- fmt: off` is now left alone there. Only the same tool's `on` closes a region, and with none it runs to the end of the file. A region that starts or ends inside a statement or a body keeps that whole statement, which counts as skipped (#341, #388).
- `-- sqlalign: skip-file` in the comment block at the top leaves the file as written.
- `-- sqlalign: skip` also works inside a T-SQL routine body and block, and a skipped statement is no longer recased in any body (#495, #486 to #488).
- A line break inside a string, quoted name, dollar quote or block comment keeps its ending. Under `--line-ending auto` a file with mixed endings keeps the ending of every unchanged line; changed lines take CRLF if any line had it (R26).

### Output changes: T-SQL

#### Statement splitting and procedure bodies (#302; R1, R3, R6, R7, R10, R18, R24)

- `OPEN`, `FETCH`, `CLOSE`, `DEALLOCATE`, `GOTO`, `REVERT`, `GRANT`, `REVOKE`, `DENY`, `USE`, `WAITFOR`, `DBCC`, `CHECKPOINT`, `KILL`, `SAVE`, a label and a second `ALTER TABLE` now start a statement without a `;`.
- `DROP TABLE` followed by `IF`, `ALTER TABLE` followed by `DROP`, `SET` or `IF`, two `ALTER INDEX` in a row and `END TRY BEGIN CATCH` are separate statements.
- A procedure body settles on the first run. A statement left as written moves as one piece.
- `GO -- comment`, `go;` and `GO 3 ;` are batch separators, and `GO` takes the keyword case.
- A bare `THROW` outside `CATCH` with no `;` before it (`select 1 throw`) is now read as an alias, as SQL Server reads it. Where that leaves a statement that does not parse, it is declined. `THROW` as a column or alias name no longer splits a statement (#436).

#### Newly laid out (#307; R8, R9, R12, R13, R16, R20, R21)

- `CREATE [OR ALTER] FUNCTION`, `ALTER FUNCTION`, `CREATE` and `ALTER TRIGGER` and `ALTER PROCEDURE` are laid out like `CREATE PROCEDURE`.
- Script-level `IF`, `ELSE`, `WHILE`, `BEGIN ... END` and `TRY` / `CATCH` are laid out as inside a procedure.
- A routine that follows a statement with no `;` is read whole to the next `GO`, and routines in one batch with no `GO` between them are laid out one by one (#494).
- `FOR XML`, `FOR JSON`, `MERGE` without `INTO` and with `OUTPUT`, join hints, `TEXTIMAGE_ON`, `WITH SCHEMABINDING`, `DATA_COMPRESSION`, computed columns, CTE column lists, `CREATE TABLE #t`, `DELETE t WHERE ...` and `;WITH` after a terminated statement.
- `PRINT`, `RAISERROR`, `THROW`, `SAVE TRAN`, `DENY`, `RECONFIGURE`, `CREATE STATISTICS` and `ALTER TABLE ... ENABLE|DISABLE TRIGGER` are kept as written and cased, not declined.
- Routines and blocks with a comment after `AS`, before the statement of an `IF`, `ELSE` or `WHILE`, or between `END` and `ELSE`; a function with no `AS`; an empty statement; an `IF` before `GET CONVERSATION`, `MOVE CONVERSATION`, `ADD SIGNATURE` or `ADD SENSITIVITY CLASSIFICATION` (#496).

#### `ALTER FUNCTION` and `ALTER TRIGGER` that may now be passed through whole (#491)

1.8 reads them to the end of the batch, as `CREATE` forms are, so the statements after one, up to the next `GO`, are part of it. Where 1.7.0 laid out the pieces, a routine `CREATE` could not lay out is now passed through whole with them: a comment of several lines on a condition's or `ELSE`'s row with the statement after it, or between `END` and `TRY` or `CATCH`; a CLR function with no `AS` before `EXTERNAL NAME`; an `IF` before a statement sqlalign does not read; an off region or `skip` marker; a `BEGIN` or header split across Jinja branches; and invalid T-SQL such as an unbalanced `BEGIN ... END`.
- **`ALTER TABLE t DROP ...` has every keyword cased**, here and in Snowflake, lists and `WITH (...)` options included. 1.7.0 left `drop` and what follows as written, or passed the statement through (#533).

### Output changes: Postgres and Redshift (#308, #365; D18, D19, D22, P3a to P3i, P5a to P5k, P7a to P7j, P8p to P8za)

- **plpgsql:** `FOR`, `FOREACH`, `WHILE` and `LOOP`, `CASE` statements and `<<labels>>` are laid out. `FOR r IN SELECT`, `RETURN QUERY` and `SELECT ... INTO a, b` get the layout of a query, and `INTO STRICT` and several targets are kept as written. A long `IF`, `ELSIF` or `WHEN` condition breaks before `OR`, else `AND`. `FETCH`, `MOVE`, `EXECUTE ... INTO`, `SAVEPOINT`, `RELEASE`, `ROLLBACK` and `COMMIT` are read. A note before `INTO` stays with its item (#404, #399).
- **Queries and DML:** CTE column lists, `NOT IN (subquery)` in a join, `LATERAL` without an alias, `UNNEST ... WITH ORDINALITY` (on newer sqlglot; declined on 30.14), `INSERT INTO t (SELECT ...)`, `DELETE ... USING a, b`, `MERGE ... WHEN MATCHED AND`, `ON CONFLICT ... DO UPDATE ... WHERE (subquery)`, and `MERGE` after `WITH` (#405).
- **Expressions:** `ROUND(x, 2)` keeps both arguments, `:name` binds keep their spelling, a Redshift column named `raw` stays unquoted, and backslashes in Redshift strings are kept.
- **DDL:** `UNLOGGED`, `LIKE`, `WITH (...)` storage options, `TABLESPACE`, `ON COMMIT`, `IDENTITY` with `ENCODE`, `EXTERNAL TABLE`, materialized view `BACKUP` / `AUTO REFRESH`, `INOUT` and `NONATOMIC` parameters.
- **Read-only transactions** (`begin read only`, `set transaction ...`) no longer give a parse error (#428).
- **Kept as written without a warning:** `CREATE ROLE`, `USER`, `GROUP`, `SCHEMA ... AUTHORIZATION`, `ALTER TABLE ... APPEND FROM`, and psql meta-commands, which are now their own statement.
- A Postgres `DO` block is no longer passed through for a keyword's letter case, and a Redshift `MERGE` with `INSERT VALUES` and no column list is formatted instead of failing (#446, #400).

### Output changes: Snowflake and Databricks

- Snowflake paths (`v:a.b[0]`, `v:"Quoted"`, `v:Name::string`), stage references (`@stage/path`, `@~`, `@%t`) and binds (`:x`, `:1`, `?`) are formatted and keep their spelling (#362).
- `LATERAL FLATTEN` lays out, its alias as written. A `FLATTEN` as the first `FROM` item or inside `TABLE(...)` is still passed through (#371).
- Snowflake `FILTER (WHERE ...)` is laid out. sqlalign does not check that Snowflake accepts it (#469).
- `x NOT IN (subquery)` too long for its row in a `JOIN ... ON` is laid out.
- A Databricks `CHAR(n)` or `VARCHAR(n)` cast keeps its words and length, and the statement is laid out. With `type_case` or `function_case` set, a `char` column is a type, not a function (#460, #438).
- Databricks `DECLARE` no longer fails with an internal error (#396).

### Settings added

Every setting is a config key and a flag. A preset leaves all of these at their default.

| Setting | Values (default first) | What it does |
|---|---|---|
| `indent_width` | `2`, a number | the width of one indent step (#335) |
| `indent_style` | `spaces`, `tabs` | tabs for whole indent steps; alignment stays spaces |
| `layout_style` | `hanging`, `block` | `block` puts a clause keyword on its own row with its contents indented (#336, #441) |
| `keyword_case` | adds `preserve`, `capitalize` | keep each keyword's case, or capitalize each word (#331) |
| `function_case`, `type_case` | `keyword`, `upper`, `lower`, `preserve`, `capitalize` | case built-in function and type names apart from keywords (#332) |
| `literal_case` | `follow`, `preserve`, `upper`, `lower` | case of `TRUE`, `FALSE` and `NULL` |
| `identifier_case` | `preserve`, `upper`, `lower` | fold unquoted names; `lower` for Postgres and Redshift, `upper` for Snowflake, an error elsewhere (#342, #420) |
| `extra_keywords`, `extra_functions` | empty, lists | your own words to case as keywords or functions (#351) |
| `operator_position` | `leading`, `trailing` | where `\|\|` and arithmetic operators go when a row breaks |
| `column_list_layout`, `case_layout`, `in_list_layout`, `between_layout`, `boolean_layout` | `fit`, `expanded` | always expand |
| `if_layout` | `fit`, `expanded` | expand a one-line `IF` in a `$$` body (#340) |
| `explain_placement` | `own_line`, `inline` | where the query after `EXPLAIN` starts |
| `body_query_placement` | `stepped`, `inline` | where the query after `FOR ... IN` and `RETURN QUERY` starts (#392) |
| `keep_line_breaks` | `false`, `true` | keep your breaks between list items |
| `blank_after_with` | `keep`, `drop`, `add` | the blank line after the last CTE |
| `blank_lines_between_clauses` | `0`, a number | blank rows above each clause |
| `semicolon_placement` | `inline`, `own_line` | the `;` of a multi-row statement |
| `align_max_gap` | unset, a number | the most any row is padded |
| `align_within_width` | `true`, `false` | `false` pads past the width, as 1.7 did |
| `align_targets` | adds `trailing_comments`, `values` | align trailing notes and `VALUES` cells; neither is on by default |
| `leading_comma_space` | `true`, `false` | `, b` or `,b` |
| `final_newline` | `keep`, `ensure` | end the file with one line break |
| `max_blank_lines` | unset, a number | cap every run of blank lines |
| `keep_blank_lines_in_statement` | `false`, `true` | keep your blank lines inside a statement |
| `strip_trailing_whitespace` | `true`, `false` | see layout defaults above |
| `tsql_body_blank_lines` | unset, a number | blank lines between statements of a T-SQL routine |
| `body_indent` | unset, a number | indent of a body's statements from `BEGIN` |
| `body_tabs` | `spaces`, `keep` | a leading tab in a statement kept as written in a body |
| `then_placement` | `inline`, `own_line` | where `THEN` goes in a `$$` body |
| `format_script_bodies` | `false`, `true` | lay out Snowflake Scripting, Databricks SQL scripting and `DO` bodies (#338, #401) |
| `other_off_markers` | `false`, `true` | also honor the off markers of SQL Prompt, sql-formatter and sql-parser-cst |
| `line_ending` | `auto`, `lf`, `crlf` | now a config key too |

Notes on these:

- `preserve` and `capitalize` lay a statement out twice to find its keywords, and take about four times as long. A statement whose upper and lower case layouts differ is passed through with a warning (#387 reduced these).
- `format_script_bodies` is separate from `format_dollar_bodies`. `REPEAT`, `LET x CURSOR FOR`, `DECLARE ... HANDLER` and labelled Databricks blocks are left as written.
- `layout_style = "block"` covers queries, `INSERT`, `UPDATE`, `DELETE`, `MERGE`, `CREATE TABLE`, views, `CREATE TABLE AS`, `ALTER`, `GRANT`, `REVOKE`, `DECLARE`, `DISTINCT ON` and the subqueries in a T-SQL `IF` or `WHILE` condition. A statement with a comment between the words of an expression keeps the hanging layout. Where one opens, the `IF` mostly stands alone with its condition a step in, as sqlfluff has it. Changing back to hanging leaves such a condition open.

### Settings removed (#333)

`neq_style` (`--neq-style`), `table_alias_style` (`--table-alias-style`) and `decimal_style` (`--decimal-style`) are gone, with no deprecation period. Naming one fails with exit `2` and nothing is written; under `--no-strict-config` it is a warning. sqlfluff has the rules that make these choices: CV01 for `<>` and `!=`, AL01 for `AS` on a table alias. It has none for `NUMERIC` and `DECIMAL`.

### Command line, files and integrations (#310; R27 to R33, N10, N11a)

- `--jobs N` or `-j auto` formats in worker processes, with the same output, messages and exit codes. Jobs are capped at the number of files and twice the usable CPUs.
- **A cache of results, on by default,** outside the repository (`SQLALIGN_CACHE_DIR`, else your user cache directory). The key covers the versions, the dialect, every setting and the file's text. Entries are signed (`SQLALIGN_CACHE_SECRET`, 32 characters, sets the key in CI) and checked against the input before use. A directory other users can write to is refused. `--no-cache` turns it off, `--cache-dir` moves it, unused entries go after 30 days. On Windows it is off unless you pass `--cache-dir`.
- `--check` and `--diff` end with a summary line on stderr, `--quiet` silences it, and `--check` says to use `--max-declines 0` when it passed over a declined statement. `--check` still exits `0` on a file it cannot parse.
- `--report` goes to stderr with `--stdout` and `-`.
- `--force-exclude` applies `exclude` to files named on the command line.
- `python -m sqlalign` runs the command. `--init --dialect tsql` writes the dialect. `--print-sqlfluff-config --merge FILE` adds sqlalign's settings to your `.sqlfluff` without overwriting it.
- **Files:** `--diff` output applies with `git apply -p0`; UTF-16 with a byte-order mark is formatted and saved as UTF-16; UTF-16 without one is named in an error; a directory named `x.sql`, `.git`, `node_modules`, link loops and unexpanded wildcards are handled; `--stdout` over several files no longer glues two together.
- **Config:** a UTF-8 byte-order mark is read; a wrong value type, a negative width and another encoding are errors that name the problem; `--config` with `--isolated` is refused; `--no-strict-config` applies to a directory argument.
- **sqlfluff (#349, #350):** run `sqlfluff fix`, then `sqlalign`, then `sqlfluff lint`. Output now passes the generated config's layout rules, CP01 and CP04, except for the known gaps listed in `tests/test_lint_clean_349.py`. The config excludes CP03 and CP05, no longer skips large files, and follows the new settings for names, semicolons, blank lines and capitalized keywords. `--lint` exits `4` when sqlfluff itself fails, runs sqlfluff once for all files, and no longer passes silently under the dbt templater.
- **pre-commit:** a new `sqlalign-lint` hook; every hook sets `require_serial` and passes `--force-exclude`.
- **GitHub action:** `uses: pua2/sqlalign@v1.8.0` installs 1.8.0; `lint` installs `sqlalign[lint]`; `paths` may hold a path with a space.

### Python API and compiled sqlglot

- `FormatResult` and `Decline` are typed and the package ships `py.typed`. `format_sql` reads CRLF text, and its `line_ending` argument now defaults to the style's value (R31).
- A deeply nested statement formats instead of failing (R30); past 60,000 frames it is declined. `format_sql` from several threads no longer loses the recursion limit (#502).
- **`sqlglot[c]` (compiled sqlglot):** the command, hooks and action now work, by loading sqlglot's `.py` files, at pure Python speed. `sqlalign.format` and `format_result` raise `RuntimeError`. In 1.7.0 every statement was passed through and the run exited `0` (#448, #452). Reinstall an editable checkout to pick up the new script entry point.
- On some sqlglot releases in the supported range, sqlalign replaces a few parser methods that would otherwise loop for ever. The replacement applies to the whole process once sqlalign first formats something.

### Declines, errors and exit codes (#303, #309; R4, R5, R19, R25, P2a to P2j)

- **A layout sqlalign gives up on is a decline.** `MOD(a, 7)` (as `a % 7`), `a ^ 2`, `ADD_MONTHS`, `CONVERT_TIMEZONE`, `NOT RLIKE` and a string alias come back cased, with `layout abandoned (... would be respelt), keywords cased only`, and count in `--report` under `layout` and in `--max-declines`.
- **A statement in a body that sqlalign cannot read is named,** `<KIND> in a body not read`, where 1.7 said nothing. An unread `INSERT`, `UPDATE`, `DELETE`, `MERGE` or `VALUES` counts even when nothing would change (#402).
- **Messages name your SQL,** not a sqlglot class, and a body warning names its own line.
- **Invalid or half-typed SQL is reported as `invalid` or `unsupported`,** not as a sqlalign bug or a feature to request (#462, #479, #490). A `LEFT`, `RIGHT` or `FULL JOIN` with no `ON` is named (#435).
- **Lower-case `max`, `sysdate`, `openquery`, `string_split`, `TABLESAMPLE bernoulli` and the like** no longer decline for a change of case.
- **Internal errors fixed:** `RETURNS NULL ON NULL INPUT` in a `$$` function header, `CREATE INDEX ... ON partition_scheme (col)`, `GET DIAGNOSTICS`, an apostrophe in a body comment, `DELETE` without `FROM`, a built-in with the wrong number of arguments, `SELECT ... INTO a, b` with no `FROM`, `ALTER SESSION SET`, and a bare `create` at the end of a Redshift file. A crash inside sqlglot's parser now declines one statement, not the whole file (#471).
- **Hangs fixed:** half-typed `CREATE FUNCTION` headers, `NOT` in a column list, and unknown options in `SYSTEM_VERSIONING` or `DATA_DELETION` (#476, #423, #427, #444). One case remains: if sqlglot changes the last of these methods, its loop returns.
- **A file with thousands of template rows is read about ten times faster:** each `{{ ... }}` on a row of its own was checked against all the ones before it.
- **A statement with a comment inside each of many conditions or items** is read once, not once for each of them: 800 such conditions take about a second (#556).

### Output that changed on a second run

These now settle on the first run: text kept for a comment in it, with spaces or tabs (#413, #414, #473, #474); items after wide characters (#455); aliases beside a Jinja `for` loop (#458); `MERGE` without `INTO` under `river` (#526); a T-SQL template with code after it on its row (#527); trailing commas and `AND` under the trailing positions, which could also leave a blank row (#385); lower-case `dbt` output of routine headers and T-SQL blocks (#367).

### `lower` and `capitalize` lay out what `upper` does (#387)

Under `keyword_case = "lower"` many statements that were passed through, or laid out differently from `upper`, now match it: a type of your own in a T-SQL header, `WITH (DISTRIBUTION = ...)`, `UNNEST` in T-SQL, T-SQL table hints, Redshift `ENCODE`. Option words written as keywords (`autovacuum_enabled=OFF`) are one word in every case (#412).

### Known limits

- sqlfluff reads some words as names that sqlalign keeps as keywords, among them `SET x = ON` and `FORMAT CSV` in Postgres `COPY`. A `--noqa` comment on a row that is split stays on the last row.
- Still passed through: a cast to an array type inside a Snowflake path (`v:a::array[0]`); a comment in an `INSERT` column list or a positional `GROUP BY`; a comment right after the `(` of a derived table that is a `UNION`, a `WITH` or a `VALUES` list; a cursor declaration with `ASENSITIVE`, `INSENSITIVE` or `FOR READ ONLY`; in Redshift, `MERGE ... INSERT ROW` and `INSERT DEFAULT VALUES`.
- Databricks `DECLARE x INT DEFAULT 0` is cased and not laid out.

### Decided

- **#393:** the `N` of a national string is kept as written.
- **R28:** a file named on the command line is excluded only with `--force-exclude`, and `exclude` stays relative to the directory you named. Writing a file still replaces it, which drops a hard link and, on Windows, an alternate data stream or an explicit ACL entry.
- **N10, N11a:** `--check` keeps exit `0` on a file it cannot parse; `--max-declines 0` fails it.
- **N6:** alignment is capped all or nothing. `align_max_gap` leaves a single long item out of the column.
- **R16, R20, R21:** valid T-SQL that sqlglot cannot read stays declined, and the message says so: `+=`, `WITH XMLNAMESPACES`, `!<`, `!>`, `#100Match`, `db1..t.*`, `SPARSE`, `ROWGUIDCOL`, `OPENXML ... WITH`, `PARSE ... USING`, `SET TRANSACTION ISOLATION LEVEL SNAPSHOT`, `CREATE TYPE`, `CREATE SYNONYM`, `ALTER INDEX` and `UPDATE STATISTICS`.
- **P1b, P8a to P8c, R23:** alignment is capped. This reverses the 1.7.0 decision not to cap it.
- **P2c to P2h, P8m to P8o, R14:** a statement the layout cannot print without respelling is a named decline, not a handled one. `TOP n`, `CONVERT`, `STRPOS` and `CHARINDEX` are now laid out as written.
- **P8j, P8k:** a keyword is cased everywhere or nowhere.
- **D22, P7e:** sqlglot cannot parse a `name mode type` parameter list or `date_part('hour'::text, x)`. sqlalign formats the first and declines the second.
- **P5l:** `%%` is client driver syntax, not SQL. A statement holding a bare `%%` is kept as written.
- **P7k:** `EXISTS (...)` in a select item is not laid out.
- **P8h:** a long `DROP TABLE a, b` list wraps only where sqlglot parses it; on 30.14 it does not.
- **S6b, N11b, P6b, S2b, Issues 21 and 38:** `<>`, `!=` and `AS` on a table alias stay as written. There is no setting.
- **P6a, Issue 37:** `LANGUAGE` and the other header properties stay where written.
- **P6c:** a `NOT` written in front stays in front.
- **P6d:** `body_indent` is a setting. Indentation in a body is spaces unless `indent_style = "tabs"`.
- **S6a, Issue 22:** a body's closing `END` keeps the terminator you gave it.

### For contributors

`tools/differential.py` formats a licensed SQL corpus (`tests/corpus`) with the last release and with the checkout, and fails on an internal error, a changed token or string, a second-run change or a moved golden (#315, #359). It now compares `GO` lines (#379, #384).

## 1.7.0

### Output changes

A file 1.6 formatted can come back different from 1.7. Run `sqlalign --diff` on a
repository before committing the upgrade. Of the 33 golden samples, 8 move (11, 20,
22, 28, 29, 30, 32, 33); every other golden is byte for byte what it was. What
changes output, with the entry below that has the detail:

- **`INSERT` column lists:** one that fits the width stays on the `INSERT INTO` line,
  a longer one takes the `CREATE TABLE` block (#222).
- **`MERGE`:** `WHEN ... THEN` actions on one line with `SET`, columns and `VALUES`
  indented two under it; aliases follow `table_alias_style`, so `a.t AS target` prints
  `a.t target` by default (#223).
- **`FROM (VALUES ...)` and `JOIN (VALUES ...)`:** one row per line, alias after the
  closing paren (#220).
- **Wrapping at the width:** a select item chain of `AND`, `OR`, arithmetic or `||`
  over the width breaks one operand per row, a long `IN (...)` list stacks, a scalar
  subquery after a comparison is laid out as a query, `CREATE INDEX` and `ALTER TABLE`
  break. Nothing that fits moves (#224, #225, #226, #256).
- **Blank lines:** none after the last CTE inside `CREATE ... AS` or an `INSERT` (#241).
- **One statement per line, in every dialect:** `select 1; select 2` on one line is
  split (#266). Under `--dialect tsql`, statements with no `;` between them are now
  separate statements, so `--lines` and `--report` count differently (#248).
- **T-SQL procedures:** body indented one level under `BEGIN`, no `;` added to `END`,
  `AS` stays where written, no forced blank lines; `SET NOCOUNT ON` is cased whole
  (#249).
- **Comments:** an own-line comment stays above the code it leads instead of joining
  the row before (#213); a comment after a clause keyword goes above that clause's
  first row, and one after a comma is about the item before it (#233, #271, #272);
  an `IF` or `ELSIF` comment before the condition or `THEN` keeps its own line.
- **Spellings are kept, not normalised:** typed literals (`date '2026-09-01'`),
  function and operator names (`LEN`, `~~`), `NULLS FIRST/LAST`, `UNION DISTINCT`,
  column alias form (`select 1 x` no longer gains `AS`), T-SQL `"quoted"` identifiers
  and `TOP (n)` (#217, #218, #219, #247, #255).
- **User-defined function names keep their case** (`fn_Split` is no longer
  `FN_SPLIT`) (#245).
- **Postgres and Redshift `$$` bodies:** keywords and types are cased everywhere in the
  body, both directions of `keyword_case`; `IF` branches, `ELSIF` and nested blocks are
  laid out; `create table ... as`, `drop`, `alter`, `truncate` take the top-level layout
  (#216).
- **Statements that were left alone are laid out:** T-SQL `alias = expr` lists (#254),
  `CROSS APPLY`, `SELECT ... INTO`, `UPDATE ... FROM` with joins, set operations with
  `ORDER BY` / `LIMIT`, Postgres DDL with `tablespace` or `WITH (...)`, T-SQL index and
  `ALTER TABLE` forms (#215, #229, #232, #257, #260, #261).
- **A statement can decline that formatted in 1.6:** the token guard (#246) and the
  T-SQL bare-alias guard (#244) refuse output that changes a token or turns the next
  statement's first word into an alias; `GROUP BY ROLLUP(...), c` before sqlglot 30.36
  declines.
- **Templates:** `{name}` placeholders, sqlmesh `@macros` and `MODEL (...)` /
  `AUDIT (...)` headers are masked and carried, and a `{{ ... }}` or `{% ... %}`
  block on its own lines between statements no longer takes the next statement with
  it, so that statement is now formatted. A template narrower than 12 characters
  is masked too (#227, #228).
- **T-SQL:** `SPACE(n)` and `DATEDIFF(...)` print as written instead of passing the
  statement through; `TOP (n) PERCENT WITH TIES` is laid out and `TOP (expr)` keeps
  its parentheses (#262, #266).
- **Alignment counts East Asian wide characters as two columns,** so a column with
  such text pads differently (#266).
- **`keyword_case` changes only words in a fixed keyword list (#277):** names such as
  `name`, `type`, `value`, `level`, `data`, `key`, `role`, `source`, `target` and
  `count` are not keywords, so a column or variable spelled like one keeps its case;
  T-SQL `@Variable`s, plpgsql locals, JSON path keys and user type names keep
  their spelling under `keyword_case = "lower"`.
- **Exit codes for CI:** `--check --max-declines N` exits `3`, not `1`, when more than
  N statements declined, and an internal error on a statement exits `2` where it used
  to exit `0`. A job that matched exit `1` for `--max-declines` must now match `3`
  (#264).
- **Warnings** start with `line N:`; `--report` has a `handled` percentage (#239, #265).

### Newly formatted

- **Templates: `{name}` placeholders, sqlmesh `@macros` and `MODEL (...)` headers,
  and a short template costs its statement (#227, #228).** `where id > {min_id}`
  and `from {table}` are masked and restored like Jinja. `@this_model`,
  `@start_date`, `@IF(...)` and `@{schema}_id` are masked the same way (not under
  `--dialect tsql` or `snowflake`, where `@x` is a variable or a stage), and a
  `MODEL (...)` or `AUDIT (...)` block is carried through as written, counted as
  verbatim, with the query after it formatted. A template inside a string literal
  or a comment is left alone, so `d = '{{ ds }}'` no longer costs the file. A
  template narrower than the old 12-character floor (`{{ ds }}`, `{% endif %}`)
  gets a placeholder of its own width; one nothing can stand for passes through
  just its statement, named `templating not maskable`, where it used to take the
  whole file. Warnings quote the template, not its placeholder.
  `a<@b` (contained by) is never read as a macro, and after formatting every
  template is checked against the input for the operator characters it touched, so a
  statement whose template sat inside an operator passes through, named.
  A `{% ... %}` or `{{ ... }}` block on its own lines between statements
  (`{{ config(...) }}`, `{% set ... %}`, an `{% if %}` around whole statements) is
  carried as written and the statement after it is formatted, where it used to pass
  through merged into the block.
- **Comments inside UPDATE, DELETE, INSERT, CREATE ... AS, CASE and a CTE body
  keep the row they were written for (#233, #234, #271, #272, #273).**
  Seven positions that declined are laid out: a comment on a `SET` assignment or
  a `WHERE` condition of an `UPDATE` or `DELETE`; a comment after an `INSERT`
  column list or after `CREATE ... AS`, and an own-line comment between that head
  and its query; a trailing comment on a `WHEN ... THEN` / `ELSE` branch of a
  `CASE`, and an own-line comment above the `WHEN`, `ELSE` or `END` it precedes;
  an own-line comment that opens a CTE body; and an own-line comment on the line
  after `SELECT`, `FROM`, `WHERE`, `GROUP BY`, `ORDER BY` or `SET`, which is
  printed directly above the clause's first item (where the item shares the
  keyword's line there is no other place than a line above the keyword; in the
  presets that put `SELECT` on its own line it stays between the keyword and the
  item). A comment sqlglot drops from its tree
  (before `WHEN`, `ELSE`, `END`, `SET`, `SELECT`) is read from the source instead
  of declining as `comment recovery mismatch`. Anything with no row (inside a
  `CASE` condition, a nested `CASE`, before `SET` on the `UPDATE` line, inside an
  `INSERT` column list, `UPDATE ... RETURNING`) still declines by name.
- **A comment after a comma, or a trailing `AND` / `OR`, is about the item before
  it, and the trailing-comma presets reach a fixed point (#272).**
  `select a /* about a */, b` printed `a, /* about a */` in the `trailing`, `dbt`
  and `gitlab` presets, which the second pass read as leading `b` and moved. A
  comment that ends its line right after a separator is now read as trailing the
  row before it, which is what both passes print. The same held for a block
  comment after a trailing `AND`.
- **A comment on the keyword line of a clause is a fixed point in every preset
  (#271).** `from -- note` and `where -- note` under the river, and `select --
  note` under `dbt` and `gitlab` (in a query under an `INSERT` or `CREATE ...
  AS`), moved on the second pass; the comment is now printed above the clause
  keyword's own row, at its column.
- **A comment before a term after `GROUP BY ROLLUP (...)` is no longer reported
  as a renderer bug (#273).** Where the installed sqlglot keeps `ROLLUP`, `CUBE`
  and `GROUPING SETS` terms apart from the plain ones, the layout prints them
  after the plain terms whatever the order written, so a comment there cannot
  follow its term; the statement now declines as `comment in a GROUP BY the
  parser reordered`. With a newer sqlglot the order is kept and the comment is
  laid out above its term.

- **T-SQL `alias = expr` select lists are laid out, in the form written (#254).**
  `SELECT Total = a.Amount + a.Tax, Name = RTRIM(a.First) + ' ' + RTRIM(a.Last)`
  was returned untouched and counted as "unchanged", with nothing on stderr. It
  now takes one item per line with the `=` signs in a column, the way `AS`
  aliases align, and is never rewritten to `expr AS alias`: a list mixing
  `alias = expr`, `expr AS alias` and `expr alias` keeps each item's form. A
  `CASE`, window or subquery value hangs from the value. `@var = expr` (an
  assignment) and `a.b = 1` are not aliases and print as written. A comment
  between the alias and its value is a named decline.
- **T-SQL statements with no `;` between them are separate statements.**
  `select a into #g from t` followed by `select a from #g` used to be one
  statement and one parse error, and `--lines` could not select the second.
  Under `--dialect tsql` a file is now also cut before `SELECT`, `INSERT`,
  `UPDATE`, `DELETE`, `MERGE`, `WITH`, `DECLARE`, `SET`, `IF`, `WHILE`, `EXEC`,
  `EXECUTE`, `PRINT`, `RAISERROR`, `THROW`, `RETURN`, `BEGIN`, `END`,
  `TRUNCATE`, `DROP`, `CREATE`, `ALTER`, `COMMIT` and `ROLLBACK` at nesting
  depth 0, outside strings, names and comments. A word is not a cut when it
  belongs to the statement before it: `SELECT` after `UNION` / `EXCEPT` /
  `INTERSECT`, `AS`, `FOR` (`DECLARE c CURSOR FOR SELECT`), inside
  `INSERT ... SELECT` / `INSERT ... EXEC`, after a CTE list; `SET` in
  `UPDATE ... SET`; `END` closing a `CASE`; `WITH (NOLOCK)` and `WITH CHECK`;
  `ON DELETE CASCADE`; the body of an `IF`, `WHILE` or `ELSE`; the whole of a
  `MERGE`, a `CREATE VIEW` and a procedure body. A cut is lossless, so a wrong
  guess costs a decline, never a wrong format. Other dialects are unchanged.
  Not cut, so still one statement: two `ALTER TABLE` statements in a row.
- **T-SQL procedures format statement by statement, with or without
  `BEGIN` ... `END`.** Most procedures declined, because sqlglot has no grammar
  for `IF` / `ELSE`, `TRY` / `CATCH`, `WHILE` or a body with no `BEGIN`, and
  returns the part it cannot read as raw text; one with no `BEGIN` was rewritten
  with a `BEGIN`, an `END;` and a `;` the source did not have, which the safety
  check then rejected. The procedure is no longer parsed whole. Its header is
  read as a tree, its body is cut into statements the way a script is (with or
  without `;`), and every statement goes through the engine and the same checks
  as a top-level statement. `BEGIN`, `END`, `IF`, `ELSE IF`, `ELSE`, `WHILE`,
  `BEGIN TRY` / `END TRY` and `BEGIN CATCH` / `END CATCH` are structural lines
  and the statements under them keep the block's indentation, with or without
  semicolons. `CREATE PROC` is handled like `CREATE PROCEDURE` and keeps the
  spelling you wrote. A comment after `AS`, between statements, before an `ELSE`
  and on a `BEGIN` / `END` line stays where it is. A statement the engine cannot
  lay out (`PRINT`, a cursor) stays exactly as written inside a body that
  is otherwise formatted, and is reported as a decline under its own name. A body
  whose structure cannot be read (an `END` with no `BEGIN`, an `IF` with no
  statement) declines the whole procedure by name. An `IF` or `WHILE` condition
  is kept as written, with only `AND`, `OR`, `NOT`, `IS`, `NULL`, `IN`,
  `EXISTS`, `LIKE` and `BETWEEN` cased (a condition with a subquery is left
  exactly as written). (#249)
- **Postgres and Redshift `$$` bodies format statement by statement (#216, #221,
  #231, #238).** Each statement of a plpgsql body now goes through the engine and
  the same checks as a top-level statement, as a T-SQL procedure's does. What it
  cannot lay out stays exactly as written inside a body that is otherwise laid
  out, and is reported as a decline under its own name; it no longer passes the
  whole procedure through.
  - A comment inside one statement (`select a, b -- keep ...` in a
    `create table ... as ( ... )`) keeps that statement as written, named, and the
    rest of the procedure is formatted. So does a statement the check would
    respell or change (it is cased from its own source when that is possible, as
    at top level), and a plain statement with a comment inside it (`raise notice
    /* why */ 'x'`, declined as `comment inside a plpgsql statement`).
  - `create table ... as select ...`, `drop`, `alter`, `truncate` and `create
    index` in a body take the top-level layout, parenthesised or not, where they
    were only keyword-cased and left on the author's lines.
  - `IF` takes any number of statements per branch, SQL statements in a branch,
    `ELSIF` (and `ELSEIF`, as written) arms, nested `IF`s and a nested
    `[DECLARE ...] BEGIN ... END;`. One statement of one line stays on the
    `THEN` line, as the goldens have it; anything else puts `THEN` / `ELSE` alone
    and the statements one level in. `ELSIF` sits at the column of its `IF`. A
    comment after `THEN`, `ELSE`, `BEGIN` or `END IF`, and one above `ELSIF`,
    `ELSE` or `END IF`, stays where it is. A condition with a comment inside it
    is kept as written. A `FOR`/`WHILE` loop, a labelled block, a `CASE`
    statement and `END LOOP` still decline the procedure, named. The body's own
    indentation is unchanged.
  - Keywords and types are cased wherever they stand, under `keyword_case` in
    both directions: `drop table if exists`, `create temp table q (a int, b text)`
    and `(select ...)` were left half lower case, and under `keyword_case =
    "lower"` a body written in capitals kept `IF`, `END IF`, `GET DIAGNOSTICS` and
    `INT`. A word right before `(` is taken to be the author's own call
    (`perform cube(1)`), except in a declaration (`varchar(10)`) or after `::`;
    a dollar-quoted string is never entered.
  - `EXCEPTION WHEN ... THEN` handlers are laid out, each arm's statements under
    its `WHEN`. `-- sqlalign: skip` is honoured on a body statement. A statement
    kept as written is byte-identical under `keyword_case = "lower"` too, and
    moves under its branch as a block. `EXECUTE ... INTO` stays as written,
    named, and does not decline the procedure.
  - `--report` counts each statement of a plpgsql body, as it does a T-SQL one.
- **Statements left exactly as written are verbatim, not declines (#230, #263).**
  `LOCK`, a Postgres `DO` block, `ALTER TABLE ... REPLICA IDENTITY`, Redshift's
  `CREATE EXTERNAL FUNCTION`, and T-SQL's `EXEC`, `WAITFOR` and
  `IF <test> DROP <object>` guard are counted as verbatim with `SET ROLE` and
  `VACUUM`: no warning, nothing against `--max-declines`, byte for byte as
  written, in a procedure body too. They are recognised by their first words,
  so the answer is the same on every sqlglot the range allows (`LOCK` and
  `WAITFOR` are parse errors on some).
- **Postgres DDL clauses sqlglot cannot parse are carried through (#229).**
  `create table ... tablespace x`, `... with (fillfactor = 90)`, `create
  materialized view ... with [no] data`, a view's `tablespace` / `with (...)`
  before `AS`, and `create index a.i on ...` (a schema-qualified index name) are
  laid out, the clause printed as written on its own line with its keywords
  cased. The rest of the statement goes through the engine and every check; the
  assembled statement must tokenize to the source's tokens, in order.
- **T-SQL DML forms.** `CROSS APPLY` and `OUTER APPLY` take the join layout, for a
  subquery and for a function call (#260). `SELECT ... INTO #tmp` puts `INTO` on
  its own line after the list, and a trailing `OPTION (...)` takes a line of its
  own (#260). `DELETE t FROM dbo.t t JOIN ... WHERE ...` is laid out with the
  `FROM` block a `SELECT` gets. `UPDATE TOP (n)`, `DELETE TOP (n)`, `DELETE ...
  OUTPUT ...` and `INSERT INTO t EXEC proc ...`, which sqlglot cannot parse, are
  laid out around the clause, which is carried as written.
- **T-SQL DDL forms (#261, #257).** `CREATE [UNIQUE] [NON]CLUSTERED INDEX` is
  laid out; its `WITH (...)` and `ON filegroup` take their own lines when the
  statement is over the width. An unnamed table-level `PRIMARY KEY CLUSTERED (...)`
  formats like a named one. SSMS's `ALTER TABLE ... ADD DEFAULT (...) FOR c`,
  `WITH [NO]CHECK ADD CONSTRAINT ...` and `[NO]CHECK CONSTRAINT c` stay on one
  line with their keywords cased. In `CREATE TABLE`, `=` in `WITH (...)` index
  options keeps the spacing it had (`PAD_INDEX = OFF` no longer becomes
  `PAD_INDEX=OFF`), a constraint row over the width puts its key list, `WITH
  (...)` and filegroup on rows of their own (the options wrap at their commas),
  and a column row pushed past the width by the type column moves its
  constraints (`COLLATE ... NOT NULL`) to a row under the type.
- **T-SQL `SPACE(n)` and `DATEDIFF(...)` are laid out as written (#262).** They
  were passed through as "sqlglot cannot round-trip this statement": `SPACE(5)`
  prints as `REPLICATE(' ', 5)` and `DATEDIFF` swaps its arguments and wraps
  them in casts. They, and `DATEDIFF_BIG`, are now plain calls by name.
- **Small T-SQL items (#266).** `SELECT TOP (10) PERCENT WITH TIES a ...` is laid
  out, and `TOP (n)` keeps the parentheses it was written with (it came back
  cased only, with no decline). Alignment counts East Asian wide characters as
  two columns. Two statements written on one line (`select 1; select 2`) are
  split onto their own lines, in every dialect.
- **A T-SQL `SET <option> ON|OFF` is cased whole.** `set nocount on` came back
  `SET nocount on`, because sqlglot reads the option as a column. It is now
  `SET NOCOUNT ON` at the top level and in a procedure body.

- **`SELECT TOP (expression)` keeps its parentheses, and an empty `SELECT` is
  declined by name.** sqlglot drops the parentheses of `top (1 + 1)`, so the
  output read `TOP 1 + 1`, which is not T-SQL, and the semantic check declined
  it. A `TOP` count that is not a number or a variable is now written inside
  parentheses (`TOP (@n + 1)`, `TOP (SELECT COUNT(*) FROM u)`). A `SELECT` with
  no select list was an internal error and is now declined as unsupported.

sqlglot collapses several spellings into one tree and each dialect prints its
own choice, so a statement that used the other one came back respelt, and was
passed through as case-only (or, since the token guard, declined). Each of
these now prints as written, and the statement is laid out.

- **Typed literals** (#217). `date '2026-09-01'`, `timestamp '...'`,
  `time '...'` came back `'2026-09-01'::DATE` or `CAST('...' AS DATE)`. A
  literal written `CAST(...)` or `::` keeps that form too.
- **Function and operator spellings** (#218). `LEN(x)` (Redshift, Snowflake,
  Databricks) no longer comes back `LENGTH(x)`, `CHAR_LENGTH` and
  `CHARACTER_LENGTH` keep their names, `LTRIM(x, chars)`, `RTRIM(x, chars)` and
  `BTRIM(x, chars)` are no longer `TRIM(LEADING ...)`, and `~~`, `~~*`, `!~~`,
  `!~~*` are no longer `LIKE`/`ILIKE` (`b not ~~ 'x'` still prints `NOT LIKE`
  and keeps its NOT). A call is printed under the name it was
  written with whenever that call reads back as the same expression, so the
  same holds for `NVL`, `IFNULL`, `RLIKE(a, 'x', 'i')` and the like; a call
  whose arguments the generator also rewrites (`SUBSTR(a, 1)` prints as
  `SUBSTRING(a FROM 1)`) is still caught and keeps its old behaviour. Two
  current-time spellings in one statement (`CURRENT_TIMESTAMP()` and
  `GETDATE()`) each print as written.
- **DDL and set-operation spellings** (#219). `NULLS FIRST` and `NULLS LAST` in
  an `ORDER BY` are kept when they say what the dialect does anyway (they were
  dropped; laying out `CREATE INDEX` is #224), `UNION DISTINCT`,
  `INTERSECT DISTINCT` and `EXCEPT DISTINCT` are no longer `UNION` and so on, a bare Redshift `IDENTITY` is no
  longer `AUTO_INCREMENT`.
- **Column aliases keep the form they were written with** (#255). `select 1 x`
  stays `1 x` and `select 1 as x` stays `1 AS x`; the layout used to add `AS`.
  The `AS` before a select-list alias is no longer one of the guard's allowed
  respellings. A `PIVOT` or `UNPIVOT` alias is a table alias: `table_alias_style`
  decides its `AS`, where it used to print `AS` whatever the setting said, so a
  bare one declined.

- **`UPDATE ... FROM` with two sources or a join** (#215). `from a, b` and
  `from a left join b on ...` declined as "formatting would change semantics":
  the layout kept only the first source. Every source and join is now laid out
  with the same block a `SELECT` gets (aliases, `ON` and operator columns), so
  13 statements in the trial no longer decline a whole procedure.
- **A set operation with a trailing `ORDER BY`, `LIMIT` or `OFFSET`** (#232).
  `select a from b union all select a from c order by 1` declined as
  `setop arg: order`. The clause now follows the last arm at the statement's
  column. A parenthesised arm keeps its own `ORDER BY` / `LIMIT` inside its
  parentheses. A combined `FETCH` clause, and any combined `LIMIT` under a
  dialect that writes the row count as `TOP`, are still declined by name.

### Changed

Output changes, each with its golden (samples 11, 20, 22, 28, 29, 30, 32, 33
move; every other golden is byte for byte what it was).

- **`keyword_case = "lower"` keeps a T-SQL variable's spelling.** `select @Date from t` was
  declined as a semantic change because `@Date` was lowered; it formats now.
- **Faster (#258).** Opaque regions (strings, comments, dollar quotes) are
  scanned once per text instead of once per character per pass, each distinct
  text is tokenized once, and the safety check compares trees node by node
  instead of rendering both to strings (it tells apart exactly what the string
  comparison did; `tests/test_same_trees.py`). Output is byte for byte what it
  was over the samples, fixtures, corpus and the field-report repros. CPU
  seconds, best of two runs, 500-file benchmark tree (`tools/benchmark.py`) and
  a 2,000-line routine: `--check` 5.33 s to 4.16 s, plpgsql function 3.10 s to
  2.50 s, T-SQL procedure 2.46 s to 2.12 s (about 20 percent less). That is not
  back to 1.3 speed: parse trees are not cached (a copy costs as much as a parse
  for a text parsed once or twice, and it measured slower), so the remaining time
  is sqlglot's own tokenizing and parsing. A process pool for multi-file runs is
  the next step.
- **The token guard's keyword list is fixed (#277).** `keyword_case` may change
  a word only when it is in `src/sqlalign/keywords.py`, generated by
  `tools/gen_keywords.py` (790 to 898 words per dialect, down from 911 to 1,080
  scraped from sqlglot's parser source at run time), so it no longer moves with
  the sqlglot version or needs its `.py` files. Common names (`name`, `type`,
  `value`, `level`, `data`, `key`, `role`, `source`, `target`, `count`) are not
  keywords. Variables (`@Date`, plpgsql locals), JSON path keys (`v:name`) and
  user type names (`cast(a as Name)`) are compared case-sensitively by the token
  check alone.

- **`INSERT` column lists** (#222). A list that fits the width stays on the
  `INSERT INTO` line (`INSERT INTO z (id, name, created_at)`), a single column
  included. A longer one takes the `CREATE TABLE` block: the paren ends the
  first line, the first column is indented four, the rest lead with `  , `, and
  `)` sits alone. The old `(  id` / ` , name)` shape, 291 lines in 183 trial
  files, is gone.
- **`MERGE`** (#223). `WHEN ... THEN <action>` is one line, and the action's
  `SET`, column list and `VALUES` are indented two under it; the `INSERT` column
  list and the `VALUES` tuple follow the `INSERT` rule above. Aliases follow
  `table_alias_style` exactly as in a `SELECT` or an `UPDATE`, so `a.t AS target`
  prints `a.t target` by default and `a.t AS target` with `--table-alias-style as`.
  A `MERGE` written without `INTO`, with `BY TARGET`, or with `INSERT DEFAULT VALUES`
  (which sqlglot reads as a column named `default`) is declined by name; the first
  two came back respelt. Under a river, a branch's `SET` stays two columns in with
  its column list and `VALUES`.
- **`FROM (VALUES ...)` and `JOIN (VALUES ...)`** (#220). One row per line with
  the leading comma `INSERT ... VALUES` uses, the closing paren on its own line
  followed by the alias, which keeps the form `table_alias_style` gives it (bare
  by default). A single row stays on one line. A `VALUES` join source, which
  declined as `join: non-table`, is laid out. A derived `VALUES` with a bare
  alias no longer declines under Postgres.
- **No blank line after the last CTE inside `CREATE ... AS` or an `INSERT`**
  (#241). The blank line made one statement read as two there. A top-level
  `WITH ... SELECT` keeps it, as does the blank line between two CTEs and a
  `WITH` before an `UPDATE` or `DELETE`.
- **Two statements on one line are split onto their own lines, in every dialect** (#266).
  This is an output change for files 1.6 formatted: a file with `select 1; select 2` on
  one line now comes back with the second statement on its own line.
  `select a from t; select b from u` kept `; select` on the first statement's
  last line; it now breaks there, under the same blank-line rule as any two
  statements. The break happens only when at least one of the two statements is laid
  out; between statements the tool leaves as written (verbatim, declined, skipped,
  case only) the text stays exactly as it was, so `--check` still passes on them.
  No golden moves: none wrote two statements on a line.

Long rows now wrap at the width (#224, #225, #226, #256). Nothing that already
fit moves, and no golden changes; width `0` still never breaks for length.

- **A chain of one operator in a select item** (`AND`, `OR`, `+ - * / %`, `||`)
  that passes the width breaks before each operator, one operand to a row, the
  operators hanging to the left of the operands and ending under the leading
  comma. A `CASE` operand over the width takes the multi-line `CASE` layout, as
  does a call around a single `CASE`. The alias goes on the last row, so the
  alias column is no longer set by the length of the whole chain. Trial case S4
  (`S4a`, `S4b`, `S4d`, `S4e`): 389 lines over 160 columns, one of 9,379. An item
  that carries a comment, and a chain the generator spells differently from
  `operand operator operand`, stay on one row.
- **A long `IN (...)` list in `WHERE`, `HAVING`, `QUALIFY`, a JOIN `ON` or a select
  item** stacks one value per line, the way an `INSERT` column list does (`S4c`).
- **A scalar subquery to the right of `=`, `!=`, `>`, `>=`, `<` or `<=`** in
  `WHERE`, `HAVING` or `QUALIFY` is laid out like a query when the row passes the
  width (#256). In a JOIN `ON`, a long `IN (...)` list, a scalar subquery and an `IN (SELECT ...)` hang from the row
  instead, since the ON column is not known until alignment.
- **`CREATE INDEX`** breaks before `ON` when the head passes the width, stacks
  the column list when the `ON` row still does, and puts `INCLUDE`, `WITH` and a
  partial index's `WHERE` on lines of their own (`S4f`, and `N6g`, which is laid out and no longer
  only cased). With the width off the `WHERE` no longer drops to its own line.
- **`ALTER TABLE` with one action** that passes the width puts the action under
  the head, as several actions already did.

- **`--check --max-declines N` exits `3`, not `1`, when more than N statements
  declined. This changes what a CI job sees (#264).** Exit `1` now means only "a
  file would change" (or `--lint` found something), so a step that tells "needs
  formatting" from "cannot format" can finally do it. A job that gated on
  `--max-declines` and treated any non-zero code alike keeps failing; one that
  matched exit `1` for it must match `3`. An internal error on a statement
  (`internal formatter error` on stderr) now exits `2`, where it used to exit `0`.
  When several apply the run returns `2`, then `3`, then `1`. A file whose only
  problem is a parse error still exits `0` without `--max-declines`: that is the
  documented contract. The README and the CLI guide carry the full table.
- **Every warning names a line (#265).** `line N: ...` starts each one, and a
  parse error gives the line and token sqlglot failed on, not the statement's
  first line. A `CREATE` sqlglot kept as raw text is named `unparsed procedure`,
  `unparsed function` or `unparsed statement` in the warning and in `--report`,
  not `CREATE`, and is no longer offered as a construct to ask for. Under the
  default dialect, a statement with `[x]`, `TOP n` or a `GO` line that fails to
  parse says `try --dialect tsql`.
- **`--report` adds a `handled` percentage (#239):** everything except a decline,
  which is what `--max-declines` measures. The four buckets are unchanged.
- **`--show-config` runs without a file** and reports the current directory (#239).

- **T-SQL procedure layout (output-changing).** The body is indented one level
  under `BEGIN`, `END` gains no `;` (it keeps the terminator you wrote), `AS`
  stays on the line you wrote it on instead of always moving to its own line, no
  blank line is forced after `BEGIN` or around every statement (a blank line
  separates a multi-line statement from its neighbours, and a blank line you
  wrote stays), and a `WITH EXECUTE AS` / `WITH RECOMPILE` line is followed by
  `AS` on the same line when you wrote it so. Golden 28 changes with it. A
  Postgres `$$` body is unchanged. (#249)
  `RETURN`, `THROW`, `BREAK` and `CONTINUE` are kept as written (keyword cased)
  and no longer counted as declines; `--report` counts a procedure's body
  statements. A comment on the `AS` line still passes the procedure through,
  named.

### Decided

- **An alignment column is not capped.** Both field reports asked to limit how far
  the house alignment pushes text right. It stays uncapped: over the corpus (48
  files, 5 dialects) only 4 of the 396 lines over 100 columns come from alignment
  padding alone; the rest are unformatted input (330) or long calls, strings,
  JOIN ON conditions and windows. Wrapping the long item (above) is what shortens
  the column.

### Added

- **`neq_style = "preserve"`** (`--neq-style preserve`) keeps `<>` or `!=` as
  each statement wrote it, like `decimal_style = "preserve"` does for the
  fixed-point type (#240). The default stays `!=`. Each comparison keeps its own
  spelling, also when one statement writes both. `--print-sqlfluff-config` maps it to sqlfluff's `consistent`.

### Fixed

- **A comment beside a plpgsql `IF` / `ELSIF` condition keeps its row (#242).** An
  own-line comment before `THEN` was joined onto the `IF` row as a trailing comment
  (`if p > 1` / `-- only when big` / `then` came back `IF p > 1 -- only when big`),
  and a comment before the condition went onto the `IF` row too. Both stay on a
  line of their own. A condition with a comment ahead of it or inside it is written
  as it was, line breaks included, and the rest of the `IF` is laid out as usual:
  it is no longer reported as a decline. A `/* */` comment that ends the line after
  `THEN`, `ELSE` or `BEGIN` stays on that row, as a `--` comment already did, and an
  own-line `/* */` comment above a body statement stays above it instead of
  declining the statement. A `WHEN` handler condition is treated the same, and
  `THEN` no longer lands on the row of a line comment.
- **A T-SQL string on the left of `=` in a select list is an alias.** `SELECT
  [My Col] = a, N'x' = c` left `N'x' = c` out of the `=` column, and `'x' = c` as
  a comparison. A comparison cannot stand alone in a T-SQL select list, so both
  are `alias = expr` and join the column.
- **A `CASE`, window or subquery that is the first select item after `DISTINCT` or
  `TOP n` hangs from where it starts.** Its later rows hung from the item column,
  as if the head were not there (`SELECT DISTINCT TOP 5 CASE WHEN ...` put the
  second `WHEN` 15 columns left of the first).
- **A doubled quote in a Redshift string, and a `; --` inside a string.**
  `comment on view a.b is 'Today''s snapshot'` came back as `'Today\'s snapshot'`
  under `--dialect redshift`, which the token check declined, and a string whose
  respelling the file check caught passed the whole file through. A Redshift
  literal holding `''` now keeps it. When the file check fires it now passes
  through only the statement whose output changed a literal or comment, and
  names it, instead of the whole file. A `; -- x` inside a string literal
  (`update t set note = 'x; -- y'`) was cut as a trailing comment and raised an
  internal error; the trailing comment is now found with the splitter's scanner,
  which knows strings, quoted names and comments. A T-SQL computed column
  (`[Calc] AS ([Amt]*(2)) PERSISTED`) is declined by name instead of raising
  `AttributeError`.
- **T-SQL identifiers keep the delimiters they were written with.**
  `select c from t where c = "hello"` came back `WHERE c = [hello]`. Under
  `SET QUOTED_IDENTIFIER OFF` `"hello"` is a string, so the output compared the
  column to a different thing. `"x"` stays `"x"`, `[x]` stays `[x]` and an
  unquoted name stays unquoted, in every position, with escapes (`"a""b"`,
  `[a]]b]`) as written. Other dialects are unchanged. (#247)
- **A user-defined function keeps its case.** `fn_Split(@list, ',')` came back
  `FN_SPLIT(...)`, `Split(@s, ',')` came back `SPLIT(...)`, and
  `dbo.udf_GetTotal(...)` in a T-SQL `Total = ...` select list came back
  `dbo.UDF_GETTOTAL(...)`, which no longer resolves on a case-sensitive or
  binary collation. A function name is now cased (upper, or lower under
  `--keyword-case lower`) only when it is a built-in, and never when it is
  schema-qualified. Under `--dialect tsql` a name is a built-in only if it is in
  Microsoft's list of Transact-SQL functions. Under Postgres, Redshift,
  Snowflake and Databricks it is a built-in if sqlglot's parser knows it for the
  dialect or the vendor's function reference lists it (`jsonb_build_object`,
  `nextval`, `from_json`, `stack`, ...), so the output no longer depends on the
  installed sqlglot. Procedure bodies follow the same rule. Only the call itself
  is protected: `dbo.Left(a, 1)` no longer stops a `LEFT JOIN` or a built-in
  `count(*)` in the same statement from being cased. The safety check that
  compares input and output now sees a changed case in a user function's name,
  so a formatter bug there declines the statement instead of shipping it.
- **A comment that leads the next code stays above it.** A comment on its own
  line, or after only a `,`, `AND`, `OR` or a clause or join keyword on its line
  (`, -- about b`), introduces the code after it, but was re-attached to the
  end of the row before, so it annotated the wrong code
  (`WHERE c = 1 -- next filter explained here`). It now prints on a line of its
  own directly above the row it leads, at that row's indent: before a condition,
  a join, a select item, a `FROM`, `WHERE`, `GROUP BY`, `HAVING` or `ORDER BY`
  clause, and after the last line of a statement. Where there is no row to put
  it above, the statement passes through unchanged: an own-line comment right
  after a clause keyword or inside a join clause head, before `LIMIT`, at the
  end of a CTE body, or before the terminating `;`.
- **The comment check now compares position.** Per comment it records whether
  the comment leads the next code or trails the previous, and which token it is
  about, and a statement whose output changes either passes through. Comments
  inside `$$` bodies are outside this check, so they are still compared by
  text only.
- **A bare alias that is the next statement's first word is declined (T-SQL).**
  T-SQL does not require `;`, so `select @rc = 0` followed by a line starting
  `delete from t` was read as `0` aliased `delete`, and written back as
  `SELECT @rc = 0 AS delete`, which does not compile. The same happened to a
  table alias: `FROM t` followed by `commit` became `FROM t AS commit`. Under
  `--dialect tsql`, a bare column or table alias (no `AS`) now declines the
  statement, byte-identical with a warning, when it is spelled as one of
  Microsoft's documented T-SQL reserved keywords (or `GO`, `THROW`) or sits on a
  later line than the expression it follows. It applies inside procedure
  bodies, after `UNION`, in subqueries and CTEs. Statements without a `;` are
  now cut before they reach the guard (next entry), so at the top level it
  mostly fires for a word the splitter does not know and inside a procedure
  body, which is kept whole. Known limit: a bare alias wrapped onto its own line
  is still declined, because the guard cannot tell it from such a word. Other
  dialects require `;`, so they are not affected.
- **A statement whose tokens change is declined.** After a statement is laid
  out, its tokens are compared with the input's, one for one and in order,
  case-sensitively, ignoring whitespace and comments. The only differences
  allowed are the ones a setting or a documented behaviour asks for: the case of
  a dialect keyword, a built-in type name or a built-in function called as a
  function (`keyword_case`; any other name, such as a type of your own, a window
  name, a collation or a JSON key, must keep its case, except a name spelled
  like a dialect keyword, which only the tree comparison checks), the letter
  before a
  literal's quote, `<>` against `!=` (`neq_style`, unless it is `preserve`),
  `numeric` against `decimal` (`decimal_style`), `AS` before a table alias
  (`table_alias_style`), a `NOT` that
  moves onto the operator it negates (`NOT x IS NULL` printed `x IS NOT NULL`),
  the fixed property order of a `$$` function header, the upper-case item of a
  body's `GET DIAGNOSTICS`, and one `;` added at the end of a statement that had
  none. The `AS` rule applies only where the input has the table alias bare, by
  position. Anything else declines the statement with a message naming the first
  pair, such as `token changed: '"hello"' -> '[hello]'`. The check reads inside
  `$$` bodies. It closes the gaps the tree comparison leaves: a user function's
  case swapped between two calls, a body's grammar word cased as a user call,
  and a double-quoted name printed in brackets under T-SQL.
  What now declines that formatted in 1.6: `GROUP BY ROLLUP(...), c` under
  sqlglot before 30.36, which reorders the grouping sets.

## 1.6.0

1.6 lays out much of what 1.5 left alone. One change reaches files 1.5
already formatted: a blank line now separates two multi-line statements when
the first ends with a same-line comment (`...; -- note`). Of the 33 golden
samples, one moves: #31 gains that blank line.

### Newly formatted

- **Comments inside a CTE, an `INSERT ... SELECT` or a `CREATE TABLE ... AS`.**
  A comment anywhere in those passed the whole statement through. Each query
  now gets the same comment rows a top-level SELECT has. A comment between two
  CTEs, or in an `INSERT` column list, still passes through.
- **One type spelled two ways in a statement** (`decimal` and `numeric`, `int`
  and `integer`, T-SQL `real` and `float`): each keeps its own spelling.
- **`NOW()`, `GETDATE()`, `SYSTIMESTAMP()`, `SYSDATETIME()`** print as written in
  every dialect. Postgres `NOW()` had come out `CURRENT_TIMESTAMP`, and T-SQL
  `SYSDATETIME()` as `GETDATE()`.
- **`OFFSET n ROWS FETCH NEXT m ROWS ONLY`** in Postgres and Snowflake.
- **`IN (subquery)` in a `JOIN ... ON`**, when it is short enough to stay on its
  row.
- **Snowflake:** `SELECT TOP n`, `MINUS`, and `x NOT IN (subquery)`.
- **Databricks:** `LATERAL VIEW`, `INSERT OVERWRITE` and `INSERT INTO TABLE`,
  and `CREATE FUNCTION` (SQL `RETURN` and Python `AS $$ ... $$`, its body kept
  byte for byte).

### Fixed

- A comment inside a subquery's `WHERE` could be attached to the outer
  `WHERE` and printed on its row. The clause finders now look only at the
  query's own level, and such a comment passes through.
- A comment after `RETURNING`, `ON CONFLICT` or `WITH [NO] DATA` now passes the
  statement through rather than moving onto the query's last row.
- A table alias before `PIVOT` or `TABLESAMPLE` declines as unsupported rather
  than as a sqlalign bug.

## 1.5.0

Two new dialects: `--dialect snowflake` and `--dialect databricks`. Output for
Postgres, Redshift and T-SQL changes only where 1.4 declined a statement or
left it unchanged: all 29 of their golden samples are the same.

### Snowflake

- `QUALIFY`, `DATEADD`, `CREATE OR REPLACE`, `MERGE` and the common DDL lay out.
- `//` is a line comment, the same as `--`, everywhere one is recognised: in
  layout, before a statement, after its `;`, and as `// sqlalign: skip`.
- `$$...$$` is a string, kept in the quotes you wrote. Keyword casing does not
  reach inside it, and it is never laid out as a body.
- `CURRENT_DATE` and `CURRENT_TIMESTAMP` keep or drop their `()` as written,
  a bare `NUMERIC` gains no default precision, and `DATE_TRUNC('month', …)`
  keeps the unit's case.
- Cased only: `TOP`, `FETCH NEXT`, `MINUS`, `x NOT IN (subquery)`. Passed
  through: variant paths with `LATERAL FLATTEN`, `CLONE`, `TRANSIENT`.

### Databricks

- Backtick names, `"..."` and `r'...'` strings are kept as written.
- `CREATE TABLE … USING delta`, `PARTITIONED BY`, `CLUSTER BY`, `LOCATION`,
  `COMMENT` and `TBLPROPERTIES` take a line each, in the order written.
- `MERGE … UPDATE SET *` / `INSERT *`, `WHEN NOT MATCHED BY SOURCE`, `RLIKE`,
  `DATE_SUB`, `INTERVAL 1 HOUR` and `GROUP BY ALL` lay out as written.
- A `$$ … $$` Python function body is never split at its `;`.
- Cased only: `NOT RLIKE`, `named_struct`/`array`/`map`. Passed through:
  `LATERAL VIEW`, `INSERT OVERWRITE`, `OPTIMIZE`, `STORED AS`, `CREATE FUNCTION`.

### Newly formatted in every dialect

- A function whose leading comment mentions `$$` (Postgres, Redshift). The
  comment's `$$` was taken for the body's opening tag.
- SSMS-scripted T-SQL tables with bracketed types (`[id] [int] NOT NULL`),
  which came back unchanged. The bracketed names are kept as written.

### Fixed

- The comment scanner now uses the statement splitter's quoting rules for each
  dialect: Redshift `'a\' -- x'` and T-SQL `[a--b]` are no longer misread
  as holding a comment.
- T-SQL `$x$` is no longer read as a dollar quote, so a name containing `$`
  does not swallow the rest of the file.
- The file-level literal check compared a `"..."` or `$$...$$` literal
  case-folded, so it could not see a case change inside one.
- A table alias before `PIVOT` or `TABLESAMPLE` (`FROM t AS x TABLESAMPLE …`)
  now declines as unsupported. It had been caught by the safety check and
  reported as a sqlalign bug.

## 1.4.0

1.4 changes output. Run over SQL that 1.3 already formatted, it changes type
names and a few expressions the layout did not own before. Of the 29 golden
samples, one moves: #27 keeps the `int` and `decimal` it was written with.

### What moves in files 1.3 formatted

- **Type names print as you wrote them.** `int` stays `INT` and `integer`
  stays `INTEGER` in every dialect. `character varying`, `double precision`
  and `timestamp with time zone` keep their words. T-SQL `timestamp` no
  longer becomes `ROWVERSION`. 1.3 printed sqlglot's spelling for the dialect,
  and its safety check excused any synonym. That check now compares type names
  as written.
- **`decimal` and `numeric` keep your spelling.** `decimal_style` gains
  `"preserve"`, the new default. Set `decimal_style = "NUMERIC"` to keep 1.3's
  output.
- **NOT follows the operand** where sqlglot printed the expression (a CASE
  condition, a select item, an index predicate) under Redshift and T-SQL:
  `x IS NOT NULL` and `x NOT IN (...)`, as WHERE already printed them. An
  explicit Postgres `NOT x IS NULL` stays.
- **`EXISTS (`** takes a space everywhere.
- **A table alias inside an expression-level subquery** follows
  `table_alias_style`.
- **A subquery in a CASE condition** is laid out over lines, as in WHERE.
- **A WITH inside a subquery or a CTE body** is indented with it. It started
  at column 0.

### Newly formatted

These passed through unformatted in 1.3.

- `BEGIN`, `COMMIT`, `ROLLBACK`, `END` and `ANALYZE`, cased from their source.
- `CREATE TABLE IF NOT EXISTS`, `TEMP` and `TEMPORARY` tables, Redshift CTAS
  with `DISTSTYLE`/`DISTKEY`/`SORTKEY`, Redshift `WITH NO SCHEMA BINDING`, and
  `CREATE VIEW v AS ( SELECT ... )`.
- Redshift `TEXT`. sqlglot prints it as `VARCHAR(MAX)`, a wider column, so 1.3
  had to decline it.
- T-SQL `REAL` and `NTEXT`, which 1.3 declined on sight; `WITH (NOLOCK)` after
  an alias; `ON [PRIMARY]`; `CREATE OR ALTER PROCEDURE`; `WITH EXECUTE AS` and
  `WITH RECOMPILE`.
- Functions marked `STABLE`, `IMMUTABLE`, `VOLATILE`, `SECURITY DEFINER` or
  `SECURITY INVOKER`, and `$$` bodies with several `DECLARE` entries.
- `keyword_case = "lower"` with a Redshift backslash-escaped string.

### `--report`

- Only statements the layout ran on count as formatted. The rest are named:
  **cased only**, **unchanged** and **verbatim**, each shown when present.
- Session and maintenance commands sqlglot cannot parse (`VACUUM`, `SET ROLE`,
  `CALL`, `EXPLAIN`, `UNLOAD`, `ALTER ... OWNER TO`) count as verbatim. They
  print no warning and never count against `--max-declines`. Any other
  statement sqlglot cannot parse still declines with a warning.
- A warning fits on one line, and the semantic-change warning asks for a bug
  report, since that one means sqlalign got something wrong.
- The Python API's `FormatResult` gains `outcomes`.

### Fixed

- The GUI's test suite hung under Tk 8.6 (Python 3.10 and 3.11 from
  python.org). The GUI also stops its background timer however its window
  closes.

## 1.3.1

**If you format T-SQL, upgrade.** In every earlier release with T-SQL support,
a `GO` line inside a string literal or a block comment split the batch, and
sqlalign wrote blank lines into the literal. SQL Agent job steps and dynamic
SQL carry exactly this. The safety check cut both sides at the same false `GO`,
so it reported nothing. 1.3.0 stays on PyPI: yanking it would install 1.2.0,
which has the same bug.

The rest of this release fixes files that failed on first contact: SSMS files,
Windows encodings, Redshift escapes, and procedure bodies.

### A new check covers the whole file

Every check before 1.3.1 ran per statement, on the pieces the splitter cut, so
a wrong cut was invisible to all of them. sqlalign now compares every string
literal and every comment in the output against the input, across the whole
file, including those inside `$$` bodies and after `EXEC` or `CALL`. If any
differ, the file comes back unformatted with a warning.

### Fixed

- **`GO` inside a string (T-SQL).** sqlalign finds `GO` lines the way the
  tokenizer does, skipping strings and comments.
- **`\'` in a Redshift string.** sqlalign read `'it\'s'` as ending at the
  backslash, so every statement after it declined. In a Redshift procedure body
  the same misreading wrote blank lines into the literal. Backslash escapes now
  follow the dialect: Redshift has them, Postgres only in `E'...'`, T-SQL never.
- **SSMS headers (T-SQL).** `SET ANSI_NULLS ON` / `GO` / `SET QUOTED_IDENTIFIER
  ON` / `GO` above a procedure declined as unsupported `SET`, because sqlalign
  looked for procedures before splitting on `GO`. It now splits on `GO` first.
- **`TRY`/`CATCH` procedures (T-SQL).** A procedure written `AS BEGIN TRY ...
  END TRY BEGIN CATCH ... END CATCH` was cut after `END TRY`. A `CREATE
  PROCEDURE`, `FUNCTION` or `TRIGGER` now runs to the end of its batch, as SQL
  Server reads it. A `-- sqlalign: skip` above a procedure now covers the
  procedure, and `GRANT CREATE PROCEDURE` no longer counts as one.
- **UTF-8 on Windows.** Files, stdin, stdout and `--lint` use UTF-8 whatever
  the code page. Valid UTF-8 had failed as "not valid UTF-8", and `--stdout`
  wrote CRLF for LF input.
- **Byte-order mark.** The first statement of an SSMS-saved file failed to
  parse because the BOM reached the parser. sqlalign sets the BOM aside and
  writes it back.
- **`SET` with a comment beside it** declined in every dialect. It formats.
- **`SET NOCOUNT ON` in a T-SQL procedure body** printed the whole procedure in
  its place, and the statement declined. It formats.
- **Procedure body line breaks.** A body statement the layout engine does not
  handle (a CTAS, `CREATE TABLE`, `RAISE`) was joined onto one line, thousands
  of characters long in real files. sqlalign now cases its keywords and keeps
  its lines.
- **Array subscripts (Postgres, Redshift).** `a[b[1]]` swallowed the statement
  after it.

### Known limits: T-SQL procedures

Procedure support is partial. A procedure with `IF` or `WHILE` in its body, a
`TRY`/`CATCH` block, or header options such as `WITH EXECUTE AS` passes through
unformatted with a warning. 1.4 works on these.

## 1.3.0

The release is in two halves. The first is what sqlalign now does that it did
not: statements it used to pass through now format, and a selection can be
formatted on its own. The second is four things it was doing to your files that
it should not have been, all found by auditing rather than reported, all silent,
and all now either fixed or declined.

### Statements sqlglot cannot print as written now format anyway

1.2 stopped sqlalign respelling statements, by passing them through when the
render would have changed a spelling. Honest, and it meant `ALTER COLUMN x TYPE
text`, `DROP FUNCTION f()`, `ADD COLUMN c integer array` and `SET search_path TO
public` did not format at all.

They now format the one way that cannot lose a spelling: from the source text,
changing nothing but the case of the keywords. Nothing is rebuilt, so nothing
can be respelt.

Telling a keyword from an identifier is the whole of it, and neither obvious
answer works -- the tokenizer types `add`, `to` and `local` as ordinary words in
exactly these statements, and the keyword table says `year`, `name` and `value`
are keywords, so it would rename your columns. The parse tree separates them:
what you wrote as a name or a value is a node in it, and the grammar around it
lives in sqlglot's generator, on no node at all. A word you used both ways keeps
the case you gave it.

`SET ROLE reporting` and its relatives still pass through. sqlglot cannot parse
them, so there is no tree to ask, and every word in one would read as grammar --
which would rename the role.

### `--lines`: format a selection

```console
$ sqlalign --lines 40:58 models/orders.sql        # just those lines
$ sqlalign --lines 12 --lines 40:58 orders.sql    # two selections
$ sqlalign --diff --lines 40:58 orders.sql        # review before writing
```

The unit is the statement, not the line: half a statement does not parse, so a
range starting or ending inside one formats it entire. Everything outside comes
back byte-identical, blank lines included -- asking about line 12 is not asking
for the spacing at line 40 to be normalised.

This is for adopting sqlalign on a repository nobody wants to reformat in one
commit: format the lines your change touches, and the review stays about your
change. An editor that hands over the selected text rather than line numbers --
a visual selection piped through `:!` in vim -- wants `sqlalign -` instead.

### `--sqlfluff-config`

    sqlalign --lint --sqlfluff-config ~/company/.sqlfluff models/

Points `--lint` at a config outside the repository, which is the shape a shared
company ruleset actually has: one file, many checkouts, no copy per repo. Without
it, `--lint` discovers a config by walking up from the file and falls back to a
generated one. `--lint` reports; it has never called `sqlfluff fix`.

### A comment on its own line no longer costs you the whole procedure

An own-line comment inside a `$$` body sent the entire procedure through
unformatted. The clause splitter glues such a comment to the statement below it,
so the plain-clause renderer saw a comment with code after it -- which has no
faithful one-line rendering -- and declined. A procedure that reads

    begin
      -- clear the staging table
      delete from staging;

is the ordinary way people write plpgsql, and this made it unformattable.

It is faithfully renderable, just not on one line. The comment now stays on its
own line above the code, exactly as written. The same merged comment was also
hiding the keyword the body parser dispatches on, so an `IF` behind a comment
was neither recognised as a block nor found as the `END`, and the procedure
declined a second time as malformed.

What still declines is the one shape with no faithful rendering: a comment with
code after it on the same line.

### Declines are named in SQL rather than in Python

`SET ROLE reporting` and `RESET ROLE` reported as `unsupported construct
(Command)`. `Command` is sqlglot's catch-all for syntax its parser does not
model, so it named the fallback rather than the statement, and named every
unrelated construct that lands there the same way. `SET search_path TO public`
had the milder version: `Set`, a class name where SQL was meant.

They are now named for the keyword the statement starts with, checked against
the dialect's own vocabulary. sqlglot's accompanying log line -- `'SET ROLE
reporting' contains unsupported syntax. Falling back to parsing as a
'Command'.` -- no longer reaches the CLI's stderr, since sqlalign reports the
same statement by name and with the text it passed through. The library leaves
that logger alone.

### Corrections

Each of these changed a file without saying so.

**If you ran 1.2 or earlier over procedures or intervals, your files may already
carry these changes.** Measured against 1.2.0 rather than described from memory:

| What 1.2 and earlier did | Still valid SQL | Meaning changed |
|---|---|---|
| `interval '14 days'` came back as `INTERVAL '14 DAYS'` | yes | no (interval units are case-insensitive) |
| `LANGUAGE 'plpgsql'` came back as `LANGUAGE plpgsql` | yes | no |
| `$BODY$` came back as `$body$`, under `keyword_case = "lower"` only | yes | no (both ends moved together) |
| `DECLARE n int; -- note` came back with the comment keyword-cased and a `;` inside it | yes | no (comment text only) |
| A `LANGUAGE sql` body's last statement lost its terminator into a trailing comment | yes | no (a final statement needs none) |
| **`$café$ … $café$` had its CONTENTS reformatted** | yes | **yes (the string literal changed)** |

Only the last one altered anything a query would return, and only if you use a
dollar-quote tag containing non-ASCII characters, which is legal and rare. The
rest are byte differences in valid SQL that means what it meant.

To find the last one, look for a non-ASCII dollar tag:

```console
$ grep -rlP '\$[^\x00-\x7F$]+\$' --include='*.sql' .
```

For the rest, your version control already has the answer: the diff from the
commit where sqlalign first ran over a file is the complete list of what it
changed, and none of it needs undoing.

### The token guard was blind to case inside a string literal

1.2 added a token census so a statement sqlglot's parser silently respells is
passed through instead. It uppercased every token before counting, string
literals included -- so a change inside one was invisible to it, and to the other
two checks as well: `INTERVAL '14 days'` parses to `Var(DAYS)`, identical tree
either way, so `ast_equal` could not see it and neither could the census.

`INTERVAL '14 days'` had been going out as `INTERVAL '14 DAYS'` in every release
up to and including 1.2, with nothing declining. Literal content is now compared
as written.

Closing that alone would have stopped `interval '14 days'` formatting at all,
since the spelling is gone from the tree by the time the renderer runs. It is
restored from the statement's own source instead, so the common case formats and
keeps what the author typed. Case only, looked up in the statement being
rendered -- a substitution cannot introduce a spelling the author did not write,
and if one somehow did, the census now sees it. A statement that writes the same
literal two ways offers neither spelling, since either choice would respell the
other, and a `$$` body is exempt from the census that would otherwise catch it.

### The rewrite guard now reaches inside a procedure body

1.2's census could not run on a statement carrying a `$$` body. The tokenizer
sees a body as one token, so comparing the whole statement sees nothing inside
it, and comparing the body's own tokens compares a laid-out body against an
unformatted one. So bodies were excluded, and a respelling inside a procedure
had nothing catching it -- which is how `INTERVAL '14 days'` shipped as
`'14 DAYS'` from inside one.

Each clause is now compared against the clause it was rendered from, using the
split the structural check already relies on. Three things had to change first,
and the third is a behaviour change worth naming: **`LANGUAGE 'plpgsql'` keeps
its quoting.** It was being normalised to the bare form, which is a respelling,
and this was the last place the engine still performed one on your behalf.

A procedure that respells is passed through rather than cased from source: one
clause would cost every other clause in the body its layout.

### Three fixes around dollar-quoted bodies

Tagged dollar quotes (`$func$` rather than bare `$$`) were already a working
case, and auditing that path found three defects, two of which had nothing to
do with tags.

**A non-ASCII tag changed your data.** Postgres says a dollar-quote tag follows
the rules for an unquoted identifier, and those are not ASCII-only: `$café$` and
`$ñ$` are legal. sqlalign's pattern was ASCII-only, so it did not see the region
as a quoted one at all, so the file was cut at a `;` *inside* the literal and the
fragments formatted as SQL. A `<>` inside a `$ñ$ … $ñ$` string came back as `!=`,
with the warnings still reporting "passthrough". The pattern now follows
Postgres, and it has one definition rather than the two that had to be found and
widened separately.

**`keyword_case = "lower"` lowered the tag itself.** `$BODY$` shipped as
`$body$` at both ends, silently: valid SQL, which is why nothing objected, but
not what you wrote. Neither safety layer could see it, since sqlglot's `Heredoc` does
not record the tag and the census excludes it. The `dbt` preset sets that case,
so it reached everyone using it.

**A comment inside a body was outside the comment guard.** `comment_text`
returned `[]` for an entire procedure, because a body is one token and it did not
descend. `comments_equal` was therefore vacuously true for anything in one, and
`DECLARE n int; -- count from the source table` shipped as
`-- count FROM the source TABLE;`, keyword-cased, with the terminator inside the
comment. Both the guard and `_render_declare` are fixed; this one affected bare
`$$` too.

Putting the guard in place immediately caught a second instance on the other
rendering path: `_render_sql_stmt` appended the terminator to the raw clause, so
a `LANGUAGE sql` body reading `select 1 -- why` shipped as `SELECT 1 -- why;`
with the statement left unterminated. Also fixed.

### Fixed

- **`REVOKE` declined while the `GRANT` above it formatted.** Not a modelling
  gap -- REVOKE parses to its own node and renders on one line exactly as GRANT
  does. It was missing from the layout dispatch, and a permissions script is
  where the asymmetry shows.

## 1.2.0

### sqlalign no longer respells your statements silently

The safety net compares output against input as a syntax tree, under the same
sqlglot. That is blind to a rewrite sqlglot's own parser performs: two spellings
collapse to one node, so printing either compares equal. Twenty statements went
through changed, with no decline and no warning -- `ADD COLUMN c INTEGER ARRAY`
came back as `INT`, `DROP FUNCTION f()` lost the signature that names the
overload, `WITH CSV HEADER FORCE QUOTE a, b` became three options where the
author wrote one, and T-SQL `SET (LOCK_ESCALATION = AUTO)` gained an invented
`WITH (...)` that SQL Server does not accept.

Each statement's tokens are now counted either side of formatting, and one that
gained or lost a token is passed through byte-identical instead. Nothing here is
a hand-kept list of allowed differences: type synonyms are derived by asking
sqlglot which spellings parse to the same node, so a new dialect or a renamed
type is followed rather than disagreed with, and the three settings that choose
a spelling are normalised away because choosing is their job.

Order is deliberately not compared. The tree already catches anything that
moved, so the two checks divide the space -- and comparing order here would
decline `GROUP BY ROLLUP(a, b), c` printed as `GROUP BY c, ROLLUP(a, b)`, which
is the same grouping sets.

### Fixed

- **T-SQL paging emitted invalid SQL.** `OFFSET 10 ROWS` came back as
  `OFFSET 10`, which SQL Server rejects. `Offset` records only the number, so
  the AST check could not tell the spellings apart; the keyword is now emitted
  where the dialect requires it, asked of sqlglot rather than hardcoded.

### `dialect` is a config key

```toml
# redshift-warehouse/.sqlalign.toml
dialect = "redshift"
```

Resolved per file from the config nearest it, so one command -- one editor
action, one pre-commit hook -- can span a Postgres repository and a Redshift one
and be right in both. `--dialect` still overrides for a one-off run.

This is not the auto-detection sqlalign refuses to do. Sniffing a file cannot be
covered by the safety guarantee; declaring the engine in a file your team
reviews is the opposite of a guess, and more explicit than a flag typed into an
editor's tool settings and never looked at again.

### Fixed

- `CREATE OR ALTER VIEW` came back as `CREATE OR REPLACE VIEW` under T-SQL --
  Postgres syntax written into a T-SQL file, which the AST check could not
  reject because both spellings parse to the same `replace` flag.

## 1.1.0

### The guarantee now covers comments

Every statement was already re-parsed and compared as a syntax tree. Comments are
not in that tree (sqlglot hangs them off tokens), so the check passed whether or
not a comment survived, and the two worst bugs in this project's history lived in
that gap and were semantic rather than cosmetic: `SELECT a -- c,` lost a
separator, and `SELECT a -- note;` left the statement unterminated so it swallowed
the next one.

Each statement is now also compared on the comments it carries, and one that
would differ is passed through byte-identical like any other. Text and order are
compared, not position: the layout deliberately moves a comment to the end of the
row above. Comments inside a `$$` body remain outside this check; those
statements are compared structurally instead.

### Running it where you already work

- **pre-commit hooks and a GitHub Action.** `sqlalign` rewrites and fails so you
  restage; `sqlalign-check` only reports. The action defaults to `--check`,
  because an action that silently reformats a checkout is not what a gate is for.
- **`sqlalign -`** reads stdin and writes stdout, which is what an editor's
  format-on-save runs. `--check` and `--diff` still report rather than write.
- **A Python API.** `sqlalign.format` returns the text; `sqlalign.format_result`
  also returns what happened. Both exist because a statement sqlalign cannot
  model comes back byte-identical rather than raising, so the simple function
  cannot tell "formatted" from "left alone".
- **`sqlalign --init`** writes a starter `.sqlalign.toml`, every setting
  commented out. A starter that pinned eighteen settings would freeze you on the
  day's defaults and call it a decision.

### Wider support

- **Python 3.10 and 3.11.** Nothing in the engine needed porting; `tomllib` gets
  a shim below 3.11. CI runs all four versions, and a test compares the
  classifiers, the `requires-python` floor and the CI matrix against each other.
- **sqlglot `>=30.14,<31`** rather than a single patch line. The range is safe
  because `tests/test_sqlglot_conformance.py` asserts each AST shape the layout
  reads, and CI runs the whole suite against the newest release the range allows.
  The safety net cannot catch an upstream shape change on its own: it compares
  output to input under the same sqlglot, so both sides move together.

### Fixed

- **Comments inside a `$$` body were keyword-cased, with the terminator spliced
  into the comment.** `-- log it for the user` shipped as
  `-- LOG it FOR the user;` with no decline. A same-line trailing comment is now
  reproduced verbatim; a comment position the body renderer does not model
  declines instead of guessing, which is the same contract the SQL comment engine
  follows, now held on both sides of the dollar quotes.
- **`--report` and `--max-declines` were blind to templated files.** The
  Jinja/dbt path dropped the statement and decline counts, so most of a dbt
  project was invisible to the coverage gate.
- **A quoted identifier immunised the keyword it was spelled as.**
  `SELECT a AS "FROM"` under `keyword_case = "lower"` left the real `FROM`
  upper in an otherwise lowercase file.
- **`sqlalign - | head` dumped a traceback.** The command now exits `141`, the
  shell's spelling of death-by-SIGPIPE.
- `WITH "cte" AS (...)` declined. The CTE name printed from `.alias`, which
  strips quoting, so the output named a different relation. Machine-generated SQL
  quotes every identifier, so this affected a whole class of input.
- `WHERE NOT b IS NULL` declined under Postgres. The renderer rewrote it to
  `b IS NOT NULL`, which has the same meaning but is not what was written. Whether the two
  spellings can be told apart is a property of the dialect, so it is now probed
  rather than assumed.

Both were found by a new corpus suite that runs the formatter over third-party
SQL: sqlglot's own fixtures, dbt's example project, and a macro-heavy dbt
package, vendored at pinned commits.

### Also

- `--report` names the construct declining most often and links a pre-filled
  issue, so a coverage gap measured on your SQL has somewhere to go.
- The settings panel says why a control is greyed out, and the config it writes
  records where it came from.
- A published benchmark (`tools/benchmark.py`): about 180 files/s, which is why
  there is no `--jobs` flag.
- The style stability policy is written down: no style change in a patch release,
  enforced by byte-exact goldens in their own CI job.

## 1.0.2

### Fixed

**An interrupted run could truncate the file it was formatting.** Writing with
`open(path, "w")` empties the file before the replacement is written, so a run
stopped part way through -- Ctrl-C over a large repository, a full disk, a
killed process -- left some file holding a prefix of its formatted self, with
the original gone. Files are now written to a neighbour and renamed into place,
so what is on disk is either the whole old file or the whole new one. Symlinks
are written through rather than replaced, and permissions are carried across.

**A file that was not UTF-8 raised a traceback and aborted the run.** The read
is UTF-8, and a `UnicodeDecodeError` is not an `OSError`, so it escaped the
per-file handler and took the whole invocation with it, so every file after the
first undecodable one was silently never formatted. Such a file is now reported
and left exactly as it is: guessing an encoding would mean writing it back in a
different one, which is the kind of change sqlalign exists not to make.

**An unwritable file raised a traceback and aborted the run.** A read-only file
now reports `sqlalign: [Errno 13] Permission denied: <path>`, exits `2`, and
leaves the remaining files to process -- which is what the exit-code table
already documented.

`py.typed` was missing, so every type checker skipped the package while the
`Typing :: Typed` classifier said the opposite. sqlalign is annotated and
`format_sql` is importable; both now work as advertised.

`--gui`'s missing-tkinter message went to stdout rather than stderr.

`--lint` no longer warns about a sqlfluff patch release. The coexistence config
is checked against a known sqlfluff, and any difference warned; sqlfluff 4.3.0
then shipped, so every run printed a note about a release that had moved nothing
sqlalign uses. The check now compares the series, and is silent for a sqlfluff
older than the checked one -- the floor on the `lint` extra bounds that, and CI
now runs the coexistence tests against it. The mappings are verified against
sqlfluff 4.3.0.

### Documentation

`--report` and `--max-declines` add output without changing the mode, so on
their own they rewrite the files they counted. The dialects guide told you to
run `sqlalign --report` over your own SQL to see what declined, which would have
reformatted the repository you were surveying. Both the guide and the flag's
help now say to pair it with `--check`.

Install instructions said `uv tool install .`, which installs from a clone. That
was the only option before the package was published; it is now
`pip install sqlalign`. The CI example in the guide told you to run that same
command inside your own repository, where it would have tried to install your
SQL repo as a Python package.

Also corrected: `--preset` documented four of its six values (`gitlab` and
`river` were missing), three places still said the project had no CI, and the
README linked the settings reference as a raw HTML file rather than to the
published site. Documented choice lists are now checked against the argument
parser by a test.

## 1.0.1

No functional change. `1.0.0` was tagged before the package was ever published,
so this is the first version to reach an index.

## 1.0.0

First release.

sqlalign formats SQL into a columnar, aligned house style, and re-parses every
statement it writes to prove it did not change what the SQL means.

### The guarantee

Every statement is re-parsed after formatting and compared against the input as
a syntax tree. If the output would differ semantically, or if the engine does
not fully model the construct, that statement is passed through byte-identical
with a warning instead, and the run still exits `0`.

A passthrough is not a failure. It is what makes the tool safe to run across a
repository you did not write.

### Formatting

- **Postgres, Redshift and SQL Server**, selected with `--dialect`. Adding a
  dialect requires auditing every keyword the layout emits, because the AST
  check cannot catch output that is valid SQL but invalid for the target
  engine, so the list is short and deliberate.
- **plpgsql `$$` bodies are formatted**, statement by statement, rather than
  treated as an opaque string.
- **Jinja and dbt templating** is masked before parsing, so a templated model
  formats instead of failing to parse.
- Comments are reproduced faithfully or the statement declines, and never moved,
  never restyled.

### Configuration

- `.sqlalign.toml`, with CLI flags overriding it for a single run.
- **18 style options**, each documented with the same SQL rendered under each of
  its values.
- **Six presets**: `house`, `compact`, `trailing`, `dbt`, `gitlab`, `river`. The
  last two reproduce their source style guides byte for byte and are pinned to
  those documents by tests.
- Alignment is one mechanism with a list of targets, so a team can keep the
  join-condition column and drop the rest, or turn padding off entirely with
  `--no-align` and keep the line structure, which is what most published style
  guides ask for.

### Running it

- Files or directories, with `--exclude` globs.
- `--check` for CI, `--diff` to preview, `--stdout` to pipe.
- `--report` counts what declined and ranks the causes, so a passthrough stops
  being invisible; `--max-declines N` turns that into a gate.
- `--gui` opens a settings panel with a live preview. **Experimental**: the
  CLI and config file are the supported surface.

### Alongside sqlfluff

- `--print-sqlfluff-config` generates a config that stops the two tools
  fighting: sqlalign owns layout, so the whole `layout` rule group is excluded
  by name, and every semantic rule stays on.
- `--lint` runs sqlfluff over the formatted result in the same command.
- **`--lint` reads inside `$$` bodies, which sqlfluff cannot.** To its parser a
  plpgsql body is a single string literal, so nothing inside one is ever linted.
  sqlalign already locates those statements in order to format them, and hands
  them over with their real line and column numbers.

### Known limits

These decline rather than guess, and say why:

- `PIVOT`/`UNPIVOT` under Postgres, which has no such syntax.
- T-SQL `IF`/`WHILE` inside a procedure body: sqlglot leaves part of the body
  unparsed, including the whole `ELSE` branch, so laying out the tree would drop
  it silently.
- A comment buried inside an expression, or in a positional `GROUP BY 1, 2`:
  neither has a row of its own to sit on.
- Constructs sqlglot cannot parse or cannot round-trip through its own
  generator. `--report` names each one.
