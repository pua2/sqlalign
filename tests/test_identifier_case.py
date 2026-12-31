"""`identifier_case` (#342): fold the unquoted names a dialect folds, and nothing else.

The setting is `preserve` (today's output, byte for byte), or the dialect's own fold:
`lower` for Postgres and Redshift, `upper` for Snowflake. T-SQL and Databricks refuse it.
The token guard allows exactly that change, so the guard tests here call
`tokenguard.first_change` alone: `ast_equal` is not asked, and they hold where the tree
comparison would not see the difference.
"""
import dataclasses
import re

import pytest
import sqlglot
from conftest import DIALECTS, SAMPLES, load_pair

from sqlalign import formatter, identifiercase, tokenguard
from sqlalign.casing import parse_dialect
from sqlalign.cli import main
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, Style

FOLDING = {"postgres": "lower", "redshift": "lower", "snowflake": "upper"}
REFUSING = ("tsql", "databricks")
ALL_DIALECTS = (*FOLDING, *REFUSING)
KEYWORD_CASES = ("upper", "lower")


def folded(dialect: str, keyword_case: str = "upper") -> Style:
    return Style(identifier_case=FOLDING[dialect], keyword_case=keyword_case)


def fmt(sql: str, dialect: str = "postgres", **style) -> str:
    result = format_sql(sql, dialect, Style(**style))
    assert not result.warnings, result.warnings
    return result.text


def change(before: str, after: str, dialect: str, style: Style) -> str | None:
    trees = sqlglot.parse(before, read=parse_dialect(dialect))
    return tokenguard.first_change(before, after, dialect, style, trees)


# ---- the default is today's output ------------------------------------------------------

@pytest.mark.parametrize("sid", SAMPLES)
def test_preserve_is_the_default_and_changes_nothing(sid):
    source, expected = load_pair(sid)
    dialect = DIALECTS.get(sid, "postgres")
    assert Style().identifier_case == "preserve"
    assert format_sql(source, dialect, Style(identifier_case="preserve")).text == expected


# ---- what it does, both directions -------------------------------------------------------

MIXED = {
    "postgres": ("select Cust.ID, Cust.\"Mixed Case\" as Total, Value, Key from Customers Cust "
                 "where Cust.Segment = 'Enterprise';"),
    "snowflake": ("select Cust.ID, Cust.\"Mixed Case\" as Total, Value, Key from Customers Cust "
                  "where Cust.Segment = 'Enterprise';"),
}
MIXED["redshift"] = MIXED["postgres"]


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("dialect", sorted(FOLDING))
def test_a_dialect_folds_its_unquoted_names_and_nothing_else(dialect, keyword_case):
    out = fmt(MIXED[dialect], dialect, identifier_case=FOLDING[dialect],
              keyword_case=keyword_case)
    fold = str.lower if FOLDING[dialect] == "lower" else str.upper
    keyword = str.upper if keyword_case == "upper" else str.lower
    for name in ("Cust", "ID", "Total", "Value", "Key", "Customers", "Segment"):
        assert fold(name) in out
        if fold(name) != name:
            assert name not in out, (name, out)
    assert '"Mixed Case"' in out                        # a quoted name keeps its case
    assert "'Enterprise'" in out                         # a string keeps its case
    assert keyword("select") in out and keyword("where") in out
    assert format_sql(out, dialect, folded(dialect, keyword_case)).text == out


@pytest.mark.parametrize("dialect", sorted(FOLDING))
def test_preserve_keeps_every_name_as_written(dialect):
    out = fmt(MIXED[dialect], dialect)
    for name in ("Cust", "ID", "Total", "Value", "Key", "Customers", "Segment"):
        assert name in out


def test_postgres_lower_exact():
    assert fmt("select Foo.Bar, \"Quoted\", t.Col as Al from Sch.Tab t join U on U.Id = t.Id "
               "where (t).Fld = 1 and x = 'Str' -- Foo\n", identifier_case="lower") == (
        "SELECT foo.bar\n     , \"Quoted\"\n     , t.col AS al\n"
        "FROM sch.tab t\nJOIN u ON u.id = t.id\n"
        "WHERE (t).fld = 1\n  AND x       = 'Str' -- Foo\n")


def test_snowflake_upper_exact():
    assert fmt("select Foo.Bar, \"Quoted\" from Sch.Tab t join U on U.Id = t.Id",
               "snowflake", identifier_case="upper") == (
        "SELECT FOO.BAR\n     , \"Quoted\"\nFROM SCH.TAB T\nJOIN U ON U.ID = T.ID")


# What a name is, by position: each of these is an unquoted name and folds.
@pytest.mark.parametrize("sql", [
    "with Cte as (select Id from T) select Cte.Id from Cte",
    "create table Public.Orders (Id int primary key, "
    "Total numeric constraint Chk check (Total > 0))",
    "insert into T (A, B) values (1, 2) on conflict (A) do update set B = excluded.B",
    "update Tab set Col = 1 where Id = 2",
    "select * from T1 join T2 using (Id)",
    "select a from T group by A order by A",
    "select Sum(X) over (partition by Y order by Z) as W from T",
    "create view V as select A from T",
    "grant select on Tab to Role1",
])
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_each_unquoted_name_of_a_statement_folds(sql, keyword_case):
    out = fmt(sql, "postgres", identifier_case="lower", keyword_case=keyword_case)
    # Every word is a keyword in the keyword case, or a name in lower: none keeps a capital
    # beside a small letter.
    for word in re.findall(r"[A-Za-z_][A-Za-z_0-9]*", out):
        assert word == word.lower() or word == word.upper(), (word, out)
    assert not re.search(r"\b[A-Z][a-z]", out), out


# ---- what it never touches ---------------------------------------------------------------

@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("dialect", sorted(FOLDING))
def test_a_quoted_name_a_string_and_a_comment_keep_their_case(dialect, keyword_case):
    sql = ("select \"Mixed\" as \"Other Case\", 'Str' as S, \"A\".\"B\" -- Note Here\n"
           "from \"Sch\".\"Tab\" as \"T\" /* Block */ where \"X\" = 'Y';")
    out = fmt(sql, dialect, identifier_case=FOLDING[dialect], keyword_case=keyword_case)
    for kept in ('"Mixed"', '"Other Case"', "'Str'", '"A"."B"', "-- Note Here", '"Sch"."Tab"',
                 '"T"', "/* Block */", '"X"', "'Y'"):
        assert kept in out, (kept, out)


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
def test_the_inside_of_a_dollar_body_folds_too(dialect):
    sql = ("create function F(Pa int) returns int as $$ begin return Pa + Other; end; $$ "
           "language plpgsql;")
    out = fmt(sql, dialect, identifier_case="lower")
    assert out.startswith("CREATE FUNCTION f(pa INT)")      # the header's names fold
    assert "RETURN pa + other;" in out                        # and the body's (#429)


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_a_function_and_a_type_name_are_not_names_here(keyword_case):
    out = fmt("select Foo(1), My.Fn(2), x::Text, y::My_Type from T", "postgres",
              identifier_case="lower", keyword_case=keyword_case)
    assert "Foo(1)" in out and "Fn(2)" in out and "My_Type" in out
    assert "my.Fn" in out and "FROM t" in out.replace("from", "FROM")


def test_a_snowflake_variable_a_bind_parameter_and_a_path_key_keep_their_case():
    out = fmt("select $1, :Bind, Col from T", "snowflake", identifier_case="upper")
    assert ":Bind" in out and "COL" in out
    # sqlglot cannot always print a path back (the statement then comes out as written);
    # where it can, the key keeps its case.
    path = format_sql("select v:Name from T", "snowflake", Style(identifier_case="upper")).text
    assert ":Name" in path and ":NAME" not in path


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_the_unit_of_a_date_function_is_a_keyword_not_a_name(keyword_case):
    out = fmt("select extract(Year from D) as Yr from T", "postgres", identifier_case="lower",
              keyword_case=keyword_case)
    unit = "YEAR" if keyword_case == "upper" else "year"
    assert f"({unit} FROM d)" in out or f"({unit} from d)" in out


def test_a_name_with_a_letter_outside_ascii_is_left_alone():
    assert "Café" in fmt("select Café, Name from T", "postgres", identifier_case="lower")


@pytest.mark.parametrize("dialect", sorted(FOLDING))
def test_a_template_expression_and_the_names_around_it(dialect):
    sql = "select Col from {{ ref('Orders') }} as O join {{ p }}_Tab T on O.Id = T.Id"
    out = fmt(sql, dialect, identifier_case=FOLDING[dialect])
    assert "{{ ref('Orders') }}" in out and "{{ p }}_Tab" in out
    fold = str.lower if FOLDING[dialect] == "lower" else str.upper
    assert fold("Col") in out and f"AS {fold('O')}\n" in out
    assert f"ON {fold('O')}.{fold('Id')} = {fold('T')}.{fold('Id')}" in out


@pytest.mark.parametrize("dialect", sorted(FOLDING))
def test_a_narrow_placeholder_is_not_folded(dialect):
    out = fmt("select Col from {table} as T", dialect, identifier_case=FOLDING[dialect])
    assert "{table}" in out


# ---- the dialects ------------------------------------------------------------------------

@pytest.mark.parametrize(("dialect", "case"), [
    ("tsql", "lower"), ("tsql", "upper"), ("databricks", "lower"), ("databricks", "upper"),
    ("postgres", "upper"), ("redshift", "upper"), ("snowflake", "lower")])
def test_a_dialect_refuses_what_it_does_not_fold_to(dialect, case):
    with pytest.raises(ValueError, match="identifier_case") as caught:
        format_sql("select a from t", dialect, Style(identifier_case=case))
    assert dialect in str(caught.value)


@pytest.mark.parametrize("dialect", REFUSING)
def test_tsql_and_databricks_accept_preserve(dialect):
    assert format_sql("select Foo from T", dialect, Style(identifier_case="preserve")).text == (
        "SELECT Foo\nFROM T")


def test_the_reason_is_the_collation_or_the_session_not_a_guess():
    assert "collation" in identifiercase.refusal("lower", "tsql")
    assert "case-sensitivity" in identifiercase.refusal("lower", "databricks")
    assert "folds an unquoted name to lower" in identifiercase.refusal("upper", "postgres")
    assert "upper" in identifiercase.refusal("lower", "snowflake")


def test_a_value_that_is_not_one_is_refused_by_the_style():
    with pytest.raises(ValueError, match="identifier_case must be"):
        Style(identifier_case="capitalise")


# ---- every dialect, both keyword cases, every value --------------------------------------

@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("case", ["preserve", "upper", "lower"])
@pytest.mark.parametrize("dialect", ALL_DIALECTS)
def test_every_dialect_every_value_is_idempotent_or_refused(dialect, case, keyword_case):
    style = Style(identifier_case=case, keyword_case=keyword_case)
    sql = "select Cust.ID, Name, \"Q\" from Customers Cust where Cust.Seg = 'A' and Name <> 'b';"
    if identifiercase.refusal(case, dialect):
        with pytest.raises(ValueError, match="identifier_case"):
            format_sql(sql, dialect, style)
        return
    once = format_sql(sql, dialect, style)
    assert not once.warnings, once.warnings
    assert format_sql(once.text, dialect, style).text == once.text


@pytest.mark.parametrize("sid", SAMPLES)
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_the_goldens_are_stable_once_folded(sid, keyword_case):
    dialect = DIALECTS.get(sid, "postgres")
    if dialect not in FOLDING:
        pytest.skip("the dialect does not fold")
    source = load_pair(sid)[0]
    style = folded(dialect, keyword_case)
    once = format_sql(source, dialect, style)
    assert format_sql(once.text, dialect, style).text == once.text
    # Folding changed no more than letter case: the unfolded run lays out the same text.
    plain = format_sql(source, dialect, Style(keyword_case=keyword_case)).text
    assert once.text.lower() == plain.lower()
    assert len(once.declines) == len(
        format_sql(source, dialect, Style(keyword_case=keyword_case)).declines)


# ---- the token guard, alone --------------------------------------------------------------

@pytest.mark.parametrize(("dialect", "before", "after"), [
    ("postgres", "select Foo from Tab", "select foo from tab"),
    ("postgres", "select T.Foo from Tab T", "select t.foo from tab t"),
    ("redshift", "select Foo from Tab", "select foo from tab"),
    ("snowflake", "select Foo from Tab", "select FOO from TAB"),
    ("postgres", "select Value, Key, Name, Level, Count from T",
     "select value, key, name, level, count from t"),
    ("postgres", "select Foo from Tab", "SELECT foo FROM tab"),
])
def test_the_guard_allows_the_fold_of_an_unquoted_name(dialect, before, after):
    style = Style(identifier_case=FOLDING[dialect])
    assert change(before, after, dialect, style) is None


@pytest.mark.parametrize(("dialect", "before", "after"), [
    # a quoted name, with a mixed-case name beside it
    ("postgres", 'select "Foo" from Tab', 'select "foo" from tab'),
    ("postgres", 'select "FOO" from Tab', 'select "foo" from tab'),
    ("snowflake", 'select "Foo" from Tab', 'select "FOO" from TAB'),
    ("redshift", 'select t."Mixed Case" from Tab t', 'select t."mixed case" from tab t'),
    # a string
    ("postgres", "select 'Foo' from Tab", "select 'foo' from tab"),
    ("snowflake", "select 'Foo' from Tab", "select 'FOO' from TAB"),
    # a function the author wrote, a type, a JSON key, a variable
    ("postgres", "select Foo(1) from Tab", "select foo(1) from tab"),
    ("snowflake", "select v:Name from Tab", "select v:NAME from TAB"),
    ("snowflake", "select $1, :Bind from Tab", "select $1, :BIND from TAB"),
    ("postgres", "select x::My_Type from Tab", "select x::my_type from tab"),
    # a quoted name that reads like an unquoted one elsewhere in the text
    ("postgres", 'select Foo, "Foo" from Tab', 'select foo, "foo" from tab'),
])
def test_the_guard_refuses_what_is_not_an_unquoted_name(dialect, before, after):
    style = Style(identifier_case=FOLDING[dialect])
    assert change(before, after, dialect, style) is not None


def test_the_guard_refuses_the_other_direction():
    assert change("select Foo from T", "select FOO from T", "postgres",
                  Style(identifier_case="lower")) is not None
    assert change("select Foo from T", "select foo from T", "snowflake",
                  Style(identifier_case="upper")) is not None


def test_a_user_type_is_never_folded_in_either_spelling():
    """Postgres alone has user types: Redshift and Snowflake parse neither spelling."""
    out = fmt("select cast(b as MyType), a::MyType from Tab", "postgres", identifier_case="lower")
    assert out.count("MyType") == 2 and "mytype" not in out
    ddl = fmt("create table Tab (x MyType, y My_Schema.MyType, z MyType[])", "postgres",
              identifier_case="lower")
    assert ddl.count("MyType") == 3 and ddl.count("My_Schema") == 1


def test_the_guard_refuses_a_cast_type_changed_in_case():
    style = Style(identifier_case="lower")
    for after in ("select cast(b as mytype) from t", "select cast(b as MYTYPE) from t"):
        assert change("select cast(b as MyType) from T", after, "postgres", style) is not None


@pytest.mark.parametrize(("dialect", "case", "after"), [
    ("postgres", "upper", "select FOO from T"),       # the style asks for the wrong direction
    ("redshift", "upper", "select FOO from T"),
    ("snowflake", "lower", "select foo from T"),
    ("tsql", "lower", "select foo from T"),           # a dialect that does not fold
    ("tsql", "upper", "select FOO from T"),
    ("databricks", "lower", "select foo from T"),
    ("databricks", "upper", "select FOO from T"),
])
def test_the_guard_allows_only_the_fold_of_the_dialect(dialect, case, after):
    assert change("select Foo from T", after, dialect, Style(identifier_case=case)) is not None


def test_the_guard_refuses_a_fold_the_style_did_not_ask_for():
    assert change("select Foo from T", "select foo from t", "postgres", HOUSE) is not None
    assert change("select Foo from T", "select foo from t", "postgres",
                  Style(identifier_case="preserve")) is not None


def test_the_guard_refuses_a_fold_that_changes_a_letter():
    assert change("select Foo from T", "select fou from t", "postgres",
                  Style(identifier_case="lower")) is not None
    assert change("select Foo from T", "select foo, x from t", "postgres",
                  Style(identifier_case="lower")) is not None


def test_the_guard_allows_a_name_in_a_dollar_body_and_in_the_header():
    proc = "create function F(Pa int) returns int as $$ begin return Pa; end; $$ language plpgsql;"
    style = Style(identifier_case="lower")
    assert change(proc, proc.replace("F(Pa", "f(pa"), "postgres", style) is None
    assert change(proc, proc.replace("return Pa", "return pa"), "postgres", style) is None
    assert change(proc, proc.replace("return Pa", "return PA"), "postgres", style) is not None


def test_the_guard_refuses_a_name_with_a_letter_outside_ascii():
    assert change("select Café from T", "select café from t", "postgres",
                  Style(identifier_case="lower")) is not None


def test_the_guard_holds_a_name_with_a_template_placeholder():
    from sqlalign import templating

    mask = "_sqla_tpl_0_xxxxx"
    with templating.masks_active({mask: "{{ m }}"}):
        assert change(f"select {mask}Foo from T", f"select {mask}foo from t", "postgres",
                      Style(identifier_case="lower")) is not None


def test_the_guard_still_holds_a_mixed_case_name_when_the_statement_is_a_command():
    # `SET`, `COPY` and the like are read as raw text: no parse says which word is a name.
    assert change("set search_path = MySchema", "set search_path = myschema", "postgres",
                  Style(identifier_case="lower")) is not None


# ---- ... and the pipeline when only the guard is left to catch it ----------------------

class _Everything:
    """A folding pass that is wrong on purpose: it lowers every word of the statement."""

    @staticmethod
    def spans(text, dialect):
            return [(m.start(), m.end()) for m in re.finditer(r"[A-Za-z_][A-Za-z_0-9]*", text)]


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
def test_a_pass_that_folds_more_than_names_is_declined_by_the_guard(monkeypatch, dialect):
    """`ast_equal` is stubbed to say yes, so only the token guard stands between a pass
    that lowers a quoted name and a string, and the output."""
    monkeypatch.setattr(identifiercase, "spans", _Everything.spans)
    monkeypatch.setattr(formatter, "ast_equal", lambda *args, **kwargs: True)
    monkeypatch.setattr(formatter, "trees_equal", lambda *args, **kwargs: True)
    sql = "select Foo, \"Quoted\", 'Str' from Tab where X = 'Y';"
    result = format_sql(sql, dialect, Style(identifier_case="lower"))
    assert result.text == sql
    assert result.declines, "the statement should have been declined"
    assert any("token changed" in w for w in result.warnings), result.warnings


# ---- comments and names together ---------------------------------------------------------

def test_a_comment_beside_a_name_stays_with_it():
    sql = "select Foo, -- the Foo\n Bar -- the Bar\nfrom Tab;"
    out = fmt(sql, identifier_case="lower")
    assert out == "SELECT foo -- the Foo\n     , bar -- the Bar\nFROM tab;"
    assert fmt(out, identifier_case="lower") == out


def test_a_name_is_folded_in_a_statement_laid_out_from_its_source():
    # `ALTER COLUMN x TYPE t` prints as `SET DATA TYPE` through sqlglot: that statement
    # is cased from its source, and its names fold there too.
    result = format_sql("alter table Tab alter column Col type int;", "postgres",
                        Style(identifier_case="lower"))
    assert result.text == "ALTER TABLE tab ALTER COLUMN col TYPE INT;"
    assert [d.kind for d in result.declines] == ["layout"]       # cased from its source


# ---- the settings surface ----------------------------------------------------------------

def test_the_config_key_the_flag_and_show_config(tmp_path, capsys):
    (tmp_path / ".sqlalign.toml").write_text('identifier_case = "lower"\n')
    sql = tmp_path / "q.sql"
    sql.write_text("select Foo from Tab;\n")
    assert main(["--config", str(tmp_path / ".sqlalign.toml"), "--stdout", str(sql)]) == 0
    assert "SELECT foo" in capsys.readouterr().out
    assert main(["--config", str(tmp_path / ".sqlalign.toml"), "--identifier-case", "preserve",
                 "--stdout", str(sql)]) == 0
    assert "SELECT Foo" in capsys.readouterr().out
    assert main(["--identifier-case", "lower", "--show-config"]) == 0
    assert 'identifier_case = "lower"' in capsys.readouterr().out


@pytest.mark.parametrize(("dialect", "case"), [("tsql", "lower"), ("databricks", "upper"),
                                               ("postgres", "upper"), ("snowflake", "lower")])
def test_the_command_line_refuses_it_with_exit_2_and_leaves_the_file(tmp_path, capsys, dialect,
                                                                   case):
    sql = tmp_path / "q.sql"
    sql.write_text("select Foo from Tab;\n")
    assert main(["--dialect", dialect, "--identifier-case", case, str(sql)]) == 2
    err = capsys.readouterr().err
    assert "identifier_case" in err and dialect in err
    assert sql.read_text() == "select Foo from Tab;\n"


def test_a_config_that_asks_for_it_and_a_dialect_that_refuses_say_so_once(tmp_path, capsys):
    (tmp_path / ".sqlalign.toml").write_text('dialect = "tsql"\nidentifier_case = "lower"\n')
    for name in ("a.sql", "b.sql"):
        (tmp_path / name).write_text("select 1;\n")
    assert main([str(tmp_path / "a.sql"), str(tmp_path / "b.sql")]) == 2
    assert capsys.readouterr().err.count("identifier_case") == 1


def test_the_starter_config_and_show_config_list_it():
    from sqlalign import configfile

    assert '# identifier_case = "preserve"' in configfile.starter(HOUSE)
    assert 'identifier_case = "upper"' in configfile.describe(Style(identifier_case="upper"))


def test_the_style_has_the_field_and_the_summary():
    from sqlalign.style import SETTING_SUMMARIES

    assert "identifier_case" in {f.name for f in dataclasses.fields(Style)}
    assert "identifier_case" in SETTING_SUMMARIES


# ---- sqlfluff: CP02 ----------------------------------------------------------------------

def test_the_generated_sqlfluff_sets_cp02_for_a_fold_and_not_for_preserve():
    from sqlalign.sqlfluffconfig import sqlfluff_config

    assert "capitalisation.identifiers" not in sqlfluff_config(HOUSE, "postgres")
    lower = sqlfluff_config(Style(identifier_case="lower"), "postgres")
    assert ("[sqlfluff:rules:capitalisation.identifiers]\n"
            "extended_capitalisation_policy = lower") in lower
    upper = sqlfluff_config(Style(identifier_case="upper"), "snowflake")
    assert "extended_capitalisation_policy = upper" in upper


def test_the_cp02_mapping_binds(tmp_path):
    """Not just present: folded output passes sqlfluff's CP02 under the generated config,
    and the same text under the other policy does not."""
    pytest.importorskip("sqlfluff")
    from test_sqlfluff_coexistence import _run, _sandbox

    from sqlalign.sqlfluffconfig import sqlfluff_config

    sql = "select Foo, Bar from Tab;"
    style = Style(identifier_case="lower")
    folded_text = format_sql(sql, "postgres", style).text + "\n"
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    box = _sandbox(tmp_path / "a", folded_text, sqlfluff_config(style, "postgres"))
    assert "CP02" not in _run(["lint", "q.sql"], box).stdout
    wrong = _sandbox(tmp_path / "b", "SELECT Foo, Bar FROM Tab;\n",
                     sqlfluff_config(style, "postgres"))
    assert "CP02" in _run(["lint", "q.sql"], wrong).stdout
