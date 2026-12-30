"""T-SQL that is valid and that sqlglot cannot parse, named.

A statement sqlglot fails on is declined with `parse error near 'x'`, which reads
as a mistake in the SQL. These are the cases known not to be: the T-SQL is valid
and the gap is sqlglot's, so the decline says so and names the construct, and
`docs/guide/dialects.md` lists each with where it is tracked. Nothing here
changes what is formatted: the statement is passed through byte for byte as for
any other parse error. The name is only looked for once sqlglot has already
failed, so a wrong match can only change the words of a decline.
"""
import re

from sqlalign.scan import blanked, scan_rules

# `(pattern, name)`, matched against the statement with its strings, quoted names and
# comments blanked out.
_GAPS = (
    (re.compile(r"(?<![\w$@#])#{1,2}\d"), "a temporary table name that starts with a digit"),
    (re.compile(r"\w\.\.\w+\.\*"), "a `db..table.*` select item"),
    (re.compile(r"\b(?:TRY_)?PARSE\s*\([^;]*?\bUSING\b", re.IGNORECASE | re.DOTALL),
     "PARSE ... USING culture"),
    (re.compile(r"!\s*[<>]"), "the !< and !> operators"),
    (re.compile(r"\bISOLATION\s+LEVEL\s+SNAPSHOT\b", re.IGNORECASE),
     "SET TRANSACTION ISOLATION LEVEL SNAPSHOT"),
    (re.compile(r"\bSPARSE\b", re.IGNORECASE), "a SPARSE column"),
    (re.compile(r"\bROWGUIDCOL\b", re.IGNORECASE), "a ROWGUIDCOL column"),
    (re.compile(r"\bSET\s+@\w+\s*[-+*/%&|^]=", re.IGNORECASE),
     "a compound assignment (+=, -=, ...)"),
    (re.compile(r"\bWITH\s+XMLNAMESPACES\b", re.IGNORECASE), "WITH XMLNAMESPACES"),
    (re.compile(r"\bOPENXML\s*\([^;]*?\)\s*WITH\b", re.IGNORECASE | re.DOTALL),
     "OPENXML ... WITH"),
)


def gap_name(stmt: str, dialect: str) -> str | None:
    """What sqlglot is known not to parse in `stmt`, or None when nothing here is."""
    if dialect != "tsql":
        return None
    text = blanked(stmt, scan_rules(dialect))
    return next((name for pattern, name in _GAPS if pattern.search(text)), None)
