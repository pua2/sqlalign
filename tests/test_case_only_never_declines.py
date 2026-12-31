"""A difference of case alone never declines a statement.

Writing a word in lower case instead of upper case changes nothing the formatter
reads, so it must not change what the formatter does: the statement formats the
same, or it is declined for a reason that names a construct, never because the
layout's casing and the token guard's word lists disagree (`token changed`).

The lists are `keywords.py` and `builtins.py`: every word in them, every
dialect, in each position the layout cases a word in.
"""
import pytest

from sqlalign import builtins
from sqlalign.casing import is_table_function
from sqlalign.formatter import format_sql
from sqlalign.keywords import KEYWORDS

DIALECTS = tuple(KEYWORDS)

# A word where each of the layout's casings can land it: a function name, a type,
# a column's type, a type's length (`varchar(max)`), a bare value (`sysdate`), a table
# function (only for a built-in that returns rows), a sampling method, and (T-SQL) a
# variable's type.
TABLE_CALL = "select a from {w}(a, 'x') q\n"
TEMPLATES = (
    "select {w}(a) as v from t\n",
    "select cast(a as {w}) as v from t\n",
    "create table t (a {w})\n",
    "create table t (a varchar({w}))\n",
    "select {w} as v from t\n",
    TABLE_CALL,
    "select a from t tablesample {w} (10)\n",
)
CALL = TEMPLATES[0]
SPECIFIC = {
    "tsql": ("declare @a {w}(10)\n", "declare @a as {w}(10) = 'x'\n"),
}


def words(dialect):
    functions = (builtins.TSQL if dialect == "tsql"
                 else builtins.SUPPLEMENT.get(dialect, frozenset()))
    return sorted(KEYWORDS[dialect] | functions)


def cases():
    for dialect in DIALECTS:
        for word in words(dialect):
            yield dialect, word


def declines(result):
    return [w for w in result.warnings if "token changed" in w]


def fmt(sql, dialect):
    """`format_sql`, which never raises: a call sqlglot cannot read is a decline."""
    return format_sql(sql, dialect)


@pytest.mark.parametrize("dialect", DIALECTS)
def test_a_case_only_difference_never_declines(dialect):
    broken = []
    for word in words(dialect):
        for template in (*TEMPLATES, *SPECIFIC.get(dialect, ())):
            if template == TABLE_CALL and not is_table_function(word, dialect):
                continue         # any other call in FROM is the author's own function
            lower = fmt(template.format(w=word.lower()), dialect)
            if not declines(lower):
                continue
            upper = fmt(template.format(w=word.upper()), dialect)
            if isinstance(upper, type) or not declines(upper):
                broken.append((word, template, declines(lower)[0][:90]))
    assert not broken, f"{len(broken)}: {broken[:12]}"


@pytest.mark.parametrize("dialect", DIALECTS)
def test_a_called_built_in_formats_the_same_in_either_case(dialect):
    from sqlalign.casing import is_builtin_function

    broken = []
    for word in words(dialect):
        if not is_builtin_function(word, dialect):
            continue
        lower, upper = (fmt(CALL.format(w=w), dialect) for w in (word.lower(), word.upper()))
        same = ([w.casefold() for w in lower.warnings] == [w.casefold() for w in upper.warnings]
                and (lower.warnings or lower.text == upper.text))
        if not same:
            broken.append(word)
    assert not broken, f"{len(broken)}: {broken[:12]}"
