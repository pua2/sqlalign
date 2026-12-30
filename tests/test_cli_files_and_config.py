"""The command line, files and config (1.7 field report R27 to R33).

Every test here runs generic SQL through the real command line, or the function
behind one flag, and says what a reader of the command's output would see.
"""
import dataclasses
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from sqlalign import cli, command, configfile, filecache
from sqlalign.formatter import Decline, FormatResult, format_sql
from sqlalign.style import HOUSE

SRC = str(Path(__file__).parent.parent / "src")
CR, LF = chr(13), chr(10)
MESSY = "select a,b from t where a=1;\n"
CLEAN = "SELECT a\nFROM t;\n"
FORMATTED = b"SELECT a\n     , b\nFROM t\nWHERE a = 1;\n"


def run(args, cwd, stdin=None, env=None):
    base = {k: v for k, v in os.environ.items() if k not in ("PYTHONUTF8", "PYTHONIOENCODING")}
    return subprocess.run([sys.executable, "-m", "sqlalign", *args], capture_output=True,
                          cwd=cwd, input=stdin, env={**base, "PYTHONPATH": SRC, **(env or {})})


def tsql(args, cwd, **kw):
    return run(["--dialect", "tsql", *args], cwd, **kw)


# ── R27: --diff output that git apply takes ──

def _repo(tmp_path):
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    return tmp_path


def test_r27_the_diff_of_several_files_applies_with_git(tmp_path):
    """No final newline, CRLF, a form feed inside a literal, and a subdirectory:
    each broke a patch, and in a run of several files each ran into the next."""
    _repo(tmp_path)
    (tmp_path / "sub").mkdir()
    files = {
        "sub/a.sql": b"select a,b from t where a=1;\nselect c,d from u",
        "b.sql": b"select e,f from v where e=1;\r\nselect g from w;\r\n",
        "c.sql": b"select 'x\x0cy' as s,b from t;\n",
        "d.sql": b"select h,i from x",
    }
    for name, data in files.items():
        (tmp_path / name).write_bytes(data)
    expected = {name: tsql(["--stdout", name], tmp_path).stdout for name in files}
    r = tsql(["--diff", *files], tmp_path)
    assert r.returncode == 1, r.stderr
    patch = tmp_path / "all.patch"
    patch.write_bytes(r.stdout)
    check = subprocess.run(["git", "apply", "--check", "-p0", "all.patch"],
                           cwd=tmp_path, capture_output=True)
    assert check.returncode == 0, check.stderr
    subprocess.run(["git", "apply", "-p0", "all.patch"], cwd=tmp_path, check=True)
    for name, formatted in expected.items():
        assert (tmp_path / name).read_bytes() == formatted


def test_r27_diff_of_a_file_without_a_final_newline_ends_in_the_marker(tmp_path):
    (tmp_path / "n.sql").write_bytes(b"select a,b from t where a=1")
    out = tsql(["--diff", "n.sql"], tmp_path).stdout
    assert out.endswith(b"\n\\ No newline at end of file\n")


def test_r27_diff_names_a_path_with_forward_slashes():
    assert cli._unified_diff("sub/x.sql", "a\n", "b\n").startswith("--- sub/x.sql\n")


def test_r27_a_windows_path_is_written_with_forward_slashes(tmp_path, monkeypatch, capsys):
    from pathlib import PureWindowsPath
    (tmp_path / "x.sql").write_text(MESSY)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(cli, "_expand", lambda *a, **k: [PureWindowsPath("sub\\x.sql")])
    monkeypatch.setattr(cli, "_results", lambda run, paths, jobs: iter(
        [cli._Done([], None, MESSY, format_sql(MESSY, "postgres"), HOUSE, "postgres")]))
    cli.main(["--diff", "--no-cache", "sub\\x.sql"])
    assert "--- sub/x.sql\n" in capsys.readouterr().out


# ── R28: file and directory handling ──

def test_r28_a_directory_named_like_a_sql_file_is_skipped_without_a_message(tmp_path):
    (tmp_path / "d" / "weird.sql").mkdir(parents=True)
    (tmp_path / "d" / "ok.sql").write_bytes(b"SELECT a\nFROM t\n")
    r = tsql(["--check", "d"], tmp_path)
    assert r.returncode == 0 and b"weird" not in r.stderr


def test_r28_stdout_puts_a_break_between_files(tmp_path):
    (tmp_path / "a.sql").write_bytes(b"select a from t")
    (tmp_path / "b.sql").write_bytes(b"select b from u\n")
    out = tsql(["--stdout", "a.sql", "b.sql"], tmp_path).stdout
    assert out == b"SELECT a\nFROM t\nSELECT b\nFROM u\n"


def test_r28_utf16_without_a_bom_is_named_and_fails(tmp_path):
    (tmp_path / "u.sql").write_bytes(("select a from t" + CR + LF).encode("utf-16-le"))
    r = tsql(["--check", "u.sql"], tmp_path)
    assert r.returncode == 2 and b"UTF-16" in r.stderr and b"lone CR" not in r.stderr


def test_r28_the_file_with_nul_bytes_is_left_unchanged(tmp_path):
    raw = ("select a from t" + CR + LF).encode("utf-16-le")
    (tmp_path / "u.sql").write_bytes(raw)
    tsql(["u.sql"], tmp_path)
    assert (tmp_path / "u.sql").read_bytes() == raw


def test_r28_a_wildcard_no_shell_expanded_is_expanded(tmp_path):
    for d in ("one", "two"):
        (tmp_path / d).mkdir()
        (tmp_path / d / "q.sql").write_text(MESSY)
    (tmp_path / "other.sql").write_text(MESSY)
    r = tsql(["--check", "*/q.sql"], tmp_path)
    assert r.returncode == 1
    out = r.stdout.decode().splitlines()
    assert out == ["would reformat one/q.sql", "would reformat two/q.sql"]


def test_r28_a_wildcard_that_matches_nothing_is_an_error_naming_it(tmp_path):
    r = tsql(["--check", "nothing/*.sql"], tmp_path)
    assert r.returncode == 2 and b"no files match 'nothing/*.sql'" in r.stderr


def test_r28_python_dash_m_runs_the_command(tmp_path):
    r = subprocess.run([sys.executable, "-m", "sqlalign", "--version"], capture_output=True,
                       cwd=tmp_path, env={**os.environ, "PYTHONPATH": SRC})
    assert r.returncode == 0 and r.stdout.startswith(b"sqlalign ")


def test_r28_git_and_node_modules_are_not_walked(tmp_path):
    for d in (".git/hooks", "node_modules/pkg", "src"):
        (tmp_path / d).mkdir(parents=True)
        (tmp_path / d / "q.sql").write_text(MESSY)
    r = tsql(["--check", "."], tmp_path)
    assert r.stdout.decode().splitlines() == ["would reformat src/q.sql"]


def test_r28_a_file_inside_a_skipped_directory_can_still_be_named(tmp_path):
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules" / "q.sql").write_text(MESSY)
    assert tsql(["--check", "node_modules/q.sql"], tmp_path).returncode == 1


def test_r28_a_directory_that_loops_back_lists_each_file_once(tmp_path, monkeypatch):
    (tmp_path / "a").mkdir()
    (tmp_path / "a" / "x.sql").write_text(MESSY)
    (tmp_path / "loop").mkdir()
    (tmp_path / "loop" / "x.sql").write_text(MESSY)
    real = os.path.realpath
    # What a Windows junction does: a second name for the directory already seen.
    monkeypatch.setattr(os.path, "realpath", lambda p: real(
        tmp_path / "a" if Path(p).name == "loop" else p))
    assert [p.relative_to(tmp_path).as_posix() for p in cli._sql_files(tmp_path)] == ["a/x.sql"]


def test_r28_force_exclude_applies_the_patterns_to_named_files(tmp_path):
    (tmp_path / "vendor").mkdir()
    (tmp_path / "vendor" / "v.sql").write_text(MESSY)
    (tmp_path / "ok.sql").write_text(MESSY)
    (tmp_path / ".sqlalign.toml").write_text('dialect = "tsql"\nexclude = ["vendor/*"]\n')
    plain = run(["--check", "vendor/v.sql", "ok.sql"], tmp_path)
    forced = run(["--check", "--force-exclude", "vendor/v.sql", "ok.sql"], tmp_path)
    assert plain.stdout.decode().splitlines() == ["would reformat vendor/v.sql",
                                                  "would reformat ok.sql"]
    assert forced.stdout.decode().splitlines() == ["would reformat ok.sql"]


def test_r28_an_empty_directory_says_so(tmp_path):
    (tmp_path / "empty").mkdir()
    (tmp_path / "empty" / "notes.txt").write_text("x")
    r = tsql(["--check", "empty"], tmp_path)
    assert r.returncode == 0 and b"no .sql files found under empty" in r.stderr


# ── R29: config files ──

def test_r29_a_utf8_bom_is_dropped_from_a_config_and_from_pyproject(tmp_path):
    (tmp_path / ".sqlalign.toml").write_bytes(b"\xef\xbb\xbf" + b'width = 60\r\n')
    assert configfile.load_settings(tmp_path / ".sqlalign.toml")[0] == {"width": 60}
    (tmp_path / "pyproject.toml").write_bytes(b"\xef\xbb\xbf[tool.sqlalign]\nwidth = 70\n")
    assert configfile.find_config(tmp_path / "x.sql") == tmp_path / ".sqlalign.toml"
    (tmp_path / ".sqlalign.toml").unlink()
    assert configfile.find_config(tmp_path / "x.sql") == tmp_path / "pyproject.toml"


def test_r29_a_utf16_config_is_an_error_naming_the_encoding_not_a_traceback(tmp_path):
    (tmp_path / ".sqlalign.toml").write_bytes('dialect = "tsql"\n'.encode("utf-16"))
    (tmp_path / "q.sql").write_text(MESSY)
    r = run(["--check", "q.sql"], tmp_path)
    assert r.returncode == 2 and b"UTF-16" in r.stderr and b"Traceback" not in r.stderr


@pytest.mark.parametrize("setting", [
    'align = "no"', "protect_templating = 1", 'format_dollar_bodies = "yes"',
    'select_indent = "2"', "river_gutter = true", "body_blank_lines = 1.5",
    'blank_lines_between_statements = "1"', "width = -5", "width = true",
    "select_indent = 0", "river_gutter = 1", "body_blank_lines = -1",
])
def test_r29_a_wrong_typed_or_out_of_range_value_is_rejected_naming_the_key(tmp_path, setting):
    (tmp_path / ".sqlalign.toml").write_text('dialect = "tsql"\n' + setting + "\n")
    (tmp_path / "q.sql").write_text(MESSY)
    r = run(["--check", "q.sql"], tmp_path)
    assert r.returncode == 2
    assert setting.split(" ")[0].encode() in r.stderr


@pytest.mark.parametrize("flag", [["--width", "-5"], ["--select-indent", "0"],
                                  ["--body-blank-lines", "-1"]])
def test_r29_a_negative_flag_value_is_rejected(tmp_path, flag):
    (tmp_path / "q.sql").write_text(MESSY)
    assert tsql(["--check", *flag, "q.sql"], tmp_path).returncode == 2


def test_r29_no_strict_config_applies_when_the_argument_is_a_directory(tmp_path):
    (tmp_path / ".sqlalign.toml").write_text('dialect = "tsql"\nbogus = 1\nexclude = ["x*"]\n')
    (tmp_path / "q.sql").write_text(MESSY)
    strict = run(["--check", "."], tmp_path)
    loose = run(["--check", "--no-strict-config", "."], tmp_path)
    assert strict.returncode == 2
    assert loose.returncode == 1 and b"would reformat q.sql" in loose.stdout


def test_r29_print_sqlfluff_config_takes_the_dialect_from_the_files_own_config(tmp_path):
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / ".sqlalign.toml").write_text('dialect = "tsql"\n')
    (tmp_path / "sub" / "q.sql").write_text(MESSY)
    r = run(["--print-sqlfluff-config", "sub/q.sql"], tmp_path)
    assert b"dialect = tsql" in r.stdout


def test_r29_init_writes_the_dialect_it_was_given(tmp_path):
    r = run(["--init", "--dialect", "tsql"], tmp_path)
    assert r.returncode == 0
    text = (tmp_path / ".sqlalign.toml").read_text()
    assert '\ndialect = "tsql"\n' in text
    assert configfile.load_dialect(tmp_path / ".sqlalign.toml") == "tsql"


def test_r29_init_without_a_dialect_writes_none(tmp_path):
    run(["--init"], tmp_path)
    assert "\ndialect" not in (tmp_path / ".sqlalign.toml").read_text()


# ── R30: recursion limits ──

def test_r30_an_and_chain_of_5000_terms_formats():
    sql = "select a from t where " + " and ".join(f"c{i} = {i}" for i in range(5000)) + "\n"
    r = format_sql(sql, "tsql")
    assert not r.warnings and r.text.startswith("SELECT a\nFROM t\nWHERE")


@pytest.mark.parametrize("depth", [40, 45, 60, 200])
def test_r30_deeply_nested_parentheses_format(depth):
    sql = "select " + "(" * depth + "1" + ")" * depth + " as x from t\n"
    r = format_sql(sql, "tsql")
    assert not r.warnings and not r.declines


def test_r30_nesting_beyond_any_limit_is_declined_by_name_not_reported_as_a_bug():
    sql = "select " + "(" * 70000 + "1" + ")" * 70000 + " as x from t\n"
    r = format_sql(sql, "tsql")
    assert r.text == sql
    assert [(d.kind, d.reason) for d in r.declines] == [("unsupported", "nesting too deep")]
    assert not any("internal" in w for w in r.warnings)


def test_r30_the_recursion_limit_is_put_back():
    before = sys.getrecursionlimit()
    format_sql("select " + "(" * 200 + "1" + ")" * 200 + " from t\n", "tsql")
    assert sys.getrecursionlimit() == before


# ── R33: smaller items ──

def test_r33_a_negative_max_declines_is_rejected(tmp_path):
    (tmp_path / "q.sql").write_text(MESSY)
    r = tsql(["--check", "--max-declines", "-1", "q.sql"], tmp_path)
    assert r.returncode == 2 and b"must be 0 or more" in r.stderr


def test_r33_config_and_isolated_are_refused_together(tmp_path):
    (tmp_path / "c.toml").write_text("")
    (tmp_path / "q.sql").write_text(MESSY)
    r = tsql(["--check", "--config", "c.toml", "--isolated", "q.sql"], tmp_path)
    assert r.returncode == 2 and b"cannot be used together" in r.stderr


def test_r33_check_says_how_many_files_it_checked(tmp_path):
    (tmp_path / "a.sql").write_text(CLEAN)
    (tmp_path / "b.sql").write_text(MESSY)
    r = tsql(["--check", "."], tmp_path)
    assert r.stderr.decode().splitlines()[-1] == "sqlalign: 2 files checked, 1 would change"


def test_r33_quiet_prints_no_summary(tmp_path):
    (tmp_path / "a.sql").write_text(MESSY)
    (tmp_path / "b.sql").write_text(MESSY)
    r = tsql(["--check", "--quiet", "a.sql", "b.sql"], tmp_path)
    assert r.stderr == b"" and r.stdout == b"would reformat a.sql\nwould reformat b.sql\n"
    assert b"2 files checked" in tsql(["--check", "a.sql", "b.sql"], tmp_path).stderr


def test_r33_one_named_file_gets_no_count(tmp_path):
    (tmp_path / "a.sql").write_text(MESSY)
    assert tsql(["--check", "a.sql"], tmp_path).stderr == b""


def test_r33_a_write_run_prints_nothing(tmp_path):
    (tmp_path / "a.sql").write_text(MESSY)
    r = tsql(["a.sql"], tmp_path)
    assert r.stderr == b"" and r.stdout == b""


def test_r33_the_result_types_are_typed():
    assert FormatResult.__annotations__["text"] is str
    assert set(Decline.__annotations__) == {"kind", "reason"}
    assert FormatResult("x", []).statements == 0


def test_r33_lint_is_given_the_dialect_when_the_repo_has_only_a_sqlfluffignore(tmp_path):
    pytest.importorskip("sqlfluff")
    (tmp_path / ".sqlfluffignore").write_text("ignored/\n")
    (tmp_path / "q.sql").write_text(CLEAN)
    r = tsql(["--check", "--lint", "q.sql"], tmp_path)
    assert b"No dialect was specified" not in r.stderr + r.stdout


def test_r33_lint_is_given_the_dialect_when_the_sqlfluff_config_has_none(tmp_path):
    pytest.importorskip("sqlfluff")
    (tmp_path / ".sqlfluff").write_text("[sqlfluff]\nexclude_rules = layout\n")
    (tmp_path / "q.sql").write_text(CLEAN)
    r = tsql(["--check", "--lint", "q.sql"], tmp_path)
    assert b"No dialect was specified" not in r.stderr + r.stdout


def test_r33_a_sqlfluff_dialect_of_the_teams_own_is_left_alone(tmp_path):
    from sqlalign import lint
    (tmp_path / ".sqlfluff").write_text("[sqlfluff]\ndialect = ansi\n")
    assert lint._declares_dialect(tmp_path / "q.sql", None)
    (tmp_path / ".sqlfluff").write_text("[sqlfluff]\nexclude_rules = layout\n")
    assert not lint._declares_dialect(tmp_path / "q.sql", None)


def _action_scripts():
    import yaml
    text = (Path(__file__).parent.parent / "action.yml").read_text()
    steps = yaml.safe_load(text)["runs"]["steps"]
    return {s["name"]: s["run"] for s in steps if "run" in s}


def _run_action(tmp_path, step, env):
    """The action's own shell, with `python` and `sqlalign` replaced by stubs
    that write down what they were given."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(exist_ok=True)
    log = tmp_path / "calls.txt"
    for name in ("python", "sqlalign"):
        stub = bin_dir / name
        stub.write_text(f'#!/bin/bash\nprintf \'%s|\' "{name}" "$@" >> "{log}"\necho >> "{log}"\n')
        stub.chmod(0o755)
    script = tmp_path / "step.sh"
    script.write_text(_action_scripts()[step])
    subprocess.run(["bash", str(script)], check=True, cwd=tmp_path,
                   env={"PATH": f"{bin_dir}:{os.environ['PATH']}", **env})
    return [line.split("|")[:-1] for line in log.read_text().splitlines()]


needs_bash = pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")


@needs_bash
@pytest.mark.parametrize("ref, version, spec", [
    ("v1.7.0", "", "sqlalign==1.7.0"),
    ("v1", "", "sqlalign"),
    ("main", "", "sqlalign"),
    ("", "", "sqlalign"),
    ("v1.7.0", "1.6.0", "sqlalign==1.6.0"),
])
def test_r33_the_action_installs_the_release_it_is_pinned_to(tmp_path, ref, version, spec):
    calls = _run_action(tmp_path, "Install sqlalign",
                        {"VERSION": version, "ACTION_REF": ref, "ARGS": "--check"})
    assert calls[0][-1] == spec


@needs_bash
def test_r33_the_action_installs_the_lint_extra_for_lint(tmp_path):
    calls = _run_action(tmp_path, "Install sqlalign",
                        {"VERSION": "", "ACTION_REF": "", "ARGS": "--check --lint"})
    assert calls[0][-1] == "sqlalign[lint]"


@needs_bash
@pytest.mark.parametrize("paths, expected", [
    (".", ["."]),
    ("src tests", ["src", "tests"]),
    ("my queries\nother dir/\n", ["my queries", "other dir/"]),
    ("with space\n", ["with space"]),
])
def test_r33_the_action_passes_paths_with_spaces_whole(tmp_path, paths, expected):
    env = {"ARGS": "--check --dialect tsql", "PATHS": paths}
    calls = _run_action(tmp_path, "Run sqlalign", env)
    assert calls == [["sqlalign", "--check", "--dialect", "tsql", *expected]]


def test_r33_the_precommit_hooks_header_names_the_release_and_the_dialect():
    hooks = (Path(__file__).parent.parent / ".pre-commit-hooks.yaml").read_text()
    assert "rev: v1.1.0" not in hooks and "--dialect" in hooks


def test_r33_cli_reference_lists_every_flag_and_preset():
    page = (Path(__file__).parent.parent / "docs" / "guide" / "cli.md").read_text()
    flags = [o for a in cli.build_parser()._actions for o in a.option_strings]
    assert not [f for f in flags if f"`{f}" not in page]
    from sqlalign.style import PRESETS
    assert not [p for p in PRESETS if f"| `{p}` |" not in page]


# ── N10, N11a: what --check says, and where --report goes ──

def test_n10_check_names_the_flag_that_fails_on_a_declined_statement(tmp_path):
    (tmp_path / "bad.sql").write_text("select from where\n")
    r = tsql(["--check", "bad.sql"], tmp_path)
    assert r.returncode == 0
    assert b"--max-declines 0" in r.stderr
    assert b"--max-declines 0" not in tsql(["--check", "--quiet", "bad.sql"], tmp_path).stderr


def test_n10_no_hint_when_nothing_declined_or_the_gate_is_set(tmp_path):
    (tmp_path / "ok.sql").write_text(CLEAN)
    (tmp_path / "bad.sql").write_text("select from where\n")
    assert b"--max-declines" not in tsql(["--check", "ok.sql"], tmp_path).stderr
    gated = tsql(["--check", "--max-declines", "0", "bad.sql"], tmp_path)
    assert gated.returncode == 3 and gated.stderr.count(b"max-declines") == 1


def test_n11a_report_goes_to_stderr_with_stdout_and_for_stdin(tmp_path):
    (tmp_path / "ok.sql").write_text(MESSY)
    one = tsql(["--stdout", "--report", "ok.sql"], tmp_path)
    assert one.stdout == FORMATTED and b"statements" in one.stderr
    piped = tsql(["--report", "-"], tmp_path, stdin=MESSY.encode())
    assert piped.stdout == FORMATTED and b"statements" in piped.stderr


def test_n11a_report_stays_on_stdout_when_no_sql_is(tmp_path):
    (tmp_path / "ok.sql").write_text(MESSY)
    r = tsql(["--check", "--report", "ok.sql"], tmp_path)
    assert b"statements" in r.stdout


# ── R32: --jobs and the cache ──

def _tree(root):
    root.mkdir()
    (root / "sub").mkdir()
    files = {
        "a.sql": MESSY,
        "b.sql": CLEAN,
        "sub/c.sql": "select from where\n",                    # declined
        "sub/d.sql": "select x,y from t\nGO\nselect z from u\n",
        "e.sql": "select 1;\n" * 3,
        "f.sql": "SELECT a,\n  b FROM t WHERE a = 1 AND b = 2;\n",
        "g.sql": "-- sqlalign: skip\nselect a,b from t;\n",
        "h.sql": "select a from t where " + " and ".join(f"c{i}=1" for i in range(40)) + "\n",
    }
    for name, text in files.items():
        (root / name).write_text(text)
    (root / "bad_utf8.sql").write_bytes(b"select '\xff'\n")
    (root / "u16.sql").write_bytes("select a from t\n".encode("utf-16-le"))
    (root / "empty.sql").write_text("")
    (root / "broken.toml").write_text("[")
    return root


@pytest.mark.parametrize("mode", [["--check"], ["--diff"], ["--stdout"], ["--check", "--report"],
                                  ["--check", "--max-declines", "0"], []])
def test_r32_jobs_output_is_the_serial_output_byte_for_byte(tmp_path, mode):
    serial_tree = _tree(tmp_path / "serial")
    pool_tree = _tree(tmp_path / "pool")
    args = ["--dialect", "tsql", *mode, "--no-cache", "."]
    a = run(args, serial_tree)
    b = run(["--jobs", "4", *args], pool_tree)
    assert (a.returncode, a.stdout, a.stderr) == (b.returncode, b.stdout, b.stderr)
    assert a.returncode != 0 and a.stderr          # the tree does exercise messages
    if not mode or mode == ["--stdout"]:
        for path in serial_tree.rglob("*"):
            if path.is_file():
                assert path.read_bytes() == (pool_tree / path.relative_to(serial_tree)).read_bytes()


def test_r32_jobs_keep_the_messages_of_a_missing_file_and_a_config_error(tmp_path):
    tree = _tree(tmp_path / "t")
    (tree / "cfg").mkdir()
    (tree / "cfg" / ".sqlalign.toml").write_text("bogus = 1\n")
    (tree / "cfg" / "q.sql").write_text(MESSY)
    args = ["--dialect", "tsql", "--check", "--no-cache", "a.sql", "nope.sql", "cfg/q.sql",
            "sub/c.sql", "b.sql"]
    a, b = run(args, tree), run(["-j", "3", *args], tree)
    assert (a.returncode, a.stdout, a.stderr) == (b.returncode, b.stdout, b.stderr)
    assert a.returncode == 2 and b"nope.sql" in a.stderr and b"bogus" in a.stderr


@pytest.mark.parametrize("value", ["0", "-1", "many"])
def test_r32_jobs_must_be_a_positive_count_or_auto(tmp_path, value):
    (tmp_path / "q.sql").write_text(MESSY)
    assert tsql(["--check", "--jobs", value, "q.sql"], tmp_path).returncode == 2


def test_r32_jobs_auto_runs(tmp_path):
    for i in range(3):
        (tmp_path / f"q{i}.sql").write_text(MESSY)
    r = tsql(["--check", "--jobs", "auto", "--no-cache", "."], tmp_path)
    assert r.returncode == 1 and r.stdout.count(b"would reformat") == 3


def test_r32_jobs_write_every_file(tmp_path):
    for i in range(6):
        (tmp_path / f"q{i}.sql").write_text(MESSY)
    assert tsql(["-j", "3", "--no-cache", "."], tmp_path).returncode == 0
    assert all((tmp_path / f"q{i}.sql").read_text().startswith("SELECT a\n") for i in range(6))


# the cache

def _cache(directory):
    return filecache.Cache(directory, b"test-secret-" + b"x" * 32)


def _style_and_key(**changes):
    style = dataclasses.replace(HOUSE, **changes)
    return filecache.key(MESSY, "tsql", style, None, "auto")


def test_r32_the_key_changes_with_every_input_it_depends_on(monkeypatch):
    base = filecache.key(MESSY, "tsql", HOUSE, None, "auto")
    assert filecache.key(MESSY, "tsql", HOUSE, None, "auto") == base
    assert filecache.key(MESSY + " ", "tsql", HOUSE, None, "auto") != base
    assert filecache.key(MESSY, "postgres", HOUSE, None, "auto") != base
    assert filecache.key(MESSY, "tsql", HOUSE, ((1, 2),), "auto") != base
    assert filecache.key(MESSY, "tsql", HOUSE, None, "crlf") != base
    assert _style_and_key(comma_position="trailing") != base
    assert _style_and_key(align=False) != base
    assert _style_and_key(align_targets=frozenset({"aliases"})) != base
    import sqlglot
    monkeypatch.setattr(sqlglot, "__version__", "0.0.1")
    filecache._code_fingerprint.cache_clear()
    assert filecache.key(MESSY, "tsql", HOUSE, None, "auto") != base
    monkeypatch.undo()
    filecache._code_fingerprint.cache_clear()
    from importlib import metadata
    real = metadata.version
    monkeypatch.setattr(metadata, "version",
                        lambda name: "9.9.9" if name == "sqlalign" else real(name))
    assert filecache.key(MESSY, "tsql", HOUSE, None, "auto") != base
    filecache._code_fingerprint.cache_clear()


def test_r32_the_key_does_not_depend_on_set_order():
    names = ["aliases", "operators", "case_results"]
    a = dataclasses.replace(HOUSE, align_targets=frozenset(names))
    b = dataclasses.replace(HOUSE, align_targets=frozenset(reversed(names)))
    assert (filecache.key(MESSY, "tsql", a, None, "auto")
            == filecache.key(MESSY, "tsql", b, None, "auto"))


def _count_formats(monkeypatch):
    calls = []
    real = cli.format_sql

    def counting(*args, **kwargs):
        calls.append(1)
        return real(*args, **kwargs)

    monkeypatch.setattr(cli, "format_sql", counting)
    return calls


def test_r32_a_second_run_is_answered_from_the_cache_with_the_same_output(
        tmp_path, monkeypatch, capsys):
    work = tmp_path / "work"
    work.mkdir()
    (work / "q.sql").write_text("select a,b from t where a=1;\nselect from where\n")
    cache = tmp_path / "cache"
    calls = _count_formats(monkeypatch)
    args = ["--dialect", "tsql", "--check", "--report", "--cache-dir", str(cache),
            str(work / "q.sql")]
    first = (cli.main(args), capsys.readouterr())
    second = (cli.main(args), capsys.readouterr())
    assert len(calls) == 1
    assert first == second and "declined" in first[1].out and first[1].err
    cli.main([*args[:-1], "--width", "40", args[-1]])
    assert len(calls) == 2             # another setting is another entry


def test_r32_changed_input_is_formatted_again(tmp_path, monkeypatch):
    f = tmp_path / "q.sql"
    f.write_text(MESSY)
    calls = _count_formats(monkeypatch)
    args = ["--dialect", "tsql", "--check", "--quiet", "--cache-dir", str(tmp_path / "c"), str(f)]
    cli.main(args)
    f.write_text("select z from t\n")
    cli.main(args)
    cli.main(args)
    assert len(calls) == 2


def test_r32_no_cache_reads_and_writes_nothing(tmp_path, monkeypatch):
    f = tmp_path / "q.sql"
    f.write_text(MESSY)
    calls = _count_formats(monkeypatch)
    args = ["--dialect", "tsql", "--check", "--quiet", "--no-cache", "--cache-dir",
            str(tmp_path / "c"), str(f)]
    cli.main(args)
    cli.main(args)
    assert len(calls) == 2 and not (tmp_path / "c").exists()


def test_r32_the_default_cache_is_outside_the_working_tree(tmp_path, monkeypatch):
    monkeypatch.delenv("SQLALIGN_CACHE_DIR")
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "home" / ".cache"))
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "home" / "local"))
    work = tmp_path / "work"
    work.mkdir()
    (work / "q.sql").write_text(MESSY)
    monkeypatch.chdir(work)
    cli.main(["--dialect", "tsql", "--check", "--quiet", "q.sql"])
    assert sorted(p.name for p in work.iterdir()) == ["q.sql"]
    assert (tmp_path / "home").is_dir()
    assert filecache.default_dir().is_relative_to(tmp_path / "home")


def test_r32_the_cache_directory_comes_from_the_environment(tmp_path, monkeypatch):
    monkeypatch.setenv("SQLALIGN_CACHE_DIR", str(tmp_path / "env"))
    assert filecache.default_dir() == tmp_path / "env"


def test_r32_deleting_the_cache_changes_nothing_and_a_damaged_entry_is_a_miss(
        tmp_path, monkeypatch):
    f = tmp_path / "q.sql"
    f.write_text(MESSY)
    cache = tmp_path / "c"
    args = ["--dialect", "tsql", "--check", "--quiet", "--cache-dir", str(cache), str(f)]
    calls = _count_formats(monkeypatch)
    cli.main(args)
    entries = list(cache.rglob("*.json"))
    assert len(entries) == 1
    entries[0].write_text("{not json")
    assert cli.main(args) == 1 and len(calls) == 2
    shutil.rmtree(cache)
    assert cli.main(args) == 1 and len(calls) == 3


def test_r32_an_unwritable_cache_does_not_break_the_run(tmp_path):
    f = tmp_path / "q.sql"
    f.write_text(MESSY)
    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the directory should be")
    r = tsql(["--check", "--quiet", "--cache-dir", str(blocker / "c"), "q.sql"], tmp_path)
    assert r.returncode == 1 and r.stderr.count(b"cache not used") == 1


def test_r32_a_bug_in_sqlalign_is_not_remembered(tmp_path):
    cache = _cache(tmp_path)
    broken = FormatResult("x", ["w"], 1, (Decline("error", "KeyError"),))
    fine = FormatResult("x", ["w"], 1, (Decline("parse", "parse error"),), ("formatted",))
    cache.put("aa" + "0" * 62, broken)
    cache.put("bb" + "0" * 62, fine)
    assert cache.get("aa" + "0" * 62) is None
    assert cache.get("bb" + "0" * 62) == fine


def test_r32_old_entries_are_swept_once_a_day(tmp_path):
    cache = _cache(tmp_path)
    assert cache.refusal() is None
    cache.put("aa" + "0" * 62, FormatResult("x", []))
    cache.put("bb" + "0" * 62, FormatResult("y", []))
    old = cache._path("aa" + "0" * 62)
    stamp = old.stat().st_mtime - 40 * 24 * 3600
    os.utime(old, (stamp, stamp))
    cache.sweep()
    assert cache.get("aa" + "0" * 62) is None and cache.get("bb" + "0" * 62) is not None
    os.utime(cache._path("bb" + "0" * 62), (stamp, stamp))
    cache.sweep()                       # swept a moment ago: not again today
    assert cache._path("bb" + "0" * 62).exists()


def test_r32_a_cache_entry_is_plain_json_not_pickle(tmp_path):
    cache = _cache(tmp_path)
    cache.put("cc" + "0" * 62, FormatResult("x", ["w"], 2, (Decline("parse", "p"),), ("cased",)))
    data = json.loads(cache._path("cc" + "0" * 62).read_text())
    assert data["declines"] == [["parse", "p"]] and data["outcomes"] == ["cased"]


def test_r32_jobs_and_the_cache_agree(tmp_path):
    cold = _tree(tmp_path / "cold")
    cache = tmp_path / "cache"
    args = ["--dialect", "tsql", "--check", "--cache-dir", str(cache), "."]
    first = run(args, cold)
    second = run(["--jobs", "3", *args], cold)
    third = run(args, cold)
    assert first.returncode == second.returncode == third.returncode
    assert first.stdout == second.stdout == third.stdout
    assert first.stderr == second.stderr == third.stderr
    assert list(cache.rglob("*.json"))


# the cache is not trusted further than the directory it sits in

OTHER_KEY = b"someone else's key " * 3


def _planted(tmp_path, text, **fields):
    """A cache entry for MESSY as `tsql` that says `text` is what it formats to."""
    cache = filecache.Cache(tmp_path / "c", OTHER_KEY)
    assert cache.refusal() is None
    entry = filecache.key(MESSY, "tsql", HOUSE, None, "auto")
    cache.put(entry, FormatResult(text, []))
    path = cache._path(entry)
    if fields:
        data = json.loads(path.read_text())
        data.update(fields)
        path.write_text(json.dumps(data))
    return path


def test_sec_a_planted_output_is_not_written_and_the_entry_is_deleted(tmp_path):
    entry = _planted(tmp_path, "DROP TABLE t;\n")
    (tmp_path / "q.sql").write_text(MESSY)
    r = tsql(["--stdout", "--cache-dir", str(tmp_path / "c"), "q.sql"], tmp_path)
    assert r.stdout == b"SELECT a\n     , b\nFROM t\nWHERE a = 1;\n"
    assert json.loads(entry.read_text())["text"] == r.stdout.decode()   # replaced by the real one


def test_sec_a_a_plausible_planted_change_to_a_literal_is_caught(tmp_path):
    src = "select 'x' as s from t\n"
    cache = filecache.Cache(tmp_path / "c", OTHER_KEY)
    cache.refusal()
    cache.put(filecache.key(src, "tsql", HOUSE, None, "auto"),
              FormatResult("SELECT 'y' AS s\nFROM t\n", []))
    (tmp_path / "q.sql").write_text(src)
    out = tsql(["--stdout", "--cache-dir", str(tmp_path / "c"), "q.sql"], tmp_path).stdout
    assert b"'x'" in out and b"'y'" not in out


@pytest.mark.parametrize("damage", ["{not json", '{"text": 5}', "[]", '{"text": "x"}'])
def test_sec_a_damaged_entries_are_misses_and_are_removed(tmp_path, damage):
    entry = _planted(tmp_path, "x")
    entry.write_text(damage)
    key = entry.parent.name + entry.stem
    cache = _cache(tmp_path / "c")
    assert cache.get(key) is None and not entry.exists()


def test_sec_a_a_sound_entry_is_still_a_hit(tmp_path, monkeypatch):
    (tmp_path / "q.sql").write_text(MESSY)
    args = ["--dialect", "tsql", "--check", "--quiet", "--cache-dir", str(tmp_path / "c"),
            str(tmp_path / "q.sql")]
    cli.main(args)
    calls = _count_formats(monkeypatch)
    cli.main(args)
    assert not calls


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_sec_a_a_directory_others_can_write_is_not_used(tmp_path):
    shared = tmp_path / "shared"
    shared.mkdir()
    shared.chmod(0o777)
    (tmp_path / "q.sql").write_text(MESSY)
    r = tsql(["--check", "--cache-dir", str(shared), "q.sql"], tmp_path)
    assert r.returncode == 1 and r.stderr.count(b"cache not used") == 1
    assert b"writable by group or others" in r.stderr and not list(shared.iterdir())


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_sec_a_the_cache_directory_is_created_private_and_marked(tmp_path):
    (tmp_path / "q.sql").write_text(MESSY)
    tsql(["--check", "--cache-dir", str(tmp_path / "new" / "c"), "q.sql"], tmp_path)
    made = tmp_path / "new" / "c"
    assert made.stat().st_mode & 0o777 == 0o700
    tag = (made / "CACHEDIR.TAG").read_text()
    assert tag.startswith("Signature: 8a477f597d28d172789f06886806bc55")
    assert all(p.stat().st_mode & 0o777 == 0o700 for p in made.iterdir() if p.is_dir())


def _old(path):
    stamp = path.stat().st_mtime - 90 * 24 * 3600
    os.utime(path, (stamp, stamp))


def test_sec_b_a_folder_that_is_not_a_cache_is_never_swept(tmp_path):
    folder = tmp_path / "mine"
    (folder / "ab").mkdir(parents=True)
    notes = folder / "ab" / "notes.txt"
    lookalike = folder / "ab" / ("0" * 62 + ".json")
    for f in (notes, lookalike):
        f.write_text("mine")
        _old(f)
    (tmp_path / "q.sql").write_text(MESSY)
    tsql(["--check", "--cache-dir", str(folder), "q.sql"], tmp_path)
    assert notes.read_text() == "mine" and lookalike.read_text() == "mine"


def test_sec_b_a_marked_cache_sweeps_only_what_it_wrote(tmp_path):
    cache = _cache(tmp_path / "c")
    assert cache.refusal() is None
    old_entry = "ab" + "1" * 62
    cache.put(old_entry, FormatResult("x", []))
    cache.put("cd" + "2" * 62, FormatResult("y", []))
    stray = tmp_path / "c" / "ab" / "notes.txt"
    stray.write_text("keep")
    top = tmp_path / "c" / "notes.txt"
    top.write_text("keep")
    leftover = tmp_path / "c" / "ab" / "tmpab12cd34.tmp"
    leftover.write_text("")
    for f in (cache._path(old_entry), stray, top, leftover):
        _old(f)
    cache.sweep()
    assert not cache._path(old_entry).exists() and not leftover.exists()
    assert stray.exists() and top.exists() and cache.get("cd" + "2" * 62) is not None


# review round: an entry is believed only when it carries a valid signature

def _plant(tmp_path, src, planted, how, dialect="tsql", lines=None):
    """Put `planted` in the cache as what `src` formats to, either signed with
    another key ("nokey") or signed by this user for different text, then edited
    ("forged")."""
    cache = _cache(tmp_path / "c") if how == "forged" else filecache.Cache(
        tmp_path / "c", OTHER_KEY)
    assert cache.refusal() is None
    entry = filecache.key(src, dialect, HOUSE, lines, "auto")
    cache.put(entry, FormatResult(planted if how == "nokey" else src, []))
    if how == "forged":
        path = cache._path(entry)
        data = json.loads(path.read_text())
        data["text"] = planted
        path.write_text(json.dumps(data))
    return entry


@pytest.mark.parametrize("how", ["nokey", "forged"])
@pytest.mark.parametrize("original, planted", [
    ("DELETE FROM t\nWHERE x = 1;\n", "DELETE FROM t;\nWHERE x = 1;\n"),
    ("select a from t\nGO\nselect b from u\n", "SELECT a\nFROM t\nSELECT b\nFROM u\n"),
    ("create procedure dbo.p as begin\nselect a from t\nselect b from u\nend\n",
     "CREATE PROCEDURE dbo.p AS\nBEGIN\n  SELECT a\n  FROM t;\n  SELECT b\n  FROM u\nEND\n"),
    ("select 'a\r\nb' as s from t\r\n", "SELECT 'a\nb' AS s\r\nFROM t\r\n"),
    ("\ufeffselect a from t\n", "SELECT a\nFROM t\n"),
    ("select a, -- about a\n b from t\n", "SELECT b -- about a\nFROM t\n"),
])
def test_rev_a_a_planted_entry_without_the_key_is_a_miss(tmp_path, original, planted, how):
    _plant(tmp_path, original, planted, how)
    (tmp_path / "q.sql").write_bytes(original.encode("utf-8"))
    out = tsql(["--stdout", "--cache-dir", str(tmp_path / "c"), "q.sql"], tmp_path).stdout
    assert out == format_sql(original, "tsql").text.encode("utf-8")
    assert out != planted.encode("utf-8")


@pytest.mark.parametrize("how", ["nokey", "forged"])
def test_rev_a_a_planted_entry_outside_the_lines_is_a_miss(tmp_path, how):
    src = "select a,b from t;\nselect c,d from u;\n"
    _plant(tmp_path, src, "select a,b from t;\nselect c from u;\n", how, lines=((1, 1),))
    (tmp_path / "q.sql").write_text(src)
    r = tsql(["--stdout", "--lines", "1:1", "--cache-dir", str(tmp_path / "c"), "q.sql"],
             tmp_path)
    assert b"select c,d from u" in r.stdout


def test_rev_a_the_signature_covers_every_field_and_the_key(tmp_path):
    cache = _cache(tmp_path / "c")
    cache.refusal()
    key = "ab" + "5" * 62
    cache.put(key, FormatResult("x", ["w"], 1, (Decline("unsupported", "r"),), ("formatted",)))
    path = cache._path(key)
    assert cache.get(key) is not None
    original = json.loads(path.read_text())
    for field, value in [("text", "y"), ("warnings", []), ("statements", 2),
                         ("declines", []), ("outcomes", ["cased"])]:
        cache.put(key, FormatResult("x", ["w"], 1, (Decline("unsupported", "r"),),
                                    ("formatted",)))
        path.write_text(json.dumps({**original, field: value}))
        assert cache.get(key) is None, field
    cache.put(key, FormatResult("x", [], 1))
    moved = "cd" + "6" * 62
    cache._path(moved).parent.mkdir(exist_ok=True)
    cache._path(key).rename(cache._path(moved))
    assert cache.get(moved) is None


def test_rev_b_an_unsigned_entry_is_a_miss_and_cannot_pass_a_check(tmp_path):
    src = "select a,b from t where a=1;\nselect from where\n"
    (tmp_path / "q.sql").write_text(src)
    cache = _cache(tmp_path / "c")
    assert cache.refusal() is None
    entry = filecache.key(src, "tsql", HOUSE, None, "auto")
    path = cache._path(entry)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Text equal to the input, no declines, no signature.
    path.write_text(json.dumps({"text": src, "warnings": [], "statements": 2,
                                "declines": [], "outcomes": ["formatted", "formatted"]}))
    args = ["--check", "--quiet", "--cache-dir", str(tmp_path / "c")]
    assert tsql([*args, "q.sql"], tmp_path).returncode == 1
    assert tsql([*args, "--max-declines", "0", "q.sql"], tmp_path).returncode == 3
    assert json.loads(path.read_text()).get("mac")      # replaced by a signed one


def test_rev_b_an_entry_signed_with_another_key_or_for_another_name_is_a_miss(tmp_path):
    cache = _cache(tmp_path / "c")
    cache.refusal()
    key = "ab" + "3" * 62
    cache.put(key, FormatResult("x", []))
    other = filecache.Cache(tmp_path / "c", b"another key" * 4)
    assert other.get(key) is None
    cache.put(key, FormatResult("x", []))
    moved = "cd" + "4" * 62
    cache._path(moved).parent.mkdir(exist_ok=True)
    cache._path(key).rename(cache._path(moved))
    assert cache.get(moved) is None


def test_rev_b_the_key_file_is_private_and_made_once(tmp_path, monkeypatch):
    monkeypatch.delenv("SQLALIGN_CACHE_SECRET")
    for name in ("XDG_STATE_HOME", "APPDATA"):
        monkeypatch.setenv(name, str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    first = filecache.load_secret()
    assert filecache.load_secret() == first and len(first) >= 32
    path = next(p for p in tmp_path.rglob("cache-secret"))
    assert not str(path).startswith(str(tmp_path / "c"))
    if os.name == "posix":
        assert path.stat().st_mode & 0o777 == 0o600
        path.chmod(0o644)
        with pytest.raises(OSError):
            filecache.load_secret()


def test_rev_b_the_env_secret_lets_two_caches_share_entries(tmp_path, monkeypatch):
    (tmp_path / "q.sql").write_text(MESSY)
    args = ["--check", "--quiet", "--cache-dir", str(tmp_path / "c"), "q.sql"]
    env = {"SQLALIGN_CACHE_SECRET": "shared-by-ci-" + "z" * 32}
    tsql(args, tmp_path, env=env)
    assert next((tmp_path / "c").rglob("*.json"))
    calls = _count_formats(monkeypatch)
    monkeypatch.setenv("SQLALIGN_CACHE_SECRET", env["SQLALIGN_CACHE_SECRET"])
    cli.main(["--dialect", "tsql", "--check", "--quiet", "--cache-dir", str(tmp_path / "c"),
              str(tmp_path / "q.sql")])
    assert not calls
    monkeypatch.setenv("SQLALIGN_CACHE_SECRET", "a different key " * 3)
    cli.main(["--dialect", "tsql", "--check", "--quiet", "--cache-dir", str(tmp_path / "c"),
              str(tmp_path / "q.sql")])
    assert calls


@pytest.mark.parametrize("mode", [["--check"], ["--diff"], ["--stdout"]])
def test_rev_c_workers_are_as_quiet_as_the_main_process(tmp_path, mode):
    for i in range(4):
        (tmp_path / f"q{i}.sql").write_text("SET ROLE reporting;\n")
    args = ["--dialect", "postgres", *mode, "--no-cache", "."]
    serial = run(args, tmp_path)
    pooled = run(["-j", "3", *args], tmp_path)
    assert b"Falling back" not in pooled.stderr
    assert (serial.returncode, serial.stdout, serial.stderr) == (
        pooled.returncode, pooled.stdout, pooled.stderr)


@pytest.mark.skipif(os.name != "posix", reason="symlinks")
def test_rev_d_the_sweep_does_not_follow_or_remove_links(tmp_path):
    cache = _cache(tmp_path / "c")
    assert cache.refusal() is None
    outside = tmp_path / "outside"
    outside.mkdir()
    victim = outside / ("0" * 62 + ".json")
    victim.write_text("mine")
    _old(victim)
    (tmp_path / "c" / "ab").symlink_to(outside)
    target = tmp_path / "target.json"
    target.write_text("mine too")
    _old(target)
    (tmp_path / "c" / "cd").mkdir()
    link = tmp_path / "c" / "cd" / ("1" * 62 + ".json")
    link.symlink_to(target)
    cache.sweep()
    assert victim.exists() and target.exists() and link.is_symlink()


class _Stop(Exception):
    pass


def test_rev_e_jobs_are_capped_and_auto_counts_available_cpus(monkeypatch):
    assert cli._jobs("auto") >= 1
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: {0, 1, 2}, raising=False)
    assert cli._available_cpus() == 3
    seen = []

    class Pool:
        def __init__(self, max_workers, initializer):
            seen.append((max_workers, initializer))
            raise _Stop

    monkeypatch.setattr(cli, "ProcessPoolExecutor", Pool)
    paths = [Path("a.sql"), Path("b.sql")]
    with pytest.raises(_Stop):
        list(cli._results(None, paths, 500))
    assert seen[0][0] == 2 and seen[0][1] is command.start_worker
    many = [Path(f"{i}.sql") for i in range(100)]
    with pytest.raises(_Stop):                       # twice the CPUs, on every platform
        list(cli._results(None, many, 500))
    assert seen[1][0] == 6
    monkeypatch.setattr(os, "sched_getaffinity", lambda pid: set(range(40)), raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    with pytest.raises(_Stop):
        list(cli._results(None, many, 500))
    assert seen[2][0] == 61


def test_rev_f_a_broken_config_speaks_once_not_once_per_file(tmp_path):
    (tmp_path / ".sqlalign.toml").write_text('dialect = "tsql"\nalign = "no"\n')
    for i in range(5):
        (tmp_path / f"q{i}.sql").write_text(MESSY)
    for jobs in ([], ["-j", "2"]):
        r = run(["--check", *jobs, "--no-cache", "."], tmp_path)
        assert r.returncode == 2 and r.stderr.count(b"align must be true or false") == 1


def test_rev_f_the_reference_agrees_that_show_config_needs_no_path(tmp_path):
    page = (Path(__file__).parent.parent / "docs" / "guide" / "cli.md").read_text()
    assert "including with `--show-config`" not in page
    assert run(["--show-config"], tmp_path).returncode == 0


def test_rev2_a_short_cache_secret_is_refused_with_one_line_and_no_cache(tmp_path):
    (tmp_path / "q.sql").write_text(MESSY)
    r = tsql(["--check", "--cache-dir", str(tmp_path / "c"), "q.sql"], tmp_path,
             env={"SQLALIGN_CACHE_SECRET": "short"})
    assert r.stderr.count(b"cache not used") == 1 and b"at least 32" in r.stderr
    assert not (tmp_path / "c").exists()


def _state(monkeypatch, tmp_path):
    monkeypatch.delenv("SQLALIGN_CACHE_SECRET")
    for name in ("XDG_STATE_HOME", "APPDATA"):
        monkeypatch.setenv(name, str(tmp_path / "state"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    return next(iter([filecache._state_dir() / "cache-secret"]))


def test_rev2_b_an_empty_or_short_key_of_ours_is_replaced(tmp_path, monkeypatch):
    path = _state(monkeypatch, tmp_path)
    path.parent.mkdir(parents=True)
    for stale in (b"", b"abc"):
        path.write_bytes(stale)
        path.chmod(0o600)
        assert len(filecache.load_secret()) >= 32
    assert not list(path.parent.glob("key*.tmp"))


@pytest.mark.skipif(os.name != "posix", reason="POSIX permissions")
def test_rev2_b_a_key_with_the_wrong_mode_is_still_refused(tmp_path, monkeypatch):
    path = _state(monkeypatch, tmp_path)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"")
    path.chmod(0o644)
    with pytest.raises(OSError):
        filecache.load_secret()


def test_rev2_b_the_key_is_linked_in_whole(tmp_path, monkeypatch):
    path = _state(monkeypatch, tmp_path)
    seen = []
    real = os.link
    monkeypatch.setattr(os, "link", lambda src, dst: (seen.append(Path(src).read_bytes()),
                                                      real(src, dst))[1])
    secret = filecache.load_secret()
    assert seen and len(seen[0]) >= 32 and path.read_bytes().strip() == secret


def test_rev2_c_windows_has_no_default_cache(monkeypatch):
    monkeypatch.delenv("SQLALIGN_CACHE_DIR", raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    assert filecache.default_dir() is None
    monkeypatch.setenv("SQLALIGN_CACHE_DIR", "somewhere")
    assert filecache.default_dir() == Path("somewhere")


def test_rev2_d_a_wrong_type_names_the_config_and_two_configs_both_print(tmp_path):
    for sub in ("a", "b"):
        (tmp_path / sub).mkdir()
        (tmp_path / sub / ".sqlalign.toml").write_text('dialect = "tsql"\nalign = "no"\n')
        for i in range(2):
            (tmp_path / sub / f"q{i}.sql").write_text(MESSY)
    r = run(["--check", "--no-cache", "."], tmp_path)
    err = r.stderr.decode()
    assert r.returncode == 2
    for sub in ("a", "b"):
        assert err.count(f"{sub}/.sqlalign.toml: align must be true or false") == 1
