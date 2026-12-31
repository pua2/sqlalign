"""A keyword or type is cased by where it stands (#410), and every T-SQL table hint word follows
one rule (#411).

`keyword_case = "lower"` protects every word spelled like a name of the statement, so an unnamed
argument type (`F(INT)`) kept every `INT` of the statement as written: the `RETURNS INT` came
out upper on the first run and lower on the second, and a column called `ROW` kept the `ROW` of
`CURRENT ROW`. The shield stays the default; the parse releases a word only where it places a
built-in type, a table hint or a window frame's `CURRENT ROW` for certain
(`tokenguard.case_keywords`). Anything else keeps its case, as before.

T-SQL has 23 table hint words. 15 were keywords of the dialect and 8 were not, so
`WITH (NOLOCK, HOLDLOCK)` came out `with (nolock, HOLDLOCK)`. The 8 are placed by the tree (a
table hint), not listed as keywords, so a column, a type or an argument spelled like one is a name.
"""
import re
from dataclasses import replace

import pytest
import sqlglot

from sqlalign import identifiercase, tokenguard
from sqlalign.casing import is_table_hint, parse_dialect
from sqlalign.formatter import format_sql
from sqlalign.keywordcase import UserCalls
from sqlalign.style import HOUSE, PRESETS, preset_style

KEYWORD_CASES = ("upper", "lower", "capitalize", "preserve")
IDENTIFIER_CASES = ("preserve", "upper", "lower")


def style(keyword_case: str, identifier_case: str = "preserve"):
    return replace(HOUSE, keyword_case=keyword_case, identifier_case=identifier_case)


def run(sql: str, dialect: str, keyword_case: str, identifier_case: str = "preserve"):
    return format_sql(sql, dialect, style(keyword_case, identifier_case))


def usable(dialect: str, identifier_case: str) -> bool:
    return identifiercase.refusal(identifier_case, dialect) is None


def shouted(text: str) -> set[str]:
    """The words of `text` with a capital in them."""
    return {w for w in re.findall(r"[A-Za-z_]\w*", text) if w != w.lower()}


# ---- the repros, as the tickets give them ---------------------------------------------------

def test_410_a_type_after_an_unnamed_argument_type_is_lowered_on_the_first_run():
    sql = "CREATE FUNCTION F(INT) RETURNS INT AS $$ begin return 1; end $$ LANGUAGE plpgsql;\n"
    out = run(sql, "postgres", "lower", "lower")
    assert out.text == ("create function f(int)\nreturns int\nas $$\nbegin\n  return 1;\nend\n$$\n"
                        "language plpgsql;\n")
    assert not out.declines
    assert run(out.text, "postgres", "lower", "lower").text == out.text


def test_410_a_column_called_row_does_not_keep_the_row_of_current_row():
    sql = ("SELECT a AS ROW, sum(b) OVER (ORDER BY c ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) "
           "FROM t;\n")
    out = run(sql, "postgres", "lower")
    assert out.text == ("select a as ROW\n"
                        "     , sum(b) over (order by c rows between 1 preceding and current row)\n"
                        "from t;\n")
    assert not out.declines
    assert run(out.text, "postgres", "lower").text == out.text


def test_411_a_hint_list_is_written_in_one_case():
    out = run("SELECT a FROM t WITH (NOLOCK, HOLDLOCK);\n", "tsql", "lower")
    assert out.text == "select a\nfrom t with (nolock, holdlock);\n"
    assert not out.declines


# ---- one spelling as a name and as a keyword in one statement -------------------------------

# (dialect, statement, what `lower` writes with identifier_case preserve, the words with a capital
# that stay: the author's names)
NAMES = {
    "int_argument": ("postgres", "CREATE FUNCTION F(INT) RETURNS INT AS $$ begin return 1; end $$ "
                     "LANGUAGE plpgsql;",
                     "create function F(int)\nreturns int\nas $$\nbegin\n  return 1;\nend\n$$\n"
                     "language plpgsql;", {"F"}),
    "numeric_argument": ("postgres", "CREATE FUNCTION F(NUMERIC) RETURNS NUMERIC AS $$ begin "
                         "return 1; end $$ LANGUAGE plpgsql;",
                         "create function F(numeric)\nreturns numeric\nas $$\nbegin\n  return 1;\n"
                         "end\n$$\nlanguage plpgsql;", {"F"}),
    "row_alias": ("postgres", "SELECT a AS ROW, sum(b) OVER (ORDER BY c ROWS BETWEEN 1 PRECEDING "
                  "AND CURRENT ROW) FROM t;",
                  "select a as ROW\n     , sum(b) over (order by c rows between 1 preceding and "
                  "current row)\nfrom t;", {"ROW"}),
    "row_column_and_table": ("postgres", "SELECT Row, sum(b) OVER (ORDER BY c ROWS BETWEEN 1 "
                             "PRECEDING AND CURRENT ROW) FROM Row WHERE Row > 1;",
                             "select Row\n     , sum(b) over (order by c rows between 1 preceding "
                             "and current row)\nfrom Row\nwhere Row > 1;", {"Row"}),
    "int_column_and_table": ("postgres", "SELECT Int, CAST(x AS INT) FROM Int WHERE Int = "
                             "CAST(1 AS INT);",
                             "select Int\n     , cast(x as int)\nfrom Int\nwhere Int = "
                             "cast(1 as int);", {"Int"}),
    "date_column": ("postgres", "SELECT Date, CAST(x AS DATE) FROM t WHERE Date > DATE "
                    "'2020-01-01';",
                    "select Date\n     , cast(x as date)\nfrom t\nwhere Date > date "
                    "'2020-01-01';", {"Date"}),
    "numeric_column": ("postgres", "SELECT Numeric, CAST(x AS NUMERIC(5, 2)) FROM t WHERE "
                       "Numeric > 1;",
                       "select Numeric\n     , cast(x as numeric(5, 2))\nfrom t\n"
                       "where Numeric > 1;",
                       {"Numeric"}),
    "key_type_value_columns": ("postgres", "CREATE TABLE t (Key INT PRIMARY KEY, Type TEXT, Value "
                               "NUMERIC(5, 2), Numeric INT);",
                               "create table t (\n    Key     int primary key\n  , Type    text\n"
                               "  , Value   numeric(5, 2)\n  , Numeric int\n);",
                               {"Key", "Type", "Value", "Numeric"}),
    "value_and_type_in_a_query": ("postgres", "SELECT Value, Key, Type FROM t WHERE Key = 1 "
                                  "ORDER BY Value;",
                                  "select Value\n     , Key\n     , Type\nfrom t\nwhere Key = 1\n"
                                  "order by Value;", {"Value", "Key", "Type"}),
    "quoted_names": ("postgres", 'SELECT "INT", "ROW", "KEY" FROM t WHERE x = CAST(1 AS INT) AND '
                     'y = CAST(2 AS NUMERIC);',
                     'select "INT"\n     , "ROW"\n     , "KEY"\nfrom t\nwhere x = cast(1 as int)\n'
                     '  and y = cast(2 as numeric);', {"INT", "ROW", "KEY"}),
    "tsql_columns": ("tsql", "SELECT Int, Date, Row FROM t WHERE x = CAST(1 AS INT) AND d = "
                     "CAST(2 AS DATE);",
                     "select Int\n     , Date\n     , Row\nfrom t\nwhere x = cast(1 as int)\n"
                     "  and d = cast(2 as date);", {"Int", "Date", "Row"}),
    "tsql_variables": ("tsql", "DECLARE @Int INT = 1, @Date DATE; SELECT Int FROM t WHERE x = "
                       "CAST(@Int AS INT);",
                       "declare\n    @Int int = 1\n  , @Date date;\n\nselect Int\nfrom t\n"
                       "where x = cast(@Int as int);", {"Int", "Date"}),
    "procedure_variable": ("redshift", "CREATE PROCEDURE p(INT) AS $$ DECLARE Int INT; BEGIN "
                           "Int := 1; END; $$ LANGUAGE plpgsql;",
                           "create procedure p(int)\nas $$\ndeclare\n  Int int;\nbegin\n"
                           "  Int := 1;\nend;\n$$\nlanguage plpgsql;", {"Int"}),
    "function_variable": ("postgres", "CREATE FUNCTION g(INT, a INT) RETURNS INT AS $$ DECLARE "
                          "Int INT; BEGIN Int := a; RETURN Int; END; $$ LANGUAGE plpgsql;",
                          "create function g(int, a int)\nreturns int\nas $$\ndeclare\n  Int int;\n"
                          "begin\n  Int := a;\n  return Int;\nend;\n$$\n"
                          "language plpgsql;", {"Int"}),
    "snowflake_columns": ("snowflake", "SELECT Row, Key, Value FROM t WHERE Row > CAST(1 AS INT);",
                          "select Row\n     , Key\n     , Value\nfrom t\n"
                          "where Row > cast(1 as int);",
                          {"Row", "Key", "Value"}),
    "databricks_columns": ("databricks", "SELECT Int, CAST(x AS INT), Row FROM t;",
                           "select Int\n     , cast(x as int)\n     , Row\nfrom t;",
                           {"Int", "Row"}),
}


@pytest.mark.parametrize("name", NAMES)
def test_lower_writes_each_word_by_its_position(name):
    dialect, sql, expected, kept = NAMES[name]
    out = run(sql + "\n", dialect, "lower")
    assert not out.declines, out.declines
    assert out.text == expected + "\n"
    assert shouted(out.text) == kept


@pytest.mark.parametrize("identifier_case", IDENTIFIER_CASES)
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("name", NAMES)
def test_every_case_is_laid_out_as_upper_is_and_is_a_fixed_point(name, keyword_case,
                                                                 identifier_case):
    dialect, sql, _, _ = NAMES[name]
    if not usable(dialect, identifier_case):
        pytest.skip("the dialect does not fold names to this case")
    out = run(sql, dialect, keyword_case, identifier_case)
    upper = run(sql, dialect, "upper", identifier_case)
    assert not out.declines, out.declines
    assert not upper.declines, upper.declines
    assert out.text.casefold() == upper.text.casefold()
    assert run(out.text, dialect, keyword_case, identifier_case).text == out.text


@pytest.mark.parametrize("name", NAMES)
def test_a_name_keeps_the_case_the_author_wrote_in_every_keyword_case(name):
    dialect, sql, _, kept = NAMES[name]
    for keyword_case in KEYWORD_CASES:
        text = run(sql, dialect, keyword_case).text
        for word in kept:
            assert re.search(rf"(?<![\w]){word}(?![\w])", text), (keyword_case, word, text)


@pytest.mark.parametrize("name", NAMES)
def test_the_keywords_follow_the_case_when_written_in_any_case(name):
    """The input in lower and in upper case gives the one layout, so no word depends on how
    the author spelt a keyword."""
    dialect, sql, _, _ = NAMES[name]
    if name == "key_type_value_columns":
        pytest.skip("`PRIMARY KEY` beside a column Key declines in upper case, as it always did")
    a = run(sql.lower(), dialect, "lower")
    b = run(sql.upper(), dialect, "lower")
    assert not a.declines and not b.declines
    assert a.text.casefold() == b.text.casefold()


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_a_name_spelled_like_a_type_keeps_its_case_where_the_type_next_to_it_does_not(
        keyword_case):
    sql = "SELECT CAST(Int AS INT), CAST(Date AS DATE), Value, CAST(Numeric AS NUMERIC) FROM t;\n"
    out = run(sql, "postgres", keyword_case)
    assert not out.declines
    folded = {"lower": str.lower, "upper": str.upper, "preserve": str,
              "capitalize": str.capitalize}[keyword_case]
    for name in ("Int", "Date", "Numeric", "Value"):
        assert re.search(rf"\b{name}\b", out.text)
    for kind in ("INT", "DATE", "NUMERIC"):
        assert re.search(rf"(?i: as ){folded(kind)}\)", out.text), out.text


def test_a_statement_read_as_raw_text_keeps_its_names_by_their_spelling():
    """`GRANT` is raw text to the parse; its names are protected as they were."""
    for sql, expected in (
            ("GRANT ALL ON SCHEMA temp_func_test TO PUBLIC;\n",
             "grant all on schema temp_func_test to PUBLIC;\n"),
            ("GRANT SELECT, INSERT ON TABLE Select TO Insert, Public;\n",
             "grant select, insert on table Select to Insert, public;\n")):
        out = run(sql, "postgres", "lower")
        assert out.text == expected
        assert not out.declines
        assert run(out.text, "postgres", "lower").text == out.text


def test_a_layout_the_guard_abandons_is_still_cased_with_its_names_kept():
    """The layout would write `a ^ b` as `POWER(a, b)`, which the guard abandons: the
    statement is then cased from its own text, not declined."""
    sql = "SELECT Row, Key, Value FROM t WHERE Row ^ 2 > 1;\n"
    out = run(sql, "postgres", "lower")
    assert out.text == "select Row, Key, Value from t where Row ^ 2 > 1;\n"
    assert [d.kind for d in out.declines] == ["layout"]


# ---- the tokens the position rule judges -----------------------------------------------------

def test_case_keywords_reads_the_word_by_its_position_not_by_its_spelling():
    stmt = "SELECT Int, CAST(x AS INT) FROM t"
    out = tokenguard.case_keywords(stmt, stmt, "postgres", style("lower"),
                                   sqlglot.parse(stmt, read=parse_dialect("postgres")), UserCalls(),
                                   frozenset())
    assert out == "select Int, cast(x as int) from t"


# ---- T-SQL table hints -----------------------------------------------------------------------

HINTS = ("NOLOCK", "READUNCOMMITTED", "UPDLOCK", "REPEATABLEREAD", "SERIALIZABLE",
         "READCOMMITTED", "TABLOCK", "TABLOCKX", "PAGLOCK", "ROWLOCK", "NOWAIT", "READPAST",
         "XLOCK", "SNAPSHOT", "NOEXPAND", "HOLDLOCK", "FORCESEEK", "FORCESCAN", "KEEPIDENTITY",
         "KEEPDEFAULTS", "READCOMMITTEDLOCK", "IGNORE_CONSTRAINTS", "IGNORE_TRIGGERS")


def test_there_are_twenty_three_hint_words():
    assert len(HINTS) == len(set(HINTS)) == 23


@pytest.mark.parametrize("word", HINTS)
def test_a_hint_word_is_cased_by_the_one_rule_of_each_keyword_case(word):
    sql = f"SELECT a FROM t WITH ({word});\n"
    assert run(sql, "tsql", "lower").text == f"select a\nfrom t with ({word.lower()});\n"
    assert run(sql, "tsql", "capitalize").text == f"Select a\nFrom t With ({word.capitalize()});\n"
    assert run(sql, "tsql", "preserve").text == f"SELECT a\nFROM t WITH ({word});\n"
    assert run(sql.replace(word, word.lower()), "tsql", "preserve").text == (
        f"SELECT a\nFROM t WITH ({word.lower()});\n")


@pytest.mark.parametrize("word", HINTS)
def test_upper_keeps_a_hint_word_as_typed(word):
    """The default is frozen: `WITH (nolock)` stays `WITH (nolock)`."""
    for typed in (word, word.lower(), word.capitalize()):
        out = run(f"SELECT a FROM t WITH ({typed});\n", "tsql", "upper")
        assert out.text == f"SELECT a\nFROM t WITH ({typed});\n"
        assert not out.declines


def test_all_hint_words_in_one_list_are_cased_alike_and_stay_in_order():
    sql = f"SELECT a FROM t WITH ({', '.join(HINTS)});\n"
    for keyword_case, fold in (("lower", str.lower), ("capitalize", str.capitalize),
                               ("preserve", str)):
        out = run(sql, "tsql", keyword_case)
        assert not out.declines, out.declines
        listed = out.text.split("(", 1)[1].rsplit(")", 1)[0]
        assert re.findall(r"[A-Za-z_]+", listed) == [fold(w) for w in HINTS]
        assert run(out.text, "tsql", keyword_case).text == out.text
    upper = run(sql, "tsql", "upper")
    assert run(sql, "tsql", "lower").text.casefold() == upper.text.casefold()


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_the_names_inside_a_hint_stay_as_written(keyword_case):
    sql = ("SELECT a FROM Tb WITH (INDEX(Ix_One, Ix_Two), FORCESEEK(Ix_Three (Colx, Coly)), "
           "HOLDLOCK) JOIN Tc WITH (INDEX(0), NOLOCK) ON 1 = 1;\n")
    out = run(sql, "tsql", keyword_case)
    assert not out.declines, out.declines
    for name in ("Ix_One", "Ix_Two", "Ix_Three", "Colx", "Coly", "Tb", "Tc"):
        assert re.search(rf"\b{name}\b", out.text), (name, out.text)
    fold = {"lower": str.lower, "upper": str, "preserve": str, "capitalize": str.capitalize}[
        keyword_case]
    if keyword_case != "upper":
        for word in ("INDEX", "FORCESEEK", "HOLDLOCK", "NOLOCK"):
            assert re.search(rf"\b{fold(word)}\b", out.text), (word, out.text)
    assert run(out.text, "tsql", keyword_case).text == out.text


def test_a_hint_with_arguments_is_lowered_with_its_arguments_as_written():
    sql = "SELECT a FROM Tb WITH (INDEX(Ix_One), FORCESEEK(Ix_Two (Colx))) WHERE a = 1;\n"
    assert run(sql, "tsql", "lower").text == (
        "select a\nfrom Tb with (index(Ix_One), forceseek(Ix_Two(Colx)))\nwhere a = 1;\n")
    assert run(sql, "tsql", "upper").text == (
        "SELECT a\nFROM Tb WITH (INDEX(Ix_One), FORCESEEK(Ix_Two(Colx)))\nWHERE a = 1;\n")


def test_a_call_that_is_not_a_hint_is_still_the_authors_own():
    out = run("SELECT Index(a), ForceSeek(b) FROM t WITH (NOLOCK);\n", "tsql", "lower")
    assert not out.declines
    assert "Index(a)" in out.text and "ForceSeek(b)" in out.text and "with (nolock)" in out.text


# Every hint word as a column, a qualified column, a table and an alias, in one statement.
def hint_names(spell) -> tuple[str, list[str]]:
    words = [spell(w) for w in HINTS]
    sql = (f"SELECT {', '.join(words)}, t.{words[0]}, u.{words[1]} FROM {words[2]} AS t "
           f"JOIN u AS {words[3]} ON u.{words[4]} = t.{words[5]} WHERE {words[6]} > 1;\n")
    return sql, words


@pytest.mark.parametrize("dialect", ("databricks", "postgres", "redshift", "snowflake", "tsql"))
@pytest.mark.parametrize("spell", (str.capitalize, str, str.lower), ids=("Cap", "UPPER", "lower"))
def test_a_name_spelled_like_a_hint_word_keeps_its_case(dialect, spell):
    sql, words = hint_names(spell)
    for keyword_case in KEYWORD_CASES:
        out = run(sql, dialect, keyword_case)
        assert not out.declines, (keyword_case, out.declines)
        selected = re.split(r"(?i)\bfrom\b", out.text)[0]
        assert re.findall(r"[A-Za-z_]+", selected)[1:len(words) + 1] == words, out.text
        assert run(out.text, dialect, keyword_case).text == out.text


@pytest.mark.parametrize("dialect", ("postgres", "redshift"))
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_a_variable_spelled_like_a_hint_word_keeps_its_case_in_a_body(dialect, keyword_case):
    sql = ("CREATE FUNCTION f(HoldLock INT) RETURNS INT AS $$ DECLARE ForceSeek INT; BEGIN "
           "ForceSeek := HoldLock + 1; RETURN ForceSeek; END; $$ LANGUAGE plpgsql;\n")
    out = run(sql, dialect, keyword_case)
    assert not out.declines, out.declines
    assert out.text.count("HoldLock") == 2 and out.text.count("ForceSeek") == 3
    assert run(out.text, dialect, keyword_case).text == out.text


def test_a_tsql_variable_spelled_like_a_hint_word_keeps_its_case():
    sql = "DECLARE @HOLDLOCK INT = 1; SELECT a FROM t WITH (HOLDLOCK) WHERE a = @HOLDLOCK;\n"
    out = run(sql, "tsql", "lower")
    assert not out.declines
    assert out.text.count("@HOLDLOCK") == 2 and "with (holdlock)" in out.text


# ---- fixed point over the presets, the keyword cases and the identifier cases ---------------

MATRIX = (
    ("postgres", "CREATE FUNCTION F(NUMERIC) RETURNS NUMERIC AS $$ begin return 1; end $$ "
     "LANGUAGE plpgsql;\nSELECT a AS ROW, sum(b) OVER (ORDER BY c ROWS BETWEEN 1 PRECEDING AND "
     "CURRENT ROW) FROM Row;\nSELECT Int, CAST(x AS INT) FROM t WHERE Date > DATE '2020-01-01';"),
    ("redshift", "CREATE PROCEDURE p(INT) AS $$ DECLARE Int INT; BEGIN Int := 1; END; "
     "$$ LANGUAGE plpgsql;\nSELECT Key, Value FROM t WHERE Key = CAST(1 AS INT);"),
    ("snowflake", "SELECT Row, Key, Value FROM t WHERE Row > CAST(1 AS INT);"),
    ("databricks", "SELECT Int, CAST(x AS INT), Row FROM t;"),
    ("tsql", "SELECT a FROM Orders WITH (NOLOCK, HOLDLOCK, INDEX(Ix_One), FORCESEEK(Ix_Two (Col)), "
     "KEEPIDENTITY) JOIN B WITH (IGNORE_TRIGGERS, READCOMMITTEDLOCK) ON 1 = 1 WHERE Int = "
     "CAST(1 AS INT);"),
)


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("dialect,sql", MATRIX, ids=[d for d, _ in MATRIX])
def test_the_output_is_a_fixed_point_in_every_preset_and_case(preset, dialect, sql):
    for keyword_case in KEYWORD_CASES:
        for identifier_case in IDENTIFIER_CASES:
            if not usable(dialect, identifier_case):
                continue
            chosen = preset_style(preset, keyword_case=keyword_case,
                                  identifier_case=identifier_case)
            once = format_sql(sql, dialect, chosen)
            assert not once.declines, (preset, keyword_case, identifier_case, once.declines)
            assert format_sql(once.text, dialect, chosen).text == once.text, (
                preset, keyword_case, identifier_case)


def test_a_body_the_guard_cannot_read_leaves_the_language_name_as_written():
    """`PLPGSQL` is no keyword here (the language is another upper-case ticket), so a body
    that cannot be read one for one must not cost the statement its layout."""
    sql = ("CREATE OR REPLACE PROCEDURE A.P() LANGUAGE PLPGSQL AS $$ DECLARE N INT; BEGIN "
           "FOR I IN ARRAY_LOWER($1,1)..ARRAY_UPPER($1,1) LOOP N := N + I; END LOOP; END; $$;\n")
    result = run(sql, "postgres", "lower")
    assert not result.declines
    assert "\nlanguage PLPGSQL\n" in result.text


# ---- names that look like keywords, types or hint words: the review's findings, one each ------

# (finding, dialect, statement, what `lower` writes, the names that keep their case in every case)
NAMED = {
    'F1 postgres days': ('postgres', 'SELECT make_interval(Days => Days) FROM t;\n',
        'select make_interval(Days => Days)\nfrom t;\n', ['Days']),
    'F1 postgres format': ('postgres', 'SELECT f(Format => Format) FROM t;\n',
        'select f(Format => Format)\nfrom t;\n', ['Format']),
    'F1 snowflake path': ('snowflake', 'SELECT Path, f(Path => Path) FROM t;\n',
        'select Path\n     , f(Path => Path)\nfrom t;\n', ['Path']),
    'F1 snowflake holdlock': ('snowflake', 'SELECT f(HoldLock => 1) FROM t;\n',
        'select f(HoldLock => 1)\nfrom t;\n', ['HoldLock']),
    'F2 tsql columns': ('tsql', 'CREATE TABLE t (Location Location NOT NULL, Version Version);\n',
        'create table t (\n    Location Location not null\n  , Version  Version\n);\n',
        ['Location', 'Version']),
    'F2 tsql cast': ('tsql', 'SELECT CAST(Location AS Location) FROM t;\n',
        'select cast(Location as Location)\nfrom t;\n', ['Location']),
    'F2 tsql declare': ('tsql', 'DECLARE @X HOLDLOCK;\n',
        'declare @X HOLDLOCK;\n', ['HOLDLOCK']),
    'F2 tsql procedure': ('tsql', 'CREATE PROCEDURE P @A HOLDLOCK AS SELECT 1;\n',
        'create procedure P @A HOLDLOCK as\nselect 1;\n', ['HOLDLOCK']),
    'F3 postgres insert': ('postgres', 'INSERT INTO T (EXCLUDE, B) SELECT EXCLUDE, B FROM U;\n',
        'insert into T (EXCLUDE, B)\nselect EXCLUDE\n     , B\nfrom U;\n', ['EXCLUDE']),
    'F3 snowflake insert': ('snowflake', 'INSERT INTO T (EXCLUDE, B) SELECT EXCLUDE, B FROM U;\n',
        'insert into T (EXCLUDE, B)\nselect EXCLUDE\n     , B\nfrom U;\n', ['EXCLUDE']),
    'F3 tsql index': ('tsql', 'CREATE TABLE T (DATE INT, INDEX DATE (DATE));\n',
        'create table T (\n    DATE int\n  , index DATE (DATE)\n);\n', ['DATE']),
    'F3 postgres analyze': ('postgres', 'ANALYZE Rank (Rank);\n',
        'analyze Rank (Rank);\n', ['Rank']),
    'F3 redshift analyze': ('redshift', 'ANALYZE Rank (Rank);\n',
        'analyze Rank (Rank);\n', ['Rank']),
    'F3 databricks foreign': (
        'databricks',
        'CREATE TABLE t (STREAM INT, FOREIGN KEY (STREAM) REFERENCES STREAM (STREAM));\n',
        'create table t (\n    STREAM int\n'
        '  , foreign key (STREAM) references STREAM (STREAM)\n);\n',
        ['STREAM']),
}



@pytest.mark.parametrize("name", NAMED)
def test_a_name_spelled_like_a_keyword_keeps_its_case_and_its_layout(name):
    dialect, sql, lowered, kept = NAMED[name]
    out = run(sql, dialect, "lower")
    assert out.text == lowered
    assert not out.declines, out.declines
    for keyword_case in KEYWORD_CASES:
        again = run(sql, dialect, keyword_case)
        assert not again.declines, (keyword_case, again.declines)
        assert again.text.casefold() == lowered.casefold()
        for word in kept:
            assert re.search(rf"(?<!\w){word}(?!\w)", again.text), (keyword_case, word)
        assert run(again.text, dialect, keyword_case).text == again.text


def test_a_name_inside_a_table_hint_is_not_cased_with_the_hint():
    sql = "SELECT a FROM t WITH (FORCESEEK(CHECKSUM (CHECKSUM)));\n"
    out = run(sql, "tsql", "lower")
    assert out.text == "select a\nfrom t with (forceseek(CHECKSUM(CHECKSUM)));\n"
    assert not out.declines


def test_the_arguments_of_a_function_that_take_the_type_of_the_first_are_a_fixed_point():
    sql = ("CREATE FUNCTION F(INT, INT) RETURNS INT AS $$ BEGIN RETURN f($1,$2); END $$ "
           "LANGUAGE plpgsql;\n")
    out = run(sql, "postgres", "lower", "lower")
    assert out.text == ("create function f(int, int)\nreturns int\nas $$\nbegin\n"
                        "  return f($1,$2);\nend\n$$\nlanguage plpgsql;\n")
    assert run(out.text, "postgres", "lower", "lower").text == out.text


# ---- what the parse releases from the shield ------------------------------------------------

@pytest.mark.parametrize("sql,expected", [
    ("SELECT INT, CAST(x AS INT) FROM t;\n", "select INT\n     , cast(x as int)\nfrom t;\n"),
    ("SELECT NUMERIC, x::NUMERIC(5, 2) FROM t;\n",
     "select NUMERIC\n     , x::numeric(5, 2)\nfrom t;\n"),
    ("CREATE TABLE t (TEXT TEXT, VARCHAR VARCHAR(10));\n",
     "create table t (\n    TEXT    text\n  , VARCHAR varchar(10)\n);\n"),
], ids=["cast", "sized", "columns"])
def test_a_built_in_type_is_cased_where_a_column_has_its_spelling(sql, expected):
    out = run(sql, "postgres", "lower")
    assert out.text == expected
    assert not out.declines


@pytest.mark.parametrize("formatted,expected", [
    ("select INT, cast(x as INT) from t extra", "select INT, cast(x as INT) from t extra"),
    ("select INT, cast(x as INT) from", "select INT, cast(x as INT) from"),
    ("select INT, cast(y as INT) from u", "select INT, cast(y as INT) from u"),
], ids=["a word more", "a word fewer", "other words"])
def test_a_text_that_does_not_line_up_with_the_statement_releases_nothing(formatted, expected):
    stmt = "SELECT INT, CAST(x AS INT) FROM t"
    out = tokenguard.case_keywords(stmt, formatted, "postgres", style("lower"),
                                   sqlglot.parse(stmt, read=parse_dialect("postgres")), UserCalls(),
                                   frozenset())
    assert out == expected


def test_a_text_that_lines_up_with_the_statement_releases_the_type():
    stmt = "SELECT INT, CAST(x AS INT) FROM t"
    out = tokenguard.case_keywords(stmt, stmt, "postgres", style("lower"),
                                   sqlglot.parse(stmt, read=parse_dialect("postgres")), UserCalls(),
                                   frozenset())
    assert out == "select INT, cast(x as int) from t"


@pytest.mark.parametrize("keyword_case,current_row", [("lower", "current row"),
                                                      ("capitalize", "Current Row"),
                                                      ("preserve", "CURRENT ROW")])
def test_the_current_row_of_a_frame_is_cased_with_a_column_called_current_or_row(
        keyword_case, current_row):
    sql = ("SELECT Current, Row, sum(b) OVER (ORDER BY c ROWS BETWEEN 1 PRECEDING AND "
           "CURRENT ROW) FROM t;\n")
    out = run(sql, "postgres", keyword_case)
    assert not out.declines
    assert current_row in out.text
    assert "Current" in out.text.replace("Current Row", "") and re.search(r"\bRow\b", out.text)


def test_a_current_row_that_is_not_a_frame_bound_stays_a_name():
    out = run("SELECT Current Row, sum(b) OVER (ORDER BY c ROWS BETWEEN 1 PRECEDING AND "
              "CURRENT ROW) FROM t;\n", "postgres", "lower")
    assert out.text.startswith("select Current Row\n")


@pytest.mark.parametrize("sql", [
    "SELECT HoldLock, f(HoldLock) FROM t WITH (HOLDLOCK);\n",
    "SELECT a FROM t WITH (NOLOCK) WHERE HoldLock = 1;\n",
])
def test_a_hint_word_is_released_only_where_the_tree_has_a_table_hint(sql):
    out = run(sql, "tsql", "lower")
    assert not out.declines
    assert "HoldLock" in out.text
    assert ("with (holdlock)" in out.text) == ("WITH (HOLDLOCK)" in sql)


def test_a_with_that_holds_no_hint_is_not_read_for_hint_words():
    out = run("CREATE TABLE t (a INT) WITH (DATA_COMPRESSION = PAGE);\n", "tsql", "lower")
    assert "DATA_COMPRESSION = PAGE" in out.text or "data_compression = page" in out.text


# ---- what the tree places for certain -------------------------------------------------------

def placed(sql: str, dialect: str) -> list[str]:
    """The words `tokenguard` reads as keywords the parse places, in the order written."""
    trees = sqlglot.parse(sql, read=parse_dialect(dialect))
    return [re.match(r"\w+", sql[at:]).group()
            for at in sorted(tokenguard._placed_keywords(sql, trees, dialect))]


FRAMES = ("ROWS BETWEEN CURRENT ROW AND 1 FOLLOWING", "ROWS BETWEEN 1 PRECEDING AND CURRENT ROW",
          "ROWS CURRENT ROW", "RANGE CURRENT ROW", "GROUPS CURRENT ROW",
          "GROUPS BETWEEN 1 PRECEDING AND CURRENT ROW")


@pytest.mark.parametrize("frame", FRAMES)
def test_the_current_row_of_each_frame_is_placed(frame):
    sql = f"SELECT a AS ROW, b AS CURRENT, sum(c) OVER (ORDER BY d {frame}) FROM t;\n"
    assert placed(sql, "postgres") == ["CURRENT", "ROW"]


@pytest.mark.parametrize("frame", [f for f in FRAMES if "BETWEEN" in f])
def test_the_current_row_of_a_frame_is_cased_beside_columns_of_the_same_names(frame):
    sql = f"SELECT a AS ROW, b AS CURRENT, sum(c) OVER (ORDER BY d {frame}) FROM t;\n"
    out = run(sql, "postgres", "lower")
    assert not out.declines
    assert frame.lower() in out.text
    assert "a as ROW" in out.text and "b as CURRENT" in out.text


def test_a_current_row_with_no_frame_in_the_tree_is_not_placed():
    sql = "SELECT a BETWEEN 1 AND Current Row, sum(b) OVER (ORDER BY c ROWS 1 PRECEDING) FROM t"
    assert placed(sql, "postgres") == []


def test_every_hint_item_of_a_with_is_placed_and_no_other():
    sql = ("SELECT a FROM t WITH (INDEX(ix, HOLDLOCK), HOLDLOCK, NOLOCK) "
           "JOIN u WITH (FORCESEEK(ix (c))) WHERE HOLDLOCK = 1")
    assert placed(sql, "tsql") == ["INDEX", "HOLDLOCK", "NOLOCK", "FORCESEEK"]
    assert placed("CREATE TABLE t (a INT) WITH (DATA_COMPRESSION = PAGE)", "tsql") == []


def test_only_an_item_that_is_one_hint_word_is_found_at_the_top_of_its_parentheses():
    text = "WITH (HOLDLOCK x, NOLOCK, INDEX(a, HOLDLOCK, b), (HOLDLOCK), OTHER)"
    tokens = tokenguard._tokens(text, "tsql")
    found = tokenguard._hint_words(tokens, 2, {"HOLDLOCK", "NOLOCK"})
    assert [text[at:at + 6] for at in sorted(found)] == ["NOLOCK"]


def test_a_hint_call_is_the_hint_and_the_call_inside_it_is_not():
    tree = sqlglot.parse_one("SELECT a FROM t WITH (FORCESEEK(Ix (c)))", read="tsql")
    calls = {c.name: is_table_hint(c) for c in tree.find_all(sqlglot.exp.Anonymous)}
    assert calls == {"FORCESEEK": True, "Ix": False}


def test_a_hint_word_in_the_index_list_of_a_hint_is_a_column():
    out = run("SELECT a FROM t WITH (INDEX(ix, HOLDLOCK), HOLDLOCK);\n", "tsql", "lower")
    assert out.text == "select a\nfrom t with (index(ix, HOLDLOCK), holdlock);\n"


def test_a_type_with_a_size_is_cased_beside_a_column_of_its_name():
    out = run("SELECT VARCHAR, CAST(x AS VARCHAR(MAX)) FROM t;\n", "tsql", "lower")
    assert out.text == "select VARCHAR\n     , cast(x as varchar(max))\nfrom t;\n"


def test_a_qualified_type_is_the_authors_and_a_field_name_beside_a_type_is_a_name():
    out = run("SELECT INT, CAST(x AS pg_catalog.INT) FROM t;\n", "postgres", "lower")
    assert "pg_catalog.INT" in out.text
    out = run("SELECT INT, a::OBJECT(INT INT) FROM t;\n", "snowflake", "lower")
    assert "object(INT int)" in out.text


def test_a_type_the_guard_reads_as_a_name_is_not_released():
    """The parse places `INT` in a Databricks `STRUCT<x: INT>`; the guard holds it as the
    author's, as the layout always has: releasing it would decline the statement."""
    out = run("CREATE TABLE t (a INT, b STRUCT<x: INT, c: STRING>) USING delta;\n",
              "databricks", "lower")
    assert not out.declines, out.declines
    assert "b struct<x: INT, c: STRING>" in out.text


# ---- review 2: table-level items and `BETWEEN` that is no frame --------------------------

NOT_A_FRAME = ("SELECT x BETWEEN 1 AND Current Row, "
               "sum(a) OVER (ORDER BY b ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) FROM t;\n")
NOT_A_FRAME_LOWER = ("select x between 1 and Current Row\n"
                     "     , sum(a) over (order by b rows between 1 preceding and current row)\n"
                     "from t;\n")
AND_CURRENT_ROW = ("SELECT x AND CURRENT ROW, "
                   "sum(a) OVER (ORDER BY b ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) FROM t;\n")
AND_CURRENT_ROW_LOWER = ("select x and CURRENT ROW\n"
                         "     , sum(a) over (order by b rows between 1 preceding"
                         " and current row)\nfrom t;\n")
BOUND_IN_PARENS = ("SELECT sum(a) OVER (ORDER BY b ROWS BETWEEN (c + 1) PRECEDING"
                   " AND CURRENT ROW), CURRENT ROW FROM t;\n")
BOUND_IN_PARENS_LOWER = ("select sum(a) over (order by b rows between (c + 1) preceding"
                         " and current row)\n     , CURRENT ROW\nfrom t;\n")
TABLE_LEVEL_AND_FRAMES = [
    ('tsql', 'CREATE TABLE Orders (DATE DATE NOT NULL, INDEX DATE NONCLUSTERED (DATE));\n',
     'create table Orders (\n    DATE date not null\n  , index DATE nonclustered (DATE)\n);\n'),
    ('tsql', 'CREATE TABLE Orders (DATE DATE NOT NULL, INDEX DATE CLUSTERED (DATE));\n',
     'create table Orders (\n    DATE date not null\n  , index DATE clustered (DATE)\n);\n'),
    ('tsql', 'CREATE TABLE Orders (DATE DATE NOT NULL, INDEX DATE UNIQUE (DATE));\n',
     'create table Orders (\n    DATE date not null\n  , index DATE unique (DATE)\n);\n'),
    ('tsql', 'CREATE TABLE Orders (DATE DATE NOT NULL, INDEX DATE);\n',
     'create table Orders (\n    DATE  date not null\n  , index DATE\n);\n'),
    ('tsql', 'DECLARE @t TABLE (DATE DATE NOT NULL, INDEX DATE NONCLUSTERED (DATE));\n',
     'declare @t table (DATE date not null, index DATE nonclustered (DATE));\n'),
    ('tsql', 'CREATE TABLE Orders (DATE DATE NOT NULL, UNIQUE DATE (DATE));\n',
     'create table Orders (\n    DATE date not null\n  , unique DATE (DATE)\n);\n'),
    ('tsql', 'CREATE TABLE Orders (DATE DATE NOT NULL, KEY DATE (DATE));\n',
     'create table Orders (\n    DATE date not null\n  , KEY  DATE(DATE)\n);\n'),
    ('tsql', 'CREATE TABLE Orders (DATE DATE NOT NULL, PRIMARY DATE (DATE));\n',
     'create table Orders (\n    DATE    date not null\n  , PRIMARY DATE(DATE)\n);\n'),
    ('tsql', 'CREATE TABLE Orders (DATE DATE NOT NULL, CONSTRAINT DATE CHECK (DATE > 1));\n',
     'create table Orders (\n    DATE date not null\n  , constraint DATE check (DATE > 1)\n);\n'),
    ('tsql', 'CREATE TABLE Orders (DATE DATE NOT NULL, FOREIGN DATE (DATE));\n',
     'create table Orders (\n    DATE    date not null\n  , FOREIGN DATE(DATE)\n);\n'),
    ('tsql', 'CREATE TABLE Orders (DATE DATE NOT NULL, PERIOD DATE (DATE));\n',
     'create table Orders (\n    DATE   date not null\n  , PERIOD DATE(DATE)\n);\n'),
    ('snowflake', 'CREATE TABLE T (MAP INT, INDEX MAP (MAP));\n',
     'create table T (\n    MAP   int\n  , INDEX MAP(MAP)\n);\n'),
    ('snowflake', 'CREATE TABLE T (ARRAY INT, INDEX ARRAY (ARRAY));\n',
     'create table T (\n    ARRAY int\n  , INDEX ARRAY(ARRAY)\n);\n'),
    ('snowflake', 'CREATE TABLE T (LIST INT, INDEX LIST (LIST));\n',
     'create table T (\n    LIST  int\n  , INDEX LIST(LIST)\n);\n'),
    ('snowflake', 'CREATE TABLE T (RANGE INT, INDEX RANGE (RANGE));\n',
     'create table T (\n    RANGE int\n  , INDEX RANGE(RANGE)\n);\n'),
    ('postgres', NOT_A_FRAME,
     NOT_A_FRAME_LOWER),
    ('redshift', NOT_A_FRAME,
     NOT_A_FRAME_LOWER),
    ('snowflake', NOT_A_FRAME,
     NOT_A_FRAME_LOWER),
    ('databricks', NOT_A_FRAME,
     NOT_A_FRAME_LOWER),
    ('postgres', AND_CURRENT_ROW, AND_CURRENT_ROW_LOWER),
    ('postgres', BOUND_IN_PARENS, BOUND_IN_PARENS_LOWER),
]


@pytest.mark.parametrize(("dialect", "sql", "lowered"), TABLE_LEVEL_AND_FRAMES)
def test_a_word_after_a_table_level_word_and_a_between_that_is_no_frame_are_as_the_layout_has_them(
        dialect, sql, lowered):
    """`INDEX DATE (DATE)` reads as a column INDEX of type DATE; the words after the table-level
    word are the author's. A `BETWEEN ... AND CURRENT ROW` outside a frame is not laid out
    differently from the way main lays it out."""
    out = run(sql, dialect, "lower")
    assert not out.declines, out.declines
    assert out.text == lowered


@pytest.mark.parametrize("word", ["INDEX", "KEY", "UNIQUE", "PRIMARY", "CONSTRAINT", "PERIOD",
                                  "CHECK", "FOREIGN"])
def test_a_type_word_after_each_table_level_word_is_not_released(word):
    tokens = tokenguard._tokens(f"a {word} DATE (DATE)", "tsql")
    assert tokenguard._table_level_items(tokens) == {2, 3, 4, 5}


@pytest.mark.parametrize("frame", [
    "ROWS BETWEEN 1 PRECEDING AND CURRENT ROW",
    "RANGE BETWEEN CURRENT ROW AND UNBOUNDED FOLLOWING",
    "GROUPS BETWEEN (c + 1) PRECEDING AND CURRENT ROW",
    "ROWS CURRENT ROW",
])
def test_the_bound_of_a_frame_is_placed_after_its_between_and_not_after_another(frame):
    sql = f"SELECT x BETWEEN 1 AND Current Row, sum(a) OVER (ORDER BY b {frame}) FROM t"
    assert placed(sql, "postgres") == ["CURRENT", "ROW"]


def test_a_current_row_after_and_of_a_plain_between_is_not_placed_in_any_dialect():
    for dialect in ("postgres", "redshift", "snowflake", "databricks"):
        sql = "SELECT x BETWEEN 1 AND Current Row, sum(a) OVER (ORDER BY b ROWS 1 PRECEDING) FROM t"
        assert placed(sql, dialect) == [], dialect


def test_the_words_after_the_with_of_a_hint_are_not_read_for_hint_words():
    sql = ("SELECT a FROM t WITH (NOLOCK, HOLDLOCK) WHERE x IN (HOLDLOCK, 2)")
    assert placed(sql, "tsql") == ["NOLOCK", "HOLDLOCK"]


def test_a_between_that_opens_on_current_row_is_not_a_frame_bound_beside_a_frame():
    sql = ("SELECT x BETWEEN Current Row AND 3, "
           "sum(a) OVER (ORDER BY b ROWS BETWEEN 1 PRECEDING AND CURRENT ROW) FROM t")
    assert placed(sql, "postgres") == ["CURRENT", "ROW"]
    assert sorted(tokenguard._placed_keywords(sql, [sqlglot.parse_one(
        sql, read=parse_dialect("postgres"))], "postgres")) == [
            sql.index("CURRENT ROW)"), sql.index("CURRENT ROW)") + 8]


def test_a_between_inside_the_parentheses_of_a_bound_does_not_end_the_search_for_the_frame():
    sql = ("SELECT sum(a) OVER (ORDER BY b ROWS BETWEEN (CASE WHEN c BETWEEN 1 AND 2 THEN 1 "
           "ELSE 2 END) PRECEDING AND CURRENT ROW) FROM t")
    assert placed(sql, "postgres") == ["CURRENT", "ROW"]


def test_current_before_a_row_of_nothing_is_not_a_bound():
    assert not tokenguard._frame_bound(tokenguard._tokens("CURRENT ROWS", "postgres"), 0)
