"""The `-- sqlalign: skip` directive: a statement whose leading comment block
carries the marker is passed through byte-identical, with no parse, no layout,
and no warning."""
import pytest

from sqlalign.formatter import format_sql

# A body sqlglot cannot parse (so the non-skip path would emit a parse-error
# warning) — proving the skip check runs *before* any parse attempt.
MALFORMED = "select from where )( group;\n"

# A valid body that formatting would otherwise rewrite (stacked select list).
VALID_MESSY = "select a, b from t;\n"


def test_skip_passes_malformed_through_without_warning():
    src = "-- sqlalign: skip\n" + MALFORMED
    result = format_sql(src)
    assert result.text == src
    assert result.warnings == []


def test_skip_leaves_valid_statement_unformatted():
    src = "-- sqlalign: skip\n" + VALID_MESSY
    result = format_sql(src)
    assert result.text == src            # NOT reformatted despite being valid
    assert result.warnings == []


def test_unmarked_sibling_still_formats():
    src = "-- sqlalign: skip\n" + VALID_MESSY + VALID_MESSY
    result = format_sql(src)
    skipped = "-- sqlalign: skip\n" + VALID_MESSY
    formatted = "SELECT a\n     , b\nFROM t;\n"
    assert result.text == skipped + formatted
    assert result.warnings == []


def test_skip_marker_is_case_insensitive():
    src = "-- SQLAlign:  SKIP\n" + VALID_MESSY
    assert format_sql(src).text == src


@pytest.mark.parametrize("sql", [
    "select 'a; -- b' as s from t\n",
    "update t set note = 'x; -- y' where id = 1\n",
    "select 'a; /* b */' as s from t;\n",
])
def test_a_semicolon_and_comment_inside_a_string_is_not_a_trailing_comment(sql):
    result = format_sql(sql, "postgres")
    assert result.warnings == []
    assert sql.split("'")[1] in result.text
    assert format_sql(result.text, "postgres").text == result.text


def test_a_real_trailing_comment_after_a_string_holding_one_is_still_peeled():
    result = format_sql("select 'a; -- b' as s from t; -- real\n", "postgres")
    assert result.text == "SELECT 'a; -- b' AS s\nFROM t; -- real\n"


def test_a_computed_column_is_declined_by_name_not_an_internal_error():
    sql = ("CREATE TABLE [dbo].[T]([Id] [int] NOT NULL, "
           "[Calc] AS ([Amt]*(2)) PERSISTED) ON [PRIMARY]\n")
    result = format_sql(sql, "tsql")
    assert result.text == sql
    assert [d.kind for d in result.declines] == ["unsupported"]
    assert "computed column" in result.declines[0].reason


@pytest.mark.parametrize("tail", ["\r\n", "   \n", "\t\n", "  \r\n"])
def test_a_trailing_comment_may_be_followed_by_whitespace(tail):
    result = format_sql(f"select a,b from t; -- tail{tail}", "postgres")
    assert result.warnings == []
    assert result.text == f"SELECT a\n     , b\nFROM t; -- tail{tail}"


@pytest.mark.parametrize("tail", ["\n", "\r\n", "   \n", "\t\n"])
def test_a_skip_comment_may_be_followed_by_whitespace(tail):
    sql = f"select a,b from t; -- sqlalign: skip{tail}"
    result = format_sql(sql, "postgres")
    assert result.text == sql
    assert [d.kind for d in result.declines] == ["skipped"]
