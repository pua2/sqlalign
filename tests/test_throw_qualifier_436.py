"""A column qualified by an alias named `throw` does not split the statement (#436).

`THROW` is not reserved in T-SQL. It is the statement with arguments, or bare where a statement can
begin (a `CATCH` block counts anywhere in it); anywhere else it is a name.
"""
import pytest
from test_hint_named_table_383 import CASES, fmt

from sqlalign.splitter import tsql_pieces
from sqlalign.style import PRESETS


@pytest.mark.parametrize("sql", [
    "delete from t output Throw.a;", "delete from t output throw . a;",
    "delete from t output throw /* c */ .a;", "delete from t output throw\n.a;",
    "select 1 where x = 1 order by y, throw.a;", "if @x = 1 delete from t output throw.a;",
    "select a,\nthrow.b from t;", "update t set a = 1, b = throw.b from t;"])
def test_the_splitter_does_not_cut(sql):
    assert "".join(tsql_pieces(sql)) == sql
    assert not any(piece.lstrip().lower().startswith("throw") for piece in tsql_pieces(sql))


@pytest.mark.parametrize("sql", [
    "select 1 throw 50000, 'x', 1;", "select 1\nthrow @n, @m, 1;"])
def test_a_throw_statement_still_splits(sql):
    assert len(tsql_pieces(sql)) == 2


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("sql", [
    "delete from t output Throw.a;", "delete from t output Throw.a, throw.b;",
    "if @x = 1 delete from t output Throw.a;"])
def test_the_output_list_is_laid_out(preset, keyword_case, sql):
    out = fmt(sql, preset, keyword_case)
    assert not out.declines, out.declines
    assert "Throw.a" in out.text
    assert not any(line.startswith("Throw.") for line in out.text.splitlines())
    assert fmt(out.text, preset, keyword_case).text == out.text


def test_the_ticket_repro():
    assert fmt("delete from t output Throw.a;\n").text == "DELETE FROM t\nOUTPUT Throw.a;\n"


@pytest.mark.parametrize("preset", sorted(PRESETS))
@pytest.mark.parametrize("keyword_case", CASES)
@pytest.mark.parametrize("sql", [
    "select a from {n}", "select a from t {n}", "select a from t {n};", "select a {n} from t;",
    "select a from t {n} where a = 1", "select {n}.a, b from t {n};",
    "select a from t {n}\nselect 2", "select a from t {n}\ngo\nselect 2",
    "update t set a = 1 from t join u {n} on {n}.id = t.id;",
    "update t set a = 1 output {n}.a from t join u {n} on {n}.id = t.id;",
    "begin select a from t {n} end", "if exists (select 1 from t) select a from t {n}",
    "begin try select 1 end try begin catch select a from t {n} where a = 1 end catch"])
def test_a_name_called_throw_reads_as_any_other_name(preset, keyword_case, sql):
    ordinary = fmt(sql.format(n="zzzzz"), preset, keyword_case)
    out = fmt(sql.format(n="throw"), preset, keyword_case)
    assert out.text == ordinary.text.replace("zzzzz", "throw")
    assert [d.reason for d in out.declines] == [d.reason for d in ordinary.declines]


CATCH = "begin try select 1 end try begin catch {body} end catch"


@pytest.mark.parametrize("body", [
    "throw", "throw;", "rollback throw", "rollback\nthrow;", "print 'x' throw",
    "set @a = 1\nthrow", "select 1; select 2\nthrow", "exec p @x throw",
    "if @@trancount > 0 rollback; throw", "if @x = 1 throw else print 'a'",
    "set @a = 1 throw 50000, 'x', 1", "begin set @a = 1 throw end",
    "begin try select 2 end try begin catch print 'y' end catch set @a = 1 throw"])
def test_a_throw_in_a_catch_block_without_a_semicolon_is_a_statement(body):
    out = fmt(CATCH.format(body=body) + "\n")
    assert not out.declines, out.declines
    lines = [line.strip().rstrip(";") for line in out.text.splitlines()]
    assert any(line == "THROW" or line.startswith("THROW ") for line in lines), out.text
    assert fmt(out.text).text == out.text


@pytest.mark.parametrize("sql", [
    "if @x = 1 throw", "while @x = 1 throw", "if @x = 1 print 'a' else throw",
    "begin throw end"])
def test_a_bare_throw_where_a_statement_begins(sql):
    out = fmt(sql + "\n")
    assert not out.declines, out.declines
    assert "THROW" in out.text


def test_a_catch_block_does_not_outlast_its_end():
    sql = "begin catch print 'x' end catch select a from t throw"
    assert "".join(tsql_pieces(sql)) == sql
    assert not any(piece.strip() == "throw" for piece in tsql_pieces(sql))


@pytest.mark.parametrize("sql", [
    "begin throw end", "begin try throw end try", "begin try select 1 end try throw",
    "begin catch end catch throw"])
def test_a_bare_throw_after_a_block_word_is_cut(sql):
    assert any(piece.split()[0] == "throw" for piece in tsql_pieces(sql))
