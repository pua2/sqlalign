"""Measure how long sqlalign takes over a repository-sized tree.

    uv run python tools/benchmark.py [--files N]

The question this exists to answer is whether formatting is slow enough to be
worth parallelising. Publishing the numbers is the point: "fast enough" is a
claim, and a claim about performance with no measurement behind it is the kind
of thing that quietly stops being true.

A synthetic tree is built from the vendored corpus plus the samples, so the
input is SQL of realistic shape rather than one statement repeated. Timing is
end-to-end through the CLI -- interpreter start, imports, walking the tree and
writing results -- because that is what a user waits for, and a figure that
excludes startup flatters the tool.
"""
from __future__ import annotations

import argparse
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = pathlib.Path(__file__).resolve().parent.parent


_FROM = re.compile(r"\b(from|join)\s+([A-Za-z_]\w*)", re.IGNORECASE)


def _sources() -> list[str]:
    files = sorted((ROOT / "tests" / "corpus").rglob("*.sql"))
    files += [ROOT / "samples" / "queries.sql"]
    texts = [f.read_text(errors="replace") for f in files]
    if not texts:
        sys.exit("no corpus found; run tools/fetch_corpus.py")
    return texts


def _build_tree(root: pathlib.Path, count: int, texts: list[str]) -> int:
    """A tree of `count` files, spread over directories like a real project."""
    size = 0
    for i in range(count):
        directory = root / f"models/{i // 50:02d}"
        directory.mkdir(parents=True, exist_ok=True)
        # Every file gets table names of its own: a tree of repeated files would
        # let the per-statement caches answer for all but the first of each.
        body = _FROM.sub(rf"\1 \2_{i}", texts[i % len(texts)])
        (directory / f"model_{i:04d}.sql").write_text(body)
        size += len(body)
    return size


def _plpgsql_function(statements: int) -> str:
    """A plpgsql function of about `statements * 4` lines: control flow, DML and
    queries, the shape of a real ETL routine. Generic names throughout."""
    body = []
    for i in range(statements):
        body.append(f"""    if v_total > {i} then
        insert into dst_{i % 7} (id, name, amount) select s.id, s.name, s.amount """
                    f"""from src_{i % 5} s where s.amount > {i} and s.kind = 'k{i}';
        update dst_{i % 7} set amount = amount + {i} where id = v_total;
    end if;""")
    return ("create or replace function etl.run(p_limit int) returns int language plpgsql as $$\n"
            "declare v_total int := 0;\nbegin\n" + "\n".join(body)
            + "\n    return v_total;\nend;\n$$;\n")


def _tsql_procedure(statements: int) -> str:
    """A T-SQL procedure of about `statements * 5` lines."""
    body = []
    for i in range(statements):
        body.append(f"""    if @total > {i}
    begin
        insert into dbo.dst_{i % 7} (id, name, amount) select s.id, s.name, s.amount """
                    f"""from dbo.src_{i % 5} s where s.amount > {i} and s.kind = 'k{i}'
        update dbo.dst_{i % 7} set amount = amount + {i} where id = @total
    end""")
    return ("create procedure dbo.run @limit int as\nbegin\n    set nocount on\n"
            "    declare @total int = 0\n" + "\n".join(body) + "\nend\n")


def _time_bodies(statements: int = 500) -> list[tuple[str, int, float]]:
    """Seconds to format one routine body in-process, per dialect, best of 3."""
    from sqlalign.formatter import format_sql
    cases = [("plpgsql function", "postgres", _plpgsql_function(statements)),
             ("T-SQL procedure", "tsql", _tsql_procedure(statements))]
    rows = []
    for label, dialect, sql in cases:
        best = float("inf")
        for _ in range(3):
            start = time.perf_counter()
            format_sql(sql, dialect)
            best = min(best, time.perf_counter() - start)
        rows.append((label, sql.count("\n") + 1, best))
    return rows


def _time(command: list[str], cwd: pathlib.Path) -> float:
    start = time.perf_counter()
    subprocess.run(command, cwd=cwd, capture_output=True)
    return time.perf_counter() - start


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--files", type=int, default=500,
                        help="how many SQL files to generate (default 500)")
    args = parser.parse_args()

    texts = _sources()
    executable = shutil.which("sqlalign") or str(pathlib.Path(sys.executable).parent / "sqlalign")

    with tempfile.TemporaryDirectory() as tmp:
        tree = pathlib.Path(tmp)
        size = _build_tree(tree, args.files, texts)

        version = subprocess.run([executable, "--version"], capture_output=True,
                                 text=True).stdout.strip()
        startup = min(_time([executable, "--version"], tree) for _ in range(5))
        check = _time([executable, "--check", "."], tree)
        write = _time([executable, "."], tree)

    print(f"{version} · Python {sys.version.split()[0]} · {sys.platform}")
    print(f"{args.files} files, {size / 1024 / 1024:.1f} MB\n")
    print(f"  --check      {check:7.2f} s   {args.files / check:6.0f} files/s")
    print(f"  rewrite      {write:7.2f} s   {args.files / write:6.0f} files/s")
    print(f"  startup      {startup:7.3f} s   (interpreter, imports, argument parsing)\n")

    print("  routine bodies, formatted in-process (best of 3):")
    for label, lines, seconds in _time_bodies():
        print(f"    {label:<17} {lines:>6,} lines {seconds:7.2f} s")
    print()

    per_file = (check - startup) / args.files
    for scale in (1_000, 10_000):
        print(f"  projected {scale:>6,} files: {startup + per_file * scale:6.1f} s")


if __name__ == "__main__":
    main()
