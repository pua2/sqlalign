"""T-SQL needs no `;`, so the splitter also cuts before a statement-leading word (#248).

A cut is lossless (the parts concatenate to the input) and a wrong one costs a
decline, never a wrong format, so every doubt below is resolved as "no cut".
Every input is generic.
"""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.splitter import split_statements


def parts(sql):
    pieces = split_statements(sql, "tsql")
    assert "".join(pieces) == sql
    return pieces


CUTS = {
    "select_then_select": ("select a into #g from t where x = 1\nselect a from #g\n", 2),
    "same_line": ("select 1 select 2", 2),
    "dml_run": ("insert t values (1)\nupdate t set a = 2\ndelete from t\ntruncate table t", 4),
    "variables": ("declare @a int\nset @a = 1\nprint @a\nselect @a = 2", 4),
    "set_options": ("set nocount on\nset identity_insert t on\ninsert t (a) values (1)\n"
                    "set identity_insert t off", 4),
    "after_alter_all": ("alter table t nocheck constraint all\nupdate t set a = 1", 2),
    "foreign_key": ("alter table t add foreign key (a) references u (a) on delete cascade\n"
                    "insert t values (1)", 2),
    "drop_if_exists": ("drop table if exists #t\nselect 1", 2),
    "exec_print_return": ("exec p @a = 1\nprint 'x'\nreturn 0", 3),
    "try_catch": ("begin try\nselect 1\nend try\nbegin catch\nrollback\nend catch", 6),
    "after_case_end": ("select case when a = 1 then 2 else 3 end as x\nfrom t\nselect 2", 2),
    "after_cte": ("with c as (select 1 a)\nselect * from c\nselect 2", 2),
    "after_insert_select": ("insert into t (a)\nselect a from u\nselect 2", 2),
    "after_insert_exec": ("insert t exec p @a = 1\nexec q", 2),
    "after_update_set": ("update t set a = 1\nset nocount on", 2),
    "after_table_hint": ("select a from t with (nolock)\nselect b from u with (nolock)", 2),
    "after_merge": ("merge t using u on t.a = u.a when matched then delete;\nselect 1", 2),
    "if_else": ("if @x = 1\n  select 1\nelse\n  select 2\nselect 3", 2),
    "after_go": ("select 1\nGO\nselect 2\nselect 3", 4),
}


CUTS.update({
    "else_insert_select": ("if @a = 1\n    print 'x'\nelse\n    insert into t (a)\n    select a\n"
                           "    from u\n    where b = 1\nselect 2", 2),
    "else_update_set": ("if @a = 1\n    print 'x'\nelse\n    update t\n    set a = 1, b = 2\n"
                        "    where c = 3\nselect 2", 2),
    "else_with": ("if @a = 1\n    print 'x'\nelse\n    with c as (select 1 a)\n"
                  "    select * from c\nselect 2", 2),
    "after_begin_end_blocks": ("if @a = 1 begin print 'x' end else begin print 'y' end\n"
                               "update t set a = 1", 6),
    "nested_else_if": ("if @a = 1 print 'x'\nelse if @a = 2 update t set a = 1\n"
                       "else insert t select 1\nselect 2", 2),
})


@pytest.mark.parametrize("sql,count", CUTS.values(), ids=CUTS.keys())
def test_a_statement_leading_word_starts_a_new_part(sql, count):
    assert len(parts(sql)) == count


KEPT = {
    "else_branch_update": "if @a = 1 update t set a = 1 else update t set a = 2",
    "else_branch_insert": "if @a = 1 print 'x' else insert into t (a) select a from u where b = 1",
    "else_if_chain": "if @a = 1 print 'x' else if @a = 2 update t set a = 1 else print 'z'",
    "bulk_insert": "bulk insert t\nfrom 'f'",
    "begin_tran": "begin distributed transaction",
    "save_tran": "save tran sp1",
    "cursor_words": "open c\nclose c\ndeallocate c",
    "grant_deny_revoke": "grant select on t to u\ndeny update on t to u\nrevoke insert on t from u",
    "trigger_toggle": "disable trigger tr on t\nenable trigger tr on t",
    "alter_set": "alter database d set recovery simple",
    "execute_as": "execute as user = 'u'",
    "union": "select 1 union\nselect 2 union all\nselect 3 except\nselect 4 intersect\nselect 5",
    "insert_select": "insert into t (a)\nselect a from u",
    "insert_exec": "insert t exec p @a = 1",
    "cte": "with c as (select 1 a), d as (select 2 b)\nselect * from c, d",
    "cte_dml": "with c as (select 1 a)\ndelete from t where a in (select a from c)",
    "cte_columns": "with c (a) as (select 1)\nselect a from c",
    "update_set": "update t\nset a = 1\nfrom t",
    "case_end": "select case when a = 1 then 2\nend as x, case when b then 1 else 0\nend from t",
    "table_hint": "select a from t with (nolock) where a = 1",
    "check_option": "alter table t with check add constraint c check (a > 0)",
    "merge": ("merge t using u on t.a = u.a\nwhen matched then update set b = 1\n"
              "when not matched then insert (a) values (1)\n"
              "when not matched by source then delete"),
    "cursor": "declare c cursor for\nselect a from t for update of a",
    "subquery": "select * from (select 1 a\nselect 2) x",
    "exists": "select 1 where exists (select 1\nupdate)",
    "foreign_key": ("alter table t add foreign key (a) references u (a) "
                    "on delete cascade on update cascade"),
    "alter_alter": "alter table t drop column a\nalter table t alter column b int",
    "view": "create view v as\nselect 1 a",
    "procedure": "create procedure p as\nselect 1\nselect 2\nupdate t set a = 1\n",
    "grant": "grant select, insert, update on t to u",
    "string": "select 'x\nselect 2' a",
    "bracketed": "select [a\nselect b] from t",
    "comments": "select a -- select 2\n/* delete from t\nselect 3 */ from t",
    "variable_named_like_keyword": "select @select, @delete, #update from t",
    "dotted": "select t.select, t.end from t",
}


@pytest.mark.parametrize("sql", KEPT.values(), ids=KEPT.keys())
def test_a_word_that_belongs_to_the_statement_is_not_a_cut(sql):
    assert parts(sql) == [sql]


def test_an_own_line_comment_leads_the_statement_below_it():
    assert parts("select 1 -- trailing\n-- leading\nselect 2") == [
        "select 1 -- trailing\n", "-- leading\nselect 2"]


def test_a_block_comment_between_statements_leads_the_next_one():
    assert parts("select 1 /* c\nd */ select 2") == ["select 1 ", "/* c\nd */ select 2"]


def test_two_statements_without_a_semicolon_are_formatted_one_by_one():
    result = format_sql("select a from t where x = 1\nselect   b from u\n", "tsql")
    assert result.statements == 2 and not result.declines
    assert result.text == "SELECT a\nFROM t\nWHERE x = 1\n\nSELECT b\nFROM u\n"


def test_a_hand_wrapped_statement_stays_one_statement():
    sql = "select a,\n       b\nfrom t\nwhere x = 1\n"
    assert format_sql(sql, "tsql").statements == 1


@pytest.mark.parametrize("sql", [c[0] for c in CUTS.values()])
def test_the_result_is_a_fixed_point_and_never_changes_what_it_means(sql):
    once = format_sql(sql, "tsql")
    assert format_sql(once.text, "tsql").text == once.text
    assert not [d for d in once.declines if d.kind in ("safety", "error")]


def test_a_piece_the_parser_refuses_is_declined_by_name_and_kept():
    sql = "if @x = 1 begin select  1 end else begin select  2 end\n"
    result = format_sql(sql, "tsql")
    assert result.declines and all(d.reason for d in result.declines)
    assert [d.reason for d in result.declines] == ["IfBlock"]
    assert result.text == "if @x = 1 begin SELECT 1 end else begin SELECT 2 end\n"


@pytest.mark.parametrize("dialect", ["postgres", "redshift", "snowflake", "databricks"])
def test_other_dialects_still_need_a_semicolon(dialect):
    sql = "select a from t\nselect b from u\ninsert into t values (1)\n"
    assert split_statements(sql, dialect) == [sql]
    result = format_sql(sql, dialect)
    assert result.statements == 1 and result.text == sql


def test_postgres_behaves_as_before_for_the_same_text():
    sql = "select a from t;\nselect b from u;\n"
    assert split_statements(sql, "postgres") == ["select a from t;", "\nselect b from u;\n"]


@pytest.mark.parametrize("sql,expected", [
    ("select top (1 + 1) a from t", "SELECT TOP (1 + 1) a\nFROM t"),
    ("select top (@n+1) a from t", "SELECT TOP (@n + 1) a\nFROM t"),
    ("select top (select count(*) from u) a from t",
     "SELECT TOP (SELECT COUNT(*) FROM u) a\nFROM t"),
    ("select top 5 a from t", "SELECT TOP 5 a\nFROM t"),
    ("select top @n a from t", "SELECT TOP @n a\nFROM t"),
    ("select top (1+1) percent a from t", "SELECT TOP (1 + 1) PERCENT a\nFROM t"),
])
def test_a_top_count_that_is_not_a_number_or_variable_keeps_its_parentheses(sql, expected):
    result = format_sql(sql, "tsql")
    assert result.text == expected and not result.declines
    assert format_sql(result.text, "tsql").text == expected


def test_an_empty_select_is_declined_by_name():
    result = format_sql("select ;", "tsql")
    assert result.text == "select ;"
    assert [d.reason for d in result.declines] == ["SELECT with no select list"]


def test_an_if_else_with_a_multi_line_body_comes_back_byte_identical():
    sql = ("if @a = 1\n    print 'x'\nelse\n    insert into t (a)\n    select a\n"
           "    from u\n    where b = 1\n")
    result = format_sql(sql, "tsql")
    assert result.text == sql and result.declines
