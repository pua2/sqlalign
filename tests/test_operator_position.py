"""`operator_position`: where `||` and arithmetic operators sit in a wrapped chain (#351)."""
import pytest
from conftest import out_settings as out

from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, Style, preset_style

DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")
KEYWORD_CASES = ("upper", "lower", "capitalize", "preserve")
NAMES = [f"warehouse_inventory_column_number_{n}" for n in range(4)]
SUM = " + ".join(NAMES)
QUERIES = {
    "select item": f"select {SUM} as total from t;\n",
    "where": f"select a from t where total = {SUM};\n",
    "inside a call": f"select coalesce({SUM}, 0) from t;\n",
    "minus": f"select a from t where total = {' - '.join(NAMES)};\n",
}


def rows(text):
    return [row.strip() for row in text.split("\n")]


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("name", sorted(QUERIES))
def test_leading_is_the_default_and_trailing_moves_every_operator(name, keyword_case, dialect):
    sql = QUERIES[name]
    leading = out(sql, dialect, keyword_case=keyword_case)
    assert leading == out(sql, dialect, keyword_case=keyword_case, operator_position="leading")
    assert any(row.startswith(("+", "-")) for row in rows(leading))
    trailing = out(sql, dialect, keyword_case=keyword_case, operator_position="trailing")
    assert not any(row.startswith(("+", "-")) for row in rows(trailing))
    assert sum(row.endswith((" +", " -")) for row in rows(trailing)) == 3
    assert trailing.split() == leading.split()
    assert out(trailing, dialect, keyword_case=keyword_case,
               operator_position="trailing") == trailing


@pytest.mark.parametrize("dialect", ("postgres", "redshift", "snowflake"))
def test_concatenation(dialect):
    sql = f"select {' || '.join(NAMES)} as full_name from t;\n"
    text = out(sql, dialect, operator_position="trailing")
    assert sum(row.endswith(" ||") for row in rows(text)) == 3
    assert out(text, dialect, operator_position="trailing") == text


def test_operands_share_a_column():
    text = out(QUERIES["select item"], operator_position="trailing")
    starts = {len(row) - len(row.lstrip()) for row in text.split("\n") if "warehouse" in row
              and not row.startswith("SELECT")}
    assert starts == {len("SELECT ")}


def test_booleans_keep_their_own_setting():
    sql = "select a from t where is_the_first_flag_set_on_this_row_right_now " \
          "and is_the_second_flag_set_on_this_row_right_now;\n"
    assert out(sql, operator_position="trailing") == out(sql)


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_no_preset_sets_it(preset):
    assert preset_style(preset).operator_position == "leading"
    style = preset_style(preset, operator_position="trailing")
    text = format_sql(QUERIES["select item"], "postgres", style).text
    assert sum(row.endswith(" +") for row in rows(text)) == 3
    assert format_sql(text, "postgres", style).text == text


def test_a_bad_value_is_refused():
    with pytest.raises(ValueError, match="operator_position"):
        Style(operator_position="middle")


def test_an_operand_too_long_for_its_row_ends_in_the_operator_once():
    """The row already ends in the operator when the operand is broken further."""
    sql = ("select coalesce(customer_first_name_as_registered, "
           "customer_preferred_name_as_registered, customer_last_name_as_registered) "
           "|| ' ' || b as full_name from t;\n")
    text = out(sql, operator_position="trailing")
    assert "" not in rows(text.strip())
    assert any(row.endswith(") ||") for row in rows(text))
    assert out(text, operator_position="trailing") == text
