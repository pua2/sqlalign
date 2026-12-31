"""Lint what sqlalign formats of `tests/corpus` with the config it generates (#349).

    uv run python tools/lint_corpus.py [--preset house|dbt ...] [--out DIR] [--limit N]

The statements sqlalign formats (a declined or verbatim statement is the author's text and is left
out), laid out one file per corpus file, linted under the generated `.sqlfluff` for the preset.
Reported, per preset: criterion (a), the findings of every `LT` rule, CP01 and CP04, which must be
none (the CP01 ones grouped by the word that is flagged, with a count and one example); and
criterion (b), the rules that find more in the output than in the same statements as written,
per rule code. It is slow (several minutes): not part of the test suite or CI. See
`tests/test_lint_clean_349.py` for the same criteria over the goldens, the kit and the field inputs.
"""
from __future__ import annotations

import argparse
import collections
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from sqlalign.formatter import format_sql  # noqa: E402
from sqlalign.splitter import script_statements  # noqa: E402
from sqlalign.sqlfluffconfig import sqlfluff_config  # noqa: E402
from sqlalign.style import preset_style  # noqa: E402

FOLDERS = {"sql-server-samples": "tsql", "amazon-redshift-utils": "redshift",
           "postgres-regress": "postgres", "jaffle-shop": "postgres",
           "dbt-expectations": "postgres"}


def decided_by_sqlalign(code: str) -> bool:
    return code.startswith("LT") or code in ("CP01", "CP04")


def lint(directory: Path) -> list[dict]:
    run = subprocess.run([sys.executable, "-m", "sqlfluff", "lint", ".", "--format", "json",
                          "--processes", "4"], cwd=directory, capture_output=True, text=True)
    out = []
    for entry in json.loads(run.stdout or "[]"):
        for v in entry["violations"]:
            out.append({**v, "file": Path(entry["filepath"]).name})
    return out


def run(preset: str, work: Path, limit: int | None) -> None:
    style = preset_style(preset)
    ours: collections.Counter = collections.Counter()
    examples: dict = {}
    delta: collections.Counter = collections.Counter()
    statements = 0
    for folder, dialect in FOLDERS.items():
        box_out, box_in = work / preset / folder / "out", work / preset / folder / "in"
        for box in (box_out, box_in):
            box.mkdir(parents=True, exist_ok=True)
            (box / ".sqlfluff").write_text(sqlfluff_config(style, dialect))
        files = sorted((ROOT / "tests" / "corpus" / folder).rglob("*.sql"))[:limit]
        for n, path in enumerate(files):
            ins, outs = [], []
            for statement in script_statements(path.read_text(errors="replace"), dialect):
                result = format_sql(statement, dialect, style)
                if result.declines or "verbatim" in result.outcomes or not result.text.strip():
                    continue
                ins.append(statement.strip("\n"))
                outs.append(result.text.rstrip("\n"))
            statements += len(ins)
            (box_in / f"{n}.sql").write_text("\n\n".join(ins) + "\n")
            (box_out / f"{n}.sql").write_text("\n\n".join(outs) + "\n")
        found_out, found_in = lint(box_out), lint(box_in)
        counts_in: collections.Counter = collections.Counter(
            (v["file"], v["code"]) for v in found_in)
        counts_out: collections.Counter = collections.Counter(
            (v["file"], v["code"]) for v in found_out)
        for v in found_out:
            if decided_by_sqlalign(v["code"]):
                text = (box_out / v["file"]).read_text().split("\n")[v["start_line_no"] - 1]
                word = text[v["start_line_pos"] - 1:].split()[0] if text.strip() else ""
                key = (v["code"], dialect, word.strip("(),;").lower())
                ours[key] += 1
                where = f"{folder}/{v['file']}:{v['start_line_no']}"
                examples.setdefault(key, f"{where}: {text.strip()[:90]}")
        for (name, code), n in counts_out.items():
            if not decided_by_sqlalign(code) and code not in ("PRS", "LXR", "TMP"):
                delta[(code, dialect)] += max(0, n - counts_in[(name, code)])
    print(f"## {preset}: {statements} formatted statements linted\n")
    print("### (a) findings sqlalign decides (must be none)\n")
    print("| rule | dialect | word | count | example |\n|---|---|---|---|---|")
    for key, n in ours.most_common():
        print(f"| {key[0]} | {key[1]} | `{key[2]}` | {n} | `{examples[key]}` |")
    print("\n### (b) more findings in the output than in the input\n")
    print("| rule | dialect | extra findings |\n|---|---|---|")
    for (code, dialect), n in sorted(delta.items()):
        if n:
            print(f"| {code} | {dialect} | {n} |")
    print()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--preset", action="append", default=None)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--limit", type=int, default=None, help="files per folder (for a trial)")
    args = parser.parse_args()
    work = args.out or Path(tempfile.mkdtemp(prefix="lint-corpus-"))
    for preset in args.preset or ["house", "dbt"]:
        run(preset, work, args.limit)


if __name__ == "__main__":
    main()
