"""T-SQL's `OUTPUT` is a keyword only where it starts the clause or marks a parameter (#375).

The guard is called alone, with a parse that does not name the word (`select 1`): what it
says of a column, a table or an alias called `Output` must not rest on the parse.
"""
import pytest
import sqlglot

from sqlalign import tokenguard
from sqlalign.formatter import format_sql
from sqlalign.style import preset_style

_CASES = ("upper", "lower")

_NAMES = (
    "SELECT Output FROM t;\n",
    "UPDATE t SET Output = 1;\n",
    "SELECT a FROM t ORDER BY Output;\n",
    "WITH Output AS (SELECT 1) SELECT a FROM Output;\n",
    "SELECT a Output FROM t;\n",
    "SELECT a, Output, b FROM t;\n",
    "INSERT INTO Output (a) VALUES (1);\n",
    "INSERT Output (a) VALUES (1);\n",
    "INSERT INTO t (Output) VALUES (1);\n",
    "UPDATE t SET a = Output + 1;\n",
    "DELETE Output WHERE a = 1;\n",
    "DELETE FROM t WHERE Output = 1;\n",
    "ALTER TABLE t ADD Output int;\n",
    "SELECT @x Output FROM t;\n",
    "EXEC p @x OUTPUT SELECT @x Output FROM t;\n",
    "EXEC p Output, @x;\n",
    "EXEC p @x, Output;\n",
    "EXEC p @x = Output;\n",
    "EXEC @rc = Output;\n",
    "ALTER TABLE t ADD Output decimal(10, 2);\n",
    "DELETE Output WHERE (a = 1);\n",
    "DELETE TOP (5) Output WHERE (a = 1);\n",
    "DELETE Output FROM t;\n",
    "MERGE Output USING (SELECT 1 a) s ON Output.a = s.a WHEN MATCHED THEN DELETE;\n",
    "INSERT INTO t SELECT COUNT(*) Output FROM (SELECT 1 x) s;\n",
    "INSERT INTO t SELECT TOP (5) Output - 1 FROM s;\n",
    "INSERT INTO t VALUES (1) EXEC Output @a = 1;\n",
    "INSERT INTO t VALUES (1); SELECT a Output FROM (SELECT 1 a) s;\n",
    "INSERT INTO t VALUES (1); SAVE TRANSACTION Output PRINT 1;\n",
    "UPDATE t SET a = b - Output - 1;\n",
    "UPDATE t SET a = CASE WHEN b = 1 THEN Output - 1 END;\n",
    "UPDATE t SET a = 1 FROM u Output LEFT JOIN v ON v.a = u.a;\n",
    "UPDATE t SET a = 1 FROM u, v Output;\n",
    "UPDATE t SET a = 1 WHERE b = 2 AND c IN Output;\n",
    "DELETE FROM Output.dbo.t;\n",
    "DELETE Output PRINT 1;\n",
    "INSERT INTO t VALUES (1) GOTO Output;\n",
    "UPDATE TOP (5) Output.t SET a = 1;\n",
    "INSERT INTO t VALUES (NEXT VALUE FOR Output OVER (ORDER BY a));\n",
    "SAVE TRANSACTION Output PRINT 1;\n",
    # An alias with no `AS` that ends the clause's list: `INTO`, `DEFAULT VALUES` or the
    # next statement follows it. Each holds the alias once beside the keyword `output`.
    "update t set a = 1 output inserted.a Output into @log;\n",
    "insert into t output inserted.a Output default values;\n",
    "update t set a = 1 output inserted.a Output\ndelete from u;\n",
    "update t set a = 1 output inserted.a Output\nif @x = 1 print 1;\n",
    "update t set a = 1 output inserted.a Output\nGO\n",
    "update t set a = 1 output inserted.a Output\n",
    # Inside parentheses with no data statement of their own, one in an earlier group.
    "SELECT a FROM (DELETE FROM u) d CROSS APPLY f(NEXT VALUE FOR Output OVER (ORDER BY a)) y;\n",
)

# Each holds `OUTPUT` once, where it is the keyword.
_KEYWORDS = (
    "INSERT INTO t (a) OUTPUT inserted.id VALUES (1);\n",
    "INSERT t OUTPUT inserted.id DEFAULT VALUES;\n",
    "UPDATE t SET a = 1 OUTPUT deleted.a, inserted.a WHERE b = 2;\n",
    "DELETE FROM t OUTPUT deleted.*;\n",
    "DELETE t OUTPUT -1;\n",
    "DELETE t OUTPUT +1, deleted.a;\n",
    "UPDATE t SET a = 1 OUTPUT -inserted.a;\n",
    "DELETE FROM t OUTPUT ~deleted.a;\n",
    "DELETE t OUTPUT 0x01, deleted.a;\n",
    "DELETE t OUTPUT 0.5, deleted.a;\n",
    "DELETE t OUTPUT $5, deleted.a;\n",
    "DELETE t OUTPUT $action;\n",
    "DELETE t OUTPUT 'x', deleted.a;\n",
    "DELETE t OUTPUT N'x', deleted.a;\n",
    "DELETE t OUTPUT (deleted.a + 1);\n",
    "DELETE t OUTPUT CASE WHEN deleted.a = 1 THEN 2 END;\n",
    "DELETE t OUTPUT NULL, deleted.a;\n",
    "DELETE t OUTPUT LEFT(deleted.a, 1);\n",
    "DELETE t OUTPUT a;\n",
    "DELETE TOP (5) FROM dbo.t OUTPUT deleted.a WHERE b = 1;\n",
    "DELETE TOP (5) PERCENT FROM t OUTPUT deleted.a;\n",
    "UPDATE t SET a = (SELECT b FROM u WHERE u.c = 1) OUTPUT deleted.a FROM t;\n",
    "UPDATE t SET a = @where OUTPUT deleted.a;\n",
    "EXEC p @select OUTPUT;\n",
    # `go`, `throw`, `apply` and `using` are not reserved: each may name a table or an alias.
    "UPDATE t SET a = 1 OUTPUT go.a;\n",
    "UPDATE t SET a = 1 OUTPUT go.a, inserted.a FROM t JOIN u AS go ON go.id = t.id;\n",
    "DELETE FROM t OUTPUT Throw.a;\n",
    "UPDATE t SET a = apply.x OUTPUT inserted.a FROM t JOIN u AS apply ON apply.id = t.id;\n",
    "UPDATE t SET a = using.x OUTPUT inserted.a FROM t JOIN u AS using ON using.id = t.id;\n",
    "DELETE t OUTPUT using.a, deleted.b FROM t JOIN u AS using ON using.id = t.id;\n",
    "DELETE t OUTPUT @now, deleted.id INTO @log;\n",
    "DELETE t OUTPUT 1 INTO @log;\n",
    "DELETE t OUTPUT GETDATE() INTO @log;\n",
    "DELETE t OUTPUT CURRENT_TIMESTAMP, deleted.id;\n",
    "MERGE t USING s ON t.a = s.a WHEN MATCHED THEN DELETE OUTPUT $action, s.a;\n",
    "EXEC p @x OUTPUT;\n",
    "EXEC p @a = 1, @b = @c OUTPUT, @d = 2;\n",
    "EXECUTE @rc = dbo.p @x OUTPUT WITH RECOMPILE;\n",
    "sp_executesql @sql, N'@x int', @x = @y OUTPUT;\n",
    "CREATE PROCEDURE p @a int, @b decimal(10, 2) = 0 OUTPUT AS SELECT 1;\n",
    "CREATE PROC p (@a dbo.t OUTPUT, @b int) AS SELECT 1;\n",
)


def _guard(sql: str, out: str, case: str) -> str | None:
    style = preset_style("house", keyword_case=case)
    return tokenguard.first_change(sql, out, "tsql", style, sqlglot.parse("select 1"))


def _recased(sql: str, word: str, case: str) -> str:
    return sql.replace(word, word.upper() if case == "upper" else word.lower())


@pytest.mark.parametrize("case", _CASES)
@pytest.mark.parametrize("sql", _NAMES)
def test_a_name_called_output_keeps_its_case(sql, case):
    out = _recased(sql, "Output", case)
    word = _recased("Output", "Output", case)
    assert _guard(sql, out, case) == f"token changed: 'Output' -> '{word}'"


@pytest.mark.parametrize("case", _CASES)
@pytest.mark.parametrize("sql", _KEYWORDS)
def test_the_clause_and_the_mode_are_cased(sql, case):
    written = sql.replace("OUTPUT", "Output")
    assert _guard(written, written.replace("Output", _recased("OUTPUT", "OUTPUT", case)),
                  case) is None


@pytest.mark.parametrize("case", _CASES)
def test_the_clause_may_start_with_a_point(case):
    """`.5` is a number: the word before it is the keyword. (The layout abandons the
    statement, as it did, so the guard is asked alone.)"""
    written = "DELETE t Output .5, deleted.a;\n"
    assert _guard(written, _recased(written, "Output", case), case) is None


@pytest.mark.parametrize("case", _CASES)
@pytest.mark.parametrize("sql", _NAMES + _KEYWORDS)
def test_the_engine_holds_its_own_output(sql, case):
    style = preset_style("house", keyword_case=case)
    first = format_sql(sql, "tsql", style).text
    assert format_sql(first, "tsql", style).text == first


@pytest.mark.parametrize("case", ("upper", "lower", "capitalize", "preserve"))
@pytest.mark.parametrize("sql", _KEYWORDS)
def test_no_clause_declines_over_the_word(sql, case):
    style = preset_style("house", keyword_case=case)
    written = sql.replace("OUTPUT", "Output")
    first = format_sql(written, "tsql", style)
    assert not [d for d in first.declines if "output" in d.reason.casefold()
                or "upper and lower" in d.reason]
    assert format_sql(first.text, "tsql", style).text == first.text


@pytest.mark.parametrize("case", ("upper", "lower", "capitalize", "preserve"))
@pytest.mark.parametrize("sql", (
    "update t set a = 1 output go.a;\n",
    "update t set a = 1 output go.a, inserted.a from t join u as go on go.id = t.id;\n",
    "delete from t output Throw.a;\n",
    "delete from t output throw.a, deleted.b;\n",
))
def test_an_alias_spelt_like_a_statement_does_not_decline(sql, case):
    style = preset_style("house", keyword_case=case)
    first = format_sql(sql, "tsql", style)
    assert first.declines == ()
    assert format_sql(first.text, "tsql", style).text == first.text


# sqlglot 30.41 reads any word as a type's argument. No column stands there, so the word
# is cased like any other argument, never taken for a name or the clause.
_TYPE_ARGUMENTS = (
    "create table t (a varchar(Output));\n",
    "create table t (a [nvarchar](Output));\n",
    "create table t (a decimal(10, Output));\n",
    "create table t (a decimal(Output, 2));\n",
    "select cast(a as sys.varchar(Output)) from t;\n",
    "declare @x varchar(Output);\n",
    "declare @x as varchar(Output);\n",
    "declare @t table (a int, date varchar(Output));\n",
    "alter table t add [key] char(Output);\n",
    "select convert(varchar(Output), a) from t;\n",
    "select try_convert([sys].[varchar](Output), a) from t;\n",
    # A reserved word where a column's name stands is that name.
    "create table t (top varchar(Output));\n",
    "create table #t (a decimal(10, 2), view varchar(Output));\n",
    "create table dbo.t (index varchar(Output));\n",
    "declare @t table (x int, table varchar(Output));\n",
    "alter table t add table varchar(Output);\n",
    "alter table t add a int, view varchar(Output);\n",
    "select try_cast(a as char(Output)) from t;\n",
    "create table t (a int default cast(1 as char(Output)));\n",
)


@pytest.mark.parametrize("case", _CASES)
@pytest.mark.parametrize("sql", _TYPE_ARGUMENTS)
def test_a_type_argument_is_cased(sql, case):
    out = sql.replace("Output", _recased("OUTPUT", "OUTPUT", case))
    assert _guard(sql, out, case) is None


@pytest.mark.parametrize("sql", _TYPE_ARGUMENTS)
def test_a_type_argument_declines_in_no_case_alone(sql):
    style = preset_style("house", keyword_case="upper")
    lower, upper = (format_sql(sql.replace("Output", word), "tsql", style).declines
                    for word in ("output", "OUTPUT"))
    assert bool(lower) == bool(upper)


@pytest.mark.parametrize("sql", (
    "SELECT f(Output) FROM t;\n",
    "SELECT f(1, Output) FROM t;\n",
    "SELECT CAST(a AS date) d, Output, e FROM t;\n",
    "INSERT INTO t (a, Output) VALUES (1, 2);\n",
))
def test_an_argument_of_something_else_is_still_a_name(sql):
    assert _guard(sql, sql.replace("Output", "OUTPUT"), "upper") is not None


# A call or an object that shares a type's name holds columns, not a type's arguments.
@pytest.mark.parametrize("sql", (
    "select char(Output) from t;\n",
    "select nchar(Output) from t;\n",
    "select str(Output, 10, 2) from t;\n",
    "select a, char(Output) from t;\n",
    "select f(char(Output)) from t;\n",
    # A computed column's `AS` and a `DEFAULT` are followed by a call, not a type.
    "create table t (a int, b as char(Output));\n",
    "alter table t add c as char(Output);\n",
    "alter table t add a int, c as char(Output);\n",
    "create table t (a int default char(Output));\n",
    "alter table t add a int select x, case str(Output) when 1 then 2 end from u;\n",
    "select a, case str(Output) when 'a' then 1 end from t;\n",
    "select count(distinct char(Output)) from t;\n",
    "select a from t where exists (select char(Output));\n",
    "insert into dbo.t (a) select x, case char(Output) when 'a' then 1 end from u;\n",
    "select top 1 a from t where char(Output) = 'x';\n",
    "select case char(Output) when 'a' then 1 end from t;\n",
    "update t set a = char(Output);\n",
    "return char(Output);\n",
    "insert into dbo.text (Output) values (1);\n",
    "insert into date (a, Output) values (1, 2);\n",
    "insert date (Output) values (1);\n",
    "create table date (Output int);\n",
    "create index ix on object (Output);\n",
    "with list (Output) as (select 1) select * from list;\n",
    "select dbo.money(Output) from t;\n",
    "char(Output)\n",
))
def test_a_word_shared_with_a_type_keeps_its_columns(sql):
    assert _guard(sql, sql.replace("Output", "OUTPUT"), "upper") is not None
