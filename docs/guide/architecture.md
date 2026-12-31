# Architecture

Read this page to understand why sqlalign's output looks the way it does, where to
add support for a construct it declines, and, precisely, how far its semantic
guarantee reaches and where it stops.

Two ideas explain almost everything else on this page:

1. **Layout and alignment are separate passes.** Handlers decide what goes on
   which line without knowing any final column; a second, deterministic pass
   resolves the columns and pads. That is why alignment composes with line
   wrapping instead of fighting it.
2. **Declining is a first-class result.** Anything the engine cannot reproduce
   exactly (an unmodelled construct, a render that would change meaning, an
   outright bug) degrades to a byte-identical passthrough with a warning. The
   file is never mangled.

## The pipeline

A file goes through this. The masking and the splitting happen once; everything
between them happens once per statement:

```
source text
  │
  ├─ mask Jinja/dbt expressions       templating.py   (same-width placeholders)
  ├─ split into statements            splitter.py     (lossless; parts rejoin byte-for-byte)
  │
  └─ for each statement:
       ├─ parse                       sqlglot.parse   (postgres | redshift | snowflake | databricks | tsql)
       ├─ recover comments            layout/comments.py
       ├─ lay out to a Line/Seg IR    layout/*.py     (line breaks + indents fixed here)
       ├─ move separator commas       commas.py       (IR transform)
       ├─ drop disabled align targets align.py
       ├─ resolve columns and render  align.py        (fixpoint, then pad)
       ├─ apply keyword case          keywordcase.py  (AST-driven, only when `lower`)
       └─ re-parse and AST-compare    equality.ast_equal
                                        │
                                        ├─ equal    → keep the formatted text
                                        └─ differs  → keep the ORIGINAL bytes + warn
  │
  ├─ rejoin statements                formatter._join_statements
  ├─ settle the whitespace            whitespace.tidy (trailing blanks, blank runs, the end)
  ├─ restore the template expressions  templating.py
  ├─ restore line endings             lineendings.py
  └─ write                            cli.py
```

The safety check compares the **masked** input against the **masked** output, not
the raw text. Raw templated SQL does not parse, so there would be nothing to
compare. Because the mask is a bijection over the same character positions,
equality of the masked forms is equality of the originals.

The modules:

| Module | Responsibility |
|---|---|
| `command.py` | where the command starts, before anything imports sqlglot: on compiled sqlglot (`sqlglot[c]`) it has `sqlglot.*` imported from the `.py` files, in the command's process and in `--jobs` workers, never for the library |
| `cli.py` | argparse, file/directory expansion and excludes, the worker pool (`--jobs`: each file is read, resolved and formatted by `_work`, which prints nothing, and the main process prints, writes and counts in input order), line endings, writing, exit codes |
| `__main__.py` | `python -m sqlalign` |
| `filecache.py` | the on-disk cache of a file's `FormatResult`, keyed on versions, installed code, dialect, every setting, line ranges, line ending and the text; plain JSON, never an entry for an internal error |
| `deep.py` | a statement nested past Python's recursion limit is tried again in a thread with a large stack and a raised limit, which is put back afterwards |
| `configfile.py` | `.sqlalign.toml` / `[tool.sqlalign]` discovery, precedence, strict unknown-key checking |
| `style.py` | the `Style` dataclass (every knob), presets, `ALIGN_TARGETS`, `SUPPORTED_DIALECTS` |
| `config.py` | `Width`: the `width` / `grace` / `floor` triple and the effective break limit |
| `lineendings.py` | reads CRLF text as LF and puts each line break's ending back: literals and comments keep theirs, unchanged lines keep theirs, the rest take the file's |
| `scan.py` | where the strings, quoted names, comments and dollar quotes of a text are, under each dialect's rules: the one reader of them; imports nothing from sqlalign |
| `splitter.py` | cuts a file into statements; string-, comment-, dollar-quote- and `GO`-aware |
| `formatter.py` | orchestration, the decline handling, inter-statement blank lines |
| `equality.py` | whether two texts say the same: the AST safety check, the comments and where each sits, the string literals and comments of a whole file, and the author's spelling |
| `templating.py` | masks `{{ }}` / `{% %}` / `{# #}` with same-width placeholders; a block tag inside a statement is masked as a comment, and the token guard holds each tag to its place among the tokens; `alternatives` / `merge` lay out `{% if %}` branches that are whole clauses one at a time |
| `plpgsql.py` | dollar-quoted body scanning, body statement splitting, the plpgsql body read statement by statement (`BEGIN`/`END`, `IF`/`ELSIF`/`ELSE`) |
| `plpgsqltext.py` | reading a plpgsql clause's text: the control words glued to its front, its comments, quoted spans and whitespace, and the routine's language; imports nothing from `plpgsql.py` |
| `bodycase.py` | which words of a `$$` body (and the frame of a T-SQL routine) are keywords, by each statement kind's grammar and never by spelling; the layout cases those words and the token guard allows a change at exactly those offsets |
| `tsqlbody.py` | the T-SQL routine and script reader: `CREATE PROCEDURE`, `FUNCTION` and `TRIGGER` are not parsed whole; the header is read as a tree, the body as `IF`/`WHILE`/`BEGIN`/`TRY` blocks of statements that each go through the ordinary engine, and a script-level block is read the same way |
| `sqlglotgaps.py` | names the valid T-SQL that sqlglot cannot parse (`+=`, `WITH XMLNAMESPACES`, `OPENXML ... WITH`, `!<`, `SPARSE`, ...), looked for only after sqlglot has failed, so the decline reads `valid T-SQL: sqlglot cannot parse <name>` instead of `parse error`; each name has a row in `dialects.md` |
| `bodyindent.py` | moving a body statement under its structure without touching a line inside a literal; shared by the plpgsql and T-SQL bodies |
| `layout/` | one module per node family (select, fromjoin, conditions, case, window, cte, subquery, setop, dml, ddl, expr, grouporder, wrap) plus the comment engine |
| `ir.py` | `Seg`, `Line`, and the set of right-aligned kinds; `Col`, a column that remembers how many whole indent steps lead it (what `indent_style = "tabs"` writes as tabs) |
| `indent.py` | `step`, `item_col`, `indent_text`: one step of `indent_width`, as the layout asks for it. A column that hangs from a word is added to an anchor with `+`; a nested indent goes through here |
| `commas.py` | comma position, applied to the IR |
| `align.py` | align-target filtering, the fixpoint column resolver, and `render` |
| `casing.py` | `render_expr` and the ambient render style (the `<>` / `!=` spelling the statement used) |
| `written.py` | spellings sqlglot erases at parse time (typed literals, function names, `UNION DISTINCT`, `NULLS LAST`, bare `IDENTITY`, `s.p()`, bare aliases, calls sqlglot would print under another name, values written as one word, strings as aliases, `ADD` with or without `COLUMN`), stamped on the node and printed back |
| `joinednumbers.py` | numbers sqlglot's tokenizer takes apart (Postgres `1_000` and `0o17`, and `0x`), read as one token by the layout's parse and the comparison parses |
| `whitespace.py` | the file-level whitespace pass: trailing blanks, runs of blank lines, the final newline. It changes whitespace outside strings, quoted names, block comments and `$$` bodies, never inside a statement left as written (`_join_statements` records where those sit), and never in an `off` region or outside `--lines` |
| `blanklines.py` | `keep_blank_lines_in_statement`: a blank line between two tokens of the source is written again at the row break where the layout put the same token pair, found by lining the two token streams up |
| `keywordcase.py` | the `lower` keyword pass, driven by the parse tree rather than a word list |
| `tokenguard.py` | the token guard: after layout the output's tokens must be the input's, one for one, but for the listed respellings; also the words a style may recase inside text kept as written |
| `spelling.py` | the spellings sqlalign may change, derived from sqlglot rather than listed |
| `sqlcache.py` | every call of sqlglot's parser, and tokens computed once per distinct text |
| `sourcecase.py` | cases a statement's keywords in its own text, without rebuilding it from the tree |
| `casetransfer.py` | `keyword_case = "preserve"` and `"capitalize"`: formats twice, in upper and lower case, and sets each word that differs |
| `keywords.py` | the words of each dialect's grammar, generated by `tools/gen_keywords.py` |
| `keywordvalues.py` | words that stand where a value goes but are the dialect's own keywords (`ENCODE az64`) |
| `dateparts.py` | the unit of a date function (`month` in `DATEPART(month, d)`) is cased with the keywords, by where it stands |
| `literalcase.py` | `literal_case`: the case of `TRUE`, `FALSE` and `NULL` |
| `identifiercase.py` | `identifier_case`: folds the names a dialect folds |
| `extrawords.py` | `extra_keywords` and `extra_functions`: a project's own words to case, by position |
| `builtins.py` | which function names are built-in, per dialect |
| `tsqlcalls.py` | which T-SQL calls are the author's own, where sqlglot has a rule for the name |
| `quotedtypes.py` | a quoted type is a name, in the layout's parse and the comparison parses |
| `grantwords.py` | which words of a `GRANT` or `REVOKE` read as raw text are the statement's own |
| `grammarwords.py` | which words spelled like a name of the statement are keywords: where a plain name in the word's place does not parse, the word is the grammar's |
| `carried.py` | clauses sqlglot cannot parse, carried as written around a laid-out core |
| `scripting.py` | `DO` blocks, Snowflake Scripting and Databricks SQL scripting bodies, handed to the plpgsql reader |
| `verbatim.py` | statements left as written, recognised by their opening words |
| `verbatimcase.py` | `keyword_case` for the statements kept as written |
| `offregions.py` | `-- sqlalign: off` regions and the `skip-file` marker |
| `aliasguard.py` | declines a bare alias that is really the next statement's first word (T-SQL) |
| `block.py` | `layout_style = "block"`: re-indents the laid-out rows by nesting |
| `breaks.py` | the row breaks `keep_line_breaks` and the `*_layout = "expanded"` settings ask for |
| `clausegaps.py` | `blank_lines_between_clauses` |
| `notloop.py` | stops sqlglot 30.14 to 30.20 looping on a `NOT` that starts no column constraint |
| `propertyloop.py` | stops sqlglot 30.14 and 30.15 looping on a function property that cannot finish |
| `versioningloop.py` | stops sqlglot looping on an option inside `SYSTEM_VERSIONING (...)` or `DATA_DELETION (...)` |
| `compiledsqlglot.py` | refuses compiled sqlglot (`sqlglot[c]`), and says so |
| `__init__.py` | the two supported library functions, `format` and `format_result` |
| `gui.py` | `sqlalign --gui`: a settings panel beside a live preview |
| `lint.py` | `--lint`: runs sqlfluff over the formatted result |
| `bodylint.py` | exposes the SQL inside a `$$` body to a linter |
| `sqlfluffconfig.py` | writes the sqlfluff config that lets it run beside sqlalign |

## Indentation: steps and hangs

Two kinds of column look alike in the IR and must not be confused. A **step** is how
far a nested construct sits in from the one that holds it (`indent.step`, one
`indent_width`). A **hang** is a column that follows a word (`anchor + len("SELECT ")`,
a leading comma two columns before its item). Only steps move with `indent_width`.

`Line.indent` stays an `int`, but a column built by `step` is a `Col`: an `int` that
also remembers how many whole steps lead it. A hang added with `+` keeps the count; a
further step after a hang is not a step of the line's indentation, so it does not add
to it. `render(tabs=True)` writes the leading steps of each row as tabs and the rest
as spaces; any arithmetic that returns a plain `int` writes spaces, which is the
safe direction. A row whose first segment is padded out to an alignment column is
written with spaces whole. Tabs are only ever a row's first characters, and a tab is
`indent_width` columns, so `width` and every column resolve as they do with spaces.

## Layout and alignment are two passes

The IR is deliberately small. A `Line` has an indent and a list of `Seg`s; a `Seg`
is text plus an optional `(scope, kind)` tag:

```python
@dataclass
class Seg:
    text: str
    scope: str | None = None
    kind: str | None = None    # item|op|alias|on|as|type|constraint|then
```

A layout handler emits lines and tags. It never counts spaces and never asks where
a column will land. `align.py` owns all column math.

That split is what makes the columnar style tractable. Consider what a handler
would otherwise have to know:

```sql
FROM customers               cust
INNER JOIN orders            ord        ON ord.customer_id     = cust.customer_id
LEFT JOIN order_line_items   line_items ON line_items.order_id = ord.order_id
LEFT JOIN shipping_addresses addr       ON addr.order_id       = ord.order_id
                                       AND addr.address_type   = 'shipping'
```

The alias column is set by the longest table reference (`LEFT JOIN
shipping_addresses`, row 4). The `ON` column is set by the longest *alias*
(`line_items`, row 3), a different row. The operator column is set by row 3
again, but only *after* every `ON` has been pushed right. Three columns, three
different driving rows, and each depends on the resolution of the one before it.
No handler emitting row 1 could know any of that.

### Alignment composes with wrapping because it runs second

Line breaking happens in the layout pass, against the width limit, before any
padding exists. Alignment then pads whatever lines came out. So a wrapped item
still participates in its column:

```sql
SELECT customer_id
     , order_id
     , order_date
     , total
     , ROW_NUMBER() OVER (PARTITION BY customer_id ORDER BY order_date DESC) AS rn
     , SUM(total) OVER (PARTITION BY customer_id ORDER BY order_date
                        ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW)    AS running_total
     , LAG(order_date) OVER (PARTITION BY customer_id ORDER BY order_date)   AS prev_order_date
FROM orders;
```

The second window function wrapped inside its `OVER (...)`. Its `AS` still lands
in the same column as the two unwrapped siblings, because the `AS` column is
resolved over the *rendered lines*, and the last line of a wrapped item is just
another line.

The ordering is one-way on purpose: breaking runs before
alignment, and padding is never fed back into the breaker. Instead, the renderer
checks each scope once the columns are known: a scope with a padded row past the
width releases its padding (all of it, so the rule has no partial states) and
the columns are resolved again. A released scope only shrinks, so this ends, and
it cannot oscillate the way pad, overflow, break, un-pad, fit, pad would.
`layout/wrap.py` wraps what the layout left on one row past the width: operator
chains, calls (one argument per line), `OVER (...)` clauses, nested `CASE`, and
long name lists. It works on the row's tokens and changes only the whitespace
between them.

The width limit is the width, computed per construct:

```python
def limit(self, anchor: int) -> int:
    deep = anchor + self.floor > self.width
    return self.reach(anchor) + (self.grace if deep else 0)
```

with `width=100`, `grace=5`, `floor=60` by default. A row anchored at an ordinary
column is held to 100, the statement's `;` included. Only a construct anchored
deep in a subquery gets 60 columns of working room (`anchor + 60`) and the five
columns of grace on top of it, so it is not shredded.

### The second pass is genuinely separable

Because padding is the only thing the alignment pass adds, switching it off leaves
the line structure untouched. Same input, `--no-align`:

```sql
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

Every line break is where it was. `render(lines, align=False)` skips column
resolution entirely and joins segments with one space; the continuation `AND` falls
back to its layout indent because there is no longer an `ON` column to justify
against. `--align-targets` is the same mechanism at finer grain: a disabled target
has its `scope` and `kind` cleared, so the resolver simply never sees it and that
one column collapses to single spaces. There is no separate unaligned code path
that could drift from the aligned one.

The same reasoning drives `--comma-position`. Moving a separator comma is an IR
transform (each comma is its own tagged segment), not a rewrite over printed
text. A text pass cannot reliably tell a separator comma from the comma in
`NUMERIC(10, 2)`, and it cannot know which physical line ends a multi-line item.
Doing it on the IR also means alignment resolves against the final segment text
rather than against text that is about to move.

## The fixpoint resolver

Column resolution is not a single left-to-right sweep. It cannot be: a tagged
segment's position depends on the resolved targets of the tagged segments to its
left on the same line, and those targets may be driven by a different row.

`_resolve_targets` iterates instead. Each sweep replays the emit pass using the
previous sweep's targets: when the running column reaches a tagged segment it is
placed at `max(natural_position, target_so_far)` and the cursor advances past the
*placed* position, not the natural one. Targets only ever increase, and they are
bounded by total line length, so the iteration terminates; it stops as soon as a
full sweep changes nothing.

Two properties are worth knowing if you are reading `align.py`:

- **The first sweep is the naive resolver.** It starts from all-zero targets, so
  every `max(natural, 0)` is just `natural`. Any scope with at most one tagged
  column per line fixes in one sweep, at exactly the columns a single-pass
  resolver would produce.
- **Later sweeps can only raise a column.** They cannot lower one or move it
  sideways, so the iteration can correct an under-computed column but cannot
  invent a different layout.

Right-aligned kinds (`op`, `on`) are resolved by their *end* column; everything
else by its start. That is what puts `=` and `>=` in one column with their
operands ragged on the left:

```sql
WHERE ord.order_date >= '2026-07-01'
  AND cust.segment    = 'enterprise';
```

## The safety model

After a statement is rendered, sqlalign parses the output again and compares its
AST to the input's. If they differ, the **original bytes** are kept and a warning
goes to stderr. This is per statement: one statement declining does not stop the
rest of the file from formatting.

The comparison is not raw `==` on trees. `_normalize` first walks both sides and
neutralises differences that cannot carry meaning:

| Normalisation | Why |
|---|---|
| `comments = None` on every node | comments are not in the tree to begin with; they are compared separately, see `comments_equal` |
| `LANGUAGE plpgsql` vs `LANGUAGE 'plpgsql'` | optional legacy quoting; parses to `Var` vs `Literal` |
| casefold `WindowSpec.kind` / `start_side` / `end_side`, `TruncateTable.identity` / `option` | plain strings holding source-cased *keywords* |
| casefold `DistStyleProperty`'s `Var` | a closed keyword set (`KEY`/`EVEN`/`ALL`/`AUTO`), not user data |
| casefold `Command` text *outside quotes* | half-parsed raw source; quoted identifiers and string literals keep their case |

The exclusions are as deliberate as the inclusions. A bare `exp.Var` is **not**
casefolded globally, because `SET search_path = "MySchema"` parses to
`Var(this="MySchema")` with the quotes already stripped, and folding all `Var.this`
would make a real, meaning-changing case edit invisible.

Two constructs get a structural comparison instead of a whole-text one:

- **Dollar-quoted bodies.** sqlglot sees `$$ … $$` as one opaque string, so a raw
  AST comparison would reject *any* body reformatting. Header and tail are
  compared as an AST (an empty-body `CREATE` that parses); the body is split into
  clauses; each embedded SQL statement is compared as an AST; skeleton statements
  (`DECLARE`, `BEGIN`, `IF … THEN`) are compared whitespace- and
  case-insensitively.
- **T-SQL `GO` batches.** `GO` is a client directive, not SQL, and sqlglot
  swallows the statement after it into a string literal, so a whole-file parse
  compares nonsense. The file is split at `GO` lines, each batch compared
  separately, and the separators themselves compared so a dropped or added `GO`
  is still caught.

### The token guard allows letter case and whitespace, nothing else

Beside the tree comparison, `tokenguard.py` compares the statement's tokens in
order. Since 1.8 (#333) the only differences it allows are letter case and
whitespace: `keyword_case`, `function_case` and `type_case` (a keyword, built-in function or built-in type changing case, each to the case its own setting names),
`identifier_case` (a word the parse places as an unquoted identifier, folded to its dialect's
case and nowhere else: never a quoted name, a `$$` body, a variable or a path key; the other
checks compare the output with the input's names folded the same way),
the case of a literal's prefix (`e'x'`, `x'ff'`; a national string's `N` is kept as written), and the spaces inside a
multi-word keyword (`ORDER   BY`). A word or mark added, dropped, replaced or moved
declines the statement, which comes back byte for byte. The allowances that were
removed: `neq_style` (`<>` for `!=`), `decimal_style`, `table_alias_style` (an `AS`
added or dropped), the added statement terminator `;`, the sorted compare of a
`CREATE FUNCTION` header's properties, and the token census's `AS` and `;` ignores.
A header comment is compared with its marker, so `--first` becoming `/* first */`
declines too.

### What the guarantee does not cover

Three limits. All three are real, and none of them can be closed by a better AST
comparison.

**1. It is a within-dialect guarantee.** `SUPPORTED_DIALECTS` is a whitelist of
`databricks`, `postgres`, `redshift`, `snowflake` and `tsql`, and it is not a list of dialects sqlglot can
parse (sqlglot parses many more). It is the list whose *emitted keywords* have
been audited. The failure mode this guards against actually shipped once: sqlglot
parses T-SQL `SELECT TOP 10` into the same `Limit` node Postgres uses; a
dialect-agnostic handler emitted its hard-coded `LIMIT`; sqlglot then parsed that
`LIMIT` back as T-SQL too, so `ast_equal` compared *equal* and the statement went
out as `SELECT id … LIMIT 10`, which SQL Server rejects outright. Valid SQL in,
broken SQL out, no warning. The AST net cannot see this, because the round trip
never leaves sqlglot's more permissive grammar. `format_sql` therefore raises a
`ValueError` for any dialect outside the whitelist rather than producing output,
and extending the list means auditing every keyword the handlers emit (two of
them diverge for T-SQL), not just registering a parser.

**2. `ast_equal` cannot see comments, so a second check does.** sqlglot hangs a
comment off the token it precedes rather than putting it in the tree, which means
`ast_equal("SELECT a -- keep me", "SELECT a")` is True: a statement and the same
statement with its comment deleted compare equal.

Until 1.1 the byte-exact goldens were the only guard on that, and they only cover
SQL somebody thought to write down. Two of the worst bugs in the project's history
lived in the gap and were semantic, not cosmetic: `SELECT a -- c,` lost a
separator, and `SELECT a -- note;` left the statement unterminated so it swallowed
the next one. Both were found by the preset matrix, which is luck rather than a
guarantee.

`comments_equal` now compares the comments each statement carries, by text and in
order, and a statement whose comments would differ is passed through like any
other. It also records, per comment, whether it introduces the code after it (it was on
a line of its own, or only a separator or keyword precedes it on its line) or
annotates the code before it, and which token it is about, named by its
position among that spelling's occurrences. A comment that introduces the next
code and one that annotates the previous code read opposite ways, so output that
swaps them, or moves a comment to another token, says something different even
though every word survives. Where a row sits is otherwise not compared: the
layout MOVES a trailing comment to the end of the row above, so where it sits is
expected to change and what it says is not. A `$$` body is one string literal to the tokenizer, so comments inside one
remain outside this check; those statements are compared structurally instead.

None of which replaces `layout/comments.py` recovering each comment's original
style and text from the raw source and re-attaching it by authorial position, or
its raising `Unsupported` for any position it does not model. "Reproduce
faithfully or decline" is still the contract; the check is what makes it
enforceable rather than aspirational.

**3. Some distinctions are destroyed before the comparison exists.** When
sqlglot's parser collapses two spellings into one node, both sides of the
comparison collapse identically and the difference is invisible. Where the two
spellings are true synonyms this is harmless, but sqlalign changes no words, so it
stamps what was written and prints it back: `!=` / `<>` and `AS` before a table
alias, neither configurable (1.8, #333). Type names
are the large class, and some are not synonyms at all: T-SQL `REAL` (FLOAT(24))
and `FLOAT` (FLOAT(53)) are one node, as are `NTEXT` (Unicode) and `TEXT`. So the
renderer prints each type as the source spelled it (`spelling.type_spellings`,
`casing.written_type`), and the token census compares type names as written:
any respelling that still gets through is caught, and the statement is cased
from its source instead.

Where the collapse *is* visible, the net does its job. Redshift `TEXT` renders as
`VARCHAR(MAX)` through sqlglot, which widens the column from 256 to 65535, but
those parse to different nodes, so:

```console
$ sqlalign --stdout --dialect redshift table.sql
sqlalign: table.sql: sqlglot cannot round-trip this statement, passed through unformatted: create table t (a text not null, b int);
create table t (a text not null, b int);
```

## The decline contract

Everything above funnels into one behaviour: **when in doubt, emit the input
bytes and say so.**

`formatter._format_all` wraps layout, render and the safety check per statement,
and every failure class degrades to the same passthrough with a differently worded
warning, so an expected decline is distinguishable from a bug in stderr:

| Condition | Warning |
|---|---|
| sqlglot cannot parse the statement | `line N: parse error near 'token', passed through: …`, N being the line it failed on; under the default dialect, T-SQL's `[x]`, `TOP` or a `GO` line add a pointer to `--dialect tsql` |
| sqlglot's parser crashes on the statement (any error that is not its own) | `line N: unsupported construct (sqlglot's parser failed on this statement: <error>), passed through: …`, or `sqlglot cannot read this call's arguments` for an `IndexError`, `ValueError` or `TypeError`. Every parser call goes through `sqlcache.parse` or `parse_one`, which raise such a crash as a `ParserCrash`, a kind of parse failure; an error raised by sqlalign's own code, a house parser rule included, is an internal error, and so is a crash of a house dialect on a text the stock dialect reads |
| a layout handler raised `Unsupported` | `line N: unsupported construct (…), passed through: …`. A `CREATE` sqlglot kept as raw text is named `unparsed procedure`, `unparsed function` or `unparsed statement`, never `CREATE` |
| the render would respell the statement, and casing it from source is not possible either | `formatting would respell this statement, passed through unformatted: …`. The first half is usually recoverable (see below); this is what is left |
| the output would not AST-compare equal | `formatting would change semantics (a sqlalign bug, please report), passed through unformatted: …`. **A bug report**, not a decline: the renderer emitted something that means a different thing |
| …and sqlglot cannot round-trip the input either | `sqlglot cannot round-trip this statement, passed through unformatted: …`. The fault is upstream, so no formatter built on sqlglot could satisfy the check |
| any other exception | `internal formatter error, passed through (please report): …` |

**A respelling that casing alone can repair is not declined, but it is not handled either.** sqlglot's parser
collapses some pairs of spellings onto one node (`ALTER COLUMN x TYPE t` and
`SET DATA TYPE t` are the same tree), so rendering from the node prints whichever
the generator prefers. When the token census catches that, the statement is cased
from its own source instead (`sourcecase.py`): the source text with keyword spans
recased and every other byte untouched. Nothing is rebuilt, so nothing can be
respelt, and the same three checks are re-run against the result. Since 1.8 that
outcome is `abandoned`, a decline of kind `layout` named by the word that would have
been respelt (`layout abandoned: ^ would be respelt`): it is not counted as handled.

Keywords are told from identifiers by the parse tree, not by the keyword table.
What the author wrote as a name or value is a node; the grammar around it lives
in the generator and is on no node.

A statement sqlglot could only parse as `exp.Command`, its catch-all for syntax
its parser does not model, has no such tree. The session, maintenance and
invocation commands among them (`SET ROLE`, `RESET`, `VACUUM`, `CALL`,
`EXPLAIN`, `UNLOAD`, `ALTER ... OWNER TO` and a few more, listed in
`layout._VERBATIM_COMMANDS`) are left exactly as written by decision: no
warning, no decline, and `--report` counts them as **verbatim**. So are the
statements recognised by their opening words (`sqlalign/verbatim.py`), because
sqlglot cannot parse some of them on every version: `LOCK`, a Postgres `DO`
block, `ALTER TABLE ... REPLICA IDENTITY`, an `ALTER TABLE` list of two or more actions
of which one has no `COLUMN` or `CONSTRAINT` word, a `SET` of a setting and its value
(`SET x TO DEFAULT`, `SET TIME ZONE LOCAL`, T-SQL's `SET DATEFIRST 7`; cased from the
text because sqlglot drops every value after the first), Redshift's `CREATE EXTERNAL
FUNCTION`, and T-SQL's `EXEC`, `WAITFOR`, `PRINT`, `RAISERROR`, `THROW`, `SAVE TRAN`, `DENY` and `IF ... DROP` guard. Any other
Command (`CREATE EXTENSION`) is a gap, and declines with a warning like any
unsupported construct.

A clause sqlglot cannot parse is carried when the statement is otherwise
ordinary (`sqlalign/carried.py`): Postgres `TABLESPACE`, `WITH (storage)` and
`WITH [NO] DATA`, a schema-qualified index name, and T-SQL's `UPDATE TOP`,
`DELETE ... OUTPUT`, `INSERT ... EXEC`, an unnamed `PRIMARY KEY CLUSTERED` and
the constraint forms of `ALTER TABLE ... ADD`. It runs only after the ordinary
path has declined. The clause is taken out, the rest is formatted and checked as
a statement of its own, and the clause goes back as written with its keywords
cased; the result must tokenize to the source's tokens, in order, or the
original decline stands.

The construct in an `unsupported construct (…)` warning is the node type the
layout engine declined to model, named in SQL where the class name would not
mean anything to the reader (`construct_name`).

sqlglot logs its own fallback for those statements (`'SET ROLE reporting'
contains unsupported syntax. Falling back to parsing as a 'Command'.`). The CLI
raises that logger to `ERROR`: the fallback is expected, and `--report` already
counts the statement. The library does not touch the logger:
`sqlalign.format` runs inside someone else's program, where silencing a
dependency is not a formatter's business.

A block tag inside a statement (`{% if %}`, `{% for %}`, `{% set %}`, `{# #}`) is masked as a
comment (a `--` one when it stands alone on its row, else `/* */`), so the comment engine
places it. The comment placeholders are invisible to the AST and token guards, so
`tokenguard.positions_change` holds them to their place: both texts are cut at the tags and the
tokens between the same two tags must be the same, in the same order, with no comma crossing a tag.
A `{% for %}` that does not format as part
of the statement is masked whole as one name; branches that are whole clauses are laid out
one variant at a time and put back between their tags.

Declining is per statement, not per file, templates included: an expression no
same-width placeholder can stand for stays in the text, and only the statement
holding it passes through, with `templating not maskable, passed through: …`.

Every warning starts with the line it concerns (`line N: …`):

```console
$ sqlalign --stdout mixed.sql
sqlalign: mixed.sql: line 1: unsupported construct (table property: PARTITIONED BY), passed through: -- a decline next to a formatted stateme
-- a decline next to a formatted statement
create table t (a int) partition by range (a);
SELECT x
     , y
FROM z
WHERE a  = 1
  AND bb = 2;
```

Exit code `0`. A construct sqlalign does not model is not an error: the file is
still correct SQL, byte-for-byte where it was not understood and formatted
everywhere else.

### Why this is the product, not a limitation

A formatter that reformats what it half-understands is worse than one that
declines, because you cannot tell the two apart by reading the diff. Every
declined statement is *visibly* unchanged and *audibly* reported, so the coverage
gap is legible; a wrong render is not.

The contract is enforced structurally rather than by discipline. `layout_statement`
raises `Unsupported` for any node type it does not dispatch, so a new construct
declines by default until someone writes its handler. Within a handler,
`guard_args` declines a node carrying any argument the handler does not read:

```python
for name, value in node.args.items():
    if value not in (None, [], False) and name not in allowed:
        raise Unsupported(f"{label or type(node).__name__} arg: {name}")
```

Without that, an `INSERT … ON CONFLICT` or an unread `CREATE TABLE` option would
be silently *dropped* from the output, a change the AST comparison would catch,
but only after the handler had already produced wrong text. Declining at the arg
level makes it a passthrough instead of a near miss.

The same rule governs the edges of the pipeline. The splitter is lossless: its
parts concatenate back to the input byte for byte, specifically so a declined
statement can be emitted from its part verbatim. Template masking uses same-width
placeholders and declines the statement holding an expression none can stand for,
rather than approximating a width and shifting every column in the file. A file with lone
`CR` line endings, which sqlalign does not model, passes through untouched with a
warning instead of being silently rewritten.

Two escape hatches exist for SQL that parses fine but that you want left alone:
`-- sqlalign: skip` on the line above a statement passes exactly that statement
through, with no parse, no layout and deliberately no warning; `--no-format-bodies`
does the same for every dollar-quoted procedure body. For more than one statement,
`-- sqlalign: off` / `-- sqlalign: on` (or `-- fmt: off` / `-- fmt: on`) fence a region
and `-- sqlalign: skip-file` at the top of a file leaves it all as written
(`sqlalign.offregions`). A region is cut from the splitter's statements: one that
touches a statement's code keeps that statement whole, one that lies in its leading
comments splits it there.

```console
$ sqlalign --stdout skip.sql
-- sqlalign: skip
select   a,b   from t where x=1;
SELECT a
     , b
FROM t
WHERE x = 1;
```

## Testing

The design spec describes the style; the fixtures are what the suite actually
enforces. Treat them as the executable specification: grow them, never weaken
them.

**29 byte-exact golden pairs** live in `tests/fixtures/input/NN.sql` and
`tests/fixtures/expected/NN.sql`, generated from the 44 hand-formatted samples in
`samples/queries.sql` (24 postgres, one redshift, four T-SQL). Every pair is
asserted three ways:

| Assertion | What it catches |
|---|---|
| `format(input) == expected`, byte for byte | any layout regression at all |
| `format(expected) == expected` | a rule that keeps nudging a line every pass, invisible to a one-pass test |
| input and output parse to equal ASTs | the runtime safety net's own check, run over the corpus |

A **sqlfluff gate** lints every standard-SQL Postgres expected fixture against the
repo's `.sqlfluff`, with three rules excluded and each exclusion documented in
that file (the house style preserves `GROUP BY` reference form, does not force
aliases, and keeps `::` vs `CAST(...)` as written). The Redshift, T-SQL and
plpgsql fixtures sit outside the gate because of dialect and linter-model limits, each
noted in `tests/test_sqlfluff_gate.py`.

Goldens pin the **default** style. They cannot pin the knobs: enumerating knob
combinations byte-for-byte would need one fixture per combination, which is how
"just add more options" rots a formatter. `tests/test_knob_combinations.py`
asserts **invariants across combinations** instead, drawn from a fixed seed so a
failure reproduces. For every sample and every sampled combination:

1. semantics never change (`ast_equal(input, output)`),
2. the output is idempotent,
3. the output re-parses,
4. no line has trailing whitespace,
5. the token stream is identical to the house rendering: layout knobs move
   tokens, they never add, drop, or reorder them.

Two of those tests guard the test, which is worth copying: one asserts the sampled
combinations actually produce *different* output (a property suite that exercises
one behaviour ten times proves nothing), and one asserts invariant 5 **fails**
when tokens are dropped or reordered (an invariant that cannot fail is
indistinguishable from one that passes). A third pins that the defaults still
reproduce every golden, so adding a knob cannot quietly change what sqlalign does
when nobody configures it.

Below that sit unit tests for the alignment formula, the fixpoint composition
cases, the splitter, the dollar-quote scanner, comments, config precedence, file
selection, line endings, and each individual knob. Run the lot with:

```sh
PYTHONPATH=src pytest -q
```

## Adding a construct

1. Write the golden first. Add the hand-formatted statement to
   `samples/queries.sql` under a new `-- #N: description` header, regenerate with
   `python scripts/build_fixtures.py samples/queries.sql tests/fixtures/expected`
   (it writes zero-padded `NN.sql`), and add the messy
   `tests/fixtures/input/NN.sql`.
2. Run `PYTHONPATH=src pytest -q`. A new golden that fails is either a real gap in
   a layout handler or an unmodelled construct. In the second case confirm you
   get the *warning and a passthrough*, not a wrong render.
3. Emit tags, never spaces. A handler adds `Seg(text, scope, kind)`; if you find
   yourself computing a column width in `layout/`, the logic belongs in
   `align.py`.
4. Read every layout literal from `Style`. Handlers do not hard-code widths,
   indents, or spellings.
5. Widen `guard_args` only for arguments you actually render.
6. If the new output should lint clean, check the sqlfluff gate still passes, or
   document a new exclusion in `.sqlfluff` with a comment explaining it.

## See also

- [Dialects](dialects.md): what each of the five dialects covers, and the
  keyword audit behind the whitelist.
- [The house style](style.md): the output this engine produces, construct by
  construct.
- [FAQ](faq.md): the user-facing version of the decline contract: why a
  statement was passed through, and what to do about it.
- **Style reference**: `samples/queries.sql`: the hand-formatted goldens that
  define the house style, and the only place it is defined byte-for-byte.
