"""The differential backstop on T-SQL: the `GO` lines are compared (#379), and a block
sqlglot cannot read whole folds the keywords their positions prove (#384)."""
import dataclasses
import importlib.util
import pathlib
import re
import time

import pytest

from sqlalign.formatter import format_sql
from sqlalign.style import PRESETS, preset_style

ROOT = pathlib.Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("differential", ROOT / "tools" / "differential.py")
differential = importlib.util.module_from_spec(spec)
spec.loader.exec_module(differential)

CASES = ("upper", "lower")


def findings(source: str) -> dict[str, str]:
    """What the backstop finds in the engine's own output, per preset and keyword case."""
    found = {}
    for preset in sorted(PRESETS):
        for case in CASES:
            style = dataclasses.replace(preset_style(preset), keyword_case=case)
            output = format_sql(source, "tsql", style).text
            if change := differential.token_change(source, output, "tsql", style):
                found[f"{preset}/{case}"] = change
    return found


# ---- #379: GO lines

TWO = "select 1\n{}\nselect 2\n"


@pytest.mark.parametrize("go", ["GO", "go", "GO 1", "GO 5", "GO 5 -- note", "  Go   5  ",
                                "GO;", "go 5 ;"])
def test_the_engines_own_go_line_is_not_a_change(go):
    assert findings(TWO.format(go)) == {}


@pytest.mark.parametrize("source", [
    "GO\nGO\nselect 1\nGO",
    "if @a = 1\nbegin\n    select 1\nend\nGO 3\nselect 2\n",
    "create procedure p as\nselect 1\nGO 2\n",
    "select 'x\nGO 9\n' /* y\nGO 8 */\nGO 2\nselect 1\n",
    "\ufeffGO 2\nselect 1\n",
])
def test_go_lines_in_scripts_are_not_a_change(source):
    assert findings(source) == {}


@pytest.mark.parametrize(("written", "output"), [
    ("GO 5", "GO"), ("GO", "GO 5"), ("GO 5", "GO 50"), ("GO 1", "GO"), ("GO", "GO 1"),
    ("GO 5 -- note", "GO -- note"), ("GO;", "GO"), ("GO", "GO;"), ("GO 05", "GO 5"),
])
@pytest.mark.parametrize("source", [
    "select 1;\n{}\nselect 2;\n",
    "if @a = 1 set @b = 1\n{}\nselect 2\n",
    "if @a = 1 waitfor delay '1' insert into t values (1)\n{}\nselect 2\n",
])
def test_a_changed_go_count_or_semicolon_is_found(source, written, output):
    found = differential.token_change(source.format(written), source.format(output), "tsql")
    assert found.startswith("GO line 1 changed:")


@pytest.mark.parametrize("output", [
    "select 1\nselect 2\nGO\n",           # to another place
    "GO\nselect 1\nselect 2\n",
])
def test_a_moved_go_line_is_found(output):
    found = differential.token_change("select 1\nGO\nselect 2\n", output, "tsql")
    assert found == "GO line 1 ('GO') moved between batches"


@pytest.mark.parametrize(("output", "count"), [
    ("select 1\nselect 2\n", 0),
    ("select 1\nGO\nGO\nselect 2\n", 2),
    ("select 1 GO\nselect 2\n", 0),
])
def test_a_dropped_or_added_go_line_is_found(output, count):
    found = differential.token_change("select 1\nGO\nselect 2\n", output, "tsql")
    assert found == f"the file has 1 GO lines in the input and {count} in the output"


@pytest.mark.parametrize("hidden", [
    "select 'a\nGO 5\nb'", "select 'a\n' go", "select [a\nGO 5\n]", 'select "a\nGO 5\n"',
    "/* /* */\nGO 5\n*/ select 1", "select 1 -- ' /*", "select '--' /* ' */",
    "select [a]]\nGO 5\nb]", "select a, /* c */ go from t", "select a,\ngo /* y */\nfrom t",
    "select a, /* c\n */ go\nfrom t", "select a,\ngo /* y\n */ from t",
])
def test_a_go_inside_a_string_name_or_comment_is_no_separator(hidden):
    assert differential._batch_separators(hidden + "\n") == []
    assert [said for _, said in differential._batch_separators(hidden + "\nGO 7\n")] == ["GO 7"]


@pytest.mark.parametrize("source", [
    "select a, /* c */ go from t\n",
    "select a,\ngo /* y */\nfrom t\n",
])
def test_a_column_named_go_beside_a_comment_is_no_separator(source):
    assert findings(source) == {}


def test_nothing_inside_an_unfinished_comment_is_a_separator():
    assert differential._batch_separators("select 1 /* a\nGO 5\n") == []


def test_a_go_line_is_read_with_the_blanks_before_it():
    assert differential._batch_separators(" \t GO 5 \r\n") == [(0, "GO 5")]


def test_a_go_moved_between_words_is_found():
    found = differential.token_change("select a\nGO\nselect b\n", "select a\nselect b\nGO\n",
                                      "tsql")
    assert found == "GO line 1 ('GO') moved between batches"


def test_a_long_line_of_blanks_after_go_is_read_at_once():
    started = time.monotonic()
    assert differential._batch_separators("GO" + " " * 300_000 + "x\n") == []
    assert time.monotonic() - started < 2


def test_go_is_only_a_separator_in_tsql():
    assert differential.token_change("select 1 as\ngo\n;\n", "SELECT 1 AS go;\n",
                                     "postgres") is None


# ---- #384: keyword positions in a block sqlglot cannot read whole

BODIES = [
    "set nocount on insert into t (a) values (1)",
    "set ansi_nulls off insert into t values (1)",
    "set statistics io on select 1",
    "waitfor delay '00:00:01' print 'hi'",
    "waitfor time '22:00' print 'hi'",
    "begin tran select top 1 @v = name from sys.objects order by name",
    "merge t using u on t.a = u.a when matched then update set b = 1; commit tran;",
    "merge into #t using u on #t.a = u.a when matched and #t.a > 1 then delete"
    " when not matched by target then insert (a) values (1)"
    " when not matched by source then delete;",
    "merge t as x using (select 1 a) u on x.a = u.a when matched then delete;",
    "merge #t as x using u on x.a = u.a when matched then delete;",
    "merge dbo.t x using u on x.a = u.a when not matched then insert (a) values (u.a);",
    "select * from t cross apply f(t.a) x outer apply (select 1 y) z",
    "select * from t with (nolock) join u with (updlock, rowlock) on 1 = 1",
    "select datediff(day, a, b), dateadd(month, 1, a), datepart(yy, a) from t",
    "set @x = (select max(a), min(b) from t)",
    "create table t (a [nvarchar](max) not null, b varchar(max)) select max(a) from t",
    "begin try select max(a) from t end try begin catch select max(b) from t end catch",
]


@pytest.mark.parametrize("fold", [str.lower, str.upper])
@pytest.mark.parametrize("block", ["if @x = 1 {}\n", "begin\n    {}\nend\n"])
@pytest.mark.parametrize("body", BODIES)
def test_the_engines_case_of_a_keyword_in_a_block_is_not_a_change(body, block, fold):
    assert findings(fold(block.format(body))) == {}


@pytest.mark.parametrize("source", [
    "if @a = 1 merge t using u on t.a = u.a when matched then update set b = 1; commit tran;\r\n",
    "if (select max(a) from t) > 1 print 'x'\n",
])
def test_the_tickets_scripts_have_no_finding(source):
    assert findings(source) == {}


# Each <<name>> is a user's, spelled like a word folded above, in a place that is not that
# word's. The fold is asked itself: the guard lets some of these move (a datepart's case).
PLACES = [
    "create statistics <<s>> on t (a)",
    "select * from openrowset(bulk 'f') with (<<Customers>>)",
    "select datepart(<<Other>>, d) from t",
    "select datepart(<<day>>) from t",
    # table hints: a lone word in WITH
    "select * from openxml(@h, '/a', 1) with (<<Customers>>)",
    "select * from openxml(@h, '/a', 1) with (<<Snapshot>>)",
    "select * from openjson(@j) with (<<Name>> int, <<Code>> int)",
    "insert into [With] (<<Name>>, <<b>>) values (1, 2)",
    "insert into [With] (<<NoLock>>, b) values (1, 2)",
    'insert into "With" (<<NoLock>>, b) values (1, 2)',
    "select <<nolock>> from t",
    "select a, <<nolock>>, b from t",
    "select coalesce(a, <<nolock>>) from t",
    "select a from t with (index = <<nolock>>)",
    "with c (<<nolock>>) as (select 1) select * from c",
    "with <<Rowlock>> (a) as (select 1) select * from <<Rowlock>>",
    "insert into t with (tablock) (<<NoLock>>, <<b>>) values (1, 2)",
    # dateparts: column lists
    "insert into <<DateName>> (<<Year>>, <<Name>>) values (1, 2)",
    "insert <<DateName>> (<<Year>>, Name) values (1, 2)",
    "insert into [DateName] (<<Year>>, <<Name>>) values (1, 2)",
    "insert into dbo.DateName (<<Year>>, Name) values (1, 2)",
    "insert into #DatePart (<<Year>>, <<Q>>) values (1, 2)",
    "insert into ##DatePart (<<Year>>, Q) values (1, 2)",
    "insert into @DatePart (<<Year>>, Q) values (1, 2)",
    "with <<DatePart>> (<<Year>>, <<Q>>) as (select 1, 2) select * from DatePart",
    "with c as (select 1 a), <<DatePart>> (<<Year>>, Q) as (select 1, 2) select * from c",
    "select * from (values (1, 2)) <<DatePart>> (<<Year>>, <<Q>>)",
    "select * from (values (1, 2)) as <<DatePart>> (<<Year>>, Q)",
    "select * from t <<DatePart>> (<<Year>>, Q)",
    "create index i on <<DatePart>> (<<Year>>, <<Q>>)",
    "create unique clustered index i on <<DateName>> (<<Year>>, Q)",
    "create table t (a int references <<DatePart>> (<<Year>>, Q))",
    "create table <<DatePart>> (<<Year>>, Q)",
    "create view <<DatePart>> (<<Year>>, Q) as select 1, 2",
    "alter table t add foreign key (a, b) references <<DateName>> (<<Year>>, Q)",
    "grant select on object::DateName (<<Year>>, Q) to u",
    "create statistics s on <<DateName>> (<<Year>>, Q)",
    "merge t using u on 1 = 1 when not matched then insert (<<Day>>, b) values (1, 2);",
    "select coalesce(<<day>>, 1) from t",
    "select datediff(dd, <<day>>, b) from t",
    "select dbo.f(<<day>>, 1) from t",
    "select datepart(dd, <<Month>>) from t",
    # neighbours that are strings, quoted names, variables
    "select 'Set' <<Kind>> from t",
    "select [Set] <<Kind>> from t",
    'select "Set" <<Kind>> from t',
    "select N'Set' <<Kind>> from t",
    "select @set <<Kind>> from t",
    "select a from #set <<Kind>>",
    "select a from ##set <<Kind>>",
    "select a from dbo.set <<Kind>>",
    "select 'Statistics' <<Kind>> from t",
    "set @x = 1 select [set] statistics, <<Kind>> from t",
    "select 'cross' <<Apply>> from t",
    "select [outer] <<Apply>> from t",
    "select @cross <<Apply>> from t",
    "select 'waitfor' <<Time>> from t",
    "select @waitfor <<Time>> from t",
    "select [waitfor] <<Delay>> from t",
    "select a from #waitfor <<Delay>>",
    "select 'by' <<source>>, 1 <<target>> from t",
    "select case 'when' when 'x' then 1 end <<matched>> from t",
    "merge t using u on 1 = 1 when matched then update set a = 'when' + [when] <<matched>>;",
    "select 'merge' <<using>> from t",
    # MERGE and USING
    "select * from a inner merge join b <<Using>> on a.x = 1",
    "select * from a left merge join b as <<Using>> on a.x = 1",
    "merge into x <<Using>> using u on 1 = 1 when matched then delete;",
    "merge t using <<Using>> u on 1 = 1 when matched then delete;",
    "merge t using u <<Using>> on 1 = 1 when matched then delete;",
    "merge t <<using>> <<using>> u on 1 = 1 when matched then delete;",
    "merge t using u on t.<<a>> = <<using>> when matched then delete;",
    "merge t using u on <<matched>> = 1 when matched then delete;",
    "merge t using u on <<source>> = <<target>> when matched then delete;",
    "merge t using u on 1 = 1 when matched and <<source>> = 1 then delete;",
    "merge t using u on 1 = 1 when matched and <<target>> = 1 then delete;",
    "merge t using u on 1 = 1 when matched then update set a = case when <<matched>> "
    "= 1 then 2 end;",
    "merge t using u on 1 = 1 when matched then update set a = case b when <<matched>> then 2 end;",
    "select case b when <<matched>> then 1 end from t",
    # SET and STATISTICS
    "update t set <<nocount>> = 1",
    "update t set <<nocount>> += 1",
    "update t set <<nocount>>.write('a', 0, 1)",
    "update t set a = 1, <<ansi_nulls>> = 2",
    "set @x = 1 select <<nocount>> on_hand from t",
    "select statistics, <<io>> on_hand from t",
    "update statistics <<T>> with fullscan",
    "update statistics <<Io>> <<Ix>>",
    # WAITFOR, APPLY, plain names
    "select <<delay>>, b from t",
    "select a from t where <<time>> = 1",
    "waitfor delay @<<d>>",
    "select <<apply>> from t",
    "select * from t cross join u <<apply>>",
    "select <<using>> from t",
    "waitfor <<other>> '1'",
    "select * from openrowset(bulk 'f') with (<<NoLock>> int, b int)",
    "select DateName + <<Day>>, b from t",
    # MAX
    "select cast(a as varchar) <<max>> from t",
    "select * from (select cast(a as varchar) <<max>>) x",
    "select a from t where <<max>> = 1",
    "select * from (values (1)) <<max>> (a)",
    "insert into <<Max>> (a) values (1)",
    "insert <<Max>> (a) values (1)",
    "insert into [x] (<<Max>>) values (1)",
    "select * from a, <<Max>> (nolock)",
    "select * from a, <<Max>> (1)",
    "select * from a, <<Max>> (index(ix))",
    "select * from a, <<Max>> (nolock, rowlock)",
    "select * from <<Max>> (nolock)",
    "select * from a join <<Max>> (nolock) on 1 = 1",
    "create index i on <<Max>> (a)",
    "create type <<Max>> (a int)",
    "create aggregate <<Max>> (@v int) returns int",
    "grant select on object::<<Max>> (a) to u",
    "with <<Max>> (a) as (select 1) select * from <<Max>>",
    "with c as (select 1 a), <<Max>> (a) as (select 1) select * from c",
    "select 'x' <<Max>> from t",
    "create table <<Max>> (a int)",
    "exec <<Max>> (1)",
    "create table t (a int references <<Max>> (a))",
    "select * from t <<Max>> (a)",
    # hints as names elsewhere
    "select * from t as <<NoLock>>",
    "insert into <<NoLock>> (a, b) values (1, 2)",
]


def places():
    return [pytest.param(body, at, id=f"{body}#{at}")
            for body in PLACES for at in range(body.count("<<"))]


@pytest.mark.parametrize(("body", "at"), places())
def test_a_name_in_another_position_is_held_to_its_case(body, at):
    name = list(re.finditer(r"<<(\w+)>>", body))[at]
    head, tail = (re.sub(r"<<|>>", "", part) for part in (body[:name.start()], body[name.end():]))
    for shape in ("if @x = 1\n{}\n", "begin\n    {}\nend\n", "if @x = 1 {}\n"):
        for fold, other in ((str.lower, str.upper), (str.upper, str.lower)):
            start, after = fold(shape).split("{}")
            before = start + fold(head)
            written = before + fold(name[1]) + fold(tail) + after
            recased = before + other(name[1]) + fold(tail) + after
            assert differential._keywords_upper(written) != differential._keywords_upper(recased)


def test_the_first_argument_of_a_users_function_is_not_a_datepart():
    # The guard itself lets this one move, so the fold is asked directly.
    written = "select dbo.datepart(day, 1), datepart(day, d)\n"
    assert differential._keywords_upper(written) == (
        "SELECT dbo.datepart(day, 1), DATEPART(DAY, d)\n")
