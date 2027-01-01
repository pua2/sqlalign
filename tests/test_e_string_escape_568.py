"""`E'...'` and `U&'...'` strings are read by every tokenizer here and kept as written
(#568)."""
from dataclasses import replace

import pytest
import sqlglot

from sqlalign import casing, grammarwords, quotedtypes, sqlcache
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, SUPPORTED_DIALECTS

# What decides how a tokenizer class reads, but for `COMMANDS`, which the guard empties.
SETTINGS = [name for name in dir(sqlglot.tokens.Tokenizer)
            if name.lstrip("_").isupper() and name != "COMMANDS"]

HOUSE_TOKENIZERS = {
    "house": lambda dialect: casing.parse_dialect(dialect).tokenizer_class,
    "reading": lambda dialect: quotedtypes.READINGS[dialect].tokenizer_class,
    "strict": lambda dialect: grammarwords._strict(dialect).tokenizer_class,
    "guard": sqlcache.guard_tokenizer,
}


@pytest.mark.parametrize("dialect", sorted(SUPPORTED_DIALECTS))
@pytest.mark.parametrize("which", sorted(HOUSE_TOKENIZERS))
def test_our_tokenizers_are_set_up_as_the_stock_one_is(which, dialect):
    stock = sqlglot.Dialect.get_or_raise(dialect).tokenizer_class
    ours = HOUSE_TOKENIZERS[which](dialect)
    assert "BYTE_STRING_ESCAPES" in SETTINGS and "_KEYWORD_TRIE" in SETTINGS
    different = [name for name in SETTINGS
                 if getattr(ours, name, None) != getattr(stock, name, None)]
    assert not different


@pytest.mark.parametrize("sql, expected", [
    (r"select e'it\'s', b from t", "SELECT E'it\\'s'\n     , b\nFROM t"),
    (r"select e'a\\', b, c from t", "SELECT E'a\\\\'\n     , b\n     , c\nFROM t"),
    (r"select e'it\'s \\', b from t", "SELECT E'it\\'s \\\\'\n     , b\nFROM t"),
    (r"select a from t where b = e'it\'s \\' and c = 1",
     "SELECT a\nFROM t\nWHERE b = E'it\\'s \\\\'\n  AND c = 1"),
    (r"select 'it\', b from t", "SELECT 'it\\'\n     , b\nFROM t"),
], ids=["quote", "backslash", "both", "where", "plain"])
def test_the_statement_formats(sql, expected):
    result = format_sql(sql, "postgres")
    assert not result.warnings
    assert result.text.rstrip("\n;") == expected
    assert format_sql(result.text, "postgres").text == result.text


def test_the_statement_formats_in_a_function_body():
    sql = (r"create function f() returns text language sql as "
           r"$$ select e'it\'s \\', b from t $$;")
    result = format_sql(sql, "postgres")
    assert not result.warnings
    assert "SELECT E'it\\'s \\\\'\n" in result.text and "FROM t" in result.text
    assert format_sql(result.text, "postgres").text == result.text


def test_a_string_over_two_lines_is_kept_as_written():
    result = format_sql("select e'it\\'s\n  two \\\\', b from t", "postgres")
    assert not result.warnings
    assert "E'it\\'s\n  two \\\\'\n" in result.text
    assert format_sql(result.text, "postgres").text == result.text


@pytest.mark.parametrize("string", [
    r"e'it''s'", r"e''", r"e''''", r"U&'d\0061t''a'", r"U&'d\0061'",
    r"U&'d!0061t''a' UESCAPE '!'",
])
@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
def test_the_string_is_kept(dialect, string):
    result = format_sql(f"select {string}, c from t", dialect)
    assert not result.warnings
    kept = string[0].upper() + string[1:]
    assert result.text.startswith(f"SELECT {kept}\n     , c\n")
    assert format_sql(result.text, dialect).text == result.text


@pytest.mark.parametrize("case, written, expected", [
    ("lower", "E'It''s'", "e'It''s'"),
    ("preserve", "e'It''s'", "e'It''s'"),
    ("preserve", "E'It''s'", "E'It''s'"),
    ("upper", "u&'It''s'", "U&'It''s'"),
    ("lower", "U&'It''s'", "u&'It''s'"),
    ("preserve", "u&'It''s'", "u&'It''s'"),
])
def test_the_prefix_follows_the_keyword_case(case, written, expected):
    result = format_sql(f"select {written} from t", "postgres",
                        replace(HOUSE, keyword_case=case))
    assert not result.warnings
    assert expected in result.text
