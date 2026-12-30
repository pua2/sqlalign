"""`keyword_case = "preserve"` (#331) and `"capitalize"` (#352).

Both are set from the layout's output (`sqlalign.casetransfer`): the statement is laid out
in upper and in lower case, and the words the two differ in take the case they were written
in, or are capitalized. The tests pin what that must do: every keyword, in every kind of
statement, and nothing else; the default is unchanged; the result is a fixed point, means
what the input meant, and passes the token guard under the style that asked for it.
"""
import pytest
import sqlglot
from conftest import DIALECTS, SAMPLES, load_pair

from sqlalign import tokenguard
from sqlalign.cli import main
from sqlalign.formatter import ast_equal, format_sql
from sqlalign.sqlfluffconfig import sqlfluff_config
from sqlalign.style import Style, capitalized

PRESERVE = Style(keyword_case="preserve")
CAPITALIZE = Style(keyword_case="capitalize")

MIXED = ("Select a, Count(*) as n From T Where x In (1, 2) Group  By a "
         "Order by n desc Limit 3;")


def fmt(sql, style, dialect="postgres"):
    result = format_sql(sql, dialect, style)
    assert not result.warnings, result.warnings
    return result.text if result.text.endswith("\n") else result.text + "\n"


# ---- preserve ---------------------------------------------------------------------

def test_preserve_keeps_each_keyword_as_written():
    assert fmt(MIXED, PRESERVE) == (
        "Select a\n     , Count(*) as n\nFrom T\nWhere x In (1, 2)\nGroup By a\n"
        "Order by n desc\nLimit 3;\n")


def test_preserve_sets_each_word_of_a_multi_word_keyword_apart():
    out = fmt("select a from t order BY a;\nselect a from t GROUP by a;", PRESERVE)
    assert "order BY a" in out and "GROUP by a" in out


def test_the_default_is_unchanged():
    assert fmt(MIXED, Style()) == fmt(MIXED, Style(keyword_case="upper"))
    assert fmt(MIXED, Style()).startswith("SELECT a\n     , COUNT(*) AS n\nFROM T\n")


@pytest.mark.parametrize("case", ["upper", "lower"])
def test_preserve_over_a_file_written_in_one_case_is_that_case(case):
    """Written in one case, `preserve` is that case: upper, lower and preserve agree."""
    written = fmt(MIXED + "\ncreate table t2 (id int primary key, n varchar(10) not null);",
                  Style(keyword_case=case))
    assert fmt(written, PRESERVE) == written


@pytest.mark.parametrize("sid", SAMPLES)
@pytest.mark.parametrize("case", ["upper", "lower"])
def test_preserve_is_a_no_op_on_a_golden_written_in_either_case(sid, case):
    """Every golden's input, formatted in one case, comes back unchanged under
    `preserve`: it is idempotent, and it changes no word's case."""
    dialect = DIALECTS.get(sid, "postgres")
    written = format_sql(load_pair(sid)[0], dialect, Style(keyword_case=case)).text
    again = format_sql(written, dialect, PRESERVE)
    assert again.text == written
    assert again.declines == format_sql(written, dialect, Style(keyword_case=case)).declines


@pytest.mark.parametrize("sid", SAMPLES)
def test_preserve_never_declines_a_statement_the_default_formats(sid):
    """The two layouts agree wherever the default formats: a statement `preserve`
    declines is one that upper or lower declines too."""
    dialect = DIALECTS.get(sid, "postgres")
    source = load_pair(sid)[0]
    assert len(format_sql(source, dialect, PRESERVE).declines) <= (
        len(format_sql(source, dialect, Style(keyword_case="upper")).declines)
        + len(format_sql(source, dialect, Style(keyword_case="lower")).declines))


@pytest.mark.parametrize("mode", [PRESERVE, CAPITALIZE])
def test_the_goldens_are_fixed_points_and_mean_the_same(mode):
    for sid in SAMPLES:
        dialect = DIALECTS.get(sid, "postgres")
        source = load_pair(sid)[0]
        once = format_sql(source, dialect, mode)
        twice = format_sql(once.text, dialect, mode)
        assert twice.text == once.text, sid
        for piece, result in ((source, once),):
            assert result.text.casefold() == format_sql(piece, dialect, Style()).text.casefold()


def test_preserve_leaves_statements_kept_as_written_exactly():
    sql = ("Grant Select On t To Someone;\nVacuum Analyze t;\nCOPY t From stdin;\n"
           "-- sqlalign: skip\nSelect  a  From t ;\n")
    assert fmt(sql, PRESERVE) == sql


def test_preserve_keeps_the_case_of_functions_and_types_unless_they_have_a_setting():
    sql = "Select Cast(a as Varchar(10)), Coalesce(b, 0), Upper(c) From t;"
    assert fmt(sql, PRESERVE) == (
        "Select Cast(a as Varchar(10))\n     , Coalesce(b, 0)\n     , Upper(c)\nFrom t;\n")
    out = fmt(sql, Style(keyword_case="preserve", function_case="lower", type_case="upper"))
    assert out == ("Select cast(a as VARCHAR(10))\n     , coalesce(b, 0)\n     , upper(c)\n"
                   "From t;\n")


def test_preserve_with_identifier_case_folds_names_and_keeps_keywords():
    out = fmt("Select Total From Orders;",
              Style(keyword_case="preserve", identifier_case="lower"))
    assert out == "Select total\nFrom orders;\n"


def test_preserve_literal_prefixes_and_hex_literals():
    out = fmt("select n'x', 0xAbC from t;", PRESERVE, "tsql")
    assert "n'x'" in out and "0xAbC" in out
    assert "e'y'" in fmt("select e'y', b'1' from t;", PRESERVE) and "E'y'" in fmt(
        "select E'y' from t;", PRESERVE)
    assert fmt("Select N'x' From t;", PRESERVE, "tsql") == "Select N'x'\nFrom t;\n"


def test_preserve_in_a_dollar_body_and_a_tsql_routine():
    body = ("Create Or Replace Function f(a int) Returns int Language plpgsql As $$\n"
            "Declare n Int; Begin If a > 1 Then n := 1; End If; Return n; End; $$;")
    out = fmt(body, PRESERVE)
    for word in ("Create Or Replace Function", "Returns int", "Language plpgsql", "Begin",
                 "If a > 1 Then", "End If;", "Return n;", "End;"):
        assert word in out, (word, out)
    proc = "Create Procedure p As Begin Set Nocount On; Select 1; End"
    out = fmt(proc, PRESERVE, "tsql")
    assert "Create Procedure p" in out and "Begin" in out and "End" in out
    assert "Select 1" in out and "SELECT" not in out and "select" not in out


def test_preserve_a_tsql_batch_separator():
    out = fmt("Select 1\nGo\nselect 2\ngO\n", PRESERVE, "tsql")
    assert "\nGo\n" in out and "\ngO\n" in out


def test_preserve_under_templating():
    out = fmt("Select {{ col }} As x From {{ ref('t') }} Where a In (1);", PRESERVE)
    assert out.startswith("Select {{ col }} As x") and "From {{ ref('t') }}" in out
    assert "Where a In (1)" in out


@pytest.mark.parametrize("sql", [MIXED, "Create Table t (id Int Primary Key, n Text Not Null);",
                                 "With c As (Select 1 a) Select a From c Union All Select 2;",
                                 "Insert Into t (a) Values (1), (2) On Conflict Do Nothing;",
                                 "Update t Set a = 1 Where b Is Not Null;"])
@pytest.mark.parametrize("mode", [PRESERVE, CAPITALIZE])
def test_a_laid_out_statement_means_what_it_meant_and_is_a_fixed_point(sql, mode):
    out = fmt(sql, mode)
    assert ast_equal(sql, out, "postgres")
    assert fmt(out, mode) == out


def test_the_guard_under_preserve_refuses_any_change_of_case():
    stmt = "Select a From t"
    trees = sqlglot.parse(stmt, read="postgres")
    assert tokenguard.first_change(stmt, "Select a From t", "postgres", PRESERVE, trees) is None
    assert tokenguard.first_change(stmt, "SELECT a FROM t", "postgres", PRESERVE, trees)
    assert tokenguard.first_change(stmt, "SELECT a FROM t", "postgres", Style(), trees) is None


# ---- capitalize -------------------------------------------------------------------

def test_capitalize_writes_each_keyword_capitalized():
    assert fmt(MIXED, CAPITALIZE) == (
        "Select a\n     , Count(*) As n\nFrom T\nWhere x In (1, 2)\nGroup By a\n"
        "Order By n Desc\nLimit 3;\n")


def test_capitalize_follows_into_functions_and_types_and_can_be_set_apart():
    sql = "select cast(a as varchar(10)), current_date from t;"
    assert fmt(sql, CAPITALIZE) == (
        "Select Cast(a As Varchar(10))\n     , Current_date\nFrom t;\n")
    out = fmt(sql, Style(keyword_case="capitalize", function_case="lower", type_case="upper"))
    assert out == "Select cast(a As VARCHAR(10))\n     , current_date\nFrom t;\n"
    out = fmt(sql, Style(keyword_case="upper", function_case="capitalize", type_case="capitalize"))
    assert out == "SELECT Cast(a AS Varchar(10))\n     , Current_date\nFROM t;\n"


@pytest.mark.parametrize("written", ["select 1 from t;", "SELECT 1 FROM t;", "sElEcT 1 fRoM t;"])
def test_capitalize_does_not_depend_on_how_the_input_was_written(written):
    assert fmt(written, CAPITALIZE) == "Select 1\nFrom t;\n"


def test_capitalize_names_strings_and_comments_are_never_touched():
    out = fmt("select Name, 'A String' as Label -- NOTE here\nfrom Orders /* BLOCK */;",
              CAPITALIZE)
    assert "Name" in out and "'A String'" in out and "Label" in out
    assert "-- NOTE here" in out and "/* BLOCK */" in out and "Orders" in out
    assert "As Label" in out


def test_capitalize_keeps_a_national_prefix_as_written():
    assert fmt("select n'x' from t;", CAPITALIZE, "tsql") == "Select n'x'\nFrom t;\n"
    assert fmt("select E'x' from t;", CAPITALIZE) == "Select E'x'\nFrom t;\n"


def test_capitalize_a_tsql_routine_and_a_dollar_body():
    out = fmt("create procedure p as begin set nocount on; select 1; end", CAPITALIZE, "tsql")
    assert "Create Procedure p" in out and "Begin" in out and "End" in out
    assert "Select 1" in out
    out = fmt("create function f(a int) returns int language plpgsql as $$ begin return a; "
              "end; $$;", CAPITALIZE)
    assert "Create Function f(a Int)" in out and "Return a;" in out and "Begin" in out


def test_capitalized_helper():
    assert capitalized("group by") == "Group By"
    assert capitalized("CURRENT_DATE") == "Current_date"
    assert capitalized("sELECT") == "Select"


def test_the_guard_under_capitalize_allows_exactly_the_capitalized_form():
    stmt = "select a from t"
    trees = sqlglot.parse(stmt, read="postgres")
    assert tokenguard.first_change(stmt, "Select a From t", "postgres", CAPITALIZE, trees) is None
    assert tokenguard.first_change(stmt, "SELECT a FROM t", "postgres", CAPITALIZE, trees)


# ---- plumbing ---------------------------------------------------------------------

@pytest.mark.parametrize("value", ["preserve", "capitalize"])
def test_config_cli_and_show_config(tmp_path, capsys, value):
    sql = tmp_path / "q.sql"
    sql.write_text("Select a From t;\n")
    assert main(["--keyword-case", value, str(sql)]) == 0
    assert sql.read_text() == ("Select a\nFrom t;\n")
    sql.write_text("SELECT a FROM t;\n")
    (tmp_path / ".sqlalign.toml").write_text(f'keyword_case = "{value}"\n')
    assert main([str(sql)]) == 0
    assert sql.read_text() == ("SELECT a\nFROM t;\n" if value == "preserve"
                               else "Select a\nFrom t;\n")
    capsys.readouterr()
    assert main(["--show-config", str(sql)]) == 0
    assert f'keyword_case = "{value}"' in capsys.readouterr().out


@pytest.mark.parametrize("bad", ["Preserve", "title", "keep"])
def test_an_unknown_value_is_refused(bad):
    with pytest.raises(ValueError, match="keyword_case"):
        Style(keyword_case=bad)


def test_the_generated_sqlfluff_config_follows_capitalize_and_leaves_preserve_to_the_team():
    capitalised = sqlfluff_config(CAPITALIZE, "postgres")
    assert capitalised.count("capitalisation_policy = capitalise") == 2
    preserved = sqlfluff_config(PRESERVE, "postgres")
    assert "capitalisation_policy" not in preserved


def test_check_mode_says_a_file_in_another_case_needs_formatting(tmp_path):
    sql = tmp_path / "q.sql"
    sql.write_text("Select a\nFrom t;\n")
    assert main(["--check", "--keyword-case", "preserve", str(sql)]) == 0
    assert main(["--check", "--keyword-case", "capitalize", str(sql)]) == 0
    assert main(["--check", "--keyword-case", "upper", str(sql)]) != 0


# ---- the output is always a fixed point -------------------------------------------------

REDSHIFT_PROC = ("CREATE OR REPLACE PROCEDURE p(a INT)\nAS $$\nDECLARE\n    x INT;\nBEGIN\n"
                 "    SELECT INTO x 1 AS y FROM t;\nEND;\n$$ LANGUAGE plpgsql;\n")
# upper abandons the layout (a quoted name would be respelt) and lower lays it out
DISAGREE = 'create table t2 with ("Fillfactor" = 10) as select a from t;\n'


@pytest.mark.parametrize("case", ["preserve", "capitalize"])
def test_a_plpgsql_routine_is_formatted_and_a_fixed_point(case):
    """The redshift routine whose `AS $$` was cased on the second run, not the first."""
    style = Style(keyword_case=case)
    first = format_sql(REDSHIFT_PROC, "redshift", style)
    assert first.warnings == []
    assert first.text.endswith("$$\nLANGUAGE plpgsql;\n" if case == "preserve"
                               else "$$\nLanguage plpgsql;\n")
    assert format_sql(first.text, "redshift", style).text == first.text


@pytest.mark.parametrize("case", ["preserve", "capitalize"])
def test_a_result_that_formatting_again_would_change_is_passed_through_as_written(
        case, monkeypatch):
    """Whatever the cause (a layout that does not leave its own output alone), `preserve` and
    `capitalize` write the statement as it was rather than a text the next run rewrites."""
    from sqlalign import formatter
    real = formatter.attempt_statement
    written = "select a, b from t where x = 1;\n"

    def drifting(stmt, dialect, style, line, *rest, **more):
        got = real(stmt, dialect, style, line, *rest, **more)
        if style.keyword_case == "lower" and stmt != written:
            # only the pass over the formatted result: the layout does not leave it alone
            got = got._replace(text=got.text.replace("where", "wher"))
        return got

    monkeypatch.setattr(formatter, "attempt_statement", drifting)
    style = Style(keyword_case=case)
    result = format_sql(written, "postgres", style)
    assert result.text == written
    assert len(result.warnings) == 1
    assert "known limitation" in result.warnings[0]
    assert "please report" not in result.warnings[0]
    assert [d.kind for d in result.declines] == ["safety"]


@pytest.mark.parametrize("case", ["preserve", "capitalize"])
def test_upper_and_lower_laying_a_statement_out_differently_passes_it_through_with_a_warning(case):
    result = format_sql(DISAGREE, "postgres", Style(keyword_case=case))
    assert result.text.strip() == DISAGREE.strip()
    assert len(result.warnings) == 1
    assert f"keyword_case = '{case}'" in result.warnings[0]
    assert "known limitation" in result.warnings[0]
    assert "please report" not in result.warnings[0]
    assert [d.kind for d in result.declines] == ["safety"]
    assert format_sql(result.text, "postgres", Style(keyword_case=case)).text == result.text


@pytest.mark.parametrize("case", ["preserve", "capitalize"])
def test_a_statement_passed_through_beside_one_that_formats_leaves_the_other_alone(case):
    sql = DISAGREE + "select a, b from t where x = 1;\n"
    style = Style(keyword_case=case)
    out = format_sql(sql, "postgres", style)
    assert out.text.startswith(DISAGREE)
    assert format_sql(out.text, "postgres", style).text == out.text
