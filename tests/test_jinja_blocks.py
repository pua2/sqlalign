"""Jinja block tags inside a statement (#337).

`{% if %}`, `{% for %}`, `{% set %}` and `{# #}` used to be masked as names, so a
statement holding one did not parse and passed through unformatted. They are masked
as comments now: the layout places them as it places a comment, and
`templating.blocks_change` checks that none moved past SQL it is not free to move
past, over every rendering the tags allow.
"""
from dataclasses import replace

import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, Style, preset_style
from sqlalign.templating import block_kind, mask, unmask

INCREMENTAL = (
    "select a, b\nfrom {{ ref('orders') }}\n{% if is_incremental() %}\n"
    "where updated_at > (select max(updated_at) from {{ this }})\n{% endif %}\n")

FOR_LIST = ("select a, {% for col in cols %} {{ col }}{% if not loop.last %},{% endif %} "
            "{% endfor %} from t")

# input, formatted
SHAPES = {
    "incremental_where": (
        INCREMENTAL,
        "SELECT a\n     , b\nFROM {{ ref('orders') }}\n{% if is_incremental() %}\n"
        "WHERE updated_at > (SELECT MAX(updated_at) FROM {{ this }})\n{% endif %}\n"),
    "for_in_the_select_list": (
        FOR_LIST,
        "SELECT a\n     , {% for col in cols %} {{ col }}{% if not loop.last %},{% endif %} "
        "{% endfor %}\nFROM t"),
    "inline_set_before_the_statement": (
        "{% set cols = ['a', 'b'] %} select a from t",
        "{% set cols = ['a', 'b'] %} SELECT a\nFROM t"),
    "inline_comment_after_a_clause": (
        "select a from t where b = 1 {# note #}",
        "SELECT a\nFROM t\nWHERE b = 1 {# note #}"),
    "comment_on_its_own_row_after_the_last_clause": (
        "select a from t\n{# note #}\n",
        "SELECT a\nFROM t\n{# note #}\n"),
    "if_else_predicates_keep_the_clause_indent": (
        "select a from t where c = 1\n{% if x %}\n and d = 2\n{% else %}\n and e = 3\n"
        "{% endif %}\n",
        "SELECT a\nFROM t\nWHERE c = 1\n  {% if x %}\n  AND d = 2\n  {% else %}\n"
        "  AND e = 3\n  {% endif %}\n"),
    "inline_if_in_a_predicate": (
        "select a from t where c = 1 {% if x %} and d = 2 {% endif %};",
        "SELECT a\nFROM t\nWHERE c = 1 {% if x %}\n  AND d = 2 {% endif %};"),
    "a_join_in_an_if": (
        "select a from t\n{% if x %}\njoin u on t.i = u.i\n{% endif %}\nwhere 1 = 1;",
        "SELECT a\nFROM t\n{% if x %}\nJOIN u ON t.i = u.i\n{% endif %}\nWHERE 1 = 1;"),
}


@pytest.mark.parametrize("sql,expected", SHAPES.values(), ids=SHAPES.keys())
def test_a_statement_with_block_tags_is_formatted(sql, expected):
    out = format_sql(sql, "postgres")
    assert out.warnings == [] and out.declines == ()
    assert out.text == expected


@pytest.mark.parametrize("preset", [None, *sorted(PRESETS)])
@pytest.mark.parametrize("case", ["upper", "lower"])
@pytest.mark.parametrize("sql", [sql for sql, _ in SHAPES.values()], ids=SHAPES.keys())
def test_those_are_idempotent_under_every_preset_and_keyword_case(sql, case, preset):
    style = preset_style(preset) if preset else Style()
    style = replace(style, keyword_case=case)
    once = format_sql(sql, "postgres", style)
    assert format_sql(once.text, "postgres", style).text == once.text


@pytest.mark.parametrize("sql", [sql for sql, _ in SHAPES.values()], ids=SHAPES.keys())
def test_the_template_text_is_byte_identical(sql):
    out = format_sql(sql, "postgres").text
    for tag in mask(sql)[1].values():
        assert out.count(tag) == sql.count(tag)


@pytest.mark.parametrize("dialect", ["postgres", "redshift", "snowflake", "tsql", "databricks"])
def test_block_tags_format_in_every_dialect(dialect):
    out = format_sql(INCREMENTAL, dialect)
    assert out.warnings == [] and out.declines == ()
    assert "{% if is_incremental() %}\nWHERE" in out.text.replace("\r", "")
    assert format_sql(out.text, dialect).text == out.text


def test_lower_case_keywords_around_a_block():
    out = format_sql(INCREMENTAL, "postgres", Style(keyword_case="lower"))
    assert out.text.startswith("select a\n     , b\nfrom {{ ref('orders') }}\n{% if")
    assert "\nwhere updated_at > (select max(updated_at) from {{ this }})\n{% endif %}" in out.text


# ---- what still passes through -----------------------------------------------

ALTERNATIVE_CLAUSES = ("select a from t\n{% if x %}\nwhere c = 1\n{% else %}\n"
                       "where d = 2\n{% endif %}\n")
BURIED = "select a, {% if x %} b {% else %} c, d {% endif %} from t;\n"


def test_branches_that_are_whole_clauses_are_each_formatted():
    out = format_sql(ALTERNATIVE_CLAUSES, "postgres")
    assert out.text == ("SELECT a\nFROM t\n{% if x %}\nWHERE c = 1\n{% else %}\n"
                        "WHERE d = 2\n{% endif %}\n")
    assert out.warnings == [] and out.declines == ()
    assert format_sql(out.text, "postgres").text == out.text


def test_every_branch_of_an_elif_chain_is_formatted():
    sql = ("select a\n{% if x %}\nfrom t\n{% elif y %}\nfrom u join v on u.i = v.i\n"
           "{% else %}\nfrom w\n{% endif %}\nwhere 1 = 1\n")
    out = format_sql(sql, "postgres")
    assert out.text == ("SELECT a\n{% if x %}\nFROM t\n{% elif y %}\nFROM u\n"
                        "JOIN v ON u.i = v.i\n{% else %}\nFROM w\n{% endif %}\nWHERE 1 = 1\n")
    assert format_sql(out.text, "postgres").text == out.text


def test_branches_that_cannot_be_laid_out_keep_the_pass_through():
    out = format_sql(BURIED, "postgres")
    assert out.text == BURIED and len(out.declines) == 1


@pytest.mark.parametrize("sql,glued", [
    # renders `ab`: a comment would part them
    ("select a{% if x %}b{% endif %} from t", "a{% if x %}b"),
    ("select a from {{ ref('t') }}{% if x %}_v2{% endif %}", "}}{% if x %}_v2"),
])
def test_a_tag_glued_to_the_text_around_it_stays_a_name(sql, glued):
    opener = next(t for t in mask(sql)[1].values() if t == "{% if x %}")
    assert opener not in [t for p, t in mask(sql)[1].items() if p.startswith(("/*", "--"))]
    out = format_sql(sql, "postgres")
    assert glued in out.text and out.warnings == []


def test_protection_off_still_passes_a_block_through():
    out = format_sql(INCREMENTAL, "postgres", Style(protect_templating=False))
    assert out.text == INCREMENTAL and out.warnings


def test_a_file_mixes_formatted_and_passed_through_statements():
    kept = BURIED
    out = format_sql(kept + "\nselect b from u where 1 = 1 {# c #};\n", "postgres")
    assert out.text.startswith(kept)
    assert out.text.endswith("SELECT b\nFROM u\nWHERE 1 = 1 {# c #};\n")


def test_a_semicolon_in_a_loop_body_is_not_masked_whole():
    sql = "select a, {% for c in cs %} {{ c }}; {% endfor %} from t"
    assert format_sql(sql, "postgres", Style()).text.count("{% for c in cs %}") == 1


def test_crlf_files_format_around_block_tags():
    sql = INCREMENTAL.replace("\n", "\r\n")
    out = format_sql(sql, "postgres")
    assert out.text == SHAPES["incremental_where"][1].replace("\n", "\r\n")


# ---- which tags are masked ------------------------------------------------------

@pytest.mark.parametrize("tag,kind", [
    ("{% if a %}", "if"), ("{%- elif b -%}", "elif"), ("{% else %}", "else"),
    ("{% endif %}", "endif"), ("{% for c in cs %}", "for"), ("{%- endfor -%}", "endfor"),
    ("{% set x = 1 %}", "set"), ("{% set a, b = f() %}", "set"), ("{% do l.append(1) %}", "do"),
    ("{# note #}", "comment"), ("{%+ if a %}", "if"),
    ("{% set x %}", None), ("{% macro m() %}", None), ("{% call f() %}", None),
    ("{% include 'a.sql' %}", None), ("{{ ref('a') }}", None), ("{% set x == 1 %}", None),
])
def test_what_a_block_tag_is(tag, kind):
    assert block_kind(tag) == kind


def test_a_tag_alone_on_its_row_is_a_line_comment_and_an_inline_one_a_block_comment():
    blocks: list[str] = []
    masked, found = mask("select a\n{% if x %}\n, b {% endif %}\nfrom t", blocks=blocks)
    assert [p[:2] for p in blocks] == ["--", "/*"]
    assert all(len(p) == len(found[p]) for p in blocks)
    assert unmask(masked, found) == "select a\n{% if x %}\n, b {% endif %}\nfrom t"


def test_a_standing_tag_between_statements_is_not_a_block_of_the_statement():
    blocks: list[str] = []
    mask("{% set x = 1 %}\nselect a from t;\n", blocks=blocks)
    assert blocks == []


def test_units_mask_a_loop_whole():
    blocks: list[str] = []
    masked, found = mask(FOR_LIST, blocks=blocks, units=True)
    assert blocks == [] and len(found) == 1
    assert next(iter(found.values())).startswith("{% for") and len(masked) == len(FOR_LIST)


# ---- the check that a tag stayed where it was ----------------------------------

def _blocks_change(source: str, laid: str):
    from sqlalign.tokenguard import positions_change

    blocks: list[str] = []
    masked, found = mask(source, blocks=blocks)
    # `laid` is written with the same tags, so it is masked against the same names
    for placeholder, original in found.items():
        laid = laid.replace(original, placeholder, 1)
    return positions_change(masked, laid, frozenset(blocks), "postgres")


def test_a_comma_moved_across_an_if_is_a_change():
    assert _blocks_change("select a {% if x %}, b {% endif %} from t",
                          "select a, {% if x %} b {% endif %} from t")


def test_a_comma_moved_past_a_whole_pair_is_a_change_too():
    assert _blocks_change("select a, {% if x %} b, {% endif %} c from t",
                          "select a {% if x %}, b {% endif %}, c from t")


def test_a_tag_moved_past_the_semicolon_is_a_change():
    assert _blocks_change("select a from t {% endif %};", "select a from t; {% endif %}")


def test_a_set_after_the_expression_that_reads_it_is_a_change():
    assert _blocks_change("select {{ x }} {% set x = 1 %} from t",
                          "select {% set x = 1 %} {{ x }} from t")


def test_tags_in_place_are_not_a_change():
    assert _blocks_change("select a from t {% endif %} where b = 1",
                          "select a   from t {% endif %}   where b = 1") is None
    assert _blocks_change("select a, b from t {% endif %}", "select a from t, b {% endif %}")


def test_many_independent_tags_are_compared_in_place_and_still_format():
    body = " ".join(f"{{% if v{i} %}}, c{i} {{% endif %}}" for i in range(10))
    sql = f"select a {body} from t;"
    out = format_sql(sql, "postgres")
    assert out.warnings == [] and out.declines == ()
    assert out.text.count("{% if") == 10
    assert format_sql(out.text, "postgres").text == out.text


def test_a_loop_may_run_twice():
    sql = "select a {% for c in cs %}, {{ c }}{% endfor %} from t;"
    out = format_sql(sql, "postgres")
    assert out.declines == ()
    assert "{% for c in cs %}" in out.text and "{% endfor %}" in out.text
    assert format_sql(out.text, "postgres").text == out.text


def test_deeply_nested_blocks_cannot_blow_up_the_rendering_check():
    """Each loop squares the renderings it holds; the check must refuse before it
    builds them, not after."""
    import time

    depth = 14
    sql = ("select a " + "".join("{% for c in cs %}{% if x %}, {{ c }}{% endif %}"
                                 for _ in range(depth))
           + "".join("{% endfor %}" for _ in range(depth)) + " from t;")
    start = time.perf_counter()
    out = format_sql(sql, "postgres")
    assert time.perf_counter() - start < 1.0     # fast, whatever it decided
    assert out.text.count("{% for") == depth
    assert format_sql(out.text, "postgres").text == out.text


# ---- review of #355 --------------------------------------------------------------

def _chains(n_chains: int, branches: int) -> str:
    out = ["select a from t\n"]
    names = ["where a = ", "group by a, b", "having a = ", "order by a, b", "limit "]
    for name in names[:n_chains]:
        out.append("{% if c0 %}\n" + f"{name}0\n")
        out += [f"{{% elif c{i} %}}\n{name}{i}\n" for i in range(1, branches)]
        out.append("{% endif %}\n")
    return "".join(out)


@pytest.mark.parametrize("chains,branches", [(4, 8), (5, 5), (2, 2)])
def test_chains_of_whole_clause_branches_cost_a_bounded_search(chains, branches):
    import time

    sql = _chains(chains, branches)
    start = time.perf_counter()
    out = format_sql(sql, "postgres")
    assert time.perf_counter() - start < 1.0
    assert out.text.count("{% elif") == chains * (branches - 1)
    assert format_sql(out.text, "postgres").text == out.text


def test_a_small_chain_pair_is_still_formatted():
    out = format_sql(_chains(2, 2), "postgres")
    assert out.declines == ()
    assert "WHERE a = 1\n{% endif %}" in out.text and "GROUP BY a\n       , b1" in out.text


def test_an_as_moved_across_a_tag_is_a_change():
    assert _blocks_change("select a {% if x %} as {% endif %} b from t",
                          "select a AS {% if x %} {% endif %} b from t")


def test_an_as_the_layout_dropped_is_a_change():
    assert _blocks_change("select a {% if x %} as {% endif %} b from t",
                          "select a {% if x %} {% endif %} b from t")


def test_a_not_equal_respelt_is_a_change():
    assert _blocks_change("select a from t where b != 1 {% if x %} and c = 1 {% endif %}",
                          "select a from t where b <> 1 {% if x %} and c = 1 {% endif %}")


def test_the_token_guard_holds_the_tags_to_their_place():
    """`select` may not slide inside the `if` because comments are not tokens."""
    sql = "select\n{% if x %}\n  a,\n{% endif %}\n  b,\n  c\nfrom t"
    out = format_sql(sql, "postgres")
    assert out.text == sql and len(out.declines) == 1


def test_a_separator_the_layout_would_move_across_a_tag_passes_the_statement_through():
    sql = "select a,\n{% if x %}\n b,\n{% endif %}\n c from t"
    out = format_sql(sql, "postgres")
    assert out.text == sql and out.declines[0].reason == "a template tag moved past SQL"


def test_the_trailing_comma_style_formats_the_same_list():
    sql = "select a,\n{% if x %}\n b,\n{% endif %}\n c from t"
    out = format_sql(sql, "postgres", replace(Style(), comma_position="trailing"))
    assert out.declines == ()
    assert out.text == ("SELECT a,\n       {% if x %}\n       b,\n       {% endif %}\n"
                        "       c\nFROM t")


def test_a_comma_inside_the_tag_stays_there():
    out = format_sql("select a\n{% if x %}\n , b\n{% endif %}\n , c from t", "postgres")
    assert out.text == "SELECT a\n     {% if x %}\n     , b\n     {% endif %}\n     , c\nFROM t"


@pytest.mark.parametrize("case", ["upper", "lower"])
@pytest.mark.parametrize("sql", [
    "select a from t where a = 1 -- note {% if x %} and b\n",
    "select a from t where a = 1\n-- note {{ x }} and b\n  and c = 1;",
    "select a from t where a = 1 {% if x %} -- note and b\n and c = 1 {% endif %}\n",
    "select a from t\n{% if x %}\nwhere a = 1 /* note and b */\n{% endif %}\n",
])
def test_comment_text_is_byte_for_byte(sql, case):
    out = format_sql(sql, "postgres", Style(keyword_case=case)).text
    for comment in ("-- note {% if x %} and b", "-- note {{ x }} and b", "-- note and b",
                    "/* note and b */"):
        assert (comment in out) == (comment in sql)


def test_a_closer_stands_at_the_indent_of_its_opener():
    out = format_sql("select a from t where a = 1\n{% if x %}\n  and b = 1\n{% endif %}\n",
                     "postgres")
    assert out.text.endswith("WHERE a = 1\n  {% if x %}\n  AND b = 1\n  {% endif %}\n")


def test_a_loop_carried_whole_moves_with_its_clause():
    sql = ("select a,\n    {% for c in cols %}\n      {{ c }}{% if not loop.last %},{% endif %}\n"
           "    {% endfor %}\nfrom t\n")
    out = format_sql(sql, "postgres")
    assert out.text == ("SELECT a\n     , {% for c in cols %}\n         {{ c }}"
                        "{% if not loop.last %},{% endif %}\n       {% endfor %}\nFROM t\n")
    assert format_sql(out.text, "postgres").text == out.text


def test_shifting_a_loop_leaves_tags_and_strings_alone():
    from sqlalign.templating import shifted

    body = "{% for c in cs %}\n  '{{ c }}\n  x',\n  {{ f(\n  1) }}\n{% endfor %}"
    assert shifted(body, 3) == ("{% for c in cs %}\n     '{{ c }}\n  x',\n     {{ f(\n  1) }}\n"
                                "   {% endfor %}")
    assert shifted(body, -9) == "{% for c in cs %}\n'{{ c }}\n  x',\n{{ f(\n  1) }}\n{% endfor %}"


def test_a_tag_does_not_widen_an_alignment_column():
    out = format_sql("select a from t where a = 1 {% if x %} and {% endif %} b = 1", "postgres")
    assert out.text == "SELECT a\nFROM t\nWHERE a  = 1 {% if x %}\n  AND {% endif %} b = 1"


# ---- review of #355, second round -------------------------------------------------

@pytest.mark.parametrize("case", ["upper", "lower"])
@pytest.mark.parametrize("sql", [
    "select a, -- note\n{%- if x %} b, {% endif %} c, d from t",
    "select a -- note\n{%- if x %} and b{% endif %}\nfrom t where a = 1",
    "select a -- note\n{{- x }} from t",
    "select a -- note   \n\n {#- c #} \nfrom t",
    "select a // note\n{%- if x %} b {% endif %} from t",
])
@pytest.mark.parametrize("preset", [None, "trailing", "dbt"])
def test_a_tag_that_strips_whitespace_after_a_line_comment_keeps_the_statement(sql, case, preset):
    """Rendered, the strip pulls the next line into the comment; where the layout
    breaks the lines decides how much it swallows."""
    style = replace(preset_style(preset) if preset else Style(), keyword_case=case)
    dialect = "snowflake" if "//" in sql else "postgres"
    out = format_sql(sql, dialect, style)
    assert out.text == sql and len(out.declines) == 1


def test_a_stripping_tag_elsewhere_is_laid_out():
    out = format_sql("select a from t where a = 1\n{%- if x %}\n and b = 1\n{% endif %}\n",
                     "postgres")
    assert out.declines == () and "AND b = 1" in out.text


def _pairs(n: int) -> str:
    return "select a from t where a = 1 " + "".join(f"{{% if x{i} %}}{{% endif %}} "
                                                     for i in range(n))


def _chains200() -> str:
    one = ("{% if c0 %}\nwhere a = 0\n" + "".join(f"{{% elif c{i} %}}\nwhere a = {i}\n"
                                                    for i in range(1, 200)) + "{% endif %}\n")
    return "select a from t\n" + one + one


@pytest.mark.parametrize("sql", [_pairs(500), _pairs(1000), _chains200()],
                         ids=["500_pairs", "1000_pairs", "two_200_branch_chains"])
def test_a_statement_with_very_many_tags_is_left_as_written_quickly(sql):
    import time

    start = time.perf_counter()
    out = format_sql(sql, "postgres")
    assert time.perf_counter() - start < 1.0
    assert out.text == sql and len(out.declines) == 1


def test_a_statement_at_the_tag_cap_is_still_laid_out():
    import time

    from sqlalign.templating import MAX_BLOCK_TAGS

    start = time.perf_counter()
    out = format_sql(_pairs(MAX_BLOCK_TAGS // 2), "postgres")
    assert time.perf_counter() - start < 1.0
    assert out.declines == () and out.text.startswith("SELECT a\nFROM t\nWHERE a = 1 {% if x0 %}")
    assert len(format_sql(_pairs(MAX_BLOCK_TAGS // 2 + 1), "postgres").declines) == 1


def test_many_comments_in_plain_sql_are_placed_in_linear_time():
    import time

    sql = "select a from t where a = 1 " + "".join(f"/* c{i} */ " for i in range(500))
    start = time.perf_counter()
    format_sql(sql, "postgres")
    assert time.perf_counter() - start < 1.0
