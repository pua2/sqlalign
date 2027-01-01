"""Each text is tokenized once, whoever asks, and reads as a fresh call reads it (#564)."""
import collections

import pytest
import sqlglot
from sqlglot.errors import TokenError
from sqlglot.parser import Parser
from sqlglot.tokenizer_core import TokenizerCore

from sqlalign import casing, equality, formatter, sqlcache
from sqlalign.casing import parse_dialect
from sqlalign.formatter import format_sql
from sqlalign.quotedtypes import READINGS
from sqlalign.style import HOUSE, SUPPORTED_DIALECTS, preset_style

# Comments the parser moves between tokens, quoted types it puts a stand-in for, command
# words with and without the rest of their statement, loop heads, and backslashes, which
# the tokenizers do not all read alike.
TEXTS = [
    "select a -- one\n     , b /* two */\n  from t -- three\n where x = 1; -- four",
    'select cast(a as "Date"), b::"Geometry", 1_000, .5 from "T"',
    "select [a], cast(b as [int]), N'x' from dbo.t with (nolock)",
    "exec dbo.p @a = N'it''s', @b = 1 -- c",
    "begin exec p; end",
    "select 1;\nGO\nselect 2",
    "call p(1, 'a')",
    "vacuum full t; analyze t",
    "show tables",
    "fetch next from c into @a",
    "grant execute /* c */ on p to u",
    "select execute -- c\n  from t",
    "exec\n-- c\ninsert into t values (1)",
    "select rename /* c */ , fetch, command from t",
    "for timestamp in select 1 loop end loop",
    "for version, b in select 1 loop end loop",
    "select * from t for timestamp as of '2020-01-01'",
    r"select 'a\nb', e'it\'s', b'\\', x'1F'",
    r"select 'a\\' from t",
    r"select e'it\'s', b from t",
    "select $$body$$, $tag$ x $tag$, 1e5, 1a from t",
    "",
    "-- only a comment",
]


def shown(tokens):
    return [repr(token) for token in tokens]


def read(call):
    """What `call` answers, or the error it raises."""
    try:
        return call()
    except Exception as exc:
        return type(exc).__name__, str(exc)


def answer(call):
    """The tokens `call` answers, as text, or the error it raises."""
    return read(lambda: shown(call()))


@pytest.mark.parametrize("sql", TEXTS, ids=range(len(TEXTS)))
@pytest.mark.parametrize("dialect", sorted(SUPPORTED_DIALECTS))
def test_cached_tokens_are_what_a_fresh_tokenizer_makes(dialect, sql):
    named = sqlglot.Dialect.get_or_raise(dialect)
    house = parse_dialect(dialect)
    pairs = (
        (lambda: sqlcache.tokens(sql, dialect), lambda: named.tokenize(sql)),
        (lambda: sqlcache.tokens(sql, house), lambda: house.tokenize(sql)),
        (lambda: sqlcache.class_tokens(sql, named.tokenizer_class),
         lambda: named.tokenizer_class().tokenize(sql)),
        (lambda: sqlcache.guard_tokens(sql, dialect),
         lambda: sqlcache.guard_tokenizer(dialect)().tokenize(sql)),
    )
    for number, (cached, fresh) in enumerate(pairs):
        assert answer(cached) == answer(fresh), number


def trees(parsed):
    return [None if tree is None else
            (repr(tree), [(n.comments, n.meta) for n in tree.walk()]) for tree in parsed]


@pytest.mark.parametrize("sql", TEXTS, ids=range(len(TEXTS)))
@pytest.mark.parametrize("dialect", sorted(SUPPORTED_DIALECTS))
@pytest.mark.parametrize("which", ["house", "reading"])
def test_a_parse_through_the_cache_is_a_fresh_parse(dialect, which, sql):
    reader = (lambda: parse_dialect(dialect)) if which == "house" else (
        lambda: READINGS[dialect])
    before = read(lambda: shown(sqlcache.tokens(sql, reader())))
    fresh = read(lambda: trees(sqlglot.parse(sql, read=reader())))
    # Twice: the second parse is given the tokens the first one was given.
    for _ in range(2):
        mine = read(lambda: trees(sqlcache.parse(sql, read=reader())))
        if isinstance(fresh, list):
            assert mine == fresh
        else:
            assert mine[0] in (fresh[0], "ParserCrash")
    assert read(lambda: shown(sqlcache.tokens(sql, reader()))) == before


def test_the_parser_is_given_copies_of_the_cached_tokens(monkeypatch):
    sql = "select a /* c */ from t"
    cached = sqlcache.tokens(sql, "postgres")
    given = []
    original = Parser.parse

    def parse(self, raw_tokens, text=None):
        given.extend(raw_tokens)
        return original(self, raw_tokens, text)

    monkeypatch.setattr(Parser, "parse", parse)
    sqlcache.parse_one(sql, read="postgres")
    assert shown(given) == shown(cached)
    for mine, theirs in zip(given, cached, strict=True):
        assert mine is not theirs and mine.comments is not theirs.comments


@pytest.mark.parametrize("call", [
    lambda: sqlcache.tokens("select 'x", "tsql"),
    lambda: sqlcache.guard_tokens("select 'x", "tsql"),
    lambda: sqlcache.parse("select 'x", read="tsql"),
    lambda: sqlcache.parse_one("select /* x", read="postgres"),
], ids=["tokens", "guard", "parse", "parse_one"])
def test_a_text_that_does_not_tokenize_raises_every_time(call):
    for _ in range(2):
        with pytest.raises(TokenError):
            call()


def test_a_command_that_hides_an_unclosed_quote_still_raises_for_the_guard():
    sql = "exec p 'x"
    fresh = read(lambda: shown(sqlcache.guard_tokenizer("tsql")().tokenize(sql)))
    assert read(lambda: shown(sqlcache.guard_tokens(sql, "tsql"))) == fresh
    assert fresh[0] == "TokenError"


def test_a_guard_that_reads_a_backslash_otherwise_reads_the_text_itself():
    # The guard tokenizers here read a backslash as their stock ones do, so one that does
    # not is made: the stock stream must not be taken for its own.
    base = sqlglot.Dialect.get_or_raise("postgres").tokenizer_class
    guard = type("_NoBackslash", (base,),
                 {"BYTE_STRING_ESCAPES": ["'"], "COMMANDS": set(), "GUARDED": base})
    sql = r"select e'it\'s', b from t"
    fresh = answer(lambda: guard().tokenize(sql))
    assert fresh[0] == "TokenError"
    assert answer(lambda: sqlcache.class_tokens(sql, guard)) == fresh


def test_what_is_kept_of_a_parse_cannot_be_changed():
    from sqlalign.equality import _call_spellings

    spellings = _call_spellings("select MyFn(a), myfn(b) from t", "tsql")
    assert spellings["myfn"] == ("MyFn", "myfn")
    with pytest.raises(TypeError):
        spellings["myfn"] = ()


@pytest.mark.parametrize("sql, most", [
    ("select a, count(*) from dbo.t where x = 1 group by a -- c", 1),
    ("exec dbo.p @a = 1", 2),            # once with COMMANDS and once for the guard
])
def test_one_statement_is_not_read_again_and_again(monkeypatch, sql, most):
    from sqlalign import layout

    sql = sql.replace(" t ", f" t{most} ")
    for kept in (sqlcache._tokenized, sqlcache._guarded, layout._tokens_of):
        kept.cache_clear()
    tokenized, parsed = collections.Counter(), collections.Counter()
    tokenize, parse = TokenizerCore.tokenize, Parser.parse

    def counted_tokenize(self, text):
        tokenized[text] += 1
        return tokenize(self, text)

    def counted_parse(self, raw_tokens, text=None):
        parsed[text, type(self).__name__] += 1
        return parse(self, raw_tokens, text)

    monkeypatch.setattr(TokenizerCore, "tokenize", counted_tokenize)
    monkeypatch.setattr(Parser, "parse", counted_parse)
    result = format_sql(sql, "tsql")
    assert not result.warnings
    assert tokenized[sql], "the statement was not read"
    assert max(tokenized.values()) <= most, tokenized.most_common(3)
    # Two of each at most: a parse whose trees are then written in (the layout's, the
    # comparison's) and one whose trees are only read (the guards', the decision's).
    assert max(parsed.values()) <= 2, parsed.most_common(3)


def test_texts_that_differ_in_their_own_words_case_are_normalized_once():
    from sqlalign.equality import _statements

    assert _statements("checkpoint", "tsql") is _statements("CHECKPOINT", "tsql")


# Statements whose layout writes in the trees it is given: comments it moves onto its own
# items and strips from the nodes, and words it respells before printing them.
LAID_OUT = [
    "select a, -- one\n       b /* two */\n  from t -- three\n where x = 1;",
    "-- head\nselect date_trunc('month', d) as m /* c */, cast(a as int) from t where a in (1, 2)",
    "select a from t join u on t.a = u.a -- on\n and u.b = 2 group by a order by a desc",
    "with c as (select 1 as a -- one\n) select a from c union all select 2 -- two",
    "insert into t (a, b) values (1, 2), (3, 4); update t set a = 1 where b = 2",
    "create table t (a int not null, b varchar(10) default 'x' references u (a) on delete cascade)",
    "select count(*), my_fn(a), case when a = 1 then 'y' else 'n' end from t",
]


def kept_as(trees):
    return [None if tree is None else
            (repr(tree), [(n.comments and list(n.comments), dict(n._meta or {}))
                          for n in tree.walk()]) for tree in trees]


@pytest.mark.parametrize("dialect", sorted(SUPPORTED_DIALECTS))
def test_no_reader_writes_in_a_kept_tree(monkeypatch, dialect):
    held = {}           # every answer given out, and what it was when first read

    def watched(cached):
        def read_kept(*args):
            trees = cached(*args)
            held.setdefault(id(trees), (trees, kept_as(trees), args[0]))
            return trees
        return read_kept

    house = watched(casing.house_trees)
    for module in (casing, equality, formatter):
        monkeypatch.setattr(module, "house_trees", house)
    monkeypatch.setattr(equality, "_normalized", watched(equality._normalized))
    for style in (HOUSE, preset_style("river"), preset_style("trailing")):
        for sql in LAID_OUT + TEXTS:
            format_sql(sql, dialect, style)
    assert held
    changed = [sql for trees, was, sql in held.values() if kept_as(trees) != was]
    assert not changed, changed[:3]
