"""Run the last release and this checkout over the corpus and report what moved.

    uv run python tools/differential.py [--baseline VERSION|PATH] [--report FILE]

The golden fixtures say what the author already thought of. The corpus under
`tests/corpus/` is SQL nobody on this project wrote, and this is the release
gate that runs it: the baseline (a release from PyPI, installed into a throwaway
virtualenv by `uv`, the latest by default) and the candidate (this checkout)
each format every corpus file in that folder's dialect, and the report says,
per file, what the candidate did differently.

The gate fails, and the exit status is 1, when the candidate has:

  * an internal error (a crash, or a statement declined as `error`);
  * a string literal, comment or token that is not the input's (the token guard,
    run over the whole file as a backstop to the per-statement run);
  * a second run that changes its own output;
  * a golden fixture that moved (`tests/test_golden.py` fails);
  * or CPU time spent formatting above `SLOWER_LIMIT` times the baseline's.

Reported but not gating: files whose output differs from the baseline's, the
statements declined by each side, and the output lines made longer than the
width than the input had (`tools/overwidth.py`'s rule).

    --baseline 1.8.0                that release from PyPI
    --baseline path/to/checkout     a source tree, built and installed
    --baseline-python PATH          an interpreter that already has the baseline
    --sqlglot locked|newest         both sides on this checkout's locked sqlglot (default),
                                    or both on the newest the range allows
    --dialect NAME                  override the folder's dialect
    --preset NAME                   both sides format with this preset (repeatable;
                                    `all` for every preset this checkout has); each
                                    file runs once per preset, reported as `preset:file`.
                                    Without it, both sides use the default style
    --corpus DIR                    a different corpus (default tests/corpus)
    --no-golden                     skip the golden run

The two formatting runs are subprocesses that import nothing from this file but
the standard library and `sqlalign`, so the baseline can be any release.
"""
from __future__ import annotations

import argparse
import collections
import functools
import importlib.util
import json
import logging
import os
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import traceback

ROOT = pathlib.Path(__file__).resolve().parent.parent
CORPUS = ROOT / "tests" / "corpus"

# The dialect each corpus folder is written in. A folder not named here is not
# run unless `--dialect` is given: the older folders (sqlglot's fixtures, dbt
# macros) mix dialects and are covered by `tests/test_corpus.py` in all of them.
FOLDER_DIALECTS = {
    "sql-server-samples": "tsql",
    "amazon-redshift-utils": "redshift",
    "postgres-regress": "postgres",
}

WIDTH = 100

# The speed gate. Each side is timed by the CPU time of its own formatting, over the
# files both finished, so a busy machine's waiting is not counted; CPU time still moves
# by tens of percent with what else the machine runs, which the limit leaves room for.
# Below `MIN_TIMED` seconds of the baseline's time there is too little to judge.
SLOWER_LIMIT = 1.5
MIN_TIMED = 5.0


# ---- the worker: runs under the baseline's or the candidate's sqlalign ------

def work(files: list[tuple[str, str, str, str | None]], out,
         check_tokens: bool = False) -> None:
    """Format each (id, dialect, path, preset) and write one JSON line per file. The
    token check runs here, under the same sqlglot as the formatting. A preset of None
    is the default style; a preset this side's sqlalign does not have is a crash row,
    which on the baseline side is reported and does not gate."""
    from sqlalign.formatter import format_sql
    from sqlalign.style import HOUSE

    for ident, dialect, path, preset in files:
        text = pathlib.Path(path).read_bytes().decode("utf-8", errors="replace")
        row: dict = {"id": ident}
        started, spent = time.monotonic(), time.process_time()
        try:
            style = HOUSE
            if preset is not None:
                from sqlalign.style import preset_style
                style = preset_style(preset)
            first = format_sql(text, dialect, style)
            second = format_sql(first.text, dialect, style)
            row["cpu"] = round(time.process_time() - spent, 3)    # the token check aside
            row.update(
                output=first.text,
                again=second.text,
                statements=first.statements,
                declines=[[d.kind, d.reason] for d in first.declines],
            )
            if check_tokens:
                row["token"] = token_change(text, first.text, dialect, style)
        except BaseException as exc:  # a crash is a result, not the end of the run
            row["crash"] = "".join(traceback.format_exception_only(type(exc), exc)).strip()
        row["seconds"] = round(time.monotonic() - started, 2)
        out.write(json.dumps(row) + "\n")
        out.flush()


def run_worker(python: str, files, env_extra: dict[str, str], timeout: int,
               check_tokens: bool = False) -> dict[str, dict]:
    """Run the worker under `python` and return its rows by id."""
    with tempfile.TemporaryDirectory(prefix="differential-") as tmp:
        listing = pathlib.Path(tmp) / "files.json"
        results = pathlib.Path(tmp) / "rows.jsonl"
        listing.write_text(json.dumps(files))
        env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"} | env_extra
        try:
            done = subprocess.run(
                [python, str(pathlib.Path(__file__).resolve()), "--worker", str(listing),
                 str(results), *(["--check-tokens"] if check_tokens else [])],
                env=env, capture_output=True, text=True, timeout=timeout)
            failure = "" if done.returncode == 0 else done.stderr[-2000:]
        except subprocess.TimeoutExpired:
            failure = f"the run took longer than {timeout}s"
        rows = {}
        if results.exists():
            for line in results.read_text().splitlines():
                row = json.loads(line)
                rows[row["id"]] = row
        if failure:
            for ident, *_ in files:
                rows.setdefault(ident, {"id": ident, "crash": f"worker did not finish: {failure}"})
        return rows


# ---- the baseline -----------------------------------------------------------

def sqlglot_range() -> str:
    """The sqlglot requirement of pyproject.toml, e.g. `sqlglot>=30.14,<31`."""
    import tomllib

    deps = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["dependencies"]
    return next(d for d in deps if d.startswith("sqlglot"))


def make_env(target: str, venv: pathlib.Path, sqlglot: str) -> str:
    """A virtualenv with `target` and the given sqlglot requirement; its python."""
    uv = shutil.which("uv")
    if uv is None:
        raise SystemExit("uv is not on PATH: needed to build the environments")
    subprocess.run([uv, "venv", "-q", "--python", "3.12", str(venv)], check=True)
    python = str(venv / "bin" / "python")
    subprocess.run([uv, "pip", "install", "-q", "--python", python, target, sqlglot], check=True)
    return python


def baseline_target(spec: str | None) -> str:
    if spec and pathlib.Path(spec).exists():
        return str(pathlib.Path(spec).resolve())
    return f"sqlalign=={spec}" if spec else "sqlalign"


def versions_of(python: str, env_extra: dict[str, str] | None = None) -> str:
    """`sqlalign X, sqlglot Y` for an interpreter."""
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"} | (env_extra or {})
    done = subprocess.run(
        [python, "-c", "import sqlglot, sqlalign; print(f'sqlalign {sqlalign.__version__}, "
         "sqlglot {sqlglot.__version__}')"], capture_output=True, text=True, env=env)
    return done.stdout.strip() or "unknown"


# ---- the comparison ---------------------------------------------------------

def _overwidth():
    """tools/overwidth.py, loaded by path: it is a script, not a package."""
    spec = importlib.util.spec_from_file_location("overwidth", ROOT / "tools" / "overwidth.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


# A T-SQL routine's body is laid out piece by piece, each held to the guard with
# its own parse. sqlglot reads the whole routine as one command, so the guard run
# on it whole would call every keyword in the body a changed identifier: only
# its strings and comments are compared here.
_LEADING = re.compile(r"\s*(?:GO\b|--[^\n]*|/\*.*?\*/)", re.I | re.S)
_ROUTINE = re.compile(
    r"\s*(?:CREATE|ALTER)\s+(?:OR\s+ALTER\s+)?(?:PROC|PROCEDURE|FUNCTION|TRIGGER)\b", re.I)


def is_tsql_routine(statement: str) -> bool:
    """Whether the statement, past any leading GO and comments, creates a routine."""
    at = 0
    while (lead := _LEADING.match(statement, at)):
        at = lead.end()
    return bool(_ROUTINE.match(statement, at))


_BLOCK = re.compile(r"\s*(?:IF|ELSE|WHILE|BEGIN(?!\s+(?:DISTRIBUTED|TRAN|TRANSACTION|DIALOG"
                    r"|CONVERSATION)\b))\b", re.I)


def is_tsql_block(statement: str) -> bool:
    """Whether the statement, past any leading GO and comments, is a script-level `IF`,
    `ELSE`, `WHILE` or `BEGIN` block."""
    at = 0
    while (lead := _LEADING.match(statement, at)):
        at = lead.end()
    return bool(_BLOCK.match(statement, at))


# The reserved words of T-SQL (Microsoft's list): the words the layout may case in a block, and
# that cannot be a name unless quoted. A type name or a function (`Date`, `Text`) is not here.
_RESERVED = frozenset(re.findall(r"\w+", """
ADD ALL ALTER AND ANY AS ASC AUTHORIZATION BACKUP BEGIN BETWEEN BREAK BROWSE BULK BY CASCADE
CASE CHECK CHECKPOINT CLOSE CLUSTERED COALESCE COLLATE COLUMN COMMIT COMPUTE CONSTRAINT
CONTAINS CONTAINSTABLE CONTINUE CONVERT CREATE CROSS CURRENT CURRENT_DATE CURRENT_TIME
CURRENT_TIMESTAMP CURRENT_USER CURSOR DATABASE DBCC DEALLOCATE DECLARE DEFAULT DELETE DENY DESC
DISK DISTINCT DISTRIBUTED DOUBLE DROP DUMP ELSE END ERRLVL ESCAPE EXCEPT EXEC EXECUTE EXISTS
EXIT EXTERNAL FETCH FILE FILLFACTOR FOR FOREIGN FREETEXT FREETEXTTABLE FROM FULL FUNCTION GOTO
GRANT GROUP HAVING HOLDLOCK IDENTITY IDENTITY_INSERT IDENTITYCOL IF IN INDEX INNER INSERT
INTERSECT INTO IS JOIN KEY KILL LEFT LIKE LINENO LOAD MERGE NATIONAL NOCHECK NONCLUSTERED NOT
NULL NULLIF OF OFF OFFSETS ON OPEN OPENDATASOURCE OPENQUERY OPENROWSET OPENXML OPTION OR ORDER
OUTER OVER PERCENT PIVOT PLAN PRECISION PRIMARY PRINT PROC PROCEDURE PUBLIC RAISERROR READ
READTEXT RECONFIGURE REFERENCES REPLICATION RESTORE RESTRICT RETURN REVERT REVOKE RIGHT ROLLBACK
ROWCOUNT ROWGUIDCOL RULE SAVE SCHEMA SECURITYAUDIT SELECT SEMANTICKEYPHRASETABLE
SEMANTICSIMILARITYDETAILSTABLE SEMANTICSIMILARITYTABLE SESSION_USER SET SETUSER SHUTDOWN SOME
STATISTICS SYSTEM_USER TABLE TABLESAMPLE TEXTSIZE THEN TO TOP TRAN TRANSACTION TRIGGER TRUNCATE
TRY_CONVERT TSEQUAL UNION UNIQUE UNPIVOT UPDATE UPDATETEXT USE USER VALUES VARYING VIEW WAITFOR
WHEN WHERE WHILE WITH WITHIN WRITETEXT"""))


_DATE_FUNCTIONS = frozenset(("DATEADD", "DATEDIFF", "DATEDIFF_BIG", "DATENAME", "DATEPART",
                             "DATETRUNC", "DATE_BUCKET"))   # their first argument is a datepart
_DATEPARTS = frozenset(re.findall(r"\w+", """
YEAR YY YYYY QUARTER QQ Q MONTH MM M DAYOFYEAR DY Y DAY DD D WEEK WK WW WEEKDAY DW W HOUR HH
MINUTE MI N SECOND SS S MILLISECOND MS MICROSECOND MCS NANOSECOND NS TZOFFSET TZ ISO_WEEK ISOWK
ISOWW"""))
# T-SQL's table hints (Microsoft's "Table hints" page, the limited ones too), without `INDEX`,
# which is reserved.
_TABLE_HINTS = frozenset(re.findall(r"\w+", """
NOEXPAND FORCE_ANN_ONLY FORCESEEK FORCESCAN HOLDLOCK NOLOCK NOWAIT PAGLOCK READCOMMITTED
READCOMMITTEDLOCK READPAST READUNCOMMITTED REPEATABLEREAD ROWLOCK SERIALIZABLE SNAPSHOT
SPATIAL_WINDOW_MAX_CELLS TABLOCK TABLOCKX UPDLOCK XLOCK KEEPIDENTITY KEEPDEFAULTS
IGNORE_CONSTRAINTS IGNORE_TRIGGERS"""))
# What an expression, and so a function call, can follow. A table's or an object's name with
# a column list follows none of these, but for a `,` or a `(`.
_BEFORE_EXPRESSION = frozenset(re.findall(r"\S+", """
SELECT DISTINCT ALL ( , = <> != < > <= >= + - * / % AND OR NOT CASE WHEN THEN ELSE WHERE HAVING
BY BETWEEN IN RETURN PRINT IF WHILE"""))


# Words the backstop may fold, each only where the position proves it is a keyword. A name can
# be any of them (`Log`, `Date`, `Try`, `Max`, `Output`, `Throw`), so none is folded by spelling.
_STARTERS = frozenset(("SELECT", "EXEC", "EXECUTE", "INSERT", "UPDATE", "DELETE", "SET",
                       "DECLARE", "PRINT", "RETURN", "IF", "WHILE", "BEGIN", "MERGE", "WAITFOR"))
# What a word after these names an object (`insert into Log (a)`), never a function.
_TARGETS = frozenset(("INTO", "TABLE", "FROM", "JOIN", "UPDATE", "INSERT", "DELETE", "MERGE",
                      "TRUNCATE", "PROC", "PROCEDURE", "FUNCTION", "VIEW", "INDEX", "TRIGGER",
                      "REFERENCES", "EXEC", "EXECUTE", "ON", "STATISTICS", "UPDATE STATISTICS",
                      "APPLY"))


def _keywords_upper(text: str) -> str:
    """`text` with each keyword that its position proves upper-cased, so the layout's case is
    not a change: a reserved word of T-SQL (it cannot be a name unless quoted), whatever token
    type sqlglot gives it (`PRINT`, `GOTO` and `OPEN` are plain words to its tokenizer), and
    these, each only where it cannot be a name:
    - `TRY` and `CATCH` after `BEGIN` or `END`;
    - `THROW` before a number or a variable, or as a whole statement;
    - `NOWAIT`, `LOG` and `SETERROR` in the `WITH` list of a `RAISERROR`;
    - `OUTPUT` before `inserted` or `deleted`, or after a variable in an `EXEC`;
    - (in this and the four below, the words that prove it are neither quoted, a variable nor
      after `.`, `@` or `#`: `'Set' Kind` is a string and a name)
    - an option's name after `SET` or `SET STATISTICS`, before its value (`set nocount on`;
      an assignment's target has an operator or a `.` there);
    - `DELAY` and `TIME` after `WAITFOR`; `APPLY` after `CROSS` or `OUTER`;
    - the `USING` that follows a `MERGE`'s target and its alias (neither of two `USING`s in a
      row, nor anything of a `MERGE JOIN`); in a `MERGE`, outside a `CASE`,
      `MATCHED` after `WHEN` or `WHEN NOT`, and `SOURCE` or `TARGET` after `MATCHED BY`;
    - a table hint (`nolock`), alone between the commas of a `WITH (...)` list;
    - a datepart (`day`, `yy`) first in `DATEADD`, `DATEDIFF`, `DATEPART`, `DATENAME` and the
      like, where the function stands in an expression;
    - `MAX` called in an expression, its argument no table hint (`from a, Max (nolock)`);
    - the `MAX` inside the parentheses of a type;
    - a built-in type in a type slot: after `DECLARE @v`, after `AS` in `CAST`, first in
      `CONVERT`, after a column's name in a `CREATE TABLE` or `DECLARE @t TABLE`, or called with
      a size (`varchar(20)`, `varchar(max)`: only numbers and `MAX` inside) where no object is
      named (`Date(t.a)` is a function, `Log (a)` an alias with a column list);
    - a built-in function's name where it is called, no object is named and it does not stand
      in an alias's place (after a `)` or a name: `(select 1 x) Log (a)`); an unqualified
      user-defined function does not exist in T-SQL.
    The letters before the quote of a string the lexer reads as one token (`E'x'`, `B'1'`) are
    upper-cased too; a national string's `N` is not (it is kept as written).
    A quoted name, a variable, a string's body, a comment, a word after `.`, `#` or `AS`, or
    one before `.` is never touched, so a changed case there is still found."""
    from sqlglot import exp
    from sqlglot.tokens import TokenType

    from sqlalign import keywordvalues, spelling, sqlcache
    from sqlalign.casing import is_builtin_function

    names = {TokenType.IDENTIFIER, TokenType.STRING, TokenType.NATIONAL_STRING,
             TokenType.PARAMETER, TokenType.NUMBER}
    marks = {TokenType.DOT, TokenType.PARAMETER, TokenType.HASH}
    tokens = sqlcache.guard_tokens(text, "tsql")   # no COMMANDS: the guard's
    n = len(tokens)
    opener: list[int | None] = [None] * n       # the `(` that encloses each token
    closer: dict[int, int] = {}
    opened: dict[int, int] = {}                 # the `(` that each `)` closes
    stack: list[int] = []
    for k, tok in enumerate(tokens):
        if tok.token_type is TokenType.R_PAREN and stack:
            opened[k] = stack.pop()
            closer[opened[k]] = k
        opener[k] = stack[-1] if stack else None
        if tok.token_type is TokenType.L_PAREN:
            stack.append(k)

    def near(k: int) -> str:
        """The word at `k` as a neighbour that can prove a keyword: "" for a string, a quoted
        name, a variable or a number, and for a word after `.`, `@` or `#`."""
        if not 0 <= k < n or tokens[k].token_type in names or (
                k and tokens[k - 1].token_type in marks):
            return ""
        return up(k)

    def in_with_list(k: int) -> bool:
        """Token `k` sits directly in the parentheses of a `WITH (...)`."""
        o = opener[k]
        return o is not None and near(o - 1) == "WITH"

    case_end: set[int] = set()                  # the `END`s that close a `CASE`
    in_case: set[int] = set()                   # the tokens between a `CASE` and its `END`
    blocks: list[str] = []
    for k, tok in enumerate(tokens):
        word = tok.text.upper()
        if tok.token_type in names or (k and tokens[k - 1].token_type in marks):
            continue
        if blocks and blocks[-1] == "CASE":
            in_case.add(k)
        if word == "CASE":
            blocks.append("CASE")
        elif word == "BEGIN" and (k + 1 >= len(tokens) or tokens[k + 1].text.upper() not in (
                "TRAN", "TRANSACTION", "DISTRIBUTED", "DIALOG", "CONVERSATION")):
            blocks.append("BEGIN")
        elif word == "END" and blocks and blocks.pop() == "CASE":
            case_end.add(k)

    def up(k: int | None) -> str:
        return tokens[k].text.upper() if k is not None and 0 <= k < n else ""

    def type_of(k: int) -> bool:
        return (tokens[k].token_type not in names
                and spelling._cast_type(tokens[k].text, "tsql") not in (
                    None, exp.DataType.Type.USERDEFINED))

    def head(k: int) -> str:
        for j in range(k - 1, -1, -1):
            if tokens[j].token_type is TokenType.SEMICOLON:
                return ""
            if up(j) in _STARTERS and tokens[j].token_type not in names and not (
                    j and tokens[j - 1].token_type is TokenType.PARAMETER):
                return up(j)
        return ""

    def table_paren(o: int | None) -> bool:
        """Whether the `(` at `o` opens the columns of `CREATE TABLE x (` or `TABLE (`."""
        if o is None:
            return False
        j = o - 1
        while j >= 0 and (tokens[j].token_type in (TokenType.VAR, TokenType.IDENTIFIER,
                                                   TokenType.DOT)):
            j -= 1
        return up(j) == "TABLE"

    def in_type_slot(k: int) -> bool:
        if k >= 2 and tokens[k - 2].token_type is TokenType.PARAMETER and head(k) == "DECLARE":
            return True
        if k >= 3 and up(k - 1) == "AS" and tokens[k - 3].token_type is TokenType.PARAMETER \
                and head(k) == "DECLARE":
            return True
        o = opener[k]
        if o is not None and up(k - 1) == "AS" and up(o - 1) in ("CAST", "TRY_CAST"):
            return True
        if o is not None and k - 1 == o and up(o - 1) in ("CONVERT", "TRY_CONVERT"):
            return True
        return (o is not None and table_paren(o) and k >= 2
                and tokens[k - 1].token_type in (TokenType.VAR, TokenType.IDENTIFIER)
                and tokens[k - 2].token_type in (TokenType.L_PAREN, TokenType.COMMA)
                and opener[k - 1] == o)

    def sized(k: int) -> bool:
        """Whether the word at `k` is called with a size alone: `(20)`, `(10, 2)`, `(max)`."""
        close = closer.get(k + 1)
        return (close is not None and close > k + 2 and all(
            t.token_type in (TokenType.NUMBER, TokenType.COMMA) or t.text.upper() == "MAX"
            for t in tokens[k + 2:close]))

    def alias_place(k: int) -> bool:
        """Whether the word at `k` follows a `)` or a name: an alias, not a call
        (`from (values (1)) Log (a)`)."""
        if not k:
            return False
        before = tokens[k - 1]
        return before.token_type is TokenType.R_PAREN or (
            before.token_type in (TokenType.VAR, TokenType.IDENTIFIER)
            and before.text.upper() not in _RESERVED)

    def merge_using(m: int) -> int | None:
        """Where the `USING` of the `MERGE` at `m` stands: past `INTO`, the target's name and
        its alias. None for a `MERGE JOIN`, and where two `USING`s in a row leave open which
        is the alias or the source (the engine keeps such a statement as written). A `MERGE`
        with `TOP` or a table hint is kept as written too."""
        if near(m + 1) == "JOIN":
            return None
        j = m + 1 + (near(m + 1) == "INTO")
        while up(j) == "#":
            j += 1
        j += 1
        while up(j) == ".":
            j += 2
        if near(j) == "AS":
            return j + 2
        if near(j) == "USING":
            return None if near(j + 1) == "USING" else j
        return j + 1

    using = {merge_using(m) for m, t in enumerate(tokens)
             if t.text.upper() == "MERGE" and t.token_type not in names}

    def merge_branch(k: int) -> bool:
        """Whether token `k` is the `MATCHED`, `SOURCE` or `TARGET` of a `MERGE`'s `WHEN`."""
        if up(k) in ("SOURCE", "TARGET"):
            if near(k - 1) != "BY":
                return False
            k -= 2
        j = k - 2 if near(k - 1) == "NOT" else k - 1
        # Outside a `CASE`, only a `MERGE` has a `WHEN`.
        return near(k) == "MATCHED" and near(j) == "WHEN" and j not in in_case

    def names_object(k: int) -> bool:
        """After `into`, `table`..., or a CTE's `name (cols) as (`: a name, not a call."""
        if " ".join(up(k - 1).split()) in _TARGETS:
            return True
        close = closer.get(k + 1)
        return (close is not None and up(close + 1) == "AS"
                and close + 2 < n and tokens[close + 2].token_type is TokenType.L_PAREN)

    def called_in_expression(k: int) -> bool:
        """Whether the word at `k` is a function called where an expression stands, not a
        name with a column list or a table with its hints."""
        hinted = up(k + 2) in _TABLE_HINTS or up(k + 2) == "INDEX" or (
            up(k + 2).isdigit() and up(k + 3) == ")")            # `Max (1)`: an index's id
        return (up(k + 1) == "(" and near(k - 1) in _BEFORE_EXPRESSION
                and not names_object(k) and not hinted)

    def table_hint(k: int) -> bool:
        """Whether the hint at `k` is alone between the commas of a table's `WITH (...)`."""
        if not (near(k - 1) in ("(", ",") and near(k + 1) in (",", ")") and in_with_list(k)):
            return False
        before = opener[k] - 2                  # `OPENXML (...) WITH (column)` names columns
        return near(opened.get(before, 0) - 1) not in ("OPENXML", "OPENJSON")

    def keyword_place(k: int) -> bool:
        """Whether the word at `k` stands where only a keyword can."""
        word, one, two = up(k), near(k - 1), near(k - 2)
        if one == "SET" or (one == "STATISTICS" and two == "SET"):     # an option, then its value
            return near(k + 1).isidentifier() or up(k + 1).isdigit()
        if one == "WAITFOR":
            return word in ("DELAY", "TIME")
        if word == "APPLY":
            return one in ("CROSS", "OUTER")
        if word == "USING":
            return k in using
        if word in ("MATCHED", "SOURCE", "TARGET") and merge_branch(k):
            return True
        if word in _TABLE_HINTS and table_hint(k):
            return True
        return (word in _DATEPARTS and near(k + 1) == ","      # `called` puts a `(` between
                and two in _DATE_FUNCTIONS and called_in_expression(k - 2))

    out = text
    for k in range(n - 1, -1, -1):
        tok = tokens[k]
        before = tokens[k - 1] if k else None
        after = tokens[k + 1] if k + 1 < n else None
        word = tok.text.upper()
        if tok.token_type in spelling.LITERAL_TOKENS:
            # The letters before a quote that the lexer reads into one string token (`E'x'`)
            # are the literal's prefix, whose case the layout may set (a national string's
            # `N` is kept as written, so it is not folded); never a bare word
            # before a separate string, and the letters themselves must be the same.
            lead = re.match(r"[A-Za-z&]+(?=')", text[tok.start:tok.end + 1])
            if (lead and lead.group().lower() != "0x"
                    and tok.token_type is not TokenType.NATIONAL_STRING):
                out = out[:tok.start] + lead.group().upper() + out[tok.start + lead.end():]
        if (tok.token_type in names
                or (before is not None and before.token_type in marks)
                or (after is not None and after.token_type is TokenType.DOT)):
            continue
        called = after is not None and after.token_type is TokenType.L_PAREN
        if before is not None and before.text.upper() == "AS" and not (
                word not in _RESERVED and type_of(k) and in_type_slot(k)):
            continue
        if word in _RESERVED or (" " in word and all(w in _RESERVED for w in word.split())):
            fold = True                     # `PRIMARY KEY` is one token to sqlglot
        elif word in keywordvalues.WITH_OPTIONS and up(k + 1) == "=" and up(k - 1) in (
                "(", ",") and in_with_list(k):
            fold = True                     # an option's name in a `WITH (a = b, ...)` list
        elif word in keywordvalues.WITH_VALUES and up(k - 1) == "=" and up(k - 2) in (
                keywordvalues.WITH_OPTIONS) and in_with_list(k):
            fold = True                     # and its value
        elif word in ("TRY", "CATCH"):
            fold = up(k - 1) == "BEGIN" or (up(k - 1) == "END" and k - 1 not in case_end)
        elif word == "THROW":
            fold = not names_object(k) and ((after is not None and after.token_type in (
                TokenType.NUMBER, TokenType.PARAMETER)) or (
                (after is None or after.token_type is TokenType.SEMICOLON)
                and (before is None or before.token_type is TokenType.SEMICOLON
                     or up(k - 1) in ("BEGIN", "ELSE", "CATCH"))))
        elif word in ("NOWAIT", "LOG", "SETERROR"):
            # Only in the RAISERROR's own `WITH` list: walk back over `, OPTION` pairs, then
            # `WITH` must sit right after the `)` that closes the RAISERROR's own `(`.
            j = k
            while up(j - 1) == "," and j >= 2 and up(j - 2) in ("NOWAIT", "LOG", "SETERROR"):
                j -= 2
            fold = (opener[k] is None and up(j - 1) == "WITH"
                    and up(opened.get(j - 2, -1) - 1) == "RAISERROR")
        elif word == "OUTPUT":
            fold = up(k + 1) in ("INSERTED", "DELETED") or (
                k >= 2 and tokens[k - 2].token_type is TokenType.PARAMETER
                and head(k) in ("EXEC", "EXECUTE"))
        elif (word == "MAX" and up(k - 1) == "(" and up(k + 1) == ")" and k >= 2
                and spelling._cast_type(tokens[k - 2].text, "tsql") not in (
                    None, exp.DataType.Type.USERDEFINED) and in_type_slot(k - 2)):
            fold = True                     # `varchar(max)`, `[nvarchar](max)`
        elif word == "MAX" and called:
            fold = called_in_expression(k)
        elif keyword_place(k):
            fold = True
        elif type_of(k):
            fold = in_type_slot(k) or (called and sized(k) and not names_object(k))
        else:
            fold = (called and is_builtin_function(tok.text, "tsql") and not names_object(k)
                    and not alias_place(k))
        if fold:
            out = out[:tok.start] + tok.text.upper() + out[tok.end + 1:]
    return out


def _first_change(one: str, two: str, dialect: str, style, block: bool) -> str | None:
    """`tokenguard.first_change` for one statement of the file. A block is always held to the
    guard piece by piece too, as the file was before blocks were one unit: sqlglot parses the
    first statement of an `IF`/`WHILE`/`ELSE` body without checking the chunk is used up, so
    when two statements share a chunk with no `;` the rest of the body is dropped from the
    tree and the whole-block comparison never sees it. A piece sqlglot cannot read is compared
    as raw text, the way the engine's `_with_prefixes` holds one. A statement that is not a
    block and that sqlglot cannot read is still not compared (as on main): the engine guards
    it with facts the finished file does not hold (a routine's frame, a carried clause), and
    the guard without them refused the engine's own output for three corpus files (`CREATE
    TABLE ... PRIMARY KEY CLUSTERED`, a Redshift `CREATE ... $$`)."""
    import sqlglot
    from sqlglot.errors import SqlglotError

    from sqlalign import tokenguard
    from sqlalign.splitter import split_statements

    def guarded(a: str, b: str) -> str | None:
        try:
            trees = sqlglot.parse(a, read=dialect)
        except SqlglotError:
            trees = []
        return tokenguard.first_change(a, b, dialect, style, trees)

    try:
        trees = sqlglot.parse(one, read=dialect)
    except SqlglotError:
        if not block:
            return None
        trees = None
    if block:
        first, second = split_statements(one, dialect), split_statements(two, dialect)
        if len(first) != len(second):
            return f"the block has {len(first)} parts in the input and {len(second)} in the output"
        piece = next((c for c in (guarded(a, b) for a, b in zip(first, second, strict=True)) if c),
                    None)
        if trees is None:
            return piece
        return tokenguard.first_change(one, two, dialect, style, trees) or piece
    return tokenguard.first_change(one, two, dialect, style, trees)


_GO_LINE = re.compile(r"(?im)^[ \t]*GO(?:[ \t]+\d+)?[ \t]*;?[ \t]*(?:--.*)?\r?$")


# What can hide a `GO` or look like one, read here and not by the engine's splitter: a
# string, a quoted name, a line comment, and the ends of a block comment, which nests.
_OPAQUE = re.compile(r"""'[^']*'?|"[^"]*"?|\[(?:[^\]]|\]\])*\]?|--[^\n]*|/\*""")
_COMMENT_ENDS = re.compile(r"/\*|\*/")
# A batch separator: a whole line of `_code`, stripped.
_SEPARATOR = re.compile(r"(?i)(GO(?:\s+\d+)?)(?:\s*(;))?")


def _mark(mark: str, hidden: str) -> str:
    """What `_code` leaves of `hidden`."""
    lines = hidden.count("\n")
    return mark + "\n" * lines + mark if lines else mark


def _code(text: str) -> str:
    """`text` with each string or quoted name as `_`, each block comment as `~` and each
    line comment removed, the line breaks kept. One over several lines is marked on its
    first line and on its last, so the rest of either line cannot read as a `GO` line, and
    neither can a line holding a `/* */`, which the engine does not read as one."""
    out: list[str] = []
    at = depth = opened = 0
    while (found := (_COMMENT_ENDS if depth else _OPAQUE).search(text, at)):
        if not depth:
            out.append(text[at:found.start()])
        lexeme, at = found.group(), found.end()
        if lexeme == "/*":
            opened = opened if depth else found.start()
            depth += 1
        elif lexeme == "*/":
            depth -= 1
            if not depth:
                out.append(_mark("~", text[opened:at]))
        elif not lexeme.startswith("--"):
            out.append(_mark("_", lexeme))
    out.append(_mark("~", text[opened:]) if depth else text[at:])
    return "".join(out)


def _batch_separators(text: str) -> list[tuple[int, str]]:
    """Each T-SQL `GO` line of `text`, in order: how far into the code it stands (the
    letters and digits of the words before it, which the layout never changes) and what it
    says (`GO`, `GO 5`, `GO;`), in upper case. Case, spacing, blank lines and comments are
    the layout's; a count or a `;` is not."""
    found: list[tuple[int, str]] = []
    before = 0
    for line in _code(text).split("\n"):
        if (go := _SEPARATOR.fullmatch(line.strip())):
            found.append((before, " ".join(go.group(1).upper().split()) + (go.group(2) or "")))
        else:
            before += sum(map(len, re.findall(r"\w+", line)))
    return found


def _separator_change(text: str, output: str) -> str | None:
    """How the `GO` lines of `output` differ from the input's, or None."""
    one, two = _batch_separators(text), _batch_separators(output)
    if len(one) != len(two):
        return f"the file has {len(one)} GO lines in the input and {len(two)} in the output"
    for number, ((at, said), (now_at, now_said)) in enumerate(zip(one, two, strict=True), 1):
        if said != now_said:
            return f"GO line {number} changed: {said!r} -> {now_said!r}"
        if at != now_at:
            return f"GO line {number} ({said!r}) moved between batches"
    return None


def token_change(text: str, output: str, dialect: str, style=None) -> str | None:
    """What of the input's strings, comments and tokens `output` does not carry,
    or None. The engine holds each statement to the token guard as it lays it
    out; this runs the same guard again on the finished file, statement by
    statement as the splitter cuts it, because a wrong cut or a join that
    touches a statement is invisible to a check made before the join. `style` is
    the one the output was formatted with (default: the house style)."""
    from sqlglot.errors import TokenError

    from sqlalign.equality import file_opaque_equal
    from sqlalign.splitter import script_statements
    from sqlalign.style import HOUSE

    logging.getLogger("sqlglot").setLevel(logging.ERROR)
    style = HOUSE if style is None else style
    if not file_opaque_equal(text, output, dialect):
        return "a string literal or comment differs from the input"
    if text.startswith("\ufeff") != output.startswith("\ufeff"):
        return "the byte order mark was added or dropped"
    # The engine reads a file without its byte order mark, which would otherwise hide a
    # routine from the splitter, and in the units it lays out (`script_statements`: a T-SQL
    # block is one statement), so the guard is run on those.
    text, output = text.removeprefix("\ufeff"), output.removeprefix("\ufeff")
    # The statements below are compared without their `GO` lines, so those are held here.
    if dialect == "tsql" and (change := _separator_change(text, output)):
        return change
    before, after = script_statements(text, dialect), script_statements(output, dialect)
    if len(before) != len(after):
        return f"the file has {len(before)} statements in the input and {len(after)} in the output"
    for number, (one, two) in enumerate(zip(before, after, strict=True), 1):
        if dialect == "tsql":
            # A batch separator is not part of the statement before it; sqlglot reads the
            # two together as one raw command.
            one, two = _GO_LINE.sub("", one), _GO_LINE.sub("", two)
        if dialect == "tsql" and is_tsql_routine(one):
            continue
        block = dialect == "tsql" and is_tsql_block(one)
        if block:
            # sqlglot reads `if @i > 542 set @i = 1` as `542 AS set`, so the guard calls the
            # layout's `SET` a renamed alias. A keyword's case is the one thing allowed to
            # move here; a name, a variable or a string is still held to its spelling.
            one, two = _keywords_upper(one), _keywords_upper(two)
        try:
            change = _first_change(one, two, dialect, style, block)
        except TokenError as error:
            return f"statement {number}: the output cannot be read: {error}"
        if change:
            return f"statement {number}: {change}"
    return None


def compare(inputs: dict[str, tuple[str, str]], base: dict[str, dict],
            cand: dict[str, dict], width: int = WIDTH) -> list[dict]:
    """One result per file. `inputs` maps id to (dialect, source text)."""
    overwidth = _overwidth()
    results = []
    for ident, (dialect, text) in inputs.items():
        b, c = base.get(ident, {}), cand.get(ident, {})
        row = {"id": ident, "dialect": dialect, "seconds": c.get("seconds", 0),
               "problems": []}
        if "crash" in c:
            row["problems"].append(f"internal error: {c['crash']}")
        else:
            errors = collections.Counter(r for k, r in c["declines"] if k == "error")
            row["problems"] += [f"internal error: {r}" + (f" (x{n})" if n > 1 else "")
                                for r, n in errors.items()]
            change = c.get("token")
            if change:
                row["problems"].append(f"token or string change: {change}")
            if c["again"] != c["output"]:
                row["problems"].append("second run changes the output")
            row["declined"] = len(c["declines"])
            row["statements"] = c["statements"]
            row["changed"] = c["output"] != text
            row["overwidth"] = len(overwidth.made_over(text, c["output"], width))
        if "crash" not in b and b:
            row["base_declined"] = len(b["declines"])
            row["base_errors"] = sum(k == "error" for k, _ in b["declines"])
            row["base_overwidth"] = len(overwidth.made_over(text, b["output"], width))
            row["differs"] = "output" in c and b["output"] != c["output"]
            row["base_again_differs"] = b["again"] != b["output"]
            if "cpu" in b and "cpu" in c:
                row["base_cpu"], row["cpu"] = b["cpu"], c["cpu"]
        else:
            row["base_crash"] = b.get("crash", "no baseline result")
        results.append(row)
    return results


def golden() -> tuple[bool, str]:
    """Whether the golden fixtures pass against this checkout."""
    done = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "--no-header",
         "tests/test_golden.py"],
        cwd=ROOT, capture_output=True, text=True)
    tail = (done.stdout.strip().splitlines() or [""])[-1]
    return done.returncode == 0, tail


def cpu_times(results: list[dict]) -> tuple[float, float]:
    """The baseline's and the candidate's CPU seconds over the files both timed."""
    timed = [r for r in results if "base_cpu" in r]
    return sum(r["base_cpu"] for r in timed), sum(r["cpu"] for r in timed)


def untimed(results: list[dict]) -> bool:
    """Whether both sides finished files and none of them was timed on both, which leaves
    the speed gate nothing to judge. Both sides run this file's `work`, which times every
    file it finishes, so this is the tool's own fault and not an old baseline."""
    finished = [r for r in results if "base_declined" in r and "declined" in r]
    return bool(finished) and not any("base_cpu" in r for r in finished)


def speed_note(results: list[dict]) -> str:
    base, cand = cpu_times(results)
    if not base:
        return "not timed"
    judged = f"fails above {SLOWER_LIMIT}" if base >= MIN_TIMED else "too little to judge"
    return (f"baseline {base:.1f}s, candidate {cand:.1f}s of CPU, "
            f"ratio {cand / base:.2f} ({judged})")


def too_slow(results: list[dict]) -> bool:
    base, cand = cpu_times(results)
    return base >= MIN_TIMED and cand > base * SLOWER_LIMIT


def failures(results: list[dict], golden_ok: bool | None) -> list[str]:
    """The gate: every reason the release must not go out."""
    found = [f"{r['id']}: {p}" for r in results for p in r["problems"]]
    if golden_ok is False:
        found.append("a golden fixture moved (tests/test_golden.py fails)")
    if untimed(results):
        found.append("speed not judged: both sides finished files and none was timed on both")
    if too_slow(results):
        found.append(f"slower than the baseline: {speed_note(results)}")
    return found


# ---- the report -------------------------------------------------------------

def _files_with(rows: list[dict], needle: str) -> int:
    return sum(any(p.startswith(needle) for p in r["problems"]) for r in rows)


def _problems_and_baseline(row: dict) -> list[str]:
    """The candidate's problems, then why the baseline has no result, if it has none."""
    found = list(row["problems"])
    if "base_crash" in row:
        reason = row["base_crash"].strip().splitlines()[-1][:200]
        found.append(f"no baseline result: {reason}")
    return found


def report(results: list[dict], base_version: str, cand_version: str,
           golden_note: str, gate: list[str], presets: list[str] | None = None) -> str:
    def total(key, rows=results):
        return sum(r.get(key, 0) for r in rows)

    lines = ["# Differential: baseline against candidate", "",
             f"- baseline: {base_version}", f"- candidate: {cand_version}"]
    if presets:
        lines.append(f"- presets: {', '.join(presets)} (each file once per preset)")
    lines.append("")
    what = "runs" if presets else "files"
    lines.append(f"**Gate: {'FAILED' if gate else 'passed'}** ({len(results)} {what})")
    lines.append("")
    for item in gate:
        lines.append(f"- {item}")
    if gate:
        lines.append("")
    missing = [r for r in results if "base_crash" in r]
    if missing:
        lines += [f"The baseline has no result for {len(missing)} {what} (not gating; the reason "
                  "is in the file table): a preset it does not have, a crash or a timeout.", ""]
    lines += ["| corpus | files | changed vs baseline | declined (baseline / candidate) "
              "| internal errors | token or string changes | second-run changes "
              "| over-width made (baseline / candidate) |",
              "|---|---|---|---|---|---|---|---|"]
    folders = sorted({r["id"].split("/", 1)[0] for r in results})
    for folder in [*folders, "all"]:
        rows = [r for r in results if folder == "all" or r["id"].startswith(folder + "/")]
        count = functools.partial(_files_with, rows)
        lines.append(
            f"| {folder} | {len(rows)} | {sum(bool(r.get('differs')) for r in rows)} "
            f"| {total('base_declined', rows)} / {total('declined', rows)} "
            f"| {count('internal error')} | {count('token or string')} "
            f"| {count('second run')} | {total('base_overwidth', rows)} / "
            f"{total('overwidth', rows)} |")
    lines += ["", f"Golden fixtures: {golden_note}", "",
              f"Speed: {speed_note(results)}", ""]
    notable = [r for r in results
               if r["problems"] or r.get("differs") or "base_crash" in r
               or r.get("declined", 0) != r.get("base_declined", 0)
               or r.get("overwidth", 0) != r.get("base_overwidth", 0)]
    if notable:
        lines += ["## Files that differ", "",
                  "| file | changed vs baseline | declined (baseline / candidate) "
                  "| over-width (baseline / candidate) | problems |",
                  "|---|---|---|---|---|"]
        for r in notable:
            lines.append(
                f"| {r['id']} | {'yes' if r.get('differs') else 'no'} "
                f"| {r.get('base_declined', '?')} / {r.get('declined', '?')} "
                f"| {r.get('base_overwidth', '?')} / {r.get('overwidth', '?')} "
                f"| {'; '.join(_problems_and_baseline(r)) or '-'} |")
        lines.append("")
    slow = sorted(results, key=lambda r: -r["seconds"])[:3]
    lines.append("Slowest under the candidate: "
                 + ", ".join(f"{r['id']} ({r['seconds']}s)" for r in slow))
    return "\n".join(lines) + "\n"


# ---- main -------------------------------------------------------------------

def corpus_files(corpus: pathlib.Path, dialect: str | None,
                 presets: list[str] | None = None) -> list[tuple[str, str, str, str | None]]:
    """(id, dialect, path, preset) per corpus file and preset. Without presets each
    file runs once in the default style under its plain id; with them, once per
    preset under `preset:id`."""
    files = []
    for path in sorted(corpus.rglob("*.sql")):
        folder = path.relative_to(corpus).parts[0]
        chosen = dialect or FOLDER_DIALECTS.get(folder)
        if chosen:
            ident = (f"{folder}/{path.name}" if len(path.relative_to(corpus).parts) > 1
                     else path.name)
            for preset in presets or [None]:
                files.append((ident if preset is None else f"{preset}:{ident}",
                              chosen, str(path), preset))
    return files


def resolve_presets(names: list[str] | None) -> list[str] | None:
    """The `--preset` values as a list of preset names, `all` expanded to every preset
    this checkout has; None when none was given. An unknown name is refused here, before
    either side runs."""
    if not names:
        return None
    sys.path.insert(0, str(ROOT / "src"))
    from sqlalign.style import PRESETS

    chosen: list[str] = []
    for name in names:
        for one in (sorted(PRESETS) if name == "all" else [name]):
            if one not in PRESETS:
                raise SystemExit(f"unknown preset {one!r}; valid: {sorted(PRESETS)} or all")
            if one not in chosen:
                chosen.append(one)
    return chosen


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--baseline", help="a PyPI version, or a source tree")
    parser.add_argument("--baseline-python", help="an interpreter that has the baseline")
    parser.add_argument("--corpus", type=pathlib.Path, default=CORPUS)
    parser.add_argument("--dialect", help="run every folder in this dialect")
    parser.add_argument("--preset", action="append",
                        help="format both sides with this preset (repeatable, or `all`)")
    parser.add_argument("--report", type=pathlib.Path, help="write the markdown here")
    parser.add_argument("--sqlglot", choices=("locked", "newest"), default="locked",
                        help="locked: both sides on the sqlglot this checkout locks; "
                             "newest: both on the newest the range allows")
    parser.add_argument("--no-golden", action="store_true")
    parser.add_argument("--timeout", type=int, default=3600, help="seconds per side")
    parser.add_argument("--worker", nargs=2, metavar=("LIST", "OUT"), help=argparse.SUPPRESS)
    parser.add_argument("--check-tokens", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args()

    if args.worker:
        with open(args.worker[1], "w") as out:
            work(json.loads(pathlib.Path(args.worker[0]).read_text()), out, args.check_tokens)
        return 0

    presets = resolve_presets(args.preset)
    files = corpus_files(args.corpus, args.dialect, presets)
    if not files:
        raise SystemExit(f"no corpus files under {args.corpus}")
    inputs = {i: (d, pathlib.Path(p).read_bytes().decode("utf-8", errors="replace"))
              for i, d, p, _ in files}

    import sqlglot

    locked = f"sqlglot=={sqlglot.__version__}"
    spec = locked if args.sqlglot == "locked" else sqlglot_range()
    with tempfile.TemporaryDirectory(prefix="differential-venv-") as tmp:
        if args.baseline_python:
            python = args.baseline_python
        else:
            python = make_env(baseline_target(args.baseline), pathlib.Path(tmp) / "base", spec)
        base_versions = versions_of(python)
        base = run_worker(python, files, {}, args.timeout)
        cand_env = {"PYTHONPATH": str(ROOT / "src")}
        cand_python = sys.executable
        if args.sqlglot == "newest":
            cand_python = make_env(str(ROOT), pathlib.Path(tmp) / "cand", spec)
        cand_versions = versions_of(cand_python, cand_env)
        cand = run_worker(cand_python, files, cand_env, args.timeout, check_tokens=True)

    sys.path.insert(0, str(ROOT / "src"))
    results = compare(inputs, base, cand)
    ok, note = (None, "skipped") if args.no_golden else golden()
    gate = failures(results, ok)
    text = report(results, base_versions, f"{cand_versions} (this checkout)", note, gate,
                  presets)
    if args.report:
        args.report.write_text(text)
    print(text)
    return 1 if gate else 0


if __name__ == "__main__":
    raise SystemExit(main())
