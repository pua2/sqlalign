"""Statement splitting: the one place a file is cut into statements.

Every split here is LOSSLESS: the returned parts concatenate back to the input
byte for byte, whitespace and comments included, because a statement the
engine declines is emitted from its part verbatim, so a part that lost
a character would corrupt the passthrough.
"""
import re
from functools import cache, lru_cache
from itertools import pairwise
from typing import NamedTuple

import sqlglot

# Dollar-quote tag: bare `$$`, or `$tag$` where tag starts with a letter/underscore
# and may contain digits thereafter (e.g. `$fn1$`): matches Postgres's identifier
# rules for dollar-quote tags, which allow digits after the first character.
# Public because plpgsql.py splits the same bodies and must agree exactly.
# A dollar-quote delimiter: bare `$$` or `$tag$`. Postgres says a tag follows
# the rules for an unquoted identifier, and those are NOT ASCII-only -- `$café$`
# and `$ñ$` are legal tags. `[^\W\d]` is "a word character that is not a digit",
# which is a Unicode letter or underscore, so the leading-character rule holds
# for every alphabet rather than just the Latin one.
#
# Getting this wrong is not a cosmetic miss. A tag this does not recognise is a
# region nobody treats as opaque, so the file is cut at a `;` INSIDE the literal
# and the fragments are formatted as if they were SQL -- `<>` inside a
# `$ñ$ ... $ñ$` string came back as `!=`, changing stored data, with the
# warnings still saying "passthrough".
#
# A digit cannot lead, which is what keeps a positional parameter (`$1`, `$2`)
# from ever being read as a quote opener.
DOLLAR_TAG = re.compile(r"\$(?:[^\W\d]\w*)?\$")

_IDENT_CHARS = re.compile(r"[A-Za-z0-9_]")


# A T-SQL batch separator: a line whose entire content is `GO`, optionally with a
# repeat count. It is a client-tool directive, not SQL: sqlglot cannot parse it,
# and worse, it SWALLOWS the following statement into the GO command as a string
# literal (`GO\nSELECT 2` parses as one Command). Batches must therefore be split
# before anything is parsed.
_GO_LINE = re.compile(r"^[ \t]*GO(?:[ \t]+\d+)?[ \t]*$", re.IGNORECASE | re.MULTILINE)


def split_statements(text: str, dialect: str = "postgres") -> list[str]:
    """Split on top-level semicolons; lossless (parts concatenate to the input).

    Under T-SQL a standalone `GO` line additionally ends a batch, and is returned
    as its own part so the caller can pass it through verbatim.
    """
    if dialect != "tsql":
        return _split_on_semicolons(text, scan_rules(dialect))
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


class ScanRules(NamedTuple):
    """What opens an opaque region in a dialect, as its tokenizer defines it.

    `backslash`: `\\'` escapes a quote in an ordinary string (Redshift,
    Snowflake, Databricks). `brackets`: `[...]` quotes an identifier (T-SQL).
    `backtick`: a backtick quotes an identifier (Databricks). `dq_string`:
    `"..."` is a string, not an identifier (Databricks). `slash_comment`: `//`
    starts a line comment (Snowflake). `nested_comments`: `/* /* */ */` nests
    (not in Snowflake). `dollar`: `"tagged"` for `$$` and `$tag$` (Postgres,
    Redshift), `"bare"` for `$$` only (Snowflake: `a$x$b` is one name there;
    Databricks's function bodies, see `_PARSER_DOLLAR_BODIES`), `""` for none
    (T-SQL). `raw_strings`: `r'...'` takes no
    escapes (Databricks).
    """
    backslash: bool
    brackets: bool
    backtick: bool
    dq_string: bool
    slash_comment: bool
    nested_comments: bool
    dollar: str
    raw_strings: bool


# Dialects whose `$$ ... $$` function bodies sqlglot reads in the parser
# (`Parser._parse_heredoc`) rather than the tokenizer, so the tokenizer's
# tables do not show them: Databricks's `LANGUAGE PYTHON AS $$ ... $$`.
_PARSER_DOLLAR_BODIES = frozenset({"databricks"})


@cache
def scan_rules(dialect: str) -> ScanRules:
    """The dialect's region rules, read from sqlglot's tokenizer so the splitter
    and the parser cannot disagree about where a string, name or comment ends."""
    tok = sqlglot.Dialect.get_or_raise(dialect).tokenizer_class
    identifiers = list(tok.IDENTIFIERS)
    return ScanRules(
        backslash=backslash_escapes(dialect),
        brackets=any(isinstance(ident, tuple) and ident[0] == "[" for ident in identifiers),
        backtick="`" in identifiers,
        dq_string='"' in tok.QUOTES and '"' not in identifiers,
        slash_comment="//" in tok.COMMENTS,
        nested_comments=tok.NESTED_COMMENTS,
        dollar=("tagged" if "$" in tok.HEREDOC_STRINGS
                else "bare" if "$$" in tok.RAW_STRINGS or dialect in _PARSER_DOLLAR_BODIES
                else ""),
        raw_strings=any(isinstance(raw, tuple) and raw[0][:1] in "rR" for raw in tok.RAW_STRINGS)
        and not tok.STRING_ESCAPES_ALLOWED_IN_RAW_STRINGS,
    )


@cache
def backslash_escapes(dialect: str) -> bool:
    """Whether a backslash escapes a quote inside an ordinary `'...'` string.

    Redshift says yes and Postgres says no (standard_conforming_strings), so
    `'it\\'s'` is one string in the first and a closed string plus a stray
    quote in the second. Asked of sqlglot's tokenizer rather than listed here, so
    the splitter and the parser cannot disagree about where a string ends.
    """
    return "\\" in sqlglot.Dialect.get_or_raise(dialect).tokenizer_class.STRING_ESCAPES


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
_ROUTINE_START = re.compile(
    r"CREATE\s+(?:OR\s+ALTER\s+)?(?:PROCEDURE|PROC|FUNCTION|TRIGGER)\b", re.IGNORECASE)


def _split_tsql_batch(batch: str) -> list[str]:
    """Split one T-SQL batch. A routine is the rest of its batch.

    That is how SQL Server reads it, and it is the only reading that does not
    need to know where the body ends: an `END` that empties a BEGIN stack is
    not it (`AS BEGIN TRY ... END TRY BEGIN CATCH ... END CATCH` has no outer
    BEGIN), and neither is any `;`. The comments above the routine stay with
    it, as they do with any statement, so `-- sqlalign: skip` covers it.
    """
    start = _routine_start(batch)
    if start is None:
        return _split_unterminated(_split_on_semicolons(batch, rules=scan_rules("tsql")))
    before = _split_unterminated(_split_on_semicolons(batch[:start], rules=scan_rules("tsql")))
    if before and not _has_semicolon(before[-1]):
        start -= len(before.pop())   # only comments: they lead the routine
    return [*before, batch[start:]]


# Words that start a T-SQL statement, so one with no `;` before it can be cut there.
_TSQL_LEAD = frozenset([
    "SELECT", "INSERT", "UPDATE", "DELETE", "MERGE", "WITH", "DECLARE", "SET", "IF",
    "WHILE", "EXEC", "EXECUTE", "PRINT", "RAISERROR", "THROW", "RETURN", "BEGIN", "END",
    "TRUNCATE", "DROP", "CREATE", "ALTER", "COMMIT", "ROLLBACK",
])
_TSQL_DML = frozenset(("SELECT", "INSERT", "UPDATE", "DELETE", "MERGE"))
# A word right after one of these continues the statement, because a statement
# cannot end on it: `UNION SELECT`, `CURSOR FOR SELECT`, `AFTER INSERT`,
# `THEN UPDATE`, `AS SELECT`, `ELSE BEGIN`. (`ALL` and `ON` can end one and are
# handled where they are used.)
_TSQL_CONTINUES = frozenset([
    "UNION", "EXCEPT", "INTERSECT", "AS", "FOR", "OF", "AFTER", "INSTEAD", "THEN",
    "WHEN", "CASE", "BULK", "FROM", "JOIN", "INTO", "BY", "TO", "AND", "OR", "NOT",
    "IN", "IS", "LIKE", "BETWEEN", "EXISTS", "ANY", "SOME", "WHERE", "HAVING", "TOP",
    "DISTINCT", "WITH", "INNER", "LEFT", "RIGHT", "FULL", "OUTER", "CROSS", "GRANT",
    "DENY", "REVOKE",
])
_TSQL_OPERATORS = frozenset(",=.+-/<>%&|^~!")
_TSQL_WORD = re.compile(r"[@#]*\w[\w$@#]*")
# `WITH name [(cols)] AS (`: a CTE, as opposed to `WITH (NOLOCK)`, `WITH CHECK`.
_CTE_START = re.compile(
    r"WITH\s+(?:\[[^\]]*\]|\"[^\"]*\"|\w+)\s*(?:\([^)]*\))?\s*AS\s*\(", re.IGNORECASE)
_VIEW_START = re.compile(r"(?:CREATE|ALTER)\s+(?:OR\s+ALTER\s+)?VIEW\b", re.IGNORECASE)


class _Statement:
    """What the T-SQL scanner knows about the statement it is inside, so a
    leading word can be told from the same word in the middle of one."""

    def __init__(self) -> None:
        self.first = ""
        self.no_split = False         # MERGE, CREATE/ALTER VIEW: one statement to the end
        self.with_pending = False     # a CTE list is open: its DML is the statement's own
        self.insert_pending = False   # INSERT ... SELECT / EXEC is the same statement
        self.expect_set = False       # UPDATE ... SET
        self.body_pending = False     # IF / WHILE / ELSE: the next statement is its body

    def starts(self, word: str, prev: str, prev2: str, text: str, i: int) -> bool:
        """Whether `word` (upper-cased) begins a statement here, by its context."""
        if word not in _TSQL_LEAD or prev in _TSQL_CONTINUES or prev in _TSQL_OPERATORS:
            return False
        if prev == "ALL" and prev2 in ("UNION", "EXCEPT", "INTERSECT"):
            return False
        if (prev == "ON" and word in ("INSERT", "UPDATE", "DELETE")
                and self.first in ("CREATE", "ALTER")):
            return False                      # ON DELETE CASCADE
        if word == "WITH" and not _CTE_START.match(text, i):
            return False
        if self.first == "ALTER" and word in ("ALTER", "DROP", "SET", "IF", "TRUNCATE"):
            return False                      # ALTER TABLE t ALTER COLUMN / DROP COLUMN
        return not (self.first == "DROP" and word == "IF")   # DROP TABLE IF EXISTS

    def cut(self, word: str, text: str, i: int) -> bool:
        """Whether to cut before `word`, a statement start that follows code; notes
        what it opens. Words that continue the statement are exempt, once."""
        exempt = self.no_split
        if not exempt and self.body_pending:
            self.body_pending = False
            exempt = True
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
            self.__init__()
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


def _split_unterminated(parts: list[str]) -> list[str]:
    """T-SQL needs no `;`: cut each part again where a statement starts."""
    return [piece for part in parts for piece in _split_at_leading_words(part)]


def _split_at_leading_words(text: str) -> list[str]:
    """Cut one `;`-free run of T-SQL before each statement-leading word at
    nesting depth 0, outside strings, names and comments. Lossless.

    A wrong cut costs a decline, never a wrong format: each piece is parsed,
    formatted and checked alone. So every doubt (a word that may belong to the
    statement before it) is resolved as "no cut".
    """
    rules = scan_rules("tsql")
    cuts: list[int] = []
    stmt = _Statement()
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
        if word == "ELSE" and depth == 0 and not case_depth:
            stmt.else_branch()
        elif word == "CASE":
            case_depth += 1
        elif word == "END" and case_depth:
            case_depth -= 1
        elif depth == 0 and word in ("VALUES", "DEFAULT"):
            stmt.insert_pending = False
        elif depth == 0 and word in _TSQL_LEAD:
            if stmt.starts(word, prev, prev2, text, i):
                if code_end and stmt.cut(word, text, i):
                    cuts.append(min(_cut_point(text, code_end), i))
                elif not code_end:
                    stmt.open(word, text, i)
            elif word == "UPDATE" and prev == "THEN":
                stmt.expect_set = True
        if not stmt.first and depth == 0:
            stmt.first = word or raw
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


def tsql_pieces(body: str) -> list[str]:
    """The statements of a T-SQL body (`;` or not), lossless: what the splitter
    would cut a script into, for a body that is not itself a routine."""
    return _split_unterminated(_split_on_semicolons(body, rules=scan_rules("tsql")))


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
        elif (seen and depth == 0 and not case_depth and word in _TSQL_BODY_LEAD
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


def _cut_point(text: str, code_end: int) -> int:
    """Where the statement that ended at `code_end` stops: after its trailing
    spaces and its same-line `--` comment (newline included), as a `;` does."""
    i = code_end
    while i < len(text) and text[i] in " \t":
        i += 1
    if text.startswith("--", i):
        nl = text.find("\n", i)
        return len(text) if nl == -1 else nl + 1
    return i


def _routine_start(batch: str) -> int | None:
    """Where a statement opening with `CREATE PROCEDURE|FUNCTION|TRIGGER`
    starts in the batch, or None.

    Only at the start of a statement -- after the batch start or a `;`, with
    nothing but whitespace and comments between -- so `GRANT CREATE PROCEDURE`
    is not one, and neither is the phrase inside a comment or a string.
    """
    at_start = True
    opaque = regions(batch, scan_rules("tsql"))
    i, n = 0, len(batch)
    while i < n:
        end = opaque.get(i)
        if end is not None:
            if not batch.startswith(("--", "/*"), i):
                at_start = False   # a string or quoted name is statement text
            i = end
            continue
        ch = batch[i]
        if ch == ";":
            at_start = True
        elif not ch.isspace():
            if at_start and _ROUTINE_START.match(batch, i):
                return i
            at_start = False
        i += 1
    return None


def _has_semicolon(text: str) -> bool:
    """Whether `text` holds a `;` outside strings, quoted names and comments."""
    opaque = regions(text, scan_rules("tsql"))
    i, n = 0, len(text)
    while i < n:
        end = opaque.get(i)
        if end is not None:
            i = end
        elif text[i] == ";":
            return True
        else:
            i += 1
    return False


# Every character a region can open on: `_region_end` answers None for any other,
# so these are the only positions worth asking about.
_OPENERS = re.compile(r"""['"`\[$/-]""")
_OPENERS_RAW = re.compile(r"""['"`\[$/-]|[rR](?=['"])""")


@lru_cache(maxsize=256)
def regions(text: str, rules: ScanRules) -> dict[int, int]:
    """Where every opaque region in `text` opens, as `{start: end}`: the
    whole of `_region_end`'s answers, asked once per opening character instead
    of once per character per pass.

    Every position a region can open on is asked, including one inside another
    region, so a scan that lands anywhere gets the answer `_region_end` would
    have given it. Callers must not modify the dict.
    """
    found: dict[int, int] = {}
    for match in (_OPENERS_RAW if rules.raw_strings else _OPENERS).finditer(text):
        end = _region_end(text, match.start(), rules)
        if end is not None:
            found[match.start()] = end
    return found


def _region_end(text: str, i: int, rules: ScanRules) -> int | None:
    """Index just past the string, quoted identifier, comment or dollar quote
    that opens at `i`, or None when nothing opaque opens there. An unterminated
    region runs to the end of the text.

    The one definition of where these regions are, so splitting on `;`, finding
    `GO` lines and finding a routine's `END` all agree. `rules` (`scan_rules`)
    says which quotes and comments the dialect has; an `E'...'` string honours
    backslash escapes in every dialect. `[` opens a quoted identifier only in
    T-SQL: elsewhere it is an array subscript or constructor, and `a[b[1]]`
    would read `]]` as an escape.
    """
    n = len(text)
    ch = text[i]
    backslash = rules.backslash
    if (rules.raw_strings and ch in "rR" and i + 1 < n and text[i + 1] in "'\""
            and not (i > 0 and _IDENT_CHARS.match(text[i - 1]))):
        # Databricks `r'C:\'`: a raw string, where a backslash escapes nothing.
        close = text.find(text[i + 1], i + 2)
        return n if close == -1 else close + 1
    if ch == "'":                          # standard or E-prefixed string
        # Only treat a preceding e/E as the E-prefix if it isn't itself the
        # tail of a longer identifier (e.g. `CASE'x'` is CASE, not E'x').
        prev2 = text[i - 2] if i > 1 else ""
        escapes = backslash or (i > 0 and text[i - 1] in "eE"
                                and not _IDENT_CHARS.match(prev2))
        i += 1
        while i < n:
            if escapes and text[i] == "\\" and i + 1 < n:
                i += 2
                continue
            if text[i] == "'" and not (i + 1 < n and text[i + 1] == "'"):
                return i + 1
            i += 2 if text[i] == "'" else 1
        return n
    if ch == '"' and rules.dq_string:      # Databricks: a string, and `\"` escapes
        i += 1
        while i < n:
            if backslash and text[i] == "\\" and i + 1 < n:
                i += 2
                continue
            if text[i] == '"' and not (i + 1 < n and text[i + 1] == '"'):
                return i + 1
            i += 2 if text[i] == '"' else 1
        return n
    if ch == '"':                          # quoted identifier
        close = text.find('"', i + 1)
        return n if close == -1 else close + 1
    if ch == "`" and rules.backtick:       # Databricks quoted identifier; `` escapes
        i += 1
        while i < n:
            if text[i] == "`":
                if i + 1 < n and text[i + 1] == "`":
                    i += 2
                    continue
                return i + 1
            i += 1
        return n
    if ch == "[" and rules.brackets:
        # T-SQL bracket-quoted identifier: [my col], and `]]` escapes a literal
        # `]` inside one. Without this a bracketed name containing a semicolon
        # (`[my;col]`) splits mid-identifier: lossless, so the file survives,
        # but every fragment then fails to parse and the file goes unformatted.
        i += 1
        while i < n:
            if text[i] == "]":
                if i + 1 < n and text[i + 1] == "]":   # ]] -> escaped
                    i += 2
                    continue
                return i + 1
            i += 1
        return n
    if text.startswith("--", i) or (rules.slash_comment and text.startswith("//", i)):
        nl = text.find("\n", i)
        return n if nl == -1 else nl
    if text.startswith("/*", i) and not rules.nested_comments:
        close = text.find("*/", i + 2)
        return n if close == -1 else close + 2
    if text.startswith("/*", i):
        depth, i = 1, i + 2
        while i < n and depth:
            if text.startswith("/*", i):
                depth, i = depth + 1, i + 2
            elif text.startswith("*/", i):
                depth, i = depth - 1, i + 2
            else:
                i += 1
        return i
    if ch == "$" and rules.dollar and (m := DOLLAR_TAG.match(text, i)) and (
            rules.dollar == "tagged" or m.group(0) == "$$"):
        tag = m.group(0)
        end = text.find(tag, m.end())
        return n if end == -1 else end + len(tag)
    return None


def _split_on_semicolons(text: str, rules: ScanRules) -> list[str]:
    parts: list[str] = []
    start = i = 0
    n = len(text)
    opaque = regions(text, rules)
    while i < n:
        ch = text[i]
        opaque_end = opaque.get(i)
        if opaque_end is not None:
            i = opaque_end
        elif ch == ";":
            i += 1
            while i < n and text[i] in " \t":   # keep same-line trailer with the statement
                i += 1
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
