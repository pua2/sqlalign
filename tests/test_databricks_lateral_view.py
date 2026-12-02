"""Databricks LATERAL VIEW rows (#196)."""
from sqlalign.formatter import format_sql
from sqlalign.style import Style


def test_each_lateral_view_takes_a_line_after_from():
    r = format_sql("select a, k, v from t lateral view outer explode(m) mm as k, v"
                   " lateral view explode(arr) x as e where a = 1;\n", "databricks")
    assert r.outcomes == ("formatted",)
    assert r.text == ("SELECT a\n     , k\n     , v\nFROM t\n"
                      "LATERAL VIEW OUTER EXPLODE(m) mm AS k, v\n"
                      "LATERAL VIEW EXPLODE(arr) x AS e\nWHERE a = 1;\n")


def test_lateral_view_after_joins():
    r = format_sql("select a from t join u on t.id = u.id lateral view explode(arr) x as e;\n",
                   "databricks")
    assert r.text.endswith("JOIN u ON t.id = u.id\nLATERAL VIEW EXPLODE(arr) x AS e;\n")


def test_lateral_view_hangs_like_a_join_in_a_river():
    r = format_sql("select a, e from t lateral view explode(arr) x as e where a = 1;\n",
                   "databricks", Style(clause_keyword_align="river"))
    assert "  FROM t\n       LATERAL VIEW EXPLODE(arr) x AS e\n WHERE a = 1;" in r.text


def test_a_comment_on_a_lateral_view_line_declines():
    """Offered the FROM rows, it read as trailing `t` and moved onto its row."""
    sql = "select a, e from t\nlateral view explode(arr) x as e -- why\nwhere a = 1;\n"
    r = format_sql(sql, "databricks")
    assert r.text == sql
    assert r.declines


def test_comments_elsewhere_still_lay_out():
    r = format_sql("select a, -- c\n e from t lateral view explode(arr) x as e;\n", "databricks")
    assert r.outcomes == ("formatted",)
    assert "SELECT a -- c\n" in r.text


def test_a_bare_lateral_subquery_still_declines():
    """`FROM t LATERAL (SELECT ...)` with no comma lands in the same arg."""
    sql = "select * from t lateral (select 1 as x) s;\n"
    r = format_sql(sql, "databricks")
    assert r.text == sql
    assert [d.reason for d in r.declines] == ["select arg: laterals"]
