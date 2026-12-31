"""#421 (1.8): under `keyword_case = "lower"` an argument with no name kept its type in upper
case (`F(INT)`), and `GRANT INSERT ON INSERT` kept the privilege as the table is spelled."""
import pytest
from test_internal_errors_396 import words

from sqlalign import formatter, tokenguard
from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, preset_style

CASES = ["upper", "lower", "capitalize", "preserve"]
EVERY = [(name, case) for name in sorted(PRESETS) for case in CASES]
BODY = " returns void as $$ begin null; end $$ language plpgsql;"


def run(sql: str, dialect: str = "postgres", name: str = "house", case: str = "lower",
        identifier_case: str = "preserve"):
    style = preset_style(name, keyword_case=case, identifier_case=identifier_case)
    result = format_sql(sql, dialect, style)
    assert not result.declines, result.warnings
    assert format_sql(result.text, dialect, style).text == result.text, "not idempotent"
    assert words(result.text) == words(sql), "a word was added, dropped or moved"
    return " ".join(result.text.split())


TYPES = ["INT", "INTEGER", "INT4", "BOOLEAN", "UUID", "MONEY", "BYTEA", "TIMESTAMPTZ",
         "INTERVAL", "DOUBLE PRECISION", "CHARACTER VARYING", "OUT INT", "IN INT",
         "INOUT TEXT", "VARIADIC INT[]", "SETOF INT"]


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
@pytest.mark.parametrize("written", TYPES)
def test_unnamed_argument(written, dialect):
    # Redshift has no plpgsql function, and no `SETOF`. Its header prints an unnamed `INT4` or
    # `INTEGER` another way, so the statement is declined, as it was.
    if dialect == "redshift" and (written.startswith("SETOF") or written in ("INT4", "INTEGER")):
        pytest.skip("declined before this change")
    body = BODY if dialect == "postgres" else (
        " returns int stable as $$ select 1 $$ language sql;")
    text = run(f"CREATE FUNCTION F({written}){body}", dialect)
    mode, _, rest = written.partition(" ")
    expected = f"{mode} {rest.lower()}" if mode in ("OUT", "IN", "INOUT", "VARIADIC", "SETOF") \
        else written.lower()
    assert f"F({expected})" in text


@pytest.mark.parametrize("sql, expected", [
    ("CREATE PROCEDURE P(INT, OUT TEXT) AS $$ begin null; end $$ LANGUAGE plpgsql;",
     "P(int, OUT text)"),
    ("CREATE FUNCTION F(INT DEFAULT 1)" + BODY, "F(int default 1)"),
    ("CREATE FUNCTION F(INT) RETURNS INT AS $$ select 1 $$ LANGUAGE sql;",
     "F(int) returns int"),
    ("COMMENT ON FUNCTION F(INT, TEXT) IS 'x';", "F(int, text)"),
    ("GRANT EXECUTE ON FUNCTION F(INT, TEXT) TO U;", "F(int, text) to U"),
    ("REVOKE ALL ON FUNCTION F(INT) FROM U;", "F(int) from U"),
    ("GRANT INSERT ON INSERT TO u;", "grant insert on INSERT to u;"),
    ("GRANT UPDATE, DELETE ON TABLE UPDATE, DELETE TO UPDATE;",
     "grant update, delete on table UPDATE, DELETE to UPDATE;"),
    ("GRANT INSERT ON s.INSERT TO INSERT WITH GRANT OPTION;",
     "grant insert on s.INSERT to INSERT with grant option;"),
    ("GRANT SELECT ON TABLE select TO u;", "grant select on table select to u;"),
])
def test_by_position(sql, expected):
    assert expected in run(sql)


@pytest.mark.parametrize("name, case", EVERY)
@pytest.mark.parametrize("identifier_case", ["preserve", "lower"])
@pytest.mark.parametrize("sql", [
    "CREATE FUNCTION F(Int, Double Precision, My_Type, Text Default 1)" + BODY,
    "Grant Insert On Insert To u;",
    "Grant Execute On Function F(Int, Text) To U;",
])
def test_every_preset_and_case(sql, name, case, identifier_case):
    run(sql, name=name, case=case, identifier_case=identifier_case)


@pytest.mark.parametrize("written, kept", [
    ("date date", "F(date date)"), ("Date date", "F(Date date)"), ("Int INT", "F(Int int)"),
    ("My_Type", "F(My_Type)"), ("Text TEXT", "F(Text text)")])
def test_a_name_keeps_its_case(written, kept):
    assert kept in run(f"CREATE FUNCTION F({written}){BODY}")


UNNAMED = [
    "CREATE FUNCTION F(INT) RETURNS INT AS $$ SELECT 1 $$ LANGUAGE sql;",
    "COMMENT ON FUNCTION F(INT) IS 'x';",
    "GRANT EXECUTE ON FUNCTION F(INT) TO U;",
]
TYPE_CASES = ["keyword", "upper", "lower", "capitalize", "preserve"]


def typed(sql: str, case: str, type_case: str, identifier_case: str = "preserve") -> str:
    style = preset_style("house", keyword_case=case, type_case=type_case,
                         identifier_case=identifier_case)
    result = format_sql(sql, "postgres", style)
    assert not result.declines, result.warnings
    assert format_sql(result.text, "postgres", style).text == result.text, "not idempotent"
    return " ".join(result.text.split())


def cased(written: str, case: str, type_case: str) -> str:
    """`written`, a type, as the two settings write it."""
    choice = case if type_case == "keyword" else type_case
    return {"upper": written.upper(), "lower": written.lower(),
            "capitalize": written.capitalize(), "preserve": written}[choice]


@pytest.mark.parametrize("sql", UNNAMED)
@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("type_case", TYPE_CASES)
def test_an_unnamed_type_follows_type_case(sql, case, type_case):
    written = "Int" if not (case == "upper" and type_case in ("keyword", "upper")) else "INT"
    text = typed(sql.replace("(INT)", f"({written})"), case, type_case)
    assert f"({cased(written, case, type_case)})" in text
    named = typed(f"CREATE FUNCTION F(x {written}) RETURNS INT AS $$ SELECT 1 $$ LANGUAGE sql;",
                  case, type_case)
    assert f"(x {cased(written, case, type_case)})" in named


@pytest.mark.parametrize("sql", UNNAMED)
@pytest.mark.parametrize("case", ["capitalize", "preserve"])
@pytest.mark.parametrize("written", ["int", "Int, int, INT", "double precision", "boolean"])
@pytest.mark.parametrize("identifier_case", ["preserve", "lower"])
def test_an_unnamed_type_of_a_value_set_from_the_output(sql, case, written, identifier_case):
    """Whatever case it is written in: `capitalize` capitalizes it, `preserve` keeps it."""
    text = typed(sql.replace("(INT)", f"({written})"), case, "keyword", identifier_case)
    expected = written.title() if case == "capitalize" else written
    assert f"({expected})" in text


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("type_case", TYPE_CASES)
def test_identifier_case_and_an_unnamed_type(case, type_case):
    """An unnamed type is cased as `type_case` says, under upper case keywords too, and is
    not folded as a name."""
    text = typed(f"CREATE FUNCTION F(Int, My_Type){BODY}", case, type_case, "lower")
    assert f"f({cased('Int', case, type_case)}, " in text
    assert ("my_type)" in text)


@pytest.mark.parametrize("type_case", ["preserve", "capitalize"])
def test_guard_refuses_an_unnamed_type_folded_as_a_name(type_case, monkeypatch):
    """Where `type_case` cases an unnamed type, `identifier_case` may not."""
    sql = f"CREATE FUNCTION F(Int){BODY}"
    style = preset_style("house", keyword_case="lower", type_case=type_case,
                         identifier_case="lower")
    monkeypatch.setattr(formatter, "named_case",
                        lambda stmt, text, *args: text.replace("Int", "int"))
    result = format_sql(sql, "postgres", style)
    assert result.declines and "(Int)" in result.text


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("written", ["Object", "Map", "Number", "String", "Variant"])
def test_a_word_sqlglot_reads_as_a_type_is_cased_as_a_named_argument_s_is(written, case):
    style = preset_style("house", keyword_case=case)
    for argument in (written, f"x {written}"):
        sql = f"CREATE FUNCTION F({argument}){BODY}"
        expected = cased(written, case, "keyword")
        assert f"{expected})" in format_sql(sql, "postgres", style).text


@pytest.mark.parametrize("dialect", ["snowflake", "databricks", "tsql"])
def test_a_bare_parameter_is_no_type_elsewhere(dialect):
    assert "F(INT)" in run("COMMENT ON FUNCTION F(INT) IS 'x';", dialect)


# Fault injection: output that recases a name is refused by the token guard.
@pytest.mark.parametrize("sql, name", [
    ("GRANT INSERT ON INSERT TO u;", "INSERT"),
    ("CREATE FUNCTION F(Date date)" + BODY, "Date"),
    ("CREATE FUNCTION F(My_Type)" + BODY, "My_Type"),
])
def test_guard_refuses_a_recased_name(sql, name, monkeypatch):
    real = tokenguard.case_keywords

    def faulty(*args):
        out = real(*args)
        at = out.rindex(name)
        return out[:at] + name.swapcase() + out[at + len(name):]

    monkeypatch.setattr(tokenguard, "case_keywords", faulty)
    result = format_sql(sql, "postgres", preset_style("house", keyword_case="lower"))
    assert result.declines and result.text.strip() == sql


def test_only_the_unnamed_types_are_cased_after_the_layout():
    """A table called `uuid` shields its column's type too, as before."""
    result = format_sql("alter table uuid alter column c type uuid;", "postgres",
                        preset_style("house", keyword_case="capitalize"))
    assert result.text == "Alter Table uuid Alter Column c Type uuid;"
