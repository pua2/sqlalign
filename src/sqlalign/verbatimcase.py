"""`keyword_case` for the statements kept as written (`sqlalign.verbatim`, and the
commands the layout leaves alone by decision).

They have no parse to say which word is a keyword and which a name, and a name that
reads like a keyword (`lock table Comment`, `exec Print @x`) must keep its case, so no
word is guessed at. Each shape below is the whole statement: its own words are named
groups (`k1`, `k2`, ...), and the names, strings, numbers and variables between them are
matched but never captured. A statement that fits no shape whole stays exactly as
written, so a statement is cased in every keyword or in none, never in some. Only the
captured words change, and only in case.
"""
import re
from typing import NamedTuple

from sqlalign.scan import comment_end, scan_comments, scan_rules

_PART = r'(?:"[^"]*"|\[[^\]]*\]|`[^`]*`|[\w$#@]+)'
_NAME = rf"{_PART}(?:\s*\.\s*{_PART})*"
_NAMES = rf"{_NAME}(?:\s*,\s*{_NAME})*"
# A comment ends at its first `*/`. `.*?` could also run on over the next comment, and a
# row of twenty of them then took seconds to refuse.
_COMMENT = r"/\*(?:[^*]|\*(?!/))*\*/"
# What may sit between two words: space, `/* */` and a `--` comment that ends its line.
_S = rf"(?:\s|{_COMMENT}|--[^\n]*\n)+"
# The end of a statement: an optional `;` and comments after it.
_END = rf"(?:{_S})?;?(?:\s|{_COMMENT}|--[^\n]*(?:\n|$))*$"
_STRING = r"(?:[Nn]?'(?:[^']|'')*')"
_VAR = r"@[\w$#@]+"
_NUMBER = r"-?\d+(?:\.\d+)?"
_ATOM = rf"(?:{_STRING}|{_VAR}|{_NUMBER})"
_LOCK_MODE = (r"ACCESS\s+SHARE|ROW\s+SHARE|ROW\s+EXCLUSIVE|SHARE\s+UPDATE\s+EXCLUSIVE"
              r"|SHARE\s+ROW\s+EXCLUSIVE|SHARE|EXCLUSIVE|ACCESS\s+EXCLUSIVE")
_VACUUM_MODE = rf"FULL|FREEZE|VERBOSE|ANALYZE|ANALYSE|RECLUSTER|REINDEX|SORT{_S}ONLY|DELETE{_S}ONLY"
# One mode of a transaction: `ISOLATION LEVEL level`, `READ ONLY`, `READ WRITE`, `[NOT] DEFERRABLE`.
_TX_MODE = (rf"(?:ISOLATION{_S}LEVEL{_S}(?:SERIALIZABLE|REPEATABLE{_S}READ|READ{_S}COMMITTED"
            rf"|READ{_S}UNCOMMITTED)|READ{_S}(?:ONLY|WRITE)|(?:NOT{_S})?DEFERRABLE)")
_TX_MODES = rf"(?P<k5>{_TX_MODE}(?:(?:{_S}|\s*,\s*){_TX_MODE})*)"
# BEGIN | START [TRANSACTION | WORK] mode [[,] mode ...]: the modes are the grammar's words.
# `TRAN` is T-SQL's spelling only, so it is left out where `_TRANSACTION_SHAPES` reads first.
_BEGIN_HEAD = rf"(?P<k1>BEGIN|START)(?:{_S}(?P<k2>TRANSACTION|WORK))?"
_BEGIN_TRAN_HEAD = rf"(?P<k1>BEGIN|START)(?:{_S}(?P<k2>TRAN|TRANSACTION|WORK))?"
_BEGIN_END = rf"{_S}{_TX_MODES}{_END}"
# SET [SESSION | LOCAL] TRANSACTION mode ... ; SET SESSION CHARACTERISTICS AS TRANSACTION mode ...
_SET_MODES = (rf"(?P<k1>SET){_S}(?:(?:(?P<k2>SESSION|LOCAL){_S})?(?P<k3>TRANSACTION)"
              rf"|(?P<k4>SESSION{_S}CHARACTERISTICS{_S}AS{_S}TRANSACTION)){_S}{_TX_MODES}{_END}")
_ALTER_TABLE = (rf"(?P<k1>ALTER){_S}(?P<k2>TABLE){_S}(?:(?P<k3>IF{_S}EXISTS){_S})?"
                rf"(?:(?P<k4>ONLY){_S})?{_NAME}{_S}")
# `PRINT 'a' + @b`: a string, a variable or a number, joined by `+`.
_CONCAT = rf"{_ATOM}(?:\s*\+\s*{_ATOM})*"
# An `EXEC` argument: `[@p =] value [OUTPUT]`, a value being an atom, `NULL` or `DEFAULT`.
# Every bare word of the arguments is then the statement's own (`_ARG_WORD`).
_EXEC_ARG = rf"(?:{_VAR}\s*=\s*)?(?:{_ATOM}|NULL|DEFAULT)(?:{_S}(?:OUTPUT|OUT))?"

_ALTER_DROP = (rf"(?P<k5>DROP)(?:{_S}(?P<k6>IF{_S}EXISTS))?{_S}{_NAME}"
               rf"(?:{_S}(?P<k7>CASCADE|RESTRICT))?{_END}")

# The whole statement, for `sqlalign.verbatim`, which decides before any parse.
ALTER_TABLE_DROP = re.compile(_ALTER_TABLE + _ALTER_DROP, re.IGNORECASE | re.DOTALL)

# `ALTER TABLE name action, action, ...`: sqlglot reads a `COLUMN`-less action as raw text in
# one version and as `DROP COLUMN` or `ADD COLUMN` in another, and respells it, so a list
# holding one is kept as written (`alter_list`). Each action is one of the shapes below. A
# type is a keyword when it is one of the built-ins and a name otherwise (`citext`, `my_type`).
_TYPE_WORDS = (r"SMALLINT|INTEGER|INT|BIGINT|TINYINT|TEXT|VARCHAR|NVARCHAR|CHAR|NCHAR|"
               rf"CHARACTER(?:{_S}VARYING)?|NUMERIC|DECIMAL|REAL|DOUBLE{_S}PRECISION|FLOAT|"
               r"BOOLEAN|BOOL|BIT|DATE|TIMESTAMPTZ|TIMESTAMP|TIME|DATETIME2|DATETIME|UUID|"
               r"JSONB|JSON|BYTEA|MONEY")
_TYPE_ARGS = r"(?:\s*\(\s*(?:\d+(?:\s*,\s*\d+)?|MAX)\s*\))?(?:\s*\[\d*\])*"
_TYPE = (rf"(?:(?P<k4>(?:{_TYPE_WORDS})\b{_TYPE_ARGS}(?:{_S}(?:WITH|WITHOUT){_S}TIME{_S}ZONE)?)"
         rf"|{_NAME}{_TYPE_ARGS})")
_ALTER_ACTIONS = tuple(re.compile(p, re.IGNORECASE | re.DOTALL) for p in (
    rf"(?P<k1>DROP)(?:{_S}(?P<k2>COLUMN|CONSTRAINT))?(?:{_S}(?P<k3>IF{_S}EXISTS))?{_S}{_NAME}"
    rf"(?:{_S}(?P<k4>CASCADE|RESTRICT))?",
    rf"(?P<k1>ALTER)(?:{_S}(?P<k2>COLUMN))?{_S}{_NAME}{_S}(?P<k3>TYPE|SET{_S}DATA{_S}TYPE){_S}"
    rf"{_TYPE}",
    rf"(?P<k1>ALTER)(?:{_S}(?P<k2>COLUMN))?{_S}{_NAME}{_S}(?P<k3>SET|DROP){_S}(?P<k4>NOT{_S}NULL)",
    rf"(?P<k1>ADD)(?:{_S}(?P<k2>COLUMN))?(?:{_S}(?P<k3>IF{_S}NOT{_S}EXISTS))?{_S}{_NAME}{_S}"
    rf"{_TYPE}(?:{_S}(?P<k5>NOT{_S}NULL|NULL))?",
    rf"(?P<k1>RENAME)(?:{_S}(?P<k2>COLUMN))?{_S}{_NAME}{_S}(?P<k3>TO){_S}{_NAME}",
))
_LIST_END = re.compile(_END)
_ALTER_HEAD = re.compile(_ALTER_TABLE, re.IGNORECASE | re.DOTALL)
_LIST_BREAK = re.compile(rf"(?:\s|{_COMMENT})*,(?:\s|{_COMMENT})*")


def _own_words(found: re.Match) -> list[tuple[int, int]]:
    """`(start, end)` of each word of `found`'s keyword groups."""
    return [(found.start(name) + word.start("w"), found.start(name) + word.end("w"))
            for name in found.re.groupindex
            if name.startswith("k") and found.group(name) is not None
            for word in _WORD.finditer(found.group(name)) if word.group("w")]


def alter_list(statement: str) -> list[tuple[int, int]]:
    """`(start, end)` of each keyword of `ALTER TABLE name action, action, ...` when it holds
    two or more actions, each one of the shapes above, and one of them has no `COLUMN` or
    `CONSTRAINT` word (the spelling sqlglot reads differently by version); none otherwise."""
    head = _ALTER_HEAD.match(statement)
    if head is None:
        return []
    own = _own_words(head)
    at, actions, bare = head.end(), 0, False
    while True:
        for shape in _ALTER_ACTIONS:
            one = shape.match(statement, at)
            if one is not None:
                break
        else:
            return []
        bare = bare or one.group("k2") is None
        own += _own_words(one)
        actions += 1
        at = one.end()
        comma = _LIST_BREAK.match(statement, at)
        if comma is None:
            break
        at = comma.end()
    if not _LIST_END.match(statement, at) or actions < 2 or not bare:
        return []
    return sorted(own)


class _AlterList:
    """`re.Pattern.match` for `alter_list`, so `sqlalign.verbatim` reads it like a regex."""

    @staticmethod
    def match(statement: str, pos: int = 0):
        return alter_list(statement[pos:]) or None


ALTER_TABLE_LIST = _AlterList()

# `SET`: the statements below carry a setting and its value, and sqlglot reads some of them
# as raw text and the rest with a value dropped or an option read as a column (`SET search_path
# TO a, Local` keeps `a` alone). Each is cased by its own words, a value that is a name or a
# string as written. A bare value is a keyword only where the setting makes it one: `DEFAULT`
# and `ON` / `OFF` as the one value, `LOCAL` for the time zone, `NONE` for the role.
_O = rf"(?:{_S})?"
_TO = rf"(?:{_S}(?P<k3>TO){_S}|{_O}={_O})"
_SETTING = rf"(?P<k1>SET)(?:{_S}(?P<k2>SESSION|LOCAL))?{_S}{_NAME}{_TO}"
_SET_VALUE = rf"(?:{_ATOM}|{_NAME})"
# A list of values is kept as written whole (`SET x TO on, off`); one value alone is cased.
_SET_SETTINGS = tuple(re.compile(p, re.IGNORECASE | re.DOTALL) for p in (
    rf"{_SETTING}(?P<k4>DEFAULT|ON|OFF){_END}",
    rf"{_SETTING}(?P<vals>{_SET_VALUE}){_END}",
    rf"{_SETTING}(?P<list>{_SET_VALUE}(?:{_O},{_O}{_SET_VALUE})+){_END}",
))
# Databricks and Snowflake keep the text after `=` as a string the engine stores and expands
# (`${my.flag}`), so every value is as written there: only `SET`, `SESSION` and `TO` are cased.
RAW_VALUE_DIALECTS = frozenset({"databricks", "snowflake"})
_SET_RAW = tuple(re.compile(p, re.IGNORECASE | re.DOTALL) for p in (
    rf"{_SETTING}(?P<list>{_SET_VALUE}(?:{_O},{_O}{_SET_VALUE})*){_END}",
))
# The commands that were kept as written when they named an account or a zone, and are
# cased whole only where a keyword is the value: `SET ROLE reporting` stays as it is.
_SET_COMMANDS = tuple(re.compile(p, re.IGNORECASE | re.DOTALL) for p in (
    rf"(?P<k1>SET)(?:{_S}(?P<k2>SESSION|LOCAL))?{_S}(?P<k3>TIME){_S}(?P<k4>ZONE){_S}"
    rf"(?:(?P<k5>LOCAL|DEFAULT)|{_ATOM}|{_NAME}){_END}",
    rf"(?P<k1>SET)(?:{_S}(?P<k2>SESSION|LOCAL))?{_S}(?P<k3>ROLE){_S}(?P<k4>NONE){_END}",
    rf"(?P<k1>SET)(?:{_S}(?P<k2>LOCAL))?{_S}(?P<k3>SESSION){_S}(?P<k4>AUTHORIZATION){_S}"
    rf"(?:(?P<k5>DEFAULT)|{_ATOM}|{_NAME}){_END}",
))
# T-SQL options that take a value: `SET DATEFIRST 7`, `SET LANGUAGE us_english`.
_TSQL_OPTIONS = (r"DATEFIRST|LANGUAGE|DATEFORMAT|LOCK_TIMEOUT|ROWCOUNT|TEXTSIZE|CONTEXT_INFO|"
                 r"QUERY_GOVERNOR_COST_LIMIT")
_TSQL_SET_SHAPES = tuple(re.compile(p, re.IGNORECASE | re.DOTALL) for p in (
    rf"(?P<k1>SET){_S}(?P<k2>{_TSQL_OPTIONS}){_S}{_SET_VALUE}{_END}",
    rf"(?P<k1>SET){_S}(?P<k2>DEADLOCK_PRIORITY){_S}(?:(?P<k3>LOW|NORMAL|HIGH)|{_SET_VALUE}){_END}",
))


class _AnyShape:
    """`re.Pattern.match` over several shapes, so `sqlalign.verbatim` reads them like one."""

    def __init__(self, shapes: tuple[re.Pattern, ...]):
        self.shapes = shapes

    def match(self, statement: str, pos: int = 0):
        return next((m for shape in self.shapes if (m := shape.match(statement, pos))), None)


SET_SETTING = _AnyShape(_SET_SETTINGS)
SET_RAW = _AnyShape(_SET_RAW)
SET_COMMAND = _AnyShape(_SET_COMMANDS)
TSQL_SET_STATEMENT = _AnyShape(_TSQL_SET_SHAPES)

# `ALTER TABLE name DROP ...` as T-SQL's and Snowflake's ALTER TABLE pages give it, where
# sqlglot reads no action: a `COLUMN`-less name, a list, and the fixed phrases. A name is
# never captured, whatever it is spelled like. A bare `COLUMN` or `CONSTRAINT` is no name:
# a statement that ends there is not one of these.
_GAP = rf"(?:\s|{_COMMENT}|--[^\n]*\n)*"
_WORD_END = r"(?![\w$#@])"
_DROPPED = rf"(?!(?:COLUMN|CONSTRAINT){_WORD_END}){_NAME}"
_COLUMNS = rf"\s*\(\s*{_NAMES}\s*\)"
_BEHAVIOR = rf"(?:{_S}(?P<kbehavior>CASCADE|RESTRICT){_WORD_END})?"


def _any_of(*patterns: str) -> _AnyShape:
    return _AnyShape(tuple(re.compile(p, re.IGNORECASE | re.DOTALL) for p in patterns))


class _DropGrammar(NamedTuple):
    head: re.Pattern                    # up to the first thing dropped
    phrases: _AnyShape                  # a fixed phrase that is the whole rest of the statement
    first: _AnyShape                    # the first item of a list
    more: _AnyShape                     # an item after a comma
    options: _AnyShape                  # inside the `WITH (...)` a constraint's name may take
    behavior: re.Pattern | None         # after a name that is the only one


def _drop_head(if_exists: str) -> re.Pattern:
    return re.compile(rf"(?P<k1>ALTER){_S}(?P<k2>TABLE){_S}{if_exists}{_NAME}{_S}"
                      rf"(?P<k3>DROP){_S}", re.IGNORECASE | re.DOTALL)


_EXISTS = rf"(?:(?P<kexists>IF{_S}EXISTS){_S})?"
_DROP_GRAMMARS = {
    "tsql": _DropGrammar(
        head=_drop_head(""),
        phrases=_any_of(),
        first=_any_of(
            rf"(?P<kperiod>PERIOD{_S}FOR{_S}SYSTEM_TIME){_WORD_END}",
            rf"(?:(?P<kind>COLUMN|CONSTRAINT){_S})?{_EXISTS}{_DROPPED}"),
        more=_any_of(
            rf"(?P<kperiod>PERIOD{_S}FOR{_S}SYSTEM_TIME){_WORD_END}",
            rf"(?:(?P<kind>COLUMN|CONSTRAINT){_S}{_EXISTS})?{_DROPPED}"),
        options=_any_of(
            r"(?P<k1>MAXDOP)\s*=\s*\d+",
            rf"(?P<k1>ONLINE)\s*=\s*(?P<k2>ON|OFF){_WORD_END}",
            rf"(?P<k1>MOVE){_S}(?P<k2>TO){_S}{_NAME}(?:{_COLUMNS})?"),
        behavior=None),
    "snowflake": _DropGrammar(
        head=_drop_head(rf"(?:(?P<kif>IF{_S}EXISTS){_S})?"),
        phrases=_any_of(*(rf"{phrase}{_END}" for phrase in (
            rf"(?P<k1>CLUSTERING{_S}KEY)",
            rf"(?P<k1>PRIMARY{_S}KEY){_BEHAVIOR}",
            rf"(?P<k1>UNIQUE|FOREIGN{_S}KEY){_COLUMNS}{_BEHAVIOR}",
            rf"(?P<k1>SEARCH{_S}OPTIMIZATION)",
            rf"(?P<k1>ALL{_S}ROW{_S}ACCESS{_S}POLICIES)",
            rf"(?P<k1>ROW{_S}ACCESS{_S}POLICY|PRIVACY{_S}POLICY){_S}{_NAME}",
            rf"(?P<k1>STORAGE{_S}LIFECYCLE{_S}POLICY)",
            rf"(?P<k1>DATA{_S}METRIC{_S}FUNCTION){_S}{_NAME}{_S}(?P<k2>ON){_COLUMNS}",
        ))),
        first=_any_of(rf"(?:(?P<kind>COLUMN){_S})?{_EXISTS}{_DROPPED}"),
        more=_any_of(_DROPPED),
        options=_any_of(),
        behavior=re.compile(_BEHAVIOR, re.IGNORECASE | re.DOTALL)),
}
_WITH_OPEN, _NEXT_OPTION, _WITH_CLOSE = (re.compile(p, re.IGNORECASE | re.DOTALL) for p in (
    rf"{_GAP}(?P<kwith>WITH){_GAP}\({_GAP}", rf"{_GAP},{_GAP}", rf"{_GAP}\)"))


def _with_options(grammar: _DropGrammar, statement: str, at: int):
    """`(end, words)` of the `WITH (option, ...)` at `at`; `(at, [])` when none opens
    there and None when one does that is not the grammar's."""
    opened = _WITH_OPEN.match(statement, at)
    if opened is None or not grammar.options.shapes:
        return at, []
    words, at = _own_words(opened), opened.end()
    while True:
        option = grammar.options.match(statement, at)
        if option is None:
            return None
        words += _own_words(option)
        comma = _NEXT_OPTION.match(statement, option.end())
        if comma is None:
            break
        at = comma.end()
    closed = _WITH_CLOSE.match(statement, option.end())
    return None if closed is None else (closed.end(), words)


def alter_drop(statement: str, dialect: str) -> list[tuple[int, int]]:
    """`(start, end)` of each keyword of a T-SQL or Snowflake `ALTER TABLE name DROP ...`
    that the whole statement is, none otherwise. None too for the one form the layout
    reads itself, a single name after `COLUMN` or `CONSTRAINT` with no `WITH (...)`."""
    grammar = _DROP_GRAMMARS.get(dialect)
    head = grammar.head.match(statement) if grammar else None
    if head is None:
        return []
    own, at = _own_words(head), head.end()
    phrase = grammar.phrases.match(statement, at)
    if phrase:
        return sorted(own + _own_words(phrase))
    shapes, items, keyword, column, options = grammar.first, 0, False, False, False
    while True:
        one = shapes.match(statement, at)
        if one is None:
            return []
        own += _own_words(one)
        kind = one.groupdict().get("kind")
        if kind:
            keyword, column = True, kind.upper() == "COLUMN"
        items, at = items + 1, one.end()
        if not column and not one.groupdict().get("kperiod"):
            found = _with_options(grammar, statement, at)
            if found is None:
                return []
            options = options or bool(found[1])
            at, own = found[0], own + found[1]
        comma = _LIST_BREAK.match(statement, at)
        if comma is None:
            break
        shapes, at = grammar.more, comma.end()
    if items == 1 and grammar.behavior:
        behavior = grammar.behavior.match(statement, at)
        own, at = own + _own_words(behavior), behavior.end()
    if not _LIST_END.match(statement, at) or (items == 1 and keyword and not options):
        return []
    return sorted(own)


class _AlterDrop:
    """`re.Pattern.match` for `alter_drop` in one dialect, so `sqlalign.verbatim` reads it
    like a regex."""

    def __init__(self, dialect: str) -> None:
        self.dialect = dialect

    def match(self, statement: str, pos: int = 0):
        return alter_drop(statement[pos:], self.dialect) or None


TSQL_ALTER_DROP, SNOWFLAKE_ALTER_DROP = _AlterDrop("tsql"), _AlterDrop("snowflake")

_OTHER_SHAPES = tuple(
    re.compile(p, re.IGNORECASE | re.DOTALL) for p in (
    # LOCK [TABLE] [ONLY] names [IN mode MODE [NOWAIT]]
    rf"(?P<k1>LOCK){_S}(?:(?P<k2>TABLE){_S})?(?:(?P<k3>ONLY){_S})?{_NAMES}{_S}(?P<k4>IN){_S}"
    rf"(?P<k5>{_LOCK_MODE}){_S}(?P<k6>MODE)(?:{_S}(?P<k7>NOWAIT))?{_END}",
    rf"(?P<k1>LOCK){_S}(?:(?P<k2>TABLE){_S})?(?:(?P<k3>ONLY){_S})?{_NAMES}{_END}",
    # VACUUM [FULL | FREEZE | VERBOSE | ANALYZE | SORT ONLY | DELETE ONLY | REINDEX ...]
    # [name [TO n PERCENT]] [BOOST]; a last word that is one of those is not told from a name
    rf"(?P<k1>VACUUM)(?:{_S}(?P<k2>(?:{_VACUUM_MODE})(?:{_S}(?:{_VACUUM_MODE}))*))?"
    rf"(?:{_S}(?!(?:{_VACUUM_MODE})\b){_NAME}(?:{_S}(?P<k3>TO){_S}\d+{_S}(?P<k4>PERCENT))?)?"
    rf"(?:{_S}(?P<k5>BOOST))?{_END}",
    # ALTER TABLE name OWNER TO name | REPLICA IDENTITY ... | APPEND FROM name
    rf"{_ALTER_TABLE}(?P<k5>OWNER{_S}TO){_S}{_NAME}{_END}",
    rf"{_ALTER_TABLE}(?P<k5>REPLICA{_S}IDENTITY){_S}(?:(?P<k6>DEFAULT|FULL|NOTHING)"
    rf"|(?P<k7>USING{_S}INDEX){_S}{_NAME}){_END}",
    rf"{_ALTER_TABLE}(?P<k5>APPEND{_S}FROM){_S}{_NAME}(?:{_S}(?P<k6>IGNOREEXTRA|FILLTARGET))?{_END}",
    # ALTER TABLE name DROP [IF EXISTS] column [CASCADE | RESTRICT]: the `COLUMN`-less form,
    # which sqlglot reads as raw text or respells as `DROP COLUMN` by version
    rf"{_ALTER_TABLE}{_ALTER_DROP}",
    # CREATE ROLE|USER|GROUP name [[WITH] PASSWORD 'x'] ; CREATE SCHEMA name AUTHORIZATION name
    rf"(?P<k1>CREATE){_S}(?P<k2>ROLE|USER|GROUP){_S}{_NAME}"
    rf"(?:{_S}(?:(?P<k3>WITH){_S})?(?P<k4>PASSWORD){_S}{_STRING})?{_END}",
    rf"(?P<k1>CREATE){_S}(?P<k2>SCHEMA){_S}{_NAME}{_S}(?P<k3>AUTHORIZATION){_S}{_NAME}{_END}",
    # BEGIN | START | END | COMMIT | ROLLBACK [TRAN | TRANSACTION | WORK [name]]
    rf"(?P<k1>BEGIN|START|END|COMMIT|ROLLBACK|ABORT)"
    rf"(?:{_S}(?P<k2>TRAN|TRANSACTION|WORK)(?:{_S}{_NAME})?)?{_END}",
    _BEGIN_TRAN_HEAD + _BEGIN_END,
    # RESET ALL | RESET name ; DISCARD ALL | PLANS | SEQUENCES | TEMP | TEMPORARY
    rf"(?P<k1>RESET){_S}(?:(?P<k2>ALL)|{_NAME}){_END}",
    rf"(?P<k1>DISCARD){_S}(?P<k2>ALL|PLANS|SEQUENCES|TEMP|TEMPORARY){_END}",
    # REINDEX kind [CONCURRENTLY] name ; CALL name(literals) ; LISTEN name
    rf"(?P<k1>REINDEX){_S}(?P<k2>TABLE|INDEX|SCHEMA|DATABASE|SYSTEM){_S}"
    rf"(?:(?P<k3>CONCURRENTLY){_S}(?={_NAME}{_END}))?{_NAME}{_END}",
    rf"(?P<k1>CALL){_S}{_NAME}\s*\(\s*(?:{_STRING}|{_NUMBER})?(?:\s*,\s*(?:{_STRING}|{_NUMBER}))*\s*\)"
    rf"{_END}",
    rf"(?P<k1>LISTEN){_S}{_NAME}{_END}",
    # T-SQL: WAITFOR DELAY|TIME 'x'; SAVE TRAN name; USE name; GOTO name; CHECKPOINT; REVERT;
    # RECONFIGURE [WITH OVERRIDE]
    rf"(?P<k1>WAITFOR){_S}(?P<k2>DELAY|TIME){_S}(?:{_STRING}|{_VAR}){_END}",
    rf"(?P<k1>SAVE){_S}(?P<k2>TRAN|TRANSACTION)(?:{_S}{_NAME})?{_END}",
    rf"(?P<k1>USE|GOTO|KILL){_S}(?:{_NAME}|{_ATOM}){_END}",
    rf"(?P<k1>CHECKPOINT|REVERT)(?:{_S}{_NUMBER})?{_END}",
    rf"(?P<k1>RECONFIGURE)(?:{_S}(?P<k2>WITH){_S}(?P<k3>OVERRIDE))?{_END}",
    # T-SQL: CREATE STATISTICS name ON table (column, ...); ALTER TABLE name ENABLE|DISABLE
    # TRIGGER ALL | names
    rf"(?P<k1>CREATE){_S}(?P<k2>STATISTICS){_S}{_NAME}{_S}(?P<k3>ON){_S}{_NAME}\s*"
    rf"\(\s*{_NAMES}\s*\){_END}",
    rf"{_ALTER_TABLE}(?P<k5>ENABLE|DISABLE){_S}(?P<k6>TRIGGER){_S}(?:(?P<k7>ALL)|{_NAMES}){_END}",
    # OPEN | CLOSE | DEALLOCATE [GLOBAL] cursor
    rf"(?P<k1>OPEN|CLOSE|DEALLOCATE){_S}(?:(?P<k2>GLOBAL){_S}(?={_NAME}{_END}))?{_NAME}{_END}",
    # FETCH [dir] FROM [GLOBAL] cursor [INTO @v, ...]
    rf"(?P<k1>FETCH){_S}(?:(?P<k2>NEXT|PRIOR|FIRST|LAST){_S})?(?P<k3>FROM){_S}"
    rf"(?:(?P<k4>GLOBAL){_S}(?={_NAME}))?{_NAME}"
    rf"(?:{_S}(?P<k5>INTO){_S}{_VAR}(?:\s*,\s*{_VAR})*)?{_END}",
    # PRINT 'a' + @b ; THROW [n, 'msg', n] ; RAISERROR('msg', sev, state, args) [WITH options]
    rf"(?P<k1>PRINT){_S}{_CONCAT}{_END}",
    rf"(?P<k1>THROW)(?:{_S}{_ATOM}\s*,\s*{_ATOM}\s*,\s*{_ATOM})?{_END}",
    rf"(?P<k1>RAISERROR)\s*\(\s*{_ATOM}(?:\s*,\s*{_ATOM})*\s*\)"
    rf"(?:{_S}(?P<k2>WITH){_S}(?P<k3>(?:NOWAIT|LOG|SETERROR)(?:\s*,\s*(?:NOWAIT|LOG|SETERROR))*))?"
    rf"{_END}",
    # EXEC [@rc =] name [@p = value [OUTPUT], ...]
    rf"(?P<k1>EXEC|EXECUTE){_S}(?:{_VAR}\s*=\s*)?{_NAME}"
    rf"(?:{_S}(?P<args>{_EXEC_ARG}(?:\s*,\s*{_EXEC_ARG})*))?{_END}",
))

# The dialects with no transaction names, where the word after `BEGIN TRANSACTION` is a mode
# (in T-SQL `begin tran Deferrable` names the transaction).
_TRANSACTION_MODE_DIALECTS = frozenset({"postgres", "redshift"})
_TRANSACTION_SHAPES = tuple(re.compile(p, re.IGNORECASE | re.DOTALL)
                            for p in (_BEGIN_HEAD + _BEGIN_END, _SET_MODES))

_SHAPES = _SET_SETTINGS + _SET_COMMANDS + _TSQL_SET_SHAPES + _OTHER_SHAPES
_SHAPES_RAW = _SET_RAW + _SET_COMMANDS + _OTHER_SHAPES

# A word of a captured span, past the comments and commas inside it.
_WORD = re.compile(r"/\*.*?\*/|--[^\n]*|(?P<w>[A-Za-z_]+)", re.DOTALL)
# A bare word of `EXEC` arguments, past strings, variables, numbers and comments.
_ARG_WORD = re.compile(
    r"[Nn]?'(?:[^']|'')*'|@[\w$#@]+|/\*.*?\*/|--[^\n]*|\d[\w.]*|(?P<w>[^\W\d]\w*)", re.DOTALL)


# The bare words of a `SET` value that are keywords: a name is anything else.
_VALUE_WORDS = frozenset({"NULL", "TRUE", "FALSE"})
_VALUE_WORD = re.compile(r"""[Nn]?'(?:[^']|'')*'|"[^"]*"|\[[^\]]*\]|`[^`]*`|@[\w$#@]+|\d[\w.]*"""
                         r"|(?P<w>[^\W\d][\w$#]*)")


def flat_comments(statement: str, dialect: str) -> str:
    """`statement`, every offset the same, with a comment inside a comment masked where
    `dialect` nests them, so the shapes (whose `_COMMENT` ends at its first `*/`) read the
    whole of it as one. A comment that never closes is left as nothing any shape reads."""
    if not dialect or statement.count("/*") < 2:
        return statement
    rules = scan_rules(dialect)
    if not rules.nested_comments:
        return statement
    out, at = [], 0
    for comment in scan_comments(statement, rules):
        if comment.style == "line" or comment.verbatim.count("/*") < 2:
            continue
        inner = re.sub(r"[/*]", "x", comment.text)
        closed = comment_end(comment.verbatim + " ", 0) == len(comment.verbatim)
        out += [statement[at:comment.start], f"/*{inner}*/" if closed else "\0" * len(
            comment.verbatim)]
        at = comment.end
    return "".join([*out, statement[at:]])


def spans(statement: str, dialect: str = "") -> list[tuple[int, int]]:
    """`(start, end)` of each word of `statement` that is its own, `end` exclusive, when
    one shape fits the whole statement; none when none does. The token guard reads these
    as the words whose case may move, and nothing else of the statement."""
    shapes = _SHAPES_RAW if dialect in RAW_VALUE_DIALECTS else _SHAPES
    statement = flat_comments(statement, dialect)
    return (transaction_spans(statement, dialect) or alter_drop(statement, dialect)
            or shape_spans(shapes, statement) or alter_list(statement))


def transaction_spans(statement: str, dialect: str) -> list[tuple[int, int]]:
    """`spans` of a transaction statement with modes (`start transaction read only`) in a
    dialect that has no transaction names; none for any other statement or dialect."""
    if dialect not in _TRANSACTION_MODE_DIALECTS:
        return []
    return shape_spans(_TRANSACTION_SHAPES, flat_comments(statement, dialect))


def raw_value_words(statement: str, dialect: str) -> list[int]:
    """The offset of each bare word of a `SET` value that `dialect` keeps as written
    (`RAW_VALUE_DIALECTS`): the guard treats each as a name whatever it is spelled like."""
    if dialect not in RAW_VALUE_DIALECTS:
        return []
    found = SET_RAW.match(flat_comments(statement, dialect))
    if found is None or not found.group("list"):
        return []
    at = found.start("list")
    return [at + w.start("w") for w in _VALUE_WORD.finditer(found.group("list")) if w.group("w")]


def shape_spans(shapes: tuple[re.Pattern, ...], statement: str) -> list[tuple[int, int]]:
    """`spans` over `shapes`, which name their own words `k1`, `k2`, ... and the bare
    words of a statement's arguments `args`."""
    for shape in shapes:
        found = shape.match(statement)
        if found is None:
            continue
        own = [
            (start + word.start("w"), start + word.end("w"))
            for name in found.re.groupindex
            if name.startswith("k") and found.group(name) is not None
            for start in [found.start(name)]
            for word in _WORD.finditer(found.group(name)) if word.group("w")]
        if found.groupdict().get("vals"):
            at = found.start("vals")
            own += [(at + w.start("w"), at + w.end("w"))
                    for w in _VALUE_WORD.finditer(found.group("vals"))
                    if (w.group("w") or "").upper() in _VALUE_WORDS]
        if found.groupdict().get("args"):
            at = found.start("args")
            own += [(at + w.start("w"), at + w.end("w"))
                    for w in _ARG_WORD.finditer(found.group("args")) if w.group("w")]
        return sorted(own)
    return []


def recase(statement: str, case: str, dialect: str = "") -> str:
    """`statement` (its leading comments already off) with its own words in `case`
    (`upper` or `lower`); the text as written when no shape fits it whole."""
    fold = str.upper if case == "upper" else str.lower
    out, at = [], 0
    for start, end in spans(statement, dialect):
        out += [statement[at:start], fold(statement[start:end])]
        at = end
    out.append(statement[at:])
    return "".join(out)
