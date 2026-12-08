"""A T-SQL identifier is printed with the delimiters it was written with (#247).

sqlglot reads `"x"` and `[x]` as the same quoted identifier and prints brackets.
Under QUOTED_IDENTIFIER OFF `"x"` is a string literal, so respelling it changes
what the statement means. All SQL here is generic."""
import pytest

from sqlalign.formatter import format_sql


def fmt(sql, dialect="tsql"):
    return format_sql(sql, dialect)


def ok(sql, dialect="tsql"):
    r = fmt(sql, dialect)
    assert r.outcomes[-1] == "formatted", r.declines
    return r.text


# What can stand in front of a statement. The parser's token positions are in
# the statement less its leading trivia, so each of these moves them.
PREFIXES = [
    pytest.param("", id="first"),
    pytest.param("select 1;\n", id="second-statement"),
    pytest.param("-- lead\n", id="comment"),
    pytest.param("\n\n", id="blank-lines"),
    pytest.param("/* a */ /* b */\n", id="block-comments"),
    pytest.param("set quoted_identifier off\nGO\n", id="after-go"),
]


# one statement per position, written with each delimiter
POSITIONS = [
    "select {c} from t where {c} = 1",
    "select a from {t}",
    "select a from {s}.{t}",
    "select a from {s}.{t} as {al}",
    "select a as {al} from t",
    "select {t}.{c} from {t}",
    "select {s}.{t}.{c} from {s}.{t}",
    "select {c} from t order by {c}",
    "select {c}, count(*) from t group by {c}",
    "select a from t inner join {t} on t.id = {t}.id",
    "with {cte} as (select 1 as x) select x from {cte}",
    "select a from t where {c} = {c}",
    "insert into {t} ({c}) values (1)",
    "update {t} set {c} = 1",
    "delete from {t} where {c} = 1",
    "create table {t} ({c} int, b int)",
    "alter table {t} add {c} int",
    "create procedure {s}.{t} @p int as begin select {c} from x where {c} = @p; end",
    "create view {s}.{t} as select {c} from x",
]
DELIMS = [('"{}"', "double"), ("[{}]", "bracket"), ("{}", "bare")]


@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize("template", POSITIONS)
@pytest.mark.parametrize(("wrap", "kind"), DELIMS)
def test_each_position_keeps_its_delimiters(template, wrap, kind, prefix):
    names = {k: wrap.format(n) for k, n in
             {"c": "col", "t": "tab", "s": "sch", "al": "als", "cte": "cte1"}.items()}
    statement = template.format(**names)
    r = fmt(prefix + statement)
    # `alter table` is cased rather than laid out; delimiters must hold either way
    assert r.outcomes[-1] in ("formatted", "cased"), r.declines
    for written in names.values():
        # every spelling the source used appears, none was swapped
        if written in statement:
            assert written in r.text
    if kind == "double":
        assert "[" not in r.text
    if kind == "bracket":
        assert '"' not in r.text


@pytest.mark.parametrize("prefix", PREFIXES)
def test_the_reported_statement(prefix):
    assert 'c = "hello"' in ok(prefix + 'select c from t where c = "hello"\n')


def test_the_reported_script():
    out = ok('SET QUOTED_IDENTIFIER OFF\nGO\nselect c from t where c = "hello"\nGO\n')
    assert 'WHERE c = "hello"' in out


@pytest.mark.parametrize("prefix", PREFIXES)
def test_two_spellings_of_one_name_are_not_swapped(prefix):
    """Both spellings name `a`; a position that missed would print one for the
    other, which changes meaning under QUOTED_IDENTIFIER OFF."""
    once = ok(prefix + 'select "a", [a] from t;\n')
    assert once.index('"a"') < once.index("[a]")
    assert fmt(once).text == once


@pytest.mark.parametrize("prefix", PREFIXES)
def test_escapes_are_kept_as_written(prefix):
    out = ok(prefix + 'select "a""b", [c]]d] from t where "a""b" = 1 and [c]]d] = 2\n')
    assert '"a""b"' in out and "[c]]d]" in out
    assert "[a" not in out and '"c' not in out


@pytest.mark.parametrize("prefix", PREFIXES)
def test_mixed_delimiters_in_one_statement(prefix):
    out = ok(prefix + 'select "a", [b], c, "d" as [e], f as "g" from "s".[t] x '
             'inner join [u] on x.[b] = u.c where "a" = 1\n')
    for kept in ('"a"', "[b]", '"d"', "[e]", '"g"', '"s"', "[t]", "[u]"):
        assert kept in out
    assert "[a]" not in out and "[g]" not in out and "[s]" not in out


def test_unquoted_stays_unquoted():
    out = ok("select a, b from dbo.t where a = 1\n")
    assert "[" not in out and '"' not in out


def test_procedure_name_and_parameters_inside_a_body():
    out = ok('create procedure "dbo"."p" @x int as begin select "c" from [t] where "c" = @x; end\n')
    assert '"dbo"."p"' in out and '"c"' in out and "[t]" in out


def test_a_reserved_word_name_keeps_its_brackets():
    assert "[select]" in ok("select [select] from t\n")


@pytest.mark.parametrize("prefix", PREFIXES)
@pytest.mark.parametrize("sql", [
    'select "a", [b] from "s".[t] where "a" = 1\n',
    'select "a""b", [c]]d] from t\n',
    'with "c" as (select 1 as x) select x from "c"\n',
    'create table "t" ("a" int, [b] int)\n',
])
def test_idempotent(sql, prefix):
    once = ok(prefix + sql)
    assert fmt(once).text == once


@pytest.mark.parametrize(("dialect", "sql", "expected"), [
    ("postgres", 'select "a" from "s"."t"\n', '"a"'),
    ("snowflake", 'select "a" from "s"."t"\n', '"a"'),
    ("redshift", 'select "a" from "s"."t"\n', '"a"'),
    ("databricks", "select `a` from `s`.`t`\n", "`a`"),
])
def test_other_dialects_unchanged(dialect, sql, expected):
    assert expected in fmt(sql, dialect).text
