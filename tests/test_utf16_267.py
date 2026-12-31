"""A UTF-16 file with a byte-order mark, as SSMS saves "Unicode" (#267), is read and written
back in its own encoding, mark and line endings kept."""
import io
import sys

import pytest

from sqlalign.cli import main
from sqlalign.formatter import format_sql

SQL = "select a, b from t where a = 'é';\nselect c from u;\n"
_BOMS = {"utf-16-le": b"\xff\xfe", "utf-16-be": b"\xfe\xff"}
_ENCODINGS = tuple(_BOMS)
_ENDINGS = ("\n", "\r\n")


def _saved(text: str, encoding: str) -> bytes:
    return _BOMS[encoding] + text.encode(encoding)


def _laid(ending: str = "\n") -> str:
    out = format_sql(SQL, "tsql").text
    assert out != SQL
    return out.replace("\n", ending)


def _file(tmp_path, raw: bytes, name: str = "u16.sql"):
    path = tmp_path / name
    path.write_bytes(raw)
    return path


def _run(*args) -> int:
    return main(["--isolated", "--dialect", "tsql", "--no-cache", *map(str, args)])


@pytest.mark.parametrize("ending", _ENDINGS)
@pytest.mark.parametrize("encoding", _ENCODINGS)
def test_a_file_is_written_back_in_its_own_encoding(tmp_path, encoding, ending):
    path = _file(tmp_path, _saved(SQL.replace("\n", ending), encoding))
    assert _run(path) == 0
    assert path.read_bytes() == _saved(_laid(ending), encoding)
    assert _run("--check", path) == 0
    assert path.read_bytes() == _saved(_laid(ending), encoding)


@pytest.mark.parametrize("encoding", _ENCODINGS)
def test_check_and_diff_report_and_write_nothing(tmp_path, capsys, encoding):
    raw = _saved(SQL, encoding)
    path = _file(tmp_path, raw)
    assert _run("--check", path) == 1
    assert "would reformat" in capsys.readouterr().out
    assert _run("--diff", path) == 1
    out = capsys.readouterr().out
    assert "+SELECT c" in out and "\x00" not in out
    assert path.read_bytes() == raw


@pytest.mark.parametrize("encoding", _ENCODINGS)
def test_stdout_of_one_file_keeps_its_encoding(tmp_path, capsysbinary, encoding):
    raw = _saved(SQL, encoding)
    path = _file(tmp_path, raw)
    assert _run("--stdout", path) == 0
    assert capsysbinary.readouterr().out == _saved(_laid(), encoding)
    assert path.read_bytes() == raw


@pytest.mark.parametrize("encoding", _ENCODINGS)
def test_stdin_comes_back_in_its_encoding(monkeypatch, capsysbinary, encoding):
    monkeypatch.setattr(sys, "stdin", io.TextIOWrapper(io.BytesIO(_saved(SQL, encoding))))
    assert _run("-") == 0
    assert capsysbinary.readouterr().out == _saved(_laid(), encoding)


def test_stdout_of_several_files_is_one_utf8_stream(tmp_path, capsysbinary):
    one = _file(tmp_path, _saved(SQL, "utf-16-le"), "one.sql")
    two = _file(tmp_path, _saved(SQL, "utf-16-be"), "two.sql")
    assert _run("--stdout", one, two) == 0
    assert capsysbinary.readouterr().out == (_laid() * 2).encode()


def test_parallel_jobs_keep_each_files_encoding(tmp_path):
    one = _file(tmp_path, _saved(SQL, "utf-16-le"), "one.sql")
    two = _file(tmp_path, SQL.encode(), "two.sql")
    assert _run("--jobs", "2", one, two) == 0
    assert one.read_bytes() == _saved(_laid(), "utf-16-le")
    assert two.read_bytes() == _laid().encode()


def test_a_cached_answer_is_written_in_the_files_encoding(tmp_path):
    utf8 = _file(tmp_path, ("﻿" + SQL).encode(), "utf8.sql")
    utf16 = _file(tmp_path, _saved(SQL, "utf-16-le"), "utf16.sql")
    for path in (utf8, utf16):              # the same text: the second is a cache hit
        assert main(["--isolated", "--dialect", "tsql", "--cache-dir",
                     str(tmp_path / "cache"), str(path)]) == 0
    assert utf8.read_bytes() == ("﻿" + _laid()).encode()
    assert utf16.read_bytes() == _saved(_laid(), "utf-16-le")


@pytest.mark.parametrize("raw, said", [
    (b"\xff\xfes\x00e", "not valid UTF-16"),                       # an odd number of bytes
    (b"\xff\xfe\x00\xd8x\x00", "not valid UTF-16"),                # a lone surrogate
    (_saved("select 1;\x00\n", "utf-16-le"), "not UTF-16 text"),
    ("select a from t\n".encode("utf-16-le"), "not UTF-8 text"),    # no mark: as before
    # A marked file full of NULs is not said to "look like" the UTF-16 it is.
    (_saved("s\x00\x00\x00\n", "utf-16-le"), "holds a NUL character, not UTF-16"),
    ("select 'é';\n".encode("latin-1"), "not valid UTF-8 — left unchanged"),     # no hint
    # UTF-32 is not read, and a marked UTF-16 file starting with NUL has the same bytes.
    ("select 1;\n".encode("utf-32"), "not valid UTF-8 (it may be UTF-16 or UTF-32)"),
    (b"\x00\x00\xfe\xff\x00\x00\x00s", "not valid UTF-8 (it may be UTF-16 or UTF-32)"),
    (_saved("\x00select 1;\n", "utf-16-le"), "not valid UTF-8 (it may be UTF-16 or UTF-32)"),
])
def test_what_cannot_be_read_is_left_alone(tmp_path, capsys, raw, said):
    path = _file(tmp_path, raw)
    assert _run(path) == 2
    assert said in capsys.readouterr().err
    assert path.read_bytes() == raw
