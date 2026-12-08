"""Words the old run-time keyword list held and the checked-in sets do not.

`tools/gen_keywords.py` drops names and functions; this pins that no grammar word
was dropped with them. Each statement uses a word the old list (sqlglot's parser
source, read under 30.14 and 30.38) had and main formatted. Every one must still
get through the token guard under both cases, written in lower and upper case: a
decline naming a changed token means a keyword the formatter cases is not in the
set. The branch and main gave the same output for every case below.

Audit of the old lists (30.14 and 30.38, all five dialects): 351 distinct words are
in one and not in the checked-in sets. 331 are built-in function names, judged as
calls (`ARRAY_AGG`, `TRIM`, ...). 15 are names (`NAME`, `TYPE`, `ROLE`, `COMMENT`,
...) or sqlglot's typo `UNCOMITTED`; of those `LEVEL`, `VALUE`, `DATA`, `KEY`,
`SOURCE` and `TARGET` are also grammar words, cased after the word named in
`tokenguard._KEYWORD_AFTER`. 5 are quoted strings that are no keyword (`BD`, `HMS`,
`YMWD`, `PGDATE_PART`, `WEIGHT_STRING`). The grammar words the old lists had and a
function filter would drop (isolation levels, T-SQL table hints, `MATCH`, `VERSION`,
`SYSTEM_TIME`, `ZORDER`, ...) are `CASED` in the generator, so they stay in.
"""
import dataclasses

import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE

CASES = [
 ("postgres","set transaction isolation level read committed"),
 ("redshift","set transaction isolation level read committed"),
 ("tsql","set transaction isolation level read committed"),
 ("databricks","set transaction isolation level read committed"),
 ("postgres","set transaction isolation level read uncommitted"),
 ("tsql","set transaction isolation level read uncommitted"),
 ("tsql","set transaction isolation level snapshot"),
 ("tsql","select next value for s"),
 ("tsql","select json_object('a' value 1)"),
 ("postgres","alter table t alter column a set data type bigint"),
 ("postgres","create table t as select 1 with no data"),
 ("postgres","alter table t add foreign key (a) references u (id) match full"),
 ("postgres","select a from t for no key update"),
 ("tsql","select a from t for system_time as of '2020-01-01'"),
 ("databricks","select a from t version as of 1"),
 ("tsql","select a from t with (nolock)"),
 ("tsql","select a from t with (readpast)"),
 ("tsql","select a from t with (updlock, rowlock)"),
 ("tsql","select a from t with (tablock)"),
 ("tsql","select a from t with (xlock)"),
 ("tsql","select a from t with (readcommitted)"),
 ("tsql","select a from t with (noexpand)"),
 ("tsql","select a from t with (paglock)"),
 ("tsql","select a from t with (readuncommitted)"),
 ("tsql","select a from t with (repeatableread)"),
 ("tsql","select a from t with (tablockx)"),
 ("databricks","optimize t zorder by (a)"),
 ("databricks","insert overwrite directory '/x' select 1"),
 ("databricks","alter table t add columns (a int)"),
 ("postgres","release savepoint s"),
 ("postgres", "with recursive c as (select 1 as n union all select n + 1 from c) "
  "search depth first by n set o select * from c"),
 ("redshift","create table t (a int) diststyle key distkey (a)"),
 ("postgres","merge into t using s on t.a = s.a when not matched by source then delete"),
 ("postgres","select a from t where x is not null"),
 ("postgres","select extract(day from d), extract(hour from d) from t"),
 ("postgres","select a from t order by a nulls last"),
 ("tsql","select cast(a as int) from t"),
 ("postgres","create table t (a int generated always as identity)"),
]


@pytest.mark.parametrize(("dialect", "sql"), CASES)
@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
@pytest.mark.parametrize("shout", [False, True])
def test_a_grammar_word_the_old_list_had_is_still_cased(dialect, sql, keyword_case, shout):
    style = dataclasses.replace(HOUSE, keyword_case=keyword_case)
    result = format_sql((sql.upper() if shout else sql) + "\n", dialect, style)
    assert not [w for w in result.warnings if "token changed" in w], result.warnings
