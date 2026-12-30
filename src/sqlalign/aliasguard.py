"""Decline a bare alias that is really the next statement's first word (T-SQL).

T-SQL does not require `;`, so in `SELECT @rc = 0` followed by a line starting
`DELETE FROM t`, sqlglot reads `DELETE` as an alias of `0`; likewise
`FROM t` followed by `COMMIT` reads `COMMIT` as the table's alias. Both sides of
the semantics check then parse to that same wrong tree, and the formatter would
write `0 AS delete`: valid SQL in, a syntax error out.

The tree cannot say which reading is right, so the decision is made from the
source text. The tree only supplies where each alias identifier sits.

Only T-SQL needs this: every other supported dialect requires `;` between
statements, so there is no next statement to swallow, and a word such as `open`
or `end` is a legal bare alias there.
"""
import re

from sqlglot import exp
from sqlglot.errors import TokenError
from sqlglot.tokens import TokenType

from sqlalign import sqlcache
from sqlalign.layout import Unsupported
from sqlalign.scan import split_prefix

# Reserved keywords of Transact-SQL, from Microsoft's "Reserved Keywords
# (Transact-SQL)" page, first table, read 2026-12-04:
# https://learn.microsoft.com/en-us/sql/t-sql/language-elements/reserved-keywords-transact-sql
# A reserved word cannot be a bare, unquoted, unbracketed alias in T-SQL, so
# one in that position is the start of the next statement.
_RESERVED = frozenset([
    "ADD", "ALL", "ALTER", "AND", "ANY", "AS", "ASC", "AUTHORIZATION", "BACKUP",
    "BEGIN", "BETWEEN", "BREAK", "BROWSE", "BULK", "BY", "CASCADE", "CASE", "CHECK",
    "CHECKPOINT", "CLOSE", "CLUSTERED", "COALESCE", "COLLATE", "COLUMN", "COMMIT",
    "COMPUTE", "CONSTRAINT", "CONTAINS", "CONTAINSTABLE", "CONTINUE", "CONVERT",
    "CREATE", "CROSS", "CURRENT", "CURRENT_DATE", "CURRENT_TIME", "CURRENT_TIMESTAMP",
    "CURRENT_USER", "CURSOR", "DATABASE", "DBCC", "DEALLOCATE", "DECLARE", "DEFAULT",
    "DELETE", "DENY", "DESC", "DISK", "DISTINCT", "DISTRIBUTED", "DOUBLE", "DROP",
    "DUMP", "ELSE", "END", "ERRLVL", "ESCAPE", "EXCEPT", "EXEC", "EXECUTE", "EXISTS",
    "EXIT", "EXTERNAL", "FETCH", "FILE", "FILLFACTOR", "FOR", "FOREIGN", "FREETEXT",
    "FREETEXTTABLE", "FROM", "FULL", "FUNCTION", "GOTO", "GRANT", "GROUP", "HAVING",
    "HOLDLOCK", "IDENTITY", "IDENTITYCOL", "IDENTITY_INSERT", "IF", "IN", "INDEX",
    "INNER", "INSERT", "INTERSECT", "INTO", "IS", "JOIN", "KEY", "KILL", "LEFT",
    "LIKE", "LINENO", "LOAD", "MERGE", "NATIONAL", "NOCHECK", "NONCLUSTERED", "NOT",
    "NULL", "NULLIF", "OF", "OFF", "OFFSETS", "ON", "OPEN", "OPENDATASOURCE",
    "OPENQUERY", "OPENROWSET", "OPENXML", "OPTION", "OR", "ORDER", "OUTER", "OVER",
    "PERCENT", "PIVOT", "PLAN", "PRECISION", "PRIMARY", "PRINT", "PROC", "PROCEDURE",
    "PUBLIC", "RAISERROR", "READ", "READTEXT", "RECONFIGURE", "REFERENCES",
    "REPLICATION", "RESTORE", "RESTRICT", "RETURN", "REVERT", "REVOKE", "RIGHT",
    "ROLLBACK", "ROWCOUNT", "ROWGUIDCOL", "RULE", "SAVE", "SCHEMA", "SECURITYAUDIT",
    "SELECT", "SEMANTICKEYPHRASETABLE", "SEMANTICSIMILARITYDETAILSTABLE",
    "SEMANTICSIMILARITYTABLE", "SESSION_USER", "SET", "SETUSER", "SHUTDOWN", "SOME",
    "STATISTICS", "SYSTEM_USER", "TABLE", "TABLESAMPLE", "TEXTSIZE", "THEN", "TO",
    "TOP", "TRAN", "TRANSACTION", "TRIGGER", "TRUNCATE", "TRY_CONVERT", "TSEQUAL",
    "UNION", "UNIQUE", "UNPIVOT", "UPDATE", "UPDATETEXT", "USE", "USER", "VALUES",
    "VARYING", "VIEW", "WAITFOR", "WHEN", "WHERE", "WHILE", "WITH", "WRITETEXT",
])

# Words that start a statement but are not on that page. `THROW` is not one: the splitter cuts it
# off where it is the statement, so one read as an alias is the author's name.
_STATEMENT_STARTERS = frozenset(["GO"])

_SUSPECT = _RESERVED | _STATEMENT_STARTERS

# A definition whose header sqlglot cannot read comes back as an alias of something;
# saying "alias" there names nothing the author wrote.
_DEFINITION = re.compile(
    r"(CREATE|ALTER)\s+(?:OR\s+ALTER\s+)?(FUNCTION|TRIGGER|VIEW|PROCEDURE|PROC)\b",
    re.IGNORECASE)


def _reason(stmt: str, what: str) -> str:
    """`what` the guard found, or for a definition the one thing the reader can act on."""
    found = _DEFINITION.match(split_prefix(stmt)[1].lstrip())
    if found is None:
        return what
    kind = "PROCEDURE" if found.group(2).upper().startswith("PROC") else found.group(2).upper()
    return f"{found.group(1).upper()} {kind}: sqlglot cannot read its header"


def check(parsed, stmt: str, dialect: str, tokenizer) -> None:
    """Raise `Unsupported` if a bare alias in a T-SQL `stmt` looks like the
    start of the next statement: it is spelled as a reserved word, or it sits on
    a later line than the expression it follows. `tokenizer` is the dialect's
    guard tokenizer (no COMMANDS), so words after `EXEC` are ordinary tokens."""
    if dialect != "tsql":
        return
    aliases = [
        a.this if isinstance(a, exp.TableAlias) else a.args.get("alias")
        for node in parsed if node is not None
        for a in node.find_all(exp.Alias, exp.TableAlias)
        # A CTE name must be followed by `AS (` or a column list, so it cannot
        # be the next statement's first word.
        if not isinstance(a.parent, exp.CTE)
    ]
    aliases = [i for i in aliases if isinstance(i, exp.Identifier) and "start" in i.meta]
    if not aliases:
        return
    try:
        tokens = sqlcache.class_tokens(stmt, tokenizer)
    except TokenError:
        return
    by_start = {t.start: n for n, t in enumerate(tokens)}
    for ident in aliases:
        at = by_start.get(ident.meta.get("start"))
        if at is None or at == 0:
            continue
        token, prev = tokens[at], tokens[at - 1]
        if prev.token_type is TokenType.ALIAS:
            continue
        if at + 1 < len(tokens) and tokens[at + 1].token_type is TokenType.EQ:
            continue                       # `Total = expr`: the alias comes first
        if not ident.quoted and token.text.upper() in _SUSPECT:
            raise Unsupported(_reason(
                stmt, "bare alias looks like the start of the next statement"))
        if "\n" in stmt[prev.end + 1:token.start]:
            raise Unsupported(_reason(stmt, "bare alias on a later line than its expression"))
