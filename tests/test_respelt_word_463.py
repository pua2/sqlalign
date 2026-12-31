"""A "would be respelt" decline names a word that is at risk, or "the statement" when
that cannot be told: never the word that only stands before an addition."""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.spelling import first_respelling

# (input, what sqlglot would write, the dialect, the name), so no sqlglot release
# decides what is under test.
PAIRS = [
    # A join given a word or a condition: the join, not the alias before the addition.
    ("select * from a join b", "select * from a cross join b", "postgres", "JOIN"),
    ("select * from a join b", "select * from a join b on true", "databricks", "JOIN"),
    ("select * from a cross apply f(x) t", "select * from a cross apply f(x) t on true",
     "databricks", "APPLY"),
    ("select * from t on true", "select * from t on true on true", "databricks",
     "the statement"),
    ("alter table t alter column x type text",
     "alter table t alter column x set data type text", "postgres", "TYPE"),
    # A comma or a number that would change is named itself.
    ("select 1 from a x, b y", "select 1 from a x cross join b y", "databricks", ","),
    ("select interval 1 day", "select interval '1' day", "tsql", "1"),
    # The word whose parentheses would change.
    ("select cast(a as varchar(10))", "select cast(a as varchar)", "databricks", "VARCHAR"),
    ("select top (10) a from t", "select top 10 a from t", "snowflake", "TOP"),
    ("values (1, current_user)", "values (1, current_user())", "databricks",
     "CURRENT_USER"),
    # An argument added to a call, and a keyword completed by words.
    ("select convert_timezone('UTC', a) from t",
     "select convert_timezone('UTC', 'UTC', a) from t", "redshift", "CONVERT_TIMEZONE"),
    ("insert t select 1", "insert into t select 1", "databricks", "INSERT"),
    ("alter table t add b int", "alter table t add column b int", "databricks", "ADD"),
    ("select a from t offset 10", "select a from t offset 10 rows", "tsql", "OFFSET"),
    # Nothing tells which word: none is named.
    ("select [hello] from t", "select array[hello] from t", "postgres", "the statement"),
    ("select $1", "select ${1}", "databricks", "the statement"),
    ("delete beside it", "delete beside as it", "tsql", "the statement"),
    ("select v:a from t", "select (v:a) from t", "databricks", "the statement"),
    ("select a from (select b c from t) d", "select a from (select b as c from t) d",
     "tsql", "the statement"),
    ("from t", "select * from t", "tsql", "the statement"),
    # The parentheses after a table's name are not a call's.
    ("create table t (a int primary key)", "create table t (a int not null primary key)",
     "postgres", "the statement"),
    ("create table s.t (a int)", "create table s.t (a int null)", "postgres",
     "the statement"),
    ("create index i on t (a)", "create index i on t (a nulls first)", "postgres",
     "the statement"),
    ("insert into t (a) values (1)", "insert into t (a b) values (1)", "postgres",
     "the statement"),
    ("with c (a) as (select 1) select a from c",
     "with c (a b) as (select 1) select a from c", "postgres", "the statement"),
    # A condition belongs to the join in the same parentheses.
    ("select * from a join (select * from b cross apply f(x)) d",
     "select * from a join (select * from b cross apply f(x)) d on true", "databricks",
     "JOIN"),
]


@pytest.mark.parametrize(("source", "output", "dialect", "name"), PAIRS)
def test_the_word_named(source, output, dialect, name):
    assert first_respelling(source, output, dialect) == name


@pytest.mark.parametrize(("sql", "dialect"), [
    ("select * from a join b;", "postgres"),
    ("select * from a join b;", "databricks"),
    ("select * from a left join b;", "databricks"),
])
def test_a_join_with_no_on_names_the_join(sql, dialect):
    result = format_sql(sql, dialect)
    assert [d.reason for d in result.declines] == ["layout abandoned: JOIN would be respelt"]
    assert "(JOIN would be respelt)" in result.warnings[0]
