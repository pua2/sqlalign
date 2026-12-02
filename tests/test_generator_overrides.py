"""What sqlglot's generator prints where the layout does not own the expression.

A CASE condition, a select item or an index predicate is printed by the
generator, which brought its own spellings: `NOT x IS NULL`, `NOT x IN (...)`,
`EXISTS(` with no space, `AS` on a table alias whatever `table_alias_style`
said, and a whole subquery on one line.
"""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import Style


def fmt(sql, dialect="postgres", style=None):
    style = style or Style()
    result = format_sql(sql, dialect, style)
    assert result.declines == (), result.warnings
    assert format_sql(result.text, dialect, style).text == result.text, "not idempotent"
    return result.text


@pytest.mark.parametrize("dialect", ["redshift", "tsql"])
@pytest.mark.parametrize(("condition", "printed"), [
    ("a is not null", "a IS NOT NULL"),
    ("a not in (1, 2)", "a NOT IN (1, 2)"),
    ("a not between 1 and 2", "a NOT BETWEEN 1 AND 2"),
    ("a not like 'x%'", "a NOT LIKE 'x%'"),
])
def test_not_goes_after_the_operand_in_a_case_condition(dialect, condition, printed):
    out = fmt(f"select case when {condition} then 1 end as x from t;\n", dialect)
    assert f"WHEN {printed} THEN 1" in out


def test_postgres_keeps_the_authors_not_x_is_null():
    """Postgres parses `NOT a IS NULL` to its own tree, so it is what was written."""
    out = fmt("select case when not a is null then 1 end as x from t;\n")
    assert "WHEN NOT a IS NULL THEN 1" in out


@pytest.mark.parametrize("dialect", ["redshift", "tsql"])
def test_a_select_item_predicate(dialect):
    assert "SELECT a IS NOT NULL AS has_a" in fmt("select a is not null as has_a from t;\n",
                                                   dialect)


def test_an_index_predicate():
    assert fmt("create index i on t (a) where b is not null;\n", "redshift") == (
        "CREATE INDEX i ON t (a) WHERE b IS NOT NULL;\n")


@pytest.mark.parametrize(("alias_style", "written"), [("bare", "FROM u x"), ("as", "FROM u AS x")])
def test_exists_spacing_and_alias_style_in_a_select_item(alias_style, written):
    """A select-item EXISTS is printed whole by the generator."""
    out = fmt("select exists(select 1 from u as x where x.id = t.id) as has_u from t;\n",
              style=Style(table_alias_style=alias_style))
    assert f"SELECT EXISTS (SELECT 1 {written} WHERE x.id = t.id) AS has_u" in out


def test_an_insert_alias_keeps_its_required_as():
    """`INSERT INTO t AS x` requires the AS in Postgres; only FROM/JOIN follow the style."""
    out = fmt("insert into t as x (a) values (1) on conflict (a) do update set a = x.a + 1;\n")
    assert out.startswith("INSERT INTO t AS x")


def test_a_subquery_in_a_case_condition_is_laid_out():
    out = fmt("select case when a not in (select b from u where u.c = 1) then 'n'"
              " when a > 1 then 'y' end as g from t;\n")
    assert out == (
        "SELECT CASE WHEN a NOT IN (SELECT b\n"
        "                           FROM u\n"
        "                           WHERE u.c = 1)\n"
        "              THEN 'n'\n"
        "            WHEN a > 1\n"
        "              THEN 'y'\n"
        "       END AS g\n"
        "FROM t;\n")


def test_a_subquery_with_a_cte_is_laid_out_inside_its_parens():
    """A CTE inside a subquery is laid out at the subquery's column (#150)."""
    out = fmt("select case when exists (with c as (select 1) select * from c) then 1 end"
              " as f from t;\n")
    assert "WHEN EXISTS (WITH c AS (\n" in out and "\n                         SELECT *\n" in out


def test_a_subquery_the_layout_declines_falls_back_to_one_line(monkeypatch):
    """A subquery `guard_subquery` refuses must not decline the whole statement."""
    from sqlalign.layout import Unsupported, case

    def refuse(*args, **kwargs):
        raise Unsupported("subquery: test")
    monkeypatch.setattr(case, "_render_condition", refuse)
    out = fmt("select case when a in (select b from u) then 1 end as f from t;\n")
    assert "WHEN a IN (SELECT b FROM u)" in out


def test_a_cte_inside_a_where_subquery_is_laid_out_at_its_column():
    """#150: the CTE layout ran from column 0 inside the subquery's parens."""
    out = fmt("select a from t where exists (with c as (select 1) select * from c);\n")
    assert out == ("SELECT a\nFROM t\nWHERE EXISTS (WITH c AS (\n                SELECT 1\n"
                   "              )\n\n              SELECT *\n              FROM c);\n")


def test_a_with_inside_a_cte_body_is_indented_with_it():
    out = fmt("with outer_c as (with inner_c as (select 1 as x) select x from inner_c)"
              " select x from outer_c;\n")
    assert out.startswith("WITH outer_c AS (\n  WITH inner_c AS (\n    SELECT 1 AS x\n  )\n")
