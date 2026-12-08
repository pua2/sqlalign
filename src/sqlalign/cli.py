import argparse
import contextlib
import difflib
import errno
import os
import shutil
import sys
import tempfile
import urllib.parse
from fnmatch import fnmatch
from pathlib import Path

from sqlalign import configfile
from sqlalign.formatter import format_sql
from sqlalign.layout import UNPARSED
from sqlalign.lint import LintUnavailable, lint, version_warning
from sqlalign.sqlfluffconfig import sqlfluff_config
from sqlalign.style import (
    ALL_ALIGN_TARGETS,
    PRESETS,
    SUPPORTED_DIALECTS,
    Style,
)

DEFAULT_DIALECT = "postgres"

# The exit codes, in the order they win when several apply: 2 beats 3 beats 1.
EXIT_CHANGES = 1       # --check/--diff: a file would change; --lint: findings
EXIT_ERROR = 2         # a file could not be processed, or sqlalign hit an internal error
EXIT_DECLINES = 3      # more statements declined than --max-declines allows


def _write_atomically(path: Path, text: str) -> None:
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
        with os.fdopen(handle, "w", encoding="utf-8", newline="") as f:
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


def _expand(names, cli_excludes: list[str], isolated: bool,
            explicit_config: Path | None) -> list[Path]:
    """Turn the command-line arguments into the list of files to format.

    A directory expands to its `*.sql` files, recursively and in sorted order so
    a run is reproducible. Exclude patterns come from `--exclude` plus the
    `exclude` key of the config discovered at that directory: file selection is
    resolved per ROOT, before the per-file style resolution, because which files
    to touch cannot sensibly vary file by file.

    A file named explicitly on the command line is never excluded: asking for it
    by name is a clearer signal of intent than a pattern in a config.
    """
    out: list[Path] = []
    for name in names:
        path = Path(name)
        if not path.is_dir():
            out.append(path)
            continue
        patterns = list(cli_excludes)
        if not isolated:
            config = explicit_config or configfile.find_config(path)
            if config is not None:
                patterns += configfile.load_excludes(config)
        out.extend(f for f in sorted(path.rglob("*.sql"))
                   if not _is_excluded(f, path, patterns))
    return out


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

    Only `unsupported`, and only the top one. A parse error or an upstream
    round-trip failure is not sqlalign's to implement, and a URL per cause would
    turn a summary into a wall of links.
    """
    # Not a construct to ask for: an unparsed definition is sqlglot's gap.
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
    p.add_argument("--line-ending", choices=["auto", "lf", "crlf"], default="auto",
                   help="line endings to write: auto preserves the file's own (default)")
    # Config-file plumbing.
    p.add_argument("--config", type=Path,
                   help="use this config file instead of discovering one")
    p.add_argument("--exclude", action="append", metavar="GLOB",
                   help="skip files matching this glob when expanding a directory "
                        "(repeatable; also settable as `exclude` in a config file)")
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
    p.add_argument("--max-declines", type=int, metavar="N",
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
    p.add_argument("--no-align", action="store_const", const=False, dest="align",
                   help="emit one space between tokens instead of aligning them into "
                        "columns (same line structure, no padding)")
    p.add_argument("--no-protect-templating", action="store_const", const=False,
                   dest="protect_templating",
                   help="do not mask Jinja/dbt template expressions before formatting")
    p.add_argument("--no-format-bodies", action="store_const", const=False,
                   dest="format_dollar_bodies",
                   help="leave dollar-quoted ($$) procedure and function bodies untouched")
    p.add_argument("--align-targets",
                   # The valid list is derived, not typed: the typed version had
                   # drifted to seven names while the set held nine.
                   help="comma-separated alignment targets to keep. Default is every "
                        "target except table_names, which is opt-in because it pads "
                        "the FROM/JOIN keyword out to a shared table column. "
                        f"Valid: {', '.join(sorted(ALL_ALIGN_TARGETS))}")
    p.add_argument("--comma-position", choices=["leading", "trailing"],
                   help="where the separator comma sits in a stacked list (default: leading)")
    p.add_argument("--boolean-operator-position", choices=["leading", "trailing"],
                   help="where AND/OR sit when a predicate spans lines (default: leading)")
    p.add_argument("--on-placement", choices=["inline", "own_line"],
                   help="whether a JOIN ON rides the table line or drops below it")
    p.add_argument("--select-placement", choices=["inline", "own_line"],
                   help="whether the first select item rides the SELECT line")
    p.add_argument("--select-indent", type=int, metavar="N",
                   help="columns the select list indents under "
                        "--select-placement own_line (default: 2)")
    p.add_argument("--body-blank-lines", type=int, metavar="N",
                   help="blank lines between the elements of a $$ body (default: 1)")
    p.add_argument("--clause-keyword-align", choices=["left", "river"],
                   help="root clause keywords flush left, or right-aligned to a river")
    p.add_argument("--river-gutter", type=int, metavar="N",
                   help="column a river right-aligns clause keywords to (default: 6)")
    p.add_argument("--keyword-case", choices=["upper", "lower"],
                   help="case for keywords, built-in function names and types (default: upper)")
    p.add_argument("--neq-style", choices=["!=", "<>", "preserve"],
                   help="spelling for the not-equal operator (default: !=; preserve "
                        "keeps what each statement wrote)")
    p.add_argument("--table-alias-style", choices=["bare", "as"],
                   help="print a table alias as `t a` (bare) or `t AS a`")
    p.add_argument("--decimal-style", choices=["preserve", "NUMERIC", "DECIMAL"],
                   help="spelling for the NUMERIC/DECIMAL type (default: preserve, "
                        "as written)")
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


def main(argv: list[str] | None = None) -> int:
    _quiet_sqlglot_fallbacks()
    p = build_parser()
    args = p.parse_args(argv)

    overrides = {
        "preset": args.preset,
        "width": args.width,
        "blank_lines_between_statements": args.blank_lines_between_statements,
        "align": args.align,
        "align_targets": args.align_targets,
        "format_dollar_bodies": args.format_dollar_bodies,
        "protect_templating": args.protect_templating,
        "neq_style": args.neq_style,
        "decimal_style": args.decimal_style,
        "table_alias_style": args.table_alias_style,
        "select_placement": args.select_placement,
        "select_indent": args.select_indent,
        "body_blank_lines": args.body_blank_lines,
        "clause_keyword_align": args.clause_keyword_align,
        "river_gutter": args.river_gutter,
        "keyword_case": args.keyword_case,
        "comma_position": args.comma_position,
        "boolean_operator_position": args.boolean_operator_position,
        "on_placement": args.on_placement,
    }

    def dialect_for(path: Path) -> str:
        """The dialect for one input file: flag, then config, then postgres.

        The flag wins so a one-off run can override a committed config, which is
        the same precedence every style setting already follows.
        """
        if args.dialect is not None:
            return args.dialect
        if args.isolated:
            return DEFAULT_DIALECT
        config = args.config if args.config is not None else configfile.find_config(path)
        if config is None:
            return DEFAULT_DIALECT
        return configfile.load_dialect(
            config, strict=not args.no_strict_config) or DEFAULT_DIALECT

    def style_for(path: Path) -> Style:
        """Settings for one input file: house defaults < config file < flags.
        Resolved per file so one invocation can span repos with different
        configs."""
        style, _source, warns = configfile.resolve(
            path, overrides, explicit=args.config, isolated=args.isolated,
            strict=not args.no_strict_config)
        for w in warns:
            print(f"sqlalign: {w}", file=sys.stderr)
        return style

    if args.sqlfluff_config is not None:
        if not args.lint:
            # Accepting it silently would leave a reader believing their config
            # was used, which is worse than the flag being unavailable.
            p.error("--sqlfluff-config only applies to --lint")
        if not args.sqlfluff_config.is_file():
            p.error(f"--sqlfluff-config: no such file: {args.sqlfluff_config}")

    if args.init:
        # Refuses to overwrite: a config is a decision a team already made, and
        # a starter is only ever the first one.
        target = Path(".sqlalign.toml")
        if target.exists():
            print(f"sqlalign: {target} already exists — nothing written",
                  file=sys.stderr)
            return EXIT_ERROR
        try:
            starter = configfile.starter(style_for(Path(".")), args.preset)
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
        from sqlalign.gui import run
        return run(dialect_for(Path(".")))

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
        print(sqlfluff_config(style, dialect_for(Path("."))), end="")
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
        targets = _expand(args.files, args.exclude or [], args.isolated, args.config)
    except configfile.ConfigError as e:
        p.error(str(e))

    if args.lint:
        try:
            warning = version_warning()
        except LintUnavailable as e:
            print(f"sqlalign: {e}", file=sys.stderr)
            return EXIT_ERROR
        if warning:
            print(f"sqlalign: {warning}", file=sys.stderr)

    seen = declined = 0
    causes: dict[tuple[str, str], int] = {}
    outcomes: dict[str, int] = {}
    # The last character written to stdout, so the report never starts on the
    # end of a file's last line when that file has no final newline.
    last_out = "\n"

    rc = 0
    for path in targets:
        name = str(path)
        try:
            if name == "-":
                # Read the raw buffer rather than sys.stdin, whose universal
                # newline translation would rewrite CRLF before the code below
                # gets to notice it.
                original = sys.stdin.buffer.read().decode("utf-8")
            else:
                # newline="" disables universal-newline translation so CRLF/CR bytes
                # survive into `original` and can be detected below (v1 is LF-only).
                with path.open(encoding="utf-8", newline="") as f:
                    original = f.read()
        except OSError as e:
            print(f"sqlalign: {e}", file=sys.stderr)
            rc = EXIT_ERROR
            continue
        except UnicodeDecodeError:
            # Guessing at an encoding would mean writing the file back in a
            # different one, which is precisely the kind of change sqlalign
            # exists not to make. The file is reported and left exactly as it is.
            print(f"sqlalign: {name}: not valid UTF-8 — left unchanged",
                  file=sys.stderr)
            rc = EXIT_ERROR
            continue
        try:
            style = style_for(path)
        except configfile.ConfigError as e:   # a broken config must not be guessed past
            print(f"sqlalign: {e}", file=sys.stderr)
            rc = EXIT_ERROR
            continue
        # CRLF files are formatted normally: normalize to LF for the engine, then
        # restore the file's own ending on the way out (--line-ending overrides).
        # A LONE "\r" (classic-Mac) is not a line ending this tool models, so those
        # files still pass through untouched rather than being silently rewritten.
        source_ending = "crlf" if "\r\n" in original else "lf"
        normalized = original.replace("\r\n", "\n")
        if "\r" in normalized:
            print(f"sqlalign: {name}: lone CR line endings — passed through untouched",
                  file=sys.stderr)
            # `-` has no file for the caller to fall back to: an editor filter
            # replaces the buffer with whatever comes out, so passing through
            # must mean echoing the input, never emitting nothing.
            if args.stdout or name == "-":
                sys.stdout.write(original)
                last_out = original[-1:] or last_out
            continue
        try:
            result = format_sql(normalized, dialect_for(path), style, line_ranges)
        except Exception as e:  # parse/safety failures surface as exit 2, file untouched
            print(f"sqlalign: {name}: {e}", file=sys.stderr)
            rc = EXIT_ERROR
            continue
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
        # Restore line endings before comparing or writing, so a CRLF file that is
        # already formatted compares equal (and --check does not report a spurious
        # diff on every line) instead of differing purely by "\r".
        target_ending = source_ending if args.line_ending == "auto" else args.line_ending
        formatted = result.text.replace("\n", "\r\n") if target_ending == "crlf" else result.text
        if args.check or args.diff:
            # Both write nothing and report through the exit code; they differ in
            # what they print. --check names the files that would change (enough
            # for CI to be actionable without burying the log in diffs); --diff
            # shows the change itself. For `-` the name printed is `-`, which is
            # what the reader passed.
            if formatted != original:
                if args.diff:
                    diff = "".join(difflib.unified_diff(
                        original.splitlines(keepends=True),
                        formatted.splitlines(keepends=True),
                        fromfile=name, tofile=f"{name} (formatted)"))
                    sys.stdout.write(diff)
                    last_out = diff[-1:] or last_out
                else:
                    print(f"would reformat {name}")
                    last_out = "\n"
                rc = max(rc, EXIT_CHANGES)
        # `-` has no file to rewrite, so the formatted text IS the output. Ordered
        # after --check/--diff so those still report on stdin rather than writing.
        elif args.stdout or name == "-":
            sys.stdout.write(formatted)
            last_out = formatted[-1:] or last_out
        elif formatted != original:
            try:
                _write_atomically(path, formatted)
            except OSError as e:
                # A per-file failure is reported and skipped, like an unreadable
                # file above -- one unwritable file must not abort the run.
                print(f"sqlalign: {e}", file=sys.stderr)
                rc = EXIT_ERROR
                continue

        if args.lint:
            # Lint what would be written, so --check and --stdout report on the
            # formatted result rather than on whatever is currently on disk.
            code, out, err = lint(path, formatted, style, dialect_for(path),
                                  args.sqlfluff_config)
            sys.stdout.write(out)
            last_out = out[-1:] or last_out
            sys.stderr.write(err)
            if code:
                rc = max(rc, EXIT_CHANGES)

    if args.report or args.max_declines is not None:
        if last_out != "\n":
            print()
        print(_report(seen, declined, causes, outcomes))
    if args.max_declines is not None and declined > args.max_declines:
        print(f"sqlalign: {declined} declined, over the --max-declines limit of "
              f"{args.max_declines}", file=sys.stderr)
        if rc != EXIT_ERROR:
            rc = EXIT_DECLINES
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
