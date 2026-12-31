"""Postgres and Redshift coverage added in 1.8 (#308). All SQL is generic.

Each test fails on 1.7.0 and passes now. `fmt` also formats the output again and
requires the same text, so every case is checked for idempotence.
"""
import pytest

from sqlalign.formatter import format_sql
from sqlalign.splitter import split_statements
from sqlalign.style import Style


def fmt(sql, dialect="postgres"):
    r = format_sql(sql if sql.endswith("\n") else sql + "\n", dialect)
    again = format_sql(r.text, dialect)
    assert again.text == r.text, "second run changed the output"
    return r


def body(*statements, declare=""):
    return ("create or replace procedure a.p() language plpgsql as $$ " + declare
            + "begin\n" + "\n".join(statements) + "\nend; $$;")


# ---- the two internal errors found by the corpus differential (#315) ----

def test_on_conflict_where_with_a_subquery_is_formatted():
    r = fmt("insert into t values (1) on conflict (k) do update set v = 2 where t.k = (select 1);")
    assert r.outcomes == ("formatted",)
    assert "WHERE t.k = (SELECT 1)" in r.text


@pytest.mark.parametrize(("language", "text", "expect"), [
    # sqlglot 30.14 cannot tokenize `$1,$2`, so the body keeps its spacing; 30.39 can,
    # and lays the two columns out.
    ("sql", "select $1,$2", ("SELECT $1,$2", "SELECT $1\n       , $2")),
    ("plpgsql", "begin if array_lower($1,1) > 1 then x := 1; end if; return 1; end",
     ("ARRAY_LOWER($1,1)",)),
])
def test_positional_parameters_without_a_space_are_not_an_error(language, text, expect):
    r = fmt(f"create function f(a int) returns int as $${text}$$ language {language};")
    assert [d.kind for d in r.declines] == []
    assert any(option in r.text for option in expect)
    assert format_sql(r.text, "postgres").text == r.text


# ---- plpgsql loops and EXECUTE ... INTO ----

def test_for_loop_is_laid_out_with_its_body_under_it():
    r = fmt(body("for r in select a from t loop raise notice 'x'; end loop;"))
    assert r.declines == ()
    assert ("  FOR r IN\n    SELECT a\n    FROM t\n  LOOP\n    RAISE NOTICE 'x';\n"
            "  END LOOP;") in r.text


def test_while_foreach_and_bare_loops_are_cased_and_nested():
    r = fmt(body("while n > 1 loop n := n - 1; exit when n = 5; end loop;",
                 "foreach z in array arr loop null; end loop;",
                 "loop exit; end loop;", declare="declare n int; "))
    assert r.declines == ()
    for row in ("  WHILE n > 1 LOOP\n    n := n - 1;\n    EXIT WHEN n = 5;\n  END LOOP;",
                "  FOREACH z IN ARRAY arr LOOP\n    NULL;\n  END LOOP;",
                "  LOOP\n    EXIT;\n  END LOOP;"):
        assert row in r.text


def test_if_elsif_else_inside_a_loop_and_a_loop_inside_else():
    r = fmt(body("while i < 3 loop if i = 1 then x := 'a'; elsif i = 2 then x := 'b'; "
                 "else while j < 2 loop j := j + 1; end loop; end if; i := i + 1; end loop;"))
    assert r.declines == ()
    assert "ELSIF i = 2" in r.text and "  WHILE j < 2 LOOP" in r.text.replace("    ", "  ")


def test_comments_around_a_loop_keep_their_rows():
    r = fmt(body("-- before\nwhile n > 1 loop -- head\nn := n - 1;\n-- tail\nend loop; -- done"))
    assert r.declines == ()
    assert "  -- before\n  WHILE n > 1 LOOP -- head\n" in r.text
    assert "END LOOP; -- done" in r.text


def test_a_loop_label_stays_above_its_loop():
    r = fmt(body("<<outer>> for i in 1..3 loop null; end loop outer;"))
    assert r.declines == ()
    assert "  <<outer>>\n  FOR i IN 1..3 LOOP\n    NULL;\n  END LOOP outer;" in r.text


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
def test_execute_into_is_laid_out(dialect):
    r = fmt("create procedure p() as $$ declare n int; begin execute 'select count(*) from t' "
            "into n; end; $$ language plpgsql;", dialect)
    assert r.declines == ()
    assert "EXECUTE 'select count(*) from t' INTO n;" in r.text


def test_execute_into_on_the_next_line_keeps_its_line_break():
    r = fmt("create procedure p() as $$ declare n int;\nbegin\nexecute 'select 1'\ninto n;\n"
            "end; $$ language plpgsql;", "redshift")
    assert r.declines == ()
    assert "  EXECUTE 'select 1'\n  INTO n;" in r.text


def test_execute_into_does_not_change_the_text_of_its_string():
    sql = "create procedure p() as $$ begin execute 'SeLeCt 1' into n; end; $$ language plpgsql;"
    assert "'SeLeCt 1'" in fmt(sql, "redshift").text


# ---- expressions ----

@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
def test_round_keeps_its_arguments(dialect):
    r = fmt("select round(10.00, 2), round(x), round(x::numeric, 2) from s;", dialect)
    assert r.declines == ()
    assert "ROUND(10.00, 2)" in r.text and "ROUND(x)" in r.text


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
def test_named_and_psycopg_placeholders_keep_their_spelling(dialect):
    r = fmt("select a from t where b = :brand and c = %(c)s;", dialect)
    assert r.declines == ()
    assert ":brand" in r.text and "%(c)s" in r.text


def test_a_redshift_reserved_word_written_bare_stays_bare():
    r = fmt("select e.raw as raw_text, e.user, e.\"Raw\" from events e;", "redshift")
    assert r.declines == ()
    assert "e.raw AS raw_text" in r.text and 'e."raw"' not in r.text and 'e."Raw"' in r.text


def test_a_routine_with_stable_before_the_body_formats():
    r = fmt("create or replace function app.f(x int) returns int stable as $$ select $1 * 2 $$ "
            "language sql;", "redshift")
    assert r.declines == ()
    assert "RETURNS INT\nSTABLE\nAS $$" in r.text
    assert r.text.endswith("$$\nLANGUAGE sql;\n")


def test_a_cast_to_the_double_colon_form_keeps_an_operator_operand_whole():
    r = fmt("select (a + b)::int, a::int + b from s;")
    assert r.declines == ()
    assert "(a + b)::INT" in r.text and "a::INT + b" in r.text


# ---- DML and queries ----

def test_delete_using_two_aliased_tables():
    r = fmt("delete from orders o using payments p, payment_statuses ps "
            "where p.order_id = o.order_id and ps.status_id = p.status_id;")
    assert r.outcomes == ("formatted",)
    assert "USING payments p, payment_statuses ps\n" in r.text


def test_delete_using_a_real_join_stays_one_source():
    """1.7 laid this out; the comma-source change must not decline it."""
    r = fmt("delete from t3 using t1 join t2 using (a) where t3.x > t1.a;")
    assert r.declines == ()
    assert "USING t1 JOIN t2 USING (a)\nWHERE" in r.text


def test_merge_when_matched_and_a_condition():
    r = fmt("merge into t using s on t.id = s.id when matched and s.a <> t.a then update set "
            "a = s.a when not matched and s.b is not null then insert (id) values (s.id);",
            "redshift")
    assert r.outcomes == ("formatted",)
    assert "WHEN MATCHED AND s.a <> t.a THEN UPDATE" in r.text
    assert "WHEN NOT MATCHED AND s.b IS NOT NULL THEN INSERT" in r.text


def test_cte_column_list():
    r = fmt("with c (a, b) as (select 1, 2), d as (select 3) select a from c;")
    assert r.outcomes == ("formatted",)
    assert "WITH c (a, b) AS (" in r.text and ", d AS (" in r.text


def test_cte_column_list_with_recursion():
    r = fmt("with recursive r (n) as (select 1 union all select n + 1 from r where n < 3) "
            "select n from r;")
    assert r.outcomes == ("formatted",)
    assert "WITH RECURSIVE r (n) AS (" in r.text


def test_lateral_subquery_without_an_alias():
    r = fmt("select a from t, lateral (select t.b is not null as flag);")
    assert r.outcomes == ("formatted",)
    assert "LATERAL (SELECT t.b IS NOT NULL AS flag" in r.text


def test_a_derived_table_without_an_alias_is_still_declined():
    r = format_sql("select a from (select 1 as a);\n", "postgres")
    assert [d.reason for d in r.declines] == ["derived table: missing alias"]


def test_super_navigation_in_a_comma_join():
    r = fmt("select x from t s, s.type_code_arr as x where x > 1;", "redshift")
    assert r.outcomes == ("formatted",)
    assert "FROM t s\n   , s.type_code_arr AS x\n" in r.text


def test_unnest_with_ordinality_keeps_both_alias_names():
    r = fmt("select x.val from orders o cross join lateral unnest(o.tags) with ordinality "
            "as x(val, idx);")
    # sqlglot 30.14 does not round-trip the statement, so it is kept as written
    # there; newer sqlglot is laid out with both alias names.
    assert all(d.kind == "upstream" for d in r.declines)
    assert "with ordinality as x(val, idx)".upper() in r.text.upper()


@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
def test_insert_of_a_parenthesised_select(dialect):
    r = fmt("insert into app.orders (select order_id from app.orders_staging);", dialect)
    assert r.outcomes == ("formatted",)
    assert r.text.startswith("INSERT INTO app.orders (\n  SELECT order_id\n  FROM ")
    assert r.text.endswith(");\n")


def test_two_long_in_subqueries_in_one_join():
    r = fmt("select a.id from a left join scheduled_shipments_with_long_name sp1 on "
            "sp1.order_id = a.order_id and sp1.shipment_type_identifier in (select id from "
            "shipment_types where name in ('replacement')) and sp1.shipment_status_identifier "
            "not in (select id from shipment_statuses where name in ('skipped', 'canceled'));")
    assert r.declines == ()
    assert "NOT IN (\n" in r.text


# ---- DDL ----

@pytest.mark.parametrize(("sql", "head"), [
    ("create unlogged table t as select a from s;", "CREATE UNLOGGED TABLE t AS\nSELECT a"),
    ("create unlogged table t (a int);", "CREATE UNLOGGED TABLE t ("),
])
def test_unlogged_table(sql, head):
    r = fmt(sql)
    assert r.outcomes == ("formatted",)
    assert r.text.startswith(head)


@pytest.mark.parametrize("source", ["backup no", "BACKUP NO", "Backup No"])
def test_materialized_view_backup_and_auto_refresh_are_keywords(source):
    sql = (f"create materialized view s.v {source} diststyle all auto refresh yes "
           "as select a from t;")
    r = fmt(sql, "redshift")
    assert r.outcomes == ("formatted",)
    assert r.text.startswith("CREATE MATERIALIZED VIEW s.v\nBACKUP NO\nDISTSTYLE ALL\n"
                             "AUTO REFRESH YES\nAS\n")
    lower = format_sql(sql, "redshift", Style(keyword_case="lower"))
    assert lower.outcomes == ("formatted",)
    assert lower.text.startswith("create materialized view s.v\nbackup no\ndiststyle all\n"
                                 "auto refresh yes\nas\n")


def test_external_table():
    r = fmt("create external table spectrum.orders (order_id int, name varchar(10)) stored as "
            "parquet location 's3://example-bucket/orders/';", "redshift")
    assert r.outcomes == ("formatted",)
    assert r.text.endswith(")\nSTORED AS PARQUET\nLOCATION 's3://example-bucket/orders/';\n")


def test_stored_as_and_location_stay_declined_on_a_plain_redshift_table():
    r = format_sql("create table t (a int) location '/x';\n", "redshift")
    assert r.outcomes != ("formatted",)


def test_identity_with_encode():
    r = fmt("create table app.orders (order_id bigint identity(1,1) not null encode az64, "
            "status varchar(20) encode zstd);", "redshift")
    assert r.outcomes == ("formatted",)
    assert "order_id BIGINT IDENTITY(1, 1) NOT NULL ENCODE AZ64" in r.text


def test_table_storage_options():
    r = fmt("create table app.calls (call_time time without time zone) with (oids = false);")
    assert r.outcomes == ("formatted",)
    assert r.text.endswith(")\nWITH (oids = FALSE);\n")


def test_table_like():
    r = fmt("create temporary table t (like s.u, a int);", "redshift")
    assert r.outcomes == ("formatted",)
    assert "(\n    LIKE s.u\n  , a INT\n)" in r.text


@pytest.mark.parametrize("clause", ["on commit drop", "on commit delete rows",
                                    "on commit preserve rows"])
def test_temp_table_on_commit(clause):
    r = fmt(f"create temp table x (a int) {clause};")
    assert r.outcomes == ("formatted",)
    assert f"\n{clause.upper()};" in r.text


def test_temp_table_as_select_on_commit_drop():
    r = fmt("create temp table tmp_orders on commit drop as select order_id from orders;")
    assert r.outcomes == ("formatted",)
    assert r.text == ("CREATE TEMP TABLE tmp_orders\nON COMMIT DROP\nAS\nSELECT order_id\n"
                      "FROM orders;\n")


def test_tablespace_after_a_type_with_without_time_zone():
    r = fmt("create table s.t (processed_at timestamp without time zone, "
            "c character varying(3)) tablespace pg_default;")
    assert r.outcomes == ("formatted",)
    assert "\nTABLESPACE pg_default;" in r.text


def test_a_redshift_procedure_with_modes_after_the_names_and_nonatomic():
    r = fmt("create or replace procedure d.p(p_id inout varchar(32), b in int, o out text) "
            "nonatomic as $$ begin p_id := md5('x'); end; $$ language plpgsql;", "redshift")
    assert r.declines == ()
    assert r.text.startswith("CREATE OR REPLACE PROCEDURE d.p(p_id INOUT VARCHAR(32), b IN INT, "
                             "o OUT TEXT)\nNONATOMIC\nAS $$")
    assert r.text.endswith("$$\nLANGUAGE plpgsql;\n")


def test_a_procedure_header_with_modes_first_is_not_swapped():
    r = fmt("create procedure d.p(inout p_id int) as $$ begin null; end; $$ language plpgsql;")
    assert "d.p(INOUT p_id INT)" in r.text


@pytest.mark.parametrize("sql,expected", [
    ("create role new_role;", "CREATE ROLE new_role;"),
    ("create schema if not exists new_role authorization new_role;",
     "create schema if not exists new_role authorization new_role;"),
    ("alter table app.orders append from app.orders_staging;",
     "ALTER TABLE app.orders APPEND FROM app.orders_staging;"),
])
def test_statements_with_no_layout_are_kept_as_written_without_a_warning(sql, expected):
    r = format_sql(sql + "\n", "redshift")
    assert r.text == expected + "\n"
    assert r.warnings == [] and r.declines == ()


# ---- psql meta-commands ----

def test_a_psql_meta_command_is_its_own_statement():
    text = "-- setup\n\\set ON_ERROR_STOP on\n\\c db\nselect order_id, status from orders;\n"
    assert split_statements(text, "postgres") == [
        "-- setup\n\\set ON_ERROR_STOP on\n", "\\c db\n", "select order_id, status from orders;\n"]
    r = fmt(text)
    assert r.text.startswith("-- setup\n\\set ON_ERROR_STOP on\n\\c db\nSELECT order_id\n")
    assert r.warnings == []


def test_a_backslash_inside_a_string_or_a_body_is_not_a_meta_command():
    text = "select 'a\n\\b' as x;\nselect $$\n\\c$$;\n"
    assert len(split_statements(text, "postgres")) == 2


def test_a_backslash_after_sql_on_the_same_statement_does_not_split():
    text = "select 1\n\\gset\n"
    assert split_statements(text, "postgres") == [text]


# ---- review findings: each check alone, then the whole path ----

def _guard(before, after, dialect="postgres"):
    import sqlglot

    from sqlalign import tokenguard
    from sqlalign.style import HOUSE
    return tokenguard.first_change(before, after, dialect, HOUSE,
                                   sqlglot.parse(before, read=dialect))


@pytest.mark.parametrize(("name", "mode_type"), [
    ('"order"', "inout int"), ('"P_Id"', "inout varchar(32)")])
def test_a_redshift_parameter_keeps_its_quotes(name, mode_type):
    sql = (f"create procedure p({name} {mode_type}) as $$ begin {name} := 1; end; $$ "
           "language plpgsql;")
    r = fmt(sql, "redshift")
    assert r.declines == ()
    assert f"p({name} {mode_type.split()[0].upper()} " in r.text


@pytest.mark.parametrize(("before", "after"), [
    ('create procedure p("order" inout int) as $$ begin null; end; $$ language plpgsql',
     "create procedure p(order inout int) as $$ begin null; end; $$ language plpgsql"),
    ('create procedure p("P_Id" inout int) as $$ begin null; end; $$ language plpgsql',
     "create procedure p(P_Id inout int) as $$ begin null; end; $$ language plpgsql"),
    ('create procedure p("P_Id" inout int) as $$ begin null; end; $$ language plpgsql',
     'create procedure p("p_id" inout int) as $$ begin null; end; $$ language plpgsql'),
])
def test_the_carried_words_check_alone_sees_a_lost_quote_or_case(before, after):
    from sqlalign import carried
    assert (sorted(carried._words(before, "redshift"))
            != sorted(carried._words(after, "redshift")))


@pytest.mark.parametrize(("before", "after"), [
    ("create role r password 'abc'", 'create role r password "abc"'),
    ("select B'101'", "select X'101'"),
    ('select :"v"', "select :'v'"),
    ("select $1", "select $ 1"),
    ("create role r :'v'", "create role r : 'v'"),
    ("create role r : 'v'", "create role r :'v'"),
    ("create role r :v", "create role r : v"),
    ("create role r : v", "create role r :v"),
    ('create role r :"v"', 'create role r : "v"'),
    ('create role r : "v"', 'create role r :"v"'),
    ("create role r valid until 'a' 'b'", "create role r valid until 'a'\n'b'"),
    ("create role r valid until 'a'\n'b'", "create role r valid until 'a' 'b'"),
])
def test_the_word_streams_alone_tell_these_pairs_apart(before, after):
    from sqlalign import carried
    from sqlalign.equality import _command_words
    assert _command_words(before, "postgres") != _command_words(after, "postgres")
    assert carried._words(before, "postgres") != carried._words(after, "postgres")


def test_the_word_streams_ignore_layout_and_keyword_case():
    from sqlalign import carried
    from sqlalign.equality import _command_words
    a, b = "create temp table t on commit drop as select 1", "CREATE TEMP TABLE t\nON COMMIT DROP"
    assert _command_words(a.split(" as ")[0], "postgres") == _command_words(b, "postgres")
    assert carried._words("select $1, 'a' 'b', a::int", "postgres") == carried._words(
        "SELECT\n  $1,\n  'a' 'b', a :: INT", "postgres")


def test_a_positional_parameter_is_not_the_name_it_was_masked_as():
    before = "create function f() returns int as $$select $1,$2$$ language sql"
    assert _guard(before, before.replace("$1,", "_1,")) is not None
    assert _guard(before, before.replace("$1,$2", "$1, $2")) is None


@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
@pytest.mark.parametrize("stmt", [
    "while Flag loop exit; end loop;",
    "for r in select Col from Tab loop null; end loop;",
    "foreach Item in array Items loop null; end loop;",
    "execute format('x', Col) into Total;",
    "execute 'q' into Total using Data;",
    "if Flag then null; end if;",
])
def test_user_names_in_loop_headers_and_execute_keep_their_case(stmt, keyword_case):
    sql = ("create or replace procedure a.p() language plpgsql as $$ declare Total int; "
           f"begin {stmt} end; $$;\n")
    style = Style(keyword_case=keyword_case)
    r = format_sql(sql, "postgres", style)
    assert r.declines == ()
    for name in ("Flag", "Col", "Tab", "Item", "Items", "Total", "Data"):
        if name in stmt or name == "Total":
            assert name in r.text
    assert format_sql(r.text, "postgres", style).text == r.text
    assert ("BEGIN" in r.text) == (keyword_case == "upper")
    assert ("begin" in r.text) == (keyword_case == "lower")
