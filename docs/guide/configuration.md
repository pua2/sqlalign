# Configuration

Commit your team's style once instead of passing flags on every run. Put a
`.sqlalign.toml` at the root of your repo, or a `[tool.sqlalign]` table in your
`pyproject.toml`, and every `sqlalign` invocation under that directory picks it
up.

```toml
# .sqlalign.toml
preset         = "trailing"
width          = 100
keyword_case   = "upper"
exclude        = ["vendor/*", "*.gen.sql"]
```

```sh
sqlalign --show-config models/orders.sql   # what will actually be applied
sqlalign --check .                         # CI gate, using the committed config
```

This page covers where sqlalign looks for that file, how it merges with presets
and flags, every key you can put in it, and what happens when you get it wrong.
For the flags themselves see [the CLI reference](cli.md); for what each setting
does to your SQL see [the style guide](style.md).

## Where sqlalign looks

sqlalign resolves a config **per file**, by walking up from the directory of the
file it is about to format. At each directory it takes the first of:

| Order | File | Shape |
|---|---|---|
| 1 | `.sqlalign.toml` | keys at the top level |
| 2 | `pyproject.toml` | keys under a `[tool.sqlalign]` table |

The first directory that has either one wins, and it stops there: settings are
**not** merged across levels. A `pyproject.toml` without a `[tool.sqlalign]`
table is skipped entirely, so a repo that already has a `pyproject.toml` for
other tools is unaffected until you add the table.

Two consequences worth knowing:

- **A subdirectory overrides its parent.** Drop a `.sqlalign.toml` in
  `legacy/` and everything under it formats by that file's rules, while the rest
  of the repo uses the root config. Because resolution is per file, one
  invocation can span both:

  ```sh
  sqlalign --stdout models/q.sql legacy/q.sql   # two files, two configs
  ```

- **The walk goes all the way to the filesystem root.** If no config exists in
  your project, a stray `.sqlalign.toml` in a parent directory or in your home
  directory will be found. `sqlalign --show-config` tells you which file was
  used; `--isolated` guarantees none is.

Both file forms accept the same keys, and the two forms mean the same thing:

```toml
# .sqlalign.toml
comma_position = "trailing"
```

```toml
# pyproject.toml
[tool.sqlalign]
comma_position = "trailing"
```

## Precedence

Settings compose in this order, each layer winning over the one before it:

```
built-in defaults  <  preset  <  config file  <  command-line flags
```

A **preset only supplies a base**. Any key you set explicitly (in the config
file or on the command line) layers on top of it, so `preset` plus an override
means both, not one or the other:

```toml
preset         = "compact"    # base: no alignment padding
comma_position = "trailing"   # ...and trailing commas on top
```

Two details follow from "a preset is only a base":

- **A `--preset` flag beats a `preset =` key**, because it is the newer answer to
  the same question. Config file `preset = "trailing"` plus
  `sqlalign --preset compact` gives you `compact`.
- **An explicit key beats a preset from either source.** A config file with
  `comma_position = "leading"`, run with `--preset dbt`, gives you dbt's
  lowercase keywords and unpadded output but keeps your leading commas. The
  relevant lines of `sqlalign --preset dbt --show-config q.sql`:

  ```
  # /home/you/warehouse/.sqlalign.toml
  align = false
  comma_position = "leading"
leading_comma_space = true
  keyword_case = "lower"
  ```

A flag you do not pass never overrides the config file. sqlalign distinguishes
"not passed" from "passed the value that happens to be the default", so
`--comma-position leading` forces leading commas even when the config says
trailing, while omitting the flag leaves the config's choice alone.

## Key reference

These are the complete set of keys a config file accepts. Anything else is an
error (see [Unknown keys](#unknown-keys-are-an-error)).

| Key | Type | Default | What it does |
|---|---|---|---|
| `preset` | `"house"` \| `"compact"` \| `"trailing"` \| `"dbt"` | none | Named starting point. Every other key layers on top of it. |
| `width` | integer | `100` | Target line width for wrapping decisions. A target, not a hard cap (see below). |
| `align` | boolean | `true` | Master alignment switch. `false` emits one space between tokens and keeps the same line structure. |
| `align_targets` | list of strings | all but `table_names`, `trailing_comments` and `values` | Which alignment columns are padded: the eleven names in the [CLI reference's target table](cli.md#alignment-targets). Anything omitted collapses to a single space. |
| `align_max_gap` | integer, or unset | unset | The most spaces a column may pad a row. The column is set by the largest set of rows whose positions are within this many columns of each other (ties: fewer pad spaces in all, then leftmost) and is the widest position in it; a row outside the set, wider or narrower, is an outlier, does not set the column, and sits one space after what comes before it. `0` pads nothing. Unset pads every row to the widest. See [align_max_gap](style.md#align-max-gap-do-not-let-one-wide-item-set-the-column). |
| `align_within_width` | boolean | `true` | `true`: a scope padding would push past `width` is not padded. `false` pads every row to the widest whatever the width (1.7). Needs `align`. |
| `leading_comma_space` | boolean | `true` | Whether a leading comma is followed by a space (`, b`) or written against its item (`,b`). Does nothing under `comma_position = "trailing"`. |
| `blank_lines_between_clauses` | integer | `0` | Blank rows above each `FROM`, `WHERE`, `GROUP BY`, `ORDER BY`, ... of a query. Not more than `max_blank_lines`. |
| `semicolon_placement` | `"inline"` \| `"own_line"` | `"inline"` | `own_line` puts the `;` of a multi-row statement on a row of its own. The generated `.sqlfluff` sets CV06 `multiline_newline`. |
| `other_off_markers` | boolean | `false` | Also read Redgate SQL Prompt's, sql-formatter's and prettier-plugin-sql-cst's off/on comments as format-off regions. |
| `body_tabs` | `"spaces"` \| `"keep"` | `"spaces"` | A leading tab on a line of a statement kept as written in a procedure body: spaces, or kept as a tab (1.7). |
| `comma_position` | `"leading"` \| `"trailing"` | `"leading"` | Where the separator comma sits in a stacked list. |
| `boolean_operator_position` | `"leading"` \| `"trailing"` | `"leading"` | Where `AND`/`OR` sit when a predicate spans lines. |
| `layout_style` | `"hanging"` \| `"block"` | `"hanging"` | `block` puts clause keywords on their own row with their contents a step in, and indents subqueries and `CASE` rows. See [layout_style](style.md#layout-style-block-indentation). |
| `operator_position` | `"leading"` \| `"trailing"` | `"leading"` | Where `\|\|`, `+` and `-` (and `*`, `/`, `%` in a select item) sit when a chain of them spans lines. |
| `on_placement` | `"inline"` \| `"own_line"` | `"inline"` | Whether a JOIN's `ON` rides the table line or drops below it. |
| `explain_placement` | `"own_line"` \| `"inline"` | `"own_line"` | Whether the query after `EXPLAIN` starts on the row below the words, or on their row with the rest indented to match. |
| `body_query_placement` | `"stepped"` \| `"inline"` | `"stepped"` | Whether the query of a `$$` body's `FOR ... IN` or `RETURN QUERY` starts a step under those words, or on their row with the rest indented to match, where the query has more than one row and every row then fits the width. `SELECT ... INTO` starts on its own row either way. |
| `blank_after_with` | `"keep"` \| `"drop"` \| `"add"` | `"keep"` | The blank line between the last CTE and its query. `keep`: one wherever a `WITH` precedes its query (top level or a subquery, `SELECT`, `UPDATE` or `DELETE`), none in `CREATE ... AS`, `INSERT INTO t WITH ... SELECT` and `WITH ... INSERT`. `drop`: none anywhere. `add`: one in all of them. |
| `then_placement` | `"inline"` \| `"own_line"` | `"inline"` | Whether a `$$` body's `IF c THEN` and `ELSIF c THEN` keep `THEN` on the condition's row, the statements one step under it, or `THEN` drops to a row of its own with a lone statement after it (1.7's form). A condition too wide for `THEN` after it, or ending in a line comment, puts `THEN` on its own row either way. |
| `select_placement` | `"inline"` \| `"own_line"` | `"inline"` | Whether the first select item rides the `SELECT` line or the list starts below it. |
| `select_indent` | integer | `2` | Columns the select list indents when it starts below `SELECT`. Ignored when inline. Its own width: `indent_width` does not move it. |
| `indent_width` | integer | `2` | How many columns one step of indentation is: a CTE or subquery body, a stacked list (`CREATE TABLE` columns, an `INSERT` column list, a long `IN (...)`), an own-line `ON`, a wrapped continuation, a `THEN` row, a procedure body's levels. A column that hangs from a word (the select list under `SELECT `, a leading comma, `AND` under `WHERE`) is alignment and does not move. 1 or more. |
| `indent_style` | `"spaces"` \| `"tabs"` | `"spaces"` | How indentation is written. `tabs` writes each whole step that leads a line as one tab, counted as `indent_width` columns for `width` and for alignment; padding after the indent stays spaces. See [Indentation](style.md#indent-width-and-indent-style-step-width-and-tabs). |
| `clause_keyword_align` | `"left"` \| `"river"` | `"left"` | Root clause keywords flush left, or right-aligned so their last character lands on the gutter. |
| `river_gutter` | integer | `6` | The column a river aligns them to. 6 is the width of `SELECT`. |
| `keyword_case` | `"upper"` \| `"lower"` \| `"preserve"` \| `"capitalize"` | `"upper"` | Case for keywords (`preserve`: as written; `capitalize`: `Select`), and for built-in function and type names unless `function_case` or `type_case` sets them. Your own functions, identifiers and string literals are never touched. |
| `function_case` | `"keyword"` \| `"upper"` \| `"lower"` \| `"preserve"` \| `"capitalize"` | `"keyword"` | Case for the dialect's built-in function names (`SUM`, `COALESCE`, `CURRENT_DATE`). `keyword` follows `keyword_case`; `preserve` keeps the spelling you wrote. An explicit value wins even where sqlfluff reads the word as a keyword (T-SQL `COALESCE`, `CAST`): the generated `.sqlfluff` then lists those words in `ignore_words`. A function you defined, a schema-qualified name and a quoted name are names and never change. |
| `type_case` | `"keyword"` \| `"upper"` \| `"lower"` \| `"preserve"` \| `"capitalize"` | `"keyword"` | Case for built-in type names (`int`, `varchar(10)`, `timestamp with time zone`). `keyword` follows `keyword_case`; `preserve` keeps the spelling you wrote. An explicit value wins for Redshift `interval '1 day'` too, which sqlfluff reads as a keyword. A type you defined is a name and never changes. |
| `identifier_case` | `"preserve"` \| `"upper"` \| `"lower"` | `"preserve"` | Case for unquoted names, where the dialect folds them: `lower` for postgres and redshift, `upper` for snowflake. Any other value for the dialect, and any value but `preserve` for tsql and databricks, is an error. Quoted names, strings, comments and `$$` bodies are never touched. See [identifier_case](style.md#identifier-case-fold-the-names-the-dialect-folds). |
| `literal_case` | `"follow"` \| `"preserve"` \| `"upper"` \| `"lower"` | `"follow"` | Case for the literals `TRUE`, `FALSE` and `NULL` (`follow`: as `keyword_case`; `preserve`: as written). The `NULL` of a column constraint is a keyword, not a literal. See [literal_case](style.md#literal_case-true-false-and-null). |
| `extra_keywords` | list of words | `[]` | Words of your own to case as keywords, where a statement reads one as a bare value (`using hudi`), never where it is a name. See [your own words](style.md#extra_keywords-and-extra_functions-your-own-words). |
| `extra_functions` | list of words | `[]` | Functions of your own to case as built-in ones are. See [your own words](style.md#extra_keywords-and-extra_functions-your-own-words). |
| `line_ending` | `"auto"` \| `"lf"` \| `"crlf"` | `"auto"` | Which line break is written. `auto` keeps the file's own. `--line-ending` on the command line wins over the file. |
| `body_blank_lines` | integer | `0` | Blank lines between the elements of a dollar-quoted body (`DECLARE`, `BEGIN`, each statement, `END`) and after its `AS $$` row. Separate from `blank_lines_between_statements`, which never reaches inside a body. `0` packs the body tight; `1` is 1.7's gap. |
| `tsql_body_blank_lines` | integer, or unset | unset | Blank lines between the statements of a T-SQL procedure, function or trigger body (and of a script-level `BEGIN ... END`). Unset is the house rule: one blank line beside a multi-line statement, one where the source had one, none between one-liners. An integer puts exactly that many between every pair. A setting of its own, not `body_blank_lines`, because that one defaults to `0` and would pack every T-SQL body that has its blank lines today. |
| `body_indent` | integer, or unset | unset | How far a procedure body's statements sit in from its `BEGIN` and `END`. Unset is one `indent_width`, in a `$$` body and a T-SQL body alike. An integer sets it for both. `0` is 1.7's flush `$$` body, where a lone declaration also rides its `DECLARE` row. Also the width of a leading tab on a line of a body that is kept as written (under `indent_style = "tabs"` that width is `indent_width`). |
| `if_layout` | `"fit"` \| `"expanded"` | `"fit"` | Whether an `IF ... THEN stmt; END IF;` written on one line in a `$$` body stays on one row when it fits (`fit`), or is always laid out on rows (`expanded`). A T-SQL `IF` is always on rows. |
| `column_list_layout` | `"fit"` \| `"expanded"` | `"fit"` | Whether a short bracketed column list stays on one line. See [the switches](style.md#the-_layout-switches-always-one-part-to-a-row). |
| `case_layout` | `"fit"` \| `"expanded"` | `"fit"` | Whether a CASE that fits stays on one line. See [the switches](style.md#the-_layout-switches-always-one-part-to-a-row). |
| `in_list_layout` | `"fit"` \| `"expanded"` | `"fit"` | Whether an IN list that fits stays on one line. See [the switches](style.md#the-_layout-switches-always-one-part-to-a-row). |
| `between_layout` | `"fit"` \| `"expanded"` | `"fit"` | Whether BETWEEN and its AND share a line. See [the switches](style.md#the-_layout-switches-always-one-part-to-a-row). |
| `boolean_layout` | `"fit"` \| `"expanded"` | `"fit"` | Whether an AND/OR chain that fits stays on one line. See [the switches](style.md#the-_layout-switches-always-one-part-to-a-row). |
| `format_dollar_bodies` | boolean | `true` | Format inside dollar-quoted (`$$`) procedure and function bodies. `false` passes the whole `CREATE FUNCTION` through byte-identical. |
| `format_script_bodies` | boolean | `false` | Also lay out the scripting bodies `format_dollar_bodies` does not reach: Snowflake Scripting (`CREATE PROCEDURE ... AS $$` in `LANGUAGE SQL`, `EXECUTE IMMEDIATE $$`), Databricks SQL scripting (a `BEGIN ... END` compound statement, alone or as a procedure's body) and Postgres `DO $$`, as a `$$` body is laid out. `false` passes them through as before; `format_dollar_bodies = false` still keeps a `DO` and a Snowflake `$$` body as written. See [Scripting bodies](dialects.md#scripting-bodies). |
| `protect_templating` | boolean | `true` | Mask Jinja/dbt template expressions (`{{ }}`, `{% %}`, `{# #}`) before formatting so a templated model can be formatted at all. |
| `blank_lines_between_statements` | integer, or unset | unset | Force N blank lines between every pair of statements. Unset means the house rule: exactly one blank line between two multi-line statements, whether or not either was laid out (a file with none and a file with four come out the same, so `--check` flags both), and otherwise the adjacency the input had. A line that holds only blanks counts as a blank line. A comment block between two statements goes with the gap: the blank lines before it follow this count, and with N set the ones between it and its statement are held to N as well (otherwise they are kept, up to `max_blank_lines`). The data after a `COPY ... FROM STDIN;`, up to its `\.` row, is never touched. |
| `max_blank_lines` | integer, or unset | unset | The most blank lines in a row outside a string, a block comment and a statement left as written: between statements, in a T-SQL body, and at the top of the file (a file that begins with blank lines loses them). Unset leaves a run as long as it was written. The last blank lines of the file are `final_newline`'s. A `$$` body's count is `body_blank_lines`; setting a count above this one is an error. sqlfluff's LT13 and LT15. |
| `keep_blank_lines_in_statement` | boolean | `false` | Keep a blank line written between two tokens of one statement (between select items, joins, predicates), at the row break where the layout put its token, up to `max_blank_lines`. A gap the layout writes on one row has no row break to hold the line and loses it. `false` drops them, as every release has. sqlfluff's LT15 (`maximum_empty_lines_inside_statements`). |
| `keep_line_breaks` | boolean | `false` | Keep a line break you wrote between two items of a list or clause, even where they fit one line. See [keep_line_breaks](style.md#keep_line_breaks-your-breaks-stay). |
| `strip_trailing_whitespace` | boolean | `true` | Remove whitespace after a `;`, on a line that holds nothing else, and after a comment. Never inside a string, a quoted name, a `$$` body or the lines of a block comment, and never inside a statement left as written (declined, `-- sqlalign: skip`, an off region): the blanks before it and after its `;` still go. `false` leaves all of it as written. sqlfluff's LT01. |
| `final_newline` | `"keep"` \| `"ensure"` | `"keep"` | `keep` leaves the end of the file as written. `ensure` ends it with exactly one line break: a missing one is added and a run of blank lines at the end is cut. An empty file stays empty. sqlfluff's LT12. |
| `dialect` | `"databricks"` \| `"postgres"` \| `"redshift"` \| `"snowflake"` \| `"tsql"` | `postgres` | The engine the SQL will run on. Resolved per file from the config nearest it, so one command can span a Postgres tree and a Redshift one. `--dialect` overrides it. |
| `exclude` | list of glob strings (a bare string is also accepted) | none | Skip matching files when a directory is expanded. Selects files, not style. See [Excluding files](#excluding-files). |

`neq_style`, `table_alias_style` and `decimal_style` were removed in 1.8: sqlalign never changes which words are written. A config key or flag that names one fails with a message naming the sqlfluff rule that owns the choice (CV01 for `<>` against `!=`, AL01 for `AS` on a table alias; sqlfluff has no rule for `NUMERIC` against `DECIMAL`), or warns under `--no-strict-config`.

### Not config keys

Every setting has a config key. `--dialect` has one too (see the `dialect` row above),
and each flag overrides its key for a one-off run.

### `width` limits padding and wraps long expressions

`width` drives two things. A long expression (an operator chain, a call, a
`CASE`, a window, a list, a subquery) wraps once its row passes the width, and an
alignment scope is not padded at all if padding would put any of its rows past
it. A row is held to the width, the statement's `;` included. The one allowance
is a construct anchored deep in an indent: it gets `anchor + 60` columns, plus 5
characters of grace, rather than being shredded into one token per row. Lowering
`width` therefore wraps and unpads more of the file; the output changes with it.
Text with no place to break (one long string literal or name) stays on its row.

### `on_placement = "own_line"` retires the `ON` column

With `own_line`, the `ON` drops below the table reference (`FROM` block shown):

```sql
FROM customers               cust
INNER JOIN orders            ord
   ON ord.customer_id     = cust.customer_id
LEFT JOIN order_line_items   line_items
   ON line_items.order_id = ord.order_id
LEFT JOIN shipping_addresses addr
   ON addr.order_id       = ord.order_id
  AND addr.address_type   = 'shipping'
```

There is no longer an `ON` sitting after each alias, so the `join_conditions`
target has nothing to act on. Set `on_placement = "own_line"` and
`join_conditions` together and only the first has an effect.

## Presets

A preset is one word instead of a handful of keys. Pick the one closest to your
team's existing style and override the rest.

| Preset | Sets | For |
|---|---|---|
| `house` | nothing set, so the built-in defaults apply | Teams adopting sqlalign's columnar style as-is: aligned, leading separators, `ON` inline, uppercase keywords. |
| `compact` | `align = false` | Teams that want sqlalign's line structure without the padding. 9 of 10 published SQL style guides produce unpadded output, so this is the widest-reach starting point. |
| `trailing` | `comma_position = "trailing"`, `boolean_operator_position = "trailing"` | Teams that want the alignment but write trailing commas (8 of 10 guides) and trailing booleans (7 of 10). |
| `dbt` | `keyword_case = "lower"`, `comma_position = "trailing"`, `align = false` | dbt and analytics-engineering repos. |

Everything a preset does not set stays at the built-in default: `dbt` leaves
`boolean_operator_position` at `leading`, for instance. Run
`sqlalign --isolated --preset NAME --show-config file.sql` to see the full
picture for any of them.

The `house`, `compact` and `trailing` blocks below are all the same input query,
formatted under each preset; `dbt` uses a CTE query so its one deviation is
visible.

### `house`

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

### `compact`

Same line structure, every run of padding collapsed to one space.

```sql
-- #13: multi-character aliases (mixed lengths)
SELECT cust.customer_id
     , cust.email
     , ord.order_id
     , ord.total
     , line_items.product_id
     , line_items.quantity
     , addr.city
FROM customers cust
INNER JOIN orders ord ON ord.customer_id = cust.customer_id
LEFT JOIN order_line_items line_items ON line_items.order_id = ord.order_id
LEFT JOIN shipping_addresses addr ON addr.order_id = ord.order_id
  AND addr.address_type = 'shipping'
WHERE ord.order_date >= '2026-07-01'
  AND cust.segment = 'enterprise';
```

### `trailing`

Alignment intact; both separators move to the end of the line.

```sql
-- #13: multi-character aliases (mixed lengths)
SELECT cust.customer_id,
       cust.email,
       ord.order_id,
       ord.total,
       line_items.product_id,
       line_items.quantity,
       addr.city
FROM customers               cust
INNER JOIN orders            ord        ON ord.customer_id     = cust.customer_id
LEFT JOIN order_line_items   line_items ON line_items.order_id = ord.order_id
LEFT JOIN shipping_addresses addr       ON addr.order_id       = ord.order_id AND
                                           addr.address_type   = 'shipping'
WHERE ord.order_date >= '2026-07-01' AND
      cust.segment    = 'enterprise';
```

### `dbt`, and its one deviation

```sql
-- #6: CTEs
with monthly_revenue as (
  select customer_id,
         date_trunc('month', order_date) as month,
         sum(total) as revenue
  from orders
  group by 1, 2
),

top_customers as (
  select customer_id
  from monthly_revenue
  group by customer_id
  having sum(revenue) > 10000
)

select m.customer_id,
       m.month,
       m.revenue
from monthly_revenue m
join top_customers t on t.customer_id = m.customer_id
order by m.customer_id,
         m.month;
```

**The deviation:** dbt's own style guide indents a nested block 4 spaces.
sqlalign indents a CTE body **2**, as you can see above. sqlalign's indent
literals are three different concepts internally rather than one knob, so there
is no setting that changes this. If your dbt project enforces 4-space CTE
bodies in review, this preset will fight you on exactly that one point and
nothing else.

## Unknown keys are an error

A key sqlalign does not recognise stops the run. The file is left untouched and
the exit code is `2`:

```
$ sqlalign q.sql
sqlalign: /home/you/warehouse/.sqlalign.toml: unknown setting(s) ['comma_postion']; valid: ['align', 'align_max_gap', 'align_targets', 'align_within_width', 'between_layout', 'blank_after_with', 'blank_lines_between_clauses', 'blank_lines_between_statements', 'body_blank_lines', 'body_indent', 'body_query_placement', 'body_tabs', 'boolean_layout', 'boolean_operator_position', 'case_layout', 'clause_keyword_align', 'column_list_layout', 'comma_position', 'dialect', 'exclude', 'explain_placement', 'extra_functions', 'extra_keywords', 'final_newline', 'format_dollar_bodies', 'format_script_bodies', 'function_case', 'identifier_case', 'if_layout', 'in_list_layout', 'indent_style', 'indent_width', 'keep_blank_lines_in_statement', 'keep_line_breaks', 'keyword_case', 'layout_style', 'leading_comma_space', 'line_ending', 'literal_case', 'max_blank_lines', 'on_placement', 'operator_position', 'other_off_markers', 'preset', 'protect_templating', 'river_gutter', 'select_indent', 'select_placement', 'semicolon_placement', 'strip_trailing_whitespace', 'then_placement', 'tsql_body_blank_lines', 'type_case', 'width']
```

This is deliberate, and it is the opposite of what most tools do. A typo in a
committed config that is silently ignored means a whole team believes it has a
setting it does not have, and finds out from a surprising diff months later. A
failure at the moment you commit the typo costs you thirty seconds; a silent
no-op costs you the trust you had in the file.

The same strictness applies to values, not just key names. Every one of these
exits `2` without touching a file:

| Config | Error |
|---|---|
| `comma_position = "sideways"` | `comma_position must be 'leading' or 'trailing', got 'sideways'` |
| `width = "wide"` | `width must be an integer, got 'wide'` |
| `width = -5` (or `--width -5`) | `width must be 0 (off) or more, got -5` |
| `align = "no"` | `align must be true or false, got 'no'` |
| `select_indent = "2"` | `select_indent must be an integer, got '2'` |
| `align_targets = ["aliases", "typo"]` | `unknown align_targets ['typo']; valid: ['aliases', 'case_results', 'column_aliases', 'column_constraints', 'column_types', 'join_conditions', 'operators', 'table_aliases', 'table_names', 'trailing_comments', 'values']` |
| `preset = "nice"` | `unknown preset 'nice'; valid: ['compact', 'dbt', 'gitlab', 'house', 'river', 'trailing']` |
| malformed TOML | `invalid TOML: ...` |

### `--no-strict-config`

Pass `--no-strict-config` to downgrade the unknown-key failure to a warning. The
unrecognised key is dropped and formatting proceeds:

```
$ sqlalign --no-strict-config --stdout q.sql
sqlalign: /home/you/warehouse/.sqlalign.toml: unknown setting(s) ['comma_postion']; valid: [...]
SELECT a
     , b
FROM t
WHERE a = 1
  AND b = 2;
```

Use it when one config file is shared with a **newer** sqlalign that knows keys
your version does not, such as a mixed-version team, or a rollout in progress. Do not
use it as a default in CI: that gives you the silent no-op the strict behaviour
exists to prevent. Note that it only relaxes unknown **keys**; a bad *value* is
still a hard error either way.

## Inspecting what will be applied

`--show-config` prints the effective settings and the file they came from, then
exits without formatting anything:

```
$ sqlalign --show-config models/orders.sql
# /home/you/warehouse/.sqlalign.toml
width = 100
layout_style = "hanging"
align = true
align_targets = ["aliases", "join_conditions", "operators"]
# align_max_gap is unset: every row is padded to the widest one.
align_within_width = true
if_layout = "fit"
column_list_layout = "fit"
case_layout = "fit"
in_list_layout = "fit"
between_layout = "fit"
boolean_layout = "fit"
explain_placement = "own_line"
body_query_placement = "stepped"
blank_after_with = "keep"
comma_position = "trailing"
leading_comma_space = true
boolean_operator_position = "trailing"
operator_position = "leading"
on_placement = "inline"
then_placement = "inline"
select_placement = "inline"
select_indent = 2
indent_width = 2
indent_style = "spaces"
clause_keyword_align = "left"
river_gutter = 6
body_blank_lines = 0
body_tabs = "spaces"
blank_lines_between_clauses = 0
semicolon_placement = "inline"
other_off_markers = false
strip_trailing_whitespace = true
final_newline = "keep"
keep_blank_lines_in_statement = false
keep_line_breaks = false
format_dollar_bodies = true
format_script_bodies = false
keyword_case = "upper"
function_case = "keyword"
type_case = "keyword"
identifier_case = "preserve"
literal_case = "follow"
extra_keywords = []
extra_functions = []
line_ending = "auto"
protect_templating = true
# blank_lines_between_statements is unset: one blank line between two
# multi-line statements, none otherwise. Set an integer to force a count.
# max_blank_lines is unset: a run of blank lines keeps the length it was written with.
# tsql_body_blank_lines is unset: one blank line beside a multi-line statement in a
# T-SQL body, none between one-liners. Set an integer to force a count.
# body_indent is unset: 2 (indent_width) in a body.
```

The body is valid TOML you can paste straight into a `.sqlalign.toml`. That
round trip is a tested guarantee, which is why an unset
`blank_lines_between_statements` is emitted commented out rather than as
something with no TOML spelling.

Three things to know about it:

- It reports on the **first path** you give it, since config resolution is per
  file. To compare two directories, run it twice.
- The path does not have to be a file that exists, or a file at all. A directory
  works, and so does a filename you are about to create, since sqlalign only needs a
  location to start the walk from.
- With `--isolated` it prints `# built-in defaults (no config file found)` even
  when a config file exists nearby. That header means "none was consulted", not
  "none is there".

## Overriding discovery

| Flag | Effect |
|---|---|
| `--config PATH` | Use this file instead of discovering one. Any filename works, and it does not have to be called `.sqlalign.toml`. A `pyproject.toml` passed this way is still read from its `[tool.sqlalign]` table. |
| `--isolated` | Ignore every config file and start from the built-in defaults. Presets and flags still apply, so `--isolated --preset dbt` is meaningful. |

`--config` pointing at a file that does not exist is an error, not a fallback to
discovery:

```
$ sqlalign --config /tmp/nope.toml --check q.sql
sqlalign: /tmp/nope.toml: [Errno 2] No such file or directory: '/tmp/nope.toml'
```

Reach for `--isolated` when you want to prove what sqlalign does with no local
influence: reproducing a bug report, or checking whether a config is the reason
for a diff you did not expect.

## Excluding files

`exclude` skips files when you hand sqlalign a **directory**. It selects files
rather than style, so it never reaches the formatter.

```toml
exclude = ["vendor/*", "*.gen.sql"]
```

Given that config and a tree holding `models/orders.sql`,
`models/build.gen.sql`, `vendor/v.sql` and `vendor/deep/d.sql`, only the first is
considered:

```sh
$ sqlalign --check .
would reformat models/orders.sql
```

The rules:

- **Patterns are `fnmatch` globs**, matched against each file's path relative to
  the directory you named, and also against its bare filename. `*.gen.sql`
  therefore matches at any depth, and `*` spans `/`, so `vendor/*` also excludes
  `vendor/deep/d.sql`.
- **Relative to the directory you named, not the repo root.** With the config
  above, `sqlalign --check .` from the repo root skips `vendor/`. But
  `sqlalign --check vendor` expands `vendor` as the root, so the file's relative
  path is `v.sql`, `vendor/*` does not match, and it gets formatted. Name the
  root you wrote the patterns against.
- **A file named explicitly on the command line is never excluded.** Asking for
  it by name is a clearer signal of intent than a pattern in a config, so
  `sqlalign vendor/v.sql` formats it regardless. A caller that passes every
  changed file by name, as pre-commit does, adds `--force-exclude` to have the
  patterns apply to those too, matched against each file's path relative to the
  directory of the config that holds them.
- **`--exclude GLOB` adds to the config's patterns** rather than replacing them,
  and is repeatable.
- **`--isolated` drops the config's patterns too**, since it consults no config
  at all. Expect it to pick up files your normal runs skip.

`.git` and `node_modules` are skipped whatever `exclude` says, and `--no-strict-config`
applies to the config read here, as it does everywhere else.

A bare string is accepted where you would write a one-element list, so
`exclude = "*.gen.sql"` works.

## A realistic committed config

This is the shape most repos end up with: a preset, two or three deliberate
overrides, and the excludes.

```toml
# .sqlalign.toml, committed at the repo root
#
# Style is `trailing`: sqlalign's columnar alignment, but with the commas and
# AND/OR at end of line, which is what our existing SQL already does.
preset        = "trailing"

# Alignment we actually want. `case_results`, `column_types` and
# `column_constraints` are left out, so those collapse to single spaces.
align_targets = ["aliases", "operators", "join_conditions"]

width         = 100

# Generated and third-party SQL is not ours to restyle.
exclude       = ["vendor/*", "*.gen.sql"]
```

Verify it before you commit:

```
$ sqlalign --show-config models/orders.sql
# /home/you/warehouse/.sqlalign.toml
width = 100
layout_style = "hanging"
align = true
align_targets = ["aliases", "join_conditions", "operators"]
# align_max_gap is unset: every row is padded to the widest one.
align_within_width = true
if_layout = "fit"
column_list_layout = "fit"
case_layout = "fit"
in_list_layout = "fit"
between_layout = "fit"
boolean_layout = "fit"
explain_placement = "own_line"
body_query_placement = "stepped"
blank_after_with = "keep"
comma_position = "trailing"
leading_comma_space = true
boolean_operator_position = "trailing"
operator_position = "leading"
on_placement = "inline"
then_placement = "inline"
select_placement = "inline"
select_indent = 2
indent_width = 2
indent_style = "spaces"
clause_keyword_align = "left"
river_gutter = 6
body_blank_lines = 0
body_tabs = "spaces"
blank_lines_between_clauses = 0
semicolon_placement = "inline"
other_off_markers = false
strip_trailing_whitespace = true
final_newline = "keep"
keep_blank_lines_in_statement = false
keep_line_breaks = false
format_dollar_bodies = true
format_script_bodies = false
keyword_case = "upper"
function_case = "keyword"
type_case = "keyword"
identifier_case = "preserve"
literal_case = "follow"
extra_keywords = []
extra_functions = []
line_ending = "auto"
protect_templating = true
# blank_lines_between_statements is unset: one blank line between two
# multi-line statements, none otherwise. Set an integer to force a count.
# max_blank_lines is unset: a run of blank lines keeps the length it was written with.
# tsql_body_blank_lines is unset: one blank line beside a multi-line statement in a
# T-SQL body, none between one-liners. Set an integer to force a count.
# body_indent is unset: 2 (indent_width) in a body.
```

And what it produces:

```sql
-- #13: multi-character aliases (mixed lengths)
SELECT cust.customer_id,
       cust.email,
       ord.order_id,
       ord.total,
       line_items.product_id,
       line_items.quantity,
       addr.city
FROM customers               cust
INNER JOIN orders            ord        ON ord.customer_id     = cust.customer_id
LEFT JOIN order_line_items   line_items ON line_items.order_id = ord.order_id
LEFT JOIN shipping_addresses addr       ON addr.order_id       = ord.order_id AND
                                           addr.address_type   = 'shipping'
WHERE ord.order_date >= '2026-07-01' AND
      cust.segment    = 'enterprise';
```

Then gate it in CI with `sqlalign --check .`, which writes nothing and exits `1`
if any file would change.

## Staging adoption across a legacy repo

Two keys exist for repos you cannot reformat all at once:

- `format_dollar_bodies = false` leaves `$$` procedure and function bodies
  alone, so you can adopt sqlalign for queries before you take on stored
  procedures.
- A nested `.sqlalign.toml` scopes a different style to a subtree. Put
  `preset = "compact"` in `legacy/` and the rest of the repo keeps the house
  style, with no flag juggling at the call site.

## Error reference

Every config failure exits `2` and prints to stderr. A broken config never gets
guessed past: the file it applies to is left untouched, but because resolution is
per file, **other files in the same run still process**. Formatting two files
where only one has a broken config gives you the good file's output, the error on
stderr, and exit `2`.

| Message | Cause | Fix |
|---|---|---|
| `unknown setting(s) [...]; valid: [...]` | A key sqlalign does not recognise | Fix the spelling, or `--no-strict-config` for a mixed-version rollout |
| `<key> must be ...` | A valid key with an invalid value | Use one of the listed values |
| `width must be an integer, got ...` | `width` given a string or float | Write it unquoted: `width = 100` |
| `<key> must be true or false, got ...` | `align`, `format_dollar_bodies` or `protect_templating` given a string or a number. A string is not read as a truth value: `align = "no"` would otherwise have turned alignment on | Write `true` or `false`, unquoted |
| `<key> must be an integer, got ...` | `select_indent`, `indent_width`, `river_gutter`, `body_blank_lines`, `body_indent`, `align_max_gap`, `max_blank_lines`, `tsql_body_blank_lines` or `blank_lines_between_statements` given a string or a boolean | Write the number unquoted |
| `not valid UTF-8 (a UTF-16 file? save it as UTF-8)` | The config was saved as UTF-16 (Notepad's "Unicode") or another encoding | Save it as UTF-8. A UTF-8 byte-order mark is accepted |
| `align_targets must be a list, got ...` | `align_targets` given a non-list | Write it as a TOML array |
| `unknown align_targets [...]` | A misspelled target name | Use one of the six listed |
| `unknown preset '...'` | A misspelled preset | `house`, `compact`, `trailing`, `dbt` |
| `blank_lines_between_statements must be a non-negative integer or unset, got ...` | A negative or non-integer count | Use `0` or more, or delete the key |
| `invalid TOML: ...` | The file does not parse | Fix the syntax |
| `<path>: [Errno 2] No such file or directory` | `--config` points at nothing | Correct the path |
| `exclude must be a list of glob patterns` | `exclude` given a non-string, non-list | Write a string or an array of strings |

`exclude` is the one exception to per-file recovery. It is read while expanding
the directories you named, before any file is formatted, so a bad `exclude`
aborts the whole run with an argparse-style `sqlalign: error: ...` and a usage
banner rather than a per-file message.
