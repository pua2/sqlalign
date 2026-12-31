"""Field-trial tests for sqlalign --dialect postgres and redshift (written against 1.7.0).

One test per repro case of the Redshift/Postgres field trial (172 cases). Each test
carries the check the trial used to call a case broken, turned round: the test passes
when the symptom is gone. IDs match planning/field-1.7.md (N, S, D, C ids are the 1.6
trial's, P ids the 1.7 trial's).

* Plain tests pin behaviour that is right on current main.
* `@OPEN(id, ticket)` tests are `xfail(strict=True)`: the symptom still happens. When a
  fix lands the test XPASSes and fails the suite, the cue to delete the marker.
* `when=` limits a marker to the sqlglot versions where the symptom happens.

Tickets (a `*` marks an id whose marker depends on the sqlglot version):

#303         P2a P2i P2j P3d P3e P3f P8s P8t
#305         P8h*
#308         P5l P7e* P7k  (decided in 1.8: see the changelog; the markers stay)
fixed in 1.8 P2b P2c P2d P2e P2f P2g P2h P8j P8k P8m P8n P8o
             (#309: a layout given up on is a named decline)
#311         N9a
fixed in 1.8 S2b S6b P6a P8l (#311)
fixed in 1.8 P1a P1b P1c P1d P1e P1f P1g P1h P1i P1j P8a P8b P8c P8d P8e P8f P8g P8i (#305)
fixed in 1.8 D18 D19 D22 P3a P3b P3c P3g P3h P3i P5a P5b P5c P5d P5e P5f P5g P5h P5i P5j P5k
             P7a P7b P7c P7d P7i P7j P8p P8q P8r P8u P8v P8w P8x P8y P8z P8za (#308)
fixed in 1.8 D08 D10 P4a P4b P4c P4d P4e P4f P4g P4h P4i P4j P4k P4l P4m P4n P4o P7f P7g P7h (#306)
fixed in 1.7 N1a N2a N2b N3a N3b N3c N3d N4a N4b N4c N5a N5b N6a N6b N6c N6d N6e N6f N6g N6h N6i
             N7a N7b N7c N8a N8b N8c S1a S1b S2a S3a S3b S4a S4b S4c S4d S4e S4f S5a D01 D02 D03
             D04 D05 D06 D07 D09 D11 D12 D13 D14 D15 D16 D17 D20 D21 D23 D24 D25 D26 D27 D28 D29
             D30 D31 D32 D33 C1

All SQL is generic: no table, column or object name comes from a real codebase.
"""

import io
from contextlib import redirect_stderr, redirect_stdout
from types import SimpleNamespace

import pytest
import sqlglot

from sqlalign.cli import main

# The lock file pins sqlglot 30.14.0; newer 30.x releases change how these cases parse.
# The threshold is not bisected: it only has to hold for 30.14.0 and the newest release.
NEW_SQLGLOT = tuple(int(p) for p in sqlglot.__version__.split(".")[:3]) > (30, 14, 0)

PROC = "create or replace procedure a.p() language plpgsql as $$ begin\n"
END = "\nend; $$;"
CONCAT = " || '|' || ".join(
    f"coalesce(cast(a.{n}_column_name as varchar), '')"
    for n in ("first", "second", "third", "fourth", "fifth")
)


def OPEN(finding, ticket, when=True):
    return pytest.mark.xfail(when, strict=True, reason=f"open trial finding {finding} (#{ticket})")


def assert_abandoned_by_name(r, name):
    """The layout gave up on the statement: a warning names the construct, and the
    statement is not counted as handled (the case used to be silent)."""
    assert f"layout abandoned ({name} would be respelt)" in r.err, r.err
    assert len([ln for ln in r.out.splitlines() if ln.strip()]) == 1


def run(dialect, sql, tmp_path):
    """Format `sql` the way the CLI does for a file and return its stdout and stderr."""
    path = tmp_path / "case.sql"
    path.write_text(sql + "\n")
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        main(["--isolated", "--dialect", dialect, "--stdout", str(path)])
    return SimpleNamespace(out=out.getvalue(), err=err.getvalue())


def test_n1a_doubled_quote_redshift(tmp_path):
    r = run(
        "redshift",
        ("comment on view a.b is 'Today''s snapshot';\ncomment on column a.b.c is 'x';\nselect 1;"),
        tmp_path,
    )
    assert "would change a string literal or comment" not in r.err


def test_n2a_update_from_two_tables(tmp_path):
    r = run(
        "postgres",
        (
            "update a.r mpr set e = 1, u = now() from a.c csc, a.m mpm "
            "where csc.id = mpr.c_id and mpm.id = mpr.m_id;"
        ),
        tmp_path,
    )
    assert "would change semantics" not in r.err


def test_n2b_update_from_join(tmp_path):
    r = run(
        "redshift",
        (
            "update t set d = u.d, b = bk.id from tu u left join pb bk "
            "on u.d between bk.x and bk.y where t.r = u.r;"
        ),
        tmp_path,
    )
    assert "would change semantics" not in r.err


def test_n3a_comment_before_and_moves_up(tmp_path):
    r = run(
        "postgres",
        ("select a\n     , b\nfrom t\nwhere c = 1\n  -- next filter explained here\n  and d = 2;"),
        tmp_path,
    )
    assert "c = 1 -- next filter" not in r.out


def test_n3b_comment_before_group_by_moves_up(tmp_path):
    r = run("postgres", ("select a\nfrom t\nwhere d = 2\n-- final note\ngroup by a;"), tmp_path)
    assert "d = 2 -- final note" not in r.out


def test_n3c_comment_before_semicolon_moves_after(tmp_path):
    r = run("postgres", ("select a\nfrom t\njoin b using (id)\n-- load guard removed\n;"), tmp_path)
    assert "; -- load guard removed" not in r.out


def test_n3d_comment_before_select_item_moves_up(tmp_path):
    r = run("postgres", ("select a\n     -- rule one\n     , b\nfrom t;"), tmp_path)
    assert "a -- rule one" not in r.out


def test_n4a_body_casing_if_exists(tmp_path):
    r = run("postgres", PROC + "drop table if exists q;" + END, tmp_path)
    assert "if EXISTS" not in r.out


def test_n4b_body_casing_ctas_select(tmp_path):
    r = run(
        "postgres",
        PROC + "create temp table t as (select a, b from x where a = 1);" + END,
        tmp_path,
    )
    assert "(select" not in r.out


def test_n4c_body_casing_types(tmp_path):
    r = run("postgres", PROC + "create temp table q (a int, b text);" + END, tmp_path)
    assert "a int" not in r.out


def test_n5a_from_values_one_line(tmp_path):
    r = run(
        "postgres",
        "select * from (values "
        + ", ".join(
            f"({55871464 + i}, cast('2025-08-31' as date), cast('2025-09-29' as date))"
            for i in range(12)
        )
        + ") g (product_line_id, start_date, end_date);",
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 200


def test_n5b_values_alias_gains_as(tmp_path):
    r = run(
        "postgres",
        ("select g.a from (values (1, 2), (3, 4)) g (a, b) join t x on x.a = g.a;"),
        tmp_path,
    )
    assert "AS g" not in r.out


def test_n6a_cased_only_date_literal(tmp_path):
    r = run("postgres", "select a from t where d >= date '2026-09-01' and e = 1;", tmp_path)
    assert len([ln for ln in r.out.splitlines() if ln.strip()]) > 1


def test_n6b_cased_only_len(tmp_path):
    r = run("redshift", "select len(a) as l from t where b > 1;", tmp_path)
    assert len([ln for ln in r.out.splitlines() if ln.strip()]) > 1


def test_n6c_cased_only_union_distinct(tmp_path):
    r = run(
        "postgres",
        ("select a from t where x = 1 union distinct select a from u where y = 2;"),
        tmp_path,
    )
    assert len([ln for ln in r.out.splitlines() if ln.strip()]) > 1


def test_n6d_cased_only_ilike_operator(tmp_path):
    r = run("postgres", "select a from t where b ~~* '%x%' and c = 1;", tmp_path)
    assert len([ln for ln in r.out.splitlines() if ln.strip()]) > 1


def test_n6e_cased_only_char_length(tmp_path):
    r = run("postgres", "select char_length(a) as n from t where b = 1;", tmp_path)
    assert len([ln for ln in r.out.splitlines() if ln.strip()]) > 1


def test_n6f_cased_only_ltrim_chars(tmp_path):
    r = run("postgres", "select ltrim(a, 'x') as n from t where b = 1;", tmp_path)
    assert len([ln for ln in r.out.splitlines() if ln.strip()]) > 1


def test_n6g_cased_only_index_nulls_last(tmp_path):
    r = run(
        "postgres",
        (
            "create index some_long_index_name_for_the_table on "
            "a.some_long_table_name (column_one desc nulls last, "
            "column_two, column_three);"
        ),
        tmp_path,
    )
    assert len([ln for ln in r.out.splitlines() if ln.strip()]) > 1


def test_n6h_cased_only_bare_identity(tmp_path):
    r = run("redshift", "create table a.b (id integer identity, x int);", tmp_path)
    assert len([ln for ln in r.out.splitlines() if ln.strip()]) > 1


def test_n6i_respell_declines_procedure(tmp_path):
    r = run(
        "postgres",
        PROC + ("insert into a.t select a from s where d >= date '2026-09-01';") + END,
        tmp_path,
    )
    assert "respell" not in r.err


def test_n7a_sqlmesh_this_model(tmp_path):
    r = run("redshift", "select a from @this_model where a < 0;", tmp_path)
    assert "parse error" not in r.err


def test_n7b_sqlmesh_macro_var(tmp_path):
    r = run("redshift", "select a from t where u >= @start_date and u < @end_date;", tmp_path)
    assert len([ln for ln in r.out.splitlines() if ln.strip()]) > 1


def test_n7c_sqlmesh_model_header(tmp_path):
    r = run("redshift", ("MODEL (name a.b, kind FULL);\nselect a from b;"), tmp_path)
    assert "parse error" not in r.err


def test_n8a_python_placeholder_expr(tmp_path):
    r = run("postgres", "select val from test_table where id > {min_id} + 1;", tmp_path)
    assert "round-trip" not in r.err


def test_n8b_python_placeholder_table(tmp_path):
    r = run("postgres", "SELECT MAX(id) AS min_id FROM {table}", tmp_path)
    assert "parse error" not in r.err


def test_n8c_jinja_inside_string(tmp_path):
    r = run(
        "postgres",
        ("select val from t where id > {{ params.min_id }} and d = '{{ ds }}';"),
        tmp_path,
    )
    assert "not maskable" not in r.err


def test_n9a_verbatim_keeps_lower_case(tmp_path):
    r = run("redshift", "alter table a.b owner to reporting;", tmp_path)
    assert "alter table" not in r.out


def test_s1a_insert_single_column_list(tmp_path):
    r = run("postgres", "insert into ops.test_table(val) values ('Purple');", tmp_path)
    assert "(  val)" not in r.out


def test_s1b_insert_column_list_shape(tmp_path):
    r = run(
        "postgres",
        ("insert into z (id, name, created_at) values (1, 'a', now()), (2, 'b', now());"),
        tmp_path,
    )
    assert "(  id" not in r.out


def test_s2a_merge_flush_left(tmp_path):
    r = run(
        "redshift",
        (
            "merge into a.t as target using (select 1 as id) as source "
            "on target.id = source.id when matched then update set x = 1 "
            "when not matched then insert (id) values (source.id);"
        ),
        tmp_path,
    )
    assert "WHEN MATCHED\nTHEN UPDATE" not in r.out


def test_s2b_merge_strips_as(tmp_path):
    r = run(
        "redshift",
        (
            "merge into a.t as target using s as source on target.id = "
            "source.id when matched then update set x = 1;"
        ),
        tmp_path,
    )
    assert "a.t target" not in r.out


def test_s3a_blank_line_after_cte(tmp_path):
    r = run(
        "postgres",
        ("create temp table t as with c as (select a from x) select a from c;"),
        tmp_path,
    )
    assert ")\n\nSELECT" not in r.out


def test_s3b_blank_line_between_cte_and_insert(tmp_path):
    r = run(
        "postgres", ("with d as (select 1 as id) insert into z (id) select id from d;"), tmp_path
    )
    assert ")\n\nINSERT" not in r.out


def test_s4a_alias_padding_from_one_long_item(tmp_path):
    r = run(
        "postgres",
        (
            "select a as short_alias, min(case when let.name = "
            "'cancelled' then le.effective_date else null end) - "
            "min(case when let.name = 'issued' then le.effective_date "
            "else null end) + coalesce(x.days_offset, 0) as "
            "days_to_cancelled, b as other from t;"
        ),
        tmp_path,
    )
    assert "a" + " " * 60 not in r.out


def test_s4b_boolean_chain_not_wrapped(tmp_path):
    r = run(
        "postgres",
        (
            "select a, is_x and is_y and is_z and "
            "some_long_flag_name_number_one and "
            "some_long_flag_name_number_two and "
            "some_long_flag_name_number_three as ok from t;"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 100


def test_s4c_in_list_not_wrapped(tmp_path):
    r = run(
        "postgres",
        (
            "select a from t where c in ('seller_principal', "
            "'seller_co_principal', 'partner_principal', "
            "'partner_co_principal', 'seller_interest', "
            "'seller_customary_fee', 'seller_co_interest');"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 100


def test_s4d_sum_case_minus_sum_case_not_wrapped(tmp_path):
    r = run(
        "postgres",
        (
            "select sum(case when debit.name in ('interest_ar', "
            "'interest_due_ar') then lt.amount else 0 end) - sum(case "
            "when credit.name in ('interest_ar', 'interest_due_ar') then "
            "lt.amount else 0 end) as net from t;"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 100


def test_s4e_concat_case_chain_not_wrapped(tmp_path):
    r = run(
        "postgres",
        "select "
        + " || ".join(
            f"case when t.c{i} = s.c{i} or (t.c{i} is null and s.c{i} is null) "
            f"then '' else 'c{i} ' end"
            for i in range(6)
        )
        + " as diff_columns from t join s on s.id = t.id;",
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 100


def test_s4f_create_index_one_line(tmp_path):
    r = run(
        "postgres",
        (
            "create unique index order_totals_by_cost_type_main_uniq on "
            "reports.order_totals_by_cost_type_main (report_month, "
            "cost_type, customer_source, product_line_kind, "
            "customer_type) where is_current;"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 100


def test_s5a_body_ctas_unparenthesised_not_laid_out(tmp_path):
    r = run(
        "postgres",
        PROC
        + ("create temp table t as select a, b from x join y on y.id = x.id where a = 1;")
        + END,
        tmp_path,
    )
    assert "AS SELECT a, b FROM x" not in r.out


def test_s6a_body_end_gains_semicolon(tmp_path):
    r = run("postgres", PROC + ("delete from a.t;\nend $$;"), tmp_path)
    assert "END;" not in r.out


def test_s6b_neq_respelled_by_default(tmp_path):
    r = run("postgres", "select a from t where b <> 1;", tmp_path)
    assert "!=" not in r.out


def test_d01_comment_in_body_declines_procedure(tmp_path):
    r = run(
        "postgres",
        PROC
        + (
            "create temporary table tmp as (\n"
            "  select a\n"
            "       , b -- keep\n"
            "  from t\n"
            ");\n"
            "insert into a.t select a from tmp;"
        )
        + END,
        tmp_path,
    )
    assert "comment inside a procedural clause" not in r.err


def test_d02_comment_in_update(tmp_path):
    r = run("postgres", ("update a set b = 1 -- why\nwhere c = 2;"), tmp_path)
    assert "comments outside a plain SELECT" not in r.err


def test_d03_comment_in_case_branch(tmp_path):
    r = run(
        "postgres",
        ("select a\n     , case when b = 1 then 2 -- two\n            else 3 end as c\nfrom t;"),
        tmp_path,
    )
    assert "comment buried in expression" not in r.err


def test_d04_comment_first_line_of_cte(tmp_path):
    r = run(
        "postgres", ("with a as (\n  -- first cte\n  select 1 as x\n)\nselect x from a;"), tmp_path
    )
    assert "comment outside a modelled clause" not in r.err


def test_d05_comment_after_insert_columns(tmp_path):
    r = run("postgres", ("insert into a.t (x) -- cols\nselect 1;"), tmp_path)
    assert "comment outside a modelled clause" not in r.err


def test_d06_comment_after_ctas_as(tmp_path):
    r = run("postgres", ("create table a.t as\n-- why\nselect 1 as x from y;"), tmp_path)
    assert "comment outside a modelled clause" not in r.err


def test_d07_comment_recovery_mismatch(tmp_path):
    r = run(
        "postgres",
        (
            "select a\n"
            "     -- rule one\n"
            "     , case when b = 1 then 'x'\n"
            "     -- rule two\n"
            "            when b = 2 then 'y' end as c\n"
            "from t;"
        ),
        tmp_path,
    )
    assert "comment recovery mismatch" not in r.err


def test_d08_change_a_comment_after_subquery_item(tmp_path):
    r = run(
        "postgres",
        (
            "select (select b.name from e b where b.id = a.id) as brand  "
            "--noqa\n"
            "     , a.id as file_id\n"
            "from a;"
        ),
        tmp_path,
    )
    assert "would change a comment" not in r.err


def test_d09_change_a_comment_after_create_table_paren(tmp_path):
    r = run(
        "redshift",
        ("create table a.c (  -- noqa: PRS\n    a timestamp with time zone\n  , b date\n);"),
        tmp_path,
    )
    assert "would change a comment" not in r.err


def test_d10_multiple_trailing_comments(tmp_path):
    r = run("postgres", ("select a -- one\n, b /* two */ -- three\nfrom c;"), tmp_path)
    assert "multiple trailing comments" not in r.err


def test_d11_multiple_leading_comments(tmp_path):
    r = run(
        "postgres",
        ("select\n      -- one\n      -- two\n      a / 7 as w\n    , b\nfrom t;"),
        tmp_path,
    )
    assert "multiple leading comments" not in r.err


def test_d12_lock_redshift(tmp_path):
    r = run("redshift", "LOCK a.b.c;", tmp_path)
    assert "(LOCK)" not in r.err


def test_d13_lock_postgres(tmp_path):
    r = run("postgres", "LOCK TABLE a.b IN EXCLUSIVE MODE;", tmp_path)
    assert "(LOCK)" not in r.err


def test_d14_if_multi_statement_branch(tmp_path):
    r = run(
        "postgres",
        PROC + ("if x > 1 then delete from a.t; insert into a.t select 1; end if;") + END,
        tmp_path,
    )
    assert "multi-statement branch" not in r.err


def test_d15_if_branch_sql_statement(tmp_path):
    r = run("postgres", PROC + "if x > 1 then insert into a.t select 1; end if;" + END, tmp_path)
    assert "IF branch: SQL statement" not in r.err


def test_d16_if_elsif(tmp_path):
    r = run(
        "postgres",
        PROC
        + (
            "if x > 1 then raise notice 'a'; elsif x > 0 then raise "
            "notice 'b'; else raise notice 'c'; end if;"
        )
        + END,
        tmp_path,
    )
    assert "ELSIF" not in r.err


def test_d17_if_with_nested_begin(tmp_path):
    r = run("postgres", PROC + "if x > 1 then begin delete from a.t; end; end if;" + END, tmp_path)
    assert "plpgsql IF" not in r.err


def test_d18_for_loop(tmp_path):
    r = run(
        "postgres",
        PROC + "for r in select a from t loop raise notice 'x'; end loop;" + END,
        tmp_path,
    )
    assert "expected END" not in r.err


def test_d19_while_loop(tmp_path):
    r = run("postgres", PROC + "while x > 1 loop x := x - 1; end loop;" + END, tmp_path)
    assert "expected END" not in r.err


def test_d20_exception_block(tmp_path):
    r = run(
        "postgres",
        PROC + ("begin delete from a.t; exception when others then raise notice 'x'; end;") + END,
        tmp_path,
    )
    assert "unsupported construct" not in r.err


def test_d21_do_block(tmp_path):
    r = run("postgres", "DO $$ BEGIN RAISE NOTICE 'x'; END $$;", tmp_path)
    assert "(DO)" not in r.err


def test_d22_inout_parameter(tmp_path):
    r = run(
        "redshift",
        (
            "create or replace procedure d.p(p_id inout varchar(32)) as "
            "$$ begin p_id := md5('x'); end; $$ language plpgsql;"
        ),
        tmp_path,
    )
    assert "parse error" not in r.err


def test_d23_table_tablespace(tmp_path):
    r = run(
        "postgres",
        ("create table if not exists a.t (id int, x text) tablespace pg_default;"),
        tmp_path,
    )
    assert "TableSpaceProperty" not in r.err


def test_d24_table_with_storage_params(tmp_path):
    r = run("postgres", "create table a.t (id int, x text) with (fillfactor = 90);", tmp_path)
    assert "table property: Property" not in r.err


def test_d25_matview_with_no_data(tmp_path):
    r = run(
        "postgres",
        ("create materialized view a.v as select count(*) as n from t with no data;"),
        tmp_path,
    )
    assert "(CREATE)" not in r.err


def test_d26_matview_tablespace(tmp_path):
    r = run(
        "postgres",
        (
            "create materialized view if not exists a.v tablespace "
            "pg_default as select 1 as n from t with data;"
        ),
        tmp_path,
    )
    assert "(CREATE)" not in r.err


def test_d27_index_schema_qualified_name(tmp_path):
    r = run("postgres", "create index a.i on a.t (x);", tmp_path)
    assert "(CREATE)" not in r.err


def test_d28_external_function(tmp_path):
    r = run(
        "redshift",
        (
            "create or replace external function a.f(varchar) returns "
            "varchar stable lambda 'fn' iam_role 'arn';"
        ),
        tmp_path,
    )
    assert "(CREATE)" not in r.err


def test_d29_alter_replica_identity(tmp_path):
    r = run("postgres", "alter table a.t replica identity using index i;", tmp_path)
    assert "(ALTER)" not in r.err


def test_d30_union_order_by(tmp_path):
    r = run("postgres", "select a from b union all select a from c order by 1;", tmp_path)
    assert "setop arg: order" not in r.err


def test_d31_union_limit(tmp_path):
    r = run("postgres", "select a from b union all select a from c limit 5;", tmp_path)
    assert "setop arg" not in r.err


def test_d32_in_subquery_in_join_condition(tmp_path):
    r = run(
        "postgres",
        (
            "select 1 as x from a.lo lo join a.c c on lo.id = c.lo_id "
            "and lo.status_id in (select id from a.offer_status_names "
            "where name in ('accepted')) left join b.ct ct on ct.id = "
            "c.ct_id;"
        ),
        tmp_path,
    )
    assert "too long for its row" not in r.err


def test_d33_cross_join_values(tmp_path):
    r = run(
        "postgres",
        ("insert into a.t (x) select v.x from a.s s cross join (values (1), (2)) v (x);"),
        tmp_path,
    )
    assert "join: non-table" not in r.err


def test_c1_show_config_needs_a_file():
    assert main(["--isolated", "--show-config"]) == 0


def test_p1a_concat_chain_not_wrapped(tmp_path):
    r = run(
        "redshift",
        "select a.id as id, getdate() as inserted_at, md5(" + CONCAT + ") as row_hash from t a;",
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 120


def test_p1b_alias_padding_follows_longest_item(tmp_path):
    r = run(
        "redshift",
        "select a.id as id, getdate() as inserted_at, md5(" + CONCAT + ") as row_hash from t a;",
        tmp_path,
    )
    assert "GETDATE()" + " " * 100 not in r.out


def test_p1c_update_set_concat_not_wrapped(tmp_path):
    r = run("postgres", "update t set hash = md5(" + CONCAT + ") where id > 0;", tmp_path)
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 120


def test_p1d_merge_using_subquery_one_line(tmp_path):
    r = run(
        "redshift",
        (
            "merge into tgt using (select s.product_line_id, "
            "s.review_result_id, s.actual_shipping_order_created_date, "
            "s.rpt_created_at, s.seller, s.customer_source from src s "
            "where s.rn = 1) as source on tgt.id = "
            "source.product_line_id when matched then update set seller "
            "= source.seller when not matched then insert (id, seller) "
            "values (source.product_line_id, source.seller);"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 120


def test_p1e_case_inside_function_not_wrapped(tmp_path):
    r = run(
        "postgres",
        (
            "select cast(pd.total_balance + case when pd.holiday_date > "
            "pd.report_date or pd.holiday_date is null then least(case "
            "when pd.product_line_kind = 'standard_plan' then "
            "pd.max_interest_income - pd.interest_income when "
            "pd.product_line_kind = 'revolving_plan' then "
            "pd.other_income else 0 end, 99999) else 0 end as "
            "numeric(12,2)) as adjusted_balance from pd;"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 120


def test_p1f_parenthesised_or_chain_not_wrapped(tmp_path):
    r = run(
        "postgres",
        (
            "select 1 from rds join rs on rds.id = rs.id and "
            "((rds.agent_state_date is null) != (rs.agent_state_date is "
            "null) or rds.agent_state_date != rs.agent_state_date or "
            "(rds.agent_state_time_of_day_cst is null) != "
            "(rs.agent_state_time_of_day_cst is null) or "
            "rds.agent_state_time_of_day_cst != "
            "rs.agent_state_time_of_day_cst);"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 120


def test_p1g_row_in_subquery_hangs_far_right(tmp_path):
    r = run(
        "postgres",
        (
            "delete from acc where (acc.vendor_call_id, acc.call_date, "
            "acc.call_at, acc.call_type_clean, acc.ani, "
            "acc.customer_account_id, acc.agent_id, "
            "acc.order_status_at_time_of_call) in (select "
            "vendor_call_id, call_date, call_at, call_type_clean, ani, "
            "customer_account_id, agent_id, status from tmp);"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 120


def test_p1h_on_conflict_list_not_wrapped(tmp_path):
    r = run(
        "postgres",
        (
            "insert into t (a, b) select a, b from s on conflict "
            "(cost_month, cost_week, cost_source_control_id, "
            "coalesce(cost_source_type_id, -1), "
            "coalesce(cost_lead_type_id, -1), coalesce(seller_group_id, "
            "-1), coalesce(state_province_id, -1)) do update set b = "
            "excluded.b;"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 120


def test_p1i_any_array_not_wrapped(tmp_path):
    r = run(
        "postgres",
        (
            "select 1 from gla where gla.d::text = 'approve'::text or "
            "gla.d::text = 'decline'::text and (gla.dc_text::text = "
            "any(array['Account - Statement current balance "
            "negative'::character varying, 'Account - Average balance "
            "recent negative'::character varying, 'Account - Day after "
            "payroll balance low'::character varying]::text[]));"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 120


def test_p1j_sum_filter_minus_sum_filter_not_wrapped(tmp_path):
    r = run(
        "postgres",
        (
            "select (coalesce(sum(tlg.amount) filter(where "
            "tlg.ledger_event_type = 're_balance_ledger' and tlg.credit "
            "in ('interest_ar', 'interest_due_ar', "
            "'provisional_interest_ar', 'customary_fee_ar')), 0) - "
            "coalesce(sum(tlg.amount) filter(where tlg.ledger_event_type "
            "= 're_balance_ledger' and tlg.debit in ('interest_ar', "
            "'interest_due_ar')), 0)) as net_interest from tlg;"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 120


def test_p2a_get_diagnostics_internal_error(tmp_path):
    r = run(
        "redshift",
        (
            "create procedure p() as $$ declare n int; begin delete from "
            "t; get diagnostics n := row_count; end; $$ language plpgsql;"
        ),
        tmp_path,
    )
    assert "internal formatter error" not in r.err


def test_p2i_apostrophe_in_declare_comment_internal_error(tmp_path):
    r = run(
        "postgres",
        (
            "create or replace procedure app.p() language plpgsql as $$\n"
            "declare\n"
            "    -- keep in step with the report's list\n"
            "    v_statuses text[] := array['open', 'paid'];\n"
            "begin\n"
            "    delete from orders where order_status = "
            "any(v_statuses);\n"
            "end;\n"
            "$$;"
        ),
        tmp_path,
    )
    assert "internal formatter error" not in r.err


def test_p3i_delete_using_two_aliased_tables(tmp_path):
    r = run(
        "postgres",
        (
            "delete from orders o using payments p, payment_statuses ps "
            "where p.order_id = o.order_id and ps.status_id = "
            "p.status_id;"
        ),
        tmp_path,
    )
    assert "would change semantics" not in r.err


def test_p2j_apostrophe_in_comment_before_if(tmp_path):
    r = run(
        "postgres",
        (
            "create or replace procedure app.p() language plpgsql as $$\n"
            "begin\n"
            "    /* skip unless a rule's updated_at changed */\n"
            "    if exists (select 1 from rules where updated_at > "
            "current_date) then\n"
            "        delete from orders_summary;\n"
            "    end if;\n"
            "end;\n"
            "$$;"
        ),
        tmp_path,
    )
    assert "would change semantics" not in r.err


def test_p2b_body_statement_line_number(tmp_path):
    r = run(
        "redshift",
        (
            "create procedure p() as $$\n"
            "begin\n"
            "\n"
            "\n"
            "\n"
            "create table t (a int) partition by range (a);\n"
            "end;\n"
            "$$ language plpgsql;"
        ),
        tmp_path,
    )
    assert "line 1:" not in r.err


def test_p2c_mod_is_laid_out_as_written(tmp_path):
    r = run("postgres", "select mod(a, 7) as m from s where b = 1;", tmp_path)
    assert r.err == "" and r.out.startswith("SELECT MOD(a, 7) AS m\n")


def test_p2d_strpos_keeps_its_arguments_and_is_laid_out(tmp_path):
    r = run("postgres", "select strpos(a, 'x') as m from s where b = 1;", tmp_path)
    assert r.err == "" and r.out.startswith("SELECT STRPOS(a, 'x') AS m\n")


def test_p2e_power_operator_left_unformatted_silently(tmp_path):
    r = run("postgres", "select a ^ 2 as m from s where b = 1;", tmp_path)
    assert_abandoned_by_name(r, "^")


def test_p2f_convert_timezone_is_laid_out_as_written(tmp_path):
    r = run("redshift", "select convert_timezone('UTC', a) as m from s where b = 1;", tmp_path)
    assert r.err == "" and r.out.startswith("SELECT CONVERT_TIMEZONE('UTC', a) AS m\n")


def test_p2g_add_months_is_laid_out_as_written(tmp_path):
    r = run("redshift", "select add_months(a, 1) as m from s where b = 1;", tmp_path)
    assert r.err == "" and r.out.startswith("SELECT ADD_MONTHS(a, 1) AS m\n")


def test_p2h_charindex_keeps_its_arguments_and_is_laid_out(tmp_path):
    r = run("redshift", "select charindex('x', a) as m from s where b = 1;", tmp_path)
    assert r.err == "" and r.out.startswith("SELECT CHARINDEX('x', a) AS m\n")


def test_p3a_extract_dow_in_arithmetic(tmp_path):
    r = run("redshift", "select mod(8 - extract(dow from d), 7)::int from s;", tmp_path)
    assert "would change semantics" not in r.err


def test_p3b_create_table_like(tmp_path):
    r = run("redshift", "create temporary table t (like s.u);", tmp_path)
    assert "would change semantics" not in r.err


def test_p3c_round_decimal_literal(tmp_path):
    r = run("postgres", "select round(10.00, 2) from s;", tmp_path)
    assert "cannot round-trip" not in r.err


def test_p3d_varchar_max(tmp_path):
    r = run("redshift", "create temporary table t (a varchar(max));", tmp_path)
    assert "token changed" not in r.err


def test_p3e_sysdate_lower_case(tmp_path):
    r = run("redshift", "create temp table t as select sysdate as inserted_at from s;", tmp_path)
    assert "token changed" not in r.err


def test_p3f_offset_before_limit(tmp_path):
    r = run("postgres", "select a from t order by a offset 5 limit 1;", tmp_path)
    assert "token changed" not in r.err
    assert r.err == "" and r.out.endswith("OFFSET 5 LIMIT 1;\n")


def test_p3g_backslash_in_redshift_string(tmp_path):
    r = run("redshift", "select regexp_substr(a, '(\\d+\\w?)') from t;", tmp_path)
    assert "token changed" not in r.err


def test_p3h_escaped_double_quote_in_redshift_string(tmp_path):
    r = run("redshift", "select replace(a, '\\\"', '') from t;", tmp_path)
    assert "token changed" not in r.err


def test_p4a_comment_in_create_table_columns(tmp_path):
    r = run(
        "redshift", ("create table s.t (\n  id int, -- the id\n  name varchar(10)\n);"), tmp_path
    )
    assert "comments outside a plain SELECT" not in r.err


def test_p4b_comment_after_create_table_paren(tmp_path):
    r = run("redshift", ("create table s.t (  -- noqa: PRS\n    id int\n);"), tmp_path)
    assert "comment recovery mismatch" not in r.err


def test_p4c_comment_between_union_branches(tmp_path):
    r = run("postgres", ("select a from s\n-- second half\nunion all\nselect a from r;"), tmp_path)
    assert "comments outside a plain SELECT" not in r.err


def test_p4d_comment_in_merge(tmp_path):
    r = run(
        "redshift",
        ("merge into t using s on t.id = s.id\n-- update\nwhen matched then update set a = s.a;"),
        tmp_path,
    )
    assert "comments outside a plain SELECT" not in r.err


def test_p4e_comment_after_table_property(tmp_path):
    r = run(
        "redshift",
        ("create table s.t (\n  id int\n)\ndiststyle key distkey (id) -- by id\nsortkey (id);"),
        tmp_path,
    )
    assert "comments outside a plain SELECT" not in r.err


def test_p4f_comment_inside_in_list(tmp_path):
    r = run("postgres", ("select a\nfrom s\nwhere a in (1, -- one\n            2);"), tmp_path)
    assert "comment buried in expression" not in r.err


def test_p4g_comment_inside_function_args(tmp_path):
    r = run("postgres", ("select coalesce(a, -- first\n                b) as z\nfrom s;"), tmp_path)
    assert "comment buried in expression" not in r.err


def test_p4h_comment_in_lateral_subquery(tmp_path):
    r = run(
        "postgres",
        (
            "select a\n"
            "from s\n"
            "left join lateral (\n"
            "  select max(e.id) as id\n"
            "  from e\n"
            "  -- newest only\n"
            "  where e.s_id = s.id\n"
            ") ei on true;"
        ),
        tmp_path,
    )
    assert "comment buried in expression" not in r.err


def test_p4i_comment_after_case_when(tmp_path):
    r = run(
        "postgres",
        (
            "create temporary table t as\n"
            "select case when -- for seller books\n"
            "                 a = 1 then 'x'\n"
            "            else -- other\n"
            "                 'y'\n"
            "       end as z\n"
            "from s;"
        ),
        tmp_path,
    )
    assert r.err == ""


def test_p4j_comment_in_delete(tmp_path):
    r = run("postgres", ("delete from t\n-- old rows\nwhere b = 2;"), tmp_path)
    assert "comment outside a modelled clause" not in r.err


def test_p4k_comment_between_ctes(tmp_path):
    r = run(
        "postgres",
        (
            "with src as (\n"
            "  select a from s\n"
            ")\n"
            "-- next\n"
            ", b as (select a from src)\n"
            "select a from b;"
        ),
        tmp_path,
    )
    assert "comment outside a modelled clause" not in r.err


def test_p4l_comment_after_distinct(tmp_path):
    r = run("postgres", ("select distinct -- one per id\n       a\nfrom s;"), tmp_path)
    assert "comment after DISTINCT" not in r.err


def test_p4m_comment_before_update_from(tmp_path):
    r = run("postgres", ("update t\nset a = s.a\n-- source\nfrom s\nwhere t.id = s.id;"), tmp_path)
    assert "own-line comment before FROM" not in r.err


def test_p4n_commented_out_line_at_end_of_cte(tmp_path):
    r = run(
        "postgres",
        ("with c as (\n  select a\n  from s\n  -- where a > 1\n)\nselect a from c;"),
        tmp_path,
    )
    assert "own-line comment at the end of a CTE body" not in r.err


def test_p4o_comment_before_semicolon(tmp_path):
    r = run("redshift", ("select cast('daily' as varchar(20))\n  -- done\n  ;"), tmp_path)
    assert "own-line comment before the statement terminator" not in r.err


def test_p5a_merge_when_matched_and(tmp_path):
    r = run(
        "redshift",
        (
            "merge into t using s on t.id = s.id when matched and s.a <> "
            "t.a then update set a = s.a when not matched then insert "
            "(id) values (s.id);"
        ),
        tmp_path,
    )
    assert "MERGE conditional WHEN" not in r.err


def test_p5b_timestamp_without_time_zone_with_tablespace(tmp_path):
    r = run(
        "postgres",
        ("create table s.t (processed_at timestamp without time zone) tablespace pg_default;"),
        tmp_path,
    )
    assert "TableSpaceProperty" not in r.err


def test_p5c_unlogged_table(tmp_path):
    r = run("postgres", "create unlogged table t as select a from s;", tmp_path)
    assert "UnloggedProperty" not in r.err


def test_p5d_cte_column_list(tmp_path):
    r = run("postgres", "with c (a, b) as (select 1, 2) select a from c;", tmp_path)
    assert "CTE column list" not in r.err


def test_p5e_execute_into(tmp_path):
    r = run(
        "redshift",
        (
            "create procedure p() as $$ declare n int; begin execute "
            "'select count(*) from t' into n; end; $$ language plpgsql;"
        ),
        tmp_path,
    )
    assert "EXECUTE ... INTO" not in r.err


def test_p5f_super_array_unnest(tmp_path):
    r = run("redshift", "select x from t s, s.type_code_arr as x;", tmp_path)
    assert "join: non-table" not in r.err


def test_p5g_lateral_without_alias(tmp_path):
    r = run("postgres", "select a from t, lateral (select t.b is not null as flag);", tmp_path)
    assert "derived table: missing alias" not in r.err


def test_p5h_matview_backup_no(tmp_path):
    r = run(
        "redshift",
        ("create materialized view s.v backup no auto refresh no as select a from t;"),
        tmp_path,
    )
    assert "BackupProperty" not in r.err


def test_p5i_nonatomic_procedure(tmp_path):
    r = run(
        "redshift",
        (
            "create or replace procedure p() nonatomic as $$ begin "
            "delete from t; end; $$ language plpgsql;"
        ),
        tmp_path,
    )
    assert "unparsed procedure" not in r.err


def test_p5j_create_role(tmp_path):
    r = run("redshift", "create role new_role;", tmp_path)
    assert "unparsed statement" not in r.err


def test_p5k_create_schema_authorization(tmp_path):
    r = run("redshift", "create schema if not exists new_role authorization new_role;", tmp_path)
    assert "unparsed statement" not in r.err


@OPEN("P5l", 308)
def test_p5l_psycopg_escaped_percent(tmp_path):
    r = run(
        "postgres",
        (
            "select a from s where d between %(start_date)s::date and "
            "%(end_date)s::date and id %% 10 = 0;"
        ),
        tmp_path,
    )
    assert "parse error" not in r.err


def test_p7a_while_inside_else_branch(tmp_path):
    r = run(
        "redshift",
        (
            "create or replace procedure app.p() as $$\n"
            "declare\n"
            "    v_pos int := 1;\n"
            "begin\n"
            "    if v_pos is null then\n"
            "        v_pos := 0;\n"
            "    else\n"
            "        while v_pos <= 10 loop\n"
            "            v_pos := v_pos + 1;\n"
            "        end loop;\n"
            "    end if;\n"
            "end;\n"
            "$$ language plpgsql;"
        ),
        tmp_path,
    )
    assert "no END IF" not in r.err


def test_p7b_if_elsif_inside_while(tmp_path):
    r = run(
        "redshift",
        (
            "create or replace procedure app.p() as $$\n"
            "declare\n"
            "    v_idx int := 1;\n"
            "    v_name varchar(20);\n"
            "begin\n"
            "    while v_idx <= 3 loop\n"
            "        if v_idx = 1 then\n"
            "            v_name := 'one';\n"
            "        elsif v_idx = 2 then\n"
            "            v_name := 'two';\n"
            "        else\n"
            "            v_name := 'three';\n"
            "        end if;\n"
            "        v_idx := v_idx + 1;\n"
            "    end loop;\n"
            "end;\n"
            "$$ language plpgsql;"
        ),
        tmp_path,
    )
    assert "ELSIF without its block" not in r.err


def test_p7c_execute_into_on_next_line(tmp_path):
    r = run(
        "redshift",
        (
            "create or replace procedure app.p(p_field varchar(10)) as "
            "$$\n"
            "declare\n"
            "    v_old varchar(100);\n"
            "begin\n"
            "    execute 'select cast(' || quote_ident(p_field) || ' as "
            "varchar(4000)) from settings'\n"
            "    into v_old;\n"
            "end;\n"
            "$$ language plpgsql;"
        ),
        tmp_path,
    )
    assert "would respell" not in r.err


def test_p7d_with_oids_and_time_without_time_zone(tmp_path):
    r = run(
        "postgres",
        ("create table app.calls (call_time time without time zone) with (oids = false);"),
        tmp_path,
    )
    assert "table property: Property" not in r.err


@OPEN("P7e", 308, when=NEW_SQLGLOT)
def test_p7e_redshift_date_part_cast(tmp_path):
    r = run(
        "redshift",
        ("select date_part('hour'::text, o.created_at) as created_hour from orders o;"),
        tmp_path,
    )
    assert "parse error" not in r.err


def test_p7f_trailing_comment_after_case_item(tmp_path):
    r = run(
        "postgres",
        (
            "select o.order_id as order_id\n"
            "     , case when o.paid_at is not null then 1 end as "
            "source_id -- from payments\n"
            "from orders o;"
        ),
        tmp_path,
    )
    assert "would change a comment" not in r.err


def test_p7g_commented_out_where_in_insert(tmp_path):
    r = run(
        "postgres",
        (
            "insert into order_flags (flag)\n"
            "select o.payload -> 'data' ->> 'flag' as flag\n"
            "from orders o\n"
            "--where cast(o.created_at as date) between '2019-09-01' and "
            "'2019-09-30'\n"
            "where cast(o.created_at as date) between current_date - 7 "
            "and current_date - 1;"
        ),
        tmp_path,
    )
    assert "own-line comment before WHERE" not in r.err


def test_p7h_body_statement_comments_then_block_comment(tmp_path):
    r = run(
        "postgres",
        (
            "create or replace procedure app.p() language plpgsql as $$\n"
            "begin\n"
            "  delete from orders o\n"
            "  where o.is_test = 0 -- see note 1\n"
            "    and o.channel <> 'web'; -- see note 2\n"
            "/* Note 1: - test orders are kept\n"
            "*/\n"
            "end;\n"
            "$$;"
        ),
        tmp_path,
    )
    assert "comment inside a plpgsql statement" not in r.err


def test_p7i_in_subquery_too_long_for_its_row(tmp_path):
    r = run(
        "postgres",
        (
            "select a.customer_id\n"
            "from (select o.customer_id, o.order_id from orders o) a\n"
            "left join scheduled_shipments_with_long_name sp1 on "
            "sp1.order_id = a.order_id\n"
            "                                               and "
            "sp1.shipment_type_identifier   in (select id from "
            "shipment_types where name in ('replacement'))\n"
            "                                               and "
            "sp1.shipment_status_identifier not in (select id from "
            "shipment_statuses where name in ('skipped', 'canceled'));"
        ),
        tmp_path,
    )
    assert "too long for its row" not in r.err


def test_p7j_colon_bind_parameter(tmp_path):
    r = run(
        "postgres", ("select o.order_id from orders o where o.brand_name = :brand_name;"), tmp_path
    )
    assert "cannot round-trip" not in r.err


@OPEN("P7k", 308)
def test_p7k_exists_double_parens_one_line(tmp_path):
    r = run(
        "postgres",
        ("select exists((select o.order_id from orders o where o.order_id = 1)) as has_order;"),
        tmp_path,
    )
    assert len([ln for ln in r.out.splitlines() if ln.strip()]) > 1


def test_p8a_alias_padding_past_width(tmp_path):
    r = run(
        "postgres",
        (
            "select o.order_id as order_id, o.payload -> 'data' -> "
            "'shipping_address_verification' ->> "
            "'primary_phone_line_type_is_mobile' as "
            "primary_phone_line_type_is_mobile, o.payload -> 'data' ->> "
            "'x' as x from orders o;"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 110


def test_p8b_join_padding_past_width(tmp_path):
    r = run(
        "postgres",
        (
            "select 1 from warehouse_reporting.inventory_management.produ"
            "ct_catalog_entries pce join warehouse_reporting.inventory_ma"
            "nagement.product_catalog_entry_statuses_history st on "
            "st.product_catalog_entry_status_identifier = "
            "pce.product_catalog_entry_status_identifier join regions r "
            "on r.id = pce.region_id;"
        ),
        tmp_path,
    )
    assert "JOIN regions" + " " * 40 not in r.out


def test_p8c_condition_padding_past_width(tmp_path):
    r = run(
        "postgres",
        (
            "select 1 from a join b on coalesce(a.sales_channel_control_i"
            "dentifier, -1) = coalesce(b.sales_channel_control_identifier"
            ", -1) and coalesce(a.raw_marketing_campaign_identifier_value"
            ", '-1') = coalesce(b.raw_marketing_campaign_identifier_value"
            ", '-1') and a.x = b.x;"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 110


def test_p8d_function_args_not_wrapped(tmp_path):
    r = run(
        "postgres",
        (
            "select greatest(o.updated_at, coalesce(s.updated_at, "
            "'1970-01-01'::timestamp), coalesce(p.updated_at, "
            "'1970-01-01'::timestamp), coalesce(r.updated_at, "
            "'1970-01-01'::timestamp)) as order_last_updated_at from "
            "orders o;"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 120


def test_p8e_window_inside_call_not_wrapped(tmp_path):
    r = run(
        "postgres",
        (
            "select coalesce(lag(p.effective_date) over (partition by "
            "p.order_id, p.customer_id order by p.effective_date, "
            "p.payment_id), o.order_created_date) as "
            "previous_effective_date from payments p;"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 120


def test_p8f_plus_chain_not_wrapped(tmp_path):
    r = run(
        "postgres",
        (
            "update order_totals set invoice_amount = "
            "coalesce(base_price_total_amount, 0) + "
            "coalesce(product_recurring_fee_amount, 0) + "
            "coalesce(vendor_recurring_fee_amount, 0) + "
            "coalesce(shipping_fee_amount, 0) + coalesce(tax_amount, 0) "
            "where id > 0;"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 120


def test_p8g_if_exists_subquery_collapsed(tmp_path):
    r = run(
        "postgres",
        (
            "create or replace procedure app.p() language plpgsql as $$\n"
            "begin\n"
            "    if exists (\n"
            "        select 1\n"
            "        from order_monthly_summary\n"
            "        where reporting_month = current_date\n"
            "        group by brand_name, origination_month, "
            "transaction_month, customer_flag\n"
            "        having count(*) > 1\n"
            "    ) then\n"
            "        raise exception 'duplicate rows';\n"
            "    end if;\n"
            "end;\n"
            "$$;"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 120


@OPEN("P8h", 305, when=not NEW_SQLGLOT)
def test_p8h_drop_table_list_not_wrapped(tmp_path):
    r = run(
        "postgres",
        (
            "drop table if exists tmp_highest_credit, "
            "tmp_special_comments, tmp_last_payment_data, "
            "tmp_account_statuses, tmp_scheduled_payments, "
            "tmp_contractual_payments, tmp_balances, "
            "tmp_zero_balance_dates;"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 120


def test_p8i_add_constraint_not_wrapped(tmp_path):
    r = run(
        "postgres",
        (
            "alter table app.order_items add constraint "
            "fk_order_items_product_catalog_entries_credit_ratings "
            "foreign key (product_catalog_entry_id) references "
            "app.product_catalog_entries;"
        ),
        tmp_path,
    )
    assert max((len(ln) for ln in r.out.splitlines()), default=0) <= 120


def test_p8j_grant_partly_cased(tmp_path):
    r = run(
        "postgres",
        ("grant select, insert, update on all tables in schema app to reporting_reader;"),
        tmp_path,
    )
    assert "GRANT select, insert, UPDATE" not in r.out


def test_p8k_copy_partly_cased(tmp_path):
    r = run(
        "redshift",
        (
            "copy app.orders from 's3://example-bucket/orders/' iam_role "
            "'arn:aws:iam::123456789012:role/loader' csv ignoreheader 1;"
        ),
        tmp_path,
    )
    assert "csv ignoreheader" not in r.out


def test_p8l_explain_analyze_not_formatted(tmp_path):
    r = run(
        "postgres",
        ("explain analyze select order_id from orders where status = 'open' and customer_id = 1;"),
        tmp_path,
    )
    assert len([ln for ln in r.out.splitlines() if ln.strip()]) > 1


def test_p8m_top_n_left_unformatted(tmp_path):
    r = run(
        "redshift", ("select top 10 order_id, amount from orders order by amount desc;"), tmp_path
    )
    assert_abandoned_by_name(r, "TOP")


def test_p8n_convert_left_unformatted(tmp_path):
    r = run(
        "redshift",
        ("select convert(varchar, amount) as amount_text from orders where status = 'open';"),
        tmp_path,
    )
    assert_abandoned_by_name(r, "CONVERT")


def test_p8o_mixed_set_operations_left_unformatted(tmp_path):
    r = run(
        "postgres",
        (
            "select order_id from orders union select order_id from "
            "orders_archive intersect select order_id from orders_all "
            "except select 1;"
        ),
        tmp_path,
    )
    if NEW_SQLGLOT:
        assert "layout abandoned" in r.err, r.err
    else:
        assert len([ln for ln in r.out.splitlines() if ln.strip()]) > 1


def test_p8p_psql_meta_command_swallows_next_statement(tmp_path):
    r = run("postgres", ("\\set ON_ERROR_STOP on\nselect order_id, status from orders;"), tmp_path)
    assert "parse error" not in r.err


def test_p8q_unnest_with_ordinality(tmp_path):
    r = run(
        "postgres",
        (
            "select x.val from orders o cross join lateral "
            "unnest(o.tags) with ordinality as x(val, idx);"
        ),
        tmp_path,
    )
    assert "would change semantics" not in r.err


def test_p8r_redshift_sql_function(tmp_path):
    r = run(
        "redshift",
        (
            "create or replace function app.f_double(x int) returns int "
            "stable as $$ select $1 * 2 $$ language sql;"
        ),
        tmp_path,
    )
    assert "would change semantics" not in r.err


def test_p8s_tablesample_bernoulli(tmp_path):
    r = run("postgres", "select order_id from orders tablesample bernoulli (10);", tmp_path)
    assert "token changed" not in r.err


def test_p8t_copy_format_as_parquet(tmp_path):
    r = run(
        "redshift",
        (
            "copy app.orders from 's3://example-bucket/orders/' iam_role "
            "'arn:aws:iam::123456789012:role/loader' format as parquet;"
        ),
        tmp_path,
    )
    assert "token changed" not in r.err


def test_p8u_redshift_column_named_raw(tmp_path):
    r = run("redshift", "select e.raw as raw_text from events e where e.event_id = 1;", tmp_path)
    assert "cannot round-trip" not in r.err


def test_p8v_insert_parenthesised_select(tmp_path):
    r = run(
        "redshift", ("insert into app.orders (select order_id from app.orders_staging);"), tmp_path
    )
    assert "INSERT body" not in r.err


def test_p8w_alter_table_append(tmp_path):
    r = run("redshift", "alter table app.orders append from app.orders_staging;", tmp_path)
    assert "unparsed statement" not in r.err


def test_p8x_matview_auto_refresh_yes(tmp_path):
    r = run(
        "redshift",
        (
            "create materialized view app.orders_mv auto refresh yes as "
            "select customer_id from app.orders;"
        ),
        tmp_path,
    )
    assert "AutoRefreshProperty" not in r.err


def test_p8y_external_table(tmp_path):
    r = run(
        "redshift",
        (
            "create external table spectrum.orders (order_id int) stored "
            "as parquet location 's3://example-bucket/orders/';"
        ),
        tmp_path,
    )
    assert "ExternalProperty" not in r.err


def test_p8z_identity_with_encode(tmp_path):
    r = run(
        "redshift",
        (
            "create table app.orders (order_id bigint identity(1,1) not "
            "null encode az64, status varchar(20));"
        ),
        tmp_path,
    )
    assert "GeneratedAsIdentityColumnConstraint" not in r.err


def test_p8za_temp_table_on_commit_drop(tmp_path):
    r = run(
        "postgres",
        ("create temp table tmp_orders on commit drop as select order_id from orders;"),
        tmp_path,
    )
    assert "unparsed statement" not in r.err


def test_p6a_language_moved_before_body(tmp_path):
    r = run(
        "redshift",
        ("create or replace procedure p() as $$ begin delete from t; end; $$ language plpgsql;"),
        tmp_path,
    )
    assert "LANGUAGE plpgsql\nAS $$" not in r.out
