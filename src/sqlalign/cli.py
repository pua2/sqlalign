"""The `sqlalign` command: its arguments, the files it reads and writes, its exit codes."""

import argparse
import codecs
import contextlib
import dataclasses
import difflib
import errno
import glob
import os
import re
import shutil
import sys
import tempfile
import urllib.parse
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path
from typing import NamedTuple

from sqlalign import command, compiledsqlglot, configfile, filecache, identifiercase
from sqlalign.filecache import Cache
from sqlalign.formatter import BOM, FormatResult, format_sql
from sqlalign.layout import UNPARSED
from sqlalign.lint import LINT_FAILED, LintJob, LintUnavailable, lint_many, version_warning
from sqlalign.sqlfluffconfig import merge_sqlfluff_config, sqlfluff_config
from sqlalign.style import (
    ALL_ALIGN_TARGETS,
    KEYWORD_CASES,
    LITERAL_CASES,
    NAME_CASES,
    PRESETS,
    REMOVED_SETTINGS,
    SUPPORTED_DIALECTS,
    Style,
)

DEFAULT_DIALECT = "postgres"

# The exit codes, in the order they win when several apply: 2 beats 3 beats 1.
EXIT_CHANGES = 1       # --check/--diff: a file would change; --lint: findings
EXIT_ERROR = 2         # a file could not be processed, or sqlalign hit an internal error
EXIT_DECLINES = 3      # more statements declined than --max-declines allows
EXIT_LINT_FAILED = 4   # --lint: sqlfluff itself failed (a crash, a refused config)


# The byte-order marks of the UTF-16 files SSMS saves ("Unicode"). Python's `-le` and `-be`
# codecs keep the mark as the text's first character, as `utf-8` does, so a file decoded
# and encoded by the same codec keeps it.
_UTF16 = {codecs.BOM_UTF16_LE: "utf-16-le", codecs.BOM_UTF16_BE: "utf-16-be"}


def _decode(raw: bytes) -> tuple[str, str]:
    """`raw` as text, and the encoding to write it back in: UTF-16 when it starts with
    that byte-order mark, UTF-8 otherwise."""
    # UTF-32's little-endian mark starts with UTF-16's: read as UTF-8, it is refused.
    encoding = "utf-8" if raw.startswith(codecs.BOM_UTF32_LE) else _UTF16.get(raw[:2], "utf-8")
    return raw.decode(encoding), encoding


def _write_stdout(text: str, encoding: str) -> None:
    """Write one file's formatted text to stdout, a UTF-16 one in its own encoding."""
    buffer = getattr(sys.stdout, "buffer", None)
    if encoding == "utf-8" or buffer is None:
        sys.stdout.write(text)
        return
    sys.stdout.flush()
    buffer.write(text.encode(encoding))
    buffer.flush()


def _write_atomically(path: Path, text: str, encoding: str = "utf-8") -> None:
    """Replace the contents of `path` in a single step.

    `open(path, "w")` truncates before it writes, so an interrupted run leaves
    the file short: the input is destroyed and the replacement never arrives.
    Writing a neighbour and renaming it means what is on disk is either the
    whole old file or the whole new one, and a run that is cut off half way
    through a repository has changed nothing it did not finish.

    The temp file is created in the target's own directory so the rename cannot
    cross a filesystem, and the symlink is resolved first so a linked file is
    written THROUGH rather than replaced by a regular file.
    """
    target = path.resolve()
    # `os.replace` only needs a writable directory, so a read-only file would
    # otherwise be silently overwritten -- which `open(path, "w")` refused.
    if not os.access(target, os.W_OK):
        raise PermissionError(errno.EACCES, os.strerror(errno.EACCES), str(target))

    try:
        handle, name = tempfile.mkstemp(dir=target.parent,
                                        prefix=f".{target.name}.", suffix=".tmp")
    except OSError as e:
        # An unwritable DIRECTORY fails here. Reported against the file the user
        # named rather than the temp file they have never heard of.
        raise OSError(e.errno, e.strerror, str(target)) from e
    temp = Path(name)
    try:
        with os.fdopen(handle, "w", encoding=encoding, newline="") as f:
            f.write(text)
        shutil.copymode(target, temp)
        os.replace(temp, target)
    except BaseException:
        temp.unlink(missing_ok=True)
        raise


def _is_excluded(path: Path, root: Path, patterns: list[str]) -> bool:
    """Whether `path` matches any exclude glob, tested against its path relative
    to the directory being expanded (posix separators, `fnmatch` semantics)."""
    try:
        rel = path.relative_to(root).as_posix()
    except ValueError:
        rel = path.as_posix()
    return any(fnmatch(rel, pat) or fnmatch(path.name, pat) for pat in patterns)


# Directories a walk never enters: version-control metadata and installed
# packages hold SQL that is nobody's to format. Naming a file inside one on the
# command line still formats it.
_NOT_WALKED = frozenset({".git", "node_modules"})
_WILDCARDS = frozenset("*?[")


def _sql_files(root: Path) -> list[Path]:
    """Every `*.sql` file under `root`, in sorted order.

    A directory whose real path was already walked is skipped, so a link that
    loops back (a Windows junction is not reported as a symlink, and the walk
    would otherwise list its files once per lap) cannot repeat or never end. A
    directory that merely has a `.sql` name is not a file.
    """
    found: list[Path] = []
    walked = {os.path.realpath(root)}
    for here, dirs, names in os.walk(root):
        keep = []
        for name in sorted(dirs):
            if name in _NOT_WALKED:
                continue
            real = os.path.realpath(os.path.join(here, name))
            if real not in walked:
                walked.add(real)
                keep.append(name)
        dirs[:] = keep
        found += [Path(here, n) for n in names
                  if fnmatch(n, "*.sql") and Path(here, n).is_file()]
    return sorted(found)


def _expand(names, cli_excludes: list[str], isolated: bool,
            explicit_config: Path | None, *, strict: bool = True,
            force_exclude: bool = False) -> list[Path]:
    """Turn the command-line arguments into the list of files to format.

    A directory expands to its `*.sql` files, recursively and in sorted order so
    a run is reproducible. A name with a wildcard that matches nothing on disk is
    expanded here (`sub\\*.sql` from PowerShell or cmd, where no shell does it).
    Exclude patterns come from `--exclude` plus the `exclude` key of the config
    discovered at that directory: file selection is resolved per ROOT, before
    the per-file style resolution, because which files to touch cannot sensibly
    vary file by file.

    A file named explicitly on the command line is never excluded, unless
    `force_exclude` is set: asking for it by name is a clearer signal of intent
    than a pattern in a config, but a caller that passes every changed file by
    name (pre-commit) needs the patterns to apply to those too.
    """
    def patterns_for(root: Path) -> list[str]:
        patterns = list(cli_excludes)
        if not isolated:
            config = explicit_config or configfile.find_config(root)
            if config is not None:
                patterns += configfile.load_excludes(config, strict=strict)
        return patterns

    def expand_one(path: Path) -> list[Path]:
        if path.is_dir():
            patterns = patterns_for(path)
            return [f for f in _sql_files(path) if not _is_excluded(f, path, patterns)]
        if not force_exclude or str(path) == "-":
            return [path]
        config = explicit_config or (None if isolated else configfile.find_config(path))
        root = config.parent if config is not None else Path.cwd()
        return [] if _is_excluded(path.absolute(), root, patterns_for(path)) else [path]

    out: list[Path] = []
    for name in names:
        path = Path(name)
        if not path.exists() and _WILDCARDS & set(name) and name != "-":
            matches = sorted(glob.glob(name, recursive=True))
            if matches:
                for match in matches:
                    out.extend(expand_one(Path(match)))
                continue
        out.extend(expand_one(path))
    return out


def _unified_diff(name: str, original: str, formatted: str) -> str:
    """A unified diff `git apply -p0` accepts.

    The name is written with `/` whatever the platform, since git reads a
    backslash as part of a file name. Lines split on `\\n` alone: `splitlines`
    also cuts at form feed, vertical tab and U+2028, which would put a break in
    the patch that git does not see. A last line with no newline gets the
    `\\ No newline at end of file` marker; without it the patch ends mid-line,
    and in a multi-file run the next file's header is glued onto it.
    """
    def lines(text: str) -> list[str]:
        return re.findall(r"[^\n]*\n|[^\n]+", text)

    out = []
    for line in difflib.unified_diff(lines(original), lines(formatted),
                                     fromfile=name, tofile=f"{name} (formatted)"):
        out.append(line if line.endswith("\n") else line + "\n\\ No newline at end of file\n")
    return "".join(out)


# The `--report` names of the outcomes other than "formatted", in report order.
_OUTCOME_LABELS = {"cased": "cased only", "unchanged": "unchanged", "verbatim": "verbatim"}


def _report(seen: int, declined: int, causes: dict[tuple[str, str], int],
            outcomes: dict[str, int]) -> str:
    """The coverage summary.

    A passthrough is safe but INVISIBLE: it warns on stderr and exits 0, so a CI
    run stays green with any fraction of a repository unformatted. Counting them
    is what turns "sqlalign formatted your SQL" into a number, and turns the
    remaining gaps into a ranked list of what to implement next: measured on
    the team's own SQL rather than guessed at.

    Only statements the layout ran on count as formatted. A statement that only
    changed case, came out as it went in, or is left as written on purpose is
    named for what it is, each shown only when there is one.
    """
    formatted = outcomes.get("formatted", 0)
    pct = f"{formatted / seen * 100:.1f}%" if seen else "n/a"
    parts = [f"{seen:,} statements", f"{formatted:,} formatted ({pct})"]
    parts += [f"{outcomes[key]:,} {label}" for key, label in _OUTCOME_LABELS.items()
              if outcomes.get(key)]
    parts.append(f"{declined:,} declined")
    # Everything but a decline: what --max-declines measures. `formatted` alone
    # reads 0% for a file of statements that need nothing.
    parts.append(f"{(seen - declined) / seen * 100:.1f}% handled" if seen else "n/a handled")
    lines = ["  " + "   ".join(parts)]
    if causes:
        lines += ["", "  declined by cause"]
        width = max(len(kind) for kind, _ in causes)
        for (kind, reason), count in sorted(causes.items(), key=lambda kv: (-kv[1], kv[0])):
            lines.append(f"    {count:>4}  {kind:<{width}}  {reason}")
    ask = _ask_for_construct(causes)
    if ask:
        lines += ["", ask]
    return "\n".join(lines)


def _issue_url() -> str | None:
    """Where to report a missing construct, from the package metadata.

    Read rather than written here, so the address exists in exactly one place --
    pyproject, which is also what PyPI shows.
    """
    from importlib.metadata import PackageNotFoundError, metadata
    try:
        entries = metadata("sqlalign").get_all("Project-URL") or []
    except PackageNotFoundError:            # a source tree that was never installed
        return None
    for entry in entries:
        label, _, url = entry.partition(", ")
        if label.strip().lower() == "issues":
            return url.strip()
    return None


def _ask_for_construct(causes: dict[tuple[str, str], int]) -> str | None:
    """An invitation to ask for the construct that declined most often.

    A decline is a gap measured on the team's own SQL rather than guessed at,
    which makes it the most useful thing a user could tell this project. Left as
    a count it is a dead end; with somewhere to send it, the report becomes a
    demand-ranked backlog.

    Only `unsupported`, and only the top one. A parse error, invalid input or an upstream
    round-trip failure is not sqlalign's to implement, and a URL per cause would
    turn a summary into a wall of links.
    """
    # Not a construct to ask for: an unparsed definition is sqlglot's gap. Invalid
    # input is its own kind, `invalid`, which no release will lay out.
    unsupported = {reason: count for (kind, reason), count in causes.items()
                   if kind == "unsupported" and not reason.startswith(UNPARSED)}
    if not unsupported:
        return None
    base = _issue_url()
    if base is None:
        return None
    top = max(unsupported.items(), key=lambda kv: (kv[1], kv[0]))[0]
    # A reason reads "PIVOT: this dialect has no such syntax". The construct is
    # the part before the colon; the rest is the explanation, and splicing it
    # into a sentence or an issue title reads like a machine wrote it.
    construct = top.split(":", 1)[0].strip()
    query = urllib.parse.urlencode({"title": f"Support {construct}",
                                    "labels": "construct"})
    return (f"  {construct} is the construct declining most often here. If it "
            f"matters to you, ask for it:\n    {base}/new?{query}")


def _version() -> str:
    """The installed version, or a marker when running from a source tree that
    was never installed."""
    from importlib.metadata import PackageNotFoundError, version
    try:
        return version("sqlalign")
    except PackageNotFoundError:          # running from a checkout
        return "unknown"


def _words(text: str) -> list[str]:
    """A comma-separated list of words."""
    return [word.strip() for word in text.split(",") if word.strip()]


def build_parser() -> argparse.ArgumentParser:
    """The CLI parser. Split out of `main` so the docs generator and the
    tests can introspect it without running a command."""
    p = argparse.ArgumentParser(prog="sqlalign")
    p.add_argument("--version", action="version", version=f"sqlalign {_version()}",
                   help="print the version and exit")
    # `nargs="*"` rather than "+" so `--print-sqlfluff-config` can run with no
    # file at all; every other mode still requires one (checked below).
    p.add_argument("files", nargs="*", help="files or directories (a directory is "
                   "searched recursively for *.sql)")
    output_mode = p.add_mutually_exclusive_group()
    output_mode.add_argument("--check", action="store_true",
                             help="do not write; exit 1 if any file would change")
    output_mode.add_argument("--stdout", action="store_true",
                             help="write the result to stdout instead of the file")
    output_mode.add_argument("--diff", action="store_true",
                             help="write nothing; print a unified diff of what would "
                                  "change (exit 1 if anything would)")
    # No argparse default: it has to stay possible to tell "the user asked for
    # postgres" from "the user said nothing", or a config `dialect` could never
    # win over a default nobody chose.
    p.add_argument("--dialect", choices=sorted(SUPPORTED_DIALECTS), default=None,
                   help="the SQL dialect to parse and print. Overrides a "
                        "`dialect` in the config file (default: postgres)")
    p.add_argument("--lines", action="append", metavar="START:END", default=None,
                   help="format only statements overlapping these 1-based, "
                        "inclusive line numbers; the rest of the file is left "
                        "byte-identical. Repeatable. Applies to one file (or "
                        "stdin), since line numbers mean nothing across several")
    p.add_argument("--line-ending", choices=["auto", "lf", "crlf"], default=None,
                   help="line endings to write: auto preserves the file's own (default); "
                        "wins over `line_ending` in a config file")
    p.add_argument("--jobs", "-j", type=_jobs, default=1, metavar="N",
                   help="format files in N worker processes, or `auto` for one per CPU. "
                        "Output, messages and exit codes are those of a serial run, "
                        "in the same order (default: 1)")
    p.add_argument("--no-cache", action="store_true",
                   help="do not read or write the cache of formatted results")
    p.add_argument("--cache-dir", type=Path, metavar="DIR",
                   help="keep the cache here (default: $SQLALIGN_CACHE_DIR, else the "
                        "platform's user cache directory, never the repository)")
    p.add_argument("--quiet", "-q", action="store_true",
                   help="print no summary line, and no hint, with --check or --diff")
    # Config-file plumbing.
    p.add_argument("--config", type=Path,
                   help="use this config file instead of discovering one")
    p.add_argument("--exclude", action="append", metavar="GLOB",
                   help="skip files matching this glob when expanding a directory "
                        "(repeatable; also settable as `exclude` in a config file)")
    p.add_argument("--force-exclude", action="store_true",
                   help="apply the exclude patterns to files named on the command line "
                        "too, for a caller (pre-commit) that passes every changed file "
                        "by name")
    p.add_argument("--isolated", action="store_true",
                   help="ignore any config file and use the built-in defaults")
    p.add_argument("--show-config", action="store_true",
                   help="print the effective settings as TOML and exit")
    p.add_argument("--init", action="store_true",
                   help="write a commented .sqlalign.toml in the current directory "
                        "and exit; every setting is commented out, so the file "
                        "changes nothing until you edit it")
    p.add_argument("--gui", action="store_true",
                   help="(experimental) open the settings panel with a live preview, and exit")
    p.add_argument("--report", action="store_true",
                   help="print a coverage summary: how many statements were "
                        "formatted, and what the rest declined on. Adds output "
                        "without changing the mode, so on its own it still "
                        "rewrites; pair it with `--check` to survey without "
                        "writing")
    p.add_argument("--max-declines", type=_non_negative, metavar="N",
                   help="exit 3 if more than N statements are passed through "
                        "unformatted (implies --report)")
    p.add_argument("--lint", action="store_true",
                   help="after formatting, run sqlfluff over the result "
                        "(needs the optional `sqlalign[lint]` extra)")
    p.add_argument("--sqlfluff-config", metavar="PATH", type=Path,
                   help="lint with this sqlfluff config instead of the one "
                        "discovered next to each file. For a shared config that "
                        "lives outside the repository, which discovery cannot "
                        "reach. Requires --lint")
    p.add_argument("--print-sqlfluff-config", action="store_true",
                   help="print a .sqlfluff that lets sqlfluff run alongside "
                        "sqlalign without fighting it, and exit")
    p.add_argument("--merge", metavar="FILE", type=Path,
                   help="with --print-sqlfluff-config: print FILE (your .sqlfluff) with "
                        "sqlalign's settings added, instead of a new file. Never "
                        "overwrites FILE; redirect to a new file and compare")
    p.add_argument("--no-strict-config", action="store_true",
                   help="warn on unknown config keys instead of failing")
    p.add_argument("--preset", choices=sorted(PRESETS),
                   help="named starting point; config keys and flags layer on top")
    # Style knobs. Every one defaults to None so "not passed" is distinguishable
    # from "passed the same value as the default": otherwise a config file
    # could never be overridden, or (worse) could never take effect at all.
    p.add_argument("--width", type=int,
                   help="column the formatter tries to stay inside; 0 turns it off")
    p.add_argument("--blank-lines-between-statements", type=int, metavar="N",
                   help="force N blank lines between every pair of statements "
                        "(default: one only between two multi-line statements)")
    p.add_argument("--max-blank-lines", type=int, metavar="N",
                   help="cut every run of blank lines outside a literal, a comment and a "
                        "statement kept as written to N, and drop the blank lines a file "
                        "begins with (default: unset, runs keep their length)")
    p.add_argument("--no-strip-trailing-whitespace", action="store_const", const=False,
                   dest="strip_trailing_whitespace",
                   help="leave whitespace at the end of a line as written: after a `;`, on a "
                        "blank line, after a comment")
    p.add_argument("--final-newline", choices=["keep", "ensure"],
                   help="end the file with exactly one line break (ensure), or leave its "
                        "ending as written (default: keep)")
    p.add_argument("--keep-blank-lines-in-statement", action="store_const", const=True,
                   dest="keep_blank_lines_in_statement",
                   help="keep a blank line written between two tokens of one statement, at "
                        "the row break where the layout put them (default: dropped)")
    p.add_argument("--keep-line-breaks", action="store_const", const=True, dest="keep_line_breaks",
                   help="keep a break you wrote between two items of a list or clause, even "
                        "where they would fit one line (default: the layout decides)")
    p.add_argument("--tsql-body-blank-lines", type=int, metavar="N",
                   help="force N blank lines between the statements of a T-SQL body "
                        "(default: one beside a multi-line statement, none between one-liners)")
    p.add_argument("--no-align-within-width", action="store_const", const=False,
                   dest="align_within_width",
                   help="pad every column to its widest row even where that pushes a row "
                        "past --width (default: a scope padding would push past the width "
                        "is not padded)")
    p.add_argument("--no-leading-comma-space", action="store_const", const=False,
                   dest="leading_comma_space",
                   help="write a leading comma against its item (`,b`) instead of followed "
                        "by a space (`, b`); the item keeps its column")
    p.add_argument("--blank-lines-between-clauses", type=int, metavar="N",
                   help="put N blank lines between the clauses of a query (default: 0)")
    p.add_argument("--semicolon-placement", choices=["inline", "own_line"],
                   help="put the `;` of a statement that spans several rows on a row of its "
                        "own (own_line), or at the end of its last row (inline, default)")
    p.add_argument("--other-off-markers", action="store_const", const=True,
                   dest="other_off_markers",
                   help="also read Redgate SQL Prompt's, sql-formatter's and sql-parser-cst's "
                        "off/on comments as `-- sqlalign: off` / `on` regions")
    p.add_argument("--body-tabs", choices=["spaces", "keep"],
                   help="a leading tab on a line of a statement kept as written in a "
                        "procedure body: spaces (default) or keep the tab")
    p.add_argument("--no-align", action="store_const", const=False, dest="align",
                   help="emit one space between tokens instead of aligning them into "
                        "columns (same line structure, no padding)")
    p.add_argument("--no-protect-templating", action="store_const", const=False,
                   dest="protect_templating",
                   help="do not mask Jinja/dbt template expressions before formatting")
    p.add_argument("--no-format-bodies", action="store_const", const=False,
                   dest="format_dollar_bodies",
                   help="leave dollar-quoted ($$) procedure and function bodies untouched")
    p.add_argument("--format-script-bodies", action="store_const", const=True,
                   dest="format_script_bodies",
                   help="also lay out Snowflake Scripting, Databricks SQL scripting and "
                        "Postgres `DO $$` bodies, as a `$$` procedure body is")
    p.add_argument("--align-targets",
                   # The valid list is derived, not typed: the typed version had
                   # drifted to seven names while the set held nine.
                   help="comma-separated alignment targets to keep. Default is every "
                        "target except the opt-in ones: table_names (pads the FROM/JOIN "
                        "keyword out to a shared table column), trailing_comments (one "
                        "column for the `--` notes of consecutive rows) and values (the "
                        "cells of VALUES rows). To add one, list the defaults and it. "
                        f"Valid: {', '.join(sorted(ALL_ALIGN_TARGETS))}")
    p.add_argument("--align-max-gap", type=int, metavar="N",
                   help="pad no row more than N spaces past where it falls; a row wider than "
                        "that sits out of the column (default: unset, pad to the widest)")
    p.add_argument("--if-layout", choices=["fit", "expanded"],
                   help="a one-line IF in a $$ body stays on one row when it fits (fit), or "
                        "is always laid out on rows (expanded) (default: fit)")
    p.add_argument("--explain-placement", choices=["own_line", "inline"],
                   help="the query after EXPLAIN starts on its own row or on the EXPLAIN "
                        "row (default: own_line)")
    p.add_argument("--body-query-placement", choices=["stepped", "inline"],
                   help="a $$ body's FOR ... IN or RETURN QUERY query starts a step under "
                        "those words or on their row (default: stepped)")
    p.add_argument("--blank-after-with", choices=["keep", "drop", "add"],
                   help="the blank line between the last CTE and its query: the house rule "
                        "(keep), none (drop), or one inside CREATE ... AS and before INSERT "
                        "too (add) (default: keep)")
    p.add_argument("--layout-style", choices=["hanging", "block"],
                   help="hang each continuation from the word that opens it (default: "
                        "hanging), or put clause contents, subqueries and CASE rows a step "
                        "in below it (block)")
    p.add_argument("--comma-position", choices=["leading", "trailing"],
                   help="where the separator comma sits in a stacked list (default: leading)")
    p.add_argument("--boolean-operator-position", choices=["leading", "trailing"],
                   help="where AND/OR sit when a predicate spans lines (default: leading)")
    p.add_argument("--operator-position", choices=["leading", "trailing"],
                   help="|| and arithmetic operators at the start of the next row (leading, the "
                        "default) or at the end of the row (trailing) when a chain wraps")
    p.add_argument("--column-list-layout", choices=["fit", "expanded"],
                   help="expanded: one column per row in an INSERT, view, CTE or key column list "
                        "(default fit: only when too long)")
    p.add_argument("--case-layout", choices=["fit", "expanded"],
                   help="expanded: each WHEN, ELSE and END of a CASE on its own row (default fit: "
                        "only when too long)")
    p.add_argument("--in-list-layout", choices=["fit", "expanded"],
                   help="expanded: one item per row in an IN list of two or more (default fit: "
                        "only when too long)")
    p.add_argument("--between-layout", choices=["fit", "expanded"],
                   help="expanded: BETWEEN's AND on its own row (default fit: only when too long)")
    p.add_argument("--boolean-layout", choices=["fit", "expanded"],
                   help="expanded: every AND and OR starts (or ends) a row (default fit: only when "
                        "too long)")
    p.add_argument("--on-placement", choices=["inline", "own_line"],
                   help="whether a JOIN ON rides the table line or drops below it")
    p.add_argument("--then-placement", choices=["inline", "own_line"],
                   help="whether a $$ body's IF / ELSIF keeps THEN on the condition's line "
                        "(default: inline) or drops it to a row of its own (1.7's form)")
    p.add_argument("--select-placement", choices=["inline", "own_line"],
                   help="whether the first select item rides the SELECT line")
    p.add_argument("--select-indent", type=int, metavar="N",
                   help="columns the select list indents under "
                        "--select-placement own_line (default: 2)")
    p.add_argument("--indent-width", type=int, metavar="N",
                   help="columns one step of indentation is: a CTE or subquery body, a "
                        "stacked list, a wrapped continuation (default: 2)")
    p.add_argument("--indent-style", choices=["spaces", "tabs"],
                   help="write indentation with spaces or tabs; a tab counts as "
                        "--indent-width columns, alignment padding stays spaces "
                        "(default: spaces)")
    p.add_argument("--body-blank-lines", type=int, metavar="N",
                   help="blank lines between the elements of a $$ body (default: 0)")
    p.add_argument("--body-indent", type=int, metavar="N",
                   help="columns a procedure body's statements sit in from BEGIN and END "
                        "(default: indent_width; 0 is 1.7's flush $$ body)")
    p.add_argument("--clause-keyword-align", choices=["left", "river"],
                   help="root clause keywords flush left, or right-aligned to a river")
    p.add_argument("--river-gutter", type=int, metavar="N",
                   help="column a river right-aligns clause keywords to (default: 6)")
    p.add_argument("--keyword-case", choices=KEYWORD_CASES,
                   help="case for keywords, built-in function names and types: upper "
                        "(default), lower, preserve (each word as it was written) or "
                        "capitalize (Select, Group By)")
    p.add_argument("--function-case", choices=NAME_CASES,
                   help="case for built-in function names: keyword follows --keyword-case "
                        "(default), or upper, lower, preserve, capitalize; your own functions "
                        "never change")
    p.add_argument("--type-case", choices=NAME_CASES,
                   help="case for built-in type names: keyword follows --keyword-case "
                        "(default), or upper, lower, preserve, capitalize; your own types never "
                        "change")
    p.add_argument("--literal-case", choices=LITERAL_CASES,
                   help="case for TRUE, FALSE and NULL: follow --keyword-case (default), or "
                        "preserve, upper, lower")
    p.add_argument("--extra-keywords", type=_words, metavar="WORD,WORD",
                   help="words of your own to case as keywords, where a statement reads one "
                        "as a bare value and never where it is a name")
    p.add_argument("--extra-functions", type=_words, metavar="NAME,NAME",
                   help="functions of your own to case as built-in ones are")
    p.add_argument("--identifier-case", choices=["preserve", "upper", "lower"],
                   help="case for unquoted names, only where the dialect folds them: lower "
                        "for postgres and redshift, upper for snowflake; refused for tsql and "
                        "databricks (default: preserve)")
    for name in REMOVED_SETTINGS:
        # Removed in 1.8, still parsed so that the failure names the sqlfluff rule.
        p.add_argument("--" + name.replace("_", "-"), nargs="?", const="", metavar="VALUE",
                       help=argparse.SUPPRESS)
    return p


def _quiet_sqlglot_fallbacks() -> None:
    """Stop sqlglot narrating its own parser fallbacks on our stderr.

    A statement sqlglot cannot model logs `'SET ROLE reporting' contains
    unsupported syntax. Falling back to parsing as a 'Command'.` -- unprefixed,
    interleaved with sqlalign's output, and about an internal detail of the
    parser. sqlalign reports the same statement itself, by name and with the
    text it passed through, so the warning is a second and worse copy of a
    message the user already gets.

    Done in the CLI rather than the library: `sqlalign.format` runs inside
    someone else's program, and silencing a dependency's logger there is not a
    formatter's business.
    """
    import logging
    logging.getLogger("sqlglot").setLevel(logging.ERROR)


def parse_line_ranges(values: list[str]) -> tuple[tuple[int, int], ...]:
    """`["3:9", "20"]` as 1-based inclusive spans.

    A bare number is the single line, so `--lines 12` is the obvious thing and
    does not have to be written `--lines 12:12`.
    """
    ranges = []
    for value in values:
        start, sep, end = value.partition(":")
        try:
            first = int(start)
            last = int(end) if sep else first
        except ValueError:
            raise ValueError(f"expected START:END, got {value!r}") from None
        if first < 1:
            raise ValueError(f"line numbers start at 1, got {value!r}")
        if last < first:
            raise ValueError(f"range ends before it starts: {value!r}")
        ranges.append((first, last))
    return tuple(ranges)


@dataclass(frozen=True)
class _Run:
    """What formatting one file depends on besides the file: plain data, so it
    crosses to a worker process."""
    overrides: dict
    dialect: str | None
    isolated: bool
    config: Path | None
    strict: bool
    line_ranges: tuple[tuple[int, int], ...] | None
    cache_dir: Path | None
    cache_secret: bytes = b""


def _dialect_for(run: _Run, path: Path) -> str:
    """The dialect for one input file: flag, then config, then postgres.

    The flag wins so a one-off run can override a committed config, which is
    the same precedence every style setting already follows.
    """
    if run.dialect is not None:
        return run.dialect
    if run.isolated:
        return DEFAULT_DIALECT
    config = run.config if run.config is not None else configfile.find_config(path)
    if config is None:
        return DEFAULT_DIALECT
    return configfile.load_dialect(config, strict=run.strict) or DEFAULT_DIALECT


def _style_for(run: _Run, path: Path) -> tuple[Style, list[str]]:
    """Settings for one input file: house defaults < config file < flags, and
    the config's warnings. Resolved per file so one invocation can span repos
    with different configs."""
    style, _source, warns = configfile.resolve(
        path, run.overrides, explicit=run.config, isolated=run.isolated,
        strict=run.strict)
    return style, [f"sqlalign: {w}" for w in warns]


class _Done(NamedTuple):
    """What one file came to, for the main process to print and act on in input
    order. A worker never prints: it hands the messages back, so a parallel run
    says what a serial one does, in the same order."""
    notes: list[str]            # stderr lines before the result, config warnings
    error: str | None           # the file could not be processed: one stderr line
    original: str = ""
    result: FormatResult | None = None
    style: Style | None = None
    dialect: str = DEFAULT_DIALECT
    config_error: bool = False  # `error` names a config, the same for every file under it
    encoding: str = "utf-8"     # the input's, which its output is written back in


def _work(run: _Run, path: Path) -> _Done:
    """Read, format and check one file. Nothing here writes or prints."""
    name = str(path)
    notes: list[str] = []
    # `main` has asked already, but a `--jobs` worker imports sqlglot for itself.
    if (why := compiledsqlglot.refusal()) is not None:
        return _Done(notes, f"sqlalign: {why}", config_error=True)
    try:
        if name == "-":
            # Read the raw buffer rather than sys.stdin, whose universal
            # newline translation would rewrite CRLF before the code below
            # gets to notice it.
            original, encoding = _decode(sys.stdin.buffer.read())
        elif _WILDCARDS & set(name) and not path.exists():
            return _Done(notes, f"sqlalign: no files match {name!r}")
        else:
            # Bytes, so no universal-newline translation: CRLF/CR bytes survive
            # into `original` and can be detected below (v1 is LF-only).
            original, encoding = _decode(path.read_bytes())
    except OSError as e:
        return _Done(notes, f"sqlalign: {e}")
    except UnicodeDecodeError as e:
        # Guessing at an encoding would mean writing the file back in a
        # different one, which is precisely the kind of change sqlalign
        # exists not to make. The file is reported and left exactly as it is.
        expected = "UTF-16" if e.encoding.startswith("utf-16") else "UTF-8"
        # UTF-32's marks: a UTF-16 file whose first character is NUL has the same bytes.
        wide = e.object.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE))
        hint = " (it may be UTF-16 or UTF-32)" if wide else ""
        return _Done(notes, f"sqlalign: {name}: not valid {expected}{hint} — left unchanged")
    if "\x00" in original:
        # UTF-16 without a byte-order mark (SSMS "Unicode") decodes as UTF-8, NULs
        # and all, and would otherwise pass for a file with odd line endings.
        what = ("looks like UTF-16"
                if encoding == "utf-8" and original.count("\x00") * 10 >= len(original)
                else "holds a NUL character")
        return _Done(notes, f"sqlalign: {name}: {what}, not {encoding[:6].upper()} text"
                            " — left unchanged")
    try:
        style, notes = _style_for(run, path)
    except configfile.ConfigError as e:   # a broken config must not be guessed past
        return _Done(notes, f"sqlalign: {e}", config_error=True)
    try:
        dialect = _dialect_for(run, path)
        if (why := identifiercase.refusal(style.identifier_case, dialect)) is not None:
            return _Done(notes, f"sqlalign: {why}", config_error=True)
        cache = (Cache(run.cache_dir, run.cache_secret) if run.cache_dir is not None
                 else None)
        entry = None
        result = None
        if cache is not None:
            entry = filecache.key(original, dialect, style, run.line_ranges, style.line_ending)
            result = cache.get(entry)
            if result is not None and not filecache.holds(original, result, dialect, style):
                result = None                       # not served: formatted afresh, and checked
        if result is None:
            result = format_sql(original, dialect, style, run.line_ranges)
            if cache is not None:
                cache.put(entry, result)
    except Exception as e:  # parse/safety failures surface as exit 2, file untouched
        return _Done(notes, f"sqlalign: {name}: {e}")
    return _Done(notes, None, original, result, style, dialect, encoding=encoding)


def _results(run: _Run, paths: list[Path], jobs: int):
    """`_work` over every path, yielded in the order given.

    With `jobs` above one the files are formatted by a pool of processes, but
    this still yields them one at a time in input order, so everything printed
    from them reads the same as a serial run.
    """
    if jobs <= 1 or len(paths) < 2 or any(str(p) == "-" for p in paths):
        for path in paths:
            yield _work(run, path)
        return
    ceiling = _available_cpus() * 2
    workers = min(jobs, len(paths), min(ceiling, 61) if sys.platform == "win32" else ceiling)
    # The initializer comes from a module that imports no sqlglot: see `command.start_worker`.
    with ProcessPoolExecutor(max_workers=workers,
                             initializer=command.start_worker) as pool:
        futures = [pool.submit(_work, run, path) for path in paths]
        try:
            for path, future in zip(paths, futures, strict=True):
                try:
                    yield future.result()
                except BrokenProcessPool:
                    yield _Done([], f"sqlalign: {path}: the worker process died")
        finally:
            for future in futures:
                future.cancel()


def _available_cpus() -> int:
    """The CPUs this process may run on: a container or a taskset can allow fewer
    than the machine has."""
    if hasattr(os, "sched_getaffinity"):
        return len(os.sched_getaffinity(0)) or 1
    if hasattr(os, "process_cpu_count"):            # 3.13+
        return os.process_cpu_count() or 1
    return os.cpu_count() or 1


def _jobs(value: str) -> int:
    """`--jobs`: a count of worker processes, or `auto` for one per CPU."""
    if value == "auto":
        return _available_cpus()
    try:
        count = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a number or 'auto', got {value!r}") from None
    if count < 1:
        raise argparse.ArgumentTypeError("must be 1 or more")
    return count


def _non_negative(value: str) -> int:
    try:
        number = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError(f"expected a whole number, got {value!r}") from None
    if number < 0:
        raise argparse.ArgumentTypeError("must be 0 or more")
    return number


def main(argv: list[str] | None = None) -> int:
    _quiet_sqlglot_fallbacks()
    p = build_parser()
    args = p.parse_args(argv)
    if (why := compiledsqlglot.refusal()) is not None:
        print(f"sqlalign: {why}", file=sys.stderr)
        return EXIT_ERROR
    if args.config is not None and args.isolated:
        # One says "use this file", the other "use no file". Letting one win
        # silently would leave a reader believing the other had applied.
        p.error("--config and --isolated cannot be used together")
    for name, message in REMOVED_SETTINGS.items():
        if getattr(args, name) is not None:
            flag = "--" + name.replace("_", "-")
            if args.no_strict_config:
                print(f"sqlalign: warning: {flag} {message}", file=sys.stderr)
            else:
                p.error(f"{flag} {message}")

    overrides = {
        "preset": args.preset,
        "width": args.width,
        "blank_lines_between_statements": args.blank_lines_between_statements,
        "align_within_width": args.align_within_width,
        "leading_comma_space": args.leading_comma_space,
        "blank_lines_between_clauses": args.blank_lines_between_clauses,
        "semicolon_placement": args.semicolon_placement,
        "other_off_markers": args.other_off_markers,
        "body_tabs": args.body_tabs,
        "max_blank_lines": args.max_blank_lines,
        "strip_trailing_whitespace": args.strip_trailing_whitespace,
        "final_newline": args.final_newline,
        "keep_blank_lines_in_statement": args.keep_blank_lines_in_statement,
        "keep_line_breaks": args.keep_line_breaks,
        "tsql_body_blank_lines": args.tsql_body_blank_lines,
        "align": args.align,
        "align_targets": args.align_targets,
        "align_max_gap": args.align_max_gap,
        "if_layout": args.if_layout,
        "explain_placement": args.explain_placement,
        "body_query_placement": args.body_query_placement,
        "blank_after_with": args.blank_after_with,
        "format_dollar_bodies": args.format_dollar_bodies,
        "format_script_bodies": args.format_script_bodies,
        "protect_templating": args.protect_templating,
        "select_placement": args.select_placement,
        "select_indent": args.select_indent,
        "indent_width": args.indent_width,
        "indent_style": args.indent_style,
        "body_blank_lines": args.body_blank_lines,
        "body_indent": args.body_indent,
        "clause_keyword_align": args.clause_keyword_align,
        "river_gutter": args.river_gutter,
        "keyword_case": args.keyword_case,
        "function_case": args.function_case,
        "type_case": args.type_case,
        "literal_case": args.literal_case,
        "extra_keywords": args.extra_keywords,
        "extra_functions": args.extra_functions,
        "identifier_case": args.identifier_case,
        "line_ending": args.line_ending,
        "comma_position": args.comma_position,
        "boolean_operator_position": args.boolean_operator_position,
        "operator_position": args.operator_position,
        "column_list_layout": args.column_list_layout,
        "case_layout": args.case_layout,
        "in_list_layout": args.in_list_layout,
        "between_layout": args.between_layout,
        "boolean_layout": args.boolean_layout,
        "on_placement": args.on_placement,
        "then_placement": args.then_placement,
        "layout_style": args.layout_style,
    }

    run = _Run(overrides, args.dialect, args.isolated, args.config,
               not args.no_strict_config, None, None)

    def dialect_for(path: Path) -> str:
        return _dialect_for(run, path)

    def style_for(path: Path) -> Style:
        style, warns = _style_for(run, path)
        for w in warns:
            print(w, file=sys.stderr)
        return style

    if args.sqlfluff_config is not None:
        if not args.lint:
            # Accepting it silently would leave a reader believing their config
            # was used, which is worse than the flag being unavailable.
            p.error("--sqlfluff-config only applies to --lint")
        if not args.sqlfluff_config.is_file():
            p.error(f"--sqlfluff-config: no such file: {args.sqlfluff_config}")

    if args.merge is not None:
        if not args.print_sqlfluff_config:
            p.error("--merge only applies to --print-sqlfluff-config")
        if not args.merge.is_file():
            p.error(f"--merge: no such file: {args.merge}")
        if args.merge.suffix == ".toml":
            p.error("--merge reads an ini-style file (.sqlfluff, setup.cfg, tox.ini); "
                    "for pyproject.toml, add the lines --print-sqlfluff-config prints "
                    "under [tool.sqlfluff.*] by hand")

    if args.init:
        # Refuses to overwrite: a config is a decision a team already made, and
        # a starter is only ever the first one.
        target = Path(".sqlalign.toml")
        if target.exists():
            print(f"sqlalign: {target} already exists — nothing written",
                  file=sys.stderr)
            return EXIT_ERROR
        try:
            starter = configfile.starter(style_for(Path(".")), args.preset, args.dialect)
        except configfile.ConfigError as e:
            # The starter shows the settings currently in effect, so it resolves
            # config like any other mode -- and fails like one: message, exit 2.
            print(f"sqlalign: {e}", file=sys.stderr)
            return EXIT_ERROR
        try:
            target.write_text(starter, encoding="utf-8")
        except OSError as e:
            print(f"sqlalign: {e}", file=sys.stderr)
            return EXIT_ERROR
        print(f"wrote {target}")
        return 0

    if args.gui:
        from sqlalign.gui import run as run_gui
        return run_gui(dialect_for(Path(".")))

    if not args.files and not (args.print_sqlfluff_config or args.show_config
                               or args.gui or args.init):
        p.error("the following arguments are required: files")

    # stdin is read once, so `-` alongside paths has no sensible reading: it
    # would either format one input twice or silently drop the others.
    if "-" in args.files and len(args.files) > 1:
        p.error("`-` reads stdin and cannot be combined with file arguments")

    line_ranges = None
    if args.lines is not None:
        try:
            line_ranges = parse_line_ranges(args.lines)
            run = dataclasses.replace(run, line_ranges=line_ranges)
        except ValueError as e:
            p.error(f"--lines: {e}")
        # One range against many files would mean "line 12 of each", which
        # nobody wants and which would silently reformat the wrong thing. A
        # directory is the same mistake spelled shorter -- it expands to every
        # .sql file under it.
        if len(args.files) != 1 or Path(args.files[0]).is_dir():
            p.error("--lines applies to a single file (or `-`)")

    if args.print_sqlfluff_config:
        # Resolved against the first file like --show-config, so the generated
        # config reflects the style that actually applies there rather than the
        # built-in defaults. With no file given, the defaults are the honest
        # answer: there is no directory to discover a config from.
        try:
            style = (configfile.resolve(
                Path(args.files[0]), overrides, explicit=args.config,
                isolated=args.isolated, strict=not args.no_strict_config)[0]
                if args.files else configfile.build_style({}, overrides))
        except configfile.ConfigError as e:
            p.error(str(e))
        dialect = dialect_for(Path(args.files[0]) if args.files else Path("."))
        if args.merge is None:
            print(sqlfluff_config(style, dialect), end="")
            return 0
        with args.merge.open(encoding="utf-8", newline="") as handle:
            merged, kept = merge_sqlfluff_config(handle.read(), style, dialect)
        for note in kept:
            print(f"sqlalign: {note}", file=sys.stderr)
        sys.stdout.write(merged)
        return 0

    if args.show_config:
        # With no file, the settings that apply in the current directory.
        subject = Path(args.files[0]) if args.files else Path(".")
        try:
            style, source, warns = configfile.resolve(
                subject, overrides, explicit=args.config,
                isolated=args.isolated, strict=not args.no_strict_config)
        except configfile.ConfigError as e:
            p.error(str(e))
        for w in warns:
            print(f"sqlalign: {w}", file=sys.stderr)
        print(f"# {source}" if source else "# built-in defaults (no config file found)")
        # Printed with the settings because it IS one, and this output is
        # documented as TOML a reader could paste back -- omitting a key would
        # make the pasted config mean something different. Kept above the style
        # block, and out of Style, because it selects the grammar rather than
        # the layout.
        print(f'dialect = "{dialect_for(subject)}"')
        print(configfile.describe(style))
        return 0

    try:
        targets = _expand(args.files, args.exclude or [], args.isolated, args.config,
                          strict=not args.no_strict_config,
                          force_exclude=args.force_exclude)
    except configfile.ConfigError as e:
        p.error(str(e))
    for name in args.files:
        if Path(name).is_dir() and not any(t == Path(name) or Path(name) in t.parents
                                           for t in targets):
            print(f"sqlalign: no .sql files found under {name}", file=sys.stderr)

    if args.lint:
        try:
            warning = version_warning()
        except LintUnavailable as e:
            print(f"sqlalign: {e}", file=sys.stderr)
            return EXIT_ERROR
        if warning:
            print(f"sqlalign: {warning}", file=sys.stderr)

    cache_dir = args.cache_dir or filecache.default_dir()
    if not args.no_cache and cache_dir is not None:
        try:
            secret = filecache.load_secret()
        except OSError as e:
            cache, refusal = None, f"no key to sign entries with: {e}"
        else:
            cache = Cache(cache_dir, secret)
            refusal = cache.refusal()
        if refusal is None:
            cache.sweep()
            run = dataclasses.replace(run, cache_dir=cache.directory, cache_secret=secret)
        else:
            print(f"sqlalign: cache not used: {refusal}", file=sys.stderr)

    seen = declined = changed = 0
    causes: dict[tuple[str, str], int] = {}
    outcomes: dict[str, int] = {}
    # The last character written to stdout, so the report never starts on the
    # end of a file's last line when that file has no final newline.
    last_out = "\n"
    # The SQL itself is on stdout under `--stdout` and for `-`, so the report goes
    # to stderr there rather than into the middle of what a pipe reads.
    sql_on_stdout = args.stdout or args.files == ["-"]

    rc = 0
    lint_jobs: list[LintJob] = []
    lint_failed = False
    config_said: set[str] = set()
    for path, done in zip(targets, _results(run, targets, args.jobs), strict=True):
        name = str(path)
        # A config speaks once, not once per file under it.
        for note in done.notes:
            if note not in config_said:
                config_said.add(note)
                print(note, file=sys.stderr)
        if done.error is not None:
            if not done.config_error or done.error not in config_said:
                config_said.add(done.error)
                print(done.error, file=sys.stderr)
            rc = EXIT_ERROR
            continue
        original, result, style = done.original, done.result, done.style
        seen += result.statements
        declined += len(result.declines)
        for d in result.declines:
            causes[(d.kind, d.reason)] = causes.get((d.kind, d.reason), 0) + 1
            if d.kind == "error":
                rc = EXIT_ERROR            # a bug in sqlalign: never a clean run
        for outcome in result.outcomes:
            outcomes[outcome] = outcomes.get(outcome, 0) + 1
        for w in result.warnings:
            print(f"sqlalign: {name}: {w}", file=sys.stderr)
        # The text comes back with the file's own line endings (or --line-ending's),
        # so a CRLF file that is already formatted compares equal and --check does
        # not report a diff on every line.
        formatted = result.text
        if args.check or args.diff:
            # Both write nothing and report through the exit code; they differ in
            # what they print. --check names the files that would change (enough
            # for CI to be actionable without burying the log in diffs); --diff
            # shows the change itself. For `-` the name printed is `-`, which is
            # what the reader passed.
            if formatted != original:
                changed += 1
                if args.diff:
                    diff = _unified_diff(name if name == "-" else path.as_posix(),
                                         original, formatted)
                    sys.stdout.write(diff)
                    last_out = diff[-1:] or last_out
                else:
                    print(f"would reformat {name}")
                    last_out = "\n"
                rc = max(rc, EXIT_CHANGES)
        # `-` has no file to rewrite, so the formatted text IS the output. Ordered
        # after --check/--diff so those still report on stdin rather than writing.
        elif args.stdout or name == "-":
            if last_out != "\n" and formatted:
                # The file before had no final newline: without a break its last
                # line and this file's first would be one line.
                sys.stdout.write("\n")
            if len(targets) == 1:
                _write_stdout(formatted, done.encoding)
            else:
                # Several files make one stream, which holds one encoding: UTF-8,
                # so a UTF-16 file's byte-order mark is left out.
                sys.stdout.write(formatted if done.encoding == "utf-8"
                                 else formatted.removeprefix(BOM))
            last_out = formatted[-1:] or last_out
        elif formatted != original:
            try:
                _write_atomically(path, formatted, done.encoding)
            except OSError as e:
                # A per-file failure is reported and skipped, like an unreadable
                # file above -- one unwritable file must not abort the run.
                print(f"sqlalign: {e}", file=sys.stderr)
                rc = EXIT_ERROR
                continue

        if args.lint:
            # Lint what would be written, so --check and --stdout report on the
            # formatted result rather than on whatever is currently on disk.
            lint_jobs.append(LintJob(path, formatted, style, done.dialect))

    if lint_jobs:
        # One sqlfluff run for all the files, after every file is formatted: its
        # start-up costs more than the linting. Findings go where the report
        # does, so `--stdout --lint` leaves stdout as the SQL alone.
        results, lint_notes = lint_many(lint_jobs, args.sqlfluff_config)
        for note in lint_notes:
            print(f"sqlalign: {note}", file=sys.stderr)
        for code, out, err in results:
            if sql_on_stdout:
                sys.stderr.write(out)
            else:
                sys.stdout.write(out)
                last_out = out[-1:] or last_out
            sys.stderr.write(err)
            if code == LINT_FAILED:
                lint_failed = True
            elif code:
                rc = max(rc, EXIT_CHANGES)

    if args.report or args.max_declines is not None:
        if sql_on_stdout:
            print(_report(seen, declined, causes, outcomes), file=sys.stderr)
        else:
            if last_out != "\n":
                print()
            print(_report(seen, declined, causes, outcomes))
    if args.max_declines is not None and declined > args.max_declines:
        print(f"sqlalign: {declined} declined, over the --max-declines limit of "
              f"{args.max_declines}", file=sys.stderr)
        if rc != EXIT_ERROR:
            rc = EXIT_DECLINES
    elif args.check and declined and args.max_declines is None and not args.quiet:
        print(f"sqlalign: {declined} statement{'s' * (declined != 1)} declined (not laid "
              "out); --check fails only on a file that would change, so add "
              "--max-declines 0 to fail on a decline too", file=sys.stderr)
    # One file named is one the reader can see the outcome of; a count is for a
    # directory or a list, and for a directory that held nothing.
    if (args.check or args.diff) and not args.quiet and len(targets) != 1:
        print(f"sqlalign: {len(targets)} file{'s' * (len(targets) != 1)} checked, "
              f"{changed} would change", file=sys.stderr)
    if lint_failed and rc != EXIT_ERROR:
        rc = EXIT_LINT_FAILED
    return rc


def _utf8_streams() -> None:
    """Write stdout as UTF-8 with no newline translation, the way files are read.

    Otherwise stdout uses the locale's encoding and, on Windows, turns every
    `\\n` into `\\r\\n`. `sqlalign -` then reads UTF-8 and writes cp1252 (any
    character cp1252 lacks raises), and an LF file comes back CRLF, so an
    editor filter rewrites every line ending. stderr keeps its line endings
    but is UTF-8 too, so a file name or message cp1252 cannot spell is escaped
    rather than raising.
    """
    # A replaced stream (an embedder's, a test's) may not be a TextIOWrapper,
    # and a closed or detached one refuses: either way it is left as it is.
    for stream, options in ((sys.stdout, {"newline": ""}),
                            (sys.stderr, {"errors": "backslashreplace"})):
        with contextlib.suppress(AttributeError, ValueError):
            stream.reconfigure(encoding="utf-8", **options)


def console() -> int:
    """The installed command. `main` stays exception-transparent for callers
    that embed it; this wrapper owns the one failure that belongs to being a
    process in a pipeline.

    `sqlalign - | head -3` closes stdout after three lines. Dying quietly is
    the pipeline contract -- every coreutils tool does -- and 141 is how a
    shell spells death-by-SIGPIPE, so scripts that check for it keep working.
    stdout is detached first, or the interpreter's exit flush raises the same
    error a second time as an ignored-exception message on stderr.
    """
    import os

    _utf8_streams()
    try:
        return main()
    except BrokenPipeError:
        # Best-effort: under a captured stdout (tests, some embedders) there is
        # no file descriptor to detach, and nothing to protect either.
        try:
            devnull = os.open(os.devnull, os.O_WRONLY)
            os.dup2(devnull, sys.stdout.fileno())
        except (OSError, ValueError):
            pass
        return 141


if __name__ == "__main__":
    sys.exit(console())
