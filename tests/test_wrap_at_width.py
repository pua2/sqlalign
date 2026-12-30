"""Constructs that wrap at the width: operator chains in a select item, `IN (...)`
lists, a scalar subquery in a predicate, CREATE INDEX and ALTER TABLE.

Each wrap is pinned three ways: its exact house output, the width boundary (a row
at the limit stays whole, one column past it breaks, width off never breaks), and
the invariants every style has to keep (means the same, idempotent, nothing
declined) across the presets.
"""
import dataclasses

import pytest
import sqlglot
from sqlglot import exp

from sqlalign.config import Width
from sqlalign.formatter import ast_equal, format_sql
from sqlalign.layout import chain
from sqlalign.style import HOUSE, PRESETS, preset_style

WIDTH = Width(80)
STYLE = dataclasses.replace(HOUSE, width=WIDTH)


def fmt(sql, dialect="postgres", style=HOUSE):
    result = format_sql(sql if sql.endswith("\n") else sql + "\n", dialect, style)
    assert not result.warnings, result.warnings
    return result.text


def padded(prefix, n):
    """An identifier of exactly `n` characters."""
    return prefix + "x" * (n - len(prefix))


# ---- select-item chains ----------------------------------------------------

BOOLEAN = ("select a, is_x and is_y and is_z and some_long_flag_name_number_one and "
           "some_long_flag_name_number_two and some_long_flag_name_number_three as ok from t;")


def test_a_boolean_chain_breaks_before_each_and():
    assert fmt(BOOLEAN) == (
        "SELECT a\n"
        "     , is_x\n"
        "   AND is_y\n"
        "   AND is_z\n"
        "   AND some_long_flag_name_number_one\n"
        "   AND some_long_flag_name_number_two\n"
        "   AND some_long_flag_name_number_three AS ok\n"
        "FROM t;\n")


def test_an_or_chain_hangs_its_operator_the_same_way():
    out = fmt(BOOLEAN.replace(" and ", " or "))
    assert "\n    OR is_y\n" in out


def test_trailing_booleans_end_each_row_and_keep_the_operands_in_a_column():
    out = fmt(BOOLEAN, style=preset_style("trailing"))
    assert out.startswith("SELECT a,\n       is_x AND\n       is_y AND\n")
    assert out.endswith("       some_long_flag_name_number_three AS ok\nFROM t;\n")


def test_an_arithmetic_chain_breaks_before_each_operator():
    sql = ("select revenue_total_amount - discount_total_amount - refund_total_amount "
           "+ adjustment_total_amount + tax_total_amount as net from t;")
    assert fmt(sql) == (
        "SELECT revenue_total_amount\n"
        "     - discount_total_amount\n"
        "     - refund_total_amount\n"
        "     + adjustment_total_amount\n"
        "     + tax_total_amount AS net\n"
        "FROM t;\n")


def test_a_concatenation_chain_hangs_its_operator_under_the_comma():
    sql = ("select first_name_column || ' ' || middle_name_column || ' ' || last_name_column "
           "|| ' ' || suffix_name_column || ' ' || nickname_column as full_name from people;")
    out = fmt(sql)
    assert out.startswith("SELECT first_name_column\n    || ' '\n    || middle_name_column\n")
    assert max(map(len, out.splitlines())) <= 100


def test_a_chain_breaks_only_at_its_own_precedence():
    sql = ("select revenue_total_amount * discount_rate_fraction * refund_rate_fraction "
           "+ adjustment_total_amount * tax_total_amount_rate as net from t;")
    assert fmt(sql) == (
        "SELECT revenue_total_amount * discount_rate_fraction * refund_rate_fraction\n"
        "     + adjustment_total_amount * tax_total_amount_rate AS net\n"
        "FROM t;\n")


def test_the_alias_column_is_set_by_the_wrapped_items_last_row():
    sql = ("select a, min(case when x = 1 then d else null end) - min(case when x = 2 then d "
           "else null end) + coalesce(y.days_offset, 0) + coalesce(y.more_days_offset, 0) as days, "
           "b from t;")
    assert fmt(sql) == (
        "SELECT a\n"
        "     , MIN(CASE WHEN x = 1 THEN d ELSE NULL END)\n"
        "     - MIN(CASE WHEN x = 2 THEN d ELSE NULL END)\n"
        "     + COALESCE(y.days_offset, 0)\n"
        "     + COALESCE(y.more_days_offset, 0) AS days\n"
        "     , b\n"
        "FROM t;\n")


def test_a_case_operand_that_passes_the_width_takes_the_case_layout():
    sql = ("select case when t.c0 = s.c0 or (t.c0 is null and s.c0 is null) then '' else 'c0 ' end "
           "|| case when t.c1 = s.c1 or (t.c1 is null and s.c1 is null) then 'one' "
           "when t.c1 > 1 and t.c1 < 5 then 'two' else 'c1 ' end || x as diff from t;")
    assert fmt(sql) == (
        "SELECT CASE WHEN t.c0 = s.c0 OR (t.c0 IS NULL AND s.c0 IS NULL) THEN '' ELSE 'c0 ' END\n"
        "    || CASE WHEN t.c1 = s.c1\n"
        "              OR (t.c1 IS NULL AND s.c1 IS NULL)\n"
        "              THEN 'one'\n"
        "            WHEN t.c1 > 1\n"
        "             AND t.c1 < 5\n"
        "              THEN 'two'\n"
        "            ELSE 'c1 '\n"
        "       END\n"
        "    || x AS diff\n"
        "FROM t;\n")


def test_a_call_around_one_case_breaks_at_the_case_inside_a_chain():
    sql = ("select sum(case when debit.name in ('interest_ar', 'interest_due_ar') then lt.amount "
           "else 0 end) - sum(case when credit.name in ('interest_ar', 'interest_due_ar') "
           "then lt.amount else 0 end) as net from t;")
    assert fmt(sql) == (
        "SELECT SUM(CASE WHEN debit.name IN ('interest_ar', 'interest_due_ar') "
        "THEN lt.amount ELSE 0 END)\n"
        "     - SUM(CASE WHEN credit.name IN ('interest_ar', 'interest_due_ar')\n"
        "                  THEN lt.amount\n"
        "                ELSE 0\n"
        "            END) AS net\n"
        "FROM t;\n")


def test_a_chain_in_a_tsql_equals_item_hangs_from_the_value():
    sql = ("select total = a_very_long_column_name_one + a_very_long_column_name_two + "
           "a_very_long_column_name_three + a_very_long_column_name_four, y = 1 from t;")
    assert fmt(sql, "tsql") == (
        "SELECT total = a_very_long_column_name_one\n"
        "             + a_very_long_column_name_two\n"
        "             + a_very_long_column_name_three\n"
        "             + a_very_long_column_name_four\n"
        "     , y     = 1\n"
        "FROM t;\n")


def test_a_chain_after_distinct_top_hangs_from_where_it_starts():
    sql = ("select distinct top 5 aaaaaaaaaaaaaaaa + bbbbbbbbbbbbbbbbbbbbb + cccccccccccccccccccc "
           "+ dddddddddddddddddddddd + eeeeeeeeeeeeeeeeeee as s, 1 as b from t;")
    assert fmt(sql, "tsql") == (
        "SELECT DISTINCT TOP 5 aaaaaaaaaaaaaaaa\n"
        "                    + bbbbbbbbbbbbbbbbbbbbb\n"
        "                    + cccccccccccccccccccc\n"
        "                    + dddddddddddddddddddddd\n"
        "                    + eeeeeeeeeeeeeeeeeee AS s\n"
        "     , 1                                  AS b\n"
        "FROM t;\n")


def test_a_chain_in_a_cte_hangs_from_the_ctes_own_column():
    out = fmt("with c as (" + BOOLEAN.rstrip(";") + ") select a from c;")
    assert "\n       , is_x\n     AND is_y\n" in out


def test_a_narrow_select_indent_puts_each_operator_ahead_of_its_operand():
    out = fmt(BOOLEAN, style=preset_style("gitlab", width=Width(80)))
    assert out.startswith("SELECT\n  a,\n  is_x\n  AND is_y\n  AND is_z\n")


def test_a_chain_carrying_a_comment_stays_on_its_row():
    sql = BOOLEAN.replace(" as ok", " as ok -- why\n").replace("select a,", "select a,\n")
    assert fmt(sql).splitlines()[1].endswith("AS ok -- why")


def test_a_chain_whose_operands_are_not_what_the_generator_prints_stays_on_its_row(monkeypatch):
    """The chain is only broken if its pieces rejoin to the generator's own text,
    so a spelling this module does not predict leaves the item as it was."""
    monkeypatch.setitem(chain._OPERATORS, exp.Add, "plus")
    item = sqlglot.parse_one(
        "select revenue_total_amount + discount_total_amount + refund_total_amount "
        "+ adjustment_total_amount + tax_total_amount as net from t;").expressions[0]
    assert chain.chain_body(item, 0, "postgres", Width()) is None


# ---- IN lists --------------------------------------------------------------

IN_LIST = ("select a from t where c in ('lender_principal', 'lender_co_principal', "
           "'participant_principal', 'participant_co_principal', 'lender_interest', "
           "'lender_customary_fee', 'lender_co_interest');")


def test_a_long_in_list_stacks_one_value_per_line():
    assert fmt(IN_LIST) == (
        "SELECT a\n"
        "FROM t\n"
        "WHERE c IN (\n"
        "          'lender_principal'\n"
        "        , 'lender_co_principal'\n"
        "        , 'participant_principal'\n"
        "        , 'participant_co_principal'\n"
        "        , 'lender_interest'\n"
        "        , 'lender_customary_fee'\n"
        "        , 'lender_co_interest'\n"
        "      );\n")


def test_a_long_not_in_list_inside_a_group_closes_with_its_group():
    sql = ("select a from t where a = 1 and (c not in ('lender_principal', 'lender_co_principal', "
           "'participant_principal', 'participant_co_principal', 'lender_interest') or d = 2);")
    out = fmt(sql)
    assert "  AND (c NOT IN (\n           'lender_principal'\n" in out
    assert "\n       )\n       OR d" in out


def test_trailing_commas_end_each_in_list_value():
    out = fmt(IN_LIST, style=preset_style("trailing"))
    assert "          'lender_principal',\n          'lender_co_principal',\n" in out
    assert out.endswith("          'lender_co_interest'\n      );\n")


# ---- a scalar subquery in a predicate --------------------------------------

SUBQUERY = ("select * from a where x = (select max(y) from b bb where bb.k = a.k and "
            "bb.longcolumnname = a.longcolumnname and bb.other = 1) and z > 1;")


def test_a_scalar_subquery_in_where_is_laid_out_like_a_query():
    assert fmt(SUBQUERY, "tsql") == (
        "SELECT *\n"
        "FROM a\n"
        "WHERE x = (SELECT MAX(y)\n"
        "           FROM b bb\n"
        "           WHERE bb.k              = a.k\n"
        "             AND bb.longcolumnname = a.longcolumnname\n"
        "             AND bb.other          = 1)\n"
        "  AND z > 1;\n")


def test_a_subquery_the_layout_declines_keeps_its_one_line():
    sql = ("select * from a where x = (select b.y from b where b.k = a.k union select c.y "
           "from c where c.k = a.k and c.another_long_column_name = a.another_long_column_name);")
    out = fmt(sql)
    assert "WHERE x = (SELECT b.y" in out
    assert fmt(out, style=dataclasses.replace(HOUSE, width=Width(75))) == out


# ---- CREATE INDEX and ALTER TABLE ------------------------------------------

INDEX = ("create unique index some_long_index_name_uniq on a.some_long_table_name "
         "(report_month, cost_type, customer_source, product_type, customer_type, "
         "other_type) where is_current;")


def test_an_index_over_the_width_breaks_before_on_and_stacks_its_columns():
    assert fmt(INDEX) == (
        "CREATE UNIQUE INDEX some_long_index_name_uniq\n"
        "ON a.some_long_table_name (\n"
        "    report_month\n"
        "  , cost_type\n"
        "  , customer_source\n"
        "  , product_type\n"
        "  , customer_type\n"
        "  , other_type\n"
        ")\n"
        "WHERE is_current;\n")


def test_an_index_whose_on_row_fits_keeps_its_columns_inline():
    sql = ("create index some_long_index_name_for_the_table on a.some_long_table_name "
           "(column_one desc nulls last, column_two, column_three);")
    assert fmt(sql) == (
        "CREATE INDEX some_long_index_name_for_the_table\n"
        "ON a.some_long_table_name (column_one DESC NULLS LAST, column_two, column_three);\n")


def test_a_short_index_stays_on_one_line():
    assert fmt("create index i on t (a, b);") == "CREATE INDEX i ON t (a, b);\n"


ALTER = ("alter table some_schema.some_long_table_name add column some_long_column_name "
         "numeric(18, 4) not null default 0;")


def test_an_alter_whose_one_action_passes_the_width_stacks_it_under_the_head():
    assert fmt(ALTER) == (
        "ALTER TABLE some_schema.some_long_table_name\n"
        "    ADD COLUMN some_long_column_name NUMERIC(18, 4) NOT NULL DEFAULT 0;\n")


def test_a_short_alter_stays_on_one_line_and_several_actions_stack():
    assert fmt("alter table t add column a int;") == "ALTER TABLE t ADD COLUMN a INT;\n"
    assert fmt("alter table t add column a int, add column b int;") == (
        "ALTER TABLE t\n    ADD COLUMN a INT\n  , ADD COLUMN b INT;\n")


# ---- the DISTINCT / TOP head and T-SQL string aliases ----------------------

CASE_AFTER_TOP = ("select distinct top 5 case when a = 1 then '" + "a" * 37 + "' "
                  "when a = 22 then '" + "b" * 37 + "' else 'c' end as total, 1 as b from t;")


def test_a_case_after_distinct_top_hangs_its_rows_from_the_case():
    assert fmt(CASE_AFTER_TOP, "tsql") == (
        "SELECT DISTINCT TOP 5 CASE WHEN a = 1  THEN 'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'\n"
        "                           WHEN a = 22 THEN 'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'\n"
        "                           ELSE 'c'\n"
        "                      END AS total\n"
        "     , 1                  AS b\n"
        "FROM t;\n")


def test_the_equals_form_of_the_same_item_hangs_from_its_value():
    sql = CASE_AFTER_TOP.replace("end as total", "end").replace("case when", "total = case when")
    out = fmt(sql, "tsql")
    assert "\n                                   WHEN a = 22" in out


def test_string_aliases_join_the_equals_column():
    out = fmt("select [My Col] = a, \"Col\" = b, N'x' = c, 'y' = d from t;", "tsql")
    assert out == ("SELECT [My Col] = a\n     , \"Col\"    = b\n     , N'x'     = c\n"
                   "     , 'y'      = d\nFROM t;\n")


# ---- the width boundary ----------------------------------------------------
#
# Each case builds a statement whose one wide row is exactly `length` columns,
# against `Width(80)`, whose limit at these columns is 85: a row at the limit
# stays whole and one column past it breaks.

LIMIT = WIDTH.limit(7)


def _chain(length):
    # `SELECT <chain> AS ok`: 7 + chain + 6 columns.
    first = padded("a", length - 7 - 6 - len(" AND bb AND cc"))
    return f"select {first} and bb and cc as ok from t"


def _in_list(length):
    # `WHERE c IN (...)`: 6 + `c IN ('p', 'q')`.
    first = padded("p", length - 6 - len("c IN ('', 'q')"))
    return f"select a from t where c in ('{first}', 'q')"


def _subquery(length):
    # `WHERE x = (SELECT MAX(y) FROM b)`: 6 + the comparison.
    name = padded("b", length - 6 - len("x = (SELECT MAX(y) FROM )"))
    return f"select a from t where x = (select max(y) from {name})"


def _index(length):
    name = padded("i", length - len("CREATE INDEX  ON t (a, b)"))
    return f"create index {name} on t (a, b)"


def _alter(length):
    name = padded("t", length - len("ALTER TABLE  ADD COLUMN a INT"))
    return f"alter table {name} add column a int"


def _rows(sql, style=STYLE):
    return fmt(sql, style=style).splitlines()


BOUNDARY = {
    "chain": (_chain, lambda rows: len(rows) == 2, LIMIT),
    "in_list": (_in_list, lambda rows: len(rows) == 3, LIMIT),
    "subquery": (_subquery, lambda rows: len(rows) == 3, LIMIT),
    "index": (_index, lambda rows: len(rows) == 1, WIDTH.limit(0)),
    "alter": (_alter, lambda rows: len(rows) == 1, WIDTH.limit(0)),
}


@pytest.mark.parametrize("name", sorted(BOUNDARY))
def test_a_row_at_the_limit_stays_whole_and_one_past_it_breaks(name):
    build, whole, limit = BOUNDARY[name]
    for length, stays in ((limit - 1, True), (limit, True), (limit + 1, False)):
        rows = _rows(build(length))
        assert whole(rows) is stays, (name, length, rows)
        if stays:
            assert max(map(len, rows)) <= limit


@pytest.mark.parametrize("name", sorted(BOUNDARY))
def test_width_off_never_breaks_for_length(name):
    build, whole, limit = BOUNDARY[name]
    off = dataclasses.replace(HOUSE, width=Width(0))
    assert whole(_rows(build(limit + 40), off))


# ---- every preset: same meaning, same on a second pass, nothing declined ----

STATEMENTS = [
    BOOLEAN,
    BOOLEAN.replace(" and ", " or "),
    "select first_name_column || ' ' || middle_name_column || ' ' || last_name_column "
    "|| ' ' || suffix_name_column || ' ' || nickname_column as full_name, b from people;",
    "select a, revenue_total_amount - discount_total_amount - refund_total_amount "
    "+ adjustment_total_amount + tax_total_amount as net, b as other from t;",
    "select case when t.c0 = s.c0 or (t.c0 is null and s.c0 is null) then '' else 'c0 ' end "
    "|| case when t.c1 = s.c1 or (t.c1 is null and s.c1 is null) then 'one' "
    "when t.c1 > 1 and t.c1 < 5 then 'two' else 'c1 ' end || x as diff from t;",
    IN_LIST,
    IN_LIST.replace(" in (", " not in (").replace("where", "where a = 1 and b = 2 and"),
    "select a from t group by a having a in ('lender_principal', 'lender_co_principal', "
    "'participant_principal', 'participant_co_principal', 'lender_interest', 'lender_x');",
    SUBQUERY,
    INDEX,
    ALTER,
    "alter table t add column a int, add column b int;",
    "with c as (" + BOOLEAN.rstrip(";") + ") select a from c;",
]


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("width", [Width(80), Width(100), Width(0)], ids=str)
@pytest.mark.parametrize("sql", STATEMENTS)
def test_every_wrap_means_the_same_and_is_idempotent(sql, width, preset):
    style = preset_style(preset, width=width)
    result = format_sql(sql, "postgres", style)
    assert not result.warnings, result.warnings
    assert ast_equal(sql, result.text, "postgres")
    assert format_sql(result.text, "postgres", style).text == result.text


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_width_off_matches_a_width_nothing_reaches(preset):
    for sql in STATEMENTS:
        off = format_sql(sql, "postgres", preset_style(preset, width=Width(0))).text
        wide = format_sql(sql, "postgres", preset_style(preset, width=Width(100000))).text
        assert off == wide, sql


# ---- review follow-ups: names holding ON, trailing index clauses, ON, select items ----

QUOTED = ('create index {name} on a.some_long_table_name (column_one_long_name, '
          'column_two_long_name, column_three_long_name);')


@pytest.mark.parametrize("dialect,name", [("postgres", '"Index ON thing"'),
                                          ("tsql", "[Index ON thing]")])
def test_an_index_name_holding_on_is_not_where_the_statement_breaks(dialect, name):
    out = fmt(QUOTED.format(name=name), dialect)
    assert out == (f"CREATE INDEX {name}\nON a.some_long_table_name "
                   "(column_one_long_name, column_two_long_name, column_three_long_name);\n")


def test_index_clauses_after_the_column_list_take_lines_of_their_own():
    sql = ("create unique index some_long_index_name_for_the_table on a.some_long_table_name "
           "(column_one_long_name, column_two_long_name) include (c1, c2) "
           "with (fillfactor = 70) where x > 1;")
    assert fmt(sql) == (
        "CREATE UNIQUE INDEX some_long_index_name_for_the_table\n"
        "ON a.some_long_table_name (column_one_long_name, column_two_long_name)\n"
        "INCLUDE (c1, c2)\n"
        "WITH (fillfactor=70)\n"
        "WHERE x > 1;\n")


IN_VALUES = ", ".join(f"'value_number_{n:02}'" for n in range(8))
JOIN_IN = f"select t.a from t join u on u.k = t.k and u.c in ({IN_VALUES}) where t.a = 1;"
JOIN_SUBQUERY = ("select t.a from t join b on b.k = t.k and b.x = (select max(y) from c where "
                 "c.k = b.k and c.longcolumnname = b.longcolumnname and c.other = 1);")


def test_an_in_list_in_a_join_on_hangs_from_its_condition():
    out = fmt(JOIN_IN)
    assert out.startswith("SELECT t.a\nFROM t\nJOIN u ON u.k  = t.k\n"
                          "      AND u.c IN (\n")
    assert "\n              'value_number_00'\n            , 'value_number_01'\n" in out
    assert "\n          )\nWHERE" in out


def test_a_subquery_in_a_join_on_is_laid_out_like_a_query():
    assert fmt(JOIN_SUBQUERY) == (
        "SELECT t.a\n"
        "FROM t\n"
        "JOIN b ON b.k = t.k\n"
        "      AND b.x = (SELECT MAX(y)\n"
        "                 FROM c\n"
        "                 WHERE c.k              = b.k\n"
        "                   AND c.longcolumnname = b.longcolumnname\n"
        "                   AND c.other          = 1);\n")


def test_an_in_list_in_a_select_item_stacks_from_the_item_column():
    sql = f"select a, status in ({IN_VALUES}) as is_known, b from t;"
    assert fmt(sql) == (
        "SELECT a\n"
        "     , status IN (\n"
        + "".join(("           " if n == 0 else "         , ") + f"'value_number_{n:02}'\n"
                  for n in range(8))
        + "       ) AS is_known\n"
        "     , b\n"
        "FROM t;\n")


@pytest.mark.parametrize("preset", ["dbt", "gitlab"])
def test_an_operator_is_never_in_the_clause_column(preset):
    out = fmt(BOOLEAN, style=preset_style(preset, width=Width(80)))
    assert not any(line.startswith(("AND", "and")) for line in out.splitlines())


MORE = [
    JOIN_IN,
    JOIN_SUBQUERY,
    f"select t.a from t left join u on u.k = t.k and u.c not in ({IN_VALUES});",
    f"select a, status in ({IN_VALUES}) as is_known, b from t;",
    QUOTED.format(name='"Index ON thing"'),
    "create index some_long_index_name_for_the_table on a.some_long_table_name "
    "(column_one_long_name, column_two_long_name, column_three_long_name, c4) "
    "include (c1, c2) with (fillfactor = 70);",
]


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("width", [Width(80), Width(100), Width(0)], ids=str)
@pytest.mark.parametrize("sql", MORE)
def test_the_follow_ups_mean_the_same_and_are_idempotent(sql, width, preset):
    style = preset_style(preset, width=width)
    result = format_sql(sql, "postgres", style)
    assert not result.warnings, result.warnings
    assert ast_equal(sql, result.text, "postgres")
    assert format_sql(result.text, "postgres", style).text == result.text


# --- The width is a limit: no grace on a shallow row, one operator per word run ---

def _longest(text):
    return max(len(line) for line in text.splitlines())


def test_a_call_row_at_the_width_stays_whole_and_one_column_past_breaks():
    def row(total):
        args = total - len("SELECT COALESCE(") - len(")") - len(", ")
        return fmt(f"select coalesce({'a' * (args // 2)}, {'b' * (args - args // 2)}) from t;")

    at = row(100)
    assert at.splitlines()[0].startswith("SELECT COALESCE(a") and len(at.splitlines()[0]) == 100
    past = row(101)
    assert _longest(past) <= 100
    assert past.count("\n") > at.count("\n")


def test_a_where_row_at_101_columns_breaks():
    sql = ("select 1 from t where " + "a" * 30 + " = 1 and " + "b" * 36 + " = " + "c" * 14
           + " and d = 2;")
    out = fmt(sql)
    assert _longest(out) <= 100


def test_not_like_is_never_split():
    left = "o." + "customer_name_value_" * 2
    sql = (f"select 1 from orders o where {left} not like '%some_rather_long_pattern_value%' "
           f"and {left} not ilike '%another_long_pattern_value_here%' and o.x not between 1 and 2;")
    out = fmt(sql, style=dataclasses.replace(HOUSE, width=Width(60)))
    for line in out.splitlines():
        assert not line.rstrip().endswith(" NOT")
        assert not line.lstrip().startswith(("LIKE", "ILIKE", "BETWEEN"))
    assert ast_equal(sql, out, "postgres")


def test_is_distinct_from_and_at_time_zone_break_before_the_operator():
    sql = ("select 1 from t where a_long_column_name_for_the_test_one is not distinct from "
           "another_long_column_name_for_the_test_two and "
           "o.created_at at time zone 'UTC' > o.updated_at at time zone 'America/New_York' "
           "and ok;")
    out = fmt(sql, style=dataclasses.replace(HOUSE, width=Width(70)))
    assert any(line.lstrip().startswith("IS NOT DISTINCT FROM") for line in out.splitlines())
    assert not any(line.rstrip().endswith((" IS", " NOT", " AT", " TIME"))
                   for line in out.splitlines())
    assert ast_equal(sql, out, "postgres")
    assert fmt(out, style=dataclasses.replace(HOUSE, width=Width(70))) == out


def test_a_row_that_fits_unpadded_keeps_its_constraints_when_the_cap_releases_the_scope():
    sql = (f"create table t ({'x' * 60} int not null, "
           f"b varchar(10) not null default '{'y' * 45}', c int);")
    out = fmt(sql)
    assert f"  , b VARCHAR(10) NOT NULL DEFAULT '{'y' * 45}'" in out
    assert _longest(out) <= 100
    assert fmt(out) == out


def test_a_constraint_that_is_itself_too_wide_hangs_under_its_type():
    sql = (f"create table t ({'x' * 60} int not null, "
           f"b varchar(10) not null default '{'y' * 80}', c int);")
    out = fmt(sql).splitlines()
    row = next(i for i, line in enumerate(out) if line.startswith("  , b VARCHAR(10)"))
    assert out[row + 1].startswith(" " * 6 + "NOT NULL DEFAULT")
    assert out[row + 1].index("NOT") == out[row].index("VARCHAR")


@pytest.mark.parametrize("position", ["leading", "trailing"])
def test_a_dropped_on_takes_its_continuation_rows_with_it(position):
    sql = ("select 1 from warehouse_reporting.inventory_management.product_catalog_entries pce "
           "join warehouse_reporting.inventory_management.catalog_entry_status_history st "
           "on st.id = pce.status_id and st.kind_code = pce.kind_code and st.active = true;")
    style = dataclasses.replace(HOUSE, boolean_operator_position=position)
    out = fmt(sql, style=style).splitlines()
    on = next(i for i, line in enumerate(out) if line.startswith("  ON "))
    first = out[on].index("st.id")
    rest = out[on + 1:on + 3]
    if position == "trailing":
        assert [r.index("st.") for r in rest] == [first, first]
    else:
        assert [r.index("AND") for r in rest] == [out[on].index("ON")] * 2
    assert _longest("\n".join(out)) <= 100


def test_the_terminator_counts_toward_the_width():
    # 100 columns without the `;`, 101 with it.
    sql = f"select 1 from t where o.{'a' * 57} = o.{'b' * 30};"
    assert _longest(fmt(sql)) <= 100
    assert _longest(fmt(sql.removesuffix(";"))) <= 100


def test_lowering_the_width_does_not_leave_a_longer_row():
    sql = "select coalesce(a.some_value_long_name_one, b.other_valuexx) as v from t a;"
    at = {w: _longest(fmt(sql, style=dataclasses.replace(HOUSE, width=Width(w))))
          for w in (30, 40, 50, 60, 80, 100)}
    assert list(at.values()) == sorted(at.values())


def test_between_is_a_break_point_and_keeps_its_bounds_together():
    sql = ("select 1 from t where a_long_column_name_for_the_test_one "
           "not between another_long_column_name_one and another_long_column_name_two "
           "and b between 1 and 2 and c > 3;")
    out = fmt(sql, style=dataclasses.replace(HOUSE, width=Width(70)))
    lines = out.splitlines()
    assert any(line.lstrip().startswith("NOT BETWEEN") for line in lines)
    for i, line in enumerate(lines):      # a bound's AND is indented under its BETWEEN
        if line.lstrip().startswith("AND another_long_column_name_two"):
            assert len(line) - len(line.lstrip()) > lines[i - 1].index("NOT BETWEEN")
    assert _longest(out) <= 70
    assert ast_equal(sql, out, "postgres")
    wide = fmt("select 1 from t where " + " and ".join(
        f"{c}_column_name_that_is_long not between {c}_low_bound_value and {c}_high_bound_value"
        for c in "abc") + ";")
    assert _longest(wide) <= 100


def test_a_constraint_hangs_shallower_when_the_type_column_has_no_room():
    sql = (f"create table t ({'x' * 60} int not null, {'b' * 24} varchar(10) not null "
           f"default '{'y' * 60}', c int);")
    for position in ("leading", "trailing"):
        style = dataclasses.replace(HOUSE, comma_position=position)
        out = fmt(sql, style=style)
        assert _longest(out) <= 100, out
        assert fmt(out, style=style) == out
