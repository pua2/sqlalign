"""#338 (1.8): `format_script_bodies` lays out Snowflake Scripting, Databricks SQL scripting
and Postgres `DO $$` bodies the way a plpgsql `$$` body is laid out.

Off (the default) every one of them comes back as 1.7 gave it: the `test_off_*` tests pin
what main gave (a pass-through, named, for Snowflake; the statements cut at each `;` for
Databricks). On, each is laid out, in upper and in lower case, and the output is a fixed
point. A body the reader does not model, or a language that is not SQL, stays as written.
"""
import dataclasses
import json
import re
import subprocess
import sys
import time

import pytest
from conftest import DIALECTS, FIXTURES, SAMPLES

from sqlalign import scripting
from sqlalign.formatter import format_sql
from sqlalign.splitter import compound_statements, split_statements
from sqlalign.style import HOUSE, Style

ON = {"format_script_bodies": True}


def run(sql: str, dialect: str, **settings):
    return format_sql(sql, dialect, Style(**settings))


def fmt(sql: str, dialect: str, **settings) -> str:
    result = run(sql, dialect, **{**ON, **settings})
    assert result.warnings == [], result.warnings
    return result.text


DO = ("postgres", "DO $$\nDECLARE r INT;\nBEGIN\nselect a,b from t where c=1;\nIF r > 1 THEN\n"
      "raise notice 'x';\nEND IF;\nEND\n$$;\n")
DO_LANGUAGE = ("postgres", "do language plpgsql $body$ begin perform 1; end $body$;\n")
EXECUTE = ("snowflake", "execute immediate $$\ndeclare n int default 5;\nbegin\n"
           "for i in 1 to n do\ninsert into t values (:i);\nend for;\nwhile (n > 0) do\n"
           "n := n - 1;\nend while;\nreturn n;\nend;\n$$;\n")
PROC = ("snowflake", "create or replace procedure p(x int) returns int language sql as $$\n"
        "begin\nif (x > 1) then\ninsert into t values (1);\nelseif (x = 0) then\nlet y := 2;\n"
        "else\nreturn 3;\nend if;\nreturn x;\nexception\n"
        "when statement_error then return 0;\nend;\n$$;\n")
BLOCK = ("databricks", "BEGIN\nDECLARE x INT DEFAULT 0;\nSET x = 1;\nselect a,b from t where c=1;\n"
         "IF x > 0 THEN\nselect 2;\nELSEIF x < 0 THEN\nSET VAR x = 3;\nEND IF;\nWHILE x < 10 DO\n"
         "SET x = x + 1;\nEND WHILE;\nEND;\n")
PROCEDURE = ("databricks", "CREATE PROCEDURE p(x INT) LANGUAGE SQL AS BEGIN\n"
             "select a,b from t where c=1;\nEND;\n")
CASES = {"DO": DO, "DO language": DO_LANGUAGE, "EXECUTE IMMEDIATE": EXECUTE,
         "Snowflake procedure": PROC, "Databricks block": BLOCK,
         "Databricks procedure": PROCEDURE}

UPPER = {
    "DO": """DO $$
DECLARE
  r INT;
BEGIN
  SELECT a
       , b
  FROM t
  WHERE c = 1;
  IF r > 1 THEN
    RAISE NOTICE 'x';
  END IF;
END
$$;
""",
    "DO language": """DO LANGUAGE plpgsql $body$
BEGIN
  PERFORM 1;
END
$body$;
""",
    "EXECUTE IMMEDIATE": """EXECUTE IMMEDIATE $$
DECLARE
  n INT DEFAULT 5;
BEGIN
  FOR i IN 1 TO n DO
    INSERT INTO t
    VALUES (:i);
  END FOR;
  WHILE (n > 0) DO
    n := n - 1;
  END WHILE;
  RETURN n;
END;
$$;
""",
    "Snowflake procedure": """CREATE OR REPLACE PROCEDURE p(x INT) RETURNS INT LANGUAGE SQL AS $$
BEGIN
  IF (x > 1) THEN
    INSERT INTO t
    VALUES (1);
  ELSEIF (x = 0) THEN
    LET y := 2;
  ELSE
    RETURN 3;
  END IF;
  RETURN x;
EXCEPTION
  WHEN statement_error THEN
    RETURN 0;
END;
$$;
""",
    "Databricks block": """BEGIN
  DECLARE x INT DEFAULT 0;
  SET x = 1;
  SELECT a
       , b
  FROM t
  WHERE c = 1;
  IF x > 0 THEN
    SELECT 2;
  ELSEIF x < 0 THEN
    SET VAR x = 3;
  END IF;
  WHILE x < 10 DO
    SET x = x + 1;
  END WHILE;
END;
""",
    "Databricks procedure": """CREATE PROCEDURE p(x INT) LANGUAGE SQL AS
BEGIN
  SELECT a
       , b
  FROM t
  WHERE c = 1;
END;
""",
}


# ---- the setting ----------------------------------------------------------------------

def test_the_default_is_off():
    assert HOUSE.format_script_bodies is False
    assert Style().format_script_bodies is False


@pytest.mark.parametrize("value", ["yes", 1, None])
def test_the_setting_must_be_a_bool(value):
    with pytest.raises(ValueError, match="format_script_bodies"):
        Style(format_script_bodies=value)


# ---- off: as 1.7 had it ---------------------------------------------------------------

def test_off_a_snowflake_procedure_passes_through_named():
    dialect, sql = PROC
    result = run(sql, dialect)
    assert result.text == sql
    assert "unsupported construct (CREATE PROCEDURE)" in result.warnings[0]


def test_off_a_snowflake_execute_immediate_passes_through_named():
    dialect, sql = EXECUTE
    result = run(sql, dialect)
    assert result.text == sql
    assert "unsupported construct (EXECUTE)" in result.warnings[0]


def test_off_a_do_block_is_left_as_written():
    dialect, sql = DO
    result = run(sql, dialect)
    assert result.text == sql and result.warnings == []


def test_off_a_databricks_block_has_its_statements_cut_at_every_semicolon():
    """The 1.7 look: each statement inside the block is its own statement, laid out at
    column 0 with the block's own lines left behind. It is what the setting replaces."""
    dialect, sql = BLOCK
    text = run(sql, dialect).text
    assert "\nDECLARE x INT DEFAULT 0;\n" in text
    assert "\nSELECT a\n     , b\nFROM t\nWHERE c = 1;\n" in text
    assert "\n  SELECT" not in text


# ---- on: laid out ---------------------------------------------------------------------

@pytest.mark.parametrize("name", CASES)
def test_on_each_construct_is_laid_out(name):
    dialect, sql = CASES[name]
    assert fmt(sql, dialect) == UPPER[name]


@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize("case", ["upper", "lower", "preserve", "capitalize"])
def test_on_the_output_is_a_fixed_point_in_every_keyword_case(name, case):
    dialect, sql = CASES[name]
    once = fmt(sql, dialect, keyword_case=case)
    assert fmt(once, dialect, keyword_case=case) == once


@pytest.mark.parametrize("name", CASES)
def test_on_lower_case_is_the_upper_layout_in_lower_case(name):
    dialect, sql = CASES[name]
    lower = fmt(sql, dialect, keyword_case="lower")
    # The words that are not keywords keep the case they were written in (`LANGUAGE sql`,
    # a name), so it is the layout, not the letters, that has to agree.
    assert lower.lower() == fmt(sql, dialect).lower()
    assert "BEGIN" not in lower and "SELECT" not in lower


@pytest.mark.parametrize("name", CASES)
def test_on_no_word_is_added_dropped_or_respelt(name):
    dialect, sql = CASES[name]
    words = re.compile(r"[\w$:.]+|[^\s\w]")
    assert ([w.lower() for w in words.findall(fmt(sql, dialect))]
            == [w.lower() for w in words.findall(sql)])


@pytest.mark.parametrize("name", ["DO", "Snowflake procedure", "Databricks block"])
def test_on_body_indent_and_the_blank_line_setting_apply(name):
    dialect, sql = CASES[name]
    text = fmt(sql, dialect, indent_width=4, body_blank_lines=1)
    assert "\n    " in text and "\n  SELECT" not in text
    assert "\n\n" in text
    assert fmt(text, dialect, indent_width=4, body_blank_lines=1) == text


def test_on_body_indent_zero_is_flush():
    dialect, sql = PROC
    text = fmt(sql, dialect, body_indent=0)
    assert "\nIF (x > 1) THEN\n" in text


def test_on_a_semicolon_on_its_own_row_follows_semicolon_placement():
    dialect, sql = DO
    assert fmt(sql, dialect, semicolon_placement="own_line").endswith("$$\n;\n")


def test_on_a_comment_in_the_body_stays():
    dialect = "snowflake"
    sql = ("EXECUTE IMMEDIATE $$\nBEGIN\n  -- first\n  select 1; -- one\n  /* second */\n"
           "  select 2;\nEND;\n$$;\n")
    text = fmt(sql, dialect)
    assert text.count("--") == 2 and "/* second */" in text


# ---- declines: left as written ---------------------------------------------------------

DECLINED = [
    pytest.param("postgres", "DO LANGUAGE plpython3u $$ x = 1 $$;\n", id="DO in another language"),
    pytest.param("postgres", "DO $$ BEGIN select 1; END $$ LANGUAGE plpgsql LANGUAGE plpgsql;\n",
                 id="DO naming the language twice"),
    pytest.param("snowflake", "EXECUTE IMMEDIATE $$ select 1 $$;\n", id="one statement, no block"),
    pytest.param("snowflake", "EXECUTE IMMEDIATE $$ begin select 1; end; $$ USING (a);\n",
                 id="EXECUTE IMMEDIATE with USING"),
    pytest.param("snowflake", "CREATE PROCEDURE p() RETURNS STRING LANGUAGE JAVASCRIPT AS $$ "
                 "begin; $$;\n", id="a JavaScript body"),
    pytest.param("snowflake", "CREATE FUNCTION f() RETURNS INT AS $$ begin $$;\n",
                 id="a function is not scripting"),
    pytest.param("databricks", "lbl: BEGIN\nselect 3;\nEND lbl;\n", id="a labelled block"),
    pytest.param("databricks", "BEGIN\nDECLARE EXIT HANDLER FOR SQLEXCEPTION BEGIN select 1; "
                 "END;\nselect 2;\nEND;\n", id="a handler"),
    pytest.param("snowflake", "EXECUTE IMMEDIATE $$\nBEGIN\n  REPEAT x := x + 1; UNTIL (x > 3) "
                 "END REPEAT;\nEND;\n$$;\n", id="REPEAT"),
]


@pytest.mark.parametrize(("dialect", "sql"), DECLINED)
def test_what_the_reader_does_not_model_is_never_rewritten(dialect, sql):
    """As off leaves it, or as written: a Databricks block the reader declines is joined
    whole, so it is written as it was, where off laid out each statement in it at column 0."""
    on = run(sql, dialect, **ON).text
    assert on in (run(sql, dialect).text, sql)
    if dialect != "databricks":
        assert on == run(sql, dialect).text


@pytest.mark.parametrize(("dialect", "sql"), [DECLINED[-2].values, DECLINED[-1].values])
def test_a_body_that_declines_is_named_and_written_as_it_was(dialect, sql):
    result = run(sql, dialect, **ON)
    assert result.text == sql
    assert result.warnings and any(d.kind == "unsupported" for d in result.declines)


def test_a_cursor_declaration_is_cased_in_a_body_that_is_laid_out():
    sql = ("EXECUTE IMMEDIATE $$\nDECLARE\n  c1 CURSOR FOR select a from t;\nBEGIN\n  OPEN c1;\n"
           "END;\n$$;\n")
    text = fmt(sql, "snowflake")
    assert "  c1 CURSOR FOR SELECT a FROM t;\n" in text and "\n  OPEN c1;\n" in text


@pytest.mark.parametrize("name", ["DO", "EXECUTE IMMEDIATE", "Snowflake procedure"])
def test_no_format_bodies_still_keeps_a_dollar_body_as_written(name):
    dialect, sql = CASES[name]
    kept = run(sql, dialect, **ON, format_dollar_bodies=False)
    assert kept.text == run(sql, dialect, format_dollar_bodies=False).text


# ---- both ways in every dialect --------------------------------------------------------

@pytest.mark.parametrize("sid", SAMPLES)
def test_the_setting_changes_no_golden(sid):
    """No golden holds a scripting body, so on and off agree on every one of them, in
    its own dialect and in the other four."""
    source = (FIXTURES / "input" / f"{sid}.sql").read_text()
    dialect = DIALECTS.get(sid, "postgres")
    assert run(source, dialect, **ON).text == run(source, dialect).text


@pytest.mark.parametrize("dialect", ["postgres", "redshift", "snowflake", "databricks", "tsql"])
@pytest.mark.parametrize("name", CASES)
def test_every_construct_in_every_dialect_never_breaks(dialect, name):
    """A construct written in a dialect that has no such thing is what it ever was; in
    the dialect that has it, on is laid out and off is not. Never an error, never a
    changed word."""
    home, sql = CASES[name]
    on, off = run(sql, dialect, **ON), run(sql, dialect)
    if dialect != home:
        assert (on.text, on.warnings) == (off.text, off.warnings)
    else:
        assert on.text != off.text
        assert not any("sqlalign bug" in w or "internal" in w for w in on.warnings), on.warnings
    assert [w.lower() for w in re.findall(r"\w+", on.text)] == [
        w.lower() for w in re.findall(r"\w+", sql)]


@pytest.mark.parametrize("dialect", ["redshift", "tsql"])
def test_a_dialect_with_no_such_construct_is_unchanged(dialect):
    sql = "DO $$ BEGIN select 1; END $$;\nBEGIN\nselect 1;\nEND;\n"
    assert run(sql, dialect, **ON).text == run(sql, dialect).text


# ---- the Databricks compound statement is cut whole ----------------------------------

def test_compound_statements_join_a_block_and_a_procedure():
    parts = split_statements(BLOCK[1] + PROCEDURE[1] + "select 1;\n", "databricks")
    whole = compound_statements(parts, "databricks")
    assert len(whole) == 3
    assert whole[0].startswith("BEGIN") and whole[0].rstrip().endswith("END;")
    assert whole[1].lstrip().startswith("CREATE PROCEDURE") and whole[2].strip() == "select 1;"


def test_a_case_end_and_an_end_if_do_not_close_the_block():
    sql = ("BEGIN\n  CASE x WHEN 1 THEN select 1; END CASE;\n  SET y = CASE WHEN a THEN 1 END;\n"
           "  IF a THEN select 2; END IF;\nEND;\nselect 3;\n")
    whole = compound_statements(split_statements(sql, "databricks"), "databricks")
    assert len(whole) == 2 and whole[0].rstrip().endswith("END;")


def test_a_block_that_never_closes_is_left_as_it_was_cut():
    parts = split_statements("BEGIN\nselect 1;\nselect 2;\n", "databricks")
    assert compound_statements(parts, "databricks") == parts


def test_the_splitter_joins_nothing_unless_asked():
    from sqlalign.splitter import script_statements
    sql = BLOCK[1]
    assert script_statements(sql, "databricks") == split_statements(sql, "databricks")
    assert len(script_statements(sql, "databricks", True)) == 1


# ---- the safety net ------------------------------------------------------------------

def test_a_laid_out_body_that_changed_a_word_is_refused(monkeypatch):
    """The guard, not the layout, is what turns a changed word into a pass-through: with
    the layout rigged to change `total` to `totals`, the statement comes back as written."""
    sql = EXECUTE[1]
    real = scripting.laid_out

    def rigged(stmt, dialect, style, line):
        text, report = real(stmt, dialect, style, line)
        return text.replace("RETURN n", "RETURN nn"), report

    monkeypatch.setattr(scripting, "laid_out", rigged)
    result = run(sql, "snowflake", **ON)
    assert result.text == sql
    assert any(d.kind == "unsupported" and "token changed" in d.reason for d in result.declines)


def test_a_laid_out_body_that_lost_a_comment_is_refused(monkeypatch):
    sql = "EXECUTE IMMEDIATE $$\nBEGIN\n  select 1; -- keep me\nEND;\n$$;\n"
    real = scripting.laid_out

    def rigged(stmt, dialect, style, line):
        text, report = real(stmt, dialect, style, line)
        return text.replace(" -- keep me", ""), report

    monkeypatch.setattr(scripting, "laid_out", rigged)
    result = run(sql, "snowflake", **ON)
    assert result.text == sql
    assert any(d.kind == "safety" for d in result.declines)


def test_a_laid_out_body_that_dropped_a_statement_is_refused(monkeypatch):
    sql = "DO $$\nBEGIN\n  select 1;\n  select 2;\nEND\n$$;\n"
    real = scripting.laid_out

    def rigged(stmt, dialect, style, line):
        text, report = real(stmt, dialect, style, line)
        return text.replace("  SELECT 2;\n", ""), report

    monkeypatch.setattr(scripting, "laid_out", rigged)
    result = run(sql, "postgres", **ON)
    assert result.text == sql and result.declines


def test_first_change_names_a_dropped_a_changed_and_an_added_token():
    one = "EXECUTE IMMEDIATE $$\nBEGIN\n  RETURN n;\nEND;\n$$;\n"
    for other, kind in (("BEGIN\n  RETURN n;", "dropped"), ("BEGIN\n  RETURN m;\nEND;", "changed"),
                        ("BEGIN\n  RETURN n;\nEND;\nEND;", "added")):
        changed = f"EXECUTE IMMEDIATE $$\n{other}\n$$;\n"
        assert kind in scripting.first_change(one, changed, "snowflake")
    assert scripting.first_change(one, one.replace("RETURN", "return"), "snowflake") is None


# ---- linear time -----------------------------------------------------------------------

@pytest.mark.parametrize("statement", [
    "CREATE PROCEDURE " + "AS " * 7000 + "$$ begin $$",
    "CREATE PROCEDURE p " + " " * 20000 + "AS" + " " * 20000 + "$$ begin $$",
    "EXECUTE" + " " * 20000 + "IMMEDIATE $$ begin $$",
    "EXECUTE IMMEDIATE $$" + "-- c\n" * 5000 + " begin $$",
    "EXECUTE IMMEDIATE $$" + " " * 20000 + "x $$",
])
def test_the_detection_is_linear_on_a_long_input(statement):
    start = time.perf_counter()
    scripting.split(statement, "snowflake")
    assert time.perf_counter() - start < 2


@pytest.mark.parametrize("statement", [
    "DO" + " LANGUAGE x" * 5000 + " $$ begin $$",
    "DO" + " " * 20000 + "$$ begin $$" + " " * 20000 + "LANGUAGE plpgsql",
    "DO $$ begin $$ " + "LANGUAGE " * 5000,
])
def test_the_do_detection_is_linear_on_a_long_input(statement):
    start = time.perf_counter()
    scripting.split(statement, "postgres")
    assert time.perf_counter() - start < 2


def test_the_compound_split_is_linear_on_a_long_input():
    start = time.perf_counter()
    parts = split_statements("BEGIN\n" + "select 1;\n" * 4000 + "END;\n", "databricks")
    compound_statements(parts, "databricks")
    assert time.perf_counter() - start < 5


# ---- config, command line and the rest ---------------------------------------------------

def test_the_config_file_and_the_flag_set_it(tmp_path):
    from sqlalign.cli import main
    (tmp_path / ".sqlalign.toml").write_text("format_script_bodies = true\n")
    sql = tmp_path / "q.sql"
    sql.write_text(DO[1])
    assert main(["--dialect", "postgres", str(sql)]) == 0
    assert "  SELECT a" in sql.read_text()
    other = tmp_path / "sub"
    other.mkdir()
    (other / "q.sql").write_text(DO[1])
    assert main(["--dialect", "postgres", "--format-script-bodies", str(other / "q.sql")]) == 0
    assert "  SELECT a" in (other / "q.sql").read_text()


def test_a_bad_config_value_is_refused(tmp_path):
    from sqlalign.configfile import ConfigError, resolve
    path = tmp_path / ".sqlalign.toml"
    path.write_text('format_script_bodies = "yes"\n')
    with pytest.raises(ConfigError, match="format_script_bodies"):
        resolve(tmp_path / "q.sql", explicit=path)


def test_the_setting_is_in_the_generated_config_and_the_gui_panel():
    from sqlalign import configfile, gui
    text = configfile.describe(dataclasses.replace(HOUSE, format_script_bodies=True))
    assert "format_script_bodies = true" in text
    assert any(knob["name"] == "format_script_bodies" for knob in gui.CONTROLS)


@pytest.mark.parametrize("name", CASES)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_the_output_lints_clean_under_the_generated_sqlfluff_config(name, case, tmp_path):
    """The header's `LANGUAGE SQL`, `EXECUTE AS OWNER` and `RETURNS TABLE` are keywords to
    sqlfluff, so they follow `keyword_case`; sqlfluff cannot see inside a `$$` string, and a
    layout rule is off in the generated config, so what it can see agrees."""
    pytest.importorskip("sqlfluff")
    from sqlalign.sqlfluffconfig import sqlfluff_config
    dialect, sql = CASES[name]
    style = Style(format_script_bodies=True, keyword_case=case)
    (tmp_path / ".sqlfluff").write_text(sqlfluff_config(style, dialect))
    (tmp_path / "q.sql").write_text(format_sql(sql, dialect, style).text)
    run = subprocess.run([sys.executable, "-m", "sqlfluff", "lint", "q.sql", "--format", "json",
                          "--dialect", dialect], cwd=tmp_path, capture_output=True, text=True)
    assert run.returncode in (0, 1), run.stdout + run.stderr
    found = [(v["code"], v["start_line_no"]) for entry in json.loads(run.stdout or "[]")
             for v in entry["violations"]
             if v["code"].startswith("LT") or v["code"] in ("CP01", "CP04")]
    assert found == []


# ---- review of #394: nothing changes with the setting off, and nothing is quadratic ------

A_STRING = "select $$begin select x'ab'; end$$ as s from t;\n"


@pytest.mark.parametrize("on", [False, True])
def test_a_dollar_string_that_opens_with_begin_is_a_string_as_main_had_it(on):
    """Its `x'ab'` is a literal inside a string, which the file-level checks used to read as
    a body whatever the setting, so the statement was declined where main formatted it."""
    result = run(A_STRING, "snowflake", format_script_bodies=on)
    assert result.text == "SELECT $$begin select x'ab'; end$$ AS s\nFROM t;\n"
    assert result.warnings == [] and result.declines == ()


@pytest.mark.parametrize("on", [False, True])
def test_a_changed_snowflake_dollar_string_is_not_accepted_by_the_backstop(on):
    from sqlalign.casing import render_style
    from sqlalign.formatter import file_opaque_equal
    changed = "select $$begin\n  select 1;\nend$$ as s from t;\n"
    with render_style(Style(format_script_bodies=on)):
        assert not file_opaque_equal("select $$begin select 1; end$$ as s from t;\n", changed,
                                     "snowflake")


def test_a_backstop_reads_a_real_snowflake_body_only_when_the_setting_is_on():
    """With it on, the body's own literals and comments are compared the way a `$$` body's
    are (a literal prefix's case may move, a comment may not); off, it is a string."""
    from sqlalign.casing import render_style
    from sqlalign.formatter import file_opaque_equal
    one = "EXECUTE IMMEDIATE $$\nBEGIN\n  select x'ab'; -- c\nEND;\n$$;\n"
    cased = one.replace("x'ab'", "X'ab'")
    edited = one.replace("-- c", "-- d")
    with render_style(Style(format_script_bodies=True)):
        assert file_opaque_equal(one, cased, "snowflake")
        assert not file_opaque_equal(one, edited, "snowflake")
    with render_style(Style()):
        assert not file_opaque_equal(one, cased, "snowflake")


@pytest.mark.parametrize("script", [
    "BEGIN\nselect 1;\n" * 20000,
    "BEGIN\nselect 1;\nBEGIN\nselect 2;\nEND;\n" * 8000,
])
def test_the_compound_split_is_linear_with_blocks_that_never_close(script):
    parts = split_statements(script, "databricks")
    start = time.perf_counter()
    compound_statements(parts, "databricks")
    assert time.perf_counter() - start < 5


def test_an_unclosed_begin_leaves_a_block_after_it_that_closes():
    parts = split_statements("BEGIN\nselect 1;\nBEGIN\nselect 2;\nEND;\n", "databricks")
    whole = compound_statements(parts, "databricks")
    assert len(whole) == 2
    assert whole[1].lstrip().startswith("BEGIN") and whole[1].rstrip().endswith("END;")


@pytest.mark.parametrize("sql", ["BEGIN ATOMIC\n  SELECT 1;\n  SELECT 2;\nEND;\n",
                                 "begin transaction; update t set a = 1; end;\nselect 1;\n",
                                 "BEGIN WORK;\nselect 1;\nCOMMIT;\n"])
def test_a_transaction_or_atomic_begin_is_not_a_compound_statement(sql):
    assert run(sql, "databricks", **ON).text == run(sql, "databricks").text
    assert compound_statements(split_statements(sql, "databricks"), "databricks") == \
        split_statements(sql, "databricks")
    assert scripting.split(sql.split(";")[0] + ";", "databricks") is None


def test_a_transaction_inside_a_block_does_not_open_one():
    parts = split_statements("BEGIN\nBEGIN TRANSACTION;\nselect 1;\nCOMMIT;\nEND;\nselect 2;\n",
                             "databricks")
    whole = compound_statements(parts, "databricks")
    assert len(whole) == 2 and whole[0].rstrip().endswith("END;")
