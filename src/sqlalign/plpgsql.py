"""Dollar-quoted plpgsql function/procedure bodies.

sqlglot parses a `CREATE FUNCTION … AS $$ … $$` as an `exp.Create` whose
`expression` is one opaque `exp.Heredoc` string: it does not look inside the
body. This module formats that body: the `CREATE` header is rebuilt from the
AST (signature, `RETURNS`, `LANGUAGE`), while the body between the `$$` tags is
cut at its `;`, its control words (`DECLARE`/`BEGIN`/`END`, `IF … THEN … ELSIF …
ELSE … END IF`, `CASE … END CASE`, the loops, `<<label>>`) are read as structure,
and every statement between them goes through the pipeline a top-level statement
does, checks included
(`formatter.attempt_statement`), as a T-SQL procedure's does (`tsqlbody`). A
statement the engine cannot lay out stays exactly as written in a body that is
otherwise laid out, and is reported under its own name. What is not SQL
(`RAISE`, `:=`, `RETURN`, `GET DIAGNOSTICS`) is keyword-cased in the author's
layout, a word being a keyword by its place in the statement's grammar
(`sqlalign.bodycase`), never by its spelling. A structure this reader does not
know raises `Unsupported`, so the whole statement degrades to a byte-identical
passthrough.

To avoid an import cycle, this module never imports `formatter` at module
scope: the safety helpers (`split_body`, `body_clauses`, `compare_pieces`,
`strip_struct`) are pure text functions `equality.ast_equal` calls, and the one
place that needs the main engine (`_attempt`) imports it lazily. What reads one
clause's text (its control words, comments, quoted spans and whitespace) is in
`sqlalign.plpgsqltext`.
"""
import dataclasses
import re

import sqlglot
from sqlglot import exp
from sqlglot.tokens import TokenType

from sqlalign import bodycase, sourcecase, sqlcache
from sqlalign.align import display_width
from sqlalign.bodyindent import dedented, indented, whitespace
from sqlalign.casing import parse_dialect, render_expr
from sqlalign.layout import InvalidInput, Unsupported, arg_phrase, property_phrase
from sqlalign.plpgsqltext import (
    _DO_DIALECTS,
    _LABEL,
    _LEAD_WORD,
    _ends_in_line_comment,
    _joined,
    _language_name,
    _own_line_comments,
    _own_line_tail,
    _split_comment,
    _then_at,
    body_language,
    heads,
    loop_word,
    norm_skeleton,
    split_heads,
)
from sqlalign.scan import (
    DOLLAR_TAG,
    SKIP_RE,
    regions,
    scan_comments,
    scan_rules,
    split_prefix,
    split_trailing_comment,
)
from sqlalign.splitter import split_statements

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
    comments, found with `scan.regions`: `-- was $$ quoted` before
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


# What stands for the targets of a `SELECT ... INTO targets` when two statements are compared:
# the layout writes the targets back as they were, so they are compared as text and the rest
# of the statement as a tree.
INTO_STAND_IN = "sqlalign_into_target"


def compare_pieces(clause: str, dialect: str = "postgres") -> list[tuple[str, str]]:
    """`clause` as the stretches the safety check compares: `("skeleton", text)` is
    compared as words, case and whitespace aside, and `("tree", text)` as a parsed
    statement. The control words glued to its front are skeleton, except the query of a
    `FOR v IN SELECT ... LOOP`; the statement after them is a tree, except that
    `RETURN QUERY` is skeleton and `SELECT ... INTO targets` has its targets cut out
    as skeleton, since the layout moves a query's words and leaves these alone."""
    found, cut = heads(clause, dialect)
    out: list[tuple[str, str]] = []
    for head in found:
        text = clause[head.start:head.end]
        if head.name == "for" and head.stop is not None:
            front = clause[head.start:head.stop]
            if (at := bodycase.loop_query(front, dialect)) is not None:
                out += [("skeleton", front[:at]), ("tree", front[at:]),
                        ("skeleton", clause[head.stop:head.end])]
                continue
        out.append(("skeleton", text))
    rest = clause[cut:].lstrip()
    if (at := bodycase.return_query(rest, dialect)) is not None:
        out += [("skeleton", rest[:at]), ("tree", rest[at:])]
    elif (target := bodycase.into_target(rest, dialect)) is not None:
        start, end, _ = target
        bind = bodycase.closed_binds(rest[start:end], dialect)             # `: x` is `:x`
        out += [("tree", rest[:start] + INTO_STAND_IN + rest[end:]), ("skeleton", bind)]
    else:
        out.append(("tree", rest))
    return out


def strip_struct(text: str, dialect: str = "postgres") -> str:
    """The statement in a clause, without the control words glued to its front,
    so it can be parsed."""
    return split_heads(text, dialect)[1]


_BARE_WORD = re.compile(r"[^\W\d]\w*")


def _render_condition(text: str, kind: str, dialect: str, fold) -> str:
    """The condition of an `IF` or a `WHEN`, or the head of a loop, keyword-cased by
    its grammar and joined onto one line where the caller lays it out."""
    leading, text = _own_line_comments(text.strip())
    if not text:
        # The clause is nothing but comments -- verbatim, and no terminator:
        # a `;` after `--` becomes part of the comment.
        return "\n".join(leading)
    text, comment = _split_comment(text.strip())
    rendered = _joined(bodycase.recase_condition(text, kind, dialect, fold))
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
    vs `ROW_COUNT`), so this cannot go through generic keyword casing. The
    assignment is `=` or `:=`, as the author wrote it."""
    body = text[len("get diagnostics"):].strip()
    if body.count("=") != 1:
        raise Unsupported("plpgsql GET DIAGNOSTICS: unexpected form")
    lhs, rhs = body.split("=")
    operator = "="
    if lhs.endswith(":"):
        lhs, operator = lhs[:-1], ":="
    return fold("GET DIAGNOSTICS") + " " + lhs.strip() + f" {operator} " + fold(rhs.strip())


# ---- CREATE header (rebuilt from the AST) ----

def _guard_create(node) -> None:
    for name, value in node.args.items():
        if value in (None, [], False):
            continue
        if name not in _CREATE_FN_OK:
            raise Unsupported(arg_phrase("CREATE FUNCTION", name))
    if not isinstance(node.this, exp.UserDefinedFunction):
        raise Unsupported("plpgsql: non-UDF signature")


def _header_lines(node, dialect: str, tag: str, before_body: str = "",
                  after_body: str = "") -> tuple[list[str], list[str]]:
    """The statement's lines before the body and the lines after it. Each of `RETURNS`,
    `LANGUAGE`, `STABLE` and the other properties stays on the side of the body where
    the author wrote it, and in the order they were written: `before_body` and
    `after_body` are the text on either side."""
    _guard_create(node)
    kind = node.args["kind"].upper()                     # FUNCTION | PROCEDURE
    head = "CREATE"
    if node.args.get("replace"):
        head += " OR REPLACE"
    head += f" {kind} " + render_expr(node.this, dialect)
    props = node.args.get("properties")
    returns = language = None
    returns_null = False                    # `RETURNS NULL ON NULL INPUT`, a second RETURNS
    # Properties that say how the function runs, not what it does to its
    # body: each on its own line, spelled as Postgres spells them (sqlglot
    # prints SECURITY DEFINER as `SQL SECURITY DEFINER`).
    behaviour = []
    for p in (props.expressions if props else []):
        if isinstance(p, exp.ReturnsProperty) and p.args.get("null"):
            returns_null = True
        elif isinstance(p, exp.ReturnsProperty):
            returns = p
        elif isinstance(p, exp.LanguageProperty):
            language = p
        elif isinstance(p, exp.StabilityProperty):          # STABLE / IMMUTABLE / VOLATILE
            behaviour.append(render_expr(p, dialect))
        elif isinstance(p, exp.SqlSecurityProperty):        # SECURITY DEFINER / INVOKER
            behaviour.append(f"SECURITY {str(p.this).upper()}")
        else:
            raise Unsupported(f"plpgsql: {property_phrase(p)}")
    if language is None:
        kind = InvalidInput if dialect in ("postgres", "redshift") else Unsupported
        raise kind("plpgsql: missing LANGUAGE")
    lang = body_language(node)
    if lang is None:
        raise Unsupported(f"plpgsql: language {_language_name(node)!r}")
    # `LANGUAGE 'plpgsql'` (quoted, legacy) and `LANGUAGE plpgsql` are the same
    # to Postgres, and this used to normalise the first into the second. That is
    # a respelling, which since 1.2 sqlalign does not do on the author's behalf
    # -- and once the census reached inside bodies it said so. sqlglot records
    # which was written (a Literal against a Var), so it is given back.
    quoted = isinstance(language.this, exp.Literal) and language.this.is_string
    written = _language_name(node)                       # the name keeps the case it was written in
    properties = [f"LANGUAGE '{written}'" if quoted else f"LANGUAGE {written}", *behaviour]
    if returns is not None:
        properties.append("RETURNS " + render_expr(returns.this, dialect))
    if returns_null:
        properties.append("RETURNS NULL ON NULL INPUT")
    before_words = _property_words(before_body, after_params=True)
    after_words = _property_words(after_body)
    found: list[tuple[int, int, str]] = []               # (side of the body, offset, property)
    for prop in properties:
        word = prop.split()[0].upper()
        null_form = prop.startswith("RETURNS NULL ON")
        for side, words in enumerate((before_words, after_words)):
            at = next((offset for i, (offset, w) in enumerate(words) if w.upper() == word
                       and (word != "RETURNS" or null_form == (
                           i + 1 < len(words) and words[i + 1][1].upper() == "NULL"))), None)
            if at is not None:
                found.append((side, at, prop))
                break
        else:
            raise Unsupported(f"plpgsql: where {word} is written")
    found.sort()
    return ([head, *(p for side, _, p in found if side == 0), "AS " + tag],
            [p for side, _, p in found if side == 1])


def _property_words(text: str, after_params: bool = False) -> list[tuple[int, str]]:
    """`(offset, word)` of each word of a header's text that is not inside parentheses,
    a string or a comment: the places a property can open. `after_params` leaves out
    the function's name and its parameter list, so a function or a parameter named
    like a property (`create function stable(language text)`) is not one."""
    blanked = _blank(text)
    words: list[tuple[int, str]] = []
    depth, opened = 0, False
    for m in re.finditer(r"[()]|[\w$]+", blanked):
        if m.group() == "(":
            depth += 1
            opened = True
        elif m.group() == ")":
            depth -= 1
        elif depth == 0 and (opened or not after_params):
            words.append((m.start(), m.group()))
    return words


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
        self.as_written: list[str] = []     # their text, which `identifier_case` leaves

    def keep(self, text: str) -> None:
        """Note a statement kept as written: the whole-procedure keyword pass
        must not re-case it."""
        self.kept.update(_BARE_WORD.findall(text))

    def keep_names(self, text: str, dialect: str, kind: str | None = None,
                   declared: bool = False) -> None:
        """Note the names in a clause the reader cases itself (a statement, a loop head,
        an IF condition, a declaration): the whole-procedure keyword pass must not
        lower them under `keyword_case = "lower"`. The words the clause's grammar
        gives as keywords stay out, so the pass still cases those; a clause that fits
        no grammar is kept whole."""
        if declared:
            spans = bodycase.declaration_spans(text, dialect)
        elif kind is None:
            spans = bodycase.statement_spans(text, dialect)
        else:
            spans = bodycase.condition_spans(text, kind, dialect)
        own = {start for start, _ in spans or ()}
        self.kept.update(m.group() for m in _BARE_WORD.finditer(_NOT_NAMES.sub(
            lambda m: " " * len(m.group()), text)) if m.start() not in own)


_NOT_NAMES = re.compile(r"'(?:[^']|'')*'|\"[^\"]*\"|--[^\n]*|/\*.*?\*/", re.S)


def _blank(text: str) -> str:
    """`text` with each string, quoted name and comment replaced by spaces of the same
    width, so an offset in the result is an offset in `text`."""
    return _NOT_NAMES.sub(lambda m: " " * len(m.group()), text)


def _first_word(clause: str) -> str:
    """The clause's leading word, lowercased: its first character when it does not
    open with a word (a comment), `""` for a blank clause."""
    text = clause.lstrip()
    word = _LEAD_WORD.match(text)
    return word.group().lower() if word else text[:1]


def is_engine_node(node, dialect: str) -> bool:
    """Whether `node` is a statement the engine lays out in a body. Redshift's `COPY` is one;
    Postgres's, with its `WITH (...)` options, is not (the engine respells the `WITH`)."""
    return isinstance(node, _ENGINE_TYPES) or (dialect == "redshift" and isinstance(node, exp.Copy))


def _engine_statement(code: str, dialect: str) -> bool:
    """Whether `code` is a statement the engine lays out as it does at top level."""
    try:
        node = sqlcache.parse_one(code, read=dialect)
    except sqlcache.PARSE_FAILURES:
        return False
    if isinstance(node, exp.Create) and str(node.args.get("kind") or "").upper() in (
            "FUNCTION", "PROCEDURE"):
        return False
    if any(sel.args.get("joins") and sel.args.get("from_") is None
           for sel in node.find_all(exp.Select)):
        return False          # `SELECT 1 INTO x, y`: sqlglot reads `y` as a join of no table
    return is_engine_node(node, dialect)


def _parser_crash(code: str, dialect: str) -> Exception | None:
    """sqlglot's parser crash on `code`, when it is not a builder's error: that leaves no
    grounds for reading the statement's words one by one."""
    try:
        sqlcache.parse_one(code, read=dialect)
    except sqlcache.ParserCrash as crash:
        return None if issubclass(crash.raised, sqlcache.BUILDER_CRASHES) else crash
    except sqlcache.PARSE_FAILURES:
        pass
    return None


def _redshift_copy(code: str, dialect: str) -> bool:
    """Whether `code` is a Redshift `COPY`, which the engine lays out only without a comment
    inside it (1.7 named it as a comment inside a statement, and still does)."""
    return dialect == "redshift" and _first_word(code) == "copy"


def _is_sql(raw: str, dialect: str) -> bool:
    try:
        node = sqlcache.parse_one(raw, read=dialect)
    except sqlcache.PARSE_FAILURES:
        return False
    return isinstance(node, _SQL_STMT_TYPES)


_EXISTS = re.compile(r"(NOT\s+)?EXISTS\s*\((\s*(?:SELECT|WITH)\b.*)\)", re.IGNORECASE | re.DOTALL)


def _balanced(text: str, dialect: str) -> bool:
    """Whether every bracket in `text` closes inside it, and none closes early."""
    try:
        tokens = sqlglot.Dialect.get_or_raise(dialect).tokenize(text)
    except sqlglot.errors.TokenError:
        return False
    depth = 0
    for token in tokens:
        depth += token.token_type is sqlglot.TokenType.L_PAREN
        depth -= token.token_type is sqlglot.TokenType.R_PAREN
        if depth < 0:
            return False
    return depth == 0


def _attempt(code: str, dialect: str, style, line: int):
    """One body statement through the pipeline a top-level statement goes
    through, checks included. The statement is its own source: a spelling is
    restored from the statement it was written in, and a `$$` body is one opaque
    token to the statement around it."""
    from sqlalign.formatter import attempt_statement  # lazy: breaks import cycle

    return attempt_statement(code, dialect, style, line)


def _render_declare(decls: list[str], dialect: str, fold, taken: frozenset[str],
                    step: str = "  ", rides: bool = False) -> str:
    """DECLARE alone, then each declaration on its own line, a step in, with its
    own-line comments above it. With `rides` (a flush body, 1.7's look) one
    declaration rides the DECLARE line (`DECLARE n INT;`)."""
    word = fold("DECLARE")
    if rides and len(decls) == 1 and not decls[0].lstrip().startswith("--"):
        return word + " " + _declare_entry(decls[0], dialect, fold, taken)
    # A comment leading a declaration (even the only one) cannot share the
    # DECLARE line, so a commented declaration takes the block form.
    entries = []
    for decl in decls:
        leading, decl = _own_line_comments(decl)
        entries += [*leading, *([_declare_entry(decl, dialect, fold, taken)] if decl else [])]
    return "\n".join([word, *(step + entry for entry in entries)])


def _declare_entry(decl: str, dialect: str, fold, taken: frozenset[str]) -> str:
    """`name type [:= value];` with its trailing comment, keywords cased, and a `/* */`
    written before the name on its row."""
    before, decl = _inline_comments(decl)
    parts = decl.split(None, 1)
    if len(parts) != 2:
        raise Unsupported("plpgsql DECLARE: unrecognized declaration")
    name, rest = parts
    # The comment comes off before casing, exactly as `_render_condition` does it.
    # Without this, the casing whitespace-tokenized the comment along with the
    # declaration -- `-- count from the source table` shipped as
    # `-- count FROM the source TABLE`, and `;` landed inside it.
    rest, comment = _split_comment(rest.strip())
    # The clause splitter keeps a trailing comment with the statement it follows,
    # so the terminator arrives here in the middle: `int; -- note`. It is dropped
    # and re-added after the code, which is where it belongs.
    rest = rest.rstrip().rstrip(";").rstrip()
    entry = f"{name} {rest}"
    cased = bodycase.folded(entry, bodycase.declaration_spans(entry, dialect, taken), fold)
    declared = f"{before}{_joined(cased)};"
    return f"{declared} {comment}" if comment else declared


_COMMENT_BEFORE_END = re.compile(r"\s*(/\*(?:(?!\*/)[^\n])*\*/)[ \t]*(?=end\b)", re.I)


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
    """The comments on the same line as the keyword just read, and what follows them.
    A `/* */` counts when only comments follow it on the line, `block` allowing it."""
    pattern = r"[ \t]*((?:/\*(?:(?!\*/)[^\n])*\*/[ \t]*)+(?:--[^\n]*)?|--[^\n]*)(?:\n|$)" if block \
        else r"[ \t]*(--[^\n]*)(?:\n|$)"
    found = re.match(pattern, rest)
    return (found.group(1).rstrip(), rest[found.end():]) if found else ("", rest)


def _inline_comments(text: str) -> tuple[str, str]:
    """The `/* */` comments `text` begins with, the space after them included, and the
    code that follows them on their row. A comment with another nested in it is not one."""
    found = re.match(r"(?:/\*(?:(?!\*/|/\*)[^\n])*\*/[ \t]*)+(?=[^\s])", text)
    return (found.group(), text[found.end():]) if found else ("", text)


def _after(comment: str) -> str:
    """A same-line comment, with the space that sets it off."""
    return " " + comment if comment else ""


def _named(label: str) -> str:
    """The name an `END` gives its block or loop, with the space that sets it off."""
    return " " + label if label else ""


class _Stmt:
    """One statement as the engine (or the casing) left it. `whole`: laid out by
    the engine, indented all through. `dedent`: in the author's layout, moved with
    the column its first line began at taken off the lines below it."""

    __slots__ = ("column", "comments", "mode", "tab", "text", "unit")

    def __init__(self, comments: list[str], text: str, mode: str, column: int = 0,
                 tab: int | None = 2, unit: int | None = None) -> None:
        self.comments, self.text, self.mode, self.column = comments, text, mode, column
        self.tab, self.unit = tab, unit

    def one_line(self) -> bool:
        return not self.comments and "\n" not in self.text

    def render(self, col: int) -> list[str]:
        return [whitespace(col, self.unit) + c for c in self.comments] + indented(
            self.text, col, "postgres", self.mode, self.column, self.tab, self.unit)


class _Arm:
    """`IF c THEN`, `ELSIF c THEN` or `ELSE`, with the statements under it.
    `lead` is the comments above the keyword, `trail` one after it, `before_then`
    the own-line comments between the condition and its `THEN`."""

    def __init__(self, word: str, cond: str, lead: list[str], trail: str, body: list,
                 before_then: list[str] | None = None) -> None:
        self.word, self.cond, self.lead, self.trail, self.body = word, cond, lead, trail, body
        self.before_then = before_then or []


class _If:
    """An `IF` and its arms. `written_on_one_line`: the author wrote the whole
    statement, `IF` through `END IF;`, on one line."""

    def __init__(self, arms: list[_Arm], other: _Arm | None, end_lead: list[str],
                 end_trail: str, written_on_one_line: bool = False) -> None:
        self.arms, self.other, self.end_lead, self.end_trail = arms, other, end_lead, end_trail
        self.written_on_one_line = written_on_one_line


class _Loop:
    """`FOR ... LOOP`, `WHILE c LOOP`, `FOREACH ... LOOP` or a bare `LOOP`, the
    statements under it and `END LOOP;`. `head` is the text before `LOOP`; of a
    `FOR v IN SELECT ...` that the engine laid out, `query` is the rows of the words and
    the query (`_Reader.placed_query`) and `head` the words before the query. `label` and
    `end_label` are the `<<name>>` before the loop and the name after its `END LOOP`, as
    written."""

    def __init__(self, head: str, lead: list[str], trail: str, body: list, end_lead: list[str],
                 end_trail: str, label: str = "", end_label: str = "",
                 query: list[str] | None = None, opener: str = "LOOP",
                 closer: str = "END LOOP") -> None:
        self.head, self.lead, self.trail, self.body = head, lead, trail, body
        self.end_lead, self.end_trail = end_lead, end_trail
        self.label, self.end_label, self.query = label, end_label, query
        self.opener, self.closer = opener, closer      # `DO` and `END FOR` in a scripting dialect


class _Case:
    """A `CASE` statement: its operand (empty for the searched form), its `WHEN` arms,
    the `ELSE` arm if there is one and the `END CASE;`."""

    def __init__(self, operand: str, arms: list[_Arm], other: _Arm | None, lead: list[str],
                 end_lead: list[str], end_trail: str) -> None:
        self.operand, self.arms, self.other, self.lead = operand, arms, other, lead
        self.end_lead, self.end_trail = end_lead, end_trail


class _Block:
    """`[DECLARE ...] BEGIN ... END;`. `lead_declare` and `lead_begin` are the
    comments above those two words."""

    def __init__(self) -> None:
        self.label = ""
        self.end_label = ""
        self.lead_declare: list[str] = []
        self.declare: str | None = None
        self.lead_begin: list[str] = []
        self.begin_trail = ""
        self.body: list = []
        self.handler_lead: list[str] = []
        self.handlers: list[_Arm] = []
        self.end_lead: list[str] = []
        self.end_trail = ""
        self.terminated = True     # the final `END` of a body may be written without its `;`


# The words that close or continue a construct. One that turns up where nothing is
# open is a body this reader does not understand, and declines it by name.
_CLOSERS = frozenset(("else", "elsif", "elseif", "end"))
# The words a loop opens with.
_LOOPS = frozenset(("for", "foreach", "while", "loop"))


# `exception := 1`: a variable, though the reader takes the word for the block's.
_CLOSER_VARIABLE = re.compile(r"(?<![\w.$])(?:exception|elsif|elseif)\s*(?::?=|[.\[])",
                              re.IGNORECASE)


# The fewest columns a statement is laid out in, however deep it sits: a narrower row is
# one token to a line.
_ROOM = 20


class _Reader:
    """A plpgsql body read and laid out statement by statement.

    The splitter cuts at `;`, so a control word arrives glued to the statement
    after it (`if x then delete from t`). Reading peels it off, puts the rest back
    and goes on, so the structure is `BEGIN`/`END`, `IF`/`ELSIF`/`ELSE`/`END IF`
    and every statement between, each one through the engine and its checks
    exactly as at top level (`sqlalign.formatter.attempt_statement`). A statement
    the engine cannot lay out stays as written, and is reported under its own
    name. A construct this reader does not know (a label before an `IF`, say) is not
    a statement that can be kept: it declines the body.
    """

    def __init__(self, pieces: list[tuple[str, int]], body: str, dialect: str, style,
                 report: BodyReport, line: int) -> None:
        self.p, self.i = [piece for piece, _ in pieces], 0
        self.src = list(self.p)                    # as cut, to find where a piece now begins
        self.start = [at for _, at in pieces]
        self.body = body
        self.dialect, self.style, self.report, self.line = dialect, style, report, line
        self.first_line = line                     # the body's own first row
        self.taken = bodycase.declared(body, dialect)   # variables: names, whatever they spell
        self.fold = str.lower if style is not None and style.keyword_case == "lower" else str.upper
        self.spaced = style.body_blank_lines > 0
        self.base = style.body_step                # where a top-level statement sits
        self.step = style.indent_width             # how far a nested block sits in
        self.then_inline = style.then_placement == "inline"
        self.col = self.base                       # where the statements being read sit
        self.top = True                            # the next block read is the body's own
        self.begins = 0                            # the column the statement being read began at
        # A body_indent that was set is 1.7's layout, where every statement kept the
        # whole width; only the default narrows a statement by the columns it sits in.
        self.flush = style.body_indent is not None
        self.unit = self.step if style.indent_style == "tabs" else None
        self.tab = style.body_tab                  # a leading tab on a kept line (None: kept)

    def style_at(self, col: int):
        """The style a statement is laid out under at column `col`. The engine lays it out
        as if at column 0, so its width is what the row has left there (a tab counts as
        `indent_width` columns), never less than `_ROOM`. A flush body (1.7) kept the whole
        width at every depth, and still does."""
        width = self.style.width
        if self.flush or width.width == width.OFF or not col:
            return self.style
        left = max(width.width - col, min(width.width, _ROOM))
        return dataclasses.replace(self.style, width=dataclasses.replace(width, width=left))

    @property
    def engine_style(self):
        """The style a statement is laid out under where it sits (`style_at`)."""
        return self.style_at(self.col)

    def ws(self, col: int) -> str:
        """The whitespace that puts a row `col` columns in: tabs under `indent_style`."""
        return whitespace(col, self.unit)

    # -- reading --

    def take(self) -> list[str]:
        """The own-line comments in front of the next clause."""
        self.i, comments = _take_comments(self.p, self.i)
        if self.i < len(self.p) and (shut := _COMMENT_BEFORE_END.match(self.p[self.i])):
            # `stmt; /* c */ END IF;`: the comment sits before the closer, so it is the
            # last line of the block, not a comment mid-statement that declines.
            comments.append(shut.group(1))
            self.p[self.i] = self.p[self.i][shut.end(1):].strip()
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

    def mark(self, i: int) -> None:
        """Point `line` at the row piece `i` begins on, so a warning about a
        statement names that statement's row and not the procedure's."""
        at = self.start[i] + len(self.src[i]) - len(self.p[i])
        self.line = self.first_line + self.body.count("\n", 0, at)

    def column(self, i: int) -> int:
        """The column piece `i` now begins at in the source, 0 when something
        else shares its line (the statement is then not at the margin)."""
        at = self.start[i] + len(self.src[i]) - len(self.p[i])
        line = self.body.rfind("\n", 0, at) + 1
        return at - line if not self.body[line:at].strip() else 0

    def within(self, col: int, stops: frozenset[str]) -> tuple[list, list[str]]:
        """`sequence`, with its statements at column `col`."""
        outer, self.col = self.col, col
        try:
            return self.sequence(stops)
        finally:
            self.col = outer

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
                raise self.unclosed(f"plpgsql: {word.upper()} without its block")
            if word == "repeat" and self.dialect in _DO_DIALECTS:
                raise Unsupported("scripting: REPEAT")
            label = self.label() if not self.flush and _LABEL.match(self.p[self.i]) else ""
            if label:
                word = self.word()
                if word not in _LOOPS and word not in ("begin", "declare"):
                    raise Unsupported("plpgsql: a label before something other than a block "
                                      "or a loop")
            if word == "if":
                nodes.append(self.read_if(comments))
            elif word == "case" and not self.flush:
                nodes.append(self.read_case(comments))
            elif word in _LOOPS:
                nodes.append(self.read_loop(comments, label))
            elif word == "begin" or (word == "declare" and self.dialect != "databricks"):
                nodes.append(self.read_block(comments, label))
            else:
                nodes.append(self.read_statement(comments))

    def unclosed(self, reason: str) -> Unsupported:
        """The decline for a block whose own words are missing: invalid SQL where this
        reader is sure of the grammar. It is not under a set `body_indent` (`CASE` and
        labels are not read), outside plpgsql (`BEGIN TRANSACTION` in a Snowflake or
        Databricks body), or beside a variable named as a closing word is."""
        certain = (not self.flush and self.dialect in ("postgres", "redshift")
                   and not _CLOSER_VARIABLE.search(self.body))
        return (InvalidInput if certain else Unsupported)(reason)

    def closer(self, shape: str) -> tuple[bool, str, str, bool]:
        """The clause that ends a construct, as `(whether it is `shape` (`end`, `end if`,
        `end loop`, `end case`), the name a block or a loop's end gives as written, the
        comment after it, whether it ends in `;`)`."""
        code, comment = _split_comment(self.p[self.i])
        self.i += 1
        words = code.rstrip().rstrip(";").split()
        size = len(shape.split())
        named = (not self.flush and shape in ("end", "end loop") and len(words) == size + 1
                 and words[size].lower() not in ("if", "loop", "case"))
        ok = " ".join(words[:size]).lower() == shape and len(words) in (size, size + named)
        return ok, words[size] if ok and named else "", comment or "", code.rstrip().endswith(";")

    def label(self) -> str:
        """`<<name>>` taken off the front of the clause as written; "" when the clause
        does not begin with one."""
        found = _LABEL.match(self.p[self.i])
        if found is None:
            return ""
        rest = self.p[self.i][found.end():]
        if not rest.strip() or _own_line_comments(rest.strip())[0] or rest.lstrip()[:2] in (
                "--", "/*"):
            raise Unsupported("plpgsql: a label with a comment after it")
        self.put(rest)
        self.report.keep(found.group())          # a name, whatever it spells like
        return found.group()

    def head(self, word: str) -> tuple[str, str, list[str]]:
        """Read `IF c THEN` or `ELSIF c THEN` off the front of the clause: the
        condition, a comment on the `THEN` line, and the own-line comments
        between the condition and `THEN`."""
        clause = self.p[self.i]
        self.mark(self.i)
        lead = _LEAD_WORD.match(clause)
        then = _then_at(clause, lead.end(), self.dialect)
        if then is None:
            raise self.unclosed(f"plpgsql {word.upper()}: no THEN")
        trail, rest = _peel_trail(clause[then + len("then"):])
        cond, before_then = _own_line_tail(clause[lead.end():then].rstrip(), self.dialect)
        self.put(rest)
        return self.read_condition(cond, "when" if word == "when" else "if"), trail, before_then

    def read_if(self, lead: list[str]) -> _If:
        word = "if"
        stops = frozenset(_CLOSERS)
        arms: list[_Arm] = []
        other = None
        opens = self.start[self.i] + len(self.src[self.i]) - len(self.p[self.i])
        while True:
            if word == "else":
                trail, rest = _peel_trail(self.p[self.i][len("else"):])
                self.put(rest)
                cond, before_then = "", []
            else:
                cond, trail, before_then = self.head(word)
            body, after = self.within(self.col + self.step, stops)
            arm = _Arm(word, cond, lead, trail, body, before_then)
            if word == "else":
                other = arm
            else:
                arms.append(arm)
            lead, word = after, self.word()
            if word == "end":
                closes = self.start[self.i] + len(self.src[self.i])
                found, _, trail, _ = self.closer("end if")
                if not found:
                    raise self.unclosed("plpgsql IF: no END IF")
                return _If(arms, other, lead, trail, "\n" not in self.body[opens:closes])
            if word not in ("elsif", "elseif", "else") or other is not None:
                raise self.unclosed("plpgsql IF: no END IF")

    def read_loop(self, lead: list[str], label: str = "") -> _Loop:
        """`FOR ... LOOP`, `WHILE c LOOP` and `FOREACH ... LOOP`: the header up to
        its `LOOP`, a comment on that row, the statements, and `END LOOP`."""
        clause = self.p[self.i]
        self.mark(self.i)
        word = _LEAD_WORD.match(clause)
        name = word.group().lower()
        opener = loop_word(name, self.dialect)
        if name == "loop":
            at = 0
        else:
            at = _then_at(clause, word.end(), self.dialect, opener)
            if at is None:
                raise self.unclosed(f"plpgsql {word.group().upper()}: no {opener}")
        head = clause[:at].strip()
        if head and _ends_in_line_comment(head, self.dialect):
            raise Unsupported(f"plpgsql loop: comment before {opener}")
        trail, rest = _peel_trail(clause[at + len(opener):])
        self.put(rest)
        pre, query = self.loop_query(head)
        self.read_condition(pre, "loop")
        body, end_lead = self.within(self.col + self.step, frozenset(("end",)))
        if self.word() != "end":
            raise self.unclosed("plpgsql loop: no END LOOP")
        closing = "end loop" if opener == "LOOP" else f"end {name}"
        found, end_label, end_trail, terminated = self.closer(closing)
        if not found or not terminated:
            raise Unsupported(f"plpgsql loop: {closing.upper()} form")
        self.report.keep(end_label)
        return _Loop(pre, lead, trail, body, end_lead, end_trail, label, end_label, query,
                     opener, closing.upper())

    def loop_query(self, head: str) -> tuple[str, list[str] | None]:
        """A `FOR v IN SELECT ...` head as the words before its query and the rows of both,
        the query as the engine lays it out (`placed_query`); the head as it was and no rows
        for any other head, and for one whose query the engine does not lay out."""
        at = None if self.flush else bodycase.loop_query(head, self.dialect)
        if at is None or scan_comments(head, scan_rules(self.dialect)):
            return head, None
        pre = head[:at].rstrip()
        placed = self.placed_query(self.condition(pre, "loop"), head[at:].strip() + ";")
        if placed is None:
            return head, None
        rows = placed[0]
        rows[-1] = rows[-1].removesuffix(";").rstrip()
        self.report.keep_names(head, self.dialect, "loop")
        return pre, rows

    def placed_query(self, lead: str, query: str) -> tuple[list[str], list[str]] | None:
        """`lead` (`FOR r IN`, `RETURN QUERY`) and the query after it as rows from the
        statement's column, and the row of a `;` that stands on its own. The query is a step
        under `lead`; under `body_query_placement = "inline"` it starts on the row of `lead`
        and hangs from there, where it has rows to hang and every one of them then ends
        inside the width; a query of one row stays under `lead`, so the default reads it back
        the same. None when the engine does not lay the query out."""
        from sqlalign.formatter import _hung  # lazy: breaks import cycle

        width = self.style.width
        inline = self.style.body_query_placement == "inline"
        for hang in (True, False) if inline else (False,):
            offset = display_width(lead) + 1 if hang else self.step
            result = _attempt(query, self.dialect, self.style_at(self.col + offset), self.line)
            if not self.laid_out(result):
                continue
            rows = result.text.strip().split("\n")
            ends = [rows.pop()] if rows[-1] == ";" else []        # `semicolon_placement`
            if hang:
                if len(rows) == 1:
                    continue
                rows = _hung(lead + " " + "\n".join(rows), offset, self.dialect,
                             self.style).split("\n")
                if width.width != width.OFF and any(
                        self.col + display_width(row.expandtabs(self.style.tab_width))
                        > width.width for row in rows):
                    continue
            else:
                rows = [lead, *indented("\n".join(rows), self.step, self.dialect, "whole", 0,
                                        self.tab, self.unit)]
            self.record(result)
            return rows, ends
        return None

    def read_case(self, lead: list[str]) -> _Case:
        """`CASE [operand] WHEN values THEN statements ... [ELSE statements] END CASE`."""
        clause = self.p[self.i]
        self.mark(self.i)
        first = _LEAD_WORD.match(clause)
        when = _then_at(clause, first.end(), self.dialect, "WHEN")
        if when is None:
            raise self.unclosed("plpgsql CASE: no WHEN")
        operand = clause[first.end():when].strip()
        if scan_comments(operand, scan_rules(self.dialect)):
            raise Unsupported("plpgsql CASE: comment in the operand")
        if re.search(r"\bcase\b", operand, re.IGNORECASE):
            raise Unsupported("plpgsql CASE: a CASE expression as the operand")
        self.put(clause[when:])
        arms: list[_Arm] = []
        other = None
        above, lead = lead, []                  # the comments above the CASE, not above a WHEN
        stops = frozenset(("when", "else", "end"))
        while self.word() == "when" and other is None:
            cond, trail, before_then = self.head("when")
            body, after = self.within(self.col + 2 * self.step, stops)
            arms.append(_Arm("when", cond, lead, trail, body, before_then))
            lead = after
            if self.word() == "else":
                trail, rest = _peel_trail(self.p[self.i][len("else"):])
                self.put(rest)
                body, after = self.within(self.col + 2 * self.step, stops)
                other = _Arm("else", "", lead, trail, body)
                lead = after
        if not arms or self.word() != "end":
            raise self.unclosed("plpgsql CASE: no END CASE")
        found, _, end_trail, terminated = self.closer("end case")
        if not found or not terminated:
            raise Unsupported("plpgsql CASE: END CASE form")
        return _Case(operand, arms, other, above, lead, end_trail)

    def read_block(self, lead: list[str], label: str = "") -> _Block:
        block = _Block()
        block.label = label
        block.lead_declare = lead
        if self.word() == "declare":
            first = self.i
            decls = [self.p[first][len("declare"):].strip()]
            self.p[first] = decls[0]            # `mark` then finds the declaration's own row
            self.i += 1
            # Past any comments glued to it: `-- setup` above BEGIN made the
            # BEGIN clause read as one more declaration.
            while (self.i < len(self.p)
                   and _first_word(_own_line_comments(self.p[self.i])[1]) != "begin"):
                decls.append(self.p[self.i].strip())
                self.i += 1
            for k, decl in enumerate(decls, first):
                # The names of a declaration (its variable, a type the author defined and
                # that type's modifiers) are not for the whole-procedure keyword pass.
                code = _inline_comments(_own_line_comments(decl)[1])[1]
                if code and len(code.split(None, 1)) == 2:
                    text = _split_comment(code)[0].rstrip().rstrip(";")
                    self.report.keep_names(text, self.dialect, declared=True)
                    if bodycase.unread_declaration(text, self.dialect, self.fold, self.taken):
                        self.mark(k)
                        self.name_unread(text, "declaration")
                        # `identifier_case` leaves it as written too.
                        self.report.as_written.append(text)
            block.declare = _render_declare(decls, self.dialect, self.fold, self.taken,
                                            self.ws(self.step), rides=self.base == 0)
            block.lead_begin = self.take()
        else:
            block.lead_declare, block.lead_begin = [], lead
        if self.word() != "begin":
            raise Unsupported("plpgsql: expected BEGIN")
        block.begin_trail, rest = _peel_trail(self.p[self.i][len("begin"):])
        self.put(rest)
        # The body's own block sits at column 0 with its statements `body_step` in; a
        # nested one sits where its statements are read, and its body a step further.
        top, self.top = self.top, False
        at = 0 if top else self.col
        block.body, block.end_lead = self.within(
            self.base if top else at + self.step, frozenset(("end", "exception")))
        if self.word() == "exception":
            self.read_handlers(block, at)
        if self.word() != "end":
            raise self.unclosed("plpgsql: expected END")
        found, block.end_label, block.end_trail, block.terminated = self.closer("end")
        if not found:
            raise Unsupported("plpgsql: expected END")
        self.report.keep(block.end_label)
        return block

    def read_handlers(self, block: _Block, at: int) -> None:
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
            body, after = self.within(at + 2 * self.step, stops)
            block.handlers.append(_Arm("when", cond, lead, trail, body, before_then))
            lead = after
        if not block.handlers:
            raise self.unclosed("plpgsql EXCEPTION: no WHEN")
        block.end_lead = lead

    def read_statement(self, comments: list[str]) -> _Stmt:
        piece = self.p[self.i]
        column = self.column(self.i)
        self.mark(self.i)
        self.i += 1
        self.begins = column
        text, mode = self.statement(piece, comments)
        return _Stmt(comments, text, mode, self.begins, self.tab, self.unit)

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
        from sqlalign.formatter import Decline

        if SKIP_RE.search(piece) or any(SKIP_RE.search(c) for c in comments):
            self.report.keep(piece)
            self.report.as_written.append(piece.strip())
            self.report.declines.append(Decline("skipped", "-- sqlalign: skip"))
            self.report.inner.append(None)
            return piece.strip(), "dedent"
        if self.drifts(piece):
            return self.unstable(piece)
        try:
            code, comment = _split_comment(piece)
        except Unsupported:
            return self.kept(piece)
        written_end = ";" if code.rstrip().endswith(";") else ""    # only a written `;` is kept
        code = code.rstrip().rstrip(";").rstrip()
        if not code:
            return ";" + (f" {comment}" if comment else ""), "first"
        if _engine_statement(code, self.dialect):
            result = _attempt(code + written_end, self.dialect, self.engine_style, self.line)
            self.record(result)
            text = result.text.strip()
            mode = "whole" if result.outcome == "formatted" else "dedent"
            if result.outcome is None:
                self.report.keep(text)
                self.report.as_written.append(text)
        elif (queried := self.query_statement(code, written_end)) is not None:
            text, mode = queried
        elif (crash := _parser_crash(code, self.dialect)) is not None:
            return self.crashed(piece.strip(), crash)
        else:
            unread = False
            if code.lower().startswith("get diagnostics"):
                text = _render_get_diagnostics(code, self.fold) + written_end
            else:
                unread = (bodycase.statement_spans(code, self.dialect) is None
                          and bodycase.must_name(code, self.dialect, self.fold, self.taken))
                if unread:
                    self.name_unread(code)
                    self.report.as_written.append(code)
                self.report.keep_names(code, self.dialect)
                text = (bodycase.recase_statement(code, self.dialect, self.fold, self.taken)
                        + written_end)
            self.report.inner.append(
                None if unread else "cased" if text != code + written_end else "unchanged")
            mode = "dedent"
        return (f"{text} {comment}" if comment else text), mode

    def drifts(self, piece: str) -> bool:
        """Whether the layout of `piece` would move again on the next run, asked only of a
        statement with an `OPERATOR(Name.+)` whose schema keyword casing would change: a row
        after a comment moves in by the body's indent each time."""
        from sqlalign import tokenguard  # lazy: breaks import cycle

        if not any(t.qualifier and t.prev is TokenType.L_PAREN
                   for t in tokenguard.recased_names(piece, self.dialect, self.fold)):
            return False
        first = _attempt(piece, self.dialect, self.engine_style, self.line)
        if first.outcome is None:
            return False
        text = first.text.strip()
        again = text.replace("\n", "\n" + " " * self.col)
        return _attempt(again, self.dialect, self.engine_style, self.line).text.strip() != text

    def unstable(self, piece: str) -> tuple[str, str]:
        """`piece` as written, its decline named."""
        from sqlalign.formatter import _declined, _name  # lazy: breaks import cycle

        code = piece.strip()
        self.record(_declined(code, _name(code), Unsupported("the layout is not stable"),
                              self.dialect, self.line, self.engine_style))
        self.report.keep(code)
        self.report.as_written.append(code)
        return code, "dedent"

    def query_statement(self, code: str, written_end: str) -> tuple[str, str] | None:
        """A statement the engine cannot read whole but whose query it lays out:
        `RETURN QUERY SELECT ...` as its words and the query (`placed_query`), and
        `SELECT ... INTO a, b FROM ...` with its targets (which sqlglot reads one at most) as
        written. None for any other statement and for one whose query the engine does not
        lay out."""
        if self.flush:
            return None
        if (at := bodycase.return_query(code, self.dialect)) is not None:
            placed = self.placed_query(self.fold("RETURN QUERY"), code[at:] + written_end)
            if placed is None:
                return None
            self.report.keep_names(code, self.dialect)
            return "\n".join([*placed[0], *placed[1]]), "whole"
        if (target := bodycase.into_target(code, self.dialect)) is None:
            return None
        start, end, strict = target
        written = _joined(code[start:end])
        stand_in = next((name for name in (letter * len(written) for letter in "qzxkjw")
                         if not re.search(rf"\b{name}\b", code, re.IGNORECASE)), None)
        stood = code[:start] + stand_in + code[end:] if stand_in else ""
        if not stood or not _engine_statement(stood, self.dialect):
            return None
        result = _attempt(stood + written_end, self.dialect, self.engine_style, self.line)
        if not self.laid_out(result) or result.text.count(stand_in) != 1:
            return None
        self.record(result)
        self.report.keep_names(code, self.dialect)
        if strict:
            written = self.fold("STRICT") + " " + written.split(None, 1)[1]
        return result.text.strip().replace(stand_in, written), "whole"

    def laid_out(self, result) -> bool:
        """Whether the engine laid a query out cleanly: nothing declined or warned."""
        return result.outcome == "formatted" and not result.warnings and not result.declines

    def name_unread(self, code: str, part: str | None = None) -> None:
        """A statement (or a `part`: a condition or a loop head) whose words the reader
        cannot place is written as it was, and that is said: a warning and a decline by
        name, not a silent pass."""
        from sqlalign.formatter import Decline, _name

        reason = (f"{part} in a body not read" if part
                  else bodycase.unread_reason(code, self.dialect))
        self.report.warnings.append(
            f"line {self.line}: unsupported construct ({reason}), passed through: {_name(code)}")
        self.report.declines.append(Decline("unsupported", reason))
        if part:
            self.report.inner.append(None)      # a statement of its own in `--report`

    def crashed(self, text: str, crash: Exception) -> tuple[str, str]:
        """A statement sqlglot's parser crashes on, left exactly as written and declined as
        the engine declines one."""
        from sqlalign.formatter import _declined, _name

        self.report.keep(text)
        self.record(_declined(text, _name(text), crash, self.dialect, self.line))
        return text, "dedent"

    def decline(self, text: str, reason: str) -> tuple[str, str]:
        """A statement this reader leaves exactly as written, under a name."""
        from sqlalign.formatter import Decline, _name

        self.report.keep(text)
        self.report.as_written.append(text)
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
        # A `; -- note` after the statement is the engine's to peel off, not part of it.
        head = split_trailing_comment(code, dialect=self.dialect)[0]
        if (_engine_statement(head.rstrip(";"), self.dialect)
                and not _redshift_copy(head, self.dialect)):
            # As if it began at the margin: the rows after a comment keep their distance from
            # its first row, and the body's indent is no part of that distance.
            result = _attempt(dedented(code, self.begins, self.dialect), self.dialect,
                              self.engine_style, self.line)
            self.record(result)
            if result.outcome is None:
                self.report.keep(code)
                self.report.as_written.append(code)
                return code, "dedent"
            self.begins = 0                 # its rows are at the margin now
            text = result.text.strip()
            if result.outcome != "formatted":
                return text, "dedent"
            # The comment may lead the statement now, and then the next run is not this one:
            # what follows the `;` goes where `statement` puts it.
            laid_out, comment = split_trailing_comment(text, dialect=self.dialect)
            return (f"{laid_out} {comment.strip()}" if comment.strip() else text), "whole"
        return self.decline(code, "comment inside a plpgsql statement")

    def read_condition(self, cond: str, kind: str) -> str:
        """`cond`, which the reader has just read, and said so when no grammar fits it. One
        with a comment in it is kept as written whole (`condition`), a layout and no decline."""
        try:
            code = _split_comment(cond.strip())[0]
        except Unsupported:
            return cond
        if (not _own_line_comments(cond.strip())[0]
                and bodycase.condition_spans(code, kind, self.dialect) is None
                and bodycase.needs_casing(code, self.dialect, self.fold, self.taken,
                                          statement=False)):
            self.name_unread(code, "loop head" if kind == "loop" else "condition")
            self.report.as_written.append(code)
        return cond

    def condition(self, cond: str, kind: str) -> str:
        """An IF condition, keywords cased. One with a comment inside it, or ahead
        of it, is kept as written, line breaks included, so no comment changes
        its row; a text that begins with a line break is joined to its keyword
        with no space. That is layout, not a decline: the rest of the IF is laid
        out as usual."""
        try:
            if _own_line_comments(cond.strip())[0]:
                raise Unsupported("comment ahead of a plpgsql condition")
            self.report.keep_names(cond, self.dialect, kind)
            return _render_condition(cond.strip(), kind, self.dialect, self.fold)
        except Unsupported:
            return re.sub(r"^[ \t]+", "", cond.rstrip())

    def exists_rows(self, word: str, cond: str, col: int) -> list[str] | None:
        """`word [NOT] EXISTS (SELECT ...)` with the subquery laid out under its
        own `SELECT`, when the row would pass the width: the rows, or None for
        any other condition or one that fits (which `condition` joins onto one
        row)."""
        found = _EXISTS.fullmatch(cond.strip())
        if (found is None or "--" in cond or "/*" in cond
                or col + len(word) + 1 + len(cond.strip()) <= self.style.width.limit(col)):
            return None
        negation = (self.fold("NOT") + " ") if found.group(1) else ""
        lead = f"{word} {negation}{self.fold('EXISTS')} ("
        inner = found.group(2).strip()
        if not _balanced(inner, self.dialect):
            return None
        style = dataclasses.replace(self.style, width=dataclasses.replace(
            self.style.width, width=max(self.style.width.width - col - len(lead), 1)))
        result = _attempt(inner + ";", self.dialect, style, self.line)
        if result.outcome != "formatted" or (
                norm_skeleton(result.text.strip().removesuffix(";")) != norm_skeleton(inner)):
            return None
        self.record(result)
        rows = result.text.strip().removesuffix(";").split("\n")
        pad = self.ws(col)
        deeper = pad + " " * len(lead)
        out = [pad + lead + rows[0], *(deeper + row for row in rows[1:])]
        out[-1] += ")"
        return out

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
        if isinstance(node, _Loop):
            return self.render_loop(node, col)
        if isinstance(node, _Case):
            return self.render_case(node, col)
        return self.render_block(node, col)

    def one_line_if(self, node: _If, col: int) -> str | None:
        """`IF c THEN stmt; END IF;` as one row, for an IF the author wrote on one
        line, with one arm and one single-line statement, when the row fits."""
        arm = node.arms[0]
        body = arm.body
        if (self.style.if_layout != "fit" or not node.written_on_one_line
                or len(node.arms) != 1 or node.other is not None
                or node.end_lead or arm.lead or arm.trail or arm.before_then
                or len(body) != 1 or not isinstance(body[0], _Stmt) or not body[0].one_line()):
            return None
        cond = self.condition(arm.cond, "if")
        if "\n" in cond or "--" in cond or "/*" in cond:
            return None
        row = (f"{self.fold(arm.word.upper())} {cond} {self.fold('THEN')} {body[0].text} "
               f"{self.fold('END IF')};{_after(node.end_trail)}")
        return row if col + len(row) <= self.style.width.limit(col) else None

    def render_if(self, node: _If, col: int) -> list[str]:
        pad = self.ws(col)
        if (row := self.one_line_if(node, col)) is not None:
            return [pad + row]
        lines: list[str] = []
        for arm in node.arms:
            lines += self.render_arm(arm, col)
        if node.other is not None:
            lines += self.render_else(node.other, col)
        lines += [pad + c for c in node.end_lead]
        lines.append(pad + self.fold("END IF") + ";" + _after(node.end_trail))
        return lines

    def render_arm(self, arm: _Arm, col: int) -> list[str]:
        """`IF c THEN`, `ELSIF c THEN` or `WHEN c THEN` at column `col`, with its statements
        under it."""
        pad = self.ws(col)
        lines = [pad + c for c in arm.lead]
        word = self.fold(arm.word.upper())
        then = self.fold("THEN")
        rows = self.exists_rows(word, arm.cond, col)
        if rows is None:
            cond = self.condition(arm.cond, arm.word)
            rows = self.wrapped(word, cond, col, then) or [pad + self.keyword_and(word, cond)]
        if self.then_inline:
            if arm.before_then or not self.fits_with(rows[-1], then, col):
                lines += [*rows, *[pad + c for c in arm.before_then], pad + then
                          + _after(arm.trail)]
            else:
                lines += [*rows[:-1], f"{rows[-1]} {then}{_after(arm.trail)}"]
            lines += self.nodes(arm.body, col + self.step)
        else:
            lines += rows
            lines += [pad + c for c in arm.before_then]
            lines += self.branch(then, arm, col + self.step)
        return lines

    def wrapped(self, word: str, cond: str, col: int, then: str) -> list[str] | None:
        """`word cond` as rows, broken before (or after, under `boolean_operator_position`)
        the operators that join the condition's top-level parts, each part under the first;
        None for a condition that fits the row, has no such operator or has a comment in it.
        A part too long for its row stays one row."""
        pad = self.ws(col)
        row = pad + word + " " + cond
        if (self.flush or "--" in cond or "/*" in cond or "\n" in cond or self.fits_with(
                row, then if self.then_inline else "", col)):
            return None
        starts = bodycase.operator_starts(cond, self.dialect)
        if not starts:
            return None
        parts = [cond[a:b].strip() for a, b in zip([0, *starts], [*starts, len(cond)],
                                                   strict=True)]
        under = self.ws(col) + " " * (len(word) + 1)
        if self.style.boolean_operator_position == "trailing":
            if any(len(part.split(None, 1)) < 2 for part in parts[1:]):
                return None                      # an operator with nothing after it
            operators = [part.split(None, 1)[0] for part in parts[1:]]
            parts = [parts[0], *[part.split(None, 1)[1] for part in parts[1:]]]
            rows = [f"{part} {op}" for part, op in zip(parts, [*operators, ""], strict=True)]
            rows[-1] = rows[-1].rstrip()
        else:
            rows = parts
        return [pad + word + " " + rows[0], *[under + r for r in rows[1:]]]

    def render_else(self, other: _Arm, col: int) -> list[str]:
        """`ELSE` at column `col`, with its statements under it."""
        pad = self.ws(col)
        lines = [pad + c for c in other.lead]
        if self.then_inline:
            return [*lines, pad + self.fold("ELSE") + _after(other.trail),
                    *self.nodes(other.body, col + self.step)]
        return lines + self.branch(self.fold("ELSE"), other, col + self.step)

    def render_case(self, node: _Case, col: int) -> list[str]:
        """`CASE [operand]`, each `WHEN` a step in with its statements a step further,
        `ELSE` as a `WHEN`, `END CASE;` under the `CASE`."""
        pad = self.ws(col)
        operand = self.condition(node.operand, "if") if node.operand else ""
        lines = [pad + c for c in node.lead]
        lines.append(pad + self.fold("CASE") + (" " + operand if operand else ""))
        for arm in node.arms:
            lines += self.render_arm(arm, col + self.step)
        if node.other is not None:
            lines += self.render_else(node.other, col + self.step)
        lines += [pad + c for c in node.end_lead]
        lines.append(pad + self.fold("END CASE") + ";" + _after(node.end_trail))
        return lines

    def fits_with(self, row: str, word: str, col: int) -> bool:
        """Whether `row` and ` word` after it stay inside the width, and the row does
        not end in a line comment that would swallow the word."""
        if _ends_in_line_comment(row, self.dialect):
            return False
        indent = len(row) - len(row.lstrip("\t"))
        columns = indent * (self.step if self.unit else 1) + len(row) - indent
        return columns + 1 + len(word) <= self.style.width.limit(col)

    def render_loop(self, node: _Loop, col: int) -> list[str]:
        """The header and its `LOOP` on one row, the statements two in, `END LOOP;`
        under the header."""
        pad = self.ws(col)
        head = self.condition(node.head, "loop") if node.head else ""
        loop = self.fold(node.opener) + _after(node.trail)
        lines = [pad + c for c in node.lead]
        if node.label:
            lines.append(pad + node.label)
        if node.query is None:
            lines.append(pad + (f"{head} {loop}" if head else loop))
        else:
            lines += [*(pad + row for row in node.query), pad + loop]
        lines += self.nodes(node.body, col + self.step)
        lines += [pad + c for c in node.end_lead]
        lines.append(pad + self.fold(node.closer) + _named(node.end_label) + ";"
                     + _after(node.end_trail))
        return lines

    def branch(self, label: str, arm: _Arm, col: int) -> list[str]:
        """`THEN stmt;` when the branch is one statement of one line (the layout
        the goldens fix), else the keyword alone with its statements under it."""
        pad = self.ws(col)
        body = arm.body
        if len(body) == 1 and isinstance(body[0], _Stmt) and body[0].one_line() and not arm.trail:
            return [f"{pad}{label} {body[0].text}"]
        return [pad + label + _after(arm.trail), *self.nodes(body, col + self.step)]

    def render_block(self, node: _Block, col: int) -> list[str]:
        pad = self.ws(col)
        lines = [pad + c for c in node.lead_declare]
        if node.declare is not None:
            lines += [pad + node.label] if node.label else []
            lines += indented(node.declare, col, self.dialect, "whole", 0, self.tab, self.unit)
        lines += [pad + c for c in node.lead_begin]
        if node.declare is None and node.label:
            lines.append(pad + node.label)
        lines.append(pad + self.fold("BEGIN") + _after(node.begin_trail))
        lines += self.nodes(node.body, col + self.step)
        lines += self.render_handlers(node, col)
        lines += [pad + c for c in node.end_lead]
        end = self.fold("END") + _named(node.end_label) + (";" if node.terminated else "")
        lines.append(pad + end + _after(node.end_trail))
        return lines

    def render_handlers(self, node: _Block, col: int) -> list[str]:
        """`EXCEPTION` at the column of its block, each `WHEN` two in, its
        statements two further."""
        if not node.handlers:
            return []
        pad = self.ws(col)
        arm_pad = self.ws(col + self.step)       # one run of whitespace: tabs, then spaces
        lines = [pad + c for c in node.handler_lead]
        lines.append(pad + self.fold("EXCEPTION"))
        for arm in node.handlers:
            lines += [arm_pad + c for c in arm.lead]
            cond = self.condition(arm.cond, "when")
            when = arm_pad + self.keyword_and(self.fold("WHEN"), cond)
            then = self.fold("THEN") + _after(arm.trail)
            if arm.before_then or _ends_in_line_comment(cond, self.dialect):
                # THEN cannot follow a line comment on its own row.
                lines += [when, *[arm_pad + c for c in arm.before_then],
                          self.ws(col + 2 * self.step) + then]
            else:
                lines.append(f"{when} {then}")
            lines += self.nodes(arm.body, col + 2 * self.step)
        return lines

    def elements(self) -> list[str]:
        """The top-level body: each element on its own, `body_blank_lines` between
        them, the statements `body_step` in from `BEGIN` and `END`."""
        lead = self.take()
        block = self.read_block(lead, self.label() if self.i < len(self.p) and not self.flush
                                else "")
        self.i, trailing = _take_comments(self.p, self.i)
        if self.i != len(self.p):
            raise Unsupported("plpgsql: statements after END")
        out: list[str] = []
        if block.declare is not None:
            out.append(_above([*block.lead_declare, *([block.label] if block.label else [])],
                              block.declare))
        begin = self.fold("BEGIN") + _after(block.begin_trail)
        shown = block.lead_begin + ([block.label] if block.label and block.declare is None else [])
        out.append(_above(shown, begin))
        out += ["\n".join(self.render(node, self.base)) for node in block.body]
        if block.handlers:
            out.append("\n".join(self.render_handlers(block, 0)))
        end = (self.fold("END") + _named(block.end_label) + (";" if block.terminated else "")
               + _after(block.end_trail))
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
            out.append("\n".join(self.render(self.read_statement(comments), self.base)))


def layout_body(body: str, dialect: str, style, language="plpgsql",
                report: BodyReport | None = None, line: int = 1) -> str:
    """Format a plpgsql body: the statements `body_step` in from `BEGIN` and `END`,
    `body_blank_lines` between the elements and after the `AS $$` line.

    The body has its own vertical rhythm, separate from the one BETWEEN
    statements: `blank_lines_between_statements` never reached in here, so this
    was a hardcoded single blank line whatever that was set to.
    """
    reader = _Reader(_body_pieces_at(body, dialect), body, dialect, style,
                     report or BodyReport(), line)
    separator = "\n" * (style.body_blank_lines + 1)
    return separator.join(reader.statements() if language == "sql" else reader.elements())


def format_create(stmt: str, node, dialect: str, style, line: int = 1):
    """Format a whole `CREATE FUNCTION/PROCEDURE … $$body$$;` statement,
    preserving any leading comment/whitespace prefix and trailing whitespace.
    Returns the text and the `BodyReport` of its statements."""
    prefix, rest = split_prefix(stmt)
    core_stmt = rest.rstrip()
    trailing_ws = rest[len(core_stmt):]
    parts = split_body(core_stmt, dialect)
    if parts is None:
        raise Unsupported("plpgsql: no dollar-quoted body")
    tag = DOLLAR_TAG.match(parts[2]).group(0)
    _, body_raw, tail = parts
    after_body = tail[len(tag):]
    rules = scan_rules(dialect)
    # The header is written from the house parse, as a table's columns are: it alone knows
    # that an extension's type (`geometry`) is a name, and how each type is spelt.
    house = sqlcache.parse_one(core_stmt, read=parse_dialect(dialect))
    if scan_comments(parts[0], rules) or scan_comments(after_body, rules):
        # A comment in the header comes back as written, marker and spacing included,
        # so the header is: its keywords cased, every other byte as it was.
        cased = sourcecase.recase(core_stmt, house, dialect, style.keyword_case)
        head = [cased[:len(parts[0])].rstrip()]
        closing = cased[len(cased) - len(tail):]
    else:
        head, after = _header_lines(house, dialect, tag, parts[0], after_body)
        # Under `semicolon_placement = "own_line"` the `;` of this multi-row statement has
        # a row of its own, as the statements of the body have.
        semicolon = ("\n;" if style.semicolon_placement == "own_line" else ";") \
            if ";" in _blank(after_body) else ""
        closing = "\n".join([tag, *after]) + semicolon
    report = BodyReport()
    # The row the body begins on, so a warning names a statement's own row.
    lead = len(stmt) - len(stmt.lstrip())
    body_line = line + stmt.count("\n", lead, len(prefix) + len(parts[0]))
    body = layout_body(body_raw, dialect, style, body_language(node) or "plpgsql", report,
                       body_line)
    gap = "\n" * (style.body_blank_lines + 1)
    core = f"{chr(10).join(head)}{gap}{body}\n{closing}"
    return prefix + core + trailing_ws, report
