"""A name by what stands beside it keeps its case (a schema in a cast, `OPERATOR(Name.+)`,
`USING Name (a)`, `File Format`), a Databricks `NOT MATCHED BY SOURCE` follows the keyword
case, and nothing under `-- sqlalign: skip` in a body is recased."""
import re

import pytest

from sqlalign import scripting, sqlcache, tokenguard
from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, Style, preset_style

CASES = ("upper", "lower", "capitalize", "preserve")


def style_of(case, **settings):
    return Style(keyword_case=case, format_script_bodies=True, **settings)


def function(body: str, language: str = "plpgsql") -> str:
    return f"CREATE FUNCTION g() RETURNS int LANGUAGE {language} AS $$\n{body}\n$$;\n"


def block(body: str) -> str:
    return f"BEGIN {body} END"


def refused(source: str, tampered: str, dialect: str, style: Style) -> bool:
    if scripting.applies(source, dialect):
        return scripting.first_change(source, tampered, dialect, style.identifier_case,
                                      style=style) is not None
    trees = sqlcache.parse(source, read=dialect)
    return tokenguard.first_change(source, tampered, dialect, style, trees) is not None


# Each text holds only names spelled with one capital, so a recase of one shows.
_NAME = re.compile(r"\b(?:Name|Kind|File|Format|Semantic|View|Hash)\b")
CAST = "SELECT a::Name.Kind FROM t;"
OPERATOR = "SELECT a FROM t WHERE b OPERATOR(Name.+) c;"
INDEX = "CREATE INDEX i ON t USING Hash (a);"
PLAIN = (
    ("tsql", "SELECT CAST(a AS Name.Kind) FROM t;"),
    ("postgres", CAST),
    ("redshift", CAST),
    ("postgres", "SELECT a::Name.Kind(3) FROM t;"),
    ("postgres", OPERATOR),
    ("postgres", INDEX),
    ("snowflake", "SELECT File Format, b FROM t;"),
    ("snowflake", "SELECT a FROM Semantic View;"),
)
IN_BODY = (CAST, OPERATOR, INDEX, "x := a::Name.Kind;", "RAISE NOTICE '%', a::Name.Kind;")
# sqlglot cannot read it, so it is kept as written: the guard alone is asked.
CAST_AS = function(block("y := CAST(a AS Name.Kind);"))


def procedure(body: str) -> str:
    return f"CREATE PROCEDURE p() LANGUAGE SQL AS {body}"


BODIES = (
    *(("postgres", wrap(statement))
    for statement in IN_BODY
    for wrap in (lambda s: function(block(s)), lambda s: f"DO $$ {block(s)} $$;\n")),
    ("snowflake", f"EXECUTE IMMEDIATE $$ {block('SELECT File Format, b FROM t;')} $$;\n"),
    ("snowflake", "CREATE PROCEDURE p() RETURNS string LANGUAGE sql AS $$ "
                  f"{block('SELECT a FROM Semantic View;')} $$;\n"),
)


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize(("dialect", "source"), PLAIN + BODIES)
def test_names_by_neighbour_keep_their_case(dialect, source, case):
    style = style_of(case)
    result = format_sql(source, dialect, style)
    assert not result.declines
    assert _NAME.findall(result.text) == _NAME.findall(source)
    assert format_sql(result.text, dialect, style).text == result.text


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize(("dialect", "source"), (*PLAIN, *BODIES, ("postgres", CAST_AS)))
def test_the_guard_refuses_a_recased_name(dialect, source, case):
    source = source.strip()
    found = list(_NAME.finditer(source))
    assert found
    for name in found:
        for word in (name.group().lower(), name.group().upper()):
            tampered = source[:name.start()] + word + source[name.end():]
            assert refused(source, tampered, dialect, style_of(case)), (name.start(), word)


@pytest.mark.parametrize("preset", sorted(PRESETS))
def test_a_cast_schema_in_every_preset(preset):
    style = preset_style(preset, format_script_bodies=True)
    result = format_sql(function(block(CAST)), "postgres", style)
    assert not result.declines
    assert "a::Name.Kind" in result.text


@pytest.mark.parametrize(("source", "expected"), [
    ("select a::Name, cast(b as Name) from t;", "a::NAME"),
    ("select a::Name, cast(b as Name) from t;", "CAST(b AS NAME)"),
])
def test_a_type_alone_is_cased_as_before(source, expected):
    assert expected in format_sql(source, "postgres", Style()).text


@pytest.mark.parametrize(("command", "named"), [
    ("create file format f", False),
    ("create or replace temporary file format f", False),
    ("grant usage on file format f to role r", False),
    ("desc semantic view v", False),
    ("select File Format from t", True),
    ("select a, File Format from t", True),
    ("select a from Semantic View", True),
])
def test_a_pair_is_a_keyword_only_as_a_commands_object(command, named):
    (pair,) = [t for t in tokenguard._tokens(command, "snowflake") if " " in t.raw]
    assert tokenguard.names_by_neighbour(pair) is named


def test_a_command_object_is_still_cased():
    result = format_sql("drop file format f;\n", "snowflake", Style())
    assert result.text == "DROP FILE FORMAT f;\n"


MERGE = "MERGE INTO t USING s ON t.a = s.a WHEN NOT MATCHED BY {} THEN DELETE;"


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("wrap", (block, lambda s: procedure(block(s))))
def test_databricks_merge_by_source_lays_out(wrap, case):
    source = wrap(MERGE.format("SOURCE")) + ";\n"
    style = style_of(case)
    result = format_sql(source, "databricks", style)
    assert not result.declines
    assert {"lower": "by source", "capitalize": "By Source"}.get(case, "BY SOURCE") in result.text
    assert format_sql(result.text, "databricks", style).text == result.text


@pytest.mark.parametrize("case", CASES)
def test_databricks_by_target_does_not_decline_the_script(case):
    """The layout does not model `BY TARGET`, so that statement alone stays as written."""
    merge = MERGE.format("TARGET").replace("DELETE", "INSERT (a) VALUES (s.a)")
    result = format_sql(block(merge) + ";\n", "databricks", style_of(case))
    assert [d.reason for d in result.declines] == ["MERGE ... BY TARGET"]
    assert result.text.lower().startswith("begin\n  merge")


SKIPPED = "select   {}'01', a::int, TRUE, Null, coalesce(a,1), CaSt(a as INT) from T;"
PREFIXES = ("e", "b", "x", "n", "u&", "E", "B", "X", "N", "U&")
OTHER = "\n  select {prefix}'10', TrUe, c::int from t;\nEND"
SHAPES = tuple(shape + OTHER for shape in (
    "BEGIN\n  -- sqlalign: skip\n  {}",
    "BEGIN\n  {} -- sqlalign: skip",
    "BEGIN\n  IF a THEN\n    -- sqlalign: skip\n    {}\n  END IF;",
))


def cased(word: str, case: str) -> str:
    """`word` as `keyword_case` writes it."""
    return {"upper": word.upper(), "lower": word.lower(), "capitalize": word.capitalize()
            }.get(case, word)


@pytest.mark.parametrize("literal_case", ("follow", "upper", "lower", "preserve"))
@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("prefix", PREFIXES)
def test_a_skipped_statement_is_byte_identical(prefix, case, literal_case):
    statement = SKIPPED.format(prefix)
    style = style_of(case, literal_case=literal_case, type_case="upper", function_case="upper",
                     extra_keywords=("T",))
    # The `N` of a national string is kept as written everywhere.
    other = f"{prefix if prefix in 'nN' else cased(prefix, case)}'10'"
    true = cased("TrUe", {"follow": case}.get(literal_case, literal_case))
    for shape in SHAPES:
        source = function(shape.format(statement, prefix=prefix))
        result = format_sql(source, "postgres", style)
        assert statement in result.text, result.text
        for part in (other, f", {true}\n", ", c::INT\n"):
            assert part in result.text, result.text
        assert {d.reason for d in result.declines} == {"-- sqlalign: skip"}
        assert format_sql(result.text, "postgres", style).text == result.text


@pytest.mark.parametrize("case", ("upper", "lower"))
def test_the_head_in_front_of_a_skipped_statement_is_still_cased(case):
    source = function("BEGIN\n  IF b = e'y' THEN\n    -- sqlalign: skip\n"
                      "    select   1;\n  END IF;\nEND")
    result = format_sql(source, "postgres", style_of("upper" if case == "upper" else "lower"))
    assert cased("E", case) + "'y'" in result.text


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize(("dialect", "wrap"), [
    ("postgres", lambda s: function(s, "sql")),
    ("postgres", lambda s: f"DO $$\n{s}\n$$;\n"),
    ("snowflake", lambda s: f"EXECUTE IMMEDIATE $$\n{s}\n$$;\n"),
    ("databricks", lambda s: f"{s};\n"),
])
def test_a_skipped_statement_in_every_body(dialect, wrap, case):
    statement = "select   x'01', TRUE, coalesce(a,1) from T;"
    source = wrap(f"BEGIN\n  -- sqlalign: skip\n  {statement}\n  select x'01', TrUe;\nEND")
    style = style_of(case, literal_case="lower", type_case="upper", function_case="upper")
    result = format_sql(source, dialect, style)
    assert statement in result.text, result.text
    assert f"{cased('x', case)}'01'" in result.text.replace(statement, ""), result.text
    assert {d.reason for d in result.declines} == {"-- sqlalign: skip"}


@pytest.mark.parametrize("case", ("upper", "lower"))
def test_a_script_still_cases_the_prefixes_beside_a_skipped_statement(case):
    source = block("\n  -- sqlalign: skip\n  select   x'1';\n  SET v = x'0A';\n") + ";\n"
    result = format_sql(source, "databricks", style_of(case))
    assert "select   x'1';" in result.text
    assert f"= {cased('x', case)}'0A'" in result.text, result.text


@pytest.mark.parametrize("case", CASES)
def test_an_off_region_in_a_body_is_byte_identical(case):
    source = function("BEGIN\n  -- fmt: off\n  select   e'x';\n  -- fmt: on\n  RETURN 1;\nEND")
    assert format_sql(source, "postgres", style_of(case)).text == source


@pytest.mark.parametrize("case", CASES)
def test_the_guard_refuses_a_recase_in_a_skipped_statement(case):
    statement = "select e'x', TRUE from t;"
    for dialect, source in (
            ("postgres", function(f"BEGIN\n  -- sqlalign: skip\n  {statement}\nEND")),
            ("snowflake", "EXECUTE IMMEDIATE $$\nBEGIN\n  -- sqlalign: skip\n"
                          f"  {statement}\nEND\n$$;")):
        source = source.strip()
        for word in ("select", "from", "e'x'", "TRUE"):
            tampered = source.replace(word, word.swapcase())
            assert refused(source, tampered, dialect, style_of(case)), (dialect, word)


SKIP = "-- sqlalign: skip\n"
# A skip comment with no statement the layout would leave alone under it.
NO_STATEMENT = (
    ("postgres", f"do $$\nbegin\n  select 1;\n  {SKIP}end\n$$;\n"),
    ("postgres", function(f"begin\n  select 1;\n  {SKIP}end")),
    ("postgres", f"do $$\nbegin\n  if a then\n    select 1;\n  {SKIP}  end if;\nend\n$$;\n"),
    ("postgres", f"do $$\ndeclare\n  {SKIP}  x int := 1;\nbegin\n  select 1;\nend\n$$;\n"),
    ("postgres", function(f"declare\n  y int;\n  {SKIP}  x int := 1;\nbegin\n  select 1;\nend")),
    ("snowflake", f"execute immediate $$\nbegin\n  select 1;\n  {SKIP}end;\n$$;\n"),
    ("snowflake", "execute immediate $$\ndeclare\n"
                  f"  {SKIP}  x int default 1;\nbegin\n  select 1;\nend;\n$$;\n"),
    ("databricks", f"begin\n  select 1;\n  {SKIP}end;\n"),
    # A comment on the row of the code before it belongs to that code.
    ("postgres", "do $$\nbegin\n  select 1; -- sqlalign: skip\n  select 2;\nend\n$$;\n"),
    ("postgres", "do $$\nbegin\n  if a then -- sqlalign: skip\n    select 1;\n  end if;\n"
                 "end\n$$;\n"),
    ("redshift", "create procedure p() as $$\nbegin -- sqlalign: skip\n  return 1;\nend;\n"
                 "$$ language plpgsql;\n"),
    ("tsql", f"create procedure p as\nbegin\n  select 1;\n  {SKIP}end\n"),
    ("tsql", "create procedure p as\nbegin\n  return 1; -- sqlalign: skip\nend\n"),
    ("tsql", f"create procedure p as\nbegin\n  {SKIP}  if @a = 1\n  begin\n    select 1;\n"
             "  end\nend\n"),
    ("tsql", f"if @a = 1\nbegin\n  {SKIP}  select a from t;\nend\n"),
)


@pytest.mark.parametrize("case", ("upper", "lower"))
@pytest.mark.parametrize(("dialect", "source"), NO_STATEMENT)
def test_a_skip_over_no_statement_declines_nothing(dialect, source, case):
    result = format_sql(source, dialect, style_of(case))
    assert {d.kind for d in result.declines} <= {"skipped"}, result.declines
    if case == "upper":                     # the sources are laid out already in lower case
        assert result.text != source
    assert format_sql(result.text, dialect, style_of(case)).text == result.text


@pytest.mark.parametrize("case", CASES)
def test_an_abandoned_layout_still_keeps_neighbour_names(case):
    source = 'select a::"Name".Kind, a::Name."Kind", interval \'1\' day from t;\n'
    result = format_sql(source, "postgres", style_of(case))
    assert 'a::"Name".Kind' in result.text and 'a::Name."Kind"' in result.text, result.text
    assert len(result.declines) == 1
    if case == "upper":
        assert result.declines[0].reason == "layout abandoned: a string literal would be respelt"
        assert result.text.startswith("SELECT ")


@pytest.mark.parametrize("case", ("lower", "preserve"))
def test_a_do_block_with_an_index_method_lays_out_each_statement(case):
    source = ("DO $$ BEGIN CREATE INDEX i ON t USING Hash(A DESC); "
              "DELETE FROM t WHERE a = 1; END $$;\n")
    result = format_sql(source, "postgres", style_of(case))
    assert not result.declines, result.declines
    assert "Hash" in result.text and "(A " in result.text, result.text


PAIRS = ("select File Format, b from t;", "select b from File Format;",
         "select T.File Format from t;")


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("statement", PAIRS)
def test_a_pair_of_names_follows_identifier_case(statement, case):
    style = style_of(case, identifier_case="upper")
    scripted = ("execute immediate $$\nbegin\n  " + statement + "\n  if (exists("
                "select File Format from t)) then\n    return File Format;\n  end if;\nend;\n$$;\n")
    for source in (statement + "\n", scripted):
        result = format_sql(source, "snowflake", style)
        assert not result.declines, result.declines
        assert "FILE FORMAT" in result.text and "File Format" not in result.text, result.text
        assert format_sql(result.text, "snowflake", style).text == result.text


@pytest.mark.parametrize("case", CASES)
def test_a_do_block_with_a_type_over_two_rows_does_not_drift(case):
    """Its second row moved right on every run, so the block was left as written."""
    source = "do $$\nbegin\n  select a::Name -- x\n . Kind from t;\nend\n$$;\n"
    result = format_sql(source, "postgres", style_of(case))
    assert not result.declines
    assert "a::Name -- x\n         . Kind\n" in result.text
    assert format_sql(result.text, "postgres", style_of(case)).text == result.text


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("operator", ("Foo . -- c\n +", "Foo . /* c */\n +", "Foo . +) -- c\n ("))
def test_a_statement_that_would_drift_is_kept_in_its_body(operator, case):
    statement = f"select x operator( {operator}) y from t;"
    source = ("create procedure p() as $$\nbegin\n"
              f"  {statement}\n  select 1;\nend;\n$$ language plpgsql;\n")
    result = format_sql(source, "redshift", style_of(case))
    assert statement.split("\n")[0] in result.text, result.text
    assert [d.reason for d in result.declines] == ["the layout is not stable"]
    assert format_sql(result.text, "redshift", style_of(case)).text == result.text


@pytest.mark.parametrize("head", ("if (a = 1) then\n    select 1;\n  end if;",
                                  "while (a < 1) do\n    select 1;\n  end while;",
                                  "for i in 1 to 3 do\n    select 1;\n  end for;"))
def test_a_skip_above_a_construct_leaves_its_names_to_identifier_case(head):
    source = f"execute immediate $$\nbegin\n  {SKIP}  {head}\nend;\n$$;\n"
    style = style_of("upper", identifier_case="upper")
    result = format_sql(source, "snowflake", style)
    assert not result.declines, result.declines
    assert format_sql(result.text, "snowflake", style).text == result.text


@pytest.mark.parametrize("wrap", (str, lambda s: f"execute immediate $$\nbegin\n  {s}\nend;\n$$;"))
def test_the_guard_holds_a_pair_of_names_to_identifier_case(wrap):
    source = wrap("select File Format, b from t;")
    style = style_of("preserve", identifier_case="upper")
    assert not refused(source, source.replace("File Format", "FILE FORMAT"), "snowflake", style)
    assert refused(source, source.replace("File Format", "file format"), "snowflake", style)
    kept = style_of("preserve")
    assert refused(source, source.replace("File Format", "FILE FORMAT"), "snowflake", kept)


# A skipped statement after a `DECLARE`: past a section's `BEGIN`, and, in Databricks, where a
# `DECLARE` is a statement, past one of those.
AFTER_DECLARE = (
    ("postgres", function("DECLARE\n  y int;\nBEGIN\n  select 1;\n  -- sqlalign: skip\n"
                          "  select Abc from t;\nEND")),
    ("databricks", "begin\n  select 1;\n  declare y int;\n"
                   "  -- sqlalign: skip\n  select Abc from t;\nend;\n"),
)


@pytest.mark.parametrize(("dialect", "source"), AFTER_DECLARE)
def test_a_skipped_statement_after_a_declare_is_left_alone(dialect, source):
    style = style_of("upper")
    assert refused(source, source.replace("select Abc", "SELECT Abc"), dialect, style)
    assert "select Abc from t;" in format_sql(source, dialect, style).text


@pytest.mark.parametrize("wrap", (function, lambda body: f"DO $$\n{body}\n$$;\n"))
def test_the_guard_refuses_a_name_fold_in_a_skipped_statement(wrap):
    source = wrap("BEGIN\n  -- sqlalign: skip\n  select Abc from t;\n  select Def from t;\nEND")
    style = style_of("preserve", identifier_case="lower")
    assert not refused(source, source.replace("Def", "def"), "postgres", style)
    assert refused(source, source.replace("Abc", "abc"), "postgres", style)


def test_a_do_block_whose_names_the_layout_would_not_recase_is_still_laid_out():
    source = "do $$\nbegin\n  select a::NAME -- x\n . kind from t;\nend\n$$;\n"
    result = format_sql(source, "postgres", style_of("upper"))
    assert not result.declines, result.declines
    assert result.text != source


# A declaration under a skip in a `DECLARE` section that is not the first word of its
# piece: the section is laid out, so nothing about its declarations is declined.
NESTED_HEADS = ("", "if a then ", "loop ", "<<o>> ", "while a loop ", "else ")
NESTED_DECLARATIONS = (f"  {SKIP}  z int;", "  z int; -- sqlalign: skip",
                       "  /* -- sqlalign: skip */\n  z int;")


@pytest.mark.parametrize("case", CASES)
@pytest.mark.parametrize("declaration", NESTED_DECLARATIONS)
@pytest.mark.parametrize("head", NESTED_HEADS)
def test_a_skip_on_a_nested_declaration_declines_nothing(head, declaration, case):
    body = f"begin\n  {head}declare\n{declaration}\n  begin\n    select 1;\n  end;\nend"
    stretches = tokenguard.skipped_stretches(body, "postgres")
    assert not [body[a:z] for a, z in stretches if "int" in body[a:z]]
    if head in ("", "<<o>> "):
        result = format_sql(f"do $$\n{body}\n$$;\n", "postgres", style_of(case))
        assert not result.declines, result.declines


@pytest.mark.parametrize("closer", ("end", "end if", "end loop", "end case"))
def test_a_block_comment_skip_on_the_row_of_an_end_marks_nothing(closer):
    body = f"begin\n  select 1;\n  /* -- sqlalign: skip */ {closer};"
    assert not tokenguard.skipped_stretches(body, "postgres")


# What a layout leaves alone, which the guard must hold as written.
LEFT_ALONE = (
    ("databricks", "begin\n  select 1;\n  -- sqlalign: skip\n  declare z string "
                   "default x'0a';\nend;\n", "x'0a'"),
    ("databricks", "begin\n  select 1;\n  declare z string default x'0a'; -- sqlalign: skip\n"
                   "end;\n", "x'0a'"),
    ("postgres", function("begin\n  /* -- sqlalign: skip */ else select e'q'; end if;\nend"),
     "e'q'"),
    ("postgres", function("begin\n  select 1;\n  /* -- sqlalign: skip */ select e'q';\nend"),
     "e'q'"),
    ("postgres", function("begin\n  /* -- sqlalign: skip */\n  select e'q';\nend"), "e'q'"),
)


@pytest.mark.parametrize(("dialect", "source", "literal"), LEFT_ALONE)
def test_a_statement_left_alone_is_not_recased(dialect, source, literal):
    recased = literal[0].upper() + literal[1:]
    assert refused(source, source.replace(literal, recased), dialect, style_of("upper"))


def test_a_skip_after_an_empty_declare_section_is_left_alone():
    body = "DECLARE\nBEGIN\n  -- sqlalign: skip\n  select Abc from t;\nEND"
    stretches = tokenguard.skipped_stretches(body, "postgres")
    assert [body[a:z] for a, z in stretches] == ["-- sqlalign: skip\n  select Abc from t;"]


def test_a_block_comment_without_a_skip_marks_nothing():
    body = "begin\n  /* why */ select 1;\n  select 2;\nend"
    assert not tokenguard.skipped_stretches(body, "postgres")
