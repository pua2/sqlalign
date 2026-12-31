"""#552 (1.8): a Postgres number with underscores or a base (`1_000`, `0o17`) is one number.

sqlglot reads it as a number and its alias, and the layout then printed the two apart:
`select 1_000` became `SELECT 1 _000`, which selects 1.
"""
import dataclasses

import pytest

from sqlalign import joinednumbers, sqlcache
from sqlalign.equality import ast_equal
from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, preset_style

NUMBERS = ["1_000", "1_000_000", "0o17", "0O1_7", "0b101", "0B1_01", "1_0.5_1", "1e1_0",
           "1_0e-1_0", "1_0e5", "0x1_F"]


def laid_out(sql: str, dialect: str, preset: str = "compact") -> str:
    style = preset_style(preset)
    result = format_sql(sql, dialect, style)
    assert not result.declines and not result.warnings, (sql, result.warnings)
    assert format_sql(result.text, dialect, style).text == result.text
    return result.text


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("number", NUMBERS)
def test_a_postgres_number_stays_whole(number, preset):
    out = laid_out(f"select {number}, a + {number} as x, {number}::text, f({number}) k from t "
                   f"where b > {number} limit {number};", "postgres", preset)
    assert out.count(number) == 6


@pytest.mark.parametrize("sql", [
    "insert into t values (1_000), (0o17);",
    "create table t (a int default 1_000, check (a < 0b11));",
    "select a[1_0:2_0], x::numeric(1_0) from t;",
    "create function f() returns int as $$\nbegin\n  perform 1_000;\n  x := 0o17;\n"
    "  for i in 1..1_0 loop\n    insert into t values (i, 2_000);\n  end loop;\n"
    "  return 1_000;\nend;\n$$ language plpgsql;"])
def test_in_other_places(sql):
    out = laid_out(sql, "postgres")
    assert "".join(out.split()).casefold() == "".join(sql.split()).casefold()
    assert " _" not in out and " o17" not in out


def test_a_comment_beside_a_number_stays():
    out = laid_out("select 1_000 /* c */, 2_0 -- d\nfrom t;", "postgres")
    assert "1_000 /* c */" in out and "2_0 -- d" in out


@pytest.mark.parametrize("dialect", ["redshift", "snowflake", "tsql"])
def test_elsewhere_it_is_a_number_and_its_alias(dialect):
    assert "1 _000" in laid_out("select 1_000 from t;", dialect)


@pytest.mark.parametrize("sql", ["select 5 _a, 5 a from t;", "select 1 _000 from t;"])
def test_a_number_apart_from_its_alias_is_left_so(sql):
    assert "".join(laid_out(sql, "postgres").split(",")[0].split()) == \
        "".join(sql.split(",")[0].split()).replace("select", "SELECT").replace("fromt;", "FROMt;")
    assert not ast_equal("select 1_000", "select 1 _000", "postgres")


def test_the_bounds_of_a_loop_are_two_numbers():
    sql = "1_0..2_0"
    tokens = joinednumbers.joined(list(sqlcache.tokens(sql, "postgres")), sql, True)
    assert len(tokens) > 1 and "".join(token.text for token in tokens) == sql


@pytest.mark.parametrize("dialect", ["databricks", "postgres", "snowflake", "tsql"])
def test_an_empty_binary_value_is_laid_out(dialect):
    for preset in ("compact", "dbt"):
        out = laid_out("select 0x, a from t where b <> 0X;", dialect, preset)
        assert "0x" in out and "0X" in out


def test_a_long_list_of_numbers_reads_in_linear_time():
    """Each number once took in every token up to the next space, and backed off by one."""
    class Counted(str):
        slices = 0

        def __getitem__(self, key):
            Counted.slices += 1
            return super().__getitem__(key)

    sql = "select " + ",".join(str(k) for k in range(2000))
    tokens = list(sqlcache.tokens(sql, "postgres"))
    assert len(joinednumbers.joined(tokens, Counted(sql), True)) == len(tokens)
    assert Counted.slices < 5 * len(tokens)


@pytest.mark.parametrize("dialect", ["databricks", "postgres", "redshift", "snowflake", "tsql"])
@pytest.mark.parametrize("keyword_case", ["lower", "capitalize", "preserve", "upper"])
def test_a_number_with_a_letter_keeps_its_case(keyword_case, dialect):
    """#553: lowering the keywords lowered the `E` too, and the statement was refused."""
    style = dataclasses.replace(preset_style("compact"), keyword_case=keyword_case)
    result = format_sql("select 1E5, 1.5E+3, .5E3, 1e6 as E5, t1.E5 from t1;", dialect, style)
    assert not result.declines
    for written in ("1E5", "1.5E+3", ".5E3", "1e6", "E5", "t1.E5"):
        assert written in result.text


@pytest.mark.parametrize("dialect", ["databricks", "postgres"])
@pytest.mark.parametrize("word", ["value", "key", "status", "epoch", "foo"])
def test_the_first_word_of_extract_is_a_unit(word, dialect):
    """`function_case` and lowercase keywords, too: the word was shielded as a name there."""
    out = laid_out(f"select extract({word} from {word}), date({word}) from t;", dialect)
    assert f"EXTRACT({word.upper()} FROM {word})" in out and f"DATE({word})" in out
    for cases in ({}, {"function_case": "upper"}):
        style = dataclasses.replace(preset_style("compact"), keyword_case="lower", **cases)
        result = format_sql(f"select extract({word} from {word}) from t;", dialect, style)
        assert not result.declines and f"({word} from {word})" in result.text


@pytest.mark.parametrize("dialect", ["databricks", "postgres", "redshift", "snowflake", "tsql"])
@pytest.mark.parametrize("value", [".5", "-.5", "a * .5", "(.5)", ".5E3", ".5e-1", "t.a + .5",
                                   "round(a * .5, .1)", "'.5'", "1.5 + .5", "0.5"])
def test_a_number_that_starts_with_a_dot(value, dialect):
    """#554: read as `0.5`, it was never laid out."""
    out = laid_out(f"select b, {value} as x from t where c between .1 and .9;", dialect)
    assert f"{value} AS x".casefold() in out.casefold()
    assert "BETWEEN .1 AND .9" in out and out.count("\n") > 1


def test_a_dot_after_a_name_starts_no_number():
    for sql in ("t .5", "t/*c*/.5", "1/*c*/.5", "t.5", "1..5", '"t".5', "a[1].5", "f().5"):
        tokens = list(sqlcache.tokens(sql, "postgres"))
        assert len(joinednumbers.joined(tokens, sql, False)) == len(tokens)
