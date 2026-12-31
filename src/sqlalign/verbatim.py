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

from sqlalign import verbatimcase

_NAME = verbatimcase._NAME

# Every dialect: `LOCK TABLE t IN EXCLUSIVE MODE`, `LOCK a.b.c`.
_ANY = (re.compile(r"LOCK\b", re.IGNORECASE), verbatimcase.SET_COMMAND)
# A psql meta-command (`\\set x on`): a line of the client's, not of the server's.
_PSQL = re.compile(r"\\")
_BY_DIALECT = {
    "postgres": (
        _PSQL,
        re.compile(r"DO\b", re.IGNORECASE),
        re.compile(rf"ALTER\s+TABLE\s+(?:IF\s+EXISTS\s+)?(?:ONLY\s+)?{_NAME}\s+REPLICA\s+IDENTITY\b",
                   re.IGNORECASE),
        # `ALTER TABLE t DROP c`: sqlglot reads the action as raw text, or as `DROP COLUMN c`.
        verbatimcase.ALTER_TABLE_DROP,
        verbatimcase.ALTER_TABLE_LIST,
        verbatimcase.SET_SETTING,
    ),
    "redshift": (
        _PSQL,
        verbatimcase.ALTER_TABLE_DROP,
        verbatimcase.ALTER_TABLE_LIST,
        verbatimcase.SET_SETTING,
        re.compile(r"CREATE\s+(?:OR\s+REPLACE\s+)?EXTERNAL\s+FUNCTION\b", re.IGNORECASE),
    ),
    "databricks": (verbatimcase.SET_RAW,),
    "snowflake": (verbatimcase.SET_RAW, verbatimcase.SNOWFLAKE_ALTER_DROP),
    "tsql": (
        verbatimcase.SET_SETTING,
        verbatimcase.ALTER_TABLE_LIST,
        verbatimcase.TSQL_ALTER_DROP,
        verbatimcase.TSQL_SET_STATEMENT,
        re.compile(r"EXEC(?:UTE)?\b", re.IGNORECASE),
        re.compile(r"WAITFOR\b", re.IGNORECASE),
        # Two statements sqlglot reads as opaque text; their names stay as written.
        re.compile(r"CREATE\s+STATISTICS\b", re.IGNORECASE),
        re.compile(rf"ALTER\s+TABLE\s+{_NAME}\s+(?:ENABLE|DISABLE)\s+TRIGGER\b", re.IGNORECASE),
        # Cursor statements, jumps and server commands: no layout to compute, and
        # sqlglot reads none of them as a tree (`open c` parses as an alias).
        re.compile(r"(?:OPEN|FETCH|CLOSE|DEALLOCATE|GOTO|REVERT|DENY|USE|DBCC|CHECKPOINT|RECONFIGURE|KILL|SAVE)\b",
                   re.IGNORECASE),
        # Messages and errors, a closed list by decision: sqlglot cannot read `THROW`, and
        # `PRINT` and `RAISERROR` are a call's arguments with no layout to compute.
        re.compile(r"(?:PRINT|RAISERROR|THROW)\b", re.IGNORECASE),
        re.compile(r"[^\W\d][\w$@#]*[ \t]*:(?!:)"),   # a label: `done:`
    ),
}


# What a statement kept as written is counted as in `--report`: "cased" for the ones that
# were laid out as a case change alone before (a setting, a list of ALTER actions), "verbatim"
# for the commands that were always left as they are.
_CASED = (verbatimcase.SET_SETTING, verbatimcase.SET_RAW, verbatimcase.TSQL_SET_STATEMENT,
          verbatimcase.ALTER_TABLE_LIST)


def outcome(statement: str, dialect: str) -> str:
    """The outcome `--report` gives a statement `is_verbatim` accepted."""
    statement = verbatimcase.flat_comments(statement, dialect)
    return "cased" if any(p.match(statement) for p in _CASED) else "verbatim"


def is_verbatim(statement: str, dialect: str) -> bool:
    """Whether `statement` (its leading comments already removed) opens with
    words that keep it as written."""
    statement = verbatimcase.flat_comments(statement, dialect)
    return any(p.match(statement) for p in (*_ANY, *_BY_DIALECT.get(dialect, ())))
