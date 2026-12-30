"""sqlalign is a formatter: it never changes which words or punctuation are written.

Owner rule (2026-12-09): "I'm not trying to be a linter. I am a formatter." The output
differs from the input in layout, spacing and letter case only. This file holds the
whole tool to that, from outside: it formats SQL under every preset and every value of
every setting, and asserts that the output's token sequence is the input's, word for
word and mark for mark (`AS`, `;`, `<>` and `,` included), and that its comments come
back byte for byte, markers and inner spacing included.

The token sequence is read here, by a lexer of this file's own. The engine's guards
(`tokenguard`, `spelling`, `comments_equal`) are what stop a rewrite at run time; a test
that asked them would be asking the code to mark its own work. A word's letter case is
folded (`keyword_case` chooses it); a quoted name, a string and a number are compared as
written, and the case a name was written in is held to by `test_token_guard_names`.

Inputs: the goldens and samples, the SQL that the field-trial and review tests carry,
and the third-party corpus (`tests/corpus`). The release corpora beside it are too large
for every run and are held to the same rule by `tools/differential.py`.
"""
import ast
import dataclasses
import logging
import pathlib
import re
from collections.abc import Iterator

import pytest
from conftest import DIALECTS, FIXTURES, SAMPLES

from sqlalign import identifiercase
from sqlalign.config import Width
from sqlalign.formatter import format_sql
from sqlalign.style import ALL_ALIGN_TARGETS, PRESETS, Style, preset_style

logging.getLogger("sqlglot").setLevel(logging.ERROR)    # its parser fallbacks are expected here

TESTS = pathlib.Path(__file__).resolve().parent
ALL_DIALECTS = ("databricks", "postgres", "redshift", "snowflake", "tsql")

# ---- every setting, every value ---------------------------------------------------------

# Every value a setting can take, one list per field of `Style`. A test below fails when a
# field is missing, so a new setting cannot be added without being held to the rule.
SETTING_VALUES: dict[str, list] = {
    "width": [Width(40), Width(200), Width(0)],
    "align": [True, False],
    "align_targets": [frozenset(), ALL_ALIGN_TARGETS,
                      *(frozenset({name}) for name in sorted(ALL_ALIGN_TARGETS))],
    "align_max_gap": [None, 0, 3, 12],
    "if_layout": ["fit", "expanded"],
    "explain_placement": ["own_line", "inline"],
    "body_query_placement": ["stepped", "inline"],
    "blank_after_with": ["keep", "drop", "add"],
    "format_dollar_bodies": [True, False],
    "format_script_bodies": [False, True],
    "comma_position": ["leading", "trailing"],
    "boolean_operator_position": ["leading", "trailing"],
    "operator_position": ["leading", "trailing"],
    "column_list_layout": ["fit", "expanded"],
    "case_layout": ["fit", "expanded"],
    "in_list_layout": ["fit", "expanded"],
    "between_layout": ["fit", "expanded"],
    "boolean_layout": ["fit", "expanded"],
    "keep_line_breaks": [False, True],
    "on_placement": ["inline", "own_line"],
    "then_placement": ["inline", "own_line"],
    "layout_style": ["hanging", "block"],
    "select_placement": ["inline", "own_line"],
    "clause_keyword_align": ["left", "river"],
    "river_gutter": [2, 6, 10],
    "select_indent": [1, 2, 4],
    "indent_width": [1, 2, 4, 8],
    "indent_style": ["spaces", "tabs"],
    "body_blank_lines": [0, 1, 2],
    "body_indent": [None, 0, 2, 4],
    "protect_templating": [True, False],
    "keyword_case": ["upper", "lower", "preserve", "capitalize"],
    "function_case": ["keyword", "upper", "lower", "preserve", "capitalize"],
    "type_case": ["keyword", "upper", "lower", "preserve", "capitalize"],
    "identifier_case": ["preserve", "upper", "lower"],
    "literal_case": ["follow", "preserve", "upper", "lower"],
    "extra_keywords": [(), ("delta", "parquet", "c", "total")],
    "extra_functions": [(), ("my_fn", "f")],
    "line_ending": ["auto", "lf", "crlf"],
    "blank_lines_between_statements": [None, 0, 2],
    "strip_trailing_whitespace": [True, False],
    "final_newline": ["keep", "ensure"],
    "max_blank_lines": [None, 0, 1, 3],
    "keep_blank_lines_in_statement": [False, True],
    "tsql_body_blank_lines": [None, 0, 1, 3],
    "body_tabs": ["spaces", "keep"],
    "align_within_width": [True, False],
    "leading_comma_space": [True, False],
    "blank_lines_between_clauses": [0, 1, 2],
    "semicolon_placement": ["inline", "own_line"],
    "other_off_markers": [False, True],
}

def _label(name: str, value) -> str:
    shown = (value.width if isinstance(value, Width)
             else sorted(value) if isinstance(value, frozenset) else value)
    return f"{name}={shown}"


SETTING_STYLES: dict[str, Style] = {
    _label(name, value): Style(**{name: value})
    for name, values in SETTING_VALUES.items() for value in values}
PRESET_STYLES: dict[str, Style] = {f"preset={name}": preset_style(name) for name in PRESETS}
STYLES: dict[str, Style] = {**PRESET_STYLES, **SETTING_STYLES}

# Every setting at once at its least default value, and its mirror: the combinations a
# single-setting style cannot reach.
EVERYTHING = Style(
    width=Width(60), align=False, comma_position="trailing",
    boolean_operator_position="trailing", on_placement="own_line", then_placement="own_line",
    select_placement="own_line", select_indent=4, clause_keyword_align="river",
    body_blank_lines=0, body_indent=4, keyword_case="lower", function_case="upper",
    type_case="preserve", blank_lines_between_statements=2, line_ending="crlf",
    strip_trailing_whitespace=True, final_newline="ensure", max_blank_lines=3,
    keep_blank_lines_in_statement=True, tsql_body_blank_lines=1, body_tabs="keep",
    align_within_width=False, leading_comma_space=False, blank_lines_between_clauses=1,
    semicolon_placement="own_line", other_off_markers=True)
EVERYTHING_ALIGNED = dataclasses.replace(
    EVERYTHING, align=True, width=Width(200), align_targets=ALL_ALIGN_TARGETS)
COMBINED = {"everything": EVERYTHING,
            "everything, aligned": EVERYTHING_ALIGNED,
            "everything, aligned, names folded":
                dataclasses.replace(EVERYTHING_ALIGNED, identifier_case="lower"),
            "everything, aligned, names upper":
                dataclasses.replace(EVERYTHING_ALIGNED, identifier_case="upper"),
            "everything, aligned, gap 2, inline EXPLAIN, CTE blank added, IF expanded":
                dataclasses.replace(EVERYTHING_ALIGNED, align_max_gap=2,
                                    explain_placement="inline", blank_after_with="add",
                                    if_layout="expanded"),
            "everything, aligned, gap 0, CTE blank dropped, tab-indented": dataclasses.replace(
                EVERYTHING_ALIGNED, align_max_gap=0, blank_after_with="drop",
                indent_style="tabs", indent_width=4),
            "everything, tab-indented": dataclasses.replace(
                EVERYTHING, indent_style="tabs", indent_width=4, align=True, width=Width(80)),
            "everything, tab-indented, all targets": dataclasses.replace(
                EVERYTHING_ALIGNED, indent_style="tabs", indent_width=4, width=Width(120))}


def test_every_setting_is_covered():
    fields = {f.name for f in dataclasses.fields(Style)}
    assert fields == set(SETTING_VALUES), fields ^ set(SETTING_VALUES)


def test_the_removed_settings_are_not_among_them():
    for removed in ("neq_style", "table_alias_style", "decimal_style"):
        assert removed not in SETTING_VALUES
        with pytest.raises(TypeError):
            Style(**{removed: "preserve"})


# ---- the lexer ----------------------------------------------------------------------------

_BLOCK = re.compile(r"/\*.*?(\*/|\Z)", re.S)
_LINE = re.compile(r"--[^\n]*")
_SLASH_LINE = re.compile(r"//[^\n]*")
_STRING = re.compile(r"([A-Za-z]{0,2}&?)'((?:[^']|'')*)('|\Z)")
_E_STRING = re.compile(r"([eE])'((?:[^'\\]|\\.|'')*)('|\Z)", re.S)
_QUOTED = re.compile(r'"(?:[^"]|"")*("|\Z)|`[^`]*(`|\Z)')
_BRACKETED = re.compile(r"\[[^\]]*(\]|\Z)")
_DOLLAR = re.compile(r"\$([A-Za-z_][A-Za-z_0-9]*)?\$")
_NUMBER = re.compile(r"(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?[A-Za-z_0-9]*")
_WORD = re.compile(r"[^\W\d][\w$#@]*|[@#][\w$#@]*")
_SPACE = re.compile(r"\s+")
# An operator of more than one character is one token: `::` split into `: :` is a
# different program, so the lexer must not read the two spellings alike.
_OPERATOR = re.compile(r"<=>|->>|#>>|::|<>|!=|>=|<=|\|\||->|#>|=>|:=")


def lex(text: str, dialect: str) -> tuple[list[str], list[str]]:
    """`(tokens, comments)` of `text`: the words and marks in order (a word's case folded,
    a quoted name, a string and a `$$` body's delimiter exactly as written, a `$$` body
    read in turn) and the comments in order, each as written without the blanks that end
    its row (end-of-line whitespace is layout: #339 removes it elsewhere, and it is
    removed from a line comment too). A comma or `AND`/`OR` may stand on the other side of
    a line comment than it was written, when `comma_position` or
    `boolean_operator_position` puts it there: tokens and comments are separate lists, so
    the comment keeps its bytes and its item. Written to be total: a quote that never
    closes runs to the end."""
    tokens: list[str] = []
    comments: list[str] = []
    slash = dialect in ("snowflake", "databricks")
    i, n = 0, len(text)
    while i < n:
        if (m := _SPACE.match(text, i)):
            i = m.end()
        elif text.startswith("--", i):
            m = _LINE.match(text, i)
            comments.append(m.group().rstrip())
            i = m.end()
        elif text.startswith("/*", i):
            m = _BLOCK.match(text, i)
            comments.append(m.group())
            i = m.end()
        elif slash and text.startswith("//", i):
            m = _SLASH_LINE.match(text, i)
            comments.append(m.group().rstrip())
            i = m.end()
        elif (m := _DOLLAR.match(text, i)) and (close := text.find(m.group(), m.end())) != -1:
            inner_tokens, inner_comments = lex(text[m.end():close], dialect)
            tokens += [m.group(), *inner_tokens, m.group()]
            comments += inner_comments
            i = close + len(m.group())
        elif (m := _E_STRING.match(text, i)) or (m := _STRING.match(text, i)):
            # A prefix (`n`, `E`, `U&`) is a letter: its case is `keyword_case`'s.
            tokens.append(m.group(1).upper() + "'" + m.group(2) + m.group(3))
            i = m.end()
        elif (m := _QUOTED.match(text, i)) or (m := _OPERATOR.match(text, i)) or (
                dialect == "tsql" and (m := _BRACKETED.match(text, i))):
            tokens.append(m.group())
            i = m.end()
        elif (m := _NUMBER.match(text, i)) or (m := _WORD.match(text, i)):
            tokens.append(m.group().casefold())
            i = m.end()
        else:
            tokens.append(text[i])
            i += 1
    return tokens, comments


def test_the_lexer_sees_what_a_rewrite_would_change():
    """A check that cannot fail is no check: each rewrite sqlalign made before 1.8 is a
    different token sequence here, and whitespace and letter case are not."""
    def same(a, b, dialect="postgres"):
        return lex(a, dialect) == lex(b, dialect)

    assert same("select a from t", "SELECT a\nFROM   t")
    assert same("select a,b from t where x<>1", "SELECT a\n     , b\nFROM t\nWHERE x <> 1")
    assert not same("select a from t where x <> 1", "select a from t where x != 1")
    assert not same("select a from t as x", "select a from t x")
    assert not same("select a from t x", "select a from t as x")
    assert not same("select a from t", "select a from t;")
    assert not same("create table t (a numeric)", "create table t (a decimal)")
    assert not same("select Foo from t", "select \"Foo\" from t")
    assert not same("select a from t -- x", "select a from t /* x */")
    assert not same("select a from t --x", "select a from t -- x")
    assert not same("select 'a' from t", "select 'A' from t")
    assert same("select n'a' from t", "select N'a' from t", "tsql")
    assert not same("select 1 from a inner join b", "select 1 from a join b")
    assert not same("select 1 from a left join b", "select 1 from a left outer join b")
    assert not same("create function f() returns int as $$ select 1 $$ language sql",
                    "create function f() returns int as $$ select 1; $$ language sql")
    assert not same("create function f() stable language sql as $$ select 1 $$",
                    "create function f() language sql stable as $$ select 1 $$")


def first_difference(source: str, output: str, dialect: str) -> str | None:
    """What the output's words and marks, or its comments, do differently, or None."""
    (before, before_comments), (after, after_comments) = (
        lex(source, dialect), lex(output, dialect))
    if before != after:
        at = next((k for k, (x, y) in enumerate(zip(before, after, strict=False)) if x != y),
                  min(len(before), len(after)))
        return (f"tokens differ at {at}: {' '.join(before[max(at - 4, 0):at + 4])!r} became "
                f"{' '.join(after[max(at - 4, 0):at + 4])!r}")
    if before_comments != after_comments:
        at = next((k for k, (x, y) in enumerate(zip(before_comments, after_comments, strict=False))
                   if x != y), min(len(before_comments), len(after_comments)))
        return (f"comments differ at {at}: {before_comments[at:at + 1]!r} became "
                f"{after_comments[at:at + 1]!r}")
    return None


def allowed(style: Style, dialect: str) -> bool:
    """Whether the dialect accepts the style: `identifier_case` names a fold, which T-SQL and
    Databricks do not have and each other dialect has one of."""
    return identifiercase.refusal(style.identifier_case, dialect) is None


def check(source: str, dialect: str, styles: dict[str, Style]) -> None:
    for label, style in styles.items():
        if not allowed(style, dialect):
            continue
        output = format_sql(source, dialect, style).text
        found = first_difference(source, output, dialect)
        assert found is None, f"{label}, {dialect}: {found}"


@pytest.mark.parametrize(("dialect", "case"), [
    ("tsql", "lower"), ("tsql", "upper"), ("databricks", "lower"), ("databricks", "upper"),
    ("postgres", "upper"), ("redshift", "upper"), ("snowflake", "lower")])
def test_a_dialect_refuses_an_identifier_case_it_does_not_fold_to(dialect, case):
    with pytest.raises(ValueError, match="identifier_case"):
        format_sql("select a from t", dialect, Style(identifier_case=case))


def test_a_checker_that_is_given_a_rewrite_fails():
    assert first_difference("select a from t", "select a from t;", "postgres")
    assert first_difference("select a from t -- n", "select a from t /* n */", "postgres")
    assert first_difference("select a from t -- n  ", "select a from t -- n", "postgres") is None


# ---- the inputs ---------------------------------------------------------------------------

@pytest.mark.parametrize("sid", SAMPLES)
def test_a_golden_input_keeps_its_words_under_every_setting(sid):
    source = (FIXTURES / "input" / f"{sid}.sql").read_text()
    check(source, DIALECTS.get(sid, "postgres"), {**STYLES, **COMBINED})


@pytest.mark.parametrize("sid", SAMPLES)
def test_a_sample_keeps_its_words_under_every_setting(sid):
    """The samples are the hand-formatted house style, so this is the formatter's own
    output as input: a second pass must not rewrite either."""
    source = (FIXTURES / "expected" / f"{sid}.sql").read_text()
    check(source, DIALECTS.get(sid, "postgres"), {**STYLES, **COMBINED})


@pytest.mark.parametrize("path", sorted((FIXTURES / "docs").glob("*.sql")), ids=lambda p: p.name)
def test_a_docs_example_keeps_its_words_under_every_preset(path):
    check(path.read_text(), "postgres", {**PRESET_STYLES, **COMBINED})


# The field trials and the reviews. Each test file of those carries the SQL it was
# written from as string literals; the dialects tried are the file's own.
_FIELD_FILES = {
    "test_field_audit_tsql.py": ("tsql",),
    "test_field_trial_pg_redshift.py": ("postgres", "redshift"),
    "test_pg_redshift_coverage_1_8.py": ("postgres", "redshift"),
    "test_tsql_coverage_1_8.py": ("tsql",),
    "test_tsql_procedure_bodies.py": ("tsql",),
    "test_tsql_frame_casing.py": ("tsql",),
    "test_review_309.py": ("postgres", "redshift", "tsql"),
    "test_comments_review_1_8.py": ("postgres", "tsql"),
    "test_declines_and_errors_since_1_7.py": ("postgres", "redshift", "tsql"),
    "test_style_defaults_1_8.py": ("postgres", "redshift", "tsql"),
    "test_procedure_headers.py": ("postgres", "redshift"),
    "test_plpgsql_bodies.py": ("postgres", "redshift"),
}
_SQL_SHAPE = re.compile(
    r"^\s*(--[^\n]*\n\s*|/\*.*?\*/\s*)*(select|with|insert|update|delete|merge|create|alter|drop|"
    r"truncate|declare|set|begin|if|exec|grant|revoke|copy|unload|explain|call|vacuum|"
    r"analyze|use|print|raise|go|commit|rollback)\b", re.I | re.S)


def _field_inputs() -> Iterator[tuple[str, str, str]]:
    """`(file, dialect, sql)` for each string literal of a field test that is SQL."""
    for name, dialects in _FIELD_FILES.items():
        tree = ast.parse((TESTS / name).read_text())
        found = {node.value for node in ast.walk(tree)
                 if isinstance(node, ast.Constant) and isinstance(node.value, str)
                 and len(node.value) > 12 and _SQL_SHAPE.match(node.value)}
        for sql in sorted(found):
            for dialect in dialects:
                yield name, dialect, sql


FIELD = list(_field_inputs())
# A few styles for each of the thousand statements, the whole matrix for the goldens.
FIELD_STYLES = {**PRESET_STYLES, **COMBINED,
                "keyword_case=lower": SETTING_STYLES["keyword_case=lower"],
                "identifier_case=lower": SETTING_STYLES["identifier_case=lower"],
                "identifier_case=upper": SETTING_STYLES["identifier_case=upper"],
                "align=False": SETTING_STYLES["align=False"],
                "format_dollar_bodies=False": SETTING_STYLES["format_dollar_bodies=False"],
                "format_script_bodies=True": SETTING_STYLES["format_script_bodies=True"]}


def test_the_field_inputs_are_present():
    assert len(FIELD) > 1000, len(FIELD)


@pytest.mark.parametrize("name", sorted(_FIELD_FILES))
def test_a_field_input_keeps_its_words_under_every_preset(name):
    failures = []
    for file, dialect, sql in FIELD:
        if file != name:
            continue
        for label, style in FIELD_STYLES.items():
            if not allowed(style, dialect):
                continue
            found = first_difference(sql, format_sql(sql, dialect, style).text, dialect)
            if found:
                failures.append(f"{label}, {dialect}: {found}\n    {sql[:160]!r}")
                break
    assert not failures, "\n".join(failures[:20]) + f"\n({len(failures)} in all)"


# The kit of keyword values (#349): `ENCODE az64`, `USING delta`, `OUTPUT inserted.id`, `row(...)`
# change letter case and nothing else, under every preset, in the dialect each is written for.
@pytest.mark.parametrize("path", sorted((TESTS / "fixtures" / "lint").glob("*.sql")),
                         ids=lambda p: p.stem)
def test_a_keyword_value_changes_case_and_nothing_else(path):
    check(path.read_text(), path.stem, {**PRESET_STYLES, **COMBINED})


# The corpus: three folders of third-party SQL, each file in every dialect.
CORPUS = TESTS / "corpus"
CORPUS_FILES = sorted(f for folder in ("dbt-expectations", "jaffle-shop", "sqlglot")
                      for f in (CORPUS / folder).rglob("*.sql"))


@pytest.mark.parametrize("path", CORPUS_FILES, ids=lambda p: f"{p.parent.name}/{p.name}")
def test_a_corpus_file_keeps_its_words_under_every_preset(path):
    source = path.read_text(errors="replace")
    for dialect in ALL_DIALECTS:
        check(source, dialect, {**PRESET_STYLES, **COMBINED})


# Every value of every setting over the corpus, one statement at a time would be slow; a
# file per dialect is enough because a setting moves layout, and layout is what is varied.
@pytest.mark.parametrize("path", CORPUS_FILES[::5], ids=lambda p: f"{p.parent.name}/{p.name}")
def test_a_corpus_file_keeps_its_words_under_every_setting_value(path):
    source = path.read_text(errors="replace")
    for dialect in ("postgres", "tsql"):
        check(source, dialect, SETTING_STYLES)


# ---- the lexer itself -----------------------------------------------------------

@pytest.mark.parametrize("operator", ["::", "<>", "!=", ">=", "<=", "||", "->", "->>", "#>",
                                      "=>", ":="])
def test_the_lexer_keeps_a_multi_character_operator_whole(operator):
    assert lex(f"a {operator} b", "postgres")[0] == ["a", operator, "b"]
    assert lex(f"a {operator[0]} {operator[1:]} b", "postgres")[0] != lex(
        f"a {operator} b", "postgres")[0]


def test_a_split_operator_is_a_difference():
    assert first_difference("select a::int from t", "select a: :int from t", "postgres")
    assert first_difference("select a <> b from t", "select a < > b from t", "postgres")


# ---- what moves around a line comment (owner decision, #333 review) --------------

@pytest.mark.parametrize(("sql", "expected"), [
    ("select a, --first\n b from t;", "SELECT a --first\n     , b\nFROM t;"),
    ("select a from t where x = 1 and --c\n y = 2;",
     "SELECT a\nFROM t\nWHERE x = 1 --c\n  AND y = 2;"),
    ("select a --first   \t\n, b from t;", "SELECT a --first\n     , b\nFROM t;"),
])
def test_a_separator_may_cross_a_line_comment_and_its_trailing_blanks_go(sql, expected):
    """A comma or `AND`/`OR` may stand on the other side of a line comment when
    `comma_position` or `boolean_operator_position` puts it there; the comment keeps its
    bytes and stays with its item. Blanks at the end of a line comment are end-of-line
    whitespace and are removed. Nothing else about a comment changes."""
    out = format_sql(sql, "postgres").text
    assert out == expected
    assert first_difference(sql, out, "postgres") is None
