"""A crash inside sqlglot's parser declines one statement, not the file (#471).

The real inputs hold on whatever the installed sqlglot does with them; the crash that does
not depend on a release is a stub of the base parser, which raises on the word `boom`."""
import ast
from pathlib import Path

import pytest
import sqlglot
from sqlglot.parser import Parser

import sqlalign
from sqlalign import carried, casing, formatter, sqlcache
from sqlalign.cli import main
from sqlalign.formatter import format_sql
from sqlalign.style import Style

DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")
UPSTREAM = "sqlglot's parser failed on this statement: AttributeError"


def stub_parser(monkeypatch, package: str, raised: str = "AttributeError") -> None:
    """Make every parse of a text holding the word `boom` raise, from a frame of `package`."""
    namespace = {"__name__": f"{package}._stub", "original": Parser._parse}
    exec("def _parse(self, parse_method, raw_tokens, sql=None):\n"
         "    if any(token.text == 'boom' for token in raw_tokens):\n"
         f"        raise {raised}('stub')\n"
         "    return original(self, parse_method, raw_tokens, sql)\n", namespace)
    monkeypatch.setattr(Parser, "_parse", namespace["_parse"])


def assert_neighbours_laid_out(text: str) -> None:
    assert text.startswith("SELECT a\nFROM t;\n"), text
    assert text.endswith("SELECT b\nFROM u;\n"), text


def around(statement: str) -> str:
    return f"select a from t;\n{statement}\nselect b from u;\n"


@pytest.mark.parametrize("dialect, statement", [
    ("snowflake", "select date_trunc(a) from t;"),       # AttributeError on 30.14
    ("snowflake", "select date_trunc() from t;"),
    ("snowflake", "values { : } :: values struct;"),     # AttributeError on 30.14 and 30.40
    ("databricks", "select date_trunc() from t;"),       # ValueError in a builder
])
def test_real_input_does_not_fail_the_file(dialect, statement):
    print("sqlglot", sqlglot.__version__)
    result = format_sql(around(statement), dialect)
    assert_neighbours_laid_out(result.text)
    assert not any("internal formatter error" in w for w in result.warnings)


@pytest.mark.parametrize("dialect", DIALECTS)
def test_a_crash_is_one_named_decline(monkeypatch, dialect):
    stub_parser(monkeypatch, "sqlglot")
    result = format_sql(around("select boom from t;"), dialect)
    assert_neighbours_laid_out(result.text)
    assert "\nselect boom from t;\n" in result.text
    assert result.warnings == [
        f"line 2: unsupported construct ({UPSTREAM}), passed through: select boom from t;"]
    assert [(d.kind, d.reason) for d in result.declines] == [
        ("upstream", "sqlglot's parser failed on this statement")]


@pytest.mark.parametrize("raised", ["IndexError", "ValueError", "TypeError"])
def test_a_builders_error_keeps_its_words(monkeypatch, raised):
    stub_parser(monkeypatch, "sqlglot", raised)
    result = format_sql(around("select boom from t;"), "postgres")
    assert_neighbours_laid_out(result.text)
    assert result.warnings == [
        f"line 2: unsupported construct (sqlglot cannot read this call's arguments: {raised}), "
        "passed through: select boom from t;"]


@pytest.mark.parametrize("dialect, statement, kept", [
    ("tsql", "create procedure p as\nbegin\nselect boom from t\nselect c from u\nend\nGO",
     "select boom from t"),
    ("tsql", "create trigger tr on t after insert as select boom from inserted\nGO",
     "select boom from inserted"),
    ("tsql", "declare @a int = boom\nGO", "declare @a int = boom"),
    ("postgres", "create procedure p() language plpgsql as $$ begin\nselect boom from t;\n"
                 "end $$;", "select boom from t;"),
    ("databricks", "begin\n  select boom from t;\nend;", "select boom from t;"),
    ("postgres", "alter table a add constraint c check (boom > 0) not valid;",
     "alter table a add constraint c check (boom > 0) not valid;"),
    ("redshift", "create view v as select boom from t with no schema binding;",
     "create view v as select boom from t with no schema binding;"),
])
def test_a_crash_inside_a_body_or_a_carried_clause(monkeypatch, dialect, statement, kept):
    stub_parser(monkeypatch, "sqlglot")
    result = format_sql(around(statement), dialect)
    assert result.text.startswith("SELECT a\nFROM t;\n")
    assert kept in result.text and "FROM u" in result.text
    assert result.warnings and not any("internal formatter error" in w for w in result.warnings)


@pytest.mark.parametrize("package, said", [
    ("sqlglot", UPSTREAM),
    ("sqlalign", "internal formatter error, passed through (please report): AttributeError"),
])
def test_whose_crash_is_told_by_where_it_was_raised(monkeypatch, package, said):
    stub_parser(monkeypatch, package)
    result = format_sql(around("select boom from t;"), "postgres")
    assert_neighbours_laid_out(result.text)
    assert len(result.warnings) == 1 and said in result.warnings[0]


def test_a_bug_in_one_body_statement_declines_that_statement_only(monkeypatch):
    stub_parser(monkeypatch, "sqlalign")
    result = format_sql("create procedure p as\nbegin\nselect boom from t\n"
                        "select c from u\nend\n", "tsql")
    assert "select boom from t" in result.text and "SELECT c" in result.text, result.text
    assert len(result.warnings) == 1 and "internal formatter error" in result.warnings[0]


@pytest.mark.parametrize("name", ["parse", "parse_one"])
def test_the_wrapper_converts_only_sqlglots_crash(monkeypatch, name):
    parse = getattr(sqlcache, name)
    stub_parser(monkeypatch, "sqlglot")
    with pytest.raises(sqlcache.ParserCrash) as caught:
        parse("select boom", read="postgres")
    assert caught.value.raised is AttributeError
    stub_parser(monkeypatch, "sqlalign")
    with pytest.raises(AttributeError):
        parse("select boom", read="postgres")


@pytest.mark.parametrize("raised", [KeyboardInterrupt, RecursionError, MemoryError])
def test_what_is_not_converted(monkeypatch, raised):
    stub_parser(monkeypatch, "sqlglot", raised.__name__)
    with pytest.raises(raised):
        sqlcache.parse("select boom", read="postgres")


def test_memory_error_is_not_a_decline(monkeypatch):
    stub_parser(monkeypatch, "sqlglot", "MemoryError")
    with pytest.raises(MemoryError):
        format_sql(around("select boom from t;"), "postgres")


def test_sqlglots_own_error_is_still_a_parse_error():
    result = format_sql(around("select from from;"), "postgres")
    assert_neighbours_laid_out(result.text)
    assert "parse error" in result.warnings[0]


@pytest.mark.parametrize("flag, code", [("--stdout", 0), ("--check", 1), ("--diff", 1),
                                        ("--report", 0)])
def test_the_command_line_lays_out_the_rest(monkeypatch, tmp_path, capsys, flag, code):
    stub_parser(monkeypatch, "sqlglot")
    path = tmp_path / "q.sql"
    path.write_text(around("select boom from t;"))
    flags = [flag] if flag != "--report" else [flag, "--stdout"]
    assert main(["--isolated", "--no-cache", *flags, str(path)]) == code
    out = capsys.readouterr()
    assert UPSTREAM.partition(":")[0] in out.out + out.err


# ---- a crash under a house parser rule is this package's ----

BAD_RULES = [lambda args: None, lambda args: 1, lambda args: {}["x"]]


@pytest.mark.parametrize("bad", BAD_RULES, ids=["none", "int", "raises"])
@pytest.mark.parametrize("statement", [
    "select Foo(a) from t",
    "if Foo(a) > 1 select b from u",                          # laid out from a block
    "alter table T add constraint C default Foo(x) for a",    # carried, no `try` around it
])
def test_a_house_rules_bad_value_is_an_internal_error(monkeypatch, bad, statement):
    monkeypatch.setitem(casing._HouseTSQLParser.FUNCTIONS, "FOO", bad)
    result = format_sql(f"select a from t\nGO\n{statement}\nGO\nselect b from u\n", "tsql")
    assert result.text.startswith("SELECT a\nFROM t\n"), result.text
    assert result.text.endswith("SELECT b\nFROM u\n"), result.text
    assert statement in result.text
    assert len(result.warnings) == 1 and "internal formatter error" in result.warnings[0]


@pytest.mark.parametrize("raised", ["TypeError", "AttributeError"])
def test_a_crash_only_the_house_dialect_has_is_not_converted(monkeypatch, raised):
    """The same error, raised inside sqlglot: ours when the stock dialect reads the text."""
    namespace = {"__name__": "sqlglot._stub", "original": Parser._parse}
    exec("def _parse(self, parse_method, raw_tokens, sql=None):\n"
         "    if type(self).__module__.startswith('sqlalign'):\n"
         f"        raise {raised}('stub')\n"
         "    return original(self, parse_method, raw_tokens, sql)\n", namespace)
    monkeypatch.setattr(Parser, "_parse", namespace["_parse"])
    with pytest.raises(Exception) as caught:
        sqlcache.parse("select a", read=casing.parse_dialect("postgres"))
    assert not isinstance(caught.value, sqlcache.ParserCrash)
    assert not sqlcache.raised_by_sqlglot(caught.value)


def crash_the_house_parse(monkeypatch) -> None:
    """Every parse with a house dialect raises `ParserCrash`; the stock ones are untouched."""
    original = sqlcache.parse

    def parse(sql, **options):
        if not isinstance(options.get("read"), str):
            raise sqlcache.ParserCrash(AttributeError)
        return original(sql, **options)

    monkeypatch.setattr(sqlcache, "parse", parse)


def test_the_guards_parse_never_falls_back_to_the_stock_trees(monkeypatch):
    crash_the_house_parse(monkeypatch)
    with pytest.raises(sqlcache.ParserCrash):
        formatter._guard_parse("select a from t", "postgres", [])
    sql = "alter table T add constraint C default 1 for a"
    assert carried.facts_for(sql, "tsql") is not None
    assert not carried._guarded(sql, sql, "tsql", Style(), formatter._guard_parse)


def test_a_statement_whose_guard_parse_crashes_is_declined(monkeypatch):
    original = formatter._guard_parse

    def guard_parse(stmt, dialect, parsed):
        if "boom" in stmt:
            with monkeypatch.context() as patch:
                crash_the_house_parse(patch)
                return original(stmt, dialect, parsed)
        return original(stmt, dialect, parsed)

    monkeypatch.setattr(formatter, "_guard_parse", guard_parse)
    result = format_sql(around("select boom from t;"), "postgres")
    assert_neighbours_laid_out(result.text)
    assert "\nselect boom from t;\n" in result.text
    assert len(result.warnings) == 1 and UPSTREAM in result.warnings[0]


# ---- a statement of a scripting body that crashes the parser is named ----

@pytest.mark.parametrize("tail", [";", "  ;", "; -- why", ";   -- why"])
def test_a_crashed_statement_in_a_body_is_kept_and_named(monkeypatch, tail):
    stub_parser(monkeypatch, "sqlglot")
    sql = ("create procedure p() returns string language sql as $$ begin\n"
           f"select boom from T{tail}\nselect c from d;\nend $$;\n")
    result = format_sql(sql, "snowflake", Style(format_script_bodies=True, keyword_case="upper"))
    assert f"\n  select boom from T{tail}\n" in result.text and "SELECT c" in result.text
    named = " ".join(f"select boom from T{tail}".split())
    assert result.warnings == [
        f"line 2: unsupported construct ({UPSTREAM}), passed through: {named}"]
    assert [(d.kind, d.reason) for d in result.declines] == [
        ("upstream", "sqlglot's parser failed on this statement")]


def test_the_keyword_pass_leaves_a_crashed_body_statement_alone(monkeypatch):
    stub_parser(monkeypatch, "sqlglot")
    sql = ("create procedure p() language plpgsql as $$ BEGIN\n"
           "SELECT boom FROM T;\nEND $$;\n")
    result = format_sql(sql, "postgres", Style(keyword_case="lower"))
    assert "SELECT boom FROM T;" in result.text and result.text.startswith("create procedure")


def test_a_builders_error_in_a_body_keeps_its_name(monkeypatch):
    stub_parser(monkeypatch, "sqlglot", "TypeError")
    sql = ("create procedure p() returns string language sql as $$ begin\n"
           "select boom from T;\nend $$;\n")
    result = format_sql(sql, "snowflake", Style(format_script_bodies=True))
    assert "select boom from T;" in result.text
    assert len(result.warnings) == 1 and "in a body not read" in result.warnings[0]


def test_the_parser_is_called_in_one_module():
    """A call of `sqlglot.parse` or `sqlglot.parse_one` anywhere else would let a crash out."""
    found = []
    for path in Path(sqlalign.__file__).parent.rglob("*.py"):
        if path.name == "sqlcache.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if (isinstance(node, ast.Attribute) and node.attr in ("parse", "parse_one")
                    and isinstance(node.value, ast.Name) and node.value.id == "sqlglot"):
                found.append(f"{path.name}:{node.lineno}")
    assert not found
