"""#482 (1.8): a column named like a keyword kept every use of that word in the statement as
written, so `SELECT FIRST FROM t ORDER BY a NULLS FIRST` left the real `FIRST` upper. A word is
cased now where only the grammar can have written it (`sqlalign.grammarwords`, whose own tests
are in test_names_by_position_482.py). These are the places the first pass covered."""
import re

import pytest
from test_internal_errors_396 import words

from sqlalign import tokenguard
from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, preset_style

CASES = ["upper", "lower", "capitalize", "preserve"]
EVERY = [(name, case) for name in sorted(PRESETS) for case in CASES]
DIALECTS = ["databricks", "postgres", "redshift", "snowflake", "tsql"]
PG = ["postgres", "redshift"]
FRAME = "SELECT {}, SUM(a) OVER (ORDER BY b %s) FROM t;"

# A statement, its place's keyword spelled like the column `{}`, and the keyword as cased.
STATEMENTS = [
    ("SELECT {} FROM t ORDER BY a NULLS FIRST;", "FIRST", DIALECTS),
    ("SELECT {} FROM t ORDER BY a DESC NULLS LAST;", "LAST", DIALECTS),
    ("SELECT {} FROM t ORDER BY a + 1 NULLS FIRST, b;", "NULLS", DIALECTS),
    (FRAME % "ROWS BETWEEN UNBOUNDED PRECEDING AND CURRENT ROW", "UNBOUNDED", DIALECTS),
    (FRAME % "ROWS BETWEEN 1 PRECEDING AND CURRENT ROW", "PRECEDING", DIALECTS),
    (FRAME % "RANGE BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING", "RANGE", DIALECTS),
    ("SELECT {}, SUM(a) OVER (ORDER BY b GROUPS BETWEEN 1 PRECEDING AND 1 FOLLOWING "
     "EXCLUDE TIES) FROM t;", "TIES", ["postgres"]),
    ("SELECT {}, COUNT(*) FILTER (WHERE a > 0) FROM t;", "FILTER", ["databricks", "postgres"]),
    ("SELECT {}, PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY a) FROM t;", "WITHIN",
     ["postgres", "redshift", "snowflake", "tsql"]),
    ("SELECT {} FROM t ORDER BY a OFFSET 5 ROWS FETCH NEXT 5 ROWS ONLY;", "NEXT", ["postgres"]),
    ("SELECT {} FROM t ORDER BY a OFFSET 5 ROWS;", "OFFSET", ["postgres"]),
    ("SELECT {} FROM t ORDER BY a FETCH FIRST 5 ROWS ONLY;", "FIRST", ["postgres"]),
    ("SELECT {} FROM t FOR UPDATE SKIP LOCKED;", "SKIP", ["postgres"]),
    ("SELECT {} FROM t FOR UPDATE OF t NOWAIT;", "NOWAIT", ["postgres"]),
    ("SELECT {} FROM t FOR NO KEY UPDATE;", "KEY", ["postgres"]),
    ("SELECT {} FROM t FOR KEY SHARE;", "SHARE", ["postgres"]),
    ("SELECT {}, INTERVAL '1' DAY FROM t;", "DAY", ["databricks"]),
]


def run(sql: str, dialect: str = "postgres", name: str = "house", case: str = "lower",
        identifier_case: str = "preserve") -> str:
    style = preset_style(name, keyword_case=case, identifier_case=identifier_case)
    result = format_sql(sql, dialect, style)
    assert not result.declines, result.warnings
    assert format_sql(result.text, dialect, style).text == result.text, "not idempotent"
    assert words(result.text) == words(sql), "a word was added, dropped or moved"
    return " ".join(result.text.split())


def spelled(word: str, case: str) -> str:
    return {"lower": word.lower(), "capitalize": word.capitalize()}.get(case, word)


def uses(word: str, text: str) -> list[str]:
    return re.findall(rf"\b{word}\b", text, re.IGNORECASE)


@pytest.mark.parametrize("template, word, dialects", STATEMENTS)
@pytest.mark.parametrize("case", CASES)
def test_the_keyword_and_the_column_each_by_its_place(template, word, dialects, case):
    for dialect in dialects:
        text = run(template.format(word), dialect, case=case)
        column, *rest = uses(word, text)
        assert column == word, (dialect, text)                              # as written
        assert rest and spelled(word, case) in rest, (dialect, text)        # the keyword


@pytest.mark.parametrize("name, case", EVERY)
@pytest.mark.parametrize("identifier_case", ["preserve", "lower"])
def test_every_preset_and_case(name, case, identifier_case):
    text = run("SELECT FIRST FROM t ORDER BY a NULLS FIRST;", name=name, case=case,
               identifier_case=identifier_case)
    column = "first" if identifier_case == "lower" else "FIRST"
    assert uses("FIRST", text) == [column, spelled("FIRST", case)]


def test_in_a_function_body():
    text = run("CREATE FUNCTION f() RETURNS int AS $$ BEGIN SELECT FIRST INTO x FROM t "
               "ORDER BY a NULLS FIRST; SELECT KEY INTO x FROM t FOR KEY SHARE; RETURN x; "
               "END $$ LANGUAGE plpgsql;")
    for part in ("select FIRST into x", "nulls first;", "select KEY into x", "for key share;"):
        assert part in text


# Each word here is, or may be, a name where it stands: it stays as written, and the statement
# is laid out.
NAMES = [
    ("SELECT KEY FROM T PIVOT (SUM(A) FOR KEY IN ('x')) AS P;", ["snowflake"], ["KEY"]),
    ("SELECT KEY SHARE FROM T;", PG, ["KEY", "SHARE"]),
    ("SELECT SUBSTRING(A FROM 1 FOR KEY) FROM T;", PG, ["KEY"]),
    ("SELECT SUBSTRING(A FROM 1 FOR SHARE) FROM T;", PG, ["SHARE"]),
    ("CREATE TABLE T (KEY SHARE NOT NULL, SHARE INT);", ["postgres"], ["KEY", "SHARE"]),
    ("SELECT INTERVAL FROM T ORDER BY INTERVAL DESC;", ["tsql", "databricks"], ["INTERVAL"]),
    ("SELECT ANTI.A FROM T ANTI JOIN U ON ANTI.A = U.B;", ["postgres"], ["ANTI"]),
    ("SELECT ASOF.A FROM T ASOF JOIN U ON ASOF.A = U.B;", ["postgres"], ["ASOF"]),
    ("COPY VALUES (VALUES) FROM STDIN;", ["postgres"], ["VALUES"]),
    ("SELECT T.ANY, ANY B FROM T;", ["databricks"], ["ANY"]),
    ("CREATE TABLE T (UNIQUE INT, CONSTRAINT C CHECK (UNIQUE > 0));", ["databricks"],
     ["UNIQUE"]),
    ("ANALYZE Rank (Rank);", ["postgres"], ["Rank"]),
    ("CREATE TABLE t (STREAM INT, FOREIGN KEY (STREAM) REFERENCES STREAM (STREAM));",
     ["databricks"], ["STREAM"]),
    ("CREATE TABLE T (DATE INT, INDEX DATE (DATE));", ["tsql"], ["DATE"]),
]


@pytest.mark.parametrize("sql, dialects, kept", NAMES)
@pytest.mark.parametrize("case", CASES)
def test_a_name_stays_held(sql, dialects, kept, case):
    for dialect in dialects:
        text = run(sql, dialect, case=case)
        for word in kept:
            assert uses(word, text) == uses(word, sql), (dialect, text)


@pytest.mark.parametrize("dialect", ["postgres", "redshift", "snowflake"])
def test_default_output_is_unchanged(dialect):
    sql = "select first from t order by a nulls first;"
    assert run(sql, dialect, case="upper") == "SELECT first FROM t ORDER BY a NULLS FIRST;"


@pytest.mark.parametrize("name", sorted(PRESETS))
def test_the_lock_key_beside_a_column_called_key(name):
    text = run("SELECT KEY FROM t FOR KEY SHARE;", name=name)
    assert text.split()[1] == "KEY" and text.endswith("for key share;")


def recased(monkeypatch, sql: str, at: int, dialect: str = "postgres"):
    """`sql` formatted by a layout that swaps the case of its `at`th word."""
    real = tokenguard.case_keywords

    def faulty(*args):
        out = real(*args)
        found = list(tokenguard.re.finditer(r"[A-Za-z_]+", out))[at]
        return out[:found.start()] + found.group().swapcase() + out[found.end():]

    monkeypatch.setattr(tokenguard, "case_keywords", faulty)
    return format_sql(sql, dialect, preset_style("house", keyword_case="lower"))


FIRST = "SELECT FIRST FROM t ORDER BY a NULLS FIRST;"    # words: select FIRST from t order ...


@pytest.mark.parametrize("at", [1, 3, 6])                 # the column, the table, `a`
def test_the_guard_refuses_a_recased_name(at, monkeypatch):
    result = recased(monkeypatch, FIRST, at)
    assert result.declines and result.text.strip() == FIRST


@pytest.mark.parametrize("at", [0, 2, 7, 8])              # `select`, `from`, `nulls`, `first`
def test_the_guard_accepts_a_recased_keyword(at, monkeypatch):
    assert not recased(monkeypatch, FIRST, at).declines


BODY = ("create function f() returns void as $$ declare a int; begin {} end $$ "
        "language plpgsql;")


@pytest.mark.parametrize("lock", ["for key share", "For Key Share", "FOR KEY SHARE",
                                  "for key share of t nowait"])
@pytest.mark.parametrize("statement", ["SELECT KEY FROM t {};", "SELECT a FROM t AS KEY {};",
                                       "WITH c AS (SELECT KEY FROM t {}) SELECT KEY FROM c;"])
@pytest.mark.parametrize("case", CASES)
def test_a_lock_clause_beside_a_capital_key_lays_out_in_every_case(lock, statement, case):
    sql = statement.format(lock)
    for text in (run(sql, case=case), run(BODY.format(sql), case=case)):
        named = [w for w in uses("KEY", text) if w == "KEY"]
        assert len(named) >= len([w for w in uses("KEY", statement) if w == "KEY"]), text
        keyword = {"lower": "for key share", "capitalize": "For Key Share"}.get(case)
        if keyword:
            assert keyword in text, text


# A name the layout must not recase, and a keyword beside it that it may.
SYNONYM = "CREATE PROCEDURE P AS BEGIN SELECT SHARE FROM T; CREATE SYNONYM S FOR SHARE; END;"
WEEKS = ("CREATE FUNCTION f() RETURNS void AS $$ DECLARE WEEKS int; BEGIN "
         "SELECT INTERVAL '1' WEEKS; END $$ LANGUAGE plpgsql;")


@pytest.mark.parametrize("sql, dialect, name", [(SYNONYM, "tsql", "SHARE"),
                                                (WEEKS, "postgres", "WEEKS")])
def test_the_guard_refuses_a_recased_name_after_for_or_an_interval(sql, dialect, name):
    style = preset_style("house", keyword_case="lower", format_script_bodies=True)
    trees = tokenguard.sqlcache.parse(sql, read=tokenguard.parse_dialect(dialect))
    at = sql.rindex(name)
    faulty = sql[:at] + name.lower() + sql[at + len(name):]
    assert tokenguard.first_change(sql, faulty, dialect, style, trees)
    keyword = sql.index("SELECT")
    cased = sql[:keyword] + "select" + sql[keyword + 6:]
    assert not tokenguard.first_change(sql, cased, dialect, style, trees)


@pytest.mark.parametrize("body", [
    "declare key record; begin for key in select a from t for key share loop null; end loop;",
    "declare share record; begin for share in select a from t for key share loop null; end loop;",
    "declare a int; begin for r in select KEY from t for key share loop null; end loop;",
])
def test_a_lock_in_a_loop_query_beside_its_word_keeps_the_function_laid_out(body):
    sql = f"create function f() returns void as $$ {body} end $$ language plpgsql;"
    assert run(sql, case="upper").startswith("CREATE FUNCTION f()")


KEPT = "SELECT {} , INTERVAL '1' MONTH FROM t ORDER BY a DESC NULLS LAST;"


@pytest.mark.parametrize("identifier_case", ["preserve", "lower"])
def test_a_statement_kept_in_a_body_has_its_proven_keyword_cased_at_once(identifier_case):
    """Redshift keeps the row (its interval would be respelt) and only cases it. The keyword
    was left for a second run, which no longer saw the column's spelling."""
    sql = ("create function f() returns int as $$ declare LAST int; begin "
           + KEPT.format("LAST") + " return 1; end $$ language plpgsql;")
    style = preset_style("dbt", identifier_case=identifier_case)
    once = format_sql(sql, "redshift", style).text
    assert "nulls last;" in once
    assert format_sql(once, "redshift", style).text == once


@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_kept_statement_cases_the_keyword_and_not_the_column(case):
    result = format_sql(KEPT.format("Last").replace("NULLS LAST", "Nulls Last"), "redshift",
                        preset_style("house", keyword_case=case))
    assert result.warnings and "Last ," in result.text
    assert getattr("nulls last", case)() in result.text
