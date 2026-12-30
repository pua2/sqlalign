"""A T-SQL routine header sqlglot's property loop cannot finish never hangs the run.

On sqlglot 30.14 and 30.15 (the locked one is 30.14) `CREATE` reads function
properties after a routine's header in a loop, and four property words (`COPY`,
`PARTITION`, `AUTO`, `CALLED`) that are not followed by the rest of their property
(`GRANTS`, `OF`, `REFRESH`, `ON NULL INPUT`) are read again for ever. `propertyloop`
makes that a parse error on those two releases, as sqlglot 30.16 does, so the statement
is passed through like any other that does not parse. These tests run on every release in
the range; on 30.16 and later the override is not installed and the parse error is
sqlglot's own.

The time limit is `signal.setitimer`: a hang is a test failure, not a stuck suite.
"""
import signal
import subprocess
import sys

import pytest
import sqlglot
from sqlglot.dialects.tsql import TSQL

from sqlalign import format_result, propertyloop
from sqlalign.keywords import KEYWORDS

LIMIT = 8.0         # seconds; a formatted procedure takes well under one
LOOPS = propertyloop._version(sqlglot.__version__) < (30, 16)       # the first release that raises


class _Hung(BaseException):
    """Not an `Exception`: sqlglot's parser catches those and would swallow the alarm."""


def _alarm(signum, frame):
    raise _Hung


def run(sql: str):
    """`format_result(sql)` on T-SQL, failing the test if it does not return in time."""
    previous = signal.signal(signal.SIGALRM, _alarm)
    signal.setitimer(signal.ITIMER_REAL, LIMIT)
    try:
        return format_result(sql, dialect="tsql")
    except _Hung:
        pytest.fail(f"did not return within {LIMIT} s: {sql!r}")
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)
        signal.signal(signal.SIGALRM, previous)


# ---- the override: where it is installed and where it is not ----

@pytest.mark.parametrize("text, expected", [
    ("30.14.0", (30, 14, 0)), ("30.15.2", (30, 15, 2)), ("30.16.0", (30, 16, 0)),
    ("31.0.0rc1", (31, 0)), ("30.9", (30, 9)),
])
def test_version_reading(text, expected):
    assert propertyloop._version(text) == expected


def test_installed_only_where_sqlglot_loops_and_tsql_inherits_it():
    patched = propertyloop._parse_function_properties
    assert (TSQL.Parser._parse_function_properties is patched) == LOOPS


def test_importing_the_parse_cache_alone_installs_it():
    code = ("import sqlalign.sqlcache, sqlglot\n"
            "from sqlglot.dialects.tsql import TSQL\n"
            "from sqlalign import propertyloop\n"
            "print(TSQL.Parser._parse_function_properties"
            " is propertyloop._parse_function_properties)")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         timeout=120, check=True).stdout.strip()
    assert out == str(LOOPS)


# ---- the inputs ----

def declined(sql: str):
    """The result of `sql`, which must be passed through, as written, with a reason."""
    result = run(sql)
    assert result.declines, sql
    return result


@pytest.mark.parametrize("sql", [
    "CREATE PROCEDURE p @a COPY AS SELECT 1;",
    "CREATE PROCEDURE p @a PARTITION AS SELECT 1;",
    "CREATE PROCEDURE p @a INT COPY AS SELECT 1;",
    "CREATE PROCEDURE p @a INT AUTO AS SELECT 1;",
    "CREATE PROCEDURE p @a INT CALLED AS SELECT 1;",
    "CREATE PROCEDURE p @a INT OUTPUT COPY AS SELECT 1;",
    "CREATE PROCEDURE p @a INT = 1 COPY AS SELECT 1;",
    "CREATE PROCEDURE p (@a INT) COPY AS SELECT 1;",
    "CREATE PROCEDURE p @a INT WITH RECOMPILE PARTITION AS SELECT 1;",
    "create procedure p @b int, @a partition as select 1;",
    "CREATE PROCEDURE p DEFAULT COPY AS SELECT 1;",
    "CREATE PROCEDURE p @a INT, DEFAULT PARTITION AS SELECT 1;",
    "ALTER PROCEDURE p @a INT COPY AS SELECT 1;",
    "CREATE OR ALTER PROCEDURE p @a INT CALLED AS SELECT 1;",
])
def test_a_procedure_header_that_looped_is_passed_through_as_written(sql):
    assert declined(sql).text == sql


@pytest.mark.parametrize("sql", [
    "CREATE PROCEDURE p @a [COPY] AS SELECT 1;",
    "CREATE PROCEDURE p @a [my copy] AS SELECT 1;",
    'CREATE PROCEDURE p @a "my copy" AS SELECT 1;',
    "CREATE PROCEDURE p @a dbo.[my copy] AS SELECT 1;",
    "CREATE PROCEDURE p @a [x partition] AS SELECT 1;",
    "CREATE PROCEDURE p @b [my partition] OUTPUT AS SELECT 1;",
    "CREATE PROCEDURE p @a [copy type] AS SELECT 1;",
    "CREATE PROCEDURE p @a [ COPY] AS SELECT 1;",
    "CREATE PROCEDURE p @a [COPY ] AS SELECT 1;",
])
def test_a_property_word_inside_a_quoted_type_is_laid_out(sql):
    """In brackets or quotes it is a type's name, which is kept with them (#531)."""
    result = run(sql)
    assert not result.declines, result.declines
    assert result.text == sql.replace(" AS SELECT", " AS\nSELECT")


@pytest.mark.parametrize("sql", [
    "CREATE FUNCTION f(@a INT) RETURNS INT COPY AS BEGIN RETURN 1 END",
    "CREATE FUNCTION f(@a INT) RETURNS INT WITH SCHEMABINDING, CALLED AS BEGIN RETURN 1 END",
    "CREATE FUNCTION f(@a INT) RETURNS INT WITH SCHEMABINDING, COPY AS BEGIN RETURN 1 END",
    "ALTER FUNCTION f(@a INT) RETURNS INT PARTITION AS BEGIN RETURN 1 END",
])
def test_a_function_header_that_looped_stays_as_written(sql):
    result = declined(sql)
    assert result.text.split("AS")[0].split() == sql.split("AS")[0].split()


@pytest.mark.parametrize("sql, text", [
    ("CREATE FUNCTION f(@a INT) RETURNS COPY AS BEGIN RETURN 1 END",
     "CREATE FUNCTION f(@a INT)\nRETURNS COPY\nAS\nBEGIN\n  RETURN 1\nEND"),
    ("CREATE PROCEDURE p @a INT = COPY AS SELECT 1;",
     "CREATE PROCEDURE p @a INT = COPY AS\nSELECT 1;"),
    ("CREATE PROCEDURE p @a INT = PARTITION AS SELECT 1;",
     "CREATE PROCEDURE p @a INT = PARTITION AS\nSELECT 1;"),
    ("CREATE PROCEDURE p @a, COPY AS SELECT 1;", "CREATE PROCEDURE p @a, COPY AS\nSELECT 1;"),
    ("CREATE PROCEDURE p @a INT = @b, PARTITION AS SELECT 1;",
     "CREATE PROCEDURE p @a INT = @b, PARTITION AS\nSELECT 1;"),
    ("CREATE PROCEDURE p @a AUTO AS SELECT 1;", "CREATE PROCEDURE p @a AUTO AS\nSELECT 1;"),
    ("CREATE PROCEDURE p @a CALLED AS SELECT 1;", "CREATE PROCEDURE p @a CALLED AS\nSELECT 1;"),
    ("CREATE PROCEDURE COPY AS SELECT 1;", "CREATE PROCEDURE COPY AS\nSELECT 1;"),
    ("CREATE PROCEDURE dbo.COPY @a INT AS SELECT 1;",
     "CREATE PROCEDURE dbo.COPY @a INT AS\nSELECT 1;"),
    ("CREATE PROCEDURE p @a dbo.COPY AS SELECT 1;", "CREATE PROCEDURE p @a dbo.COPY AS\nSELECT 1;"),
    ("CREATE PROCEDURE p @a INT AS SELECT 1;", "CREATE PROCEDURE p @a INT AS\nSELECT 1;"),
])
def test_input_that_never_looped_is_laid_out_as_before(sql, text):
    result = run(sql)
    assert result.text == text
    assert not result.declines


# Each of the four words in each place a header can hold a property, bare and inside
# brackets with another word, in each routine opening.
SHAPES = (
    "CREATE PROCEDURE p @a {t} AS SELECT 1;",
    "ALTER PROCEDURE p @a {t} AS SELECT 1;",
    "CREATE OR ALTER PROCEDURE p @b INT, @a {t} AS SELECT 1;",
    "CREATE PROC p @a INT {t} AS SELECT 1;",
    "CREATE PROCEDURE p @a INT OUTPUT {t} AS SELECT 1;",
    "CREATE PROCEDURE p @a INT = 1 {t} AS SELECT 1;",
    "CREATE PROCEDURE p (@a INT) {t} AS SELECT 1;",
    "CREATE PROCEDURE p @a INT WITH RECOMPILE {t} AS SELECT 1;",
    "CREATE PROCEDURE p @a, {t} AS SELECT 1;",
    "CREATE PROCEDURE p (@a {t}) AS SELECT 1;",
    "CREATE FUNCTION f(@a INT) RETURNS INT {t} AS BEGIN RETURN 1 END",
    "CREATE FUNCTION f(@a INT) RETURNS {t} AS BEGIN RETURN 1 END",
    "CREATE FUNCTION f(@a INT) RETURNS INT WITH SCHEMABINDING, {t} AS BEGIN RETURN 1 END",
)


@pytest.mark.parametrize("word", ("COPY", "PARTITION", "AUTO", "CALLED"))
def test_each_property_word_in_each_header_place_returns(word):
    for spelling in ("{w}", "[my {w}]", "[ {w} ]", '"my {w}"'):
        for shape in SHAPES:
            sql = shape.format(t=spelling.format(w=word))
            first = run(sql)
            assert run(first.text).text == first.text, sql


def test_every_keyword_in_the_parameter_type_place_returns():
    for word in sorted(KEYWORDS["tsql"]):
        for form in ("CREATE PROCEDURE p @a {w} AS SELECT 1;",
                     "CREATE PROCEDURE p @b INT, @a [{w}] AS SELECT 1;"):
            sql = form.format(w=word)
            first = run(sql)
            assert run(first.text).text == first.text, sql
