"""Statement layout: UPDATE ... FROM with joins, FROM (VALUES ...), INSERT and
MERGE column lists, a set operation's trailing ORDER BY / LIMIT, and the blank
line after the last CTE.

Every case is checked three ways: the exact text, a fixed point (formatting the
output again changes nothing), and no decline (a decline would pass the input
through, which would also look like "the output is unchanged").
"""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import Style, preset_style


def fmt(sql, dialect="postgres", style=None):
    result = format_sql(sql, dialect, style) if style else format_sql(sql, dialect)
    assert result.warnings == [], f"declined: {result.warnings}"
    again = format_sql(result.text, dialect, style) if style else format_sql(result.text, dialect)
    assert again.text == result.text, "not a fixed point"
    return result.text


# ---- UPDATE ... FROM with two sources or a join ----------------------------

def test_update_from_two_sources_stacks_them_like_a_select():
    assert fmt("update a.r mpr set e = 1 from a.c csc, a.m mpm "
               "where csc.id = mpr.c_id and mpm.id = mpr.m_id;") == (
        "UPDATE a.r mpr\n"
        "SET e = 1\n"
        "FROM a.c csc\n"
        "   , a.m mpm\n"
        "WHERE csc.id = mpr.c_id\n"
        "  AND mpm.id = mpr.m_id;"
    )


def test_update_from_a_join_uses_the_select_join_block():
    assert fmt("update t set d = u.d, b = bk.id from tu u left join pb bk "
               "on u.d between bk.x and bk.y where t.r = u.r;", "redshift") == (
        "UPDATE t\n"
        "SET d = u.d\n"
        "  , b = bk.id\n"
        "FROM tu      u\n"
        "LEFT JOIN pb bk ON u.d BETWEEN bk.x AND bk.y\n"
        "WHERE t.r = u.r;"
    )


def test_update_from_one_source_is_unchanged():
    assert fmt("update t set a = 1 from u where u.id = t.id;") == (
        "UPDATE t\nSET a = 1\nFROM u\nWHERE u.id = t.id;")


def test_update_from_keeps_every_join_condition():
    out = fmt("update t set a = 1 from u join v on v.id = u.id and v.k = 1 "
              "cross join w where t.id = u.id;")
    assert out == ("UPDATE t\nSET a = 1\nFROM u\nJOIN v ON v.id = u.id\n      AND v.k  = 1\n"
                   "CROSS JOIN w\nWHERE t.id = u.id;")


def test_update_from_a_derived_table_and_a_join():
    out = fmt("update t set a = s.a from (select id, a from u) s join v on v.id = s.id "
              "where t.id = s.id;")
    assert out.startswith("UPDATE t\nSET a = s.a\nFROM (SELECT id")
    assert ") s" in out and "JOIN v ON v.id = s.id" in out


def test_update_from_one_derived_source_is_laid_out_like_a_joined_one():
    assert fmt("update t set a = v.a from (values (1,2),(3,4)) v (id, a) where v.id = t.id;") == (
        "UPDATE t\nSET a = v.a\nFROM (VALUES (1, 2)\n           , (3, 4)\n     ) v(id, a)\n"
        "WHERE v.id = t.id;")
    assert fmt("update t set a = s.a from (select id, a from u) s where s.id = t.id;") == (
        "UPDATE t\nSET a = s.a\nFROM (SELECT id\n           , a\n      FROM u\n     ) s\n"
        "WHERE s.id = t.id;")


# ---- FROM (VALUES ...) ------------------------------------------------------

def test_from_values_stacks_one_row_per_line_and_keeps_a_bare_alias():
    assert fmt("select g.a from (values (1, 2), (3, 4)) g (a, b) join t x on x.a = g.a;") == (
        "SELECT g.a\n"
        "FROM (VALUES (1, 2)\n"
        "           , (3, 4)\n"
        "     ) g(a, b)\n"
        "JOIN t x ON x.a = g.a;"
    )


def test_from_values_keeps_an_as_it_was_written_with():
    assert fmt("select * from (values (1, 2), (3, 4)) as g (a, b);") == (
        "SELECT *\nFROM (VALUES (1, 2)\n           , (3, 4)\n     ) AS g(a, b);")


def test_from_values_one_row_stays_inline():
    assert fmt("select * from (values (1, 2)) g (a, b);") == (
        "SELECT *\nFROM (VALUES (1, 2)) g(a, b);")


def test_a_long_values_list_is_one_row_per_line():
    rows = ", ".join(f"({n}, cast('2025-08-31' as date))" for n in range(40))
    out = fmt(f"select * from (values {rows}) g (id, d);")
    assert len(out.splitlines()) == 42
    assert max(len(line) for line in out.splitlines()) < 60


def test_cross_join_values_is_laid_out():
    assert fmt("insert into a.t (x) select v.x from a.s s cross join (values (1), (2)) v (x);") == (
        "INSERT INTO a.t (x)\n"
        "SELECT v.x\n"
        "FROM a.s s\n"
        "CROSS JOIN (VALUES (1)\n"
        "                 , (2)\n"
        "           ) v(x);"
    )


def test_join_values_one_row_with_a_condition():
    assert fmt("select * from a join (values (1)) v (x) on v.x = a.x and a.y = 2;") == (
        "SELECT *\n"
        "FROM a\n"
        "JOIN (VALUES (1)) v(x) ON v.x = a.x\n"
        "                      AND a.y = 2;"
    )


def test_values_without_an_alias_closes_on_its_own_row():
    assert fmt("select * from (values (1), (2));") == (
        "SELECT *\nFROM (VALUES (1)\n           , (2)\n     );")


# ---- INSERT column lists ----------------------------------------------------

def test_a_short_column_list_stays_on_the_insert_line():
    assert fmt("insert into z (id, name, created_at) values (1, 'a', now()), (2, 'b', now());") == (
        "INSERT INTO z (id, name, created_at)\n"
        "VALUES (1, 'a', NOW())\n"
        "     , (2, 'b', NOW());"
    )


def test_a_single_column_list_is_one_line():
    assert fmt("insert into t(val) values ('x');") == "INSERT INTO t (val)\nVALUES ('x');"


def test_a_long_column_list_uses_the_create_table_block():
    cols = [f"column_number_{n}" for n in range(8)]
    columns = ", ".join(cols)
    out = fmt(f"insert into some_schema.some_table ({columns}) select 1, 2, 3, 4, 5, 6, 7, 8;")
    assert out.startswith(
        "INSERT INTO some_schema.some_table (\n"
        "    column_number_0\n"
        "  , column_number_1\n")
    assert "  , column_number_7\n)\nSELECT 1\n" in out


def test_no_column_list_is_no_line():
    assert fmt("insert into t values (1);") == "INSERT INTO t\nVALUES (1);"


def test_the_width_decides_where_the_list_breaks():
    sql = "insert into t (alpha, beta, gamma) values (1, 2, 3);"
    assert fmt(sql).startswith("INSERT INTO t (alpha, beta, gamma)\n")
    narrow = Style(width=type(Style().width)(width=20, grace=0, floor=0))
    assert fmt(sql, style=narrow).startswith("INSERT INTO t (\n    alpha\n  , beta\n  , gamma\n)\n")


# ---- MERGE -------------------------------------------------------------------

MERGE = ("merge into a.t as target using (select 1 as id) as source on target.id = source.id "
         "when matched then update set x = 1 when not matched then insert (id) values (source.id);")


def test_merge_branches_are_indented_and_then_stays_on_the_when_line():
    assert fmt(MERGE, "redshift") == (
        "MERGE INTO a.t AS target\n"
        "USING (SELECT 1 AS id) AS source\n"
        "  ON target.id = source.id\n"
        "WHEN MATCHED THEN UPDATE\n"
        "  SET x = 1\n"
        "WHEN NOT MATCHED THEN INSERT\n"
        "  (id)\n"
        "  VALUES (source.id);"
    )


def test_merge_aliases_keep_their_as_like_a_select():
    out = fmt(MERGE, "redshift")
    assert out.startswith("MERGE INTO a.t AS target\nUSING (SELECT 1 AS id) AS source\n")
    bare = fmt(MERGE.replace(" as target", " target").replace(" as source", " source"),
               "redshift")
    assert bare.startswith("MERGE INTO a.t target\nUSING (SELECT 1 AS id) source\n")


def test_merge_delete_and_star_actions_share_the_when_line():
    assert fmt("merge into t using s on t.id = s.id when matched then delete "
               "when not matched then insert *;", "databricks") == (
        "MERGE INTO t\nUSING s\n  ON t.id = s.id\n"
        "WHEN MATCHED THEN DELETE\nWHEN NOT MATCHED THEN INSERT *;")


def test_merge_long_insert_lists_use_the_block():
    cols = [f"column_number_{n}_name" for n in range(4)]
    vals = [f"source.column_number_{n}_name" for n in range(4)]
    out = fmt(f"merge into t using s on t.id = s.id when not matched then insert "
              f"({', '.join(cols)}) values ({', '.join(vals)});")
    assert out.endswith(
        "WHEN NOT MATCHED THEN INSERT\n"
        "  (column_number_0_name, column_number_1_name, column_number_2_name, "
        "column_number_3_name)\n"
        "  VALUES (\n"
        "      source.column_number_0_name\n"
        "    , source.column_number_1_name\n"
        "    , source.column_number_2_name\n"
        "    , source.column_number_3_name\n"
        "  );")


# ---- a set operation's trailing ORDER BY / LIMIT / OFFSET --------------------

def test_union_order_by_follows_the_last_arm():
    assert fmt("select a from b union all select a from c order by 1;") == (
        "SELECT a\nFROM b\n\nUNION ALL\n\nSELECT a\nFROM c\nORDER BY 1;")


def test_union_limit_and_offset():
    assert fmt("select a from b union select a from c order by 1, a desc limit 5 offset 2;") == (
        "SELECT a\nFROM b\n\nUNION\n\nSELECT a\nFROM c\n"
        "ORDER BY 1\n       , a DESC\nLIMIT 5 OFFSET 2;")


def test_a_parenthesised_arm_keeps_its_own_order_by_apart_from_the_combined_one():
    out = fmt("(select a from b order by 1) union all (select a from c limit 2) order by 1;")
    assert out == ("(SELECT a\n FROM b\n ORDER BY 1)\n\nUNION ALL\n\n"
                   "(SELECT a\n FROM c\n LIMIT 2)\nORDER BY 1;")


def test_a_with_in_front_of_a_union_keeps_the_trailing_order_by():
    out = fmt("with x as (select 1 as a) select a from x union select 2 order by 1;")
    assert out.endswith("SELECT 2\nORDER BY 1;")


def test_a_combined_offset_keeps_the_rows_keyword_tsql_requires():
    sql = "select a from b union all select a from c order by a offset 2 rows;"
    assert fmt(sql, "tsql").endswith("ORDER BY a\nOFFSET 2 ROWS;")


@pytest.mark.parametrize("dialect", ["tsql", "postgres"])
def test_a_combined_fetch_declines_by_name_and_stays_as_written(dialect):
    sql = ("select a from b union all select a from c order by a "
           "offset 2 rows fetch next 3 rows only;")
    result = format_sql(sql, dialect)
    assert result.text.strip() == sql
    assert [d.reason for d in result.declines] == ["set operation FETCH"]


# ---- the blank line after the last CTE ----------------------------------------

def test_a_top_level_with_keeps_its_blank_line():
    assert fmt("with c as (select a from x) select a from c;") == (
        "WITH c AS (\n  SELECT a\n  FROM x\n)\n\nSELECT a\nFROM c;")


def test_no_blank_line_inside_create_table_as():
    assert fmt("create temp table t as with c as (select a from x) select a from c;") == (
        "CREATE TEMP TABLE t AS\nWITH c AS (\n  SELECT a\n  FROM x\n)\nSELECT a\nFROM c;")


def test_no_blank_line_inside_create_view_as_a_parenthesised_body():
    out = fmt("create table t as (with c as (select a from x) select a from c);")
    assert "  )\n  SELECT a" in out


def test_no_blank_line_before_insert():
    assert fmt("with d as (select 1 as id) insert into z (id) select id from d;") == (
        "WITH d AS (\n  SELECT 1 AS id\n)\nINSERT INTO z (id)\nSELECT id\nFROM d;")


def test_no_blank_line_when_the_with_is_inside_the_insert():
    assert fmt("insert into z (id) with d as (select 1 as id) select id from d;") == (
        "INSERT INTO z (id)\nWITH d AS (\n  SELECT 1 AS id\n)\nSELECT id\nFROM d;")


def test_blank_lines_between_ctes_stay():
    out = fmt("create table t as with c as (select 1 as a), d as (select 2 as a) "
              "select a from c union all select a from d;")
    assert ")\n\n, d AS (" in out
    assert "  )\nSELECT" not in out
    assert "\n)\nSELECT a\nFROM c\n\nUNION ALL" in out


def test_a_with_nested_in_a_cte_keeps_its_blank_line():
    out = fmt("create table t as with c as (with i as (select 1 as a) select a from i) "
              "select a from c;")
    assert "  )\n\n  SELECT a\n  FROM i\n)\nSELECT a\nFROM c;" in out


@pytest.mark.parametrize("sql", [
    "with c as (select 1 as a) update t set a = 1 from c where c.a = t.a;",
    "with c as (select 1 as a) delete from t where a in (select a from c);",
])
def test_with_before_update_or_delete_keeps_its_blank_line(sql):
    assert ")\n\n" in fmt(sql)


# ---- MERGE spellings the tree cannot tell apart --------------------------------

@pytest.mark.parametrize("sql, reason", [
    ("merge into t using s on t.id = s.id when not matched then insert default values;",
     "MERGE INSERT without VALUES"),
    ("merge into t using s on t.id = s.id when not matched by target then insert (a) values (1);",
     "MERGE ... BY TARGET"),
])
def test_merge_spellings_the_tree_loses_decline_by_name(sql, reason):
    result = format_sql(sql, "tsql")
    assert result.text.strip() == sql
    assert [d.reason for d in result.declines] == [reason]


def test_a_merge_without_into_keeps_its_spelling():
    sql = "merge t using s on t.id = s.id when matched then delete;"
    result = format_sql(sql, "tsql")
    assert not result.declines
    assert result.text.strip() == "MERGE t\nUSING s\n  ON t.id = s.id\nWHEN MATCHED THEN DELETE;"
    assert format_sql(result.text, "tsql").text == result.text


def test_a_merge_branch_keeps_one_column_under_a_river():
    out = fmt(MERGE, "redshift", preset_style("river"))
    assert "WHEN MATCHED THEN UPDATE\n  SET x = 1\n" in out
    assert "  (id)\n  VALUES (source.id);" in out
