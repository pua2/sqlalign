"""A `DO` block's words are keywords wherever the same body in a `CREATE FUNCTION` reads them
as keywords (`NOT MATCHED BY SOURCE`, `ORDER BY`), and its names keep their case."""
import re

import pytest

from sqlalign import scripting
from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, Style, preset_style

CASES = ("upper", "lower", "capitalize", "preserve")
MERGE = "MERGE INTO t USING s ON t.id = s.id WHEN NOT MATCHED BY SOURCE THEN DELETE;"
STATEMENTS = (
    MERGE,
    "SELECT a FROM t WHERE a LIKE E'x%' ORDER BY a;",
    "SELECT a FROM t ORDER BY a;",
    "SELECT a, count(*) FROM t GROUP BY a;",
    "SELECT sum(a) OVER (PARTITION BY b) FROM t;",
    "SELECT a FROM t WHERE a SIMILAR TO 'x';",
    "CREATE TABLE x (a INT PRIMARY KEY, b DOUBLE PRECISION);",
    "ALTER TABLE x ALTER COLUMN a SET DATA TYPE int;",
)


def do_block(body: str) -> str:
    return f"DO $$ BEGIN {body} END $$;\n"


def function(body: str) -> str:
    return f"CREATE FUNCTION f() RETURNS void LANGUAGE plpgsql AS $$ BEGIN {body} END $$;\n"


def body_of(text: str) -> str:
    return text[text.index("$$") + 2:text.rindex("$$")]


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("statement", STATEMENTS)
def test_do_block_lays_out_like_a_function_body(statement, case):
    style = Style(keyword_case=case, format_script_bodies=True)
    block = format_sql(do_block(statement), "postgres", style)
    routine = format_sql(function(statement), "postgres", style)
    assert not block.declines and not routine.declines
    assert body_of(block.text) == body_of(routine.text)
    assert format_sql(block.text, "postgres", style).text == block.text
    assert scripting.first_change(do_block(statement).strip(), block.text.strip(),
                                  "postgres", style=style) is None


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_merge_by_source_in_every_preset(preset):
    style = preset_style(preset, keyword_case="lower", format_script_bodies=True)
    result = format_sql(do_block(MERGE), "postgres", style)
    assert not result.declines
    assert "by source" in result.text


# Each name is written with one capital, so a recase of it shows.
NAMES = (
    "MERGE INTO Target USING Source ON Target.id = Source.id"
    " WHEN NOT MATCHED BY SOURCE THEN DELETE;",
    "MERGE INTO t AS Target USING s AS Source ON Target.Data = Source.Key"
    " WHEN MATCHED THEN UPDATE SET Data = Source.Value;",
    "SELECT Source, a AS Target FROM x ORDER BY Source, Target;",
    "SELECT a FROM x GROUP BY Source;",
    "SELECT sum(a) OVER (PARTITION BY Source ORDER BY Target) FROM x;",
    "WITH Source AS (SELECT 1 AS a) SELECT a FROM Source;",
    "UPDATE t SET Data = 1, Type = 2 WHERE Name = 'x';",
    "IF a THEN SELECT Source FROM x ORDER BY Target; END IF;",
    "FOR r IN SELECT Source FROM x ORDER BY Target LOOP NULL; END LOOP;",
    "RAISE NOTICE '%', Source;",
    "GRANT SELECT ON t TO Target;",
    "CREATE TABLE Source (Target int, Data text);",
    "SELECT a::Name.Kind FROM t;",
    "SELECT f(Name => 1) FROM t;",
    "SELECT f(Type => 1, Comment => 2) FROM t;",
    "SELECT a OPERATOR(Name.+) b FROM t;",
    "CREATE INDEX i ON t USING Name (a);",
)
_NAME = re.compile(r"\b(?:Source|Target|Data|Key|Value|Type|Name|Kind|Comment)\b")


@pytest.mark.parametrize("body", NAMES)
@pytest.mark.parametrize("case", CASES)
def test_a_recased_name_is_refused(body, case):
    source = do_block(body).strip()
    found = list(_NAME.finditer(source))
    assert found
    for name in found:
        for word in (name.group().lower(), name.group().upper()):
            tampered = source[:name.start()] + word + source[name.end():]
            change = scripting.first_change(source, tampered, "postgres",
                                            style=Style(keyword_case=case))
            assert change is not None, (name.start(), word)


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("body", NAMES)
def test_names_keep_their_case(body, case):
    style = Style(keyword_case=case, format_script_bodies=True)
    result = format_sql(do_block(body), "postgres", style)
    names = [_NAME.findall(re.sub(r"(?i)by source", "", text))
             for text in (result.text, body)]
    assert names[0] == names[1]


@pytest.mark.parametrize("case", CASES)
def test_a_newly_allowed_word_takes_only_the_style_case(case):
    source = do_block("SELECT a FROM t order by a;").strip()
    change = scripting.first_change(source, source.replace("order by", "oRDER bY"), "postgres",
                                    style=Style(keyword_case=case))
    assert change == "token changed: 'order by' -> 'oRDER bY'"


def test_a_newly_allowed_type_follows_type_case():
    style = Style(keyword_case="lower", type_case="upper", format_script_bodies=True)
    result = format_sql(do_block("SELECT a::double precision FROM t;"), "postgres", style)
    assert not result.declines
    assert "DOUBLE PRECISION" in result.text


@pytest.mark.parametrize("dialect", ("databricks", "snowflake"))
def test_other_dialects_ask_the_body_and_still_refuse_a_name(dialect):
    source = ("BEGIN select a from t order by a; END;" if dialect == "databricks"
              else "EXECUTE IMMEDIATE $$ BEGIN select a from t order by a; END $$;")
    changed = scripting.first_change(source, source.replace("select a", "select A"), dialect)
    assert changed == "token changed: 'a' -> 'A'"
    cased = source.replace("select a from", "SELECT a FROM")
    assert scripting.first_change(source, cased, dialect) is None
