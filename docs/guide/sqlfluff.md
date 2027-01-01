# sqlalign with sqlfluff and dbt

sqlalign formats: layout, spacing and letter case. sqlfluff owns word conventions: whether a table alias takes `AS`, `<>` or `!=`, whether a join is qualified, which column is first in an `ON`. Neither tool is asked to do the other's job, and this page is how to run them on one project so they never fight. It assumes a dbt project that already has a `.sqlfluff`.

Under `layout_style = "block"` the generated file is different: it excludes the other layout
rules by name and leaves `LT02` and `LT14` on, set to the block layout's indentation. See
[layout_style](style.md#layout-style-block-indentation).

## What to install

```console
pip install sqlalign 'sqlfluff>=4.3,<5'
pip install dbt-<your-adapter> sqlfluff-templater-dbt   # only if you use templater = dbt
```

`pip install 'sqlalign[lint]'` installs the same sqlfluff for `--lint`. sqlfluff stays optional for sqlalign itself.

## The lines to add to your `.sqlfluff`

Do not overwrite your file. Print your file with sqlalign's lines added, read it, then replace it:

```console
sqlalign --print-sqlfluff-config --merge .sqlfluff > .sqlfluff.new
diff .sqlfluff .sqlfluff.new
mv .sqlfluff.new .sqlfluff
```

Nothing of yours is changed except `exclude_rules`, which gains the rules below in front of yours. A key you already set keeps your value, and a note on stderr says where sqlalign would have set another. Under `layout_style = "block"`, a `layout` you already exclude stays, so `LT02` and `LT14` stay off until you remove it; a note says so. For a new file, `sqlalign --print-sqlfluff-config > .sqlfluff` prints the whole thing. For `pyproject.toml`, add the same keys under `[tool.sqlfluff.*]` by hand.

What it sets, and why:

| Setting | Why |
|---|---|
| `exclude_rules = layout, capitalisation.functions, capitalisation.types` | sqlalign owns layout, so the whole `layout` group is off, by group so a new sqlfluff rule cannot start failing formatted SQL. CP03 and CP05 judge function and type names. sqlalign cases the built-in ones (`keyword_case`, `function_case`, `type_case`) and keeps a user function or type as written; sqlfluff cannot tell the two apart except through a list of every built-in name (`ignore_words`), so with either rule on, `--lint` flags every call of a user function and `sqlfluff fix` would respell it. They stay excluded under every value of the three settings. To check the case of a built-in anyway, switch the rule on in your own `.sqlfluff` and list your own functions and types in its `ignore_words`. |
| `max_line_length = -1` | Line length is a layout rule and is already off; this keeps it off if someone narrows `exclude_rules`. |
| `large_file_skip_byte_limit = 0` | sqlfluff skips a file over 20000 bytes with a warning and exits 0, which reads as "no findings". |
| `[sqlfluff:rules:capitalisation.keywords]` and `.literals` | Set from sqlalign's `keyword_case`, so both tools want the same case. A team on `keyword_case = "lower"` gets `lower`. `literal_case`, when not `follow`, sets `.literals` (`preserve` excludes the rule). |
| `[sqlfluff:rules:capitalisation.identifiers]` | Set from `identifier_case` when it is `lower` or `upper` (`extended_capitalisation_policy`, CP02), and left to your own policy under `preserve`. |

| `[sqlfluff:rules:layout.newlines]` | Written only when `max_blank_lines`, `blank_lines_between_statements`, `keep_blank_lines_in_statement` or `tsql_body_blank_lines` is in use: LT15's `maximum_empty_lines_between_statements`, `maximum_empty_lines_between_batches`, `minimum_empty_lines_between_statements` and `maximum_empty_lines_inside_statements` take sqlalign's own limits (inside a statement: a T-SQL body's blank lines, and the ones `keep_blank_lines_in_statement` keeps; where nothing caps a count, 999). A `layout` rule, so it only speaks for a team that turns the group back on. |

`strip_trailing_whitespace` (LT01), `final_newline` (LT12) and the start-of-file blank lines
`max_blank_lines` removes (LT13) match rules that take no options, so there is nothing to set;
sqlalign's output satisfies them (LT12 under `final_newline = "ensure"`).
`semicolon_placement = "own_line"` sets CV06 (`convention.terminator`, `multiline_newline = True`), and
`blank_lines_between_clauses` raises LT15's `maximum_empty_lines_inside_statements`.
`align_max_gap`, `align_within_width`, `leading_comma_space`, `body_tabs`, `if_layout`, `explain_placement`, `body_query_placement` and `blank_after_with` set nothing here:
the rules that speak to them (LT01 for padding, LT08 for the blank line after a CTE) are
`layout` rules, already off, and sqlfluff does not parse a `$$` body or `EXPLAIN`.

`ignore_words` of the keyword rule: while `function_case` or `type_case` is not `keyword`, the words sqlfluff's dialect lexes as keywords but sqlalign cases as a function or type (T-SQL `CAST`, `COALESCE`, `ROW_NUMBER`, `max`, ...; Redshift `interval`) are listed there, so the two tools agree under every value of the two settings.

Every other rule stays on: those lint your SQL, not sqlalign's whitespace.

CP01 agrees with sqlalign's output on every keyword both tools know, including the words that stand where a value goes: Redshift `ENCODE az64`, `STORED AS parquet`, Databricks `USING delta`, T-SQL `OUTPUT inserted.id` (on `DELETE` too), `FOR XML path(...)` and `GO`, and Postgres `row(...)`. sqlalign cases those from the closed word lists in each dialect's own documentation and keeps any other word as written (a word sqlfluff reads as an object reference, such as Databricks `USING hive`, stays as written so CP02 does not fire).

What is tested: sqlalign's output has no `LT*`, CP01 or CP04 finding, and no other rule finds more in it than in the input as written (per file, by rule code and count). That is checked on the goldens, a kit of constructs and the field inputs under every preset, both keyword cases, tabs, indent width 4 and several `function_case` and `type_case` values (`tests/test_lint_clean_349.py`). It is not a promise for all SQL: option words after `EXPLAIN` and `COPY`, T-SQL `WITH (...)` table and index options, the query of an inline table function and date part units are left as written, so CP01 can flag them under a case the author did not use. `tools/lint_corpus.py` lists these classes with counts over the real-world corpus.

Why CP03 and CP05 are off rather than narrowed: sqlfluff 4.x gives those rules only `ignore_words` and `ignore_words_regex`, which would have to list every built-in function and type of the dialect (the list moves with the dialect and the sqlglot release), or match your own names, which the config cannot know. There is no setting that says "judge built-ins only". Turn them on in your own `.sqlfluff` with your functions and types in `ignore_words` if you want the check.

If your own config turns layout rules on, `--lint` says so on stderr, once per config, naming the rules (LT01, LT02, LT05, LT09, and LT04 when the comma position differs) that sqlalign's output cannot satisfy.

## The templater

sqlfluff's default `jinja` templater resolves `ref()`, `var()` and `config()`, but not `dbt_utils.*` or your own macros, which then report as templating (`TMP`) findings. For a dbt project use the dbt templater:

```ini
[sqlfluff]
templater = dbt
encoding = utf-8

[sqlfluff:templater:dbt]
project_dir = .
```

`templater = dbt` is read from the `.sqlfluff` in the directory sqlfluff runs from, so run `sqlalign --lint` from the project root. Put `target/`, `dbt_packages/` and `macros/` in a `.sqlfluffignore`; a SQL file that is not a model makes the dbt templater fail.

`--lint` hands sqlfluff a scratch copy of the formatted text beside the file. Under `templater = dbt` that copy is named `<model>_sqlalign_<random>.sql`, with no leading dot, because dbt skips dotfiles and sqlfluff would report "not found in dbt project" and exit 0. If sqlfluff still skips the file, `--lint` exits `4` rather than reporting it clean.

## Hook order

```
sqlfluff fix   ->   sqlalign   ->   sqlfluff lint
```

`sqlfluff fix` is not a no-op on formatted SQL. It adds `AS`, qualifies joins, swaps the operands of an `ON` (ST09), and each of those changes a word and moves an alignment column. sqlalign has to run after it, so the final layout is sqlalign's. The lint goes last so it reports on the SQL that will be committed. With the generated config, `sqlfluff fix` then `sqlalign` leaves a repository that `sqlalign --check` accepts and that sqlfluff finds nothing about layout or case in; a test runs that over every golden input.

### pre-commit

pre-commit runs hooks in the order they are listed. Every sqlalign hook sets `require_serial: true` and passes `--force-exclude`.

```yaml
repos:
  - repo: https://github.com/sqlfluff/sqlfluff
    rev: 4.6.0
    hooks:
      - id: sqlfluff-fix
        additional_dependencies: [dbt-<your-adapter>, sqlfluff-templater-dbt]
  - repo: https://github.com/pua2/sqlalign
    rev: v1.8.1
    hooks:
      - id: sqlalign
        args: [--dialect, postgres]
  - repo: https://github.com/sqlfluff/sqlfluff
    rev: 4.6.0
    hooks:
      - id: sqlfluff-lint
        additional_dependencies: [dbt-<your-adapter>, sqlfluff-templater-dbt]
```

Or lint through sqlalign, which formats first and lints what would be written, in one run for all the files:

```yaml
  - repo: https://github.com/pua2/sqlalign
    rev: v1.8.1
    hooks:
      - id: sqlalign-lint
        args: [--dialect, postgres]
        additional_dependencies: ['sqlfluff>=4.3,<5', dbt-<your-adapter>, sqlfluff-templater-dbt]
```

### CI

```sh
sqlfluff lint .
sqlalign --check .
```

Or `sqlalign --check --lint .`. In CI the two are independent, so their order does not matter.

## What `--lint` does and returns

- It formats, then lints the formatted text. With `--check` or `--stdout` it lints what would be written.
- Findings go to stdout, and to stderr when stdout carries the SQL (`--stdout`, or `-`), so a pipe or an editor filter reads the SQL alone.
- One sqlfluff run covers all the files that share a config, not one process per file.
- Exit `1` is findings (or a `--check` change). Exit `4` is sqlfluff itself failing: a crash, an unknown dialect, a config it refused.
- It never fixes. `sqlfluff fix` is the first step in the order above.

## What still fires, and why

Findings about your words are yours: AM05 (qualify joins), AL01 (`AS` on a table alias), CV01 (`<>` or `!=`), RF02 and RF04, ST05, ST06, ST09. sqlalign never changes a word, so it cannot cause or fix them; settle them in sqlfluff. CP03 and CP05 are the exception that stays: they are off in the generated config (see above), so your own functions and types are not reported.

## The `dbt` preset against dbt's style guide

The `dbt` preset is lowercase with trailing commas, no alignment and the select list on its own indented rows. It is not dbt's style guide in every layout choice: the line width is sqlalign's default where the guide uses 80, and `on` stays on the join row where the guide puts it on its own row. That is why the layout rules stay excluded rather than set to match.
