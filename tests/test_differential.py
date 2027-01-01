"""`tools/differential.py`, the release gate (#315).

The tool's own job is to fail a release, so what is held here is that it does:
each kind of finding turns the gate red, a clean run turns it green, and the
report names what it found. The end-to-end run uses this checkout as its own
baseline, which needs neither the network nor a release.
"""
import importlib.util
import io
import json
import pathlib
import subprocess
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("differential", ROOT / "tools" / "differential.py")
differential = importlib.util.module_from_spec(spec)
spec.loader.exec_module(differential)


def row(**kwargs):
    base = {"output": "SELECT 1;\n", "again": "SELECT 1;\n", "statements": 1, "declines": [],
            "seconds": 0.1, "cpu": 0.1}
    return {"id": "x/a.sql", **base, **kwargs}


def run(text, candidate, baseline=None, dialect="postgres"):
    inputs = {"x/a.sql": (dialect, text)}
    return differential.compare(inputs, {"x/a.sql": baseline or row()}, {"x/a.sql": candidate})


def test_a_clean_file_passes_the_gate():
    results = run("select 1;\n", row())
    assert results[0]["problems"] == []
    assert differential.failures(results, True) == []


def test_an_internal_error_fails_the_gate():
    results = run("select 1;\n", row(declines=[["error", "KeyError"]]))
    assert differential.failures(results, True) == ["x/a.sql: internal error: KeyError"]


def test_a_crash_fails_the_gate():
    results = run("select 1;\n", {"id": "x/a.sql", "crash": "ValueError: boom", "seconds": 0})
    assert "internal error: ValueError: boom" in results[0]["problems"][0]


def test_a_second_run_that_changes_the_output_fails_the_gate():
    results = run("select 1;\n", row(again="SELECT  1;\n"))
    assert results[0]["problems"] == ["second run changes the output"]


def test_a_token_finding_from_the_worker_fails_the_gate():
    results = run("select 1;\n", row(token="statement 1: token changed: 'a' -> 'b'"))
    assert results[0]["problems"] == ["token or string change: statement 1: token changed: "
                                      "'a' -> 'b'"]


def test_a_changed_literal_is_found():
    assert differential.token_change("select 'a b';\n", "SELECT 'a  b';\n", "postgres") == (
        "a string literal or comment differs from the input")


def test_a_changed_token_is_found():
    found = differential.token_change("select a from t;\n", "SELECT b\nFROM t;\n", "postgres")
    assert found.startswith("statement 1")


def test_a_moved_golden_fails_the_gate():
    assert differential.failures(run("select 1;\n", row()), False) == [
        "a golden fixture moved (tests/test_golden.py fails)"]


@pytest.mark.parametrize("base, cand, fails", [
    (10.0, 14.9, False), (10.0, 15.1, True),
    (1.0, 3.0, False),               # too little time to judge
])
def test_a_candidate_much_slower_than_the_baseline_fails_the_gate(base, cand, fails):
    results = run("select a from t;\n", row(cpu=cand), row(cpu=base))
    gate = differential.failures(results, True)
    assert bool(gate) is fails, gate
    assert f"ratio {cand / base:.2f}" in differential.report(results, "a", "b", "ok", gate)


@pytest.mark.parametrize("timed", ["neither", "baseline", "candidate"])
def test_finished_files_that_were_not_timed_fail_the_gate(timed):
    bare = {key: value for key, value in row().items() if key != "cpu"}
    results = run("select a from t;\n", row() if timed == "candidate" else bare,
                  row() if timed == "baseline" else bare)
    assert differential.failures(results, True) == [
        "speed not judged: both sides finished files and none was timed on both"]


def test_the_worker_times_each_file_it_finishes(tmp_path):
    path = tmp_path / "a.sql"
    path.write_text("select a from t;\n")
    out = io.StringIO()
    differential.work([("a.sql", "postgres", str(path), None)], out)
    assert json.loads(out.getvalue())["cpu"] >= 0


def test_declines_and_differences_are_reported_but_do_not_fail():
    candidate = row(output="SELECT\n 1;\n", again="SELECT\n 1;\n",
                    declines=[["unsupported", "x"]])
    results = run("select 1;\n", candidate)
    assert results[0]["differs"] and results[0]["declined"] == 1
    assert differential.failures(results, True) == []


def test_the_report_says_whether_the_gate_passed():
    results = run("select 1;\n", row(declines=[["error", "KeyError"]]))
    gate = differential.failures(results, True)
    text = differential.report(results, "sqlalign 1.7.0, sqlglot 30.14",
                               "sqlalign 1.8, sqlglot 30.14", "70 passed", gate)
    assert "**Gate: FAILED**" in text and "x/a.sql: internal error: KeyError" in text
    clean = differential.report(run("select 1;\n", row()), "a", "b", "70 passed", [])
    assert "**Gate: passed**" in clean


def test_a_tsql_routine_is_compared_by_its_strings_not_its_whole_parse():
    text = "create procedure p as begin select 'a' end"
    assert differential.token_change(text, text.upper().replace("'A'", "'a'"), "tsql") is None
    assert differential.token_change(text, text.replace("'a'", "'b'"), "tsql")


def test_the_tool_runs_end_to_end_and_exits_zero_on_a_clean_corpus(tmp_path):
    folder = tmp_path / "postgres-regress"
    folder.mkdir()
    (folder / "a.sql").write_text("select a,b from t where x=1;\n")
    report = tmp_path / "report.md"
    done = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "differential.py"), "--corpus", str(tmp_path),
         "--baseline-python", sys.executable, "--no-golden", "--report", str(report)],
        capture_output=True, text=True, cwd=ROOT)
    if "No module named sqlalign" in done.stderr:
        pytest.skip("the interpreter has no installed sqlalign to act as the baseline")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "**Gate: passed**" in report.read_text()


def test_a_script_block_may_change_a_keywords_case_and_nothing_else():
    """sqlglot reads `if @i > 542 set @i = 1` as `542 AS set`, so the guard called the
    layout's `SET` a renamed alias; a variable's case is still held."""
    written = "if @i > 542\n set @i = 1\n"
    assert differential.token_change(written, "IF @i > 542\n  SET @i = 1\n", "tsql") is None
    assert differential.token_change(written, "IF @I > 542\n  SET @i = 1\n", "tsql")
    assert differential.token_change(written, "IF @i > 542\n  SET @i = 2\n", "tsql")


def test_a_script_block_does_not_excuse_a_name_that_is_also_a_keyword_in_sqlglot():
    """`Date` and `Text` are types and names, not reserved words: their case is held."""
    written = "if @i > 1\n  select Date, Text from t\n"
    assert differential.token_change(written, "IF @i > 1\n  SELECT DATE, Text\nFROM t\n",
                                     "tsql")
    assert differential.token_change(written, "IF @i > 1\n  SELECT Date, TEXT\nFROM t\n",
                                     "tsql")
    assert differential.token_change(written, "IF @i > 1\n  SELECT Date, Text\n  FROM t\n",
                                     "tsql") is None


@pytest.mark.parametrize("body", [
    "UPDATE t SET a = 1, online = 0;",
    "UPDATE t SET a = 1, durability = page;",
    "SELECT 1 FROM t WHERE (ledger = 1);",
    "SELECT 1 FROM t WHERE (maxdop = none);",
    "EXEC p @a = 1, online = 2;",
])
def test_an_option_word_outside_a_with_list_is_held_to_its_case(body):
    """#372: a name that is also a WITH option is folded only inside a `WITH (...)`."""
    written = f"IF @x = 1\nBEGIN\n    {body}\nEND\n"
    upper = written.replace("online", "ONLINE").replace("durability", "DURABILITY")
    upper = upper.replace("ledger", "LEDGER").replace("maxdop", "MAXDOP")
    assert upper != written
    assert differential.token_change(written, upper, "tsql")


def test_a_with_option_is_folded_inside_its_list():
    written = "IF @x = 1\nBEGIN\n    CREATE INDEX i ON t (a) WITH (online = on, maxdop = 2);\nEND\n"
    upper = written.replace("online = on", "ONLINE = ON").replace("maxdop", "MAXDOP")
    assert differential.token_change(written, upper, "tsql") is None


# ---- presets (#359): PR #358 moved three presets' output and the gate, run in
# the house style only, never saw it.

def test_without_presets_each_file_runs_once_in_the_default_style(tmp_path):
    folder = tmp_path / "postgres-regress"
    folder.mkdir()
    (folder / "a.sql").write_text("select 1;\n")
    assert differential.corpus_files(tmp_path, None) == [
        ("postgres-regress/a.sql", "postgres", str(folder / "a.sql"), None)]


def test_each_preset_runs_every_file_under_its_own_id(tmp_path):
    folder = tmp_path / "postgres-regress"
    folder.mkdir()
    (folder / "a.sql").write_text("select 1;\n")
    (folder / "b.sql").write_text("select 2;\n")
    files = differential.corpus_files(tmp_path, None, ["trailing", "dbt"])
    assert [(i, p) for i, _, _, p in files] == [
        ("trailing:postgres-regress/a.sql", "trailing"), ("dbt:postgres-regress/a.sql", "dbt"),
        ("trailing:postgres-regress/b.sql", "trailing"), ("dbt:postgres-regress/b.sql", "dbt")]


def test_all_means_every_preset_and_a_name_given_twice_runs_once():
    from sqlalign.style import PRESETS

    assert differential.resolve_presets(["all"]) == sorted(PRESETS)
    assert differential.resolve_presets(["dbt", "dbt", "river"]) == ["dbt", "river"]
    assert differential.resolve_presets(None) is None


def test_an_unknown_preset_is_refused_before_anything_runs():
    with pytest.raises(SystemExit, match="unknown preset 'dbtt'"):
        differential.resolve_presets(["dbtt"])


def test_the_worker_formats_with_the_preset_it_is_given(tmp_path):
    import io
    import json

    path = tmp_path / "a.sql"
    path.write_text("select alpha, beta from t;\n")
    out = io.StringIO()
    differential.work([("a", "postgres", str(path), None),
                       ("dbt:a", "postgres", str(path), "dbt")], out, check_tokens=True)
    rows = {r["id"]: r for r in map(json.loads, out.getvalue().splitlines())}
    assert rows["a"]["output"].startswith("SELECT alpha\n")
    assert rows["dbt:a"]["output"] == "select\n    alpha,\n    beta\nfrom t;\n"
    assert rows["a"]["token"] is None and rows["dbt:a"]["token"] is None


def test_the_token_check_holds_the_output_to_the_style_it_was_formatted_with():
    from sqlalign.style import Style

    text, output = "select Abc from t;\n", "SELECT abc\nFROM t;\n"
    assert differential.token_change(text, output, "postgres").startswith("statement 1")
    assert differential.token_change(text, output, "postgres",
                                     Style(identifier_case="lower")) is None


def test_a_preset_the_baseline_does_not_have_is_reported_and_does_not_gate():
    results = differential.compare(
        {"new:x/a.sql": ("postgres", "select 1;\n")},
        {"new:x/a.sql": {"id": "new:x/a.sql", "crash": "ValueError: unknown preset 'new'"}},
        {"new:x/a.sql": row(id="new:x/a.sql")})
    assert results[0]["base_crash"].startswith("ValueError")
    gate = differential.failures(results, True)
    assert gate == []
    text = differential.report(results, "b", "c", "skipped", gate, ["new"])
    assert "**Gate: passed** (1 runs)" in text
    assert "The baseline has no result for 1 runs" in text
    assert ("| new:x/a.sql | no | ? / 0 | ? / 0 "
            "| no baseline result: ValueError: unknown preset 'new' |") in text


def test_a_baseline_with_every_result_adds_nothing_to_the_report():
    results = run("select 1;\n", row())
    text = differential.report(results, "b", "c", "skipped", [])
    assert "no baseline result" not in text and "has no result" not in text
    assert "## Files that differ" not in text


def test_the_worker_holds_uppercase_input_to_the_presets_keyword_case(tmp_path):
    import io
    import json

    path = tmp_path / "a.sql"
    path.write_text("SELECT alpha, beta FROM t WHERE alpha = 1;\n")
    out = io.StringIO()
    differential.work([("dbt:a", "postgres", str(path), "dbt")], out, check_tokens=True)
    got = json.loads(out.getvalue())
    assert got["output"].startswith("select\n")
    assert got["token"] is None


def test_the_tool_runs_every_preset_end_to_end(tmp_path):
    from sqlalign.style import PRESETS

    folder = tmp_path / "postgres-regress"
    folder.mkdir()
    (folder / "a.sql").write_text("select a,b from t where x=1;\n")
    report = tmp_path / "report.md"
    done = subprocess.run(
        [sys.executable, str(ROOT / "tools" / "differential.py"), "--corpus", str(tmp_path),
         "--baseline-python", sys.executable, "--no-golden", "--report", str(report),
         "--preset", "all"],
        capture_output=True, text=True, cwd=ROOT)
    if "No module named sqlalign" in done.stderr:
        pytest.skip("the interpreter has no installed sqlalign to act as the baseline")
    assert done.returncode == 0, done.stdout + done.stderr
    text = report.read_text()
    assert f"**Gate: passed** ({len(PRESETS)} runs)" in text
    assert f"- presets: {', '.join(sorted(PRESETS))}" in text
    assert "| trailing:postgres-regress | 1 |" in text


@pytest.mark.parametrize(("before", "after"), [
    ("select a from t where b = n'x';\n", "SELECT a FROM t WHERE b = N'x';\n"),
    ("if @a = 1\nbegin\n    print n'x';\nend\n", "IF @a = 1\nBEGIN\n    PRINT N'x';\nEND\n"),
    ("if @a = 1\nbegin\n    select a from t where b = N'x';\nend\n",
     "if @a = 1\nbegin\n    select a from t where b = n'x';\nend\n"),
    ("create procedure p as\nbegin\n    select n'x';\nend\n",
     "CREATE PROCEDURE p AS\nBEGIN\n    SELECT N'x';\nEND\n"),
])
def test_the_backstop_refuses_a_national_prefix_that_changed_case_as_the_guard_does(
        before, after):
    """#393: the `N` is kept as written, in a plain statement and in a block alike."""
    assert differential.token_change(before, after, "tsql")


def test_the_backstop_still_folds_the_prefix_of_another_literal():
    assert differential.token_change("select e'x' from t;\n", "SELECT E'x' FROM t;\n",
                                     "postgres") is None
