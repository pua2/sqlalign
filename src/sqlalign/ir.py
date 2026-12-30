"""What the layout emits and `align` renders: rows of tagged segments."""

from dataclasses import dataclass, field


class Col(int):
    """A column that remembers how many whole indent steps lead it.

    `indent_style = "tabs"` writes a line's leading indentation as tabs and keeps
    every column that hangs from a word as spaces, so a column has to say which
    part of it is indentation. `steps` counts the `unit`-wide steps at its left
    that are indentation and nothing else; a hang added after them (`col + 7`) keeps
    the count, because the steps still lead the line. A column built without a step,
    or by arithmetic that cannot say (a plain `int`), writes spaces: the safe
    direction, since a tab and its spaces are the same whitespace to every check.

    Where an indent is nested under an anchor, use `nest`. `+` is a hang.
    """

    steps: int
    unit: int

    def __new__(cls, value: int, steps: int = 0, unit: int = 1) -> "Col":
        col = super().__new__(cls, value)
        col.steps, col.unit = steps, unit
        return col

    def __add__(self, other):
        if isinstance(other, Col):
            return int(self) + int(other)
        return Col(int(self) + other, self.steps, self.unit)

    __radd__ = __add__

    def __sub__(self, other):
        if isinstance(other, Col):
            return int(self) - int(other)
        return Col(int(self) - other, self.steps, self.unit)

    @property
    def pure(self) -> bool:
        """Whether the column is nothing but indent steps, so a step after it is one."""
        return self.steps * self.unit == self


def step_in(col: int, columns: int, unit: int) -> Col:
    """`col` moved `columns` further in as indentation: each whole `unit` of them
    is a step, provided nothing but steps lead `col` already."""
    lead = col.steps if isinstance(col, Col) and col.unit == unit else 0
    pure = lead * unit == col
    return Col(int(col) + columns, lead + columns // unit if pure else lead, unit)


def nest(anchor: int, relative: int) -> int:
    """A line indented `relative` from an `anchor`, as an absolute column: the
    anchor's steps lead it, then the relative indent's own when nothing but steps
    came before."""
    total = int(anchor) + int(relative)
    if not isinstance(anchor, Col):
        if anchor == 0 and isinstance(relative, Col):
            return Col(total, relative.steps, relative.unit)
        return total
    steps = anchor.steps
    if anchor.pure and isinstance(relative, Col) and relative.unit == anchor.unit:
        steps += relative.steps
    return Col(total, steps, anchor.unit)


def leading(indent: int, tabs: bool) -> str:
    """The whitespace that puts a row at column `indent`."""
    if tabs and isinstance(indent, Col):
        steps = min(indent.steps, indent // indent.unit)
        return "\t" * steps + " " * (int(indent) - steps * indent.unit)
    return " " * indent


@dataclass
class Seg:
    """A piece of a row, tagged with what `align` may line it up as."""

    text: str
    scope: str | None = None
    kind: str | None = None    # item|op|alias|on|as|table|type|constraint|then
    # No space follows this segment: a leading comma written against its item
    # (`leading_comma_space = false`).
    glue: bool = False
    # Text left as the author wrote it (`layout.verbatim_text`), comments and all.
    written: bool = False


@dataclass
class Line:
    """One row: its indent and its segments."""

    indent: int
    segs: list[Seg] = field(default_factory=list)
    # Own-line comments that precede this row, each printed on a line of its own
    # directly above it, at the column the row's text starts. Carried on the row
    # rather than as rows of their own so a pass that looks at the line above
    # (a relocated comma, a trailing AND) still finds the row's real neighbour.
    above: list[str] = field(default_factory=list)
    # A continuation row of an expression wrapped across rows hangs from the
    # segment that starts it: `(seg, offset)` puts the row's indent `offset`
    # columns right of where `seg` starts once alignment has placed it, so the
    # hang follows the column the resolver pads that segment to. `indent` is the
    # unpadded estimate, used until the segment is placed.
    hang: tuple["Seg", int] | None = None
    # Blank rows written above this row (and above the comments it carries):
    # `blank_lines_between_clauses`.
    blank: int = 0
    # The WHERE/HAVING/QUALIFY/ON condition this row is the last row of, by node id: a
    # statement that ends on this row prints its `;` here (`conditions.counting_terminator`).
    ends: int | None = None


RIGHT_ALIGNED = {"op", "on"}

# A comment segment. Tagged so the sites that glue punctuation onto the END of a
# row: `joiner_head` under trailing booleans, commas.py under trailing commas --
# can place it before the comment. Appending blindly to the last segment puts
# the punctuation inside a `--` comment, so the row loses its separator.
#
# `kind` alone is inert for alignment: align.py only aligns a segment carrying
# BOTH a scope and a kind, and a comment never gets a scope.
COMMENT_KIND = "comment"


def comment_seg(text: str) -> "Seg":
    return Seg(text, kind=COMMENT_KIND)


def is_line_comment(verbatim: str) -> bool:
    """Whether a comment's source text runs to the end of its line: `--`, or
    Snowflake's `//` (a comment only reaches here starting with `//` in a
    dialect that has them)."""
    return verbatim.startswith(("--", "//"))


def split_block_then_line(comments: str) -> tuple[str, str] | None:
    """`(block comments, line comment)` for the comments of one row when a `--` note ends
    them (`/* a */ -- b`), else None. A marker inside a block comment is not a note."""
    at = 0
    while at < len(comments):
        if comments[at].isspace():
            at += 1
        elif comments.startswith("/*", at):
            end = comments.find("*/", at + 2)
            if end < 0:
                return None
            at = end + 2
        elif is_line_comment(comments[at:]):
            return (comments[:at].rstrip(), comments[at:]) if at else None
        else:
            return None
    return None


def split_trailing_comments(segs: list["Seg"]) -> tuple[list["Seg"], list["Seg"]]:
    """`(content, trailing comments)` -- the comment run at the end of a row."""
    cut = len(segs)
    while cut and segs[cut - 1].kind == COMMENT_KIND:
        cut -= 1
    return segs[:cut], segs[cut:]
