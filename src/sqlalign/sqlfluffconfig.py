"""Generate the sqlfluff config that lets sqlfluff run alongside sqlalign.

The two tools overlap, and left to themselves they fight: `sqlfluff fix` would
undo the columnar alignment on every run. The resolution is the one Prettier and
`eslint-config-prettier` settled on years ago: **the formatter owns layout, and
the linter is told to stop having opinions about it**. sqlalign generates that
instruction rather than making a team hand-maintain it.

Two principles decide what goes in:

1. **Disable the whole `layout` GROUP, not a list of rules.** Naming individual
   rules dates instantly: a sqlfluff upgrade that adds a layout rule would start
   failing formatted output, and the config would need editing to catch up. The
   group covers rules that do not exist yet.

2. **Keep every semantic rule ON.** `ambiguous.column_references`,
   `aliasing.expression`, `convention.casting_style`,
   `structure.join_condition_order` and the rest lint the AUTHOR'S SQL, which is
   exactly what a linter is for. sqlalign preserves those choices rather than
   rewriting them, so there is no conflict to resolve, and silencing them would
   quietly narrow what the team's linter is allowed to notice.

   (The repository's own `.sqlfluff` DOES exclude three of them. That is a
   different file with a different job: it gates a fixture set that deliberately
   mixes styles. It is not what a user should run.)

The one other thing here is letter case, which both tools decide: `keyword_case` is
mapped onto the keyword and literal capitalisation rules (CP01, CP04), so a team that
sets `keyword_case = "lower"` gets a config that expects lowercase rather than one that
immediately contradicts them. `literal_case` takes CP04 over when it is not `follow`
(`preserve` excludes the rule). `identifier_case`, when it is not `preserve`, is mapped onto
the identifier rule (CP02) the same way. CP03 (functions) and CP05 (types) are excluded under
every value of `function_case` and `type_case`: sqlalign cases the built-in names and
keeps a user function or type as its author wrote it, and sqlfluff cannot tell the two
apart (its only means is `ignore_words`, a list of every built-in name that drifts with
the dialect and the sqlglot release). With either rule on, `--lint` flags every call of a
user function, and `sqlfluff fix` respells it, which on a case-sensitive collation breaks
the call. A team that wants the check writes the rule into its own `.sqlfluff` with its
own functions and types in `ignore_words`; `tests/test_function_type_case.py` shows the
findings on the goldens that make the generated config leave it off.

Words are not here. sqlalign never adds, drops or respells one, so it has no opinion for
sqlfluff to agree with: `aliasing.table` (AL01, whether a table alias takes `AS`) and
`convention.not_equal` (CV01, `<>` or `!=`) are left to sqlfluff's defaults and to the
team's own `.sqlfluff`.

Under `layout_style = "hanging"` indentation is not mapped either, and that is deliberate.
sqlfluff has supported no hanging indent since 2.0.0 (it converts one to a block indent),
so no value of `indent_width` or `indent_style` lets LT02 agree with that layout. Under
`block` it can: LT02 (indentation) and LT14 (where a clause keyword stands) are left on,
set from the style, and the other layout rules are excluded by name.

The order the two run in is `sqlfluff fix`, then sqlalign, then `sqlfluff lint`. A fix
that changes a word (ST09 swapping the operands of an `ON`, AL01 adding `AS`) moves the
alignment columns, so sqlalign has to run after it; the config here keeps every
layout and case rule that could fire on sqlalign's output out of the fixer's hands.
"""
import re

from sqlalign.style import Style

# The sqlfluff release this mapping was checked against. Stamped into the output
# so a future reader can tell whether the config predates their linter: rule
# names and config keys are versioned surface, and a silent mismatch reads as
# "sqlalign generated a broken config" rather than "these have drifted apart".
#
# Bumping it means re-running the coexistence tests against that release, which
# exercise every rule and config key below through the real linter.
TESTED_SQLFLUFF = "4.6.0"

# style knob -> (sqlfluff rule, config key, {style value: sqlfluff value})
_MAPPINGS = (
    ("keyword_case", "capitalisation.keywords", "capitalisation_policy",
     {"upper": "upper", "lower": "lower", "capitalize": "capitalise"}),
    ("keyword_case", "capitalisation.literals", "capitalisation_policy",
     {"upper": "upper", "lower": "lower", "capitalize": "capitalise"}),
    # CP02 reads the case of every unquoted name. `preserve` sets nothing: the team's own
    # policy (sqlfluff's `consistent` by default) is the one that judges names as written.
    ("identifier_case", "capitalisation.identifiers", "extended_capitalisation_policy",
     {"upper": "upper", "lower": "lower"}),
)

# The setting each mapped rule comes from, for the comment above its section.
_SOURCES = {rule: knob for knob, rule, _, _ in _MAPPINGS}
_SOURCES["layout.newlines"] = "max_blank_lines, blank_lines_between_statements, " \
    "blank_lines_between_clauses and keep_blank_lines_in_statement"
_SOURCES["convention.terminator"] = "semicolon_placement"
_SOURCES["indentation"] = "layout_style, indent_width and indent_style"

# LT14: the clauses whose keyword stands alone under `layout_style = "block"`.
_ALONE_CLAUSES = ("select_clause", "from_clause", "where_clause", "groupby_clause",
                  "having_clause", "orderby_clause", "qualify_clause")

# The layout rules excluded under `block`: every one but LT02 and LT14.
_BLOCK_EXCLUDED = ("layout.spacing", "layout.operators", "layout.commas", "layout.long_lines",
                   "layout.functions", "layout.cte_bracket", "layout.cte_newline",
                   "layout.select_targets", "layout.select_modifiers", "layout.set_operators",
                   "layout.end_of_file", "layout.start_of_file", "layout.newlines")

# LT15 (`layout.newlines`) counts the blank lines between statements and inside one. It is
# a layout rule, so it is only consulted by a team that turns the `layout` group back on;
# for them its limits are sqlalign's own. LT01 (trailing whitespace), LT12 (the final
# newline) and LT13 (the start of the file) take no options: sqlalign's output agrees with
# them under `strip_trailing_whitespace`, `final_newline = "ensure"` and `max_blank_lines`.


# A limit with no upper bound: LT15 takes a count, not "any", and its own default (1) would
# flag a blank line the layout was asked to keep.
_UNBOUNDED = 999


def _newlines(style: Style, dialect: str) -> dict[str, str]:
    """LT15's limits for `style`, so that it agrees with the output: nothing when no setting
    here is in use. Blank lines between statements and batches are the between count (or
    the cap); inside a statement they are the ones a T-SQL body holds (the house rule's one,
    or `tsql_body_blank_lines`) and the ones `keep_blank_lines_in_statement` keeps."""
    between, cap = style.blank_lines_between_statements, style.max_blank_lines
    keep, body = style.keep_blank_lines_in_statement, style.tsql_body_blank_lines
    clauses = style.blank_lines_between_clauses
    if between is None and cap is None and not keep and body is None and not clauses:
        return {}
    keys: dict[str, str] = {}
    if between is not None:
        keys["minimum_empty_lines_between_statements"] = str(between)
    limits = [v for v in (between, cap) if v is not None]
    most = str(min(limits)) if limits else str(_UNBOUNDED)     # as written, when nothing sets it
    keys["maximum_empty_lines_between_statements"] = most
    keys["maximum_empty_lines_between_batches"] = most
    inside = 0
    if dialect == "tsql":
        inside = body if body is not None else 1 if cap is None else min(1, cap)
    if keep:
        inside = max(inside, _UNBOUNDED if cap is None else cap)
    inside = max(inside, clauses)
    keys["maximum_empty_lines_inside_statements"] = str(inside)
    return keys


# Rules the fixer and the linter must leave alone: the `layout` group, and the two
# capitalisation rules about names sqlalign keeps as written (see the docstring).
_NAME_RULES = ("capitalisation.functions", "capitalisation.types")


def excluded_rules(style: Style) -> tuple[str, ...]:
    """The rules the generated config turns off for `style`."""
    layout = _BLOCK_EXCLUDED if style.layout_style == "block" else ("layout",)
    literals = ("capitalisation.literals",) if style.literal_case == "preserve" else ()
    return (*layout, *_NAME_RULES, *literals)


def _block(style: Style) -> dict[str, dict[str, str]]:
    """LT02 and LT14 as the block layout writes: its indent, joins level with FROM, the
    rows of a join condition level with its ON, and each clause keyword alone on its row."""
    sections = {"sqlfluff:indentation": {
        "indent_unit": "tab" if style.indent_style == "tabs" else "space",
        "tab_space_size": str(style.indent_width),
        "indented_joins": "False",
        "indented_ctes": "False",
        "indented_using_on": "True",
        "indented_on_contents": "False",
    }}
    for clause in _ALONE_CLAUSES:
        sections[f"sqlfluff:layout:type:{clause}"] = {"keyword_line_position": "alone"}
    return sections


# Words sqlalign cases as a built-in function or type that sqlfluff's dialect lexes as a KEYWORD,
# so CP01 would judge them by keyword_case. An explicit function_case or type_case wins in
# sqlalign, so while one is set these are listed in CP01's `ignore_words` and `--lint` agrees.
# (`ignore_words` ignores the word wherever it stands: `LEFT JOIN` is not checked either.)
_FUNCTIONS_LEXED_AS_KEYWORDS = {
    "tsql": ("APPROX_PERCENTILE_CONT", "APPROX_PERCENTILE_DISC", "CAST", "COALESCE", "CONVERT",
             "DENSE_RANK", "IDENTITY", "ISJSON", "JSON_MODIFY", "JSON_PATH_EXISTS", "JSON_QUERY",
             "JSON_VALUE", "LEFT", "NTILE", "NULLIF", "PERCENTILE_CONT", "PERCENTILE_DISC",
             "RANK", "REPLICATE", "RIGHT", "ROW_NUMBER", "STRING_AGG", "TRY_CONVERT",
             "CONTAINSTABLE", "FREETEXTTABLE", "OPENQUERY", "OPENROWSET"),
}
_TYPES_LEXED_AS_KEYWORDS = {"tsql": ("MAX",), "redshift": ("INTERVAL",)}  # MAX of `nvarchar(max)`


def _keyword_ignore_words(style: Style, dialect: str) -> list[str]:
    words: list[str] = []
    if style.function_case != "keyword":
        words += _FUNCTIONS_LEXED_AS_KEYWORDS.get(dialect, ())
    if style.type_case != "keyword":
        words += _TYPES_LEXED_AS_KEYWORDS.get(dialect, ())
    return sorted(words)


def _settings(style: Style, dialect: str) -> dict[str, dict[str, str]]:
    """Section -> key -> value of everything the generated config sets."""
    sections: dict[str, dict[str, str]] = {"sqlfluff": {
        "dialect": dialect,
        "exclude_rules": ", ".join(excluded_rules(style)),
        # Line length lives in the layout group and is therefore already off;
        # stating it keeps the file honest if someone narrows exclude_rules.
        "max_line_length": "-1",
        # sqlfluff skips a file over 20000 bytes with a warning and exits 0, which
        # reads as "no findings". 0 turns the limit off.
        "large_file_skip_byte_limit": "0",
    }}
    for knob, rule, key, table in _MAPPINGS:
        if getattr(style, knob) in table:       # `preserve` has no sqlfluff policy to set
            sections[f"sqlfluff:rules:{rule}"] = {key: table[getattr(style, knob)]}
    if style.layout_style == "block":
        sections.update(_block(style))
    literals = "sqlfluff:rules:capitalisation.literals"
    if style.literal_case == "preserve":
        sections.pop(literals, None)        # as written: excluded above, nothing to judge
    elif style.literal_case != "follow":
        sections[literals] = {"capitalisation_policy": style.literal_case}
    if newlines := _newlines(style, dialect):
        sections["sqlfluff:rules:layout.newlines"] = newlines
    if style.semicolon_placement == "own_line":
        # CV06: a statement over several lines ends with its `;` on a line of its own. A
        # convention rule, not a layout one, so it is judged by default.
        sections["sqlfluff:rules:convention.terminator"] = {"multiline_newline": "True"}
    ignored = _keyword_ignore_words(style, dialect)
    if ignored:
        keywords = sections.setdefault("sqlfluff:rules:capitalisation.keywords", {})
        keywords["ignore_words"] = ",".join(ignored)
    return sections


_HANGING_HEADER = (
    "# sqlalign owns layout, so the whole `layout` rule GROUP is excluded --",
    "# by group rather than by name, so a sqlfluff upgrade that adds a layout",
    "# rule cannot start failing formatted output. capitalisation.functions and",
)
_BLOCK_HEADER = (
    "# sqlalign owns layout. In the block layout sqlfluff can check the indentation",
    "# (LT02) and the clause keywords (LT14), set below to match; the other layout",
    "# rules are excluded by name. capitalisation.functions and",
)


def sqlfluff_config(style: Style, dialect: str) -> str:
    """The `.sqlfluff` a team should use next to this `style`."""
    settings = _settings(style, dialect)
    lines = [
        f"# Generated by sqlalign for sqlfluff {TESTED_SQLFLUFF}. Regenerate with:",
        "#     sqlalign --print-sqlfluff-config > .sqlfluff",
        "# To add these lines to a .sqlfluff you already have, without overwriting it:",
        "#     sqlalign --print-sqlfluff-config --merge .sqlfluff > .sqlfluff.new",
        "#",
        "# Order: sqlfluff fix, then sqlalign, then sqlfluff lint.",
        "#",
        *(_BLOCK_HEADER if style.layout_style == "block" else _HANGING_HEADER),
        "# capitalisation.types are excluded too, whatever sqlalign's function_case and",
        "# type_case say: sqlalign cases the built-in names and keeps your own function",
        "# or type as written, and sqlfluff cannot tell the two apart, so those rules",
        "# would rewrite your names. To check the built-ins, turn the rule on in your",
        "# own .sqlfluff and list your functions and types in its ignore_words.",
        "#",
        "# Every other rule stays ON. Those lint your SQL, not sqlalign's",
        "# whitespace, and sqlalign preserves the choices they are about.",
        "#",
        "# Templating: sqlfluff's default `jinja` templater resolves ref(), var() and",
        "# config() but not dbt_utils.* or your own macros, which then report as TMP",
        "# findings. In a dbt project add, after `pip install dbt-<adapter>",
        "# sqlfluff-templater-dbt`:",
        "#     templater = dbt",
        "#     [sqlfluff:templater:dbt]",
        "#     project_dir = .",
        "# and list target/, dbt_packages/ and macros/ in a .sqlfluffignore.",
    ]
    for section, keys in settings.items():
        if section.startswith("sqlfluff:rules:"):
            source = _SOURCES[section.removeprefix("sqlfluff:rules:")]
            if section.endswith("capitalisation.literals") and style.literal_case != "follow":
                source = "literal_case"
            lines += ["", f"# from sqlalign's {source}"]
        elif section == "sqlfluff:indentation":
            lines += ["", f"# from sqlalign's {_SOURCES['indentation']}"]
        elif section.startswith("sqlfluff:layout:"):
            lines.append("")
        lines.append(f"[{section}]")
        lines += [f"{key} = {value}" for key, value in keys.items()]
    return "\n".join(lines) + "\n"


_HEADER = re.compile(r"^\s*\[([^\]]+)\]\s*$")
_KEY = re.compile(r"^\s*([A-Za-z_][\w.-]*)\s*[=:]\s*(.*)$")


def _find_section(lines: list[str], name: str) -> tuple[int, int] | None:
    """(header line, end line exclusive) of section `name`, or None."""
    start = None
    for i, line in enumerate(lines):
        header = _HEADER.match(line)
        if header is None:
            continue
        if start is not None:
            return start, i
        if header.group(1).strip() == name:
            start = i
    return None if start is None else (start, len(lines))


def _existing(lines: list[str], span: tuple[int, int], key: str) -> tuple[int, str] | None:
    """(line, value) of `key` in a section, the value joined over its continuation lines."""
    start, end = span
    for i in range(start + 1, end):
        m = _KEY.match(lines[i])
        if m and m.group(1) == key:
            value = [m.group(2)]
            indent = len(lines[i]) - len(lines[i].lstrip())
            for follow in lines[i + 1:end]:
                text = follow.strip()
                if text and len(follow) - len(follow.lstrip()) <= indent:
                    break
                if text and not text.startswith("#"):
                    value.append(text)
            return i, "\n".join(value)
    return None


def merge_sqlfluff_config(existing: str, style: Style, dialect: str) -> tuple[str, list[str]]:
    """`existing` (a team's `.sqlfluff`) with sqlalign's settings added; never overwritten.

    A key the team already sets keeps their value, and a note says where it differs
    from what sqlalign would generate. `exclude_rules` is the exception: it is a list,
    so the missing rules are added in front of theirs. Comments, order and everything
    else in their file are left as written. Returns (merged text, notes).
    """
    eol = "\r\n" if "\r\n" in existing else "\n"
    lines = existing.splitlines()
    notes: list[str] = []
    for section, keys in _settings(style, dialect).items():
        span = _find_section(lines, section)
        if span is None:
            if lines and lines[-1].strip():
                lines.append("")
            lines.append(f"[{section}]")
            lines += [f"{key} = {value}" for key, value in keys.items()]
            continue
        for key, value in keys.items():
            span = _find_section(lines, section)
            found = _existing(lines, span, key)
            if found is None:
                at = span[1]
                while at > span[0] + 1 and not lines[at - 1].strip():
                    at -= 1
                lines.insert(at, f"{key} = {value}")
            elif key == "exclude_rules":
                have = {t.strip() for chunk in found[1].splitlines()
                        for t in chunk.split(",") if t.strip()}
                if style.layout_style == "block" and "layout" in have:
                    notes.append("kept `layout` in your exclude_rules, so LT02 and LT14 stay "
                                 "off: remove it to check the block layout")
                missing = [r for r in excluded_rules(style) if r not in have]
                if missing:
                    rest = _KEY.match(lines[found[0]]).group(2).strip()
                    follows = bool(found[1].split("\n", 1)[1:])
                    tail = f" {rest}" if rest else ""
                    comma = "," if (rest or follows) else ""
                    indent = lines[found[0]][:len(lines[found[0]]) - len(lines[found[0]].lstrip())]
                    lines[found[0]] = f"{indent}{key} = {', '.join(missing)}{comma}{tail}"
            elif found[1].strip() != value:
                notes.append(f"kept your [{section}] {key} = {found[1].strip()} "
                             f"(sqlalign would set {value})")
    return eol.join(lines) + eol, notes
