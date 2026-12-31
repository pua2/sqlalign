"""A decline of input that is not valid SQL is `invalid`, and `--report` does not ask
for it to be requested: no release will lay it out. A decline that could be a reader
misreading valid SQL stays `unsupported`."""
import dataclasses

import pytest

from sqlalign.cli import _ask_for_construct, _report
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE

PG = "create function f() returns void language plpgsql as $$\n{}\n$$;"

INVALID = [
    ("select * from a left join b;", "postgres", "LEFT JOIN without ON or USING"),
    ("select * from a right join b;", "redshift", "RIGHT JOIN without ON or USING"),
    ("select * from a full join b;", "tsql", "FULL JOIN without ON or USING"),
    ("select * from (select * from a left join b) as s;", "postgres",
     "LEFT JOIN without ON or USING"),
    ("if 1 = 1 begin select 1;", "tsql", "BEGIN without an END"),
    ("create procedure p as select 1; end", "tsql", "END without a BEGIN"),
    ("else select 1;", "tsql", "ELSE without an IF"),
    ("if 1 = 1 select 1\ngo\nelse select 2", "tsql", "ELSE without an IF"),
    ("begin try select 1 end", "tsql", "BEGIN and END of different kinds"),
    ("create procedure p as begin if @a = 1 end", "tsql",
     "IF, ELSE or WHILE with no statement"),
    ("create function f() returns int as", "tsql", "CREATE FUNCTION: no body"),
    # `CREATE OR ALTER` keeps its body whole.
    ("create or alter function f() returns int as begin return 1", "tsql",
     "BEGIN without an END"),
    # A head is whole after a `;` or a `GO`, and one inside a string is none.
    ("USE db;\nCREATE PROCEDURE a AS\nBEGIN\n  SELECT 1;\n", "tsql", "BEGIN without an END"),
    ("USE db\nGO\nCREATE PROCEDURE a AS\nBEGIN\n  SELECT 1;\n", "tsql",
     "BEGIN without an END"),
    ("BEGIN\n  SELECT 'create procedure p';\n", "tsql", "BEGIN without an END"),
    ("USE db; -- c\nCREATE PROCEDURE a AS\nBEGIN\n  SELECT 1;\n", "tsql",
     "BEGIN without an END"),
    # `$1` and `::` are no client variables outside psql's dialects.
    ("select a::int from a left join b;", "postgres", "LEFT JOIN without ON or USING"),
    (PG.format("begin if x then null; end"), "postgres", "plpgsql IF: no END IF"),
    (PG.format("begin if x null; end if; end"), "postgres", "plpgsql IF: no THEN"),
    (PG.format("begin loop null; end; end"), "postgres", "plpgsql loop: END LOOP form"),
    (PG.format("begin loop null;"), "postgres", "plpgsql loop: no END LOOP"),
    (PG.format("begin for i in 1..2 null; end loop; end"), "postgres", "plpgsql FOR: no LOOP"),
    (PG.format("begin case x end case; end"), "postgres", "plpgsql CASE: no WHEN"),
    (PG.format("begin case x when 1 then null;"), "postgres", "plpgsql CASE: no END CASE"),
    (PG.format("begin null;"), "postgres", "plpgsql: expected END"),
    (PG.format("begin null; exception end"), "postgres", "plpgsql EXCEPTION: no WHEN"),
    (PG.format("begin else null; end"), "postgres", "plpgsql: ELSE without its block"),
    ("create function f() returns void as $$ begin null; end $$;", "postgres",
     "plpgsql: missing LANGUAGE"),
    ("select from t;", "tsql", "SELECT with no select list"),
    ("select from t;", "snowflake", "SELECT with no select list"),
    ("select top 1 a from t order by a offset 1 rows;", "tsql", "tsql: TOP with OFFSET"),
    ("select * from (select 1);", "tsql", "derived table: missing alias"),
    ("insert into t values (1) on conflict (a);", "postgres", "ON CONFLICT: no action"),
    # So does `ALTER`.
    ("alter function f() returns int as begin return 1;", "tsql", "BEGIN without an END"),
    ("alter trigger g on t after insert as begin select 1;", "tsql", "BEGIN without an END"),
    # A routine after a statement with no `;` and no `GO` is read whole too.
    *((f"{before}\n{head}\nBEGIN\n  SELECT 1;\n", "tsql", "BEGIN without an END")
      for before, head in (
          ("USE db", "CREATE PROCEDURE a AS"),
          ("SET NOCOUNT ON", "CREATE OR ALTER FUNCTION f() RETURNS int AS"),
          ("SELECT 1", "ALTER PROCEDURE a AS"),
          ("EXEC q", "CREATE TRIGGER g ON t AFTER INSERT AS"),
          ("SELECT 'x;' -- ;", "CREATE PROC a AS"))),
    # A part that is not typed yet.
    *((sql, dialect, reason)
      for dialect in ("databricks", "postgres", "redshift", "snowflake", "tsql")
      for sql, reason in (
          ("update t where a = 1;", "UPDATE without SET"),
          ("update t set n;", "SET without a value"),
          ("select a from t group by ;", "GROUP BY without terms"))),
    *(("create view v as ;", dialect, "CREATE VIEW without a query")
      for dialect in ("postgres", "redshift", "snowflake", "tsql")),
    ("create table t (a int) using ;", "databricks", "table property: USING without a format"),
]
# `END`, a closer a reader did not expect, and the like: valid in the dialect, or not
# certain to be invalid.
UNSURE = [
    # Valid Databricks: the view reads a data source.
    ("create temporary view v using csv;", "databricks", "CREATE VIEW without a query"),
    ("update t set *;", "databricks", "SET without a value"),
    # A template can write the part that reads as missing.
    ("update t {{ sets }} where a = 1;", "postgres", "UPDATE without SET"),
    ("update t $(sets);", "tsql", "UPDATE without SET"),
    ("update t set :x;", "postgres", "SET without a value"),
    # Databricks reads it as a cross join; Snowflake's grammar makes `ON` optional.
    ("select * from a left join b;", "snowflake", "LEFT JOIN without ON or USING"),
    # A `;` on its own row between the branches.
    ("if @a = 1 begin select 1 end\n;\nelse begin select 2 end", "tsql", "ELSE without an IF"),
    # Valid T-SQL with a statement the reader does not know.
    ("if @a = 1 lineno 5;", "tsql",
     "IF with no statement after its condition"),
    (PG.format("#variable_conflict use_column\nbegin null; end"), "postgres",
     "plpgsql: expected BEGIN"),
    ("select from t;", "postgres", "SELECT with no select list"),
    ("select * from (select 1);", "postgres", "derived table: missing alias"),
    # A template can write the condition that reads as missing.
    ("select * from a left join b {{ cond }};", "postgres", "LEFT JOIN without ON or USING"),
    # So can a client variable: sqlcmd's, and psql's.
    ("select * from a left join b $(cond);", "tsql", "LEFT JOIN without ON or USING"),
    ("select * from a left join b :cond;", "postgres", "LEFT JOIN without ON or USING"),
    ("select * from a left join b $1;", "postgres", "LEFT JOIN without ON or USING"),
    ("select * from a left join b :cond;", "redshift", "LEFT JOIN without ON or USING"),
    # The `END` of `ROW END` is a column's, not a block's.
    ("create procedure p as begin alter table t add b datetime2 generated always as row "
     "end not null end", "tsql", "END without a BEGIN"),
    ("create procedure p as\nalter table t add b datetime2 generated always as row end "
     "not null", "tsql", "END without a BEGIN"),
    # A column named as a block's word is counted as one.
    ("begin select t.case from t end", "tsql", "BEGIN without an END"),
    # A `MERGE` with no `;` takes the `END` into itself.
    ("create procedure p as begin merge into t using s on t.a = s.a when matched then "
     "delete end", "tsql", "BEGIN without an END"),
    # SQL Server is reported to accept it.
    ("create procedure p as", "tsql", "CREATE PROCEDURE: no body"),
    # A parenthesised statement, read as part of the condition.
    ("if (@a = 1) (select 1)", "tsql", "IF with no statement after its condition"),
    ("begin if (@a = 1) (select 1) end", "tsql", "IF, ELSE or WHILE with no statement"),
    # Variables named as the words that close a block.
    (PG.format("begin exception := 1; end"), "postgres", "plpgsql EXCEPTION: no WHEN"),
    (PG.format("begin exception = 2; end"), "postgres", "plpgsql EXCEPTION: no WHEN"),
    (PG.format("begin elsif := 1; end"), "postgres", "plpgsql: ELSIF without its block"),
    (PG.format("begin exception[1] := 1; end"), "postgres", "plpgsql EXCEPTION: no WHEN"),
    (PG.format("begin if true then elsif := 1; end if; end"), "postgres",
     "plpgsql ELSIF: no THEN"),
]


def _causes(sql, dialect, style=HOUSE):
    return [(d.kind, d.reason) for d in format_sql(sql, dialect, style).declines]


@pytest.mark.parametrize(("sql", "dialect", "reason"), INVALID)
def test_invalid_input_is_invalid(sql, dialect, reason):
    # `END LOOP form` also covers valid Snowflake, so it stays `unsupported`.
    kind = "unsupported" if reason.endswith("END LOOP form") else "invalid"
    assert _causes(sql, dialect) == [(kind, reason)]


@pytest.mark.parametrize(("sql", "dialect", "reason"), UNSURE)
def test_valid_or_uncertain_input_stays_unsupported(sql, dialect, reason):
    assert _causes(sql, dialect) == [("unsupported", reason)]


def test_a_later_joins_condition_can_be_the_left_joins():
    # Valid SQL. sqlglot reads the `ON` as the left join's from 30.41 on, and as the
    # cross join's before that.
    sql = "select * from a left join b cross join c on a.x = c.x;"
    assert _causes(sql, "postgres") in (
        [], [("unsupported", "LEFT JOIN without ON or USING")])


def test_body_indent_reads_no_case_so_a_closer_is_not_certain():
    # A set `body_indent` reads `CASE` as a statement, so valid SQL gets here.
    body = "begin\n  case x when 1 then null; else null; end case;\nend"
    style = dataclasses.replace(HOUSE, body_indent=4)
    assert _causes(PG.format(body), "postgres", style) == [
        ("unsupported", "plpgsql: ELSE without its block")]
    assert _causes(PG.format(body), "postgres") == []


def test_snowflake_loops_take_either_word():
    sql = ("execute immediate $$\nbegin\n  for i in 1 to 2 loop x := 1; end loop;\nend\n$$;")
    style = dataclasses.replace(HOUSE, format_script_bodies=True)
    assert _causes(sql, "snowflake", style) == [("unsupported", "plpgsql FOR: no DO")]


@pytest.mark.parametrize("statement", [
    "begin transaction;", "begin work;", "begin transaction name t1;"])
@pytest.mark.parametrize(("dialect", "script"), [
    ("snowflake", "execute immediate $$\nbegin\n  {}\n  commit;\nend\n$$;"),
    ("databricks", "begin\n  {}\n  commit;\nend;")])
def test_a_transaction_in_a_script_body_is_not_invalid(dialect, script, statement):
    style = dataclasses.replace(HOUSE, format_script_bodies=True)
    assert _causes(script.format(statement), dialect, style) == [
        ("unsupported", "plpgsql: expected END")]


def test_report_lists_invalid_input_without_asking_for_it():
    causes = {("invalid", "END without a BEGIN"): 3}
    assert _ask_for_construct(causes) is None
    out = _report(3, 3, causes, {})
    assert "invalid  END without a BEGIN" in out
    assert "ask for it" not in out


def test_report_asks_for_the_construct_below_invalid_input(monkeypatch):
    monkeypatch.setattr("sqlalign.cli._issue_url", lambda: "https://example.test/issues")
    ask = _ask_for_construct({("invalid", "END without a BEGIN"): 3, ("unsupported", "PIVOT"): 1})
    assert "title=Support+PIVOT&" in ask
