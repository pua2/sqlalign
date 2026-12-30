"""Words sqlalign left as written that are keywords (#372): each takes `keyword_case`, and a
word that is a name keeps the case it was written in."""
import re

import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import Style

# (dialect, statement written in lower case, the words in it that are keywords)
CASES = [
    ("postgres", "explain (verbose, costs off) select a from t;",
     ("EXPLAIN", "VERBOSE", "COSTS", "OFF")),
    ("postgres", "explain (analyze, buffers on, format json) select a from t;",
     ("ANALYZE", "BUFFERS", "ON", "FORMAT", "JSON")),
    ("postgres", "copy t from stdin;", ("COPY", "FROM", "STDIN")),
    ("postgres", "copy t to stdout;", ("COPY", "TO", "STDOUT")),
    ("postgres", "create table t1 partition of t for values from (0) to (9) "
                 "partition by range (a);", ("PARTITION", "BY", "RANGE")),
    ("postgres", "create table t1 partition of t for values from (0) to (9) "
                 "partition by hash (a, b);", ("HASH",)),
    ("postgres", "update t set f3 = default;", ("SET", "DEFAULT")),
    ("tsql", "set statistics io, time on;", ("SET", "STATISTICS", "IO", "TIME", "ON")),
    ("tsql", "create nonclustered index ix on t (a) with (pad_index = off, online = on);",
     ("PAD_INDEX", "OFF", "ONLINE", "ON")),
    ("tsql", "create table t (a int) with (data_compression = page);",
     ("DATA_COMPRESSION", "PAGE")),
    ("tsql", "alter table t add constraint pk primary key clustered (a asc) "
             "with (data_compression = page);", ("ASC", "DATA_COMPRESSION", "PAGE")),
    ("tsql", "alter table t with check add constraint pk primary key clustered (a asc, b desc) "
             "with (pad_index = off, allow_row_locks = on);",
     ("ASC", "DESC", "PAD_INDEX", "OFF", "ALLOW_ROW_LOCKS", "ON")),
    ("tsql", "alter table t add constraint df default next value for s for c;",
     ("DEFAULT", "NEXT", "VALUE", "FOR")),
    ("tsql", "grant select, insert, execute to webuser;",
     ("GRANT", "SELECT", "INSERT", "EXECUTE", "TO")),
    ("tsql", "insert into t1 execute sp_x 1;", ("INSERT", "INTO", "EXECUTE")),
    ("tsql", "create function f() returns table as return select a, b from t where a = 1;",
     ("RETURN", "SELECT", "FROM", "WHERE")),
    ("tsql", "create function f() returns table as return (select a /* c */, b from t) -- end",
     ("RETURN", "SELECT", "FROM")),
    ("tsql", "grant create table to u;", ("GRANT", "CREATE", "TABLE", "TO")),
]


@pytest.mark.parametrize(("dialect", "sql", "keywords"), CASES)
@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
def test_a_keyword_the_layout_kept_takes_keyword_case(dialect, sql, keywords, keyword_case):
    """Written in the other case from the one asked for, so a pass that changes nothing fails."""
    style = Style(keyword_case=keyword_case)
    fold = str.upper if keyword_case == "upper" else str.lower
    written = sql if keyword_case == "upper" else sql.upper()
    result = format_sql(written, dialect, style)
    assert not result.declines, result.declines
    for word in keywords:
        assert re.search(rf"(?<![\w]){fold(word)}(?![\w])", result.text), (word, result.text)
    assert format_sql(result.text, dialect, style).text == result.text


@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
def test_names_beside_the_new_keywords_keep_their_case(keyword_case):
    style = Style(keyword_case=keyword_case)
    cases = [
        ("tsql", "alter table t add constraint df default 0 for Value;", "Value"),
        ("tsql", "alter table Page with check add constraint Online primary key (Row);",
         "Page"),
        ("tsql", "grant select on Execute to Insert;", "Execute"),
        ("tsql", "create function f() returns table as return select Online from Page;",
         "Online"),
        ("postgres", "create table Range (a int);", "Range"),
        ("tsql", "create table t (a int, index ix_online (Online));", "Online"),
        ("tsql", "select a from t cross apply openjson(j) with (Online bit);", "Online"),
        ("tsql", "create index Ix on T (Online) include (Ledger) with (online = on);", "Online"),
        ("tsql", "alter table t add constraint df default (next value for Next) for Value;",
         "Value"),
        ("tsql", "alter table t add constraint df default (next value for Next) for Value;",
         "Next"),
        ("tsql", "grant Online to Ledger;", "Online"),
        ("snowflake", "update T set A = Default;", "Default"),
    ]
    for dialect, sql, name in cases:
        out = format_sql(sql, dialect, style)
        assert out.text.count(name) == sql.count(name), (sql, out.text)


@pytest.mark.parametrize("dashes", [46, 200])
def test_a_comment_ruler_after_a_kept_statement_does_not_hang(dashes):
    """`_NOTHING_MORE` was exponential on a run of dashes: it ran for minutes."""
    import subprocess
    import sys

    sql = "SET STATISTICS IO ON\n" + "-" * dashes + "\nX;\n"
    code = ("import sys; from sqlalign.formatter import format_sql; from sqlalign.style import "
            "HOUSE; sys.stdout.write(format_sql(sys.stdin.read(), 'tsql', HOUSE).text)")
    done = subprocess.run([sys.executable, "-c", code], input=sql, capture_output=True,
                          text=True, timeout=20, check=True)
    assert done.stdout.startswith("SET STATISTICS IO ON")


def test_a_default_in_a_snowflake_set_is_a_name():
    out = format_sql("update T set A = Default;", "snowflake", Style(keyword_case="upper")).text
    assert "Default" in out and "DEFAULT" not in out


@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
def test_an_inline_index_takes_keyword_case_and_its_name_keeps_its_own(keyword_case):
    """sqlglot reads `INDEX ix (a)` in a table as a column named `index`."""
    other = "lower" if keyword_case == "upper" else "upper"
    fold = getattr(str, keyword_case)
    written = getattr(str, other)("create table t (a int, index") + " ix_online (Online));"
    out = format_sql(written, "tsql", Style(keyword_case=keyword_case))
    assert not out.declines, out.declines
    assert f", {fold('index')} ix_online" in out.text and "(Online)" in out.text, out.text


def test_blanks_between_a_returned_query_and_a_comment_do_not_blow_up():
    """The tail pattern had two `\\s*` side by side: 16000 blank lines took 10 s."""
    import subprocess
    import sys

    sql = ("CREATE FUNCTION F() RETURNS TABLE AS RETURN (SELECT A FROM T)" + "\n " * 16000
           + "/* c */ X")
    code = ("import sys; from sqlalign.formatter import format_sql; from sqlalign.style import "
            "Style; format_sql(sys.stdin.read(), 'tsql', Style(keyword_case='lower'))")
    subprocess.run([sys.executable, "-c", code], input=sql, capture_output=True, text=True,
                   timeout=5, check=True)
