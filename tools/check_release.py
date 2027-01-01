"""Say whether a built package may go to PyPI: is it the one that was tested?

    python tools/check_release.py dist v1.8.0

`dist` holds the package the tag's own release run built after its tests passed, and
uploaded to TestPyPI. It may be published when it is one wheel and one sdist, the tag, the
file names and the version inside each file agree, and TestPyPI has the same two files with
the same SHA-256. Anything else exits 1 and names what is wrong: a version number on PyPI can
never be used again.
"""
import email
import hashlib
import json
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

NAME = "sqlalign"
INDEX = "https://test.pypi.org/pypi/{name}/{version}/json"


def packaged_version(path: Path) -> str:
    """The version in the package's own metadata."""
    if path.suffix == ".whl":
        with zipfile.ZipFile(path) as wheel:
            (name,) = [n for n in wheel.namelist() if n.endswith(".dist-info/METADATA")]
            text = wheel.read(name)
    else:
        with tarfile.open(path) as sdist:
            (name,) = [n for n in sdist.getnames()
                       if n.count("/") == 1 and n.endswith("/PKG-INFO")]
            text = sdist.extractfile(name).read()
    return email.message_from_bytes(text)["Version"]


def problems(dist: Path, tag: str, uploaded: dict[str, str]) -> list[str]:
    """What keeps `dist` from being published as `tag`; empty when nothing does.
    `uploaded` is each file name TestPyPI has for the version, with its SHA-256."""
    version = tag.removeprefix("v")
    if version == tag or not version:
        return [f"not a version tag: {tag!r}"]
    want = {f"{NAME}-{version}-py3-none-any.whl", f"{NAME}-{version}.tar.gz"}
    have = {path.name for path in dist.iterdir()}
    if have != want:
        return [f"expected {sorted(want)}, got {sorted(have)}"]
    found = []
    if set(uploaded) != want:
        found.append(f"TestPyPI has {sorted(uploaded)}, expected {sorted(want)}")
    for name in sorted(want):
        path = dist / name
        inside = packaged_version(path)
        if inside != version:
            found.append(f"{name} says it is version {inside}")
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        if name in uploaded and uploaded[name] != digest:
            found.append(f"{name} is {digest}, TestPyPI has {uploaded[name]}")
    return found


def on_testpypi(version: str) -> dict[str, str]:
    with urllib.request.urlopen(INDEX.format(name=NAME, version=version), timeout=30) as reply:
        return {f["filename"]: f["digests"]["sha256"] for f in json.load(reply)["urls"]}


def main(dist: str, tag: str) -> int:
    found = problems(Path(dist), tag, on_testpypi(tag.removeprefix("v")))
    for line in found:
        print(f"refusing: {line}", file=sys.stderr)
    if not found:
        print(f"{tag} is the package that was tested and is on TestPyPI")
    return 1 if found else 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        sys.exit("usage: python tools/check_release.py <dist directory> <tag>")
    sys.exit(main(*sys.argv[1:]))
