"""An on-disk cache of what formatting a file produced.

Formatting is a pure function of the input text and the settings, and it is the
slow part of a run, so a file that has not changed since the last run need not be
formatted again. The cache holds the whole `FormatResult` (text, warnings and
declines), so a hit reports exactly what a miss would have, warnings and
`--report` counts included.

An entry is found by a hash of everything that can change the answer: the
sqlalign version and the installed code, the sqlglot version, the dialect, every
resolved style setting, the line ranges and line ending, and the input itself.
Nothing in an entry needs to be checked against anything else, so a stale entry
is never read: it is simply never asked for. For the same reason the cache is
safe to delete at any time, and it is never inside the repository.
"""
from __future__ import annotations

import contextlib
import dataclasses
import hashlib
import hmac
import json
import os
import re
import stat as stat_module
import sys
import tempfile
import time
from functools import cache
from pathlib import Path

from sqlalign import sqlcache
from sqlalign.formatter import Decline, FormatResult
from sqlalign.scan import split_prefix
from sqlalign.splitter import GO_SEPARATOR

ENV_DIR = "SQLALIGN_CACHE_DIR"
ENV_SECRET = "SQLALIGN_CACHE_SECRET"

# Entries no run has asked for in this long are deleted, at most once a day, so
# the directory does not grow without limit as files and settings change.
_EXPIRY_SECONDS = 30 * 24 * 3600
_SWEEP_EVERY_SECONDS = 24 * 3600
_SWEPT = ".swept"

# The standard marker (https://bford.info/cachedir/) that says a directory is a
# cache. Only a directory that carries it is ever swept, so `--cache-dir` pointed
# at a folder of someone's files cannot delete any of them.
_TAG = "CACHEDIR.TAG"
_TAG_TEXT = ("Signature: 8a477f597d28d172789f06886806bc55\n"
             "# This directory holds sqlalign's cache of formatted results.\n"
             "# It is safe to delete.\n")
# What the cache itself writes: `ab/<62 hex>.json`, and the temporary file of a
# write that was cut off. Nothing else in the directory is ours to delete.
_ENTRY = re.compile(r"[0-9a-f]{62}\.json|tmp[A-Za-z0-9_]{8}\.tmp")
_SHARD = re.compile(r"[0-9a-f]{2}")

# Bumped when the shape of an entry changes.
_LAYOUT = 1


def default_dir() -> Path | None:
    """The cache directory when none is given: `$SQLALIGN_CACHE_DIR`, else the
    platform's per-user cache location. None on Windows, where the standard
    library cannot check who owns a directory: the cache is opt-in there."""
    override = os.environ.get(ENV_DIR)
    if override:
        return Path(override)
    if sys.platform == "win32":
        return None
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Caches" / "sqlalign"
    return Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "sqlalign"


def _state_dir() -> Path:
    if sys.platform == "win32":
        base = Path(os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming")
        return base / "sqlalign"
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "sqlalign"
    return Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state") / "sqlalign"


MIN_SECRET = 32       # bytes, for the key file and for `$SQLALIGN_CACHE_SECRET`


def _read_key(path: Path) -> bytes:
    """The key in `path`, stripped. Raises FileNotFoundError when there is none
    and OSError when the file is not ours alone (POSIX owner and mode)."""
    if os.name == "posix":
        info = path.stat()
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise OSError(f"{path} must be owned by you and readable by no one else")
    return path.read_bytes().strip()


def load_secret() -> bytes:
    """The key every cache entry is signed with.

    `$SQLALIGN_CACHE_SECRET` if set (so CI can restore a cache another job wrote;
    at least 32 characters, else it is refused rather than replaced), else a
    random key kept in the user's state directory, outside the cache and readable
    by the user alone. It is written to a temporary file and linked into place, so
    an interrupted first run leaves no empty key; a key file of ours that is empty
    or short is replaced. Whoever can write the cache directory but cannot read
    this key cannot make an entry that is believed. Raises OSError when there is
    no usable key.
    """
    override = os.environ.get(ENV_SECRET)
    if override:
        if len(override.encode("utf-8")) < MIN_SECRET:
            raise OSError(f"${ENV_SECRET} must be at least {MIN_SECRET} characters")
        return override.encode("utf-8")
    path = _state_dir() / "cache-secret"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        secret = _read_key(path)
        missing = False
    except FileNotFoundError:
        secret, missing = b"", True
    if len(secret) < MIN_SECRET:
        descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix="key", suffix=".tmp")
        try:
            with os.fdopen(descriptor, "wb") as f:
                f.write(os.urandom(32).hex().encode("ascii"))
                f.flush()
                os.fsync(f.fileno())
            if missing:
                with contextlib.suppress(FileExistsError):
                    os.link(temporary, path)        # never over a key made meanwhile
            else:
                os.replace(temporary, path)
        finally:
            with contextlib.suppress(OSError):
                os.unlink(temporary)
        secret = _read_key(path)
    if len(secret) < MIN_SECRET:
        raise OSError(f"{path} is too short to be a key")
    return secret


@cache
def _code_fingerprint() -> str:
    """The versions and the installed code that decide what a format produces.

    The package's own files are included by name, size and modification time, not
    only the version number: a checkout that changes the formatter without
    changing the version must not be answered from entries the old code wrote.
    """
    import sqlglot

    from sqlalign import __version__

    root = Path(__file__).parent
    files = []
    for path in sorted(root.rglob("*.py")):
        stat = path.stat()
        files.append(f"{path.relative_to(root).as_posix()}:{stat.st_size}:{stat.st_mtime_ns}")
    return "\n".join([f"layout {_LAYOUT}", f"sqlalign {__version__}",
                      f"sqlglot {sqlglot.__version__}", *files])


def _settings_key(style) -> str:
    def plain(value):
        if isinstance(value, (set, frozenset)):
            return sorted(value)
        raise TypeError(type(value).__name__)

    return json.dumps(dataclasses.asdict(style), sort_keys=True, default=plain)


def key(original: str, dialect: str, style, line_ranges, line_ending: str) -> str:
    digest = hashlib.sha256()
    for part in (_code_fingerprint(), dialect, _settings_key(style),
                 repr(line_ranges), line_ending):
        digest.update(part.encode("utf-8"))
        digest.update(b"\0")
    digest.update(original.encode("utf-8", errors="surrogatepass"))
    return digest.hexdigest()


def holds(original: str, result: FormatResult, dialect: str, style) -> bool:
    """Whether a stored result may be served: its text is the input's, or every statement
    of it passes the token guard against the input again, as a miss would have. A result
    that does not (a routine or block the guard checks only while laying it out, a
    statement sqlglot cannot read) is formatted afresh, so what the cache hands back is
    always something the guard has passed."""

    from sqlalign import tokenguard, tsqlbody
    from sqlalign.casing import parse_dialect
    from sqlalign.equality import file_opaque_equal
    from sqlalign.splitter import split_statements

    if result.text == original:
        return True
    if not file_opaque_equal(original, result.text, dialect):
        return False
    before, after = split_statements(original, dialect), split_statements(result.text, dialect)
    if len(before) != len(after):
        return False
    for one, two in zip(before, after, strict=True):
        if one == two:
            continue
        head = split_prefix(one)[1]
        if dialect == "tsql":
            head = _GO_LINE.sub("", head)
            one, two = _GO_LINE.sub("", one), _GO_LINE.sub("", two)
            if any(check(head) for check in (tsqlbody.is_procedure, tsqlbody.is_function,
                                             tsqlbody.is_trigger, tsqlbody.is_block)):
                return False
        try:
            trees = sqlcache.parse(one, read=parse_dialect(dialect))
            if tokenguard.first_change(one, two, dialect, style, trees) is not None:
                return False
        except Exception:                            # anything the guard cannot judge
            return False
    return True


_GO_LINE = re.compile(rf"(?im)^[ \t]*{GO_SEPARATOR}\r?$")


class Cache:
    """Reads and writes entries under one directory. Every failure to read or
    write is swallowed: the cache can only make a run faster, never break it."""

    def __init__(self, directory: Path, secret: bytes):
        self.directory = directory
        self.secret = secret

    def _mac(self, entry_key: str, payload: dict) -> str:
        """The signature of an entry, bound to its key so a valid entry cannot be
        moved to another file's name."""
        body = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode(
            "utf-8", errors="surrogatepass")
        return hmac.new(self.secret, entry_key.encode("ascii") + b"\0" + body,
                        hashlib.sha256).hexdigest()

    def refusal(self) -> str | None:
        """Why this directory must not be used, or None. Creates it (0700) and
        marks it as a cache when it did not exist or was empty.

        One that another user owns, or that group or others can write to, is not
        used at all (POSIX; there is no owner check on Windows, so the cache is
        off there unless a directory is named). Entries are believed only with a
        valid signature (see `get`), so this is the second lock, not the only one.
        """
        try:
            existed = self.directory.is_dir()
            empty = existed and not any(self.directory.iterdir())
            self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
            if os.name == "posix":
                stat = self.directory.stat()
                if stat.st_uid != os.getuid():
                    return f"{self.directory} is not owned by you"
                if stat.st_mode & 0o022:
                    return f"{self.directory} is writable by group or others"
            if not existed or empty:
                (self.directory / _TAG).write_text(_TAG_TEXT, encoding="ascii")
        except OSError as e:
            return f"{self.directory}: {e.strerror or e}"
        return None

    def _path(self, entry_key: str) -> Path:
        return self.directory / entry_key[:2] / f"{entry_key[2:]}.json"

    def get(self, entry_key: str) -> FormatResult | None:
        """The entry for `entry_key`, or None.

        An entry is believed because it is signed: only this sqlalign, under this
        user's key, writes one, and only after a fresh format that passed every
        check. The signature covers the whole entry and its key (and the key
        covers the versions, options and input), so one cannot be edited or
        renamed. An entry with no valid signature, bad JSON or the wrong shape is
        deleted and counts as a miss: a planted or damaged file costs a format.
        """
        path = self._path(entry_key)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            mac = data.pop("mac")
            if not (isinstance(mac, str)
                    and hmac.compare_digest(mac, self._mac(entry_key, data))):
                raise ValueError("not signed by this user")
            result = FormatResult(
                data["text"], list(data["warnings"]), int(data["statements"]),
                tuple(Decline(kind, reason) for kind, reason in data["declines"]),
                tuple(data["outcomes"]))
            if not (isinstance(result.text, str)
                    and all(isinstance(w, str) for w in result.warnings)
                    and all(isinstance(d.kind, str) and isinstance(d.reason, str)
                            for d in result.declines)
                    and all(isinstance(o, str) for o in result.outcomes)):
                raise TypeError("wrong shape")
        except FileNotFoundError:
            return None
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            with contextlib.suppress(OSError):
                path.unlink()
            return None
        with contextlib.suppress(OSError):
            os.utime(path)          # a hit keeps the entry from expiring
        return result

    def put(self, entry_key: str, result: FormatResult) -> None:
        # A bug in sqlalign is not a result worth remembering: the next release
        # may not have it, and the key does not change until it does.
        if any(d.kind == "error" for d in result.declines):
            return
        path = self._path(entry_key)
        body = {
            "text": result.text, "warnings": list(result.warnings),
            "statements": result.statements,
            "declines": [[d.kind, d.reason] for d in result.declines],
            "outcomes": list(result.outcomes)}
        payload = json.dumps({"mac": self._mac(entry_key, body), **body}, ensure_ascii=False)
        name = None
        try:
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            handle, name = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
            with os.fdopen(handle, "w", encoding="utf-8", errors="surrogatepass") as f:
                f.write(payload)
            os.replace(name, path)
        except OSError:
            if name is not None:
                with contextlib.suppress(OSError):
                    os.unlink(name)

    def sweep(self) -> None:
        """Delete entries not read or written for 30 days, at most once a day.

        Only in a directory that carries the cache marker, and only files named
        like entries (or the temporary file of an interrupted write), one level
        down in a two-hex-digit folder.
        """
        marker = self.directory / _SWEPT
        now = time.time()
        try:
            if not (self.directory / _TAG).read_text(encoding="ascii").startswith(
                    _TAG_TEXT.split("\n", 1)[0]):
                return
            if now - marker.stat().st_mtime < _SWEEP_EVERY_SECONDS:
                return
        except FileNotFoundError as e:
            if Path(e.filename or "") != marker:
                return                      # no marker file: not ours
        except (OSError, UnicodeDecodeError):
            return
        try:
            marker.touch()
            for shard in self.directory.iterdir():
                # Links are never followed or removed: lstat, not stat.
                if not _SHARD.fullmatch(shard.name) or not stat_module.S_ISDIR(
                        shard.lstat().st_mode):
                    continue
                for entry in shard.iterdir():
                    info = entry.lstat()
                    if (_ENTRY.fullmatch(entry.name) and stat_module.S_ISREG(info.st_mode)
                            and now - info.st_mtime > _EXPIRY_SECONDS):
                        entry.unlink(missing_ok=True)
        except OSError:
            pass
