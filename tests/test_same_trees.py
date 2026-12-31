"""`same_trees` decides the tree comparison without rendering either tree to a
string, and must decide exactly what comparing `repr` did.

The reference below IS the old comparison. Each pair is judged by both, over the
pinned cases and over single-edit variants of every statement in the fixtures
and samples: the edits are the kind a renderer bug makes (a case change in a
literal or a name, a number, an operator, a dropped argument), so a pair the old
comparison told apart must still be told apart.
"""
import re

import pytest
import sqlglot
from conftest import DIALECTS, FIXTURES, SAMPLES, load_pair

from sqlalign.equality import _statements, same_trees
from sqlalign.formatter import ast_equal
from sqlalign.splitter import split_statements


def reference(a: str, b: str, dialect: str) -> bool:
    return ([repr(e) for e in _statements(a, dialect)]
            == [repr(e) for e in _statements(b, dialect)])


def structural(a: str, b: str, dialect: str) -> bool:
    return same_trees(_statements(a, dialect), _statements(b, dialect))


PINNED = [
    ("select 'a'", "select 'A'", False),                      # a literal is case sensitive
    ("select 'a  b'", "select 'a b'", False),                 # and keeps its whitespace
    ("select a", "select A", False),                          # so is a bare name
    ('select "A"', 'select "a"', False),                      # and a quoted one
    ("select 1", "select 1.0", False),
    ("select 1", "select 2", False),
    ("select a from t where x in (1, 2)", "select a from t where x in (1, 2, 3)", False),
    ("select cast(a as int)", "select cast(a as bigint)", False),
    ("select a, b", "select b, a", False),
    ("select a from t", "select a from u", False),
    ("select a from t where x = 1", "select a from t where x <> 1", False),
    ("select a from t where x = 1 and y = 2", "select a from t where x = 1 or y = 2", False),
    ("select 1; select 2", "select 1", False),
    # The properties a renderer bug would break, each of which must compare unequal.
    ("select a from t order by a nulls first", "select a from t order by a nulls last", False),
    ("select sum(a) over (order by b rows between 1 preceding and current row) from t",
     "select sum(a) over (order by b rows between 2 preceding and current row) from t", False),
    ("select sum(a) over (order by b rows unbounded preceding) from t",
     "select sum(a) over (order by b range unbounded preceding) from t", False),
    ("select a from t union select a from u", "select a from t union all select a from u", False),
    ("with c as materialized (select 1 as a) select a from c",
     "with c as not materialized (select 1 as a) select a from c", False),
    ('select "a" from t', "select a from t", False),                  # the quoted flag
    ("select '1'", "select 1", False),                                # string against number
    ("select a.b from t", "select a from t", False),                  # Dot against Column
    ("select cast(a as varchar(10))", "select cast(a as varchar(20))", False),
    ("select cast(a as numeric(10, 2))", "select cast(a as numeric(10, 3))", False),
    ("select Myfunc(a)", "select MYFUNC(a)", False),                  # an unknown function's name
    ("select distinct a from t", "select a from t", False),
    ("select count(distinct a) from t", "select count(a) from t", False),
    ("select a -- one", "select a -- two", True),             # comments are not meaning
    ("select a  +  b", "select a + b", True),
    ("SELECT a FROM t", "select a from t", True),
]


@pytest.mark.parametrize(("a", "b", "expected"), PINNED)
def test_pinned_pairs_are_decided_as_the_string_comparison_decided_them(a, b, expected):
    assert reference(a, b, "postgres") is expected
    assert structural(a, b, "postgres") is expected


@pytest.mark.parametrize(("a", "b"), [
    ("select @Var", "select @VAR"),
    ("select @a = 1", "select @A = 1"),
])
def test_a_t_sql_variable_is_case_sensitive(a, b):
    assert not structural(a, b, "tsql")
    assert reference(a, b, "tsql") is False


@pytest.mark.parametrize("dialect", ["snowflake", "databricks"])
def test_a_json_key_is_case_sensitive(dialect):
    assert not structural("select v:name from t", "select v:NAME from t", dialect)


def test_a_very_deep_tree_does_not_exhaust_the_stack():
    deep = "select a from t where " + " and ".join(f"x{i} = {i}" for i in range(3000))
    assert structural(deep, deep, "postgres")
    assert not structural(deep, deep.replace("= 2999", "= 2998"), "postgres")


def test_a_tree_and_its_own_formatting_are_the_same_through_ast_equal():
    assert ast_equal("select a,b from t where c='x'", "SELECT a\n     , b\nFROM t\nWHERE c = 'x'",
                     "postgres")
    assert not ast_equal("select a from t where c='x'", "SELECT a FROM t WHERE c = 'X'", "postgres")


# One edit each: the first place it applies, or None when there is no such place.
EDITS = {
    "literal case": lambda s: re.sub(r"'([^'\n]*[a-z][^'\n]*)'",
                                     lambda m: "'" + m.group(1).swapcase() + "'", s, count=1),
    "literal gains a space": lambda s: re.sub(r"'([^'\n]+)'", r"'\1 '", s, count=1),
    "number": lambda s: re.sub(r"\b(\d)\b", lambda m: str((int(m.group(1)) + 1) % 10), s, count=1),
    "quoted name case": lambda s: re.sub(r'"([^"\n]*[A-Za-z][^"\n]*)"',
                                         lambda m: '"' + m.group(1).swapcase() + '"', s, count=1),
    "name case": lambda s: re.sub(r"\b([a-z]{3,})\.([a-z]+)\b", r"\1.\2_", s, count=1),
    "comparison": lambda s: s.replace(" = ", " <> ", 1),
    "and to or": lambda s: re.sub(r"\band\b", "or", s, count=1, flags=re.IGNORECASE),
    "join kind": lambda s: re.sub(r"\bleft join\b", "inner join", s, count=1, flags=re.IGNORECASE),
    "desc": lambda s: re.sub(r"\basc\b", "desc", s, count=1, flags=re.IGNORECASE),
    "distinct": lambda s: re.sub(r"\bselect\b", "select distinct", s, count=1, flags=re.IGNORECASE),
    "none": lambda s: s,
}


def _variants():
    for sid in SAMPLES:
        dialect = DIALECTS.get(sid, "postgres")
        for stmt in split_statements(load_pair(sid)[0], dialect):
            yield sid, dialect, stmt
    for path in sorted((FIXTURES / "docs").rglob("*.sql")):
        for stmt in split_statements(path.read_text(), "postgres"):
            yield path.name, "postgres", stmt


def test_structural_and_string_comparison_agree_on_every_fixture_statement_and_edit():
    judged = {True: 0, False: 0}
    for name, dialect, stmt in _variants():
        for label, edit in EDITS.items():
            edited = edit(stmt)
            try:
                old = reference(stmt, edited, dialect)
            except (sqlglot.errors.ParseError, sqlglot.errors.TokenError):
                continue
            assert structural(stmt, edited, dialect) is old, (name, label, stmt)
            judged[old] += 1
    # Not vacuous: plenty of edits change the tree and plenty do not.
    assert judged[False] > 100
    assert judged[True] > 100
