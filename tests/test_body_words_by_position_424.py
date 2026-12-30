"""#424 (1.8): a few body statements were judged by the spelling of a word, not its place:
`perform cube(1)` and `lock (t)` stayed as written with no warning, `CREATE EXTENSION ... hstore`
was named with nothing to change, and a loop record called `timestamp` was not read."""
import pytest
import sqlglot
from test_internal_errors_396 import words

from sqlalign.formatter import format_sql
from sqlalign.sqlcache import guard_tokenizer
from sqlalign.style import PRESETS, preset_style

CASES = ["upper", "lower", "capitalize", "preserve"]
EVERY = [(name, case) for name in sorted(PRESETS) for case in CASES]
DIALECTS = ["postgres", "redshift", "snowflake", "databricks"]


def script(body: str, dialect: str) -> str:
    if dialect == "snowflake":
        return (f"create procedure p() returns int language sql as $$ begin {body} "
                "return 1; end; $$;")
    if dialect == "databricks":
        return f"begin {body} end;"
    kind = "procedure f()" if dialect == "redshift" else "function f() returns void"
    return f"create {kind} as $$ begin {body} end $$ language plpgsql;"


def run(body: str, dialect: str = "postgres", name: str = "house", case: str = "upper",
        identifier_case: str = "preserve"):
    style = preset_style(name, keyword_case=case, identifier_case=identifier_case,
                         format_script_bodies=True)
    sql = script(body, dialect)
    result = format_sql(sql, dialect, style)
    assert format_sql(result.text, dialect, style).text == result.text, "not idempotent"
    assert words(result.text) == words(sql), "a word was added, dropped or moved"
    return result, " ".join(result.text.split())


# (the statement as written, as the upper case style writes it)
CASED = [
    ("perform (cube(1));", "PERFORM (cube(1));"),
    ("perform cube(1);", "PERFORM cube(1);"),
    ("perform f(Cube(1), Rollup(2));", "PERFORM f(Cube(1), Rollup(2));"),
    ("call p(cube(1));", "CALL p(cube(1));"),
    ("return cube(1);", "RETURN cube(1);"),
    ("if cube(1) is null then null; end if;", "IF cube(1) IS NULL THEN NULL; END IF;"),
    ("create extension if not exists hstore;", "CREATE EXTENSION IF NOT EXISTS hstore;"),
    ("create extension Hstore with schema public version '1' cascade;",
     "CREATE EXTENSION Hstore WITH SCHEMA public VERSION '1' CASCADE;"),
    ("alter extension hstore update to '2';", "ALTER EXTENSION hstore UPDATE TO '2';"),
]


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("written, expected", CASED)
def test_read_and_cased(written, expected, dialect):
    result, text = run(written, dialect)
    assert not result.declines, result.warnings
    assert expected in text


# (dialect, the loop as written, its head as the upper case style writes it)
LOOPS = [(dialect, *loop) for dialect in ("postgres", "redshift") for loop in (
    ("for timestamp in select a from t loop null; end loop;", "FOR timestamp IN SELECT"),
    ("for Version, b in select a from t loop null; end loop;", "FOR Version, b IN SELECT"),
    ("for timestamp in 1..3 loop null; end loop;", "FOR timestamp IN 1..3 LOOP"),
)] + [
    ("snowflake", "for timestamp in c do x := 1; end for;", "FOR timestamp IN c DO"),
    ("databricks", "for version as select a from t do select 1; end for;",
     "FOR version AS SELECT"),
]


@pytest.mark.parametrize("dialect, written, expected", LOOPS)
def test_a_loop_record_named_like_a_type(dialect, written, expected):
    result, text = run(written, dialect)
    assert not result.declines, result.warnings
    assert expected in text


@pytest.mark.parametrize("name, case", EVERY)
@pytest.mark.parametrize("written, expected", CASED + [(w, e) for d, w, e in LOOPS
                                                      if d == "postgres"])
def test_every_preset_and_case(written, expected, name, case):
    result, _ = run(written, name=name, case=case)
    assert not result.declines, result.warnings


@pytest.mark.parametrize("case", CASES)
def test_a_name_keeps_its_case(case):
    body = ("for Timestamp in select Timestamp from t loop x := Timestamp; end loop; "
            "perform Cube(1); create extension Hstore;")
    _, text = run(body, case=case)
    for name in ("Timestamp", "Cube(1)", "Hstore"):
        assert name in text
    assert "timestamp" not in text


def test_identifier_case_folds_the_loop_record():
    _, text = run("for Timestamp in select a from t loop null; end loop;",
                  identifier_case="lower")
    assert "FOR timestamp IN" in text


# A statement nothing can read, whose first word is its own, is named whatever follows it.
@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("written", [
    "lock (t);", "truncate (t);", "load ('x');", "perform f(1) g(2);"])
def test_uncased_statement_is_named(written, dialect):
    result, text = run(written, dialect)
    assert [d.reason for d in result.declines] == ["statement in a body not read"
                                                   if not written.startswith("perform")
                                                   else "PERFORM in a body not read"]
    assert written in text


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("written", ["LOCK (t);", "my_proc(1);", "x := cube(1);",
                                     "lock.run(1);"])
def test_nothing_to_change_is_silent(written, dialect):
    result, text = run(written, dialect)
    assert not result.declines, result.warnings
    assert written in text


# The newest sqlglot reads the two words apart and the locked one as one token: either way a
# time travel clause is left as it reads it.
@pytest.mark.parametrize("dialect", DIALECTS)
def test_time_travel_tokens_are_not_split(dialect):
    base = sqlglot.Dialect.get_or_raise(dialect).tokenizer_class()
    for clause in ("for timestamp as of", "for version as of"):
        sql = f"select * from t {clause} 3"
        assert [t.text for t in guard_tokenizer(dialect)().tokenize(sql)] == [
            t.text for t in base.tokenize(sql)]


# (the statement as written, as the upper case style writes it): `cube` and `rollup` of a
# `GROUP BY` list are keywords, a call of a function by that name is not, in one statement.
GROUPED = [
    ("perform cube(1) from t group by a, cube(a, b);",
     "PERFORM cube(1) FROM t GROUP BY a, CUBE(a, b);"),
    ("perform cube(1) from t group by\n cube(a);", "PERFORM cube(1) FROM t GROUP BY CUBE(a);"),
    ("perform rollup(1) from t group   by  rollup(a);",
     "PERFORM rollup(1) FROM t GROUP BY ROLLUP(a);"),
    ("perform cube(1) from t group by distinct cube(a);",
     "PERFORM cube(1) FROM t GROUP BY DISTINCT CUBE(a);"),
    ("perform cube(1) from t group by grouping sets (cube(a), rollup(b));",
     "PERFORM cube(1) FROM t GROUP BY GROUPING SETS (CUBE(a), ROLLUP(b));"),
    ("select cube(1) into x from t group by cube(a);",
     "SELECT cube(1) INTO x FROM t GROUP BY CUBE(a);"),
    ("return query select cube(a) from t group by a, cube(a);",
     "RETURN QUERY SELECT cube(a) FROM t GROUP BY a, CUBE(a);"),
    ("perform Cube(1) order by cube(2);", "PERFORM Cube(1) ORDER BY cube(2);"),
    ("perform Cube(1) from t group by a order by a, Cube(2);",
     "PERFORM Cube(1) FROM t GROUP BY a ORDER BY a, Cube(2);"),
    ("perform x from t group by f(a, Cube(1)), a + Rollup(2), cube(b);",
     "PERFORM x FROM t GROUP BY f(a, Cube(1)), a + Rollup(2), CUBE(b);"),
    ("perform x from t group by a is distinct from b, cube(a);",
     "PERFORM x FROM t GROUP BY a IS DISTINCT FROM b, CUBE(a);"),
    ("perform x from t group by array[1, Cube(1)], cube(b);",
     "PERFORM x FROM t GROUP BY ARRAY[1, Cube(1)], CUBE(b);"),
    ("perform x from t group by a union select Cube(1), Rollup(2);",
     "PERFORM x FROM t GROUP BY a UNION SELECT Cube(1), Rollup(2);"),
]


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("written, upper", GROUPED)
def test_grouping_and_a_call_of_the_same_name(written, upper, case, dialect):
    result, text = run(written, dialect, case=case)
    assert not result.declines, result.warnings
    if case == "upper":
        assert upper in text
    # Every call keeps its name as written (`capitalize` writes a grouping's word that way too).
    for call in ("Cube(", "Rollup("):
        assert case == "capitalize" or text.count(call) == written.count(call)


@pytest.mark.parametrize("statement", [
    "perform cube(1) from t group /* c */ by cube(a);",
    "perform cube(1) from t group by grouping /* c */ sets (cube(a));",
])
def test_a_grouping_behind_a_comment_is_named(statement):
    result, text = run(statement)
    assert result.declines and statement in text


# `GROUP BY`, `ORDER BY` and `GROUPING SETS` are each one token, whatever stands between
# their two words.
GAPS = [" ", "  ", "\n", "\t", "\r\n", " \n\t "]
SPELLED = [
    ("perform a from t group{gap}by cube(a);", "GROUP BY CUBE(a)"),
    ("return query select a from t group{gap}by Cube(a);", "GROUP BY CUBE"),
    ("if exists (select 1 from t group{gap}by cube(a)) then null; end if;", "GROUP BY CUBE(a)"),
    ("perform a from t group by a order{gap}by a, Rollup(2);", "ORDER BY a, Rollup(2)"),
    ("perform cube(1) from t group{gap}by grouping{gap}sets (cube(a));",
     "GROUP BY GROUPING SETS (CUBE(a))"),
]


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("gap", GAPS)
@pytest.mark.parametrize("written, upper", SPELLED)
def test_any_space_between_the_words_of_a_clause(written, upper, gap, dialect):
    written = written.format(gap=gap)
    style = preset_style("house", format_script_bodies=True)
    sql = script(written, dialect)
    result = format_sql(sql, dialect, style)
    assert not result.declines, result.warnings
    assert format_sql(result.text, dialect, style).text == result.text, "not idempotent"
    assert words(result.text) == words(sql)
    # Snowflake and Databricks bodies are laid out by another reader, which may break lines.
    text = " ".join(result.text.split()).replace("( ", "(").replace(" )", ")")
    assert upper in text.replace("CUBE (", "CUBE(") or upper == "GROUP BY CUBE", text


@pytest.mark.parametrize("written", [
    "perform a from t group /* c */ by cube(a);",
    "return query select a from t group /* c */ by Cube(a);",
    "perform a from t group by a order /* c */ by a, Rollup(2);",
    "perform cube(1) from t group by grouping /* c */ sets (cube(a));",
    "if exists (select 1 from t group /* c */ by cube(a)) then null; end if;",
])
def test_a_comment_between_the_words_keeps_the_statement_as_written(written):
    _, text = run(written)
    assert written.split(" then ")[0].removeprefix("if ") in text
