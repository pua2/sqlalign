"""Style options. Layout handlers read these rather than hard-coding literals."""
import re
from dataclasses import dataclass, field, replace

from sqlalign.config import Width

# User-facing alignment targets, mapped to the internal segment kinds that
# implement them. Names are config-file surface: adding one is safe, renaming
# one is a breaking change.
ALIGN_TARGETS: dict[str, frozenset[str]] = {
    "aliases":            frozenset({"as", "eq", "alias"}),  # both of the next two
    "column_aliases":     frozenset({"as", "eq"}),           # `x AS foo`, `foo = x`
    "table_aliases":      frozenset({"alias"}),              # `FROM orders o`
    "table_names":        frozenset({"table"}),              # the table after FROM/JOIN
    "operators":          frozenset({"op"}),                 # =, !=, <, LIKE, IS ...
    "join_conditions":    frozenset({"on"}),                 # the ON/AND column
    "case_results":       frozenset({"then"}),               # THEN in a short-form CASE
    "column_types":       frozenset({"type"}),               # CREATE TABLE types
    "column_constraints": frozenset({"constraint", "nul", "enc"}),
    "trailing_comments":  frozenset({"comment"}),            # `-- note` on consecutive rows
    "values":             frozenset({"cell"}),               # VALUES rows, column by column
}

ALL_ALIGN_TARGETS = frozenset(ALIGN_TARGETS)

# `align` alone enables every target except the opt-in ones. `table_names` pads the
# FROM/JOIN keyword so table names share a column: a different published style rather
# than a refinement of this one. `trailing_comments` and `values` are alignments the
# house style never had, so the output of a file that holds either stays as it was
# until a team asks. All three remain legal settings.
OPT_IN_ALIGN_TARGETS = frozenset({"table_names", "trailing_comments", "values"})
HOUSE_ALIGN_TARGETS = ALL_ALIGN_TARGETS - OPT_IN_ALIGN_TARGETS

# Dialects whose emitted keywords are verified valid.
#
# The AST check cannot catch dialect-invalid output. sqlglot parses more
# leniently than any single engine: T-SQL `SELECT TOP 10 id` yields the same
# `Limit` node Postgres uses, the layout emits `LIMIT`, and sqlglot reads that
# back as T-SQL too, so the comparison passes and SQL Server rejects the
# result. Adding a dialect means auditing every keyword the handlers emit.
SUPPORTED_DIALECTS = frozenset({"databricks", "postgres", "redshift", "snowflake", "tsql"})


# The values `function_case` and `type_case` take, and the ones `keyword_case` takes beside
# `keyword` (which only the first two have: they follow `keyword_case`).
NAME_CASES = ("keyword", "upper", "lower", "preserve", "capitalize")
KEYWORD_CASES = ("upper", "lower", "preserve", "capitalize")
# The values `literal_case` takes: `follow` is `keyword_case`.
LITERAL_CASES = ("follow", "preserve", "upper", "lower")


def recased_only(old: str, new: str) -> bool:
    """Whether `new` is `old` in other letter case and nothing else: a change that simple
    case mapping undoes, in both directions. `straße` upper-cases to `STRASSE`, `kayıt` to
    `KAYIT` and `ſ` to `S`, and the Kelvin sign lower-cases to `k`, each of them another
    letter."""
    return len(new) == len(old) and new.lower() == old.lower() and new.upper() == old.upper()


def capitalized(word: str) -> str:
    """`word` with the first letter of each of its words upper case and the rest lower:
    `Select`, `Group By`, `Current_date`."""
    return re.sub(r"\S+", lambda found: found.group().capitalize(), word)


@dataclass(frozen=True)
class Style:
    """Every setting of the layout. The defaults are the house style."""

    width: Width = field(default_factory=Width)

    # Master switch. Off emits every segment one space apart, keeping the
    # same line structure without the padding.
    align: bool = True

    # Which targets participate when `align` is on. An omitted target is
    # emitted untagged, so its column collapses to single spaces.
    align_targets: frozenset[str] = field(default_factory=lambda: HOUSE_ALIGN_TARGETS)

    # The most spaces a column may pad a row past where it falls on its own. `None` pads
    # every row to the widest one, as ever. An integer N takes the column from the largest
    # set of rows whose positions are within N of each other (ties: fewer pad spaces in
    # all, then the leftmost), at the widest position in it; a row outside the set,
    # wider or narrower, is an outlier: it does not set the column and is written one
    # space after what precedes it.
    align_max_gap: int | None = None

    # Whether to format inside dollar-quoted ($$) plpgsql bodies. Off passes
    # the whole CREATE FUNCTION/PROCEDURE through byte-identical.
    format_dollar_bodies: bool = True

    # Whether to also lay out the scripting bodies `format_dollar_bodies` does not reach:
    # Snowflake Scripting (`CREATE PROCEDURE ... AS $$ ... $$` and `EXECUTE IMMEDIATE
    # $$ ... $$`), Databricks SQL scripting (a `BEGIN ... END` compound statement) and
    # Postgres `DO $$ ... $$`. They are laid out as a `$$` body is (`body_indent`,
    # `body_blank_lines`, statements one per row). Off passes them through as 1.7 did.
    format_script_bodies: bool = False

    # `hanging` hangs each continuation from the word that opens it (the house look).
    # `block` puts a clause keyword on its own row with its contents a step in, and
    # closes a parenthesis or CASE that spans rows at its opener's indent. It aligns
    # no column in a query, whatever `align` says (`sqlalign.block`).
    layout_style: str = "hanging"   # "hanging" | "block"

    # Where the separator sits in a stacked list.
    comma_position: str = "leading"  # "leading" | "trailing"

    # Where AND/OR sit when a predicate spans lines.
    boolean_operator_position: str = "leading"  # "leading" | "trailing"

    # Where `||` and the arithmetic operators sit when a chain of them spans lines.
    operator_position: str = "leading"  # "leading" | "trailing"

    # A project's own words: cased as keywords where a statement reads one as a bare value
    # (`using hudi`), or as functions where it calls one. Never a name.
    extra_keywords: tuple[str, ...] = ()
    extra_functions: tuple[str, ...] = ()

    # Keep a line break the author put between two items of a list or clause, even where the
    # two would fit one line.
    keep_line_breaks: bool = False

    # Whether a construct that fits its line stays there ("fit") or is always broken one
    # part to a row ("expanded"). The select list is one item to a row already.
    column_list_layout: str = "fit"   # "fit" | "expanded"
    case_layout: str = "fit"          # "fit" | "expanded"
    in_list_layout: str = "fit"       # "fit" | "expanded"
    between_layout: str = "fit"       # "fit" | "expanded"
    boolean_layout: str = "fit"       # "fit" | "expanded"

    # Whether a JOIN's ON rides the table-reference line or drops below it.
    # `own_line` retires the FROM-block-global ON column, so `join_conditions`
    # has nothing to act on.
    on_placement: str = "inline"     # "inline" | "own_line"

    # Whether the first select item rides the SELECT line.
    select_placement: str = "inline"   # "inline" | "own_line"

    # `river` right-aligns root keywords so their last character lands on the
    # gutter, putting every clause body in one column. A keyword wider than the
    # gutter hangs on the far side.
    clause_keyword_align: str = "left"   # "left" | "river"

    # The column a river's keywords right-align to. 6 is the width of SELECT.
    river_gutter: int = 6

    # List indent under `select_placement="own_line"`. Ignored when inline,
    # where the column is len("SELECT "). Its own width: `indent_width` does not
    # move it, so a team that wants both at 4 sets both (the dbt preset states 4).
    select_indent: int = 2

    # One step of indentation: how far a nested construct sits in from the one
    # that holds it (a CTE or subquery body, a stacked list, an own-line ON, a
    # wrapped continuation, a CASE result). A column that hangs from a word (the
    # select list under `SELECT `, a leading comma, `AND` under `WHERE`) is
    # alignment, not indentation, and does not move with it. 2 is today's output.
    indent_width: int = 2

    # How the indentation is written. `tabs` writes each whole step that leads a
    # line as one tab, counted as `indent_width` columns for `width`; alignment
    # padding and any hang after the indent stay spaces.
    indent_style: str = "spaces"     # "spaces" | "tabs"

    # `fit` writes an `IF c THEN stmt; END IF;` the author wrote on one line as one row
    # when it fits; `expanded` always lays an `IF` out on rows (`$$` bodies: a T-SQL
    # `IF` is always on rows).
    if_layout: str = "fit"           # "fit" | "expanded"

    # Whether the query after `EXPLAIN [ANALYZE] [VERBOSE] [(options)]` starts on the
    # row below the keywords or on their row, the rest of it indented to match.
    explain_placement: str = "own_line"   # "own_line" | "inline"

    # Where the query of a `$$` body's `FOR v IN SELECT ... LOOP` and `RETURN QUERY SELECT`
    # starts: a step under those words (`stepped`) or on their row, the rest of it indented to
    # match (`inline`). `SELECT ... INTO` is one statement with its query and starts on its
    # own row either way.
    body_query_placement: str = "stepped"   # "stepped" | "inline"

    # The blank line between the last CTE's `)` and the query it serves. `keep` is the
    # house rule: one wherever a WITH precedes its query (a subquery's included), none in
    # CREATE ... AS, INSERT INTO t WITH ... SELECT and WITH ... INSERT. `drop` writes none
    # anywhere; `add` writes one in all of them. Blank lines
    # between two CTEs are not affected.
    blank_after_with: str = "keep"   # "keep" | "drop" | "add"

    # Blank lines between the elements of a plpgsql body (DECLARE, BEGIN, each
    # statement, END), and after the `AS $$` line. Separate from
    # `blank_lines_between_statements`. 1.7 put one.
    body_blank_lines: int = 0

    # Whether a column is padded only when no row it pads ends up past `width`. `True` is the
    # house rule: a scope that padding would push past the width is not padded at all. `False`
    # pads every row to the widest one whatever the width (1.7).
    align_within_width: bool = True

    # Whether a leading comma is followed by a space (`, b`) or stands against its item
    # (`,b`). The item stays in its column either way: the comma moves one column right.
    # Ignored under `comma_position = "trailing"`.
    leading_comma_space: bool = True

    # Blank lines between the clauses of a query (`FROM`, `WHERE`, `GROUP BY`, `ORDER BY`,
    # ...), each query on its own. 0 writes none.
    blank_lines_between_clauses: int = 0

    # Where the `;` of a statement that spans several rows stands: at the end of its last
    # row (`inline`) or on a row of its own (`own_line`). A one-row statement keeps it.
    semicolon_placement: str = "inline"      # "inline" | "own_line"

    # Whether the off/on markers of other formatters (Redgate SQL Prompt, sql-formatter,
    # sql-parser-cst) fence a region left as written, as `-- sqlalign: off` does.
    other_off_markers: bool = False

    # How far a procedure body's statements sit in from its BEGIN and END. `None`
    # is one `indent_width`, in a `$$` body and a T-SQL body alike. An integer sets
    # it for both; a nested construct steps in by it again in T-SQL and by
    # `indent_width` in a `$$` body. 0 is 1.7's flush `$$` body (a lone declaration
    # then rides its `DECLARE` line). It is also the width of a leading tab on a
    # line of a body kept as written.
    body_indent: int | None = None

    # What a leading tab on a line of a statement kept as written inside a procedure body
    # becomes. `spaces` writes `body_indent` (or `indent_width`) spaces, so a body has one
    # kind of indentation; `keep` leaves the tab, as 1.7 did, mixed with the laid-out lines.
    body_tabs: str = "spaces"        # "spaces" | "keep"

    # Whether a `$$` body's `IF c THEN` and `ELSIF c THEN` keep `THEN` on the
    # condition's line (the statements go under it, one step in), or `THEN` drops to
    # a row of its own with a lone statement after it (1.7's form).
    then_placement: str = "inline"    # "inline" | "own_line"

    # Mask Jinja/dbt expressions ({{ }}, {% %}, {# #}) so a templated model
    # parses. Placeholders keep the original width, so alignment columns are
    # computed against the real text. Harmless when absent.
    protect_templating: bool = True

    # Case for keywords, built-in function names and type names. Your own
    # functions, identifiers and string literals are never touched. `preserve` writes each
    # keyword in the case it was written in; `capitalize` writes `Select`, `Group By`. Both
    # are set after the layout, which works in upper and in lower case (`laid`).
    keyword_case: str = "upper"      # "upper" | "lower" | "preserve" | "capitalize"

    # Case for the names of the dialect's built-in functions (`SUM`, `coalesce`,
    # `CURRENT_DATE`) and for built-in type names (`int`, `varchar`, `timestamp with
    # time zone`), apart from the keywords around them. `keyword` follows
    # `keyword_case`, which is what every earlier release did; `preserve` keeps the
    # spelling the author wrote. Your own functions and types are names and never
    # change under any value.
    function_case: str = "keyword"   # "keyword" | "upper" | "lower" | "preserve" | "capitalize"
    type_case: str = "keyword"       # "keyword" | "upper" | "lower" | "preserve" | "capitalize"

    # Case for the literals `TRUE`, `FALSE` and `NULL`. `follow` follows `keyword_case`,
    # which is what every earlier release did; `preserve` keeps each as written. The `NULL`
    # of a column constraint is a keyword, not a literal, and follows `keyword_case`.
    literal_case: str = "follow"     # "follow" | "preserve" | "upper" | "lower"

    # Case for the names a dialect folds when they are not quoted: `lower` where it folds
    # to lower (postgres, redshift), `upper` where it folds to upper (snowflake). Never a
    # quoted name, a string or a comment; a `$$` body folds only where it is laid out.
    # `preserve` writes every name as it was written. See `sqlalign.identifiercase` for why
    # the setting must name the dialect's own fold, and why T-SQL and Databricks refuse it.
    identifier_case: str = "preserve"   # "preserve" | "upper" | "lower"

    # The line break written: `auto` keeps the file's own, `lf` and `crlf` set it.
    # Literals and comments keep the breaks they were written with.
    line_ending: str = "auto"        # "auto" | "lf" | "crlf"

    # `None` applies the house rule: one blank line between two multi-line
    # statements, none otherwise. An integer forces that many between every pair.
    blank_lines_between_statements: int | None = None

    # Whitespace at the end of a line, after a `;`, on a line that holds nothing else, and
    # after a comment, is removed. Not inside a string, a quoted name or a block comment, and
    # not inside a statement kept as written. `False` leaves it all as written.
    strip_trailing_whitespace: bool = True

    # How the file ends. `keep` leaves it as written; `ensure` ends it with exactly one line
    # break (a missing one is added, a run of blank lines at the end is cut to none).
    final_newline: str = "keep"      # "keep" | "ensure"

    # The most blank lines in a row anywhere outside a literal, a comment and a statement kept
    # as written: between statements, in a body, at the top of the file. `None` caps nothing.
    # A longer run is cut to this many; a file that begins with blank lines loses them.
    max_blank_lines: int | None = None

    # Whether a blank line written between two tokens of one statement (between select
    # items, between joins, between predicates) is still there after the layout, at the row
    # break where its token landed, up to `max_blank_lines`. `False` drops them, as ever.
    keep_blank_lines_in_statement: bool = False

    # Blank lines between the statements of a T-SQL procedure, function or trigger body (and
    # of a script-level `BEGIN ... END`). `None` is the house rule: one beside a multi-line
    # statement, none between one-liners, one where the source had one. An integer puts
    # exactly that many between every pair, as `body_blank_lines` does in a `$$` body.
    tsql_body_blank_lines: int | None = None

    def fold(self, kind: str = "keyword"):
        """The function that sets a word's case: `kind` is `keyword`, `function` or
        `type`. Under `preserve` it hands the word back as written."""
        choice = {"function": self.function_case, "type": self.type_case}.get(kind, "keyword")
        if choice == "keyword":
            choice = self.keyword_case
        return {"upper": str.upper, "lower": str.lower, "capitalize": capitalized}.get(choice, str)

    @property
    def retargets(self) -> bool:
        """Whether any word is cased after the layout (`tokenguard.retarget`): function and
        type names in a case of their own, or, under upper case keywords, the type of an
        argument with no name (`F(int)`), which the layout leaves as written."""
        return self.keyword_case == "upper" or not (
            self.function_case == self.type_case == "keyword")

    def laid(self, case: str) -> "Style":
        """This style with `keyword_case` set to `case`: what the layout is run under for
        the two values that are set from its output (`preserve`, `capitalize`)."""
        return replace(self, keyword_case=case)

    def __post_init__(self):
        if self.keyword_case not in KEYWORD_CASES:
            raise ValueError("keyword_case must be one of "
                             f"{', '.join(map(repr, KEYWORD_CASES))}, got {self.keyword_case!r}")
        for knob in ("function_case", "type_case"):
            if getattr(self, knob) not in NAME_CASES:
                raise ValueError(f"{knob} must be one of {', '.join(map(repr, NAME_CASES))}, "
                                 f"got {getattr(self, knob)!r}")
        for name in ("extra_keywords", "extra_functions"):
            words = getattr(self, name)
            if isinstance(words, str) or not all(
                    isinstance(w, str) and re.fullmatch(r"[^\W\d]\w*", w) for w in words):
                raise ValueError(f"{name} must be a list of bare words, got {words!r}")
            object.__setattr__(self, name, tuple(words))
        if self.literal_case not in LITERAL_CASES:
            raise ValueError(f"literal_case must be one of {', '.join(map(repr, LITERAL_CASES))}, "
                             f"got {self.literal_case!r}")
        if self.identifier_case not in ("preserve", "upper", "lower"):
            raise ValueError("identifier_case must be 'preserve', 'upper' or 'lower', got "
                             f"{self.identifier_case!r}")
        gap = self.align_max_gap
        if gap is not None and (not isinstance(gap, int) or isinstance(gap, bool) or gap < 0):
            raise ValueError(f"align_max_gap must be a non-negative integer or unset, got {gap!r}")
        if self.layout_style not in ("hanging", "block"):
            raise ValueError(
                f"layout_style must be 'hanging' or 'block', got {self.layout_style!r}")
        if self.if_layout not in ("fit", "expanded"):
            raise ValueError(f"if_layout must be 'fit' or 'expanded', got {self.if_layout!r}")
        if self.explain_placement not in ("own_line", "inline"):
            raise ValueError("explain_placement must be 'own_line' or 'inline', got "
                             f"{self.explain_placement!r}")
        if self.body_query_placement not in ("stepped", "inline"):
            raise ValueError("body_query_placement must be 'stepped' or 'inline', got "
                             f"{self.body_query_placement!r}")
        if self.blank_after_with not in ("keep", "drop", "add"):
            raise ValueError("blank_after_with must be 'keep', 'drop' or 'add', got "
                             f"{self.blank_after_with!r}")
        if self.line_ending not in ("auto", "lf", "crlf"):
            raise ValueError(
                f"line_ending must be 'auto', 'lf' or 'crlf', got {self.line_ending!r}")
        blanks = self.blank_lines_between_statements
        if blanks is not None and (not isinstance(blanks, int) or isinstance(blanks, bool)
                                   or blanks < 0):
            raise ValueError("blank_lines_between_statements must be a non-negative "
                             f"integer or unset, got {blanks!r}")
        if not isinstance(self.strip_trailing_whitespace, bool):
            raise ValueError("strip_trailing_whitespace must be true or false, got "
                             f"{self.strip_trailing_whitespace!r}")
        if not isinstance(self.keep_blank_lines_in_statement, bool):
            raise ValueError("keep_blank_lines_in_statement must be true or false, got "
                             f"{self.keep_blank_lines_in_statement!r}")
        if self.final_newline not in ("keep", "ensure"):
            raise ValueError(
                f"final_newline must be 'keep' or 'ensure', got {self.final_newline!r}")
        for knob in ("max_blank_lines", "tsql_body_blank_lines"):
            value = getattr(self, knob)
            if value is not None and (not isinstance(value, int) or isinstance(value, bool)
                                      or value < 0):
                raise ValueError(f"{knob} must be a non-negative integer or unset, got {value!r}")
        cap = self.max_blank_lines
        if cap is not None:
            for knob in ("blank_lines_between_statements", "body_blank_lines",
                         "tsql_body_blank_lines"):
                value = getattr(self, knob)
                if value is not None and isinstance(value, int) and value > cap:
                    raise ValueError(f"{knob} is {value}, more than max_blank_lines ({cap}), "
                                     "which would cut it back")
            if cap < 1 and self.blank_after_with == "add":
                raise ValueError("blank_after_with is 'add' (one blank line), more than "
                                 f"max_blank_lines ({cap}), which would cut it back")
        unknown = sorted(set(self.align_targets) - ALL_ALIGN_TARGETS)
        if unknown:
            raise ValueError(
                f"unknown align_targets {unknown}; valid: {sorted(ALL_ALIGN_TARGETS)}")
        if self.comma_position not in ("leading", "trailing"):
            raise ValueError(
                f"comma_position must be 'leading' or 'trailing', got {self.comma_position!r}")
        if self.boolean_operator_position not in ("leading", "trailing"):
            raise ValueError("boolean_operator_position must be 'leading' or 'trailing', "
                             f"got {self.boolean_operator_position!r}")
        if self.operator_position not in ("leading", "trailing"):
            raise ValueError("operator_position must be 'leading' or 'trailing', "
                             f"got {self.operator_position!r}")
        for name in ("column_list_layout", "case_layout", "in_list_layout",
                     "between_layout", "boolean_layout"):
            if getattr(self, name) not in ("fit", "expanded"):
                raise ValueError(f"{name} must be 'fit' or 'expanded', "
                                 f"got {getattr(self, name)!r}")
        if self.on_placement not in ("inline", "own_line"):
            raise ValueError(
                f"on_placement must be 'inline' or 'own_line', got {self.on_placement!r}")
        if (not isinstance(self.body_blank_lines, int)
                or isinstance(self.body_blank_lines, bool) or self.body_blank_lines < 0):
            raise ValueError("body_blank_lines must be a non-negative integer, got "
                             f"{self.body_blank_lines!r}")
        if self.body_indent is not None and (not isinstance(self.body_indent, int)
                                             or isinstance(self.body_indent, bool)
                                             or self.body_indent < 0):
            raise ValueError("body_indent must be a non-negative integer or unset, got "
                             f"{self.body_indent!r}")
        for knob in ("align_within_width", "leading_comma_space", "other_off_markers",
                     "format_script_bodies"):
            if not isinstance(getattr(self, knob), bool):
                raise ValueError(f"{knob} must be true or false, got {getattr(self, knob)!r}")
        if self.semicolon_placement not in ("inline", "own_line"):
            raise ValueError("semicolon_placement must be 'inline' or 'own_line', got "
                             f"{self.semicolon_placement!r}")
        gaps = self.blank_lines_between_clauses
        if not isinstance(gaps, int) or isinstance(gaps, bool) or gaps < 0:
            raise ValueError(
                f"blank_lines_between_clauses must be a non-negative integer, got {gaps!r}")
        if self.max_blank_lines is not None and gaps > self.max_blank_lines:
            raise ValueError(f"blank_lines_between_clauses is {gaps}, more than max_blank_lines "
                             f"({self.max_blank_lines}), which would cut it back")
        if self.body_tabs not in ("spaces", "keep"):
            raise ValueError(f"body_tabs must be 'spaces' or 'keep', got {self.body_tabs!r}")
        if self.then_placement not in ("inline", "own_line"):
            raise ValueError(
                f"then_placement must be 'inline' or 'own_line', got {self.then_placement!r}")
        if self.clause_keyword_align not in ("left", "river"):
            raise ValueError("clause_keyword_align must be 'left' or 'river', got "
                             f"{self.clause_keyword_align!r}")
        if (not isinstance(self.river_gutter, int) or isinstance(self.river_gutter, bool)
                or self.river_gutter < 2):
            raise ValueError(f"river_gutter must be an integer >= 2, got {self.river_gutter!r}")
        if self.select_placement not in ("inline", "own_line"):
            raise ValueError("select_placement must be 'inline' or 'own_line', got "
                             f"{self.select_placement!r}")
        if (not isinstance(self.select_indent, int) or isinstance(self.select_indent, bool)
                or self.select_indent < 1):
            raise ValueError("select_indent must be a positive integer, got "
                             f"{self.select_indent!r}")
        if (not isinstance(self.indent_width, int) or isinstance(self.indent_width, bool)
                or self.indent_width < 1):
            raise ValueError(f"indent_width must be a positive integer, got {self.indent_width!r}")
        if self.indent_style not in ("spaces", "tabs"):
            raise ValueError(
                f"indent_style must be 'spaces' or 'tabs', got {self.indent_style!r}")

    @property
    def body_step(self) -> int:
        """The columns the statements of a procedure body sit in from its `BEGIN`:
        `body_indent`, or one `indent_width` where it is unset."""
        return self.indent_width if self.body_indent is None else self.body_indent

    @property
    def tab_width(self) -> int:
        """What one tab in leading whitespace is worth, for text read back. Under
        `tabs` it is `indent_width`, the width the tabs this tool writes were
        counted as; under `spaces` it is the body step, so a tab in a body kept as
        written lands where it always did."""
        return self.indent_width if self.indent_style == "tabs" else (
            self.body_indent or self.indent_width)

    @property
    def body_tab(self) -> int | None:
        """The columns a leading tab on a kept line of a body is written as, or None to
        leave the tab (`body_tabs = "keep"`)."""
        return None if self.body_tabs == "keep" else self.tab_width


HOUSE = Style()

# Settings 1.7 had and 1.8 removed: sqlalign is a formatter, so it changes layout, spacing
# and letter case and never which words or punctuation are written. A config file or flag
# that still sets one fails with this message (a warning under `--no-strict-config`).
_REMOVED = ("was removed in 1.8: sqlalign changes layout, spacing and letter case only, "
            "never which words or punctuation are written")
REMOVED_SETTINGS: dict[str, str] = {
    "neq_style": (f"{_REMOVED}. `<>` and `!=` print as written. To require one spelling, "
                  "use sqlfluff rule CV01 (convention.not_equal, preferred_not_equal_style)."),
    "table_alias_style": (f"{_REMOVED}. An alias keeps the `AS` it was written with. To "
                          "require or forbid it, use sqlfluff rule AL01 (aliasing.table)."),
    "decimal_style": (f"{_REMOVED}. `NUMERIC` and `DECIMAL` print as written. sqlfluff has "
                      "no rule for the choice."),
}

# One line per setting, in the order a starter config presents them. Lives in the
# package rather than in the docs tooling because two things read it: the config
# `--init` writes, and the settings reference on the site. A second copy would
# drift, and the drift would be invisible -- a config comment nobody rereads.
SETTING_SUMMARIES: dict[str, str] = {
    "keyword_case": "Whether SQL keywords are upper- or lowercase.",
    "function_case": "The case of built-in function names: follow keyword_case, or set it.",
    "type_case": "The case of built-in type names: follow keyword_case, or set it.",
    "literal_case": "The case of TRUE, FALSE and NULL: follow keyword_case, or set it.",
    "identifier_case": "Whether unquoted names are folded to the dialect's case.",
    "line_ending": "Which line break is written: the file's own, LF or CRLF.",
    "layout_style": "Whether continuations hang from their opener or indent in blocks.",
    "align": "The master switch for columnar alignment.",
    "align_targets": "Which columns are aligned, when `align` is on.",
    "align_max_gap": "The most spaces a column may pad a row; a wider outlier sits out.",
    "comma_position": "Whether a list's commas lead or trail their line.",
    "boolean_operator_position": "Whether `AND` / `OR` lead or trail their line.",
    "operator_position": "Whether `||` and arithmetic operators lead or trail their line.",
    "extra_keywords": "Words of your own to case as keywords.",
    "extra_functions": "Functions of your own to case as built-in ones are.",
    "keep_line_breaks": "Whether a break you wrote between two items stays.",
    "column_list_layout": "Whether a short bracketed column list stays on one line.",
    "case_layout": "Whether a CASE that fits stays on one line.",
    "in_list_layout": "Whether an IN list that fits stays on one line.",
    "between_layout": "Whether BETWEEN and its AND share a line.",
    "boolean_layout": "Whether an AND/OR chain that fits stays on one line.",
    "if_layout": "Whether a one-line `IF` in a `$$` body stays on one row.",
    "explain_placement": "Whether the query after `EXPLAIN` starts on its own row.",
    "body_query_placement": "Whether a `$$` body's `FOR ... IN` or `RETURN QUERY` query "
                            "starts on its own row.",
    "blank_after_with": "Whether a blank line follows the last CTE before its query.",
    "on_placement": "Whether a join's `ON` rides the join line or takes its own.",
    "select_placement": "Whether the first select item rides the `SELECT` line.",
    "indent_width": "How many columns one step of indentation is.",
    "indent_style": "Whether indentation is written with spaces or tabs.",
    "select_indent": "How far the select list is indented under `SELECT`.",
    "clause_keyword_align": "Whether root clause keywords are left-aligned or form a river.",
    "river_gutter": "How wide the river's gutter is.",
    "width": "The column the formatter tries to stay inside.",
    "blank_lines_between_statements": "How many blank lines separate two statements.",
    "body_blank_lines": "How many blank lines separate statements inside a `$$` body.",
    "tsql_body_blank_lines": "How many blank lines separate statements in a T-SQL body.",
    "max_blank_lines": "The most blank lines in a row: a longer run is cut to this.",
    "keep_blank_lines_in_statement": "Whether a blank line inside one statement is kept.",
    "strip_trailing_whitespace": "Whether whitespace at the end of a line is removed.",
    "final_newline": "Whether the file is made to end with exactly one line break.",
    "align_within_width": "Whether a column is padded only where every row stays in the width.",
    "leading_comma_space": "Whether a leading comma is followed by a space.",
    "blank_lines_between_clauses": "How many blank lines separate the clauses of a query.",
    "semicolon_placement": "Whether a multi-line statement's `;` ends its last row or has its own.",
    "other_off_markers": "Whether other formatters' off/on markers fence a region left as written.",
    "body_indent": "How far a body's statements sit in from its `BEGIN` and `END`.",
    "body_tabs": "Whether a leading tab in a kept body statement becomes spaces.",
    "then_placement": "Whether `THEN` rides the `IF` condition's line or takes its own.",
    "format_dollar_bodies": "Whether `$$ … $$` procedure bodies are formatted at all.",
    "format_script_bodies": "Whether scripting bodies (Snowflake, Databricks, `DO`) are laid out.",
    "protect_templating": "Whether Jinja / dbt templating is masked before parsing.",
}

COMPACT = Style(align=False)

# Named starting points, so a team picks one word instead of reading nine knobs.
# A preset only sets a BASE: config-file keys and command-line flags still layer
# on top of it, so `preset = "compact"` plus `comma_position = "trailing"` is a
# legitimate combination rather than an either/or.
#
# The `dbt` preset was deliberately withheld until `keyword_case` existed, on the
# grounds that a preset getting the commas right and the casing wrong would look
# official while being wrong. With casing, comma position and padding all now
# expressible it is substantially accurate, and it ships with its one remaining
# deviation stated: dbt indents nested blocks 4, sqlalign indents a CTE body 2
# (see the dropped `indent_unit`: sqlalign's indent literals are three
# different concepts, not one knob).
PRESETS: dict[str, dict] = {
    # The columnar house style: aligned, leading separators, ON inline.
    "house": {},
    # Same line structure, no alignment padding. 9 of 10 published SQL style
    # guides produce unpadded output, so this is the widest-reach starting point.
    "compact": {"align": False},
    # Keeps the alignment but moves both separators to the end of the line, for
    # teams that align yet write trailing commas (8 of 10 guides) and trailing
    # booleans (7 of 10).
    "trailing": {"comma_position": "trailing",
                 "boolean_operator_position": "trailing"},
    # dbt / analytics-engineering conventions: lowercase everything, the select
    # list stacked under a bare `select` at 4: dbt's own guide, and the reason
    # this preset states the indent rather than taking the default 2: trailing
    # commas, no columnar padding. Deviation: a CTE body indents 2, not 4.
    "dbt": {"keyword_case": "lower", "comma_position": "trailing", "align": False,
            "select_placement": "own_line", "select_indent": 4},
    # Holywell's river (sqlstyle.guide) and its two verbatim forks. Table-alias
    # padding is off: that column would span rows at two different indents (FROM
    # sits in the gutter, JOINs on the far side of it) and stretch absurdly.
    # River is a structural style, not a columnar one.
    "river": {"clause_keyword_align": "river", "on_placement": "own_line",
              "align": False},
    # GitLab's published SQL style guide (handbook.gitlab.com, "SQL Style Guide"),
    # taken from the linter-processed "Example Code" section rather than the prose
    # examples where the two disagree: their .sqlfluff config and that section
    # both use a 2-space step, the prose uses 4.
    #
    # Their config asks for exactly one alignment ("aligning column aliases within
    # the SELECT statement"), which is why `align_targets` is that one target
    # rather than `align = false`: the rest of the line structure is still
    # sqlalign's, only the padding is theirs.
    "gitlab": {"comma_position": "trailing", "on_placement": "own_line",
               "select_placement": "own_line",
               "align_targets": frozenset({"column_aliases"})},
}


def preset_style(name: str, **overrides) -> Style:
    """A Style from a named preset, with any keyword overrides applied on top."""
    if name not in PRESETS:
        raise ValueError(f"unknown preset {name!r}; valid: {sorted(PRESETS)}")
    return Style(**{**PRESETS[name], **overrides})
