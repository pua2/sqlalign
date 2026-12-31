"""#404, #402 and #399 (1.8): body statements the reader did not place, and a comment before INTO.

1. #404: a lower case `fetch c into x;` made the census read the rest of the statement as one
   string, so the whole function was passed through. FETCH is laid out and cased like the
   other statements, in Postgres functions and Redshift procedures, whatever case it was
   written in; the cursor and the variables keep theirs.
2. #402: a body statement the reader has no grammar for was kept as written with no word said.
   Each is cased, or declined by name and counted (`--report`, `--max-declines`).
3. #399: a `--` note between the last selected item and INTO swallowed the INTO, and the
   statement was declined as "a sqlalign bug". INTO takes its own row; the note stays on its item.

Every case holds the invariants: no internal error and no safety decline, a fixed point, the
words of the input in the order of the input, in every preset and every keyword case. All SQL
is generic.
"""
import re

import pytest
from test_internal_errors_396 import words

from sqlalign.cli import main
from sqlalign.formatter import Decline, format_sql
from sqlalign.style import PRESETS, preset_style

CASES = ["upper", "lower", "capitalize", "preserve"]
EVERY = [(name, case) for name in sorted(PRESETS) for case in CASES]
DIALECTS = ["postgres", "redshift"]
ON = {"format_script_bodies": True}


def run(sql: str, dialect: str, name: str = "house", case: str = "upper", **settings):
    """The result, after checking: no internal error and no safety decline, a fixed point, the
    same words in the same order."""
    style = preset_style(name, keyword_case=case, **ON, **settings)
    result = format_sql(sql, dialect, style)
    assert not [d for d in result.declines if d.kind in ("error", "safety")], result.warnings
    assert not [w for w in result.warnings if "internal" in w or "bug" in w], result.warnings
    assert format_sql(result.text, dialect, style).text == result.text, "not idempotent"
    assert words(result.text) == words(sql), "a word was added, dropped or moved"
    return result


def proc(body: str, dialect: str = "postgres") -> str:
    """A routine whose body is `body`, in the dialect's own form, written in lower case."""
    if dialect == "redshift":
        return ("create procedure f() as $$ declare Xv int; y int; "
                f"begin {body} end $$ language plpgsql;")
    return ("create function f() returns void as $$ declare Xv int; y int; "
            f"begin {body} end $$ language plpgsql;")


def expected(rows: list[str], dialect: str, case: str) -> str:
    """The house layout of `proc` whose statements are `rows` (one line each, as written)."""
    head = ("CREATE PROCEDURE f()" if dialect == "redshift"
            else "CREATE FUNCTION f()\nRETURNS void")
    text = (f"{head}\nAS $$\nDECLARE\n  Xv INT;\n  y INT;\nBEGIN\n"
            + "".join(f"  {row}\n" for row in rows) + "END\n$$\nLANGUAGE plpgsql;")
    if case == "upper":
        return text
    keywords = {"CREATE", "FUNCTION", "PROCEDURE", "RETURNS", "AS", "DECLARE", "INT", "BEGIN",
                "END", "LANGUAGE"}
    return "\n".join(
        " ".join(w.lower() if w.rstrip(";$") in keywords else w for w in line.split(" "))
        for line in text.split("\n"))


# ---- 1. FETCH, #404 ----------------------------------------------------------------------

FETCH = [
    ("fetch Cur into Xv;", "FETCH Cur INTO Xv;", "fetch Cur into Xv;"),
    ("fetch next from Cur into Xv;", "FETCH NEXT FROM Cur INTO Xv;",
     "fetch next from Cur into Xv;"),
    ("fetch from Cur into Xv;", "FETCH FROM Cur INTO Xv;", "fetch from Cur into Xv;"),
    ("fetch Cur into Xv, y;", "FETCH Cur INTO Xv, y;", "fetch Cur into Xv, y;"),
    ("FETCH Cur INTO Xv;", "FETCH Cur INTO Xv;", "fetch Cur into Xv;"),
    ("Fetch Next From Cur Into Xv, y;", "FETCH NEXT FROM Cur INTO Xv, y;",
     "fetch next from Cur into Xv, y;"),
    ("fetch prior in Cur into Xv;", "FETCH PRIOR IN Cur INTO Xv;", "fetch prior in Cur into Xv;"),
    ("fetch relative -2 from Cur into Xv;", "FETCH RELATIVE -2 FROM Cur INTO Xv;",
     "fetch relative -2 from Cur into Xv;"),
    ("fetch forward 5 from Cur;", "FETCH FORWARD 5 FROM Cur;", "fetch forward 5 from Cur;"),
    ("move next from Cur;", "MOVE NEXT FROM Cur;", "move next from Cur;"),
]


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("written,upper,lower", FETCH)
def test_a_fetch_is_laid_out_and_cased_like_the_other_statements(written, upper, lower, dialect):
    result = run(proc(written, dialect), dialect)
    assert result.declines == () and result.warnings == []
    assert result.text == expected([upper], dialect, "upper")
    result = run(proc(written, dialect), dialect, case="lower")
    assert result.declines == () and result.warnings == []
    assert result.text == expected([lower], dialect, "lower")


@pytest.mark.parametrize("dialect", DIALECTS)
def test_the_repro_of_the_ticket_is_laid_out(dialect):
    sql = ("create function f() returns void as $$\ndeclare c cursor for select a from t; "
           "x int;\nbegin\n  open c;\n  fetch c into x;\n  close c;\nend\n$$ language plpgsql;")
    result = run(sql, "postgres")
    assert "  FETCH c INTO x;\n" in result.text and "  OPEN c;\n" in result.text
    assert result.declines == () and result.warnings == []
    assert result.text.startswith("CREATE FUNCTION f()\nRETURNS void\nAS $$\n")


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("name,case", EVERY)
def test_every_fetch_form_is_a_fixed_point_in_every_preset_and_case(dialect, name, case):
    run(proc(" ".join(written for written, *_ in FETCH), dialect), dialect, name, case)


def test_a_fetch_outside_a_body_is_unchanged():
    """The census reads a command's tail as words only inside the statement it names; a
    top-level FETCH is a command kept as written, cased by `verbatimcase`."""
    result = run("fetch next from c into x;", "postgres")
    assert result.text.lower() == "fetch next from c into x;"


# ---- 2. every statement kind the reader had no grammar for, #402 -------------------------

# What each was on main: written as it was, nothing said.
READ = [
    ("savepoint Sp;", "SAVEPOINT Sp;"),
    ("release savepoint Sp;", "RELEASE SAVEPOINT Sp;"),
    ("release Sp;", "RELEASE Sp;"),
    ("commit work;", "COMMIT WORK;"),
    ("rollback transaction;", "ROLLBACK TRANSACTION;"),
    ("commit transaction and no chain;", "COMMIT TRANSACTION AND NO CHAIN;"),
    ("rollback transaction to savepoint Sp;", "ROLLBACK TRANSACTION TO SAVEPOINT Sp;"),
    ("commit tran and chain;", "COMMIT TRAN AND CHAIN;"),
    ("rollback work to savepoint Sp;", "ROLLBACK WORK TO SAVEPOINT Sp;"),
    ("rollback to savepoint Sp;", "ROLLBACK TO SAVEPOINT Sp;"),
    ("rollback to Sp;", "ROLLBACK TO Sp;"),
    ("rollback and no chain;", "ROLLBACK AND NO CHAIN;"),
    ("commit and chain;", "COMMIT AND CHAIN;"),
    ("execute 'select 1' into arr[1], arr[2];", "EXECUTE 'select 1' INTO arr[1], arr[2];"),
    ("execute 'select 1' into strict rec.f[2].g;", "EXECUTE 'select 1' INTO STRICT rec.f[2].g;"),
    ("execute 'select 1' using Xv into y;", "EXECUTE 'select 1' USING Xv INTO y;"),
    ("fetch Cur into arr[1], arr[Xv];", "FETCH Cur INTO arr[1], arr[Xv];"),
]


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("written,upper", READ)
def test_a_statement_with_a_grammar_now_is_cased(written, upper, dialect):
    result = run(proc(written, dialect), dialect)
    assert result.declines == () and result.warnings == []
    assert result.text == expected([upper], dialect, "upper")


@pytest.mark.parametrize("written", [
    "release := 1;", "release = 1;", "rollback := 1;", "savepoint[1] := 1;", "commit.f := 1;",
    "commit = 1;", "open := 1;", "open = 1;", "move := 1;", "fetch := 1;", "get := 1;",
    "exit := 1;", "close := 1;", "raise := 1;", "execute := 1;", "open[1] := 1;",
    "fetch.f := 1;"])
def test_a_variable_named_like_the_statement_is_still_assigned(written):
    result = run(proc(written), "postgres")
    assert result.declines == () and result.warnings == []
    assert f"  {written}\n" in result.text


@pytest.mark.parametrize("name,case", EVERY)
def test_the_statements_read_now_are_fixed_points_in_every_preset_and_case(name, case):
    result = run(proc(" ".join(written for written, _ in READ)), "postgres", name, case)
    assert result.declines == () and result.warnings == []
    if case == "upper":
        assert all(f"\n  {upper}\n" in result.text for _, upper in READ)


SAMPLE = [("house", "upper"), ("river", "lower"), ("compact", "capitalize")]


@pytest.mark.parametrize("name,case", SAMPLE)
def test_a_snowflake_bind_target_of_a_fetch_is_cased(name, case):
    sql = ("create procedure p() returns int language sql as $$ begin fetch c into :x; "
           "fetch c into : y, :z; return 1; end $$;")
    result = run(sql, "snowflake", name, case)
    assert result.declines == () and result.warnings == []
    assert (result.text.count("FETCH") == 2) == (case == "upper")
    assert ":x" in result.text and ": y" in result.text


# The statements the reader still has no grammar for. Each is written as it was and said:
# a warning and a decline by name, which `--report` counts and `--max-declines` limits.
UNREAD = [
    ("update t set a = 1 where current of c;", "UPDATE in a body not read"),
    ("delete from t where current of c;", "DELETE in a body not read"),
    ("prepare p as select 1;", "statement in a body not read"),
    ("show a;", "statement in a body not read"),
    ("load 'x';", "statement in a body not read"),
    ("set transaction snapshot 'x';", "statement in a body not read"),
    ("zork blarg;", "statement in a body not read"),
    ("commit to Sp;", "COMMIT in a body not read"),
    ("commit Sp Sp;", "COMMIT in a body not read"),
    ("rollback and chain extra;", "ROLLBACK in a body not read"),
    ("fetch relative -n from Cur into Xv;", "FETCH in a body not read"),
]


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("name,case", [("house", "upper"), ("compact", "capitalize")])
@pytest.mark.parametrize("written,reason", UNREAD)
def test_a_statement_still_unread_is_declined_by_name(written, reason, name, case, dialect):
    result = run(proc(f"{written} Xv := 1;", dialect), dialect, name, case)
    keywords = written.split()[0] != "zork"        # `zork blarg` has no keyword to case
    assert result.declines == ((Decline("unsupported", reason),) if keywords else ())
    assert len(result.warnings) == len(result.declines)
    assert all(f"({reason})" in w for w in result.warnings)
    assert f"\n  {written}\n" in result.text, "the statement changed"
    assert "Xv := 1;" in result.text


@pytest.mark.parametrize("dialect", DIALECTS)
@pytest.mark.parametrize("written,reason", UNREAD)
def test_a_statement_still_unread_that_needs_nothing_is_not_a_decline(written, reason, dialect):
    if written.split()[0] in ("update", "delete"):
        pytest.skip("laid out if read, so always named: the test below")
    """`--max-declines 0` fails a body only for a word it left uncased: a statement written
    as the keyword case would write it, or with no keyword in it, is nothing to decline."""
    result = run(proc(f"{written} Xv := 1;", dialect), dialect, case="lower")
    assert result.declines == () and result.warnings == []
    result = run(proc(f"{written.upper()} Xv := 1;", dialect), dialect, case="upper")
    assert result.declines == () and result.warnings == []


def test_a_word_the_body_declares_is_a_name_not_a_keyword_to_decline_for():
    sql = ("create function f() returns void as $$ declare fEtch int; begin "
           "show fEtch; if fEtch > 1 then null; end if; end $$ language plpgsql;")
    result = run(sql, "postgres", case="lower")
    assert result.declines == () and "if fEtch > 1 then" in result.text.replace("\n", " ")


def test_the_name_of_a_statement_the_author_chose_is_never_in_the_reason():
    result = run(proc("show Secret_Name;"), "postgres")
    assert result.declines == (Decline("unsupported", "statement in a body not read"),)


def test_an_unread_statement_is_counted_by_report_and_max_declines(tmp_path, capsys):
    path = tmp_path / "f.sql"
    path.write_text(proc("savepoint a; update t set a = 1 where current of c;") + "\n")
    assert main(["--isolated", "--check", "--max-declines", "0", "--report",
                 "--dialect", "postgres", str(path)]) == 3
    err = capsys.readouterr().err
    assert "UPDATE in a body not read" in err and "1 declined" in err
    path.write_text(proc("savepoint a; update t set a = 1 where b = 2;") + "\n")
    assert main(["--isolated", "--check", "--max-declines", "0", "--dialect", "postgres",
                 str(path)]) == 1                    # reformatted, and nothing declined


def test_the_other_statements_of_a_body_with_an_unread_one_are_laid_out():
    result = run(proc("savepoint a; update t set a = 1 where current of c; "
                      "update t set a = 2 where b = 3;"), "postgres")
    assert "  SAVEPOINT a;\n  update t set a = 1 where current of c;\n" in result.text
    assert "  UPDATE t\n  SET a = 2\n  WHERE b = 3;\n" in result.text


# ---- 3. a comment before INTO, #399 ------------------------------------------------------

TOP = "select a -- note\n into x from t;"
EXPECT_TOP = {
    "house": "SELECT a -- note\nINTO x\nFROM t;",
    "river": "SELECT a -- note\n  INTO x\n  FROM t;",
    "compact": "SELECT a -- note\nINTO x\nFROM t;",
}


@pytest.mark.parametrize("name", sorted(EXPECT_TOP))
def test_a_note_before_into_keeps_its_item_and_into_takes_its_own_row(name):
    result = run(TOP, "postgres", name)
    assert result.declines == () and result.warnings == []
    assert result.text == EXPECT_TOP[name]


@pytest.mark.parametrize("sql,rows", [
    ("select a as b -- note\n into x from t where c = 1;",
     ["SELECT a AS b -- note", "INTO x", "FROM t", "WHERE c = 1;"]),
    ("select a /* note */ into x from t;", ["SELECT a /* note */ INTO x", "FROM t;"]),
    ("select a -- note\n into #x from t;", ["SELECT a -- note", "INTO #x", "FROM t;"]),
])
def test_the_neighbours_of_the_note_are_unchanged(sql, rows):
    dialect = "tsql" if "#x" in sql else "postgres"
    result = run(sql, dialect)
    assert result.declines == () and result.text.split("\n")[:len(rows)] == rows


NOTE = "select a -- note\n into Xv from t;"


@pytest.mark.parametrize("name,case", EVERY)
def test_the_note_before_into_in_a_body_and_at_the_top_is_a_fixed_point(name, case):
    for sql, dialect in ((TOP, "postgres"), (proc(NOTE), "postgres"),
                         (proc(NOTE, "redshift"), "redshift")):
        result = run(sql, dialect, name, case)
        assert result.declines == () and result.warnings == [], (name, case, result.warnings)
        rows = result.text.split("\n")
        at = next(i for i, row in enumerate(rows) if row.rstrip().endswith("-- note"))
        assert "into" not in rows[at].lower() and rows[at + 1].strip().lower().startswith("into")


def test_a_note_before_into_in_a_body_is_laid_out_in_the_house_style():
    result = run(proc(NOTE), "postgres")
    assert "BEGIN\n  SELECT a -- note\n  INTO Xv\n  FROM t;\nEND" in result.text


def test_a_snowflake_body_with_a_note_before_a_bind_is_laid_out():
    sql = ("create procedure p() returns int language sql as $$ begin select a -- note\n "
           "into :x from t; return 1; end $$;")
    result = run(sql, "snowflake")
    assert result.declines == () and "  SELECT a -- note\n  INTO :x\n  FROM t;\n" in result.text


@pytest.mark.parametrize("sql,reason", [
    ("select a, b -- note\n into Xv, y from t;", "comment inside a plpgsql statement"),
    ("select a\n -- note\n into Xv from t;", "own-line comment before INTO"),
])
def test_a_shape_the_layout_does_not_model_is_declined_by_name_not_as_a_bug(sql, reason):
    result = run(proc(sql), "postgres")
    assert len(result.declines) == 1 and result.declines[0].kind == "unsupported"
    assert reason in result.declines[0].reason
    assert "bug" not in result.warnings[0]


# ---- 4. review of the first version: what a laid-out function needs to keep ---------------

CURSOR = ("create function f() returns void as $$ declare c cursor for select a from t; "
          "x int; begin open c; loop fetch c into x; exit when not found; "
          "insert into z select b from u where b = x; end loop; close c; end $$ "
          "language plpgsql;")
LAID = ("CREATE FUNCTION f()\nRETURNS void\nAS $$\nDECLARE\n  c CURSOR FOR SELECT a FROM t;\n"
        "  x INT;\nBEGIN\n  OPEN c;\n  LOOP\n    FETCH c INTO x;\n    EXIT WHEN NOT found;\n"
        "    INSERT INTO z\n    SELECT b\n    FROM u\n    WHERE b = x;\n  END LOOP;\n"
        "  CLOSE c;\nEND\n$$\nLANGUAGE plpgsql;")


def lowered(text: str) -> str:
    keywords = {"CREATE", "FUNCTION", "RETURNS", "AS", "DECLARE", "INT", "BEGIN", "END",
                "LANGUAGE", "OPEN", "LOOP", "FETCH", "INTO", "EXIT", "WHEN", "NOT", "INSERT",
                "SELECT", "FROM", "WHERE", "CLOSE", "CURSOR", "FOR"}
    return "\n".join(" ".join(w.lower() if w.rstrip(";$") in keywords else w
                              for w in line.split(" ")) for line in text.split("\n"))


def test_an_ordinary_cursor_loop_is_laid_out_and_cased_in_lower_case_source():
    for case in ("upper", "lower"):
        result = run(CURSOR, "postgres", case=case)
        assert result.declines == () and result.warnings == []
        assert result.text == (LAID if case == "upper" else lowered(LAID))


def test_an_ordinary_cursor_loop_is_laid_out_in_upper_case_source():
    result = run(CURSOR.upper().replace("PLPGSQL", "plpgsql"), "postgres")
    assert result.declines == () and result.warnings == []
    assert result.text == (
        "CREATE FUNCTION F()\nRETURNS VOID\nAS $$\nDECLARE\n  C CURSOR FOR SELECT A FROM T;\n"
        "  X INT;\nBEGIN\n  OPEN C;\n  LOOP\n    FETCH C INTO X;\n    EXIT WHEN NOT FOUND;\n"
        "    INSERT INTO Z\n    SELECT B\n    FROM U\n    WHERE B = X;\n  END LOOP;\n"
        "  CLOSE C;\nEND\n$$\nLANGUAGE plpgsql;")


@pytest.mark.parametrize("opens", ["c cursor for select a from t;", "c cursor for with q as "
                                   "(select 1) select a from q;",
                                   "c no scroll cursor for select a;"])
def test_a_cursor_declared_over_a_query_does_not_turn_the_query_into_a_variable(opens):
    sql = (f"create function f() returns void as $$ declare y int; {opens} begin "
           "update t set a = 1 where b = 2; select a -- why\n into y from t; open c for select 1; "
           "end $$ language plpgsql;")
    result = run(sql, "postgres")
    assert result.declines == () and result.warnings == []
    assert ("  UPDATE t\n  SET a = 1\n  WHERE b = 2;\n  SELECT a -- why\n  INTO y\n  FROM t;\n"
            "  OPEN c FOR SELECT 1;\n") in result.text


def test_a_loop_variable_stays_the_authors_name():
    sql = ("create function f() returns void as $$ declare Select_ int; begin "
           "for Rec in select a from t loop null; end loop; end $$ language plpgsql;")
    result = run(sql, "postgres")
    assert result.declines == () and result.warnings == []
    assert "  FOR Rec IN\n    SELECT a\n    FROM t\n  LOOP\n" in result.text


@pytest.mark.parametrize("sql,rows", [
    ("execute 'q' into arr[idx[1]], rec.f;", ["EXECUTE 'q' INTO arr[idx[1]], rec.f;"]),
    ("execute 'q' into arr[idx[idx[1]]];", ["EXECUTE 'q' INTO arr[idx[idx[1]]];"]),
    ("fetch Cur into arr[idx[1]];", ["FETCH Cur INTO arr[idx[1]];"]),
    ("arr[idx[1]] := 3;", ["arr[idx[1]] := 3;"]),
    ("arr[idx[1]][2] := 3;", ["arr[idx[1]][2] := 3;"]),
])
def test_a_subscript_inside_a_subscript_is_one_target(sql, rows):
    result = run(proc(sql), "postgres")
    assert result.declines == () and result.warnings == []
    assert result.text == expected(rows, "postgres", "upper")


def test_a_redshift_copy_is_cased():
    body = "copy t from 's3://b/k' iam_role 'arn' csv;"
    for case, row in (("upper", "COPY t FROM 's3://b/k' IAM_ROLE 'arn' CSV;"),
                      ("lower", "copy t from 's3://b/k' iam_role 'arn' csv;")):
        for written in (body, "COPY t FROM 's3://b/k' IAM_ROLE 'arn' CSV;"):
            result = run(proc(written, "redshift"), "redshift", case=case)
            assert result.declines == () and result.warnings == []
            assert f"\n  {row}\n" in result.text


@pytest.mark.parametrize("dialect,sql,rows", [
    ("snowflake", "create procedure p() returns int language sql as $$ begin loop break; "
     "end loop; return 1; end $$;", ["    BREAK;"]),
    ("snowflake", "create procedure p() returns int language sql as $$ begin loop break outer; "
     "end loop; return 1; end $$;", ["    BREAK outer;"]),
    ("databricks", "begin while true do leave lbl; iterate lbl; end while; end;",
     ["    LEAVE lbl;", "    ITERATE lbl;"]),
])
def test_a_script_loop_exit_is_cased(dialect, sql, rows):
    result = run(sql, dialect)
    assert result.declines == () and result.warnings == []
    assert all(f"\n{row}\n" in result.text for row in rows)


@pytest.mark.parametrize("head,row", [
    ("for r in update t set a = 1 returning a loop",
     "FOR r IN UPDATE t SET a = 1 RETURNING a LOOP"),
    ("for r in insert into t values (1) returning a loop",
     "FOR r IN INSERT INTO t VALUES (1) RETURNING a LOOP"),
    ("for r in delete from t returning a loop", "FOR r IN DELETE FROM t RETURNING a LOOP"),
])
def test_a_loop_over_a_query_with_returning_is_cased(head, row):
    sql = proc(f"{head} null; end loop;").replace("declare Xv int;", "declare r record; Xv int;")
    result = run(sql, "postgres")
    assert result.declines == () and result.warnings == []
    assert f"  {row}\n    NULL;\n  END LOOP;\n" in result.text


def test_a_loop_head_the_reader_cannot_place_is_declined_by_name():
    sql = proc("for r in explain select 1 loop null; end loop;").replace(
        "declare Xv int;", "declare r record; Xv int;")
    result = run(sql, "postgres")
    assert result.declines == (Decline("unsupported", "loop head in a body not read"),)
    assert "for r in explain select 1 LOOP" in result.text
    assert run(sql, "postgres", case="lower").declines == ()      # written as lower would write it


@pytest.mark.parametrize("cond", [
    "x is distinct from y", "x between 1 and 2", "x similar to 'a'", "(x).f > 1",
    "x at time zone 'utc' > now()", "j ->> 'a' = 'b'", "x = any (array[1, 2])",
    "x in (select a from t)", "exists (select 1 from t where a = x)", "x is not true",
    "x collate \"C\" > 'a'", "arr[1] > 2", "x = case when y then 1 else 2 end"])
def test_every_valid_condition_is_read(cond):
    decl = "declare x int; y int; r record; i int; arr int[]; j jsonb;"
    for body in (f"if {cond} then null; end if;",
                 f"if y then null; elsif {cond} then null; end if;",
                 f"while {cond} loop null; end loop;", f"case when {cond} then null; end case;",
                 f"loop exit when {cond}; end loop;"):
        sql = f"create function f() returns void as $$ {decl} begin {body} end $$ language plpgsql;"
        for case in ("upper", "lower"):
            for written in (sql, sql.upper().replace("PLPGSQL", "plpgsql")):
                result = run(written, "postgres", case=case)
                assert result.declines == (), (body, case, result.warnings)


@pytest.mark.parametrize("case", ["upper", "lower"])
def test_a_declared_name_that_spells_a_keyword_keeps_its_case(case):
    sql = ("create function f() returns void as $$ declare x int; fEtch int; begin "
           "x := fEtch; x := fEtch + 1; fEtch := 1; end $$ language plpgsql;")
    result = run(sql, "postgres", case=case)
    assert result.declines == ()
    assert "x := fEtch;" in result.text and "x := fEtch + 1;" in result.text
    assert "FETCH" not in result.text.replace("fEtch", "")


def test_the_reason_of_an_unread_statement_names_its_first_word_only_when_it_is_a_keyword_we_read():
    from sqlalign.bodycase import unread_reason
    assert unread_reason("with q as (select 1) select 1", "postgres") == (
        "SELECT in a body not read: INTO target or clause")
    assert unread_reason("let x := ;", "snowflake") == "LET in a body not read"
    assert unread_reason("let x := ;", "postgres") == "statement in a body not read"
    assert unread_reason("set", "databricks") == "SET in a body not read"
    assert unread_reason("break x y", "snowflake") == "BREAK in a body not read"
    assert unread_reason("break x y", "postgres") == "statement in a body not read"
    assert unread_reason("zork", "snowflake") == "statement in a body not read"


# ---- 5. a note before INTO the author ended the row with ----------------------------------

@pytest.mark.parametrize("sql,rows", [
    ("select a /* b */\n into x from t;", ["SELECT a /* b */", "INTO x", "FROM t;"]),
    ("select a /* b */ -- n\n into x from t;", ["SELECT a /* b */ -- n", "INTO x", "FROM t;"]),
])
def test_a_note_the_author_ended_the_row_with_keeps_its_row_before_into(sql, rows):
    for dialect in ("postgres", "redshift"):
        result = run(sql, dialect, case="upper")
        assert result.declines == () and result.warnings == []
        assert result.text.split("\n") == rows
        body = run(proc(sql, dialect), dialect)
        assert body.declines == () and body.warnings == []
        assert "\n".join(f"  {row}" for row in rows) + "\nEND" in body.text


def test_a_note_ending_an_earlier_item_does_not_move_the_into_of_the_last():
    result = run("select a /* x */\n, b /* y */ into x from t;", "postgres")
    assert result.declines == ()
    assert result.text == "SELECT a /* x */\n     , b /* y */ INTO x\nFROM t;"


@pytest.mark.parametrize("dialect,code,read", [
    ("snowflake", "break", True), ("snowflake", "break outer", True),
    ("snowflake", "break a b", False), ("snowflake", "leave a", False),
    ("databricks", "leave a", True), ("databricks", "iterate a", True),
    ("databricks", "leave", False), ("databricks", "iterate", False),
    ("databricks", "leave a b", False), ("databricks", "break", False),
    ("postgres", "break", False),
])
def test_a_script_loop_exit_is_read_only_in_its_own_dialect_and_with_its_label(dialect, code, read):
    from sqlalign.bodycase import statement_spans
    assert (statement_spans(code, dialect) is not None) == read


@pytest.mark.parametrize("body,names", [
    ("declare x int; begin for a, b in select 1 loop null; end loop; end", {"x", "a"}),
    ("declare x int; begin for i in 1 .. 3 loop null; end loop; end", {"x", "i"}),
    ("declare x int; begin foreach i slice 1 in array x loop null; end loop; end", {"x", "i"}),
    ("declare c cursor for select a from t; begin open c for execute 'q'; end", {"c"}),
    ("declare c cursor for with q as (select 1) select a from q; begin null; end", {"c"}),
    ("declare c cursor for values (1); begin select a into x from t for update; end", {"c"}),
])
def test_only_a_loop_variable_after_for_is_a_declared_name(body, names):
    """A word after `FOR` that starts a query is a keyword, so its case can follow
    `keyword_case`; a loop variable is the author's, so it never can."""
    from sqlalign.tokenguard import _declared_names
    assert _declared_names(body, "postgres") == names
    assert _declared_names("begin for x as select 1 do null; end for; end", "databricks") == {"x"}


@pytest.mark.parametrize("start", ["select", "with", "values", "table", "insert", "update",
                                   "delete", "merge", "execute", "explain", "show"])
def test_a_word_that_starts_a_query_after_for_is_not_a_name(start):
    from sqlalign.tokenguard import _declared_names
    assert _declared_names(f"declare c cursor for {start} x; begin null; end", "postgres") == {"c"}
    assert _declared_names(f"begin for {start} in 1 .. 2 loop null; end loop; end",
                           "postgres") == set()
    assert _declared_names("declare ps alias for new; begin null; end", "postgres") == {
        "ps", "new"}


@pytest.mark.parametrize("written,row", [("set x = 1;", "SET x = 1;"),
                                         ("set var x = 1;", "SET VAR x = 1;")])
def test_a_statement_after_a_scripting_declare_is_not_taken_for_a_declared_name(written, row):
    """The names of a `DECLARE` run to the next `BEGIN`, which a Databricks block that opens
    with `BEGIN` does not have again, so `SET` follows a `;` as if it were a declared name."""
    sql = f"begin declare x int default 0; {written} end;"
    result = run(sql, "databricks")
    assert row in result.text and result.declines == ()


def test_an_unread_statement_after_a_scripting_declare_is_still_named():
    result = run("begin declare x int default 0; cluster t; end;", "databricks")
    assert result.declines == (Decline("unsupported", "statement in a body not read"),)


# ---- 6. a variable that shares its spelling with a keyword the grammar placed --------------

# Statements with a slot `ZZ` for a bare word the expression parse reads (a variable, here).
SLOTTED = [
    "return query execute ZZ;", "return query execute ZZ using ZZ;",
    "raise notice 'x %', ZZ;", "raise warning 'x %', ZZ;",
    "raise exception 'x' using message = ZZ, hint = ZZ, detail = ZZ, errcode = ZZ;",
    "return next ZZ;", "execute ZZ into strict y using ZZ;", "execute 'q' into strict y using ZZ;",
    "get stacked diagnostics y = message_text, y = pg_exception_detail;",
    "perform coalesce(1, ZZ);", "open c no scroll for execute ZZ;", "open c for execute ZZ;",
    "fetch next from c into y;", "move absolute 3 from c;", "commit and no chain;",
    "set local role ZZ;", "assert ZZ is not null, ZZ;", "call p(ZZ);", "return ZZ;",
    "if ZZ then null; end if;", "while ZZ loop null; end loop;",
]


RESERVED = {"not", "is", "null", "for", "using", "in", "into", "from", "if", "then", "end",
            "loop", "while", "and", "or", "as", "all", "select", "no", "exception"}


def _slot_words(statement: str) -> set[str]:
    from sqlalign.bodycase import statement_spans
    code = statement.replace("ZZ", "zz").rstrip(";")
    return {code[s:e].lower() for s, e in statement_spans(code, "postgres") or ()}


GENERATED = sorted({(st, w) for st in SLOTTED for w in _slot_words(st)
                    if w.isidentifier() and w != "zz" and "ZZ" in st})


def _body(statement: str, name: str) -> str:
    return ("create function f() returns void as $$ declare y text; c refcursor; "
            f"{name} text; begin {statement.replace('ZZ', name)} end $$ language plpgsql;")


@pytest.mark.parametrize("case", ["upper", "lower"])
@pytest.mark.parametrize("source", ["lower", "upper"])
def test_a_variable_named_like_a_placed_keyword_keeps_its_case_and_the_keyword_follows_the_style(
        case, source):
    """For every keyword the grammars place in these statements, a variable spelt like it is
    used in the same statement: the output is the output with a neutral variable, the variable
    written as the author wrote it. The token guard cannot see this: a word left as it was
    always passes."""
    assert len(GENERATED) > 30
    for statement, word in GENERATED:
        name = word.capitalize() if source == "lower" else word.swapcase().capitalize()
        text = statement if source == "lower" else statement.upper().replace("'X %'", "'x %'")
        neutral = run(_body(text, "Zq"), "postgres", case=case)
        result = run(_body(text, name), "postgres", case=case)
        want = neutral.text.replace("Zq", name)
        if word in RESERVED:                       # not a name SQL allows to stand there
            continue
        assert result.declines == neutral.declines == (), (statement, word, result.warnings)
        assert result.text == want, (statement, word)


@pytest.mark.parametrize("case", ["upper", "lower", "capitalize", "preserve"])
@pytest.mark.parametrize("written", [
    "update t set a = 1, b = 2 where current of cur;", "UPDATE t SET a = 1 WHERE CURRENT OF cur;",
    "delete from t where current of cur;"])
def test_an_unread_statement_the_engine_would_lay_out_is_always_named(written, case):
    """It is named in every keyword case, written in either: it would have been laid out."""
    result = run(proc(written), "postgres", case=case)
    word = written.split()[0].upper()
    assert [d.reason for d in result.declines] == [f"{word} in a body not read"]
    assert f"\n  {written}\n" in result.text
    report = run(proc(written), "postgres", case=case)
    assert len(report.warnings) == 1


def test_every_body_statement_is_counted_once_in_the_report(tmp_path, capsys):
    path = tmp_path / "f.sql"
    for body, line in (("UPDATE t SET a = 1 WHERE CURRENT OF cur;", "1 declined"),
                       ("show Xv;", "0 declined"),
                       ("update t set a = 1 where b = 2;", "0 declined")):
        path.write_text(proc(body).upper().replace("PLPGSQL", "plpgsql") + "\n")
        main(["--isolated", "--check", "--report", "--dialect", "postgres", str(path)])
        shown = capsys.readouterr()
        totals = next(row for row in (shown.out + shown.err).splitlines() if "% handled" in row)
        got = {word: int(n) for n, word in re.findall(
            r"(\d+) (statements?|formatted|unchanged|declined)", totals)}
        count = got.get("statements", got.get("statement"))
        formatted, unchanged, declined = (got.get(k, 0)
                                          for k in ("formatted", "unchanged", "declined"))
        assert formatted + unchanged + declined == count, totals
        assert line in totals


@pytest.mark.parametrize("copy", ["copy t from 's3://x' -- why\n;",
                                  "copy t from 's3://x' iam_role 'a:1,b:2' -- why\n;"])
def test_a_redshift_copy_with_a_comment_before_its_semicolon_keeps_its_named_decline(copy):
    result = run(proc(copy, "redshift"), "redshift")
    assert [d.reason for d in result.declines] == ["comment inside a plpgsql statement"]


@pytest.mark.parametrize("written, case, want", [
    ("declare Fetch int; begin Fetch := Fetch + 1; end", "upper", "Fetch := Fetch + 1;"),
    ("declare Fetch int; begin Fetch := Fetch + 1; end", "lower", "Fetch := Fetch + 1;"),
])
def test_only_the_first_word_of_a_statement_is_exempt_not_the_name_everywhere(written, case, want):
    result = run(f"create function f() returns void as $$ {written} $$ language plpgsql;",
                 "postgres", case=case)
    assert want in result.text


@pytest.mark.parametrize("code, dialect", [
    ("PERFORM cube(1)", "postgres"), ("CREATE POLICY p ON t USING (owner = 'x')", "postgres"),
    ("cancel rs", "snowflake"), ("resignal", "databricks")])
def test_a_name_in_a_name_position_or_a_read_scripting_word_needs_no_decline(code, dialect):
    from sqlalign.bodycase import needs_casing

    assert not needs_casing(code, dialect, str.upper, frozenset())


@pytest.mark.parametrize("body", [
    "for r in select I fought the law, the law won LOOP raise notice 'x'; end loop;",
    "if show Xv then null; end if;"])
def test_a_named_head_or_condition_is_a_statement_of_its_own_in_the_totals(body, tmp_path, capsys):
    path = tmp_path / "f.sql"
    path.write_text(f"create function f() returns void as $$ declare r record; begin {body} "
                    "end $$ language plpgsql;\n")
    main(["--isolated", "--check", "--report", "--dialect", "postgres", str(path)])
    shown = capsys.readouterr()
    totals = next(row for row in (shown.out + shown.err).splitlines() if "% handled" in row)
    got = {word: int(n) for n, word in re.findall(
        r"(\d+) (statements?|formatted|cased only|unchanged|verbatim|declined)", totals)}
    assert got.pop("statements", 0) == sum(got.values()), totals


# Keywords inside an expression: a variable spelt like one of them must not stop it being cased.
EXPRESSIONS = [
    ("x := extract(year from d);", "year"), ("x := extract(day from d - interval '1' day);", "day"),
    ("x := extract(epoch from d);", "epoch"), ("x := extract(hour from d);", "hour"),
    ("x := extract(month from d);", "month"), ("d := now() at time zone 'utc';", "zone"),
    ("d := now() at time zone 'utc';", "time"), ("d := date '2020-01-01' + time '10:00';", "time"),
    ("x := cast(y as double precision);", "double"), ("x := y::character varying(10);", "varying"),
    ("x := (select sum(a) over (order by c desc nulls last rows between unbounded preceding "
     "and current row) from t limit 1);", "last"),
    ("x := (select sum(a) over (order by c rows between unbounded preceding and current row) "
     "from t limit 1);", "rows"),
    ("x := (select sum(a) over (order by c rows between unbounded preceding and current row) "
     "from t limit 1);", "current"),
    ("x := (select sum(a) over (order by c rows between unbounded preceding and current row) "
     "from t limit 1);", "row"),
    ("x := (select sum(a) over (order by c) from t limit 1);", "over"),
    ("x := (select max(a) filter (where b > 1) from t);", "filter"),
    ("x := position('a' in y);", "position"), ("x := substring(y from 1 for 2);", "substring"),
    ("x := trim(both 'x' from y);", "both"),
]


def _expression_body(declared, statement):
    return ("create function f(d date, y text, a int) returns void as $$ "
            f"declare x int; {declared} int; begin {statement} end $$ language plpgsql;")


@pytest.mark.parametrize("case", ["upper", "lower"])
@pytest.mark.parametrize("source", ["lower", "upper"])
def test_a_variable_named_like_a_keyword_inside_an_expression_does_not_stop_its_casing(
        case, source):
    for statement, word in EXPRESSIONS:
        text = statement if source == "lower" else statement.upper()
        name = word if source == "lower" else word.upper()

        neutral = run(_expression_body("zq", text), "postgres", case=case)
        result = run(_expression_body(name, text), "postgres", case=case)
        assert result.declines == neutral.declines, (statement, word)
        assert result.text == neutral.text.replace("zq", name), (statement, word)
