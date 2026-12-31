"""Review fixes for #309: names are never recased, in either keyword case, and a date
part, option or built-in call is cased the same way on every path.

All SQL is generic.
"""
import pytest
import sqlglot

from sqlalign import tokenguard
from sqlalign.casing import parse_dialect
from sqlalign.formatter import ast_equal, format_sql
from sqlalign.style import HOUSE, Style

LOWER = Style(keyword_case="lower")
NAMES = ["Comment", "Session", "Select", "Values", "User", "Table"]


def change(before: str, after: str, dialect: str, style=HOUSE) -> str | None:
    try:
        trees = sqlglot.parse(before, read=parse_dialect(dialect))
    except sqlglot.errors.ParseError:
        trees = []                              # the guard must hold without a tree too
    return tokenguard.first_change(before, after, dialect, style, trees)


# ---- GRANT and REVOKE: a name is a name in every list position ---------------

SHAPES = [
    "grant select on {n}, {n}x, {n}y to Reader;",
    "grant select on A, {n}, B to Reader;",
    "grant select on A, B, {n} to Reader;",
    "grant select on table A, {n} to Reader;",
    "grant usage on schema {n}, App to r;",
    "grant usage on schema App, {n} to r;",
    "grant select on all tables in schema {n} to r;",
    "grant select on all tables in schema App to {n};",
    "grant select on all tables in schema App to A, {n};",
    "grant select on all tables in schema App to group {n};",
    "revoke select on all tables in schema App from {n}, B;",
    "grant select on all tables in schema App to r with grant option;",
]


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("shape", [s for s in SHAPES if not s.startswith("revoke")])
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_grant_keeps_every_name_as_written(shape, name, case):
    sql = shape.format(n=name)
    style = HOUSE if case == "upper" else LOWER
    r = format_sql(sql, "postgres", style)
    assert not r.declines, (sql, r.declines)
    for part in (name, name + "x", name + "y"):
        if part in sql:
            assert part in r.text, (sql, r.text)
    assert format_sql(r.text, "postgres", style).text == r.text


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("shape", SHAPES[:11])
def test_the_token_guard_alone_rejects_a_recased_grant_name(shape, name):
    sql = shape.format(n=name)
    for style, recase in ((HOUSE, str.upper), (LOWER, str.lower)):
        changed = sql.replace(name, recase(name))
        if changed != sql:
            assert change(sql, changed, "postgres", style) is not None, changed


def test_the_tree_comparison_rejects_a_recased_grant_name():
    assert not ast_equal("grant select on all tables in schema Comment to r;",
                         "GRANT SELECT ON ALL TABLES IN SCHEMA COMMENT TO r;", "postgres")
    assert ast_equal("grant select on all tables in schema Comment to r;",
                     "GRANT SELECT ON ALL TABLES IN SCHEMA Comment TO r;", "postgres")


def test_grant_privileges_and_options_are_all_cased():
    r = format_sql("grant all privileges on all sequences in schema s to User "
                   "with grant option;", "postgres")
    assert r.text == "GRANT ALL PRIVILEGES ON ALL SEQUENCES IN SCHEMA s TO User WITH GRANT OPTION;"


# ---- date-part units: cased by position on every path, never a same-spelled name -------

UNIT_SQL = ("select datepart({u}, d), datediff({u}, a, b), dateadd({u}, 1, d) from t")


@pytest.mark.parametrize("unit", ["month", "Day", "dd", "YY"])
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_every_unit_of_a_normally_formatted_statement_is_cased_alike(unit, case):
    style = HOUSE if case == "upper" else LOWER
    text = format_sql(UNIT_SQL.format(u=unit).replace("select", "SELECT" if case == "lower"
                                                      else "select"), "tsql", style).text
    shown = unit.upper() if case == "upper" else unit.lower()
    for call in ("datepart", "datediff", "dateadd"):
        call = call.upper() if case == "upper" else call
        assert f"{call}({shown}," in text, text


def test_a_unit_is_cased_beside_a_json_key_and_a_name_that_spell_it():
    r = format_sql("select extract(month from d), j->>'month', interval '1' day from t;",
                   "postgres")
    assert "EXTRACT(MONTH FROM d)" in r.text and "'month'" in r.text
    assert [d.kind for d in r.declines] == ["layout"]
    r = format_sql("select v:month, extract(month from d), a rlike 'x' from t;", "databricks")
    assert "v:month" in r.text and "EXTRACT(MONTH FROM d)" in r.text
    assert [d.kind for d in r.declines] == ["layout"]
    r = format_sql("select datediff(day, month, b), month from t", "tsql")
    assert "DATEDIFF(DAY, month, b)" in r.text and ", month" in r.text


def test_the_token_guard_alone_lets_a_unit_change_case_and_nothing_else():
    sql = "select extract(month from d), j->>'month' from t"
    assert change(sql, "select extract(MONTH from d), j->>'month' from t", "postgres") is None
    assert change("select datepart(month, month) from t",
                  "select datepart(month, MONTH) from t", "tsql") is not None


# ---- plpgsql: a variable called strict, nulls or within; built-ins in both cases -------

H = "create function f() returns int language plpgsql as $$\n{}\n$$;"


@pytest.mark.parametrize("name", ["strict", "nulls", "Within"])
@pytest.mark.parametrize("style", [HOUSE, LOWER])
def test_a_variable_named_like_a_context_keyword_is_not_declined(name, style):
    body = f"declare {name} int; begin {name} := 1; return {name}; end;"
    r = format_sql(H.format(body), "postgres", style)
    assert not r.declines and f"{name} :=" in r.text


def test_a_context_keyword_is_cased_beside_its_partner_word():
    body = ("begin return (select percentile_cont(0.5) within group (order by a nulls first)"
            " from t); end;")
    assert "WITHIN GROUP (ORDER BY a NULLS FIRST)" in format_sql(H.format(body), "postgres").text


def test_built_in_calls_in_a_body_are_cased_under_upper_and_names_are_not():
    body = ("declare Count int; begin select count(*) into strict Count from t group by a; "
            "return coalesce(Count, 0); end;")
    text = format_sql(H.format(body), "postgres").text
    assert "SELECT COUNT(*) INTO STRICT Count" in text and "RETURN COALESCE(Count, 0)" in text


# ---- COPY: whole, in both cases; never a WITH the author did not write -------------------

COPIES = [
    ("redshift", "copy t from 's3://b/k' iam_role default csv ignoreheader 1;",
     "COPY t FROM 's3://b/k' IAM_ROLE DEFAULT CSV IGNOREHEADER 1;"),
    ("postgres", "copy t from '/f' (format csv, force_not_null (MyCol));",
     "COPY t FROM '/f' (FORMAT CSV, FORCE_NOT_NULL (MyCol));"),
    ("postgres", "copy t from '/f' csv header;", "COPY t FROM '/f' CSV HEADER;"),
    ("postgres", "copy t (a, Csv) from '/f' with (format csv);",
     "COPY t (a, Csv) FROM '/f' WITH (FORMAT CSV);"),
    ("snowflake", "copy into t from @s file_format = (type=csv);",
     "COPY INTO t FROM @s FILE_FORMAT = (TYPE=CSV);"),
]


@pytest.mark.parametrize(("dialect", "sql", "expected"), COPIES)
def test_a_copy_is_cased_whole_without_new_words(dialect, sql, expected):
    r = format_sql(sql, dialect)
    assert r.text == expected and not r.declines
    low = format_sql(r.text, dialect, LOWER)
    assert not low.declines and low.text.replace("MyCol", "mycol").lower() == (
        expected.lower())


# ---- R25 leftover, and the T-SQL INSERT after a CTE ----------------------------------

def test_a_function_property_is_named_in_words():
    r = format_sql("create function dbo.f(@a int) returns int with called on null input "
                   "as begin return @a end", "tsql")
    assert [d.reason for d in r.declines] == ["CREATE FUNCTION: CALLED ON NULL INPUT"]


def test_an_insert_after_a_cte_is_found_by_its_own_token():
    for sql in ("with c as (select 1 as a) insert @r select a from c;",
                "with c as (select 1 as a) insert into t select a from c;"):
        r = format_sql(sql, "tsql")
        assert not r.declines and ("INSERT @r" in r.text or "INSERT INTO t" in r.text), r.text


def test_the_check_hint_does_not_contradict_itself(tmp_path, capsys):
    from sqlalign.cli import main
    path = tmp_path / "a.sql"
    path.write_text("select a ^ 2 from s where b = 1;\n")
    main(["--check", "--dialect", "postgres", str(path)])
    err = capsys.readouterr().err
    assert "--max-declines 0" in err and "passed through unformatted" not in err


# ---- second review: AS/BY names, principal kinds, Snowflake kinds, per-dialect units ----

GRANTS_2 = [
    ("tsql", "grant select on Comment to Session with grant option as Admin;"),
    ("postgres", "grant select on all tables in schema App to Session granted by Select;"),
    ("snowflake", "grant select on all tables in schema Comment to role Session;"),
    ("snowflake", "grant role Comment to user Session;"),
    ("redshift", "grant role Comment to Session;"),
    ("snowflake", "grant usage on warehouse Comment to role Session;"),
    ("snowflake", "grant select on future tables in schema Comment to database role Session;"),
    ("snowflake", "grant ownership on table Comment to role Session copy current grants;"),
]


@pytest.mark.parametrize(("dialect", "sql"), GRANTS_2)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_grant_name_after_as_by_or_a_principal_kind_is_kept(dialect, sql, case):
    style = HOUSE if case == "upper" else LOWER
    r = format_sql(sql, dialect, style)
    assert not r.declines, r.declines
    for name in ("Comment", "Session", "Admin", "Select"):
        assert (name in r.text) == (name in sql), r.text
    assert format_sql(r.text, dialect, style).text == r.text


@pytest.mark.parametrize(("dialect", "sql", "recased"), [
    ("tsql", "grant select on t to r with grant option as Admin;",
     "grant select on t to r with grant option as ADMIN;"),
    ("snowflake", "grant select on all tables in schema s to role Session;",
     "grant select on all tables in schema s to role SESSION;"),
])
def test_the_token_guard_alone_rejects_a_recased_name_after_a_kind_or_as(dialect, sql, recased):
    assert change(sql, recased, dialect) is not None


def test_a_role_grant_and_a_copy_value_are_cased_whole():
    assert format_sql("grant role r to Session;", "redshift").text == "GRANT ROLE r TO Session;"
    r = format_sql("copy into t from @s file_format = (type=csv) on_error = continue;",
                   "snowflake")
    assert r.text == "COPY INTO t FROM @s FILE_FORMAT = (TYPE=CSV) ON_ERROR = CONTINUE;"


@pytest.mark.parametrize("dialect", ["postgres", "databricks"])
def test_a_bare_first_argument_of_date_part_and_date_trunc_is_a_column(dialect):
    r = format_sql("select date_trunc(Day, d), date_part(Month, d) from t", dialect)
    assert "date_trunc(Day, d)" in r.text.replace("DATE_TRUNC", "date_trunc") and "Month" in r.text
    assert "MONTH" not in r.text and "DAY" not in r.text.replace("TODAY", "")


@pytest.mark.parametrize("dialect", ["postgres", "databricks", "redshift", "snowflake"])
def test_extract_cases_its_unit_in_every_dialect(dialect):
    assert "EXTRACT(MONTH FROM d)" in format_sql("select extract(month from d) from t",
                                                 dialect).text


def test_the_token_guard_alone_does_not_let_a_postgres_column_change_case():
    assert change("select date_trunc(Day, d) from t", "select date_trunc(DAY, d) from t",
                  "postgres") is not None
    assert change("select datepart(Day, d) from t", "select datepart(DAY, d) from t",
                  "tsql") is None


def test_a_date_part_name_kept_under_lower_and_the_same_outcome_in_both_cases():
    for style in (HOUSE, LOWER):
        r = format_sql("select datepart(Unit_Col, x), dateadd(D, 1, d) from t", "tsql", style)
        assert not r.declines, r.warnings                  # `D` stays `D` (#531)
        assert "Unit_Col" in r.text and "dateadd(d, 1, d)" in r.text.lower()


def test_truncate_keeps_its_table_word_as_written_and_names_nothing_wrong():
    r = format_sql("truncate comment, session", "tsql")
    assert r.text == "TRUNCATE comment, session" and not r.declines
    assert format_sql("truncate table comment", "tsql").text == "TRUNCATE TABLE comment"


# ---- third review: a name is a name by position, whatever word it spells ---------------

TAILISH = ["Admin", "Option", "Current", "Grants", "With", "Cascade", "Granted", "Role", "User",
           "As"]
POSITIONS = [
    ("snowflake", "grant select on table t to role {n};"),
    ("snowflake", "grant select on table t to user {n} with grant option;"),
    ("snowflake", "grant select on table t to {n};"),
    ("snowflake", "grant select on table t to A, {n};"),
    ("snowflake", "grant select on table t to role {n} copy current grants;"),
    ("snowflake", "grant role r to role {n};"),
    ("snowflake", "grant role {n} to user A;"),
    ("snowflake", "grant select on table {n} to role A;"),
    ("snowflake", "grant select on table A, {n} to role A;"),
    ("snowflake", "grant select on all tables in schema {n} to role A;"),
    ("redshift", "grant role r to role {n};"),
    ("tsql", "grant select on t to {n} with grant option as {n};"),
    ("tsql", "grant select on t to {n} with grant option;"),
    ("postgres", "grant select on table t to group {n}, {n} granted by {n};"),
    ("snowflake", "grant select on table t to database role {n};"),
]


@pytest.mark.parametrize("name", TAILISH)
@pytest.mark.parametrize(("dialect", "shape"), POSITIONS)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_principal_or_object_spelled_like_a_tail_word_is_kept(dialect, shape, name, case):
    style = HOUSE if case == "upper" else LOWER
    sql = shape.format(n=name)
    r = format_sql(sql, dialect, style)
    if r.declines:
        # sqlglot reads a bare `Role` as the kind word, or not at all: declining is the
        # guard doing its job, and the statement then comes back as written.
        assert r.text == sql and (
            [d.kind for d in r.declines] == ["parse"]
            or r.declines[0].reason.startswith("token changed")), (sql, r.declines)
        return
    assert not r.declines, (sql, r.declines)
    assert r.text.count(name) == sql.count(name), (sql, r.text)
    assert format_sql(r.text, dialect, style).text == r.text


@pytest.mark.parametrize("name", TAILISH)
@pytest.mark.parametrize(("dialect", "shape"), POSITIONS)
def test_the_token_guard_alone_rejects_a_recased_principal_or_object(dialect, shape, name):
    sql = shape.format(n=name)
    for style, recase in ((HOUSE, str.upper), (LOWER, str.lower)):
        changed = sql.replace(name, recase(name))
        if changed != sql:
            assert change(sql, changed, dialect, style) is not None, changed


def test_the_tail_after_a_principal_named_like_an_option_is_cased():
    r = format_sql("grant select on t to As with grant option;", "tsql")
    assert r.text == "GRANT SELECT ON t TO As WITH GRANT OPTION;"


# ---- every output path goes through the token guard -----------------------------------

GUARDED = [
    ("postgres", "select date_trunc(Day, d) from t;"),
    ("databricks", "select date_trunc(Day, d), a from t;"),
    ("postgres", "select a, b from t where c = 1;"),
    ("postgres", "select mod(a, 7) from t;"),
    ("postgres", "create function f() returns int language plpgsql as $$\nbegin\n"
                 "  select count(*) into strict v from t group by a;\n  return 1;\nend;\n$$;"),
    ("postgres", "grant select on all tables in schema App to Reader;"),
    ("redshift", "copy t from 's3://b/k' iam_role default csv ignoreheader 1;"),
    ("snowflake", "grant select on table t to role Admin;"),
    ("tsql", "select datepart(month, d), datediff(day, a, b) from t"),
    ("tsql", "create procedure p as begin select a from t; update t set a = 1; end"),
    ("tsql", "create table #t (a int, b int)"),
    ("tsql", "insert @r select a from t"),
    ("postgres", "lock table t in share mode;"),
    ("postgres", "alter table t owner to bob;"),
    ("redshift", "vacuum full t;"),
    ("tsql", "exec dbo.p @a = 1"),
    ("tsql", "print 'x'"),
    ("tsql", "fetch next from c into @a"),
    # The frame a T-SQL layout writes itself: structure, a routine's `AS`, a trigger's header,
    # the first word of a kept statement.
    ("tsql", "if @a = 1 select 1 else select 2;"),
    ("tsql", "create function f(@a int) returns int as begin return @a end"),
    ("tsql", "create trigger tr on t after insert as begin select 1 end"),
    ("tsql", "create procedure p as begin while @a > 1 begin try select 1 end try end"),
    ("tsql", "return @a"),
    ("tsql", "set identity_insert t on"),
    ("postgres", "create function f() returns int language plpgsql as $$\nbegin\n"
                 "  lock table t, u;\n  raise notice '%', a;\n  if a > 1 then null; end if;\n"
                 "  return 1;\nend;\n$$;"),
]


@pytest.mark.parametrize(("dialect", "sql"), GUARDED)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_no_output_path_skips_the_token_guard(dialect, sql, case, monkeypatch):
    """With the guard refusing everything, a statement comes back as written, so no
    path returns text the guard has not seen."""
    monkeypatch.setattr(tokenguard, "first_change", lambda *a, **k: "refused")
    monkeypatch.setattr(tokenguard, "first_change_frame", lambda *a, **k: "refused")
    style = HOUSE if case == "upper" else LOWER
    r = format_sql(sql, dialect, style)
    assert r.text == sql, r.text


@pytest.mark.parametrize(("dialect", "sql"), GUARDED)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_cache_hit_is_not_served_unless_the_guard_still_passes_it(
        dialect, sql, case, tmp_path, monkeypatch, capsys):
    """Run it with a cache, then again with the guard refusing everything: the stored
    output is served only when it is the input itself or passes the guard again. The
    paths the guard checks only while laying out (a T-SQL routine, a block) are formatted
    afresh on every run."""
    from sqlalign import cli

    case_flags = [] if case == "upper" else ["--keyword-case", "lower"]
    source = tmp_path / "q.sql"
    source.write_text(sql + "\n")
    args = ["--dialect", dialect, "--stdout", "--cache-dir", str(tmp_path / "cache"),
            *case_flags, str(source)]
    cli.main(args)
    stored = capsys.readouterr().out
    monkeypatch.setattr(tokenguard, "first_change", lambda *a, **k: "refused")
    monkeypatch.setattr(tokenguard, "first_change_frame", lambda *a, **k: "refused")
    cli.main(args)
    again = capsys.readouterr().out
    assert again == stored or again == sql + "\n", (stored, again)
    if stored != sql + "\n":
        # Something was formatted, so the refusing guard must have left it as written.
        assert again == sql + "\n", again


def test_a_cache_hit_that_changes_a_name_is_not_served(tmp_path, capsys):
    """An entry whose text recases a name (a stale or tampered one) fails the guard on the
    way out and is formatted afresh."""
    from sqlalign import filecache
    from sqlalign.formatter import FormatResult

    sql = "select Comment from t;"
    ok = format_sql(sql, "postgres", HOUSE)
    bad = FormatResult(ok.text.replace("Comment", "COMMENT"), ok.warnings, ok.statements,
                       ok.declines, ok.outcomes)
    assert filecache.holds(sql, ok, "postgres", HOUSE)
    assert not filecache.holds(sql, bad, "postgres", HOUSE)


@pytest.mark.parametrize("dialect", ["postgres", "databricks"])
def test_a_bare_column_in_date_trunc_is_kept_under_lower(dialect):
    r = format_sql("select date_trunc(Day, d) from t;", dialect, LOWER)
    assert "date_trunc(Day, d)" in r.text and not r.declines


# ---- a date unit is a unit only in the call forms whose argument count says so --------
# (dialect, function, arguments, takes a unit first)
ARITY = [
    ("databricks", "datediff", 2, False), ("databricks", "datediff", 3, True),
    ("databricks", "dateadd", 2, False), ("databricks", "dateadd", 3, True),
    ("databricks", "timestampadd", 2, False), ("databricks", "timestampadd", 3, True),
    ("databricks", "timestampdiff", 2, False), ("databricks", "timestampdiff", 3, True),
    ("snowflake", "dateadd", 2, False), ("snowflake", "dateadd", 3, True),
    ("snowflake", "datediff", 2, False), ("snowflake", "datediff", 3, True),
    ("snowflake", "date_trunc", 2, True),
    ("snowflake", "date_part", 3, False), ("snowflake", "date_part", 2, True),
    ("redshift", "datediff", 2, False), ("redshift", "datediff", 3, True),
    ("redshift", "dateadd", 2, False), ("redshift", "dateadd", 3, True),
    ("redshift", "date_part", 2, True), ("redshift", "datepart", 2, True),
    ("tsql", "datediff", 2, False), ("tsql", "datediff", 3, True),
    ("tsql", "dateadd", 2, False), ("tsql", "dateadd", 3, True),
    ("tsql", "datepart", 2, True), ("tsql", "datepart", 3, False),
    ("tsql", "datename", 2, True), ("tsql", "datetrunc", 2, True),
]


def _call(function: str, arguments: int, word: str) -> str:
    rest = ["a", "b", "c"][:arguments - 1]
    return f"select {function}({', '.join([word, *rest])}) from t"


def _reads(dialect: str, function: str, arguments: int) -> bool:
    try:
        sqlglot.parse_one(_call(function, arguments, "Day"), read=parse_dialect(dialect))
    except sqlglot.errors.ParseError:
        return False
    return True


# A form the dialect's parser rejects is declined before any guard sees it.
ARITY = [row for row in ARITY if _reads(*row[:3])]


@pytest.mark.parametrize(("dialect", "function", "arguments", "unit"), ARITY)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_the_token_guard_alone_reads_a_first_argument_by_the_call_form(
        dialect, function, arguments, unit, case):
    style, written, cased = (HOUSE, "Day", "DAY") if case == "upper" else (LOWER, "Day", "day")
    changed = change(_call(function, arguments, written), _call(function, arguments, cased),
                     dialect, style)
    assert (changed is None) == unit, (dialect, function, arguments, changed)


@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_column_beside_a_unit_word_keeps_its_case_by_the_guard_alone(case):
    style, cased = (HOUSE, str.upper) if case == "upper" else (LOWER, str.lower)
    for sql in ("select datediff(Day, Start_Day) from t;",
                "select datediff(Month, d), Month from t",
                "select datediff(Day, a, b), Day from t"):
        out = sql.replace("Day, Start_Day", "Day, " + cased("Start_Day"))
        if out == sql:
            out = sql.replace("Month, d), Month", "Month, d), " + cased("Month"))
        if out == sql:
            out = sql.replace(", Day from", ", " + cased("Day") + " from")
        assert change(sql, out, "databricks", style) is not None, out
    assert change("select datediff(Day, a, b) from t", "select datediff(DAY, a, b) from t",
                  "databricks", HOUSE) is None


@pytest.mark.parametrize(("dialect", "function", "arguments", "unit"), ARITY)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_first_argument_is_cased_as_a_unit_only_in_a_unit_form(
        dialect, function, arguments, unit, case):
    style = HOUSE if case == "upper" else LOWER
    sql = _call(function, arguments, "Day")
    r = format_sql(sql, dialect, style)
    shown = ("DAY" if case == "upper" else "day") if unit else "Day"
    if r.declines:
        assert r.text.count("Day") + r.text.count("DAY") + r.text.count("day") == 1, r
    assert (shown in r.text) or r.text == sql, (sql, r.text)
    if not unit:
        assert "Day" in r.text, r.text
    assert not ast_equal(sql, sql.replace("Day", "Month"), dialect)


def test_the_two_argument_databricks_datediff_is_left_as_written():
    for sql in ("select datediff(Day, Start_Day) from t;",
                "select datediff(Month, d), Month from t"):
        for style in (HOUSE, LOWER):
            r = format_sql(sql, "databricks", style)
            assert "Day" in r.text or "Month" in r.text, r.text
            assert "DATEDIFF(DAY," not in r.text.upper().replace(" ", "") or "Day" in r.text
            assert r.text.count("Month") == sql.count("Month"), r.text
            assert r.text.count("Day") == sql.count("Day"), r.text
