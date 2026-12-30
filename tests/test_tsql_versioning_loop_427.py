"""An option sqlglot's `SYSTEM_VERSIONING` / `DATA_DELETION` loops cannot read never hangs the run.

sqlglot reads the parenthesised options of both properties in a `while` loop that does not
move past a token it does not know, on 30.14 and on 30.40 alike. `versioningloop` raises a
`ParseError` when an iteration did not move the cursor, so the statement is passed through
like any other that does not parse. The tests run on every release in the range.

The time limit is `signal.setitimer`: a hang is a test failure, not a stuck suite.
"""
# ruff: noqa: E501  (the SQL under test is one string a row)
import signal
import subprocess
import sys

import pytest
import sqlglot
from sqlglot.dialects.postgres import Postgres
from sqlglot.dialects.tsql import TSQL
from sqlglot.errors import ErrorLevel
from sqlglot.parser import Parser

from sqlalign import format_result, versioningloop

LIMIT = 5.0         # seconds; a statement formats in well under one


class _Hung(BaseException):
    """Not an `Exception`: sqlglot's parser catches those and would swallow the alarm."""


def _alarm(signum, frame):
    raise _Hung


def timed(call, sql: str):
    """`call()`, failing the test if it does not return in time."""
    previous = signal.signal(signal.SIGALRM, _alarm)
    signal.setitimer(signal.ITIMER_REAL, LIMIT)
    try:
        return call()
    except _Hung:
        pytest.fail(f"did not return within {LIMIT} s: {sql!r}")
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def run(sql: str):
    """`format_result(sql)` on T-SQL, failing the test if it does not return in time."""
    return timed(lambda: format_result(sql, dialect="tsql"), sql)


def test_installed_on_the_base_parser_on_every_release():
    """Fails on the newest-sqlglot job as soon as upstream changes either method."""
    print("sqlglot", sqlglot.__version__)
    assert Parser._parse_system_versioning_property is versioningloop._parse_system_versioning_property
    assert Parser._parse_data_deletion_property is versioningloop._parse_data_deletion_property
    for parser in (TSQL.Parser, Postgres.Parser):
        assert parser._parse_system_versioning_property is versioningloop._parse_system_versioning_property
        assert parser._parse_data_deletion_property is versioningloop._parse_data_deletion_property


def test_a_changed_or_unreadable_method_is_left_alone(monkeypatch):
    saved = {n: Parser.__dict__[n] for n in versioningloop.STOCK}
    try:
        for n in saved:
            monkeypatch.setattr(Parser, n, lambda self: None)
        monkeypatch.setattr(versioningloop.inspect, "getsource", lambda f: "def other(): pass")
        versioningloop.install()
        assert all(Parser.__dict__[n] is not getattr(versioningloop, n) for n in saved)

        def unreadable(f):
            raise OSError("no source")
        monkeypatch.setattr(versioningloop.inspect, "getsource", unreadable)
        versioningloop.install()
        assert all(Parser.__dict__[n] is not getattr(versioningloop, n) for n in saved)
    finally:
        for n, f in saved.items():
            setattr(Parser, n, f)


def test_no_other_parser_defines_either_method():
    """The patch is only complete while the base class is the one place they are defined."""
    from sqlglot.dialects.dialect import Dialect
    for dialect in {d for d in Dialect.classes.values() if d is not Dialect}:
        parser = dialect.parser_class
        for name in ("_parse_system_versioning_property", "_parse_data_deletion_property"):
            for klass in parser.__mro__:
                if klass is not Parser and klass is not object:
                    assert name not in vars(klass), (dialect, klass, name)


# ---- the inputs that hung ----

SHAPES = (
    "CREATE PROCEDURE p @a INT {p} ({o}) AS SELECT 1;",
    "CREATE PROCEDURE p @a INT {p} = ON ({o}) AS SELECT 1;",
    "CREATE TABLE t (x INT) WITH ({p} = ON ({o}));",
    "CREATE TABLE t (x INT) WITH ({p} = ON ({o}), MEMORY_OPTIMIZED = ON);",
    "ALTER TABLE t SET ({p} = ON ({o}));",
    "ALTER TABLE t SET ({p} = ON ({o}), LOCK_ESCALATION = AUTO);",
)
OPTIONS = (
    "x",
    "x, y",
    "x = 1",
    "x (y)",
    "(x)",
    "(x, (y))",
    "((x))",
    ")",
    "HISTORY_TABLE = dbo.h, x",
    "x, HISTORY_TABLE = dbo.h",
    "FILTER_COLUMN = c, x",
    "x, RETENTION_PERIOD = 1 WEEK",
    "HISTORY_TABLE",
    "DATA_CONSISTENCY_CHECK",
    "DATA_CONSISTENCY_CHECK = ON, x",
    "1",
    "'x'",
    "[x]",
    "@x",
    "SELECT",
)


@pytest.mark.parametrize("sql", [
    "CREATE PROCEDURE p @a INT SYSTEM_VERSIONING (x) AS SELECT 1;",
    "CREATE PROCEDURE p @a INT DATA_DELETION (x) AS SELECT 1;",
    "CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = ON (x));",
])
def test_the_ticket_repros_are_passed_through_as_written(sql):
    result = run(sql)
    assert result.declines
    assert result.text == sql


@pytest.mark.parametrize("level", (ErrorLevel.IGNORE, ErrorLevel.WARN))
@pytest.mark.parametrize("prop", ("SYSTEM_VERSIONING", "DATA_DELETION"))
def test_a_parser_that_does_not_raise_still_stops(prop, level):
    """With an error level that records the error and goes on, the loop must still end."""
    sql = f"CREATE TABLE t (x INT) WITH ({prop} = ON (x))"
    timed(lambda: sqlglot.parse_one(sql, dialect="tsql", error_level=level), sql)


@pytest.mark.parametrize("prop", ("SYSTEM_VERSIONING", "DATA_DELETION"))
@pytest.mark.parametrize("shape", SHAPES)
def test_an_unknown_option_in_each_place_returns(shape, prop):
    for options in OPTIONS:
        sql = shape.format(p=prop, o=options)
        first = run(sql)
        if first.declines:
            assert first.text == sql, sql
        assert run(first.text).text == first.text, sql


@pytest.mark.parametrize("sql", [
    "CREATE TABLE t (x INT) SYSTEM_VERSIONING = ON (x);",
    "CREATE TABLE t (x INT) DATA_DELETION = ON (x);",
])
def test_the_decline_is_a_parse_error(sql):
    result = run(sql)
    assert [d.reason for d in result.declines] == ["parse error"]
    assert result.text == sql


@pytest.mark.parametrize("prop", ("SYSTEM_VERSIONING", "DATA_DELETION"))
def test_an_unknown_option_is_declined_where_the_statement_is_otherwise_valid(prop):
    for sql in (f"CREATE TABLE t (x INT) WITH ({prop} = ON (x));",
                f"CREATE PROCEDURE p @a INT {prop} (x, y) AS SELECT 1;"):
        result = run(sql)
        assert result.declines, sql
        assert result.text == sql


@pytest.mark.parametrize("sql", [
    "CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = ON (HISTORY_TABLE = dbo.h,",
    "CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = ON (x",
    "CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = ON (x,",
    "CREATE TABLE t (x INT) WITH (DATA_DELETION = ON (FILTER_COLUMN = c, x",
    "CREATE TABLE t (x INT) WITH (DATA_DELETION = ON (x, ",
    "CREATE PROCEDURE p @a INT SYSTEM_VERSIONING (x",
    "CREATE PROCEDURE p @a INT DATA_DELETION (",
    "ALTER TABLE t SET (DATA_DELETION = ON (x",
])
def test_a_missing_close_parenthesis_returns(sql):
    result = run(sql)
    assert result.declines
    assert result.text == sql


# ---- valid input is laid out as on main, byte for byte ----

VALID = (
    ('CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = ON (HISTORY_TABLE = dbo.h, DATA_CONSISTENCY_CHECK = ON, HISTORY_RETENTION_PERIOD = 6 MONTHS));',
     'CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = ON (HISTORY_TABLE = dbo.h, DATA_CONSISTENCY_CHECK = ON, HISTORY_RETENTION_PERIOD = 6 MONTHS));',
     ('table property: WITH SYSTEM VERSIONING',)),
    ('CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = ON);',
     'CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = ON);',
     ('table property: WITH SYSTEM VERSIONING',)),
    ('CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = OFF);',
     'CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = OFF);',
     ('table property: WITH SYSTEM VERSIONING',)),
    ('CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = ON (HISTORY_TABLE = dbo.h,));',
     'CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = ON (HISTORY_TABLE = dbo.h,));',
     ('table property: WITH SYSTEM VERSIONING',)),
    ('CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = ON (HISTORY_TABLE = dbo.h',
     'CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = ON (HISTORY_TABLE = dbo.h',
     ('parse error',)),
    ('CREATE TABLE t (x INT) WITH (DATA_DELETION = ON (FILTER_COLUMN = c, RETENTION_PERIOD = 1 WEEK));',
     'CREATE TABLE t (x INT) WITH (DATA_DELETION = ON (FILTER_COLUMN = c, RETENTION_PERIOD = 1 WEEK));',
     ('table property: DATA DELETION',)),
    ('CREATE TABLE t (x INT) WITH (DATA_DELETION = OFF);',
     'CREATE TABLE t (x INT) WITH (DATA_DELETION = OFF);',
     ('table property: DATA DELETION',)),
    ('ALTER TABLE t SET (SYSTEM_VERSIONING = ON (HISTORY_TABLE = dbo.h));',
     'ALTER TABLE t SET (SYSTEM_VERSIONING=ON(HISTORY_TABLE=dbo.h));',
     ()),
    ('ALTER TABLE t SET (DATA_DELETION = ON (FILTER_COLUMN = c, RETENTION_PERIOD = 1 WEEK));',
     'ALTER TABLE t SET (DATA_DELETION=ON(FILTER_COLUMN=c, RETENTION_PERIOD=1 WEEK));',
     ()),
    ('ALTER TABLE t SET (SYSTEM_VERSIONING = OFF);',
     'ALTER TABLE t SET (SYSTEM_VERSIONING=OFF);',
     ()),
    ('CREATE PROCEDURE p @a INT AS SELECT 1;',
     'CREATE PROCEDURE p @a INT AS\nSELECT 1;',
     ()),
)


PINNED = tuple((sql, sql, (reason,)) for sql, reason in (
    ("CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = ON (,));", "table property: WITH SYSTEM VERSIONING"),
    ("CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = ON (HISTORY_TABLE = dbo.h,,));", "table property: WITH SYSTEM VERSIONING"),
    ("CREATE TABLE t (x INT) WITH (DATA_DELETION = ON (,FILTER_COLUMN = c));", "table property: DATA DELETION"),
))


@pytest.mark.parametrize("sql, text, reasons", VALID + PINNED)
def test_valid_input_is_laid_out_as_before(sql, text, reasons):
    result = run(sql)
    assert result.text == text
    assert tuple(d.reason for d in result.declines) == reasons


TREES = (       # the property's arguments and the statement as sqlglot 30.14 wrote them
    ("CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = ON (HISTORY_TABLE = dbo.h, DATA_CONSISTENCY_CHECK = ON, HISTORY_RETENTION_PERIOD = 6 MONTHS))",
     "WithSystemVersioningProperty",
     {"on": True, "with_": True, "this": "dbo.h", "data_consistency": "ON",
      "retention_period": "6 MONTHS"},
     "CREATE TABLE t (x INTEGER) WITH(SYSTEM_VERSIONING=ON(HISTORY_TABLE=dbo.h, DATA_CONSISTENCY_CHECK=ON, HISTORY_RETENTION_PERIOD=6 MONTHS))"),
    ("CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = OFF)", "WithSystemVersioningProperty",
     {"on": False, "with_": True}, "CREATE TABLE t (x INTEGER) WITH(SYSTEM_VERSIONING=OFF)"),
    ("CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = ON)", "WithSystemVersioningProperty",
     {"on": True, "with_": True}, "CREATE TABLE t (x INTEGER) WITH(SYSTEM_VERSIONING=ON)"),
    ("CREATE TABLE t (x INT) WITH (SYSTEM_VERSIONING = ON (HISTORY_TABLE = dbo.h,))",
     "WithSystemVersioningProperty", {"on": True, "with_": True, "this": "dbo.h"},
     "CREATE TABLE t (x INTEGER) WITH(SYSTEM_VERSIONING=ON(HISTORY_TABLE=dbo.h))"),
    ("CREATE TABLE t (x INT) WITH (DATA_DELETION = ON (FILTER_COLUMN = c, RETENTION_PERIOD = 1 WEEK))",
     "DataDeletionProperty", {"on": True, "filter_column": "c", "retention_period": "1 WEEK"},
     "CREATE TABLE t (x INTEGER) DATA_DELETION=ON(FILTER_COLUMN=c, RETENTION_PERIOD=1 WEEK)"),
    ("CREATE TABLE t (x INT) WITH (DATA_DELETION = OFF)", "DataDeletionProperty", {"on": False},
     "CREATE TABLE t (x INTEGER) DATA_DELETION=OFF"),
)


@pytest.mark.parametrize("sql, kind, args, written", TREES)
def test_a_valid_option_list_parses_to_the_same_tree(sql, kind, args, written):
    tree = sqlglot.parse_one(sql, dialect="tsql")
    prop = tree.args["properties"].expressions[0]
    assert type(prop).__name__ == kind
    assert {k: (v.sql("tsql") if hasattr(v, "sql") else v) for k, v in prop.args.items()} == args
    assert tree.sql("tsql") == written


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
            "stock = Parser._parse_system_versioning_property\n"
            "if sys.argv[1] == 'wrapped':\n"
            "    Parser._parse_system_versioning_property = wrap(stock)\n"
            "before = Parser._parse_system_versioning_property\n"
            "from sqlalign import versioningloop\n"
            "print(Parser._parse_system_versioning_property is before)")
    for how, kept in (("wrapped", True), ("stock", not True)):
        out = subprocess.run([sys.executable, "-c", code, how, str(tmp_path)],
                             capture_output=True, text=True,
                             timeout=120, check=True).stdout.strip()
        assert out == str(kept), how


def test_a_method_with_no_code_object_takes_the_unreadable_path(monkeypatch):
    """A compiled method has no `__code__`."""
    monkeypatch.setattr(Parser, "_parse_system_versioning_property", len)
    assert versioningloop._is_stock("_parse_system_versioning_property") is False
