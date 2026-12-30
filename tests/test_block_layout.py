"""`layout_style = "block"`: the indent-based layout (#336)."""
import pathlib

import pytest
from conftest import DIALECTS as SAMPLE_DIALECTS

from sqlalign.config import Width
from sqlalign.formatter import format_sql
from sqlalign.sqlfluffconfig import merge_sqlfluff_config, sqlfluff_config
from sqlalign.style import HOUSE, Style

BLOCK = Style(layout_style="block")
DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")
FIXTURES = sorted((pathlib.Path(__file__).parent / "fixtures" / "input").glob("*.sql"))


def laid(sql, dialect="postgres", **settings):
    """`sql` in the block layout: no warning, and a second run changes nothing."""
    style = Style(layout_style="block", **settings)
    sql = sql.rstrip("\n") + "\n"
    result = format_sql(sql, dialect, style)
    assert not result.warnings
    assert format_sql(result.text, dialect, style).text == result.text
    return result.text


def test_hanging_is_the_default():
    assert HOUSE.layout_style == "hanging"


def test_a_bad_layout_style_is_refused():
    with pytest.raises(ValueError, match="layout_style"):
        Style(layout_style="indented")


def test_clause_contents_sit_under_their_keyword():
    assert laid("select distinct a, b from t where a = 1 and b = 2 group by a, b "
                "having count(*) > 1 order by a, b limit 5;") == (
        "SELECT DISTINCT\n  a\n  , b\nFROM\n  t\nWHERE\n  a = 1\n  AND b = 2\n"
        "GROUP BY\n  a\n  , b\nHAVING\n  COUNT(*) > 1\nORDER BY\n  a\n  , b\nLIMIT 5;\n")


def test_trailing_commas_and_the_indent_width():
    assert laid("select a, b from t;", comma_position="trailing", indent_width=4) == (
        "SELECT\n    a,\n    b\nFROM\n    t;\n")


def test_tabs():
    assert laid("select a from t;", indent_style="tabs") == "SELECT\n\ta\nFROM\n\tt;\n"


def test_a_subquery_opens_a_block():
    assert laid("select a from t where b in (select b from u) and exists (select 1 from v);") == (
        "SELECT\n  a\nFROM\n  t\nWHERE\n  b IN (\n    SELECT\n      b\n    FROM\n      u\n  )\n"
        "  AND EXISTS (\n    SELECT\n      1\n    FROM\n      v\n  );\n")


def test_a_one_row_subquery_with_a_list_gets_a_row_per_item():
    assert laid("select (select a, b from u) from t;", comma_position="trailing") == (
        "SELECT\n  (\n    SELECT\n      a,\n      b\n    FROM\n      u\n  )\nFROM\n  t;\n")


def test_ctes_and_set_operations():
    assert laid("with c as (select a from t), d as (select a from c) "
                "select * from d union all select * from c;") == (
        "WITH c AS (\n  SELECT\n    a\n  FROM\n    t\n)\n\n"
        ", d AS (\n  SELECT\n    a\n  FROM\n    c\n)\n\n"
        "SELECT\n  *\nFROM\n  d\n\nUNION ALL\n\nSELECT\n  *\nFROM\n  c;\n")


def test_case_rows_are_indented_and_end_sits_under_case():
    out = laid("select case when a = 1 then 2 when a = 2 then case when b then 3 else 4 end "
               "else 5 end as k from t;", width=Width(40))
    assert out == (
        "SELECT\n  CASE\n    WHEN a = 1\n      THEN 2\n    WHEN a = 2\n"
        "      THEN CASE WHEN b THEN 3 ELSE 4 END\n    ELSE 5\n  END AS k\nFROM\n  t;\n")


def test_a_when_condition_of_several_rows_stands_under_when():
    out = laid("select case when aaaaaaaaaaaa > 100000 and bbbbbbbbbbbbbbbb < 2000000 "
               "then 1 end as k from t;", width=Width(40))
    assert "    WHEN\n      aaaaaaaaaaaa > 100000\n      AND bbbbbbbbbbbbbbbb < 2000000\n" \
           "      THEN 1\n  END AS k\n" in out


def test_a_join_stays_level_with_from_and_a_long_condition_moves_on():
    assert laid("select a from t left join u on t.a = u.a and t.b = u.b "
                "join v on v.a = t.a;") == (
        "SELECT\n  a\nFROM\n  t\nLEFT JOIN u\n  ON t.a = u.a\n  AND t.b = u.b\n"
        "JOIN v ON v.a = t.a;\n")


def test_a_window_that_wraps_closes_at_its_openers_indent():
    out = laid("select sum(a) over (partition by bbbbbbbbbbbbbb order by cccccccccccccc) as s "
               "from t;", width=Width(40))
    assert ("  SUM(a) OVER (\n    PARTITION BY bbbbbbbbbbbbbb\n"
            "    ORDER BY cccccccccccccc\n  ) AS s\n") in out


def test_dml():
    assert laid("update t set a = 1, b = 2 from u where t.id = u.id returning *;") == (
        "UPDATE t\nSET\n  a = 1\n  , b = 2\nFROM\n  u\nWHERE\n  t.id = u.id\n"
        "RETURNING\n  *;\n")
    assert laid("delete from t where a = 1;") == "DELETE FROM t\nWHERE\n  a = 1;\n"
    assert laid("insert into t (a, b) values (1, 2), (3, 4);") == (
        "INSERT INTO t (a, b)\nVALUES\n  (1, 2)\n  , (3, 4);\n")


def test_create_table_and_view():
    assert laid("create table t (a int not null, b varchar(5));") == (
        "CREATE TABLE t (\n  a INT NOT NULL\n  , b VARCHAR(5)\n);\n")
    assert laid("create view v as select a from t;") == (
        "CREATE VIEW v AS\nSELECT\n  a\nFROM\n  t;\n")


def test_words_that_are_not_clauses_stay_in_place():
    out = laid("select extract(year from d), substring(s from 1 for 2), a is not distinct "
               "from b, -1, percentile_cont(0.5) within group (order by z), t.order "
               "from t;")
    assert out == (
        "SELECT\n  EXTRACT(YEAR FROM d)\n  , SUBSTRING(s FROM 1 FOR 2)\n"
        "  , a IS NOT DISTINCT FROM b\n  , -1\n"
        "  , PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY z)\n  , t.order\nFROM\n  t;\n")


def test_a_comment_beside_a_keyword_stays_beside_it():
    assert laid("select /* h */ a -- tail\nfrom /* f */ t\nwhere a = 1 -- w\n;") == (
        "SELECT /* h */ a -- tail\nFROM /* f */ t\nWHERE\n  a = 1; -- w\n")


def test_a_comment_on_its_own_row_takes_the_indent_of_the_row_below():
    assert laid("select a,\n-- second\nb from t;") == (
        "SELECT\n  a\n  -- second\n  , b\nFROM\n  t;\n")


def test_a_row_headed_by_a_comment_is_indented():
    out = laid("select a, /* legacy */ b from t;", comma_position="trailing")
    assert out == "SELECT\n  a,\n  /* legacy */ b\nFROM\n  t;\n"


def test_a_comment_inside_an_expression_keeps_the_hanging_layout():
    sql = "select coalesce(a, /* first */ b) as z, c from t;"
    assert laid(sql) == format_sql(sql + "\n", "postgres").text


def test_tsql_batches_and_routine_bodies():
    out = laid("create procedure p as begin select top 10 a from t; end\ngo\n"
               "select a from t option (maxdop 1)\n", "tsql")
    assert out == (
        "CREATE PROCEDURE p AS\nBEGIN\n  SELECT TOP 10\n    a\n  FROM\n    t;\nEND\nGO\n\n"
        "SELECT\n  a\nFROM\n  t\nOPTION (MAXDOP 1)\n")


def test_a_plpgsql_body():
    out = laid("create function f() returns void language plpgsql as $$ begin "
               "delete from t where a = 1; end $$;")
    assert "BEGIN\n  DELETE FROM t\n  WHERE\n    a = 1;\nEND\n" in out


@pytest.mark.parametrize("case", ("upper", "lower", "capitalize", "preserve"))
@pytest.mark.parametrize("dialect", DIALECTS)
def test_the_fixtures_keep_their_words_decline_no_more_and_are_a_fixed_point(dialect, case):
    style = Style(layout_style="block", keyword_case=case)
    for path in FIXTURES:
        sql = path.read_text()
        hanging = format_sql(sql, dialect, Style(keyword_case=case))
        block = format_sql(sql, dialect, style)
        assert len(block.declines) <= len(hanging.declines), path.name
        assert "".join(block.text.split()) == "".join(hanging.text.split()), path.name
        assert format_sql(block.text, dialect, style).text == block.text, path.name


def test_show_config_and_the_config_file(tmp_path):
    from sqlalign.configfile import describe, load_settings

    assert 'layout_style = "block"' in describe(BLOCK)
    path = tmp_path / ".sqlalign.toml"
    path.write_text('layout_style = "block"\n')
    assert load_settings(path)[0] == {"layout_style": "block"}


def test_the_flag(tmp_path, capsys):
    from sqlalign.cli import main

    path = tmp_path / "q.sql"
    path.write_text("select a from t;\n")
    assert main(["--isolated", "--no-cache", "--stdout", "--layout-style", "block",
                 str(path)]) == 0
    assert capsys.readouterr().out == "SELECT\n  a\nFROM\n  t;\n"


@pytest.mark.parametrize("settings", (
    {}, {"indent_width": 4, "comma_position": "trailing"}, {"indent_style": "tabs"}))
def test_the_generated_sqlfluff_config_accepts_the_layout(settings):
    sqlfluff = pytest.importorskip("sqlfluff.core")

    style = Style(layout_style="block", **settings)
    out = laid("with c as (select a, case when a > 1 then 2 else 3 end as k from t "
               "inner join u on t.a = u.a and t.b = u.b where a in (select a from v) "
               "group by a, k order by a) select a, k from c;", **settings)
    config = sqlfluff.FluffConfig.from_string(sqlfluff_config(style, "postgres"))
    found = sqlfluff.Linter(config=config).lint_string(out).violations
    assert [(v.rule_code(), v.line_no) for v in found if v.rule_code().startswith("LT")] == []
    # The two layout rules are on, not merely quiet.
    flat = sqlfluff.Linter(config=config).lint_string("SELECT a FROM t\n").violations
    assert {"LT14"} <= {v.rule_code() for v in flat}


def test_a_team_config_with_indentation_rules_is_no_clash_under_block(tmp_path):
    pytest.importorskip("sqlfluff")
    from sqlalign.lint import layout_warning

    (tmp_path / ".sqlfluff").write_text("[sqlfluff]\ndialect = postgres\nrules = LT02\n")
    path = tmp_path / "q.sql"
    assert layout_warning(path, None, BLOCK, "postgres") is None
    assert "LT02" in layout_warning(path, None, HOUSE, "postgres")


def test_a_nested_case_that_spans_rows_steps_in_again():
    out = laid("select case when a = 1 then case when bbbbbbbbbbbbbbbbbbbb then 3000000000 "
               "else 4 end end as k from t;", width=Width(40))
    assert ("    WHEN a = 1\n      THEN CASE\n        WHEN bbbbbbbbbbbbbbbbbbbb\n") in out


def test_a_subquery_the_hanging_layout_keeps_on_one_row_opens_a_block():
    assert laid("update t set a = (select max(x), min(x) from y);") == (
        "UPDATE t\nSET\n  a = (\n    SELECT\n      MAX(x)\n      , MIN(x)\n"
        "    FROM\n      y\n  );\n")


def test_a_wrapped_operator_chain_stays_level_with_its_first_row():
    out = laid("select aaaaaaaaaaaaaaa + bbbbbbbbbbbbbbbbbbbb + cccccccccccccccccccc as s "
               "from t;", width=Width(30))
    assert "SELECT\n  aaaaaaaaaaaaaaa\n  + bbbbbbbbbbbbbbbbbbbb\n" in out


def test_a_block_query_is_not_aligned_in_columns():
    assert laid("select a as x, bbbbbbbb as y from t;") == (
        "SELECT\n  a AS x\n  , bbbbbbbb AS y\nFROM\n  t;\n")


# Shapes whose layout LT02 reads differently from a plain clause and its rows.
LINT_SHAPES = {
    "comma join": "select a from c, d, lateral (select 1) as l;",
    "limit offset": "select a from t order by a limit 10 offset 5;",
    "wrapped sum": (f"select {'a' * 30} + {'b' * 37} + {'c' * 30} as x from t;"),
    "wrapped predicate": f"select a from t where {'a' * 50} = {'b' * 50} and {'c' * 90} <> 1;",
    "wrapped case value": (f"select case when a then {'b' * 50} + {'c' * 50} "
                           f"else {'d' * 50} || {'e' * 50} end as x from t;"),
    "bracketed set operand": "select a from t union all (select a from u);",
    "two bracketed operands": "(select a from t) union (select a from u);",
    "values": "insert into t (a, b) values (1, 2), (3, 4);",
    "values in from": "select a from (values (1), (2)) v(a);",
    "do update": ("insert into t (a, b) values (1, 2) on conflict (a) do update "
                  "set b = excluded.b, c = 1 where t.a = 1 and t.b = 2 returning a;"),
    "windows": "select sum(a) over w from t window w as (order by a), v as (order by b);",
}


def lint(sql, dialect="postgres", **settings):
    """The layout findings sqlfluff has on `sql` under the config for its block layout."""
    core = pytest.importorskip("sqlfluff.core")
    style = Style(layout_style="block", **settings)
    linter = core.Linter(config=core.FluffConfig.from_string(sqlfluff_config(style, dialect)))
    return [(v.rule_code(), v.line_no, v.desc()) for v in linter.lint_string(sql).violations
            if v.rule_code().startswith(("LT", "PRS"))]


@pytest.mark.parametrize("commas", ["leading", "trailing"])
@pytest.mark.parametrize("shape", LINT_SHAPES)
def test_sqlfluff_agrees_with_the_layout(shape, commas):
    text = laid(LINT_SHAPES[shape], comma_position=commas)
    found = lint(text, comma_position=commas)
    if shape in ("values", "values in from") and sqlfluff_version() < (4, 6):
        # Older releases want rows of values level with VALUES, 4.6.0 a step in.
        found = [f for f in found if f[0] != "LT02"]
    assert found == [], text


def sqlfluff_version():
    sqlfluff = pytest.importorskip("sqlfluff")
    return tuple(int(part) for part in sqlfluff.__version__.split(".")[:2])


@pytest.mark.parametrize("commas,rows", (
    ("leading", "VALUES\n  (1, 2)\n  , (3, 4);\n"),
    ("trailing", "VALUES\n  (1, 2),\n  (3, 4);\n"),
))
def test_several_rows_of_values_stand_under_values(commas, rows):
    assert laid("insert into t (a, b) values (1, 2), (3, 4);",
                comma_position=commas).endswith(rows)


def test_one_row_of_values_stays_beside_values():
    assert "VALUES (1, 2);\n" in laid("insert into t (a, b) values (1, 2);")
    assert "VALUES (1)\n" in laid("insert into t (a) values (1) returning a;")


@pytest.mark.parametrize("dialect,sql", [
    ("snowflake", "select a from t pivot (sum(a) for b in (1, 2)) as p;"),
    ("tsql", "select a from t pivot (sum(a) for b in (x, y)) as p;"),
    ("snowflake", "select a from t unpivot (x for y in (a, b)) as p;"),
    ("tsql", "select a from t order by a offset 5 rows fetch next 3 rows only;"),
])
def test_sqlfluff_agrees_with_one_dialects_clauses(dialect, sql):
    text = laid(sql, dialect)
    assert lint(text, dialect) == [], text


@pytest.mark.parametrize("commas", ["leading", "trailing"])
@pytest.mark.parametrize("path", FIXTURES, ids=lambda p: p.stem)
def test_sqlfluff_agrees_with_the_fixtures(path, commas):
    dialect = SAMPLE_DIALECTS.get(path.stem, "postgres")
    result = format_sql(path.read_text(), dialect,
                        Style(layout_style="block", comma_position=commas))
    if result.warnings:
        pytest.skip("a statement keeps the hanging layout")
    if path.stem == "36":
        pytest.skip("its comments between words keep statements in the hanging layout")
    if path.stem == "35":
        pytest.skip("its window wrapped inside a call is a known LT02 finding")
    found = lint(result.text, dialect, comma_position=commas)
    if sqlfluff_version() < (4, 6):
        # An older parser cannot read some statements (#38's CHECKPOINT): no layout finding.
        found = [f for f in found if f[0] != "PRS"]
    assert found == [], result.text


@pytest.mark.parametrize("sql,rows", (
    ("select case when t.end > 1 then t.end when t.case = 2 then 3 else 0 end as k, b from t;",
     "    WHEN t.end > 1 THEN t.end\n    WHEN t.case = 2 THEN 3\n    ELSE 0\n"),
    ("select case when a = 1 then t.else when t.then = 1 then t.when end as k, b from t;",
     "    WHEN a = 1 THEN t.else\n    WHEN t.then = 1 THEN t.when\n"),
))
def test_a_name_spelled_like_a_case_word_is_not_one(sql, rows):
    assert laid(sql, width=Width(30)) == f"SELECT\n  CASE\n{rows}  END AS k\n  , b\nFROM\n  t;\n"


def test_a_merge_over_an_excluded_layout_group_says_the_checks_stay_off():
    theirs = "[sqlfluff]\nexclude_rules = layout\n"
    _, notes = merge_sqlfluff_config(theirs, BLOCK, "postgres")
    assert any("LT02 and LT14 stay off" in note for note in notes)
    assert not merge_sqlfluff_config(theirs, HOUSE, "postgres")[1]


def test_the_generated_layout_sections_stand_apart():
    config = sqlfluff_config(BLOCK, "postgres")
    assert config.count("\n\n[sqlfluff:layout:type:") == 7


def test_offset_keeps_its_own_row_after_a_block():
    assert "\n)\nOFFSET 5;\n" in laid("select a from t limit (select 1) offset 5;")


def test_a_column_named_pivot_is_no_clause():
    assert "\n  , pivot\n" in laid("select a, pivot from t;")


def test_a_case_value_wrapped_inside_brackets_stays_beside_its_keyword():
    text = laid(f"select case when a then coalesce({'b' * 60}, {'c' * 60}) end as k from t;")
    assert "THEN COALESCE(\n" in text
    assert lint(text) == [], text


def test_a_join_condition_in_a_wrapped_bracket_moves_on_to_its_own_row():
    text = laid("select a from t join y on (y.a = (select b from z));")
    assert "JOIN y\n  ON (" in text
    assert lint(text) == [], text


def test_a_partition_keeps_the_hanging_layout():
    sql = "create table p partition of t for values from (1) to (10);\n"
    assert laid(sql) == format_sql(sql, "postgres", HOUSE).text


def test_a_bracket_does_not_end_a_join_condition():
    text = laid(f"select a from t join y on upper(y.a) = t.a and t.{'b' * 60} = y.{'c' * 60};")
    assert "JOIN y\n  ON UPPER(y.a) = t.a\n" in text
    assert lint(text) == [], text


def test_the_clause_after_rows_of_values_takes_its_own_indent():
    text = laid("insert into t (a, b) values (1, 2), (3, 4) "
                "on conflict (a) do update set b = 1, a = 2;")
    assert "\nON CONFLICT (a) DO UPDATE\n  SET\n    b = 1\n    , a = 2;\n" in text
