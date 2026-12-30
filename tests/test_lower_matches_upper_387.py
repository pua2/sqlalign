"""`keyword_case = "lower"` lays a statement out as `upper` does (#387).

The casing pass (`keywordcase.apply`) lowers every bare word the parse does not name an
identifier, and the parse names few: a type of the author's, an option word with no keyword
of its own, a table hint. The upper-case layout leaves those words as written, so a
statement such as a T-SQL `CREATE TABLE ... WITH (DISTRIBUTION = ROUND_ROBIN) AS SELECT` came
out of `upper` laid out and out of `lower` as written, and `capitalize` and `preserve`, which
need the two layouts to agree, passed it through unformatted too.

Each statement below is held in all four cases to the same four facts: the layout is the one
`upper` writes (letter case aside), nothing is declined, the output is a fixed point, and no
word is added, dropped or moved.
"""
import re
from dataclasses import replace

import pytest
import sqlglot

from sqlalign import tokenguard
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE

CASES = ("upper", "lower", "capitalize", "preserve")


def body(tag: str, statement: str) -> str:
    """A plpgsql function whose body holds `statement`."""
    return (f"CREATE FUNCTION f() RETURNS int AS {tag}\nBEGIN\n  {statement};\n  RETURN 1;\n"
            f"END;\n{tag} LANGUAGE plpgsql;")


# (dialect, statement, the author's words that keep their case in every keyword_case)
STATEMENTS = {
    "plpgsql_as": ("redshift", """CREATE OR REPLACE PROCEDURE p(a INT)
AS $$
DECLARE
    x INT;
BEGIN
    SELECT INTO x 1 AS y FROM t;
END;
$$ LANGUAGE plpgsql;
""", ("p", "a", "x", "y", "t")),
    "ctas_round_robin": (
        "tsql", "CREATE TABLE T WITH (DISTRIBUTION = ROUND_ROBIN) AS SELECT * FROM A",
        ("DISTRIBUTION", "ROUND_ROBIN")),
    "ctas_hash": (
        "tsql", "CREATE TABLE [cso].[DimAccount] WITH (DISTRIBUTION = HASH([id])) AS "
        "SELECT * FROM [asb].[DimAccount] OPTION (LABEL = 'CTAS');",
        ("DISTRIBUTION", "[cso].[DimAccount]", "[asb].[DimAccount]")),
    "postgres_ctas": (
        "postgres", "CREATE TABLE T WITH (FILLFACTOR = 10, Autovacuum_Enabled = FALSE) AS "
        "SELECT 1 A;", ("Autovacuum_Enabled",)),
    "procedure_user_type": (
        "tsql", "CREATE PROCEDURE dbo.GetIt @id tSessionId, @hash int OUTPUT AS SELECT @id",
        ("tSessionId", "GetIt", "@hash")),
    "table_hints": (
        "tsql", "SELECT a FROM Orders WITH (NOLOCK, READPAST) JOIN B WITH (UPDLOCK, SNAPSHOT) "
        "ON 1 = 1", ("Orders",)),
    "unnest_in_tsql": (
        "tsql", "SELECT s FROM tests CROSS JOIN UNNEST(scores) AS t(score)", ("scores",)),
    "for_key_share": ("postgres", "SELECT * FROM t FOR KEY SHARE", ()),
    "body_ctas": ("postgres", body("$$", "CREATE TEMP TABLE X WITH (FILLFACTOR = 10) AS "
                                      "SELECT 1 AS A"), ("FILLFACTOR",)),
    "body_for_key_share": ("postgres", body("$$", "SELECT a INTO b FROM t FOR KEY SHARE"),
                           ()),
    "body_tagged": ("postgres", body("$body$", "CREATE TEMP TABLE X WITH (FILLFACTOR = 10) "
                                        "AS SELECT 1 AS A"), ("FILLFACTOR", "$body$")),
    "body_codec": ("redshift", body("$$", "CREATE TEMP TABLE q (a INT ENCODE Custom_Codec)"),
                   ("Custom_Codec",)),
    "do_block": ("postgres", "DO $$ BEGIN CREATE TABLE X WITH (FILLFACTOR = 10) AS SELECT 1 "
                 "AS A; END $$;", ("FILLFACTOR",)),
    "key_as_a_loop_name": ("postgres", """CREATE FUNCTION f() RETURNS int AS $$
DECLARE key record;
BEGIN
  FOR KEY IN SELECT * FROM t LOOP
    RAISE NOTICE '%', key;
  END LOOP;
  RETURN 1;
END;
$$ LANGUAGE plpgsql;
""", ("KEY", "key")),
}

# The layout `lower` writes, exactly, for a few of them.
LOWER = {
    "ctas_round_robin": """create table T
with (DISTRIBUTION = ROUND_ROBIN)
as
select *
from A
""",
    "ctas_hash": """create table [cso].[DimAccount]
with (DISTRIBUTION = HASH([id]))
as
select *
from [asb].[DimAccount]
option (label = 'CTAS');
""",
    "procedure_user_type": """create procedure dbo.GetIt @id tSessionId, @hash int output as
select @id
""",
    "table_hints": """select a
from Orders with (nolock, readpast)
join B with (updlock, snapshot) on 1 = 1
""",
}

CAPITALIZE = """Create Table T
With (DISTRIBUTION = ROUND_ROBIN)
As
Select *
From A
"""


def run(name: str, case: str):
    dialect, sql, _ = STATEMENTS[name]
    # a `DO` block is left as written unless `format_script_bodies` is on
    return format_sql(sql, dialect,
                      replace(HOUSE, keyword_case=case, format_script_bodies=True))


def words(text: str) -> list[str]:
    return [w.casefold() for w in re.findall(r"[A-Za-z_]\w*", text)]


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("name", STATEMENTS)
def test_the_layout_is_uppers_with_only_keyword_case_changed(name, case):
    out, upper = run(name, case), run(name, "upper")
    assert not out.declines, out.declines
    assert not upper.declines, upper.declines
    assert out.text.casefold() == upper.text.casefold()


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("name", STATEMENTS)
def test_the_output_is_a_fixed_point(name, case):
    dialect, _, _ = STATEMENTS[name]
    style = replace(HOUSE, keyword_case=case)
    once = run(name, case).text
    assert format_sql(once, dialect, style).text == once


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("name", STATEMENTS)
def test_no_word_is_added_dropped_or_moved_and_the_authors_names_keep_their_case(name, case):
    _, sql, kept = STATEMENTS[name]
    out = run(name, case).text
    assert words(out) == words(sql)
    for word in kept:
        assert word in out, (word, out)


@pytest.mark.parametrize("name", LOWER)
def test_lower_writes_this_layout(name):
    assert run(name, "lower").text + "\n" == LOWER[name]


def test_capitalize_cases_the_words_it_governs_and_nothing_else():
    assert run("ctas_round_robin", "capitalize").text + "\n" == CAPITALIZE


def kept(stmt: str, formatted: str, dialect: str = "tsql") -> str:
    """`tokenguard.keep_names` as the engine calls it, under `lower`."""
    return tokenguard.keep_names(stmt, formatted, dialect, replace(HOUSE, keyword_case="lower"),
                                 sqlglot.parse(stmt, read=dialect))


def test_a_name_the_casing_pass_lowered_is_written_as_the_author_wrote_it():
    stmt = "CREATE PROCEDURE P @A tSessionId, @B tSessionId AS SELECT 1"
    assert kept(stmt, stmt.lower()) == "create procedure P @A tSessionId, @B tSessionId as select 1"


def test_a_name_whose_lowering_changes_its_length_is_written_back_whole():
    stmt = "CREATE PROCEDURE P @A \u0130Type, @B \u0130Type AS SELECT 1"
    assert kept(stmt, stmt.lower()) == (
        "create procedure P @A \u0130Type, @B \u0130Type as select 1")


@pytest.mark.parametrize("formatted", [
    "select 'abc' from t",            # a string is not a word: left to the guard
    "select 'ABC' from other",        # a word that is another word is not a case change
    "select 'ABC' from t from t",     # the texts do not line up token for token
], ids=["string", "other-word", "token-count"])
def test_only_a_word_that_changed_in_case_alone_is_written_back(formatted):
    stmt = "SELECT 'ABC' FROM TBL"
    assert kept(stmt, formatted) == formatted


def test_a_statement_read_as_raw_text_is_left_to_the_guard():
    stmt = "GRANT ALL ON ALL TABLES IN SCHEMA Public TO U"
    assert kept(stmt, stmt.lower(), "postgres") == stmt.lower()


def test_a_body_whose_words_do_not_line_up_is_left_as_the_casing_pass_wrote_it():
    stmt = "CREATE FUNCTION f() RETURNS int AS $$ BEGIN CREATE TABLE X WITH (FILLFACTOR = 10) " \
           "AS SELECT 1; END $$ LANGUAGE plpgsql;"
    formatted = stmt.lower().replace("select 1", "select 1, 2")
    assert kept(stmt, formatted, "postgres") == formatted


def test_texts_with_another_number_of_tokens_are_not_read_one_for_one():
    stmt = "SELECT A FROM tFoo"
    formatted = "select a from tfoo extra"
    assert kept(stmt, formatted) == formatted


def test_a_body_word_is_judged_by_the_body_not_by_the_statement():
    """`Version` is a keyword of the dialect and, declared in the body, a name there."""
    stmt = ("CREATE FUNCTION f() RETURNS int AS $$ DECLARE Version int; BEGIN Version := 1; "
            "RETURN Version; END $$ LANGUAGE plpgsql;")
    assert kept(stmt, stmt.lower(), "postgres").count("Version") == 3


def test_a_body_whose_tag_changed_is_not_read():
    stmt = ("CREATE FUNCTION f() RETURNS int AS $a$ BEGIN CREATE TABLE X WITH (FILLFACTOR = 10) "
            "AS SELECT 1; END $a$ LANGUAGE plpgsql;")
    formatted = stmt.lower().replace("$a$", "$b$")
    assert "FILLFACTOR" not in kept(stmt, formatted, "postgres")


def test_a_body_keyword_is_still_lowered_when_a_name_beside_it_is_kept():
    """The body is read by its own plan: `TEMP` and `Count(` are not names there."""
    out = format_sql(body("$$", "SELECT Count(*) INTO n FROM t"), "postgres",
                     replace(HOUSE, keyword_case="lower"))
    assert "select count(*) into n" in out.text
    out = format_sql(body("$$", "CREATE TEMP TABLE x WITH (FILLFACTOR = 10) AS SELECT 1 AS a"),
                     "postgres", replace(HOUSE, keyword_case="lower"))
    assert "create temp table x" in out.text and "with (FILLFACTOR = 10)" in out.text


def test_a_language_name_in_another_case_is_laid_out_under_lower():
    sql = "CREATE FUNCTION f() RETURNS int AS $$ BEGIN RETURN 1; END; $$ LANGUAGE PLPGSQL;"
    out = format_sql(sql, "postgres", replace(HOUSE, keyword_case="lower"))
    assert not out.declines and out.text.endswith("language PLPGSQL;")


def test_the_do_block_is_really_laid_out():
    out = run("do_block", "lower")
    assert out.text != STATEMENTS["do_block"][1] and "with (FILLFACTOR = 10)" in out.text
