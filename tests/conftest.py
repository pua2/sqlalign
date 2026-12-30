import sys
from pathlib import Path

# tomllib is stdlib only from 3.11. Registering tomli under that name here --
# conftest imports before any test module -- lets every test write a plain
# `import tomllib` and still run on 3.10, instead of each module carrying its
# own shim and the one that forgets breaking only on the 3.10 CI leg.
try:
    import tomllib
except ModuleNotFoundError:            # Python 3.10
    import tomli as tomllib
sys.modules.setdefault("tomllib", tomllib)

import pytest  # noqa: E402  (after the tomllib shim above)


@pytest.fixture(autouse=True)
def _private_cache(tmp_path_factory, monkeypatch):
    """Every test gets a cache directory of its own. The default one is the
    user's, which a test run must not write into, and a cache shared between
    tests would answer one test's run from another's."""
    monkeypatch.setenv("SQLALIGN_CACHE_DIR", str(tmp_path_factory.mktemp("cache")))
    monkeypatch.setenv("SQLALIGN_CACHE_SECRET", "test-secret-" + "x" * 32)


FIXTURES = Path(__file__).parent / "fixtures"
SAMPLES = sorted(p.stem for p in (FIXTURES / "expected").glob("*.sql"))
DIALECTS = {
    "15": "redshift",
    # T-SQL goldens: TOP + brackets, CREATE TABLE, a BEGIN/END
    # procedure, and GO batches. They pin the dialect's style byte-exact, the
    # same way the postgres samples pin the house style.
    "26": "tsql", "27": "tsql", "28": "tsql", "29": "tsql",
    # Snowflake: QUALIFY, DATEADD, CTAS and MERGE; `//` comments, `$$` strings
    # and DDL defaults.
    "30": "snowflake", "31": "snowflake",
    # Databricks: backticks, GROUP BY ALL, DATE_SUB, INTERVAL, MERGE *; `"..."`
    # strings and USING delta / TBLPROPERTIES DDL.
    "32": "databricks", "33": "databricks",
    # Comments that used to decline the statement: between clauses and CTEs,
    # in a CREATE TABLE and a MERGE, and after a T-SQL body statement.
    "37": "redshift", "38": "tsql",
    # T-SQL 1.8: FOR XML, MERGE OUTPUT, join hints, SCHEMABINDING and a CTE column list;
    # Routines and script blocks: test_tsql_coverage_1_8 (the golden suites parse whole files).
    "39": "tsql",
    # Postgres and Redshift statements 1.7 declined (#308); 41 and 43 are Postgres.
    "42": "redshift", "44": "redshift",
}

# Every golden is implemented, so the per-task `IMPLEMENTED` set and the
# strict-xfail scaffolding (`xfail_unless`) it fed have been retired: all of
# SAMPLES runs as plain, must-pass params.


def load_pair(sid: str) -> tuple[str, str]:
    return ((FIXTURES / "input" / f"{sid}.sql").read_text(),
            (FIXTURES / "expected" / f"{sid}.sql").read_text())


# ---- helpers more than two test files share; each imports the one it wants by name ----

def fmt(sql, style=None, dialect="postgres"):
    """The formatted text, of input that must not be declined."""
    from sqlalign.formatter import format_sql

    result = format_sql(sql, dialect, style) if style else format_sql(sql, dialect)
    assert result.warnings == [], f"declined: {result.warnings}"
    return result.text


def fmt_dialect(sql, dialect="postgres"):
    """`fmt` in the house style, for a file whose second argument is the dialect."""
    return fmt(sql, dialect=dialect)


def format_all(sql, dialect):
    """The layout of the whole file under the house style, before any later pass."""
    from sqlalign import formatter
    from sqlalign.casing import render_style
    from sqlalign.style import HOUSE

    with render_style(HOUSE):
        return formatter._format_all(sql, dialect, HOUSE)


def format_public(sql, style, dialect="postgres"):
    """The library's own result, of input that must not be declined."""
    from sqlalign import format_result

    result = format_result(sql, dialect=dialect, style=style)
    assert not result.declines, result.declines
    return result.text


def out_settings(sql, dialect="postgres", **settings):
    """The text under a style of `settings`, of input that must not be declined."""
    return out_styled(sql, dialect, **settings)


def out_styled(sql, dialect="postgres", style=None, **settings):
    """`out_settings`, or under `style` where one is given."""
    from sqlalign.formatter import format_sql
    from sqlalign.style import Style

    result = format_sql(sql, dialect, style or Style(**settings))
    assert not result.declines, result.warnings
    return result.text


@pytest.fixture(params=["real", "ast_equal stubbed"])
def checks(request, monkeypatch):
    """The layout is held to the tree check as shipped, and with it stubbed out so only
    the token guard stands between the layout and a changed word or name."""
    if request.param != "real":
        monkeypatch.setattr("sqlalign.formatter.ast_equal", lambda *args, **kwargs: True)
        monkeypatch.setattr("sqlalign.formatter.trees_equal", lambda *args, **kwargs: True)
    return request.param
