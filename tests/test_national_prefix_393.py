"""The `N` of a national string (`N'x'`) is kept as written under every `keyword_case` (#393).

sqlfluff reads a lower case `n'x'` as a column `n` followed by a string, so the prefix is
neither the style's to case nor the generator's to respell. The letters before the quote of
other literals (`E'x'`, `B'1'`) still follow `keyword_case`.
"""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import Style

CASES = ("upper", "lower", "preserve", "capitalize")
KEYWORDS = {"upper": ("SELECT", "FROM", "WHERE"), "lower": ("select", "from", "where"),
            "preserve": ("select", "from", "where"), "capitalize": ("Select", "From", "Where")}


def fmt(sql, case, dialect):
    result = format_sql(sql, dialect, Style(keyword_case=case))
    assert not result.warnings, result.warnings
    return result.text


@pytest.mark.parametrize("dialect", ["tsql", "postgres"])
@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("prefix", ["N", "n"])
def test_the_n_prefix_is_kept_as_written(prefix, case, dialect):
    select, from_, where = KEYWORDS[case]
    out = fmt(f"select {prefix}'x' from t where a = {prefix}'y'", case, dialect)
    assert out == f"{select} {prefix}'x'\n{from_} t\n{where} a = {prefix}'y'"
    assert fmt(out, case, dialect) == out


@pytest.mark.parametrize("case", CASES)
def test_both_spellings_in_one_statement_stay_apart(case):
    out = fmt("select N'x' as a, n'y' as b from t", case, "tsql")
    assert "N'x'" in out and "n'y'" in out
    assert fmt(out, case, "tsql") == out


@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_national_string_in_a_block_is_kept_as_written(case):
    sql = "if @a = 1\nbegin\n    print n'x';\n    print N'y';\nend\n"
    out = fmt(sql, case, "tsql")
    assert "n'x'" in out and "N'y'" in out
    assert fmt(out, case, "tsql") == out


@pytest.mark.parametrize(("case", "expected"), [("upper", "E'x'"), ("lower", "e'x'")])
def test_other_prefixes_still_follow_the_style(case, expected):
    assert expected in fmt("select e'x' from t", case, "postgres")


HEADERS = [
    "create procedure dbo.p @a nvarchar(10) = {p}'d'\nas\nbegin\n    select a from t;\nend\n",
    "create function dbo.f (@a nvarchar(10) = {p}'d')\nreturns int\nas\nbegin\n"
    "    return 1;\nend\n",
]


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("prefix", ["N", "n"])
@pytest.mark.parametrize("header", HEADERS)
def test_a_routine_header_keeps_the_prefix_of_a_parameter_default(header, prefix, case):
    out = fmt(header.format(p=prefix), case, "tsql")
    assert f"{prefix}'d'" in out
    assert fmt(out, case, "tsql") == out


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("header", HEADERS)
def test_a_routine_header_keeps_both_prefixes_when_it_mixes_them(header, case):
    sql = header.format(p="N").replace("= N'd')", "= N'd', @b nvarchar(10) = n'e')").replace(
        "= N'd'\n", "= N'd', @b nvarchar(10) = n'e'\n")
    out = fmt(sql, case, "tsql")
    assert "N'd'" in out and "n'e'" in out
    assert fmt(out, case, "tsql") == out


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("prefix", ["N", "n"])
def test_a_dollar_sql_body_keeps_the_prefix(prefix, case):
    sql = f"create function f() returns text as $$ select {prefix}'y' $$ language sql;"
    out = fmt(sql, case, "postgres")
    assert f"{prefix}'y'" in out
    assert fmt(out, case, "postgres") == out


EXECS = ["exec dbo.p @a = N'x';", "exec dbo.p @a = n'x';",
         "exec dbo.p @a = n'x', @b = N'y';"]


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("sql", EXECS)
def test_an_exec_is_cased_and_keeps_every_national_prefix(sql, case):
    """A statement kept as written has its own words cased and its `N` left alone."""
    word = {"upper": "EXEC", "lower": "exec", "preserve": "exec", "capitalize": "Exec"}[case]
    out = fmt(sql, case, "tsql")
    assert out.startswith(word + " dbo.p"), out
    assert out.removeprefix(word) == sql.removeprefix("exec"), out
    assert fmt(out, case, "tsql") == out


# With `format_script_bodies` on, a scripting body is laid out and its literals are compared
# in turn (`equality._body_token`), so the `N` of a national string inside one is kept too.
SCRIPT_BODIES = {
    "snowflake": ("execute immediate $$ begin select {p}'a' from t where b = {q}'c';"
                  " let x := {p}'d'; if (x = {q}'e') then select 1; end if; end $$;"),
    "postgres": ("do $$ begin perform {p}'a' from t where b = {q}'c';"
                 " x := {p}'d'; if x = {q}'e' then null; end if; end $$;"),
}


@pytest.mark.parametrize("dialect", sorted(SCRIPT_BODIES))
@pytest.mark.parametrize("case", ["upper", "lower"])
@pytest.mark.parametrize(("p", "q"), [("n", "N"), ("N", "n")])
def test_a_scripting_body_keeps_the_prefix_of_every_national_string(dialect, case, p, q):
    sql = SCRIPT_BODIES[dialect].format(p=p, q=q)
    result = format_sql(sql, dialect, Style(keyword_case=case, format_script_bodies=True))
    assert not result.warnings, result.warnings
    out = result.text
    assert out.count(f"{p}'a'") == 1 and out.count(f"{p}'d'") == 1, out
    assert out.count(f"{q}'c'") == 1 and out.count(f"{q}'e'") == 1, out
    assert "\n" in out.strip()                              # it was laid out, not passed through
    assert format_sql(out, dialect, Style(keyword_case=case,
                                          format_script_bodies=True)).text == out


@pytest.mark.parametrize("dialect", ["snowflake", "postgres"])
def test_the_national_strings_of_a_scripting_body_are_found_when_the_setting_is_on(dialect):
    from sqlalign.casing import render_style
    from sqlalign.equality import _national_strings
    sql = SCRIPT_BODIES[dialect].format(p="n", q="N")
    with render_style(Style(format_script_bodies=True)):
        spans = _national_strings(sql, dialect)
    assert [sql[a:b] for a, b in spans] == ["n'a'", "N'c'", "n'd'", "N'e'"]
    if dialect == "snowflake":                              # a `$$` string, off: not read
        with render_style(Style(format_script_bodies=False)):
            assert _national_strings(sql, dialect) == []


def test_a_databricks_national_string_is_declined_whole_and_kept():
    """sqlglot cannot round-trip `N'x'` in Databricks: the statement is passed through."""
    sql = "begin\n select a from t where b = n'c';\n set v = N'd';\nend;\n"
    for case in ("upper", "lower"):
        out = format_sql(sql, "databricks", Style(keyword_case=case,
                                                  format_script_bodies=True)).text
        assert "n'c'" in out and "N'd'" in out
