"""The output keeps the spelling the author wrote (#217, #218, #219, #240, #255).

sqlglot collapses several spellings into one tree and each generator prints its
own choice, which the token guard then declines. `sqlalign.written` stamps the
node with the spelling at parse time and prints it back. Every statement here
is generic and must come out formatted (not cased, not declined), keep its
tokens, and be a fixed point.
"""
from dataclasses import replace

import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, Style

ALL = ["postgres", "redshift", "snowflake", "databricks"]


def laid_out(sql, dialect, style=HOUSE):
    result = format_sql(sql, dialect, style)
    assert result.outcomes[0] == "formatted", (result.outcomes, result.warnings)
    assert not result.declines
    assert format_sql(result.text, dialect, style).text == result.text, "not a fixed point"
    return result.text


def stays_cased(sql, dialect, style=HOUSE):
    result = format_sql(sql, dialect, style)
    assert result.outcomes == ("cased",), (result.outcomes, result.warnings)
    return result.text


# ---- #217: DATE '...' literals ----------------------------------------------

@pytest.mark.parametrize("dialect", ALL)
@pytest.mark.parametrize("literal", ["date '2026-09-01'", "timestamp '2026-09-01 10:00:00'",
                                     "time '10:00:00'"])
def test_a_typed_literal_prints_as_written(dialect, literal):
    out = laid_out(f"select a from t where d >= {literal} and e = 1;\n", dialect)
    assert f"{literal.split()[0].upper()} {literal.split(maxsplit=1)[1]}" in out
    assert "::" not in out and "CAST" not in out
    assert out.count("\n") >= 3, "the statement is laid out"


def test_a_typed_literal_in_the_trial_shape():
    assert laid_out("select a from t where d >= date '2026-09-01' and e = 1;\n", "redshift") == (
        "SELECT a\nFROM t\nWHERE d >= DATE '2026-09-01'\n  AND e  = 1;\n")


def test_a_typed_literal_keeps_the_keyword_case_setting():
    out = laid_out("select date '2026-09-01' from t;\n", "postgres",
                   replace(HOUSE, keyword_case="lower"))
    assert out == "select date '2026-09-01'\nfrom t;\n"


def test_the_other_cast_forms_are_not_turned_into_typed_literals():
    out = laid_out("select cast('2026-09-01' as date), '2026-09-01'::date,"
                   " date '2026-09-01' from t;\n", "postgres")
    assert "CAST('2026-09-01' AS DATE)" in out
    assert "'2026-09-01'::DATE" in out
    assert "DATE '2026-09-01'" in out


def test_a_typed_literal_inside_a_procedure_body():
    sql = ("create procedure p() language plpgsql as $$ begin "
           "insert into r select a from t where d > date '2026-01-01'; end; $$;\n")
    out = laid_out(sql, "postgres")
    assert "WHERE d > DATE '2026-01-01'" in out


# ---- #218: function and operator spellings -----------------------------------

@pytest.mark.parametrize("dialect", ["redshift", "snowflake", "databricks"])
def test_len_prints_as_written(dialect):
    out = laid_out("select len(a) as l from t where b > 1;\n", dialect)
    assert out.startswith("SELECT LEN(a) AS l\n")


@pytest.mark.parametrize("dialect", ALL)
@pytest.mark.parametrize("name", ["char_length", "character_length"])
def test_char_length_prints_as_written(dialect, name):
    out = laid_out(f"select {name}(a) as n from t where b = 1;\n", dialect)
    assert out.startswith(f"SELECT {name.upper()}(a) AS n\n")


@pytest.mark.parametrize("dialect", ALL)
@pytest.mark.parametrize("name", ["ltrim", "rtrim", "btrim"])
def test_trim_with_characters_prints_as_written(dialect, name):
    out = laid_out(f"select {name}(a, 'x') as n from t where b = 1;\n", dialect)
    assert out.upper().startswith(f"SELECT {name.upper()}(A, 'X') AS N\n")


@pytest.mark.parametrize("dialect", ["postgres", "redshift", "databricks"])
def test_trim_forms_that_were_written_as_trim_stay(dialect):
    out = laid_out("select trim(leading 'x' from a), ltrim(b) from t;\n", dialect)
    assert "TRIM(LEADING 'x' FROM a)" in out
    assert "LTRIM(b)" in out


def test_a_function_name_keeps_the_lower_case_setting():
    out = laid_out("select len(a) from t;\n", "redshift", replace(HOUSE, keyword_case="lower"))
    assert out == "select len(a)\nfrom t;\n"


def test_a_call_that_cannot_be_swapped_back_is_still_caught():
    """`substr(a, 1)` prints as `SUBSTRING(a FROM 1)`: the name cannot be swapped
    without changing the arguments, so the statement keeps its old behaviour."""
    assert stays_cased("select substr(a, 1) from t;\n", "postgres") == (
        "SELECT SUBSTR(a, 1) FROM t;\n")


@pytest.mark.parametrize("dialect", ALL)
@pytest.mark.parametrize(("operator", "name"), [("~~*", "ILIKE"), ("~~", "LIKE"),
                                               ("!~~*", "NOT ILIKE"), ("!~~", "NOT LIKE")])
def test_a_like_operator_prints_as_written(dialect, operator, name):
    if dialect == "snowflake" and operator.startswith("!"):
        pytest.skip("sqlglot's Snowflake parser cannot read `!~~`")
    out = laid_out(f"select a from t where b {operator} '%x%' and c = 1;\n", dialect)
    assert f"{operator} '%x%'" in out and name.split()[-1] not in out.upper().split("WHERE")[1]


@pytest.mark.parametrize("operator", ["not ~~", "! ~~", "not ~~*"])
def test_a_negation_is_never_lost_from_a_like_operator(operator):
    sql = f"select a from t where b {operator} 'x';\n"
    for dialect in ("postgres", "redshift"):
        result = format_sql(sql, dialect)
        assert not result.declines, [d.reason for d in result.declines]
        assert "NOT" in result.text.upper() or "!" in result.text


def test_a_negated_like_operator_in_a_procedure_body_keeps_its_spelling():
    sql = ("create procedure p() language plpgsql as $$ begin "
           "delete from t where b not ~~ 'x'; end; $$;\n")
    result = format_sql(sql, "postgres")
    assert not result.declines, [d.reason for d in result.declines]
    assert "DELETE FROM t WHERE b NOT ~~ 'x';" in result.text


def test_a_like_operator_in_a_select_list_and_next_to_the_word_form():
    out = laid_out("select a ~~* 'x' as m from t where b ilike 'y' and c ~~ 'z';\n", "redshift")
    assert "a ~~* 'x'" in out
    assert "ILIKE 'y'" in out
    assert "~~ 'z'" in out


def test_the_current_time_functions_still_print_as_written():
    out = laid_out("select now(), getdate() from t;\n", "redshift")
    assert "NOW()" in out and "GETDATE()" in out


# ---- #219: DDL and set-operation spellings -----------------------------------

@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
@pytest.mark.parametrize("item", ["a nulls last", "a asc nulls last", "a desc nulls first",
                                  "a nulls first"])
def test_nulls_ordering_that_matches_the_dialect_default_is_kept(dialect, item):
    out = laid_out(f"select a from t order by {item};\n", dialect)
    assert out.endswith(f"ORDER BY a{item[1:].upper()};\n")


@pytest.mark.parametrize("dialect", ALL)
@pytest.mark.parametrize("operator", ["union", "intersect", "except"])
def test_distinct_after_a_set_operator_is_kept(dialect, operator):
    out = laid_out(f"select a from t where x = 1 {operator} distinct "
                   "select a from u where y = 2;\n", dialect)
    assert f"\n{operator.upper()} DISTINCT\n" in out


def test_a_union_written_both_ways_keeps_each():
    out = laid_out("select a from t union distinct select a from u union select a from v;\n",
                   "postgres")
    assert out.count("UNION DISTINCT") == 1
    assert out.count("\nUNION\n") == 1


def test_distinct_after_union_in_a_subquery_and_a_cte():
    out = laid_out("with c as (select a from t union distinct select a from u) "
                   "select a from (select a from c union distinct select 1) z;\n", "redshift")
    assert out.count("UNION DISTINCT") == 2


def test_a_bare_identity_is_kept():
    out = laid_out("create table a.b (id integer identity, x int);\n", "redshift")
    assert "id INTEGER IDENTITY\n" in out


def test_identity_with_arguments_is_unchanged():
    out = laid_out("create table a.b (id integer identity(1, 1), x int);\n", "redshift")
    assert "IDENTITY(1, 1)" in out


# ---- #240: neq_style = preserve ----------------------------------------------

@pytest.mark.parametrize("dialect", [*ALL, "tsql"])
@pytest.mark.parametrize("operator", ["<>", "!="])
def test_neq_style_preserve_keeps_what_was_written(dialect, operator):
    out = laid_out(f"select a from t where b {operator} 1;\n", dialect,
                   Style(neq_style="preserve"))
    assert out == f"SELECT a\nFROM t\nWHERE b {operator} 1;\n"


def test_neq_style_preserve_reaches_an_expression_outside_the_layout():
    out = laid_out("select case when a <> 1 then 'x' end as c from t;\n", "postgres",
                   Style(neq_style="preserve"))
    assert "a <> 1" in out


def test_neq_style_preserve_inside_a_procedure_body():
    sql = ("create procedure p() language plpgsql as $$ begin "
           "delete from t where a <> 1; update t set b = 1 where c != 2; end; $$;\n")
    out = laid_out(sql, "postgres", Style(neq_style="preserve"))
    assert "a <> 1" in out and "c != 2" in out


@pytest.mark.parametrize("dialect", [*ALL, "tsql"])
def test_a_statement_writing_both_spellings_keeps_each_under_preserve(dialect):
    sql = "select a from t where b <> 1 and c != 2 and (d != 3 or e <> 4);\n"
    out = laid_out(sql, dialect, Style(neq_style="preserve"))
    assert [op for op in out.split() if op in ("<>", "!=")] == ["<>", "!=", "!=", "<>"]


def test_a_nested_not_equal_keeps_its_own_spelling():
    out = laid_out("select case when a <> (b != c) then 1 end as x from t;\n", "postgres",
                   Style(neq_style="preserve"))
    assert "a <> (b != c)" in out


def test_the_default_is_unchanged():
    assert Style().neq_style == "!="
    assert laid_out("select a from t where b <> 1;\n", "postgres").endswith("WHERE b != 1;\n")
    assert laid_out("select a from t where b != 1;\n", "postgres", Style(neq_style="<>")
                    ).endswith("WHERE b <> 1;\n")


def test_neq_style_rejects_an_unknown_value():
    with pytest.raises(ValueError, match="preserve"):
        Style(neq_style="ne")


def test_neq_style_preserve_from_the_command_line(tmp_path, capsys):
    from sqlalign.cli import main

    path = tmp_path / "q.sql"
    path.write_text("select a from t where b <> 1;\n")
    assert main(["--neq-style", "preserve", "--stdout", str(path)]) == 0
    assert "WHERE b <> 1;" in capsys.readouterr().out


def test_neq_style_preserve_from_a_config_file(tmp_path):
    from sqlalign.configfile import build_style, load_settings

    path = tmp_path / ".sqlalign.toml"
    path.write_text('neq_style = "preserve"\n')
    assert build_style(load_settings(path)[0]).neq_style == "preserve"


def test_neq_style_preserve_reaches_the_sqlfluff_config():
    from sqlalign.sqlfluffconfig import sqlfluff_config

    assert "preferred_not_equal_style = consistent" in sqlfluff_config(
        Style(neq_style="preserve"), "postgres")


# ---- #255: column aliases keep their form ------------------------------------

@pytest.mark.parametrize("dialect", [*ALL, "tsql"])
def test_a_bare_column_alias_stays_bare_and_an_as_alias_keeps_its_as(dialect):
    out = laid_out("select 1 x, 2 as y, a z from t;\n", dialect)
    assert out == "SELECT 1 x\n     , 2 AS y\n     , a z\nFROM t;\n"


@pytest.mark.parametrize("style", [HOUSE, Style(table_alias_style="as")])
def test_table_alias_style_does_not_touch_a_column_alias(style):
    out = laid_out("select a x, b as y from t u;\n", "postgres", style)
    assert "a x\n" in out and "b AS y\n" in out


def test_a_bare_alias_in_a_subquery_cte_and_insert_select():
    out = laid_out("with c as (select a x from t) insert into r select x y from c;\n",
                   "postgres")
    assert "SELECT a x\n" in out and "SELECT x y\n" in out


def test_a_bare_alias_in_a_tsql_block():
    out = laid_out("create procedure p as begin select a x from t; end\n", "tsql")
    assert "SELECT a x\n" in out


@pytest.mark.parametrize("dialect", ["tsql", "snowflake"])
@pytest.mark.parametrize("written", ["p", "as p"])
def test_a_pivot_alias_follows_table_alias_style(dialect, written):
    sql = f"select * from (select a, b, c from t) s pivot (sum(c) for b in (1, 2)) {written};\n"
    assert laid_out(sql, dialect).endswith(") p;\n")
    assert laid_out(sql, dialect, Style(table_alias_style="as")).endswith(") AS p;\n")


def test_an_unpivot_alias_follows_table_alias_style():
    sql = "select * from t unpivot (v for b in (x, y)) u;\n"
    assert laid_out(sql, "tsql").endswith(") u;\n")
    assert laid_out(sql, "tsql", Style(table_alias_style="as")).endswith(") AS u;\n")
