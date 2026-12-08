"""Regex predicates and MERGE `*` actions under the new dialects (#167).

These call the formatter's internal entry point and
assert the statement was laid out, not cased."""
import pytest

from sqlalign import formatter
from sqlalign.casing import render_style
from sqlalign.style import HOUSE


def _format(sql, dialect):
    with render_style(HOUSE):
        return formatter._format_all(sql, dialect, HOUSE)


@pytest.mark.parametrize(("dialect", "word"), [
    ("databricks", "rlike"), ("databricks", "regexp"), ("snowflake", "rlike")])
def test_regex_infix_keeps_its_word(dialect, word):
    r = _format(f"select a from t where a {word} '^x' and b = 1;\n", dialect)
    assert r.outcomes == ("formatted",)
    assert f"WHERE a {word.upper()} '^x'\n" in r.text


def test_regex_function_form_stays_a_function():
    r = _format("select a from t where regexp_like(a, '^x');\n", "databricks")
    assert r.outcomes == ("formatted",)
    assert "WHERE REGEXP_LIKE(a, '^x');" in r.text


def test_negated_rlike_never_becomes_a_tilde():
    r = _format("select a from t where not a rlike '^x';\n", "databricks")
    assert "~" not in r.text
    assert not r.declines


def test_postgres_keeps_its_tilde_operators():
    r = _format("select a from t where a ~ '^x' and b !~ 'y';\n", "postgres")
    assert r.outcomes == ("formatted",)
    assert "a  ~ '^x'" in r.text and "b !~ 'y'" in r.text


def test_merge_star_actions():
    r = _format("merge into tgt using src on tgt.id = src.id when matched then update set *"
                " when not matched then insert *;\n", "databricks")
    assert r.outcomes == ("formatted",)
    assert "THEN UPDATE SET *\n" in r.text and r.text.endswith("THEN INSERT *;\n")


@pytest.mark.parametrize(("sql", "outcome"), [
    ("select a from t where a rlike 'x' and regexp_like(b, 'y', 'i');\n", "formatted"),
    # The generator prints the function `RLIKE(...)` as `REGEXP_LIKE(...)`;
    # the call is printed under the name it was written with (#218), and the
    # flag is never dropped.
    ("select a from t where rlike(a, 'x', 'i');\n", "formatted"),
])
def test_a_flags_argument_keeps_the_function_form(sql, outcome):
    r = _format(sql, "snowflake")
    assert r.outcomes == (outcome,)
    assert "'i')" in r.text


def test_merge_star_except_keeps_its_list():
    r = _format("merge into t using s on t.id = s.id when matched then update set * except (c)"
                " when not matched then insert *;\n", "databricks")
    assert r.outcomes == ("formatted",)
    assert "THEN UPDATE SET * EXCEPT (c)\n" in r.text


@pytest.mark.parametrize("action", ["update *", "update set *, x = 1"])
def test_odd_merge_star_actions_decline_cleanly(action):
    r = _format(f"merge into t using s on t.id = s.id when matched then {action};\n", "databricks")
    assert [d.kind for d in r.declines] in (["unsupported"], ["parse"])


def test_merge_not_matched_by_source_keeps_its_qualifier():
    r = _format("merge into t using s on t.id = s.id when matched then update set *"
                " when not matched by source then delete;\n", "databricks")
    assert r.outcomes == ("formatted",)
    assert "WHEN NOT MATCHED BY SOURCE THEN DELETE;" in r.text
