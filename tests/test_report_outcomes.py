"""`--report` counts as formatted only what the layout ran on.

A statement that only changed case, came out as it went in, or is a command
sqlglot cannot parse was counted as formatted, so the report claimed more
coverage than the tool has. Each now has its own name.
"""
import pytest

from sqlalign import formatter
from sqlalign.cli import _report, main
from sqlalign.formatter import format_sql


@pytest.mark.parametrize(("sql", "outcome"), [
    ("select a, b from t where a = 1;\n", "formatted"),
    ("SELECT a\nFROM t;\n", "unchanged"),
    ("set search_path to public;\n", "cased"),
    ("vacuum analyze t;\n", "verbatim"),
    ("-- a note on its own\n", "unchanged"),
])
def test_every_statement_gets_one_outcome(sql, outcome):
    result = format_sql(sql)
    assert result.declines == ()
    assert result.outcomes == (outcome,)


def test_a_declined_statement_has_a_decline_and_no_outcome():
    result = format_sql("select a from t; -- sqlalign: skip\nselect b from u;\n")
    assert [d.kind for d in result.declines] == ["skipped"]
    assert result.outcomes == ("formatted",)
    assert result.statements == len(result.declines) + len(result.outcomes)


def test_the_report_names_each_bucket_and_shows_only_those_present():
    line = _report(10, 2, {}, {"formatted": 5, "cased": 2, "verbatim": 1}).splitlines()[0]
    assert line.split("   ") == ["  10 statements", "5 formatted (50.0%)", "2 cased only",
                                 "1 verbatim", "2 declined", "80.0% handled"]


def test_a_verbatim_command_does_not_count_against_max_declines(tmp_path, capsys):
    path = tmp_path / "maint.sql"
    path.write_text("vacuum analyze t;\nselect a from t;\n")
    assert main(["--isolated", "--check", "--max-declines", "0", str(path)]) == 1
    out = capsys.readouterr()
    assert "over the --max-declines" not in out.err          # 1 is "would reformat"
    assert "1 verbatim" in out.out and "0 declined" in out.out


def test_a_warning_names_a_multi_line_statement_on_one_line():
    result = format_sql("select (a,\n       b\n  from t;\n")
    assert [d.kind for d in result.declines] == ["parse"]
    assert result.warnings == ["line 3: parse error near 'from', passed through: "
                               "select (a, b from t;"]


def test_a_semantic_change_warning_asks_for_a_report(monkeypatch):
    monkeypatch.setattr(formatter, "trees_equal", lambda *a: False)
    monkeypatch.setattr(formatter, "_round_trips", lambda *a: True)
    result = format_sql("select a\n  from t;\n")
    assert result.warnings == ["line 1: formatting would change semantics (a sqlalign bug, please "
                               "report), passed through unformatted: select a from t;"]


def test_the_report_starts_on_its_own_line(tmp_path, capsys):
    path = tmp_path / "no_newline.sql"
    path.write_text("select a from t;")
    main(["--isolated", "--stdout", "--report", str(path)])
    captured = capsys.readouterr()
    assert captured.out == "SELECT a\nFROM t;"       # the SQL alone: the report is on stderr
    assert captured.err.startswith("  1 statements")


@pytest.mark.parametrize(("dialect", "sql", "expected"), [
    ("postgres", "vacuum analyze t;\n", "VACUUM ANALYZE t;\n"),
    ("postgres", "set role reporting;\n", "set role reporting;\n"),
    ("postgres", "call p();\n", "CALL p();\n"),
    ("postgres", "explain insert into t values (1);\n", "explain insert into t values (1);\n"),
    ("postgres", "alter table t owner to bob;\n", "ALTER TABLE t OWNER TO bob;\n"),
    ("redshift", "unload ('select 1') to 's3://b/k' iam_role 'r';\n",
     "unload ('select 1') to 's3://b/k' iam_role 'r';\n"),
])
def test_session_and_maintenance_commands_are_verbatim(dialect, sql, expected):
    result = format_sql(sql, dialect)
    assert (result.text, result.declines, result.warnings) == (expected, (), [])
    assert result.outcomes == ("verbatim",)


def test_any_other_command_is_still_a_declined_gap():
    """A Command is sqlglot's "could not parse this". Only the listed session and
    maintenance statements are verbatim by decision; anything else is a gap the
    report must keep counting."""
    result = format_sql("create extension if not exists postgis;\n")
    assert result.outcomes == ()
    assert [d.reason for d in result.declines] == ["unparsed statement"] and result.warnings
