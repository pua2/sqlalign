"""What runs in a release is fixed: each action by commit, each build tool by version and hash."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
USERS = [*sorted((ROOT / ".github" / "workflows").glob("*.yml")), ROOT / "action.yml"]
USES = re.compile(r"^\s*(?:- )?uses:\s*(.+)$", re.MULTILINE)
PINNED = re.compile(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}  # v\d+(\.\d+)+")
RELEASE = ROOT / "tools" / "release"


@pytest.mark.parametrize("path", USERS, ids=lambda p: p.name)
def test_every_action_is_used_by_commit(path):
    used = [u.strip() for u in USES.findall(path.read_text())]
    assert used
    assert [u for u in used if not u.startswith("./") and not PINNED.fullmatch(u)] == []


@pytest.mark.parametrize("name", ["build.txt", "twine.txt"])
def test_every_release_tool_has_one_version_and_a_hash(name):
    text = (RELEASE / name).read_text().replace("\\\n", " ")
    lines = [line for line in text.splitlines() if line and not line.startswith("#")]
    assert lines
    pinned = re.compile(r"[\w.-]+==[\w.]+ .*--hash=sha256:[0-9a-f]{64}")
    assert [line for line in lines if not pinned.match(line)] == []


def test_the_build_backend_is_pinned():
    """The one tool pyproject.toml names for the build, so a change of backend brings its pins."""
    project = (ROOT / "pyproject.toml").read_text()
    requires = re.search(r'^requires = \["([\w-]+)"\]$', project, re.MULTILINE)
    assert f"\n{requires[1]}==" in (RELEASE / "build.txt").read_text()
