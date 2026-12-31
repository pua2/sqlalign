"""A half-typed statement is passed through, not a crash (#490)."""
import pytest

import sqlalign
from sqlalign import carried
from sqlalign.style import Style

DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")

# Every statement `carried` reads a core from, cut off after each token below.
CARRIED = (
    "create unique index concurrently if not exists a.i on t (c)",
    "create or replace global temporary unlogged materialized view if not exists s.v "
    "with (a = b) as select 1 with no data",
    "create table s.t (a int) with (a = b) tablespace x on commit delete rows",
    "create or replace procedure p(a inout int) nonatomic as $$ begin end $$ language plpgsql",
    "create table t (a int, primary key clustered (a)) on [primary] textimage_on [primary]",
    "alter table s.t with check add constraint c foreign key (a) references s.u (a)",
    "alter table t check constraint c",
    "update top (5) percent t set a = 1",
    "delete from t output deleted.a into @x where a = 1",
    "insert into t (a) exec p @x",
)


def _cuts(statement):
    words = statement.replace("(", " ( ").replace(")", " ) ").replace(".", " . ").split()
    for n in range(1, len(words) + 1):
        cut = " ".join(words[:n]).replace(" . ", ".")
        yield cut
        yield cut + " "
        yield cut + " ;"


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("statement", CARRIED)
def test_no_cut_off_statement_crashes_a_core(statement, dialect):
    for cut in _cuts(statement):
        carried._decompose(cut, dialect, str.upper)


HALF_TYPED = (
    ("postgres", "create index"),
    ("postgres", "create index "),
    ("postgres", "create index ;"),
    ("postgres", "create unique index "),
    ("postgres", "create unique index ;"),
    ("redshift", "create"),
    ("redshift", "create "),
    ("redshift", "create ;"),
    ("redshift", "create or replace "),
    ("redshift", "create or replace ;"),
)


@pytest.mark.parametrize("keyword_case", ("upper", "lower", "capitalize", "preserve"))
@pytest.mark.parametrize("dialect, statement", HALF_TYPED)
def test_a_half_typed_create_is_passed_through(dialect, statement, keyword_case):
    result = sqlalign.format_result(statement, dialect=dialect,
                                    style=Style(keyword_case=keyword_case))
    assert result.text == statement
    assert len(result.warnings) == 1
    assert "internal formatter error" not in result.warnings[0]
    assert "passed through" in result.warnings[0]


@pytest.mark.parametrize("dialect, statement", HALF_TYPED)
def test_the_rest_of_the_file_is_formatted(dialect, statement):
    half = statement.rstrip().rstrip(";").rstrip() + ";"
    result = sqlalign.format_result(f"select a from t;\n{half}\nselect b from u;\n",
                                    dialect=dialect)
    before = sqlalign.format_result("select a from t;\n", dialect=dialect).text
    after = sqlalign.format_result("select b from u;\n", dialect=dialect).text
    assert result.text.startswith(before.rstrip("\n"))
    assert result.text.endswith(after)
    assert half in result.text
    assert len(result.warnings) == 1


# The same mistake in the layout: a part that is not typed yet was read anyway.
UNFINISHED = (
    ("update t ", "UPDATE without SET"),
    ("update t where a = 1", "UPDATE without SET"),
    ("update t set n", "SET without a value"),
    ("create view v ", "CREATE VIEW without a query"),
    ("create materialized view v ;", "CREATE VIEW without a query"),
    ("select a from t group by ", "GROUP BY without terms"),
    ("select * from (select a from t group by ) as s", "GROUP BY without terms"),
)


def test_a_databricks_using_without_a_format_is_declined():
    statement = "create table t (a int) using "
    result = sqlalign.format_result(statement, dialect="databricks")
    assert result.text == statement
    assert "unsupported construct (table property: USING without" in result.warnings[0]


# sqlglot 30.40 reads the property with no value; 30.14 declines it elsewhere.
@pytest.mark.parametrize("statement", ("create table t (a int) auto refresh ",
                                       "create view v auto refresh "))
def test_a_redshift_auto_refresh_without_a_value_is_passed_through(statement):
    result = sqlalign.format_result(statement, dialect="redshift")
    assert result.text == statement
    assert result.warnings
    assert "internal formatter error" not in result.warnings[0]


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("statement, reason", UNFINISHED)
def test_an_unfinished_statement_is_declined(statement, reason, dialect):
    result = sqlalign.format_result(statement, dialect=dialect)
    assert result.text == statement
    assert [w for w in result.warnings if f"unsupported construct ({reason}" in w]
    assert not [w for w in result.warnings if "internal formatter error" in w]
