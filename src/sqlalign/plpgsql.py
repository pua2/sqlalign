"""Dollar-quoted plpgsql function/procedure bodies.

sqlglot parses a `CREATE FUNCTION … AS $$ … $$` as an `exp.Create` whose
`expression` is one opaque `exp.Heredoc` string: it does not look inside the
body. This module formats that body: the `CREATE` header is rebuilt from the
AST (signature, `RETURNS`, `LANGUAGE`), while the body between the `$$` tags is
cut at its `;`, its control words (`DECLARE`/`BEGIN`/`END`, `IF … THEN … ELSIF …
ELSE … END IF`) are read as structure, and every statement between them goes
through the pipeline a top-level statement does, checks included
(`formatter.attempt_statement`), as a T-SQL procedure's does (`tsqlbody`). A
statement the engine cannot lay out stays exactly as written in a body that is
otherwise laid out, and is reported under its own name. What is not SQL
(`RAISE`, `:=`, `RETURN`, `GET DIAGNOSTICS`) is keyword-cased in the author's
layout. A structure this reader does not know raises `Unsupported`, so the whole
statement degrades to a byte-identical passthrough.

To avoid an import cycle, this module never imports `formatter` at module
scope: the safety helpers (`split_body`, `body_clauses`, `norm_skeleton`,
`strip_struct`) are pure text functions `formatter.ast_equal` calls, and the
one place that needs the main engine (`_attempt`) imports it lazily.
"""
import re
from functools import cache

import sqlglot
from sqlglot import exp

from sqlalign.bodyindent import indented
from sqlalign.casing import render_expr
from sqlalign.layout import Unsupported
from sqlalign.splitter import DOLLAR_TAG, regions, scan_rules, split_statements

# `DOLLAR_TAG` is imported, not re-declared: this module and the splitter cut the
# same bodies, so a drift between two copies of the tag pattern would split a
# body at a point the other side does not treat as opaque.

# Body statements that route through the main SQL engine; everything else in a
# plpgsql body is a "plain" statement rendered by keyword-casing.
_SQL_STMT_TYPES = (exp.Select, exp.Insert, exp.Update, exp.Delete, exp.Merge, exp.SetOperation)

# What a body statement can be and still go through the engine as a top-level
# statement does: the queries and DML above, and the DDL a procedure builds its
# working tables with. A statement of any other kind (`RAISE`, `RETURN`, `CALL`,
# an assignment) is a plain statement, keyword-cased.
_ENGINE_TYPES = (*_SQL_STMT_TYPES, exp.Create, exp.Drop, exp.Alter, exp.TruncateTable)

# plpgsql keywords sqlglot's tokenizer does not list as single-word keywords
# (verified against pinned v30.14); union'd with the tokenizer set for casing.
_PLPGSQL_KW = {"RETURN", "RAISE", "NOTICE", "WARNING", "EXCEPTION", "INFO", "LOG",
               "DEBUG", "GET", "DIAGNOSTICS", "PERFORM", "ASSERT", "IF", "ELSIF", "ELSEIF", "LOOP",
               "RECORD", "CONSTANT", "ROWTYPE", "QUERY", "TO",
               "TYPE", "WHEN", "OTHERS"}

# Create args this module models; any other truthy arg declines to passthrough.
_CREATE_FN_OK = {"this", "kind", "replace", "expression", "properties"}


# ---- dollar-quote scanning (pure text; used by layout AND the safety net) ----

def split_body(stmt: str, dialect: str):
    """Split `stmt` at its dollar-quoted body into `(header, body, tail)`.

    `header` runs through the opening `$tag$`, `body` is the text between the
    tags, `tail` is the closing `$tag$` onward. Lossless: the three concatenate
    back to `stmt`. Returns `None` when there is no dollar-quoted region, and
    always in a dialect where `$$` does not delimit a body of SQL (Snowflake's
    is a string, Databricks's a Python body).

    The opening tag is the first one outside strings, quoted identifiers and
    comments, found with the splitter's regions: `-- was $$ quoted` before
    the header had paired with the body's opening tag.
    """
    rules = scan_rules(dialect)
    if rules.dollar != "tagged":
        return None
    opaque = regions(stmt, rules)
    i, n = 0, len(stmt)
    while i < n:
        if stmt[i] == "$" and (m := DOLLAR_TAG.match(stmt, i)):
            close = stmt.find(m.group(0), m.end())
            if close == -1:
                return None
            return stmt[:m.end()], stmt[m.end():close], stmt[close:]
        end = opaque.get(i)
        i = i + 1 if end is None else end
    return None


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
    """`"plpgsql"` / `"sql"` for a body this module lays out, else None."""
    lang = _language_name(node).lower()
    return lang if lang in _BODY_LANGUAGES else None


def is_dollar_create(node, dialect: str) -> bool:
    """Whether `node` is a `CREATE FUNCTION/PROCEDURE` with a dollar-quoted body."""
    return (isinstance(node, exp.Create)
            and (node.args.get("kind") or "").upper() in ("FUNCTION", "PROCEDURE")
            and isinstance(node.args.get("expression"), exp.Heredoc))


def _body_pieces_at(body: str, dialect: str) -> list[tuple[str, int]]:
    """A plpgsql body cut at its `;` (string/comment/dollar aware, via the shared
    splitter), each piece stripped, empty ones dropped, with where it begins in
    `body`. The terminator stays: it is what a statement kept as written is
    printed with."""
    out, pos = [], 0
    for part in split_statements(body, dialect):
        if piece := part.strip():
            out.append((piece, pos + len(part) - len(part.lstrip())))
        pos += len(part)
    return out


def body_clauses(body: str, dialect: str) -> list[str]:
    """Split a plpgsql body into `;`-terminated clauses (string/comment/dollar
    aware, via the shared splitter), stripped and with the `;` removed; empty
    clauses dropped. `BEGIN`/`IF … THEN` keywords stay glued to the statement
    that follows them, so the input body and the formatted body split into the
    same clause sequence — which the safety net relies on."""
    out = []
    for part in split_statements(body, dialect):
        c = part.strip()
        if c.endswith(";"):
            c = c[:-1].strip()
        if c:
            out.append(c)
    return out


# ---- safety-net text normalization ----

def norm_skeleton(text: str) -> str:
    """Casefold and collapse whitespace, both only OUTSIDE quoted regions, so
    string-literal interiors stay byte-exact. Two clauses equal under this norm
    differ by at most keyword casing and whitespace: a semantically inert
    difference the formatter is allowed to make to a skeleton statement."""
    out, i, n, prev_space = [], 0, len(text), False
    while i < n:
        ch = text[i]
        if ch in ("'", '"'):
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
            if not prev_space:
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


def _then_at(text: str, start: int, dialect: str) -> int | None:
    """Where the `THEN` that ends the condition beginning at `start` is: the first
    one outside strings, comments, parentheses and a `CASE ... END` of its own."""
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
            if upper == "THEN" and not depth and not cases:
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


def split_heads(text: str, dialect: str = "postgres") -> tuple[str, str]:
    """`text` as (the control words glued to its front, the statement after them).

    The clause splitter cuts at `;`, so `IF c THEN`, `ELSIF c THEN`, `ELSE`,
    `BEGIN` and `DECLARE` arrive in front of the statement that follows them:
    `if x > 1 then delete from a.t` is one clause. The head is compared as text
    and the rest as a statement; the rest is always a suffix of `text`.
    """
    i = 0
    while True:
        j = _skip_trivia(text, i, dialect)
        word = _LEAD_WORD.match(text, j)
        name = word.group().lower() if word else ""
        if name in ("if", "elsif", "when"):
            then = _then_at(text, word.end(), dialect)
            if then is None:
                break
            i = then + len("then")
        elif name in ("else", "begin", "exception"):
            i = word.end()
        elif name == "declare":
            i = word.end()
            break
        else:
            break
    rest = text[i:].lstrip()
    return text[:len(text) - len(rest)], rest


def strip_struct(text: str, dialect: str = "postgres") -> str:
    """The statement in a clause, without the control words glued to its front,
    so it can be parsed."""
    return split_heads(text, dialect)[1]


# ---- keyword casing for plain statements ----

@cache
def _keywords(dialect: str) -> frozenset[str]:
    """Every single-word keyword of `dialect`. Cached: building it instantiates
    a Tokenizer, and every plain body statement asks for it."""
    from sqlglot.tokens import Tokenizer
    return frozenset(k for k in Tokenizer(dialect=dialect).KEYWORDS if " " not in k) | _PLPGSQL_KW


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
        elif ch == "$" and (end := _dollar_end(text, i)) is not None:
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


def _tokenize_ws(text: str) -> list[str]:
    """Whitespace-split `text`, treating a quoted span as opaque (never split
    inside it), so string literals survive keyword casing intact."""
    return [p for p in _ws_pieces(text) if not p.isspace()]


_BARE_WORD = re.compile(r"[^\W\d]\w*")


def _quoted_end(token: str, start: int) -> int:
    """Where the quoted span opening at `start` ends (a doubled quote is escaped)."""
    quote, i, n = token[start], start + 1, len(token)
    while i < n:
        if token[i] == quote:
            if i + 1 < n and token[i + 1] == quote:
                i += 2
                continue
            return i + 1
        i += 1
    return n


def _case_token(token: str, keywords: frozenset[str], fold, *, types: bool) -> str:
    """The keywords of one whitespace-delimited token cased by `fold`. A word is
    found wherever it stands, so `int,` and `(select` are cased as `int` and
    `select` are; a quoted span is never entered, and neither is a name qualified
    with a dot or a number with a suffix. A word right before a `(` is a call to
    the author's own function, as in `perform cube(1)`, and stays as written,
    unless it follows `::` or `types` says the text is a declaration (`varchar(10)`)."""
    out: list[str] = []
    i, n = 0, len(token)
    while i < n:
        ch = token[i]
        if (end := _dollar_end(token, i) if ch == "$" else None) is not None:
            out.append(token[i:end])
            i = end
        elif ch in ("'", '"'):
            end = _quoted_end(token, i)
            out.append(token[i:end])
            i = end
        elif ch.isdigit():
            end = i
            while end < n and (token[end].isalnum() or token[end] == "_"):
                end += 1
            out.append(token[i:end])
            i = end
        elif ch.isalpha() or ch == "_":
            word = _BARE_WORD.match(token, i)
            text = word.group()
            after = token[word.end():word.end() + 1]
            qualified = (i and token[i - 1] == ".") or after == "."
            call = after == "(" and not types and token[max(i - 2, 0):i] != "::"
            # `type` is a column name as often as a keyword: only `%type` is one.
            word_ok = text.upper() in keywords and (
                text.upper() != "TYPE" or token[max(i - 1, 0):i] == "%")
            out.append(fold(text) if word_ok and not qualified and not call else text)
            i = word.end()
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def _case_text(text: str, dialect: str, fold, *, keep_layout: bool, types: bool = False) -> str:
    """Keywords cased, identifiers and string literals preserved. Whitespace runs
    become single spaces, or with `keep_layout` stay as the author wrote them:
    a body statement the engine does not lay out is the author's layout, so it
    is cased and never re-flowed."""
    keywords = _keywords(dialect)
    if keep_layout:
        return "".join(p if p.isspace() else _case_token(p, keywords, fold, types=types)
                       for p in _ws_pieces(text))
    return " ".join(_case_token(t, keywords, fold, types=types) for t in _tokenize_ws(text))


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


def _split_comment(text: str) -> tuple[str, str | None]:
    """`text` as (code, trailing comment or None), split outside string literals.

    the keyword casing whitespace-tokenizes whatever it is given, so a comment left in
    the clause had its words keyword-cased -- `-- log it for the user` shipped
    as `-- LOG it FOR the user;`, semicolon and all, with nothing declining.
    Comments are not code and never go through casing.

    Leading own-line comments are peeled off before this by
    `_own_line_comments`, so what reaches here is a single line of code with at
    most a comment after it. A comment with code following it ON THE SAME LINE
    -- a closed `/* ... */` mid-statement -- has no faithful one-line rendering
    and declines rather than guessing, which is the contract the SQL comment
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
            if close == -1 or text[close + 2:].strip():
                raise Unsupported("comment inside a procedural clause")
            return text[:i].rstrip(), text[i:].rstrip()
        i += 1
    return text, None


def _render_plain(text: str, dialect: str, fold, *, keep_layout: bool = False) -> str:
    """A clause the engine does not lay out, keyword-cased. Joined onto one line
    where the caller lays it out (an IF condition); with `keep_layout`, a
    statement of its own, it keeps the author's line breaks."""
    leading, text = _own_line_comments(text.strip())
    if not text:
        # The clause is nothing but comments -- verbatim, and no terminator:
        # a `;` after `--` becomes part of the comment.
        return "\n".join(leading)
    text, comment = _split_comment(text.strip())
    if text.lower().startswith("get diagnostics"):
        rendered = _render_get_diagnostics(text, fold)
    else:
        rendered = _case_text(text, dialect, fold, keep_layout=keep_layout)
    if leading:
        rendered = "\n".join([*leading, rendered]) if rendered else "\n".join(leading)
    if comment is None:
        return rendered
    if not rendered:
        # A clause that IS a comment: verbatim, and no semicolon -- `;` after
        # `--` becomes part of the comment, which is how one line comment
        # swallowed the statement terminator once before.
        return comment
    return f"{rendered} {comment}"


def _render_get_diagnostics(text: str, fold) -> str:
    """`get diagnostics <var> = <item>` → `GET DIAGNOSTICS <var> = <ITEM>`: the
    assignment target is a variable (preserved) but the right side is a
    diagnostic keyword (cased). The two can be the same word (`row_count`
    vs `ROW_COUNT`), so this cannot go through generic keyword casing."""
    body = text[len("get diagnostics"):].strip()
    if body.count("=") != 1:
        raise Unsupported("plpgsql GET DIAGNOSTICS: unexpected form")
    lhs, rhs = body.split("=")
    return fold("GET DIAGNOSTICS") + " " + lhs.strip() + " = " + fold(rhs.strip())


# ---- CREATE header (rebuilt from the AST) ----

def _guard_create(node) -> None:
    for name, value in node.args.items():
        if value in (None, [], False):
            continue
        if name not in _CREATE_FN_OK:
            raise Unsupported(f"plpgsql CREATE arg: {name}")
    if not isinstance(node.this, exp.UserDefinedFunction):
        raise Unsupported("plpgsql: non-UDF signature")


def _header_lines(node, dialect: str, tag: str) -> list[str]:
    _guard_create(node)
    kind = node.args["kind"].upper()                     # FUNCTION | PROCEDURE
    head = "CREATE"
    if node.args.get("replace"):
        head += " OR REPLACE"
    head += f" {kind} " + render_expr(node.this, dialect)
    lines = [head]
    props = node.args.get("properties")
    returns = language = None
    # Properties that say how the function runs, not what it does to its
    # body: each on its own line after LANGUAGE, spelled as Postgres spells
    # them (sqlglot prints SECURITY DEFINER as `SQL SECURITY DEFINER`).
    behaviour = []
    for p in (props.expressions if props else []):
        if isinstance(p, exp.ReturnsProperty):
            returns = p
        elif isinstance(p, exp.LanguageProperty):
            language = p
        elif isinstance(p, exp.StabilityProperty):          # STABLE / IMMUTABLE / VOLATILE
            behaviour.append(render_expr(p, dialect))
        elif isinstance(p, exp.SqlSecurityProperty):        # SECURITY DEFINER / INVOKER
            behaviour.append(f"SECURITY {str(p.this).upper()}")
        else:
            raise Unsupported(f"plpgsql: property {type(p).__name__}")
    if returns is not None:
        lines.append("RETURNS " + render_expr(returns.this, dialect))
    if language is None:
        raise Unsupported("plpgsql: missing LANGUAGE")
    lang = body_language(node)
    if lang is None:
        raise Unsupported(f"plpgsql: language {_language_name(node)!r}")
    # `LANGUAGE 'plpgsql'` (quoted, legacy) and `LANGUAGE plpgsql` are the same
    # to Postgres, and this used to normalise the first into the second. That is
    # a respelling, which since 1.2 sqlalign does not do on the author's behalf
    # -- and once the census reached inside bodies it said so. sqlglot records
    # which was written (a Literal against a Var), so it is given back.
    quoted = isinstance(language.this, exp.Literal) and language.this.is_string
    lines.append(f"LANGUAGE '{lang}'" if quoted else f"LANGUAGE {lang}")
    lines.extend(behaviour)
    lines.append("AS " + tag)
    return lines


# ---- body layout ----

class BodyReport:
    """What laying out a body found: the warnings and declines each of its
    statements raised, and what became of each (`None` for one kept as written),
    which is what `--report` adds up."""

    def __init__(self) -> None:
        self.warnings: list[str] = []
        self.declines: list = []
        self.inner: list[str | None] = []
        self.kept: set[str] = set()         # words of statements kept as written

    def keep(self, text: str) -> None:
        """Note a statement kept as written: the whole-procedure keyword pass
        must not re-case it."""
        self.kept.update(_BARE_WORD.findall(text))


def _first_word(clause: str) -> str:
    """The clause's leading word, lowercased: its first character when it does not
    open with a word (a comment), `""` for a blank clause."""
    text = clause.lstrip()
    word = _LEAD_WORD.match(text)
    return word.group().lower() if word else text[:1]


def _norm(clause: str) -> str:
    """Lowercased with whitespace runs collapsed, for comparing a whole clause
    against a fixed skeleton word (`end`, `end if`)."""
    return " ".join(clause.lower().split())


def _engine_statement(code: str, dialect: str) -> bool:
    """Whether `code` is a statement the engine lays out as it does at top level."""
    try:
        node = sqlglot.parse_one(code, read=dialect)
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
        return False
    if isinstance(node, exp.Create) and str(node.args.get("kind") or "").upper() in (
            "FUNCTION", "PROCEDURE"):
        return False
    return isinstance(node, _ENGINE_TYPES)


def _is_sql(raw: str, dialect: str) -> bool:
    try:
        node = sqlglot.parse_one(raw, read=dialect)
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
        return False
    return isinstance(node, _SQL_STMT_TYPES)


def _attempt(code: str, dialect: str, style, line: int):
    """One body statement through the pipeline a top-level statement goes
    through, checks included. The statement is its own source: a spelling is
    restored from the statement it was written in, and a `$$` body is one opaque
    token to the statement around it."""
    from sqlalign.formatter import attempt_statement  # lazy: breaks import cycle

    return attempt_statement(code, dialect, style, line)


def _render_declare(decls: list[str], dialect: str, fold) -> str:
    """One declaration rides the DECLARE line (`DECLARE n INT;`). Several are a
    block: DECLARE alone, then each declaration on its own line, two in, with
    its own-line comments above it."""
    word = fold("DECLARE")
    if len(decls) == 1 and not decls[0].lstrip().startswith("--"):
        return word + " " + _declare_entry(decls[0], dialect, fold)
    # A comment leading a declaration (even the only one) cannot share the
    # DECLARE line, so a commented declaration takes the block form.
    entries = []
    for decl in decls:
        leading, decl = _own_line_comments(decl)
        entries += [*leading, *([_declare_entry(decl, dialect, fold)] if decl else [])]
    return "\n".join([word, *("  " + entry for entry in entries)])


def _declare_entry(decl: str, dialect: str, fold) -> str:
    """`name type [:= value];` with its trailing comment, keywords cased."""
    parts = decl.split(None, 1)
    if len(parts) != 2:
        raise Unsupported("plpgsql DECLARE: unrecognized declaration")
    name, rest = parts
    # The comment comes off before casing, exactly as `_render_plain` does it.
    # Without this, the casing whitespace-tokenized the comment along with the
    # declaration -- `-- count from the source table` shipped as
    # `-- count FROM the source TABLE`, and `;` landed inside it.
    rest, comment = _split_comment(rest.strip())
    # The clause splitter keeps a trailing comment with the statement it follows,
    # so the terminator arrives here in the middle: `int; -- note`. It is dropped
    # and re-added after the code, which is where it belongs.
    rest = rest.rstrip().rstrip(";").rstrip()
    declared = f"{name} {_case_text(rest, dialect, fold, keep_layout=False, types=True)};"
    return f"{declared} {comment}" if comment else declared


def _take_comments(clauses: list[str], k: int) -> tuple[int, list[str]]:
    """Own-line comments leading `clauses[k]`, and where the code starts.

    The clause splitter glues an own-line comment to whatever follows it, which
    hides the keyword the body parser is looking for: `-- guard` before an `IF`
    made `_first_word` read `--`, and the block was neither recognised as an IF
    nor found as the `END`. Peeling the comments off before every structural
    decision means a commented body parses exactly like the same body without
    the comments.

    They are returned rather than emitted so the caller can put them back on top
    of the element they introduce. Emitting them as elements of their own looks
    right until `body_blank_lines` is applied, which then separates a comment
    from the statement it is about.
    """
    comments: list[str] = []
    while k < len(clauses):
        leading, code = _own_line_comments(clauses[k])
        comments.extend(leading)
        if code:
            clauses[k] = code
            break
        k += 1                              # the clause was comments and nothing else
    return k, comments


def _above(comments: list[str], element: str) -> str:
    """`element` with its own-line comments restored above it."""
    return "\n".join([*comments, element]) if comments else element


def _peel_trail(rest: str, block: bool = True) -> tuple[str, str]:
    """A comment on the same line as the keyword just read, and what follows it.
    A `/* */` counts when it ends the line, `block` allowing it."""
    pattern = r"[ \t]*(--[^\n]*|/\*(?:(?!\*/)[^\n])*\*/[ \t]*)(?:\n|$)" if block \
        else r"[ \t]*(--[^\n]*)(?:\n|$)"
    found = re.match(pattern, rest)
    return (found.group(1).rstrip(), rest[found.end():]) if found else ("", rest)


def _after(comment: str) -> str:
    """A same-line comment, with the space that sets it off."""
    return " " + comment if comment else ""


class _Stmt:
    """One statement as the engine (or the casing) left it. `whole`: laid out by
    the engine, indented all through. `dedent`: in the author's layout, moved with
    the column its first line began at taken off the lines below it."""

    __slots__ = ("column", "comments", "mode", "text")

    def __init__(self, comments: list[str], text: str, mode: str, column: int = 0) -> None:
        self.comments, self.text, self.mode, self.column = comments, text, mode, column

    def one_line(self) -> bool:
        return not self.comments and "\n" not in self.text

    def render(self, col: int) -> list[str]:
        return [" " * col + c for c in self.comments] + indented(
            self.text, col, "postgres", self.mode, self.column)


class _Arm:
    """`IF c THEN`, `ELSIF c THEN` or `ELSE`, with the statements under it.
    `lead` is the comments above the keyword, `trail` one after it, `before_then`
    the own-line comments between the condition and its `THEN`."""

    def __init__(self, word: str, cond: str, lead: list[str], trail: str, body: list,
                 before_then: list[str] | None = None) -> None:
        self.word, self.cond, self.lead, self.trail, self.body = word, cond, lead, trail, body
        self.before_then = before_then or []


class _If:
    def __init__(self, arms: list[_Arm], other: _Arm | None, end_lead: list[str],
                 end_trail: str) -> None:
        self.arms, self.other, self.end_lead, self.end_trail = arms, other, end_lead, end_trail


class _Block:
    """`[DECLARE ...] BEGIN ... END;`. `lead_declare` and `lead_begin` are the
    comments above those two words."""

    def __init__(self) -> None:
        self.lead_declare: list[str] = []
        self.declare: str | None = None
        self.lead_begin: list[str] = []
        self.begin_trail = ""
        self.body: list = []
        self.handler_lead: list[str] = []
        self.handlers: list[_Arm] = []
        self.end_lead: list[str] = []
        self.end_trail = ""


# The words that close or continue a construct. One that turns up where nothing is
# open is a body this reader does not understand, and declines it by name.
_CLOSERS = frozenset(("else", "elsif", "elseif", "end"))


class _Reader:
    """A plpgsql body read and laid out statement by statement.

    The splitter cuts at `;`, so a control word arrives glued to the statement
    after it (`if x then delete from t`). Reading peels it off, puts the rest back
    and goes on, so the structure is `BEGIN`/`END`, `IF`/`ELSIF`/`ELSE`/`END IF`
    and every statement between, each one through the engine and its checks
    exactly as at top level (`sqlalign.formatter.attempt_statement`). A statement
    the engine cannot lay out stays as written, and is reported under its own
    name. A construct this reader does not know (`FOR ... LOOP`, a labelled
    block) is not a statement that can be kept: it declines the body.
    """

    def __init__(self, pieces: list[tuple[str, int]], body: str, dialect: str, style,
                 report: BodyReport, line: int) -> None:
        self.p, self.i = [piece for piece, _ in pieces], 0
        self.src = list(self.p)                    # as cut, to find where a piece now begins
        self.start = [at for _, at in pieces]
        self.body = body
        self.dialect, self.style, self.report, self.line = dialect, style, report, line
        self.fold = str.lower if style is not None and style.keyword_case == "lower" else str.upper
        self.spaced = style is None or style.body_blank_lines > 0

    # -- reading --

    def take(self) -> list[str]:
        """The own-line comments in front of the next clause."""
        self.i, comments = _take_comments(self.p, self.i)
        return comments

    def word(self) -> str:
        return _first_word(self.p[self.i]) if self.i < len(self.p) else ""

    def put(self, rest: str) -> None:
        """Leave what follows a control word in the clause it was glued to."""
        rest = rest.strip()
        if rest:
            self.p[self.i] = rest
        else:
            del self.p[self.i], self.src[self.i], self.start[self.i]

    def column(self, i: int) -> int:
        """The column piece `i` now begins at in the source, 0 when something
        else shares its line (the statement is then not at the margin)."""
        at = self.start[i] + len(self.src[i]) - len(self.p[i])
        line = self.body.rfind("\n", 0, at) + 1
        return at - line if not self.body[line:at].strip() else 0

    def sequence(self, stops: frozenset[str]) -> tuple[list, list[str]]:
        """Nodes up to a clause that starts with one of `stops`, and the comments
        in front of that clause."""
        nodes: list = []
        while True:
            comments = self.take()
            word = self.word()
            if not word or word in stops:
                return nodes, comments
            if word in _CLOSERS:
                raise Unsupported(f"plpgsql: {word.upper()} without its block")
            if word == "if":
                nodes.append(self.read_if(comments))
            elif word in ("begin", "declare"):
                nodes.append(self.read_block(comments))
            else:
                nodes.append(self.read_statement(comments))

    def closer(self) -> tuple[str, str]:
        """The clause that ends a construct (`end`, `end if`) as normalised words,
        and the comment after it."""
        code, comment = _split_comment(self.p[self.i])
        self.i += 1
        return _norm(code.rstrip().rstrip(";")), comment or ""

    def head(self, word: str) -> tuple[str, str, list[str]]:
        """Read `IF c THEN` or `ELSIF c THEN` off the front of the clause: the
        condition, a comment on the `THEN` line, and the own-line comments
        between the condition and `THEN`."""
        clause = self.p[self.i]
        lead = _LEAD_WORD.match(clause)
        then = _then_at(clause, lead.end(), self.dialect)
        if then is None:
            raise Unsupported(f"plpgsql {word.upper()}: no THEN")
        trail, rest = _peel_trail(clause[then + len("then"):])
        cond, before_then = _own_line_tail(clause[lead.end():then].rstrip(), self.dialect)
        self.put(rest)
        return cond, trail, before_then

    def read_if(self, lead: list[str]) -> _If:
        word = "if"
        stops = frozenset(_CLOSERS)
        arms: list[_Arm] = []
        other = None
        while True:
            if word == "else":
                trail, rest = _peel_trail(self.p[self.i][len("else"):])
                self.put(rest)
                cond, before_then = "", []
            else:
                cond, trail, before_then = self.head(word)
            body, after = self.sequence(stops)
            arm = _Arm(word, cond, lead, trail, body, before_then)
            if word == "else":
                other = arm
            else:
                arms.append(arm)
            lead, word = after, self.word()
            if word == "end":
                found, trail = self.closer()
                if found != "end if":
                    raise Unsupported("plpgsql IF: no END IF")
                return _If(arms, other, lead, trail)
            if word not in ("elsif", "elseif", "else") or other is not None:
                raise Unsupported("plpgsql IF: no END IF")

    def read_block(self, lead: list[str]) -> _Block:
        block = _Block()
        block.lead_declare = lead
        if self.word() == "declare":
            decls = [self.p[self.i][len("declare"):].strip()]
            self.i += 1
            # Past any comments glued to it: `-- setup` above BEGIN made the
            # BEGIN clause read as one more declaration.
            while (self.i < len(self.p)
                   and _first_word(_own_line_comments(self.p[self.i])[1]) != "begin"):
                decls.append(self.p[self.i].strip())
                self.i += 1
            block.declare = _render_declare(decls, self.dialect, self.fold)
            block.lead_begin = self.take()
        else:
            block.lead_declare, block.lead_begin = [], lead
        if self.word() != "begin":
            raise Unsupported("plpgsql: expected BEGIN")
        block.begin_trail, rest = _peel_trail(self.p[self.i][len("begin"):])
        self.put(rest)
        block.body, block.end_lead = self.sequence(frozenset(("end", "exception")))
        if self.word() == "exception":
            self.read_handlers(block)
        if self.word() != "end":
            raise Unsupported("plpgsql: expected END")
        found, block.end_trail = self.closer()
        if found != "end":                       # bare END only (no label/args)
            raise Unsupported("plpgsql: expected END")
        return block

    def read_handlers(self, block: _Block) -> None:
        """`EXCEPTION WHEN cond THEN statements ...`, each arm's statements under it."""
        block.handler_lead = block.end_lead
        trail, rest = _peel_trail(self.p[self.i][len("exception"):], block=False)
        if trail:
            raise Unsupported("plpgsql EXCEPTION: comment after the keyword")
        self.put(rest)
        lead = self.take()
        stops = frozenset(("when", "end"))
        while self.word() == "when":
            cond, trail, before_then = self.head("when")
            body, after = self.sequence(stops)
            block.handlers.append(_Arm("when", cond, lead, trail, body, before_then))
            lead = after
        if not block.handlers:
            raise Unsupported("plpgsql EXCEPTION: no WHEN")
        block.end_lead = lead

    def read_statement(self, comments: list[str]) -> _Stmt:
        piece = self.p[self.i]
        column = self.column(self.i)
        self.i += 1
        text, mode = self.statement(piece, comments)
        return _Stmt(comments, text, mode, column)

    # -- one statement --

    def record(self, result) -> None:
        self.report.warnings.extend(result.warnings)
        self.report.declines.extend(result.declines)
        self.report.inner.append(result.outcome)

    def statement(self, piece: str, comments: list[str]) -> tuple[str, str]:
        """A statement's text and how to indent it. Comments come off first, for
        the same reason a terminator goes after them: `raw + ";"` put the
        terminator INSIDE a trailing comment, so `select 1 -- why` shipped as
        `SELECT 1 -- why;`, no longer terminated."""
        from sqlalign.formatter import _SKIP_RE, Decline

        if _SKIP_RE.search(piece) or any(_SKIP_RE.search(c) for c in comments):
            self.report.keep(piece)
            self.report.declines.append(Decline("skipped", "-- sqlalign: skip"))
            self.report.inner.append(None)
            return piece.strip(), "dedent"
        try:
            code, comment = _split_comment(piece)
        except Unsupported:
            return self.kept(piece)
        code = code.rstrip().rstrip(";").rstrip()
        if not code:
            return ";" + (f" {comment}" if comment else ""), "first"
        if _engine_statement(code, self.dialect):
            result = _attempt(code + ";", self.dialect, self.style, self.line)
            self.record(result)
            text = result.text.strip()
            mode = "whole" if result.outcome == "formatted" else "dedent"
            if result.outcome is None:
                self.report.keep(text)
        elif _first_word(code) == "execute" and "into" in map(str.lower, _tokenize_ws(code)):
            # sqlglot reads `EXECUTE ... INTO` as a command holding the rest as one
            # string, so casing its INTO reads as a respelling of that string.
            return self.decline(code + ";" + (f" {comment}" if comment else ""),
                                "EXECUTE ... INTO")
        else:
            if code.lower().startswith("get diagnostics"):
                text = _render_get_diagnostics(code, self.fold) + ";"
            else:
                text = _case_text(code, self.dialect, self.fold, keep_layout=True) + ";"
            self.report.inner.append("cased" if text != code + ";" else "unchanged")
            mode = "dedent"
        return (f"{text} {comment}" if comment else text), mode

    def decline(self, text: str, reason: str) -> tuple[str, str]:
        """A statement this reader leaves exactly as written, under a name."""
        from sqlalign.formatter import Decline, _name

        self.report.keep(text)
        self.report.warnings.append(f"line {self.line}: unsupported construct ({reason}), "
                                    f"passed through: {_name(text)}")
        self.report.declines.append(Decline("unsupported", reason))
        self.report.inner.append(None)
        return text, "dedent"

    def kept(self, piece: str) -> tuple[str, str]:
        """A statement with a comment inside it, between its own words. The engine
        lays it out if it models the comment's place; otherwise, and for any
        statement it does not run, it stays exactly as written."""
        code = piece.strip()
        if _engine_statement(code.rstrip(";"), self.dialect):
            result = _attempt(code, self.dialect, self.style, self.line)
            self.record(result)
            if result.outcome is None:
                self.report.keep(result.text)
            return result.text.strip(), "whole" if result.outcome == "formatted" else "dedent"
        return self.decline(code, "comment inside a plpgsql statement")

    def condition(self, cond: str) -> str:
        """An IF condition, keywords cased. One with a comment inside it, or ahead
        of it, is kept as written, line breaks included, so no comment changes
        its row; a text that begins with a line break is joined to its keyword
        with no space. That is layout, not a decline: the rest of the IF is laid
        out as usual."""
        try:
            if _own_line_comments(cond.strip())[0]:
                raise Unsupported("comment ahead of a plpgsql condition")
            return _render_plain(cond.strip(), self.dialect, self.fold)
        except Unsupported:
            return re.sub(r"^[ \t]+", "", cond.rstrip())

    def keyword_and(self, word: str, cond: str) -> str:
        """`word` and its condition: a space between, unless the condition was
        kept as written and starts on a line of its own."""
        return word + ("" if cond.startswith("\n") else " ") + cond

    # -- laying out --

    def nodes(self, nodes: list, col: int) -> list[str]:
        """Nodes one under another, with a blank line next to a multi-line one."""
        lines: list[str] = []
        before = False
        for node in nodes:
            part = self.render(node, col)
            multi = len(part) > 1
            if lines and self.spaced and (before or multi):
                lines.append("")
            lines += part
            before = multi
        return lines

    def render(self, node, col: int) -> list[str]:
        if isinstance(node, _Stmt):
            return node.render(col)
        if isinstance(node, _If):
            return self.render_if(node, col)
        return self.render_block(node, col)

    def render_if(self, node: _If, col: int) -> list[str]:
        pad = " " * col
        lines: list[str] = []
        for arm in node.arms:
            lines += [pad + c for c in arm.lead]
            lines.append(pad + self.keyword_and(self.fold(arm.word.upper()),
                                                self.condition(arm.cond)))
            lines += [pad + c for c in arm.before_then]
            lines += self.branch(self.fold("THEN"), arm, col + 2)
        if node.other is not None:
            other = node.other
            lines += [pad + c for c in other.lead]
            lines += self.branch(self.fold("ELSE"), other, col + 2)
        lines += [pad + c for c in node.end_lead]
        lines.append(pad + self.fold("END IF") + ";" + _after(node.end_trail))
        return lines

    def branch(self, label: str, arm: _Arm, col: int) -> list[str]:
        """`THEN stmt;` when the branch is one statement of one line (the layout
        the goldens fix), else the keyword alone with its statements under it."""
        pad = " " * col
        body = arm.body
        if len(body) == 1 and isinstance(body[0], _Stmt) and body[0].one_line() and not arm.trail:
            return [f"{pad}{label} {body[0].text}"]
        return [pad + label + _after(arm.trail), *self.nodes(body, col + 2)]

    def render_block(self, node: _Block, col: int) -> list[str]:
        pad = " " * col
        lines = [pad + c for c in node.lead_declare]
        if node.declare is not None:
            lines += indented(node.declare, col, self.dialect, "whole")
        lines += [pad + c for c in node.lead_begin]
        lines.append(pad + self.fold("BEGIN") + _after(node.begin_trail))
        lines += self.nodes(node.body, col + 2)
        lines += self.render_handlers(node, col)
        lines += [pad + c for c in node.end_lead]
        lines.append(pad + self.fold("END") + ";" + _after(node.end_trail))
        return lines

    def render_handlers(self, node: _Block, col: int) -> list[str]:
        """`EXCEPTION` at the column of its block, each `WHEN` two in, its
        statements two further."""
        if not node.handlers:
            return []
        pad = " " * col
        lines = [pad + c for c in node.handler_lead]
        lines.append(pad + self.fold("EXCEPTION"))
        for arm in node.handlers:
            lines += ["  " + pad + c for c in arm.lead]
            cond = self.condition(arm.cond)
            when = pad + "  " + self.keyword_and(self.fold("WHEN"), cond)
            then = self.fold("THEN") + _after(arm.trail)
            if arm.before_then or _ends_in_line_comment(cond, self.dialect):
                # THEN cannot follow a line comment on its own row.
                lines += [when, *[f"{pad}  {c}" for c in arm.before_then], f"{pad}    {then}"]
            else:
                lines.append(f"{when} {then}")
            lines += self.nodes(arm.body, col + 4)
        return lines

    def elements(self) -> list[str]:
        """The top-level body: each element at column 1, one blank-line rhythm
        between them (the body's indentation is the goldens', not the nesting's)."""
        block = self.read_block(self.take())
        self.i, trailing = _take_comments(self.p, self.i)
        if self.i != len(self.p):
            raise Unsupported("plpgsql: statements after END")
        out: list[str] = []
        if block.declare is not None:
            out.append(_above(block.lead_declare, block.declare))
        begin = self.fold("BEGIN") + _after(block.begin_trail)
        out.append(_above(block.lead_begin, begin))
        out += ["\n".join(self.render(node, 0)) for node in block.body]
        if block.handlers:
            out.append("\n".join(self.render_handlers(block, 0)))
        end = self.fold("END") + ";" + _after(block.end_trail)
        out.append(_above(block.end_lead, end))
        if trailing:
            # A comment written after END stays after END. Folding it into that
            # element would read better with `body_blank_lines` set, and would move
            # a comment past the statement it follows, which is not a formatter's
            # call to make.
            out.append("\n".join(trailing))
        return out

    def statements(self) -> list[str]:
        """A `LANGUAGE sql` body: a statement list and nothing else, each through
        the renderer a plpgsql body's statements go through."""
        out: list[str] = []
        while True:
            comments = self.take()
            if self.i >= len(self.p):
                if comments:
                    out.append("\n".join(comments))
                return out
            out.append("\n".join(self.render(self.read_statement(comments), 0)))


def layout_body(body: str, dialect: str, style, language="plpgsql",
                report: BodyReport | None = None, line: int = 1) -> str:
    """Format a plpgsql body: elements at column 1, `body_blank_lines` between.

    The body has its own vertical rhythm, separate from the one BETWEEN
    statements: `blank_lines_between_statements` never reached in here, so this
    was a hardcoded single blank line whatever that was set to.
    """
    reader = _Reader(_body_pieces_at(body, dialect), body, dialect, style,
                     report or BodyReport(), line)
    separator = "\n" + "\n" * max(style.body_blank_lines, 0) if style else "\n\n"
    return separator.join(reader.statements() if language == "sql" else reader.elements())


def format_create(stmt: str, node, dialect: str, style, line: int = 1):
    """Format a whole `CREATE FUNCTION/PROCEDURE … $$body$$;` statement,
    preserving any leading comment/whitespace prefix and trailing whitespace.
    Returns the text and the `BodyReport` of its statements."""
    from sqlalign.formatter import _split_prefix  # lazy: breaks import cycle
    prefix, rest = _split_prefix(stmt)
    core_stmt = rest.rstrip()
    trailing_ws = rest[len(core_stmt):]
    parts = split_body(core_stmt, dialect)
    if parts is None:
        raise Unsupported("plpgsql: no dollar-quoted body")
    tag = DOLLAR_TAG.match(parts[2]).group(0)
    _, body_raw, _tail = parts
    header = "\n".join(_header_lines(node, dialect, tag))
    report = BodyReport()
    body = layout_body(body_raw, dialect, style, body_language(node) or "plpgsql", report, line)
    core = f"{header}\n\n{body}\n{tag};"
    return prefix + core + trailing_ws, report
