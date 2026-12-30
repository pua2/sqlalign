"""`-- sqlalign: skip` inside a T-SQL routine body keeps the statement under it byte-identical
and lays out its neighbours (#495)."""
import pytest

from sqlalign import tsqlbody
from sqlalign.formatter import format_sql
from sqlalign.style import KEYWORD_CASES, PRESETS, preset_style

SKIP = "-- sqlalign: skip\n"
HEADS = ["create procedure p as\n", "create or alter function f() returns int as\n",
         "alter function f() returns int as\n", "alter trigger p on t after insert as\n",
         "ALTER PROC p AS\n"]
# One statement no style would leave like this, with a literal, a name in mixed case, a
# trailing blank inside and words the settings below would recase.
KEPT = "Select  a,b,'Mixed' , N'n',0xAb,   \n\t  coalesce(x,Null) From   T ;"
NEXT = "select c,d from u;"
# `{skip}` is the marker's row and `{kept}` the statement under it.
PLACES = {
    "block": "begin\n  select 1;\n  {skip}  {kept}\n  " + NEXT + "\nend;\n",
    "nested": "begin\n  begin\n    {skip}    {kept}\n  end\n  " + NEXT + "\nend;\n",
    "if": "begin\n  if @a = 1\n    {skip}    {kept}\n  else\n    {skip}    {kept}\n  "
          + NEXT + "\nend;\n",
    "while": "begin\n  while @a = 1\n    {skip}    {kept}\n  " + NEXT + "\nend;\n",
    "try": "begin\n  begin try\n    {skip}    {kept}\n  end try\n  begin catch\n"
           "    {skip}    {kept}\n  end catch\n  " + NEXT + "\nend;\n",
    "after_end": "begin\n  " + NEXT + "\nend\n{skip}{kept}\n",
    "no_block": NEXT + "\n{skip}{kept}\n",
}


def _style(preset="house", **overrides):
    return preset_style(preset, **overrides)


@pytest.mark.parametrize("case", KEYWORD_CASES)
@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("head", HEADS)
def test_the_statement_is_kept_in_every_style(head, preset, case):
    style = _style(preset, keyword_case=case)
    for body in PLACES.values():
        source = head + body.format(skip=SKIP, kept=KEPT)
        result = format_sql(source, "tsql", style)
        assert result.text.count(KEPT) == source.count(KEPT)
        assert [d.kind for d in result.declines] == ["skipped"] * source.count(KEPT)
        assert not result.warnings
        assert NEXT not in result.text.casefold()     # the neighbour is laid out
        assert format_sql(result.text, "tsql", style).text == result.text


@pytest.mark.parametrize("settings", [
    {"literal_case": "upper"}, {"literal_case": "lower"}, {"function_case": "upper"},
    {"extra_keywords": ("Mixed", "x")}, {"extra_functions": ("coalesce",)},
    {"indent_style": "tabs"}, {"body_tabs": "keep"},
])
def test_a_later_case_or_indent_pass_leaves_it(settings):
    source = HEADS[0] + PLACES["block"].format(skip=SKIP, kept=KEPT)
    out = format_sql(source, "tsql", _style(**settings)).text
    assert KEPT in out


def test_an_earlier_statement_like_it_is_not_taken_for_it():
    source = HEADS[0] + "begin\n  return null;\n  " + SKIP + "  RETURN null;\nend;\n"
    out = format_sql(source, "tsql", _style(literal_case="upper")).text
    assert "  RETURN NULL;\n" in out
    assert "  RETURN null;\n" in out


@pytest.mark.parametrize("kept", [
    "select  a from t; -- sqlalign: skip",
    "select  a from t; /* -- sqlalign: skip */",
    "select  a from t -- sqlalign: skip\n  ;",
    "--SQLALIGN:SKIP\n  select  a from t;",
    "/* -- sqlalign: skip */\n  select  a from t;",
    "-- sqlalign: skip\n\n  -- why\n  select  a from t;",
    "begin\n      select   1;\n  end; -- sqlalign: skip",
    "begin try\n select   1\n end try\n begin catch\n select   2\n end catch; -- sqlalign: skip",
])
def test_every_spelling_of_the_marker(kept):
    source = HEADS[0] + "begin\n  " + kept + "\n  " + NEXT + "\nend;\n"
    result = format_sql(source, "tsql", _style())
    assert kept in result.text
    assert [d.kind for d in result.declines] == ["skipped"]


@pytest.mark.parametrize("kept", [
    "begin\n      select   1;  \n  select 2;\n  end;",
    "if @a = 1\n      select   1;\n  else\n      select   2;",
    "while @a = 1 begin\n select   3;\n end",
    "begin try\n select   1\n end try\n begin catch\n select   2\n end catch",
    "begin try\n select   1\n end try  -- then\n begin catch\n select   2\n end catch;",
])
def test_a_block_under_the_marker_is_kept_whole(kept):
    source = HEADS[0] + "begin\n  " + SKIP + "  " + kept + "\n  " + NEXT + "\nend;\n"
    result = format_sql(source, "tsql", _style())
    assert kept in result.text
    assert [d.kind for d in result.declines] == ["skipped"]
    assert NEXT not in result.text
    assert format_sql(result.text, "tsql", _style()).text == result.text


def test_a_marker_over_nothing_to_keep_changes_nothing():
    source = HEADS[0] + "begin\n  " + NEXT + "\n  " + SKIP + "end;\n"
    result = format_sql(source, "tsql", _style())
    assert not result.declines
    assert NEXT not in result.text


def test_a_marker_in_a_block_outside_a_routine_is_honoured():
    source = "begin\n  " + SKIP + "  select  a from t;\n  " + NEXT + "\nend;\n"
    result = format_sql(source, "tsql", _style())
    assert "select  a from t;" in result.text
    assert NEXT not in result.text


def test_the_rest_of_the_routine_loses_its_trailing_blanks_as_ever():
    source = HEADS[0] + PLACES["block"].format(skip=SKIP, kept=KEPT) + "select 3;   \n"
    out = format_sql(source, "tsql", _style()).text
    assert out.endswith("SELECT 3;\n")
    assert KEPT in out


TRY = "begin  try\n select 1;\n end try\n begin catch\n   select   2;\n end catch;"


@pytest.mark.parametrize("above", [
    "if @a=1", "if @a=1 select 1;\n  else", "while @a=1", "if @b=1 while @a=1",
])
@pytest.mark.parametrize("inside", [False, True])
def test_a_try_under_a_condition_is_kept_with_its_catch(above, inside):
    row = SKIP + "  "
    block = ("" if inside else row) + above + "\n  " + (row if inside else "") + TRY
    source = HEADS[0] + "begin\n  " + block + "\n  " + NEXT + "\nend;\n"
    result = format_sql(source, "tsql", _style())
    assert (TRY if inside else block[len(row):]) in result.text
    assert [d.kind for d in result.declines] == ["skipped"]
    assert not result.warnings
    assert NEXT not in result.text
    assert format_sql(result.text, "tsql", _style()).text == result.text


@pytest.mark.parametrize("lookalike,kept", [
    ("if exists (select null)\n    {skip}    select null;", "select null;"),
    ("-- Return  null;\n  {skip}  Return  null;", "Return  null;"),
    ("/* Return  null; */\n  {skip}  Return  null;", "Return  null;"),
    ("print 'Return  null;';\n  {skip}  Return  null;", "Return  null;"),
])
def test_an_earlier_lookalike_is_not_protected_in_its_place(lookalike, kept):
    source = HEADS[0] + "begin\n  " + lookalike.format(skip=SKIP) + "\nend;\n"
    for settings in ({"literal_case": "upper"}, {"extra_keywords": ("null",)}):
        out = format_sql(source, "tsql", _style(**settings)).text
        assert SKIP + "    " + kept in out or SKIP + "  " + kept in out


def test_a_lookalike_above_the_routine_is_not_protected_in_its_place():
    source = ("-- Return  null;\n" + HEADS[0] + "begin\n  " + SKIP + "  Return  null;\nend;\n")
    out = format_sql(source, "tsql", _style(literal_case="upper")).text
    assert "\n  Return  null;\n" in out


@pytest.mark.parametrize("settings", [{}, {"max_blank_lines": 1}])
def test_a_commented_out_copy_above_does_not_take_its_blanks(settings):
    kept = "select  a, -- z   \n\n\n\n   b;"
    source = (HEADS[0] + "begin\n  /* " + kept + " */\n  " + SKIP + "  " + kept + "\nend;\n")
    out = format_sql(source, "tsql", _style(**settings)).text
    assert SKIP + "  " + kept + "\n" in out


@pytest.mark.parametrize("row", [
    "begin {m}\n    select  a from t;\n  end",
    "begin try {m}\n    select  a from t;\n  end try\n  begin catch\n  end catch",
    "begin try\n  end try\n  begin catch {m}\n    select  a from t;\n  end catch",
    "if @a = 1 {m}\n    select  a from t;",
    "if @a = 1 select 1;\n  else {m}\n    select  a from t;",
    "while @a = 1 {m}\n    select  a from t;",
])
def test_a_marker_at_the_end_of_an_opening_row_keeps_the_next_statement(row):
    source = HEADS[0] + "begin\n  " + row.format(m="-- sqlalign: skip") + "\n  " + NEXT + "\nend;\n"
    result = format_sql(source, "tsql", _style())
    assert "select  a from t;" in result.text
    assert [d.kind for d in result.declines] == ["skipped"]
    assert not result.warnings
    assert NEXT not in result.text


@pytest.mark.parametrize("body", [
    "begin\n  select 1;\n  {m}\nend;",
    "begin\n  select 1;\nend {m}\nselect 2;",
    "begin\n  if 1=1 select 1;\n  {m}\n  else select 2;\nend;",
    "begin try\n  select 1;\nend try\n{m}\nbegin catch\n  select 2;\nend catch",
    "begin\n  select 1 {m}\n  select 2;\nend",
    "begin {m}\nend",
])
def test_a_marker_that_keeps_nothing_is_named(body):
    source = HEADS[0] + body.format(m="-- sqlalign: skip") + "\n"
    result = format_sql(source, "tsql", _style())
    assert [w for w in result.warnings if "keeps no statement here" in w]
    row = source[:source.index("-- sqlalign")].count("\n") + 1
    assert any(w.startswith(f"line {row}: -- sqlalign: skip") for w in result.warnings)


def test_a_skipped_statement_that_would_change_declines_the_routine(monkeypatch):
    from sqlalign import tsqlbody

    monkeypatch.setattr(tsqlbody, "_Layout", _Mangled)
    source = HEADS[0] + "begin\n  " + SKIP + "  select  a from t;\nend;\n"
    result = format_sql(source, "tsql", _style())
    assert result.text == source
    assert [d.reason for d in result.declines] == [
        "a statement under -- sqlalign: skip would change"]


class _Mangled(tsqlbody._Layout):
    def node(self, node, level):
        lines = super().node(node, level)
        if isinstance(node, tsqlbody._Stmt) and self.texts[node.index][1] == "skip":
            return [line.replace("select  a", "select   a") for line in lines]
        return lines


def test_a_lookalike_in_the_header_is_not_protected_in_its_place():
    source = ("create procedure p -- Return  null;\nas\nbegin\n  " + SKIP
              + "  Return  null;\nend;\n")
    out = format_sql(source, "tsql", _style(literal_case="upper")).text
    assert "\n  Return  null;\n" in out


@pytest.mark.parametrize("statement", [
    "print '-- sqlalign: skip';",
    "select a as [-- sqlalign: skip] from t;",
    'select a as "-- sqlalign: skip" from t;',
    "print 'one\n-- sqlalign: skip\ntwo';",
    "select a as [one\n-- sqlalign: skip\ntwo] from t;",
    "print '/* -- sqlalign: skip */';",
])
def test_the_marker_text_inside_a_name_or_string_is_no_marker(statement):
    result = format_sql(HEADS[0] + "begin\n  " + statement + "\nend;\n", "tsql", _style())
    assert not result.warnings
    assert not result.declines


def test_a_marker_inside_a_block_comment_is_read_once():
    source = HEADS[0] + "begin\n  /* a\n  -- sqlalign: skip\n  */\n  select  a from t;\nend;\n"
    result = format_sql(source, "tsql", _style())
    assert "select  a from t;" in result.text
    assert [d.kind for d in result.declines] == ["skipped"]
    assert not result.warnings


def test_a_string_between_the_marker_and_the_statement_is_code():
    source = HEADS[0] + "begin\n  " + SKIP + "  print 'x';\n  select  a from t;\nend;\n"
    result = format_sql(source, "tsql", _style())
    assert not result.warnings
    assert "print 'x';" in result.text
    assert "select  a from t;" not in result.text


def test_a_marker_before_other_code_is_named_though_a_later_one_keeps_a_statement():
    source = (HEADS[0] + "begin\n  select 1;\n  " + SKIP + "end;\n  " + SKIP
              + "  select  a from t;\n")
    result = format_sql(source, "tsql", _style())
    assert [w.split(":")[0] for w in result.warnings] == ["line 4"]


def test_a_marker_after_all_the_code_is_named():
    result = format_sql(HEADS[0] + "begin\n  select 1;\nend\n" + SKIP, "tsql", _style())
    assert [w.split(":")[0] for w in result.warnings] == ["line 5"]


def test_a_marker_inside_a_kept_block_is_part_of_it():
    block = "begin\n    select 1;\n    " + SKIP + "  end;"
    result = format_sql(HEADS[0] + "begin\n  " + SKIP + "  " + block + "\nend;\n", "tsql",
                        _style())
    assert not result.warnings
    assert block in result.text
