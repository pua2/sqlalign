"""Say whether the parts of a split test run add up to the whole suite.

    python tools/check_parts.py ran-1.json ran-2.json ran-3.json

Each file is what one `pytest --part K/N --ids FILE` run wrote: every test it collected
before the split, and every test that finished. The parts are complete when they all
collected the same tests, parts 1 to N are each there once, and every collected test
finished in exactly one of them. Anything else exits 1 and names what is wrong. A failed
test still counts as finished here: pytest's own exit code reports it.
"""
import json
import sys
from collections import Counter
from pathlib import Path


def problems(parts: list[dict]) -> list[str]:
    """What keeps `parts` from being one complete run; empty when nothing does."""
    if not parts:
        return ["no parts given"]
    sizes = {part["of"] for part in parts}
    if len(sizes) != 1:
        return [f"the parts disagree about how many there are: {sorted(sizes)}"]
    want = list(range(1, sizes.pop() + 1))
    have = sorted(part["part"] for part in parts)
    if have != want:
        return [f"expected parts {want}, got {have}"]

    whole = parts[0]["collected"]
    found = []
    if not whole:
        found.append("nothing was collected")
    if len(set(whole)) != len(whole):
        found.append("two collected tests share a name")
    for part in parts[1:]:
        if part["collected"] != whole:
            found.append(f"part {part['part']} collected a different suite from part "
                         f"{parts[0]['part']}")
    finished = Counter(test for part in parts for test in part["finished"])
    for label, tests in (
            ("never finished", [test for test in whole if test not in finished]),
            ("ran more than once", [test for test, times in finished.items() if times > 1]),
            ("ran but was not collected", sorted(finished.keys() - set(whole)))):
        if tests:
            found.append(f"{len(tests)} {label}, first: {tests[0]}")
    return found


def main(paths: list[str]) -> int:
    parts = [json.loads(Path(path).read_text(encoding="utf-8")) for path in paths]
    found = problems(parts)
    for line in found:
        print(f"incomplete: {line}", file=sys.stderr)
    if not found:
        print(f"complete: {len(parts[0]['collected'])} tests in {len(parts)} part(s)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
