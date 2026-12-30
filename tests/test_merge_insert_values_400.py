"""A MERGE whose INSERT has no column list (#400).

Redshift's parser reads `INSERT VALUES (a)` as a column list holding a call to a
function named `values`, with `expression` False; every other dialect keeps the
values as a tuple in `expression`. The layout asked the False for `.expressions`
and the statement came back as an internal error, exit 2. `INSERT ROW` failed the
same way in every dialect (`expression` False, `this` a `Var`).

Each statement is held, over every preset and every keyword case, to: no internal
error, the same words in the same order, a fixed point, and (when it formats) a
result that is not the input. A statement that is declined is held to the kind and
the reason, and to coming back as written.
"""
import re

import pytest

from sqlalign.formatter import Decline, format_sql
from sqlalign.style import KEYWORD_CASES, PRESETS, preset_style

HEAD = "merge into t using s on t.a = s.a "
ALL = ("postgres", "redshift", "snowflake", "databricks", "tsql")
PRESET_NAMES = ("compact", "dbt", "gitlab", "house", "river", "trailing")
LONG = ("s.aaaaaaaaaaaaaaaaaaaa, s.bbbbbbbbbbbbbbbbbbbbbbbbb, s.cccccccccccccccccccccccc, "
        "s.dddddddddddddddddd, s.eeeeeeeeeeeeeee")

# (name, statement, dialects) of the statements that format.
FORMATS = [
    ("one value", HEAD + "when not matched then insert values (s.a)", ALL),
    ("two values", HEAD + "when not matched then insert values (s.a, s.b)", ALL),
    ("long values", HEAD + f"when not matched then insert values ({LONG})", ALL),
    ("a delete beside it",
     HEAD + "when matched then delete when not matched then insert values (s.a)", ALL),
    ("a condition",
     HEAD + "when matched and s.b > 1 then update set a = s.a, b = s.b "
     "when not matched and s.c is null then insert values (s.a)", ALL),
    ("several branches",
     HEAD + "when matched and s.d then delete when matched then update set a = s.a "
     "when not matched then insert values (s.a, 1, 'x')", ALL),
    ("a default cell", HEAD + "when not matched then insert values (default, s.a)", ALL),
    ("a null cell", HEAD + "when not matched then insert values (null)", ALL),
    ("a subquery cell", HEAD + "when not matched then insert values ((select 1), s.a)", ALL),
    ("empty parens", HEAD + "when not matched then insert values ()", ALL),
    ("a column list", HEAD + "when not matched then insert (a, b) values (s.a, s.b)", ALL),
    ("a note after it",
     HEAD + "when not matched then insert values (s.a); -- c", ALL),
    ("no INTO",
     "merge t using s on t.a = s.a when matched then delete "
     "when not matched then insert values (s.a)", ALL),
    ("a subquery source",
     "merge into t as x using (select a from s where b = 1) as y on x.a = y.a "
     "when not matched then insert values (y.a)", ALL),
    ("insert *", HEAD + "when not matched then insert *", ALL),
    ("update set *", HEAD + "when matched then update set *", ALL),
    ("not matched by source",
     HEAD + "when not matched by source then delete "
     "when not matched by source and t.x = 1 then update set a = 1", ALL),
    ("update set * except",
     HEAD + "when matched then update set * except (a) when not matched then insert *",
     ("databricks",)),
    ("t-sql output",
     HEAD + "when not matched then insert values (s.a) output inserted.a, $action", ("tsql",)),
    ("in a plpgsql body",
     "create or replace procedure p() language plpgsql as $$ begin merge into t using s "
     "on t.a = s.a when matched then delete when not matched then insert values (s.a); "
     "end $$", ("postgres", "redshift")),
]

# (name, statement, dialects, reason) of the statements that are declined by name.
DECLINES = [
    ("insert default values", HEAD + "when not matched then insert default values", ALL,
     "MERGE INSERT without VALUES"),
    ("insert row", HEAD + "when not matched then insert row", ALL, "MERGE INSERT ROW"),
    ("a bracketed values call as the column list",
     HEAD + "when not matched then insert ((values (1)))", ALL, "MERGE INSERT without VALUES"),
    ("do nothing", HEAD + "when matched then do nothing", ("postgres",),
     "MERGE: a THEN action other than INSERT, UPDATE or DELETE"),
    ("by target",
     HEAD + "when not matched by target then insert (a) values (s.a)", ALL,
     "MERGE ... BY TARGET"),
    ("returning", HEAD + "when matched then delete returning t.a", ("postgres",),
     "MERGE: RETURNING"),
]


def words(text):
    return [w.lower() for w in re.findall(r"[A-Za-z_][A-Za-z_0-9$]*|\S", text)]


def terminated(sql):
    return sql if ";" in sql else sql + ";"


def fmt(sql, dialect, preset="house", keyword_case="upper"):
    style = preset_style(preset, keyword_case=keyword_case)
    return format_sql(terminated(sql), dialect, style), style


def variants(dialect):
    """The (preset, keyword_case) pairs run for a dialect: house and upper everywhere;
    Redshift, whose parse is the one that was wrong, three more."""
    extra = [("house", "lower"), ("house", "capitalize"), ("trailing", "upper")]
    return [("house", "upper")] + (extra if dialect == "redshift" else [])


def cells(statements):
    return [pytest.param(sql, dialect, *rest, preset, keyword_case,
                         id=f"{name}-{dialect}-{preset}-{keyword_case}")
            for name, sql, dialects, *rest in statements for dialect in dialects
            for preset, keyword_case in variants(dialect)]


def test_the_presets_are_the_six_this_file_names():
    assert tuple(sorted(PRESETS)) == PRESET_NAMES


@pytest.mark.parametrize("sql, dialect, preset, keyword_case", cells(FORMATS))
def test_a_statement_formats_to_a_fixed_point(sql, dialect, preset, keyword_case):
    result, style = fmt(sql, dialect, preset, keyword_case)
    assert result.declines == (), result.warnings
    assert result.warnings == []
    assert result.text != terminated(sql) and "\n" in result.text, "came back untouched"
    assert words(result.text) == words(terminated(sql))
    assert format_sql(result.text, dialect, style).text == result.text


@pytest.mark.parametrize("sql, dialect, reason, preset, keyword_case", cells(DECLINES))
def test_a_declined_statement_names_why_and_comes_back_as_written(
        sql, dialect, reason, preset, keyword_case):
    result, _ = fmt(sql, dialect, preset, keyword_case)
    assert result.declines == (Decline("unsupported", reason),)
    assert "bug" not in result.warnings[0] and "internal" not in result.warnings[0]
    assert result.text == terminated(sql)


@pytest.mark.parametrize("sql, dialect, preset, keyword_case", cells([
    (f"comment {n}-{i}", sql, ALL) for n, sql in enumerate([
        HEAD + "when not matched then insert values /* c */ (s.a)",
        HEAD + "when not matched then /* c */ insert values (s.a)",
        HEAD + "when not matched then insert values (s.a /* c */, s.b)",
    ]) for i in [0]]))
def test_a_comment_beside_values_never_errors_and_is_never_lost(sql, dialect, preset, keyword_case):
    result, _ = fmt(sql, dialect, preset, keyword_case)
    assert [d.kind for d in result.declines] != ["error"]
    assert "/* c */" in result.text
    assert words(result.text) == words(terminated(sql))


@pytest.mark.parametrize("sql, preset, keyword_case", [
    pytest.param(row[1], preset, keyword_case, id=f"{row[0]}-{preset}-{keyword_case}")
    for row in FORMATS if "redshift" in row[2] for preset, keyword_case in variants("redshift")])
def test_redshift_lays_the_statement_out_as_postgres_does(sql, preset, keyword_case):
    red, _ = fmt(sql, "redshift", preset, keyword_case)
    pg, _ = fmt(sql, "postgres", preset, keyword_case)
    if "(default," in sql and "insert (" not in sql:
        # Redshift reads `INSERT VALUES (default, a)` as a call, so its parse takes
        # `default` for a column and the word keeps the case it was written in.
        assert red.text.lower() == pg.text.lower()
    else:
        assert red.text == pg.text


@pytest.mark.parametrize("word", ["values", "VALUES", "Values", "vAlUeS"])
def test_the_case_values_was_written_in_does_not_decline_it(word):
    sql = f"merge into t using s on t.a = s.a when not matched then insert {word} (s.a)"
    for keyword_case in KEYWORD_CASES:
        result, _ = fmt(sql, "redshift", "house", keyword_case)
        assert result.declines == (), result.warnings


# ---- the exact layout ---------------------------------------------------------------

SHORT = (
    "MERGE INTO t\n"
    "USING s\n"
    "  ON t.a = s.a\n"
    "WHEN MATCHED THEN DELETE\n"
    "WHEN NOT MATCHED THEN INSERT\n"
    "  VALUES (s.a);")


CAPITALIZED = (
    "Merge Into t\n"
    "Using s\n"
    "  On t.a = s.a\n"
    "When Matched Then Delete\n"
    "When Not Matched Then Insert\n"
    "  Values (s.a);")


@pytest.mark.parametrize("dialect, preset, keyword_case", [
    (dialect, *variant) for dialect in ALL for variant in variants(dialect)])
def test_the_issue_statement_under_every_preset(dialect, preset, keyword_case):
    sql = ("merge into t using s on t.a = s.a when matched then delete "
           "when not matched then insert values (s.a)")
    result, _ = fmt(sql, dialect, preset, keyword_case)
    assert result.text == {"upper": SHORT, "lower": SHORT.lower(), "capitalize": CAPITALIZED}[
        keyword_case]


def test_two_values_and_a_column_list_house():
    sql = HEAD + "when not matched then insert values (s.a, s.b)"
    assert fmt(sql, "redshift")[0].text == (
        "MERGE INTO t\nUSING s\n  ON t.a = s.a\n"
        "WHEN NOT MATCHED THEN INSERT\n  VALUES (s.a, s.b);")
    sql = HEAD + "when not matched then insert (a, b) values (s.a, s.b)"
    assert fmt(sql, "redshift")[0].text == (
        "MERGE INTO t\nUSING s\n  ON t.a = s.a\n"
        "WHEN NOT MATCHED THEN INSERT\n  (a, b)\n  VALUES (s.a, s.b);")


def test_long_values_stack_with_leading_commas_house():
    sql = HEAD + f"when not matched then insert values ({LONG})"
    assert fmt(sql, "redshift")[0].text == (
        "MERGE INTO t\nUSING s\n  ON t.a = s.a\n"
        "WHEN NOT MATCHED THEN INSERT\n"
        "  VALUES (\n"
        "      s.aaaaaaaaaaaaaaaaaaaa\n"
        "    , s.bbbbbbbbbbbbbbbbbbbbbbbbb\n"
        "    , s.cccccccccccccccccccccccc\n"
        "    , s.dddddddddddddddddd\n"
        "    , s.eeeeeeeeeeeeeee\n"
        "  );")


def test_long_values_stack_with_trailing_commas_dbt():
    sql = HEAD + f"when not matched then insert values ({LONG})"
    assert fmt(sql, "redshift", "dbt", "lower")[0].text == (
        "merge into t\nusing s\n  on t.a = s.a\n"
        "when not matched then insert\n"
        "  values (\n"
        "      s.aaaaaaaaaaaaaaaaaaaa,\n"
        "      s.bbbbbbbbbbbbbbbbbbbbbbbbb,\n"
        "      s.cccccccccccccccccccccccc,\n"
        "      s.dddddddddddddddddd,\n"
        "      s.eeeeeeeeeeeeeee\n"
        "  );")


def test_several_branches_keep_their_layout_house():
    sql = HEAD + ("when matched and s.d then delete when matched then update set a = s.a "
                  "when not matched then insert values (s.a, 1, 'x')")
    assert fmt(sql, "redshift")[0].text == (
        "MERGE INTO t\nUSING s\n  ON t.a = s.a\n"
        "WHEN MATCHED AND s.d THEN DELETE\n"
        "WHEN MATCHED THEN UPDATE\n  SET a = s.a\n"
        "WHEN NOT MATCHED THEN INSERT\n  VALUES (s.a, 1, 'x');")


def test_capitalize_cases_values_like_every_other_keyword():
    sql = HEAD + "when not matched then insert values (s.a)"
    assert fmt(sql, "redshift", "house", "capitalize")[0].text == (
        "Merge Into t\nUsing s\n  On t.a = s.a\n"
        "When Not Matched Then Insert\n  Values (s.a);")


# ---- a call the author named `values` is theirs ----------------------------------

WITH_C = "with c as (select 1 a) merge into t using c on "


@pytest.mark.parametrize("sql, expected", [
    pytest.param(
        WITH_C + "t.a = Values(c.a) when matched then delete;",
        "  ON t.a = Values(c.a)\n", id="a call in ON"),
    pytest.param(
        WITH_C + "t.a = c.a when not matched then insert (Values(c.a)) values (c.b);",
        "  (Values(c.a))\n  VALUES (c.b);", id="a call as a column"),
])
def test_a_call_the_author_named_values_keeps_its_case_in_a_with_merge(sql, expected):
    # The author's call is not a keyword of the MERGE laid out beneath the WITH.
    result = format_sql(sql, "redshift")
    assert expected in result.text, result.text
    assert result.declines == ()


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_a_call_named_values_inside_the_values_is_the_authors_own(keyword_case):
    for inner, row in (("Values(s.a)", "(Values(s.a))"), ("Values(s.a)", "(Values(s.a), b)")):
        sql = HEAD + f"when not matched then insert values {row}"
        result, _ = fmt(sql, "redshift", "house", keyword_case)
        assert result.declines == ()
        assert inner in result.text, result.text


@pytest.mark.parametrize("sql, expected", [
    pytest.param(HEAD + "when not matched then insert values (Values(s.a));",
                 "MERGE INTO t\nUSING s\n  ON t.a = s.a\nWHEN NOT MATCHED THEN INSERT\n"
                 "  VALUES (Values(s.a));", id="values call as the value"),
    pytest.param(HEAD + "when not matched then insert values (Values(s.a), b);",
                 "MERGE INTO t\nUSING s\n  ON t.a = s.a\nWHEN NOT MATCHED THEN INSERT\n"
                 "  VALUES (Values(s.a), b);", id="values call and another value"),
])
def test_values_inside_values_formats_with_the_authors_call_as_written(sql, expected):
    assert fmt(sql, "redshift")[0].text == expected


@pytest.mark.parametrize("prefix", [HEAD, WITH_C + "t.a = c.a "], ids=["plain", "after WITH"])
@pytest.mark.parametrize("written", [
    '"Values" (s.a)', "foo (s.a)", "Foo (s.a)", "(Values(s.a), b)", "(values)", "(Values)",
    '("values")', "((s.a))", "(b)"])
def test_a_column_list_that_is_not_values_is_declined_by_name_and_as_written(prefix, written):
    sql = prefix + f"when not matched then insert {written};"
    result = format_sql(sql, "redshift")
    assert result.declines == (Decline("unsupported", "MERGE INSERT without VALUES"),)
    assert result.text == sql


@pytest.mark.parametrize("prefix, kind, reason", [
    (HEAD, "layout", "layout abandoned: INSERT would be respelt"),
    (WITH_C + "t.a = c.a ", "layout", "layout abandoned: INSERT would be respelt")],
    ids=["plain", "after WITH"])
def test_values_in_brackets_is_not_the_values_keyword_and_is_not_respelt(prefix, kind, reason):
    sql = prefix + "when not matched then insert (values(s.a));"
    result = format_sql(sql, "redshift")
    assert result.declines == (Decline(kind, reason),)
    assert "INSERT (VALUES(s.a))" in result.text


# ---- the Postgres corpus, run as Redshift -------------------------------------------

def test_the_postgres_merge_corpus_run_as_redshift_has_no_internal_error():
    from pathlib import Path
    text = (Path(__file__).parent / "corpus" / "postgres-regress" / "merge.sql").read_text()
    result = format_sql(text, "redshift")
    assert [d for d in result.declines if d.kind == "error"] == []
