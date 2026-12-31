"""`--lint` and the generated config next to sqlfluff (#350).

Every test runs the real sqlfluff. Each runs in its own tmp directory, because
sqlfluff discovers a `.sqlfluff` from the working directory.
"""
import re
import subprocess
import sys

import pytest
from conftest import DIALECTS, SAMPLES, load_pair

import sqlalign.lint as lintmod
from sqlalign.cli import main
from sqlalign.sqlfluffconfig import merge_sqlfluff_config, sqlfluff_config
from sqlalign.style import HOUSE

pytest.importorskip("sqlfluff")

MESSY = "select cust.id, ord.total from customers cust join orders ord on cust.id = ord.cid;\n"
TEAM = ("# the team's file\n[sqlfluff]\ndialect = postgres\n"
        "exclude_rules =\n    # keep this comment\n    aliasing.unused,\n    ambiguous.join\n"
        "max_line_length = 120\n\n[sqlfluff:rules:capitalisation.keywords]\n"
        "capitalisation_policy = lower\n")


def _sql(tmp_path, text=MESSY, name="q.sql"):
    path = tmp_path / name
    path.write_text(text)
    return path


# ---- the generated config ------------------------------------------------

def test_the_config_turns_the_large_file_skip_off():
    assert "\nlarge_file_skip_byte_limit = 0\n" in sqlfluff_config(HOUSE, "postgres")


def test_a_file_over_20_kb_is_linted_not_skipped(tmp_path, capsys):
    """sqlfluff skips a file over 20000 bytes with a warning and exit 0, which read
    as a clean run."""
    rows = "\n".join(f"SELECT a{i} FROM t{i} WHERE x{i} = 1;" for i in range(700))
    assert len(rows) > 25000
    path = _sql(tmp_path, rows + "\nSELECT a FROM t JOIN u ON t.x = u.y;\n")
    assert main(["--lint", "--check", str(path)]) == 1
    assert "AM05" in capsys.readouterr().out


def test_the_config_says_how_to_template_a_dbt_project():
    config = sqlfluff_config(HOUSE, "postgres")
    assert "templater = dbt" in config and "sqlfluff-templater-dbt" in config
    assert "dbt_utils" in config


def test_the_config_names_the_current_stable_sqlfluff():
    assert "sqlfluff 4.6.0" in sqlfluff_config(HOUSE, "postgres")


# ---- merging into a team's file ------------------------------------------

def test_merge_keeps_the_team_file_and_adds_the_missing_lines():
    merged, notes = merge_sqlfluff_config(TEAM, HOUSE, "tsql")
    assert merged.startswith(TEAM.split("exclude_rules")[0])
    assert "    # keep this comment\n    aliasing.unused,\n    ambiguous.join\n" in merged
    assert "dialect = postgres" in merged and "dialect = tsql" not in merged
    assert "max_line_length = 120" in merged
    assert "capitalisation_policy = lower" in merged            # theirs, not upper
    assert "large_file_skip_byte_limit = 0" in merged
    assert any("capitalisation_policy = lower" in n for n in notes)


def test_merged_file_is_read_by_sqlfluff_with_both_exclusions(tmp_path):
    from sqlfluff.core import FluffConfig
    merged, _ = merge_sqlfluff_config(TEAM, HOUSE, "postgres")
    (tmp_path / ".sqlfluff").write_text(merged)
    excluded = FluffConfig.from_path(str(tmp_path)).get("exclude_rules")
    for rule in ("layout", "capitalisation.functions", "aliasing.unused", "ambiguous.join"):
        assert rule in excluded


def test_merge_is_idempotent():
    once, _ = merge_sqlfluff_config(TEAM, HOUSE, "postgres")
    twice, _ = merge_sqlfluff_config(once, HOUSE, "postgres")
    assert once == twice


def test_merge_into_a_file_with_no_sqlfluff_section():
    merged, _ = merge_sqlfluff_config("[other]\na = 1\n", HOUSE, "postgres")
    assert merged.startswith("[other]\na = 1\n")
    assert "[sqlfluff]\ndialect = postgres" in merged


def test_cli_merge_prints_and_never_writes(tmp_path, capsys):
    team = tmp_path / ".sqlfluff"
    team.write_text(TEAM)
    assert main(["--print-sqlfluff-config", "--merge", str(team)]) == 0
    out = capsys.readouterr()
    assert "# the team's file" in out.out and "layout" in out.out
    assert team.read_text() == TEAM


def test_cli_merge_needs_the_print_flag(tmp_path):
    team = tmp_path / ".sqlfluff"
    team.write_text(TEAM)
    with pytest.raises(SystemExit):
        main(["--merge", str(team), str(_sql(tmp_path))])


# ---- --lint ---------------------------------------------------------------

def test_stdout_with_lint_keeps_stdout_the_sql(tmp_path, capsys):
    path = _sql(tmp_path)
    assert main(["--lint", "--stdout", str(path)]) == 1
    out = capsys.readouterr()
    assert out.out.startswith("SELECT cust.id") and "FAIL" not in out.out
    assert "L:" not in out.out and "All Finished" not in out.out
    assert "AM05" in out.err


def test_a_sqlfluff_failure_has_its_own_exit_code(tmp_path, capsys):
    (tmp_path / ".sqlfluff").write_text("[sqlfluff]\ndialect = nonesuch\n")
    path = _sql(tmp_path)
    assert main(["--lint", "--check", str(path)]) == 4
    assert "sqlfluff failed" in capsys.readouterr().err


def test_findings_still_exit_1(tmp_path):
    assert main(["--lint", "--check", str(_sql(tmp_path))]) == 1


def test_a_team_config_that_enables_layout_rules_gets_a_warning(tmp_path, capsys):
    (tmp_path / ".sqlfluff").write_text("[sqlfluff]\ndialect = postgres\n")
    main(["--lint", "--check", str(_sql(tmp_path))])
    err = capsys.readouterr().err
    assert "enables layout rules" in err and "LT02" in err
    assert err.count("enables layout rules") == 1


def test_no_warning_when_layout_is_excluded_or_the_config_is_generated(tmp_path, capsys):
    main(["--lint", "--check", str(_sql(tmp_path))])
    assert "enables layout rules" not in capsys.readouterr().err
    (tmp_path / ".sqlfluff").write_text(sqlfluff_config(HOUSE, "postgres"))
    main(["--lint", "--check", str(_sql(tmp_path))])
    assert "enables layout rules" not in capsys.readouterr().err


def test_one_sqlfluff_run_serves_every_file(tmp_path, monkeypatch, capsys):
    calls = []
    real = lintmod._sqlfluff
    monkeypatch.setattr(lintmod, "_sqlfluff", lambda *a: calls.append(a) or real(*a))
    paths = [_sql(tmp_path, name=f"q{i}.sql") for i in range(4)]
    assert main(["--lint", "--check", *map(str, paths)]) == 1
    assert len(calls) == 1
    out = capsys.readouterr().out
    for path in paths:
        assert f"== [{path}] FAIL" in out
    assert out.count("All Finished") == 1


def test_each_file_is_reported_against_its_own_findings(tmp_path, capsys):
    clean = _sql(tmp_path, "SELECT 1 AS x;\n", "a.sql")
    dirty = _sql(tmp_path, MESSY, "b.sql")
    assert main(["--lint", "--check", str(clean), str(dirty)]) == 1
    out = capsys.readouterr().out
    assert f"[{dirty}]" in out and f"[{clean}]" not in out
    assert "sqlalign-" not in out


# ---- the dbt templater ---------------------------------------------------

def test_the_dbt_templater_lints_the_scratch_file(tmp_path, capsys, monkeypatch):
    """dbt skips dotfiles, so a dot-named scratch copy is "not found in dbt project"
    and sqlfluff exits 0: a clean report for a file nobody linted."""
    monkeypatch.chdir(tmp_path)                 # dbt reads templater = dbt from the cwd
    pytest.importorskip("sqlfluff_templater_dbt")
    pytest.importorskip("dbt.adapters.duckdb")
    (tmp_path / "dbt_project.yml").write_text(
        "name: demo\nversion: '1.0'\nprofile: demo\nmodel-paths: [models]\n")
    (tmp_path / "prof").mkdir()
    (tmp_path / "prof" / "profiles.yml").write_text(
        "demo:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n      path: ':memory:'\n")
    models = tmp_path / "models"
    models.mkdir()
    (models / "n.sql").write_text("select 1 as a, 2 as b\n")
    (tmp_path / ".sqlfluff").write_text(
        "[sqlfluff]\ndialect = postgres\ntemplater = dbt\nexclude_rules = layout\n"
        "[sqlfluff:templater:dbt]\nproject_dir = .\nprofiles_dir = prof\n")
    model = models / "m.sql"
    model.write_text("select x.a from {{ ref('n') }} x join {{ ref('n') }} y on x.a = y.a\n")
    assert main(["--lint", "--check", str(model)]) == 1
    out = capsys.readouterr()
    assert f"== [{model}] FAIL" in out.out and "AM05" in out.out, out
    assert [p.name for p in models.iterdir() if "sqlalign" in p.name] == []


# ---- fix, then sqlalign, then lint ---------------------------------------

def test_fix_then_sqlalign_then_lint_over_every_golden(tmp_path):
    """The documented order, on every golden's input, each in its own dialect:
    `sqlfluff fix` under the generated config, `sqlalign`, then `sqlalign --check`
    passes on all of them and sqlfluff finds nothing about layout or case."""
    by_dialect: dict[str, list[str]] = {}
    for sid in SAMPLES:
        by_dialect.setdefault(DIALECTS.get(sid, "postgres"), []).append(sid)
    for dialect, sids in by_dialect.items():
        box = tmp_path / dialect
        box.mkdir()
        (box / ".sqlfluff").write_text(sqlfluff_config(HOUSE, dialect))
        (box / ".sqlalign.toml").write_text(f'dialect = "{dialect}"\n')
        for sid in sids:
            (box / f"{sid}.sql").write_text(load_pair(sid)[0])
        subprocess.run([sys.executable, "-m", "sqlfluff", "fix", "--force", str(box)],
                       capture_output=True, text=True, cwd=box, check=False)
        assert main(["--isolated", "--dialect", dialect, str(box)]) in (0, 3)
        failures = main(["--isolated", "--check", "--dialect", dialect, str(box)])
        assert failures == 0, f"{dialect}: not formatted after fix then sqlalign"
        lint = subprocess.run([sys.executable, "-m", "sqlfluff", "lint", str(box)],
                              capture_output=True, text=True, cwd=box, check=False)
        found = re.findall(r"\[(layout|capitalisation)\.\w+\]", lint.stdout)
        assert not found, lint.stdout


def test_fix_leaves_user_function_and_type_names_as_sqlalign_kept_them(tmp_path):
    """CP03 and CP05 would upper-case `my_udf` and `my_type`, which sqlalign keeps."""
    from sqlalign.formatter import format_sql
    source = "select coalesce(a, 0), my_udf(b)::my_type as c from t;"
    formatted = format_sql(source, "postgres").text + "\n"
    (tmp_path / "q.sql").write_text(formatted)
    (tmp_path / ".sqlfluff").write_text(sqlfluff_config(HOUSE, "postgres"))
    subprocess.run([sys.executable, "-m", "sqlfluff", "fix", "--force", "q.sql"],
                   capture_output=True, text=True, cwd=tmp_path, check=False)
    fixed = (tmp_path / "q.sql").read_text()
    assert "my_udf(" in fixed and "my_type" in fixed, fixed


# ---- review fixes ---------------------------------------------------------

def test_one_file_sqlfluff_cannot_lint_fails_the_run_beside_real_findings(
        tmp_path, monkeypatch, capsys):
    """sqlfluff prints "Unable to lint <file> due to an internal error" and exits 0
    (or 1 for another file's findings): the file was not linted, not found clean."""
    import subprocess as sp
    real = lintmod._sqlfluff

    def crashing(*args):
        result = real(*args)
        # The scratch name is `.<stem>.sqlalign-<random>.sql`: match the stem, since
        # the random part can contain any letter.
        victim = next(a for a in args if a.rsplit("/", 1)[-1].startswith(".b.sqlalign-"))
        return sp.CompletedProcess(
            result.args, result.returncode,
            result.stdout + f"WARNING    Unable to lint {victim} due to an internal error.\n",
            result.stderr)
    monkeypatch.setattr(lintmod, "_sqlfluff", crashing)
    a = _sql(tmp_path, MESSY, "a.sql")
    b = _sql(tmp_path, MESSY, "b.sql")
    assert main(["--lint", "--check", str(a), str(b)]) == 4
    out = capsys.readouterr()
    assert f"[{a}]" in out.out and "Unable to lint" in out.err and str(b) in out.err


def test_the_config_of_a_relative_path_is_found_from_where_the_file_is(tmp_path, monkeypatch):
    """`../x.sql` has `.` among its unresolved parents, which is the cwd's config
    that sqlfluff never reads for that file."""
    here = tmp_path / "repo"
    other = tmp_path / "other"
    here.mkdir()
    other.mkdir()
    (here / ".sqlfluff").write_text("[sqlfluff]\ndialect = postgres\n")
    (other / "a.sql").write_text(MESSY)
    monkeypatch.chdir(here)
    assert lintmod.discovered_config(__import__("pathlib").Path("../other/a.sql")) is None
    assert main(["--lint", "--check", "../other/a.sql"]) == 1


def test_merge_sees_indented_keys():
    merged, _ = merge_sqlfluff_config("[sqlfluff]\n  dialect = tsql\n  exclude_rules = LT02\n",
                                      HOUSE, "postgres")
    assert merged.count("dialect") == 1 and merged.count("exclude_rules") == 1
    assert "layout" in merged


def test_merge_keeps_crlf(tmp_path, capsys):
    team = tmp_path / ".sqlfluff"
    team.write_bytes(b"[sqlfluff]\r\ndialect = postgres\r\n")
    assert main(["--print-sqlfluff-config", "--merge", str(team)]) == 0
    out = capsys.readouterr().out
    assert "\r\n" in out and "\n" not in out.replace("\r\n", "")
