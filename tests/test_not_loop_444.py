"""A `NOT` that starts no column constraint never hangs the run.

sqlglot 30.14 through 30.20 step back twice over such a `NOT` in a bracketed column list,
which leaves the cursor in front of the comma, so the list reads `, NOT` for ever.
`notloop` leaves the one step back to the caller, which is what 30.21 does, and the
statement is a parse error that is passed through. The tests run on every release in the
range.

The time limit is `signal.setitimer`: a hang is a test failure, not a stuck suite.
"""
# ruff: noqa: E501  (the SQL under test is one string a row)
import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest
import sqlglot
from sqlglot.parser import Parser

import sqlalign
from sqlalign import format_result, notloop
from sqlalign.style import KEYWORD_CASES, PRESETS, preset_style

LIMIT = 5.0         # seconds; a statement formats in well under one
DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")


class _Hung(BaseException):
    """Not an `Exception`: sqlglot's parser catches those and would swallow the alarm."""


def _alarm(signum, frame):
    raise _Hung


def run(sql: str, dialect: str, **style):
    """`format_result(sql)`, failing the test if it does not return in time."""
    previous = signal.signal(signal.SIGALRM, _alarm)
    signal.setitimer(signal.ITIMER_REAL, LIMIT)
    try:
        return format_result(sql, dialect=dialect, **style)
    except _Hung:
        pytest.fail(f"did not return within {LIMIT} s: {dialect} {sql!r}")
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


HANGS = (
    "INSERT INTO t (b, NOT) VALUES (1, 2);",
    "insert into t (a, Not, c) values (1, 2, 3);",
    "INSERT INTO t (b, NOT) SELECT 1, 2;",
    "CREATE TABLE t (a int, NOT int);",
    "CREATE TABLE t (a int, NOT);",
    "CREATE TABLE t (a int, b int, NOT x);",
    "CREATE TABLE t (a int, CONSTRAINT c UNIQUE (a, NOT));",
    "CREATE TABLE t (a int, UNIQUE (a, NOT));",
    "WITH c (a, NOT) AS (SELECT 1) SELECT * FROM c;",
    "SELECT * FROM (VALUES (1, 2)) AS v (a, NOT);",
    "CREATE FUNCTION f(a int, NOT) RETURNS int AS $$ 1 $$;",
    "ALTER TABLE t ADD (a int, NOT int);",
    "COPY t (a, NOT) FROM 's3://b/k';",
    "CREATE TABLE t (a int) PARTITION BY (a, NOT);",
    "CREATE TABLE t (a int REFERENCES r (x, NOT));",
    "CREATE VIEW v (a, NOT) AS SELECT 1, 2;",
)


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("sql", HANGS)
def test_the_statement_is_passed_through(sql, dialect):
    result = run(sql, dialect)
    # T-SQL breaks a function header it cannot read at `AS`; no word changes.
    assert result.text.split() == sql.split()
    assert result.declines


@pytest.mark.parametrize("dialect", ("databricks", "tsql"))
def test_a_declared_table_variable_comes_back(dialect):
    sql = "DECLARE @t TABLE (a int, NOT int);"
    result = run(sql, dialect)
    assert result.text.split() == sql.split()
    assert result.declines


@pytest.mark.parametrize("dialect", DIALECTS)
def test_a_not_after_a_complete_constraint_is_a_parse_error(dialect):
    """It never hung. Below 30.21 it was declined as an unparsed statement."""
    sql = "CREATE TABLE t (a int CHECK (a > 0) NOT ENFORCED);"
    result = run(sql, dialect)
    assert result.text == sql
    assert [(d.kind, d.reason) for d in result.declines] == [("parse", "parse error")]


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("name", sorted(PRESETS))
def test_every_preset_and_keyword_case_comes_back(name, keyword_case):
    sql = "insert into t (b, not) values (1, 2);"
    for dialect in DIALECTS:
        result = run(sql, dialect, style=preset_style(name, keyword_case=keyword_case))
        assert result.declines
        assert result.text.lower().split() == sql.split()
        assert run(result.text, dialect, style=preset_style(name, keyword_case=keyword_case)).text == result.text


@pytest.mark.parametrize("dialect", DIALECTS)
def test_the_statement_after_it_is_still_laid_out(dialect):
    result = run("insert into t (b, not) values (1, 2);\nselect a from b;", dialect)
    assert result.text.endswith("SELECT a\nFROM b;")
    assert len(result.declines) == 1


@pytest.mark.parametrize("dialect", DIALECTS)
def test_the_constraints_not_does_start_are_still_read(dialect):
    result = run("create table t (a int not null, b int not null);", dialect)
    assert not result.declines
    assert result.text.count("NOT NULL") == 2


def test_not_for_replication_is_still_read():
    result = run("create table t (a int not for replication, b int);", "tsql")
    assert not result.declines
    assert "NOT FOR REPLICATION" in result.text


def test_formatting_alone_installs_the_stop():
    """A fresh process that never names `notloop`: this file's own import would hide it."""
    source = str(Path(sqlalign.__file__).parents[1])
    code = ("import sqlalign\n"
            "print(sqlalign.format('insert into t (b, not) values (1, 2);'))")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                          env={**os.environ, "PYTHONPATH": source}, timeout=30)
    assert done.stdout == "insert into t (b, not) values (1, 2);\n"


def test_installed_only_below_the_release_that_fixed_it():
    print("sqlglot", sqlglot.__version__)
    below = tuple(int(n) for n in sqlglot.__version__.split(".")[:2]) < notloop.FIXED_IN
    assert (Parser._parse_not_constraint is notloop._parse_not_constraint) is below


def test_nothing_is_installed_from_30_21(monkeypatch):
    monkeypatch.setattr(Parser, "_parse_not_constraint", "untouched")
    monkeypatch.setattr(notloop, "_is_stock", lambda: True)
    monkeypatch.setattr(notloop.sqlglot, "__version__", "30.21.0")
    assert notloop.install() is False
    assert Parser._parse_not_constraint == "untouched"
    monkeypatch.setattr(notloop.sqlglot, "__version__", "30.20.0")
    assert notloop.install() is True
    assert Parser._parse_not_constraint is notloop._parse_not_constraint


def test_a_changed_method_is_left_alone(monkeypatch):
    monkeypatch.setattr(Parser, "_parse_not_constraint", lambda self: None)
    theirs = Parser._parse_not_constraint
    monkeypatch.setattr(notloop.sqlglot, "__version__", "30.20.0")
    monkeypatch.setattr(notloop.inspect, "getsource", lambda f: "def other(): pass")
    assert notloop.install() is False
    assert Parser._parse_not_constraint is theirs


@pytest.mark.parametrize("error", (OSError, TypeError))     # TypeError: compiled sqlglot
def test_a_method_whose_source_cannot_be_read_is_replaced(error, monkeypatch):
    def unreadable(f):
        raise error("no source")
    monkeypatch.setattr(Parser, "_parse_not_constraint", lambda self: None)
    monkeypatch.setattr(notloop.sqlglot, "__version__", "30.20.0")
    monkeypatch.setattr(notloop.inspect, "getsource", unreadable)
    assert notloop.install() is True
    assert Parser._parse_not_constraint is notloop._parse_not_constraint


def test_a_wrapped_method_is_left_alone_and_the_stock_one_is_replaced(tmp_path):
    """In fresh processes: the patch is process-wide, and `functools.wraps` points back at
    the stock method, which must not make the wrapper read as stock."""
    (tmp_path / "wrapping.py").write_text(      # a file, as another library's wrapper has
        "import functools\n"
        "def wrap(method):\n"
        "    @functools.wraps(method)\n"
        "    def wrapper(*args, **kwargs):\n"
        "        return method(*args, **kwargs)\n"
        "    return wrapper\n")
    code = ("import sys\n"
            "sys.path.append(sys.argv[2])\n"
            "from wrapping import wrap\n"
            "from sqlglot.parser import Parser\n"
            "stock = Parser._parse_not_constraint\n"
            "if sys.argv[1] == 'wrapped':\n"
            "    Parser._parse_not_constraint = wrap(stock)\n"
            "before = Parser._parse_not_constraint\n"
            "from sqlalign import notloop\n"
            "print(Parser._parse_not_constraint is before)")
    for how, kept in (("wrapped", True), ("stock", not (tuple(int(n) for n in sqlglot.__version__.split('.')[:2]) < notloop.FIXED_IN))):
        out = subprocess.run([sys.executable, "-c", code, how, str(tmp_path)],
                             capture_output=True, text=True,
                             timeout=120, check=True).stdout.strip()
        assert out == str(kept), how


def test_a_method_with_no_code_object_takes_the_unreadable_path(monkeypatch):
    """A compiled method has no `__code__`."""
    monkeypatch.setattr(Parser, "_parse_not_constraint", len)
    assert notloop._is_stock() is True
