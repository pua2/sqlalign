"""Stops sqlglot 30.14 through 30.20 looping on a `NOT` that starts no column constraint.

In a bracketed column list, `NOT` is tried as a column constraint. When no constraint
follows it, `_parse_not_constraint` puts the `NOT` back and returns nothing, and
`_parse_column_constraint` then steps back once more for the same token. The cursor is
left in front of the comma before `NOT`, so the list reads that comma and the `NOT` for
ever: `INSERT INTO t (b, NOT) VALUES (1, 2)` never returns, nor does `CREATE TABLE t
(a int, NOT int)`. sqlglot 30.21 returns to where the keyword was; this gives the same
result on the releases before it by leaving the one step back to the caller, so the
statement is a parse error and passes through like any other.

A parse that did return changes too, where the second step back had let it go on:
`CREATE TABLE t (a int CHECK (a > 0) NOT ENFORCED)` was a `Command`, declined as an
unparsed statement, and is now a parse error, as on 30.21 and later. The text passed
through is the same; the warning and the `--report` cause are not.

Scope: only `_parse_not_constraint` on sqlglot's base parser, only below 30.21. It is the
one method behind `NOT` in every dialect, so every dialect's parser gets it. Both callers
put the cursor back themselves when nothing is returned. `NOT` is the only word that
loops: it is reserved, so it is not read as the column's name first. A method whose
source can be read and differs from the one copied here is left alone. Where the source
cannot be read (an install without its `.py` files) it is replaced: every release below
30.21 has the same method.
"""
import hashlib
import inspect

import sqlglot
from sqlglot import exp
from sqlglot.parser import Parser

from sqlalign.propertyloop import _version

FIXED_IN = (30, 21)


def _parse_not_constraint(self) -> exp.Expr | None:
    """sqlglot 30.14's method without its own step back, which its callers already take."""
    if self._match_text_seq("NULL"):
        return self.expression(exp.NotNullColumnConstraint())
    if self._match_text_seq("CASESPECIFIC"):
        return self.expression(exp.CaseSpecificColumnConstraint(not_=True))
    if self._match_text_seq("FOR", "REPLICATION"):
        return self.expression(exp.NotForReplicationColumnConstraint())
    return None


# sha256 of sqlglot's source for the method, identical on 30.14.0 through 30.22.0
STOCK = "a6198852e6a9e44dad824e7a31a6e04b385dc7790c3f382c36774a421737a75d"


def _is_stock() -> bool:
    """False when the base parser's method can be read and is not the one this module
    copied. Where its source cannot be read (an install without its
    `.py` files) the version gate decides."""
    try:
        source = inspect.getsource(Parser.__dict__["_parse_not_constraint"].__code__)
    except (OSError, TypeError, AttributeError):
        return True
    return hashlib.sha256(source.encode()).hexdigest() == STOCK


def install() -> bool:
    """Patch the parser when the installed sqlglot loops; True when it did."""
    if _version(sqlglot.__version__) >= FIXED_IN or not _is_stock():
        return False
    Parser._parse_not_constraint = _parse_not_constraint
    return True


install()
