"""SSMS-scripted T-SQL: bracketed type names lay out as written (#153)."""
from sqlalign.formatter import format_sql
from sqlalign.spelling import type_spellings


def test_an_ssms_table_is_laid_out_with_its_bracketed_types():
    r = format_sql("CREATE TABLE [dbo].[t]([id] [int] NOT NULL, [name] [nvarchar](50) NULL, "
                   "[date] [date] NULL) ON [PRIMARY];\n", "tsql")
    assert r.outcomes == ("formatted",)
    assert r.text == ("CREATE TABLE [dbo].[t] (\n"
                      "    [id]   [int]          NOT NULL\n"
                      "  , [name] [nvarchar](50) NULL\n"
                      "  , [date] [date]         NULL\n"
                      ")\nON [PRIMARY];\n")


def test_a_bracketed_cast_target_is_kept():
    r = format_sql("select cast(x as [int]) from t;\n", "tsql")
    assert r.outcomes == ("formatted",)
    assert "CAST(x AS [int])" in r.text


def test_only_type_position_counts():
    """A column named `[date]` is a name, not a spelling of DATE."""
    spellings = type_spellings("CREATE TABLE t([date] date, [id] [int])", "tsql")
    assert {k.name: v for k, v in spellings.items()} == {"DATE": "date", "INT": "[int]"}


def test_textimage_on_is_laid_out_after_the_filegroup():
    sql = "CREATE TABLE [dbo].[t]([id] [int] NOT NULL) ON [PRIMARY] TEXTIMAGE_ON [PRIMARY];\n"
    r = format_sql(sql, "tsql")
    assert not r.declines
    assert r.text == ("CREATE TABLE [dbo].[t] (\n    [id] [int] NOT NULL\n)\n"
                      "ON [PRIMARY]\nTEXTIMAGE_ON [PRIMARY];\n")
    assert format_sql(r.text, "tsql").text == r.text


def test_a_bracketed_user_type_is_not_offered_as_a_spelling():
    """Every user-defined type is one kind, USERDEFINED: offering `[mytype]` as
    its spelling would print it for `othertype` too. Not offered; the census
    then keeps a bracketed user type as written (cased, not laid out)."""
    assert type_spellings("CREATE TABLE t([a] [mytype], [b] othertype)", "tsql") == {}
