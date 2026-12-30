"""A MERGE after a WITH clause (#405).

`_merge_verb` read `INTO` as the statement's second token, which after `WITH` is the
CTE's name, so it printed `MERGE` alone and the token guard declined the layout; the
keyword-case fallback then left the `DELETE` of `THEN DELETE` as written, because
sqlglot keeps it as a `Var` and a `Var` reads as a name.

Each statement is held, over the dialects that parse it, to: laid out with the CTEs above
the MERGE, `INTO` exactly when written, the MERGE laid out as it is without the WITH, the
same words in the same order, and a fixed point. A MERGE that still falls back has its
`DELETE` cased by where it stands, not by its spelling.
"""
import re

import pytest
import sqlglot

from sqlalign.formatter import format_sql
from sqlalign.style import KEYWORD_CASES, PRESETS, preset_style

ALL = ("postgres", "tsql", "snowflake", "databricks", "redshift")
ON = " using c on t.a = c.a when matched then delete"

# (name, the WITH clause, the MERGE, dialects)
STATEMENTS = [
    ("into", "with c as (select 1 a) ", "merge into t" + ON, ALL),
    ("no into", "with c as (select 1 a) ", "merge t" + ON, ALL),
    ("two ctes", "with c as (select 1 a), d as (select 2 b) ", "merge into t" + ON, ALL),
    ("two ctes no into", "with c as (select 1 a), d as (select 2 b) ", "merge t" + ON, ALL),
    ("recursive",
     "with recursive c(a) as (select 1 union all select a + 1 from c where a < 3) ",
     "merge into t" + ON, ("postgres", "snowflake", "databricks", "redshift")),
    ("nested", "with c as (with d as (select 1 a) select a from d) ", "merge into t" + ON, ALL),
    ("a name is merge", "with merge as (select 1 a) ", "merge into t using merge on t.a = merge.a"
     " when matched then delete", ALL),
    ("a name is merge no into", "with merge as (select 1 a) ",
     "merge t using merge on t.a = merge.a when matched then delete", ALL),
    ("a name is into", 'with "into" as (select 1 a) ', 'merge into t using "into" on 1 = 1'
     " when matched then delete", ("postgres", "tsql", "snowflake", "redshift")),
    ("a name is delete", "with delete as (select 1 a) ", "merge into t using delete on 1 = 1"
     " when matched then delete", ("postgres", "tsql", "snowflake", "redshift")),
    ("an alias is merge", "with c as (select * from (select 1 a) merge) ",
     "merge into t" + ON, ("postgres", "snowflake", "databricks", "redshift")),
    ("a target named into", "with c as (select 1 a) ", 'merge "into"' + ON,
     ("postgres", "tsql", "snowflake", "redshift")),
    ("a column list", "with c(a) as (select 1) ", "merge into t" + ON, ALL),
    ("update and insert", "with c as (select 1 a) ", "merge into t using c on t.a = c.a "
     "when matched then update set b = c.a when not matched then insert values (c.a)", ALL),
]

# MERGEs that still fall back to casing their keywords, in a dialect with no LIMIT or `::`.
FALLBACKS = [
    ("limit", "merge into t using (select a from x limit 1) s on t.a = s.a "
     "when matched then delete"),
    ("with and limit", "with c as (select a from x limit 1) merge into t using c "
     "on t.a = c.a when matched then delete"),
    ("a column named delete", "merge into t using (select a from x limit 1) s "
     "on t.delete = s.a when matched then delete"),
    ("two deletes", "merge into t using (select a from x limit 1) s on t.a = s.a "
     "when matched and s.b then delete when matched then delete"),
    ("a name is merge", "with merge as (select a from x limit 1) merge t using merge "
     "on t.a = merge.a when matched then delete"),
]


def words(text):
    return [w.lower() for w in re.findall(r"[A-Za-z_][A-Za-z_0-9$]*|\S", text)]


def fmt(sql, dialect, preset="house", keyword_case="upper"):
    style = preset_style(preset, keyword_case=keyword_case)
    return format_sql(sql.rstrip(";") + ";", dialect, style), style


def variants(dialect):
    """Every preset and keyword case for Postgres and T-SQL, where the ticket was seen;
    elsewhere the house style in two cases."""
    if dialect in ("postgres", "tsql"):
        return [(p, k) for p in sorted(PRESETS) for k in KEYWORD_CASES]
    return [("house", "upper"), ("house", "lower")]


def cells(rows, every=False):
    return [pytest.param(name, with_, merge, dialect, preset, keyword_case,
                         id=f"{name}-{dialect}-{preset}-{keyword_case}")
            for name, with_, merge, dialects in rows for dialect in dialects
            for preset, keyword_case in (variants(dialect) if every else [("house", "upper")])]


def test_the_sqlglot_in_use_is_named(request):
    print(f"sqlglot {sqlglot.__version__}")
    assert sqlglot.__version__


COLUMNS = "name, with_, merge, dialect, preset, keyword_case"


@pytest.mark.parametrize(COLUMNS, cells(STATEMENTS[:2], every=True))
def test_the_issue_statement_under_every_preset_and_case(
        name, with_, merge, dialect, preset, keyword_case):
    check(with_, merge, dialect, preset, keyword_case)


@pytest.mark.parametrize(COLUMNS, cells(STATEMENTS[2:]))
def test_the_other_shapes(name, with_, merge, dialect, preset, keyword_case):
    check(with_, merge, dialect, preset, keyword_case)


@pytest.mark.parametrize(COLUMNS, [
    pytest.param(*row[:3], dialect, "house", "lower", id=f"{row[0]}-{dialect}-house-lower")
    for row in STATEMENTS[2:] for dialect in row[3] if dialect not in ("postgres", "tsql")])
def test_the_other_dialects_in_lower_case(name, with_, merge, dialect, preset, keyword_case):
    check(with_, merge, dialect, preset, keyword_case)


def check(with_, merge, dialect, preset, keyword_case):
    result, style = fmt(with_ + merge, dialect, preset, keyword_case)
    assert result.declines == (), result.warnings
    assert result.warnings == []
    assert words(result.text) == words(with_ + merge + ";")
    assert format_sql(result.text, dialect, style).text == result.text
    bare, _ = fmt(merge, dialect, preset, keyword_case)
    assert bare.declines == ()
    # The CTEs sit above the MERGE, which is laid out as it is without them.
    assert result.text.endswith("\n\n" + bare.text), result.text
    head = result.text[:-len(bare.text)]
    assert head.lstrip().lower().startswith("with") and not head.rstrip().endswith(";")
    # `INTO` is kept exactly when written.
    verb = bare.text.split("\n", 1)[0].lower()
    assert verb.startswith("merge into ") == merge.lower().startswith("merge into ")


@pytest.mark.parametrize("dialect", ["postgres", "tsql", "snowflake"])
def test_a_note_after_the_statement_and_one_before_the_with_are_kept(dialect):
    for sql in ["with c as (select 1 a) merge into t" + ON + "; -- n",
                "-- n\nwith c as (select 1 a) merge into t" + ON]:
        result, style = fmt(sql, dialect)
        assert "-- n" in result.text
        assert format_sql(result.text, dialect, style).text == result.text
        assert "DELETE" in result.text


@pytest.mark.parametrize("name, sql", FALLBACKS)
@pytest.mark.parametrize("preset, keyword_case", [
    (p, k) for p in ("house", "river") for k in KEYWORD_CASES])
def test_a_merge_that_falls_back_has_its_delete_cased(name, sql, preset, keyword_case):
    result, style = fmt(sql, "tsql", preset, keyword_case)
    assert [d.kind for d in result.declines] == ["layout"], result.declines
    assert "keywords cased only" in result.warnings[0]
    fold = {"upper": str.upper, "lower": str.lower, "preserve": lambda s: s,
            "capitalize": str.capitalize}[keyword_case]
    written = len(re.findall(r"then delete", sql))
    assert len(re.findall(rf"(?<![.\w]){fold('then')} {fold('delete')}\b", result.text)) == written
    assert words(result.text) == words(sql + ";")
    assert format_sql(result.text, "tsql", style).text == result.text
    # A name spelt `delete` keeps the case it was written in.
    assert ("t.delete" in result.text) == ("t.delete" in sql)


def test_a_text_the_tree_does_not_describe_is_not_cased_by_position():
    """The tree holds one `THEN DELETE` and the text two, so which one the tree means is
    unknown: neither is taken for grammar, and both keep the case they were written in."""
    from sqlalign import sourcecase

    one = "merge into t using s on t.a = s.a when matched then delete"
    two = one + " when not matched by source then delete"
    node = sqlglot.parse_one(one, read="tsql")
    assert sourcecase.recase(one, node, "tsql", "upper").endswith("THEN DELETE")
    assert sourcecase.recase(two, node, "tsql", "upper").count("DELETE") == 0


TSQL_LIMIT = "merge into t using (select a from x limit 1) s on t.a = s.a "


def test_a_case_in_a_branch_condition_does_not_hide_its_delete():
    sql = TSQL_LIMIT + "when matched and case when s.a = 1 then 1 end = 1 then delete"
    result, _ = fmt(sql, "tsql")
    assert [d.kind for d in result.declines] == ["layout"]
    assert result.text.endswith("THEN DELETE;"), result.text


@pytest.mark.parametrize("dialect, source", [("snowflake", "(select top 1 a from x)"),
                                              ("redshift", "(select top 1 a from x)")])
def test_a_delete_inside_a_case_is_a_name_and_keeps_its_case(dialect, source):
    sql = (f"merge into t using {source} s on t.a = s.a "
           "when matched and case when s.a = 1 then 1 end = 1 then delete "
           "when not matched then insert (a) values (case when not s.b then delete end)")
    result, style = fmt(sql, dialect)
    assert [d.kind for d in result.declines] == ["layout"], result.declines
    assert "THEN DELETE WHEN NOT MATCHED" in result.text
    assert "THEN delete END" in result.text
    assert format_sql(result.text, dialect, style).text == result.text


@pytest.mark.parametrize("dialect", ("postgres", "snowflake", "databricks", "redshift"))
def test_a_source_aliased_merge_is_not_taken_for_the_verb(dialect):
    sql = "merge into t using (select 1 a) merge on t.a = merge.a when matched then delete"
    result, style = fmt(sql, dialect)
    assert result.declines == (), result.warnings
    assert result.text.startswith("MERGE INTO t\nUSING (SELECT 1 a) merge\n  ON t.a = merge.a\n")
    assert format_sql(result.text, dialect, style).text == result.text
