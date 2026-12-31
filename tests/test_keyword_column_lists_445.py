"""A name in the other column lists is not cased either, and gets no stray space (#445).

`create view v (exclude, b)` came out as `(EXCLUDE , b)`: sqlglot reads `exclude` there as a
table constraint, as it did in an `INSERT` list.
"""
import re
from dataclasses import replace

import pytest
from test_keyword_named_columns_422 import DIALECTS, KEYWORD_CASES, words

from sqlalign import identifiercase
from sqlalign.formatter import format_sql
from sqlalign.style import HOUSE, PRESETS, preset_style

# Read by sqlglot as the start of a query or (T-SQL) a batch separator, not as a column.
NOT_A_NAME = {"Select", "Go"}

# name: (statement, a column list of names at `{}`, dialects)
LISTS = {
    "view": ("create view v ({}) as select 1, 2;", DIALECTS),
    "ctas": ("create table t ({}) as select 1, 2;", DIALECTS),
    "untyped table columns": ("create table t ({});", DIALECTS),
    "alter view": ("alter view v ({}) as select 1, 2;", ("snowflake", "tsql")),
    "references": ("create table t (a int references r ({}));", DIALECTS),
    "partitioned by": ("create table t (a int) partitioned by ({});", ("databricks",)),
    "transform": ("select transform (x, y) using 'cat' as ({}) from u;", ("databricks",)),
    "copy": ("copy t ({}) from 'f';", ("postgres", "redshift")),
    "copy into": ("copy into t ({}) from @s;", ("snowflake",)),
}
PLACES = [(name, dialect) for name, (_, dialects) in LISTS.items() for dialect in dialects]
SCHEME = "CREATE TABLE t (a INT) ON ps ({});"


def laid_out(sql: str, dialect: str, style) -> str:
    """The output on one line, with only the line breaks of a wrapped list taken back."""
    result = format_sql(sql, dialect, style)
    assert not result.declines, result.declines
    assert format_sql(result.text, dialect, style).text == result.text
    text = re.sub(r"\n\s*, ", ", ", result.text)
    text = re.sub(r"\n\s*\)", ")", re.sub(r"\(\n\s*", "(", text))
    return " ".join(text.split())


def cased(keyword_case: str, preset: str = "house"):
    return replace(preset_style(preset), keyword_case=keyword_case)


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize(("place", "dialect"), PLACES)
def test_every_keyword_as_a_listed_column(place, dialect, keyword_case):
    statement, _ = LISTS[place]
    names = [w for w in words(statement, dialect) if w not in NOT_A_NAME]
    listed = ", ".join(names)
    assert f"({listed})" in laid_out(statement.format(listed), dialect, cased(keyword_case))


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
def test_every_keyword_as_a_partition_scheme_column(keyword_case):
    names = [w for w in words(SCHEME, "tsql") if w not in NOT_A_NAME]
    sql = "\n".join(SCHEME.format(w) for w in names)
    out = laid_out(sql, "tsql", cased(keyword_case))
    assert re.findall(r"(?i:on ps) ?\(([^()]*)\)", out) == names


@pytest.mark.parametrize("keyword_case", KEYWORD_CASES)
@pytest.mark.parametrize("preset", PRESETS)
@pytest.mark.parametrize(("place", "dialect"), [*PLACES, ("scheme", "tsql")])
def test_every_preset(place, dialect, preset, keyword_case):
    statement = SCHEME if place == "scheme" else LISTS[place][0]
    names = "Exclude" if place == "scheme" else "Exclude, Unique, b"
    assert f"({names})" in laid_out(statement.format(names), dialect, cased(keyword_case, preset))


@pytest.mark.parametrize(("sql", "dialect", "expected"), [
    ("create view v (exclude, b) as select 1, 2;", "postgres",
     "CREATE VIEW v (exclude, b) AS\nSELECT 1\n     , 2;"),
    ("create table t (a int) partitioned by (exclude);", "databricks",
     "CREATE TABLE t (\n    a INT\n)\nPARTITIONED BY (exclude);"),
    ("CREATE TABLE t (a INT) ON ps (exclude);", "tsql",
     "CREATE TABLE t (\n    a INT\n)\nON ps (exclude);"),
    ("SELECT TRANSFORM (x, y) USING 'cat' AS (exclude, d) FROM u;", "databricks",
     "SELECT TRANSFORM(x, y) USING 'cat' AS (exclude, d)\nFROM u;"),
])
def test_the_reported_statements(sql, dialect, expected):
    assert format_sql(sql, dialect, HOUSE).text == expected


@pytest.mark.parametrize("dialect", [d for d in DIALECTS if d in identifiercase.FOLDS])
@pytest.mark.parametrize("statement", [
    "create view v ({}) as select 1;",
    "create table t (a int references r ({}));",
])
def test_identifier_case_folds_a_listed_column(statement, dialect):
    case = identifiercase.FOLDS[dialect]
    out = laid_out(statement.format("Exclude"), dialect, replace(HOUSE, identifier_case=case))
    assert f"({identifiercase.fold('exclude', case)})" in out


@pytest.mark.parametrize("keyword_case", ["upper", "lower"])
@pytest.mark.parametrize(("sql", "dialect", "fragment"), [
    ("create table t (a int) partitioned by (bucket(4, a), days(ts));", "databricks",
     "(BUCKET(4, a), days(ts))"),
    ("create table t (a int, d date) partitioned by (d);", "databricks", "d DATE"),
    ("create table t (date int, b int);", "postgres", "date INT, b INT"),
    ("create table t (a int, primary key (a), unique (lower(a)));", "postgres",
     "UNIQUE (LOWER(a))"),
    ("create index i on t (a desc) on ps (a);", "tsql", "(a DESC)"),
])
def test_a_keyword_or_function_in_such_a_list_is_still_cased(sql, dialect, fragment,
                                                            keyword_case):
    expected = fragment if keyword_case == "upper" else fragment.lower()
    assert expected in laid_out(sql, dialect, cased(keyword_case))


# `{n}` is a listed name, `{k}` the same word where it is a keyword, both spelled `word`.
SHIELDS = [
    *[(sql, "null", DIALECTS) for sql in (
        "create view v ({n}, b) as select {k}, 1;",
        "create table t ({n}, b) as select {k}, 1;",
        "create table t ({n}, a int not {k});",
        "create table t (a int not {k} references r ({n}));",
        "create table t (a int not {k}, unique ({n}));",
        "insert into t ({n}, b) select {k}, 1;",
    )],
    ("alter view v ({n}, b) as select {k}, 1;", "null", ("snowflake", "tsql")),
    ("create table t (a int not {k}) partitioned by ({n});", "null", ("databricks",)),
    ("create table t (a int not {k}) on ps ({n});", "null", ("tsql",)),
    ("select transform (x, {k}) using 'cat' as ({n}, d) from u;", "null", ("databricks",)),
    ("copy t ({n}, b) from 'f' {k} 'x';", "null", ("postgres", "redshift")),
    ("copy into t ({n}, b) from (select {k} from @s);", "null", ("snowflake",)),
    ("create table t ({n}, a int {k});", "unique", DIALECTS),
    ("create view v ({n}, b) as select * {k} (a) from t;", "exclude", ("redshift", "snowflake")),
    ("insert into t ({n}, b) select * {k} (a) from t;", "exclude", ("redshift", "snowflake")),
]
SHIELDED = [(sql, word, dialect) for sql, word, dialects in SHIELDS for dialect in dialects]


@pytest.mark.parametrize("source", [str.upper, str.lower])
@pytest.mark.parametrize(("sql", "word", "dialect"), SHIELDED)
def test_a_listed_name_does_not_shield_the_keyword(sql, word, dialect, source):
    """Each is cased as what it is where it stands, on the first run."""
    statement = source(sql.replace("{n}", word).replace("{k}", word))
    written = source(word)
    folds = ["preserve", *([identifiercase.FOLDS[dialect]]
                           if dialect in identifiercase.FOLDS else [])]
    as_keyword = {"upper": word.upper(), "lower": word.lower(),
                  "capitalize": word.capitalize(), "preserve": written}
    wrong = []
    for keyword_case in KEYWORD_CASES:
        for identifier_case in folds:
            name = (written if identifier_case == "preserve"
                    else identifiercase.fold(word, identifier_case))
            expected = [name if part == "{n}" else as_keyword[keyword_case]
                        for part in re.findall(r"\{[nk]\}", sql)]
            style = replace(HOUSE, keyword_case=keyword_case, identifier_case=identifier_case)
            first = format_sql(statement, dialect, style)
            again = format_sql(first.text, dialect, style)
            found = re.findall(rf"(?i)\b{word}\b", first.text)
            if first.declines or again.text != first.text or found != expected:
                wrong.append((keyword_case, identifier_case, first.text, first.declines))
    assert not wrong, wrong[:3]


@pytest.mark.parametrize(("sql", "dialect"), [
    ("select transform(transform(a, x -> x), b) using 'c' as ({}, q) from u;", "databricks"),
    ("create view v ({}, b) as select transform(a, x -> x) from u;", "databricks"),
])
def test_a_list_inside_another_leaves_the_outer_one_a_name_list(sql, dialect):
    out = format_sql(sql.format("exclude"), dialect, HOUSE).text
    assert "(exclude, " in out


def crossed(statement: str, dialect: str):
    """Each preset at each `keyword_case`, the latter crossed with `identifier_case`; each
    output run a second time."""
    folds = ["preserve", *([identifiercase.FOLDS[dialect]]
                           if dialect in identifiercase.FOLDS else [])]
    for preset in PRESETS:
        for keyword_case in KEYWORD_CASES:
            for identifier_case in folds:
                style = replace(cased(keyword_case, preset), identifier_case=identifier_case)
                first = format_sql(statement, dialect, style)
                again = format_sql(first.text, dialect, style)
                assert again.text == first.text, (preset, keyword_case, identifier_case)
                yield keyword_case, identifier_case, first


# A table named like a date function: the words in its brackets read as date units.
DATED = [
    *[(sql, dialect) for dialect in DIALECTS for sql in (
        "create table {t} (Year, Month) as select 1, 2;",
        "insert into {t} (Year, Month) select 1, 2;",
        "create table x (a int references {t} (Year, Month));",
        "create table {t} (a int, unique (Year, Month));",
    )],
    ("copy {t} (Year, Month) from 'f';", "postgres"),
    ("copy {t} (Year, Month) from 'f';", "redshift"),
    ("copy into {t} (Year, Month) from @s;", "snowflake"),
    ("alter view {t} (Year, Month) as select 1, 2;", "snowflake"),
    ("alter view {t} (Year, Month) as select 1, 2;", "tsql"),
    ("create table x (a int) on {t} (Year);", "tsql"),
]


@pytest.mark.parametrize("table", ["EXTRACT", "DATE_PART", "DATEPART", "DATE_TRUNC"])
@pytest.mark.parametrize(("sql", "dialect"), DATED)
def test_a_listed_name_that_reads_as_a_date_unit(sql, dialect, table):
    statement = sql.format(t=table)
    for keyword_case, identifier_case, result in crossed(statement, dialect):
        if identifier_case != "preserve":
            continue        # a folded date-unit word is declined, on main too: a fixed point only
        where = (keyword_case, result.text)
        assert not result.declines, (where, result.declines)
        names = ["Year"] if " on " in sql else ["Year", "Month"]
        assert re.findall(r"(?i)\b(?:year|month)\b", result.text) == names, where


# Layouts that are abandoned, so the output's words are cased from the input's.
ABANDONED = [
    ("insert overwrite into t (Name, Amount) select 1, 2 from src;", "snowflake"),
    ("insert into t (Name, Amount) select a::int, b from t;", "tsql"),
    ("create view v (Name, Amount) as select a::int, b from t;", "tsql"),
    ("create table t (Name, Amount) as select a::int, b from t;", "tsql"),
    ("create view v (Null, Amount) as select * exclude (a) from t where x IS NOT NULL;",
     "databricks"),
]


@pytest.mark.parametrize(("sql", "dialect"), ABANDONED)
def test_a_listed_name_in_an_abandoned_layout(sql, dialect):
    """The keywords are still cased and the names still kept: the only decline is the
    layout's."""
    name = sql[sql.index("(") + 1:sql.index(",")]
    for keyword_case, identifier_case, result in crossed(sql, dialect):
        where = (keyword_case, identifier_case, result.text, result.declines)
        assert all(d.reason.startswith("layout abandoned") for d in result.declines), where
        names = {name} if identifier_case == "preserve" else {
            name, identifiercase.fold(name, identifier_case)}
        assert re.search(r"\(\s*(\w+)", result.text).group(1) in names, where
        if keyword_case in ("lower", "capitalize"):
            word = result.text.split()[0]
            assert word == getattr(word, keyword_case)(), where
        if "NOT NULL" in sql and keyword_case == "lower":
            assert "not null" in result.text, where
