"""The file-level guard: string literals and comments leave the formatter
byte for byte as they arrived, whatever the splitter and joiner did."""
import pytest

from sqlalign import formatter
from sqlalign.equality import opaque_text
from sqlalign.formatter import format_sql

GO_IN_STRING = ("EXEC dbo.p @name=N'x',\n  @command=N'SET NOCOUNT ON\nGO\nSELECT a\n"
                "FROM t\nGO\n',\n  @db=N'y'\nGO\n")
LITERAL = "N'SET NOCOUNT ON\nGO\nSELECT a\nFROM t\nGO\n'"


def test_go_inside_a_string_literal_leaves_the_literal_unchanged():
    out = format_sql(GO_IN_STRING, "tsql").text
    assert LITERAL in out


def test_go_inside_a_string_literal_is_idempotent():
    once = format_sql(GO_IN_STRING, "tsql").text
    assert format_sql(once, "tsql").text == once


REDSHIFT = ("comment on column a.b.c is 'x';\n"
            "comment on column a.b.d is 'it\\'s' ;\n"
            "comment on column a.b.e is 'y';\n")


def test_a_backslash_escaped_quote_does_not_swallow_the_statements_after_it():
    result = format_sql(REDSHIFT, "redshift")
    assert "COMMENT ON COLUMN a.b.e IS 'y';" in result.text
    assert "'it\\'s'" in result.text
    assert format_sql(result.text, "redshift").text == result.text


def test_a_changed_literal_passes_the_whole_file_through(monkeypatch):
    real_join = formatter._join_statements

    def corrupting_join(entries, blanks=None):
        return real_join(entries, blanks).replace("'keep'", "'kept'")

    monkeypatch.setattr(formatter, "_join_statements", corrupting_join)
    text = "select 'keep' as a from t;\nselect b from u;\n"
    result = format_sql(text, "postgres")
    assert result.text == text
    assert any("string literal or comment" in w for w in result.warnings)
    assert len(result.declines) == result.statements == 2
    assert {d.kind for d in result.declines} == {"safety"}


def test_a_changed_comment_passes_the_whole_file_through(monkeypatch):
    real_join = formatter._join_statements

    def corrupting_join(entries, blanks=None):
        return real_join(entries, blanks).replace("-- keep", "-- kept")

    monkeypatch.setattr(formatter, "_join_statements", corrupting_join)
    text = "select a from t; -- keep\nselect b from u;\n"
    assert format_sql(text, "postgres").text == text


def test_redshift_backslash_quote_in_a_procedure_body_is_kept():
    """Body clauses are split with the dialect's escapes, so a `;` inside
    `'it\\'s; ok'` is not a clause boundary."""
    sql = ("CREATE PROCEDURE p() AS $$\nBEGIN\n  RAISE INFO 'it\\'s; ok';\n"
           "  RAISE INFO 'don\\'t';\nEND;\n$$ LANGUAGE plpgsql;\n")
    result = format_sql(sql, "redshift")
    assert "'it\\'s; ok'" in result.text and "'don\\'t'" in result.text
    # Formatted, not merely passed through by the file guard.
    assert result.declines == () and result.text != sql


@pytest.mark.parametrize("dialect,sql,literal", [
    ("tsql", "SELECT 1;\nGO\nEXEC dbo.p @command=N'a\nGO\nb', @db=N'y';\n", "N'a\nGO\nb'"),
    ("postgres", "SELECT 1;\nCALL p('a;b', 1);\n", "'a;b'"),
])
def test_the_file_guard_sees_literals_inside_commands(dialect, sql, literal):
    """After a command keyword sqlglot hands the rest over as one token; the
    guard tokenizes without commands, so their literals are still checked."""
    assert literal in opaque_text(sql, dialect)[0]


def test_the_file_guard_sees_literals_inside_a_body():
    sql = "CREATE FUNCTION f() RETURNS int AS $$ SELECT 'x;y'; $$ LANGUAGE sql;\n"
    assert opaque_text(sql, "postgres")[0] == ["'x;y'"]


def test_a_doubled_quote_under_redshift_is_kept_and_the_file_is_formatted():
    sql = ("comment on view a.b is 'Today''s snapshot';\n"
           "comment on column a.b.c is 'x';\nselect 1;\n")
    result = format_sql(sql, "redshift")
    assert result.text == ("COMMENT ON VIEW a.b IS 'Today''s snapshot';\n"
                           "COMMENT ON COLUMN a.b.c IS 'x';\nSELECT 1;\n")
    assert result.declines == () and result.warnings == []
    assert format_sql(result.text, "redshift").text == result.text


def test_a_value_written_both_ways_under_redshift_is_not_respelt():
    sql = "select 'it''s' as a, 'it\\'s' as b;\n"
    result = format_sql(sql, "redshift")
    assert "'it''s'" in result.text or result.text == sql
    assert formatter.file_opaque_equal(sql, result.text, "redshift")


def test_one_statement_that_changes_a_literal_is_passed_through_alone(monkeypatch):
    real = formatter._format_statement

    def corrupting(stmt, dialect, style):
        out = real(stmt, dialect, style)
        return out.replace("'keep'", "'kept'")

    monkeypatch.setattr(formatter, "_format_statement", corrupting)
    # The per-statement checks would catch this first; the file check is under test.
    monkeypatch.setattr(formatter, "ast_equal", lambda *a: True)
    monkeypatch.setattr(formatter, "trees_equal", lambda *a: True)
    monkeypatch.setattr(formatter, "spelling_equal", lambda *a: True)
    monkeypatch.setattr(formatter, "_check_tokens", lambda *a: None)
    text = "select 'keep' as a from t;\nselect b from u where c = 1;\n"
    result = format_sql(text, "postgres")
    assert result.text == "select 'keep' as a from t;\nSELECT b\nFROM u\nWHERE c = 1;\n"
    assert any("string literal or comment" in w and "select 'keep'" in w
               for w in result.warnings)
    assert result.outcomes == ("formatted",)
    assert [d.kind for d in result.declines] == ["safety"]
