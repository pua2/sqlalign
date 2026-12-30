"""The engine and the file-level token guard agree (#367).

The release gate runs `tokenguard.first_change` over each finished file again, statement by
statement. Under `keyword_case = "lower"` (the dbt preset) it found words the engine had cased
that the guard could not prove were keywords, and a second run that moved the first run's
output. Each class is held here in both keyword cases, in the dialects it was found in: the
default style is given lower-case source, so that it too has words to upper-case.
"""

import importlib.util
import pathlib
import re

import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, preset_style

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("differential", ROOT / "tools" / "differential.py")
differential = importlib.util.module_from_spec(spec)
spec.loader.exec_module(differential)

STYLES = {"lower": preset_style("dbt"), "upper": HOUSE}


def written(sql: str, case: str) -> str:
    """`sql` as the style under test does not write it, so the engine has words to case."""
    return sql.upper() if case == "lower" else sql.lower()


def settled(sql: str, dialect: str, case: str) -> str:
    """The output, after the checks the gate makes: the guard run on the finished file, and
    a second run that changes nothing."""
    style = STYLES[case]
    out = format_sql(sql, dialect, style).text
    assert differential.token_change(sql, out, dialect, style) is None, out
    assert format_sql(out, dialect, style).text == out
    return out


@pytest.mark.parametrize("case", ["lower", "upper"])
@pytest.mark.parametrize(
    "sql, expected",
    [
        ("select 1;\n\nset identity_insert dbo.t on;\n", "identity_insert"),
        ("select 1;\n\nset identity_insert dbo.t off\ngo\n", "identity_insert"),
        ("select 1;\n\nreturn;\n", "return"),
    ],
)
def test_a_statement_the_engine_keeps_with_its_keywords_cased_passes_the_guard(sql, expected, case):
    """`RETURN` and `SET IDENTITY_INSERT` are cased by `tsqlbody.kept_statement`; the guard
    read them as raw text with no keyword in it."""
    out = settled(written(sql, case), "tsql", case)
    word = expected.lower() if case == "lower" else expected.upper()
    assert word in out


@pytest.mark.parametrize("case", ["lower", "upper"])
@pytest.mark.parametrize(
    "sql",
    [
        "select 1;\n\nalter table [F].[S] check constraint [FK];\n",
        "select 1;\n\nalter table [F].[S] with check add constraint [FK] foreign key ([a])"
        " references [T] ([a]);\n",
        "select 1;\n\nalter table [F].[S] add constraint [D] default (getdate()) for [c]\n",
        ],
)
def test_a_statement_carried_around_its_clauses_passes_the_guard(sql, case):
    """`sqlalign.carried` cases a clause sqlglot cannot read by its own grammar; the guard
    was not told which words those were."""
    settled(written(sql, case), "tsql", case)


@pytest.mark.parametrize("case", ["lower", "upper"])
def test_an_insert_exec_in_the_corpus_casing_passes_the_guard(case):
    """The statement as the corpus writes it (`INSERT ... EXEC('...')`, upper case): the carried
    path cases its `EXEC` and the guard is told where that word is. In lower case a wrong
    offset (one off, or no word) makes the guard refuse the `exec`, which fails here; the
    upper-case run holds the statement unchanged."""
    out = settled("INSERT INTO #dbccpage EXEC('DBCC TRACEON(3604) WITH NO_INFOMSGS;');\n",
                  "tsql", case)
    assert ("exec('DBCC" if case == "lower" else "EXEC('DBCC") in out


@pytest.mark.parametrize("case", ["lower", "upper"])
def test_a_create_table_with_textimage_on_passes_the_guard(case):
    """The text as the corpus has it (`written()` would upper-case `[varbinary](max)`, and the
    case would not fail where it did): `CREATE` and `ON` were cased by the carried path and
    refused by the guard."""
    sql = (
        "CREATE TABLE [dbo].[models](\n\t[model] [varbinary](max) NOT NULL\n)"
        " ON [PRIMARY] TEXTIMAGE_ON [PRIMARY];\n"
    )
    out = settled(sql, "tsql", case)
    assert ("create table" if case == "lower" else "CREATE TABLE") in out


@pytest.mark.parametrize("case", ["lower", "upper"])
def test_a_postgres_view_carried_around_its_clause_passes_the_guard(case):
    sql = "select 1;\ncreate materialized view copytest_mv as select 1 as id with no data;\n"
    out = settled(written(sql, case), "postgres", case)
    assert ("with no data" if case == "lower" else "WITH NO DATA") in out


@pytest.mark.parametrize("case", ["lower", "upper"])
def test_a_carried_statement_whose_words_the_guard_cannot_prove_stays_as_written(case):
    """A name is not cased, quoted or not, and never by the carried path alone: the guard
    that holds every other statement holds this one."""
    sql = "ALTER TABLE dbo.Orders CHECK CONSTRAINT FK_Orders;\n"
    out = settled(sql, "tsql", case)
    assert "dbo.Orders" in out and "FK_Orders" in out


@pytest.mark.parametrize("case", ["lower", "upper"])
def test_the_gate_reads_a_block_by_the_units_the_engine_lays_out(case):
    """A script `IF ... BEGIN` block is one statement of the engine's, cut at no `;`; its
    `PRINT`, `GOTO`, `THROW` and national strings are cased inside it."""
    sql = written(
        "if @@error <> 0 goto quit\n"
        "if @a = 1\nbegin\n    declare @v nvarchar(max);\n    print n'x';\n    throw;\n"
        "end\nelse\nbegin\n"
        "    begin try;\n        select round(1, 0);\n    end try\n    begin catch\n"
        "        print n'y';\n    end catch\nend\n",
        case,
    )
    settled(sql, "tsql", case)


@pytest.mark.parametrize("case", ["lower", "upper"])
def test_the_gate_reads_a_file_with_a_byte_order_mark_as_the_engine_does(case):
    """The engine reads the file without its mark; with it the splitter did not see the
    routine, and the gate cut the body at each `;`."""
    sql = "﻿" + written(
        "create procedure p @a int\nas\nbegin\n    set nocount on;\n"
        "    if @a = 0\n    begin\n        print n'x';\n        return -1;\n    end;\nend;\n",
        case,
    )
    settled(sql, "tsql", case)


@pytest.mark.parametrize("case", ["lower", "upper"])
@pytest.mark.parametrize("dialect", ["postgres", "redshift"])
def test_a_routines_header_as_is_cased_on_the_first_run_beside_a_kept_body_statement(dialect, case):
    """A body clause the parse cannot read keeps its words as written, and its `AS` once
    shielded the header's: it came out `AS $$` and the second run made it `as $$`."""
    sql = (
        "create or replace function f(a int, out r int)\nlanguage plpgsql as\n$$\nbegin\n"
        "    merge into t using (values ($1, $2)) as v(a, b) on t.a = v.a\n"
        "    when matched then delete returning merge_action(), t.* into r;\nend;\n$$;\n"
    )
    if case == "lower":  # keywords in the other case, names as they are
        for word in ("create", "or", "replace", "function", "int", "out", "language", "as"):
            sql = re.sub(rf"\b{word}\b", word.upper(), sql)
    out = settled(sql, dialect, case)
    assert ("\nas $$\n" if case == "lower" else "\nAS $$\n") in out


BLOCK = "IF @a = 1\nBEGIN\n    {}\nEND\n"
DBT = STYLES["lower"]


def lowered(sql: str) -> str:
    """`sql` with every keyword and name in lower case, as a layout that cased a name would."""
    return sql.lower()


@pytest.mark.parametrize(
    "name, source, output",
    [
        (
            "a block sqlglot cannot read: a word dropped",
            "WHILE (@x < 10)\nBEGIN\n    SELECT MyCol FROM t;\n    INSERT INTO t VALUES (@x)\n"
            "    SET @x = @x + 1\nEND\n",
            "while (@x < 10)\nbegin\n    select MyCol t;\n    insert into t values (@x)\n"
            "    set @x = @x + 1\nend\n",
        ),
        (
            "a block sqlglot cannot read: a name in lower case",
            "WHILE (@x < 10)\nBEGIN\n    SELECT MyCol FROM t;\n    INSERT INTO t VALUES (@x)\n"
            "    SET @x = @x + 1\nEND\n",
            "while (@x < 10)\nbegin\n    select mycol from t;\n    insert into t values (@x)\n"
            "    set @x = @x + 1\nend\n",
        ),
        (
            "a table named like a function",
            BLOCK.format("INSERT INTO Log (Msg) VALUES ('x');"),
            "if @a = 1\nbegin\n    insert into log (Msg) values ('x');\nend\n",
        ),
        (
            "a table named like a type",
            BLOCK.format("INSERT INTO Date (a) VALUES (1);"),
            "if @a = 1\nbegin\n    insert into date (a) values (1);\nend\n",
        ),
        (
            "a table created, named like a function",
            "IF NOT EXISTS (SELECT 1 FROM sys.tables) CREATE TABLE Log (a int);\n",
            "if not exists (select 1 from sys.tables) create table log (a int);\n",
        ),
        (
            "an alias named like a type",
            BLOCK.format("SELECT * FROM (SELECT 1 AS Date) AS d;"),
            "if @a = 1\nbegin\n    select * from (select 1 as date) as d;\nend\n",
        ),
        (
            "a column named Max",
            BLOCK.format("SELECT SUM(Max) FROM t;"),
            "if @a = 1\nbegin\n    select sum(max) from t;\nend\n",
        ),
        (
            "a column named Try",
            BLOCK.format("SELECT Try FROM t;"),
            "if @a = 1\nbegin\n    select try from t;\nend\n",
        ),
        (
            "a column named Throw",
            BLOCK.format("SELECT Throw FROM t;"),
            "if @a = 1\nbegin\n    select throw from t;\nend\n",
        ),
        (
            "a variable aliased Date",
            BLOCK.format("SELECT @x Date FROM t;"),
            "if @a = 1\nbegin\n    select @x date from t;\nend\n",
        ),
        ("a byte order mark dropped", "\ufeffSELECT 1;\n", "select 1;\n"),
        ("a byte order mark added", "SELECT 1;\n", "\ufeffselect 1;\n"),
    ],
)
def test_the_gate_still_reports_a_name_that_a_layout_cased(name, source, output):
    """The gate folds a word only where its position proves it a keyword; each of these is a
    name, or a file the gate cannot read, and a changed case there is a finding."""
    assert differential.token_change(source, output, "tsql", DBT), name


@pytest.mark.parametrize(
    "source, output",
    [
        (
            BLOCK.format("DECLARE @v VARCHAR(MAX);"),
            "if @a = 1\nbegin\n    declare @v varchar(max);\nend\n",
        ),
        (
            BLOCK.format("SELECT CAST(x AS Date) FROM t;"),
            "if @a = 1\nbegin\n    select cast(x as date) from t;\nend\n",
        ),
        (
            BLOCK.format("SELECT Round(x, 0) FROM t;"),
            "if @a = 1\nbegin\n    select round(x, 0) from t;\nend\n",
        ),
        (
            "BEGIN TRY\n    SELECT 1;\nEND TRY\nBEGIN CATCH\n    THROW;\nEND CATCH\n",
            "begin try\n    select 1;\nend try\nbegin catch\n    throw;\nend catch\n",
        ),
        (
            BLOCK.format("EXEC p @o = @o OUTPUT;"),
            "if @a = 1\nbegin\n    exec p @o = @o output;\nend\n",
        ),
    ],
)
def test_the_gate_folds_a_keyword_where_its_position_proves_it(source, output):
    assert differential.token_change(source, output, "tsql", DBT) is None


@pytest.mark.parametrize("case", ["lower", "upper"])
def test_the_n_of_a_national_string_is_kept_as_written_in_every_statement(case):
    """#393 (it followed the style under #334): in a standalone `PRINT` and in the statements
    of a block alike, the gate reading the block as one statement."""
    sql = ("IF serverproperty(N'p') = 0\nBEGIN\n    PRINT N'x';\n    PRINT n'y';\nEND\n"
           "PRINT N'z';\n")
    out = settled(sql, "tsql", case)
    assert re.findall(r"([Nn])'", out) == re.findall(r"([Nn])'", sql), out


@pytest.mark.parametrize("source, output", [
    (BLOCK.format("PRINT N'x';"), "if @a = 1\nbegin\n    print n'x';\nend\n"),
    (BLOCK.format("PRINT n'x';"), "IF @a = 1\nBEGIN\n    PRINT N'x';\nEND\n"),
])
def test_the_gate_refuses_a_changed_n_of_a_one_token_string(source, output):
    """#393: the `N` is kept as written, so the gate reads a changed one as a finding."""
    assert differential.token_change(source, output, "tsql", DBT)


@pytest.mark.parametrize("name, source, output", [
    ("a changed body", BLOCK.format("PRINT N'x';"),
     "if @a = 1\nbegin\n    print n'y';\nend\n"),
    ("a changed body's case", BLOCK.format("PRINT N'Abc';"),
     "if @a = 1\nbegin\n    print n'abc';\nend\n"),
    ("a respelt prefix letter", BLOCK.format("PRINT N'x';"),
     "if @a = 1\nbegin\n    print x'x';\nend\n"),
    ("a dropped prefix", BLOCK.format("PRINT N'x';"),
     "if @a = 1\nbegin\n    print 'x';\nend\n"),
    ("a bare word before a string", BLOCK.format("SELECT N 'x';"),
     "if @a = 1\nbegin\n    select n 'x';\nend\n"),
])
def test_the_gate_still_reports_a_respelt_prefix_or_body(name, source, output):
    assert differential.token_change(source, output, "tsql", DBT), name


SIMPLE = ("IF @s = N'g'\nBEGIN\n    PRINT N'h';\n    THROW 50000, N'k', 1;\nEND\n"
          "WHILE @s <> N'c' SET @s = N'd';\n")


@pytest.mark.parametrize("case", ["lower", "upper"])
@pytest.mark.parametrize("sql", [SIMPLE, SIMPLE.replace("N'", "n'")])
def test_the_n_is_kept_in_a_simple_comparison_and_a_throw(sql, case):
    """A block sqlglot cannot read whole (here by `THROW`) keeps every `N` as written too."""
    out = settled(sql, "tsql", case)
    assert re.findall(r"([Nn])'", out) == re.findall(r"([Nn])'", sql), out


@pytest.mark.parametrize("name, source, output", [
    ("an alias named Try after a CASE's END",
     BLOCK.format("SELECT CASE WHEN a = 1 THEN 1 END Try FROM t;"),
     "if @a = 1\nbegin\n    select case when a = 1 then 1 end try from t;\nend\n"),
    ("an alias named Catch after a CASE's END",
     BLOCK.format("SELECT CASE WHEN a = 1 THEN 1 END Catch FROM t;"),
     "if @a = 1\nbegin\n    select case when a = 1 then 1 end catch from t;\nend\n"),
    ("a column named Max in CHAR()", BLOCK.format("SELECT CHAR(Max) FROM t;"),
     "if @a = 1\nbegin\n    select char(max) from t;\nend\n"),
    ("a column named Max in NCHAR()", BLOCK.format("SELECT NCHAR(Max) FROM t;"),
     "if @a = 1\nbegin\n    select nchar(max) from t;\nend\n"),
    ("a statistics target named Log", BLOCK.format("UPDATE STATISTICS Log (ix_a);"),
     "if @a = 1\nbegin\n    update statistics log (ix_a);\nend\n"),
    ("an alias named Log before table hints", BLOCK.format("SELECT * FROM Orders Log (NOLOCK);"),
     "if @a = 1\nbegin\n    select * from Orders log (NOLOCK);\nend\n"),
])
def test_the_gate_reports_a_name_in_a_position_that_only_looks_like_a_keyword(name, source, output):
    assert differential.token_change(source, output, "tsql", DBT), name


@pytest.mark.parametrize("source, output", [
    ("BEGIN TRY\n    SELECT CASE WHEN a = 1 THEN 1 END;\nEND TRY\n"
     "BEGIN CATCH\n    THROW;\nEND CATCH\n",
     "begin try\n    select case when a = 1 then 1 end;\nend try\n"
     "begin catch\n    throw;\nend catch\n"),
    (BLOCK.format("SELECT CAST(x AS VARCHAR(MAX));"),
     "if @a = 1\nbegin\n    select cast(x as varchar(max));\nend\n"),
])
def test_the_gate_still_folds_where_the_position_proves_a_keyword(source, output):
    assert differential.token_change(source, output, "tsql", DBT) is None


@pytest.mark.parametrize("name, source, output", [
    ("a derived table named Log with a column list",
     BLOCK.format("SELECT * FROM (VALUES (1)) Log (a);"),
     "if @a = 1\nbegin\n    select * from (values (1)) log (a);\nend\n"),
    ("a derived table named Count with a column list",
     BLOCK.format("SELECT * FROM (SELECT 1 x) Count (a);"),
     "if @a = 1\nbegin\n    select * from (select 1 x) count (a);\nend\n"),
    ("a derived table named Date with a column list",
     BLOCK.format("SELECT * FROM (VALUES (1)) Date (a);"),
     "if @a = 1\nbegin\n    select * from (values (1)) date (a);\nend\n"),
    ("a derived table named Int with a column list",
     BLOCK.format("SELECT * FROM (VALUES (1)) Int (a);"),
     "if @a = 1\nbegin\n    select * from (values (1)) int (a);\nend\n"),
    ("a derived table named Log, as alias",
     BLOCK.format("SELECT * FROM (VALUES (1)) AS Log (a);"),
     "if @a = 1\nbegin\n    select * from (values (1)) as log (a);\nend\n"),
    ("a procedure named Throw, run with a number",
     BLOCK.format("EXEC Throw 1;"), "if @a = 1\nbegin\n    exec throw 1;\nend\n"),
    ("a procedure named Throw, run with a variable",
     BLOCK.format("EXEC Throw @x;"), "if @a = 1\nbegin\n    exec throw @x;\nend\n"),
    ("a procedure named Throw, run with EXECUTE",
     BLOCK.format("EXECUTE Throw 1;"), "if @a = 1\nbegin\n    execute throw 1;\nend\n"),
    ("a table function named Date, applied",
     BLOCK.format("SELECT * FROM t CROSS APPLY Date(t.a) x;"),
     "if @a = 1\nbegin\n    select * from t cross apply date(t.a) x;\nend\n"),
    ("a table function named Date, applied with a number",
     BLOCK.format("SELECT * FROM t CROSS APPLY Date(1) x;"),
     "if @a = 1\nbegin\n    select * from t cross apply date(1) x;\nend\n"),
    ("a table function named Int, applied with a number",
     BLOCK.format("SELECT * FROM t OUTER APPLY Int(1, 2) x;"),
     "if @a = 1\nbegin\n    select * from t outer apply int(1, 2) x;\nend\n"),
    ("a CTE named NoWait, after a RAISERROR",
     BLOCK.format("RAISERROR('x', 1, 1);\n    WITH NoWait AS (SELECT 1 a) SELECT 2;"),
     "if @a = 1\nbegin\n    raiserror('x', 1, 1);\n    with nowait as (select 1 a) select 2;"
     "\nend\n"),
    ("a CTE named Log, with no RAISERROR",
     BLOCK.format("WITH Log AS (SELECT 1 a) SELECT 2;"),
     "if @a = 1\nbegin\n    with log as (select 1 a) select 2;\nend\n"),
    ("a table named Log in the statement after a RAISERROR, with no ;",
     BLOCK.format("RAISERROR('x', 1, 1) WITH NOWAIT\n    SELECT 1 FROM Log"),
     "if @a = 1\nbegin\n    raiserror('x', 1, 1) with nowait\n    select 1 from log\nend\n"),
    ("a column named Log in a RAISERROR's arguments",
     BLOCK.format("RAISERROR('x', 1, 1, Log) WITH NOWAIT;"),
     "if @a = 1\nbegin\n    raiserror('x', 1, 1, log) with nowait;\nend\n"),
    ("a table function named Text, applied",
     BLOCK.format("SELECT * FROM t OUTER APPLY Text(t.a) x;"),
     "if @a = 1\nbegin\n    select * from t outer apply text(t.a) x;\nend\n"),
    ("a function named Money, called with a column",
     BLOCK.format("SELECT Money(a) FROM t;"),
     "if @a = 1\nbegin\n    select money(a) from t;\nend\n"),
    ("a function named Date, called with an expression",
     BLOCK.format("SELECT Date(a, 1) FROM t;"),
     "if @a = 1\nbegin\n    select date(a, 1) from t;\nend\n"),
])
def test_the_gate_reports_a_name_in_an_alias_a_call_or_an_exec_position(name, source, output):
    """Round 3: an alias with a column list, a procedure run by `EXEC` and a function called by
    its own name look like a built-in's call or a `THROW`; a changed case there is a finding."""
    assert differential.token_change(source, output, "tsql", DBT), name


@pytest.mark.parametrize("source, output", [
    (BLOCK.format("SELECT * FROM (VALUES (1)) AS v (a) WHERE Round(a, 0) = 1;"),
     "if @a = 1\nbegin\n    select * from (values (1)) as v (a) where round(a, 0) = 1;\nend\n"),
    (BLOCK.format("SELECT a, Round(a, 0) FROM t;"),
     "if @a = 1\nbegin\n    select a, round(a, 0) from t;\nend\n"),
    (BLOCK.format("RAISERROR('x', 1, 1) WITH NOWAIT, LOG;"),
     "if @a = 1\nbegin\n    raiserror('x', 1, 1) with nowait, log;\nend\n"),
    (BLOCK.format("RAISERROR('x', 1, 1) WITH SETERROR;\n    RETURN;"),
     "if @a = 1\nbegin\n    raiserror('x', 1, 1) with seterror;\n    return;\nend\n"),
    (BLOCK.format("EXEC p @x;\n    THROW 50000, 'x', 1;"),
     "if @a = 1\nbegin\n    exec p @x;\n    throw 50000, 'x', 1;\nend\n"),
    (BLOCK.format("ALTER TABLE t ALTER COLUMN c VARCHAR(20) NOT NULL;"),
     "if @a = 1\nbegin\n    alter table t alter column c varchar(20) not null;\nend\n"),
    (BLOCK.format("ALTER TABLE t ALTER COLUMN c DECIMAL(10, 2) NOT NULL;"),
     "if @a = 1\nbegin\n    alter table t alter column c decimal(10, 2) not null;\nend\n"),
])
def test_the_gate_still_folds_a_call_a_throw_and_a_sized_type_where_the_position_proves_them(
        source, output):
    assert differential.token_change(source, output, "tsql", DBT) is None, output


@pytest.mark.parametrize("name, source, output", [
    ("a table named Log, in a block sqlglot cannot read",
     "IF EXISTS (SELECT 1 FROM Log) THROW 50000, 'x', 1;\n",
     "if exists (select 1 from log) throw 50000, 'x', 1;\n"),
    ("a table named Log, in a block with a statement before it",
     "IF EXISTS (SELECT 1 FROM Log) THROW 50000, 'x', 1;\nSELECT 1;\n",
     "if exists (select 1 from log) throw 50000, 'x', 1;\nselect 1;\n"),
])
def test_the_gate_checks_a_statement_sqlglot_cannot_read_instead_of_skipping_it(
        name, source, output):
    assert differential.token_change(source, output, "tsql", DBT), name


def renamed(sql: str) -> str:
    """`sql` with only the names `Log`, `Nowait` and `SetError` in lower case, so a finding is
    about them and not about another word the layout cased."""
    return re.sub(r"\b(?:Log|Nowait|SetError)\b", lambda m: m.group().lower(), sql)


WRAPPERS = {
    "IF": BLOCK,
    "WHILE": "WHILE @a = 1\nBEGIN\n    {}\nEND\n",
    "ELSE": "IF @a = 1\n    SELECT 1;\nELSE\nBEGIN\n    {}\nEND\n",
}
wrapper = pytest.mark.parametrize("wrap", WRAPPERS.values(), ids=WRAPPERS.keys())


@wrapper
@pytest.mark.parametrize("first", [
    "SELECT 1",
    "RAISERROR('x', 1, 1) WITH NOWAIT",
    "EXEC p WITH RECOMPILE",
    "SELECT 1 FROM t OPTION (RECOMPILE)",
    "SELECT a FROM t FOR XML PATH('')",
    "DBCC CHECKDB WITH NO_INFOMSGS",
    "WAITFOR DELAY '00:00:01'",
    "BULK INSERT Log FROM 'f'",
])
def test_the_gate_reports_a_name_after_a_first_chunk_that_holds_two_statements(wrap, first):
    """sqlglot parses the first statement of an IF, WHILE or ELSE body without checking that its
    chunk is used up, so a second statement with no `;` before it is dropped from the tree and
    the whole-block comparison treats `Log` as a keyword; a block is also read piece by piece."""
    source = wrap.format(first + "\n    SELECT Log FROM t;")
    assert differential.token_change(source, renamed(source), "tsql", DBT)


@wrapper
@pytest.mark.parametrize("first", [
    "SELECT 1",
    "RAISERROR('x', 1, 1) WITH NOWAIT",
    "EXEC p WITH RECOMPILE",
    "SELECT 1 FROM t OPTION (RECOMPILE)",
    "SELECT a FROM t FOR XML PATH('')",
    "WAITFOR DELAY '00:00:01'",
])
def test_the_gate_still_folds_a_keyword_after_a_first_chunk_that_holds_two_statements(wrap, first):
    tail = "SELECT a, Log(a) FROM t WHERE a IS NOT NULL;"
    source = wrap.format(f"{first}\n    {tail}")
    output = wrap.format(f"{first}\n    {tail.lower()}")
    assert differential.token_change(source, output, "tsql", DBT) is None


@wrapper
@pytest.mark.parametrize("name, tail", [
    ("a column after a comma in a later SELECT", "SELECT a, Log FROM t;"),
    ("a column named Nowait after a comma", "SELECT a, Nowait FROM t;"),
    ("a column named SetError after a comma", "SELECT a, SetError FROM t;"),
    ("a column after a comma in ORDER BY", "SELECT a FROM t ORDER BY a, Log;"),
    ("a column after a comma in GROUP BY", "SELECT a FROM t GROUP BY a, Log;"),
    ("a column after a comma in SET", "UPDATE t SET a = 1, Log = 2;"),
    ("a table after a comma in FROM", "SELECT * FROM a, Log;"),
])
@pytest.mark.parametrize("raiserror", [
    "SELECT 1;\n    RAISERROR('x', 1, 1)\n    ",
    "SELECT 1;\n    RAISERROR('x', 1, 1) WITH NOWAIT\n    ",
    "RAISERROR('x', 1, 1)\n    ",
])
def test_the_gate_folds_a_raiserror_option_only_in_its_own_with_list(
        wrap, name, tail, raiserror):
    """A RAISERROR with no `;` after it runs into the next statement; a word after a comma
    there is that statement's, not one of the RAISERROR's options."""
    source = wrap.format(raiserror + tail)
    assert differential.token_change(source, renamed(source), "tsql", DBT), name


@wrapper
@pytest.mark.parametrize("options", ["NOWAIT", "NOWAIT, LOG", "LOG, SETERROR, NOWAIT", "SETERROR"])
def test_the_gate_still_folds_the_options_of_a_raiserror(wrap, options):
    source = wrap.format(f"RAISERROR('x', 1, 1) WITH {options}\n    SELECT a FROM t;")
    assert differential.token_change(source, lowered(source), "tsql", DBT) is None


@pytest.mark.parametrize("case", ["lower", "upper"])
@pytest.mark.parametrize("sql", [
    "IF EXISTS (SELECT 1 FROM Log) THROW 50000, 'x', 1;\n",
    "IF EXISTS (SELECT 1 FROM Log) THROW 50000, N'x', 1;\nSELECT 1;\n",
    "IF @@ERROR = 3702\n    RAISERROR('x', 127, 127) WITH NOWAIT, LOG;\n",
])
def test_the_engines_own_output_for_a_statement_sqlglot_cannot_read_passes_the_gate(sql, case):
    """The pieces the gate now compares as raw text are what the engine wrote: its case of the
    keywords is not a finding, in either style."""
    if case == "upper":     # the keywords in the other case than the style writes
        sql = re.sub(r"\b(?:IF|EXISTS|SELECT|FROM|THROW|RAISERROR|WITH|NOWAIT|LOG)\b",
                     lambda m: m.group().lower(), sql)
    settled(sql, "tsql", case)
