"""The frame a T-SQL layout writes itself goes through the token guard (#329).

`IF` / `ELSE` / `WHILE`, a block's `BEGIN` and `END`, a routine's `AS`, a trigger's header
and the first word of a kept statement (`RETURN`) were emitted without the guard, and a
condition holding a subquery or a trigger's header was cased by halves. The frame is now
cased by position and checked against the source with only those words free to change
case. All SQL is generic.
"""
import re

import pytest

from sqlalign import bodycase, tokenguard
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, Style

LOWER = Style(keyword_case="lower")


def frame_change(source: str, output: str, keywords, style=HOUSE) -> str | None:
    return tokenguard.first_change_frame(source, output, "tsql", style, frozenset(keywords))


@pytest.mark.parametrize(("written", "upper"), [
    ("if @a = 1 select 1 else select 2;", "IF @a = 1\n  SELECT 1\nELSE\n  SELECT 2;"),
    ("create function f(@a int) returns int as begin return @a end",
     "CREATE FUNCTION f(@a INT)\nRETURNS INT\nAS\nBEGIN\n  RETURN @a\nEND"),
    ("create trigger tr on t after insert as begin select 1 end",
     "CREATE TRIGGER tr ON t AFTER INSERT AS\nBEGIN\n  SELECT 1\nEND"),
    ("create trigger Begin on Comment after insert as begin select 1 end",
     "CREATE TRIGGER Begin ON Comment AFTER INSERT AS\nBEGIN\n  SELECT 1\nEND"),
    ("create trigger Begin on Comment after insert, update with append as begin select 1 end",
     "CREATE TRIGGER Begin ON Comment AFTER INSERT, UPDATE WITH APPEND AS\nBEGIN\n  SELECT 1\nEND"),
    ("if Exists (select 1 from Comment) select 1",
     "IF EXISTS (SELECT 1 FROM Comment)\n  SELECT 1"),
    ("if @a = 1 and not exists (select 1 from Comment where Session = 1) select 1 "
     "else if @b is null select 2",
     "IF @a = 1 AND NOT EXISTS (SELECT 1 FROM Comment WHERE Session = 1)\n  SELECT 1\n"
     "ELSE IF @b IS NULL\n  SELECT 2"),
    ("while Exists (select 1 from Comment) select 1",
     "WHILE EXISTS (SELECT 1 FROM Comment)\n  SELECT 1"),
])
def test_the_frame_is_cased_whole_and_every_name_keeps_its_case(written, upper):
    r = format_sql(written, "tsql", HOUSE)
    assert r.text == upper and not r.declines
    lower = format_sql(written, "tsql", LOWER)
    # Keywords are the all-capital words here; the names are written in mixed case.
    assert lower.text == re.sub(r"\b[A-Z]{2,}\b", lambda m: m.group().lower(), upper)
    assert not lower.declines
    assert format_sql(r.text, "tsql", HOUSE).text == r.text


@pytest.mark.parametrize("case", ["upper", "lower"])
def test_the_guard_alone_refuses_a_trigger_name_or_table_that_changes_case(case):
    style, fold = (HOUSE, str.upper) if case == "upper" else (LOWER, str.lower)
    written = "create trigger Begin on Comment after insert"
    spans = bodycase.trigger_header_spans(written)
    keywords = {start for start, _ in spans}
    cased = bodycase.folded(written, spans, fold)
    assert frame_change(written, cased, keywords, style) is None
    for name in ("Begin", "Comment"):
        assert frame_change(written, re.sub(name, fold(name), cased), keywords, style) \
            is not None


@pytest.mark.parametrize("case", ["upper", "lower"])
def test_the_guard_alone_refuses_a_condition_name_that_changes_case(case):
    style, fold = (HOUSE, str.upper) if case == "upper" else (LOWER, str.lower)
    written = "if Exists (select 1 from Comment where Session = 1) select 1"
    cond = "Exists (select 1 from Comment where Session = 1)"
    at = written.index(cond)
    spans = bodycase.predicate_spans(cond, "tsql")
    keywords = {at + start for start, _ in spans} | {0}
    cased = bodycase.folded(written, [(at + s, at + e) for s, e in spans], fold)
    cased = fold("if") + cased[2:]
    assert frame_change(written, cased, keywords, style) is None
    for name in ("Comment", "Session"):
        assert frame_change(written, cased.replace(name, fold(name)), keywords, style) \
            is not None


def test_the_guard_allows_no_word_it_was_not_told_is_a_keyword():
    written = "if @a = 1 select 1 else select 2"
    assert frame_change(written, written.replace("if", "IF"), {0}) is None
    assert frame_change(written, written.replace("else", "ELSE"), {0}) is not None
    assert frame_change(written, written.replace("select 1", "SELECT 1"), {0}) is not None


def test_a_kept_statement_cases_only_its_own_words():
    assert format_sql("set identity_insert Comment on", "tsql", HOUSE).text == (
        "SET IDENTITY_INSERT Comment ON")
    assert format_sql("return @Comment", "tsql", LOWER).text == "return @Comment"
    assert frame_change("return @Comment", "RETURN @Comment", {0}) is None
    assert frame_change("return @Comment", "RETURN @COMMENT", {0}) is not None


# ---- a statement that begins with `;`, a DDL trigger's header, a parameter's mode ----------

@pytest.mark.parametrize("written", [
    "create procedure p as begin select 1\n;select 2 end",
    "create procedure p as begin select 1\n;with cte as (select 1 a) select a from cte end",
    "create procedure p as begin select 1\n;throw 50000, 'x', 1 end",
    "create procedure p as\nselect 1\n;select 2",
])
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_statement_that_begins_with_a_semicolon_is_laid_out(written, case):
    r = format_sql(written, "tsql", HOUSE if case == "upper" else LOWER)
    assert not r.declines, r.declines
    assert r.text != written
    assert format_sql(r.text, "tsql", HOUSE if case == "upper" else LOWER).text == r.text


@pytest.mark.parametrize(("written", "upper"), [
    ("create trigger tr on database for create_table as begin select 1 end",
     "CREATE TRIGGER tr ON DATABASE FOR CREATE_TABLE AS\nBEGIN\n  SELECT 1\nEND"),
    ("create trigger Session on all server with execute as self for logon, ddl_events "
     "as begin select 1 end",
     "CREATE TRIGGER Session ON ALL SERVER WITH EXECUTE AS self FOR LOGON, DDL_EVENTS AS\n"
     "BEGIN\n  SELECT 1\nEND"),
    ("create procedure p @Session int = 1 output as select 1",
     "CREATE PROCEDURE p @Session INT = 1 OUTPUT AS\nSELECT 1"),
    ("create procedure p @a int out, @Output int output as select 1",
     "CREATE PROCEDURE p @a INT OUT, @Output INT OUTPUT AS\nSELECT 1"),
])
@pytest.mark.parametrize("stubbed", [False, True], ids=["real", "ast_equal stubbed"])
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_header_is_cased_whole_and_keeps_its_names(written, upper, case, stubbed, monkeypatch):
    if stubbed:
        monkeypatch.setattr("sqlalign.formatter.ast_equal", lambda *a, **k: True)
        monkeypatch.setattr("sqlalign.formatter.trees_equal", lambda *a, **k: True)
    expected = upper if case == "upper" else re.sub(
        r"\b[A-Z_]{2,}\b", lambda m: m.group().lower(), upper)
    r = format_sql(written, "tsql", HOUSE if case == "upper" else LOWER)
    assert r.text == expected and not r.declines


# ---- raw top-level text: only the words of its shape may change case, the guard alone -----

@pytest.mark.parametrize(("dialect", "before", "after"), [
    ("postgres", "set search_path to Comment, Session;", "SET search_path TO COMMENT, Session;"),
    ("postgres", "set search_path to Comment, Session;", "set search_path to COMMENT, SESSION;"),
    ("postgres", "comment on table Comment is null;", "COMMENT ON TABLE COMMENT IS null;"),
    ("postgres", "comment on table Comment is null;", "comment on table COMMENT is null;"),
    ("tsql", "print Session", "PRINT SESSION"),
    ("tsql", "print Session", "print SESSION"),
])
def test_raw_text_that_fits_no_shape_is_compared_exactly(dialect, before, after):
    import sqlglot

    from sqlalign.casing import parse_dialect

    try:
        trees = sqlglot.parse(before, read=parse_dialect(dialect))
    except sqlglot.errors.SqlglotError:
        trees = [None]
    assert tokenguard.first_change(before, after, dialect, HOUSE, trees) is not None


# ---- the pieces the splitter cuts out of a block or a statement (both sqlglot versions) ----

def piece_change(before: str, after: str) -> str | None:
    import sqlglot

    from sqlalign.casing import parse_dialect

    try:
        trees = sqlglot.parse(before, read=parse_dialect("tsql"))
    except sqlglot.errors.SqlglotError:
        trees = [None]
    return tokenguard.first_change(before, after, "tsql", HOUSE, trees)


@pytest.mark.parametrize(("before", "after"), [
    ("\n\tend", "\n  END"),
    ("\n\tend try", "\n  END TRY"),
    ("\nelse", "\nELSE"),
])
def test_a_cut_piece_is_cased_by_its_position_in_the_guard_alone(before, after):
    assert piece_change(before, after) is None


@pytest.mark.parametrize(("before", "after"), [
    ("\n\tend Comment", "\n  END COMMENT"),
])
def test_a_cut_piece_keeps_its_names_in_the_guard_alone(before, after):
    assert piece_change(before, after) is not None


@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_script_block_the_splitter_cuts_is_cased_by_position_and_checked_piece_by_piece(case):
    """The statements of one `WHILE ... BEGIN ... END` arrive as separate pieces; each
    piece of the output passes the guard against its piece of the input."""
    from sqlalign.splitter import split_statements

    style = HOUSE if case == "upper" else LOWER
    source = ("declare @i int = 0\nwhile (@i < 2000)\nbegin\n\tinsert t values (@i, 'x')\n"
              "\tset @i = @i + 1;\nend\ncommit\n")
    out = format_sql(source, "tsql", style)
    assert not out.declines
    import sqlglot

    from sqlalign.casing import parse_dialect

    for one, two in zip(split_statements(source, "tsql"),
                        split_statements(out.text, "tsql"), strict=True):
        try:
            trees = sqlglot.parse(one, read=parse_dialect("tsql"))
        except sqlglot.errors.SqlglotError:
            trees = [None]
        assert tokenguard.first_change(one, two, "tsql", style, trees) is None, (one, two)


def test_a_crlf_script_is_checked_piece_by_piece_as_its_lf_twin_is():
    """A `SET` under an `UPDATE` is not cut from it when the file's `GO` lines end in CRLF:
    the splitter that cuts the whole-file check's pieces reads a CRLF `GO` as a batch end."""
    from sqlalign.splitter import split_statements

    source = ("select 1\r\ngo\r\ncreate procedure p as\r\n    update t\r\n"
              "    set a = dateadd(n, b, getutcdate()),\r\n        c = 0\r\n"
              "    where d = 1\r\ngo\r\n")
    out = format_sql(source, "tsql", HOUSE)
    assert not out.declines
    for one, two in zip(split_statements(source, "tsql"),
                        split_statements(out.text, "tsql"), strict=True):
        if one.strip().lower() == "go":
            continue            # the whole-file check does not read a batch separator
        assert piece_change(one, two) is None, (one, two)


@pytest.mark.parametrize("eol", ["\n", "\r\n"])
@pytest.mark.parametrize(("written", "upper", "lower"), [
    ("go", "GO", "go"), ("GO", "GO", "go"), ("Go 5", "GO 5", "go 5"),
    ("  gO\t", "  GO\t", "  go\t"),
])
def test_a_batch_separator_takes_the_keyword_case_and_keeps_the_rest_of_its_line(
        eol, written, upper, lower):
    source = f"select 1{eol}{written}{eol}select 2{eol}"
    assert format_sql(source, "tsql", HOUSE).text == f"SELECT 1{eol}{upper}{eol}SELECT 2{eol}"
    assert format_sql(source, "tsql", LOWER).text == f"select 1{eol}{lower}{eol}select 2{eol}"
