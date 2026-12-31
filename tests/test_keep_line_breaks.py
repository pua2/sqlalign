"""`keep_line_breaks`: a break the author wrote between two items stays (#351)."""
import pytest
from conftest import DIALECTS, FIXTURES
from conftest import out_styled as out

from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, Style, preset_style

ALL_DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")
KEYWORD_CASES = ("upper", "lower", "capitalize", "preserve")
# name: (statement as written, the two words that stay on different rows)
CASES = {
    "column list": ("insert into t (id, kind,\nstamp) select 1, 2, 3;\n", "kind", "stamp"),
    "call arguments": ("select coalesce(first,\nsecond) from t;\n", "first", "second"),
    "in list": ("select a from t where b in (first,\nsecond);\n", "first", "second"),
    "comma at the start": ("select coalesce(first\n, second) from t;\n", "first", "second"),
    "and": ("select a from t where x = 1 or first = 1\nand second = 2;\n", "first", "second"),
    "arithmetic": ("select f(first +\nsecond) from t;\n", "first", "second"),
    "between": ("select a from t where b between first\nand second;\n", "first", "second"),
    "case": ("select sum(case when first then 1\nelse second end) from t;\n", "first",
             "second"),
    "window": ("select sum(a) over (partition by first\norder by second) from t;\n", "first",
               "second"),
}


def apart(text, first, second):
    """Whether no row of `text` holds both words."""
    lowered = text.lower()
    assert first.lower() in lowered and second.lower() in lowered
    return not any(first.lower() in row and second.lower() in row for row in lowered.split("\n"))


@pytest.mark.parametrize("dialect", ALL_DIALECTS)
@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("name", sorted(CASES))
def test_off_is_the_default_and_on_keeps_the_break(name, keyword_case, dialect):
    if dialect == "tsql" and name in ("case", "and"):
        pytest.skip("a bare boolean is not T-SQL")
    sql, first, second = CASES[name]
    default = out(sql, dialect, keyword_case=keyword_case)
    assert default == out(sql, dialect, keyword_case=keyword_case, keep_line_breaks=False)
    assert not apart(default, first, second)
    kept = out(sql, dialect, keyword_case=keyword_case, keep_line_breaks=True)
    assert apart(kept, first, second), kept
    assert "".join(kept.split()) == "".join(default.split())
    assert out(kept, dialect, keyword_case=keyword_case, keep_line_breaks=True) == kept


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("name", sorted(CASES))
def test_every_preset(name, preset):
    sql, first, second = CASES[name]
    style = preset_style(preset, keep_line_breaks=True)
    kept = out(sql, style=style)
    assert apart(kept, first, second), kept
    assert out(kept, style=style) == kept


def test_one_row_input_is_left_to_the_layout():
    for sql, *_ in CASES.values():
        flat = sql.replace("\n", " ").strip() + "\n"
        assert out(flat, keep_line_breaks=True) == out(flat)


def test_a_gap_with_a_comment_is_not_touched():
    sql = "select coalesce(first, -- one\nsecond) from t;\n"
    assert format_sql(sql, "postgres", Style(keep_line_breaks=True)).text == format_sql(
        sql, "postgres", Style()).text


def test_the_separator_follows_its_setting():
    sql = "select coalesce(first,\nsecond) from t;\n"
    assert "\n              , second)" in out(sql, keep_line_breaks=True)
    assert "first,\n" in out(sql, keep_line_breaks=True, comma_position="trailing")


@pytest.mark.parametrize("sample", sorted((FIXTURES / "input").glob("*.sql")),
                         ids=lambda p: p.stem)
def test_the_samples_are_a_fixed_point(sample):
    dialect = DIALECTS.get(sample.stem, "postgres")
    style = Style(keep_line_breaks=True)
    first = format_sql(sample.read_text(), dialect, style).text
    assert format_sql(first, dialect, style).text == first


@pytest.mark.parametrize("sql", [
    "with c as (update t set a = 1 returning *) select * from c;\n",
    "delete from t\nwhere a = 1\nreturning *\n;\n",
    "select count(*\n) from t;\n",
    "select *\nfrom t;\n",
])
def test_a_star_for_every_column_is_not_an_operator(sql):
    text = out(sql, keep_line_breaks=True)
    assert not any(row.strip() in ("*", "*)") for row in text.split("\n"))
    assert out(text, keep_line_breaks=True) == text


TRAILING = {"operator_position": "trailing", "boolean_operator_position": "trailing",
                "comma_position": "trailing"}


@pytest.mark.parametrize("sql, settings", [
    ("select a ||\n coalesce(b, -- c\n c) || d from t;\n", {"keep_line_breaks": True}),
    ("select a or\n (b /* c */ + c) = 1 as k from t;\n", {"boolean_layout": "expanded"}),
    ("select a\n || (b /* c */ + c) as k from t;\n",
     {"keep_line_breaks": True, "operator_position": "trailing"}),
    ("select f(a,\n g(b, -- c\n c)) from t;\n", {"keep_line_breaks": True}),
])
def test_no_separator_is_left_alone_on_a_row(sql, settings):
    text = out(sql, **settings)
    assert not any(row.strip().upper() in (",", "||", "+", "AND", "OR")
                   for row in text.split("\n")), text
    assert out(text, **settings) == text


@pytest.mark.parametrize("settings", [
    {"keep_line_breaks": True}, dict(keep_line_breaks=True, **TRAILING),
    {"boolean_layout": "expanded", "in_list_layout": "expanded", "case_layout": "expanded"},
], ids=["keep", "keep-trailing", "expanded"])
@pytest.mark.parametrize("operand", [
    "coalesce(b, -- c\n c)", "(b /* c */ + c)", "case when b then 1 -- c\n else 2 end",
    "f(b,\n c)", "'x\ny'",
])
@pytest.mark.parametrize("op", [",", "||", "+", "and", "or"])
def test_breaks_beside_a_commented_operand_are_a_fixed_point(op, operand, settings):
    tail = " = 1 as k" if op in ("and", "or") else " as k"
    for sql in (f"select a {op}\n {operand}{tail} from t",
                f"select a\n {op} {operand}{tail} from t",
                f"select k from t where a = 1\n and x {op}\n {operand} = 2"):
        if op == "," and "where" in sql:
            continue
        text = format_sql(sql, "postgres", Style(**settings)).text
        assert format_sql(text, "postgres", Style(**settings)).text == text, sql
        assert not any(row.strip().upper() in (",", "||", "+", "AND", "OR")
                       for row in text.split("\n")), text


@pytest.mark.parametrize("sql", [
    "select a\n + b\n + c as s from t;\n",
    "select a\n * b\n - c / d as s from t;\n",
    "select a\n || b\n || c || d as s from t;\n",
])
def test_a_long_chain_keeps_one_operator_column(sql):
    text = out(sql, keep_line_breaks=True)
    columns = {len(row) - len(row.lstrip()) for row in text.split("\n")
               if row.lstrip().startswith(("+", "*", "-", "||"))}
    assert len(columns) == 1, text
    assert out(text, keep_line_breaks=True) == text


def test_a_sign_that_opens_a_row_is_not_a_separator():
    sql = "select coalesce(a,\n-b + c,\nd) from t;\n"
    text = out(sql, keep_line_breaks=True, comma_position="trailing")
    starts = {row.index(row.strip()) for row in text.split("\n")[1:3]}
    assert len(starts) == 1, text


@pytest.mark.parametrize("dialect, sql", [
    ("tsql", "select top 10 *\nfrom t;\n"),
    ("tsql", "select top 10 *\ninto u from t;\n"),
    ("tsql", "select top 10\n*, a from t;\n"),
    ("tsql", "select a from t where exists (select top 1 *\n);\n"),
    ("tsql", "select top 10 *\n;\n"),
    ("postgres", "select all *\nunion select 1;\n"),
])
def test_a_star_after_a_count_or_all_is_not_multiplied(dialect, sql):
    for comma_position in ("leading", "trailing"):
        style = Style(keep_line_breaks=True, comma_position=comma_position)
        text = format_sql(sql, dialect, style).text
        assert not any(row.strip().startswith("*") for row in text.split("\n")), text
        assert format_sql(text, dialect, style).text == text
