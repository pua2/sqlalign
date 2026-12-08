# FAQ

## Why did my statement not get formatted?

Because sqlalign declined it, and it told you so on stderr. A statement it cannot
reproduce exactly is emitted **byte-identical** rather than approximated:

```console
$ sqlalign --stdout mixed.sql
sqlalign: mixed.sql: line 1: unsupported construct (CTE column list), passed through: with c(a, b) as (select 1, 2) select a f
with c(a, b) as (select 1, 2) select a from c;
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
| `line N: parse error near 'token', passed through: …` | sqlglot could not parse it, and failed at that line and token. Usually a genuine syntax error, sometimes vendor syntax the parser does not know. Under the default dialect it may say `which looks like T-SQL: try --dialect tsql` | Fix the SQL, pass the right `--dialect`, or leave it: it is safe either way |
| `line N: unsupported construct (…), passed through: …` | It parsed, but no layout handler models it. `unparsed procedure`, `unparsed function` and `unparsed statement` mean sqlglot could not parse a `CREATE` at all | Nothing to do. [File an issue](https://github.com/pua2/sqlalign/issues/new/choose) if it is common in your codebase |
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
| Cursors, `FOR` loops, `EXCEPTION` blocks in a `$$` body | declines per statement inside the body, so the rest of the procedure still formats |
| T-SQL `IF`/`WHILE` inside a procedure body | sqlglot leaves part of the body unparsed, so there is no tree to lay out. See [Dialects](dialects.md) |
| A comment buried inside an expression (a `CASE` condition or a nested `CASE` included), in a positional `GROUP BY 1, 2`, or between two CTEs; a comment before `LIMIT`, at the end of a CTE body, or before the terminating `;`; in an `INSERT` column list or before `SET`'s keyword on the `UPDATE` line | the whole statement passes through rather than the comment being moved or restyled. A comment on its own line elsewhere stays on its own line, directly above the row it preceded, and one on the line after a clause keyword goes above that clause's first row. Every clause that gets one row per term (the select list, `FROM`, `WHERE`/`HAVING`/`QUALIFY`, `GROUP BY`, `ORDER BY`, an `UPDATE`'s `SET`) and each `WHEN` / `ELSE` branch of a `CASE` is modelled, in the main query, in each CTE body, in the query under an `INSERT` or a `CREATE TABLE ... AS`, and in an `UPDATE` or `DELETE` |
| Single-line DDL with a spelling sqlglot does not keep: `ALTER COLUMN x TYPE t`, `DROP FUNCTION f()`, `COPY … WITH CSV HEADER` | reported as `would respell this statement`; see below |

Per-dialect decline lists are on the [Dialects](dialects.md) page.

A comment written after `as $$` (`as $$ -- setup`) is printed on its own line above `begin` or `declare`: the text after `$$` is the body, so there is no row for it to trail. Nothing is lost.

### Why "would respell this statement"?

Because formatting it would hand back SQL you did not write.

sqlglot's parser collapses some spellings before sqlalign ever sees them.
`ALTER COLUMN x TYPE text` and `ALTER COLUMN x SET DATA TYPE text` are one node,
so the information about which you wrote is gone, and printing either one back
compares equal to the tree check. The same happens to `DROP FUNCTION f()`, whose
empty argument list names the overload, and to `COPY … WITH CSV HEADER FORCE
QUOTE a, b`, where one option comes back as three.

sqlalign cannot preserve what it was never given, so it declines: your statement
is passed through byte-identical, exactly as any other decline. Before 1.2 these
were rewritten silently, which was the worse of the two.

The check counts the tokens either side of formatting and fires when one is
gained or lost. Order is not compared (the tree check already covers anything
that moved), and the spellings sqlalign's own settings choose between
(`!=`/`<>`, `DECIMAL`/`NUMERIC`, an optional `AS`, type synonyms like
`INT`/`INTEGER`) are normalised away, so an ordinary reformat never trips it.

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
passed through untouched. The two knobs where sqlalign does pick a spelling for
you (`--neq-style` and `--decimal-style`) exist only because sqlglot's parser
collapses each of those pairs to a single node, so a form has to be chosen when
printing. Both are configurable, and both can keep what you wrote (`preserve`).

Linting is sqlfluff's job. The two are designed to run together.

## How do I run it alongside sqlfluff?

Run **`sqlfluff fix` first, then sqlalign.** sqlfluff rewrites your SQL, which is
the point of a linter:

```sql
-- q.sql, before
SELECT c.id, o.total
FROM customers c
JOIN orders o ON c.id = o.customer_id
WHERE o.status = 'complete';
```

```console
$ sqlfluff fix --dialect postgres --rules ambiguous.join,aliasing.table q.sql
== [q.sql] FIXED
3 fixable linting violations found
```

```sql
-- q.sql, after
SELECT c.id, o.total
FROM customers AS c
INNER JOIN orders AS o ON c.id = o.customer_id
WHERE o.status = 'complete';
```

sqlalign then lays out whatever sqlfluff decided, and the final layout is
sqlalign's. Doing it the other way round means sqlfluff's fixes land last and
your alignment columns are gone.

Then teach sqlfluff to stop fighting over layout. Out of the box it will flag
every line of sqlalign's output:

```console
$ sqlfluff lint --dialect postgres formatted.sql
L:   2 | P:   1 | LT09 | Select targets should be on a new line unless there is
                       | only one select target. [layout.select_targets]
L:   3 | P:   6 | LT04 | Found leading comma ','. Expected only trailing near
                       | line breaks. [layout.commas]
L:   9 | P:  15 | LT01 | Expected only single space before naked identifier.
                       | Found '               '. [layout.spacing]
```

This is the sqlalign-related part of a `.sqlfluff`. It hands layout to sqlalign
and stands down the three rules the house style deliberately conflicts with:

```ini
[sqlfluff]
dialect = postgres
exclude_rules =
    # Layout is sqlalign's job. sqlfluff cannot express this style,
    # so these rules have nothing useful to say about its output.
    layout.indent,
    layout.keyword_newline,
    layout.operators,
    layout.select_targets,
    layout.spacing,
    convention.not_equal,
    convention.terminator,
    # House-style conflicts: sqlalign preserves your valid choices rather
    # than normalising them, so these three would always fire.
    ambiguous.column_references,
    aliasing.expression,
    convention.casting_style
max_line_length = -1

# Leading commas are the house default. Drop this block if you run
# --comma-position trailing.
[sqlfluff:layout:type:comma]
spacing_before = touch
line_position = leading

# sqlalign writes implicit table aliases (no AS).
[sqlfluff:rules:aliasing.table]
aliasing = implicit
```

Linting the 22 Postgres golden fixtures under exactly that config produces **zero
`LT*` layout violations**. What remains are ordinary lint opinions with nothing to
do with formatting: `AM05` (fully qualify joins), `RF02`/`RF04` (references and
keyword-shaped identifiers), `ST05`/`ST06`/`ST09` (subquery placement, column
order, `ON` operand order), `PG01` (excessive locks). Those are for you and your
team to settle; sqlalign neither causes nor fixes them, because it preserves
whatever you wrote.

The repo's own `.sqlfluff` goes further and excludes that second set too, which is
why the project's lint gate passes on every one of those 22 fixtures:

```console
$ sqlfluff lint tests/fixtures/expected/13.sql
All Finished!
```

Read it as a worked example, not as a config to copy wholesale, since most of what is
in there is one team's taste in linting.

Wire both into CI in whichever order you like, because they do not interact at that
point:

```sh
sqlfluff lint .
sqlalign --check .
```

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
| One statement | `-- sqlalign: skip` above it, or after its `;` |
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

Encoding does not follow the Windows code page: files and stdout are UTF-8, and a
file saved by SSMS with a byte-order mark keeps it.

Lone `CR` endings (classic Mac) are not a line ending sqlalign models. Those files
pass through untouched with a warning rather than being silently rewritten:

```console
sqlalign: old.sql: lone CR line endings — passed through untouched
```

## Does it handle dbt and Jinja?

Inline template expressions, yes. Block tags that wrap SQL structure, no.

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

One limit degrades to a passthrough rather than a wrong render:

**Block tags that wrap SQL clauses make the statement unparseable.** Take the
standard incremental pattern:

```sql
select a, b from t
{% if is_incremental() %}
where a > (select max(a) from {{ this }})
{% endif %}
;
```

The tags are masked, and the statement still does not format: a masked
placeholder standing where a `WHERE` clause should be is not valid SQL:

```console
$ sqlalign --stdout incremental.sql
sqlalign: incremental.sql: line 4: parse error near '{% endif %}', passed through: select a, b from t _sqla_tpl_0_xxxxxxxxx
```

The masking trick substitutes for *expressions*, not for control flow. Jinja that
decides which clauses exist is beyond it.

Not a limit: a block that stands on its own lines between statements is carried as written.
`{{ config(...) }}`, `{% set ... %}` (also over several lines), and an `{% if %}` ...
`{% endif %}` that wraps whole statements are kept exactly, and the statement after
each is formatted. This holds only where nothing but a `;`, a comment or another such
block comes before it. A tag inside a statement (between two clauses) is masked as an
expression, and a statement that needs a clause chosen by Jinja is still passed through.

In practice: sqlalign formats dbt models whose Jinja is `ref`/`source`/`var`
substitution inside an otherwise ordinary query. Models built out of Jinja control
flow are passed through untouched. Nothing is corrupted either way.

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
test suite asserts that byte-for-byte for all 33 golden fixtures.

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

**There is no `--jobs` flag, deliberately.** These numbers are why: a thousand-file
project checks in the time a test suite spends collecting, and the case that
actually runs often (a pre-commit hook over the handful of files you changed)
is dominated by startup rather than by formatting. Parallelism would buy a few
seconds on the largest repositories and cost ordered output, aggregated
`--report` counts, and a second way for the tool to fail. If your repository is
large enough that this is wrong, that is worth an issue.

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
consisting entirely of statements sqlalign cannot format is reported clean by
`--check`, because it is: nothing would change. If CI should fail on a decline,
`--check --max-declines 0` exits `3` for it, which tells a "cannot format" apart
from the `1` of "needs formatting".

## See also

- [Getting started](getting-started.md): install and first run
- [Command-line reference](cli.md): every flag, with worked invocations
- [Configuration](configuration.md): committing your team's style
- [Dialects](dialects.md): what each dialect supports and declines
- [Architecture](architecture.md): the safety model and decline contract in full
