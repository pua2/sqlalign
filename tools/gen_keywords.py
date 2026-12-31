"""Write `src/sqlalign/keywords.py`: the words each dialect's grammar is written in.

    uv run python tools/gen_keywords.py            # rewrite the module
    uv run python tools/gen_keywords.py --check    # exit 1 when it is out of date

The token guard lets `keyword_case` change a word only when it is one of these. The
set is checked in, so it is the same under every sqlglot version and needs no
sqlglot source at run time; this script is how it is rebuilt, under the sqlglot
the lockfile pins. A new release is read, reviewed in the diff and committed, never
followed silently.

What goes in, per dialect:

* the dialect's own tokenizer keywords, which sqlglot builds from the vendor's
  keyword documentation;
* the words the parser matches by text, which the tokenizer reads as plain names
  (`ROWS`, `UNBOUNDED`, `CONFLICT`, `RETURNS`), read from the parser source;
* the privileges `GRANT` names and the date parts. The words a `$$` body's own
  statements are written in (`RAISE`, `RETURN`, `EXIT`) are not here: `sqlalign.bodycase`
  says which words of a body are keywords, by position.

What stays out: anything that is not a plain word (operators, template markers),
a built-in function's name (a call is judged as a call), and `COMMON_NAMES`: words
sqlglot's source quotes and authors use as names for columns, variables and types.
A name the formatter must not recase belongs to no keyword list.
"""
from __future__ import annotations

import argparse
import inspect
import pathlib
import re
import sys

import sqlglot

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from sqlalign.casing import is_builtin_function  # noqa: E402
from sqlalign.style import SUPPORTED_DIALECTS  # noqa: E402

OUT = ROOT / "src" / "sqlalign" / "keywords.py"

# What `GRANT` names beyond the privileges that are keywords anyway (Postgres,
# "GRANT": https://www.postgresql.org/docs/current/sql-grant.html).
PRIVILEGES = frozenset({"USAGE", "EXECUTE", "REFERENCES", "TRIGGER", "TRUNCATE", "CONNECT",
                        "TEMPORARY", "TEMP"})

# Words an author calls a column, a variable, a type or a key, and sqlglot's parser
# source quotes anyway (in an error message, a dictionary of option names, a list
# of properties). Recasing one is a rename, so none of them is a keyword here.
# Where the tokenizer has a token type for one (`TYPE`, `TEXT`, `DATE`), the guard
# never asks this list. `DATA`, `KEY`, `SOURCE` and `TARGET` are keywords in a few
# places, which the guard names (`_KEYWORD_AFTER`).
COMMON_NAMES = frozenset("""
    NAME TYPE VALUE LEVEL DATA KEY TEXT ROLE COMMENT SOURCE TARGET DATE COUNT MODE
""".split())

# Grammar words that are also the name of a built-in function, or that sqlglot's
# parser quotes only in a dictionary the filters would miss: the function filter
# below would drop them. Each was checked against a statement that uses it
# (`tests/test_keyword_audit.py`). Isolation levels, T-SQL table hints, the clause
# words of `SEARCH`, `VERSION AS OF`, `FOR SYSTEM_TIME`, `MATCH FULL`, `ZORDER BY`,
# `TABLESAMPLE BERNOULLI`, Redshift's `BACKUP YES` and `AUTO REFRESH YES`, and the
# `IF` of `IF EXISTS` and `IF NOT EXISTS`.
CASED = frozenset("""
    LAST FIRST IDENTITY ENCODE COMPRESS INT UNCOMMITTED SNAPSHOT SCOPED RELEASE SUBSET
    AGGREGATE COLUMNS COMPLETE DIRECTORY MATCH PATH SEARCH VERSION IDENTIFIER FORCE INTERACTIVE
    NOEXPAND NOLOCK PAGLOCK READCOMMITTED READPAST READUNCOMMITTED REPEATABLEREAD ROWLOCK
    SYSTEM_TIME TABLOCK TABLOCKX UPDLOCK XLOCK ZORDER BERNOULLI YES IF
""".split()) - COMMON_NAMES

# sqlglot's own misspellings, which the parser quotes and no dialect has.
TYPOS = frozenset({"UNCOMITTED"})

_PLAIN_WORD = re.compile(r"[A-Z][A-Z0-9_]*")
_QUOTED_UPPER = re.compile(r"[\"']([A-Z][A-Z0-9_ ]+)[\"']")


def _parser_words(dialect: str) -> set[str]:
    """The upper-case words quoted anywhere in the dialect's parser source."""
    parsing = sqlglot.Dialect.get_or_raise(dialect)
    words: set[str] = set()
    for cls in parsing.parser_class.__mro__:
        module = sys.modules.get(cls.__module__)
        if module is None or not module.__name__.startswith("sqlglot"):
            continue
        for found in _QUOTED_UPPER.findall(inspect.getsource(module)):
            words.update(w for w in found.split() if len(w) > 1)
    return words


def keywords(dialect: str) -> frozenset[str]:
    parsing = sqlglot.Dialect.get_or_raise(dialect)
    words = {k for k in parsing.tokenizer_class.KEYWORDS if " " not in k}
    words |= PRIVILEGES | _parser_words(dialect) | CASED
    parts = parsing.DATE_PART_MAPPING
    dates = {str(w).upper() for w in (*parts, *parts.values(), *parsing.VALID_INTERVAL_UNITS)}
    words |= dates
    # Words that are also a built-in's name, and so are dropped as one, unless they
    # are a keyword the dialect documents or one the formatter cases as a keyword.
    exempt = set(parsing.tokenizer_class.KEYWORDS) | PRIVILEGES | dates | CASED
    return frozenset(
        w for w in words
        if _PLAIN_WORD.fullmatch(w) and w not in COMMON_NAMES | TYPOS
        and (w in exempt or not is_builtin_function(w, dialect)))


def _block(words) -> str:
    """The words as an indented block, wrapped to the line limit."""
    lines, line = [], ""
    for word in sorted(words):
        if line and len(line) + 1 + len(word) > 92:
            lines.append(line)
            line = ""
        line = f"{line} {word}" if line else word
    lines.append(line)
    return "\n".join(f"    {text}" for text in lines)


def render() -> str:
    per_dialect = {d: keywords(d) for d in sorted(SUPPORTED_DIALECTS)}
    common = frozenset.intersection(*per_dialect.values())
    out = [
        '"""The words each dialect\'s grammar is written in.',
        "",
        "GENERATED by `tools/gen_keywords.py`; do not edit by hand. The token guard lets",
        "`keyword_case` change a word only when it is one of these. The sets are checked",
        "in so they do not move with the installed sqlglot, and so reading them needs no",
        "sqlglot source. How they are chosen is in the generator's docstring.",
        '"""',
        "",
        "COMMON = frozenset(\"\"\"",
        _block(common),
        '""".split())',
        "",
        "EXTRA = {",
    ]
    for dialect, words in per_dialect.items():
        out += [f'    "{dialect}": """', _block(words - common), '    """.split(),']
    out += [
        "}",
        "",
        "KEYWORDS = {dialect: COMMON | frozenset(extra) for dialect, extra in EXTRA.items()}",
        "",
    ]
    return "\n".join(out)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--check", action="store_true",
                        help="exit 1 when the committed module is out of date")
    args = parser.parse_args()
    text = render()
    if args.check:
        sys.exit(0 if OUT.read_text() == text
                 else "keywords.py is out of date: run tools/gen_keywords.py")
    OUT.write_text(text)
    print(f"wrote {OUT.relative_to(ROOT)}: "
          + ", ".join(f"{d} {len(w)}" for d, w in sorted(
              (d, keywords(d)) for d in SUPPORTED_DIALECTS)))


if __name__ == "__main__":
    main()
