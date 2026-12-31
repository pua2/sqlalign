# FAQ

## Why did my statement not get formatted?

Because sqlalign declined it, and it told you so on stderr. A statement it cannot
reproduce exactly is emitted **byte-identical** rather than approximated:

```console
$ sqlalign --stdout mixed.sql
sqlalign: mixed.sql: line 1: unsupported construct (table property: PARTITIONED BY), passed through: create table t (a int) partition by range (a)
create table t (a int) partition by range (a);
SELECT x
     , y
FROM z
WHERE a  = 1
  AND bb = 2;
```

Note what did *not* happen: the file did not fail, the other statement still
formatted, and the exit code is `0`. Declining is per statement.

There are five warning wordings, deliberately different so you can tell an
expected decline from a bug:

| Warning | What it means | What to do |
|---|---|---|
| `line N: parse error near 'token', passed through: …` | sqlglot could not parse it, and failed at that line and token. Usually a genuine syntax error, sometimes vendor syntax the parser does not know. Under the default dialect it may say `which looks like T-SQL: try --dialect tsql`. Under `--dialect tsql` it may say `(valid T-SQL: sqlglot cannot parse <name>)`: your SQL is fine and sqlglot has no grammar for it (`+=`, `WITH XMLNAMESPACES`, `OPENXML ... WITH`, `!<`, `SPARSE`, ...; the list is in [Dialects](dialects.md)) | Fix the SQL, pass the right `--dialect`, or leave it: it is safe either way |
| `line N: unsupported construct (sqlglot's parser failed on this statement: …), passed through: …` | sqlglot's parser crashed on the statement instead of saying it cannot read it, so whether the SQL is valid is not known. A wrong number of arguments to a built-in function is one cause; `sqlglot cannot read this call's arguments` is the same thing named closer | Check the statement's function calls, or leave it: it is safe either way |
| `line N: unsupported construct (…), passed through: …` | It parsed, but no layout handler models it. `unparsed procedure`, `unparsed function` and `unparsed statement` mean sqlglot could not parse a `CREATE` at all. `--report` lists it as `invalid` instead of `unsupported` where the input is not valid SQL (`LEFT JOIN without ON or USING` in Postgres) | Nothing to do. [File an issue](https://github.com/pua2/sqlalign/issues/new/choose) if it is common in your codebase |
| `formatting would change semantics (a sqlalign bug, please report), passed through unformatted: …` | The output would not AST-compare equal to the input. The safety net caught a sqlalign bug before it reached your file | Your file is intact. Please report it |
| `line N: templating not maskable, passed through: …` | A template expression in that statement could not be given a placeholder (see below) | Accept the passthrough |
| `internal formatter error, passed through (please report): …` | A bug in sqlalign. Your file is still intact | Please report it |

A syntax error partway through a file does not stop the rest of it:

```console
$ sqlalign --stdout syntaxerr.sql
sqlalign: syntaxerr.sql: line 2: parse error near 'oops', passed through: selct oops from t;
SELECT a
     , b
FROM t
WHERE a = 1;
selct oops from t;
SELECT c
     , d
FROM u;
```

One caveat on that: an **unclosed** string literal or `$$` quote swallows the
rest of the file into a single unparseable statement, so everything after it
passes through until the quote is fixed.

The declines you are most likely to meet in ordinary Postgres SQL:

| Construct | Note |
|---|---|
| A comment in an `INSERT` column list, or in a positional `GROUP BY 1, 2` | the whole statement passes through rather than the comment being moved. Most other comment positions are laid out: between clauses, between CTEs, before `LIMIT` or the `;`, inside `CASE` and other expressions |
| Single-line DDL with a spelling sqlglot does not keep: `ALTER COLUMN x TYPE t`, `DROP FUNCTION f()`, `COPY … WITH CSV HEADER` | reported as `layout abandoned`, keywords cased only; see below |
| A statement in a `$$` body that sqlalign cannot read, such as `UPDATE … WHERE CURRENT OF c` | that statement is kept as written and named (`… in a body not read`); the rest of the body is laid out |

Per-dialect decline lists are on the [Dialects](dialects.md) page.

A comment written after `as $$` (`as $$ -- setup`) is printed on its own line above `begin` or `declare`: the text after `$$` is the body, so there is no row for it to trail. Nothing is lost.

### Why "would respell this statement"?

Because formatting it would hand back SQL you did not write.

sqlalign changes layout, spacing and letter case only. Before it accepts its own
output it compares the words and punctuation with yours, one for one. If anything
but letter case differs, the statement is passed through byte-identical, exactly as
any other decline.

sqlglot's parser collapses some spellings before sqlalign ever sees them.
`ALTER COLUMN x TYPE text` and `ALTER COLUMN x SET DATA TYPE text` are one node,
so the information about which you wrote is gone, and printing either one back
compares equal to the tree check. The same happens to `DROP FUNCTION f()`, whose
empty argument list names the overload, and to `COPY … WITH CSV HEADER FORCE
QUOTE a, b`, where one option comes back as three. Where the layout sees this
coming, the warning is `layout abandoned` instead, below.

### Why "layout abandoned"?

Because the layout could not print the statement without changing a spelling, so it
gave up on laying it out and cased the keywords from your own text instead.

`a ^ 2` prints as `POWER(a, 2)`, `a NOT RLIKE 'x'` with its `NOT` moved, `TOP 10` as `LIMIT 10`:
sqlglot reads each pair as one thing, so sqlalign cannot print the first without
handing back the second. Nothing is rewritten. The statement comes back with its
keywords cased and everything else as you wrote it, and the warning names the word
that would have changed:

```text
sqlalign: q.sql: line 1: layout abandoned (^ would be respelt), keywords cased only: select a ^ 2 ...
```

A function sqlglot would print under another name (`MOD(a, 7)` as `a % 7`), a value
written as one word (`current_user`, `current_time`), a short date unit
(`dateadd(dd, 1, d)`), a string as an alias, `ADD` with or without `COLUMN` and a T-SQL
type in brackets are kept as written and laid out like any other statement (1.8).

It counts as a decline, so `--report` lists it under `layout` with that reason and
`--max-declines` counts it. A statement that needs nothing (`SET search_path TO public;`,
or one already in the house layout) is not a decline: it is `cased only` or
`unchanged`, and counts as handled.

## Why won't it fix my SQL?

Because it is not a linter, and it is built so that it structurally cannot be
one. sqlalign will not:

- unify your cast styles (`::` vs `CAST(...)`)
- add missing `AS` keywords
- turn `JOIN` into `INNER JOIN`
- normalise `GROUP BY 1, 2` to named columns, or the reverse
- reorder your `ON` operands
- rename or requote your identifiers

Every one of those changes the AST, and a changed AST means the statement is
passed through untouched. sqlglot's parser collapses `<>` and `!=`, `AS` before a
table alias, and `decimal` and `numeric` to a single node, so sqlalign stamps what you
wrote and prints it back. There is no setting to choose one: in 1.8 `neq_style`,
`table_alias_style` and `decimal_style` were removed, because sqlalign changes layout,
spacing and letter case and never which words are written. sqlfluff has the rules that
do choose (CV01 for `<>` against `!=`, AL01 for `AS` on a table alias).

Linting is sqlfluff's job. The two are designed to run together.

## How do I run it alongside sqlfluff?

In this order: **`sqlfluff fix`, then sqlalign, then `sqlfluff lint`.** `sqlfluff fix`
changes words (it adds `AS`, qualifies joins, swaps the operands of an `ON`), each of
which moves an alignment column, so sqlalign runs after it and the final layout is
sqlalign's. The config that keeps sqlfluff from judging layout and case comes from
`sqlalign --print-sqlfluff-config` (add `--merge .sqlfluff` to extend a file you already
have). The config lines, the hooks, CI and the dbt templater are on one page:
[sqlalign with sqlfluff and dbt](sqlfluff.md).

## How do I make sqlalign leave one statement alone?

Put `-- sqlalign: skip` on the line above it. That statement is passed through
with no parse, no layout and deliberately no warning:

```console
$ sqlalign --stdout skip.sql
-- sqlalign: skip
select a,   b from generated_by_a_tool where a=1;
SELECT c
     , d
FROM t
WHERE c = 2;
```

A trailing same-line comment after the terminating `;` works too, which is
easier to read for a one-liner:

```console
$ sqlalign --stdout skip_trailing.sql
select a,   b from generated where a=1; -- sqlalign: skip
SELECT c
     , d
FROM t
WHERE c = 2;
```

For larger scopes:

| Scope | How |
|---|---|
| One statement | `-- sqlalign: skip` above it, after its `;`, or as the note just before its `;` |
| A stretch of a file | `-- sqlalign: off` ... `-- sqlalign: on`, or sqlfmt's `-- fmt: off` ... `-- fmt: on`; only the same tool's `on` closes a region, and with none it runs to the end of the file |
| One file | `-- sqlalign: skip-file` in the comment block at the top |
| Every `$$` procedure body in the run | `--no-format-bodies` |
| Whole files | `--exclude 'vendor/*'`, or an `exclude` list in `.sqlalign.toml` |

## Does it work on Windows / with CRLF files?

Yes. A CRLF file is normalised to LF for the engine and written back with its own
line endings, so the diff is your formatting change and not a whole-file `\r`
churn:

```console
$ file crlf.sql
crlf.sql: ASCII text, with CRLF line terminators
$ sqlalign crlf.sql
$ file crlf.sql
crlf.sql: ASCII text, with CRLF line terminators
```

`--check` compares after restoring the endings, so an already-formatted CRLF file
reports clean rather than showing a spurious diff on every line.

Override the choice with `--line-ending {auto,lf,crlf}`. `auto` is the default and
preserves each file's own.

A line break inside a string literal, a quoted name, a dollar quote or a block
comment is part of its text, so it keeps the ending it was written with, whatever
the file's own is. A file with mixed endings keeps each line's own ending where the
formatter left the line alone, so `--lines` leaves the lines outside the range
byte-identical; `--line-ending lf` or `crlf` converts every line break outside a
literal or comment.

Encoding does not follow the Windows code page: files and stdout are UTF-8, and a
file saved by SSMS with a byte-order mark keeps it.

A file saved as UTF-16 with a byte-order mark (SSMS "Unicode", Notepad's "UTF-16")
is formatted and saved back as UTF-16 with its mark. UTF-16 without a mark is not
UTF-8 text and is reported and left as it is: resave it with the mark, or as UTF-8.

Lone `CR` endings (classic Mac) are not a line ending sqlalign models. Those files
pass through untouched with a warning rather than being silently rewritten:

```console
sqlalign: old.sql: lone CR line endings — passed through untouched
```

## Does it handle dbt and Jinja?

Yes: inline expressions, and the block tags (`{% if %}`, `{% for %}`, `{% set %}`, `{# #}`) inside a statement.

Templated SQL is not valid SQL, so most formatters decline it outright. sqlalign
masks each template expression with a **same-width** placeholder, formats the
result as ordinary SQL, then puts the original text back. Same width is the whole
trick: alignment columns are computed against the real rendered width, so nothing
shifts when the originals are restored.

```console
$ sqlalign --preset dbt --stdout model.sql
select o.id,
       o.total,
       c.email
from {{ ref('orders') }} o
join {{ ref('customers') }} c on c.id = o.customer_id
where o.status = 'complete';
```

`{{ … }}`, `{% … %}` and `{# … #}` are all recognised, and so are the other two
ways a query gets parameterised:

- Python-format placeholders, as Airflow DAG queries use them: `where id > {min_id}`,
  `from {schema}.{table}`.
- sqlmesh macros: `@this_model`, `@start_date`, `@IF(…)`, `@{schema}_id`. Not under
  `--dialect tsql` or `snowflake`, where `@x` is a variable or a stage. A leading
  `MODEL (…)` or `AUDIT (…)` block is carried through exactly as written (it is
  counted as verbatim) and the query after it is formatted.

A template inside a string literal or a comment is left alone: nothing in a
literal is laid out, so it needs no mask. `--no-protect-templating` turns the
masking off.

**Block tags inside a statement** are masked as comments, so the layout places
them the way it places a comment: a tag written on a row of its own stays on a row
of its own, at the indent of the clause it guards, and a tag written after code
stays after it. The template text is never touched. The standard incremental
pattern:

```sql
select a, b from {{ ref('orders') }}
{% if is_incremental() %}
where a > (select max(a) from {{ this }})
{% endif %}
```

comes back as

```sql
SELECT a
     , b
FROM {{ ref('orders') }}
{% if is_incremental() %}
WHERE a > (SELECT MAX(a) FROM {{ this }})
{% endif %}
```

What is covered:

- `{% if %}` / `{% elif %}` / `{% else %}` around a predicate, a join, a list item or a
  whole clause. When the branches cannot stand together as one statement (`where a`
  in one, `where b` in the other), each branch is laid out as the statement it would
  render to and the results are put back between the tags (a statement whose chains
  would need more than 24 such variants is passed through).
- `{% for %}` around list items. A loop whose body is not SQL of its own
  (`{{ col }}{% if not loop.last %},{% endif %}` in a select list) is carried as one
  item, exactly as written.
- `{% set x = ... %}`, `{% do %}` and `{# comments #}` anywhere, on a row of their own
  or inline.

After the layout, the tokens between each pair of tags are compared with the input's:
nothing, a comma included, may cross a tag. A statement whose tags the layout would have
moved is passed through unformatted with a warning, as is one where a tag is glued to the
text around it (`a{% if x %}b{% endif %}`), where a branch cannot be laid out as part of
one statement, and a `{% call %}`, `{% macro %}`, `{% include %}` or block `{% set x %}`.
**Known limit:** under leading commas (the house style) a select list whose tag stands
between an item and the next item's comma is kept as written, because the layout would move
the comma across the tag:

```sql
select a,
{% if x %}
 b,
{% endif %}
 c from t
```

`comma_position = "trailing"` (the `dbt` preset) formats it, and so does a comma written
inside the tag (`{% if x %}` then `, b`). A closing tag is
written at the indent of its opening tag, a loop carried whole moves with its clause, and a
tag takes no width in an alignment column.

Two more limits keep a statement as written: a tag that strips whitespace (`{%-`, `{{-`,
`{#-`) right after a line comment (rendered, the strip joins the next line to the comment, and how
much code it swallows would depend on where the layout broke the lines), and a statement
with more than 200 block tags (the comment engine is not linear in them).

Also carried as written: a block that stands on its own lines between statements.
`{{ config(...) }}`, `{% set ... %}` (also over several lines), and an `{% if %}` ...
`{% endif %}` that wraps whole statements are kept exactly, and the statement after
each is formatted.

In practice: sqlalign formats dbt models whose Jinja is `ref`/`source`/`var`
substitution and block tags inside an otherwise ordinary query. Jinja that builds
the SQL out of pieces that are not clauses, predicates or list items is passed
through untouched. Nothing is corrupted either way.

There is a `dbt` preset (lowercase keywords, trailing commas, no alignment
padding) if you want output that reads like the rest of a dbt project.

## Is it safe to run on my whole repo?

The design answer is yes, and the reason is the safety net rather than a promise:
every statement is re-parsed after rendering and its AST compared against the
input's. If they differ, the original bytes are kept and you get a warning. A
statement is either laid out or passed through byte-identical. There is no third
outcome.

Run it in this order anyway, because trust should be earned per repo:

```sh
sqlalign --check .          # which files would change, exit 1 if any would
sqlalign --diff . | less    # exactly what would change
sqlalign .                  # commit this on its own branch
```

`--check` and `--diff` write nothing. Both exit `1` if anything would change,
which is what makes `--check` a CI gate.

```console
$ sqlalign --check q.sql
would reformat q.sql
$ echo $?
1
```

Commit the reformat as its own commit, with no logic changes in it, so reviewers
can skip it and `git log --follow` stays usable. `git blame` has
`--ignore-rev`/`.git-blame-ignore-revs` for exactly this.

Three honest caveats on the guarantee:

1. **It is a within-dialect guarantee.** The AST net cannot detect output that is
   valid to sqlglot but invalid to your engine, because the round trip never
   leaves sqlglot's grammar. That is why only five audited dialects are offered.
   See [Dialects](dialects.md#adding-a-dialect-is-more-than-registering-a-parser).
2. **Comments are compared separately, because they are not in the AST.** sqlglot
   hangs a comment off the token it precedes rather than putting it in the tree,
   so the AST comparison passes whether or not a comment survived. That was once
   a real gap: a lost comment was invisible to the one check meant to catch a
   change in meaning, and two of the worst bugs this project had were exactly
   that: `SELECT a -- c,` lost a separator, and `SELECT a -- note;` left the
   statement unterminated so it swallowed the next one. Since 1.1 each statement
   is also compared on the comments it carries, and one that would differ is
   passed through like any other. Inside a `$$` body the tokenizer sees one
   string literal, so those statements are compared structurally instead, and
   the body renderer holds the same line by construction: a same-line trailing
   comment is reproduced verbatim, and a comment position it does not model
   declines as `comment inside a procedural clause` rather than guessing.
3. **Some distinctions are destroyed before the comparison exists.** Where
   sqlglot collapses two spellings into one node, both sides collapse identically.
   Where the two are true synonyms this is harmless; where they are not, the
   source has to answer: type names are printed as written, see
   [Dialects](dialects.md#type-names-keep-your-spelling).

Formatting is idempotent: running sqlalign on its own output is a no-op, and the
test suite asserts that byte-for-byte for all 44 golden fixtures.

## How fast is it?

Fast enough for a pre-commit hook on a whole repository. Reproduce these with
`uv run python tools/benchmark.py`, which builds a tree from the vendored corpus
and times the CLI end to end, with interpreter start, imports and all, because that
is what you actually wait for.

On an Apple M3 Pro, Python 3.12, 500 files totalling 1.4 MB:

| | Wall time | Rate |
|---|---|---|
| `sqlalign --check .` | 2.8 s | 180 files/s |
| Rewriting in place | 2.8 s | 177 files/s |
| Startup alone | 0.10 s | n/a |

Which projects to about **5.5 s for a thousand files** and **54 s for ten
thousand**.

**`--jobs N` formats files in `N` processes** (`--jobs auto` is one per CPU), and
unchanged files are answered from a [cache](cli.md#speed) without being formatted
at all. Neither changes what a run says: output, messages and exit codes are those of
a serial run, in the same order, so a log is the same either way. The cache is
on by default and keyed on the file's text, every setting and the versions, so it
cannot answer with a stale result; `--no-cache` turns it off. `tools/benchmark.py`
reports both, on the shapes the 1.7 field reports timed (many small procedure files,
one file of thousands of one-line statements, one procedure of thousands of
statements). A single huge file is not split across workers; the cache is what helps
it on its second run.

About 0.10 s of every run is Python startup plus importing sqlglot, so a
one-file-per-invocation hook pays that each time. If you are wiring up a
pre-commit hook, pass all the changed files in one invocation rather than looping,
which is what the [hooks in this repository](getting-started.md) do.

sqlalign never connects to a database. It parses, lays out, and re-parses, and that
is all it does, and it works on files that reference tables you do not have.

## What is this warning that doesn't say `sqlalign:`?

```console
'GRANT SELECT ON ALL TABLES IN SCHEMA analytics TO readonly_user' contains unsupported syntax. Falling back to parsing as a 'Command'.
```

That line comes from sqlglot's logger, not from sqlalign, and it is not a
decline. sqlglot keeps such a statement as raw text it did not fully parse;
sqlalign still formats it, and `--check` reports the file clean. Every message
sqlalign itself emits is prefixed `sqlalign: <file>:`.

## Why did the exit code come back non-zero?

| Code | Meaning |
|---|---|
| `0` | Success. Also the code when statements were declined, because a passthrough is not an error |
| `1` | `--check` or `--diff` found a file that would change, or `--lint` reported findings |
| `2` | An unreadable file, a broken config file, or an internal error on a statement. Other files in the same run still process |
| `3` | More statements were declined than `--max-declines` allows (new in 1.7: it was `1`) |

Declines do not affect the exit code unless you set `--max-declines`. A file
consisting entirely of statements sqlalign cannot format and whose keywords are
already in the style is reported clean by `--check`, because nothing would change.
A declined statement that still needs its keywords recased (a layout it gave up on)
is a change, and exits `1`. If CI should fail on a decline,
`--check --max-declines 0` exits `3` for it, which tells a "cannot format" apart
from the `1` of "needs formatting". `--check` says so on stderr when it passed over
a declined statement, and `--quiet` silences that line.

## Why is a file I name not excluded, and why is the pre-commit hook not skipping `vendor/`?

A file named on the command line is never excluded by `exclude` or `--exclude`: naming
it is a clearer signal of intent than a pattern, and `exclude` stays relative to the
directory you named. pre-commit passes every changed file by name, so for a hook add
`--force-exclude` (`args: [--force-exclude]`), which applies the patterns to those files
too.

## Why does writing a file replace it instead of editing it in place?

Each file is written to a temporary neighbour and renamed over the original, so a run
that is interrupted leaves either the whole old file or the whole new one, never a short
one. The cost is that a hard link to the file is no longer a link afterwards, and on
Windows an alternate data stream or an explicit ACL entry on the file is not carried
over. That trade is kept.

## See also

- [Getting started](getting-started.md): install and first run
- [Command-line reference](cli.md): every flag, with worked invocations
- [Configuration](configuration.md): committing your team's style
- [Dialects](dialects.md): what each dialect supports and declines
- [Architecture](architecture.md): the safety model and decline contract in full
