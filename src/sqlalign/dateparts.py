"""The unit of a date function (`month` in `DATEPART(month, d)`) is a word of the
grammar. It is cased with the keywords, by where it stands and never by how it is
spelled: a column or a JSON key called `month` elsewhere in the statement keeps its
case. The tree and the token stream are read the same way here, so the layout, the
lowercase pass, the source recase and both guards agree.
"""
from __future__ import annotations

from sqlglot import exp

# The functions whose bare first argument is a unit, by dialect, with the argument
# counts of the forms that take one. The same name has other forms where the first
# argument is a value (Databricks `datediff(end, start)` is two arguments, its unit
# form `datediff(unit, start, end)` three), so a word is a unit only in a count listed
# here and is left as written in any other. Where a function takes a string for the
# unit (`date_part('month', d)` in Postgres) a bare word is a column.
_BARE_UNIT_FUNCTIONS: dict[str, dict[str, frozenset[int]]] = {
    "tsql": {"DATEPART": frozenset({2}), "DATENAME": frozenset({2}), "DATETRUNC": frozenset({2}),
             "DATEADD": frozenset({3}), "DATEDIFF": frozenset({3}),
             "DATEDIFF_BIG": frozenset({3})},
    "snowflake": {"DATE_PART": frozenset({2}), "DATEPART": frozenset({2}),
                  "DATE_TRUNC": frozenset({2}), "DATEADD": frozenset({3}),
                  "DATEDIFF": frozenset({3}), "TIMESTAMPADD": frozenset({3}),
                  "TIMESTAMPDIFF": frozenset({3})},
    "redshift": {"DATE_PART": frozenset({2}), "DATEPART": frozenset({2}),
                 "DATEADD": frozenset({3}), "DATEDIFF": frozenset({3})},
    "databricks": {"DATEADD": frozenset({3}), "DATEDIFF": frozenset({3}),
                   "DATE_ADD": frozenset({3}), "DATE_DIFF": frozenset({3}),
                   "TIMESTAMPADD": frozenset({3}), "TIMESTAMPDIFF": frozenset({3})},
}


BARE_UNIT_DIALECTS = frozenset(_BARE_UNIT_FUNCTIONS)


def takes_unit(function: str, arguments: int, dialect: str) -> bool:
    """Whether `function`, called with `arguments` arguments, takes a unit first.
    `EXTRACT(unit FROM x)` does in every dialect, whatever the count."""
    name = function.upper()
    return name == "EXTRACT" or arguments in _BARE_UNIT_FUNCTIONS.get(
        dialect.lower(), {}).get(name, ())


UNIT_WORDS = frozenset({
    "YEAR", "YEARS", "QUARTER", "QUARTERS", "MONTH", "MONTHS", "WEEK", "WEEKS", "DAY", "DAYS",
    "HOUR", "HOURS", "MINUTE", "MINUTES", "SECOND", "SECONDS", "MILLISECOND", "MILLISECONDS",
    "MICROSECOND", "MICROSECONDS", "NANOSECOND", "NANOSECONDS", "DAYOFYEAR", "DAYOFWEEK",
    "YY", "YYYY", "QQ", "Q", "MM", "M", "DY", "Y", "WK", "WW", "DW", "W", "HH", "MI", "N", "SS",
    "S", "MS", "MCS", "NS", "DD", "D", "ISO_WEEK", "ISOWK", "ISOWW", "TZ", "TZOFFSET",
    "DECADE", "CENTURY", "MILLENNIUM", "EPOCH", "DOW", "DOY", "WEEKDAY"})


def argument_count(texts: list[str], opening: int) -> int:
    """The arguments of the call whose `(` is `texts[opening]`: its top-level commas
    plus one. 0 for an empty call and for one never closed."""
    depth = 0
    commas = 0
    for k in range(opening, len(texts)):
        text = texts[k]
        if text in ("(", "["):
            depth += 1
        elif text in (")", "]"):
            depth -= 1
            if depth == 0:
                return commas + 1 if k > opening + 1 else 0
        elif text == "," and depth == 1:
            commas += 1
    return 0


def unit_flags(texts: list[str], dialect: str) -> list[bool]:
    """Per token of `texts`, whether it is the unit of a date function: a unit word
    right after the `(` of a call whose argument count takes one."""
    flags = [False] * len(texts)
    for k in range(2, len(texts)):
        if (texts[k - 1] == "(" and texts[k].upper() in UNIT_WORDS
                and takes_unit(texts[k - 2], argument_count(texts, k - 1), dialect)):
            flags[k] = True
    return flags


def part_is_unit(call: exp.Extract, dialect: str) -> bool:
    """Whether the bare first word of `call` is a unit: always in `EXTRACT(x FROM d)`, but
    `date_part(x, d)`, which parses to the same node, takes a column there in Postgres."""
    from sqlalign.written import CALL

    return takes_unit(call.meta.get(CALL, "EXTRACT"), 2, dialect)


def extract_unit(node: exp.Expression) -> bool:
    """Whether `node` is the `x` of `EXTRACT(x FROM d)`: a unit whatever it spells, where
    the first word of `date_part(x, d)` may be a column."""
    from sqlalign.written import CALL

    return (isinstance(node.parent, exp.Extract) and node.arg_key == "this"
            and node.parent.meta.get(CALL, "EXTRACT").upper() == "EXTRACT")


def unit_position(node: exp.Expression, dialect: str) -> bool:
    """Whether `node` stands where a date function's unit does, whatever it spells."""
    if isinstance(node, exp.Var):
        parent = node.parent
        if isinstance(parent, exp.Extract) and node.arg_key == "this":
            return part_is_unit(parent, dialect)
        return node.arg_key == "unit" or _first_argument(node, parent, dialect)
    if not isinstance(node, exp.Identifier) or node.args.get("quoted"):
        return False
    column = node.parent
    return isinstance(column, exp.Column) and _first_argument(column, column.parent, dialect)


def is_unit(node: exp.Expression, dialect: str) -> bool:
    """Whether `node` of a parse is a date function's unit, as written."""
    text = node.this if isinstance(node, (exp.Var, exp.Identifier)) else None
    return (isinstance(text, str) and text.upper() in UNIT_WORDS
            and unit_position(node, dialect))


def _first_argument(node, call, dialect: str) -> bool:
    return (isinstance(call, exp.Anonymous) and isinstance(call.this, str)
            and takes_unit(call.this, len(call.expressions), dialect)
            and call.expressions[0] is node)       # not `==`: `datepart(day, day)`


def upper_units(node: exp.Expression, dialect: str) -> exp.Expression:
    """A copy of `node` with every date-part unit upper-cased: the house case, which
    the lowercase pass turns into the style's."""
    if not any(is_unit(child, dialect) for child in node.walk()):
        return node
    copy = node.copy()
    for child in list(copy.walk()):
        if is_unit(child, dialect):
            child.set("this", child.this.upper())
    return copy
