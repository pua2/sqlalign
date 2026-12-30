"""Jinja / dbt template protection.

A dbt model is not valid SQL, so before this sqlalign declined the whole file.
Template expressions are masked with SAME-WIDTH placeholders, the normal engine
formats the result, and the originals are restored — so alignment columns are
computed against the real text width and survive restoration.
"""
import pytest
import sqlglot
from conftest import DIALECTS, SAMPLES, load_pair

from sqlalign.formatter import ast_equal, format_sql
from sqlalign.style import PRESETS, Style, preset_style
from sqlalign.templating import is_header, mask, unmask

DBT = ("select o.id, o.total, c.email from {{ ref('orders') }} o "
       "join {{ ref('customers') }} c on c.id = o.customer_id "
       "where o.status = 'complete';")

OFF = Style(protect_templating=False)


# ---- the mask itself -------------------------------------------------------

def test_mask_preserves_width_exactly():
    """The whole design: a placeholder that is not the same width would shift
    every column computed from it the moment the original is restored."""
    masked, repl = mask(DBT)
    assert len(masked) == len(DBT)
    for placeholder, original in repl.items():
        assert len(placeholder) == len(original)


def test_mask_round_trips():
    masked, repl = mask(DBT)
    assert unmask(masked, repl) == DBT


def test_masked_text_is_parseable_sql():
    masked, _ = mask(DBT)
    assert sqlglot.parse_one(masked, read="postgres") is not None


def test_placeholders_are_distinct():
    """Two expressions must get two placeholders: `repl` is keyed BY placeholder,
    so one shared placeholder would silently collapse them into a single entry
    and restore the wrong original."""
    _masked, repl = mask("select {{ a_long_one }}, {{ b_long_one }} from t;")
    assert sorted(repl.values()) == ["{{ a_long_one }}", "{{ b_long_one }}"]


@pytest.mark.parametrize("snippet", [
    "{{ ref('orders') }}", "{% if enabled %}", "{# a comment here #}",
])
def test_every_default_pattern_is_recognised(snippet):
    assert mask(f"select 1 from {snippet};")[1]


def test_a_short_expression_gets_a_placeholder_of_its_own_width():
    masked, repl = mask("select {{x}} from t;")
    assert masked == "select " + next(iter(repl)) + " from t;"
    assert len(next(iter(repl))) == len("{{x}}")
    assert unmask(masked, repl) == "select {{x}} from t;"


def test_an_expression_no_placeholder_fits_is_refused_or_reported():
    """Two characters leave 36 placeholders. The 37th `@a` cannot be masked: it
    raises, or with a list to fill it is left in the text and its offset is given."""
    sql = "select " + " + ".join(["@a"] * 40) + " from t;"
    with pytest.raises(ValueError):
        mask(sql)
    opaque: list[int] = []
    masked, repl = mask(sql, opaque=opaque)
    assert len(repl) == 36 and len(opaque) == 4
    assert all(masked[at:at + 2] == "@a" for at in opaque)
    assert unmask(masked, repl) == sql


# ---- formatting a templated model ------------------------------------------

def test_dbt_model_formats():
    out = format_sql(DBT, "postgres").text
    assert "SELECT o.id\n     , o.total\n     , c.email\n" in out
    assert "{{ ref('orders') }}" in out
    assert "{{ ref('customers') }}" in out


def test_alignment_uses_the_real_template_width():
    """The aliases must line up against the width of the Jinja as written, not
    against the placeholder."""
    out = format_sql(DBT, "postgres").text
    from_line = next(ln for ln in out.split("\n") if ln.startswith("FROM"))
    join_line = next(ln for ln in out.split("\n") if ln.startswith("JOIN"))
    assert from_line.index(" o") == join_line.index(" c")
    assert from_line.rstrip().endswith("o")


def test_no_warnings_on_a_templated_model():
    assert format_sql(DBT, "postgres").warnings == []


def test_templated_model_is_idempotent():
    once = format_sql(DBT, "postgres").text
    assert format_sql(once, "postgres").text == once


def test_semantics_preserved_under_the_mask():
    """Raw templated SQL does not parse, so equality is checked on the masked
    forms — which is sound because masking is a bijection over identical
    character positions."""
    masked_in, _repl = mask(DBT)
    masked_out, _ = mask(format_sql(DBT, "postgres").text)
    assert ast_equal(masked_in, masked_out, "postgres")


def test_jinja_statement_blocks_survive():
    sql = "select a from t where {% if enabled %} x = 1 {% endif %};"
    out = format_sql(sql, "postgres").text
    assert "{% if enabled %}" in out and "{% endif %}" in out


def test_template_inside_a_string_literal_is_returned_verbatim():
    sql = "select '{{ not_a_ref }}' as label from t;"
    out = format_sql(sql, "postgres").text
    assert "'{{ not_a_ref }}'" in out


def test_multi_statement_templated_file():
    sql = DBT + "\n\nselect x from {{ ref('other_table') }} t2;"
    out = format_sql(sql, "postgres").text
    assert out.count("{{") == 3
    assert format_sql(out, "postgres").text == out


# ---- the switch ------------------------------------------------------------

def test_protection_can_be_turned_off():
    """Off restores the old behaviour: templated SQL does not parse, so the
    statement passes through byte-identical with a warning."""
    result = format_sql(DBT, "postgres", OFF)
    assert result.text == DBT
    assert result.warnings


def test_a_short_template_formats():
    assert format_sql("select {{x}} from t;", "postgres").text == "SELECT {{x}}\nFROM t;"


def test_an_unmaskable_template_costs_its_statement_not_the_file():
    bad = "select " + " + ".join(["@a"] * 40) + " from t;"
    result = format_sql(bad + "\nselect b from u;\n", "postgres")
    assert result.text == bad + "\nSELECT b\nFROM u;\n"
    assert len(result.declines) == 1
    assert result.declines[0].reason == "templating not maskable"
    assert [w.startswith("line 1: templating not maskable") for w in result.warnings] == [True]


def test_untemplated_sql_is_untouched_by_the_feature():
    """Protection must be a no-op when there is nothing to protect."""
    sql = "select a, b from t;"
    assert format_sql(sql, "postgres").text == format_sql(sql, "postgres", OFF).text


def test_default_is_on():
    assert Style().protect_templating is True


# ---- the goldens are unaffected -------------------------------------------

def test_goldens_contain_no_templating():
    """Guard: if a fixture ever gains a `{{`, the masking path would silently
    start running for it and this test should be revisited deliberately."""
    for sid in SAMPLES:
        assert not mask(load_pair(sid)[1], DIALECTS.get(sid, "postgres"))[1], sid


# ---- {name} placeholders ----------------------------------------------------

def test_a_placeholder_in_an_expression_is_masked_and_restored():
    out = format_sql("select val from test_table where id > {min_id} + 1;", "postgres")
    assert out.text == "SELECT val\nFROM test_table\nWHERE id > {min_id} + 1;"
    assert out.warnings == []


def test_a_placeholder_in_a_table_position_is_masked_and_restored():
    out = format_sql("SELECT MAX(id) AS min_id FROM {table}", "postgres")
    assert out.text == "SELECT MAX(id) AS min_id\nFROM {table}"
    assert out.warnings == []


def test_a_placeholder_joined_to_a_name_is_restored():
    sql = "select a from {schema}.tmp_{name} t;"
    out = format_sql(sql, "postgres").text
    assert "FROM {schema}.tmp_{name} t" in out
    assert format_sql(out, "postgres").text == out


def test_placeholder_width_keeps_the_alignment_columns():
    out = format_sql("select a from {table} t join {other_table} u on t.id = u.id;",
                     "postgres").text
    from_line = next(ln for ln in out.split("\n") if ln.startswith("FROM"))
    join_line = next(ln for ln in out.split("\n") if ln.startswith("JOIN"))
    assert from_line.index(" t") == join_line.index(" u")


def test_a_template_inside_a_string_is_left_alone_even_when_short():
    sql = "select val from t where id > {{ params.min_id }} and d = '{{ ds }}' and e = '{x}';"
    out = format_sql(sql, "postgres")
    assert out.warnings == []
    assert "'{{ ds }}'" in out.text and "'{x}'" in out.text and "{{ params.min_id }}" in out.text


def test_a_template_in_a_comment_is_left_alone():
    sql = "-- it's {{ ds }}\nselect a from t; /* {x} don't */\nselect b from u;"
    out = format_sql(sql, "postgres")
    assert out.warnings == []
    assert out.text.count("{{ ds }}") == 1 and "/* {x} don't */" in out.text


def test_braces_that_are_not_a_name_are_not_masked():
    assert mask("select '{}' from t where a = {} or b = {a b}")[1] == {}


# ---- sqlmesh macros ----------------------------------------------------------

def test_a_macro_table_is_masked_and_restored():
    out = format_sql("select a from @this_model where a < 0;", "redshift")
    assert out.text == "SELECT a\nFROM @this_model\nWHERE a < 0;"
    assert out.warnings == []


def test_macro_variables_are_masked_and_restored():
    out = format_sql("select a from t where u >= @start_date and u < @end_date;", "redshift")
    assert out.text == "SELECT a\nFROM t\nWHERE u >= @start_date\n  AND u  < @end_date;"


def test_a_macro_call_with_arguments_is_one_unit():
    sql = "select @IF(@x > 1, 'a, b', c) as v, @{schema}_id as w from @{schema}.tbl;"
    out = format_sql(sql, "postgres")
    assert out.warnings == []
    assert "@IF(@x > 1, 'a, b', c) AS v" in out.text
    assert "@{schema}_id" in out.text and "FROM @{schema}.tbl;" in out.text


def test_a_macro_file_is_idempotent():
    sql = "select a, @col as b from @this_model t where u >= @start_date;"
    once = format_sql(sql, "redshift").text
    assert format_sql(once, "redshift").text == once


@pytest.mark.parametrize("sql", [
    "select a @@ b from t;",           # text search, not a macro
    "select a @> b, @ c from t;",      # operators
    "select 'x@y.z' from t;",
    "select * from t where a<@b;",             # contained-by, glued to its operand
    "select * from t where a <@b;",
    "select * from t where tags <@array['x'];",
    "select * from t where a>=@b;",
])
def test_an_at_sign_that_is_not_a_macro_is_not_masked(sql):
    assert mask(sql)[1] == {}


@pytest.mark.parametrize("dialect", ["tsql", "snowflake"])
def test_at_names_are_not_macros_where_they_mean_something_else(dialect):
    """A T-SQL variable and a Snowflake stage are what `@x` is there."""
    assert mask("select @x from @stage;", dialect)[1] == {}


def test_a_model_header_is_carried_through_and_the_query_formats():
    sql = ("MODEL (\n  name a.b,\n  kind FULL,\n  cron '@daily'\n);\n\n"
           "select a from @this_model where u >= @start_date;\n")
    out = format_sql(sql, "redshift")
    assert out.text == ("MODEL (\n  name a.b,\n  kind FULL,\n  cron '@daily'\n);\n\n"
                        "SELECT a\nFROM @this_model\nWHERE u >= @start_date;\n")
    assert out.warnings == [] and out.declines == ()
    assert out.outcomes.count("verbatim") == 1


def test_an_audit_header_is_carried_through():
    sql = "AUDIT (name not_null_a);\nselect * from @this_model where a is null;\n"
    out = format_sql(sql, "redshift")
    assert out.text.startswith("AUDIT (name not_null_a);\n")
    assert out.warnings == []


@pytest.mark.parametrize("statement,header", [
    ("MODEL (name a.b);", True),
    ("model(name a.b)", True),
    ("MODEL (name a.b); -- the header", True),
    ("MODEL (name 'a)b', kind FULL);", True),
    ("MODEL (name a.b) select 1;", False),
    ("MODEL (name a.b", False),
    ("MODELS (a)", False),
    ("select 1;", False),
])
def test_what_counts_as_a_header(statement, header):
    assert is_header(statement) is header


def test_contained_by_is_not_read_as_a_macro():
    out = format_sql("select * from t where a<@b;", "postgres")
    assert out.warnings == [] and "<@" in out.text and "ABS" not in out.text.upper()


def test_a_template_glued_to_an_operator_is_checked_without_the_masks(monkeypatch):
    """The safety check compares masked forms, so a macro detector that masks the
    `@b` of `a<@b` is invisible to it: the output `a < @b` is another operator.
    The edges check reads the restored templates and declines by name."""
    import re

    from sqlalign import templating

    def greedy(text, start):
        return re.compile(r"@\w+").match(text, start).end()

    monkeypatch.setattr(templating, "_macro_end", greedy)
    sql = "select * from t where a<@b;\nselect c from u;\n"
    out = format_sql(sql, "postgres")
    assert out.text == "select * from t where a<@b;\nSELECT c\nFROM u;\n"
    assert [d.reason for d in out.declines] == ["a template sits inside an operator"]
    assert out.warnings[0].startswith("line 1: a template sits inside an operator")


def test_a_template_spaced_from_its_operator_is_not_declined():
    out = format_sql("select * from t where a >= @b and c={{ var('x') }};", "postgres")
    assert out.declines == ()
    assert "a >= @b" in out.text


# ---- a quote inside a Jinja expression ---------------------------------------

def test_a_jinja_expression_with_quotes_inside_a_literal_is_masked():
    sql = "select a from t where d = '{{ var('start') }}' and e = 1;"
    out = format_sql(sql, "postgres")
    assert out.warnings == []
    assert "'{{ var('start') }}'" in out.text and "AND e = 1" in out.text


def test_an_apostrophe_in_a_quoted_name_does_not_hide_a_template():
    sql = 'select "don\'t" from {{ ref(\'orders\') }} where a = 1;'
    out = format_sql(sql, "postgres")
    assert out.warnings == []
    assert "FROM {{ ref('orders') }}" in out.text


# ---- line numbers count the lines of a template ---------------------------------

def test_lines_after_a_multi_line_template_are_the_real_ones():
    sql = "{% set x = [\n'a',\n'b'\n] %}\nselect a from t;\nselect from where;\n"
    out = format_sql(sql, "postgres")
    assert [w.split(":")[0] for w in out.warnings] == ["line 6"]


def test_a_parse_error_inside_a_statement_after_a_multi_line_template():
    sql = "select a from t where b in ({{ ref(\n'x'\n) }},\n  c\nfrom where;\n"
    out = format_sql(sql, "postgres")
    assert [w.split(":")[0] for w in out.warnings] == ["line 5"]


# ---- the tsql hint -----------------------------------------------------------------

@pytest.mark.parametrize("sql", [
    "select arr [i] from t where from;",
    "select arr[i] from t where from;",
    "select a from t where from and b = '[abc]';",
    "select a from t where from -- [abc]",
    "select (a)[1], b[1][2] from t where from;",
])
def test_the_tsql_hint_is_not_given_for_subscripts_or_strings(sql):
    assert not any("tsql" in w for w in format_sql(sql, "postgres").warnings)


@pytest.mark.parametrize("sql", [
    "select [a] from t where from;",
    "select a from [dbo].[t] where from;",
    "select a, [b] from t where from;",
    "select top 5 a from t where from;",
])
def test_the_tsql_hint_is_given_for_bracketed_names(sql):
    assert any("--dialect tsql" in w for w in format_sql(sql, "postgres").warnings)


# ---- a template block on its own lines, between statements ---------------------

BLOCKS = {
    "set": ("{% set x = 1 %}\nselect a from t;\n", "{% set x = 1 %}\nSELECT a\nFROM t;\n"),
    "multi_line_set": ("{% set x = [\n'a',\n'b'\n] %}\nselect a from t;\n",
                       "{% set x = [\n'a',\n'b'\n] %}\nSELECT a\nFROM t;\n"),
    "config": ("{{ config(materialized='table') }}\nselect a from t\n",
               "{{ config(materialized='table') }}\nSELECT a\nFROM t\n"),
    "comment_block": ("{# about this model #}\n\nselect a from t;\n",
                      "{# about this model #}\n\nSELECT a\nFROM t;\n"),
    "if_around_whole_statements": (
        "{% if x %}\nselect a from t;\n{% endif %}\nselect b from u;\n",
        "{% if x %}\nSELECT a\nFROM t;\n\n{% endif %}\nSELECT b\nFROM u;\n"),
    "after_a_statement": ("select b from u;\n{% set y = 2 %}\nselect a from t;\n",
                          "SELECT b\nFROM u;\n\n{% set y = 2 %}\nSELECT a\nFROM t;\n"),
    "two_blocks": ("{% set x = 1 %}\n{% set y = 2 %}\nselect a from t;\n",
                   "{% set x = 1 %}\n{% set y = 2 %}\nSELECT a\nFROM t;\n"),
}


@pytest.mark.parametrize("sql,expected", BLOCKS.values(), ids=BLOCKS.keys())
def test_a_block_on_its_own_lines_is_carried_and_the_statement_after_it_formats(sql, expected):
    out = format_sql(sql, "postgres")
    assert out.warnings == [] and out.declines == ()
    assert out.text == expected


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("sql", [sql for sql, _ in BLOCKS.values()], ids=BLOCKS.keys())
def test_those_files_are_idempotent_under_every_preset(sql, preset):
    style = preset_style(preset)
    once = format_sql(sql, "postgres", style).text
    assert format_sql(once, "postgres", style).text == once


def test_a_block_inside_a_statement_is_formatted_around():
    """A tag between two clauses is part of the statement: masked as a comment
    (`tests/test_jinja_blocks.py`)."""
    sql = "select a, b from t\n{% if is_incremental() %}\nwhere a > 1\n{% endif %}\n;\n"
    out = format_sql(sql, "postgres")
    assert out.text == ("SELECT a\n     , b\nFROM t\n{% if is_incremental() %}\nWHERE a > 1\n"
                        "{% endif %}\n;\n")
    assert out.declines == ()


def test_a_block_whose_branches_are_not_one_statement_is_unchanged():
    sql = "select a, {% if x %} b {% else %} c, d {% endif %} from t;\n"
    out = format_sql(sql, "postgres")
    assert out.text == sql and len(out.declines) == 1


def test_a_tag_sharing_its_line_with_code_is_not_a_standing_block():
    assert "--" not in mask("{% set x = 1 %} select a from t;")[0]
    shared = mask("select a from t; {% set x = 1 %} select b from u;")[1]
    assert shared.popitem()[0].startswith("/*")
    assert mask("select a from t; {% set x = 1 %}\n")[1].popitem()[0].startswith("--")


def test_a_procedure_body_names_the_real_line_after_a_multi_line_template():
    sql = ("create procedure dbo.p as\nbegin\n  select {{ ref(\n'x'\n) }};\n"
           "  select from where;\nend\n")
    out = format_sql(sql, "tsql")
    assert [w.split(":")[0] for w in out.warnings] == ["line 6"]


@pytest.mark.parametrize("preset", [None, "dbt"])
def test_a_block_after_a_semicolon_on_the_same_line_is_decided_alike_on_every_pass(preset):
    sql = "select a from t; {% set y = 2 %}\nselect b from u;\n"
    style = preset_style(preset) if preset else Style()
    once = format_sql(sql, "postgres", style)
    assert once.warnings == []
    assert "u" in once.text and once.text.count("{% set y = 2 %}") == 1
    assert "from u;" in once.text.lower()
    assert format_sql(once.text, "postgres", style).text == once.text
