# Contributing

Thanks for looking. This file covers the three things about this repository that
are not obvious from the code, and that will otherwise cost you an afternoon.

To report a bug or ask for a style, use the [issue forms](https://github.com/pua2/sqlalign/issues/new/choose); this file is for changing the code.

## Setup

```sh
uv sync                 # Python 3.10+
uv run pytest -q -n 4   # ~47,000 tests, across 4 processes (over an hour in one)
uv run ruff check .
```

Both must be clean before a pull request. CI runs the same two checks on Python
3.10 through 3.13, and then the jobs below, each separate so a red build says
which thing broke:

| Job | What it protects |
|---|---|
| `test-complete` | the suite runs in three parts on separate machines (`pytest --part 1/3`); every test collected ran in exactly one |
| `goldens` | the style, byte for byte, which is what makes the stability policy true |
| `docs` | the committed site still matches its generator |
| `lint-clean` | the slow half of `tests/test_lint_clean_349.py` (`pytest -m slow`): output lints clean under the generated `.sqlfluff` for every golden in every dialect and every field input; the fast half runs in `test` |
| `action` | `action.yml` is a published interface; nothing else runs it |
| `sqlfluff-floor` | the oldest sqlfluff the `lint` extra allows |
| `sqlglot-newest` | the newest sqlglot the range allows, which the lockfile never covers |
| `compiled-sqlglot` | with `sqlglot[c]` installed, the command formats as on pure sqlglot and the library refuses |

To run the suite on another sqlglot, the newest the range allows or a given version,
put it over the locked one for that run only:

```sh
uv run --with 'sqlglot==30.40.0' python -c "import sqlglot; print(sqlglot.__version__)"
uv run --with 'sqlglot==30.40.0' python -m pytest -q
```

`python -m pytest`, not `pytest`: the `pytest` script runs `.venv`'s Python, so it tests the
locked version. `--with` leaves the lock and `.venv` as they are, so there is nothing to restore. Check
the printed version every time: a run on the locked sqlglot says nothing about the other
one, and once gave a false green here. This was checked with uv 0.12.1.

Tests run in any order and beside each other, so one may not rely on what another left
behind, and the names of parametrized cases must be the same in every process (no iterating
a `set` to make them).

## The goldens are the specification

`samples/queries.sql` holds hand-formatted SQL, and `tests/fixtures/expected/`
holds what the formatter must produce for each one, **byte for byte**. They are
not regression snapshots to be regenerated when they disagree with the code;
they are the definition of the house style, and the code is what has to change.

If a change makes a golden fail, the question is which one is wrong. Usually the
code. Occasionally the golden, and then it changes deliberately, in its own
commit, with the reason.

A new construct needs a new golden. `scripts/build_fixtures.py` splits
`samples/queries.sql` into the fixture files after you add a sample.

## Two invariants every change must hold

**The output must mean what the input meant.** Every statement is re-parsed
after formatting and compared as a syntax tree; a difference means the statement
is passed through unchanged instead. Their tokens are compared too, one for one
and in order: output that differs from its input by anything but a documented
respelling (`src/sqlalign/tokenguard.py` lists them) is declined the same way.
If you find a decline whose reason is `formatting would change semantics`, that
is a **bug in the renderer**, not a construct nobody implemented.
`tests/test_no_silent_declines.py` exists to catch exactly that, and it is
worth reading before adding a layout handler.

**Formatting must be idempotent.** `format(format(x)) == format(x)`, always. A
surprising number of layout bugs are only visible on the second pass, so tests
for anything that moves content between lines should check a fixed point rather
than a single run.

## Declining is a feature

A construct the layout does not model is passed through byte-identical with a
warning, and the run still exits `0`. That is the contract, not a shortcoming:
it is what makes the tool safe to run across a repository you did not write.

When you add a decline, name it. `raise Unsupported("CTE MATERIALIZED")` tells
`--report` what to count and tells a user what to go and fix; a bare re-raise
tells them nothing.

## The docs are generated

`docs/v1/` is built and committed, because GitHub Pages runs no build step.
Prose lives in `docs/guide/*.md`; the settings examples and the CLI flag table
are produced by running the formatter and reading the argument parser, so
neither can drift from the tool.

After changing a guide page, a setting, or anything that changes output:

```sh
uv run python tools/build_docs.py
```

`tests/test_docs_site.py` fails if the committed site does not match what the
generator produces, so a forgotten rebuild cannot ship.

## Before a release: the differential

The goldens say what the author thought of; `tests/corpus/` is SQL nobody on this
project wrote (T-SQL from Microsoft's SQL Server samples, Redshift admin scripts,
the PostgreSQL regression tests; sources and licences in `tests/corpus/NOTICE`).
`tools/differential.py` formats it with the last release and with the checkout,
and reports, per file, what moved: output changed, statements declined, internal
errors, strings, comments or tokens changed, second-run changes and over-width
lines against the input.

```sh
uv run python tools/differential.py --report differential.md     # baseline: latest on PyPI
uv run python tools/differential.py --baseline 1.8.0             # or a version, or a source tree
uv run python tools/differential.py --sqlglot newest             # both sides on the newest sqlglot
uv run python tools/differential.py --preset all                 # every preset, each file once per preset
uv run python tools/differential.py --baseline ../main --preset all   # a branch against main, every preset
scripts/local-ci.sh <ref> --release --comment <pr>               # in the release path
```

Both sides run on the same sqlglot (the one this checkout locks, or with `--sqlglot newest` the
newest the range allows), so a difference is sqlalign's and not sqlglot's; the report heads
name each side's versions, and `--release` runs both ways. Without `--preset` both sides use
the default style; `--preset NAME` (repeatable, or `all`) formats both with that preset and
reports each file as `preset:file`, so a change that moves only one preset's output shows up.
`--release` runs every preset, and so does the branch-against-main run before a pull request
that touches layout: a change that moved three presets' output and not the house style once
passed every gate (#359). The release does not go out while the gate is red, and the exit status says so:
any internal error, any token or string change, any second-run change, a
golden that moved, or formatting that takes over 1.5 times the baseline's CPU
time. Each is a bug to fix or to file, never a line to allow. The two sides run one
after the other, so a change in the machine's load can push the ratio over the limit:
repeat a red speed result on a quiet machine before believing it. The
report is attached to the release pull request (`--comment` posts it). The
baseline is installed from PyPI into a throwaway virtualenv, so the run needs the
network; it takes about two minutes.

To add a source to the corpus, vendor only `.sql` files, read its LICENSE
yourself, copy the licence text beside the files with the commit and the source
URL, list it in `tests/corpus/NOTICE`, and add its folder and dialect to
`FOLDER_DIALECTS` in the tool. Never add SQL from a real system: the corpus is
published.

## Pinned actions and release tools

The workflows and `action.yml` use every action by commit, with its version in a comment: a tag
can be moved to other code. `tools/release/build.txt` and `tools/release/twine.txt` pin what
builds and checks the package, with hashes; the head of each says how to update it. For an action,
`git ls-remote https://github.com/OWNER/NAME 'refs/tags/vX.Y.Z*'` prints the commit: take the
line ending in `^{}` when there is one. `release.yml` also pins uv: change `version` and
`checksum` together, with the `.sha256` file beside uv's Linux x86_64 download. Update pins on
their own, never in a release.

## Style

Match the surrounding code. Comments explain what the code is and why it has to
be that way, not what it used to be or how a bug was found. That belongs in
the commit message.
