"""T-SQL: a function of your own with a name another dialect has a rule for (`Decode`,
`Ceil`, `Position`, ...) keeps its name as written and is laid out (#498)."""
from __future__ import annotations

from dataclasses import replace

import pytest
import sqlglot

from sqlalign import builtins, casing, tokenguard
from sqlalign.formatter import format_sql
from sqlalign.style import preset_style

PRESETS = ("compact", "dbt", "gitlab", "house", "river", "trailing")
KEYWORD_CASES = ("upper", "lower", "capitalize", "preserve")
FUNCTION_CASES = ("upper", "lower", "preserve", "capitalize")

NAMES = ("Ceil", "Chr", "Decode", "Extract", "Gap_Fill", "Initcap", "Json_Table", "Match",
         "Normalize", "Overlay", "Position", "Safe_Cast", "Weight_String", "Xmlelement",
         "Xmltable")
CALLS = (
    "select {}(a) from t;",
    "select {}(a, b) as x from t;",
    "select {}(a, b, c, d) from t;",
    "select {}() from t;",
    "select {}(a) over (partition by b) from t;",
    "select dbo.{}(a) from t;",
    "select x from {}(a, b);",
    "select x from dbo.{}(a, b);",
    "select x from t cross apply {}(t.a) as y;",
    "select a from t where {}(a, b) = 1 order by {}(a);",
    "update t set a = {}(b);",
)
# A word of a rule that is a column's name here.
WORDS_AS_ARGUMENTS = (
    "select Xmlelement(name, b) from t;",
    "select Xmlelement(name + 1, b) from t;",
    "select Xmltable(columns, passing) from t;",
    "select Json_Table(a, columns) from t;",
    "select Overlay(placing, b) from t;",
    'select Extract(a, "from") from t;',
    "select Match(against, b) from t;",
    "select Xmltable(t.columns) from t;",
    "select Safe_Cast(cast(a AS INT), b) from t;",
    "select Position(coalesce(a, (select b from u where c in (1))), d) from t;",
)
# T-SQL's own functions that sqlglot reads by a rule, which they keep.
OWN_GRAMMAR = (
    "select cast(a AS INT) from t;",
    "select try_cast(a AS INT) from t;",
    "select convert(INT, a, 1) from t;",
    "select trim(BOTH 'x' FROM a) from t;",
    "select json_object('a': b) from t;",
    "select string_agg(a, ',') WITHIN GROUP (ORDER BY b) from t;",
)
# Words no T-SQL function takes, which main laid out and still does.
FOREIGN = (
    "select Overlay(a PLACING b FROM 1) from t;",
    "select Overlay(a PLACING b FROM 1 FOR 2) from t;",
    "select Safe_Cast(a AS INT) from t;",
    "select Safe_Cast(a AS VARCHAR(10) FORMAT 'x') from t;",
    "select Xmlelement(EVALNAME a, b) from t;",
    "select Xmltable('/r' PASSING x COLUMNS a INT) from t;",
    "select Match(a, b) AGAINST('x') from t;",
)
GRAPH = (
    "select x from t where match(a-(b)->c);",
    "select x from t where match(a<-(b)-c);",
    "select x from t where match(shortest_path(a(-(b)->c)+));",
)


def laid_out(sql, preset="house", keyword_case="upper", **settings):
    """The output of `sql`, which must be laid out, stable and word for word."""
    style = replace(preset_style(preset), keyword_case=keyword_case, **settings)
    out = format_sql(sql, "tsql", style)
    assert not out.declines, (sql, out.declines, sqlglot.__version__)
    assert format_sql(out.text, "tsql", style).text == out.text
    assert "".join(out.text.split()).casefold() == "".join(sql.split()).casefold()
    return out.text


def guard(before, after, **settings):
    trees = [t for t in casing.parse_dialect("tsql").parse(before) if t]
    return tokenguard.first_change(before, after, "tsql",
                                   replace(preset_style("house"), **settings), trees)


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("preset", PRESETS)
@pytest.mark.parametrize("name", NAMES)
def test_your_own_function_keeps_its_name(name, preset, keyword_case):
    for call in CALLS:
        sql = call.replace("{}", name)
        out = laid_out(sql, preset, keyword_case)
        assert out.count(f"{name}(") == sql.count(f"{name}("), out


@pytest.mark.parametrize("function_case", FUNCTION_CASES)
@pytest.mark.parametrize("name", NAMES)
def test_function_case_leaves_your_own_name(name, function_case):
    mixed = name.swapcase()
    out = laid_out(f"select {mixed}(a), Upper(b) from t;", function_case=function_case)
    assert f"{mixed}(a)" in out
    assert {"upper": "UPPER(", "lower": "upper(", "preserve": "Upper(",
            "capitalize": "Upper("}[function_case] in out


@pytest.mark.parametrize("name", NAMES)
def test_a_listed_name_takes_the_function_case(name):
    out = laid_out(f"select {name}(a) from t;", function_case="lower", extra_functions=(name,))
    assert f"{name.lower()}(a)" in out


@pytest.mark.parametrize("quoted", ("[{}]", '"{}"'))
@pytest.mark.parametrize("name", NAMES)
def test_a_quoted_name(name, quoted):
    call = f"dbo.{quoted.format(name)}(a, b)"
    assert call in laid_out(f"select {call} from t;")


@pytest.mark.parametrize("name", NAMES)
def test_in_a_block_and_in_kept_text(name):
    for sql in (f"create procedure p as\nbegin\n    select {name}(a, b) from t;\nend\n",
                f"if exists (select {name}(a) from t)\n    select 1;\n",
                f"exec p {name}(1);\n"):
        assert f"{name}(" in format_sql(sql, "tsql", preset_style("house")).text


@pytest.mark.parametrize("sql", WORDS_AS_ARGUMENTS)
def test_a_rules_word_as_an_argument_is_an_argument(sql):
    name = sql.split()[1].split("(")[0]
    assert f"{name}(" in laid_out(sql, keyword_case="preserve")
    assert f"{name}(" in laid_out(sql)


@pytest.mark.parametrize("sql", OWN_GRAMMAR)
def test_t_sqls_own_functions_keep_their_rules(sql):
    laid_out(sql)


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("sql", FOREIGN)
def test_the_words_of_a_rule_are_still_read(sql, keyword_case):
    laid_out(sql, keyword_case=keyword_case)


@pytest.mark.parametrize("call", ("Ceil(a TO month)", "Chr(65 USING utf8)"))
def test_a_block_keeps_its_keyword_case_around_another_dialects_words(call):
    sql = f"if exists (select {call} from t)\n    select 1;\n"
    out = format_sql(sql, "tsql", preset_style("house")).text
    assert out.startswith("IF EXISTS (SELECT "), out


@pytest.mark.parametrize("sql,kind", (
    ("select extract(year from d) from t;", "Extract"),
    ("select position('a' in b) from t;", "StrPosition"),
))
def test_words_the_parse_keeps(sql, kind):
    """Laid out or not, the words stay the built-in's node, which prints them."""
    tree = casing.parse_dialect("tsql").parse(sql)[0]
    assert type(tree.selects[0]).__name__ == kind


@pytest.mark.parametrize("sql", GRAPH)
def test_a_graph_pattern_is_passed_through(sql):
    out = format_sql(sql, "tsql", preset_style("house"))
    assert out.declines and "".join(out.text.split()).casefold() == "".join(sql.split()).casefold()


@pytest.mark.parametrize("name", NAMES)
def test_the_guard_refuses_a_recase_of_your_own_name(name):
    mixed = name.swapcase()
    before = f"select {mixed}(a) from t;"
    for function_case, recased in (("upper", name.upper()), ("lower", name.lower()),
                                   ("keyword", name.upper())):
        assert guard(before, before.replace(mixed, recased), function_case=function_case)


def test_the_guard_allows_a_recase_of_a_built_in():
    assert guard("select upper(a) from t;", "select UPPER(a) from t;") is None


def test_no_name_outside_the_list_is_read_by_a_rule():
    """Every rule of sqlglot's for a name T-SQL does not have gives way to a call by
    name, whatever the installed version lists."""
    parser = casing.parse_dialect("tsql").parser_class
    for name in sorted(set(parser.FUNCTION_PARSERS) - builtins.TSQL):
        node = casing.parse_dialect("tsql").parse(f"select {name}(a, b) from t")[0].selects[0]
        assert type(node).__name__ == "Anonymous" and node.this == name, sqlglot.__version__
