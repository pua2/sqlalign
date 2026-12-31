"""1.8, messages and casing (#309): what a decline says, what counts as handled, and
a keyword cased the same way everywhere in a statement.

All SQL is generic.
"""
import logging
import pathlib
import re

import pytest
import test_field_audit_tsql

from sqlalign.cli import _report
from sqlalign.formatter import format_sql
from sqlalign.style import Style

LOWER = Style(keyword_case="lower")


# ---- a layout given up on is a decline, not a handled statement ----------------

ABANDONED = [
    ("postgres", "select a ^ 2 as m from s where b = 1;", "^"),
    ("redshift", "select top 10 a from s order by a;", "TOP"),
    ("databricks", "select a from s where b <=> c;", "<=>"),
    ("tsql", "select {d '2020-01-01'} as d from t where c = 1", "a {fn} escape"),
]


@pytest.mark.parametrize(("dialect", "sql", "named"), ABANDONED)
def test_a_layout_given_up_on_is_a_named_decline_and_not_counted_as_handled(dialect, sql, named):
    r = format_sql(sql, dialect)
    assert [d.reason for d in r.declines] == [f"layout abandoned: {named} would be respelt"]
    assert r.outcomes == ()                       # not formatted, cased or unchanged
    assert r.statements == 1
    assert r.warnings and f"layout abandoned ({named} would be respelt)" in r.warnings[0]
    assert r.warnings[0].startswith("line 1:")


@pytest.mark.parametrize(("dialect", "sql", "named"), ABANDONED)
def test_an_abandoned_layout_is_cased_only_and_idempotent(dialect, sql, named):
    r = format_sql(sql, dialect)
    assert r.text.lower().split() == sql.lower().split()      # keywords only, nothing moved
    again = format_sql(r.text, dialect)
    assert again.text == r.text
    assert [d.reason for d in again.declines] == [d.reason for d in r.declines]


def test_a_user_name_keeps_its_case_in_an_abandoned_statement():
    r = format_sql("select Total_N ^ 2 as Total_M from Orders where Total_N = 1;", "postgres")
    assert r.declines and "Total_N" in r.text and "Total_M" in r.text and "Orders" in r.text


def test_a_statement_that_needs_nothing_is_still_handled():
    r = format_sql("set search_path to public;", "postgres")
    assert (r.declines, r.outcomes) == ((), ("cased",))


def test_the_report_does_not_count_an_abandoned_statement_as_handled():
    r = format_sql("select a ^ 2 as m from s where b = 1;\nselect 1;", "postgres")
    causes = {}
    for d in r.declines:
        causes[(d.kind, d.reason)] = causes.get((d.kind, d.reason), 0) + 1
    outcomes = {o: r.outcomes.count(o) for o in set(r.outcomes)}
    head = _report(r.statements, len(r.declines), causes, outcomes).splitlines()
    assert "1 declined" in head[0] and "50.0% handled" in head[0]
    assert any("layout abandoned: ^ would be respelt" in line for line in head)


def test_an_abandoned_statement_inside_a_body_is_a_decline_on_its_own_row():
    sql = ("create procedure p() language plpgsql as $$\nbegin\n\n\n"
           "  delete from u where x = 1;\n  select a ^ 2 from s where b = 1;\nend;\n$$;")
    r = format_sql(sql, "postgres")
    assert [d.reason for d in r.declines] == ["layout abandoned: ^ would be respelt"]
    assert r.outcomes.count("formatted") == 2           # the procedure, then the DELETE
    assert "line 6: layout abandoned (^ would be respelt)" in r.warnings[0]


# ---- a warning names the row of the statement it is about (P2b) -------------------

def test_a_warning_inside_an_if_branch_names_its_own_row():
    sql = ("create procedure p() language plpgsql as $$\nbegin\n  if x then\n\n"
           "    select a ^ 2 from s where b = 1;\n  end if;\nend;\n$$;")
    r = format_sql(sql, "postgres")
    assert r.warnings and r.warnings[0].startswith("line 5:"), r.warnings


def test_a_warning_names_the_row_when_the_statement_starts_below_a_comment():
    sql = ("\n\n-- note\ncreate procedure p() language plpgsql as $$\nbegin\n"
           "  select a ^ 2 from s where b = 1;\nend;\n$$;")
    r = format_sql(sql, "postgres")
    assert r.warnings[0].startswith("line 6:"), r.warnings


# ---- R8: a T-SQL local temp table is a plain CREATE TABLE ------------------------

def test_a_local_temp_table_keeps_its_name_and_gains_no_keyword():
    r = format_sql("create table #t (a int, b varchar(10) not null);", "tsql")
    assert r.text.startswith("CREATE TABLE #t (") and not r.declines and not r.warnings
    assert format_sql(r.text, "tsql").text == r.text


def test_a_written_temporary_table_keeps_its_keyword():
    r = format_sql("create temporary table t (a int);", "postgres")
    assert r.text.startswith("CREATE TEMPORARY TABLE t (")


# ---- no message names a parser class (R25) ---------------------------------------

CLASS_INPUTS = [
    ("tsql", "if @x = 1\nselect 1 as a\n"),
    ("tsql", "while @i < 5\nbegin\nset @i = @i + 1\nend\n"),
    ("tsql", "select a from t for xml path('')\n"),
    ("tsql", "select a from t inner hash join u on u.a = t.a\n"),
    ("tsql", "CREATE FUNCTION [dbo].f\n(@w int, @n varchar(100))\n\nRETURNS varchar(100)\n"
             "AS\nBEGIN\n  RETURN @n\nEND\n"),
    ("tsql", "sp_spaceused 'x'\n"),
    ("postgres", "table some_tab;\n"),
    ("postgres", "savepoint a;\n"),
    ("postgres", "select t1.q1, (select t1.q2) from t1 left join ((select 1 as x) a) on true;\n"),
    ("postgres", "create table t (a int) partition by range (a);\n"),
    ("postgres", "create table t (a int) inherits (u);\n"),
    ("postgres", "alter table t add constraint c check (a > 0) not valid;\n"),
    ("postgres", "merge into t using u on t.a = u.a when matched then do nothing returning *;\n"),
    ("databricks", "select a from t lateral view explode(b) x;\n"),
]

CLASS_INPUTS += [
    ("tsql", sql) for sql in (*test_field_audit_tsql.OPAQUE.values(),
                              *(case[0] for case in test_field_audit_tsql.EDGE))]
CLASS_INPUTS.append(("tsql", "create function dbo.f(@a int) returns int with called on null "
                             "input as begin return @a end"))

CORPUS = pathlib.Path(__file__).resolve().parent / "corpus"
CORPUS_DIALECTS = {"sql-server-samples": "tsql", "amazon-redshift-utils": "redshift",
                   "postgres-regress": "postgres"}

# A parser class, spelled as one: a word of two or more capitalised parts, one of the
# bare names sqlglot gives a statement it did not read as one, or an `arg:` slot.
_CLASS = re.compile(
    r"\b(?:[A-Z][a-z]+(?:[A-Z][a-z0-9]*)+|Alias|Anonymous|Dot|Star|Tuple|Subquery|Property|"
    r"COLUMN|Var)\b|\barg: ")
# What follows the message in a warning: the statement's own words.
_SNIPPET = re.compile(r"(?:, | )(?:header )?(?:passed through|keywords cased only).*", re.S)


def _naming_a_class(result):
    """Every message of `result` that names a parser class. A decline of kind `error`
    names the Python exception of a bug, and `token changed` quotes the author's own
    tokens: neither is a class."""
    found = []
    for d in result.declines:
        if d.kind != "error" and not d.reason.startswith("token changed") and _CLASS.search(
                d.reason):
            found.append(d.reason)
    for w in result.warnings:
        message = _SNIPPET.sub("", w)
        if any(quoted in message for quoted in (
                "internal formatter error", "token changed", "parse error near")):
            continue
        if _CLASS.search(message):
            found.append(message)
    return found


@pytest.mark.parametrize(("dialect", "sql"), CLASS_INPUTS)
def test_no_message_names_a_parser_class(dialect, sql):
    r = format_sql(sql, dialect)
    assert not _naming_a_class(r), (r.declines, r.warnings)


def test_no_message_over_the_release_corpora_names_a_parser_class():
    logging.disable(logging.CRITICAL)             # sqlglot logs every Command fallback
    try:
        bad = {}
        for folder, dialect in CORPUS_DIALECTS.items():
            for path in sorted((CORPUS / folder).rglob("*.sql")):
                result = format_sql(path.read_text(encoding="utf-8-sig"), dialect)
                for message in _naming_a_class(result):
                    bad.setdefault(message, path.name)
    finally:
        logging.disable(logging.NOTSET)
    assert not bad, bad


def test_the_table_command_is_named():
    r = format_sql("table some_tab;\n", "postgres")
    # sqlglot 30.14 reads it as a command; newer ones read it and the layout gives up.
    assert [d.reason for d in r.declines] in (
        ["TABLE command"], ["layout abandoned: TABLE would be respelt"])


def test_a_statement_that_is_not_one_is_named_by_its_first_word():
    r = format_sql("sp_spaceused 'x'\n", "tsql")
    assert [d.reason for d in r.declines] == ["sp_spaceused statement"]


# ---- a keyword cased the same way everywhere in a statement ----------------------

def _one_row(text: str) -> str:
    """The select list as one row, wherever the layout breaks it."""
    return text.replace("\n     , ", ", ")


def test_the_unit_of_every_date_function_is_cased_alike():
    sql = ("select datepart(month, d), datepart(dd, d), dateadd(yy, 1, a), "
           "datediff(day, a, b) from t")
    r = format_sql(sql, "tsql")
    assert "DATEPART(MONTH, d), DATEPART(DD, d), DATEADD(YY, 1, a), DATEDIFF(DAY, a, b)" in (
        _one_row(r.text))
    shouted = ("SELECT DATEPART(MONTH, d), DATEPART(DD, d), DATEADD(YY, 1, a), "
               "DATEDIFF(DAY, a, b) FROM t")
    low = format_sql(shouted, "tsql", LOWER)
    assert "datepart(month, d), datepart(dd, d), dateadd(yy, 1, a), datediff(day, a, b)" in (
        _one_row(low.text))


def test_a_column_named_like_a_date_part_keeps_its_case():
    r = format_sql("select datepart(month, Month) from t", "tsql")
    assert "Month)" in r.text


@pytest.mark.parametrize(("sql", "expected"), [
    ("grant select, insert, update on all tables in schema app to reporting_reader;",
     "GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA app TO reporting_reader;"),
    ("grant select, Insert, update on all tables in schema App to Reader, writer;",
     "GRANT SELECT, INSERT, UPDATE ON ALL TABLES IN SCHEMA App TO Reader, writer;"),
])
def test_every_privilege_of_a_grant_is_cased(sql, expected):
    assert format_sql(sql, "postgres").text.strip() == expected


def test_every_option_of_a_copy_is_cased_and_a_table_called_csv_is_not():
    sql = "copy csv from 's3://x/y' iam_role 'arn:x' csv ignoreheader 1 gzip;"
    expected = "COPY csv FROM 's3://x/y' IAM_ROLE 'arn:x' CSV IGNOREHEADER 1 GZIP;"
    assert format_sql(sql, "redshift").text.strip() == expected
    shouted = "COPY csv FROM 's3://x/y' IAM_ROLE 'arn:x' CSV IGNOREHEADER 1 GZIP;"
    assert format_sql(shouted, "redshift", LOWER).text.strip() == (
        "copy csv from 's3://x/y' iam_role 'arn:x' csv ignoreheader 1 gzip;")


PLPGSQL = ("create or replace function f(p INT) returns INT language plpgsql as $$\n"
           "declare\n  v INT;\n  Total_N INT;\nbegin\n"
           "  select COUNT(*) into STRICT v from t GROUP BY a;\n"
           "  for r in select COALESCE(a, 1) as a from t ORDER BY a loop\n    v := v + 1;\n"
           "  end loop;\n  return v;\nend;\n$$;")


def test_a_plpgsql_statement_the_reader_cases_itself_is_cased_whole_in_lower():
    text = format_sql(PLPGSQL, "postgres", LOWER).text
    assert "select count(*) into strict v\n  from t\n  group by a;" in text
    assert "for r in\n    select coalesce(a, 1) as a\n    from t\n    order by a\n  loop" in text
    assert "Total_N int;" in text                       # the author's name keeps its case


def test_a_plpgsql_statement_the_reader_cases_itself_is_cased_whole_in_upper():
    text = format_sql(PLPGSQL, "postgres").text
    assert "SELECT COUNT(*) INTO STRICT v\n  FROM t\n  GROUP BY a;" in text
    assert "FOR r IN\n    SELECT COALESCE(a, 1) AS a\n    FROM t\n    ORDER BY a\n  LOOP" in text


def test_a_call_to_the_authors_own_function_keeps_its_case_in_a_body():
    sql = PLPGSQL.replace("v := v + 1", "perform My_Proc(v)")
    assert "perform My_Proc(v)" in format_sql(sql, "postgres", LOWER).text


def test_lower_case_is_a_fixed_point_with_a_declared_type_in_the_body():
    once = format_sql(PLPGSQL, "postgres", LOWER).text
    assert "returns int" in once and "f(p int)" in once
    assert format_sql(once, "postgres", LOWER).text == once


def test_a_t_sql_insert_without_into_is_laid_out_and_keeps_it_out():
    r = format_sql("insert @r select a from t where a = @a;", "tsql")
    assert r.text == "INSERT @r\nSELECT a\nFROM t\nWHERE a = @a;" and not r.declines
