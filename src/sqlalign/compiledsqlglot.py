"""Compiled sqlglot (`sqlglot[c]`, the sqlglotc package) cannot be used, and is said so.

sqlalign reads SQL and writes it back through its own subclasses of sqlglot's parser and
generator classes, and a compiled class cannot be subclassed from Python: every statement
failed to parse and was passed through. Patching the compiled classes instead would not
do, since calls between their own methods skip a replaced one. The command loads sqlglot's
source instead (`command`), so this is what the library says, and the command when it
cannot.
"""
from functools import cache

from sqlglot.generator import Generator
from sqlglot.parser import Parser

from sqlalign.command import REFUSAL


@cache
def _subclassable() -> bool:
    """Whether sqlglot's parser and generator can be subclassed. A subclass of each is
    allocated and never initialised, which is the step a compiled class refuses."""
    try:
        for base in (Parser, Generator):
            probe = type("_Probe", (base,), {})
            probe.__new__(probe)
    except TypeError:
        return False
    return True


def refusal() -> str | None:
    """Why sqlalign cannot run on the installed sqlglot, or None."""
    return None if _subclassable() else REFUSAL
