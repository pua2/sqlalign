from pathlib import Path

from sqlalign.splitter import split_statements

# Anchored to this file, not the cwd, so the suite runs from any directory.
QUERIES_SQL = Path(__file__).resolve().parent.parent / "samples" / "queries.sql"


def test_lossless_roundtrip():
    text = "-- header\nSELECT 1;\n\nSELECT ';' AS s; -- trailer\n"
    assert "".join(split_statements(text)) == text


def test_semicolons_in_strings_and_comments_ignored():
    text = "SELECT ';'; /* ; */ SELECT 2; -- ;\n"
    assert len(split_statements(text)) == 2


def test_dollar_quoted_body_is_one_statement():
    text = ("CREATE FUNCTION f() RETURNS int LANGUAGE plpgsql AS "
            "$$ BEGIN RETURN 1; END; $$;\nSELECT 1;\n")
    parts = split_statements(text)
    assert len(parts) == 2
    assert "$$" in parts[0] and "SELECT 1" in parts[1]


def test_tagged_dollar_quote():
    text = "CREATE FUNCTION f() RETURNS int AS $fn$ SELECT 1; $fn$ LANGUAGE sql;\n"
    assert len(split_statements(text)) == 1


def test_nested_block_comments():
    text = "SELECT /* a /* b */ c; */ 1;\n"
    assert len(split_statements(text)) == 1


def test_split_never_loses_bytes_on_samples():
    src = QUERIES_SQL.read_text()
    assert "".join(split_statements(src)) == src


def test_quoted_identifiers_with_semicolons_and_escapes():
    text = 'SELECT "a;b", "c""d" FROM t;\nSELECT 2;\n'
    parts = split_statements(text)
    assert len(parts) == 2
    assert "".join(parts) == text


def test_trailing_newline_folds_into_last_statement():
    assert split_statements("SELECT 1;\n") == ["SELECT 1;\n"]


def test_tagged_dollar_quote_with_digit():
    text = ("CREATE FUNCTION f() RETURNS int AS $fn1$ BEGIN RETURN 1; END $fn1$ "
            "LANGUAGE plpgsql;\nSELECT 3;\n")
    assert len(split_statements(text)) == 2


def test_escape_string_backslash_quote():
    text = "SELECT E'it\\'s; fine' FROM t;\nSELECT 2;\n"
    parts = split_statements(text)
    assert len(parts) == 2
    assert "".join(parts) == text


def test_identifier_ending_in_e_not_escape_prefix():
    text = "SELECT CASE'x' WHEN'x' THEN 1 END;\n"  # pathological; just must stay lossless
    assert "".join(split_statements(text)) == text


# A `GO` line inside a string literal or a comment is content, not a batch
# separator. SQL Agent job steps carry whole multi-batch scripts in `N'...'`.
GO_IN_STRING = ("EXEC dbo.p @name=N'x',\n  @command=N'SET NOCOUNT ON\nGO\nSELECT a\n"
                "FROM t\nGO\n',\n  @db=N'y'\nGO\n")


def test_go_inside_a_string_literal_does_not_split_the_batch():
    parts = split_statements(GO_IN_STRING, "tsql")
    assert "".join(parts) == GO_IN_STRING
    assert [p.strip() for p in parts if p.strip()] == [
        GO_IN_STRING[:GO_IN_STRING.rindex("GO")].strip(), "GO"]


def test_go_inside_a_block_comment_does_not_split_the_batch():
    text = "SELECT 1 /* first\nGO\nsecond */ AS a\nGO\nSELECT 2\n"
    parts = split_statements(text, "tsql")
    assert "".join(parts) == text
    assert [p.strip() for p in parts if p.strip()] == [
        "SELECT 1 /* first\nGO\nsecond */ AS a", "GO", "SELECT 2"]


def test_go_inside_a_string_in_a_routine_file_does_not_split_the_batch():
    text = ("CREATE PROCEDURE p AS\nBEGIN\n  EXEC sp_x N'SELECT 1\nGO\n'\nEND\nGO\n"
            "SELECT 2\n")
    assert "".join(split_statements(text, "tsql")) == text
    assert not any(p.lstrip().startswith("'") for p in split_statements(text, "tsql"))


def test_backslash_escapes_a_quote_in_a_redshift_string():
    text = "COMMENT ON COLUMN a.b IS 'it\\'s';\nSELECT 1;\nSELECT 2;\n"
    assert len(split_statements(text, "redshift")) == 3


def test_backslash_is_an_ordinary_character_in_a_postgres_string():
    # standard_conforming_strings: `'a\'` is a complete string holding `a\`.
    text = "SELECT 'a\\';\nSELECT 1;\n"
    assert len(split_statements(text, "postgres")) == 2
    assert len(split_statements(text, "tsql")) == 2


def test_nested_array_subscripts_are_not_brackets_outside_tsql():
    """`[` quotes an identifier only in T-SQL; elsewhere `a[b[1]]` is two
    subscripts, and reading `]]` as an escape ran the region to the end."""
    src = "SELECT a[b[1]] FROM t;\nSELECT 2;\n"
    parts = [p for p in split_statements(src, "postgres") if p.strip()]
    assert len(parts) == 2


def test_a_string_at_the_start_of_the_text_is_not_an_e_string():
    """Nothing precedes it, so there is no `E` prefix: `\\'` ends nothing."""
    parts = [p for p in split_statements("'C:\\'; SELECT 1;\nSELECT 2;\n", "postgres") if p.strip()]
    assert len(parts) == 3
