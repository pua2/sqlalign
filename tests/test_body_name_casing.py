"""A name spelled like a keyword keeps its case inside a `$$` body (#329).

The statements the body reader cases itself (`RAISE`, `RETURN`, `:=`, `EXECUTE`,
`LOCK`, `DROP IF EXISTS`, an IF condition, a loop head, a declaration) used to case
every word on a list of keyword spellings, so `lock table Comment, Session` became
`LOCK TABLE COMMENT, SESSION`, and both safety checks passed it for the same reason.
A word is now a keyword by its position in the statement's grammar, and the token
guard reads the same positions from the text as written. All SQL is generic.
"""
import re

import pytest
import sqlglot

from sqlalign import tokenguard
from sqlalign.casing import parse_dialect
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, Style

LOWER = Style(keyword_case="lower")
DIALECTS = ["postgres", "redshift"]

# (statement as written with its names marked {a} {b}, the statement under upper case)
STATEMENTS = [
    ("lock table {a}, {b}", "LOCK TABLE {a}, {b}"),
    ("set search_path to {a}, {b}", "SET search_path TO {a}, {b}"),
    ("reset {b}", "RESET {b}"),
    ("analyze {a}", "ANALYZE {a}"),
    ("vacuum {a}", "VACUUM {a}"),
    ("listen {a}", "LISTEN {a}"),
    ("notify {a}", "NOTIFY {a}"),
    ("close {a}", "CLOSE {a}"),
    ("set role {a}", "SET ROLE {a}"),
    ("execute 'select 1' into {a}", "EXECUTE 'select 1' INTO {a}"),
    ("drop table if exists {a}, {b}", "DROP TABLE IF EXISTS {a}, {b}"),
    ("refresh materialized view {a}", "REFRESH MATERIALIZED VIEW {a}"),
    ("comment on table {a} is 'x'", "COMMENT ON TABLE {a} IS 'x'"),
    ("raise notice '%', {b}", "RAISE NOTICE '%', {b}"),
    ("return query select {b} from {a}", "RETURN QUERY SELECT {b} FROM {a}"),
    ("exit when {b}", "EXIT WHEN {b}"),
    ("assert {b}", "ASSERT {b}"),
    ("call {a}(1)", "CALL {a}(1)"),
    ("open {a} for select 1", "OPEN {a} FOR SELECT 1"),
    ("grant select on {a}, {b} to Users", "GRANT SELECT ON {a}, {b} TO Users"),
    ("revoke all on {a} from {b}", "REVOKE ALL ON {a} FROM {b}"),
    ("{b} := {a} + 1", "{b} := {a} + 1"),
    ("fetch next from {a} into {b}", "FETCH NEXT FROM {a} INTO {b}"),
    ("raise exception 'x %', {a} using errcode = 'P0001'",
     "RAISE EXCEPTION 'x %', {a} USING ERRCODE = 'P0001'"),
    ("execute format('select %s', {a}) into strict {b} using {a}",
     "EXECUTE FORMAT('select %s', {a}) INTO STRICT {b} USING {a}"),
    ("select {a} into {b} from {a}", "SELECT {a} INTO {b} FROM {a}"),
    ("select a into strict {b} from t", "SELECT a INTO STRICT {b} FROM t"),
    ("select a, b into strict {a}, {b} from t", "SELECT a, b INTO STRICT {a}, {b} FROM t"),
    ("select a, b into {a}, {b} from t", "SELECT a, b INTO {a}, {b} FROM t"),
    ("update t set a = 1 returning a into {b}", "UPDATE t SET a = 1 RETURNING a INTO {b}"),
    ("insert into t values (1) returning a into strict {a}",
     "INSERT INTO t VALUES (1) RETURNING a INTO STRICT {a}"),
    ("delete from t returning a, b into {a}, {b}", "DELETE FROM t RETURNING a, b INTO {a}, {b}"),
]
NAMES = [("Comment", "Session"), ("Rows", "Session")]


def function(body: str) -> str:
    return ("create function f() returns int language plpgsql as $$\nbegin\n"
            f"  {body}\n  return 1;\nend;\n$$;")


def change(before: str, after: str, dialect: str, style=HOUSE) -> str | None:
    """What the token guard alone says: `ast_equal` is not consulted."""
    try:
        trees = sqlglot.parse(before, read=parse_dialect(dialect))
    except sqlglot.errors.ParseError:
        trees = []
    return tokenguard.first_change(before, after, dialect, style, trees)


def statement_lines(text: str) -> list[str]:
    lines = [row.strip() for row in text.split("\n")]
    start = next(i for i, row in enumerate(lines) if row.lower() == "begin") + 1
    end = next(i for i, row in enumerate(lines) if row.lower().startswith("return 1"))
    return [row for row in lines[start:end] if row]


# Statements the engine declines for a reason of its own that #329 does not touch (a
# `FETCH` the parse rewrites, an `UPDATE ... RETURNING` whose round trip is unstable): the
# statement comes back as written, byte for byte, so no name moved either.
DECLINED = {"fetch next from {a} into {b}", "update t set a = 1 returning a into {b}"}


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize(("written", "cased"), STATEMENTS)
@pytest.mark.parametrize(("a", "b"), NAMES)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_body_statement_keeps_every_name_and_cases_its_keywords(checks, dialect, written,
                                                                  cased, a, b, case):
    sql = function(written.format(a=a, b=b) + ";")
    style = HOUSE if case == "upper" else LOWER
    r = format_sql(sql, dialect, style)
    shown = statement_lines(r.text)
    if r.declines:
        assert written in DECLINED, (written, r.declines)
        assert " ".join(shown) in (written.format(a=a, b=b) + ";", cased.format(a=a, b=b) + ";"), (
            shown)
        return
    expected = (cased if case == "upper" else written).format(a=a, b=b) + ";"
    # A select list the engine lays out has its commas in front of the rows.
    assert re.sub(r"\s+,", ",", " ".join(shown)) == expected, (written, shown, expected)
    assert format_sql(r.text, dialect, style).text == r.text


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize(("written", "cased"), STATEMENTS)
@pytest.mark.parametrize(("a", "b"), NAMES)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_the_token_guard_alone_refuses_a_recased_name_in_a_body(dialect, written, cased,
                                                                a, b, case):
    style, fold = (HOUSE, str.upper) if case == "upper" else (LOWER, str.lower)
    before = function(written.format(a=a, b=b) + ";")
    after = function((cased if case == "upper" else written).format(a=a, b=b) + ";")
    assert change(before, after, dialect, style) is None, "the keywords may be cased"
    for name in (a, b):
        # Every word of the statement but `name` stays as the layout would have it.
        moved = re.sub(rf"\b{name}\b", fold(name), after)
        if moved != after:
            assert change(before, moved, dialect, style) is not None, (before, moved)


CONTROL = [
    ("if {a} > 1 then null; end if;", "IF {a} > 1 THEN NULL; END IF;"),
    ("while {a} < 3 loop null; end loop;", "WHILE {a} < 3 LOOP NULL; END LOOP;"),
    ("for {a} in select {b} from {b} loop null; end loop;",
     "FOR {a} IN SELECT {b} FROM {b} LOOP NULL; END LOOP;"),
    ("for {a} in 1 .. {b} loop null; end loop;", "FOR {a} IN 1 .. {b} LOOP NULL; END LOOP;"),
]


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize(("written", "cased"), CONTROL)
@pytest.mark.parametrize(("a", "b"), NAMES)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_condition_or_loop_head_keeps_its_names(dialect, written, cased, a, b, case):
    style, fold = (HOUSE, str.upper) if case == "upper" else (LOWER, str.lower)
    sql = function(written.format(a=a, b=b))
    r = format_sql(sql, dialect, style)
    for name in (a, b):
        if name in sql:
            assert r.text.count(name) == sql.count(name), (sql, r.text)
    after = function((cased if case == "upper" else written).format(a=a, b=b))
    for name in (a, b):
        moved = re.sub(rf"\b{name}\b", fold(name), after)
        if moved != after:
            assert change(sql, moved, dialect, style) is not None, moved


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_declaration_keeps_its_name_and_a_user_type(dialect, case):
    style, fold = (HOUSE, str.upper) if case == "upper" else (LOWER, str.lower)
    sql = ("create function f() returns int language plpgsql as $$\ndeclare\n"
           "  Session int := 0;\n  Comment Values;\nbegin\n  return 1;\nend;\n$$;")
    r = format_sql(sql, dialect, style)
    assert "Session" in r.text and "Comment" in r.text and "Values" in r.text, r.text
    moved = sql.replace("Session int", fold("Session") + " int").replace(
        "Comment Values", f"Comment {fold('Values')}")
    assert change(sql, moved, dialect, style) is not None


def test_a_statement_that_fits_no_shape_stays_as_written_whole():
    sql = function("frobnicate Comment to Session;")
    for style in (HOUSE, LOWER):
        assert statement_lines(format_sql(sql, "postgres", style).text) == [
            "frobnicate Comment to Session;"]
    assert change(sql, sql.replace("frobnicate", "FROBNICATE"), "postgres") is not None


def test_the_guard_does_not_allow_a_name_because_it_is_spelled_like_a_keyword():
    before = function("lock table Comment, Session;")
    for name in ("Comment", "Session"):
        assert change(before, before.replace(name, name.upper()), "postgres") is not None
    assert change(before, before.replace("lock table", "LOCK TABLE"), "postgres") is None


# `select into a b from c` (Redshift) takes space-separated targets: every one is a name.
@pytest.mark.parametrize("case", ["upper", "lower"])
@pytest.mark.parametrize(("a", "b"), [*NAMES, ("Query", "Session")])
def test_a_redshift_select_into_keeps_every_target(checks, case, a, b):
    written = f"select into {a} {b} from Comment;"
    sql = function(written)
    style = HOUSE if case == "upper" else LOWER
    r = format_sql(sql, "redshift", style)
    shown = " ".join(statement_lines(r.text))
    assert shown == (f"SELECT INTO {a} {b} FROM Comment;" if case == "upper" else written)
    assert not r.declines


DECLARATIONS = [
    ("x Constant.y%type", "x Constant.y%TYPE", "x Constant.y%type"),
    ("Constant int", "Constant INT", "Constant int"),
    ("x constant int := 1", "x CONSTANT INT := 1", "x constant int := 1"),
    ("Values int", "Values INT", "Values int"),
]


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize(("written", "upper", "lower"), DECLARATIONS)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_declaration_cases_constant_only_before_a_type(checks, dialect, written, upper, lower,
                                                         case):
    sql = ("create function f() returns int language plpgsql as $$\n"
           f"declare\n  {written};\nbegin\n  return 1;\nend;\n$$;")
    style = HOUSE if case == "upper" else LOWER
    r = format_sql(sql, dialect, style)
    assert not r.declines, r.declines
    rows = [row.strip() for row in r.text.split("\n")]
    declared = rows[next(i for i, row in enumerate(rows) if row.lower() == "declare") + 1]
    assert declared == (upper if case == "upper" else lower) + ";"
    # The guard alone: the name `Constant` / `Values` is not recased.
    moved = r.text.replace("Constant", "CONSTANT" if case == "upper" else "constant")
    moved = moved.replace("Values", "VALUES" if case == "upper" else "values")
    if moved != r.text:
        assert change(sql, moved, dialect, style) is not None
