"""An `-- sqlalign: off` region inside a script body is left as written: the statement
that holds it is kept whole and reported as skipped, as a `$$` function's is. A Snowflake
`$$` body is a string to the scanner, and its markers were not read at all."""
import dataclasses

import pytest

from sqlalign import offregions, scripting, style, tokenguard
from sqlalign.formatter import format_sql

PRESETS = ("compact", "dbt", "gitlab", "house", "river", "trailing")

ROWS = "  select   A , 'MiXed'  b  from T;\n\n  Select 2  X from u;\n"


def region(off="-- sqlalign: off", on="-- sqlalign: on", rows=ROWS):
    return f"  {off}\n{rows}  {on}\n" if on else f"  {off}\n{rows}"


def body(inner):
    return f"begin\n{inner}  return 1;\nend;\n"


def procedure(inner):
    return f"create procedure p() returns string language sql as $$\n{body(inner)}$$;\n"


def immediate(inner):
    return f"execute immediate $$\n{body(inner)}$$;\n"


def declared(inner):
    return f"execute immediate $$\ndeclare\n  x int;\n{body(inner)}$$;\n"


def nested(inner):
    return procedure(f"  if (1 = 1) then\n{inner}  end if;\n")


def compound(inner):
    return f"begin\n{inner}  select 1;\nend;\n"


def databricks_procedure(inner):
    return f"create procedure p()\nlanguage sql\nas {compound(inner)}"


def tsql_procedure(inner):
    return f"create procedure p as\nbegin\n{inner}  return 1;\nend\n"


def postgres_function(inner):
    return f"create function f() returns int language plpgsql as $$\n{body(inner)}$$;\n"


def do_block(inner):
    return f"do $$\nbegin\n{inner}  perform   1;\nend;\n$$;\n"


KINDS = [("snowflake", procedure), ("snowflake", immediate), ("snowflake", declared),
         ("snowflake", nested), ("databricks", compound),
         ("databricks", databricks_procedure), ("tsql", tsql_procedure),
         ("postgres", postgres_function), ("postgres", do_block),
         ("redshift", postgres_function)]
MARKERS = [("-- sqlalign: off", "-- sqlalign: on"), ("-- fmt: off", "-- fmt: on"),
           ("-- SQLAlign:OFF  ", "-- sqlalign: on")]


def laid(name="house", **over):
    return style.preset_style(name, format_script_bodies=True, **over)


@pytest.mark.parametrize("dialect, make", KINDS)
@pytest.mark.parametrize("off, on", MARKERS + [(off, None) for off, _ in MARKERS])
@pytest.mark.parametrize("case", ["upper", "lower", "capitalize", "preserve"])
@pytest.mark.parametrize("literal", ["follow", "preserve", "upper", "lower"])
def test_the_statement_is_kept_whole(dialect, make, off, on, case, literal):
    text = make(region(off, on))
    result = format_sql(text, dialect, laid(keyword_case=case, literal_case=literal))
    assert result.text == text
    assert [d.reason for d in result.declines] == ["-- sqlalign: off region"]


@pytest.mark.parametrize("dialect, make", KINDS)
@pytest.mark.parametrize("name", PRESETS)
def test_neighbours_are_laid_out_in_every_preset(dialect, make, name):
    go = "go\n" if dialect == "tsql" else ""
    text = f"select a,b from t;\n{go}{make(region())}{go}select c,d from t;\n"
    out = format_sql(text, dialect, laid(name)).text
    assert make(region()) in out
    assert "select a,b from t" not in out.lower()
    assert "select c,d from t" not in out.lower()
    assert format_sql(out, dialect, laid(name)).text == out


@pytest.mark.parametrize("dialect, make", KINDS)
def test_line_ends_and_tabs_stay(dialect, make):
    text = make(region(rows="\tselect\ta,b \n\t from t;\n")).replace("\n", "\r\n")
    assert format_sql(text, dialect, laid()).text == text


@pytest.mark.parametrize("make", [procedure, immediate])
def test_other_tools_markers(make):
    text = make(region("/* sql-formatter-disable */", "/* sql-formatter-enable */"))
    assert format_sql(text, "snowflake", laid(other_off_markers=True)).text == text
    assert format_sql(text, "snowflake", laid()).text != text


def test_an_on_inside_a_body_closes_a_region_opened_above_it():
    text = "-- sqlalign: off\n" + procedure("  -- sqlalign: on\n") + "select a,b from t;\n"
    out = format_sql(text, "snowflake", laid()).text
    assert out == text.replace("select a,b from t;\n", "\nSELECT a\n     , b\nFROM t;\n")


@pytest.mark.parametrize("row", [
    "  select '-- sqlalign: off' from t;\n",
    "  select '\n-- sqlalign: off\n' from t;\n",
    "  -- write sqlalign: off to stop\n  select 1;\n",
    "  -- sqlalign: off, please\n  select 1;\n",
    "  select 1; -- sqlalign: off\n",
    "  /*\n  -- sqlalign: off\n  */\n  select 1;\n",
])
def test_what_is_no_marker(row):
    text = procedure(row)
    result = format_sql(text, "snowflake", laid())
    assert not offregions.off_spans(text, "snowflake", script_bodies=True)
    assert result.text.startswith("CREATE PROCEDURE")
    assert all(d.kind != "skipped" for d in result.declines)


def test_a_python_body_is_not_searched():
    text = ("create procedure p() returns string language python as $$\n"
            "-- sqlalign: off\nx = 1\n$$;\nselect a,b from t;\n")
    assert offregions.off_spans(text, "snowflake", script_bodies=True) == []


@pytest.mark.parametrize("make", [procedure, immediate])
@pytest.mark.parametrize("over", [{"format_script_bodies": False},
                                  {"format_dollar_bodies": False}])
def test_a_body_that_is_not_laid_out_is_as_it_was(make, over):
    plain = dataclasses.replace(laid(), **over)
    marked = format_sql(make(region()), "snowflake", plain)
    bare = format_sql(make(ROWS), "snowflake", plain)
    assert marked.text == make(region())
    assert [d.reason for d in marked.declines] == [d.reason for d in bare.declines]


def test_the_lines_of_a_kept_body_are_not_linted():
    text = procedure(region())
    assert offregions.kept_lines(text, "snowflake", scripting=True) == frozenset(range(1, 11))


FAULTS = {
    "a letter's case": ("'MiXed'", "'Mixed'"),
    "a keyword's case": ("  select   A", "  SELECT   A"),
    "one space": ("A , 'MiXed'", "A ,'MiXed'"),
    "one added space": ("from T;", "from  T;"),
    "a blank line": ("from T;\n\n", "from T;\n"),
    "the indent": ("  Select 2", " Select 2"),
    "the marker": ("  -- sqlalign: off", "  --  sqlalign: off"),
}


@pytest.mark.parametrize("dialect, make", KINDS)
@pytest.mark.parametrize("fault", FAULTS)
def test_the_guard_refuses_a_change_inside_a_region(dialect, make, fault):
    text = make(region())
    changed = text.replace(*FAULTS[fault])
    assert changed != text
    assert tokenguard.region_change(text, changed, dialect, False, True) is not None
    assert tokenguard.region_change(text, text, dialect, False, True) is None
    under = laid()
    if scripting.applies(text, dialect):
        found = scripting.first_change(text, changed, dialect, style=under)
    elif dialect in ("postgres", "redshift"):
        found = tokenguard.first_change(text, changed, dialect, under, [])
    else:
        return                      # T-SQL: the routine is read whole (the test below)
    assert found == "text changed inside an off region"


@pytest.mark.parametrize("make", [procedure, immediate])
def test_the_token_guard_reads_a_snowflake_body_that_is_laid_out(make):
    text = make(region())
    changed = text.replace(*FAULTS["one space"])
    assert (tokenguard.first_change(text, changed, "snowflake", laid(), [])
            == "text changed inside an off region")


def test_the_guard_allows_a_change_outside_a_region():
    text = procedure(region())
    assert tokenguard.region_change(text, text.replace("return 1", "RETURN 1"), "snowflake",
                                    False, True) is None


@pytest.mark.parametrize("dialect, make", KINDS)
def test_a_region_the_cut_missed_is_declined(dialect, make, monkeypatch):
    """The fault: the cut reads no region, so the statement is laid out. Every guard reads
    the source for itself and refuses the layout."""
    cut = offregions.cut
    monkeypatch.setattr(offregions, "cut", lambda stmts, spans, slash: cut(stmts, [], slash))
    text = make(region())
    result = format_sql(text, dialect, laid())
    if dialect == "databricks":
        assert region() in result.text
    else:
        assert result.text == text
    assert result.declines
