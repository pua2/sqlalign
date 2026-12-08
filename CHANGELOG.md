# Changelog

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
