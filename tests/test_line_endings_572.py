"""Line endings in strings that look alike, and in the strings of a template (#572)."""
import pytest

from sqlalign import lineendings
from sqlalign.formatter import format_sql
from sqlalign.style import Style

CASES = ("upper", "lower", "capitalize", "preserve")
SETTINGS = ("auto", "lf", "crlf")
DOLLAR = ("postgres", "redshift")
TEMPLATED = ("tsql", "postgres", "redshift", "snowflake", "databricks")
# A file's ending, and the other one, which its strings hold.
ENDINGS = [("\n", "\r\n"), ("\r\n", "\n")]


def formatted(sql, dialect, keyword_case="upper", line_ending="auto"):
    style = Style(keyword_case=keyword_case)
    result = format_sql(sql, dialect, style, line_ending=line_ending)
    assert not result.warnings
    assert format_sql(result.text, dialect, style, line_ending=line_ending).text == result.text
    return result.text


def outside(text, *strings):
    for string in strings:
        text = text.replace(string, "")
    return text


def breaks_are(text, ending):
    """Whether every line break of `text` is `ending`."""
    if ending == "\n":
        return "\r" not in text
    return text.count("\r\n") == text.count("\n") == text.count("\r")


def wanted(line_ending, file_ending):
    return {"auto": file_ending, "lf": "\n", "crlf": "\r\n"}[line_ending]


# ---- the same string in two bodies ----------------------------------------

@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("dialect", DOLLAR)
@pytest.mark.parametrize(("first", "second"), [("\n", "\r\n"), ("\r\n", "\n")])
def test_a_later_body_written_as_the_first_is_laid_out_keeps_its_own_string(
        first, second, dialect, keyword_case):
    function = ("create function f() returns text language sql as "
                "$$ select 'p{}q' as x, b from t $$;\n")
    laid = formatted(function.format(second), dialect, keyword_case)
    out = formatted(function.format(first) + "\n" + laid, dialect, keyword_case)
    strings = [f"'p{first}q'", f"'p{second}q'"]
    assert out.index(strings[0]) < out.index(strings[1])
    assert breaks_are(outside(out, *strings), "\n")


@pytest.mark.parametrize("dialect", DOLLAR)
def test_a_body_does_not_take_the_breaks_of_a_later_body_it_is_laid_out_as(dialect):
    function = ("create function f() returns text language sql as "
                "$$ select 'p{}q' as x, b from t $$;\n")
    laid = formatted(function.format("\r\n"), dialect)
    later = laid.replace("\n", "\r\n").replace("\r\r", "\r")
    out = formatted(function.format("\n") + later, dialect, line_ending="lf")
    body = later[later.index("$$"):later.rindex("$$")]
    assert body in out
    assert out.count("\r") == body.count("\r")


@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("dialect", DOLLAR)
def test_equal_dollar_strings_keep_their_order(dialect, keyword_case):
    out = formatted("select $q$p\nq$q$, $q$p\r\nq$q$ from t\n", dialect, keyword_case)
    assert out.index("$q$p\nq$q$") < out.index("$q$p\r\nq$q$")


@pytest.mark.parametrize("restored, kept", [
    ("SELECT 'p\nq', 'p\r\nq'\n", True),
    ("SELECT 'p\r\nq', 'p\nq'\n", False),
])
def test_the_check_refuses_swapped_endings(restored, kept):
    source = lineendings.read("select 'p\nq', 'p\r\nq'\n", "postgres")
    assert source.strings_kept(restored) is kept


@pytest.mark.parametrize("before", ["select ", "select 1;\nselect ", "select a = "])
def test_the_check_sees_a_dollar_string_that_is_no_body(before):
    source = lineendings.read(before + "$q$p\r\nq$q$\n", "postgres")
    assert not source.strings_kept(before + "$q$p\nq$q$\n")


@pytest.mark.parametrize("before", [
    "create function f() returns int as ", "do ", "do language plpgsql ",
    "do language 'plpgsql' ", "select 1;\ndo -- why\n", "", "select 1;\n",
])
def test_the_check_leaves_a_body_to_be_laid_out(before):
    source = lineendings.read(before + "$$\r\nbegin\r\nend\r\n$$;\n", "postgres")
    assert source.strings_kept(before + "$$\nbegin\nend\n$$;\n")


# ---- a string in a template ------------------------------------------------

TEMPLATES = [
    "select {{{{ x({s}) }}}}, c{e}from t{e}",
    "{{{{ x({s}) }}}}{e}select a{e}from t{e}",
    "{{% set v = {s} %}}{e}select a{e}from t{e}",
    "select a{e}from t{e}{{% if x == {s} %}}{e}where a = 1{e}{{% endif %}}{e}",
    "select {{{{ x('it\\'s', {s}) }}}}, c{e}from t{e}",
    "create function f() returns int language sql as $$ select {{{{ x({s}) }}}} from t $$;{e}",
]


@pytest.mark.parametrize("line_ending", SETTINGS)
@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("template", TEMPLATES)
@pytest.mark.parametrize(("ending", "other"), ENDINGS)
def test_a_string_in_a_template_keeps_its_endings(ending, other, template, keyword_case,
                                                  line_ending):
    string = f"'a{other}b'"
    dialect = "postgres"
    out = formatted(template.format(s=string, e=ending), dialect, keyword_case, line_ending)
    assert string in out
    assert breaks_are(out.replace(string, ""), wanted(line_ending, ending))


@pytest.mark.parametrize("line_ending", SETTINGS)
@pytest.mark.parametrize("dialect", TEMPLATED)
@pytest.mark.parametrize("string", ["'a{}b'", '"a{}b"'])
@pytest.mark.parametrize(("ending", "other"), ENDINGS)
def test_every_dialect_keeps_a_template_string(ending, other, string, dialect, line_ending):
    string = string.format(other)
    sql = f"select {{{{ x({string}) }}}}, c{ending}from t{ending}"
    out = formatted(sql, dialect, line_ending=line_ending)
    assert string in out
    assert breaks_are(out.replace(string, ""), wanted(line_ending, ending))


@pytest.mark.parametrize("line_ending", SETTINGS)
@pytest.mark.parametrize(("ending", "other"), ENDINGS)
def test_a_string_in_a_macro_keeps_its_endings(ending, other, line_ending):
    string = f"'a{other}b'"
    sql = f"select a, @m('c:\\', {string}) from t{ending}"
    out = formatted(sql, "postgres", line_ending=line_ending)
    assert string in out
    assert breaks_are(out.replace(string, ""), wanted(line_ending, ending))


@pytest.mark.parametrize("line_ending", SETTINGS)
@pytest.mark.parametrize("file", ["lf", "crlf", "mixed"])
def test_a_break_in_a_template_outside_its_strings_follows_the_setting(file, line_ending):
    first, rest = {"lf": ("\n", "\n"), "crlf": ("\r\n", "\r\n"), "mixed": ("\r\n", "\n")}[file]
    sql = f"select {{{{ x('a',{first}'b') }}}}, c{rest}from t{rest}"
    out = formatted(sql, "postgres", line_ending=line_ending)
    ending = wanted(line_ending, "\n" if file == "lf" else "\r\n")
    if line_ending != "auto" or file != "mixed":
        assert breaks_are(out, ending)
    else:
        assert f"x('a',{first}'b')" in out


def test_an_apostrophe_in_a_template_comment_is_no_string():
    sql = "{# it's\r\n'a #}\r\nselect a\r\nfrom t\r\n"
    out = formatted(sql, "postgres", line_ending="lf")
    assert out == "{# it's\n'a #}\nSELECT a\nFROM t\n"
