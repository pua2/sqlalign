"""Statements left exactly as written, recognised by their opening words.

These are commands with no layout to compute (a lock, a `DO` block, a wait, an
invocation), and several are ones sqlglot cannot parse at all on some versions
(`LOCK`, `WAITFOR`), so the decision cannot wait for a tree: it is made from
the statement's first words, before it is parsed. Which side of the line a
statement falls on does not depend on the sqlglot installed.

Left out of this list on purpose: anything sqlglot parses into a tree that
`layout_statement` can name (`SET`, `VACUUM`, `CALL`, ... are decided there).
"""
import re

_PART = r'(?:"[^"]*"|\[[^\]]*\]|`[^`]*`|[\w$#@]+)'
_NAME = rf"{_PART}(?:\s*\.\s*{_PART})*"

# Every dialect: `LOCK TABLE t IN EXCLUSIVE MODE`, `LOCK a.b.c`.
_ANY = (re.compile(r"LOCK\b", re.IGNORECASE),)
_BY_DIALECT = {
    "postgres": (
        re.compile(r"DO\b", re.IGNORECASE),
        re.compile(rf"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?{_NAME}\s+REPLICA\s+IDENTITY\b",
                   re.IGNORECASE),
    ),
    "redshift": (
        re.compile(r"CREATE\s+(?:OR\s+REPLACE\s+)?EXTERNAL\s+FUNCTION\b", re.IGNORECASE),
    ),
    "tsql": (
        re.compile(r"EXEC(?:UTE)?\b", re.IGNORECASE),
        re.compile(r"WAITFOR\b", re.IGNORECASE),
    ),
}


def is_verbatim(statement: str, dialect: str) -> bool:
    """Whether `statement` (its leading comments already removed) opens with
    words that keep it as written."""
    return any(p.match(statement) for p in (*_ANY, *_BY_DIALECT.get(dialect, ())))
