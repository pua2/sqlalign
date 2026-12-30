"""Compiled sqlglot (`sqlglot[c]`, the sqlglotc package) is refused by name (#448). The
command gets round it by loading sqlglot's sources (`test_command_452.py`); the library,
and the command when it cannot, refuse.

sqlalign subclasses sqlglot's parser and generator classes, which compiled classes do not
allow, so every statement was declined. All but the last test run anywhere, standing in
for what the probe finds; the last runs only where compiled sqlglot is what is installed:
`PYTHONPATH=src` in an environment holding `sqlglot[c]`.
"""
from importlib.machinery import EXTENSION_SUFFIXES

import pytest
import sqlglot.parser

import sqlalign
from sqlalign import cli, compiledsqlglot

SQL = "select a, b from t where x = 1;\n"
COMPILED = sqlglot.parser.__file__.endswith(tuple(EXTENSION_SUFFIXES))


@pytest.fixture
def compiled(monkeypatch):
    monkeypatch.setattr(compiledsqlglot, "_subclassable", lambda: False)


@pytest.fixture
def fresh_probe():
    compiledsqlglot._subclassable.cache_clear()
    yield
    compiledsqlglot._subclassable.cache_clear()


def test_cli_exits_2_with_one_message_and_touches_nothing(compiled, tmp_path, capsys):
    paths = [tmp_path / "a.sql", tmp_path / "b.sql"]
    for path in paths:
        path.write_text(SQL, encoding="utf-8")

    assert cli.main(["--isolated", "--no-cache", *map(str, paths)]) == 2

    out, err = capsys.readouterr()
    assert out == ""
    assert len(err.splitlines()) == 1
    assert "compiled sqlglot" in err and "pip uninstall sqlglotc" in err
    assert [path.read_text(encoding="utf-8") for path in paths] == [SQL, SQL]


@pytest.mark.parametrize("entry", [sqlalign.format, sqlalign.format_result])
def test_library_raises(compiled, entry):
    with pytest.raises(RuntimeError, match=r"compiled sqlglot .* is not supported"):
        entry(SQL)


NEEDS_PURE = pytest.mark.skipif(COMPILED, reason="compiled sqlglot is refused")


@pytest.mark.parametrize("name", ["Parser", "Generator"])
def test_a_class_that_refuses_a_subclass_is_refused(name, fresh_probe, monkeypatch):
    class Sealed:
        def __new__(cls, *args, **kwargs):
            if cls is not Sealed:
                raise TypeError("interpreted classes cannot inherit from compiled")
            return super().__new__(cls)

    monkeypatch.setattr(compiledsqlglot, name, Sealed)

    assert "pip uninstall sqlglotc" in compiledsqlglot.refusal()


@NEEDS_PURE
def test_subclassable_sqlglot_is_not_refused_whatever_its_file_is(monkeypatch):
    monkeypatch.setattr(compiledsqlglot, "_subclassable", lambda: True)
    monkeypatch.setattr(sqlglot.parser, "__file__", "parser" + EXTENSION_SUFFIXES[0])

    assert sqlalign.format("select 1;\n") == "SELECT 1;\n"


@NEEDS_PURE
def test_sqlglot_without_a_file_name_still_formats(fresh_probe, monkeypatch):
    """An in-memory importer (PyOxidizer) gives a module no `__file__`."""
    monkeypatch.delattr(sqlglot.parser, "__file__")

    assert sqlalign.format("select 1;\n") == "SELECT 1;\n"


@pytest.mark.skipif(not COMPILED, reason="compiled sqlglot (sqlglotc) is not installed")
def test_real_compiled_sqlglot_is_refused_by_the_library():
    with pytest.raises(RuntimeError, match="pip uninstall sqlglotc"):
        sqlalign.format(SQL)
