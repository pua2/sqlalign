"""#482 (1.8): whether a word spelled like a name of its statement is that name or a keyword is
read from where it stands. A plain name is put in its place (`sqlalign.grammarwords`): where the
statement no longer reads, only the grammar can have written the word, so it follows
`keyword_case`; where it still does, the word may be a name and is kept."""
import re
import time

import pytest
from test_internal_errors_396 import words

from sqlalign import grammarwords, sqlcache, tokenguard
from sqlalign.casing import parse_dialect
from sqlalign.formatter import format_sql
from sqlalign.style import preset_style

CASES = ["upper", "lower", "capitalize", "preserve"]
DIALECTS = ["databricks", "postgres", "redshift", "snowflake", "tsql"]
PG = ["postgres", "redshift"]
FOLDS = {"postgres": "lower", "redshift": "lower", "snowflake": "upper"}


def run(sql: str, dialect: str = "postgres", case: str = "lower", **settings) -> str:
    style = preset_style("house", keyword_case=case, **settings)
    result = format_sql(sql, dialect, style)
    assert not result.warnings, result.warnings
    assert format_sql(result.text, dialect, style).text == result.text, "not idempotent"
    assert words(result.text) == words(sql), "a word was added, dropped or moved"
    return " ".join(result.text.split())


def spelled(word: str, case: str) -> str:
    return {"lower": word.lower(), "capitalize": word.capitalize()}.get(case, word)


def uses(word: str, text: str) -> list[str]:
    return re.findall(rf"\b{word}\b", text, re.IGNORECASE)


# A statement, the word, and what each use of it is: `n` a name, `k` a keyword.
PLACES = [
    ("SELECT OVER, SUM(a) OVER (ORDER BY b) FROM t;", "OVER", "nk", DIALECTS),
    ("SELECT t.PARTITION, SUM(a) OVER (PARTITION BY b) FROM t;", "PARTITION", "nk", DIALECTS),
    ("SELECT t.LIMIT FROM t LIMIT 5;", "LIMIT", "nk",
     ["databricks", "postgres", "redshift", "snowflake"]),
    ("SELECT t.EXTRACT, EXTRACT(DAY FROM d) FROM t;", "EXTRACT", "nk", PG),
    ("SELECT t.FROM, EXTRACT(DAY FROM d) FROM t;", "FROM", "nkk", PG),
    ("SELECT t.TRIM, TRIM(BOTH 'x' FROM b) FROM t;", "TRIM", "nk", PG),
    ("SELECT t.BOTH, TRIM(BOTH 'x' FROM b) FROM t;", "BOTH", "nk", PG),
    ("SELECT t.FOR, SUBSTRING(b FROM 1 FOR 2) FROM t;", "FOR", "nk", PG),
    ("SELECT t.INTERVAL, INTERVAL '1 day' FROM t;", "INTERVAL", "nk", ["postgres", "snowflake"]),
    ("SELECT t.CASE, CASE WHEN a = 1 THEN 2 END FROM t;", "CASE", "nk", DIALECTS),
    ("SELECT t.LEFT FROM t LEFT JOIN u ON t.a = u.a;", "LEFT", "nk", DIALECTS),
    ("SELECT t.ORDER FROM t ORDER BY a;", "ORDER", "nk", DIALECTS),
    ("SELECT t.UNION FROM t UNION SELECT a FROM u;", "UNION", "nk", DIALECTS),
    ("SELECT ROWS, SUM(a) OVER (ORDER BY b ROWS BETWEEN c + 1 PRECEDING AND CURRENT ROW) "
     "FROM t;", "ROWS", "nk", ["postgres"]),
    ("SELECT RANGE, SUM(a) OVER (ORDER BY b RANGE BETWEEN INTERVAL '1 day' PRECEDING AND "
     "CURRENT ROW) FROM t;", "RANGE", "nk", ["postgres"]),
    ("CREATE TABLE t (KEY INT, PRIMARY KEY (a));", "KEY", "nk", DIALECTS),
    ("ALTER TABLE t ADD COLUMN FIRST INT FIRST;", "FIRST", "nk", ["databricks"]),
    ("ALTER TABLE t ADD COLUMN AFTER INT AFTER b;", "AFTER", "nk", ["databricks"]),
    ("CREATE INDEX CONCURRENTLY IF NOT EXISTS i ON t (EXISTS);", "EXISTS", "kn", ["postgres"]),
    ("COMMENT ON COLUMN t.COMMENT IS 'x';", "COMMENT", "kn", PG),
    ("DELETE FROM t WHERE t.DELETE = 1;", "DELETE", "kn", DIALECTS),
]


# The places the first pass of #482 covered, which stay covered.
COVERED = [
    ("SELECT FIRST FROM t ORDER BY a, b NULLS FIRST;", "FIRST", "nk", DIALECTS),
    ("SELECT a FROM t WHERE b IN (SELECT UPDATE FROM u FOR UPDATE);", "UPDATE", "nk",
     ["postgres"]),
    ("SELECT SHARE FROM t FOR SHARE;", "SHARE", "nk", ["postgres"]),
]


def check(sql: str, word: str, roles: str, dialect: str, case: str, fold: str = "preserve"):
    text = run(sql, dialect, case, identifier_case=fold)
    name = word if fold == "preserve" else getattr(word, fold)()
    want = [name if role == "n" else spelled(word, case) for role in roles]
    assert uses(word, text) == want, (dialect, text)


@pytest.mark.parametrize("sql, word, roles, dialects", PLACES)
@pytest.mark.parametrize("case", ["lower", "capitalize"])
def test_each_word_by_where_it_stands(sql, word, roles, dialects, case):
    for dialect in dialects:
        check(sql, word, roles, dialect, case)


@pytest.mark.parametrize("sql, word, roles, dialects", PLACES + COVERED)
def test_every_keyword_case_with_every_identifier_case(sql, word, roles, dialects):
    """`upper` and `preserve` are controls: they print these statements as they did."""
    for dialect in dialects:
        for case in CASES:
            for fold in {"preserve", FOLDS.get(dialect, "preserve")}:
                check(sql, word, roles, dialect, case, fold)


def test_a_built_in_call_beside_a_column_of_its_name():
    for function_case in ("keyword", "lower", "upper", "preserve"):
        text = run("SELECT t.SUM, SUM(a) FROM t;", function_case=function_case)
        want = "sum" if function_case in ("keyword", "lower") else "SUM"
        assert uses("SUM", text) == ["SUM", want]


# Controls, right before and after: a name may stand where each of these does, so it is kept.
KEPT = [
    ("SELECT Filter FROM T AS Filter;", "Filter", PG),
    ("SELECT Rows Over FROM T;", "Over", ["postgres"]),
    ("SELECT A Nulls, B First FROM T ORDER BY First, Nulls;", "First", PG),
    ("ANALYZE Rank (Rank);", "Rank", ["postgres"]),
    ("COPY VALUES (VALUES) FROM STDIN;", "VALUES", ["postgres"]),
    ("CREATE TABLE T (LIST INT, INDEX LIST (LIST));", "LIST", ["snowflake"]),
    ("MERGE INTO T USING Delta ON T.A = Delta.A WHEN MATCHED THEN DELETE;", "Delta",
     ["databricks"]),
    ("SELECT Encode Raw, T.Raw FROM T;", "Raw", ["redshift"]),
    ('SELECT "Over", T.Over FROM T;', "Over", PG),
    ("SELECT A FROM T WITH (FORCESEEK(CHECKSUM(CHECKSUM)));", "CHECKSUM", ["tsql"]),
    ("CREATE TABLE T (LZO INT, A INT ENCODE LZO);", "LZO", ["databricks", "snowflake"]),
]


@pytest.mark.parametrize("sql, word, dialects", KEPT)
@pytest.mark.parametrize("case", CASES)
def test_a_word_that_may_be_a_name_is_kept(sql, word, dialects, case):
    for dialect in dialects:
        text = run(sql, dialect, case)
        assert uses(word, text) == uses(word, sql), (dialect, text)


def test_a_unit_of_a_kept_statement_is_cased_with_no_name_like_it():
    """A control. The unit is a word of its own in the parse, so a kept statement asks about it
    too."""
    result = format_sql("select interval 1 hour, interval '1' day;", "postgres",
                        preset_style("house"))
    assert result.warnings and result.text == "SELECT INTERVAL 1 hour, INTERVAL '1' DAY;"


def test_the_header_of_a_routine_beside_a_name_of_its_body():
    text = run("CREATE FUNCTION f() RETURNS INT AS $$ DECLARE LANGUAGE INT; BEGIN "
               "SELECT OVER, SUM(a) OVER (ORDER BY b) INTO x FROM t; RETURN 1; END $$ "
               "LANGUAGE plpgsql;")
    assert text.endswith("$$ language plpgsql;")
    assert "declare LANGUAGE int;" in text
    assert uses("OVER", text) == ["OVER", "over"]


def test_the_lock_of_a_loop_query_beside_a_variable_called_key():
    """Half cased before (`FOR key SHARE`), or the whole function declined."""
    for case, lock in (("lower", "for key share"), ("upper", "FOR KEY SHARE"),
                       ("capitalize", "For Key Share")):
        text = run("create function f() returns int as $$ begin for key in select a from t "
                   "for key share loop b := key; end loop; return 1; end $$ language plpgsql;",
                   case=case)
        assert f" {lock} " in text and "b := key;" in text


@pytest.mark.parametrize("fold", ["preserve", "lower"])
def test_a_declared_variable_is_a_name_and_the_from_of_a_delete_is_not(fold):
    """`declare from int` parses as a query from a table `int`: it is still a declaration."""
    for case, start in (("lower", "delete from t"), ("upper", "DELETE FROM t"),
                        ("capitalize", "Delete From t")):
        text = run("create function f() returns int as $$ declare from int; begin delete from t "
                   "using u where t.a = u.a; return 1; end $$ language plpgsql;", case=case,
                   identifier_case=fold)
        assert start in text and re.search(r"(?i:declare) from (?i:int);", text)


def test_explain_reads_the_statement_inside_it():
    text = run("EXPLAIN SELECT t.LIMIT FROM t LIMIT 5;")
    assert uses("LIMIT", text) == ["LIMIT", "limit"]


@pytest.mark.parametrize("position", ["FIRST", "AFTER b"])
@pytest.mark.parametrize("case", ["lower", "capitalize"])
def test_the_place_of_an_added_column_is_cased(position, case):
    """Declined before: the comparison read the place as a text of its own."""
    word = position.split()[0]
    assert spelled(word, case) in run(f"ALTER TABLE t ADD COLUMN c INT {position};",
                                      "databricks", case)


# ---- the rule itself -------------------------------------------------------

def placed(sql: str, dialect: str = "postgres", names: str = "") -> str:
    """The words of `sql` found to be the grammar's, `names` being the names to ask about."""
    trees = sqlcache.parse(sql, read=parse_dialect(dialect))
    found = tokenguard.grammar_words(sql, trees, dialect, frozenset(names.split()))
    return " ".join(t.raw for t in tokenguard._tokens(sql, dialect) if t.start in found)


@pytest.mark.parametrize("sql, names, want", [
    ("SELECT a FROM t ORDER BY b NULLS FIRST", "nulls first", "NULLS FIRST"),
    ("SELECT nulls first FROM t", "nulls first", ""),
    ("SELECT a FROM t ORDER BY b, nulls", "nulls", ""),
    ("SELECT SUBSTRING(a FOR share) FROM t", "share", ""),
    ("SELECT SUBSTRING(a FROM 1 FOR 2) FROM t", "for from", "FROM FOR FROM"),
    ("SELECT a FROM t FOR KEY SHARE", "key share", "KEY SHARE"),
    ("SELECT INTERVAL '1' DAY", "day", "DAY"),
    ("SELECT INTERVAL '1' WEEKS", "weeks", ""),          # not a unit the manual lists
    ("SELECT INTERVAL '1 day' month", "month", ""),      # the string holds the unit: an alias
    ("SELECT SUM(a) OVER (ORDER BY rows) FROM t", "rows", ""),
    ("SELECT SUM(a) OVER (ORDER BY b ROWS 1 PRECEDING) FROM t", "rows", "ROWS"),
    ("SELECT a FROM t CROSS JOIN u", "cross", "CROSS"),
])
def test_what_only_the_grammar_can_have_written(sql, names, want):
    assert placed(sql, names=names) == want


@pytest.mark.parametrize("dialect", ["snowflake", "tsql"])
def test_a_word_after_an_interval_string_is_an_alias_elsewhere(dialect):
    assert placed("SELECT INTERVAL '1' DAY", dialect, "day") == ""


def test_nothing_is_read_when_no_word_is_spelled_like_a_name(monkeypatch):
    monkeypatch.setattr(grammarwords, "_with_a_name",
                        lambda *_: pytest.fail("the statement was read again"))
    assert placed("SELECT a, SUM(b) OVER (ORDER BY c) FROM t LIMIT 1") == ""


def test_a_long_statement_is_read_a_bounded_number_of_times(monkeypatch):
    calls = []
    real = grammarwords._with_a_name
    monkeypatch.setattr(grammarwords, "_with_a_name", lambda *a: calls.append(1) or real(*a))
    sql = "SELECT OVER, " + ", ".join(
        f"SUM(c{i}) OVER (ORDER BY d{i})" for i in range(800)) + " FROM t"
    assert placed(sql).split() == ["OVER"] * 800
    assert len(calls) <= grammarwords._READINGS


def test_a_long_statement_with_many_kinds_of_place_is_cased_whole():
    """A control: the first pass had these by a list."""
    ends = ["NULLS FIRST", "DESC NULLS FIRST", "ASC NULLS FIRST", "+ 1 NULLS FIRST",
            "* B NULLS FIRST", "NULLS FIRST, B", "DESC NULLS FIRST, B"]
    sql = "SELECT FIRST, " + ", ".join(
        f"SUM(C{i}) OVER (ORDER BY C{i} {ends[i % len(ends)]})" for i in range(1000)) + " FROM T;"
    result = run_once(sql)
    assert not result.warnings and uses("FIRST", result.text) == ["FIRST"] + ["first"] * 1000


def test_time_stays_in_step_with_length():
    """A control: main is linear here too."""
    def seconds(items: int) -> float:
        sql = "SELECT FIRST FROM t ORDER BY " + ", ".join(
            f"c{i} NULLS FIRST" for i in range(items)) + ";"
        started = time.process_time()
        assert not run_once(sql).warnings
        return time.process_time() - started

    seconds(50)
    assert seconds(1600) < 12 * max(seconds(400), 0.05)


def run_once(sql: str):
    return format_sql(sql, "postgres", preset_style("house", keyword_case="lower"))
