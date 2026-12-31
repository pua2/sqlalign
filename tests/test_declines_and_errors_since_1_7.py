"""Statements that 1.7.0 declined or failed on, and that are not constructs the
layout lacks: a casing disagreement between layout and guard, an apostrophe read
as a string, a statement shape the layout did not expect.

Each case is generic SQL. A decline would read `unsupported construct` or
`formatting would change semantics`; an internal error `internal formatter error`.
"""
from dataclasses import replace

import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE


def run(sql, dialect="postgres"):
    result = format_sql(sql, dialect)
    assert result.warnings == [], result.warnings
    return result.text


def stable(sql, dialect="postgres"):
    """The formatted text, which formatting again leaves as it is."""
    out = run(sql, dialect)
    assert run(out, dialect) == out
    return out


def procedure(body, declare=""):
    return f"create procedure app.p() language plpgsql as $$\n{declare}begin\n{body}\nend;\n$$;\n"


# ---- R5: `DELETE t WHERE ...` (T-SQL's FROM is optional) ----

def test_delete_without_from_formats_and_keeps_its_shape():
    assert stable("DELETE t WHERE a = 1\n", "tsql") == "DELETE t\nWHERE a = 1\n"


def test_delete_without_from_lower_case():
    assert stable("delete t where a = 1\n", "tsql") == "DELETE t\nWHERE a = 1\n"


def test_delete_without_from_or_where():
    assert stable("delete t\n", "tsql") == "DELETE t\n"


def test_delete_without_from_inside_a_procedure():
    out = stable("create procedure dbo.p as\nbegin\ndelete t where a = 1\nend\n", "tsql")
    assert "DELETE t\n" in out and "FROM" not in out


def test_delete_with_from_is_unchanged_in_shape():
    assert "DELETE t\nFROM dbo.t t" in stable("delete t from dbo.t t join u on t.a = u.a\n", "tsql")


# ---- P3d, P3e, R4, R19: a case-only difference in a known word ----

@pytest.mark.parametrize("sql", [
    "create temporary table t (a varchar(max));\n",
    "create temp table t as select sysdate as inserted_at from s;\n",
])
def test_redshift_lower_case_max_and_sysdate_format(sql):
    assert format_sql(sql, "redshift").warnings == []


def test_lower_case_max_in_a_body_statement():
    out = stable(procedure("create temp table x as select cast(a as varchar(max)) as v from t;"),
                 "redshift")
    assert "VARCHAR(MAX)" in out


def test_lower_case_max_in_a_body_declaration():
    out = stable(procedure("v := 1;", "declare v varchar(max);\n"), "redshift")
    assert "DECLARE\n  v VARCHAR(" in out


def test_a_variable_named_like_a_built_in_is_not_recased_in_a_body():
    sql = procedure("if max > 1 then delete from t; end if;", "declare max int;\n")
    out = format_sql(sql, "postgres")
    assert "max > 1" in out.text


def test_lower_case_max_formats_in_each_position():
    out = stable("declare @s nvarchar(max)\n", "tsql")
    assert out == "DECLARE @s NVARCHAR(MAX)\n"


@pytest.mark.parametrize("call", ["openquery([srv-01], 'select a from t')",
                                  "openrowset('SQLNCLI', 'x', 'select 1')",
                                  "string_split(@s, ',')", "containstable(t, a, 'x')"])
def test_a_built_in_table_function_is_cased(call):
    out = stable(f"select a from {call} q\n", "tsql")
    assert f"FROM {call.split('(')[0].upper()}(" in out


def test_an_authors_table_function_keeps_its_case():
    assert "FROM my_func(1)" in stable("select a from my_func(1) q\n", "tsql")


def test_a_built_in_table_function_is_lower_with_the_lower_style():
    out = format_sql("SELECT a FROM STRING_SPLIT(@s, ',') s\n", "tsql",
                     replace(HOUSE, keyword_case="lower"))
    assert out.warnings == [] and "from string_split(" in out.text


def test_declare_keeps_the_as_the_author_wrote():
    out = stable("declare @a as varchar(10) = 'x'\n", "tsql")
    assert out == "DECLARE @a AS VARCHAR(10) = 'x'\n"


def test_declare_without_as_gains_none():
    assert stable("declare @a varchar(10) = 'x'\n", "tsql") == "DECLARE @a VARCHAR(10) = 'x'\n"


def test_declare_list_keeps_as_per_variable():
    out = stable("declare @a as int, @b int, @c AS date = '2020-01-01'\n", "tsql")
    assert "@a AS INT" in out and "@b INT" in out and "@c AS DATE" in out


# ---- P8s, P8t ----

def test_tablesample_bernoulli_lower_case():
    out = stable("select order_id from orders tablesample bernoulli (10);\n")
    assert "TABLESAMPLE BERNOULLI (10)" in out


def test_copy_format_as_parquet_keeps_its_as():
    out = stable("copy app.orders from 's3://example-bucket/orders/' "
                 "iam_role 'arn:aws:iam::123456789012:role/loader' format as parquet;\n",
                 "redshift")
    assert "FORMAT AS PARQUET" in out


def test_copy_format_without_as_gains_none():
    out = stable("copy app.orders from 's3://example-bucket/orders/' "
                 "iam_role 'arn:aws:iam::123456789012:role/loader' format parquet;\n", "redshift")
    assert " AS " not in out.split("IAM_ROLE")[1]


# ---- P3f: OFFSET before LIMIT stays before ----

def test_offset_before_limit_keeps_its_order():
    out = stable("select a from t order by a offset 5 limit 1;\n")
    assert out.endswith("OFFSET 5 LIMIT 1;\n")


def test_limit_before_offset_keeps_its_order():
    assert stable("select a from t order by a limit 1 offset 5;\n").endswith("LIMIT 1 OFFSET 5;\n")


def test_offset_alone_and_limit_alone():
    assert stable("select a from t offset 5;\n").endswith("OFFSET 5;\n")
    assert stable("select a from t limit 5;\n").endswith("LIMIT 5;\n")


def test_a_subquerys_order_does_not_decide_the_outer_order():
    out = stable("select a from (select a from t offset 1 limit 2) x limit 3 offset 4;\n")
    assert "LIMIT 3 OFFSET 4" in out


def test_the_outer_order_is_found_after_a_subquery_in_the_other_order():
    out = stable("select a from (select a from t limit 2 offset 1) x offset 4 limit 3;\n")
    assert "OFFSET 4 LIMIT 3" in out


# ---- P2a: GET DIAGNOSTICS ----

@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
@pytest.mark.parametrize("operator", ["=", ":="])
def test_get_diagnostics_keeps_the_assignment_it_was_written_with(dialect, operator):
    body = f"delete from t;\nget diagnostics n {operator} row_count;"
    out = stable(procedure(body, "declare n int;\n"), dialect)
    assert f"GET DIAGNOSTICS n {operator} ROW_COUNT;" in out


def test_get_diagnostics_with_several_items_is_declined_by_name():
    result = format_sql(procedure("get diagnostics a = row_count, b = pg_context;",
                                  "declare a int; b text;\n"), "postgres")
    assert not any("internal formatter error" in w for w in result.warnings), result.warnings


def test_get_diagnostics_in_a_lower_style_body():
    body = procedure("delete from t;\nget diagnostics n := row_count;", "declare n int;\n")
    out = format_sql(body, "postgres", replace(HOUSE, keyword_case="lower"))
    assert out.warnings == [] and "get diagnostics n := row_count;" in out.text


# ---- apostrophes in a comment inside a body ----

APOSTROPHE_COMMENTS = {
    "line comment in declare": procedure(
        "delete from orders where order_status = any(v_statuses);",
        "declare\n    -- keep in step with the report's list\n"
        "    v_statuses text[] := array['open', 'paid'];\n"),
    "line comment in declare, date": procedure(
        "delete from orders where order_date < v_cutoff;",
        "declare\n    -- the report's cutoff\n    v_cutoff date := '2024-01-01';\n"),
    "block comment before if": procedure(
        "/* skip unless a rule's updated_at changed */\n"
        "if exists (select 1 from rules where updated_at > current_date) then\n"
        "    delete from orders_summary;\nend if;"),
    "line comment before if": procedure(
        "-- skip unless a rule's updated_at changed\n"
        "if exists (select 1 from rules where updated_at > current_date) then\n"
        "    delete from orders_summary;\nend if;"),
    "line comment before a statement": procedure(
        "-- it's a purge\ndelete from orders where status = 'it''s';"),
    "comment after a statement": procedure(
        "delete from orders; -- don't keep these\ndelete from items;"),
    "comment before else": procedure(
        "if x then\n    delete from a;\n-- else it's the other\nelse\n    delete from b;\nend if;",
        "declare x boolean := true;\n"),
    "comment in an exception handler": procedure(
        "delete from a;\nexception\n    when others then\n"
        "        -- can't recover\n        delete from b;"),
    "two apostrophes in one comment": procedure(
        "-- the rule's and the report's\nif exists (select 1 from rules) then\n"
        "    delete from a;\nend if;"),
    "multi-line block comment": procedure(
        "/* line one's\n   line two's */\nif exists (select 1 from rules) then\n"
        "    delete from a;\nend if;"),
}


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
@pytest.mark.parametrize("sql", APOSTROPHE_COMMENTS.values(), ids=APOSTROPHE_COMMENTS.keys())
def test_an_apostrophe_in_a_comment_opens_no_string(sql, dialect):
    out = stable(sql, dialect)
    for line in sql.splitlines():
        for marker in ("--", "/*"):
            if marker in line and "'" in line[line.index(marker):]:
                assert line[line.index(marker):].strip() in out


def test_a_comment_marker_inside_a_string_is_still_a_string():
    out = stable(procedure("raise notice 'it''s -- not a comment';\ndelete from a;"))
    assert "'it''s -- not a comment'" in out


def test_a_quote_inside_a_comment_inside_a_string_context_does_not_swallow_code():
    out = stable(procedure(
        "delete from a where b = 'x'; -- it's done\ndelete from c where d = 'y';"))
    assert "'y'" in out and "-- it's done" in out


# ---- S6a: the final END is kept as written ----

def test_final_end_without_semicolon_stays_without():
    out = stable("create procedure a.p() language plpgsql as $$ begin\ndelete from a.t;\nend $$;\n")
    assert "\nEND\n$$;" in out


def test_final_end_with_semicolon_stays_with():
    assert "\nEND;\n$$;" in stable(
        "create procedure a.p() language plpgsql as $$ begin\ndelete from a.t;\nend; $$;\n")


def test_final_end_without_semicolon_keeps_its_trailing_comment():
    out = stable(
        "create procedure a.p() language plpgsql as $$ begin\ndelete from a.t;\nend -- done\n$$;\n")
    assert "END -- done\n$$;" in out


def test_a_nested_end_keeps_its_semicolon():
    out = stable("create procedure a.p() language plpgsql as $$ begin\n"
                 "begin delete from a.t; end;\nend $$;\n")
    assert "  END;\nEND\n$$;" in out


# ---- a call sqlglot cannot read declines that statement only ----

@pytest.mark.parametrize("dialect, call", [("databricks", "map(a)"), ("tsql", "hashbytes(a)"),
                                           ("tsql", "hashbytes()")])
def test_a_call_with_the_wrong_arity_declines_that_statement_only(dialect, call):
    sql = f"select a from t;\nselect {call} from t;\nselect b from u;\n"
    result = format_sql(sql, dialect)
    # Later sqlglot releases read `map(a)`; the neighbours format either way.
    assert result.text.startswith("SELECT a\nFROM t;\n")
    assert result.text.endswith("SELECT b\nFROM u;\n")
    assert all("cannot read this call's arguments" in w or "parse error" in w
               for w in result.warnings)
    if call != "map(a)":
        assert f"select {call} from t;" in result.text and len(result.warnings) == 1


def test_a_call_with_the_wrong_arity_in_a_procedure_declines_that_statement_only():
    result = format_sql("create procedure p as\nbegin\nselect hashbytes(a) from t\n"
                        "select b from u\nend\n", "tsql")
    assert "select hashbytes(a) from t" in result.text and "SELECT b" in result.text
    assert not any("internal formatter error" in w for w in result.warnings)


# ---- DECLARE ... AS is read from the declaration list only ----

@pytest.mark.parametrize("sql", [
    "declare @a int = (select top 1 @a as x from t)\n",
    "declare @a int, @b int = (select @a as x)\n",
    "declare @b int = (select @b as x), @c int\n",
])
def test_an_as_inside_a_default_is_not_a_declarations_as(sql):
    out = stable(sql, "tsql")
    assert "@a AS INT" not in out and "@b AS INT" not in out and "@c AS INT" not in out


def test_the_as_of_a_later_declaration_is_kept_beside_a_subquery_default():
    out = stable("declare @a int = (select @b as x), @b as int\n", "tsql")
    assert "@b AS INT" in out and "@a INT" in out


# ---- OFFSET and LIMIT are matched per query ----

@pytest.mark.parametrize("sql, tails", [
    ("select a from (select a from t offset 5 limit 1) q limit 1 offset 5;\n",
     ("OFFSET 5 LIMIT 1", "LIMIT 1 OFFSET 5")),
    ("select a from (select a from t limit 1 offset 5) q offset 5 limit 1;\n",
     ("LIMIT 1 OFFSET 5", "OFFSET 5 LIMIT 1")),
    ("with c as (select a from t offset 5 limit 1) select a from c limit 1 offset 5;\n",
     ("OFFSET 5 LIMIT 1", "LIMIT 1 OFFSET 5")),
    ("select a from t offset 5 limit 1 union all select b from u limit 1 offset 5;\n",
     ("OFFSET 5 LIMIT 1", "LIMIT 1 OFFSET 5")),
    ("select a from t where b in (select b from u offset 2 limit 2) limit 2 offset 2;\n",
     ("OFFSET 2 LIMIT 2", "LIMIT 2 OFFSET 2")),
])
def test_offset_and_limit_keep_their_order_in_each_query(sql, tails):
    out = stable(sql)
    assert out.index(tails[0]) < out.index(tails[1])


# ---- one case across a clause ----

@pytest.mark.parametrize("written", ["format as parquet", "FORMAT AS PARQUET"])
def test_copy_as_is_cased_like_the_option_it_follows(written):
    out = stable(f"copy a from 's' iam_role 'x' {written};\n", "redshift")
    assert " FORMAT AS PARQUET;" in out


def test_copy_delimiter_as_reads_in_one_case():
    out = stable("copy a from 's' iam_role 'x' csv delimiter as ',' gzip;\n", "redshift")
    assert "DELIMITER AS ','" in out


@pytest.mark.parametrize("sql", ["select a from t offset 5 limit all;\n",
                                 "select a from t limit all offset 5;\n"])
def test_snowflake_limit_all_is_cased_with_the_clause(sql):
    out = stable(sql, "snowflake")
    assert "LIMIT ALL" in out


# ---- lint reads a body whose call sqlglot cannot read ----

@pytest.mark.parametrize("call", ["var_map(a)", "levenshtein_less_equal()"])
def test_lint_survives_a_call_sqlglot_cannot_read(tmp_path, call):
    import subprocess
    import sys
    path = tmp_path / "f.sql"
    path.write_text(f"create function g() returns int language sql as $$ select {call} $$;\n")
    done = subprocess.run([sys.executable, "-m", "sqlalign.cli", "--dialect", "postgres",
                           "--lint", str(path)], capture_output=True, text=True, cwd=tmp_path,
                          env={**__import__("os").environ, "PYTHONPATH": str(
                              __import__("pathlib").Path(__file__).parent.parent / "src")})
    assert "Traceback" not in done.stderr, done.stderr[-600:]


def test_join_lateral_still_formats_in_lower_case():
    out = stable("select 1 from a cross join lateral (select x from b) c;\n")
    assert "CROSS JOIN LATERAL (" in out
