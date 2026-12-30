"""A select item kept as written for a comment in it, under `indent_style = "tabs"` (#414).

The rows of such an item hang from its first one at the distance they were written
at. A first run's output leads its rows with tabs, which the second run has to
read as `indent_width` columns each, and a long row wrapped inside the item hangs
in spaces, as the item's rows do.
"""
import dataclasses

import pytest
from conftest import format_public as _format

from sqlalign.style import PRESETS, preset_style

CASE = ("case when t.gamma_code = 'active' then t.customer_status_code "
        "when t.gamma_code = 'closed' then t.region end")
NESTED = ("case when t.a = 1 then case when t.b = 2 then t.customer_status_code else t.region end "
          "when t.a = 3 then 'x' else 'y' end")
CALL = ("coalesce(nullif(t.customer_status_code, 'unknown_value_here'), "
        "t.region_fallback_column_name, 'none')")
CHAIN = ("t.alpha_code = 'active' and t.beta_code = 'closed' and t.gamma_code = 'pending' "
         "or t.delta is null")

SHAPES = {
    "subquery": "select x, (select {c}\n{e}\nfrom t) as v from t9;",
    "two items": "select x, (select {c}\n{e},\n{e}\nfrom t) as v from t9;",
    "typed with tabs": "select x, (select {c}\n\t{e}\n\tfrom t) as v from t9;",
}


def _style(preset, *, indent_style="tabs", indent_width=None, width=60, **knobs):
    if indent_width is not None:
        knobs["indent_width"] = indent_width
    style = preset_style(preset, indent_style=indent_style, **knobs)
    return dataclasses.replace(style, width=dataclasses.replace(style.width, width=width))


@pytest.mark.parametrize("comment", ["-- c", "/* c */"])
@pytest.mark.parametrize("expr", [CASE, NESTED, CALL, CHAIN], ids=["case", "nested", "call", "and"])
@pytest.mark.parametrize("shape", SHAPES.values(), ids=SHAPES)
@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_tabs_output_is_a_fixed_point_with_the_columns_of_spaces(preset, shape, expr, comment):
    sql = shape.format(c=comment, e=expr)
    for indent_width in (2, 4):
        tabs = _style(preset, indent_width=indent_width)
        spaces = _style(preset, indent_width=indent_width, indent_style="spaces")
        once = _format(sql, tabs)
        assert _format(once, tabs) == once
        assert once.expandtabs(indent_width) == _format(sql, spaces)


@pytest.mark.parametrize("keyword_case", ["upper", "lower", "capitalize", "preserve"])
@pytest.mark.parametrize("dialect", ["databricks", "postgres", "redshift", "snowflake", "tsql"])
def test_every_keyword_case_and_dialect(dialect, keyword_case):
    for preset in sorted(PRESETS):
        style = _style(preset, indent_width=4, keyword_case=keyword_case)
        for expr in (CASE, CALL):
            once = _format(SHAPES["subquery"].format(c="-- c", e=expr), style, dialect)
            assert _format(once, style, dialect) == once


def test_the_ticket_input():
    sql = SHAPES["subquery"].format(c="-- c", e=CASE)
    assert _format(sql, _style("dbt")) == (
        "select\n"
        "\t\tx,\n"
        "\t  (select -- c\n"
        "\t\tcase when t.gamma_code = 'active'\n"
        "\t\t     then t.customer_status_code\n"
        "\t\t     when t.gamma_code = 'closed' then t.region\n"
        "\t\tend\n"
        "\t\tfrom t) as v\n"
        "from t9;")


def test_spaces_output_still_counts_a_tab_in_the_input_as_one_column():
    sql = "select x,\n(select -- c\n\t\t\ty\nfrom t) as v from t9;"
    assert _format(sql, preset_style("house")) == (
        "SELECT x\n     , (SELECT -- c\n          y\n       FROM t) AS v\nFROM t9;")


def test_a_wrapped_row_that_hangs_from_column_zero_still_leads_with_a_tab():
    sql = ("create table part_1_10 partition of range_list_parted "
           "for values from (1) to (10) partition by list(b);")
    assert _format(sql, _style("house", indent_width=4, width=100)) == (
        "CREATE TABLE part_1_10 PARTITION OF range_list_parted FOR VALUES FROM (1) TO (10) "
        "PARTITION BY LIST(\n\t  b\n);")


@pytest.mark.parametrize("preset", ["house", "compact", "dbt"])
def test_a_tab_in_the_middle_of_the_first_row_is_one_column(preset):
    sql = ("select a from t9 where t.q = 1 and /*x\ty*/ (x = 1 -- c\n"
           + " " * 50 + "or y = 2);")
    style = _style(preset, indent_width=4, width=100)
    once = _format(sql, style)
    assert _format(once, style) == once
