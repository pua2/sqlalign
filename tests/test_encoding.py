"""Encoding: files and streams are UTF-8 whatever the locale, and a BOM survives.

Windows decodes `open()` with the locale's code page (cp1252), so valid UTF-8
was refused as "not valid UTF-8", stdout re-encoded the result, and every LF
written to stdout came out CRLF. SSMS saves UTF-8 with a byte-order mark, which
reached the parser as part of the first statement. The locale tests force a
non-UTF-8 locale in a subprocess, which is the same failure on any platform.
"""
import io
import os
import subprocess
import sys

import pytest

from sqlalign.cli import _utf8_streams, main
from sqlalign.formatter import BOM, format_sql

SQL = "select a, b from t where a = 1;\nselect c from u;\n"
# A non-ASCII name in an aligned column: a wrong decode changes its width.
WIDE = "select x as \"café\", yy as b from t;\n"


def test_a_bom_is_kept_and_the_first_statement_still_formats():
    plain = format_sql(SQL)
    with_bom = format_sql(BOM + SQL)
    assert with_bom.text == BOM + plain.text
    assert with_bom.declines == plain.declines == ()
    assert plain.text != SQL, "the sample should need formatting"


def test_a_bom_file_round_trips_with_its_bom(tmp_path):
    path = tmp_path / "ssms.sql"
    path.write_bytes(b"\xef\xbb\xbf" + SQL.encode())
    assert main([str(path)]) == 0
    assert path.read_bytes() == b"\xef\xbb\xbf" + format_sql(SQL).text.encode()
    # Formatted once, it is stable: --check finds nothing to do.
    assert main(["--check", str(path)]) == 0


def _run_in_c_locale(args, tmp_path, stdin=None):
    """Run the installed entry point where the locale encoding is ASCII."""
    env = {**os.environ, "LC_ALL": "C", "LANG": "C", "PYTHONUTF8": "0",
           "PYTHONCOERCECLOCALE": "0", "PYTHONIOENCODING": ""}
    code = "import sys; from sqlalign.cli import console; sys.exit(console())"
    return subprocess.run([sys.executable, "-c", code, *args], input=stdin,
                          capture_output=True, env=env, cwd=tmp_path, check=False)


def test_a_utf8_file_formats_in_place_under_a_non_utf8_locale(tmp_path):
    path = tmp_path / "wide.sql"
    path.write_bytes(WIDE.encode())
    run = _run_in_c_locale(["--isolated", str(path)], tmp_path)
    assert run.returncode == 0, run.stderr.decode()
    assert path.read_bytes() == format_sql(WIDE).text.encode()


def test_stdout_is_utf8_under_a_non_utf8_locale(tmp_path):
    run = _run_in_c_locale(["--isolated", "-"], tmp_path, stdin=WIDE.encode())
    assert run.returncode == 0, run.stderr.decode()
    assert run.stdout == format_sql(WIDE).text.encode()


@pytest.mark.parametrize("bom", [b"", b"\xef\xbb\xbf"])
def test_stdin_bom_comes_back_on_stdout(tmp_path, bom):
    run = _run_in_c_locale(["--isolated", "-"], tmp_path, stdin=bom + SQL.encode())
    assert run.returncode == 0, run.stderr.decode()
    assert run.stdout == bom + format_sql(SQL).text.encode()


def test_stdout_writes_lf_and_utf8_whatever_the_platform_default(monkeypatch):
    """What Windows gives a process: a cp1252 stdout that writes CRLF."""
    raw = io.BytesIO()
    windows_like = io.TextIOWrapper(raw, encoding="cp1252", newline="\r\n")
    monkeypatch.setattr(sys, "stdout", windows_like)
    _utf8_streams()
    sys.stdout.write("select 'é';\n")
    sys.stdout.flush()
    assert raw.getvalue() == "select 'é';\n".encode()


def test_streams_without_reconfigure_are_left_alone(monkeypatch):
    """An embedder's replacement stream is theirs: no reconfigure, no error."""
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    monkeypatch.setattr(sys, "stderr", io.StringIO())
    _utf8_streams()


def test_lint_runs_on_a_non_ascii_bom_file_under_a_non_utf8_locale(tmp_path):
    """The scratch files and sqlfluff's output were in the locale encoding:
    writing `café` to an ASCII scratch file raised before sqlfluff ran."""
    pytest.importorskip("sqlfluff")
    path = tmp_path / "wide.sql"
    path.write_bytes(b"\xef\xbb\xbf" + WIDE.encode())
    run = _run_in_c_locale(["--isolated", "--lint", "--check", str(path)], tmp_path)
    assert b"Traceback" not in run.stderr, run.stderr.decode()
    assert run.returncode in (0, 1)


def test_a_closed_stdout_is_left_alone(monkeypatch):
    closed = io.TextIOWrapper(io.BytesIO(), encoding="cp1252")
    closed.close()
    monkeypatch.setattr(sys, "stdout", closed)
    _utf8_streams()
