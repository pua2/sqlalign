"""A string keeps its line endings when the letter before it is recased (#571)."""
import pytest

from sqlalign import lineendings
from sqlalign.formatter import format_sql
from sqlalign.style import Style

CASES = ("upper", "lower", "capitalize", "preserve")


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("string", ["r'a\r\nb'", "R'a\r\nb'", "'a\r\nb'"])
@pytest.mark.parametrize("ending", ["\n", "\r\n"])
def test_a_databricks_raw_string_keeps_its_carriage_return(ending, string, keyword_case):
    sql = f"select {string}, c{ending}from t{ending}"
    result = format_sql(sql, "databricks", Style(keyword_case=keyword_case))
    assert not result.warnings
    assert string[1:] in result.text
    again = format_sql(result.text, "databricks", Style(keyword_case=keyword_case))
    assert again.text == result.text


@pytest.mark.parametrize("restored, kept", [
    ("SELECT R'a\r\nb'\n", True),
    ("SELECT r'a\r\nb'\r\n", True),
    ("SELECT R'a\nb'\n", False),
    ("SELECT 'a\r\nb'\n", False),
])
def test_the_check_refuses_a_string_whose_ending_changed(restored, kept):
    source = lineendings.read("select r'a\r\nb'\n", "databricks")
    assert source.strings_kept(restored) is kept


def test_a_file_whose_string_would_change_is_passed_through(monkeypatch):
    sql = "select r'a\r\nb', c\nfrom t\n"
    monkeypatch.setattr(lineendings.Source, "restore",
                        lambda self, formatted, ending="auto", kept=(): formatted)
    result = format_sql(sql, "databricks", Style(keyword_case="upper"))
    assert result.text == sql
    assert result.warnings == [lineendings.CHANGED_ENDING]
