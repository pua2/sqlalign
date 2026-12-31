"""Reading a plpgsql clause's text: the control words glued to its front, its comments,
its quoted spans and its whitespace, and the language of the routine that holds it. The
rest of the body reader is `sqlalign.plpgsql`; this half imports nothing from it, so
`sqlalign.bodycase` can read a clause without a cycle.
"""

import re
from typing import NamedTuple

from sqlglot import exp

from sqlalign.layout import Unsupported
from sqlalign.scan import (
    DOLLAR_TAG,
    comment_end,
    regions,
    scan_rules,
)

# The two body languages whose contents sqlalign lays out. `plpgsql` is a
# DECLARE/BEGIN/END block; `sql` is a bare statement list with no block at all,
# which is why it needs its own branch rather than a wider guard. Everything
# else (plpython, plperl, ...) is not SQL and is declined at the header.
_BODY_LANGUAGES = ("plpgsql", "sql")


def _language_name(node) -> str:
    props = node.args.get("properties")
    for p in (props.expressions if props else []):
        if isinstance(p, exp.LanguageProperty):
            return p.this.name if hasattr(p.this, "name") else str(p.this)
    return ""


def body_language(node) -> str | None:
    """`"plpgsql"` / `"sql"` for a body `plpgsql` lays out, else None."""
    lang = _language_name(node).lower()
    return lang if lang in _BODY_LANGUAGES else None


def is_dollar_create(node, dialect: str) -> bool:
    """Whether `node` is a `CREATE FUNCTION/PROCEDURE` with a dollar-quoted body."""
    return (isinstance(node, exp.Create)
            and (node.args.get("kind") or "").upper() in ("FUNCTION", "PROCEDURE")
            and isinstance(node.args.get("expression"), exp.Heredoc))


# ---- safety-net text normalization ----

def norm_skeleton(text: str) -> str:
    """Casefold and collapse whitespace, both only OUTSIDE quoted regions, so
    string-literal interiors stay byte-exact (a quote inside a comment opens
    none). Two clauses equal under this norm differ by at most keyword casing
    and whitespace (beside a bracket or a comma, none at all): a semantically
    inert difference the formatter is allowed to make to a skeleton statement."""
    out, i, n, prev_space = [], 0, len(text), False
    in_comment_to = 0      # a comment is normalised like code, but opens no string
    while i < n:
        ch = text[i]
        if i >= in_comment_to and (end := comment_end(text, i)) is not None:
            in_comment_to = end
        if ch in ("'", '"') and i >= in_comment_to:
            prev_space = False
            out.append(ch)
            i += 1
            while i < n:
                out.append(text[i])
                if text[i] == ch:
                    if i + 1 < n and text[i + 1] == ch:   # doubled quote: escaped
                        out.append(text[i + 1])
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
        elif ch.isspace():
            # Space beside a bracket or a comma is not a difference either: a
            # condition whose subquery is laid out moves it (`( select` and
            # `(SELECT`, `a, b` and `a\n , b`).
            ahead = len(text) - len(text[i:].lstrip())
            beside = (out and out[-1] in "(,") or text[ahead:ahead + 1] in (")", ",")
            if not prev_space and not beside:
                out.append(" ")
                prev_space = True
            i += 1
        else:
            out.append(ch.casefold())
            prev_space = False
            i += 1
    return "".join(out).strip()


_LEAD_WORD = re.compile(r"[^\W\d]\w*")


def _skip_trivia(text: str, i: int, dialect: str) -> int:
    """`i` moved past whitespace and comments."""
    rules = scan_rules(dialect)
    while i < len(text):
        if text[i].isspace():
            i += 1
        elif text.startswith(("--", "/*"), i):
            i = regions(text, rules)[i]
        else:
            break
    return i


def _then_at(text: str, start: int, dialect: str, keyword: str = "THEN") -> int | None:
    """Where the `THEN` (or `LOOP`) that ends the condition beginning at `start`
    is: the first one outside strings, comments, parentheses and a `CASE ... END`
    of its own."""
    rules = scan_rules(dialect)
    depth = cases = 0
    opaque = regions(text, rules)
    i, n = start, len(text)
    while i < n:
        end = opaque.get(i)
        if end is not None:
            i = end
            continue
        ch = text[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(depth - 1, 0)
        elif ch.isalpha() or ch == "_":
            word = _LEAD_WORD.match(text, i)
            upper = word.group().upper()
            if upper == keyword and not depth and not cases:
                return i
            if upper == "CASE":
                cases += 1
            elif upper == "END" and cases:
                cases -= 1
            i = word.end()
            continue
        i += 1
    return None


def _condition_comments(cond: str, dialect: str) -> tuple[list[tuple[int, int]], int]:
    """The comments in a condition as (start, end) spans, and the index just past
    its last character of code (0 when it has none)."""
    opaque = regions(cond, scan_rules(dialect))
    spans: list[tuple[int, int]] = []
    last = 0
    i = 0
    while i < len(cond):
        end = opaque.get(i)
        if end is None:
            if not cond[i].isspace():
                last = i + 1
            i += 1
        elif cond.startswith(("--", "/*"), i):
            spans.append((i, end))
            i = end
        else:
            last = end
            i = end
    return spans, last


def _own_line_tail(cond: str, dialect: str) -> tuple[str, list[str]]:
    """`cond` as (the condition with the comments that trail its code on the
    same line, the comments that follow on lines of their own).

    An own-line comment before `THEN` is a line of its own in the author's text;
    appended to the condition it would become a trailing comment on the `IF` row.
    """
    spans, last = _condition_comments(cond, dialect)
    if not last:
        return cond, []
    keep, own, prev, newline = last, [], last, False
    for start, end in spans:
        if start < last:
            continue
        newline = newline or "\n" in cond[prev:start]
        if newline:
            own.append(cond[start:end])
        else:
            keep = end
        prev = end
    return cond[:keep], own


def _ends_in_line_comment(text: str, dialect: str) -> bool:
    """Whether `text` finishes inside a `--` comment, so nothing may follow it on
    its line."""
    spans, _ = _condition_comments(text, dialect)
    return (bool(spans) and spans[-1][1] == len(text.rstrip())
            and text[spans[-1][0]:].startswith("--"))


# `<<name>>`, the label of a block or a loop. Linear: the name is one word or one quoted run.
_LABEL = re.compile(r'<<\s*(?:[^\W\d]\w*|"(?:[^"]|"")+")\s*>>')


class Head(NamedTuple):
    """One control word glued to the front of a clause, as offsets in its text."""

    name: str          # the word, lower-cased
    start: int         # where the word begins
    arg: int           # where the word ends, and its condition begins
    stop: int | None   # where the `THEN` or `LOOP` closing the condition begins
    end: int           # past the whole head


# Scripting dialects close a `FOR` or `WHILE` head with `DO` and the block with `END FOR` /
# `END WHILE`, where plpgsql has `LOOP` and `END LOOP`.
_DO_DIALECTS = frozenset(("snowflake", "databricks"))


def loop_word(name: str, dialect: str) -> str:
    """The word that ends the head of a loop opened with `name`: `DO` for a `FOR` or a
    `WHILE` in Snowflake and Databricks, `LOOP` anywhere else."""
    return "DO" if dialect in _DO_DIALECTS and name in ("for", "while") else "LOOP"


def heads(text: str, dialect: str = "postgres") -> tuple[list[Head], int]:
    """The control words glued to the front of `text` and where the statement after
    them begins.

    The clause splitter cuts at `;`, so `IF c THEN`, `ELSIF c THEN`, `ELSE`,
    `BEGIN` and `DECLARE` arrive in front of the statement that follows them:
    `if x > 1 then delete from a.t` is one clause. A `CASE` statement's head runs to
    the `THEN` of its first `WHEN`; a label (`<<outer>>`) is a head of its own.
    """
    found: list[Head] = []
    i = 0
    while True:
        j = _skip_trivia(text, i, dialect)
        word = _LEAD_WORD.match(text, j)
        name = word.group().lower() if word else ""
        if label := _LABEL.match(text, j):
            i = label.end()
            found.append(Head("label", j, i, None, i))
        elif name in ("if", "elsif", "elseif", "when", "case"):
            then = _then_at(text, word.end(), dialect)
            if then is None:
                break
            i = then + len("then")
            found.append(Head(name, j, word.end(), then, i))
        elif name in ("for", "foreach", "while"):
            ending = loop_word(name, dialect)
            loop = _then_at(text, word.end(), dialect, ending)
            if loop is None:
                break
            i = loop + len(ending)
            found.append(Head(name, j, word.end(), loop, i))
        elif name in ("else", "begin", "exception", "loop"):
            i = word.end()
            found.append(Head(name, j, i, None, i))
        elif name == "declare":
            i = word.end()
            found.append(Head(name, j, i, None, i))
            break
        else:
            break
    return found, i


def split_heads(text: str, dialect: str = "postgres") -> tuple[str, str]:
    """`text` as (the control words glued to its front, the statement after them).
    The head is compared as text and the rest as a statement; the rest is always a
    suffix of `text`."""
    rest = text[heads(text, dialect)[1]:].lstrip()
    return text[:len(text) - len(rest)], rest


# ---- keyword casing for plain statements (`sqlalign.bodycase` says which words) ----

def _dollar_end(text: str, start: int) -> int | None:
    """Where the dollar-quoted string opening at `start` ends, or None when none
    opens there (`$1` is a parameter)."""
    tag = DOLLAR_TAG.match(text, start)
    if tag is None:
        return None
    close = text.find(tag.group(0), tag.end())
    return len(text) if close == -1 else close + len(tag.group(0))


def _ws_pieces(text: str) -> list[str]:
    """`text` cut into whitespace runs and the tokens between them, treating a
    quoted or dollar-quoted span as opaque (never split inside it). Joined, they
    are `text`."""
    pieces, cur, i, n = [], [], 0, len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            if cur:
                pieces.append("".join(cur))
                cur = []
            start = i
            while i < n and text[i].isspace():
                i += 1
            pieces.append(text[start:i])
        elif (end := (_dollar_end(text, i) if ch == "$" else None) or comment_end(text, i)):
            cur.append(text[i:end])
            i = end
        elif ch in ("'", '"'):
            cur.append(ch)
            i += 1
            while i < n:
                cur.append(text[i])
                if text[i] == ch:
                    if i + 1 < n and text[i + 1] == ch:
                        cur.append(text[i + 1])
                        i += 2
                        continue
                    i += 1
                    break
                i += 1
        else:
            cur.append(ch)
            i += 1
    if cur:
        pieces.append("".join(cur))
    return pieces


def _joined(text: str) -> str:
    """`text` with each run of whitespace one space, outside quoted spans."""
    return " ".join(p for p in _ws_pieces(text) if not p.isspace())


def _own_line_comments(text: str) -> tuple[list[str], str]:
    """Leading comment lines peeled off `text`, and what remains.

    The clause splitter glues an own-line comment to the statement below it, so
    a body that reads

        -- clear the staging table
        delete from staging;

    arrives here as one clause. Those two lines are exactly what the author
    wrote and exactly what should come out, so the comment is kept as its own
    line rather than merged into the statement or declined.
    """
    leading: list[str] = []
    lines = text.splitlines()
    index = 0
    first_block: tuple[int, int] | None = None
    while index < len(lines):
        stripped = lines[index].strip()
        if not stripped:
            index += 1
        elif stripped.startswith("--"):
            leading.append(stripped)
            index += 1
        elif stripped.startswith("/*"):
            # A block comment is its own line only when nothing follows its `*/`.
            end = index
            tail = stripped[2:]
            while "*/" not in tail and end + 1 < len(lines):
                end += 1
                tail = lines[end]
            if "*/" not in tail or not lines[end].rstrip().endswith("*/"):
                break
            first_block = first_block or (len(leading), index)
            leading.append("\n".join([stripped, *[ln.rstrip() for ln in lines[index + 1:end + 1]]]))
            index = end + 1
        else:
            break
    else:
        if first_block is None:
            return leading, ""
        # Comments and nothing else: a block comment here may trail the statement
        # before it, which this text no longer says, so it stays with the clause.
        del leading[first_block[0]:]
        index = first_block[1]
    # Stripped: `_take_comments` writes this back as the clause, and the leading
    # indent left `head[len("if"):]` slicing off two spaces instead of the `IF`.
    return leading, "\n".join(lines[index:]).strip()


def _comments_to_row_end(rest: str) -> bool:
    """Whether `rest`, what follows a `/* */`, is nothing but more comments on its row."""
    while rest.strip():
        rest = rest.lstrip(" \t")
        if rest.startswith("--"):
            return not rest.partition("\n")[2].strip()
        close = rest.find("*/", 2) if rest.startswith("/*") else -1
        if close == -1:
            return False
        rest = rest[close + 2:]
    return True


def _split_comment(text: str) -> tuple[str, str | None]:
    """`text` as (code, trailing comment or None), split outside string literals.

    the keyword casing whitespace-tokenizes whatever it is given, so a comment left in
    the clause had its words keyword-cased -- `-- log it for the user` shipped
    as `-- LOG it FOR the user;`, semicolon and all, with nothing declining.
    Comments are not code and never go through casing.

    Leading own-line comments are peeled off before this by
    `_own_line_comments`, so what reaches here is a single line of code with at
    most comments after it (`/* a */ -- b` is one run, kept whole). A comment with
    code following it ON THE SAME LINE -- a closed `/* ... */` mid-statement -- has
    no faithful one-line rendering and declines rather than guessing, which is the
    contract the SQL comment
    engine follows.
    """
    in_string = False
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "'":
            in_string = not in_string
        elif not in_string and ch == "-" and text.startswith("--", i):
            comment = text[i:]
            rest = comment.split("\n", 1)
            if len(rest) > 1 and rest[1].strip():
                raise Unsupported("comment inside a procedural clause")
            return text[:i].rstrip(), comment.rstrip()
        elif not in_string and ch == "/" and text.startswith("/*", i):
            close = text.find("*/", i + 2)
            if close == -1 or not _comments_to_row_end(text[close + 2:]):
                raise Unsupported("comment inside a procedural clause")
            return text[:i].rstrip(), text[i:].rstrip()
        i += 1
    return text, None
