"""The command on compiled sqlglot (`sqlglot[c]`): it loads sqlglot from its `.py` files.

Most tests stand a copy of the installed sqlglot beside an unloadable extension module for
every source, which is compiled sqlglot's layout: an import that took one would fail. The
last ones run only where compiled sqlglot is what is installed (`PYTHONPATH=src` in an
environment holding `sqlglot[c]`, as the CI job does).
"""
import os
import shutil
import subprocess
import sys
from importlib.machinery import EXTENSION_SUFFIXES
from pathlib import Path

import pytest
import sqlglot

from sqlalign import cli, command, compiledsqlglot

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
INSTALLED = Path(sqlglot.__file__).parent
COMPILED = any((INSTALLED / f"parser{suffix}").exists() for suffix in EXTENSION_SUFFIXES)
NEEDS_PURE = pytest.mark.skipif(COMPILED, reason="stands in for compiled sqlglot")
NEEDS_COMPILED = pytest.mark.skipif(not COMPILED, reason="sqlglotc is not installed")
SUFFIX = EXTENSION_SUFFIXES[0]

SQL = ("select a,b from t where x = 1 and y in (1,2);\n"
       "create function f(a int) returns int language plpgsql as $$ begin "
       "return coalesce(a,0); end; $$;\n")
OTHER = "select c from u;\n"
FLAGS = ["--isolated", "--no-cache"]
# What the installed script does.
SCRIPT = "import sys; from sqlalign.command import console; sys.exit(console())"


def _python(*args, sqlglot_at=None, stdin=None):
    path = os.pathsep.join(str(p) for p in (sqlglot_at, SRC) if p is not None)
    return subprocess.run([sys.executable, *args], input=stdin, capture_output=True,
                          text=True, env={**os.environ, "PYTHONPATH": path})


def _copy(tmp_path, *without):
    """A copy of the installed sqlglot, less what matches `without`."""
    at = tmp_path / "site"
    shutil.copytree(INSTALLED, at / "sqlglot",
                    ignore=shutil.ignore_patterns("__pycache__", *without))
    return at


@pytest.fixture
def fake(tmp_path):
    at = _copy(tmp_path)
    for source in list(at.rglob("*.py")):
        source.with_name(source.stem + SUFFIX).write_bytes(b"not a library")
    return at


def _files(tmp_path, name):
    folder = tmp_path / name
    folder.mkdir()
    (folder / "a.sql").write_text(SQL, encoding="utf-8")
    (folder / "b.sql").write_text(OTHER, encoding="utf-8")
    return [folder / "a.sql", folder / "b.sql"]


def _texts(paths):
    return [path.read_text(encoding="utf-8") for path in paths]


@pytest.fixture
def expected():
    """What pure sqlglot makes of the two files."""
    done = [_python("-m", "sqlalign", *FLAGS, "--stdout", "-", stdin=text)
            for text in (SQL, OTHER)]
    assert [d.returncode for d in done] == [0, 0], done
    assert done[0].stdout != SQL
    return [d.stdout for d in done]


@NEEDS_PURE
def test_the_fake_layout_cannot_be_imported_as_it_is(fake):
    assert _python("-c", "import sqlglot.parser", sqlglot_at=fake).returncode != 0


@NEEDS_PURE
@pytest.mark.parametrize("entry", [["-m", "sqlalign"], ["-c", SCRIPT]], ids=["module", "script"])
@pytest.mark.parametrize("jobs", ["1", "2"])
def test_command_formats_as_on_pure_sqlglot(fake, expected, tmp_path, entry, jobs):
    paths = _files(tmp_path, "in")

    done = _python(*entry, *FLAGS, "--jobs", jobs, *map(str, paths), sqlglot_at=fake)

    assert (done.returncode, _texts(paths)) == (0, expected), done.stderr


@NEEDS_PURE
def test_a_result_cached_on_pure_sqlglot_is_the_same_one_here(fake, expected, tmp_path):
    cache = ["--isolated", "--cache-dir", str(tmp_path / "cache"), "--stdout", "-"]

    pure = _python("-m", "sqlalign", *cache, stdin=SQL)
    here = _python("-m", "sqlalign", *cache, sqlglot_at=fake, stdin=SQL)

    assert [pure.stdout, here.stdout] == [expected[0]] * 2


@NEEDS_PURE
def test_importing_the_package_or_the_cli_installs_no_finder():
    done = _python("-c", "import sys; before = list(sys.meta_path)\n"
                         "import sqlalign, sqlalign.cli, sqlalign.command\n"
                         "sqlalign.format('select 1;')\n"
                         "assert sys.meta_path == before, sys.meta_path")

    assert done.returncode == 0, done.stderr


def test_the_start_of_the_command_imports_no_sqlglot():
    done = _python("-c", "import sys, sqlalign.command; assert 'sqlglot' not in sys.modules")

    assert done.returncode == 0, done.stderr


def test_the_installed_script_starts_at_the_command():
    pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")

    assert '\nsqlalign = "sqlalign.command:console"\n' in pyproject


@pytest.fixture
def meta_path(monkeypatch):
    monkeypatch.setattr(sys, "meta_path", list(sys.meta_path))
    return sys.meta_path


@NEEDS_PURE
def test_nothing_is_installed_on_pure_sqlglot(meta_path, monkeypatch):
    before = list(meta_path)
    monkeypatch.delitem(sys.modules, "sqlglot")

    command.use_source_sqlglot()

    assert meta_path == before


@NEEDS_PURE
def test_one_finder_for_compiled_sqlglot_however_often_asked(fake, meta_path, monkeypatch):
    monkeypatch.syspath_prepend(str(fake))
    monkeypatch.delitem(sys.modules, "sqlglot")
    before = list(meta_path)

    command.use_source_sqlglot()
    command.use_source_sqlglot()

    assert meta_path[1:] == before
    assert isinstance(meta_path[0], command.SourceSqlglot)


@NEEDS_PURE
def test_nothing_is_installed_once_sqlglot_is_imported(fake, meta_path, monkeypatch):
    monkeypatch.syspath_prepend(str(fake))
    before = list(meta_path)

    command.use_source_sqlglot()

    assert meta_path == before


@pytest.mark.parametrize("name", ["sqlglotrs", "sqlglotc", "sqlalign", "other.sqlglot"])
def test_the_finder_answers_for_sqlglot_only(name):
    assert command.SourceSqlglot(str(INSTALLED)).find_spec(name, [str(INSTALLED)]) is None


@NEEDS_PURE
@pytest.mark.parametrize("source", ["parser.py", "helper.py", "__init__.py"])
def test_a_compiled_module_without_its_source_installs_nothing(fake, source, monkeypatch):
    monkeypatch.syspath_prepend(str(fake))
    assert command._compiled_root() == str(fake / "sqlglot")
    (fake / "sqlglot" / source).rename(fake / "moved")

    assert command._compiled_root() is None


@NEEDS_PURE
def test_the_code_behind_an_extension_needs_no_source(fake, monkeypatch):
    monkeypatch.syspath_prepend(str(fake))
    (fake / "sqlglot" / f"parser__mypyc{SUFFIX}").write_bytes(b"not a library")

    assert command._compiled_root() == str(fake / "sqlglot")


@NEEDS_PURE
def test_a_source_that_cannot_be_loaded_is_refused_in_one_line(fake, tmp_path):
    (fake / "sqlglot" / "parser.py").write_text("raise OSError('unreadable')\n", encoding="utf-8")
    paths = _files(tmp_path, "in")

    done = _python("-m", "sqlalign", *FLAGS, *map(str, paths), sqlglot_at=fake)

    assert (done.returncode, done.stdout) == (2, "")
    assert len(done.stderr.splitlines()) == 1, done.stderr
    assert "pip uninstall sqlglotc" in done.stderr and "OSError: unreadable" in done.stderr
    assert _texts(paths) == [SQL, OTHER]


def test_a_worker_that_cannot_use_sqlglot_passes_nothing_through(tmp_path, monkeypatch):
    monkeypatch.setattr(compiledsqlglot, "_subclassable", lambda: False)
    path = _files(tmp_path, "in")[0]

    done = cli._work(None, path)

    assert done.result is None and "pip uninstall sqlglotc" in done.error


@NEEDS_COMPILED
@pytest.mark.parametrize("jobs", ["1", "2"])
def test_real_compiled_sqlglot_formats_as_the_same_sqlglot_does_pure(tmp_path, jobs):
    pure = _copy(tmp_path, *(f"*{suffix}" for suffix in EXTENSION_SUFFIXES))
    corpus = ROOT / "tests" / "corpus" / "amazon-redshift-utils"
    sources = [SQL, OTHER, *(p.read_text(encoding="utf-8")
                             for p in sorted(corpus.glob("AdminScripts__*.sql")))]
    assert len(sources) > 10, "the corpus is not where it was"

    results = []
    for name, sqlglot_at in (("compiled", None), ("pure", pure)):
        folder = tmp_path / name
        folder.mkdir()
        paths = [folder / f"{i:02}.sql" for i in range(len(sources))]
        for path, source in zip(paths, sources, strict=True):
            path.write_text(source, encoding="utf-8")
        done = _python("-m", "sqlalign", *FLAGS, "--dialect", "redshift", "--jobs", jobs,
                       *map(str, paths), sqlglot_at=sqlglot_at)
        assert done.returncode == 0, done.stderr
        results.append(_texts(paths))

    assert results[0] == results[1]
    assert results[0][1] == "SELECT c\nFROM u;\n"


@NEEDS_COMPILED
def test_real_compiled_sqlglot_imported_first_is_refused(tmp_path):
    paths = _files(tmp_path, "in")
    script = "import sqlglot; " + SCRIPT

    done = _python("-c", script, *FLAGS, *map(str, paths))

    assert (done.returncode, done.stdout) == (2, "")
    assert len(done.stderr.splitlines()) == 1 and "pip uninstall sqlglotc" in done.stderr
    assert _texts(paths) == [SQL, OTHER]


@NEEDS_COMPILED
def test_real_compiled_sqlglot_without_a_source_is_refused(tmp_path):
    at = _copy(tmp_path, "parser.py")
    paths = _files(tmp_path, "in")

    done = _python("-m", "sqlalign", *FLAGS, *map(str, paths), sqlglot_at=at)

    assert (done.returncode, done.stdout) == (2, "")
    assert len(done.stderr.splitlines()) == 1 and "pip uninstall sqlglotc" in done.stderr
    assert _texts(paths) == [SQL, OTHER]
