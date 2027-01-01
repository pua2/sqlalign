"""What runs in a release is fixed: each action by commit, each build tool by version and hash."""
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parent.parent
USERS = [*sorted((ROOT / ".github" / "workflows").glob("*.y*ml")), ROOT / "action.yml"]
USES = re.compile(r"^\s*(?:- )?uses:\s*(.+)$", re.MULTILINE)
PINNED = re.compile(r"[\w.-]+/[\w./-]+@[0-9a-f]{40}  # v\d+(\.\d+)+")
RELEASE = ROOT / "tools" / "release"
WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"   # only in the public repository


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


@pytest.mark.skipif(not WORKFLOW.exists(), reason="the release workflow is not in this tree")
def test_the_release_uses_the_pins():
    jobs = yaml.safe_load(WORKFLOW.read_text())["jobs"]
    runs = {name: "\n".join(s.get("run", "") for s in job.get("steps", []))
            for name, job in jobs.items()}
    (uv,) = [s["with"] for s in jobs["build"]["steps"] if "setup-uv" in s.get("uses", "")]
    assert uv["enable-cache"] is False
    assert re.fullmatch(r"\d+\.\d+\.\d+", uv["version"])
    assert re.fullmatch(r"[0-9a-f]{64}", uv["checksum"])
    builds = re.findall(r".*\buv build\b.*", "\n".join(runs.values()))
    assert builds == ["uv build --build-constraints tools/release/build.txt --require-hashes"]
    install = "install --require-hashes --only-binary :all: -r tools/release/twine.txt"
    assert install in runs["check"]
    assert not re.search(r"\buvx\b|\buv tool\b", "\n".join(runs.values()))
    # Only what `build` recorded is uploaded, and only after the check.
    assert set(jobs["testpypi"]["needs"]) == {"build", "check"}
    steps = jobs["testpypi"]["steps"]
    assert steps[-2]["env"]["BUILT"] == "${{ needs.build.outputs.sha256 }}"
    assert '$have == "$BUILT"' in steps[-2]["run"]
    assert "gh-action-pypi-publish" in steps[-1]["uses"]
