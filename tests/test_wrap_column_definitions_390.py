"""A column definition past the width wraps whether or not the columns are aligned."""
import pytest

from sqlalign import format_result
from sqlalign.style import PRESETS, preset_style

UNALIGNED = ("compact", "dbt", "river")
DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")
WIDTH = 100

KEY = ("y int NOT NULL CONSTRAINT PK_DimDate_DateKey_With_A_Long_Name PRIMARY KEY CLUSTERED "
       "(date_key ASC, year_number ASC, quarter_number ASC)")
DEFINITIONS = {
    "key list": KEY,
    "default": ("c varchar(20) NOT NULL DEFAULT (coalesce(some_very_long_function_name("
                "argument_one, argument_two), another_function_name(argument_three), 'x'))"),
    "check": ("c int NOT NULL CONSTRAINT ck_values CHECK (quantity_column_0 > 0 AND "
              "quantity_column_1 > 1 AND quantity_column_2 > 2 AND quantity_column_3 > 3)"),
    "references": ("customer_identifier int NOT NULL CONSTRAINT fk_orders_customers_identifier "
                   "REFERENCES sales.customers_dimension (customer_identifier, region_id)"),
}


def _table(*definitions):
    return "CREATE TABLE t (\n    " + ",\n    ".join(definitions) + "\n);\n"


def _format(sql, dialect, preset, **settings):
    style = preset_style(preset, **settings)
    result = format_result(sql, dialect=dialect, style=style)
    assert not result.declines, result.declines
    again = format_result(result.text, dialect=dialect, style=style)
    assert again.text == result.text
    return result.text


def _widest(text):
    return max(len(row.expandtabs(4)) for row in text.split("\n"))


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("preset", UNALIGNED)
@pytest.mark.parametrize("kind", DEFINITIONS)
def test_a_wide_definition_wraps_without_alignment(kind, preset, dialect):
    if kind == "key list" and dialect == "databricks":
        pytest.skip("sqlglot does not round-trip this key list in databricks")
    text = _format(_table("k int NOT NULL", DEFINITIONS[kind], "z int"), dialect, preset)
    assert _widest(text) <= WIDTH, text


@pytest.mark.parametrize("settings", [{"keyword_case": "preserve"}, {"keyword_case": "capitalize"},
                                      {"indent_style": "tabs"}, {"leading_comma_space": False}])
@pytest.mark.parametrize("preset", PRESETS)
def test_fixed_point_under_other_settings(preset, settings):
    _format(_table(*DEFINITIONS.values()), "tsql", preset, **settings)


def test_dbt_layout():
    text = _format(_table("k int NOT NULL", KEY, "z int"), "tsql", "dbt")
    assert text == (
        "create table t (\n"
        "    k int not null,\n"
        "    y int\n"
        "      not null constraint PK_DimDate_DateKey_With_A_Long_Name primary key clustered (\n"
        "          date_key asc,\n"
        "          year_number asc,\n"
        "          quarter_number asc\n"
        "      ),\n"
        "    z int\n"
        ");\n")


@pytest.mark.parametrize("preset", UNALIGNED)
def test_a_trailing_comment_stays_after_the_definition(preset):
    sql = _table("k int NOT NULL", KEY + ", -- the key\n    z int")
    text = _format(sql, "tsql", preset)
    rows = text.split("\n")
    at = next(i for i, row in enumerate(rows) if "-- the key" in row)
    assert rows[at + 1].lstrip(", ").startswith("z "), text      # the definition's last row
    assert _widest(text) <= WIDTH, text


@pytest.mark.parametrize("preset", UNALIGNED)
def test_a_comment_above_a_wide_definition_stays_there(preset):
    text = _format(_table("k int NOT NULL", "-- the key\n    " + KEY), "tsql", preset)
    rows = [row.strip() for row in text.split("\n")]
    assert rows[rows.index("-- the key") + 1].lstrip(", ").startswith("y "), text


@pytest.mark.parametrize("over", [0, 1])
def test_the_trailing_comma_counts_toward_the_width(over):
    name = "c" * (WIDTH - len("    ") - len(" int not null,") + over)
    text = _format(_table(f"{name} int NOT NULL", "z int"), "tsql", "dbt")
    assert (f"    {name} int not null," in text) is (over == 0), text


@pytest.mark.parametrize("preset", UNALIGNED)
def test_a_definition_that_fits_keeps_its_row(preset):
    name = "c" * (WIDTH - len("    ") - len(" int not null"))
    text = _format(_table(f"{name} int NOT NULL"), "tsql", preset)
    assert text.lower() == f"create table t (\n    {name} int not null\n);\n"
