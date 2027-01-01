"""CI splits the suite across machines and a release uploads the package already tested (#565).

What must not happen is a test nobody ran, or a file nobody tested, behind a green run.
"""
import hashlib
import io
import json
import os
import pathlib
import re
import subprocess
import sys
import tarfile
import zipfile

import pytest
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "tools"))

import check_parts  # noqa: E402
import check_release  # noqa: E402

CI = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text())["jobs"]


# ---- the parts add up ----

SUITE = """
import pytest

@pytest.mark.parametrize("n", range(20))
def test_quick(n):
    pass

@pytest.mark.slow
def test_left_out():
    pass

def test_skipped():
    pytest.skip("still counts as run")
"""


@pytest.fixture
def suite(tmp_path):
    """A small suite under this repository's own conftest."""
    (tmp_path / "conftest.py").write_text((ROOT / "tests" / "conftest.py").read_text())
    (tmp_path / "pytest.ini").write_text("[pytest]\nmarkers = slow: x\n")
    (tmp_path / "test_it.py").write_text(SUITE)

    def run(*args):
        # This test may itself be running in a pytest-xdist worker.
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTEST_")}
        env["PYTHONPATH"] = str(ROOT / "src")
        return subprocess.run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-m", "not slow",
             *args],
            cwd=tmp_path, env=env, capture_output=True, text=True, timeout=120)

    return run


@pytest.mark.parametrize("split", [[], ["-n", "2", "--dist", "worksteal"]], ids=["one", "xdist"])
def test_three_parts_run_every_test_once(suite, tmp_path, split):
    files = [str(tmp_path / f"ran-{k}.json") for k in (1, 2, 3)]
    for k, file in enumerate(files, 1):
        done = suite("--part", f"{k}/3", "--ids", file, *split)
        assert done.returncode == 0, done.stdout + done.stderr
    parts = [json.loads(pathlib.Path(file).read_text()) for file in files]
    assert check_parts.problems(parts) == []
    assert [len(part["finished"]) for part in parts] == [7, 7, 7]
    assert len(parts[0]["collected"]) == 21
    assert not [test for test in parts[0]["collected"] if "left_out" in test]
    assert check_parts.main(files) == 0 and check_parts.main(files[:2]) == 1


def test_a_run_that_stops_early_is_incomplete(suite, tmp_path):
    (tmp_path / "test_it.py").write_text("def test_a():\n    assert 0\n\ndef test_b():\n    pass\n")
    assert suite("-x", "--ids", str(tmp_path / "ran.json")).returncode == 1
    (found,) = check_parts.problems([json.loads((tmp_path / "ran.json").read_text())])
    assert found == "1 never finished, first: test_it.py::test_b"


@pytest.mark.parametrize("part", ["0/3", "4/3", "1", "1/0", "a/b", ""])
def test_a_part_that_does_not_exist_is_refused(suite, part):
    done = suite("--part", part)
    assert done.returncode == 4 and "--part needs K/N" in done.stderr


def part(k, of=2, collected=("a", "b"), finished=None):
    return {"part": k, "of": of, "collected": list(collected),
            "finished": list(collected[k - 1::of] if finished is None else finished)}


@pytest.mark.parametrize("parts, found", [
    ([part(1), part(2)], []),
    ([], ["no parts given"]),
    ([part(1)], ["expected parts [1, 2], got [1]"]),
    ([part(1), part(1)], ["expected parts [1, 2], got [1, 1]"]),
    ([part(1), part(2, of=3)], ["the parts disagree about how many there are: [2, 3]"]),
    ([part(1), part(2, finished=[])], ["1 never finished, first: b"]),
    ([part(1), part(2, finished=["b", "a"])], ["1 ran more than once, first: a"]),
    ([part(1), part(2, finished=["b", "c"])], ["1 ran but was not collected, first: c"]),
    ([part(1, collected=[]), part(2, collected=[])], ["nothing was collected"]),
    ([part(1, of=1, collected=["a", "a"], finished=["a"])], ["two collected tests share a name"]),
    ([part(1), part(2, collected=["b", "a"], finished=["b"])],
     ["part 2 collected a different suite from part 1"]),
])
def test_what_makes_a_split_run_incomplete(parts, found):
    assert check_parts.problems(parts) == found


# ---- the workflow asks for the parts it checks ----

@pytest.mark.parametrize("job", ["test", "sqlglot-newest"])
def test_every_part_the_workflow_starts_is_one_of_the_total(job):
    text = json.dumps(CI[job])
    parts = CI[job]["strategy"]["matrix"]["part"]
    (total,) = re.findall(r"--part \$\{\{ matrix\.part \}\}/(\d+) --ids", text)
    assert parts == list(range(1, int(total) + 1))
    # Outside the checkout: a test refuses a file it does not know at the repository root.
    assert '--ids \\"$RUNNER_TEMP/ran.json\\"' in text
    assert "${{ runner.temp }}/ran.json" in [s.get("with", {}).get("path")
                                             for s in CI[job]["steps"]]


def test_the_check_covers_every_split_run():
    check = CI["test-complete"]
    assert set(check["needs"]) == {name for name, job in CI.items() if "--part" in json.dumps(job)}
    pythons = re.findall(r"'([\d. ]+)'", check["env"]["PYTHONS"])
    matrix = re.findall(r"fromJSON\('(\[.*?\])'\)", CI["test"]["strategy"]["matrix"]["python"])
    assert [p.split() for p in pythons] == [json.loads(m) for m in matrix]
    script = [line.strip() for line in check["steps"][-1]["run"].splitlines()]
    assert "for run in $PYTHONS newest; do" in script
    assert 'python3 tools/check_parts.py ran-"$run"-*/ran.json' in script


def test_no_failure_in_a_split_run_or_its_check_is_ignored():
    for name in ("test", "sqlglot-newest", "test-complete"):
        text = json.dumps(CI[name])
        assert "continue-on-error" not in text and "|| true" not in text, name
        assert "if" not in CI[name], name


def test_every_job_has_a_time_limit():
    assert [name for name, job in CI.items() if "timeout-minutes" not in job] == []


# ---- only the tested package is published ----

def package(dist, version="1.2.3", inside=None):
    """A wheel and an sdist with nothing in them but their metadata."""
    dist.mkdir(exist_ok=True)
    text = f"Metadata-Version: 2.4\nName: sqlalign\nVersion: {inside or version}\n".encode()
    with zipfile.ZipFile(dist / f"sqlalign-{version}-py3-none-any.whl", "w") as wheel:
        wheel.writestr(f"sqlalign-{version}.dist-info/METADATA", text)
    with tarfile.open(dist / f"sqlalign-{version}.tar.gz", "w:gz") as sdist:
        entry = tarfile.TarInfo(f"sqlalign-{version}/PKG-INFO")
        entry.size = len(text)
        sdist.addfile(entry, io.BytesIO(text))
    return {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in dist.iterdir()}


def test_the_package_on_testpypi_is_accepted(tmp_path, monkeypatch, capsys):
    uploaded = package(tmp_path / "dist")
    monkeypatch.setattr(check_release, "on_testpypi", lambda version: {"1.2.3": uploaded}[version])
    assert check_release.main(str(tmp_path / "dist"), "v1.2.3") == 0
    assert "v1.2.3 is the package that was tested" in capsys.readouterr().out


def test_a_refusal_fails_the_command_and_says_why(tmp_path, monkeypatch, capsys):
    package(tmp_path / "dist")
    monkeypatch.setattr(check_release, "on_testpypi", lambda version: {})
    assert check_release.main(str(tmp_path / "dist"), "v1.2.3") == 1
    assert "refusing: TestPyPI has []" in capsys.readouterr().err


def test_a_different_file_is_refused(tmp_path):
    uploaded = package(tmp_path / "dist")
    name = "sqlalign-1.2.3.tar.gz"
    found = check_release.problems(tmp_path / "dist", "v1.2.3", {**uploaded, name: "0" * 64})
    assert found == [f"{name} is {uploaded[name]}, TestPyPI has {'0' * 64}"]


def test_a_file_testpypi_does_not_have_is_refused(tmp_path):
    uploaded = package(tmp_path / "dist")
    del uploaded["sqlalign-1.2.3.tar.gz"]
    (found,) = check_release.problems(tmp_path / "dist", "v1.2.3", uploaded)
    assert found.startswith("TestPyPI has ['sqlalign-1.2.3-py3-none-any.whl'], expected")


@pytest.mark.parametrize("tag", ["v1.2.4", "1.2.3", "v", "main", ""])
def test_another_tag_is_refused(tmp_path, tag):
    uploaded = package(tmp_path / "dist")
    assert len(check_release.problems(tmp_path / "dist", tag, uploaded)) == 1


def test_a_version_inside_that_differs_from_the_name_is_refused(tmp_path):
    uploaded = package(tmp_path / "dist", inside="1.2.2")
    assert check_release.problems(tmp_path / "dist", "v1.2.3", uploaded) == [
        "sqlalign-1.2.3-py3-none-any.whl says it is version 1.2.2",
        "sqlalign-1.2.3.tar.gz says it is version 1.2.2"]


def test_an_extra_file_is_refused(tmp_path):
    uploaded = package(tmp_path / "dist")
    (tmp_path / "dist" / "notes.txt").write_text("x")
    (found,) = check_release.problems(tmp_path / "dist", "v1.2.3", uploaded)
    assert "notes.txt" in found
