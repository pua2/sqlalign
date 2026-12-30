"""Statement splitting: the one place a file is cut into statements.

Every split here is LOSSLESS: the returned parts concatenate back to the input
byte for byte, whitespace and comments included, because a statement the
engine declines is emitted from its part verbatim, so a part that lost
a character would corrupt the passthrough.
"""
import re
from itertools import accumulate, pairwise

from sqlalign.scan import ScanRules, regions, scan_rules

# A T-SQL batch separator: a line whose entire content is `GO`, optionally with a
# repeat count. It is a client-tool directive, not SQL: sqlglot cannot parse it,
# and worse, it SWALLOWS the following statement into the GO command as a string
# literal (`GO\nSELECT 2` parses as one Command). Batches must therefore be split
# before anything is parsed. `$` matches only before `\n`, so in a CRLF file the `\r` is
# allowed for by the look-ahead: a CRLF script splits where its LF twin does. A repeat
# count, a `;` and a `--` comment may follow the word (`GO 5`, `go;`, `GO -- end of batch`):
# the line is a separator all the same, and the separator keeps every one of them.
GO_SEPARATOR = r"GO(?:[ \t]+\d+)?[ \t]*;?[ \t]*(?:--[^\r\n]*)?"
_GO_LINE = re.compile(rf"^[ \t]*{GO_SEPARATOR}(?=\r?$)", re.IGNORECASE | re.MULTILINE)


def split_statements(text: str, dialect: str = "postgres") -> list[str]:
    """Split on top-level semicolons; lossless (parts concatenate to the input).

    Under T-SQL a standalone `GO` line additionally ends a batch, and is returned
    as its own part so the caller can pass it through verbatim.
    """
    if dialect != "tsql":
        return _split_on_semicolons(text, scan_rules(dialect),
                                    psql=dialect in ("postgres", "redshift"))
    # `GO` ends a batch before anything else is decided: a routine never spans
    # one, and the SSMS header (`SET ANSI_NULLS ON` / `GO` / ...) is its own
    # batches, not the start of the procedure below it.
    parts: list[str] = []
    pos = 0
    for start, end in go_lines(text):
        parts.extend(_split_tsql_batch(text[pos:start]))
        parts.append(text[start:end])   # the GO line itself
        pos = end
    parts.extend(_split_tsql_batch(text[pos:]))
    return parts


def go_lines(text: str) -> list[tuple[int, int]]:
    """`(start, end)` of every T-SQL `GO` line that is not inside a string,
    quoted identifier or comment.

    SQL Agent job steps and dynamic SQL carry whole multi-batch scripts in
    `N'...'` literals, `GO` lines included. A line-anchored regex over the raw
    text cut the file there, and the blank-line rule between the fragments then
    added newlines inside the literal: changed data. The splitter and the
    safety check both ask this function, so neither can see a `GO` the other
    does not.
    """
    spans: list[tuple[int, int]] = []
    opaque = regions(text, scan_rules("tsql"))
    i, n = 0, len(text)
    while i < n:
        end = opaque.get(i)
        if end is not None:
            i = end
            continue
        if (i == 0 or text[i - 1] == "\n") and (match := _GO_LINE.match(text, i)):
            spans.append(match.span())
            i = match.end()
            continue
        i += 1
    return spans


# The statements that must start a T-SQL batch and run to its end: everything
# after `CREATE PROCEDURE` up to the next `GO` is the procedure, `;` or not.
# CREATE VIEW has the same rule but no `;` inside, so the plain scan already
# keeps it whole.
# A routine's head, its words one space apart: comments may stand between them in the text
# (`_starts_routine`), and the statement must still be read whole.
_ROUTINE_HEAD = re.compile(r"(?:CREATE (?:OR ALTER )?|ALTER )(?:PROCEDURE|PROC|FUNCTION|TRIGGER) ")


def _split_tsql_batch(batch: str) -> list[str]:
    """Split one T-SQL batch. A routine is the rest of its batch.

    That is how SQL Server reads it, and it is the only reading that does not
    need to know where the body ends: an `END` that empties a BEGIN stack is
    not it (`AS BEGIN TRY ... END TRY BEGIN CATCH ... END CATCH` has no outer
    BEGIN), and neither is any `;`. The comments above the routine stay with
    it, as they do with any statement, so `-- sqlalign: skip` covers it.

    Its head opens a statement: after a `;`, or where the statement before it
    ends without one (`SET NOCOUNT ON`, which Azure Synapse runs as written).
    The second is the splitter's own judgement of where a statement starts, so
    `GRANT ALTER PROCEDURE` is no head; nor is one inside a `BEGIN` still open.
    Each routine also ends before the next one's head: no body can hold one, and
    Synapse scripts leave the `GO` between them out.
    """
    ended = _split_on_semicolons(batch, rules=scan_rules("tsql"))
    after_semicolon = set(accumulate(map(len, ended), initial=0))
    pieces = _split_unterminated(ended)
    at = depth = 0
    for k, piece in enumerate(pieces):
        ended_before = at in after_semicolon
        if _opens_routine(piece) and (ended_before or depth <= 0):
            before = pieces[:k]
            blank = piece[:len(piece) - len(piece.lstrip())]
            if before and ended_before and not piece.lstrip().startswith(("--", "/*")):
                before[-1] += blank       # no comment leads it: the blank row stays above
                piece = piece[len(blank):]
            return [*before, *_routines([piece, *pieces[k + 1:]])]
        depth += block_depth(piece)
        at += len(piece)
    return pieces


def _routines(pieces: list[str]) -> list[str]:
    """`pieces`, the statements from a routine's head to the end of its batch, joined
    into one part for each routine whose head stands outside every `BEGIN`."""
    parts: list[str] = []
    depth = 0
    for piece in pieces:
        if not parts or (depth <= 0 and _opens_routine(piece)):
            parts.append(piece)
        else:
            parts[-1] += piece
        depth += block_depth(piece)
    return parts


def _opens_routine(piece: str) -> bool:
    """Whether `piece`, one statement, is a routine's head after its comments."""
    opaque = regions(piece, scan_rules("tsql"))
    i, n = 0, len(piece)
    while i < n:
        if piece[i].isspace():
            i += 1
        elif piece.startswith(("--", "/*"), i):
            i = opaque[i]
        else:
            return _starts_routine(piece, i, opaque)
    return False


# `BEGIN` followed by one of these starts a statement, not a block.
NOT_A_BLOCK = frozenset(("TRAN", "TRANSACTION", "DISTRIBUTED", "DIALOG", "CONVERSATION"))


def _code_words(text: str) -> list[str]:
    """The upper-cased words of `text` outside strings, quoted names and comments,
    with `@` and `#` names left out."""
    opaque = regions(text, scan_rules("tsql"))
    words: list[str] = []
    i, n = 0, len(text)
    while i < n:
        end = opaque.get(i)
        if end is not None:
            i = end
            continue
        match = _TSQL_WORD.match(text, i) if not text[i].isspace() else None
        if match:
            words.append(match.group().upper() if match.group()[0] not in "@#" else "")
            i = match.end()
        else:
            i += 1
    return words


# `t.end`: a column the block count takes for a block's word.
_DOTTED_BLOCK_WORD = re.compile(r"\.\s*(?:BEGIN|CASE|END)\b", re.IGNORECASE)


def may_cut_apart(text: str) -> bool:
    """Whether the T-SQL `text` holds what can be read as fewer or more `BEGIN ... END`
    blocks than it has, so that what one of its pieces lacks may stand in another."""
    if _DOTTED_BLOCK_WORD.search(text):
        return True
    # The `END` of `GENERATED ALWAYS AS ROW END` reads as a block's.
    return ("ROW", "END") in pairwise(_code_words(text))


def block_depth(piece: str) -> int:
    """How many `BEGIN ... END` blocks `piece` opens and does not close (negative
    when it closes more): a `CASE ... END` is not one, nor is `BEGIN TRAN`."""
    words = _code_words(piece)
    depth = case_depth = 0
    for k, word in enumerate(words):
        if word == "CASE":
            case_depth += 1
        elif word == "END" and case_depth:
            case_depth -= 1
        elif word == "END" and words[k + 1:k + 2] != ["CONVERSATION"]:
            depth -= 1
        elif word == "BEGIN" and (words[k + 1:k + 2] or [""])[0] not in NOT_A_BLOCK:
            depth += 1
    return depth


# The words that close a construct of their own after an `END`: `END IF`, `END FOR`, ...
_END_OF = frozenset(("IF", "FOR", "WHILE", "LOOP", "REPEAT"))
# `BEGIN` followed by one of these starts a transaction, not a block. `BEGIN ATOMIC` is a
# block that is not a compound statement (SQL-standard routine body): it is counted, so its
# `END` closes it, and never joined whole.
_TRANSACTION = frozenset(("TRANSACTION", "TRAN", "WORK", "DEFERRED", "IMMEDIATE", "EXCLUSIVE"))
NOT_COMPOUND = _TRANSACTION | {"ATOMIC"}
_WORD = re.compile(r"[A-Za-z_]\w*")


def compound_words(text: str, dialect: str) -> list[tuple[str, int, int]]:
    """`(WORD, offset, depth)` of each word of `text` outside strings, quoted names and
    comments, `depth` being how many parentheses are open at it."""
    opaque = regions(text, scan_rules(dialect))
    words: list[tuple[str, int, int]] = []
    depth, i, n = 0, 0, len(text)
    while i < n:
        end = opaque.get(i)
        if end is not None:
            i = end
        elif text[i] in "()":
            depth = max(depth + (1 if text[i] == "(" else -1), 0)
            i += 1
        elif (match := _WORD.match(text, i)) is not None:
            words.append((match.group().upper(), i, depth))
            i = match.end()
        else:
            i += 1
    return words


class _Depth:
    """How many `BEGIN ... END` blocks and `CASE` constructs are open, kept across the
    pieces of one compound statement."""

    def __init__(self) -> None:
        self.blocks = self.cases = 0

    def advance(self, words: list[tuple[str, int, int]]) -> None:
        k = 0
        while k < len(words):
            word, after = words[k][0], words[k + 1][0] if k + 1 < len(words) else ""
            if word == "CASE":
                self.cases += 1
            elif word == "BEGIN":
                self.blocks += after not in _TRANSACTION
            elif word == "END":
                if after == "CASE" or self.cases:      # `END CASE`, or a CASE expression's END
                    self.cases = max(self.cases - 1, 0)
                    k += after == "CASE"
                elif after in _END_OF:
                    k += 1                             # `END IF`, `END FOR`, ...
                else:
                    self.blocks = max(self.blocks - 1, 0)
            k += 1


def compound_statements(parts: list[str], dialect: str) -> list[str]:
    """`parts` (a script cut at every `;`) with each Databricks compound statement joined
    whole: `BEGIN ... END`, and a `CREATE PROCEDURE` whose body is one. Cutting them at
    their own `;` would lay each statement inside at column 0 with the block's own words
    left behind.

    One pass counts the blocks open after each part; a compound statement opened at part
    `i` ends where the count first falls back to what it was before `i` (the next smaller
    or equal value, found with a stack), so a script of unclosed `BEGIN`s costs no more
    than one of closed ones."""
    words = [compound_words(part, dialect) for part in parts]
    state, open_after = _Depth(), [0]
    for found in words:
        if state.blocks == 0:
            state.cases = 0
        state.advance(found)
        open_after.append(state.blocks)
    closes: list[int | None] = [None] * len(open_after)
    later: list[int] = []
    for k in range(len(open_after) - 1, -1, -1):
        while later and open_after[later[-1]] > open_after[k]:
            later.pop()
        closes[k] = later[-1] if later else None
        later.append(k)
    out: list[str] = []
    i = 0
    while i < len(parts):
        names = [w for w, _, _ in words[i]]
        begins = names[:1] == ["BEGIN"] and (len(names) == 1 or names[1] not in NOT_COMPOUND)
        creates = (names[:1] == ["CREATE"] and "PROCEDURE" in names[:4]
                   and any(w == "BEGIN" and depth == 0 for w, _, depth in words[i]))
        opens = begins or creates
        end = closes[i] if opens and open_after[i + 1] > open_after[i] else None
        if end is None:                                 # not a block, or never closed
            out.append(parts[i])
            i += 1
        else:
            out.append("".join(parts[i:end]))
            i = end
    return out


def script_statements(text: str, dialect: str, scripting: bool = False) -> list[str]:
    """The statements of a script. In T-SQL an `IF`, `ELSE`, `WHILE` or `BEGIN` block is
    one statement whole, with the statements inside it: it is laid out as a structure
    (`sqlalign.tsqlbody`), because cutting it at every statement lays each of them out
    at column 0 with the block's own lines left behind. A body with no `BEGIN` is one
    part already. With `scripting` (`Style.format_script_bodies`) a Databricks compound
    statement is one too."""
    parts = split_statements(text, dialect)
    if scripting and dialect == "databricks":
        return compound_statements(parts, dialect)
    if dialect != "tsql":
        return parts
    out: list[str] = []
    i = 0
    while i < len(parts):
        words = _code_words(parts[i])
        if not words or words[0] not in ("IF", "ELSE", "WHILE", "BEGIN") or (
                words[0] == "BEGIN" and words[1:2] and words[1] in NOT_A_BLOCK):
            out.append(parts[i])
            i += 1
            continue
        depth = block_depth(parts[i])
        j = i + 1
        while j < len(parts) and not _GO_LINE.fullmatch(parts[j].strip()) and (
                depth > 0 or _continues_block(parts[j - 1], parts[j])):
            depth += block_depth(parts[j])
            j += 1
        out.append("".join(parts[i:j]))
        i = j
    return out


def _continues_block(before: str, part: str) -> bool:
    """Whether `part` carries on the block `before` closed: an `ELSE`, or the `BEGIN CATCH`
    after an `END TRY`."""
    words = _code_words(part)
    if words[:1] == ["ELSE"]:
        return True
    return words[:2] == ["BEGIN", "CATCH"] and _code_words(before)[-2:] == ["END", "TRY"]


# The words 1.7.1 added: each may also be a column name in invalid but written SQL.
_SOFT_LEAD = frozenset([
    "OPEN", "FETCH", "CLOSE", "DEALLOCATE", "GOTO", "REVERT", "GRANT", "REVOKE", "DENY", "USE",
    "WAITFOR", "DBCC", "CHECKPOINT", "RECONFIGURE", "KILL", "SAVE",
])
# What `_split_at_leading_words` calls a label (`done:`), which starts a statement
# and ends it: a label is a statement of its own, with nothing after it.
LABEL = "<LABEL>"
_LABEL = re.compile(r"[ \t]*:(?!:)")
# `DROP <kind> IF EXISTS`: the words between `DROP` and `IF` are one of these kinds and
# nothing more. They are matched whole, so a name that is also a kind word
# (`drop database Audit`) is not mistaken for the kind.
_DROP_KINDS = frozenset(tuple(kind.split()) for kind in [
    "TABLE", "VIEW", "PROC", "PROCEDURE", "FUNCTION", "INDEX", "TRIGGER", "SCHEMA", "SEQUENCE",
    "SYNONYM", "TYPE", "DATABASE", "USER", "LOGIN", "ROLE", "STATISTICS", "ASSEMBLY", "RULE",
    "DEFAULT", "AGGREGATE", "CERTIFICATE", "QUEUE", "SERVICE", "CONTRACT", "ROUTE", "ENDPOINT",
    "CREDENTIAL", "SERVER AUDIT", "SERVER AUDIT SPECIFICATION", "DATABASE AUDIT SPECIFICATION",
    "SERVER ROLE", "SECURITY POLICY", "RESOURCE POOL", "WORKLOAD GROUP", "EXTERNAL TABLE",
    "EXTERNAL DATA SOURCE", "EXTERNAL FILE FORMAT", "EXTERNAL LIBRARY", "EXTERNAL LANGUAGE",
    "EXTERNAL RESOURCE POOL", "EXTERNAL STREAM", "EXTERNAL MODEL", "SYMMETRIC KEY",
    "ASYMMETRIC KEY", "FULLTEXT INDEX", "FULLTEXT CATALOG", "FULLTEXT STOPLIST",
    "SEARCH PROPERTY LIST", "AVAILABILITY GROUP", "PARTITION FUNCTION", "PARTITION SCHEME",
    "MESSAGE TYPE", "XML SCHEMA COLLECTION", "DATABASE SCOPED CREDENTIAL",
    "CRYPTOGRAPHIC PROVIDER", "EVENT NOTIFICATION", "EVENT SESSION", "REMOTE SERVICE BINDING",
    "BROKER PRIORITY", "COLUMN ENCRYPTION KEY", "COLUMN MASTER KEY",
])

# The `FETCH NEXT n ROWS ONLY` that ends an `OFFSET` clause, as against a cursor fetch
# (`FETCH NEXT FROM c`, `FETCH c INTO @a`).
_OFFSET_FETCH = re.compile(
    r"FETCH\s+(?:NEXT|FIRST)\s+(?:(?!\bFROM\b|\bINTO\b)[^;])*?\bROWS?\s+ONLY\b",
    re.IGNORECASE | re.DOTALL)
# What follows a word used as a column name (`kill = 1`, `open, close`), not a statement.
_NAME_USE = re.compile(r"\s*(?:[,=.)<>+*%]|/(?!\*))")

# Words that start a T-SQL statement, so one with no `;` before it can be cut there.
_TSQL_LEAD = frozenset([
    "SELECT", "INSERT", "UPDATE", "DELETE", "MERGE", "WITH", "DECLARE", "SET", "IF",
    "WHILE", "EXEC", "EXECUTE", "PRINT", "RAISERROR", "THROW", "RETURN", "BEGIN", "END",
    "TRUNCATE", "DROP", "CREATE", "ALTER", "COMMIT", "ROLLBACK",
    "OPEN", "FETCH", "CLOSE", "DEALLOCATE", "GOTO", "REVERT", "GRANT", "REVOKE", "DENY",
    "USE", "WAITFOR", "DBCC", "CHECKPOINT", "RECONFIGURE", "KILL", "SAVE", LABEL,
])
# A word right after one of these is the name it takes (`exec Print @x`, `open Open`),
# whatever the name spells like.
_TSQL_TAKES_NAME = frozenset(("EXEC", "EXECUTE", "OPEN", "CLOSE", "FETCH", "DEALLOCATE", "GOTO"))
_TSQL_DML = frozenset(("SELECT", "INSERT", "UPDATE", "DELETE", "MERGE"))
# A word right after one of these continues the statement, because a statement
# cannot end on it: `UNION SELECT`, `CURSOR FOR SELECT`, `AFTER INSERT`,
# `THEN UPDATE`, `AS SELECT`, `ELSE BEGIN`. (`ALL` and `ON` can end one and are
# handled where they are used.)
_TSQL_CONTINUES = frozenset([
    "UNION", "EXCEPT", "INTERSECT", "AS", "FOR", "OF", "AFTER", "INSTEAD", "THEN",
    "WHEN", "CASE", "BULK", "FROM", "JOIN", "INTO", "BY", "TO", "AND", "OR", "NOT",
    "IN", "IS", "LIKE", "BETWEEN", "EXISTS", "ANY", "SOME", "WHERE", "HAVING", "TOP",
    "DISTINCT", "SELECT", "SET", "WITH", "INNER", "LEFT", "RIGHT", "FULL", "OUTER", "CROSS",
    "GRANT", "DENY", "REVOKE",
])
# `THROW` is not reserved. The words after which a statement can begin, so a bare one is one there.
_BEFORE_A_THROW = frozenset(("BEGIN", "TRY", "CATCH"))
_TSQL_OPERATORS = frozenset(",=.+-/<>%&|^~!")
# What `ALTER TABLE t DROP` may be followed by, and the first words of the kinds `DROP` may
# name (a second `DROP` in an `ALTER` that is not one of those is its own statement).
_ALTER_TABLE_DROPS = frozenset(("COLUMN", "CONSTRAINT", "PERIOD"))
_DROP_FIRST_WORDS = frozenset(kind[0] for kind in _DROP_KINDS)
# Words T-SQL reserves that can follow a whole `ALTER TABLE t DROP c`: none is a name.
_NO_OBJECT_NAME = frozenset((
    "SELECT", "INSERT", "UPDATE", "DELETE", "MERGE", "WITH", "CREATE", "ALTER", "DROP", "TRUNCATE",
    "DECLARE", "SET", "IF", "ELSE", "WHILE", "BEGIN", "END", "EXEC", "EXECUTE", "RETURN", "PRINT",
    "RAISERROR", "COMMIT", "ROLLBACK", "SAVE", "GRANT", "REVOKE", "DENY", "USE", "OPEN", "CLOSE",
    "FETCH", "DEALLOCATE", "WAITFOR", "BREAK", "CONTINUE", "GOTO", "DBCC", "BACKUP", "RESTORE",
    "KILL", "CHECKPOINT", "REVERT", "RECONFIGURE", "SHUTDOWN", "SETUSER", "BULK",
))
_TSQL_WORD = re.compile(r"[@#]*\w[\w$@#]*")
# `WITH name [(cols)] AS (`: a CTE (or `WITH XMLNAMESPACES (...)`, which a query follows
# the same way), as opposed to `WITH (NOLOCK)`, `WITH CHECK`.
# Comments may sit between any two of its parts (`WITH -- note` then the name).
# Each comment can be read one way only: a block comment ends where it closes, one comment
# nested in it allowed (T-SQL's nest), and a line comment takes its newline. Otherwise a row
# of thirty comments, or one of forty dashes, never came back.
_NESTED = r"/\*(?:[^*]|\*(?!/))*\*/"
_GAP = rf"(?:\s|--[^\n]*(?:\n|\Z)|/\*(?:(?!/\*|\*/).|{_NESTED})*\*/)"
_CTE_START = re.compile(
    rf"WITH{_GAP}+(?:XMLNAMESPACES{_GAP}*\(|(?:\[[^\]]*\]|\"[^\"]*\"|\w+){_GAP}*"
    rf"(?:\([^)]*\))?{_GAP}*AS{_GAP}*\()",
    re.IGNORECASE | re.DOTALL)
_VIEW_START = re.compile(r"(?:CREATE|ALTER)\s+(?:OR\s+ALTER\s+)?VIEW\b", re.IGNORECASE)


def _following(text: str, i: int) -> str:
    """The text after the word at `i`, its leading whitespace and comments taken off."""
    match = _TSQL_WORD.match(text, i)
    rest = text[match.end():] if match else ""
    while True:
        stripped = rest.lstrip()
        if stripped.startswith("--"):
            rest = stripped[stripped.find("\n"):] if "\n" in stripped else ""
        elif stripped.startswith("/*") and "*/" in stripped:
            rest = stripped[stripped.find("*/") + 2:]
        else:
            return stripped


def _next_word_is(text: str, i: int, expected: str) -> bool:
    """Whether the word after the one at `i` is `expected`, any case."""
    nxt = _TSQL_WORD.match(_following(text, i))
    return bool(nxt) and nxt.group().upper() == expected


def _next_word_in(text: str, i: int, expected: frozenset[str]) -> bool:
    """Whether the word after the one at `i` is one of `expected`, any case."""
    nxt = _TSQL_WORD.match(_following(text, i))
    return bool(nxt) and nxt.group().upper() in expected


def _no_object_name(rest: str) -> bool:
    """Whether `rest`, what follows a kind of object after `DROP`, names no object: the
    end, another column, or a statement (a label too). `IF EXISTS x` names one, where
    `IF EXISTS (SELECT ...)` is a statement."""
    word = _TSQL_WORD.match(rest)
    if word is None:
        return rest[:1] in ("", ";", ",")
    if word.group().upper() == "IF" and _next_word_is(rest, 0, "EXISTS"):
        return _following(_following(rest, 0), 0).startswith("(")
    return word.group().upper() in _NO_OBJECT_NAME or _following(rest, 0).startswith(":")


class _Statement:
    """What the T-SQL scanner knows about the statement it is inside, so a
    leading word can be told from the same word in the middle of one."""

    def __init__(self, inline_function: bool = False) -> None:
        self.inline_function = inline_function   # the body of a RETURNS TABLE function
        self.first = ""
        self.no_split = False         # MERGE, CREATE/ALTER VIEW: one statement to the end
        self.with_pending = False     # a CTE list is open: its DML is the statement's own
        self.insert_pending = False   # INSERT ... SELECT / EXEC is the same statement
        self.expect_set = False       # UPDATE ... SET
        self.body_pending = False     # IF / WHILE / ELSE: the next statement is its body
        self.words: list[str] = []    # the first words of the statement, upper-cased, at depth 0
        self.set_seen = False         # an `ALTER ... SET` option has been read

    def starts(self, word: str, prev: str, prev2: str, text: str, i: int,
               in_catch: bool = False) -> bool:
        """Whether `word` (upper-cased) begins a statement here, by its context."""
        if word not in _TSQL_LEAD or prev in _TSQL_CONTINUES or prev in _TSQL_OPERATORS:
            return False
        if prev in _TSQL_TAKES_NAME and self.first == prev:
            return False                      # the name the statement takes
        if word == "THROW" and not self._throws(prev, text, i, in_catch):
            return False                      # an alias or a column called `throw`
        if word == "FETCH" and prev in ("ROW", "ROWS") and _OFFSET_FETCH.match(text, i):
            return False                      # OFFSET n ROWS FETCH NEXT n ROWS ONLY
        if word in _SOFT_LEAD and _NAME_USE.match(text, i + len(word)):
            return False                      # a column called `open`: `select open, close`
        if prev == "ALL" and prev2 in ("UNION", "EXCEPT", "INTERSECT"):
            return False
        if (prev == "ON" and word in ("INSERT", "UPDATE", "DELETE")
                and self.first in ("CREATE", "ALTER")):
            return False                      # ON DELETE CASCADE
        if word == "RECONFIGURE" and prev == "GOVERNOR":
            return False                      # ALTER RESOURCE GOVERNOR RECONFIGURE
        if word == "WITH" and not _CTE_START.match(text, i):
            return False
        if (self.first in ("ROLLBACK", "COMMIT", "SAVE") and len(self.words) <= 2
                and prev in ("TRAN", "TRANSACTION")
                and word == "THROW"):
            return False                      # ROLLBACK TRAN throw: a word there is its name
        if self.inline_function and prev == "RETURN" and word in ("SELECT", "WITH"):
            return False                      # an inline function: RETURN SELECT ...
        if word == "UPDATE" and _following(text, i).startswith("("):
            return False                      # IF UPDATE(col): a trigger's test, not a statement
        if self.first == "ALTER" and word in ("ALTER", "DROP", "SET", "IF", "TRUNCATE"):
            return not self._alter_continues(word, prev, text, i)
        return not (self.first == "DROP" and word == "IF" and tuple(self.words[1:]) in _DROP_KINDS
                    and _next_word_is(text, i, "EXISTS"))

    def _throws(self, prev: str, text: str, i: int, in_catch: bool) -> bool:
        """Whether the `THROW` at `i` is the statement and not a name. With arguments (a
        number or a variable) it is one. Bare, it must be followed by what can follow a
        statement, and stand where one can begin: after a condition (`body_pending`), a
        block's word, or anywhere in a `CATCH` block, the only place SQL Server takes it."""
        rest = _following(text, i)
        if rest[:1] == "@" or rest[:1].isdigit():
            return True
        if rest and not rest.startswith(";"):
            word = _TSQL_WORD.match(rest)
            lead = word and _lead_word(word.group().upper(), rest, word.end())
            if lead not in _TSQL_BODY_LEAD | {"END", "ELSE"} or (
                    lead == "WITH" and not _CTE_START.match(rest)):
                return False                  # `throw.a`, `throw on`, `throw, b`
        return in_catch or self.body_pending or prev in _BEFORE_A_THROW

    def _alter_continues(self, word: str, prev: str, text: str, i: int) -> bool:
        """Whether `word`, one of those an `ALTER` statement may hold a second of
        (`ALTER TABLE t ALTER COLUMN`, `DROP COLUMN`, `SET (...)`, `DROP COLUMN IF
        EXISTS`), belongs to it. Anything else starts a statement: `ALTER TABLE`
        followed by `DROP TABLE`, `SET @x = 1`, `IF ...` or `ALTER INDEX`."""
        table = self.words[1:2] == ["TABLE"]
        if word == "ALTER":
            return table and _next_word_is(text, i, "COLUMN")
        if word == "DROP":
            # `ALTER TABLE t DROP COLUMN c`, `DROP DF_name`, `DROP IF EXISTS c` and
            # `ALTER EVENT SESSION s ... DROP EVENT e` are one statement. A `DROP` starts one
            # only after a statement that has no `DROP` clause (a table's, an index's) and
            # names a kind of object it drops.
            if self.words[1:2] in (["DATABASE"], ["USER"], ["ROLE"], ["LOGIN"]):
                # No `DROP` of a kind is part of these: a line that starts with one is a
                # statement (`ALTER LOGIN l DROP CREDENTIAL c` is the one clause there is).
                starts_line = not text[text.rfind("\n", 0, i) + 1:i].strip()
                own = self.words[1:2] == ["LOGIN"] and _next_word_is(text, i, "CREDENTIAL")
                return not (starts_line and not own and _next_word_in(text, i, _DROP_FIRST_WORDS))
            if self.words[1:2] not in (["TABLE"], ["INDEX"]):
                return True
            if table and _next_word_in(text, i, _ALTER_TABLE_DROPS):
                return True
            if not _next_word_in(text, i, _DROP_FIRST_WORDS):
                return True
            # A kind of object is followed by the object's name. `DROP Search;`,
            # `DROP Type, b` and `DROP Role` above a `SELECT` name columns.
            return table and _no_object_name(_following(_following(text, i), 0))
        if word == "SET":
            if table:
                return _following(text, i).startswith("(")
            first_set, self.set_seen = not self.set_seen, True
            return first_set
        if word == "IF":
            return (prev in ("COLUMN", "CONSTRAINT", "INDEX", "DROP")
                    and _next_word_is(text, i, "EXISTS"))
        return not _next_word_is(text, i, "TABLE")             # TRUNCATE

    def track(self, word: str, depth: int) -> None:
        """Note `word`, a word of the statement being read, among its first."""
        if depth == 0 and self.first and len(self.words) < 8:
            self.words.append(word)

    def cut(self, word: str, text: str, i: int) -> bool:
        """Whether to cut before `word`, a statement start that follows code; notes
        what it opens. Words that continue the statement are exempt, once."""
        # A routine's head is part of no view or `MERGE`, which otherwise run to the end.
        exempt = self.no_split and not (
            word in ("CREATE", "ALTER")
            and _starts_routine(text, i, regions(text, scan_rules("tsql"))))
        if not exempt and self.body_pending:
            self.body_pending = False
            exempt = True
            # The body is a statement of its own: its `ALTER TABLE ... DROP COLUMN` is read
            # as one, not as part of the `IF`.
            self.first, self.words = "", []
        elif not exempt and self.with_pending and word in _TSQL_DML:
            self.with_pending = False
            exempt = True
        elif not exempt and self.insert_pending and word in ("SELECT", "EXEC", "EXECUTE"):
            self.insert_pending = False
            exempt = True
        elif not exempt and self.expect_set and word == "SET":
            self.expect_set = False
            exempt = True
        if not exempt:
            self.__init__(self.inline_function)
        self.open(word, text, i)
        return not exempt

    def else_branch(self) -> None:
        """`ELSE` ends the `IF` body before it; the word after it opens the next."""
        self.with_pending = self.insert_pending = self.expect_set = False
        self.body_pending = True

    def open(self, word: str, text: str, i: int) -> None:
        self.first = self.first or word
        if word in ("IF", "WHILE"):
            self.body_pending = True
        elif word == "WITH":
            self.with_pending = True
        elif word == "INSERT":
            self.insert_pending = True
        elif word == "UPDATE":
            self.expect_set = True
        elif word == "MERGE" or (word in ("CREATE", "ALTER") and _VIEW_START.match(text, i)):
            self.no_split = True


def _lead_word(word: str, text: str, end: int) -> str:
    """`word`, or `LABEL` when it is a name followed by `:` (not `::`), which
    starts a statement of its own however it is spelled."""
    if word and word not in _TSQL_LEAD and _LABEL.match(text, end):
        return LABEL
    return word


def _split_unterminated(parts: list[str], inline_function: bool = False) -> list[str]:
    """T-SQL needs no `;`: cut each part again where a statement starts. A `CATCH` block
    runs over several parts, so how many are open is carried from one to the next."""
    pieces: list[str] = []
    catches = 0
    for part in parts:
        pieces += _split_at_leading_words(part, inline_function, catches)
        words = _code_words(part)
        catches += sum(_catch_step(before, word) for before, word in pairwise(words))
    return pieces


def _catch_step(prev: str, word: str) -> int:
    """How `word` after `prev` changes the number of open `CATCH` blocks."""
    if word != "CATCH":
        return 0
    return 1 if prev == "BEGIN" else -1 if prev == "END" else 0


def _split_at_leading_words(text: str, inline_function: bool = False,
                            catches: int = 0) -> list[str]:
    """Cut one `;`-free run of T-SQL before each statement-leading word at
    nesting depth 0, outside strings, names and comments. Lossless.

    A wrong cut costs a decline, never a wrong format: each piece is parsed,
    formatted and checked alone. So every doubt (a word that may belong to the
    statement before it) is resolved as "no cut".
    """
    rules = scan_rules("tsql")
    cuts: list[int] = []
    stmt = _Statement(inline_function)
    depth = case_depth = 0
    code_end = 0          # just past the last code token, 0 before any
    prev = prev2 = ""
    opaque = regions(text, rules)
    i, n = 0, len(text)
    while i < n:
        end = opaque.get(i)
        if end is not None:
            if not text.startswith(("--", "/*"), i):
                prev, prev2 = '"', prev
                code_end = end
            i = end
            continue
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        match = _TSQL_WORD.match(text, i)
        if not match:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(depth - 1, 0)
            prev, prev2 = ch, prev
            i += 1
            code_end = i
            continue
        raw = match.group()
        word = raw.upper() if raw[0] not in "@#" else ""
        catches += _catch_step(prev, word)
        if word == "ELSE" and depth == 0 and not case_depth:
            stmt.else_branch()
        elif word == "CASE":
            case_depth += 1
        elif word == "END" and case_depth:
            case_depth -= 1
        elif depth == 0 and word in ("VALUES", "DEFAULT"):
            stmt.insert_pending = False
        elif depth == 0 and (lead := _lead_word(word, text, match.end())) in _TSQL_LEAD:
            if stmt.starts(lead, prev, prev2, text, i, catches > 0):
                if code_end and stmt.cut(lead, text, i):
                    cuts.append(min(_cut_point(text, code_end, before_code=True), i))
                elif not code_end:
                    stmt.open(lead, text, i)
            elif word == "UPDATE" and prev == "THEN":
                stmt.expect_set = True
            elif word == "WITH" and prev == "RETURN" and stmt.inline_function:
                stmt.with_pending = True          # RETURN WITH c AS (...) SELECT ...
        if not stmt.first and depth == 0:
            stmt.first = word or raw
        stmt.track(word or raw, depth)
        prev, prev2 = word or raw, prev
        i = match.end()
        code_end = i
    if not cuts:
        return [text]
    bounds = [0, *cuts, n]
    return [text[a:b] for a, b in pairwise(bounds)]


# Words that start a statement and are not in `_TSQL_LEAD` because a bare run of
# statements is never cut before them, but that can be an `IF` or `WHILE` body.
_TSQL_BODY_LEAD = _TSQL_LEAD | frozenset([
    "BREAK", "CONTINUE", "GOTO", "WAITFOR", "OPEN", "CLOSE", "FETCH", "DEALLOCATE",
    "USE", "GRANT", "DENY", "REVOKE", "BACKUP", "RESTORE", "DBCC", "KILL", "SAVE",
    "ENABLE", "DISABLE", "CHECKPOINT", "RECONFIGURE", "REVERT", "RECEIVE", "SEND", "BULK",
    "SHUTDOWN", "SETUSER", "READTEXT", "WRITETEXT", "UPDATETEXT", "DUMP", "LOAD", "OPENROWSET",
])
# Statements that open with words a condition could hold, and are told by two of them.
_UNREAD_BODY = re.compile(
    r"(?:GET|MOVE)\s+CONVERSATION\b|ADD\s+(?:(?:COUNTER\s+)?SIGNATURE|SENSITIVITY\s+CLASSIFICATION)\b",
    re.IGNORECASE)
# Words that continue a condition after an operand. Any other word right after
# one cannot belong to the condition, and is a statement this module does not
# know: `condition_end` then gives up rather than guess where the body begins.
_CONDITION_AFTER_OPERAND = frozenset([
    "AND", "OR", "IS", "NOT", "IN", "LIKE", "BETWEEN", "ESCAPE", "COLLATE", "CONTAINS",
])
# Words after which an operand is still to come.
_CONDITION_OPENS_OPERAND = _CONDITION_AFTER_OPERAND | frozenset([
    "EXISTS", "ALL", "ANY", "SOME", "CASE", "WHEN", "THEN", "ELSE",
])


def tsql_pieces(body: str, inline_function: bool = False) -> list[str]:
    """The statements of a T-SQL body (`;` or not), lossless: what the splitter
    would cut a script into, for a body that is not itself a routine. In the body of an
    inline function (`RETURNS TABLE`) `RETURN` keeps the query that follows it."""
    return _split_unterminated(_split_on_semicolons(body, rules=scan_rules("tsql")),
                               inline_function)


def condition_end(text: str, start: int) -> int | None:
    """Where the condition of an `IF` or `WHILE` ends in `text`, which holds the
    condition from `start` and then its statement: the index of the first word
    at nesting depth 0 that begins a statement, or None when there is none, or
    when a word that is not an operator follows a complete operand and is not a
    statement this knows (`IF @a = 1 DISABLE TRIGGER ...`).

    The statement after a condition has no separator, so this is the same
    judgement the splitter makes for any statement: a leading word that does not
    continue what comes before it. A condition is never empty.
    """
    rules = scan_rules("tsql")
    stmt = _Statement()
    stmt.body_pending = True              # what follows the condition is its body
    depth = case_depth = 0
    seen = operand = False
    prev = prev2 = ""
    opaque = regions(text, rules)
    i, n = start, len(text)
    while i < n:
        end = opaque.get(i)
        if end is not None:
            if not text.startswith(("--", "/*"), i):
                prev, prev2, seen, operand = '"', prev, True, True
            i = end
            continue
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        match = _TSQL_WORD.match(text, i)
        if not match:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth = max(depth - 1, 0)
            prev, prev2, seen, operand = ch, prev, True, ch == ")" or ch.isdigit()
            i += 1
            continue
        raw = match.group()
        word = raw.upper() if raw[0] not in "@#" else ""
        if word == "CASE":
            case_depth += 1
        elif word == "END" and case_depth:
            case_depth -= 1
        elif (seen and depth == 0 and not case_depth
              and (word in _TSQL_BODY_LEAD or _UNREAD_BODY.match(text, i))
              and (word not in _TSQL_LEAD or stmt.starts(word, prev, prev2, text, i))
              and prev not in _TSQL_CONTINUES and prev not in _TSQL_OPERATORS):
            return i
        elif (word and operand and depth == 0 and not case_depth
              and word not in _CONDITION_AFTER_OPERAND):
            return None
        prev, prev2, seen = word or raw, prev, True
        operand = word not in _CONDITION_OPENS_OPERAND
        i = match.end()
    return None


def else_start(text: str) -> int | None:
    """Where an `ELSE` that belongs to an `IF` begins in `text`: a word at
    nesting depth 0 outside strings, names, comments and a `CASE`."""
    rules = scan_rules("tsql")
    depth = case_depth = 0
    opaque = regions(text, rules)
    i, n = 0, len(text)
    while i < n:
        end = opaque.get(i)
        if end is not None:
            i = end
            continue
        ch = text[i]
        match = _TSQL_WORD.match(text, i) if not ch.isspace() else None
        if match:
            raw = match.group()
            word = raw.upper() if raw[0] not in "@#" else ""
            if word == "CASE":
                case_depth += 1
            elif word == "END" and case_depth:
                case_depth -= 1
            elif word == "ELSE" and depth == 0 and not case_depth:
                return i
            i = match.end()
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(depth - 1, 0)
        i += 1
    return None


def _cut_point(text: str, code_end: int, before_code: bool = False) -> int:
    """Where the statement that ended at `code_end` stops: after its trailing
    spaces and the comments that trail it on its line (a `--` comment takes its
    newline, as a `;` does). Block comments trail only when nothing but blanks
    or a `--` comment follows them on the line: `SELECT b FROM u /* tail */` is
    one statement with its comment, not a statement and a comment of its own.
    With `before_code` the next statement starts right after, so a block comment
    that precedes it on the line still trails the first: it was written after
    the first statement's last word, and the cut falls before the second."""
    opaque = regions(text, scan_rules("tsql"))
    i = code_end
    while True:
        while i < len(text) and text[i] in " \t":
            i += 1
        if not text.startswith("/*", i):
            break
        end = opaque[i]
        rest = end
        while rest < len(text) and text[rest] in " \t\r":
            rest += 1
        if not ((before_code and "\n" not in text[i:end])
                or rest >= len(text) or text[rest] in "\n-/"):
            break
        i = end
    if text.startswith("--", i):
        nl = text.find("\n", i)
        return len(text) if nl == -1 else nl + 1
    return i


def _starts_routine(batch: str, i: int, opaque: dict[int, int]) -> bool:
    """Whether the statement at `i` of `batch`, whose regions are `opaque`, is a routine. The
    comments between the words of its head are stepped over as regions, which nest as
    T-SQL's do."""
    head = ""
    for _ in range(4):
        match = _TSQL_WORD.match(batch, i)
        if match is None:
            break
        head += match.group().upper() + " "
        i = match.end()
        while i < len(batch):
            if batch[i].isspace():
                i += 1
            elif batch.startswith(("--", "/*"), i):
                i = opaque[i]
            else:
                break
    return _ROUTINE_HEAD.match(head) is not None


def _skip_blocks_on_line(text: str, i: int, opaque: dict[int, int]) -> int:
    """`i` moved past blanks and the block comments that trail on this line: a
    block comment counts only when nothing but blanks, a line break or the start
    of another comment follows it, so `; /* c */ select 2` leaves the comment to
    the statement it leads."""
    n = len(text)
    while True:
        while i < n and text[i] in " \t":
            i += 1
        if not text.startswith("/*", i):
            return i
        end = opaque[i]
        rest = end
        while rest < n and text[rest] in " \t\r":
            rest += 1
        if not (rest >= n or text[rest] in "\n-/"):
            return i
        i = end


def _is_psql_command(text: str, i: int, start: int, opaque: dict[int, int]) -> bool:
    """Whether the `\\` at `i` opens a psql meta-command: the first thing on its
    line, with nothing but whitespace and comments (and no SQL) before it in the
    statement being read since `start`. psql ends such a command at the line's end
    and has no `;`, so it would otherwise run into the statement after it."""
    line = max(start, text.rfind("\n", 0, i) + 1)
    if text[line:i].strip():
        return False
    j = start
    while j < line:
        if opaque.get(j) is not None:
            if not text.startswith(("--", "/*"), j):
                return False
            j = opaque[j]
        elif text[j].isspace():
            j += 1
        else:
            return False
    return True


def _split_on_semicolons(text: str, rules: ScanRules, psql: bool = False) -> list[str]:
    parts: list[str] = []
    start = i = 0
    n = len(text)
    opaque = regions(text, rules)
    while i < n:
        ch = text[i]
        opaque_end = opaque.get(i)
        if opaque_end is not None:
            i = opaque_end
        elif psql and ch == "\\" and _is_psql_command(text, i, start, opaque):
            nl = text.find("\n", i)
            i = n if nl == -1 else nl + 1
            parts.append(text[start:i])
            start = i
        elif ch == ";":
            i += 1
            i = _skip_blocks_on_line(text, i, opaque)   # same-line trailers stay with it
            if i < n and (text.startswith("--", i)
                          or (rules.slash_comment and text.startswith("//", i))):
                nl = text.find("\n", i)
                i = n if nl == -1 else nl + 1
            parts.append(text[start:i])
            start = i
        else:
            i += 1
    if start < n:
        remainder = text[start:]
        # Trailing whitespace after the last `;` belongs to the statement before
        # it, not to a part of its own: a whitespace-only part parses to nothing
        # and would be emitted as a spurious empty statement.
        if remainder.strip() or not parts:
            parts.append(remainder)
        else:
            parts[-1] += remainder
    return parts
