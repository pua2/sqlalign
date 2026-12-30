"""Line endings: a break inside a literal or comment is data, and a line the
formatter did not change keeps its own ending."""

import pytest

from sqlalign import format as api_format
from sqlalign.cli import main
from sqlalign.formatter import format_sql
from sqlalign.lineendings import LONE_CR

CRLF = "\r\n"
DIALECTS = ["tsql", "postgres"]


def fmt(text, dialect="tsql", **kwargs):
    return format_sql(text, dialect, **kwargs).text


def run(tmp_path, capsys, src, *args, dialect="tsql"):
    path = tmp_path / "f.sql"
    path.write_bytes(src.encode())
    rc = main(["--dialect", dialect, *args, str(path)])
    captured = capsys.readouterr()
    return rc, captured.out if "--stdout" in args else path.read_bytes().decode(), captured


@pytest.mark.parametrize("dialect", DIALECTS)
def test_a_bare_lf_in_a_literal_stays_in_a_crlf_file(dialect):
    out = fmt("select a,b from t;" + CRLF + "select 'x\ny' as s,b from t;" + CRLF, dialect)
    assert "'x\ny'" in out
    assert out.replace("'x\ny'", "").count("\n") == out.replace("'x\ny'", "").count(CRLF)


@pytest.mark.parametrize("dialect", DIALECTS)
def test_a_crlf_in_a_literal_does_not_convert_an_lf_file(dialect):
    out = fmt("select a from t;\nselect 'x\r\ny' as s;\n", dialect)
    assert out.count("\r") == 1
    assert "'x\r\ny'" in out


def test_each_break_inside_a_literal_keeps_its_own_ending():
    src = "select 'a\r\nb\nc\r\nd' as s,b from t;\r\n"
    out = fmt(src)
    assert "'a\r\nb\nc\r\nd'" in out
    assert fmt(out) == out


def test_a_quoted_name_and_a_block_comment_keep_their_endings():
    src = "select [a\nb], 1 /* x\ny */ as c from t;\r\nselect 2;\r\n"
    out = fmt(src)
    assert "[a\nb]" in out
    assert "/* x\ny */" in out
    assert fmt(out) == out


def test_a_dollar_quote_keeps_its_endings():
    src = "select $$a\r\nb$$ as s from t;\nselect 2;\n"
    out = fmt(src, "postgres")
    assert "$$a\r\nb$$" in out
    assert out.count("\r") == 1


def test_a_mixed_file_that_is_formatted_is_a_fixed_point(tmp_path, capsys):
    src = "SELECT a\r\nFROM t;\n\nSELECT b\r\nFROM u;\r\n"
    assert fmt(src) == src
    rc, written, _ = run(tmp_path, capsys, src, "--check")
    assert rc == 0
    assert written == src


def test_lines_leaves_the_other_lines_byte_identical(tmp_path, capsys):
    src = "select a,b from t;\nselect c,d from u;\r\nselect e,f from v;\n"
    rc, out, _ = run(tmp_path, capsys, src, "--stdout", "--lines", "3")
    assert rc == 0
    assert out == "select a,b from t;\nselect c,d from u;\r\nSELECT e\r\n     , f\r\nFROM v;\r\n"
    _, out, _ = run(tmp_path, capsys, src, "--stdout", "--lines", "1")
    assert out == "SELECT a\r\n     , b\r\nFROM t;\r\nselect c,d from u;\r\nselect e,f from v;\n"


def test_lines_on_the_last_statement_keeps_the_lines_before_it(tmp_path, capsys):
    src = "select 1;\nselect 2;\r\nselect e,f from v;\r\n"
    _, out, _ = run(tmp_path, capsys, src, "--stdout", "--lines", "3")
    assert out.startswith("select 1;\nselect 2;\r\n")


def test_an_explicit_ending_converts_the_breaks_outside_literals(tmp_path, capsys):
    src = "select 'x\ny' as s,b from t;\nselect 'p\r\nq';\n"
    _, out, _ = run(tmp_path, capsys, src, "--stdout", "--line-ending", "crlf")
    assert "'x\ny'" in out
    assert "'p\r\nq'" in out
    assert out.replace("'x\ny'", "").replace("'p\r\nq'", "").count("\n") == \
        out.replace("'x\ny'", "").replace("'p\r\nq'", "").count(CRLF)
    _, back, _ = run(tmp_path, capsys, out, "--stdout", "--line-ending", "lf")
    assert back.replace("'p\r\nq'", "").count("\r") == 0


def test_a_file_whose_only_crlf_is_in_a_literal_is_an_lf_file(tmp_path, capsys):
    src = "select 'x\r\ny' as s;\n"
    _, out, _ = run(tmp_path, capsys, src)
    assert out == "SELECT 'x\r\ny' AS s;\n"


def test_a_declined_statement_keeps_every_ending():
    src = "select a from t where b = 1 and\r\nselect 'x\ny';\n"
    assert fmt(src) == src


def test_the_templated_path_restores_endings_too():
    src = "select {{ a }} from t;\r\nselect 'x\ny';\r\n"
    out = fmt(src, "postgres")
    assert "'x\ny'" in out
    assert out.replace("'x\ny'", "").count("\n") == out.count(CRLF)


# ---- format_sql is the one entry point ------------------------------------

def test_format_sql_reads_crlf_text_like_the_other_entry_points():
    src = "select a,b from t" + CRLF + "GO" + CRLF + "select c,d from u" + CRLF + "GO" + CRLF
    result = format_sql(src, "tsql")
    assert not result.declines, result.warnings
    assert result.text.replace(CRLF, "").count("\n") == 0
    assert result.text == api_format(src, dialect="tsql")
    assert format_sql(result.text, "tsql").text == result.text


def test_format_sql_gives_lf_text_the_same_result_as_before():
    assert fmt("select a,b from t\nGO\n") == "SELECT a\n     , b\nFROM t\nGO\n"


@pytest.mark.parametrize("src", ["select 1\rselect 2\r", "select 1;\r\nselect 2\r"])
def test_a_lone_cr_comes_back_untouched_with_a_warning(src):
    result = format_sql(src, "tsql")
    assert result.text == src
    assert result.warnings == [LONE_CR]


def test_the_settings_preview_of_crlf_text_is_formatted():
    from sqlalign.gui import default_settings, preview

    text, status = preview("select a,b from t" + CRLF + "GO" + CRLF, default_settings(), "tsql")
    assert "declined" not in status
    assert "\r\r" not in text


# ---- a literal inside a laid-out `$$` body ---------------------------------

def function(tag, literal, ending):
    lines = ["create function f() returns void as " + tag, "begin",
             f"raise notice '{literal}';", "end;", tag + " language plpgsql;", ""]
    return ending.join(lines)


@pytest.mark.parametrize("tag", ["$$", "$fn$"])
def test_a_literal_in_a_laid_out_body_keeps_its_bare_lf_in_a_crlf_file(tag):
    out = fmt(function(tag, "a\nb", CRLF), "postgres")
    assert "'a\nb'" in out
    assert out.replace("'a\nb'", "").count("\n") == out.count(CRLF)


@pytest.mark.parametrize("tag", ["$$", "$fn$"])
def test_a_literal_in_a_laid_out_body_keeps_its_crlf_in_an_lf_file(tag):
    out = fmt(function(tag, "a\r\nb", "\n"), "postgres")
    assert "'a\r\nb'" in out
    assert out.count("\r") == 1


# ---- template expressions are not SQL --------------------------------------

def test_an_apostrophe_in_a_template_comment_does_not_shift_the_literals():
    src = "{# it's #}\r\nselect a, 'x\ny' as c\r\n, b -- it's\r\nfrom t;\r\n"
    out = fmt(src, "postgres")
    assert "'x\ny'" in out
    assert out.replace("'x\ny'", "").count("\n") == out.count(CRLF)


def test_a_crlf_file_with_a_template_comment_and_a_literal_stays_crlf():
    out = fmt("{# don't #}\r\nselect a,b, 'x\ny' as c from t;\r\n", "postgres")
    assert out.replace("'x\ny'", "").count("\n") == out.count(CRLF) > 0


def test_a_template_comment_does_not_make_an_lf_file_crlf():
    src = ("{# don't #}\nselect a,b from t;\nselect 'x\r\ny' as c, d from u;\n"
           "{# won't #}\nselect e,f from v;\n")
    out = fmt(src, "postgres")
    assert out.count("\r") == 1


# ---- every untouched line keeps its bytes ----------------------------------

def test_lines_outside_two_ranges_keep_their_endings(tmp_path, capsys):
    src = ("select a,b from t;\nselect c,d from u;\r\nselect e,f from v;\n"
           "select g,h from w;\r\nselect i,j from x;\n")
    _, out, _ = run(tmp_path, capsys, src, "--stdout", "--lines", "1", "--lines", "5")
    assert "select c,d from u;\r\nselect e,f from v;\nselect g,h from w;\r\n" in out


def test_a_declined_statement_between_formatted_ones_keeps_its_bytes():
    src = "select a,b from t;\r\nselect !!! from\nwhere;\nselect c,d from u;\r\n"
    out = fmt(src, "postgres")
    assert "select !!! from\nwhere;\n" in out


# ---- an identical line inside a literal is not the code line ----------------

@pytest.mark.parametrize(("name", "literal"), [
    ("literal", "'p\nfrom t;\nq'"),
    ("block comment", "/* p\nfrom t;\nq */"),
    ("dollar literal", "$$p\nfrom t;\nq$$"),
])
def test_an_identical_line_inside_a_literal_does_not_take_a_code_lines_ending(name, literal):
    src = f"select z\r\nfrom t;\r\nselect {literal} as c, d from u;\r\n"
    out = fmt(src, "postgres")
    assert literal in out, name
    assert out.replace(literal, "").count("\n") == out.replace(literal, "").count(CRLF)
