"""A row kept as written in a commented subquery wraps like any other (#407): the keys of a
list hang under the first key, and a comment inside the row stays with the word it followed
instead of stopping the wrap."""
import re

import pytest

from sqlalign.config import Width
from sqlalign.formatter import format_sql
from sqlalign.layout.wrap import _parse
from sqlalign.style import PRESETS, preset_style

VALUES = "('something_else', 'cancelled', 'archived', 'accepted', 'rejected')"
WHERE = "where a0.status in " + VALUES
ORDER = "order by t.a desc, t.b asc"

KEYS = """\
SELECT x
FROM t9
WHERE t9.k IN (SELECT a FROM t -- c
      WHERE a0.status IN ('a', 'b') ORDER BY t.alpha DESC
                                           , t.beta ASC
                                           , t.gamma);
"""
ONE_ROW = """\
SELECT x
FROM t9
WHERE t9.k IN (
          SELECT a FROM t /* c */ WHERE a0.status IN (
              'something_else'
            , 'cancelled'
            , 'archived'
            , 'accepted'
            , 'rejected'
          ) ORDER BY t.a DESC
                   , t.b ASC
      );
"""


def kept(row):
    return f"select x from t9 where k in (select a from t -- k\n{row});\n"


def run(sql, style="house", width=57, dialect="postgres", **settings):
    st = preset_style(style, width=Width(width), **settings)
    first = format_sql(sql, dialect, st)
    assert not first.warnings, first.warnings
    assert format_sql(first.text, dialect, st).text == first.text
    return first.text


def test_keys_hang_under_the_first_key():
    sql = ("select x from t9 where t9.k in (select a from t -- c\n"
           "where a0.status in ('a', 'b') order by t.alpha desc, t.beta asc, t.gamma);\n")
    assert run(sql) == KEYS


@pytest.mark.parametrize("row,head,keys", [
    ("group by t.alpha_code || t.beta_code, t.gamma_code, t.delta_code_long_name",
     "GROUP BY", ["t.gamma_code", "t.delta_code_long_name"]),
    ("order by a0.first + a0.second desc nulls last, t.beta_code_name asc, t.gamma_code",
     "ORDER BY", ["t.beta_code_name", "t.gamma_code"]),
    ("order by cast(t.alpha as int) desc, t.beta_code_name_long asc, t.gamma_code_long",
     "ORDER BY", ["t.beta_code_name_long", "t.gamma_code_long"]),
    ("order by case when t.a = 1 then 2 end desc, t.beta_code_name_long, t.gamma_code",
     "ORDER BY", ["t.beta_code_name_long", "t.gamma_code"]),
    ("window w as (partition by t.a) order by t.alpha_code desc, t.beta_code_name",
     "ORDER BY", ["t.beta_code_name"]),
])
def test_every_key_starts_in_the_column_of_the_first(row, head, keys):
    rows = run(kept(row), width=57).splitlines()
    first = next(r for r in rows if head + " " in r)
    column = first.index(head + " ") + len(head) + 1
    for key in keys:
        found = next(r for r in rows if r.lstrip().startswith(", " + key))
        assert found.index(key) == column


@pytest.mark.parametrize("quantifier", ["", "distinct ", "all "])
def test_select_items_hang_under_the_first_item(quantifier):
    sql = ("select x from t9 where k in (select a -- c\nfrom t union select "
           f"{quantifier}a.first_name as given, a.last_name as family, a.other_name from u);\n")
    rows = run(sql).splitlines()
    column = next(r for r in rows if "a.first_name" in r).index("a.first_name")
    assert next(r for r in rows if "a.last_name" in r).index("a.last_name") == column


def test_a_row_that_carries_on_a_list_hangs_its_items_at_its_start():
    sql = ("select x from t9 where k in (select a.id, -- newest\n"
           "a.first_amount + a.second_amount as total, a.third_long_column_name, a.fourth "
           "from t);\n")
    assert "\n      a.first_amount + a.second_amount AS total\n      , a.third" in run(sql)


def test_distinct_from_heads_no_list():
    sql = ("select x from t9 where k in (select a -- c\nfrom t union select t.alpha_code is "
           "distinct from t.beta_code as flag, t.second_long_column, t.third from u);\n")
    rows = run(sql).splitlines()
    column = next(r for r in rows if "t.alpha_code" in r).index("t.alpha_code")
    assert next(r for r in rows if "t.second" in r).index("t.second") == column


def test_a_row_that_starts_with_its_comma_is_not_hung_from_nothing():
    row = "where t.a = 1\n, t.second_long_column_name, t.third_long_column_name, t.d"
    text = run(kept(row), width=40)
    assert ", t.second_long_column_name, t.third_long_column_name, t.d);" in text


def test_a_frame_word_with_a_comment_still_starts_its_row():
    row = ("where sum(t.x) over (partition by t.aaaaaaaaaa order by t.bbbbbbbbbbbbbbbb rows "
           "/* c */ between unbounded preceding and current row) > 1")
    assert "\n          ROWS /* c */ BETWEEN" in run(kept(row))


def test_only_written_text_is_read_with_a_comment():
    assert _parse("a, b -- c", "postgres") is None
    assert _parse("a, /* c */ b", "postgres") is None
    assert _parse("a, b -- c", "postgres", True)[2] == " -- c"


def test_a_one_row_subquery_with_a_comment_is_wrapped():
    sql = (f"select x from t9 where t9.k in (select a from t /* c */ {WHERE} {ORDER});\n")
    assert run(sql) == ONE_ROW


# What follows each comment in the input, and the text that must hold it on one row.
COMMENTS = {
    "several": ("where /* a */ /* b */ /* c */ a0.status in " + VALUES,
                ["WHERE /* a */ /* b */ /* c */ a0.status"]),
    "start": ("/* c */ " + WHERE, ["/* c */ WHERE"]),
    "end": (WHERE + " " + ORDER + " /* c */", ["t.b ASC /* c */"]),
    "after_word": (WHERE + " /* c */ " + ORDER, ["'rejected') /* c */"]),
    "call": ("where coalesce(t.first_name, /* a */ t.second_name, t.third_name /* b */) = 'x' "
             + ORDER, [", /* a */ t.second_name", "t.third_name /* b */)"]),
    "bracket": ("where t.a in ( /* a */ 'something_else', 'cancelled' /* b */, 'archived') "
                + ORDER, ["( /* a */ 'something_else'", "'cancelled' /* b */"]),
    "operators": ("where t.first_column = 1 /* a */ and /* b */ t.second_column = 2 or /* c */ "
                  "t.third_column = 3 " + ORDER,
                  ["1 /* a */", "AND /* b */ t.second_column", "OR /* c */ t.third_column"]),
    "nested": (WHERE + " /* a /* ( */ b */ " + ORDER, ["'rejected') /* a /* ( */ b */"]),
    "quotes": (WHERE + " /* it's \"(\" [ , */ " + ORDER, ["'rejected') /* it's \"(\" [ , */"]),
    "long": (WHERE + " /* " + "long " * 20 + "*/ " + ORDER,
             ["'rejected'\n      ) /* " + "long " * 20 + "*/"]),
    "line": (WHERE + " " + ORDER + " -- z\n", ["t.b ASC -- z\n"]),
    "both": (WHERE + " /* c */ " + ORDER + " -- z\n", ["'rejected') /* c */", "t.b ASC -- z\n"]),
}


def words(text):
    return re.findall(r"/\*|\*/|--|\w+|'", text.lower())


@pytest.mark.parametrize("style", sorted(PRESETS))
@pytest.mark.parametrize("name", sorted(COMMENTS))
def test_a_commented_row_wraps_and_keeps_every_comment(name, style):
    sql = kept(COMMENTS[name][0])
    text = run(sql, style)
    assert words(text) == words(sql)
    assert all("rejected" not in r or "something_else" not in r for r in text.splitlines())


@pytest.mark.parametrize("name", sorted(COMMENTS))
def test_a_comment_stays_on_the_row_of_the_word_it_followed(name):
    row, pieces = COMMENTS[name]
    text = run(kept(row))
    assert all(piece in text for piece in pieces), text


@pytest.mark.parametrize("setting,row,piece", [
    ("comma_position", "where t.a in ('something_else', /* c */ 'cancelled_by_user', 'archived', "
     "'accepted', 'rejected')", "'something_else', /* c */ 'cancelled_by_user'"),
    ("boolean_operator_position", "where t.first_column_name = 1 and /* c */ "
     "t.second_column_name = 2 and t.third_column_name = 3", "AND /* c */ t.second_column_name"),
    ("operator_position", "where t.first_column_name || t.second_column_name || /* c */ "
     "t.third_column_name || t.fourth_column_name || t.fifth_column_name = 'abc'",
     "|| /* c */ t.third_column_name"),
])
def test_a_trailing_separator_is_not_parted_from_its_comment(setting, row, piece):
    text = run(kept(row), **{setting: "trailing"})
    assert piece in text, text
    assert len(text.splitlines()) > 5, text


@pytest.mark.parametrize("dialect", ["databricks", "postgres", "redshift", "snowflake", "tsql"])
def test_every_dialect(dialect):
    text = run(kept(f"{WHERE} /* c */ {ORDER}"), dialect=dialect)
    assert "'rejected') /* c */ ORDER BY t.a DESC" in text


def test_rows_within_the_width_are_left_alone():
    sql = kept("where t.a = 1 /* c */ order by t.alpha desc, t.beta")
    assert "WHERE t.a = 1 /* c */ ORDER BY t.alpha DESC, t.beta);" in run(sql, width=80)


@pytest.mark.parametrize("sql", [
    "select x from t9 where k in (\n  select t.first_long_name, t.second_long_name, t.third_name, "
    "-- c\n  t.d from t);\n",
    "select x from t9 where k in (\n  select t.first_long_name, t.second_long_name from t where "
    "t.first_long_name = 1 and t.second_long_name = 2 and -- c\nt.d = 1);\n",
    "select x from t9 where t9.k in (/* newest */ select a.id from t a where a.status in "
    "('active', 'closed', 'pending'));\n",
], ids=["comma-then-comment", "and-then-comment", "comment-after-the-bracket"])
@pytest.mark.parametrize("style", sorted(PRESETS))
def test_no_wrap_parts_a_comment_from_what_it_follows(sql, style):
    for width in (40, 57, 80, 120):
        assert words(run(sql, style, width)) == words(sql)


@pytest.mark.parametrize("row,first,later", [
    ("select a.first_name, a.last_name from t a /* c */ order by a.created_on desc, a.city, a.zip",
     "a.created_on", ["a.city", "a.zip"]),
    ("select a.first_name from t a /* c */ group by a.alpha_code, a.beta_code, a.gamma_code "
     "order by a.created_on desc, a.city, a.zip", "a.created_on", ["a.city", "a.zip"]),
    ("with a1 as (select 1 from u), b1 as (select 2 from v) select a.first_name, a.last_name "
     "from a1 /* c */", "a.first_name", ["a.last_name"]),
    ("with a1 as (select 1 from u), b1 as (select 2 from v) select a.first_name, a.last_name "
     "from a1 /* c */", "a1 AS", ["b1 AS"]),
    ("select a from t /* c */ window w1 as (partition by t.alpha_code), w2 as (partition by "
     "t.beta_code)", "w1 AS", ["w2 AS"]),
], ids=["order", "group-then-order", "after-with", "with", "window"])
def test_each_list_on_a_row_hangs_under_its_own_first_item(row, first, later):
    rows = run(f"select x from t9 where k in ({row});\n").splitlines()
    column = next(r for r in rows if first in r).index(first)
    for item in later:
        assert next(r for r in rows if f", {item}" in r).index(item) == column


def test_a_table_hint_ends_no_list():
    sql = ("select x from t9 where k in (select a -- c\nfrom first_table_name f with (nolock), "
           "second_table s, third_table_name t);\n")
    rows = run(sql, width=40, dialect="tsql").splitlines()
    column = next(r for r in rows if "first_table_name" in r).index("first_table_name")
    assert next(r for r in rows if "third_table_name" in r).index("third_table_name") == column


def test_a_trailing_comma_before_a_comment_still_ends_a_listed_row():
    row = ("where t.a in ('something_else', 'cancelled', 'archived') and coalesce(t.b, "
           "t.c_long_name) = 1 group by t.a, t.b_long, -- c\nt.c order by t.d desc, t.e")
    text = run(kept(row), "trailing", 40)
    group = next(r for r in text.splitlines() if "GROUP BY t.a," in r)
    after = next(r for r in text.splitlines() if "t.b_long, -- c" in r)
    assert after.index("t.b_long") == group.index("t.a,")


FIVE = ["a.first_long_name_x", "a.second_long_name_y", "a.third_long_name", "a.b", "a.c"]


@pytest.mark.parametrize("name", ["a.limit", "a.window", "a.from", "a.where", "window"])
@pytest.mark.parametrize("place,suffix", [(0, ""), (2, ""), (4, ""), (2, " desc"), (4, " desc")])
def test_a_column_named_like_a_clause_word_ends_no_list(name, place, suffix):
    if name == "window" and not place:
        pytest.skip("sqlglot reads no statement with a bare `window` there")
    keys = [*FIVE]
    keys[place] = name + suffix
    head = "order by " if suffix else "group by "
    dialect = "tsql" if name == "window" else "postgres"
    rows = run(kept(head + ", ".join(keys)), dialect=dialect).splitlines()
    at = next(i for i, r in enumerate(rows) if " BY " in r)
    assert len(rows) - at == len(keys), rows


@pytest.mark.parametrize("start,first", [
    ("with (nolock), second_table_name s, third_table_name t, fourth_table u", "with (nolock)"),
    ("with ordinality as a (v, n), second_table_name b, third_table_name c", "with ordinality"),
])
def test_only_a_cte_list_is_headed_by_with(start, first):
    text = run(kept(start), width=40)
    row = next(r for r in text.splitlines() if "second_table_name" in r)
    head = next(r for r in text.splitlines() if first in r.lower())
    assert row.index(",") == head.lower().index(first), text


def test_a_recursive_cte_list_is_still_headed():
    sql = ("select x from t9 where k in (with recursive a1 as (select 1 from u), b1 as "
           "(select 2 from v) select a from a1 /* c */);\n")
    rows = run(sql).splitlines()
    column = next(r for r in rows if "a1 AS" in r).upper().index("RECURSIVE")
    assert next(r for r in rows if "b1 AS" in r).index("b1") == column


@pytest.mark.parametrize("text", [
    "window, a.b, a.c",                     # the row starts with it: the comma tells
    "window.a, b, c",                       # a qualifier
    "a.limit",                              # qualified, last
    "a, b, window desc",                    # after a comma
    "order by window desc, b",              # after the list's head
    "select window w, b",                   # after `SELECT`
    "a, b, c as window from u",             # an alias
    "(select a.x, a.limit, a.b from u)",    # inside brackets
])
def test_a_clause_word_in_a_names_place_is_a_name(text):
    def types(items):
        for it in items:
            yield from types(it.inner) if it.is_group else [(it.word.lower(), it.type.name)]
    found = [kind for word, kind in types(_parse(text, "tsql", True)[0])
             if word in ("window", "limit")]
    assert found == ["VAR"]
