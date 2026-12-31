"""#396 (1.8): two inputs that raised an internal formatter error, and their siblings.

1. A Databricks `DECLARE x INT DEFAULT 0;` raised AttributeError: the T-SQL reader of a
   declaration's `AS` took the variable's name from a `@name` and met a plain identifier.
2. A plpgsql `SELECT 1 INTO x, y;` (several targets, no FROM) raised KeyError: sqlglot reads
   the second target as a join onto no table, and the layout looked for the FROM.

Each now formats, or is declined by name with the statement as written. Every case holds the
invariants: no internal error, a fixed point, the words of the input in the order of the input,
the same under every preset and both keyword cases. All SQL is generic.
"""
import pytest

from sqlalign.formatter import Decline, format_sql
from sqlalign.style import PRESETS, preset_style

PRESET_NAMES = sorted(PRESETS)
CASES = ["upper", "lower"]
EVERY_PRESET = [(name, case) for name in PRESET_NAMES for case in CASES]


def words(text: str) -> list[str]:
    """The text cut into words and signs, case folded: what must survive a layout."""
    out, word = [], ""
    for ch in text.lower():
        if ch.isalnum() or ch in "_$@":
            word += ch
            continue
        if word:
            out.append(word)
            word = ""
        if not ch.isspace():
            out.append(ch)
    return out + ([word] if word else [])


KEYWORDS = {"declare", "variable", "or", "replace", "int", "default", "decimal", "string", "as",
            "varchar"}


def cased(sql: str, case: str) -> str:
    """`sql` (written lower case) as the style spells it: its keywords in `case`, its names and
    literals as written."""
    if case == "lower":
        return sql
    out, word = [], ""
    for ch in sql + "\0":
        if ch.isalnum() or ch in "_@":
            word += ch
            continue
        out.append(word.upper() if word in KEYWORDS else word)
        word = ""
        out.append(ch)
    return "".join(out[:-1])


def run(sql: str, dialect: str, name: str = "house", case: str = "upper", **settings):
    """The result, after checking: no internal error, a fixed point, the same words."""
    style = preset_style(name, keyword_case=case, **settings)
    result = format_sql(sql, dialect, style)
    assert not [d for d in result.declines if d.kind == "error"], result.warnings
    assert not [w for w in result.warnings if "internal" in w or "semantics" in w], result.warnings
    assert format_sql(result.text, dialect, style).text == result.text, "not idempotent"
    assert words(result.text) == words(sql), "a word was added, dropped or moved"
    return result


# ---- 1. Databricks DECLARE ------------------------------------------------------------

# sqlglot drops `VARIABLE` and writes `=` for `DEFAULT`, so these keep their words: the
# statement is cased and nothing more, named as a "layout abandoned" decline.
DATABRICKS_ABANDONED = [
    ("declare x int default 0;", "DEFAULT"),
    ("declare variable x int;", "VARIABLE"),
    ("declare variable x int default 0;", "VARIABLE"),
    ("declare or replace variable x int default 0;", "VARIABLE"),
    ("declare a, b int default 0;", "DEFAULT"),
    ("declare x decimal(10,2) default 1.5;", "DEFAULT"),
    ("declare x default 0;", "DEFAULT"),
    ("declare x int default 1+2;", "DEFAULT"),
    ("declare x string default 'a';", "DEFAULT"),
]

# sqlglot keeps every word of these, so the layout runs.
DATABRICKS_LAID_OUT = [
    "declare x int = 0;",
    "declare x = 0;",
    "declare x int;",
    "declare x decimal(10, 2) = 1.5;",
]


@pytest.mark.parametrize("name,case", EVERY_PRESET)
@pytest.mark.parametrize("sql,word", DATABRICKS_ABANDONED)
def test_databricks_declare_with_default_is_kept_and_named(sql, word, name, case):
    result = run(sql, "databricks", name, case)
    assert result.text == cased(sql, case)
    assert result.declines == (
        Decline("layout", f"layout abandoned: {word} would be respelt"),)
    assert len(result.warnings) == 1 and "layout abandoned" in result.warnings[0]


@pytest.mark.parametrize("name,case", EVERY_PRESET)
@pytest.mark.parametrize("sql", DATABRICKS_LAID_OUT)
def test_databricks_declare_without_a_respelling_formats(sql, name, case):
    result = run(sql, "databricks", name, case)
    assert result.text == cased(sql, case)
    assert result.declines == () and result.warnings == []


def test_databricks_declare_with_a_subquery_default_keeps_its_words():
    result = run("declare x int default (select max(a) from t);", "databricks")
    assert result.declines == (Decline("layout", "layout abandoned: DEFAULT would be respelt"),)
    assert result.text.startswith("DECLARE x INT DEFAULT (SELECT ")


@pytest.mark.parametrize("name,case", EVERY_PRESET)
def test_tsql_declare_keeps_its_layout_and_its_as(name, case):
    """The path the Databricks bug shared: T-SQL's `AS` between `@a` and its type is kept."""
    one = run("declare @a as int = 5;", "tsql", name, case)
    assert one.text == cased("declare @a as int = 5;", case)
    assert one.declines == ()
    several = run("declare @a as int, @b int = 2, @c varchar(10) = 'x';", "tsql", name, case)
    if name in ("house", "compact", "river"):          # the others put the commas last
        assert several.text == cased(
            "declare\n    @a as int\n  , @b int = 2\n  , @c varchar(10) = 'x';", case)
    else:
        assert "@a as int" in several.text.lower() and "\n" in several.text
    assert several.declines == ()


@pytest.mark.parametrize("sql", [s for s, _ in DATABRICKS_ABANDONED] + DATABRICKS_LAID_OUT)
def test_snowflake_declare_statement_alone_is_not_an_internal_error(sql):
    """Snowflake reads a lone `DECLARE x ...;` as no statement: declined as a parse error."""
    for name, case in EVERY_PRESET:
        result = run(sql, "snowflake", name, case)
        assert result.declines and result.declines[0].kind != "error"


@pytest.mark.parametrize("sql", [s for s, _ in DATABRICKS_ABANDONED] + DATABRICKS_LAID_OUT)
def test_databricks_declare_inside_a_script_body_is_not_an_internal_error(sql):
    body = f"begin\n{sql}\nselect 1;\nend;"
    for name, case in EVERY_PRESET:
        run(body, "databricks", name, case, format_script_bodies=True)


# ---- 2. plpgsql SELECT ... INTO several targets ---------------------------------------

def proc(statement: str, dialect: str = "postgres") -> str:
    if dialect == "redshift":
        return ("create or replace procedure p() as $$ declare x int; y int; z int; begin "
                + statement + " end $$ language plpgsql;")
    return ("create function f() returns void as $$ declare x int; y int; z int; begin\n"
            + statement + "\nend $$ language plpgsql;")


def do_block(statement: str) -> str:
    return "do $$ declare x int; y int; z int; begin " + statement + " end $$;"


# Every one is laid out: the targets and the words come out as written.
INTO_LAID_OUT = [
    "select 1 into x;",
    "select 1 into x, y;",
    "select 1 into x, y, z;",
    "select a into x from t;",
    "select a, b into x, y from t;",
    "select a, b, c into x, y, z from t where a > 1;",
    "select 1 into strict x;",
    "select 1 into strict x, y;",
    "select a, b into strict x, y from t;",
    "select into x, y a, b from t;",
    "select 1 into x, y union select 2;",
    "select a into x, y from t union all select 2 from u;",
]
# A comment between the words: the statement stays as written, named.
INTO_COMMENTED = [
    "select 1 /* c */ into x, y;",
    "select 1 into /* c */ x, y;",
    "select /* c */ 1 into x, y;",
]


@pytest.mark.parametrize("name,case", EVERY_PRESET)
@pytest.mark.parametrize("statement", INTO_LAID_OUT)
@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
def test_select_into_targets_are_laid_out(statement, dialect, name, case):
    result = run(proc(statement, dialect), dialect, name, case)
    assert result.declines == () and result.warnings == [], result.warnings
    assert_read(result.text, case)


def assert_read(text: str, case: str) -> None:
    """The statement was read, not handed back untouched: its keywords took the case."""
    body = text.split("BEGIN" if case == "upper" else "begin", 1)[1]
    body = body.rsplit("END" if case == "upper" else "end", 1)[0]
    if case == "upper":
        assert "SELECT" in body and "select" not in body, body
    else:
        assert "select" in body and "SELECT" not in body, body


@pytest.mark.parametrize("name,case", EVERY_PRESET)
@pytest.mark.parametrize("statement", INTO_LAID_OUT)
def test_select_into_targets_in_a_do_body_are_laid_out(statement, name, case):
    result = run(do_block(statement), "postgres", name, case, format_script_bodies=True)
    assert result.declines == () and result.warnings == [], result.warnings
    assert_read(result.text, case)
    assert result.text.startswith("DO $$\n" if case == "upper" else "do $$\n")


@pytest.mark.parametrize("statement", INTO_LAID_OUT)
def test_select_into_targets_in_a_do_body_are_untouched_when_the_setting_is_off(statement):
    sql = do_block(statement)
    assert run(sql, "postgres").text == sql


@pytest.mark.parametrize("name,case", EVERY_PRESET)
@pytest.mark.parametrize("statement", INTO_COMMENTED)
@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
def test_select_into_with_a_comment_is_kept_and_named(statement, dialect, name, case):
    sql = proc(statement, dialect)
    result = run(sql, dialect, name, case)
    assert result.declines == (
        Decline("unsupported", "comment inside a plpgsql statement"),)
    assert statement in result.text, "the commented statement changed"


@pytest.mark.parametrize("name,case", EVERY_PRESET)
@pytest.mark.parametrize("body_indent", [0, 2])
def test_select_into_keeps_the_1_7_look_when_body_indent_is_set(body_indent, name, case):
    """`body_indent` set: the statement is cased where it stands, as every other is."""
    result = run(proc("select 1 into x, y;"), "postgres", name, case, body_indent=body_indent)
    assert result.declines == () and result.warnings == []
    want = "SELECT 1 INTO x, y;" if case == "upper" else "select 1 into x, y;"
    assert want in result.text


def test_two_targets_without_from_house_layout():
    out = run(proc("select 1 into x, y;"), "postgres").text
    assert out == (
        "CREATE FUNCTION f()\nRETURNS void\nAS $$\nDECLARE\n  x INT;\n  y INT;\n  z INT;\n"
        "BEGIN\n  SELECT 1 INTO x, y;\nEND\n$$\nLANGUAGE plpgsql;")


def test_two_targets_with_from_house_layout():
    out = run(proc("select a, b into x, y from t where a > 1;"), "postgres").text
    assert out == (
        "CREATE FUNCTION f()\nRETURNS void\nAS $$\nDECLARE\n  x INT;\n  y INT;\n  z INT;\n"
        "BEGIN\n  SELECT a\n       , b INTO x, y\n  FROM t\n  WHERE a > 1;\nEND\n$$\n"
        "LANGUAGE plpgsql;")


def test_strict_targets_keep_their_order_and_the_word_strict():
    out = run(proc("select 1 into strict x, y;"), "postgres", case="lower").text
    assert "select 1 into strict x, y;" in out
    out = run(proc("select 1 into strict z, x, y;"), "postgres").text
    assert "SELECT 1 INTO STRICT z, x, y;" in out


def test_targets_come_out_in_the_order_written():
    out = run(proc("select a, b, c into z, x, y from t;"), "postgres").text
    assert "BEGIN\n  SELECT a\n       , b\n       , c INTO z, x, y\n  FROM t;\nEND" in out


def test_a_union_after_several_targets_is_laid_out_under_the_house_style():
    out = run(proc("select 1 into x, y union select 2;"), "postgres").text
    assert "BEGIN\n  SELECT 1 INTO x, y\n\n  UNION\n\n  SELECT 2;\nEND" in out


def test_several_targets_alone_are_declined_by_name_at_top_level():
    """Outside a body `INTO x, y` is not SQL the engine models: the kind of decline is named."""
    sql = "select 1 into x, y;"
    for name, case in EVERY_PRESET:
        result = run(sql, "postgres", name, case)
        assert result.text == sql
        assert result.declines == (Decline("unsupported", "SELECT INTO with several targets"),)
        assert "SELECT INTO with several targets" in result.warnings[0]


# ---- review of the first version: nothing is silent -----------------------------------

UNREAD = "SELECT in a body not read: INTO target or clause"
INTO_UNREAD = [
    "select distinct a as b into arr[1], y;",
    "select a as b into arr[1], y;",
    "select 1 into x, y limit all;",    # the newest sqlglot reads it: see the test below
]
READ_BY_NEWER_SQLGLOT = {"select 1 into x, y limit all;"}


@pytest.mark.parametrize("name,case", EVERY_PRESET)
@pytest.mark.parametrize("statement", INTO_UNREAD)
@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
def test_a_select_the_reader_cannot_place_is_declined_by_name_never_silent(
        statement, dialect, name, case):
    result = run(proc(statement, dialect), dialect, name, case)
    if statement in READ_BY_NEWER_SQLGLOT and result.declines == ():
        # A newer sqlglot parses it: laid out, every word kept in order (`run` checked), and
        # nothing said, which is right because nothing was left unread.
        assert result.warnings == []
        assert statement not in result.text, "neither declined nor laid out"
        return
    assert result.declines == (Decline("unsupported", UNREAD),)
    assert len(result.warnings) == 1 and UNREAD in result.warnings[0]
    assert statement in result.text, "the statement changed"


@pytest.mark.parametrize("name,case", EVERY_PRESET)
@pytest.mark.parametrize("body_indent", [None, 0])
def test_array_element_targets_without_from_are_laid_out(body_indent, name, case):
    """Declined by name on main; formatted now, as `... INTO arr[1], y FROM t` already was."""
    extra = {} if body_indent is None else {"body_indent": body_indent}
    result = run(proc("select 1, 2 into arr[1], arr[2];"), "postgres", name, case, **extra)
    assert result.declines == () and result.warnings == []
    assert_read(result.text, case)
    if name == "house" and case == "upper" and body_indent is None:
        assert "BEGIN\n  SELECT 1, 2 INTO arr[1], arr[2];\nEND" in result.text


SNOWFLAKE = ("create procedure p() returns int language sql as $$ begin\n{}\nreturn 1;\n"
             "end $$;")


@pytest.mark.parametrize("name,case", EVERY_PRESET)
@pytest.mark.parametrize("statement", ["select 1, 2 into :x, :y;",
                                       "select a, b into :x, :y from t;", "select 1 into :x;"])
def test_snowflake_bind_targets_are_laid_out(statement, name, case):
    result = run(SNOWFLAKE.format(statement), "snowflake", name, case, format_script_bodies=True)
    assert result.declines == () and result.warnings == [], result.warnings
    assert_read(result.text, case)
    assert ":x" in result.text


def test_snowflake_bind_targets_house_layout():
    out = run(SNOWFLAKE.format("select 1, 2 into :x, :y;"), "snowflake",
              format_script_bodies=True).text
    assert "BEGIN\n  SELECT 1\n       , 2 INTO :x, :y;\n  RETURN 1;\nEND" in out


@pytest.mark.parametrize("sql", [
    "select 1 cross join t;",
    "select 1 join t on true;",
    "create view v as select 1 cross join t;",
    "select 1 where exists (select 1 join u on true);",
])
def test_a_join_with_no_from_and_no_into_is_named_for_what_it_is(sql):
    result = run(sql, "postgres")
    assert result.text == sql
    assert result.declines == (Decline("unsupported", "JOIN with no FROM"),)


# ---- review of the second version: no input loses layout it had on main ----------------

CASES4 = ["upper", "lower", "preserve", "capitalize"]
BIND_BODIES = ["n := 1; select a, b into :x, :y from t; update t set a = 2 where b = 3;",
               "select 1, 2 into :x, :y; update t set a = 2 where b = 3;",
               "select a into : x from t; update t set a = 2 where b = 3;",
               "select a into : x; update t set a = 2 where b = 3;",
               "select a, b into : x, : y from t; update t set a = 2 where b = 3;"]


def wrapped(dialect: str, body: str) -> str:
    return {
        "postgres": "create function f() returns void as $$ begin\n" + body + "\nend $$ "
                    "language plpgsql;",
        "redshift": "create or replace procedure p() as $$ begin\n" + body + "\nend $$ "
                    "language plpgsql;",
        "snowflake": "create procedure p() returns int language sql as $$ begin\n" + body
                     + "\nreturn 1;\nend $$;",
        "databricks": "create procedure p() language sql as begin\n" + body + "\nend;",
    }[dialect]


@pytest.mark.parametrize("name", ["house"])      # the presets fail alike: house is enough
@pytest.mark.parametrize("case", CASES4)
@pytest.mark.parametrize("body_indent", [None, 0])
@pytest.mark.parametrize("dialect", ["postgres", "redshift", "snowflake", "databricks"])
@pytest.mark.parametrize("body", BIND_BODIES)
def test_a_bind_target_does_not_cost_the_other_statements_their_layout(
        body, dialect, body_indent, case, name):
    if dialect == "snowflake" and case == "preserve":
        pytest.skip("Snowflake body under preserve: upper and lower layouts differ on main too")
    extra = {"format_script_bodies": True}
    if body_indent is not None:
        extra["body_indent"] = body_indent
    style = preset_style(name, keyword_case=case, **extra)
    result = format_sql(wrapped(dialect, body), dialect, style)
    assert not [d for d in result.declines if d.kind in ("safety", "error", "upstream")], (
        result.warnings)
    assert "update t\n" in result.text.lower(), result.text
    assert format_sql(result.text, dialect, style).text == result.text, "not idempotent"


def test_the_report_adds_up_with_two_unread_selects_in_a_body():
    sql = proc("select a as b into arr[1], y; select b as c into arr[2], y; "
               "update t set a = 2; n := 1;")
    result = format_sql(sql, "postgres", preset_style("house"))
    assert len(result.declines) == 2
    assert result.statements == len(result.outcomes) + len(result.declines)


def test_a_select_opened_by_a_bracket_is_still_named_when_unread():
    result = run(proc("select(a) as b into arr[1], y from t;"), "postgres")
    assert result.declines == (Decline("unsupported", UNREAD),)


@pytest.mark.parametrize("dialect", ["postgres", "snowflake"])
def test_the_bind_space_exemption_reads_colons_by_token(dialect):
    """`: x` and `:x` compare equal; a colon inside a quoted name or a comment does not."""
    from sqlalign import plpgsql

    def skeleton(sql):
        return [text for kind, text in plpgsql.compare_pieces(sql, dialect) if kind == "skeleton"]

    assert skeleton("select a into : x;") == skeleton("select a into :x;")
    assert skeleton('select a into "p: q";') != skeleton('select a into "p:q";')
    assert skeleton("select a, b into :x /* p: q */, :y;") != skeleton(
        "select a, b into :x /* p:q */, :y;")
