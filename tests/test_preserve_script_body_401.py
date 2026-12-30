"""#401: `keyword_case = "preserve"` passed a whole Snowflake script body through.

Snowflake reads a `$$` body as a raw string, not a heredoc, so the case transfer treated
the body as one word and gave up as soon as the layout had moved a comma or a line inside
it (`select a, b from t` in compact, house and river). Two more differences between the
upper and the lower layout ended the same way: a keyword of several words (`group by`,
`partition by`) declined the body in upper case only, and an argument name that is also a
keyword (`flatten(INPUT => v)`) was lowered and declined the statement in lower case only.
"""
import re
from dataclasses import replace

import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, preset_style

CASES = ("upper", "lower", "capitalize", "preserve")
STATEMENTS = {
    "two columns": "select a, b from t;",
    "two-column INTO": "select a, b into :x, :y from t;",
    "INTO, no FROM": "select 1, 2 into :x, :y;",
    "WITH INTO": "with c as (select 1 q) select q, 2 into :x, :y from c;",
    "group by": "select count(*) into :x from t group by all;",
    "partition by": "select a, b from t qualify row_number() over (partition by a order by b) = 1;",
    "argument name": "Select * From T, Lateral Flatten(Input => T.V) F;",
    "nested": "if (x = 1) then for i in 1 to 3 do select a, b from t order by a; end for; end if;",
}


def procedure(statement: str) -> str:
    return ("create or replace procedure p() returns varchar language sql as $$\n"
            f"begin\n  {statement}\n  Return 'x';\nend;\n$$;\n")


def execute(statement: str) -> str:
    return f"Execute Immediate $$\nBegin\n  {statement}\nEnd;\n$$;\n"


def run(sql: str, preset: str, case: str, dialect: str = "snowflake"):
    style = replace(preset_style(preset), format_script_bodies=True, keyword_case=case)
    return format_sql(sql, dialect, style)


def letters(text: str) -> str:
    return re.sub(r"[^A-Za-z]", "", text)


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("wrap", (procedure, execute))
@pytest.mark.parametrize("statement", STATEMENTS.values(), ids=STATEMENTS)
def test_the_body_is_laid_out_in_every_keyword_case(statement, wrap, preset):
    source = wrap(statement)
    results = {case: run(source, preset, case) for case in CASES}
    for case, result in results.items():
        assert result.warnings == [], (case, result.warnings)
        assert result.text != source, case
        assert result.text.casefold() == results["upper"].text.casefold(), case
        assert run(result.text, preset, case).text == result.text, case
    assert letters(results["preserve"].text) == letters(source)


def test_preserve_lays_out_the_two_column_select():
    assert run(procedure("select a, b from t;"), "house", "preserve").text == """\
create or replace procedure p() returns varchar language sql as $$
begin
  select a
       , b
  from t;
  Return 'x';
end;
$$;
"""


def test_capitalize_capitalizes_every_keyword_of_a_body():
    assert run(procedure("select a, b from t;"), "house", "capitalize").text == """\
Create Or Replace Procedure p() Returns Varchar Language Sql As $$
Begin
  Select a
       , b
  From t;
  Return 'x';
End;
$$;
"""


@pytest.mark.parametrize("case", CASES)
def test_only_the_statement_not_read_is_kept(case):
    out = run(procedure("show tables in schema a.b;\n  select a, b from t;"), "house", case).text
    assert "\n  show tables in schema a.b;\n" in out
    assert re.search(r"\n {7}, b\n", out)


@pytest.mark.parametrize("case", CASES)
def test_a_databricks_body_reads_a_several_word_keyword(case):
    source = "begin\n  select a from t order by a;\nend;\n"
    result = run(source, "house", case, "databricks")
    assert result.warnings == [] and result.text != source, result.warnings


@pytest.mark.parametrize("alias", ("File Format", "Semantic View"))
@pytest.mark.parametrize("case", CASES)
def test_a_column_and_alias_read_as_one_keyword_is_not_recased(case, alias):
    result = run(execute(f"select {alias}, b from t;"), "house", case)
    assert alias in result.text
    assert result.warnings == []


@pytest.mark.parametrize("case", CASES)
def test_an_argument_name_keeps_its_case_in_a_plain_statement(case):
    result = run("SELECT * FROM T, LATERAL FLATTEN(INPUT => T.V) F;\n", "house", case)
    assert result.warnings == []
    assert "FLATTEN(INPUT => T.V)".casefold() in result.text.casefold()
    assert "(INPUT => " in result.text


@pytest.mark.parametrize("case", CASES)
def test_an_argument_name_sqlglot_reads_as_its_own_is_still_cased(case):
    result = run("select generator(rowcount => 10) from t;\n", "house", case)
    assert result.warnings == [] and "\n" in result.text.strip(), result.warnings


# A word sqlglot writes before `=>` itself is no argument's name, even where a call in the
# same statement has an argument spelled like it.
OWN_WORDS = {
    "at timestamp": "select * from orders at(timestamp => $ts) where my_udf(timestamp => $ts) > 1;",
    "at offset": "select * from t at(offset => -5) where f(offset => 1) > 0;",
    "before": "select * from t before(statement => 'x') where f(statement => 1) > 0;",
    "at stream": "select * from t at(stream => 's') where f(stream => 1) > 0;",
    "at version": "select * from t at(version => 1) where f(version => 1) > 0;",
    "generator": "select generator(rowcount => 1), f(rowcount => 10) from t;",
    "changes": ("select f(information => 1) from t changes(information => default) "
                "at(offset => -1);"),
    "stage": ("select f(file_format => 1, pattern => 2) "
              "from @s (file_format => 'x', pattern => 'p');"),
}


@pytest.mark.parametrize("wrap", (lambda s: s + "\n", procedure, execute),
                         ids=("plain", "procedure", "execute"))
@pytest.mark.parametrize("statement", OWN_WORDS.values(), ids=OWN_WORDS)
def test_a_word_sqlglot_writes_before_an_arrow_is_still_cased(statement, wrap):
    source = wrap(statement)
    for case in CASES:
        result = run(source, "house", case)
        assert result.warnings == [], (case, result.warnings)
        assert result.text != source, case
    assert letters(run(source, "house", "preserve").text) == letters(source)


def test_a_postgres_function_body_keeps_argument_names_under_the_default_style():
    source = ("create function f() returns void language plpgsql as $$\nbegin\n"
              "  perform log_event(name => 1, type => 2);\nend;\n$$;\n")
    result = format_sql(source, "postgres")
    assert result.warnings == []
    assert "PERFORM log_event(name => 1, type => 2);" in result.text


@pytest.mark.parametrize("dialect,source", [
    ("snowflake", "execute immediate $$\nbegin\n  CALL P(Limit => 2);\nend;\n$$;\n"),
    ("databricks", "begin\n  CALL P(Limit => 2);\nend;\n"),
])
def test_a_call_in_a_script_body_keeps_argument_names(dialect, source):
    result = run(source, "house", "upper", dialect)
    assert result.warnings == []
    assert "CALL P(Limit => 2);" in result.text
