"""One step of indentation, as the layout asks for it.

`Style.indent_width` is how far a nested construct sits in from the one that holds
it. A column that hangs from a word (`anchor + len("SELECT ")`, a leading comma two
columns before its item) is alignment and never goes through here.
"""
from sqlalign.casing import active_style
from sqlalign.ir import step_in


def step(anchor: int) -> int:
    """`anchor` moved in by one step of `indent_width`: a nested construct's
    own indentation, as against a column that hangs from a word (`anchor + 7`)."""
    width = active_style().indent_width
    return step_in(anchor, width, width)


def indent_text(steps: int = 1) -> str:
    """The whitespace of `steps` indent steps, for a row written as text rather
    than as a `Line`: a tab each under `indent_style = "tabs"`, else spaces."""
    style = active_style()
    return ("\t" if style.indent_style == "tabs" else " " * style.indent_width) * steps


def item_col(anchor: int) -> int:
    """The column the items of a list a step in from `anchor` start at, two past
    the comma that leads the later ones. A subquery or list that opens a block
    puts its body there, and its closing `)` there too one level out."""
    return step(anchor) + 2


def item_pad() -> str:
    """The whitespace before the first item of a list a step in: where the items
    that follow a leading comma sit, two columns past the comma."""
    return indent_text() + "  "
