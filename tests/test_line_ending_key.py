"""`line_ending` is a config key as well as `--line-ending` (#342); the flag wins."""
import pytest

from sqlalign import configfile
from sqlalign.cli import main
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, Style

LF = "select a,\n b from t;\n"
CRLF = LF.replace("\n", "\r\n")


def write(tmp_path, text, config=""):
    (tmp_path / ".sqlalign.toml").write_text(config)
    path = tmp_path / "q.sql"
    path.write_bytes(text.encode())
    return path


def test_the_default_is_the_files_own():
    assert HOUSE.line_ending == "auto"
    assert "\r" not in format_sql(LF).text
    assert format_sql(CRLF).text.count("\r\n") == format_sql(CRLF).text.count("\n")


@pytest.mark.parametrize(("value", "source", "expected"), [
    ("auto", LF, "lf"), ("auto", CRLF, "crlf"), ("lf", CRLF, "lf"), ("lf", LF, "lf"),
    ("crlf", LF, "crlf"), ("crlf", CRLF, "crlf")])
def test_the_style_value_sets_the_breaks(value, source, expected):
    out = format_sql(source, "postgres", Style(line_ending=value)).text
    assert ("\r\n" in out) == (expected == "crlf")
    assert out.count("\r") == (out.count("\n") if expected == "crlf" else 0)


def test_the_argument_wins_over_the_style():
    assert "\r" in format_sql(LF, "postgres", Style(line_ending="lf"), None, "crlf").text
    assert "\r" not in format_sql(CRLF, "postgres", Style(line_ending="crlf"), None, "lf").text


def test_a_style_rejects_a_value_that_is_not_one():
    with pytest.raises(ValueError, match="line_ending must be"):
        Style(line_ending="cr")


@pytest.mark.parametrize(("config", "flag", "source", "crlf"), [
    ('line_ending = "crlf"\n', [], LF, True),
    ('line_ending = "lf"\n', [], CRLF, False),
    ('line_ending = "crlf"\n', ["--line-ending", "lf"], LF, False),
    ('line_ending = "lf"\n', ["--line-ending", "crlf"], CRLF, True),
    ('line_ending = "lf"\n', ["--line-ending", "auto"], CRLF, True),   # the flag, even `auto`
    ("", [], CRLF, True),                                                # the file's own
    ("", [], LF, False)])
def test_the_config_key_and_the_flag(tmp_path, config, flag, source, crlf):
    path = write(tmp_path, source, config)
    assert main([*flag, str(path)]) in (0, 1)
    data = path.read_bytes()
    assert data.count(b"\r\n") == (data.count(b"\n") if crlf else 0)
    assert data.count(b"\r") == data.count(b"\r\n")


def test_an_unknown_value_in_the_file_is_a_config_error(tmp_path, capsys):
    path = write(tmp_path, LF, 'line_ending = "cr"\n')
    assert main([str(path)]) == 2
    assert "line_ending must be" in capsys.readouterr().err


def test_show_config_and_the_starter_list_it(capsys):
    assert main(["--line-ending", "crlf", "--show-config"]) == 0
    assert 'line_ending = "crlf"' in capsys.readouterr().out
    assert '# line_ending = "auto"' in configfile.starter(HOUSE)


def test_the_cache_does_not_serve_one_ending_for_another(tmp_path):
    path = write(tmp_path, LF, 'line_ending = "crlf"\n')
    assert main([str(path)]) == 0
    assert b"\r\n" in path.read_bytes()
    (tmp_path / ".sqlalign.toml").write_text('line_ending = "lf"\n')
    assert main([str(path)]) == 0
    assert b"\r" not in path.read_bytes()
