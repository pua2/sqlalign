"""The time for many comments in a row grows with their number, not with its square (#579)."""
import pytest
from conftest import cpu_under

from sqlalign.formatter import format_sql

ROWS = "\n".join(f"-- c{i}" for i in range(6000)) + "\n-- last"
BLOCKS = " ".join(f"/* c{i} */" for i in range(2000)) + " /* last */"


@pytest.mark.parametrize("sql", [
    f"select a from t where a = 1 {BLOCKS}",
    f"select a + {BLOCKS} b from t",
    f"select a from t\n{BLOCKS}\nwhere a = 1",
    f"select a,\n{ROWS}\nb from t",
    f"with x as (select 1 as a)\n{ROWS}\nselect a from x",
    f"select a from (\n{ROWS}\nselect a from t) q",
    f"select a from t\nunion all\n{ROWS}\nselect b from u",
    f"select case when a = 1 then 2\n{ROWS}\nelse 3 end as x from t",
    f"merge into t using s on t.a = s.a\n{ROWS}\nwhen matched then update set b = 1",
    f"delete from t\n{ROWS}\nwhere a = 1",
    f"update t {BLOCKS} set a = 1",
    f"with x as (select 1 as a) {BLOCKS}, {BLOCKS}\ny as (select 2 as b) select a from x",
], ids=["after_condition", "in_expression", "before_where", "before_item", "after_cte",
        "before_subquery", "after_union", "in_case", "in_merge", "in_delete",
        "in_update", "around_a_comma"])
def test_many_comments_in_a_row_do_not_cost_their_square(sql):
    with cpu_under(3):      # under 0.4 s; 4 s and up when each was read against all others
        out = format_sql(sql, "postgres")
    assert out.declines == () and out.text.count("last") == sql.count("last")
