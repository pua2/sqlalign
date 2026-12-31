"""`scan`: where strings, quoted names, comments and dollar quotes are, per dialect."""
import ast
import pathlib

import pytest

from sqlalign import scan, sqlcache
from sqlalign.scan import (
    Comment,
    blanked,
    comment_end,
    leading_trivia,
    outermost,
    regions,
    scan_comments,
    scan_rules,
    split_prefix,
    split_trailing_comment,
)

PG, RS, SF, DBX, TSQL = "postgres", "redshift", "snowflake", "databricks", "tsql"
ALL = (PG, RS, SF, DBX, TSQL)
BACKSLASH = (RS, SF, DBX)


def rows(text, dialects, *expected):
    return [(dialect, text, list(expected)) for dialect in dialects]


SPANS = [
    *rows("x 'a;b' y", ALL, "'a;b'"),
    *rows("'it''s' x", ALL, "'it''s'"),
    *rows("N'x' n'y'", ALL, "'x'", "'y'"),
    *rows(r"'a\' ; -- c", (PG, TSQL), r"'a\'", "-- c"),
    *rows(r"'a\' ; -- c", BACKSLASH, r"'a\' ; -- c"),
    *rows(r"E'a\' ; b' z", ALL, r"'a\' ; b'"),
    *rows(r"CASE'a\' z", (PG, TSQL), r"'a\'"),
    *rows('"a;b" x', (PG, RS, SF, TSQL), '"a;b"'),
    *rows(r'"a\"; b" x', (DBX,), r'"a\"; b"'),
    *rows(r'"a\"; b" x', (PG, TSQL), r'"a\"', '" x'),
    *rows("`a``;` x", (DBX,), "`a``;`"),
    *rows("`a;` x", (PG, RS, SF, TSQL)),
    *rows("[a]];] x", (TSQL,), "[a]];]"),
    *rows("a[b[1]] x", (PG, RS, SF, DBX)),
    *rows(r"r'C:\' ; x", (DBX,), r"r'C:\'"),
    *rows("a -- ;\r\nb", ALL, "-- ;\r"),
    *rows("a -- ;", ALL, "-- ;"),
    *rows("a // ;\nb", (SF,), "// ;"),
    *rows("a // ;\nb", (PG, RS, DBX, TSQL)),
    *rows("/* a /* b */ ; */ x", (PG, RS, DBX, TSQL), "/* a /* b */ ; */"),
    *rows("/* a /* b */ ; */ x", (SF,), "/* a /* b */"),
    *rows("$$ a; $$ x", (PG, RS, SF, DBX), "$$ a; $$"),
    *rows("$$ a; $$ x", (TSQL,)),
    *rows("$t1$ a; $t1$ x", (PG, RS), "$t1$ a; $t1$"),
    *rows("$t1$ a; $t1$ x", (SF, DBX, TSQL)),
    *rows("select $1, a$x$b", (SF, TSQL)),
    *rows("'a -- ; /* x", ALL, "'a -- ; /* x"),
    *rows("/* a ' ; ", ALL, "/* a ' ; "),
    *rows("/* /* a */ ;", (PG, RS, DBX, TSQL), "/* /* a */ ;"),
    *rows("$$ a ; ", (PG, RS, SF, DBX), "$$ a ; "),
    *rows("$t$ a ; $u$", (PG, RS), "$t$ a ; $u$"),
    *rows("[a ; ", (TSQL,), "[a ; "),
    *rows('"a ; ', ALL, '"a ; '),
    *rows("`a ; ", (DBX,), "`a ; "),
]


@pytest.mark.parametrize("dialect,text,expected", SPANS)
def test_the_outermost_regions(dialect, text, expected):
    rules = scan_rules(dialect)
    spans = list(outermost(text, rules))
    assert [text[a:b] for a, b in spans] == expected
    assert all(regions(text, rules)[a] == b for a, b in spans)


def test_outermost_skips_what_a_region_holds_and_regions_keeps_it():
    text = "a '--x' /* 'y' */"
    rules = scan_rules(PG)
    assert list(outermost(text, rules)) == [(2, 7), (8, 17)]
    assert sorted(regions(text, rules)) == [2, 3, 6, 8, 11, 13]


@pytest.mark.parametrize("text", ["", "select 1", "'a' /* b */ \"c\"", "x '", "-- a\n-- b"])
def test_blanked_keeps_every_offset(text):
    rules = scan_rules(PG)
    out = blanked(text, rules)
    assert len(out) == len(text)
    inside = {i for a, b in outermost(text, rules) for i in range(a, b)}
    assert out == "".join(" " if i in inside else c for i, c in enumerate(text))


@pytest.mark.parametrize("text,i,options,end", [
    ("-- a\nb", 0, {}, 4),
    ("-- a", 0, {}, 4),
    ("-- a\r\nb", 0, {}, 5),
    ("// a\nb", 0, {}, None),
    ("// a\nb", 0, {"slash": True}, 4),
    ("/* /* */ */x", 0, {}, 11),
    ("/* /* */ */x", 0, {"nested": False}, 8),
    ("/* /* */", 0, {}, 8),
    ("/* a", 0, {}, 4),
    ("/* a", 0, {"nested": False}, 4),
    ("/*/", 0, {}, 3),
    ("a - b", 2, {}, None),
    ("a/b", 1, {"slash": True}, None),
    ("x", 0, {}, None),
])
def test_comment_end(text, i, options, end):
    assert comment_end(text, i, **options) == end


def test_leading_trivia_nests_block_comments_in_every_dialect():
    """`regions` does not nest them in Snowflake; this reader always has."""
    text = " /* a /* b */ c */\n-- d\n// e\nselect"
    assert leading_trivia(text, slash=True) == (text.index("select"), ["-- d", "// e"])
    assert leading_trivia(text) == (text.index("//"), ["-- d"])
    assert leading_trivia("/* open") == (7, [])


def test_scan_comments():
    text = "a '--no' -- yes\n/* b */"
    assert scan_comments(text, scan_rules(PG)) == [
        Comment("line", " yes", "-- yes", 9, 15), Comment("block", " b ", "/* b */", 16, 23)]


@pytest.mark.parametrize("text,slash,expected", [
    ("  select", False, ("", "  select")),
    ("-- a\n  select", False, ("-- a\n", "  select")),
    ("/* a */ select", False, ("/* a */ ", "select")),
    ("// a\nselect", True, ("// a\n", "select")),
    ("// a\nselect", False, ("", "// a\nselect")),
])
def test_split_prefix(text, slash, expected):
    assert split_prefix(text, slash=slash) == expected


@pytest.mark.parametrize("dialect,text,expected", [
    (PG, "select 1; -- a", ("select 1;", " -- a")),
    (PG, "select 1; /* a */", ("select 1;", " /* a */")),
    (PG, "select '; -- a'", ("select '; -- a'", "")),
    (SF, "select 1; // a", ("select 1;", " // a")),
    (PG, "select 1 -- a\n;", ("select 1;", " -- a")),
    (PG, "-- a\n;", ("-- a\n;", "")),
])
def test_split_trailing_comment(dialect, text, expected):
    assert split_trailing_comment(text, dialect=dialect) == expected


def test_guard_tokens_reads_inside_a_command():
    words = [t.text for t in sqlcache.guard_tokens("exec p 'a' -- c", TSQL)]
    assert words == ["exec", "p", "a"]


def test_scan_imports_nothing_from_the_package():
    tree = ast.parse(pathlib.Path(scan.__file__).read_text(encoding="utf-8"))
    named = [a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names]
    named += [n.module for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)]
    assert not [name for name in named if name.startswith("sqlalign")]
