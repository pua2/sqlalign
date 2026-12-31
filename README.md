# sqlalign

A SQL formatter for **Postgres**, **Redshift**, **Snowflake**, **Databricks** and
**SQL Server** that **cannot change what your SQL means**. Every statement it formats is re-parsed and
compared against the input as a syntax tree, and that tree is what "means" is
measured by here. If the output would differ, or would carry different comments,
or if the engine doesn't fully model the construct, the statement is passed
through **byte-identical** with a warning instead.

It reformats presentation and nothing else: identifiers, string literals, type
names, cast form (`::` vs `CAST`), `GROUP BY` references, comments, and alias
choices all survive exactly as written. A few spellings collapse at parse time
(`!=` against `<>`, `AS` before a table alias, `decimal` and `numeric`), so
sqlalign stamps what you wrote and prints it back.

## What sqlalign does and does not change

sqlalign is a formatter, not a linter. It changes **layout, spacing and letter case**,
and nothing else:

- **It changes** where lines break and how far they are indented, the padding that
  aligns columns, the spaces between tokens, the position of a separator comma or
  `AND`/`OR` (`comma_position`, `boolean_operator_position`), the blank lines between
  statements, the letter case of keywords, built-in function names and type names
  (`keyword_case`), and the line endings (`--line-ending`: under `auto` a file with
  mixed endings comes back with every line the formatter changed in CRLF, if any line
  had CRLF, and every line it left alone in its own ending).
- **It never changes** which words or punctuation are written, or their order. It adds
  no `AS`, `;`, `INNER`, `OUTER` or parenthesis and drops none, and it does not choose
  between `<>` and `!=`, `NUMERIC` and `DECIMAL`, `a int` and `a integer`, `::` and
  `CAST`. The properties of a `CREATE FUNCTION` stay in the order you wrote them. A
  name keeps its case. A comment comes back byte for byte, marker (`--`, `/* */`) and
  inner spacing included. Every statement is checked this way after it is laid out (a
  token guard that holds on its own, beside the syntax-tree comparison), and one that
  would break it is passed through as written.

Two moves around comments are layout and stay: a comma or `AND`/`OR` may move to the
other side of a line comment when `comma_position` or `boolean_operator_position` puts
it there (`select a, --first` newline `b` becomes `SELECT a --first` newline `, b`; the
comment keeps its bytes and stays with its item), and blanks at the end of a line
comment are removed, like any end-of-line whitespace.

A convention about words belongs to a linter. `sqlalign --lint` runs sqlfluff with a
generated `.sqlfluff` that agrees with the layout, and sqlfluff has the rules: CV01
(`convention.not_equal`) for `<>` against `!=`, AL01 (`aliasing.table`) for `AS` on a
table alias, CV06 (`convention.terminator`) for a closing `;`. sqlfluff has no rule for
`NUMERIC` against `DECIMAL`.

It formats *inside* dollar-quoted (`$$`) plpgsql procedure and function bodies,
and **`--lint` reads inside them too, which sqlfluff cannot**: to its parser a
body is a single string literal, so nothing within one is ever linted.

Its layout is **columnar alignment**: operators, aliases, `AS` clauses, and
`ON`/`AND` conditions are padded into vertical columns by a fixpoint resolver:
alignment is the layout engine itself, not a post-pass over already-printed
text.

## Before and after

Input (`tests/fixtures/input/13.sql`):

```sql
-- #13: multi-character aliases (mixed lengths)
select cust.customer_id, cust.email, ord.order_id, ord.total, line_items.product_id, line_items.quantity, addr.city from customers cust inner join orders ord on ord.customer_id = cust.customer_id left join order_line_items line_items on line_items.order_id = ord.order_id left join shipping_addresses addr on addr.order_id = ord.order_id and addr.address_type = 'shipping' where ord.order_date >= '2026-07-01' and cust.segment = 'enterprise';
```

Output:

```sql
-- #13: multi-character aliases (mixed lengths)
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

## How it compares

Alignment is not unique to sqlalign, and this README won't pretend otherwise:
**sqlfluff** aligns column aliases (`layout:type:alias_expression` with
`spacing_before = align`), SSMS ships alignment options, and DataGrip aligns a
good deal including inside `$$` bodies. **pgFormatter**, **DataGrip**, and
**prettier-plugin-sql-cst** all format `$$` bodies too.

What is actually distinctive here:

- **The `ON`/`AND` condition column.** Aligning every JOIN's `ON` and `AND`
  conditions into one column spanning the whole `FROM` block (see above) is not
  something the surveyed tools do. Their analogues break the line instead of
  padding it.
- **Alignment as the engine, not a bolt-on.** sqlalign lays out lines first and
  resolves every alignment column in a second fixpoint pass, so alignment
  composes with wrapping instead of fighting it. For contrast, sql-formatter
  removed its `tabulateAlias` and `commaPosition` options in v14, since both were
  post-hoc rewrites over already-printed text.
- **The semantic guarantee above.** Formatters that also apply lint fixes can
  rewrite your SQL. Running `sqlfluff fix` on a query will happily turn `JOIN`
  into `INNER JOIN`, insert `AS`, and reorder your `ON` operands. sqlalign
  structurally cannot: a changed AST means the statement is passed through
  untouched.

sqlalign deliberately does **not** lint. It won't unify your cast styles, force
aliases, or make `GROUP BY` references consistent. That's sqlfluff's job, and
the two are designed to run together.

**Want only some of the alignment?** `--align-targets` picks which columns are
padded; anything left out collapses to a single space. `--no-align` is the
shorthand for none of them.

| Target | Aligns |
|---|---|
| `aliases` | both of the next two |
| `column_aliases` | `AS x` in a select list |
| `table_aliases` | the alias in `FROM orders o` |
| `table_names` | the table after each `FROM`/`JOIN`, padding the keyword out to a shared column (**opt-in**, not part of the house style) |
| `operators` | `=`, `!=`, `<`, `LIKE`, `IS` … in `WHERE`/`ON`/`HAVING`/`CASE` |
| `join_conditions` | the `ON`/`AND` column across a whole `FROM` block |
| `case_results` | `THEN` in a short-form `CASE` |
| `column_types` | column types in `CREATE TABLE` |
| `column_constraints` | `NOT NULL`/`DEFAULT`, and Redshift `ENCODE` |
| `trailing_comments` | the `--` notes at the end of consecutive rows, in one column (**opt-in**) |
| `values` | the cells of the rows of a `VALUES` list, column by column (**opt-in**) |

```sh
sqlalign --align-targets aliases,operators query.sql
```

`table_names` changes the shape of the `FROM` block rather than refining it, so the
default set leaves it out (and `trailing_comments` and `values`, which are alignments
the house style never had):

```sql
-- house                        -- with table_names
FROM customers      cust        FROM       customers cust
LEFT JOIN orders    ord         LEFT JOIN  orders    ord
INNER JOIN payments pay         INNER JOIN payments  pay
```

```sh
sqlalign --align-targets aliases,table_names,operators,join_conditions query.sql
```

**Prefer trailing commas?** `--comma-position trailing` moves every separator
comma to the end of the preceding line (including onto the last line of a
multi-line item, and onto a CTE's closing paren):

```sql
SELECT cust.customer_id,
       cust.email,
       ord.total
FROM customers cust
```

**Don't want the alignment?** `--no-align` keeps sqlalign's line structure and
drops the padding, which is what most published SQL style guides call for:

```sql
FROM customers cust
INNER JOIN orders ord ON ord.customer_id = cust.customer_id
LEFT JOIN order_line_items line_items ON line_items.order_id = ord.order_id
LEFT JOIN shipping_addresses addr ON addr.order_id = ord.order_id
  AND addr.address_type = 'shipping'
```

## Install

```sh
pip install sqlalign
```

That puts a `sqlalign` command on your PATH.

If your environment already carries sqlglot (a dbt or SQLMesh project usually
does), install sqlalign in isolation instead, so the two version ranges cannot
collide:

```sh
uv tool install sqlalign
```

Releases are published from CI with [signed provenance](https://pypi.org/project/sqlalign/),
so PyPI records which repository and workflow built each artifact. For a tool
that rewrites your source files, that is worth checking.

`--lint` runs sqlfluff over the formatted result and needs the optional extra:

```sh
pip install 'sqlalign[lint]'
```

Requires Python ≥ 3.10. Runtime dependency: `sqlglot` (`>=30.14,<31`: the
layout engine reads exact AST shapes, which a test suite asserts by name across
the range; see `pyproject.toml`), plus `tomli` on 3.10, which later versions ship
as `tomllib`.

With compiled sqlglot (`sqlglot[c]`, the `sqlglotc` package) installed, the
`sqlalign` command, `python -m sqlalign`, the pre-commit hooks and the GitHub
action load sqlglot from the `.py` files that sit beside the compiled modules, in
their own process only. The output is the same as on pure sqlglot, and none of
`sqlglotc`'s speed is used.

The Python functions do not: sqlalign extends sqlglot's parser and generator
classes, which compiled classes do not allow, and it leaves alone how your program
imports sqlglot. `sqlalign.format` and `sqlalign.format_result` raise
`RuntimeError`. The command refuses too, with exit 2 and one line saying why, if
sqlglot was imported before it started or a compiled module has no `.py` file
beside it. Uninstall `sqlglotc`, or install sqlalign in an environment of its own
as above.

To work on sqlalign itself, install from a clone instead, which adds the dev
tools (`pytest`, `ruff`, `sqlfluff`):

```sh
git clone https://github.com/pua2/sqlalign && cd sqlalign
uv sync
```

## Usage

Look before you leap: this is a formatter with an opinion, and the first thing
worth knowing is what it would do to your SQL:

```sh
sqlalign --diff .                  # show what would change, write nothing
sqlalign --check .                 # exit non-zero if anything would change
```

Then, once you have seen it:

```sh
sqlalign query.sql                 # format in place (rewrites the file)
sqlalign .                         # every *.sql under here, recursively
sqlalign --stdout query.sql        # print the formatted result, leave the file
cat query.sql | sqlalign -         # read stdin, write stdout
sqlalign --dialect redshift ddl.sql
sqlalign --dialect snowflake model.sql
sqlalign --dialect databricks notebook.sql
sqlalign --dialect tsql query.sql   # SQL Server: TOP, [brackets]
sqlalign --width 120 query.sql
```

## In a pipeline

```yaml
# .pre-commit-config.yaml                    # GitHub Actions
repos:                                       - uses: pua2/sqlalign@v1.8.0
  - repo: https://github.com/pua2/sqlalign   #   defaults to --check: a gate,
    rev: v1.8.0                              #   not a formatter
    hooks:
      - id: sqlalign          # or sqlalign-check to report only
```

Details and editor recipes are in the [guide](docs/guide/getting-started.md).

## dbt / Jinja

**Scope first:** the templating is handled, the warehouses mostly are not.
sqlalign parses Postgres, Redshift, Snowflake, Databricks and SQL Server, so a
dbt project on BigQuery will parse some models and decline others. If your
warehouse is one of the five, read on.

Templated SQL isn't valid SQL, so most formatters decline it. sqlalign masks each
template expression with a **same-width** placeholder, formats normally, then puts
the original back, so alignment is computed against the real text width:

```sql
SELECT o.id
     , o.total
FROM {{ ref('orders') }}    o
JOIN {{ ref('customers') }} c ON c.id = o.customer_id
```

`{{ … }}`, `{% … %}` and `{# … #}` are recognised. A block tag inside a statement
(`{% if is_incremental() %}`, `{% for %}`, `{% set %}`, a trailing `{# note #}`) is laid
out like a comment, on its own row at the indent of the clause it guards when it was
written that way, and every branch is formatted. Python-format
placeholders (`{table}`) and sqlmesh macros (`@this_model`, `@start_date`; a leading
`MODEL (…)` or `AUDIT (…)` block is carried through as written). A template inside a
string literal or a comment is left alone. One that cannot be masked costs its own
statement, never the file. Turn it off with `--no-protect-templating`.

## Configuration

Commit your team's style rather than passing flags every time. sqlalign reads a
`.sqlalign.toml`, or a `[tool.sqlalign]` table in `pyproject.toml`, discovered by
walking up from each file being formatted, so a repo can hold one config at its
root and a subdirectory can override it.

```toml
# .sqlalign.toml
width                     = 100            # 0 turns wrapping off
align                     = true
align_targets             = ["aliases", "operators", "join_conditions"]
comma_position            = "leading"      # or "trailing"
boolean_operator_position = "leading"      # or "trailing"
on_placement              = "inline"       # or "own_line"
# align_max_gap           = 4              # unset = pad every row to the widest
if_layout                 = "fit"          # or "expanded" (a one-line IF in a $$ body)
explain_placement         = "own_line"     # or "inline"
body_query_placement      = "stepped"      # or "inline": a $$ body's FOR / RETURN QUERY query
blank_after_with          = "keep"         # or "drop", "add"
# semicolon_placement     = "own_line"     # a multi-row statement's ; on its own row
format_dollar_bodies      = true
# format_script_bodies    = true       # also lay out Snowflake, Databricks and DO bodies
protect_templating        = true       # mask Jinja/dbt before formatting
exclude                   = ["vendor/*", "*.gen.sql"]
# blank_lines_between_statements = 1   # unset = one blank line only between
#                                      # two multi-line statements
# max_blank_lines         = 2          # unset = a run of blank lines keeps its length
strip_trailing_whitespace = true       # after `;`, on blank lines, after comments
final_newline             = "keep"     # or "ensure": exactly one line break at the end
keep_line_breaks = false         # true keeps a break you wrote between two items
keep_blank_lines_in_statement = false  # true keeps a blank line between two rows
# tsql_body_blank_lines   = 1          # unset = one beside a multi-line statement
keyword_case              = "upper"        # or "lower"
function_case             = "keyword"      # or "upper", "lower", "preserve"
type_case                 = "keyword"      # or "upper", "lower", "preserve"
identifier_case           = "preserve"     # or the dialect's fold: "lower" (postgres, redshift), "upper" (snowflake)
line_ending               = "auto"         # or "lf", "crlf"
select_placement          = "inline"       # or "own_line"
select_indent             = 2              # when the list starts below SELECT
indent_width              = 2              # columns one step of indentation is
indent_style              = "spaces"       # or "tabs"
clause_keyword_align      = "left"         # or "river"
body_blank_lines          = 0              # inside a $$ body (1 is 1.7's gap)
# body_indent             = 4              # unset = indent_width; 0 = 1.7's flush $$ body
then_placement            = "inline"      # or "own_line": 1.7's THEN on its own row
river_gutter              = 6
layout_style              = "hanging"     # or "block": clause contents indented below
```

Start from a **preset** and override what you want. If your team already follows
a published style guide, start at `compact` or the guide's own preset rather than
at `house`, since the alignment is the house opinion, not a prerequisite:

| Preset | What it is |
|---|---|
| `house` | the columnar default: aligned, leading separators, `ON` inline |
| `compact` | **the one to start from if you follow a published guide**: same line structure, no alignment padding, which is what 9 of 10 of them ask for |
| `trailing` | keeps the alignment, moves commas and `AND`/`OR` to end of line |
| `dbt` | lowercase keywords, list stacked under a bare `select` at 4, trailing commas, no padding (one deviation: a CTE body indents 2, not 4) |
| `river` | [Holywell's guide](https://www.sqlstyle.guide/): root keywords right-aligned to a 6-column gutter, joins on the far side of it, otherwise unpadded |
| `gitlab` | [GitLab's published guide](https://handbook.gitlab.com/handbook/enterprise-data/platform/sql-style-guide/): list stacked at 2, trailing commas, `ON` on its own line, `AS` on table aliases, and column aliases the only thing aligned |

One consequence worth knowing before you adopt `house`: **alignment padding means
a diff is wider than the line you edited.** Rename a column to something longer
and every row in that block shifts to keep the column, so a one-token change can
touch twenty lines. That is inherent to columnar alignment rather than a bug in
this implementation. `compact` and `--no-align` keep the line structure and drop
the padding, and both make a diff show only what changed.

To review a padded diff, ignore whitespace. Padding changes are whitespace-only,
so `git diff -w` (or `--ignore-space-change`), and GitHub's "Hide whitespace"
option in a pull request's Files view, show only the lines that really changed.

```toml
preset         = "compact"
comma_position = "trailing"   # layers on top of the preset
```

Precedence is **built-in defaults → preset → config file → command-line flags**.
`sqlalign --show-config file.sql` prints the effective settings (as TOML you can
paste into a config) and says which file they came from. `--isolated` ignores any
config; `--config PATH` uses a specific one.

An unknown key is an **error**, not a silent no-op: a typo in a committed config
would otherwise mean a team believes it has a setting it doesn't have.
`--no-strict-config` downgrades that to a warning.

## Flags

| Flag | Default | Effect |
|------|---------|--------|
| `files …` | none | files or directories (a directory is searched recursively for `*.sql`) |
| `--exclude GLOB` | none | skip files matching this glob (repeatable; also `exclude` in config) |
| `--blank-lines-between-statements N` | auto | force N blank lines between every pair of statements |
| `--check` | off | write nothing; name the files that would change; exit `1` if any would |
| `--diff` | off | write nothing; print a unified diff of what would change; exit `1` if any would |
| `--stdout` | off | write the result to stdout instead of rewriting the file |
| `--dialect {databricks,postgres,redshift,snowflake,tsql}` | `postgres` | parse/emit dialect |
| `--width N` | `100` | target line width for wrapping decisions; `0` turns wrapping off |
| `--no-align` | off | emit one space between tokens instead of padding them into columns, with the same line structure and no alignment |
| `--align-targets a,b,…` | all but `table_names`, `trailing_comments`, `values` | which alignment columns to keep (see below) |
| `--line-ending {auto,lf,crlf}` | `auto` | line endings to write; `auto` preserves each file's own (config key `line_ending`; the flag wins) |
| `--comma-position {leading,trailing}` | `leading` | where the separator comma sits in a stacked list |
| `--boolean-operator-position {leading,trailing}` | `leading` | where `AND`/`OR` sit when a predicate spans lines |
| `--layout-style {hanging,block}` | `hanging` | hang continuations from their opener, or indent clause contents, subqueries and `CASE` rows in blocks |
| `--operator-position {leading,trailing}` | `leading` | where `\|\|` and arithmetic operators sit when a chain wraps |
| `--column-list-layout {fit,expanded}` | `fit` | expanded: one column per row in an INSERT, view, CTE or key column list |
| `--case-layout {fit,expanded}` | `fit` | expanded: each WHEN, ELSE and END of a CASE on its own row |
| `--in-list-layout {fit,expanded}` | `fit` | expanded: one item per row in an IN list of two or more |
| `--between-layout {fit,expanded}` | `fit` | expanded: BETWEEN's AND on its own row |
| `--boolean-layout {fit,expanded}` | `fit` | expanded: every AND and OR starts (or ends) a row |
| `--on-placement {inline,own_line}` | `inline` | whether a JOIN's `ON` rides the table line or drops below it |
| `--no-format-bodies` | off | leave dollar-quoted (`$$`) procedure/function bodies untouched |
| `--format-script-bodies` | off | also lay out Snowflake Scripting, Databricks SQL scripting and Postgres `DO $$` bodies |
| `--no-protect-templating` | off | don't mask Jinja/dbt template expressions |
| `--then-placement {inline,own_line}` | `inline` | whether a `$$` body's `IF` / `ELSIF` keeps `THEN` on the condition's row or drops it to a row of its own (1.7) |
| `--select-placement {inline,own_line}` | `inline` | whether the first select item rides the `SELECT` line |
| `--select-indent N` | `2` | columns the select list indents when it starts below `SELECT` |
| `--indent-width N` | `2` | columns one step of indentation is (a CTE or subquery body, a stacked list, a wrapped row) |
| `--indent-style {spaces,tabs}` | `spaces` | write indentation with spaces or tabs; alignment padding stays spaces |
| `--clause-keyword-align {left,river}` | `left` | right-align root clause keywords to a gutter |
| `--river-gutter N` | `6` | the column a river aligns them to |
| `--keyword-case {upper,lower,preserve,capitalize}` | `upper` | case for keywords, and for built-in function and type names unless the next two set them |
| `--function-case {keyword,upper,lower,preserve,capitalize}` | `keyword` | case for built-in function names (`keyword` follows `--keyword-case`) |
| `--type-case {keyword,upper,lower,preserve,capitalize}` | `keyword` | case for built-in type names (`keyword` follows `--keyword-case`) |
| `--max-blank-lines N` | unset | cut every run of blank lines to N; a file loses the ones it begins with |
| `--no-strip-trailing-whitespace` | stripped | leave whitespace after a `;`, on a blank line and after a comment as written |
| `--final-newline {keep,ensure}` | `keep` | `ensure` ends the file with exactly one line break |
| `--keep-line-breaks` | off | keep a break you wrote between two items of a list or clause |
| `--keep-blank-lines-in-statement` | off | keep a blank line written between two rows of one statement |
| `--tsql-body-blank-lines N` | unset | the blank lines between a T-SQL body's statements |
| `--align-max-gap N` | unset | pad no row more than N spaces; a wider outlier sits out of the column |
| `--if-layout {fit,expanded}` | `fit` | a one-line `IF` in a `$$` body stays on one row, or is always laid out on rows |
| `--explain-placement {own_line,inline}` | `own_line` | the query after `EXPLAIN` starts on its own row, or on the `EXPLAIN` row |
| `--body-query-placement {stepped,inline}` | `stepped` | a `$$` body's `FOR ... IN` or `RETURN QUERY` query starts a step under those words, or on their row |
| `--blank-after-with {keep,drop,add}` | `keep` | the blank line between the last CTE and its query |
| `--literal-case {follow,preserve,upper,lower}` | `follow` | case of `TRUE`, `FALSE` and `NULL`: as `--keyword-case`, or set apart from it |
| `--extra-keywords WORD,WORD` | none | words to case as keywords (a comma-separated list on the command line) |
| `--extra-functions WORD,WORD` | none | functions to case as built-in ones are |
| `--identifier-case {preserve,upper,lower}` | `preserve` | case for unquoted names where the dialect folds them: `lower` for postgres and redshift, `upper` for snowflake; an error for tsql and databricks |
| `--preset {compact,dbt,gitlab,house,river,trailing}` | `house` | named starting point (flags and config keys layer on top) |
| `--config PATH` | discovered | use a specific config file |
| `--isolated` | off | ignore any config file |
| `--print-sqlfluff-config` | none | print a `.sqlfluff` that lets sqlfluff run alongside sqlalign, and exit |
| `--merge FILE` | none | with `--print-sqlfluff-config`: print your `.sqlfluff` with sqlalign's settings added; never writes it |
| `--lint` | off | after formatting, run sqlfluff over the result (needs `pip install 'sqlalign[lint]'`) |
| `--sqlfluff-config PATH` | discovered | point `--lint` at a config outside the repository: one shared ruleset, many checkouts |
| `--lines START:END` | off | format only statements overlapping these 1-based, inclusive lines; the rest of the file stays byte-identical. Repeatable; one file or `-` |
| `--body-blank-lines N` | `0` | blank lines between the elements of a `$$` body (1 is 1.7's) |
| `--body-indent N` | unset | columns a procedure body's statements sit in from `BEGIN` and `END` (unset: `indent_width`; 0 is 1.7's flush `$$` body) |
| `--no-align-within-width` | off | pad every row to the widest one even past `--width` (1.7) |
| `--no-leading-comma-space` | off | write a leading comma against its item (`,b`) |
| `--blank-lines-between-clauses N` | `0` | N blank rows above each clause of a query |
| `--semicolon-placement {inline,own_line}` | `inline` | put a multi-row statement's `;` on a row of its own |
| `--other-off-markers` | off | also honour Redgate SQL Prompt, sql-formatter and sql-parser-cst off/on comments |
| `--body-tabs {spaces,keep}` | `spaces` | a leading tab in a kept body statement: spaces, or kept (1.7) |
| `--gui` | none | *(experimental)* open a settings panel with a live preview, and exit |
| `--report` | off | print a coverage summary: how many statements formatted, and what the rest declined on. Adds output without changing the mode. Pair with `--check` to survey without writing |
| `--max-declines N` | none | exit `3` if more than N statements pass through unformatted (implies `--report`) |
| `--jobs N` | `1` | format in N worker processes (`auto`: one per CPU); output and exit codes are those of a serial run |
| `--no-cache` | off | do not read or write the cache of formatted results (on by default, outside the repository) |
| `--cache-dir DIR` | user cache | keep the cache in DIR (or set `SQLALIGN_CACHE_DIR`) |
| `--quiet` | off | with `--check` or `--diff`, print no summary line and no hint |
| `--force-exclude` | off | apply `exclude` to files named on the command line too (for pre-commit) |
| `--show-config` | off | print effective settings as TOML and exit (no file needed: it reads the current directory) |
| `--init` | none | write a starter `.sqlalign.toml` beside the file and exit |
| `--no-strict-config` | off | warn on unknown config keys instead of failing |

`--neq-style`, `--table-alias-style` and `--decimal-style` are gone (1.8): sqlalign
never changes which words are written. They fail with a message naming the sqlfluff
rule that owns the choice (CV01 for `<>` against `!=`, AL01 for `AS` on a table alias;
sqlfluff has none for `NUMERIC` against `DECIMAL`), or warn under `--no-strict-config`.

`--check` and `--stdout` are mutually exclusive.

| Code | Meaning |
|---|---|
| `0` | Success, including `--check`/`--diff` finding nothing to change, and including statements that passed through untouched with a warning. A file that only has parse errors exits `0` unless `--max-declines` says otherwise. |
| `1` | `--check` or `--diff` found a file that would change, or `--lint` reported findings. |
| `2` | A file could not be processed (unreadable, not UTF-8, unwritable), the config or an argument is invalid, the installed sqlglot is a compiled build (`sqlglot[c]`) that sqlalign cannot load from its source, or sqlalign hit an internal error on a statement (`internal formatter error` on stderr: a bug, please report it). |
| `3` | More statements were declined than `--max-declines` allows. New in 1.7: this was `1`. |
| `4` | `--lint`: sqlfluff itself failed (a crash, an unknown dialect, a config it refused) and linted nothing. Findings are `1`; this is not a finding. New in 1.8. |
| `141` | The reader closed the pipe (`sqlalign - \| head`); not an error. |

When several apply the run returns `2`, then `4`, then `3`, then `1`: a malfunction outranks a gate, and a gate outranks a file that would change.

## Linting inside `$$` bodies

sqlfluff cannot lint a plpgsql body. To its parser the whole body is one string
literal, so a function full of badly-written SQL passes clean. `--lint` closes
that: sqlalign already locates those statements in order to format them, so it
hands them to sqlfluff too, and a finding's line and column are the real ones.

```console
$ sqlalign --check --lint report.sql
L:   1 | P:  17 | CP03 | Function names must be upper case.
All Finished!
== [report.sql] inside $$ bodies (sqlfluff cannot reach these on its own)
L:   8 | P:   1 | AM04 | Query produces an unknown number of result columns. [ambiguous.column_count]
```

See the [guide](docs/guide/getting-started.md) for how it works and what it does
not cover.

## Guarantees & scope

- **Byte-for-byte golden fixtures**: 44 hand-formatted samples in
  `tests/fixtures/expected/` are the executable specification of the style; the
  suite asserts `format(input) == expected` for every one, plus idempotency
  (`format(expected) == expected`) and AST-equivalence.
- **sqlfluff lint gate**: every standard-SQL Postgres expected fixture lints
  clean under `.sqlfluff`. Three rules the house style deliberately conflicts
  with are excluded there, each documented: `ambiguous.column_references` (the
  source GROUP BY reference form is preserved), `aliasing.expression` (aliases
  are not forced), and `convention.casting_style` (`::` vs `CAST(...)` is
  preserved as written). The Redshift and plpgsql fixtures in
  `samples/queries.sql` are outside the gate (dialect / linter-model limits). See
  `tests/test_sqlfluff_gate.py`.
- **Limits**: a construct the engine does not model (e.g. `CREATE TRIGGER` in
  Postgres, a partitioned table, a comment in an `INSERT` column list) passes
  through byte-identical with a warning rather than being reformatted. This is by
  design: correctness over coverage. The [dialects](docs/guide/dialects.md) page
  lists what each dialect declines.
- **Procedure bodies are laid out statement by statement**, in plpgsql (loops and
  `CASE` included) and in T-SQL (`IF`, `WHILE` and `TRY`/`CATCH` included). A
  statement in one that cannot be laid out, such as a T-SQL cursor declaration, is
  kept as written and named in a warning, and the rest of the body still formats.

## Adding a new golden sample

The fixtures are the spec: grow them, never weaken them:

1. Add the **hand-formatted** query to `samples/queries.sql` under a new
   `-- #N: description` header.
2. Regenerate the split fixtures: `python scripts/build_fixtures.py samples/queries.sql tests/fixtures/expected`.
   Add the corresponding messy `tests/fixtures/input/N.sql`.
3. Run `PYTHONPATH=src pytest -q`. If the new golden fails, either the sample
   exposes a real gap (fix the layout handler) or it's an unmodeled construct
   (it should pass through; confirm the warning, not a wrong render).
4. If the new expected output should lint clean, confirm the sqlfluff gate still
   passes (or document a new exclusion in `.sqlfluff` with a comment).

## Documentation

The documentation site is at **<https://sqlalign.lumaru.app/>**.

The [settings reference](https://sqlalign.lumaru.app/v1/settings.html) is the page to start with: it
shows every setting with the same SQL rendered under each of its values.

To read the site locally:

```sh
python3 -m http.server -d docs 8000    # then open http://localhost:8000/
```

**The site is generated and committed.** GitHub Pages runs no build step, so the
HTML in `docs/v1/` is what ships. Prose is authored in
`docs/guide/*.md`; every configuration example is produced by *running the
formatter* at build time, so no example on the site can drift from what the tool
does. After editing a guide page, a setting, or anything that changes output:

```sh
uv run python tools/build_docs.py     # rebuild docs/v1/
```

`tests/test_docs_site.py` fails if the committed site does not match what the
generator produces, so a forgotten rebuild cannot ship.

Versions are directories. `docs/v1/` is the only one today; a new version means
building into a new directory and adding it to `VERSIONS` in the generator.
Nothing in a built page points outside its own version, so an old one keeps
working untouched.

## Reporting a problem

[Open an issue](https://github.com/pua2/sqlalign/issues/new/choose). The form asks for
your sqlalign and sqlglot versions, the dialect, the command and the smallest SQL
that shows the problem. Issues are public, so replace your company's table and
column names with generic ones before you paste.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). In short: `uv sync`, then `uv run pytest
-q` and `uv run ruff check .` must both be clean. CI runs the same checks on
every pull request. The goldens in `tests/fixtures/expected/` are the
specification, not snapshots.

**A patch release changes output only to repair**: a broken guarantee, a
regression from the previous minor release, or a defect in a feature that first
shipped in that minor release. So pin `sqlalign~=1.8.0` and a 1.8.x upgrade
changes nothing else. From the release after 1.8, a new layout decision waits for
the year's style release (the first minor release of a calendar year) and ships
first behind an opt-in `--preview` flag, which arrives with the first change that
needs it. 1.8 is the last release to change default layout outside that rule.
Otherwise a minor release changes output only to format a statement that used to
be declined or to fix output that broke the documented style, and the changelog
lists each under "Output changes". If `--check` gates your CI, pin the minor
version. See [Stability](docs/guide/style.md#stability).

Release notes are in [CHANGELOG.md](CHANGELOG.md).

## Reference

- **Style reference:** `samples/queries.sql`: the hand-formatted goldens.
- **Lint config:** `.sqlfluff`.
