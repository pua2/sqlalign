"""Where the `sqlalign` command and `python -m sqlalign` start.

Compiled sqlglot (`sqlglot[c]`, the sqlglotc package) cannot be subclassed, which sqlalign
needs (`compiledsqlglot`). sqlglotc only adds extension modules next to sqlglot's own `.py`
files, so the command, whose process is its own, imports `sqlglot` and `sqlglot.*` from
those files. The library never does: how a caller's program imports sqlglot is its own
business, and there compiled sqlglot is still refused.

Nothing imported here may import sqlglot: the finder has to be in place first.
"""
from __future__ import annotations

import os
import sys
from importlib.machinery import (
    EXTENSION_SUFFIXES,
    SOURCE_SUFFIXES,
    FileFinder,
    ModuleSpec,
    PathFinder,
    SourceFileLoader,
)
from importlib.util import spec_from_file_location

REFUSAL = ("compiled sqlglot (sqlglotc, installed by `sqlglot[c]`) is not supported. "
           "Uninstall it (`pip uninstall sqlglotc`), or install sqlalign in an "
           "environment of its own.")


class SourceSqlglot:
    """A `sys.meta_path` finder that loads `sqlglot` and `sqlglot.*`, and nothing else,
    from their `.py` files, passing over the extension modules beside them."""

    def __init__(self, root: str) -> None:
        self._root = root
        self._finders: dict[str, FileFinder] = {}

    def find_spec(self, name: str, path=None, target=None) -> ModuleSpec | None:
        if name == "sqlglot":
            return spec_from_file_location(name, os.path.join(self._root, "__init__.py"),
                                           submodule_search_locations=[self._root])
        if not name.startswith("sqlglot."):
            return None
        for entry in path:
            if (finder := self._finders.get(entry)) is None:
                finder = self._finders[entry] = FileFinder(
                    entry, (SourceFileLoader, SOURCE_SUFFIXES))
            spec = finder.find_spec(name)
            if spec is not None and spec.loader is not None:    # not a bare directory
                return spec
        return None


def _compiled_root() -> str | None:
    """The installed sqlglot's directory if it is compiled and every compiled module has
    its source beside it, else None. A build without the sources is left to be refused:
    loading part of it from source would mix the two."""
    spec = PathFinder.find_spec("sqlglot")
    if spec is None or not spec.submodule_search_locations:
        return None
    root = spec.submodule_search_locations[0]
    extensions = tuple(EXTENSION_SUFFIXES)
    if not any(os.path.exists(os.path.join(root, "parser" + suffix)) for suffix in extensions):
        return None
    for _here, _dirs, names in os.walk(root):
        for name in names:
            module = name.partition(".")[0]
            # `x__mypyc` is the code behind the extension `x`, and has no source of its own.
            if (name.endswith(extensions) and not module.endswith("__mypyc")
                    and module + ".py" not in names):
                return None
    return root


def use_source_sqlglot() -> None:
    """Have compiled sqlglot imported from its sources. Does nothing on pure sqlglot, or
    when sqlglot is imported already: whatever cannot be used is then refused by name."""
    if "sqlglot" in sys.modules or _installed():
        return
    try:
        root = _compiled_root()
    except OSError:
        return
    if root is not None:
        sys.meta_path.insert(0, SourceSqlglot(root))


def _installed() -> bool:
    return any(isinstance(finder, SourceSqlglot) for finder in sys.meta_path)


def console() -> int:
    """The installed command: `cli.console`, with sqlglot importable."""
    use_source_sqlglot()
    try:
        from sqlalign import cli
    except Exception as e:
        if not _installed():
            raise
        print(f"sqlalign: {REFUSAL} Its source could not be loaded: "
              f"{' '.join(f'{type(e).__name__}: {e}'.split())}", file=sys.stderr)
        return 2    # cli.EXIT_ERROR, which cannot be imported here
    return cli.console()


def start_worker() -> None:
    """What a `--jobs` worker runs first. A spawned one is a new interpreter: it needs the
    finder before anything imports sqlglot, and sqlglot's fallback warnings silenced."""
    use_source_sqlglot()
    from sqlalign import cli

    cli._quiet_sqlglot_fallbacks()
