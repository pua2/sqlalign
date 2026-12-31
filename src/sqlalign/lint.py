"""`--lint`: run sqlfluff over the formatted result, in the same command.

Formatting and linting are separate jobs and this does not merge them: it just
saves running two tools over the same files. What it adds is the guarantee that
the two are not fighting: the linter never sees the layout sqlalign has just
produced as a finding, because it runs under the coexistence config
(`sqlfluffconfig.py`) unless the team has committed one of their own.

sqlfluff is an OPTIONAL dependency (`pip install 'sqlalign[lint]'`), imported
only when this runs. sqlalign's own guarantee does not depend on a linter, and
neither should its install.

Config resolution deliberately prefers the team's file. A committed `.sqlfluff`
is a decision someone made; silently overriding it with a generated one would be
the wrong kind of helpful. The generated config is the fallback for when there
is nothing to respect, and it says so on stderr the first time.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from sqlalign import bodylint, offregions
from sqlalign.sqlfluffconfig import TESTED_SQLFLUFF, sqlfluff_config

# sqlfluff config sources, in the order it searches them (walking up from the
# file). If any exists, it is the team's decision and we stay out of the way.
# `.sqlfluffignore` is not among them: it lists files to skip and sets no rule or
# dialect, so a repository with one still needs the generated config.
_CONFIG_NAMES = (".sqlfluff", "pyproject.toml", "setup.cfg", "tox.ini")

_DIALECT_LINE = re.compile(r"^\s*dialect\s*[=:]", re.MULTILINE)


class LintUnavailable(RuntimeError):
    """sqlfluff is not installed. Actionable rather than a traceback."""


def sqlfluff_version() -> str:
    try:
        import sqlfluff
    except ImportError as e:                       # pragma: no cover - env-dependent
        raise LintUnavailable(
            "--lint needs sqlfluff, which is an optional dependency. "
            "Install it with: pip install 'sqlalign[lint]'") from e
    return sqlfluff.__version__


def _parents(path: Path) -> list[Path]:
    """The directories above `path` as sqlfluff walks them: from where the file is.

    Resolved first. `../x.sql` has `.` among its unresolved parents, which is the
    working directory's config, one that sqlfluff never reads for that file.
    """
    resolved = path.resolve()
    return [resolved.parent, *resolved.parent.parents]


def discovered_config(path: Path) -> Path | None:
    """The sqlfluff config that applies to `path`, or None if there is none.

    Only `.sqlfluff` is treated as decisive on sight; the shared files
    (pyproject.toml, setup.cfg, tox.ini) count only when they actually carry a
    sqlfluff section, since almost every Python project has a pyproject.
    """
    for parent in _parents(path):
        for name in _CONFIG_NAMES:
            candidate = parent / name
            if not candidate.is_file():
                continue
            if name == ".sqlfluff":
                return candidate
            try:
                if "sqlfluff" in candidate.read_text(encoding="utf-8", errors="replace"):
                    return candidate
            except OSError:
                continue
    return None


def _declares_dialect(path: Path, explicit_config: Path | None) -> bool:
    """Whether a sqlfluff config that applies to `path` names a dialect.

    sqlfluff merges every config from the file's directory upwards, so one
    `dialect` anywhere in the chain is enough; none of them naming one makes it
    stop with "No dialect was specified".
    """
    if explicit_config is not None:
        candidates = [explicit_config]
    else:
        candidates = [parent / name for parent in _parents(path) for name in _CONFIG_NAMES]
    for candidate in candidates:
        try:
            text = candidate.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        if "sqlfluff" in text and _DIALECT_LINE.search(text):
            return True
    return False


def _sqlfluff(*args: str) -> subprocess.CompletedProcess:
    """Run sqlfluff in UTF-8 mode and read its output as UTF-8.

    The scratch files are written as UTF-8. Without UTF-8 mode a Windows child
    reads them, and prints its findings, in the locale's code page, so a
    non-ASCII name in a finding would come back garbled or not at all.
    """
    env = {**os.environ, "PYTHONUTF8": "1", "PYTHONIOENCODING": "utf-8"}
    return subprocess.run([sys.executable, "-m", "sqlfluff", *args], capture_output=True,
                          encoding="utf-8", errors="replace", env=env)


LINT_FAILED = -1
"""A sqlfluff run that did not lint: it crashed or refused its config (as against
exit 1, which is findings). The CLI turns it into its own exit code."""

# Layout rules a team's config can enable that sqlalign's output cannot satisfy under
# any preset (measured over the golden fixtures): spacing before and after tokens
# (LT01, alignment), indentation (LT02), the first select target's row (LT09) and line
# length (LT05, which a comment or a literal can exceed).
_CONTRADICTING_LAYOUT = ("LT01", "LT02", "LT05", "LT09")


@dataclass(frozen=True)
class LintJob:
    """One file's formatted text, to be linted as though it were `path`."""
    path: Path
    text: str
    style: object
    dialect: str


@dataclass
class _Prepared:
    job: LintJob
    args: tuple[str, ...]
    scratch: Path
    body_scratch: Path | None = None


def layout_warning(path: Path, explicit_config: Path | None, style, dialect: str) -> str | None:
    """A note when the team's sqlfluff config enables a layout rule that contradicts the style.

    ruff does the same for a lint rule its formatter cannot satisfy. Without it a
    team config with layout rules on reports hundreds of LT findings on sqlalign's
    output and nothing says why. None when the config is fine, or when it cannot be read.
    """
    try:
        from sqlfluff.core import FluffConfig, Linter
        config = FluffConfig.from_path(
            str(path.parent), extra_config_path=str(explicit_config) if explicit_config else None,
            overrides={"dialect": dialect})
        enabled = {rule.code for rule in Linter(config=config).get_rulepack().rules}
        position = config.get_section(["layout", "type", "comma"]).get("line_position")
    except Exception:  # a warning must never stop the lint it annotates
        return None
    # The block layout indents as LT02 asks.
    block = getattr(style, "layout_style", "hanging") == "block"
    clashing = [code for code in _CONTRADICTING_LAYOUT
                if code in enabled and not (block and code == "LT02")]
    if "LT04" in enabled and position != getattr(style, "comma_position", position):
        clashing.append("LT04")
    if not clashing:
        return None
    return (f"your sqlfluff config enables layout rules ({', '.join(clashing)}) that "
            "sqlalign's output cannot satisfy: sqlalign owns layout. Add `exclude_rules = "
            "layout` (sqlalign --print-sqlfluff-config --merge .sqlfluff prints it), "
            "see docs/guide/sqlfluff.md")


def lint(path: Path, text: str, style, dialect: str,
         explicit_config: Path | None = None) -> tuple[int, str, str]:
    """Lint `text` as though it were `path`. Returns (returncode, stdout, stderr)."""
    results, _notes = lint_many([LintJob(path, text, style, dialect)], explicit_config)
    return results[0]


def lint_many(jobs: list[LintJob], explicit_config: Path | None = None
              ) -> tuple[list[tuple[int, str, str]], list[str]]:
    """Lint every job in as few sqlfluff runs as there are distinct configs.

    A process per file costs sqlfluff's start-up each time (8 files: 3.8 s against
    0.7 s), so the files that share a config share a run. Returns one
    (returncode, stdout, stderr) per job, in order, and the notes for the run as a
    whole. The code is 0, 1 (findings) or `LINT_FAILED`.

    The text is linted rather than the file, so `--check` and `--stdout` lint
    what would be written instead of what is currently on disk. It goes into a
    temporary file beside the original so sqlfluff's own config discovery still
    walks the real directory tree.

    `explicit_config` names a sqlfluff config to use instead of that discovery --
    a team's shared file that lives outside the repository, which discovery
    cannot reach because it only ever walks upwards from the file being linted.
    """
    results: list[tuple[int, str, str] | None] = [None] * len(jobs)
    notes: list[str] = []
    warned: set[Path] = set()
    generated: dict[tuple, str] = {}
    prepared: dict[int, _Prepared] = {}
    try:
        for index, job in enumerate(jobs):
            if offregions.file_skipped(job.text, job.dialect):
                results[index] = (0, "", "")      # `-- sqlalign: skip-file`: nothing to report on
                continue
            config = (explicit_config if explicit_config is not None
                      else discovered_config(job.path))
            args = ["lint"]
            if explicit_config is not None:
                args += ["--config", str(explicit_config)]
            if config is None:
                # Nothing to respect: fall back to the config that keeps the two
                # tools from contradicting each other.
                key = (job.style, job.dialect)
                if key not in generated:
                    with tempfile.NamedTemporaryFile(
                            "w", encoding="utf-8", suffix=".sqlfluff", delete=False) as g:
                        g.write(sqlfluff_config(job.style, job.dialect))
                    generated[key] = g.name
                args += ["--config", generated[key]]
            else:
                if not _declares_dialect(job.path, explicit_config):
                    # The team's config is respected as it is; the dialect is only
                    # filled in where theirs leaves it out.
                    args += ["--dialect", job.dialect]
                if config not in warned:
                    warned.add(config)
                    warning = layout_warning(job.path, explicit_config, job.style, job.dialect)
                    if warning:
                        notes.append(f"{config}: {warning}")
            dbt = config is not None and _templater(job.path, explicit_config) == "dbt"
            prepared[index] = _Prepared(job, tuple(args), _scratch(job, "", dbt=dbt))
            if bodylint.has_bodies(job.text, job.dialect) and bodylint.body_lines(
                    job.text, job.dialect):
                prepared[index].body_scratch = _scratch(
                    job, "body-", bodylint.lint_view(job.text, job.dialect), dbt=dbt)

        groups: dict[tuple[str, ...], list[int]] = {}
        for index, item in prepared.items():
            groups.setdefault(item.args, []).append(index)
        for args, members in groups.items():
            _lint_group(list(args), [prepared[i] for i in members], members, results)
    finally:
        for item in prepared.values():
            item.scratch.unlink(missing_ok=True)
            if item.body_scratch is not None:
                item.body_scratch.unlink(missing_ok=True)
        for name in generated.values():
            Path(name).unlink(missing_ok=True)
    return [r if r is not None else (0, "", "") for r in results], notes


def _templater(path: Path, explicit_config: Path | None) -> str | None:
    """The templater sqlfluff will use for `path`, or None if it cannot be read."""
    try:
        from sqlfluff.core import FluffConfig
        return FluffConfig.from_path(
            str(path.parent),
            extra_config_path=str(explicit_config) if explicit_config else None).get("templater")
    except Exception:  # an unreadable config is sqlfluff's to report, in the run itself
        return None


def _scratch(job: LintJob, kind: str, text: str | None = None, dbt: bool = False) -> Path:
    # The dbt templater looks a file up among the project's models, and dbt skips
    # every dotfile when it reads the project, so there the scratch file must not
    # start with a dot or sqlfluff reports "not found in dbt project" and exits 0.
    prefix = f"{job.path.stem}_sqlalign_{kind}" if dbt else f".{job.path.stem}.sqlalign-{kind}"
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", newline="",
                                     dir=job.path.parent, suffix=".sql",
                                     prefix=prefix, delete=False) as f:
        f.write(job.text if text is None else text)
    return Path(f.name)


_BLOCK = re.compile(r"^== \[(.*)\] ", re.MULTILINE)


def _lint_group(args: list[str], items: list[_Prepared], members: list[int],
                results: list) -> None:
    """One sqlfluff run for `items`, the results written into `results` at `members`."""
    run = _sqlfluff(*args, *[str(i.scratch) for i in items])
    blocks = _split_report(run.stdout, [i.scratch for i in items])
    # A crash or a refused config is not a finding: exit 1 with no finding in the
    # report, or any code above 1, means sqlfluff did not lint.
    failed = run.returncode > 1 or (
        run.returncode == 1 and not any(_FINDING.search(b) for b in blocks.values()))
    # A file sqlfluff skips is not a file it found clean: dbt's templater warns and
    # exits 0 when the file is not one of the project's models.
    failed = failed or "was not found in dbt project" in run.stderr
    # A file sqlfluff could not lint is reported as a WARNING, with the exit code of
    # the other files' findings (or 0). Those files fail on their own; the rest keep
    # their findings.
    unlinted = _unlinted(run.stdout + run.stderr, items)
    if failed:
        message = run.stderr.strip() or run.stdout.strip() or "no output"
        text = f"sqlalign: sqlfluff failed (exit {run.returncode}):\n{message}\n"
        for n, index in enumerate(members):
            results[index] = (LINT_FAILED, "", text if n == 0 else "")
        return

    bodies = _lint_bodies_many(args, [i for i in items if i.body_scratch is not None])
    footer = blocks.pop(None, "")
    for n, (item, index) in enumerate(zip(items, members, strict=True)):
        job = item.job
        if item.scratch in unlinted:
            results[index] = (LINT_FAILED, "", unlinted[item.scratch])
            continue
        out = blocks.get(item.scratch, "")
        code = 1 if _FINDING.search(out) else 0
        body = bodies.get(item.scratch, [])
        if body:
            out += _render_bodies(job.path, body)
            code = 1
        # An off region is as written on purpose: no finding is reported in it.
        out, code = _without_findings(out, code, offregions.kept_lines(
            job.text, job.dialect, job.style.other_off_markers, job.style.format_script_bodies))
        if n == len(items) - 1:
            out += footer
        err = run.stderr if n == len(items) - 1 else ""

        def real(text: str, item=item, job=job) -> str:
            return text.replace(str(item.scratch), str(job.path)).replace(
                item.scratch.name, job.path.name)
        results[index] = (code, real(out), real(err))


_UNLINTED = re.compile(r"^.*(?:Unable to lint|File) (\S+)(?: due to an internal error| was not "
                       r"found in dbt project).*$", re.MULTILINE)


def _unlinted(output: str, items: list[_Prepared]) -> dict[Path, str]:
    """Scratch files sqlfluff said it could not lint, with its own words."""
    found: dict[Path, str] = {}
    for m in _UNLINTED.finditer(output):
        for item in items:
            if m.group(1) in (str(item.scratch), item.scratch.name):
                found[item.scratch] = (
                    f"sqlalign: sqlfluff could not lint {item.job.path}: "
                    + m.group(0).strip().replace(str(item.scratch), str(item.job.path)) + "\n")
    return found


def _split_report(stdout: str, scratches: list[Path]) -> dict:
    """sqlfluff's report cut into one block per file, keyed by scratch path.

    What is left over, the closing "All Finished!" line, is under the key None.
    """
    marks = list(_BLOCK.finditer(stdout))
    blocks: dict = {}
    head = stdout[:marks[0].start()] if marks else stdout
    rest = ""
    for n, mark in enumerate(marks):
        end = marks[n + 1].start() if n + 1 < len(marks) else len(stdout)
        text = stdout[mark.start():end]
        owner = next((s for s in scratches if mark.group(1) in (str(s), s.name)
                      or Path(mark.group(1)).name == s.name), None)
        if owner is None:
            rest += text
            continue
        # The closing line belongs to the report, not to the last file.
        tail = re.search(r"^All Finished.*\n?\Z", text, re.MULTILINE)
        if tail and n + 1 == len(marks):
            rest += text[tail.start():]
            text = text[:tail.start()]
        blocks[owner] = text
    blocks[None] = head + rest
    return blocks


def _lint_bodies_many(args: list[str], items: list[_Prepared]) -> dict:
    """Findings from inside `$$` bodies, per scratch file, from one run.

    The ordinary run cannot see inside a `$$` body: to its parser the whole body is
    one string literal. sqlalign locates those statements in order to format them, so
    it can lint them too: `bodylint.lint_view` is the file with the plpgsql
    scaffolding blanked and every line and column left where it was. Kept separate
    from the main run rather than merged into it: the two cover disjoint regions, so
    nothing is reported twice.
    """
    if not items:
        return {}
    result = _sqlfluff(*args, "--format", "json", *[str(i.body_scratch) for i in items])
    try:
        payload = json.loads(result.stdout or "[]")
    except json.JSONDecodeError:                # sqlfluff failed before linting
        return {}
    by_view = {i.body_scratch.resolve(): i for i in items}
    found: dict = {}
    for entry in payload:
        item = by_view.get(Path(entry.get("filepath", "")).resolve())
        if item is None:
            continue
        wanted = bodylint.body_lines(item.job.text, item.job.dialect)
        found[item.scratch] = sorted(
            (v for v in entry.get("violations", []) if v.get("start_line_no") in wanted),
            key=lambda v: (v["start_line_no"], v["start_line_pos"]))
    return found


def _render_bodies(path: Path, found: list[dict]) -> str:
    lines = [f"== [{path}] inside $$ bodies "
             "(sqlfluff cannot reach these on its own)"]
    lines += [f"L: {v['start_line_no']:>3} | P: {v['start_line_pos']:>3} | "
              f"{v['code']} | {v['description']} [{v['name']}]" for v in found]
    return "\n".join(lines) + "\n"


_FINDING = re.compile(r"L:\s*(\d+)\s*\|")


def _without_findings(out: str, code: int, lines: frozenset[int]) -> tuple[str, int]:
    """sqlfluff's report without the findings on `lines` (one wrapped over several
    lines goes whole). When none are left the file's header goes too and a run that
    failed only on those findings passes."""
    if not lines:
        return out, code
    kept: list[str] = []
    dropping = False
    for line in out.splitlines(keepends=True):
        found = _FINDING.match(line)
        if found:
            dropping = int(found.group(1)) in lines
        elif not line[:1].isspace():
            dropping = False
        if not dropping:
            kept.append(line)
    if any(_FINDING.match(line) for line in kept):
        return "".join(kept), code
    kept = [line for line in kept if not line.startswith("== [")]
    return "".join(kept), 0 if code == 1 else code


def _series(version: str) -> tuple[int, int] | None:
    """`(major, minor)` from a version string, or None if it does not parse."""
    try:
        major, minor = version.split(".")[:2]
        return int(major), int(minor)
    except ValueError:
        return None


def version_warning() -> str | None:
    """A note when the installed sqlfluff is NEWER than the release the mappings
    were checked against.

    Only the series is compared. A patch release does not add or rename a rule,
    so warning on one would fire for every user in the window between a sqlfluff
    point release and the next sqlalign — noise that says nothing about their
    config. An OLDER sqlfluff is silent too: the floor on the `lint` extra is
    what bounds that, and it is verified.

    Anything this cannot positively rule out warns, since the cost of the note
    is far below the cost of a config whose rules have quietly moved.
    """
    installed = sqlfluff_version()
    here, checked = _series(installed), _series(TESTED_SQLFLUFF)
    if here is not None and checked is not None and here <= checked:
        return None
    return (f"sqlfluff {installed} installed, coexistence config was checked "
            f"against {TESTED_SQLFLUFF} — rules may have moved")
