"""An upper case `LANGUAGE SQL` lays out (#408); transaction modes, `FOR KEY SHARE`, and `DROP`,
`VALUES` and `SHARE` in a `$$` body are keywords like any other (#409).

#408: the header writer spelled the language name in lower case, so `LANGUAGE SQL` came back
changed and the token guard declined the whole function. The name keeps the case it was written
in, quoted or not, before or after the body, in every keyword case.

#409: `begin transaction isolation level serializable` (the modes are the grammar's words),
`FOR KEY SHARE`, and in a body `alter table t drop a`, `for share` (`SHARE` and `NO` after `FOR` are
no loop variable) are cased by position. A name spelled like one of them keeps
its case.
"""
import re
from dataclasses import replace

import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, PRESETS, preset_style

KEYWORD_CASES = ("upper", "lower", "capitalize", "preserve")


def run(sql: str, dialect: str = "postgres", keyword_case: str = "upper"):
    return format_sql(sql, dialect, replace(HOUSE, keyword_case=keyword_case))


def clean(sql: str, dialect: str = "postgres", keyword_case: str = "upper") -> str:
    out = run(sql, dialect, keyword_case)
    assert not out.declines, out.declines
    assert run(out.text, dialect, keyword_case).text == out.text
    return out.text


# ---- #408 -----------------------------------------------------------------------------------

def test_408_language_sql_after_the_body():
    assert clean("CREATE FUNCTION f() RETURNS int AS $$ SELECT 1 $$ LANGUAGE SQL;\n") == (
        "CREATE FUNCTION f()\nRETURNS INT\nAS $$\n  SELECT 1\n$$\nLANGUAGE SQL;\n")


def test_408_language_plpgsql_before_the_body():
    assert clean("CREATE FUNCTION f() RETURNS int LANGUAGE PLPGSQL AS $$ BEGIN RETURN 1; END $$;\n"
                 ) == ("CREATE FUNCTION f()\nRETURNS INT\nLANGUAGE PLPGSQL\nAS $$\nBEGIN\n"
                       "  RETURN 1;\nEND\n$$;\n")


@pytest.mark.parametrize("dialect", ("postgres", "redshift"))
def test_408_both_dialects(dialect):
    sql = "CREATE FUNCTION f() RETURNS int AS $$ SELECT 1 $$ LANGUAGE SQL;\n"
    assert clean(sql, dialect).endswith("$$\nLANGUAGE SQL;\n")


@pytest.mark.parametrize("written", ("sql", "SQL", "Sql", "plpgsql", "PLPGSQL"))
@pytest.mark.parametrize("quote", ("", "'"))
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_408_the_language_keeps_the_case_it_was_written_in(written, quote, keyword_case):
    name = quote + written + quote
    body = "SELECT 1" if written.lower() == "sql" else "BEGIN RETURN 1; END"
    for sql in (f"CREATE FUNCTION f() RETURNS int AS $$ {body} $$ LANGUAGE {name};\n",
                f"CREATE FUNCTION f() RETURNS int LANGUAGE {name} AS $$ {body} $$;\n"):
        text = clean(sql, keyword_case=keyword_case)
        assert re.search(rf"(?i:language) {re.escape(name)}(?![\w'])", text), text


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_408_every_preset_lays_it_out(preset):
    style = preset_style(preset)
    sql = "CREATE FUNCTION f() RETURNS int AS $$ SELECT 1 $$ LANGUAGE SQL;\n"
    out = format_sql(sql, "postgres", style)
    assert not out.declines
    assert format_sql(out.text, "postgres", style).text == out.text
    assert re.search(r"(?i:language) SQL\b", out.text)


# ---- #409 -----------------------------------------------------------------------------------

def test_409_isolation_level_serializable():
    assert clean("begin transaction isolation level serializable;\nselect a from t;\n") == (
        "BEGIN TRANSACTION ISOLATION LEVEL SERIALIZABLE;\nSELECT a\nFROM t;\n")


@pytest.mark.parametrize("modes", (
    "isolation level serializable", "isolation level repeatable read",
    "isolation level read committed", "isolation level read uncommitted", "read write",
    "isolation level serializable, deferrable", "isolation level read committed, not deferrable",
    "isolation level repeatable read, read write, not deferrable",
    "isolation level serializable read write"))
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("head", ("begin", "begin transaction", "begin work"))
def test_409_every_transaction_mode(head, modes, keyword_case):
    for sql in (f"{head} {modes};\n", f"{head.upper()} {modes.upper()};\n"):
        text = clean(sql, keyword_case=keyword_case)
        words, written = (re.findall(r"[A-Za-z]+", t) for t in (text, sql))
        fold = {"upper": str.upper, "lower": str.lower, "capitalize": str.capitalize,
                "preserve": str}[keyword_case]
        assert words == [fold(w) for w in written], text


@pytest.mark.parametrize("sql", ("begin deferrable;\n", "begin not deferrable;\n"))
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_409_a_mode_alone(sql, keyword_case):
    text = clean(sql, keyword_case=keyword_case)
    assert text.rstrip(";\n").split() == [
        {"upper": str.upper, "lower": str.lower, "capitalize": str.capitalize,
         "preserve": str}[keyword_case](w) for w in sql.rstrip(";\n").split()]


@pytest.mark.parametrize("clause,upper", (
    ("for key share", "FOR KEY SHARE"), ("for no key update", "FOR NO KEY UPDATE"),
    ("for share", "FOR SHARE"), ("for update of t nowait", "FOR UPDATE OF t NOWAIT")))
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_409_row_lock_clauses(clause, upper, keyword_case):
    text = clean(f"select * from t {clause};\n", keyword_case=keyword_case)
    last = text.splitlines()[-1].rstrip(";")
    expected = {"upper": upper, "lower": upper.lower().replace("t nowait", "t nowait"),
                "capitalize": " ".join(w if w in ("t",) else w.capitalize()
                                       for w in upper.lower().split()),
                "preserve": clause}[keyword_case]
    assert last == expected, text


BODY = "create function f() returns void as $$ begin {stmt} end $$ language plpgsql;\n"


@pytest.mark.parametrize("stmt,laid", (
    ("alter table t drop a;", "ALTER TABLE t DROP a;"),
    ("create table p1 partition of t for values in (1);",
     "CREATE TABLE p1 PARTITION OF t FOR VALUES IN (1);"),
    ("select a into b from t for share;", "SELECT a INTO b\n  FROM t\n  FOR SHARE;"),
))
@pytest.mark.parametrize("source", ("lower", "upper"))
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_409_words_in_a_body(stmt, laid, source, keyword_case):
    sql = BODY.format(stmt=stmt)
    if source == "upper":
        sql = sql.upper().replace(" F(", " f(")
    text = clean(sql, keyword_case=keyword_case)
    body = re.search(r"(?is)\bbegin\n(.*)\nend\n", text).group(1)
    flat = " ".join(body.split())
    assert flat.lower() == " ".join(laid.split()).lower()
    spelled = {"upper": str.isupper, "lower": str.islower, "capitalize": str.istitle,
               "preserve": str.isupper if source == "upper" else str.islower}[keyword_case]
    seen = [w for w in re.findall(r"[A-Za-z]+", flat) if w.lower() in BODY_KEYWORDS]
    assert seen and all(spelled(w) for w in seen), flat
    if keyword_case == "upper" and source == "lower":
        assert flat == " ".join(laid.split())          # the names keep their case, too


BODY_KEYWORDS = frozenset(("alter", "table", "drop", "create", "partition", "of", "for", "values",
                           "in", "select", "into", "from", "share", "key"))


def test_409_repros_exactly():
    assert clean("create function f() returns void as $$ begin alter table t drop a; end $$ "
                 "language plpgsql;\n") == (
        "CREATE FUNCTION f()\nRETURNS void\nAS $$\nBEGIN\n  ALTER TABLE t DROP a;\nEND\n$$\n"
        "LANGUAGE plpgsql;\n")
    assert clean("select * from t for key share;\n") == "SELECT *\nFROM t\nFOR KEY SHARE;\n"


def test_409_a_loop_variable_is_still_a_name():
    sql = ("create function f() returns void as $$ declare key int; share int; begin "
           "for key in select 1 loop null; end loop; for share, key in select 1, 2 loop null; "
           "end loop; end $$ language plpgsql;\n")
    out = run(sql)
    assert not out.declines
    assert "FOR key IN" in out.text and "FOR share, key IN" in out.text


UNDECLARED_LOOPS = (
    "create function f() returns void as $$ begin for SHARE in select 1 loop null; end loop; "
    "for Key, SHARE in select 1, 2 loop null; end loop; select a into b from t for share; "
    "end $$ language plpgsql;\n")


@pytest.mark.parametrize("keyword_case", ("upper", "lower"))
def test_409_undeclared_loop_variables_keep_their_case_beside_lock_clauses(keyword_case):
    out = run(UNDECLARED_LOOPS, keyword_case=keyword_case)
    assert not out.declines
    fold = str.upper if keyword_case == "upper" else str.lower
    assert fold("for ") + "SHARE " + fold("in") in out.text
    assert fold("for ") + "Key, SHARE " + fold("in") in out.text
    assert out.text.count(fold("for share") + ";") == 1
    assert run(out.text, keyword_case=keyword_case).text == out.text


@pytest.mark.parametrize("keyword_case", ("lower", "capitalize"))
def test_409_a_key_that_is_no_lock_word_is_left_as_written(keyword_case):
    sql = "select json_object(key 'a' value 1);\n"
    assert run(sql, keyword_case=keyword_case).text == sql


def test_409_a_name_spelled_like_the_lock_word_leaves_the_clause_a_keyword():
    sql = "select KEY from t for key share;\n"
    out = run(sql, keyword_case="lower")
    assert out.text == "select KEY\nfrom t\nfor key share;\n"
    assert not out.declines
    upper = run(sql)                  # kept and named until #482
    assert upper.text == "SELECT KEY\nFROM t\nFOR KEY SHARE;\n" and not upper.declines


def test_408_a_parameter_called_language_does_not_make_its_type_a_name():
    sql = "create function f(language TEXT) returns int as $$ select 1 $$ language sql;\n"
    out = run(sql, keyword_case="lower")
    assert out.text.startswith("create function f(language text)\n")
    assert not out.declines


def test_409_the_drop_of_an_upper_case_alter_is_lowered():
    sql = ("CREATE FUNCTION f() RETURNS void AS $$ BEGIN ALTER TABLE T DROP A; END $$ "
           "LANGUAGE plpgsql;\n")
    out = run(sql, keyword_case="lower")
    assert not out.declines
    assert "  alter table T drop A;\n" in out.text


# ---- the same spelling as a name and as a keyword, in one statement -------------------------

def _function(declared: str, body: str) -> str:
    return (f"create function f() returns void as $$ declare {declared} int; begin {body} end $$ "
            "language plpgsql;")


def _bare(body: str) -> str:
    return f"create function f() returns void as $$ begin {body} end $$ language plpgsql;"


_FOR_KEY = "for key share;"
_FOR_SHARE = "for share;"
_PARTITION = "create table p1 partition of t for values in (1);"
_FN = "create function f() returns int as $$ begin return 1; end $$ language plpgsql;"
_SQL_FN = "create function f() returns int as $$ select 1 $$ language sql;"
_MODE = "begin transaction isolation level serializable;"
_MODES = "begin isolation level read committed, read write, deferrable;"


def _queries(tail: str) -> dict[str, str]:
    return {"column": "select {n} from t " + tail, "alias": "select a as {n} from t " + tail,
            "table": "select * from {n} " + tail}


def _after(statement: str) -> dict[str, str]:
    return {slot: query + " " + statement
            for slot, query in (("column", "select {n} from t;"),
                                ("alias", "select a as {n} from t;"),
                                ("table", "select * from {n};"))}


def _in_body(statement: str) -> dict[str, str]:
    return {"column": _bare("select {n} into b from t; " + statement),
            "alias": _bare("select a as {n} into b from t; " + statement),
            "table": _bare("select a into b from {n}; " + statement),
            "variable": _function("{n}", "{n} := 1; " + statement)}


# word: (the keywords of the statement, a statement per slot)
SLOTS = {
    "key": (("for", "key", "share"), _queries(_FOR_KEY)),
    "share": (("for", "share"), {
        **_queries(_FOR_SHARE),
        "variable": _function("{n}", "select a into {n} from t for share;")}),
    "drop": (("alter", "table", "drop"), _in_body("alter table t drop a;")),
    "values": (("for", "values", "in"), _in_body(_PARTITION)),
    "serializable": (("isolation", "level", "serializable"),
                     {**_after(_MODE), "variable": "set {n} = 1; " + _MODE}),
    "deferrable": (("isolation", "level", "deferrable"),
                   {**_after(_MODES), "variable": "set {n} = 1; " + _MODES}),
    "plpgsql": (("language",), {**_after(_FN), "variable": _function("{n}", "{n} := 1;")}),
    "sql": (("language",), {**_after(_SQL_FN),
                            "variable": "create function f(a int) returns int as $$ select {n} $$ "
                                        "language sql;"}),
}

# How a keyword is written under each keyword case (`preserve` keeps the lower case source's).
CASED = {"upper": str.isupper, "lower": str.islower, "capitalize": str.istitle,
         "preserve": str.islower}

# `select Drop into b from t` is a statement of the body the parse cannot read, named as such
# whatever the keywords beside it are (`reserved` in the test).

# Where the name stands in each slot, to find it again in the output.
NAME_AT = {"column": r"(?i:select)\s+{n}\b", "alias": r"(?i:as)\s+{n}\b",
           "table": r"(?i:from)\s+{n}\b", "variable": r"(?i:declare)\s+{n}\b|(?i:set)\s+{n}\b"
           r"|(?i:select)\s+{n}\b"}


def _name_cases():
    for word, (_, slots) in SLOTS.items():
        for slot, template in slots.items():
            yield pytest.param(word, slot, template, id=f"{word}-{slot}")


@pytest.mark.parametrize("word,slot,template", list(_name_cases()))
def test_the_same_spelling_as_a_name_and_a_keyword(word, slot, template):
    words = SLOTS[word][0]
    for name in (word, word.upper(), word.capitalize()):
        for source in ("lower", "upper"):
            sql = template.replace("{n}", name)
            if source == "upper":
                sql = template.upper().replace("{N}", name)
            for keyword_case in KEYWORD_CASES:
                out = run(sql, keyword_case=keyword_case)
                again = run(out.text, keyword_case=keyword_case)
                assert again.text == out.text, (sql, keyword_case)      # a fixed point
                # The name keeps the case it was written in wherever it stands.
                at = re.compile(NAME_AT[slot].replace("{n}", re.escape(name)))
                assert at.search(out.text), (sql, keyword_case, out.text)
                reserved = word in ("drop", "values") and slot in ("column", "table")
                if source == "lower" and name != word and not reserved and (
                        name != word.upper()) and not (
                        name == word.capitalize() and keyword_case == "capitalize"):
                    # Written apart from the keyword's spelling: nothing shields the keyword,
                    # and the statement is laid out whole.
                    assert not out.declines, (sql, keyword_case, out.declines)
                    found = re.search(r"\b" + r"\b[^;]*?\b".join(f"({w})" for w in words) + r"\b",
                                      out.text, re.IGNORECASE)
                    assert found, (sql, keyword_case, out.text)
                    for spelt in found.groups():
                        assert CASED[keyword_case](spelt), (sql, keyword_case, out.text)


@pytest.mark.parametrize("loop", (
    "for share in select 1 loop null; end loop;",
    "for key in select 1 loop null; end loop;",
    "for share, key in select 1, 2 loop null; end loop;"))
def test_409_an_undeclared_loop_variable_called_like_a_lock_word_is_a_name(loop):
    out = run(_bare(loop))
    assert not out.declines, out.declines
    assert "FOR " + loop[4:loop.index(" in ")] + " IN" in out.text


def test_409_a_databricks_loop_variable_called_like_a_lock_word_is_a_name():
    sql = "BEGIN FOR share AS SELECT a FROM t DO SELECT share.a; END FOR; END;\n"
    out = format_sql(sql, "databricks", replace(HOUSE, format_script_bodies=True))
    assert not out.declines, out.declines
    assert "FOR share AS" in out.text and "share.a" in out.text


@pytest.mark.parametrize("word", ("key", "share", "no"))
def test_409_the_target_of_an_alias_for_is_a_name(word):
    sql = (f"create function f({word} int) returns void as $$ declare k alias for {word}; "
           "begin select a into b from t; end $$ language plpgsql;\n")
    out = run(sql)
    assert not out.declines, out.declines
    assert f"ALIAS FOR {word};" in out.text


# A function stays laid out whole when a declared variable, column, alias or table is spelled
# like a word of a row lock clause and the clause stands in the same statement: one such
# statement that cannot be read declines alone, never its whole function.
LOCK_STATEMENTS = (
    ("{k} int; {s} int", "select {k} into {s} from t for key share;"),
    ("a int", "select {k}, {s} from t for key share;"),
    ("a int", "select a as {k}, b as {s} from t for key share;"),
    ("b int", "select a into b from {k}, {s} for key share;"),
    ("{n} int; {k} int", "select a into b from t for no key update;"),
    ("a int", "select {s} into a from t for share;"),
    ("{k} int", "{k} := 1; select a into b from t for key share;"),
    ("{s} int", "{s} := 1; select a into b from t for key share;"),
    ("b int", "select {s} into b from t for key share;"),
    ("b int", "select {k} into b from t for key share;"),
    ("b int", "select a into b from t where {k} = 1 and {s} = 2 for key share;"),
)


def _lock_cases():
    for number, (declared, statement) in enumerate(LOCK_STATEMENTS):
        for spelling in (str.lower, str.upper, str.capitalize):
            for source in ("lower", "upper"):
                yield pytest.param(declared, statement, spelling, source,
                                   id=f"{number}-{spelling.__name__}-{source}")


@pytest.mark.parametrize("declared,statement,spelling,source", list(_lock_cases()))
def test_409_a_name_beside_a_lock_clause_never_declines_the_function(
        declared, statement, spelling, source):
    names = {"k": spelling("key"), "s": spelling("share"), "n": spelling("no")}
    body = statement.format(**names)
    sql = (f"create function f() returns void as $$ declare {declared.format(**names)}; "
           f"begin {body} end $$ "
           "language plpgsql;")
    sql = sql.upper() if source == "upper" else sql
    for keyword_case in KEYWORD_CASES:
        for identifier_case in ("preserve", "lower"):
            style = replace(HOUSE, keyword_case=keyword_case, identifier_case=identifier_case)
            out = format_sql(sql, "postgres", style)
            # The header is laid out: a whole-function decline returns the text as written.
            assert re.match(r"(?i)create function f\(\)\nreturns void\nas \$\$\n", out.text), (
                sql, keyword_case, identifier_case, out.declines)
            assert format_sql(out.text, "postgres", style).text == out.text, (
                sql, keyword_case, identifier_case)


@pytest.mark.parametrize("sql", ("select key share from t;\n", "select a.key share from t;\n"))
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_409_a_column_called_key_with_an_alias_called_share_is_no_lock_clause(sql, keyword_case):
    out = run(sql, keyword_case=keyword_case)
    assert not out.declines, out.declines
    assert re.search(r"\bkey share\b", out.text)          # both words stay as written
    assert run(out.text, keyword_case=keyword_case).text == out.text


NAMED_LANGUAGE = (
    ("select a as language from t for share;", "select a as language\nfrom t\nfor share;"),
    ("with language as (select 1 as language) select language from language;",
     "with language as (\n  select 1 as language\n)\n\nselect language\nfrom language;"),
    ("select language as a from t having language > 1;",
     "select language as a\nfrom t\nhaving language > 1;"),
)


@pytest.mark.parametrize("sql,lowered", NAMED_LANGUAGE)
@pytest.mark.parametrize("keyword_case", ("upper", "lower"))
def test_408_a_column_called_language_makes_no_word_after_it_a_name(sql, lowered, keyword_case):
    """Only a routine's own `LANGUAGE` clause names a language: a statement that is no
    CREATE FUNCTION still lays out, the word after `language` included."""
    out = run(sql, keyword_case=keyword_case)
    assert not out.declines, out.declines
    expected = lowered if keyword_case == "lower" else re.sub(
        r"\b(select|from|for|share|having|with|as)\b", lambda m: m.group().upper(), lowered)
    assert out.text == expected


def test_408_a_databricks_language_name_keeps_its_case_in_every_keyword_case():
    sql = "create function f() returns int LANGUAGE SQL return 1;\n"
    assert run(sql, "databricks", "lower").text == (
        "create function f()\nreturns int\nlanguage SQL\nreturn 1;\n")
    assert run(sql, "databricks", "upper").text == (
        "CREATE FUNCTION f()\nRETURNS INT\nLANGUAGE SQL\nRETURN 1;\n")
    # a column called language inside such a routine is no language name
    named = "create function f() returns int language sql return select a as language from t;\n"
    assert run(named, "databricks", "lower").text == (
        "create function f()\nreturns int\nlanguage sql\nreturn select a as language from t;\n")


@pytest.mark.parametrize("sql", (
    "create view v as select language from t for share;",
    "create table t2 as select language, a from t where language > 1;",
    "create function f() returns int language sql return select a as language from t;"))
def test_408_the_words_after_a_column_called_language_are_keywords_in_a_create(sql):
    out = run(sql, "databricks" if sql.startswith("create function") else "postgres")
    assert not out.declines, out.declines
    assert re.search(r"\bFROM\b", out.text) and not re.search(r"\bfrom\b", out.text), out.text


LOOP_BEFORE_LOCK = ("create function f() returns void as $$ declare key record; begin "
                    "for key in select a from t for key share loop null; end loop; end $$ "
                    "language plpgsql;")


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("identifier_case", ("preserve", "lower"))
def test_409_a_loop_query_with_a_lock_clause_is_stable_after_one_pass(preset, identifier_case):
    """The `key` of `for key share` is the lock's (#482), though a loop's variable is spelled
    like it, in the first pass and the second alike."""
    style = replace(preset_style(preset), identifier_case=identifier_case)
    first = format_sql(LOOP_BEFORE_LOCK, "postgres", style)
    lock = "for key share" if style.keyword_case == "lower" else "FOR KEY SHARE"
    assert lock in first.text
    assert format_sql(first.text, "postgres", style).text == first.text
