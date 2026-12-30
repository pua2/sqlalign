"""A half-typed `CREATE FUNCTION` or `CREATE PROCEDURE` header never hangs the run.

sqlglot 30.14 and 30.15 read function properties in a loop, and `COPY`, `PARTITION`,
`AUTO` and `CALLED` without the rest of their property are read again for ever, in every
dialect. `propertyloop` makes that a parse error, as sqlglot 30.16 does. These tests run on
every release in the range; on 30.16 and later the parse error is sqlglot's own.

The time limit is `signal.setitimer`: a hang is a test failure, not a stuck suite.
"""
import hashlib
import signal
import subprocess
import sys

import pytest
import sqlglot
from sqlglot.dialects.dialect import Dialect
from sqlglot.parser import Parser

from sqlalign import format_result, propertyloop

LIMIT = 8.0         # seconds; a formatted routine takes well under one
LOOPS = propertyloop._version(sqlglot.__version__) < propertyloop.FIXED_IN
DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")
OPENINGS = ("create function", "create or replace function", "create procedure")


class _Hung(BaseException):
    """Not an `Exception`: sqlglot's parser catches those and would swallow the alarm."""


def _alarm(signum, frame):
    raise _Hung


def bounded(call):
    """`call()`, failing the test if it does not return in time."""
    previous = signal.signal(signal.SIGALRM, _alarm)
    signal.setitimer(signal.ITIMER_REAL, LIMIT)
    try:
        return call()
    except _Hung:
        pytest.fail(f"did not return within {LIMIT} s")
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


def run(sql: str, dialect: str):
    return bounded(lambda: format_result(sql, dialect=dialect))


def parser_class(dialect: str) -> type:
    return Dialect.get_or_raise(dialect).parser_class


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("sql", [
    "create function f partition;",
    "create function f(a int) returns copy as begin return 1 end;",
])
def test_the_reported_statements_are_declined_and_the_rest_is_laid_out(sql, dialect):
    end = "\ngo" if dialect == "tsql" else ""      # a T-SQL routine runs to the end of its batch
    result = run(f"select a, b from t;{end}\n{sql}{end}\nselect c from u;\n", dialect)
    assert result.text.startswith("SELECT a\n")
    assert "SELECT c\n" in result.text
    if dialect == "tsql" and "returns" in sql:     # T-SQL reads `copy` as the return type
        assert not result.declines
    else:
        assert result.declines
        assert sql in result.text


@pytest.mark.parametrize("dialect", DIALECTS)
def test_every_property_word_after_the_name_and_after_returns_comes_back(dialect):
    words = sorted(parser_class(dialect).PROPERTY_PARSERS)
    assert {"AUTO", "CALLED", "COPY", "PARTITION"} <= set(words)
    for word in words:
        for opening in OPENINGS:
            for header in ("f", "f(a int) returns", "f returns"):
                for default in ("", "default "):
                    run(f"{opening} {header} {default}{word.lower()}", dialect)


@pytest.mark.parametrize("dialect", DIALECTS)
def test_a_property_that_is_complete_still_reads(dialect):
    sql = "create function f() returns int called on null input as 'x'"
    tree = bounded(lambda: sqlglot.parse_one(sql, read=dialect))
    assert "CALLED ON NULL INPUT" in tree.sql(dialect)


@pytest.mark.parametrize("dialect", DIALECTS)
def test_every_supported_dialect_gets_the_one_method(dialect):
    patched = propertyloop._parse_function_properties
    assert (parser_class(dialect)._parse_function_properties is patched) == LOOPS


@pytest.mark.skipif(not LOOPS, reason="30.16 raises for itself")
def test_the_error_is_the_one_newer_sqlglot_raises():
    with pytest.raises(sqlglot.ParseError, match="Failed to parse property 'PARTITION'"):
        bounded(lambda: sqlglot.parse_one("create function f partition", read="postgres"))


@pytest.mark.skipif(not LOOPS, reason="30.16 refuses an empty property")
@pytest.mark.parametrize("dialect", DIALECTS)
def test_an_empty_property_the_cursor_moved_past_still_parses(dialect):
    """Only a cursor that did not move is certain to loop, so nothing else may change. The
    first `with ()` is read by `_parse_properties`, the second by the patched loop."""
    tree = bounded(lambda: sqlglot.parse_one(
        "create function f() returns int with () with ()", read=dialect))
    assert tree.kind == "FUNCTION"


# ---- where the override is installed ----

def test_the_pinned_hash_is_the_stock_method_of_the_releases_that_loop():
    code = ("import hashlib, inspect\n"
            "from sqlglot.parser import Parser\n"
            "print(hashlib.sha256(inspect.getsource("
            "Parser._parse_function_properties).encode()).hexdigest())")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=120, check=True).stdout.strip()
    assert (out == propertyloop.STOCK) == LOOPS


@pytest.fixture
def restored():
    """Whatever `install()` puts on the base parser is taken off again."""
    saved = Parser.__dict__["_parse_function_properties"]
    yield
    Parser._parse_function_properties = saved


def test_nothing_is_installed_on_a_fixed_release(monkeypatch, restored):
    monkeypatch.setattr(propertyloop, "_is_stock", lambda: True)
    monkeypatch.setattr(propertyloop.sqlglot, "__version__", "30.16.0")
    assert propertyloop.install() is False
    monkeypatch.setattr(propertyloop.sqlglot, "__version__", "30.15.0")
    assert propertyloop.install() is True
    assert Parser._parse_function_properties is propertyloop._parse_function_properties


def test_a_method_that_is_not_the_copied_one_is_left_alone(monkeypatch, restored):
    monkeypatch.setattr(propertyloop.sqlglot, "__version__", "30.14.0")
    monkeypatch.setattr(propertyloop.inspect, "getsource", lambda f: "def other(): pass")
    before = Parser.__dict__["_parse_function_properties"]
    assert propertyloop.install() is False
    assert Parser.__dict__["_parse_function_properties"] is before


def test_the_copied_method_is_recognised(monkeypatch, restored):
    source = "def stock(): pass"
    monkeypatch.setattr(propertyloop.inspect, "getsource", lambda f: source)
    monkeypatch.setattr(propertyloop, "STOCK", hashlib.sha256(source.encode()).hexdigest())
    assert propertyloop._is_stock() is True


def test_an_unreadable_source_leaves_the_version_gate_to_decide(monkeypatch, restored):
    def unreadable(f):
        raise OSError

    monkeypatch.setattr(propertyloop.sqlglot, "__version__", "30.14.0")
    monkeypatch.setattr(propertyloop.inspect, "getsource", unreadable)
    assert propertyloop.install() is True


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
            "stock = Parser._parse_function_properties\n"
            "if sys.argv[1] == 'wrapped':\n"
            "    Parser._parse_function_properties = wrap(stock)\n"
            "before = Parser._parse_function_properties\n"
            "from sqlalign import propertyloop\n"
            "print(Parser._parse_function_properties is before)")
    for how, kept in (("wrapped", True), ("stock", not LOOPS)):
        out = subprocess.run([sys.executable, "-c", code, how, str(tmp_path)],
                             capture_output=True, text=True,
                             timeout=120, check=True).stdout.strip()
        assert out == str(kept), how


def test_a_method_with_no_code_object_takes_the_unreadable_path(monkeypatch):
    """A compiled method has no `__code__`."""
    monkeypatch.setattr(Parser, "_parse_function_properties", len)
    assert propertyloop._is_stock() is True
