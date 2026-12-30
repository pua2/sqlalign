"""Which words of a `GRANT` or `REVOKE` read as raw text are the statement's own and
which are the author's names.

sqlglot keeps a `GRANT ... ON ALL TABLES IN SCHEMA ...` as one string, so nothing in
the parse says that `Comment` in `GRANT SELECT ON Comment, Session TO Reader` is a
table and `SELECT` a privilege. The layout, the lowercase pass and both guards need
that answer, and a word spelled like a keyword must not be recased when it is a name.
This module is the one place that reads the shape:

    GRANT <privileges> ON [<object kind words>] <names> TO|FROM [GROUP] <names> [<options>]
    GRANT <roles> TO <names> [WITH ADMIN OPTION]

A privilege list and the options are words of the statement; everything between
`ON`'s kind words and `TO`/`FROM`, every principal, and everything inside brackets
is a name, the last of each list included.
"""
from __future__ import annotations

import re

from sqlalign import sqlcache

_KINDS = frozenset({
    "ALL", "TABLE", "TABLES", "SEQUENCE", "SEQUENCES", "FUNCTION", "FUNCTIONS", "PROCEDURE",
    "PROCEDURES", "ROUTINE", "ROUTINES", "SCHEMA", "SCHEMAS", "DATABASE", "DATABASES",
    "DOMAIN", "LANGUAGE", "TYPE", "FOREIGN", "DATA", "WRAPPER", "SERVER", "TABLESPACE",
    "LARGE", "OBJECT", "IN", "COLUMN", "VIEW", "EXTERNAL", "MODEL", "SHARE", "DATASHARE",
    "USER", "ROLE", "GROUP", "PARAMETER", "ANY", "WAREHOUSE", "WAREHOUSES", "INTEGRATION",
    "INTEGRATIONS", "STAGE", "STAGES", "FILE", "FORMAT", "FORMATS", "PIPE", "PIPES", "STREAM",
    "STREAMS", "TASK", "TASKS", "FUTURE", "MATERIALIZED", "DYNAMIC", "EVENT", "STREAMLIT",
    "NOTEBOOK", "MASKING", "ROW", "ACCESS", "POLICY", "TAG", "ALERT", "ALERTS", "RESOURCE",
    "MONITOR", "NETWORK", "COMPUTE", "POOL", "ACCOUNT", "APPLICATION", "SECRET", "SECRETS",
    "VIEWS"})
_PRINCIPAL_KINDS = frozenset({
    "ROLE", "USER", "GROUP", "SHARE", "DATABASE", "APPLICATION", "INSTANCE"})
# The words of T-SQL's permissions that stand without `ON` (`GRANT CREATE TABLE TO u`); any
# other word before `TO` there is a name, and keeps its case.
_TSQL_PERMISSIONS = frozenset(re.findall(r"\w+", """
ALL PRIVILEGES SELECT INSERT UPDATE DELETE REFERENCES EXECUTE EXEC ALTER CONTROL CREATE TAKE
OWNERSHIP VIEW DEFINITION CONNECT IMPERSONATE RECEIVE SEND SUBSCRIBE QUERY NOTIFICATIONS SHOWPLAN
UNMASK ANY DATABASE SCHEMA TABLE FUNCTION PROCEDURE TYPE USER ROLE LOGIN SERVER STATE AUTHENTICATE
SHUTDOWN BACKUP LOG CHECKPOINT ADMINISTER BULK OPERATIONS KILL CONNECTION EXTERNAL ACCESS ASSEMBLY
UNSAFE AGGREGATE CONTRACT DEFAULT RULE SYNONYM XML COLLECTION FULLTEXT CATALOG MESSAGE REMOTE
SERVICE BINDING ROUTE SYMMETRIC ASYMMETRIC KEY CERTIFICATE CREDENTIAL ENDPOINT EVENT SESSION
RESOURCE GOVERNOR AUDIT SPECIFICATION SECURITY POLICY SENSITIVITY CLASSIFICATION MASK TRACE
PERFORMANCE SERVICES SEQUENCE DDL TRIGGER STATISTICS MEMORY REPLICATION ENABLE OFFLINE DISK
ENCRYPTION MASTER PROFILE AVAILABILITY GROUP SIGNATURE ADMIN UNLIMITED SPATIAL INDEX OPTION
"""))
SPECIAL_PRINCIPALS = frozenset({"PUBLIC", "CURRENT_USER", "CURRENT_ROLE", "SESSION_USER"})
_WORD_KINDS_NOT = frozenset({
    "STRING", "NATIONAL_STRING", "IDENTIFIER", "HEREDOC_STRING", "RAW_STRING", "BIT_STRING",
    "HEX_STRING", "BYTE_STRING", "UNICODE_STRING", "NUMBER", "COMMA", "L_PAREN", "R_PAREN",
    "DOT", "SEMICOLON", "STAR", "PARAMETER", "COLON", "DCOLON"})


def _is_word(token, sql: str) -> bool:
    text = sql[token.start:token.end + 1]
    return token.token_type.name not in _WORD_KINDS_NOT and text.replace("_", "a").isalnum()


def classify(sql: str, dialect: str) -> list[tuple[int, int, bool]] | None:
    """`(start, end, is_keyword)` for every word of a `GRANT` or `REVOKE`, `end`
    exclusive, or None when `sql` is neither. A word that is not a keyword is a name."""
    try:
        toks = [t for t in sqlcache.tokens(sql, dialect) if t.token_type.name != "SEMICOLON"]
    except sqlcache.PARSE_FAILURES:
        return None
    if not toks or sql[toks[0].start:toks[0].end + 1].upper() not in ("GRANT", "REVOKE"):
        return None
    texts = [sql[t.start:t.end + 1] for t in toks]
    kinds = [t.token_type.name for t in toks]
    depth, flags, on, to = 0, [False] * len(toks), None, None
    for i, kind in enumerate(kinds):
        depth += kind == "L_PAREN"
        depth -= kind == "R_PAREN"
        if depth == 0 and kind != "R_PAREN" and on is None and texts[i].upper() == "ON":
            on = i
        if depth == 0 and texts[i].upper() in ("TO", "FROM") and (on is None or i > on):
            to = i
            break
    words = [_is_word(t, sql) for t in toks]
    head = on if on is not None else to
    # T-SQL has no role grants: `GRANT SELECT, EXECUTE TO u` grants permissions.
    permissions = on is None and dialect.lower() == "tsql" and to is not None
    depth = 0
    for i in range(len(toks)):
        depth += kinds[i] == "L_PAREN"
        depth -= kinds[i] == "R_PAREN"
        if not words[i] or depth:
            continue
        if i == 0 or (head is not None and i == head) or (to is not None and i == to):
            flags[i] = True
        elif on is not None and i < head:
            flags[i] = True                              # a privilege, however long the list
        elif permissions and i < head:
            flags[i] = texts[i].upper() in _TSQL_PERMISSIONS
        elif on is not None and i > on and (to is None or i < to):
            flags[i] = _in_kind_run(i, on, to, kinds, texts, words)
        # a role granted (`GRANT Admin TO Bob`) and the principals: names, set below
    if to is not None:
        _principals(to, kinds, texts, words, flags)
    if on is None and not permissions:
        _role_words(to, kinds, texts, words, flags)
    return [(t.start, t.end + 1, flags[i]) for i, t in enumerate(toks) if words[i]]


def _role_words(to, kinds, texts, words, flags) -> None:
    """`GRANT role Comment TO ...`: no `ON`, so the words before `TO` are role names,
    except the kind word that says so (`ROLE`, `DATABASE ROLE`) before a name."""
    end = to if to is not None else len(texts)
    for j in range(1, end):
        if words[j] and texts[j].upper() in _PRINCIPAL_KINDS and (
                j + 1 < end and words[j + 1] and kinds[j - 1] != "COMMA"):
            flags[j] = True


def _in_kind_run(i, on, to, kinds, texts, words) -> bool:
    """An object-kind word: part of the run of kind words right after `ON`, never the
    last word before `TO` (that is a name) and never one followed by a comma."""
    last = to if to is not None else len(texts)
    for j in range(on + 1, i + 1):
        if not words[j] or texts[j].upper() not in _KINDS or (
                j + 1 < len(kinds) and kinds[j + 1] in ("COMMA", "DOT")):
            return False
    return any(words[j] for j in range(i + 1, last))


_NAME_KINDS = frozenset({"IDENTIFIER", "STRING"})


def _name_end(j, kinds) -> int:
    """The index after the name starting at `j`: one word or quoted name, and a dotted
    continuation (`a.b`)."""
    j += 1
    while j + 1 < len(kinds) and kinds[j] == "DOT":
        j += 2
    return j


def _is_name(j, kinds, words) -> bool:
    return j < len(kinds) and (words[j] or kinds[j] in _NAME_KINDS)


def _tail_at(j, texts) -> bool:
    """Whether the words from `j` on are the tail of a GRANT or REVOKE (`WITH GRANT
    OPTION`, `GRANTED BY x`, `COPY CURRENT GRANTS`), which is what
    tells `TO User WITH GRANT OPTION` from `TO ROLE With`. A single word (`CASCADE`)
    does not: after a principal kind the next word is the principal."""
    rest = [t.upper() for t in texts[j:] if t != ";"]
    return rest[:2] in (["WITH", "GRANT"], ["WITH", "ADMIN"], ["WITH", "HIERARCHY"],
                        ["GRANTED", "BY"], ["COPY", "CURRENT"], ["REVOKE", "CURRENT"])


def _principals(to, kinds, texts, words, flags) -> None:
    """The principals after `TO`/`FROM`, read by position and never by spelling: the
    word (or quoted, or dotted name) after `TO`, or after a principal kind (`ROLE`,
    `USER`, `SHARE`, `DATABASE ROLE`), is a principal whatever it spells like; a `,`
    starts the next; only after a complete principal can the tail begin (`WITH ...`,
    `GRANTED BY x`, `COPY CURRENT GRANTS`, `CASCADE`, `AS x`), whose words are
    keywords except the name after `AS` or `BY`."""
    n, j = len(texts), to + 1
    while j < n:
        word = texts[j].upper() if words[j] else ""
        if word in SPECIAL_PRINCIPALS and kinds[j + 1:j + 2] != ["DOT"]:
            flags[j], j = True, j + 1
        elif (word in _PRINCIPAL_KINDS and _is_name(j + 1, kinds, words)
              and not _tail_at(j + 1, texts)):
            second = word in ("DATABASE", "APPLICATION", "INSTANCE")
            flags[j], j = True, j + 1
            if second and texts[j].upper() == "ROLE" and _is_name(j + 1, kinds, words):
                flags[j], j = True, j + 1                  # DATABASE ROLE x
            j = _name_end(j, kinds)
        elif _is_name(j, kinds, words):
            j = _name_end(j, kinds)
        else:
            break
        if j < n and kinds[j] == "COMMA":
            j += 1
            continue
        break
    for k in range(j, n):
        if words[k]:
            flags[k] = k == j or texts[k - 1].upper() not in ("AS", "BY")


def keyword_flags(sql: str, dialect: str) -> list[bool] | None:
    """One flag per token of `sql` without its `;`, in the order `sqlcache.stream`
    lists them: whether the token is a keyword of a `GRANT` or `REVOKE`. None when
    `sql` is neither."""
    spans = classify(sql, dialect)
    if spans is None:
        return None
    keyword_starts = {start for start, _, is_keyword in spans if is_keyword}
    return [t.start in keyword_starts for t in sqlcache.tokens(sql, dialect)
            if t.token_type.name != "SEMICOLON"]
