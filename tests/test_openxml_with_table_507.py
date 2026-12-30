"""The name in `OPENXML(...) WITH (name)` is a table, not a table hint (#507).

T-SQL's `OPENXML ... WITH` takes a table (its columns shape the rows) or a column list, never
a hint. sqlglot reads a lone name there as a table hint, so `lower` and `capitalize` recased
it, and the token guard, which released every word of a parsed hint list, let it through.
The guard now reads the position itself. In a table's own hint list, only a word that is one
of T-SQL's table hints is a keyword; any other keeps its case.
"""
from dataclasses import replace

import pytest
import sqlglot

from sqlalign import tokenguard
from sqlalign.casing import parse_dialect
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, PRESETS, preset_style

CASES = ("upper", "lower", "capitalize", "preserve")
XML = "openxml(@h, '/a', 1)"


def fmt(sql, preset="house", keyword_case="lower", **extra):
    return format_sql(sql, "tsql",
                      replace(preset_style(preset), keyword_case=keyword_case, **extra))


def guard(before, after):
    return tokenguard.first_change(before, after, "tsql", replace(HOUSE, keyword_case="lower"),
                                   sqlglot.parse(before, read=parse_dialect("tsql")))


SHAPES = [
    f"select * from {XML} with ({{n}});",
    f"select * from a, {XML} with ({{n}}) where a.k = 1;",
    f"insert into t select * from {XML} with ({{n}});",
    f"with q as (select * from {XML} with ({{n}})) select * from q;",
    f"select (select * from {XML} with ({{n}}) for xml path) as x;",
    f"set @x = (select a from {XML} with ({{n}}));",
    f"begin select * from {XML} with ({{n}}); end",
    f"if @x = 1 begin select * from {XML} with ({{n}}) end",
    f"begin try select * from {XML} with ({{n}}) end try begin catch throw end catch",
    f"create procedure p as begin select * from {XML} with ({{n}}) end",
    f"select * from t where k in (select k from {XML} with ({{n}}) -- c\n);",
    f"select * from {XML} with (/* c */ {{n}});",
]
NAMES = ["Customers", "Snapshot", "NoLock", "Date", "Level"]


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("shape", SHAPES)
def test_the_table_after_openxml_keeps_its_name(preset, keyword_case, shape):
    for name in NAMES:
        sql = shape.format(n=name)
        out = fmt(sql, preset, keyword_case)
        assert name in out.text, out.text
        assert fmt(out.text, preset, keyword_case).text == out.text


HINT_LISTS = [
    "select * from t with ({w});",
    "select * from dbo.fn(1) with ({w});",
    "update t with ({w}) set a = 1;",
    "delete from t with ({w}) where a = 1;",
    "merge into t with ({w}) using s on t.a = s.a when matched then delete;",
    "begin select * from t with ({w}); end",
    "select * from t with ({w}, NoLock);",
]
HINTS = ["NoLock", "FastFirstRow", "HoldLock", "TabLock", "Snapshot", "Force_Ann_Only", "ReadPast"]
NOT_HINTS = ["Foo", "Customers", "Date", "Level", "Foo(Ix)"]


@pytest.mark.parametrize("keyword_case", ["lower", "capitalize"])
@pytest.mark.parametrize("shape", HINT_LISTS)
def test_a_table_hint_is_cased_and_another_word_is_not(shape, keyword_case):
    for word in NOT_HINTS:
        out = fmt(shape.format(w=word), keyword_case=keyword_case)
        assert not out.declines, out.declines
        assert f"({word}" in out.text, out.text
    for word in HINTS:
        out = fmt(shape.format(w=word), keyword_case=keyword_case)
        if out.declines:
            continue                 # sqlglot does not read every hint everywhere
        cased = word.lower() if keyword_case == "lower" else word.capitalize()
        assert f"({cased}" in out.text, out.text


def test_a_hint_in_a_later_list_is_still_cased_beside_the_same_name_after_openxml():
    out = fmt(f"select * from {XML} with (Snapshot) join t with (Snapshot) on 1 = 1;")
    assert "with (Snapshot)" in out.text and "t with (snapshot)" in out.text, out.text


@pytest.mark.parametrize("before,word", [
    (f"select * from {XML} with (Customers);", "Customers"),
    (f"select * from {XML} with (Snapshot);", "Snapshot"),
    (f"select * from {XML} with (Customers) join t with (NoLock) on 1 = 1;", "Customers"),
    (f"if @x = 1 begin select * from {XML} with (Customers) end", "Customers"),
    (f"begin select * from {XML} with (Id int, Name varchar(10)); end", "Name"),
    ("select * from t with (Foo);", "Foo"),
    ("select * from t with (NoLock, Foo);", "Foo"),
    ("update t with (Customers) set a = 1;", "Customers"),
    ("select * from openjson(@j) with (Id int, Snapshot int);", "Snapshot"),
])
def test_the_guard_refuses_a_recased_name(before, word):
    assert guard(before, before.replace(word, word.lower(), 1)) is not None


@pytest.mark.parametrize("before,word", [
    ("select * from t with (NoLock);", "NoLock"),
    ("select * from t with (Foo, HoldLock);", "HoldLock"),
    (f"select * from {XML} with (Customers) join t with (NoLock) on 1 = 1;", "NoLock"),
    ("delete from t with (RowLock) where a = 1;", "RowLock"),
])
def test_the_guard_allows_a_recased_hint(before, word):
    assert guard(before, before.replace(word, word.lower(), 1)) is None


def test_a_stretch_of_kept_text_reads_the_same_words():
    """`region_keywords`, the reading of a query kept inside raw text."""
    sql = "select * from t with (NoLock, Foo)"
    found = tokenguard.region_keywords(sql, 0, len(sql), sqlglot.parse_one(sql, read="tsql"),
                                       0, "tsql")
    assert sql.index("NoLock") in found and sql.index("Foo") not in found


def test_a_listed_extra_keyword_does_not_recase_the_table():
    out = fmt(f"select * from {XML} with (Customers);", keyword_case="upper",
              extra_keywords=("customers",))
    assert "(Customers)" in out.text, out.text


@pytest.mark.parametrize("sql,kept", [
    (f"if exists (select * from {XML} with (Customers)) print 1;", "(Customers)"),
    ("if exists (select * from t with (Foo)) print 1;", "(Foo)"),
])
def test_a_condition_keeps_the_name_under_upper_too(sql, kept):
    """`upper` recased a word of the list in a control header (`(FOO)`)."""
    assert kept in fmt(sql, keyword_case="upper").text


def test_default_output_is_unchanged():
    assert fmt(f"select * from {XML} with (Customers);", keyword_case="upper").text == \
        "SELECT *\nFROM OPENXML(@h, '/a', 1) WITH (Customers);"
