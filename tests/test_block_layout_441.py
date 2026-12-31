"""`layout_style = "block"` for MERGE, ALTER, GRANT, REVOKE, DECLARE and DISTINCT ON (#441)."""
import pytest
from test_block_layout import DIALECTS, laid, lint

from sqlalign import block
from sqlalign.config import Width
from sqlalign.formatter import format_sql
from sqlalign.style import Style

MERGE = ("merge into t using s on t.id = s.id when matched and s.d = 1 then delete "
         "when matched then update set a = s.a, b = s.b "
         "when not matched then insert (id, a) values (s.id, s.a);")
LONG_WHEN = ("merge into analytics.target_table as tgt using analytics.source_table as src "
             "on tgt.identifier_column = src.identifier_column "
             "and tgt.region_code = src.region_code "
             "when matched and tgt.updated_at < src.updated_at and src.is_deleted = 0 "
             "and src.region_code <> 'x' then update set tgt.first_column = src.first_column "
             "when not matched then insert (first_column_name, second_column_name, "
             "third_column_name, fourth_column_name) values (src.a, src.b, src.c, src.d);")
OUTPUT = ("merge into t using s on t.id = s.id when matched then delete output $action, "
          "inserted.identifier_column_number_one, inserted.identifier_column_number_two, "
          "deleted.identifier_column_number_one, deleted.identifier_column_number_two;")

SHAPES = [
    *[(d, MERGE) for d in DIALECTS],
    *[(d, LONG_WHEN) for d in DIALECTS],
    ("tsql", OUTPUT),
    ("databricks", "with c as (select id from a) merge into t using c on t.id = c.id "
                   "when matched then update set * when not matched then insert * "
                   "when not matched by source and t.x = 1 then update set y = 2;"),
    ("redshift", "merge into t using s on t.id = s.id when matched then delete "
                 "when not matched then insert values (s.a, (select max(x) from y));"),
    ("tsql", "merge dbo.t using (select id, a from s where a > 1) as s on t.id = s.id "
             "when not matched by source then delete when matched and s.x in (select y from z) "
             "then update set t.a = case when s.a > 1 then s.a else 0 end;"),
    ("snowflake", "merge into t using s on t.id = s.id\n-- first\nwhen matched then delete\n"
                  "-- second\nwhen not matched then insert (id) values (s.id);"),
    ("tsql", "declare @x int = (select count(*) from t), @y int = 1;"),
    ("tsql", "declare @x int = (select count(*) from t);"),
    ("tsql", "declare @a int = 1, @b int;"),
    ("postgres", "revoke select (first_column_name, second_column_name, third_column_name), "
                 "update (fourth_column_name, fifth_column_name) on analytics.very_long_table "
                 "from reporting_role_alpha cascade;"),
    ("postgres", "alter table analytics.very_long_table_name add column first_new_column "
                 "numeric(18, 4) not null default 0, add column second_new_column text;"),
    ("redshift", "alter table t add constraint fk_long_constraint_name_here foreign key "
                 "(a_column, b_column) references other_table_with_a_long_name (x, y);"),
    ("databricks", "alter table t add constraint fk_long_constraint_name_here foreign key "
                   "(a_column, b_column) references other_table_with_a_long_name (x, y);"),
    ("databricks", "alter table t add columns (first_column_name string comment "
                   "'aaaaaaaaaaaaaaaaaaaa', second_column_name string comment 'bbbbbbbbbbbbb');"),
    ("postgres", "alter table t add constraint chk_very_long_constraint_name check "
                 "(a_column_name > 100 and b_column_name < 2000 and c_column_name in (1, 2, 3));"),
    ("postgres", "select a from (select distinct on (b) b, c from t order by b, c) as x;"),
    ("postgres", "select 1;\n\nselect distinct on (b) b from t union all "
                 "select distinct on (b) b from u;"),
]


@pytest.mark.parametrize("commas", ["leading", "trailing"])
@pytest.mark.parametrize("dialect,sql", SHAPES)
def test_it_lints_clean_holds_still_and_switches_back(dialect, sql, commas):
    text = laid(sql, dialect, comma_position=commas)
    # RF04 and its like are about names; `lint` keeps the layout and parse findings.
    assert lint(text, dialect, comma_position=commas) == [], text
    hanging = Style(comma_position=commas)
    before = format_sql(sql + "\n", dialect, hanging).text
    assert format_sql(text, dialect, hanging).text == before


def test_merge():
    assert laid(MERGE) == (
        "MERGE INTO t\nUSING s\n  ON t.id = s.id\n"
        "WHEN MATCHED AND s.d = 1 THEN\n  DELETE\n"
        "WHEN MATCHED THEN\n  UPDATE SET\n    a = s.a\n    , b = s.b\n"
        "WHEN NOT MATCHED THEN\n  INSERT (id, a)\n  VALUES (s.id, s.a);\n")


def test_tsql_merge_takes_then_to_the_action():
    assert laid(MERGE, "tsql") == (
        "MERGE INTO t\nUSING s\n  ON t.id = s.id\n"
        "WHEN MATCHED AND s.d = 1\n  THEN DELETE\n"
        "WHEN MATCHED\n  THEN UPDATE SET\n    a = s.a\n    , b = s.b\n"
        "WHEN NOT MATCHED\n  THEN INSERT (id, a)\n  VALUES (s.id, s.a);\n")


def test_a_when_condition_of_several_rows_stays_level_with_when():
    out = laid(LONG_WHEN, "snowflake")
    assert ("WHEN MATCHED\nAND tgt.updated_at < src.updated_at\n"
            "AND src.is_deleted = 0\nAND src.region_code <> 'x' THEN\n  UPDATE SET\n") in out


def test_a_column_list_too_wide_for_the_insert_row_opens_a_block():
    out = laid(LONG_WHEN, width=Width(80))
    assert ("  INSERT (\n    first_column_name, second_column_name, third_column_name, "
            "fourth_column_name\n  )\n  VALUES (src.a, src.b, src.c, src.d);\n") in out
    assert max(map(len, out.split("\n"))) <= 80


def test_a_column_list_stays_on_the_insert_row_up_to_the_width():
    sql = ("merge into t using s on t.id = s.id "
           "when not matched then insert (aaaa, b) values (1, 2);")
    row = "  INSERT (aaaa, b)"
    assert row + "\n" in laid(sql, width=Width(len(row)))
    assert "  INSERT (\n    aaaa" in laid(sql, width=Width(len(row) - 1))
    assert row + "\n" in laid(sql, width=Width(Width.OFF))


def test_an_output_list_of_several_rows_stands_under_output():
    assert "OUTPUT\n  $ACTION\n  , INSERTED." in laid(OUTPUT, "tsql")
    short = "merge into t using s on t.id = s.id when matched then delete output deleted.a;"
    assert laid(short, "tsql").endswith("\nOUTPUT DELETED.a;\n")


def test_a_comment_keeps_its_row_in_a_merge():
    out = laid("merge into t using s on t.id = s.id when matched then delete -- gone\n"
               "when not matched then insert (id) values (s.id);")
    assert "WHEN MATCHED THEN\n  DELETE -- gone\nWHEN NOT MATCHED THEN\n  INSERT (id)\n" in out


@pytest.mark.parametrize("dialect,sql", [
    ("postgres", "grant select, insert, update on table s.t to role_a, role_b "
                 "with grant option;"),
    ("postgres", "revoke select on t from r;"),
    ("tsql", "grant select, insert, update, delete, references on object::analytics.a_very_long_t "
             "to reporting_role_alpha, reporting_role_beta, reporting_role_gamma;"),
    ("postgres", "alter table t add column a int;"),
    ("tsql", "declare @x int = 1;"),
])
def test_a_statement_on_one_row_stays_on_one_row(dialect, sql):
    assert laid(sql, dialect) == format_sql(sql + "\n", dialect).text
    assert laid(sql, dialect).count("\n") == 1


def test_alter_actions_are_level_with_alter_and_a_step_in_under_databricks():
    two = ("alter table analytics.very_long_table_name add column first_new_column int "
           "not null, add column second_new_column text;")
    assert laid(two) == ("ALTER TABLE analytics.very_long_table_name\n"
                         "ADD COLUMN first_new_column INT NOT NULL\n"
                         ", ADD COLUMN second_new_column TEXT;\n")
    add = ("alter table t add constraint fk_long_constraint_name_here foreign key (a_column) "
           "references other_table_with_a_long_name (x);")
    assert laid(add, "databricks") == (
        "ALTER TABLE t\n  ADD CONSTRAINT fk_long_constraint_name_here\n"
        "    FOREIGN KEY (a_column)\n    REFERENCES other_table_with_a_long_name (x);\n")


def test_declare_opens_its_subquery():
    assert laid("declare @x int = (select count(*) from t), @y int = 1;", "tsql") == (
        "DECLARE\n  @x INT = (\n    SELECT\n      COUNT(*)\n    FROM\n      t\n  )\n"
        "  , @y INT = 1;\n")


def test_a_declaration_the_width_wraps_goes_under_declare():
    out = laid("declare @aaaaaaaaaaaaaaaa nvarchar(200) = (select name from dbo.customers "
               "where id = 1);", "tsql", width=Width(40))
    assert out.startswith("DECLARE\n  @aaaaaaaaaaaaaaaa NVARCHAR(200)\n  = (\n    SELECT\n")
    assert lint(out, "tsql") == [], out


def test_distinct_on_opens_its_bracket():
    assert "SELECT DISTINCT ON (\n      b\n    )\n      b\n" in laid(
        "select a from (select distinct on (b) b from t) as x;")


def test_inside_a_routine_body():
    sql = ("create procedure p as begin merge t using s on t.id = s.id when matched then "
           "delete; declare @x int = (select max(a) from t), @y int; end")
    out = laid(sql, "tsql")
    assert "  MERGE t\n  USING s\n    ON t.id = s.id\n  WHEN MATCHED\n    THEN DELETE;\n" in out
    assert "  DECLARE\n    @x INT = (\n      SELECT\n" in out


def test_tabs_and_indent_width():
    out = laid(MERGE, indent_style="tabs")
    assert "WHEN MATCHED THEN\n\tUPDATE SET\n\t\ta = s.a\n" in out
    out = laid(MERGE, indent_width=4)
    assert "WHEN MATCHED THEN\n    UPDATE SET\n        a = s.a\n" in out


def test_a_column_named_like_a_merge_word_opens_no_branch():
    out = laid("merge into t using s on t.when = s.when and t.id = s.id when matched then delete;")
    assert "  ON t.when = s.when\n  AND t.id = s.id\nWHEN MATCHED THEN\n" in out


def test_a_second_databricks_alter_action_stays_level_with_the_first():
    assert laid("alter table analytics.very_long_table_name add column first_new_column int "
                "not null, add column second_new_column string;", "databricks") == (
        "ALTER TABLE analytics.very_long_table_name\n"
        "  ADD COLUMN first_new_column INT NOT NULL\n"
        "  , ADD COLUMN second_new_column STRING;\n")


@pytest.mark.parametrize("dialect", [d for d in DIALECTS if d != "tsql"])
def test_a_column_named_output_is_not_the_output_clause(dialect):
    sql = ("merge into t using s on t.id = s.id when matched then update set a = 1, output = 2 "
           "when not matched then insert (id) values (s.id);")
    assert laid(sql, dialect).splitlines()[4:] == [
        "  UPDATE SET", "    a = 1", "    , output = 2", "WHEN NOT MATCHED THEN",
        "  INSERT (id)", "  VALUES (s.id);"]


@pytest.mark.parametrize("words, own", [
    ("SET a = 1 OUTPUT inserted.a", True), ("DELETE OUTPUT deleted.a", True),
    ("SET output = 1", False), ("SET a = 1 , output = 1", False), ("SET a = output", False),
    ("SET a = b + output", False), ("SET output . a = 1", False)])
def test_tsql_tells_the_output_clause_from_a_column(words, own):
    items = block._items(f"MERGE INTO t USING s ON a = b WHEN MATCHED THEN UPDATE {words}",
                         "tsql")
    block._pair(items)
    block._mark_merge(items, "tsql")
    assert any(i.merge == "OUTPUT" for i in items) is own
