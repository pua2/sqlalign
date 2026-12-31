"""A name spelled like a keyword keeps its case in a statement sqlglot reads in part as raw
text (#329 re-review): an `ALTER TABLE` whose `DROP name` action it cannot read, and a
`SET` whose value it reads as a bare word. Both checks, the tree check as shipped and with it
stubbed out, must leave the name as written, and the token guard alone must refuse a change
of case in it. All SQL is generic."""
import pytest
import sqlglot

from sqlalign import tokenguard
from sqlalign.casing import parse_dialect
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, Style

LOWER = Style(keyword_case="lower")
NAMES = ["Session", "Values", "Query", "Comment"]


def guard(before: str, after: str, dialect: str, style=HOUSE) -> str | None:
    try:
        trees = sqlglot.parse(before, read=parse_dialect(dialect))
    except sqlglot.errors.SqlglotError:
        trees = [None]
    return tokenguard.first_change(before, after, dialect, style, trees)


# (as written, under upper case): the shorthand `DROP name` of PostgreSQL and Redshift
DROPS = [
    ("alter table t drop {a};", "ALTER TABLE t DROP {a};"),
    ("alter table t drop {a} restrict;", "ALTER TABLE t DROP {a} RESTRICT;"),
    ("alter table t drop if exists {a} cascade;", "ALTER TABLE t DROP IF EXISTS {a} CASCADE;"),
    ("alter table only t drop {a};", "ALTER TABLE ONLY t DROP {a};"),
    ("alter table t drop column {a};", "ALTER TABLE t DROP COLUMN {a};"),
    ("alter table t drop column if exists {a} cascade;",
     "ALTER TABLE t DROP COLUMN IF EXISTS {a} CASCADE;"),
]


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
@pytest.mark.parametrize(("written", "cased"), DROPS)
@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_the_name_after_drop_keeps_its_case_and_the_keywords_take_the_style(
        checks, dialect, written, cased, name, case):
    style = HOUSE if case == "upper" else LOWER
    sql = written.format(a=name)
    result = format_sql(sql, dialect, style)
    assert not result.declines, result.declines
    assert result.text == (cased if case == "upper" else written).format(a=name)
    assert format_sql(result.text, dialect, style).text == result.text
    shouted = format_sql(cased.format(a=name), dialect, style).text
    assert shouted == (cased if case == "upper" else written).format(a=name)


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_raw_action_beside_others_keeps_every_name_as_written(checks, dialect, name, case):
    style = HOUSE if case == "upper" else LOWER
    sql = f"alter table t drop {name}, add {name}x int;"
    result = format_sql(sql, dialect, style)
    # Version by version sqlglot reads these actions as raw text (words as written) or as
    # actions (keywords cased); either way the names stand as written.
    assert result.text.lower() == sql.lower(), result.text
    assert f" {name}," in result.text and f" {name}x " in result.text, result.text


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
@pytest.mark.parametrize("name", NAMES)
def test_the_guard_alone_refuses_a_name_after_drop_that_changes_case(dialect, name):
    before = f"alter table t drop {name};"
    for after in (f"ALTER TABLE t DROP {name.upper()};", f"alter table t drop {name.lower()};"):
        assert guard(before, after, dialect) is not None
    assert guard(before, f"ALTER TABLE t DROP {name};", dialect) is None


@pytest.mark.parametrize(("dialect", "before", "after"), [
    ("postgres", "set Comment to Values;", "SET Comment TO VALUES;"),
    ("postgres", "set Comment to Values;", "SET Comment TO values;"),
    ("postgres", "set x = Query;", "SET x = QUERY;"),
    ("tsql", "set @a = Session", "SET @a = SESSION"),
    ("tsql", "set @a = Session", "SET @a = session"),
])
def test_the_guard_alone_refuses_a_set_value_that_changes_case(dialect, before, after):
    assert guard(before, after, dialect) is not None


@pytest.mark.parametrize(("dialect", "before", "after"), [
    ("postgres", "set Comment to Values;", "SET Comment TO Values;"),
    ("tsql", "set @a = Session", "SET @a = Session"),
    ("tsql", "set nocount on", "SET NOCOUNT ON"),
])
def test_the_guard_alone_passes_the_keywords_of_a_set_cased(dialect, before, after):
    assert guard(before, after, dialect) is None


@pytest.mark.parametrize(("dialect", "written", "cased"), [
    ("postgres", "set Comment to Values;", "SET Comment TO Values;"),
    ("postgres", "set x = Query;", "SET x = Query;"),
    ("tsql", "set @a = Session", "SET @a = Session"),
])
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_set_value_keeps_its_case_with_either_check_stubbed(checks, dialect, written, cased,
                                                              case):
    style = HOUSE if case == "upper" else LOWER
    result = format_sql(written, dialect, style)
    assert result.text in (cased if case == "upper" else written, written), result.text
    for word in ("Values", "Query", "Session"):
        assert (word in written) == (word in result.text)
