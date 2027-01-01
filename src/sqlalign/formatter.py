"""The engine's front door: a file in, a `FormatResult` out, statement by statement, with
the safety checks (`sqlalign.equality`, `sqlalign.tokenguard`) and the declines."""

import dataclasses
import re
from collections.abc import Sequence
from functools import partial
from typing import NamedTuple

import sqlglot
from sqlglot import exp
from sqlglot.errors import TokenError

from sqlalign import (
    aliasguard,
    blanklines,
    block,
    breaks,
    carried,
    casetransfer,
    compiledsqlglot,
    deep,
    extrawords,
    identifiercase,
    keywordcase,
    lineendings,
    literalcase,
    offregions,
    plpgsql,
    plpgsqltext,
    scripting,
    sourcecase,
    spelling,
    sqlcache,
    sqlglotgaps,
    templating,
    tokenguard,
    tsqlbody,
    verbatim,
    verbatimcase,
    whitespace,
)
from sqlalign.align import apply_align_targets, display_width, render, tag_trailing_comments
from sqlalign.bodyindent import dedented, inside_lines, under
from sqlalign.casing import (
    house_trees,
    parse_dialect,
    render_style,
    reset_source,
    set_source,
)
from sqlalign.clausegaps import apply_clause_gaps
from sqlalign.commas import apply_comma_position
from sqlalign.equality import (
    CommentLoss,
    Rewrite,
    SafetyError,
    _clauses_ast_equal,
    _first_expression,
    _has_body,
    _raw_ast_equal,
    ast_equal,
    case_literal_prefixes,
    comment_loss,
    comments_equal,
    file_opaque_equal,
    restore_hex_literals,
    restore_national_prefixes,
    spelling_equal,
    trees_equal,
)
from sqlalign.ir import COMMENT_KIND, comment_seg
from sqlalign.layout import Unsupported, Verbatim, layout_statement, view_on_one_row
from sqlalign.layout import comments as _comments
from sqlalign.layout.conditions import (
    counting_tails,
    counting_terminator,
    lay_on_from_the_row,
    noting_openable,
)
from sqlalign.layout.wrap import wrap_overlong
from sqlalign.scan import (
    SKIP_RE,
    blanked,
    scan_comments,
    scan_rules,
    split_prefix,
    split_trailing_comment,
)
from sqlalign.splitter import (
    GO_SEPARATOR,
    may_cut_apart,
    script_statements,
)
from sqlalign.style import HOUSE, SUPPORTED_DIALECTS, Style

# `statements` is every top-level statement seen; `declines` is one Decline per
# statement passed through unformatted; `outcomes` is one of OUTCOMES for every
# other statement. All three carry defaults so the two-field construction used
# throughout still works.
BOM = "﻿"


class Decline(NamedTuple):
    """One statement passed through: what kind of refusal, and why."""

    kind: str
    reason: str


class FormatResult(NamedTuple):
    """The formatted text and what happened to each statement."""

    text: str
    warnings: Sequence[str]
    statements: int = 0
    declines: Sequence[Decline] = ()
    outcomes: Sequence[str] = ()
    kept: Sequence[str] = ()    # text left as written in an off region: its line endings stay

# What happened to a statement that was not declined. Only "formatted" means
# the layout ran: a statement that only changed case, or came out exactly as it
# went in, is not one sqlalign formatted, and counting it as one made `--report`
# claim more coverage than the tool has. "verbatim" is a statement sqlalign
# leaves as written on purpose: a command sqlglot cannot parse (`VACUUM`,
# `SET ROLE`), or a body the style opts out of.
OUTCOMES = ("formatted", "cased", "unchanged", "verbatim")

# A statement the layout gave up on, whose keywords alone were cased from its own
# source. It is a decline (a named reason and a warning), not an outcome: "cased"
# means the statement needed nothing but its case, and counting this one as handled
# claimed coverage the tool does not have. Only the `Attempt` carries it; the text
# is the cased source, as before.
ABANDONED = "abandoned"


def _outcome(stmt: str, formatted: str) -> str:
    """How `formatted` differs from `stmt`: not at all, in case only, or more."""
    if formatted == stmt:
        return "unchanged"
    if formatted.lower() == stmt.lower():
        return "cased"
    return "formatted"


def _laid_out(stmt: str, result) -> bool:
    """Whether the layout moved a line of `stmt`: more than its keyword case and
    the spaces between its words."""
    if result.outcome != "formatted":
        return False
    same_words = result.text.lower().split() == stmt.lower().split()
    return not same_words or result.text.strip().count("\n") != stmt.strip().count("\n")


def _name(stmt: str) -> str:
    """A statement as a warning names it: its first 40 characters on one line,
    so one warning is one line of stderr whatever the statement's layout."""
    return " ".join(stmt.split())[:40]


# A lone T-SQL batch separator, once the splitter has isolated it.
_GO_ONLY = re.compile(GO_SEPARATOR, re.IGNORECASE)


def _cased_go(separator: str, keyword_case: str) -> str:
    """A batch separator with its `GO` in the style's case: the word, and nothing else of
    the line, changes."""
    fold = {"preserve": str, "capitalize": str.capitalize,
            "upper": str.upper}.get(keyword_case, str.lower)
    return re.sub(r"[A-Za-z]+", lambda word: fold(word.group()), separator, count=1)


def _round_trips(sql: str, dialect: str) -> bool:
    """Whether sqlglot's own generator output re-parses to the same tree.

    When it does not, `ast_equal` can never pass for that statement no matter
    what sqlalign emits, so the decline is upstream rather than a renderer bug.
    """
    try:
        parsed = sqlcache.parse_one(sql, read=dialect)
        return trees_equal(sql, parsed.sql(dialect), dialect)
    except Exception:
        return True          # cannot tell; assume the fault is ours


def _overlaps(text: str, pos: int, stmt: str, lines: tuple[tuple[int, int], ...]) -> bool:
    """Whether `stmt`, sitting at `pos` in `text`, touches any of `lines`.

    Measured over the statement's content rather than the raw slice: a slice
    carries the blank lines that separated it from the one before, and counting
    those would make an empty line above a statement select it.
    """
    lead = len(stmt) - len(stmt.lstrip("\n"))
    body = stmt.strip("\n")
    if not body.strip():
        return False
    first = text.count("\n", 0, pos + lead) + 1
    last = first + body.count("\n")
    return any(start <= last and first <= end for start, end in lines)


def _cased_from_source(stmt: str, node, dialect: str, style, snippet: str) -> str:
    """The statement cased from its own source, or `Rewrite` if that is unsafe.

    Reached only when the render respelt something. The generator has already
    proved it cannot print this statement as written, so the choice is between
    passing it through untouched and formatting it the one way that cannot lose
    a spelling: from the source, changing nothing but keyword case.

    Every check the render had to pass is re-run here, because this output is
    not the one they were run against. A `Command` has no parse to tell grammar
    from content, so it is not eligible and falls straight through.
    """
    if _has_body(stmt, dialect) or not sourcecase.renders_from_source(node):
        # A body is excluded deliberately. Casing a whole procedure from source
        # would trade the layout of every clause in it for the one clause that
        # respelt, which is a worse outcome than passing it through.
        raise Rewrite(f"formatting respelled the statement near: {snippet}")
    # The house parse, which is what knows which calls are the author's own.
    house = _first_expression(sqlcache.parse(stmt, read=parse_dialect(dialect))) or node
    cased = sourcecase.recase(stmt, house, dialect, style.keyword_case)
    if (ast_equal(stmt, cased, dialect)
            and comments_equal(stmt, cased, dialect)
            and spelling_equal(stmt, cased, dialect)):
        return cased
    raise Rewrite(f"formatting respelled the statement near: {snippet}")


_SAME_ROW_NOTE = re.compile(r"[ \t]*((?:--|//)[^\n]*?)[ \t]*(\s*)", re.DOTALL)


def _same_row_note(suffix: str) -> tuple[str, str] | None:
    """`(comment, what follows it)` when `suffix`, the text after a statement's `;`, is a
    line comment on the same row as the `;`, else None."""
    found = _SAME_ROW_NOTE.fullmatch(suffix) if suffix else None
    return None if found is None else (found.group(1), found.group(2))


def _format_statement(stmt: str, dialect: str, style: Style) -> str:
    """Lay out one statement. Raises Unsupported for constructs we pass through.

    A WHERE's row does not count what follows it until a row passes the width: then the
    statement is laid out again with the tails counted (`conditions.counting_tails`), and
    keeps that layout when it is no wider. A statement that fits is never touched.
    """
    with noting_openable() as openable:
        text = _hung_or_from_the_row(stmt, dialect, style)
    width = style.width.width
    if not openable or width == style.width.OFF or _widest(text, style) <= width:
        return text
    with counting_tails():
        try:
            counted = _hung_or_from_the_row(stmt, dialect, style)
        except Unsupported:
            return text
    return counted if _widest(counted, style) <= _widest(text, style) else text


def _hung_or_from_the_row(stmt: str, dialect: str, style: Style) -> str:
    """One statement laid out with the conditions of its JOINs hung, or from the join row.

    A condition of a JOIN's ON hangs its long list or subquery from the condition
    (`conditions.on_condition`), judged by estimates. When that layout passes the width
    and prints a row wider than the same statement laid out from the join row, as it was
    before conditions hung, the statement keeps that layout: the hung one is never wider
    than the one it replaces.
    """
    text = _lay_out_statement(stmt, dialect, style)
    width = style.width.width
    if width == style.width.OFF or _widest(text, style) <= width:
        return text
    with lay_on_from_the_row():
        try:
            from_the_row = _lay_out_statement(stmt, dialect, style)
        except Unsupported:
            return text
    bound = max(width, _widest(from_the_row, style))
    return text if _widest(text, style) <= bound else from_the_row


def _widest(text: str, style: Style) -> int:
    """The width of `text`'s widest row, a tab counted as `style.indent_width` columns."""
    return max(len(row) for row in text.expandtabs(style.indent_width).split("\n"))


def _lay_out_statement(stmt: str, dialect: str, style: Style) -> str:
    """One layout of the statement `_format_statement` judges."""
    slash = scan_rules(dialect).slash_comment
    stmt_head, suffix = split_trailing_comment(stmt, dialect=dialect)
    prefix, body = split_prefix(stmt_head, slash=slash)
    # `parse_dialect` layers house parse-time overrides (e.g. DATE_TRUNC's
    # case-preserving unit: see casing.py) on top of the stock dialect; only
    # this one parse (which builds the tree layout_statement renders) uses it.
    node = _first_expression(sqlcache.parse(body, read=parse_dialect(dialect)))
    if node is None:
        return stmt

    # Comment pre-pass: recover each embedded comment's original
    # style+text from `body`, reattach it to the select-list item it authorially
    # leads/trails (annotating that item's `meta` for select.py to emit), and
    # strip every `node.comments` so render_expr can't re-emit sqlglot's
    # wrong-styled version. Declines (Unsupported) any comment position it does
    # not model -> whole-statement passthrough. A no-op when there are none.
    try:
        _comments.process(node, body, dialect)
    except Unsupported as exc:
        if exc.at is not None:
            # The line the decline names, counted from the statement's first.
            exc.at = stmt[len(stmt) - len(stmt.lstrip()):len(prefix) + exc.at].count("\n")
        raise

    # Layout handlers take the Width knob only; `align` is a pure emit-time
    # choice, so it is applied in render() and never threaded through handlers.
    # Comma position is relocated on the IR (each separator comma is its own
    # tagged Seg) after layout and before render, so alignment resolves against
    # the final segment text: see commas.py for why this is not a text pass.
    terminated = _code(body.rstrip(), dialect).endswith(";")
    lines = counting_terminator(
        partial(layout_statement, node, dialect, style.width), node,
        *_terminator_widths(terminated, suffix, style), style.width)
    if node.find(exp.Command) is None:
        # A statement sqlglot reads (even in part) as raw text has no tokens the
        # wrap can tell apart from its words: it keeps the row it was given.
        lines = wrap_overlong(lines, dialect, style.width, int(terminated))
    lines = apply_comma_position(lines, style.comma_position, style.leading_comma_space)
    lines = apply_clause_gaps(lines, style.blank_lines_between_clauses)
    terminator_placed = False
    if "trailing_comments" in style.align_targets and style.align:
        if (note := _same_row_note(suffix)) and lines and lines[-1].segs and (
                lines[-1].segs[-1].kind != COMMENT_KIND):
            # `...; -- note` is the last row's own comment, so it takes part in the column
            # with the rows above it. The first pass writes it there (the `;` before it),
            # so the second pass must read it the same way for the result to be stable.
            joined = comment_seg(note[0])
            lines[-1].segs.append(joined)
            terminator_placed = tag_trailing_comments(lines, terminated)
            if joined.scope is None:       # alone on its column: written as it was
                lines[-1].segs.pop()
            else:
                suffix = note[1]
        else:
            terminator_placed = tag_trailing_comments(lines, terminated)
    lines = apply_align_targets(lines, style.align_targets)
    core = render(lines, align=style.align,
                  width=style.width if style.align_within_width else None,
                  reserve=int(terminated and not terminator_placed),
                  tabs=style.indent_style == "tabs", max_gap=style.align_max_gap)
    if core.endswith("\n"):
        core = core[:-1]                       # render always appends one newline
    if node.find(exp.Command) is None:
        core = breaks.apply(body, core, dialect, style)
    if style.layout_style == "block":
        core = block.reflow(core, node, dialect, style)

    body_stripped = body.rstrip()
    trailing_ws = body[len(body_stripped):]
    ends_in_terminator = _code(body_stripped, dialect).endswith(";")
    terminator = ";" if ends_in_terminator and not terminator_placed else ""
    if terminator:
        # A `--` comment runs to end of line, so a terminator placed after one
        # is inside it and the statement is left unterminated.
        if _closing_comment_before_terminator(body_stripped, core, dialect):
            # `select a\n-- done\n;`: the comment was written before the `;`, so
            # the `;` stays after it, on a row of its own.
            return prefix + core + "\n" + terminator + trailing_ws + suffix
        if style.semicolon_placement == "own_line" and "\n" in core:
            return prefix + core + "\n" + terminator + trailing_ws + suffix
        cut = _terminator_column(core, dialect)
        return prefix + core[:cut] + terminator + core[cut:] + trailing_ws + suffix
    return prefix + core + terminator + trailing_ws + suffix


def _terminator_widths(terminated: bool, suffix: str, style: Style) -> tuple[int, int]:
    """The columns the statement's `;`, and a comment after it on that row, add to the last
    row of the layout; 0 with no `;`, or one that goes on a row of its own."""
    if not terminated or style.semicolon_placement == "own_line":
        return 0, 0
    return 1, len(suffix.split("\n", 1)[0].rstrip())


def _code(text: str, dialect: str) -> str:
    """`text` without its comments and the whitespace after its last token: what
    a terminator test asks, since a `;` inside a trailing comment is not one."""
    for c in reversed(scan_comments(text, scan_rules(dialect))):
        text = text[:c.start] + text[c.end:]
    return text.rstrip()


def _guard_parse(stmt: str, dialect: str, parsed):
    """The parse the token guard reads: the one the layout read, not the stock one.
    Where they differ (`date_trunc(Day, d)` is a call with a column in one, a unit in
    the other) the stock parse hides a name from it. A crash of that parse is raised, never
    answered with the stock trees, which would be a weaker guard."""
    if not isinstance(parse_dialect(dialect), str):
        try:
            return list(house_trees(stmt, dialect))
        except sqlcache.ParserCrash:
            raise
        except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
            pass
    return parsed


def named_case(stmt: str, formatted: str, dialect: str, style: Style, parsed,
               report=None) -> str:
    """`formatted` with its built-in function and type names in the case
    `Style.function_case` and `Style.type_case` ask for (`tokenguard.retarget`): the
    one place those two are set, so every path that writes a statement agrees. The
    result still has to pass the token guard, which holds those words to the same
    case, and the AST check."""
    if not style.retargets:
        return formatted
    cased = tokenguard.retarget(stmt, formatted, dialect, style,
                                _guard_parse(stmt, dialect, parsed))
    reference = _names_folded(stmt, stmt, dialect, style, parsed, report)
    if cased != formatted and not ast_equal(reference, cased, dialect):
        raise SafetyError(f"function or type case changed semantics near: {_name(stmt)}")
    return cased


def _header_names(parsed) -> frozenset[str]:
    """Every unquoted name the parse of a routine reads: its own and its parameters'."""
    return frozenset(ident.this for tree in parsed if tree is not None
                     for ident in tree.find_all(exp.Identifier)
                     if not ident.args.get("quoted") and isinstance(ident.this, str))


def _names_folded(stmt: str, text: str, dialect: str, style: Style, parsed,
                  report) -> str:
    """`text`, `stmt` laid out, with its names in `identifier_case`: the statement's own,
    and those of a `$$` body it laid out (`report`), but for the statements it kept."""
    text = identifiercase.apply(text, dialect, style.identifier_case)
    if report is None or style.identifier_case == "preserve":
        return text
    return tokenguard.fold_body_names(stmt, text, dialect, style.identifier_case,
                                      _header_names(parsed), report.as_written)


def _check_tokens(stmt: str, formatted: str, dialect: str, style: Style, parsed,
                  report=None) -> None:
    """Decline the statement when its tokens changed beyond the allowances."""
    parsed = _guard_parse(stmt, dialect, parsed)
    try:
        change = tokenguard.first_change(stmt, formatted, dialect, style, parsed,
                                         report.as_written if report else ())
    except TokenError:
        change = "output does not tokenize"
    if change:
        raise Unsupported(change)


def _closing_comment_before_terminator(source: str, core: str, dialect: str) -> bool:
    """Whether the statement's last comment came before its `;` in `source` and
    ends `core` on a row of its own."""
    rules = scan_rules(dialect)
    written = scan_comments(source, rules)
    laid = scan_comments(core, rules)
    if not written or not laid or source[written[-1].end:].strip() != ";":
        return False
    last = laid[-1]
    return last.end >= len(core.rstrip()) and core[:last.start].rstrip(" \t").endswith("\n")


def _terminator_column(core: str, dialect: str) -> int:
    """Where the statement terminator belongs in `core` -- the end, unless the
    text ends INSIDE a line comment, in which case just before it."""
    for c in scan_comments(core, scan_rules(dialect)):
        if c.style == "line" and c.end >= len(core):
            return len(core[:c.start].rstrip())
    return len(core)


def _body_is_multiline(piece: str, *, slash: bool = False) -> bool:
    """Whether a statement's own body spans more than one line, ignoring any
    leading blank/comment lines (a single-line statement with a leading `--`
    header, or a Snowflake `//` one, is still single-line) and inline trailing
    comments."""
    headers = ("--", "/*", "//") if slash else ("--", "/*")
    lines = piece.split("\n")
    i = 0
    while i < len(lines) and (not lines[i].strip() or lines[i].lstrip().startswith(headers)):
        i += 1
    return sum(1 for line in lines[i:] if line.strip()) > 1


class _Joined(str):
    """The joined file, and where the pieces the tool left as written sit in it
    (`whitespace.tidy`'s `locks`). A plain `str` where a caller replaced the join."""

    locks: tuple[tuple[int, int, str], ...] = ()


# `COPY ... FROM STDIN;` (matched on its code, comments and strings masked): what follows it, up
# to a `\.` line, is the table's data, where a blank row, a space and a `;` are data.
_COPY_STDIN = re.compile(r"\A\s*copy\b[^;]*\bfrom\s+stdin\b[^;]*;\s*\Z", re.IGNORECASE)
_COPY_END = re.compile(r"^\\\.[ \t]*$", re.MULTILINE)


def _is_copy_header(piece: str) -> bool:
    """Whether `piece` is a `COPY ... FROM STDIN;` statement, by its code alone."""
    return bool(_COPY_STDIN.search(blanked(piece, scan_rules("postgres"))))


_LEADING_GAP = re.compile(r"[ \t]*(?:\n[ \t]*)*")
_TRAILING_GAP = re.compile(r"(?:\n[ \t]*)+\Z")


def _cap_before_code(piece: str, most: int) -> str:
    """`piece` with the blank lines between its leading comment block and its code cut to
    `most` (the count the style forces between statements, which sqlfluff's LT15 holds a
    comment's own gap to)."""
    prefix, body = split_prefix(piece)
    run = re.search(r"\n(?:[ \t]*\n)+[ \t]*\Z", prefix)
    if run is None or run.group(0).count("\n") <= most + 1:
        return piece
    indent = run.group(0)[len(run.group(0).rstrip(" \t")):]
    return prefix[:run.start()] + "\n" * (most + 1) + indent + body


def _join_statements(entries, blanks=None):
    """Concatenate formatted statement pieces, normalizing the vertical gap
    between them. Inter-statement whitespace
    lives in each statement's own leading prefix (the splitter keeps the
    newline after a `;` with the *following* statement), so the gap before
    statement N is its leading run of newlines. Rule: put exactly one blank
    line between two statements when BOTH are multi-line (#11's INSERT +
    UPDATE), whether or not either was laid out (a gap of none and a gap of four
    are the same file to a formatter, so `--check` must not pass both); otherwise
    preserve the input's adjacency: a single-line
    statement beside anything stays adjacent (#23-#25's grouped utility
    statements, incl. a single-line index next to a wrapped one). `entries` is
    `(text, is_statement, is_multiline, laid_out, lock)`, where an `is_multiline` of
    None is a template that stands alone once the statement after it has its own row
    (`templating.stands_once_alone`): the gap above it is then that statement's, as
    it is on the next run, which reads the template as that statement's comment; trivia
    (comment-only/whitespace, `is_statement` False) neither carries spacing rules nor
    updates the previous-statement state. `lock` is None for a piece the tool laid out, `code` for a
    statement left as written and `all` for a piece it may not touch at all; the result
    remembers where those pieces sit (`_Joined`).

    A line that holds only blanks between two statements is a blank line like any
    other: the gap is its line breaks, whatever whitespace is on them.

    An explicit `Style.blank_lines_between_statements` (`blanks`) overrides that
    rule with a fixed count between EVERY pair, regardless of shape."""
    pieces = []
    locks = []
    prev_seen = False                              # a real statement has been emitted
    prev_ml = None                                 # multi-line-ness of the previous real statement
    last_is_stmt = False                           # the last piece emitted is a statement
    prev_laid = False                              # the previous real statement was laid out
    in_copy = False                                # between a COPY's header and its `\.` row
    for k, (text, is_stmt, is_ml, laid, lock) in enumerate(entries):
        if is_ml is None:
            after = entries[k + 1] if k + 1 < len(entries) else None
            # Only when the two part: on one row, one of them laid out (`same_line` below).
            is_ml = bool(after and after[1] and (laid or after[3])
                         and not after[0].lstrip(" \t").startswith("\n")) and after[2]
            next_ml = False                        # no blank row between it and that one
        else:
            next_ml = is_ml
        code = text                                # what may hold a COPY header
        if in_copy:
            # The data of a COPY is not a statement: not a space, a `;` or a blank row of
            # it is the tool's, up to the `\.` row.
            lock = "all"
            ends = list(_COPY_END.finditer(text))
            in_copy = not ends
            code = text[ends[-1].end():] if ends else ""
        elif is_stmt and prev_seen:
            gap = _LEADING_GAP.match(text).group(0)
            lead = gap.count("\n")
            # A T-SQL routine is cut after the indent of its row, which ends the statement
            # before: it goes, so the gap is the one the routine has at the margin.
            before = pieces[-1].rstrip(" \t")
            if last_is_stmt and lead == 0 and (laid or prev_laid) and before.endswith("\n"):
                pieces[-1] = before
            # The gap can sit on either side: a statement whose final line is
            # a trailing comment (`...; -- note`) ends with its own newline, and
            # the next one then starts with none. Counting only the next side
            # left such a pair without its blank line (#180). Only a statement's
            # own newline counts: a trivia piece (a `--lines` statement outside
            # the range) is emitted byte-identical, newline included.
            # Two statements written on one line (`select 1; select 2`) are a
            # gap of their own: each starts its own line, but only when one of
            # the two is laid out. Between statements the tool left as written
            # (verbatim, declined, skipped, case only) the text stays as written.
            same_line = (last_is_stmt and lead == 0 and not pieces[-1].endswith("\n")
                         and (laid or prev_laid))
            if lead > 0 or same_line or (last_is_stmt and pieces[-1].endswith("\n")):
                sep = ("\n" * (blanks + 1) if blanks is not None
                       else "\n\n" if prev_ml and is_ml
                       else "\n" if same_line else None)
                if sep is not None:
                    # `\n` ends the previous line; each further one is a blank line.
                    pieces[-1] = (_TRAILING_GAP.sub("", pieces[-1]) if not same_line
                                  else pieces[-1].rstrip(" \t"))
                    rest = text.lstrip(" \t") if same_line else text[len(gap.rstrip(" \t")):]
                    if blanks is not None:
                        rest = _cap_before_code(rest, blanks)
                    text = sep + rest
        if lock == "go" and pieces:
            # Blank lines before a batch separator are not a gap between statements: it
            # follows the row it ends, as when none were written.
            pieces[-1] = _TRAILING_GAP.sub("", pieces[-1]) + "\n"
        pieces.append(text)
        if lock is not None and lock != "go":
            locks.append((len(pieces) - 1, lock))
        if not in_copy and (is_stmt or code is not text) and lock != "go" and _is_copy_header(code):
            in_copy = True
        last_is_stmt = is_stmt
        if is_stmt:
            prev_ml, prev_seen, prev_laid = next_ml, True, laid
    joined = _Joined("".join(pieces))
    if locks:
        starts = [0]
        for piece in pieces:
            starts.append(starts[-1] + len(piece))
        joined.locks = tuple((starts[k], starts[k + 1], kind) for k, kind in locks)
    return joined


def _assemble(entries, dialect: str, style: Style, tags: frozenset[str]) -> str:
    """The file from its pieces: joined, then its whitespace settled (`whitespace.tidy`).
    `tags` are the placeholders of the file's template expressions."""
    joined = _join_statements(entries, style.blank_lines_between_statements)
    return whitespace.tidy(joined, dialect, style, getattr(joined, "locks", ()), tags)


def format_sql(text: str, dialect: str = "postgres", style: Style = HOUSE,
               lines: tuple[tuple[int, int], ...] | None = None,
               line_ending: str | None = None) -> FormatResult:
    """Format `text`. `style` carries every knob; it is also published as the
    ambient render style for the duration of the call so `render_expr` (called
    from ~57 handler sites) can read output-spelling knobs without every handler
    signature having to carry them.

    `lines` narrows the work to statements overlapping the given 1-based
    inclusive line ranges; everything else comes back byte-identical. Whole
    statements, because half a statement does not parse -- a range that starts
    mid-statement formats that statement entire.

    Line endings are the file's own (`line_ending` `auto`), or `lf` / `crlf`
    outside literals and comments: see `lineendings`. `line_ending` here wins over
    `style.line_ending`, as the command-line flag wins over the config file. Text
    with a lone CR comes back as it went in, with a warning.
    """
    if (why := compiledsqlglot.refusal()) is not None:
        raise RuntimeError(why)
    if line_ending is None:
        line_ending = style.line_ending
    if (why := identifiercase.refusal(style.identifier_case, dialect)) is not None:
        raise ValueError(why)
    if dialect not in SUPPORTED_DIALECTS:
        # Refuse rather than mis-format. The handlers emit keywords chosen for
        # the verified dialects, and the AST check cannot catch one that is
        # invalid for the target engine: see SUPPORTED_DIALECTS.
        raise ValueError(
            f"unsupported dialect {dialect!r}; sqlalign supports "
            f"{', '.join(sorted(SUPPORTED_DIALECTS))}")
    if offregions.file_skipped(text, dialect):
        # `-- sqlalign: skip-file`: the file as written, line endings and all.
        return FormatResult(text, [], 1, (Decline("skipped", "-- sqlalign: skip-file"),))
    if "\r" not in text and line_ending != "crlf":
        return _doubted(_format_lf(text, dialect, style, lines), text, dialect)
    source = lineendings.read(text, dialect, style.protect_templating)
    if source is None:
        return FormatResult(text, [lineendings.LONE_CR])
    result = _format_lf(source.text, dialect, style, lines)
    restored = source.restore(result.text, line_ending, result.kept)
    if not source.strings_kept(restored):
        return FormatResult(text, [lineendings.CHANGED_ENDING])
    result = result._replace(text=restored)
    return _doubted(result, source.text, dialect)


def _unsure(declines: Sequence[Decline]) -> tuple[Decline, ...]:
    """`declines` with none of them `invalid`, for input that was not certainly read."""
    return tuple(Decline("unsupported", d.reason) if d.kind == "invalid" else d
                 for d in declines)


def _doubted(result: FormatResult, text: str, dialect: str) -> FormatResult:
    """`result`, not calling anything invalid where a T-SQL body may have been cut."""
    invalid = any(d.kind == "invalid" for d in result.declines)    # the scan is not free
    if invalid and dialect == "tsql" and may_cut_apart(text):
        return result._replace(declines=_unsure(result.declines))
    return result


def _format_lf(text: str, dialect: str, style: Style,
               lines: tuple[tuple[int, int], ...] | None) -> FormatResult:
    """`format_sql` on text whose line breaks are all LF."""
    if text.startswith(BOM):
        # SSMS saves UTF-8 with a byte-order mark. Left in, it reaches the parser
        # as part of the first statement, which then fails to parse in every such
        # file. It is not SQL, so it is set aside and put back exactly as found.
        result = _format_lf(text[len(BOM):], dialect, style, lines)
        return result._replace(text=BOM + result.text)
    with render_style(style):
        if not style.protect_templating:
            return _format_all(text, dialect, style, lines)
        # Templated SQL (dbt/Jinja, `{name}`, sqlmesh `@macro`) does not parse. Mask
        # each expression with a same-WIDTH placeholder so every alignment column is
        # computed against the real width, format normally, then restore. The whole
        # pipeline: layout, alignment, and the AST safety check: runs on the masked
        # text, which is ordinary SQL; masking is a bijection over identical
        # character positions, so equality of the masked forms is equality of the
        # originals.
        result, replacements = _format_masked(text, dialect, style, lines, False)
        if not replacements:
            return result
        if _has_loop(replacements) and result.declines:
            # A `{% for %}` whose body is not SQL of its own (`{{ col }}` and the comma
            # an `{% if not loop.last %}` writes) cannot be laid out as part of the
            # statement; masked whole, as one name, it can. Used only where it
            # declines fewer statements.
            again, units = _format_masked(text, dialect, style, lines, True)
            if len(again.declines) < len(result.declines):
                result, replacements = again, units
        # Rebuilt for the unmasked text only; the counts ride through unchanged.
        # Dropping them blinded --report and --max-declines for every templated
        # file, which is most of a dbt project.
        # The warnings quote statements and tokens: they name the template, not
        # the placeholder that stood in for it.
        return FormatResult(templating.unmask(result.text, replacements),
                            [templating.unmask(w, replacements) for w in result.warnings],
                            result.statements,
                            # A template may write what reads as missing: not `invalid`.
                            _unsure(result.declines), result.outcomes,
                            tuple(templating.unmask(k, replacements) for k in result.kept))


def _format_masked(text: str, dialect: str, style: Style,
                   lines: tuple[tuple[int, int], ...] | None, units: bool,
                   stands: list[int] | None = None) -> tuple[FormatResult, dict[str, str]]:
    """`text` formatted with its template expressions masked (`templating.mask`),
    and what each placeholder stands for. The result is still masked. Masking
    replaces each expression with a placeholder of the same width, so character
    offsets are the same on both sides, and so are line numbers unless a template
    spans lines.

    A loop carried whole moves with the clause it was written under, and it is as
    wide as the text written back, not as the text read: where its rows move, the
    text with them moved is formatted again, and `stands` is the column each
    loop's rows were moved to.

    `stands` bounds the recursion: the second pass makes no third. Where it moves a
    loop again, it has measured the rows at the first pass's column and writes them
    at its own, which is stable: the next run's first pass rebuilds that same input."""
    unmaskable: list[int] = []
    blocks: list[str] = []
    columns: dict[str, int] = {}
    masked, replacements = templating.mask(text, dialect, unmaskable, blocks, units, columns)
    if not replacements and not unmaskable:
        return _format_all(text, dialect, style, lines), replacements
    with templating.tags_hidden(frozenset(blocks)), templating.masks_active(replacements):
        result = _format_all(masked, dialect, style, lines, tuple(unmaskable), text, replacements,
                             frozenset(blocks))
    moved: dict[str, str] = {}
    now: list[int] = []
    for placeholder, column in zip(columns, columns.values() if stands is None else stands,
                                   strict=True):
        at = result.text.find(placeholder)
        now.append(at - (result.text.rfind("\n", 0, at) + 1) if at >= 0 else column)
        shifted = templating.shifted(replacements[placeholder], now[-1] - column)
        if shifted != replacements[placeholder]:
            moved[placeholder] = shifted
    if moved and stands is None:
        settled = templating.unmask(masked, {**replacements, **moved})
        return _format_masked(settled, dialect, style, lines, units, now)
    replacements.update(moved)
    return result, replacements


def _has_loop(templates: dict[str, str]) -> bool:
    """Whether a `{% for %}` tag was masked."""
    return any(templating.block_kind(original) == "for" for original in templates.values())


class Attempt(NamedTuple):
    """What became of one statement: its output text, its outcome (one of
    OUTCOMES, or None when it was declined or skipped and the text is the
    source, or ABANDONED when the layout gave up and the text is the source with
    its keywords cased), whether it counts as a statement, whether its output still needs
    the file-level literal check, and the warnings and declines it raised."""

    text: str
    outcome: str | None
    is_statement: bool
    check: bool
    warnings: tuple[str, ...] = ()
    declines: tuple[Decline, ...] = ()
    inner: tuple[str | None, ...] = ()      # a procedure's body statements, by outcome


def _template_declined(stmt: str, line: int, reason: str, because: str) -> Attempt:
    return Attempt(stmt, None, True, False,
                   (f"line {line}: {because}, passed through: {_name(stmt)}",),
                   (Decline("unsupported", reason),))


def _held_to_templates(stmt: str, result: Attempt, line: int, dialect: str, style: Style,
                       templates: dict[str, str], blocks: frozenset[str],
                       original: str | None, done: frozenset[str] = frozenset(),
                       budget: list[int] | None = None,
                       strippers: frozenset[str] = frozenset()) -> Attempt:
    """`result`, the attempt on a masked statement, as it stands when the templates
    stay where they were; the statement passed through where one does not. A
    statement that did not format because its `{% if %}` branches are whole
    clauses is tried branch by branch (`templating.alternatives`)."""
    if result.outcome is None:
        return (_by_branches(stmt, result, line, dialect, style, templates, blocks, original,
                             done, [_BRANCH_ATTEMPTS] if budget is None else budget, strippers)
                if blocks else result)
    if result.text == stmt:
        return result
    if not _template_edges_kept(stmt, result.text, templates):
        # The safety checks compare the masked forms, so a placeholder standing
        # where text was glued to an operator is invisible to them. This one reads
        # the edges of every template instead.
        return _template_declined(stmt, line, "a template sits inside an operator",
                                  "a template sits inside an operator")
    if strippers and any(
            templating.strips_after_line_comment(text, strippers, templates, dialect)
            for text in (stmt, result.text)):
        return _template_declined(stmt, line, "a tag strips whitespace after a line comment",
                                  "a tag strips whitespace after a line comment")
    if blocks:
        moved = tokenguard.positions_change(stmt, result.text, blocks, dialect)
        if moved:
            return _template_declined(stmt, line, moved, moved)
        return result._replace(text=templating.align_closers(result.text, templates, blocks))
    return result


def _by_branches(stmt: str, declined: Attempt, line: int, dialect: str, style: Style,
                 templates: dict[str, str], blocks: frozenset[str], original: str | None,
                 done: frozenset[str], budget: list[int],
                 strippers: frozenset[str] = frozenset()) -> Attempt:
    """`stmt`, which did not format whole, laid out one `{% if %}` branch at a time:
    each variant is an ordinary statement, formatted and checked as one, and
    their branches are put together between the tags. `declined` when any
    variant is not, or the whole does not hold to its tags. Chains multiply (two of
    eight branches are sixty-four variants), so the attempts of the whole search
    share one `budget`, and a statement that would spend more is `declined`."""
    found = templating.alternatives(stmt, templates, blocks, done)
    if found is None:
        return declined
    attempts = []
    for variant in found.variants:
        if budget[0] <= 0:
            return declined
        budget[0] -= 1
        got = attempt_statement(variant, dialect, style, line)
        attempts.append(_held_to_templates(variant, got, line, dialect, style, templates, blocks,
                                           None, done | {found.opener}, budget, strippers))
        if attempts[-1].outcome is None:
            return declined
    merged = templating.merge(found, [a.text for a in attempts])
    if merged is None:
        return declined
    whole = Attempt(merged, attempts[0].outcome, True, True,
                    tuple(w for a in attempts for w in a.warnings),
                    tuple(d for a in attempts for d in a.declines))
    held = _held_to_templates(stmt, whole, line, dialect, style, templates, blocks, original, done,
                              strippers=strippers)
    return held if held.outcome is not None else declined


# Variants one statement's `{% if %}` chains may cost, in all.
_BRANCH_ATTEMPTS = 24


def _sqlglot_crash(exc: BaseException) -> type | None:
    """The class of the error sqlglot crashed with, when `exc` is such a crash: of its
    parser, or a builder's error from anywhere else in it (its generator)."""
    if isinstance(exc, sqlcache.ParserCrash):
        return exc.raised
    if isinstance(exc, sqlcache.BUILDER_CRASHES) and sqlcache.raised_by_sqlglot(exc):
        return type(exc)
    return None


def _ran_out_of_frames(exc: BaseException) -> bool:
    """Whether `exc` is Python's recursion limit, which newer sqlglot reports as
    a `ParseError` with the `RecursionError` as its cause."""
    return isinstance(exc, RecursionError) or isinstance(exc.__cause__, RecursionError)


def _kept_as_written(stmt: str, prefix: str, rest: str, style: Style, dialect: str) -> Attempt:
    """A statement left as written by decision, its own words in `keyword_case`
    (`sqlalign.verbatimcase`): nothing else of it changes. Like every other output it
    passes the token guard, and one it refuses comes back as written."""
    cased = verbatimcase.recase(rest, style.keyword_case, dialect)
    if verbatimcase.spans(rest, dialect):     # a statement cased whole takes the prefixes too
        cased = case_literal_prefixes(cased, style.keyword_case, dialect)
    kept = _guarded_case(stmt, prefix + cased, style, dialect)
    if kept.text != stmt and verbatim.outcome(rest, dialect) == "cased":
        return kept._replace(outcome="cased")
    return kept


def _with_prefixes(stmt: str, result: Attempt, style: Style, dialect: str) -> Attempt:
    """`result` with the letter before every literal's quote in the style's case, in the
    statements the engine laid out or cased (a `$$` body and a T-SQL routine's body
    included): the result as it was when the checks refuse the change."""
    if result.outcome not in ("formatted", "cased", "unchanged") or not result.is_statement:
        return result
    try:
        text = restore_national_prefixes(
            stmt, case_literal_prefixes(result.text, style.keyword_case, dialect), dialect)
    except TokenError:
        return result
    if text == result.text:
        return result
    try:
        trees = sqlcache.parse(result.text, read=parse_dialect(dialect))
    except sqlcache.PARSE_FAILURES:
        trees = None        # a block with a statement sqlglot cannot read: the token guard alone
    try:
        # The letters are the only thing that moved since `result`, which the checks
        # have passed against `stmt`: the guard compares that pair, so a statement
        # whose body the whole-statement parse cannot see (a T-SQL `IF ... BEGIN`
        # holding an unparsed `ALTER DATABASE`) does not refuse the prefix because the
        # words around it were already recased.
        _check_tokens(result.text, text, dialect, style, trees or [])
        if not comments_equal(result.text, text, dialect) or (
                trees is not None and not ast_equal(result.text, text, dialect)):
            return result
    except (Unsupported, *sqlcache.PARSE_FAILURES):
        return result
    return result._replace(text=text)


def _with_words(stmt: str, result: Attempt, style: Style, dialect: str) -> Attempt:
    """`result` with the words that have a setting of their own in their case
    (`literal_case`, `extra_keywords`, `extra_functions`), in the statements the engine
    laid out or cased; a body statement left as written keeps its own."""
    literals = style.literal_case != "follow"
    extras = bool(style.extra_keywords or style.extra_functions)
    if not (literals or extras) or not result.is_statement or result.outcome is None \
            or (result.outcome == "verbatim" and result.text == stmt):
        return result
    bodies = (style.format_dollar_bodies or dialect == "databricks") and (
        style.format_script_bodies or _sql_body_routine(stmt, dialect))
    text = result.text
    if literals:
        text = literalcase.apply(stmt, text, dialect, style.literal_case, bodies,
                                 _left_spans(text, dialect))
    if extras:
        text = extrawords.apply(text, dialect, style, bodies, _left_spans(text, dialect))
    if text == result.text or not _guarded(stmt, result.text, text, style, dialect):
        return result
    rows = tsqlbody.body_rows()
    rows[:] = _rows_in(rows, result.text, text)
    outcome = _outcome(stmt, text) if result.outcome in ("unchanged", "cased") else result.outcome
    return result._replace(text=text, outcome=outcome)


def _guarded(stmt: str, laid: str, cased: str, style: Style, dialect: str) -> bool:
    """Whether the token guard accepts `cased`, the words of `laid` recased, as it accepted
    `laid`: against the input, or against `laid` for a statement the guard judges only while
    laying it out (a routine or a block). Where the parse crashes (a T-SQL function whose
    body opens with `IF`, never parsed whole when laid out), the token guard judges alone:
    with no trees it lets through only the words a setting names."""
    def passes(before: str, after: str) -> bool:
        try:
            parsed = sqlcache.parse(before, read=dialect)
        except sqlcache.PARSE_FAILURES:
            parsed = []
        try:
            _check_tokens(before, after, dialect, style, parsed)
        except sqlcache.ParserCrash:
            return tokenguard.first_change(before, after, dialect, style, []) is None
        except Unsupported:
            return False
        return True

    return passes(stmt if passes(stmt, laid) else laid, cased)


def _declined_spans(text: str) -> list[tuple[int, int]]:
    """Where in `text` the T-SQL body statements that declined stand."""
    spans, cursor = [], 0
    folded = text.casefold()
    for first, last in tsqlbody.declined_rows():
        a = folded.find(first.casefold(), cursor)
        b = folded.find(last.casefold(), a) if a >= 0 else -1
        if b < 0:
            continue
        cursor = b + len(last)
        spans.append((a, cursor))
    return spans


def _left_spans(text: str, dialect: str) -> list[tuple[int, int]]:
    """Where in `text` the body statements left as written stand: the T-SQL ones that
    declined, and those under `-- sqlalign: skip`."""
    skipped = (tsqlbody.kept_spans(text) if dialect == "tsql"
               else tokenguard.skipped_spans(text, dialect))
    return _declined_spans(text) + skipped


def _sql_body_routine(stmt: str, dialect: str) -> bool:
    """Whether `stmt` is a routine whose `$$` body is SQL the engine reads."""
    try:
        node = _first_expression(sqlcache.parse(stmt, read=dialect))
    except sqlcache.PARSE_FAILURES:
        return False
    return (node is not None and plpgsqltext.is_dollar_create(node, dialect)
            and plpgsql.split_body(stmt, dialect) is not None)


def _guarded_case(stmt: str, text: str, style: Style, dialect: str) -> Attempt:
    """`text`, `stmt` with its own words recased, as a kept statement: `stmt` itself
    when the token guard refuses it or more than case moved."""
    if text != stmt:
        try:
            parsed = sqlcache.parse(stmt, read=dialect)
        except sqlcache.PARSE_FAILURES:
            parsed = []
        try:
            _check_tokens(stmt, text, dialect, style, parsed)
        except Unsupported:
            return Attempt(stmt, "verbatim", True, False)
        if text.casefold() != stmt.casefold():
            return Attempt(stmt, "verbatim", True, False)
    return Attempt(text, "verbatim", True, False)


# What sqlcmd (`$(cond)`) and psql (`:cond`, `$1`) replace with text before the server
# reads the statement.
_PSQL_VARIABLE = re.compile(r"""\$\d|(?<!:):(?=[A-Za-z_'"{])""")
_CLIENT_VARIABLES = {"tsql": re.compile(r"\$\("), "postgres": _PSQL_VARIABLE,
                     "redshift": _PSQL_VARIABLE}


def _declined(stmt: str, snippet: str, exc: Exception, dialect: str, line: int,
              style: Style | None = None) -> Attempt:
    """The attempt for a statement whose formatting raised `exc`: the statement
    as written, and the reason named, with the line the statement starts on.
    Verbatim by decision is not a decline."""
    if _ran_out_of_frames(exc):
        raise RecursionError from exc          # `attempt_statement` retries it deeper
    if isinstance(exc, Verbatim):
        # A command left as written by decision (`VACUUM`, `SET ROLE`,
        # `CALL`): not a gap to warn about, count against --max-declines
        # or ask an issue for.
        if style is None:
            return Attempt(stmt, "verbatim", True, False)
        prefix, rest = split_prefix(stmt)
        return _kept_as_written(stmt, prefix, rest, style, dialect)
    if isinstance(exc, Unsupported):
        # The reason rides in the message so `--report` can name the
        # construct, not just count the declines.
        named = "" if exc.at is None else f"; comment on line {line + exc.at}"
        declines = (Decline(exc.kind, str(exc)),)
        # A client variable can write what reads as missing.
        client = _CLIENT_VARIABLES.get(dialect)
        if client and client.search(stmt):
            declines = _unsure(declines)
        return Attempt(stmt, None, True, False,
                       (f"line {line}: unsupported construct ({exc}{named}), passed through: "
                        f"{snippet}",),
                       declines)
    if isinstance(exc, SafetyError):
        # If sqlglot cannot round-trip the input through its own
        # generator, no formatter could satisfy the check and the fault
        # is upstream: report it as such rather than as a semantic
        # change, which means sqlalign's renderer is wrong.
        # A procedure is not parsed whole, so the round trip says nothing about it.
        whole_procedure = dialect == "tsql" and (
            tsqlbody.is_procedure(stmt) or tsqlbody.is_function(stmt)
            or tsqlbody.is_trigger(stmt) or tsqlbody.is_block(stmt))
        if not whole_procedure and not _round_trips(stmt, dialect):
            return Attempt(stmt, None, True, False,
                           (f"line {line}: sqlglot cannot round-trip this statement, "
                            f"passed through unformatted: {snippet}",),
                           (Decline("upstream", "sqlglot round-trip is unstable"),))
        if isinstance(exc, Rewrite):
            warning = (f"line {line}: formatting would respell this statement, passed "
                       f"through unformatted: {snippet}")
            decline = Decline("safety", "output would respell the statement")
        elif isinstance(exc, CommentLoss):
            warning = (f"line {line}: formatting would change a comment{exc.where}, passed "
                       f"through unformatted: {snippet}")
            decline = Decline("safety", f"output would change a comment{exc.where}")
        else:
            warning = (f"line {line}: formatting would change semantics (a sqlalign bug, "
                       f"please report), passed through unformatted: {snippet}")
            decline = Decline("safety", "output would differ semantically")
        return Attempt(stmt, None, True, False, (warning,), (decline,))
    if (crash := _sqlglot_crash(exc)) is not None:
        # sqlglot crashed instead of saying it cannot read the statement: not ours, and
        # no verdict on the SQL. Its builder for a call it knows (`map(a)`,
        # `hashbytes(a)`) fails on the arguments with one of `BUILDER_CRASHES`.
        if issubclass(crash, sqlcache.BUILDER_CRASHES):
            said, reason = ("sqlglot cannot read this call's arguments",
                            "sqlglot cannot read a call's arguments")
        else:
            said = reason = "sqlglot's parser failed on this statement"
        return Attempt(stmt, None, True, False,
                       (f"line {line}: unsupported construct ({said}: {crash.__name__}), "
                        f"passed through: {snippet}",),
                       (Decline("upstream", reason),))
    # a real bug: surface it, but keep formatting the file
    return Attempt(stmt, None, True, False,
                   (f"line {line}: internal formatter error, passed through (please "
                    f"report): {type(exc).__name__}: {exc}",),
                   (Decline("error", type(exc).__name__),))


# What T-SQL looks like to another dialect's parser: a bracketed name, `TOP n`,
# or a `GO` line. Looked for outside strings and comments only.
_TSQL_SIGNS = re.compile(
    r"\[[A-Za-z_][\w ]*\]|\bselect\s+(?:distinct\s+)?top\s+[\d(]"
    r"|^[ \t]*" + GO_SEPARATOR + r"(?=\r?$)",
    re.IGNORECASE | re.MULTILINE)
_NOT_CODE = re.compile(r"'(?:[^']|'')*'|--[^\n]*|/\*.*?\*/", re.DOTALL)
# A word after which `[x]` is a name, not a subscript of what came before.
_BEFORE_A_NAME = frozenset({
    "select", "distinct", "from", "join", "into", "update", "table", "exec", "execute", "on",
    "and", "or", "where", "by", "as", "set", "with", "insert", "delete", "then", "else", "when",
    "case", "union", "all", "having", "exists", "in", "not", "is", "top", "view", "procedure",
    "proc", "function", "index", "values"})
_LAST_WORD = re.compile(r"(\w+)\s*$")


def _looks_like_tsql(stmt: str) -> bool:
    """Whether `stmt` uses what only T-SQL spells: `[name]` (not `arr[i]` or `arr [i]`,
    a subscript of what precedes it), `TOP n` or a `GO` line, outside any string."""
    code = _NOT_CODE.sub(lambda m: re.sub(r"[^\n]", " ", m.group()), stmt)
    for m in _TSQL_SIGNS.finditer(code):
        if m.group()[0] != "[":
            return True
        before = code[:m.start()].rstrip()
        word = _LAST_WORD.search(before)
        if before and before[-1] in "])\"":
            continue                                    # a subscript of what precedes it
        if word is None or word.group(1).lower() in _BEFORE_A_NAME:
            return True
    return False


def _parse_failure(stmt: str, original: str, exc: Exception, dialect: str, line: int,
                   snippet: str) -> str:
    """The warning for a statement sqlglot could not parse: where it failed, and the
    token it failed on, which is not where the statement starts. `stmt` is what
    sqlglot read and `original` what was written (they differ by the masked
    templates, which may span lines). Under the default dialect, T-SQL's own
    spellings add a pointer to `--dialect tsql`."""
    errors = getattr(exc, "errors", None) or [{}]
    at, token = errors[0].get("line"), errors[0].get("highlight")
    if at:
        # sqlglot counts from the statement's own first line, blank ones included.
        reached = len("".join(stmt.splitlines(keepends=True)[:at - 1]))
        line += original[:reached].count("\n") - original[:len(original) - len(original.lstrip())
                                                         ].count("\n")
    near = f" near {token.strip()!r}" if token and token.strip() else ""
    hint = (", which looks like T-SQL: try --dialect tsql"
            if dialect == "postgres" and _looks_like_tsql(original) else "")
    gap = sqlglotgaps.gap_name(original, dialect)
    named = f" (valid T-SQL: sqlglot cannot parse {gap})" if gap else ""
    return f"line {line}: parse error{near}{named}{hint}, passed through: {snippet}"


# Characters an operator is made of: next to a template that starts or ends with one,
# they are one token (`<@b` is "contained by"), and a space between them changes it.
_GLUING = frozenset("<>=~!#%^&|+-*/?@")


def _template_edges_kept(masked: str, formatted: str, templates: dict[str, str]) -> bool:
    """Whether every template in `formatted` touches an operator character exactly
    where it did in `masked`, where its own first or last character is one."""
    pattern = re.compile("|".join(re.escape(p) for p in sorted(templates, key=len, reverse=True)))

    def edges(text: str) -> list[tuple[str, bool, bool]]:
        found = []
        for m in pattern.finditer(text):
            original = templates[m.group()]
            before = text[m.start() - 1] if m.start() else ""
            after = text[m.end()] if m.end() < len(text) else ""
            found.append((m.group(), original[0] in _GLUING and before in _GLUING,
                          original[-1] in _GLUING and after in _GLUING))
        return found

    return edges(masked) == edges(formatted)


def _out_of_stack(result: Attempt) -> bool:
    return any(d.kind == "error" and d.reason == "RecursionError" for d in result.declines)


def attempt_statement(stmt: str, dialect: str, style: Style, line: int,
                      original: str | None = None) -> Attempt:
    """The statement formatted, with a clause it cannot parse carried as written
    (`sqlalign.carried`) when the ordinary attempt declined.

    A statement nested deeper than Python's default recursion limit allows is
    tried again with a deep stack (`sqlalign.deep`); one that still does not fit
    is declined by name rather than reported as a bug."""
    try:
        result = _attempt_with_carried(stmt, dialect, style, line, original)
        if not _out_of_stack(result):
            return result
    except RecursionError:
        pass
    if deep.inside():
        raise RecursionError
    try:
        result = deep.run(_attempt_with_carried, stmt, dialect, style, line, original)
        if not _out_of_stack(result):
            return result
    except RecursionError:
        pass
    return Attempt(stmt, None, True, False,
                   (f"line {line}: expression nested too deeply to format, passed through "
                    f"unformatted: {_name(stmt)}",),
                   (Decline("unsupported", "nesting too deep"),))


_ALTER_VIEW = re.compile(r"\s*ALTER\s+VIEW\b", re.IGNORECASE)


def _attempt_with_carried(stmt: str, dialect: str, style: Style, line: int,
                          original: str | None) -> Attempt:
    result = _attempt(stmt, dialect, style, line, original)
    if result.warnings and _ALTER_VIEW.match(
            split_prefix(stmt, slash=scan_rules(dialect).slash_comment)[1]):
        with view_on_one_row():
            one_row = _attempt(stmt, dialect, style, line, original)
        if not one_row.warnings:
            return one_row
    if result.outcome is None and result.declines and result.declines[0].kind != "skipped":
        prefix, rest = split_prefix(stmt, slash=scan_rules(dialect).slash_comment)
        if indent := len(rest) - len(rest.lstrip(" \t")):
            # Its indent is the layout's to place, never the reason a statement is refused.
            flush = _attempt_with_carried(prefix + dedented(rest[indent:], indent, dialect),
                                          dialect, style, line, original)
            if flush.outcome is not None:
                return flush
        carried_result = carried.attempt(stmt, dialect, style, line, result, attempt_statement)
        if carried_result is not None:
            return carried_result
    return result


# `EXPLAIN [ANALYZE] [VERBOSE] [(options)]` before a query. The query is laid out; the
# words are cased, and so are the words of an option list that PostgreSQL's docs give.
_EXPLAIN_QUERY = re.compile(
    r"EXPLAIN(?:\s+(?:ANALYZE|ANALYSE|VERBOSE)\b|\s*\([^()]*\))*\s+(?=(?:SELECT|WITH)\b)",
    re.IGNORECASE)
_EXPLAIN_WORD = re.compile(r"\([^()]*\)|EXPLAIN|ANALYZE|ANALYSE|VERBOSE", re.IGNORECASE)
# An option list's own words: the option names and the words their values take. Any other
# word in the list stays as written.
_EXPLAIN_OPTION_WORD = re.compile(
    r"\b(?:ANALYZE|ANALYSE|VERBOSE|COSTS|SETTINGS|GENERIC_PLAN|BUFFERS|SERIALIZE|WAL|TIMING|"
    r"SUMMARY|MEMORY|FORMAT|ON|OFF|TRUE|FALSE|TEXT|XML|JSON|YAML|NONE|BINARY)\b", re.IGNORECASE)


def explain_word_spans(head: str) -> list[tuple[int, int]]:
    """`(start, end)` of each word of `head`, the text an `_EXPLAIN_QUERY` matched, that
    `keyword_case` governs: `EXPLAIN`, `ANALYZE`, `VERBOSE` and the words of an option list."""
    spans: list[tuple[int, int]] = []
    for found in _EXPLAIN_WORD.finditer(head):
        if found.group(0).startswith("("):
            spans.extend((found.start() + m.start(), found.start() + m.end())
                         for m in _EXPLAIN_OPTION_WORD.finditer(found.group(0)))
        else:
            spans.append(found.span())
    return spans


def _hung(text: str, offset: int, dialect: str, style: Style) -> str:
    """`text` with every row after the first moved `offset` columns in, so a query that
    starts after the words before it keeps its shape. A row inside a literal or a block
    comment is not touched, and a tab a row leads with stays ahead of the spaces."""
    lines = text.split("\n")
    protected = inside_lines(text, dialect) if len(lines) > 1 else set()
    unit = style.indent_width if style.indent_style == "tabs" else None
    pad = " " * offset
    return "\n".join(line if k == 0 or not line.strip() or k in protected
                     else under(pad, line, unit) for k, line in enumerate(lines))


def _attempt_explained(stmt: str, prefix: str, explained: re.Match, rest: str, dialect: str,
                       style: Style, line: int) -> "Attempt":
    """`EXPLAIN ANALYZE SELECT ...`: the query is formatted as a statement of its own
    and the words before it take `keyword_case`; the query starts on a line of its own, at
    column 0, so its layout does not depend on the length of the words before it. A query
    that does not format leaves the whole statement as written, silently: `EXPLAIN` was
    kept as written before, and a query nobody asked to have formatted is not a decline
    to report."""
    head = explained.group(0)
    fold = str.lower if style.keyword_case == "lower" else str.upper
    cased = head
    for start, end in reversed(explain_word_spans(head)):
        cased = cased[:start] + fold(cased[start:end]) + cased[end:]
    lead = cased.rstrip()
    inline = style.explain_placement == "inline" and "\n" not in lead
    if inline:
        # A tab between the words would not have a column of its own; an option list is kept.
        lead = re.sub(r"\([^()]*\)|\s+", lambda m: m.group(0) if m.group(0)[0] == "(" else " ",
                     lead)
        # The query's rows hang from the first row, so they are laid out in the width
        # that is left past the words and moved in by their length.
        # Where the query starts: past whatever else is on the row (a comment or a
        # template tag before `EXPLAIN`), a tab counting as the style's tab width.
        offset = display_width((prefix.rsplit("\n", 1)[-1] + lead).expandtabs(style.tab_width)) + 1
        narrow = style.width if style.width.width == style.width.OFF else dataclasses.replace(
            style.width, width=max(style.width.width - offset, 1))
        query_style = dataclasses.replace(style, width=narrow)
    query = _attempt(rest[explained.end():], dialect, query_style if inline else style,
                     line + head.count("\n"))
    if query.outcome is None or query.warnings or query.declines:
        return Attempt(stmt, "verbatim", True, False)
    if inline:
        text = prefix + lead + " " + _hung(query.text, offset, dialect, style)
    else:
        text = prefix + lead + "\n" + query.text
    return query._replace(text=text, outcome=_outcome(stmt, text))


def _attempt_script(stmt: str, prefix: str, rest: str, dialect: str, style: Style,
                    line: int) -> Attempt:
    """A scripting body laid out (`sqlalign.scripting`), held to the checks a `$$` body is:
    the comments are the same, the clauses of the body read as the same statements, and
    nothing but letter case moved in any token."""
    snippet = _name(stmt)
    try:
        text, body = scripting.laid_out(rest, dialect, style, line + prefix.count("\n"))
        if style.identifier_case != "preserve":
            text = identifiercase.apply(text, dialect, style.identifier_case)
            text = tokenguard.fold_body_names(rest, text, dialect, style.identifier_case,
                                              frozenset(), body.as_written)
        reference = identifiercase.apply(rest, dialect, style.identifier_case)
        if not comments_equal(rest, text, dialect):
            raise comment_loss(rest, text, dialect, snippet)
        if (change := scripting.first_change(rest, text, dialect, style.identifier_case,
                                             body.as_written, style)) is not None:
            raise Unsupported(change)
        fold = str.lower if style.keyword_case == "lower" else str.upper
        if (tokenguard.recased_names(scripting.parts_of(rest, dialect).body, dialect, fold)
                and scripting.laid_out(text, dialect, style, line)[0] != text):
            raise Unsupported("scripting: the layout is not stable")
        folded = reference
        if style.identifier_case != "preserve":
            folded = tokenguard.fold_body_names(rest, reference, dialect, style.identifier_case,
                                                frozenset(), body.as_written)
        if not _clauses_ast_equal(scripting.parts_of(folded, dialect).body,
                                  scripting.parts_of(text, dialect).body, dialect):
            raise SafetyError(f"formatting changed semantics near: {snippet}")
    except Exception as exc:
        return _declined(stmt, snippet, exc, dialect, line, style)
    formatted = prefix + text
    return Attempt(formatted, _outcome(stmt, formatted), True, True, tuple(body.warnings),
                   tuple(body.declines), tuple(body.inner))


def _attempt(stmt: str, dialect: str, style: Style, line: int,
             original: str | None = None) -> Attempt:
    """Format one statement and run every safety check on it. Nothing a single
    statement does may abort the file: an unsupported construct, a render that
    would change what the statement means, and an outright bug each degrade to
    the statement as written plus a warning. `line` is where it starts, which every
    warning names. `original` is the statement as written when `stmt` is the masked
    form of it, so a line number counts the lines of the template too. A T-SQL
    procedure's own body statements come through here too, one at a time
    (`sqlalign.tsqlbody`)."""
    slash = scan_rules(dialect).slash_comment
    prefix, rest = split_prefix(stmt, slash=slash)
    _, skip_suffix = split_trailing_comment(stmt, dialect=dialect)
    if SKIP_RE.search(prefix) or SKIP_RE.search(skip_suffix):
        # Skip directive: byte-identical, no parse, no layout, no warning.
        # Counted as a decline under its own `kind`, so a report can tell an
        # opt-out from a gap in the tool.
        return Attempt(stmt, None, True, False, (), (Decline("skipped", "-- sqlalign: skip"),))
    # `format_dollar_bodies = false` keeps every `$$` body as written, a `DO` and a Snowflake
    # one included; a Databricks block has no `$$`.
    if (style.format_script_bodies and (style.format_dollar_bodies or dialect == "databricks")
            and scripting.applies(rest, dialect)):
        return _attempt_script(stmt, prefix, rest, dialect, style, line)
    if verbatim.is_verbatim(rest, dialect):
        return _kept_as_written(stmt, prefix, rest, style, dialect)
    if (explained := _EXPLAIN_QUERY.match(rest)) is not None and dialect != "tsql":
        return _attempt_explained(stmt, prefix, explained, rest, dialect, style, line)
    snippet = _name(stmt)
    kept = tsqlbody.kept_statement(rest, style) if dialect == "tsql" else None
    if kept is not None:
        # `RETURN`, `SET IDENTITY_INSERT t ON`: nothing to lay out, its keywords cased, and
        # the token guard told which words those are.
        try:
            change = tokenguard.first_change_frame(rest, kept, dialect, style,
                                                   tsqlbody.kept_offsets(rest))
        except TokenError:
            change = "output does not tokenize"
        if change:
            return _declined(stmt, snippet, Unsupported(change), dialect, line, style)
        return Attempt(prefix + kept, "unchanged" if prefix + kept == stmt else "cased", True,
                       False)
    if templating.is_header(rest):
        # sqlmesh's `MODEL (...)` / `AUDIT (...)` block holds properties, not SQL:
        # carried through as written, and the query after it is formatted.
        return Attempt(stmt, "verbatim", True, False)
    if dialect == "tsql":
        # sqlglot parses a routine body it has no grammar for as raw text, or not
        # at all, so a procedure or function is not parsed whole: its header is, and
        # each body statement is formatted and checked on its own. An `IF`, `WHILE`
        # or `BEGIN` block outside a routine is read as the same structure.
        laid_out = None
        try:
            if tsqlbody.is_procedure(stmt):
                laid_out = tsqlbody.format_procedure(stmt, dialect, style, line, original)
            elif tsqlbody.is_function(stmt):
                laid_out = tsqlbody.format_function(stmt, dialect, style, line, original)
            elif tsqlbody.is_trigger(stmt):
                laid_out = tsqlbody.format_trigger(stmt, dialect, style, line, original)
            else:
                laid_out = tsqlbody.format_block(stmt, dialect, style, line, original)
        except Exception as exc:
            return _declined(stmt, snippet, exc, dialect, line, style)
        if laid_out is not None:
            formatted, warnings, declines, inner = laid_out
            # A routine is laid out statement by statement, so the guard reads it whole here.
            others = style.other_off_markers
            if change := tokenguard.region_change(stmt, formatted, dialect, others):
                return _declined(stmt, snippet, Unsupported(change), dialect, line, style)
            return Attempt(formatted, _outcome(stmt, formatted), True, True, warnings, declines,
                           inner)
    try:
        parsed = sqlcache.parse(stmt, read=dialect)
    except sqlcache.ParserCrash as exc:
        return _declined(stmt, snippet, exc, dialect, line, style)
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError) as exc:
        if _ran_out_of_frames(exc):
            raise RecursionError from exc
        if verbatimcase.transaction_spans(rest, dialect):    # `start transaction read only`
            return _kept_as_written(stmt, prefix, rest, style, dialect)
        gap = sqlglotgaps.gap_name(original or stmt, dialect)
        return Attempt(stmt, None, True, False,
                       (_parse_failure(stmt, original or stmt, exc, dialect, line, snippet),),
                       (Decline("parse", f"sqlglot cannot parse {gap}" if gap else "parse error"),))
    except MemoryError:
        raise
    except Exception as exc:          # this package's own bug: still only this statement
        return _declined(stmt, snippet, exc, dialect, line, style)
    if _first_expression(parsed) is None:
        return Attempt(stmt, "unchanged", False, False)   # comment-only: silent passthrough
    literals = None
    try:
        # Scoped to the statement: a spelling may only be restored from the
        # statement it was written in.
        literals = set_source(stmt, dialect)
        aliasguard.check(parsed, stmt, dialect, sqlcache.guard_tokenizer(dialect))
        node0 = _first_expression(parsed)
        is_dollar = (plpgsqltext.is_dollar_create(node0, dialect)
                     and plpgsql.split_body(stmt, dialect) is not None)
        if is_dollar and not style.format_dollar_bodies:
            # Opted out (--no-format-bodies): leave the whole procedure
            # byte-identical. Not a decline, so no warning is emitted.
            return Attempt(stmt, "verbatim", True, False)
        body = None
        if is_dollar:
            formatted, body = plpgsql.format_create(stmt, node0, dialect, style, line)
        else:
            formatted = _format_statement(stmt, dialect, style)
            if style.keep_blank_lines_in_statement:
                formatted = blanklines.keep(
                    stmt, formatted, dialect, sqlcache.guard_tokenizer(dialect),
                    style.max_blank_lines)
        if style.keyword_case != "upper":
            formatted = tokenguard.case_keywords(
                stmt, formatted, dialect, style, _guard_parse(stmt, dialect, parsed),
                keywordcase.user_calls(stmt, formatted, dialect),
                (body.kept | keywordcase.body_words(stmt, dialect)) if body else frozenset())
        formatted = tokenguard.keep_neighbour_names(stmt, formatted, dialect)
        formatted = restore_hex_literals(stmt, formatted, dialect)
        formatted = case_literal_prefixes(formatted, style.keyword_case, dialect)
        formatted = restore_national_prefixes(stmt, formatted, dialect)
        # `identifier_case` changes the case of names and nothing else, so the three checks
        # below compare the output with the input's names folded the same way, and the
        # token guard, which reads the input as written, is what holds the change to names.
        formatted = _names_folded(stmt, formatted, dialect, style, parsed, body)
        reference = _names_folded(stmt, stmt, dialect, style, parsed, body)
        # A unit sqlglot spells out (`mm` as `MONTH`) is left to the spelling check below,
        # which gives up the layout and keeps the case.
        if not trees_equal(reference, formatted, dialect):
            raise SafetyError(f"formatting changed semantics near: {snippet}")
        # Comments are not in the AST, so the check above passes whether
        # or not they survived. Without this one, dropping a comment is
        # invisible to every safety check in the engine.
        if not comments_equal(reference, formatted, dialect):
            raise comment_loss(reference, formatted, dialect, snippet)
        # The AST check cannot see a rewrite sqlglot's own parser makes:
        # both sides go through it and collapse to one tree, so
        # `ALTER COLUMN x TYPE t` printed as `SET DATA TYPE t` compares
        # equal. Comparing tokens catches it. A statement with a `$$`
        # body is compared clause by clause rather than as one token
        # stream -- see `_plpgsql_spelling_equal`.
        abandoned = None
        if not spelling_equal(reference, formatted, dialect):
            render = formatted
            abandoned = spelling.first_respelling(reference, formatted, dialect)
            formatted = _names_folded(
                stmt, tokenguard.keep_neighbour_names(
                    stmt, _cased_from_source(stmt, node0, dialect, style, snippet), dialect),
                dialect, style, parsed, body)
            # An option word's case may change only in a layout that is kept. One given
            # up on that changed such a case is declined, so that its clause is carried
            # as written (`sqlalign.carried`). A `$$` body never reaches here.
            if not (_raw_ast_equal(reference, render, dialect, options_exact=True)
                    and ast_equal(reference, formatted, dialect)
                    and comments_equal(reference, formatted, dialect)):
                raise SafetyError(f"formatting changed semantics near: {snippet}")
        formatted = named_case(stmt, formatted, dialect, style, parsed, body)
        _check_tokens(stmt, formatted, dialect, style, parsed, body)
    except Exception as exc:
        return _declined(stmt, snippet, exc, dialect, line, style)
    finally:
        if literals is not None:
            reset_source(literals)
    if abandoned is not None:
        return Attempt(
            formatted, ABANDONED, True, False,
            (f"line {line}: layout abandoned ({abandoned} would be respelt), keywords cased "
             f"only: {snippet}",),
            (Decline("layout", f"layout abandoned: {abandoned} would be respelt"),))
    if body is None:
        return Attempt(formatted, _outcome(stmt, formatted), True, True)
    return Attempt(formatted, _outcome(stmt, formatted), True, True, tuple(body.warnings),
                   tuple(body.declines), tuple(body.inner))


# The passes a statement with kept text is given to stop changing.
_SETTLE_PASSES = 3


def _settled(first: Attempt, again) -> Attempt:
    """`first`, the layout of a statement that holds text kept as written, as it reads once
    another run leaves it alone. Kept text is wrapped where it stands, and the next run reads
    the rows that made as written ones, so it can wrap one of them further. `again` lays out
    a text the same way `first` was. A statement that is declined on the way, or still moves
    after `_SETTLE_PASSES`, keeps `first`.

    A routine's body rows (`tsqlbody.body_rows`) take their text from the pass that settled
    and their flags from `first`: a later pass reads the output itself, so it finds each
    statement as written."""
    if first.outcome is None:
        return first
    rows = list(tsqlbody.body_rows())
    last = first
    for _ in range(_SETTLE_PASSES):
        following = again(last.text)
        if following.outcome is None:
            break
        if following.text == last.text:
            settled = tsqlbody.body_rows()
            if len(settled) != len(rows):
                break
            settled[:] = [(a, b, left) for (a, b, _), (_, _, left)
                          in zip(settled, rows, strict=True)]
            return first._replace(text=last.text)
        last = following
    tsqlbody.body_rows()[:] = rows
    return first


def _cased_from_output(stmt: str, line: int, attempt, style: Style, dialect: str,
                       verify: bool = True) -> Attempt:
    """One statement under `keyword_case = "preserve"` or `"capitalize"`
    (`sqlalign.casetransfer`): formatted in lower case and in upper case, with the words
    the two differ in set from `written` or capitalized. A statement the two runs did not
    lay out the same, or whose result formatting again would change, is passed through as
    written, named: the output is always a fixed point, so a bug of the lower-case layout
    cannot write a statement that the next run rewrites. `verify` formats the result once
    more (and no further)."""
    lower = attempt(style.laid("lower"))
    upper = attempt(style.laid("upper"))        # last: the body rows noted are its own
    if (lower.outcome is None) == (upper.outcome is None):
        text = casetransfer.transfer(stmt, upper.text, lower.text, dialect, style.keyword_case)
        if text is not None:
            rows = tsqlbody.body_rows()
            rows[:] = _rows_in(rows, upper.text, text)
            outcome = _outcome(stmt, text) if upper.outcome in OUTCOMES else upper.outcome
            result = upper._replace(text=text, outcome=outcome)
            if not verify:
                return result
            noted = list(rows)
            again = _cased_from_output(
                text, line, lambda under: attempt(under, stmt=text, written=text), style,
                dialect, verify=False)
            rows[:] = noted
            if again.text == text and not any(
                    d.reason.startswith("keyword_case") for d in again.declines):
                return result
    return Attempt(
        stmt, None, True, False,
        (f"line {line}: keyword_case = {style.keyword_case!r}: the statement does not lay out "
         f"the same in upper and in lower case, passed through unformatted (a known "
         f"limitation of {style.keyword_case}): {_name(stmt)}",),
        (Decline("safety", f"keyword_case {style.keyword_case}: upper and lower layouts differ"),))


def _rows_in(rows, before: str, after: str):
    """`rows` (the first and last row of each body statement, found in `before` in order)
    as they read in `after`, the same text with letter case set."""
    out, cursor = [], 0
    for first, last, left in rows:
        a = before.find(first, cursor)
        b = before.find(last, a) if a >= 0 else -1
        if b < 0:
            out.append((first, last, left))
            continue
        out.append((after[a:a + len(first)], after[b:b + len(last)], left))
        cursor = b + len(last)
    return out


def _kept_text(text: str, spans: list[tuple[int, int]]) -> tuple[str, ...]:
    """The text of `spans` (in order), neighbours joined, that an off region left
    as written."""
    runs: list[list[int]] = []
    for lo, hi in spans:
        if runs and runs[-1][1] == lo:
            runs[-1][1] = hi
        else:
            runs.append([lo, hi])
    return tuple(text[lo:hi] for lo, hi in runs if "\n" in text[lo:hi])


def _format_all(text: str, dialect: str, style: Style,
                lines: tuple[tuple[int, int], ...] | None = None,
                unmaskable: tuple[int, ...] = (), source: str | None = None,
                templates: dict[str, str] | None = None,
                blocks: frozenset[str] = frozenset()) -> FormatResult:
    """Format every statement of `text`. `unmaskable` holds the offsets of template
    expressions `templating.mask` could not stand a placeholder in for: the
    statement holding one is passed through as written, the rest is formatted.
    When `text` is masked, `source` is the original (same offsets, so its line
    numbers are the real ones) and `templates` maps each placeholder to what it
    stands for; `blocks` holds the placeholders that are block tags masked as
    comments, which `tokenguard.positions_change` holds to where they were."""
    source = text if source is None else source
    strippers = templating.left_strippers(templates) if templates else frozenset()
    warnings, out, declines, outcomes = [], [], [], []
    statements = 0
    pos = 0
    kept: list[tuple[int, int]] = []      # spans an off region left as written

    # For each formatted statement: its output entry, its source text and its
    # place in `outcomes`, so the file-level check below can undo just that one.
    formatted_at: list[tuple[int, str, int, int]] = []

    def emit(piece, is_statement, laid_out=False, lock=None, leads=False):
        multiline = (None if leads else
                     _body_is_multiline(piece, slash=scan_rules(dialect).slash_comment))
        out.append((piece, is_statement, multiline, laid_out, lock))

    pieces = offregions.cut(
        script_statements(text, dialect, style.format_script_bodies),
        offregions.off_spans(text, dialect, style.other_off_markers,
                             style.format_script_bodies and style.format_dollar_bodies),
        scan_rules(dialect).slash_comment)
    for stmt, kind in pieces:
        if kind in ("trivia", "region"):
            if kind == "region":
                kept.append((pos, pos + len(stmt)))
            emit(stmt, False, lock="all" if kind == "region" else None)   # as written
        elif kind == "keep":
            kept.append((pos + len(stmt) - len(stmt.lstrip("\n")), pos + len(stmt)))
            # A statement an `off` region touches: as written, counted as skipped,
            # and spaced like any statement the tool left alone.
            statements += 1
            declines.append(Decline("skipped", "-- sqlalign: off region"))
            emit(stmt, True, lock="all")
        elif lines is not None and not _overlaps(text, pos, stmt, lines):
            # Outside the requested range: byte-identical, and not counted.
            # Emitted as trivia rather than as a statement so the blank-line
            # rule does not adjust the space around something the caller did
            # not ask to have touched.
            emit(stmt, False, lock="all")
        elif not stmt.strip().rstrip(";").strip():
            emit(stmt, False)
        elif dialect == "tsql" and _GO_ONLY.fullmatch(stmt.strip()):
            # A batch separator: only case moves, and the blank lines before it are the
            # join's to settle.
            emit(_cased_go(stmt, style.keyword_case), False, lock="go")
        else:
            statements += 1
            content_off = len(stmt) - len(stmt.lstrip())
            line = source[: pos + content_off].count("\n") + 1
            if any(pos <= at < pos + len(stmt) for at in unmaskable):
                result = Attempt(
                    stmt, None, True, False,
                    (f"line {line}: templating not maskable, passed through: {_name(stmt)}",),
                    (Decline("unsupported", "templating not maskable"),))
            else:
                held = templating.blocks_in(stmt, blocks) if blocks else frozenset()
                if templating.block_count(stmt, held) > templating.MAX_BLOCK_TAGS:
                    result = _template_declined(
                        stmt, line, "too many template tags",
                        f"more than {templating.MAX_BLOCK_TAGS} template tags in one statement")
                else:
                    written = source[pos:pos + len(stmt)]

                    def laid(under: Style, stmt, written, line=line, held=held):
                        tsqlbody.body_rows().clear()
                        tsqlbody.declined_rows().clear()
                        with render_style(under):
                            got = attempt_statement(stmt, dialect, under, line, written)
                            got = _with_prefixes(stmt, got, under, dialect)
                            got = _with_words(stmt, got, under, dialect)
                            if templates:
                                got = _held_to_templates(
                                    stmt, got, line, dialect, under, templates, held, written,
                                    strippers=strippers)
                        return got

                    def attempt(under: Style, stmt=stmt, written=written):
                        kept_before = _comments.kept_count()
                        got = laid(under, stmt, written)
                        if _comments.kept_count() == kept_before:
                            return got
                        return _settled(got, lambda text: laid(under, text, text))

                    try:
                        if style.keyword_case in casetransfer.FROM_OUTPUT:
                            result = _cased_from_output(stmt, line, attempt, style, dialect)
                        else:
                            result = attempt(style)
                    except (MemoryError, RecursionError):
                        raise
                    except Exception as exc:
                        # Raised past the statement's own checks (a kept statement, a word
                        # setting): still only this statement.
                        result = _declined(stmt, _name(stmt), exc, dialect, line, style)
            if (dialect == "tsql" and result.outcome is not None
                    and tsqlbody.kept_texts(stmt) != tsqlbody.kept_texts(result.text)):
                # The last word on `-- sqlalign: skip`: each skipped statement, as written.
                tsqlbody.body_rows().clear()
                result = _declined(stmt, _name(stmt), Unsupported(
                    "a statement under -- sqlalign: skip would change"), dialect, line, style)
            warnings.extend(result.warnings)
            declines.extend(result.declines)
            if result.outcome in OUTCOMES:
                outcomes.append(result.outcome)
                if result.check:
                    formatted_at.append((len(out), stmt, len(outcomes) - 1, line))
            # A procedure's body statements count as statements of their own, so
            # `--report` adds up: each is an outcome or a decline.
            statements += len(result.inner)
            outcomes.extend(o for o in result.inner if o in OUTCOMES)
            # A skipped statement is byte-identical, whitespace after it included.
            rows = tuple(tsqlbody.body_rows())
            # (A T-SQL body keeps its skipped statements by row, and lays out the rest.)
            skipped = not rows and any(d.reason == "-- sqlalign: skip" for d in result.declines)
            if skipped:
                lock = "skip"
            elif result.outcome != "formatted":
                lock = "code"
            elif any(left for _, _, left in rows) or (
                    dialect == "tsql" and tsqlbody.kept_spans(result.text)):
                # A laid-out routine whose body kept a statement as written: that one's rows.
                lock = ("rows", rows)
            else:
                lock = None
            emit(result.text, result.is_statement, _laid_out(stmt, result), lock,
                 templating.stands_once_alone(text, stmt, pos))
        pos += len(stmt)
    joined = _assemble(out, dialect, style, frozenset(templates or ()))
    if joined != text and not file_opaque_equal(text, joined, dialect):
        # Name the statement(s) whose own output changed a literal or comment
        # and pass just those through; the rest of the file keeps its format.
        # A file where no single statement is at fault (a wrong cut) is still
        # passed through whole.
        bad = [(at, stmt, idx, line) for at, stmt, idx, line in formatted_at
               if out[at][0] != stmt and not file_opaque_equal(stmt, out[at][0], dialect)]
        for at, stmt, idx, line in bad:
            out[at] = (stmt, True,
                       _body_is_multiline(stmt, slash=scan_rules(dialect).slash_comment), False,
                       "code")
            outcomes[idx] = None
            warnings.append(f"line {line}: formatting would change a string literal or "
                            f"comment, passed through unformatted (please report): {_name(stmt)}")
            declines.append(Decline("safety", "output would change a string literal or comment"))
        joined = _assemble(out, dialect, style, frozenset(templates or ()))
        if not bad or not file_opaque_equal(text, joined, dialect):
            reason = "output would change a string literal or comment"
            warnings.append("line 1: formatting would change a string literal or comment, "
                            "file passed through unformatted (please report)")
            return FormatResult(text, warnings, statements,
                                (Decline("safety", reason),) * statements)
    return FormatResult(joined, warnings, statements, tuple(declines),
                        tuple(o for o in outcomes if o is not None), _kept_text(text, kept))
