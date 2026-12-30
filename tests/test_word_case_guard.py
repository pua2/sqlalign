"""The token guard holds `literal_case`, `extra_keywords` and `extra_functions` too (#351)."""
import re
from types import SimpleNamespace

import pytest
import sqlglot
from sqlglot.tokens import TokenType

from sqlalign import extrawords, filecache, literalcase, tokenguard
from sqlalign.formatter import format_sql
from sqlalign.style import Style, recased_only

DOTLESS = "kayıt"          # its upper case, `KAYIT`, folds to `kayit`: another word


def change(source, output, dialect="postgres", **settings):
    style = Style(**settings)
    return tokenguard.first_change(source, output, dialect, style,
                                   sqlglot.parse(source, read=dialect))


@pytest.mark.parametrize("dialect, sql, settings", [
    ("postgres", "select Null, TRUE, f(b) from t where x is NULL;",
     {"literal_case": "lower", "extra_functions": ("f",)}),
    ("postgres", "select null from t;", {"literal_case": "upper", "keyword_case": "lower"}),
    ("databricks", "create table t (lzo int, a int encode lzo);", {"extra_keywords": ("lzo",)}),
    ("postgres", "create function g() returns int as $$ begin insert into t (a) values "
                 "(my_fn(null)); return 1; end; $$ language plpgsql;",
     {"literal_case": "upper", "keyword_case": "lower", "extra_functions": ("my_fn",)}),
])
def test_the_guard_and_the_cache_accept_what_the_settings_recase(dialect, sql, settings):
    style = Style(**settings)
    result = format_sql(sql, dialect, style)
    assert not result.declines
    assert result.text != format_sql(sql, dialect, Style(keyword_case=style.keyword_case)).text
    assert filecache.holds(sql, result, dialect, style)


@pytest.mark.parametrize("source, output, settings", [
    ("select NULL", "select null", {}),
    ("select NULL", "select Null", {"literal_case": "lower"}),
    ("select NULL", "select null", {"literal_case": "upper"}),
    ("select a from t", "select A from t", {"literal_case": "upper"}),
    ("select f(a)", "select F(a)", {}),
    ("select f(a)", "select F(a)", {"extra_functions": ("g",)}),
    ("select f from t", "select F from t", {"extra_functions": ("f",)}),
    ("select s.f(a)", "select s.F(a)", {"extra_functions": ("f",)}),
    ("select delta from t", "select DELTA from t", {"extra_keywords": ("delta",)}),
    ("select f(a)", "select F(a)", {"extra_functions": ("f",), "function_case": "lower"}),
])
def test_the_guard_refuses_any_other_recasing(source, output, settings):
    assert change(source, output, **settings)


def test_a_recasing_the_guard_refuses_is_dropped(monkeypatch):
    monkeypatch.setattr(literalcase, "apply",
                        lambda source, output, *rest: output.replace("name", "NAME"))
    result = format_sql("select name from t;", "postgres", Style(literal_case="lower"))
    assert "NAME" not in result.text


@pytest.mark.parametrize("sql, settings", [
    (f"select {DOTLESS}(a) from t;", {"extra_functions": (DOTLESS,)}),
    (f"create table t (a int encode {DOTLESS});", {"extra_keywords": (DOTLESS,)}),
])
def test_an_extra_word_is_never_respelled(sql, settings):
    result = format_sql(sql, "databricks", Style(**settings))
    assert DOTLESS in result.text and "KAYIT" not in result.text
    assert extrawords.apply(sql, "databricks", Style(**settings), True) == sql


@pytest.mark.parametrize("source, output, settings", [
    (f"select {DOTLESS}(a)", "select KAYIT(a)", {"extra_functions": (DOTLESS,)}),
    (f"create table t (a int encode {DOTLESS})", "create table t (a int encode KAYIT)",
     {"extra_keywords": (DOTLESS,)}),
])
def test_the_guard_refuses_a_respelled_extra_word(source, output, settings):
    assert change(source, output, "redshift", **settings)


def test_the_literal_rules_refuse_a_change_of_word(monkeypatch):
    # No `TRUE`, `FALSE` or `NULL` spelling folds differently, so the words are forced.
    token = tokenguard.Tok(TokenType.NULL, DOTLESS, 0, None, None)
    respelled = token._replace(raw="KAYIT")
    ctx = SimpleNamespace(literal_case="upper")
    assert not tokenguard._literal_case(token, respelled, ctx, tokenguard.Side(None))
    monkeypatch.setattr(literalcase, "_words", lambda *args: [(0, DOTLESS, True)])
    assert literalcase.apply(DOTLESS, DOTLESS, "postgres", "upper", False) == DOTLESS


# Words whose upper case is another word: a letter added (`ß`), or another letter (`ſ`, `ﬁ`).
RESPELLED = ("straße", "ſelect_x", "ﬁeld", DOTLESS,
             "\u212aelvin", "\u2126hm", "\u212bng", "\u1e9eig")


@pytest.mark.parametrize("case", ["upper", "lower", "capitalize"])
@pytest.mark.parametrize("word", RESPELLED)
@pytest.mark.parametrize("sql, setting", [
    ("select {}(a) from t;", "extra_functions"),
    ("create table t (a int encode {});", "extra_keywords"),
])
def test_a_word_is_only_ever_recased(sql, setting, word, case):
    source = sql.format(word)
    style = Style(keyword_case=case, function_case=case, **{setting: (word,)})
    result = format_sql(source, "redshift", style)
    printed = next(w for w in re.findall(r"\w+", result.text) if w.lower() == word.lower())
    # The other letters may take the case, and capitalizing `straße` or `kayıt` is a change
    # of a letter's case and nothing else; the odd letter itself stays.
    assert recased_only(word, printed)
    odd = "ßſﬁı\u212a\u2126\u212b\u1e9e"
    assert all(was == now for was, now in zip(word, printed, strict=True) if was in odd)
    if word in ("straße", "ſelect_x", "ﬁeld", DOTLESS) and case != "capitalize":
        assert printed == word
    assert tokenguard.first_change(source, result.text, "redshift", style,
                                   sqlglot.parse(source, read="redshift")) is None


@pytest.mark.parametrize("old, new", [("straße", "STRASSE"), ("ſelect", "SELECT"),
                                      ("ﬁeld", "FIELD"), (DOTLESS, "KAYIT"),
                                      ("\u0130", "i\u0307"),
                                      ("\u212aelvin", "kelvin"), ("\u2126hm", "\u03c9hm"),
                                      ("\u212bng", "\u00e5ng"), ("\u1e9e", "\u00df")])
def test_recased_only_refuses_another_word(old, new):
    assert not recased_only(old, new)
    assert recased_only("straße", "Straße") and recased_only("Null", "NULL")


def test_preserve_restores_the_literal_the_input_wrote():
    assert literalcase.apply("select falſe", "select FALSE", "postgres", "preserve",
                             False) == "select falſe"


def test_preserve_gives_a_block_back_the_literal_the_input_wrote():
    sql = "IF (@h IS NOT NULL)\n  PRINT 'x'"
    result = format_sql(sql, "tsql", Style(literal_case="preserve", keyword_case="lower"))
    assert "is not NULL" in result.text


@pytest.mark.parametrize("source, output, dialect, settings", [
    ("select v:NULL from t", "select v:null from t", "snowflake", {"literal_case": "lower"}),
    ("select v:TRUE from t", "select v:true from t", "snowflake", {"literal_case": "lower"}),
    ("select t.TRUE from t", "select t.true from t", "postgres", {"literal_case": "lower"}),
    ("select v:NULL from t", "select v:null from t", "snowflake", {"literal_case": "preserve"}),
    ("create table foo (a int)", "create table FOO (a int)", "postgres",
     {"extra_functions": ("foo",)}),
    ("insert into foo (a) values (1)", "insert into FOO (a) values (1)", "postgres",
     {"extra_functions": ("foo",)}),
    ("select a from t as foo(a)", "select a from t as FOO(a)", "postgres",
     {"extra_functions": ("foo",)}),
    ("select v:lzo from t", "select v:LZO from t", "snowflake", {"extra_keywords": ("lzo",)}),
])
def test_the_guard_allows_only_the_positions_the_engine_cases(source, output, dialect, settings):
    assert change(source, output, dialect, **settings)
