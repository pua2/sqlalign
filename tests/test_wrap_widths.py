"""The wrap pass at every width: no internal error, no decline it causes,
idempotent output.

The inputs are the golden inputs, `samples/queries.sql` and the statements the
field-test files format (`tools/overwidth.py` records them). Narrow widths wrap
almost everything, which is where an empty bracket or a raw-text statement used
to crash or change meaning.
"""
import dataclasses
import sys
from pathlib import Path

import pytest
from conftest import DIALECTS, FIXTURES, SAMPLES

from sqlalign.config import Width
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "tools"))

WIDTHS = (40, 60, 80, 100, 120)


def style_at(width):
    return dataclasses.replace(HOUSE, width=Width(width))


@pytest.mark.parametrize("width", WIDTHS)
@pytest.mark.parametrize("sid", SAMPLES)
def test_a_golden_input_formats_at_every_width_without_an_error(sid, width):
    source = (FIXTURES / "input" / f"{sid}.sql").read_text()
    dialect = DIALECTS.get(sid, "postgres")
    once = format_sql(source, dialect, style_at(width))
    assert [d for d in once.declines if d.kind in ("error", "safety")] == []
    assert format_sql(once.text, dialect, style_at(width)).text == once.text


@pytest.mark.parametrize("sql", [
    "select o.order_id from orders o qualify row_number() over (partition by "
    "o.customer_identifier_value order by o.order_total_amount_value desc) = 1;",
    "select coalesce(a_long_function_name(), another_long_function_name(), "
    "yet_another_function_name(), a_last_function_name()) from t;",
])
def test_an_empty_bracket_does_not_break_the_wrap(sql):
    for width in WIDTHS:
        result = format_sql(sql + "\n", "snowflake", style_at(width))
        assert result.declines == ()


def test_a_statement_sqlglot_reads_as_raw_text_is_not_wrapped():
    sql = ("grant select, insert, update, delete on all tables in schema "
           "application_schema_name to reporting_reader_role;\n")
    result = format_sql(sql, "postgres")
    assert result.declines == ()
    assert result.text.count("\n") == 1
