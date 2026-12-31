# Command-line reference

```
sqlalign [OPTIONS] FILE_OR_DIRECTORY...
```

Every flag below is the complete set: this page is written against
`sqlalign --help` and nothing is omitted. New to the tool? Start with
[Getting started](getting-started.md); this page is for looking things up. For
committing these settings to a config file rather than typing them, see
[Configuration](configuration.md).

Defaults marked *(house)* are what you get with no config file and no flags.

## Positional arguments

| Argument | Default | What it does |
|---|---|---|
| `files …` | required | One or more files or directories. A **directory** is searched recursively for `*.sql`, in sorted order so a run is reproducible. `.git` and `node_modules` are never walked (name a file inside one and it is formatted), a directory that happens to be called `x.sql` is not a file, and a link that loops back is walked once. A name with `*`, `?` or `[` that matches nothing on disk is expanded by sqlalign itself, so `sub\*.sql` works from PowerShell and cmd, where no shell does it; one that matches nothing is an error. At least one path is required, except with `--show-config`, `--print-sqlfluff-config`, `--init` and `--gui`. |
| `-h`, `--help` | none | Print the usage summary and exit. |
| `--version` | none | Print the installed version and exit. |

Where the `sqlalign` command is not on the `PATH`, `python -m sqlalign` runs the
same thing.

A single `-` reads stdin and writes the result to stdout, which is what an
editor's format-on-save runs through a generic external-formatter setting:

```sh
cat query.sql | sqlalign -
sqlalign - --dialect tsql < query.sql
```

`--check` and `--diff` still report rather than write when the input is `-`,
so `sqlalign --check -` is a gate on piped SQL. `-` cannot be combined with
file arguments: stdin is read once, so that has no sensible reading.

## Output mode

By default sqlalign **rewrites each file in place** and prints nothing. These
flags change that.

| Flag | Default | What it does |
|---|---|---|
| `--check` | off | Write nothing. Print `would reformat <path>` for each file that is not already formatted. Exit `1` if any is. |
| `--stdout` | off | Write the formatted result to stdout instead of rewriting the file. Exit `0`. |
| `--diff` | off | Write nothing. Print a unified diff of what would change. Exit `1` if anything would. The patch applies with `git apply -p0` from the directory you ran it in: paths are written with `/` on every platform, and a last line with no newline carries the `\ No newline at end of file` marker. |
| `--quiet`, `-q` | off | With `--check` or `--diff`, print no summary line and no hint. |
| `--lines START:END` | off | Format only statements overlapping these 1-based, inclusive lines; the rest of the file comes back byte-identical. Repeatable. A bare `--lines 12` is that one line. Applies to a single file or `-`. |
| `--line-ending {auto,lf,crlf}` | `auto` | Line endings to write. `auto` preserves each file's own: a CRLF file stays CRLF, and an already-formatted CRLF file does not report a spurious diff. Also the `line_ending` config key; the flag wins. |

**`--check`, `--stdout` and `--diff` are mutually exclusive.** Passing two is an
argument error, not a silent precedence rule:

```
sqlalign: error: argument --stdout: not allowed with argument --check
```

With `--check` and `--diff` over more than one file, or none, the last line on stderr
is a count, `sqlalign: 214 files checked, 3 would change`; a directory with no `.sql` file in it says so rather than
passing silently. A write run prints nothing. `--stdout` over several files puts a
newline between two when the first has none, so the last line of one never runs into
the first of the next.

A file with lone `\r` (classic-Mac) line endings is not a shape sqlalign models;
it is passed through untouched with a warning.

Files, stdin and stdout are UTF-8 whatever the system locale, and stdout writes
exactly the line endings chosen above (no `\r\n` added on Windows). A UTF-8
byte-order mark, as SSMS saves, is kept.

A UTF-16 file that starts with a byte-order mark (SSMS "Unicode"), little- or
big-endian, is read and written back in its own encoding, mark and line endings
kept; `-` and `--stdout` over one file write it in that encoding too. `--stdout`
over several files is one stream, so it is all UTF-8. `--diff` is printed in UTF-8.
Any other file that is not UTF-8, UTF-16 without a mark included, is reported and
left unchanged.

## File selection

| Flag | Default | What it does |
|---|---|---|
| `--exclude GLOB` | none | Skip files matching this glob **when expanding a directory**. Repeatable. Matched against the path relative to the directory you named (posix separators, `fnmatch` semantics) and against the bare filename. Also settable as `exclude` in a config file. |

A file you name explicitly on the command line is **never** excluded. Naming it
is a clearer signal of intent than a pattern in a config file.

| Flag | Default | What it does |
|---|---|---|
| `--force-exclude` | off | Apply the exclude patterns (`--exclude` and the config's) to files named on the command line as well. For a caller that passes every changed file by name, which is what pre-commit does. Patterns from a config are matched against the path relative to that config's directory. |

Exclusions are resolved per directory argument, before per-file style
resolution, from `--exclude` plus the `exclude` key of the config discovered at
that directory.

## Speed

A run formats every file in one process by default. `--jobs` spreads the files
over worker processes, and a cache of formatted results lets a file that has not
changed skip formatting altogether. They combine.

| Flag | Default | What it does |
|---|---|---|
| `--jobs N`, `-j N` | `1` | Format files in `N` worker processes, or `auto` for one per CPU. Never more than the number of files or twice the CPUs the process may use (61 on Windows). Everything printed, every exit code and every file written is what a serial run produces, in input order. Below two files, or with `-` (stdin), it runs in-process. A worker that dies is reported against its file and exits `2`. |
| `--no-cache` | off | Do not read or write the cache. |
| `--cache-dir DIR` | see below | Keep the cache in `DIR`. |

The cache holds, for each file, what formatting it produced: the text, the
warnings and the declines, so a cached run reports exactly what an uncached one
does, `--report` counts included. An entry is found by a hash of everything that
decides the answer: the sqlalign and sqlglot versions and the installed code,
the dialect, every resolved setting, the `--lines` ranges, the line ending and the
file's own text. A change to any of them is a different key, so an entry can go
stale only in the sense that nothing asks for it again; a file edited back to an
earlier text is answered from that text's entry.

Cache hits are signed. Each entry carries an HMAC-SHA256 over the whole entry (text,
warnings, declines, outcomes) and its own key, made with a random key kept in your user
state directory, outside the cache, readable by you alone and created on first use. The
entry key already covers the sqlalign and sqlglot versions, every option and the input
bytes. An entry without a valid signature (planted, edited, renamed or from another
key) is deleted and formatted again.
A cache directory that another user owns, or that group or others can write to, is not
used at all (one warning on stderr). A new directory is created `0700` and marked with a
`CACHEDIR.TAG`. Only a marked directory is ever cleaned, and only of files named like
entries, so `--cache-dir` pointed at a folder of your own files deletes none of them.

It lives outside the repository: `$SQLALIGN_CACHE_DIR` if set, otherwise
`~/Library/Caches/sqlalign` on macOS, `$XDG_CACHE_HOME/sqlalign` (`~/.cache/sqlalign`) elsewhere. On Windows there is no
default: the standard library cannot check who owns a directory there, so the cache is
off unless you name one with `--cache-dir` or `$SQLALIGN_CACHE_DIR`. It is safe to delete at
any time. Entries not used for 30 days are removed, checked at most once a day. A
cache that cannot be written (read-only, full) is ignored. A statement that hit an
internal error is never cached. In CI, restore and save the directory between runs
to keep it warm, and set `SQLALIGN_CACHE_SECRET` to the same secret in every job: the
signing key is otherwise per machine, so a restored cache without it only misses. The
secret must be at least 32 characters (a shorter one is refused with one line on stderr
and no cache is used). Generate it with
`python -c "import secrets; print(secrets.token_hex(32))"`, keep it in the CI's secret
store, and never expose it to untrusted branches (fork pull requests): whoever has it
can write entries that are believed.

## Reports and gates

| Flag | Default | What it does |
|---|---|---|
| `--report` | off | Print a coverage summary: how many statements were formatted and what the rest declined on (a statement whose layout was abandoned, `layout abandoned: ^ would be respelt`, is a decline and is not counted as handled). Adds output without changing the mode, so on its own it still rewrites; pair it with `--check` to survey without writing. With `--stdout`, or for `-`, the report goes to **stderr** so the SQL on stdout stays clean. |
| `--max-declines N` | none | Exit `3` if more than `N` statements were declined: passed through, or cased but not laid out (implies `--report`). `N` is 0 or more. |

`--check` fails on a file that would change, and a declined statement does not make
it change: a statement passed through untouched is clean, and exits `0`. A decline
that still recases the keywords (`layout abandoned`, `select mod(a, 7)` in lower
case) would change the file, so it counts as a change and exits `1`. When a
statement was declined, `--check` says so on stderr and names `--max-declines 0`,
the flag that makes a decline fail with `3`.

## Linting

| Flag | Default | What it does |
|---|---|---|
| `--lint` | off | After formatting, run sqlfluff over the result (needs the optional `sqlalign[lint]` extra). The dialect is passed to sqlfluff where the repository's own config names none. |
| `--sqlfluff-config PATH` | discovered | Lint with this sqlfluff config instead of the one discovered next to each file. For a shared config that lives outside the repository. Requires `--lint`. |
| `--print-sqlfluff-config` | off | Print a `.sqlfluff` that lets sqlfluff run alongside sqlalign without fighting it, for the dialect and settings that apply to the first file given, and exit. |
| `--merge FILE` | none | With `--print-sqlfluff-config`: print `FILE` (your `.sqlfluff`, `setup.cfg` or `tox.ini`) with sqlalign's settings added instead of a new file. Never writes `FILE`: redirect to a new one and compare. A key you set keeps your value (a note on stderr says where sqlalign would differ); `exclude_rules` gains the missing rules in front of yours. |

## Utilities

| Flag | Default | What it does |
|---|---|---|
| `--init` | off | Write a commented `.sqlalign.toml` in the current directory and exit. Every setting is commented out, so the file changes nothing until you edit it. `--preset` and `--dialect` are written live: choosing one is the decision you just made. It refuses to overwrite a file. |
| `--gui` | off | *(Experimental)* open the settings panel with a live preview, and exit. |

## Configuration

sqlalign reads a `.sqlalign.toml`, or a `[tool.sqlalign]` table in a
`pyproject.toml`, discovered by walking up from each file being formatted.
Precedence is **built-in defaults → preset → config file → command-line flags**.

| Flag | Default | What it does |
|---|---|---|
| `--config PATH` | discovered | Use this config file instead of discovering one. Cannot be combined with `--isolated`. |
| `--isolated` | off | Ignore any config file and use the built-in defaults. |
| `--show-config` | off | Print the effective settings as TOML and exit `0`. Formats nothing. With no file it reports the settings that apply in the current directory. The first line is the config file they came from, or `# built-in defaults (no config file found)`. |
| `--no-strict-config` | off | Warn on unknown config keys instead of failing, also for the `exclude` read while a directory is expanded. By default an unknown key is a hard **error** (exit `2`). A typo in a committed config would otherwise mean a team believes it has a setting it does not have. |
| `--dialect {databricks,postgres,redshift,snowflake,tsql}` | `postgres` | Dialect to parse and emit. Overrides `dialect` in the config file. |

`--show-config` resolves the config against the **first** path you give it, so
in a repo with per-directory configs, ask about the directory you care about.
Its output is valid TOML you can paste straight into a config file:

```sh
sqlalign --show-config .
```

```toml
# built-in defaults (no config file found)
width = 100
layout_style = "hanging"
align = true
align_targets = ["aliases", "case_results", "column_aliases", "column_constraints", "column_types", "join_conditions", "operators", "table_aliases"]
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
comma_position = "leading"
leading_comma_space = true
boolean_operator_position = "leading"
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
```

### Valid config keys

Every key below is accepted in `.sqlalign.toml` or `[tool.sqlalign]`. Anything
else is an error unless you pass `--no-strict-config`.

`align` · `align_max_gap` · `align_targets` · `align_within_width` · `blank_after_with` · `blank_lines_between_clauses` · `body_query_placement` · `body_tabs` · `leading_comma_space` · `other_off_markers` · `semicolon_placement` · `blank_lines_between_statements` ·
`boolean_operator_position` · `operator_position` · `clause_keyword_align` · `comma_position` ·
`dialect` · `exclude` · `explain_placement` · `format_dollar_bodies` · `format_script_bodies` · `function_case` · `identifier_case` · `literal_case` · `extra_keywords` · `extra_functions` · `if_layout` · `column_list_layout` · `case_layout` · `in_list_layout` · `between_layout` · `boolean_layout` ·
`final_newline` · `keep_blank_lines_in_statement` · `keep_line_breaks` · `keyword_case` · `layout_style` · `line_ending` · `max_blank_lines` · `body_blank_lines` · `body_indent` · `indent_style` · `indent_width` · `on_placement` · `preset` · `protect_templating` · `river_gutter` ·
`select_indent` · `select_placement` · `strip_trailing_whitespace` · `then_placement` · `tsql_body_blank_lines` · `type_case` · `width`

## Formatting a selection

```console
$ sqlalign --lines 40:58 models/orders.sql        # just those lines
$ sqlalign --lines 12 --lines 40:58 orders.sql    # two selections
$ sqlalign --diff --lines 40:58 orders.sql        # review before writing
```

**The unit is the statement, not the line.** Half a statement does not parse, so
a range starting or ending inside one formats that statement entire, which is
also what a dragged editor selection means. A range that covers only blank lines
selects nothing and the file is left alone. A statement inside an `-- sqlalign: off`
region is left as written whatever the range says.

Everything outside the range is byte-identical, including the blank lines around
it. Asking for line 12 is not asking for the spacing at line 40 to be
normalised.

The use this exists for is adopting sqlalign on a repository nobody wants to
reformat in one commit: format the lines your change touches, leave the rest,
and the review stays about your change. For an editor filter that hands over
just the selected text (a visual selection piped through `:!` in vim), use
stdin instead: `sqlalign -` formats what it is given and needs no line numbers.

Three
of the four `--no-*` flags map onto the positive keys: `--no-align` is
`align = false`, `--no-protect-templating` is `protect_templating = false`, and
`--no-format-bodies` is `format_dollar_bodies = false`. The fourth,
`--no-strict-config`, is not a style setting at all: it changes how the config
file itself is read.

## Style

| Flag | Default | What it does |
|---|---|---|
| `--preset {compact,dbt,gitlab,house,river,trailing}` | none (the `house` defaults) | Named starting point. Sets a **base** that config keys and flags then layer on top of, so `--preset compact --comma-position trailing` means both. Not passing it leaves any `preset` key in your config file in force. |
| `--width WIDTH` | `100` | Line width. Long expressions wrap past it, and an alignment scope whose padding would pass it is not padded. A row is held to the width, the `;` included; a construct anchored deep in an indent gets `anchor + 60` columns, plus 5 characters of grace. |
| `--blank-lines-between-statements N` | unset | Force N blank lines between every pair of statements. Unset is the house rule: exactly one blank line between two **multi-line** statements and none otherwise, so a run of one-line `GRANT`s stays a block. `0` removes them all. |
| `--no-align` | off *(aligned)* | Emit one space between tokens instead of padding them into columns. Same line structure, no padding. This is what 9 of 10 published SQL style guides call for. |
| `--align-targets a,b,…` | all but `table_names`, `trailing_comments`, `values` | Comma-separated alignment columns to keep. Anything left out collapses to a single space. See the table below. |
| `--comma-position {leading,trailing}` | `leading` *(house)* | Where the separator comma sits in a stacked list: select items, `GROUP BY`/`ORDER BY` terms, `INSERT` columns, `UPDATE SET` assignments, `CREATE TABLE` columns, window terms. |
| `--boolean-operator-position {leading,trailing}` | `leading` *(house)* | Where `AND`/`OR` sit when a predicate spans lines. The condition column is identical either way, and only the operator moves. |
| `--layout-style {hanging,block}` | `hanging` *(house)* | `block` puts a clause keyword on its own row with its contents a step in, and indents subqueries and `CASE` rows. It aligns no column in a query. See [layout_style](style.md#layout-style-block-indentation). |
| `--operator-position {leading,trailing}` | `leading` | Where `\|\|` and arithmetic operators sit when a chain of them wraps. |
| `--keep-line-breaks` | off | Keep a break you wrote between two items of a list or clause, even where they would fit one line. |
| `--column-list-layout {fit,expanded}` | `fit` | Always put one column per row in an `INSERT`, view, CTE or key column list. |
| `--case-layout {fit,expanded}` | `fit` | Always put each `WHEN`, `ELSE` and `END` of a `CASE` on its own row. |
| `--in-list-layout {fit,expanded}` | `fit` | Always put one item per row in an `IN` list of two or more. |
| `--between-layout {fit,expanded}` | `fit` | Always put `BETWEEN`'s `AND` on its own row. |
| `--boolean-layout {fit,expanded}` | `fit` | Always break every `AND`/`OR` chain. |
| `--on-placement {inline,own_line}` | `inline` *(house)* | Whether a `JOIN`'s `ON` rides the table line or drops below it. **`own_line` retires the FROM-block-wide `ON` column** (there is no longer an `ON` after each alias to align), so `join_conditions` has nothing to act on. |
| `--then-placement {inline,own_line}` | `inline` *(house)* | Whether a `$$` body's `IF` and `ELSIF` keep `THEN` on the condition's row (`inline`, the statements one step under it) or drop it to a row of its own with a lone statement after it (`own_line`, 1.7's form). |
| `--select-placement {inline,own_line}` | `inline` *(house)* | Whether the first select item rides the `SELECT` line. |
| `--select-indent N` | `2` | Columns the select list indents under `--select-placement own_line`. 1 or more. Its own width: `--indent-width` does not move it. |
| `--indent-width N` | `2` | Columns one step of indentation is: a CTE or subquery body, a stacked list, an own-line `ON`, a wrapped continuation, a procedure body's levels. Columns that hang from a word are alignment and do not move. 1 or more. |
| `--max-blank-lines N` | unset | Cut every run of blank lines outside a string, a block comment and a statement kept as written to N, and drop the blank lines a file begins with. |
| `--no-strip-trailing-whitespace` | trailing whitespace is stripped | Leave whitespace after a `;`, on a blank line and after a comment as written. |
| `--final-newline {keep,ensure}` | `keep` | `ensure` ends the file with exactly one line break. |
| `--keep-blank-lines-in-statement` | off | Keep a blank line written between two tokens of one statement, at the row break where its token landed. |
| `--tsql-body-blank-lines N` | unset | Force N blank lines between the statements of a T-SQL body. |
| `--align-max-gap N` | unset | Pad no row more than N spaces; a row wider than that sits out of the column. |
| `--no-align-within-width` | off *(a scope padding would push past `--width` is not padded)* | Pad every row to the widest one whatever the width, as 1.7 did. Needs alignment on; `--no-align` stays separate. |
| `--no-leading-comma-space` | off *(`, b`)* | Write a leading comma against its item (`,b`): the item keeps its column, the comma moves one column right. Does nothing under `--comma-position trailing`. |
| `--blank-lines-between-clauses N` | `0` | N blank rows above each `FROM`, `WHERE`, `GROUP BY`, `HAVING`, `ORDER BY`, `LIMIT` ... of a query. Not more than `--max-blank-lines`. |
| `--semicolon-placement {inline,own_line}` | `inline` | `own_line` puts the `;` of a statement that spans several rows on a row of its own (sqlfluff CV06 `multiline_newline`; the generated `.sqlfluff` sets it). |
| `--other-off-markers` | off | Also read other formatters' off/on comments as format-off regions: Redgate SQL Prompt's `-- SQL Prompt formatting off`/`on`, sql-formatter's `/* sql-formatter-disable */`/`enable`, prettier-plugin-sql-cst's `/* sql-parser-cst-disable */`/`enable`. Each alone on its line. |
| `--body-tabs {spaces,keep}` | `spaces` | A leading tab on a line of a statement kept as written in a procedure body: written as spaces, or left as a tab (1.7). |
| `--if-layout {fit,expanded}` | `fit` | Keep a one-line `IF` in a `$$` body on one row when it fits, or always lay it out on rows. |
| `--explain-placement {own_line,inline}` | `own_line` | Start the query after `EXPLAIN` on its own row, or on the `EXPLAIN` row. |
| `--body-query-placement {stepped,inline}` | `stepped` | Start the query of a `$$` body's `FOR ... IN` or `RETURN QUERY` a step under those words, or on their row. |
| `--blank-after-with {keep,drop,add}` | `keep` | The blank line between the last CTE and its query: the house rule, none, or one everywhere. |
| `--indent-style {spaces,tabs}` | `spaces` | Write indentation with spaces or tabs. A tab leads a line for each whole step and counts as `--indent-width` columns; alignment padding stays spaces. |
| `--body-blank-lines N` | `0` | Blank lines between the elements of a `$$` body and after its `AS $$` row. 0 or more; `1` is 1.7's gap. |
| `--body-indent N` | unset | Columns a procedure body's statements sit in from `BEGIN` and `END`. Unset: one `--indent-width`, in a `$$` body and a T-SQL body alike. 0 is 1.7's flush `$$` body. 0 or more. |
| `--clause-keyword-align {left,river}` | `left` *(house)* | Root clause keywords flush left, or right-aligned to a river. |
| `--river-gutter N` | `6` | The column a river right-aligns clause keywords to. 2 or more. |
| `--keyword-case {upper,lower,preserve,capitalize}` | `upper` *(house)* | Case for keywords, and for built-in function and type names unless the next two flags set them. `preserve` keeps each keyword in the case it was written in, in a statement kept as written too; `capitalize` writes `Select`, `Group By`. Your own functions, identifiers and string literals are never touched. |
| `--function-case {keyword,upper,lower,preserve,capitalize}` | `keyword` *(house)* | Case for built-in function names. `keyword` follows `--keyword-case`; `preserve` keeps the spelling you wrote; `capitalize` writes `Sum`. A function you defined, a schema-qualified or quoted name never changes. |
| `--type-case {keyword,upper,lower,preserve,capitalize}` | `keyword` *(house)* | Case for built-in type names. `keyword` follows `--keyword-case`; `preserve` keeps the spelling you wrote; `capitalize` writes `Varchar(10)`. A type you defined never changes. |
| `--identifier-case {preserve,upper,lower}` | `preserve` *(house)* | Case for unquoted names, only where the dialect folds them: `lower` for postgres and redshift, `upper` for snowflake. The other value for those dialects, and any value but `preserve` for tsql and databricks, is an error (exit 2). Quoted names, strings, comments and `$$` bodies are never touched. |
| `--literal-case {follow,preserve,upper,lower}` | `follow` | Case for `TRUE`, `FALSE` and `NULL`. `follow` is `--keyword-case`. |
| `--extra-keywords WORD,WORD` | none | Words of your own to case as keywords, where a statement reads one as a bare value, never where it is a name. |
| `--extra-functions NAME,NAME` | none | Functions of your own to case as built-in ones are. |
| `--no-protect-templating` | off *(protected)* | Do not mask Jinja/dbt template expressions (`{{ … }}`, `{% … %}`, `{# … #}`) before formatting. With protection on, each expression becomes a same-width placeholder, so alignment is computed against the real text width. |
| `--no-format-bodies` | off *(formatted)* | Leave dollar-quoted (`$$`) procedure and function bodies untouched. On by default; off passes the whole `CREATE FUNCTION`/`PROCEDURE` through byte-identical. |
| `--format-script-bodies` | off *(passed through)* | Also lay out the scripting bodies `--no-format-bodies` does not reach: Snowflake Scripting (`CREATE PROCEDURE ... AS $$` and `EXECUTE IMMEDIATE $$`), Databricks SQL scripting (`BEGIN ... END`) and Postgres `DO $$`. Config key `format_script_bodies`. See [Scripting bodies](dialects.md#scripting-bodies). |

`--neq-style`, `--table-alias-style` and `--decimal-style` were removed in 1.8: sqlalign never changes which words are written. A flag or config key that names one fails with a message naming the sqlfluff rule that owns the choice (CV01 for `<>` against `!=`, AL01 for `AS` on a table alias; sqlfluff has no rule for `NUMERIC` against `DECIMAL`), or warns under `--no-strict-config`.

### Presets

| Preset | Sets |
|---|---|
| `house` | nothing set, so the built-in columnar default: aligned, leading separators, `ON` inline, uppercase keywords |
| `compact` | `align = false` |
| `trailing` | `comma_position = "trailing"`, `boolean_operator_position = "trailing"` |
| `dbt` | `keyword_case = "lower"`, `comma_position = "trailing"`, `align = false`, `select_placement = "own_line"`, `select_indent = 4` |
| `river` | `clause_keyword_align = "river"`, `on_placement = "own_line"`, `align = false`: Holywell's river from sqlstyle.guide |
| `gitlab` | `comma_position = "trailing"`, `on_placement = "own_line"`, `select_placement = "own_line"`, `align_targets = ["column_aliases"]`: GitLab's published SQL style guide |

`dbt` ships with its one remaining deviation stated: dbt indents nested blocks 4,
sqlalign indents a CTE body 2.

### Alignment targets

| Target | Aligns |
|---|---|
| `aliases` | `AS x` in a select list, and table aliases in `FROM`/`JOIN` |
| `operators` | `=`, `!=`, `<`, `LIKE`, `IS` … in `WHERE`/`ON`/`HAVING`/`CASE` |
| `join_conditions` | the `ON`/`AND` column across a whole `FROM` block |
| `case_results` | `THEN` in a short-form `CASE` |
| `column_types` | column types in `CREATE TABLE` |
| `column_constraints` | `NOT NULL`/`DEFAULT`, and Redshift `ENCODE` |
| `column_aliases` | the alias column alone, inside a select list |
| `table_aliases` | the alias column alone, across a `FROM`/`JOIN` block |
| `table_names` | table names padded to a shared column (opt-in, not in the default set) |
| `trailing_comments` | the `--` notes at the end of consecutive rows, in one column (opt-in, not in the default set) |
| `values` | the cells of the rows of a `VALUES` list, column by column (opt-in, not in the default set) |

An unknown name is an error, not a silent no-op:

```
sqlalign: unknown align_targets ['alias']; valid: ['aliases', 'case_results', 'column_aliases', 'column_constraints', 'column_types', 'join_conditions', 'operators', 'table_aliases', 'table_names', 'trailing_comments', 'values']
```

`--no-align` is the shorthand for switching every target off.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Success, including `--check`/`--diff` finding nothing to change, and including statements that passed through untouched with a warning. A file that only has parse errors exits `0` unless `--max-declines` says otherwise. |
| `1` | `--check` or `--diff` found a file that would change, or `--lint` reported findings. |
| `2` | A file could not be processed (unreadable, not UTF-8, unwritable), the config or an argument is invalid, the installed sqlglot is a compiled build (`sqlglot[c]`) that sqlalign cannot load from its source, or sqlalign hit an internal error on a statement (`internal formatter error` on stderr: a bug, please report it). |
| `3` | More statements were declined than `--max-declines` allows. New in 1.7: this was `1`. |
| `4` | `--lint`: sqlfluff itself failed (a crash, an unknown dialect, a config it refused) and linted nothing. Findings are `1`; this is not a finding. New in 1.8. |
| `141` | The reader closed the pipe (`sqlalign - \| head`). The shell's spelling of death-by-SIGPIPE; not an error. |

When several apply the run returns `2`, then `4`, then `3`, then `1`: a malfunction outranks a gate, and a gate outranks a file that would change.

Per-file failures do not abort the run: the file is reported on stderr and
skipped, the rest still process, and the worst code seen is returned.

```sh
sqlalign --check nope.sql still.sql
# sqlalign: [Errno 2] No such file or directory: 'nope.sql'
# would reformat still.sql
# exit 2
```

## Worked invocations

Each block below is real output. The input for the style examples is
`tests/fixtures/input/13.sql`; the default rendering of it is in the
[README](../../README.md).

### Adopt the line structure without the padding

```sh
sqlalign --stdout --no-align 13.sql
```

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

### Keep the alignment, move the separators to end of line

```sh
sqlalign --stdout --preset trailing 13.sql
```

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

### Drop `ON` to its own line

Note what this costs: the `ON` conditions are now justified within each join
instead of into one column spanning the whole `FROM` block.

```sh
sqlalign --stdout --on-placement own_line 13.sql
```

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
INNER JOIN orders            ord
   ON ord.customer_id     = cust.customer_id
LEFT JOIN order_line_items   line_items
   ON line_items.order_id = ord.order_id
LEFT JOIN shipping_addresses addr
   ON addr.order_id       = ord.order_id
  AND addr.address_type   = 'shipping'
WHERE ord.order_date >= '2026-07-01'
  AND cust.segment    = 'enterprise';
```

### Lowercase everything

```sh
sqlalign --stdout --keyword-case lower 13.sql
```

```sql
-- #13: multi-character aliases (mixed lengths)
select cust.customer_id
     , cust.email
     , ord.order_id
     , ord.total
     , line_items.product_id
     , line_items.quantity
     , addr.city
from customers               cust
inner join orders            ord        on ord.customer_id     = cust.customer_id
left join order_line_items   line_items on line_items.order_id = ord.order_id
left join shipping_addresses addr       on addr.order_id       = ord.order_id
                                       and addr.address_type   = 'shipping'
where ord.order_date >= '2026-07-01'
  and cust.segment    = 'enterprise';
```

Identifiers and string literals are untouched: the pass is AST-driven.

### Format a dbt model

`--preset dbt` is `keyword_case = "lower"` + trailing commas + no padding.
Jinja survives because it is masked with same-width placeholders before parsing.

```sh
sqlalign --stdout --preset dbt orders.sql
```

```sql
select o.id,
       o.total,
       c.email
from {{ ref('orders') }} o
join {{ ref('customers') }} c on c.id = o.customer_id
where o.status = 'complete';
```

### Give a long window function room

`--width` moves the wrapping threshold. Same query, two widths:

```sh
sqlalign --stdout wide.sql            # default width 100
```

```sql
SELECT customer_id
     , SUM(total) OVER (PARTITION BY customer_id ORDER BY order_date
                        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS running_total
FROM orders;
```

```sh
sqlalign --stdout --width 200 wide.sql
```

```sql
SELECT customer_id
     , SUM(total) OVER (PARTITION BY customer_id ORDER BY order_date ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW) AS running_total
FROM orders;
```

Lowering `--width` wraps more expressions and releases the padding of more scopes.
Only a deeply-indented construct keeps working room: it gets `anchor + 60` columns
(and 5 of grace) whatever the width.

### Space out a migration script

```sh
sqlalign --stdout --blank-lines-between-statements 1 multi.sql
```

```sql
TRUNCATE TABLE staging_orders;

TRUNCATE TABLE staging_customers;

SELECT a
     , b
FROM t
WHERE a = 1
  AND b = 2;

SELECT c
FROM u;
```

With the flag unset, the two `TRUNCATE`s stay packed together and only the
multi-line statements get air:

```sql
TRUNCATE TABLE staging_orders;
TRUNCATE TABLE staging_customers;
SELECT a
     , b
FROM t
WHERE a = 1
  AND b = 2;

SELECT c
FROM u;
```

### Gate a repository in CI

```sh
sqlalign --check --exclude 'vendor/*' --exclude '*.gen.sql' .
```

```
would reformat models/marts/rollup.sql
would reformat models/users.sql
```

Exit `1`. Swap `--check` for `--diff` when you want the log to show the change
rather than only the filename.
