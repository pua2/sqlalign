"""Config-file discovery, parsing, and precedence.

Every style knob was CLI-only until now, which meant a team could not commit its
own style: the whole point of having the knobs. Settings come from, in
increasing precedence:

    built-in house defaults  <  config file  <  command-line flags

A config file is either a `.sqlalign.toml` (keys at top level) or a
`pyproject.toml` carrying a `[tool.sqlalign]` table. Discovery walks up from the
directory of the file being formatted and takes the first of either, so a repo
can hold one config at its root and a subdirectory can override it.

Unknown keys are a hard ERROR rather than a silent no-op: a typo'd key in a
committed config would otherwise mean a team believes it has a setting it does
not have, and would only discover it from a surprising diff. `--no-strict-config`
downgrades that to a warning for the case where a config is shared with a newer
sqlalign that knows keys this one does not.
"""
try:
    import tomllib
except ModuleNotFoundError:            # Python 3.10
    import tomli as tomllib
from pathlib import Path

from sqlalign.config import Width
from sqlalign.style import PRESETS, REMOVED_SETTINGS, SETTING_SUMMARIES, Style

FILENAME = ".sqlalign.toml"
PYPROJECT = "pyproject.toml"

# Keys accepted in a config file, mapped to how they are read. `width` becomes a
# Width; `align_targets` becomes a frozenset. Everything else is passed through
# to Style, which validates the VALUE (this module only validates the KEY).
_SCALAR_KEYS = frozenset({
    "align", "format_dollar_bodies", "format_script_bodies",
    "comma_position", "boolean_operator_position", "on_placement", "then_placement",
    "operator_position", "extra_keywords", "extra_functions",
    "keep_line_breaks", "column_list_layout", "case_layout", "in_list_layout",
    "between_layout", "boolean_layout",
    "protect_templating", "layout_style",
    "select_placement", "select_indent", "indent_width", "indent_style",
    "clause_keyword_align", "river_gutter", "body_blank_lines", "body_indent",
    "blank_lines_between_statements", "strip_trailing_whitespace", "final_newline",
    "max_blank_lines", "keep_blank_lines_in_statement", "tsql_body_blank_lines",
    "keyword_case", "function_case", "type_case", "identifier_case", "line_ending",
    "literal_case",
    "align_max_gap", "if_layout", "explain_placement", "blank_after_with",
    "body_query_placement",
    "body_tabs", "align_within_width", "leading_comma_space", "blank_lines_between_clauses",
    "semicolon_placement", "other_off_markers",
})
KNOWN_KEYS = _SCALAR_KEYS | {"width", "align_targets", "preset", "exclude",
                            "dialect", "blank_lines_between_statements"}

# Keys that are read separately and never reach Style. `exclude` selects FILES
# rather than style; `dialect` is the grammar to parse and emit, which is not a
# style choice either -- putting it in Style would leak it into --show-config's
# style block and into the starter config as though it were a knob.
#
# `dialect` is a config key even though sqlalign refuses to GUESS a dialect.
# Those are different things: guessing means sniffing the file, which the safety
# guarantee cannot cover, while this is the author declaring the engine once, in
# a file their team reviews. It is more explicit than a flag typed into an
# editor's tool settings and never looked at again.
_NON_STYLE_KEYS = frozenset({"exclude", "dialect"})


def load_dialect(path: Path, *, strict: bool = True) -> str | None:
    """The `dialect` from a config file, or None if it does not set one."""
    from sqlalign.style import SUPPORTED_DIALECTS

    settings, _ = load_settings(path, strict=strict)
    dialect = settings.get("dialect")
    if dialect is None:
        return None
    if not isinstance(dialect, str) or dialect not in SUPPORTED_DIALECTS:
        raise ConfigError(
            f"{path}: unknown dialect {dialect!r}; "
            f"valid: {sorted(SUPPORTED_DIALECTS)}")
    return dialect


def load_excludes(path: Path, *, strict: bool = True) -> list[str]:
    """The `exclude` glob patterns from a config file, if any."""
    settings, _ = load_settings(path, strict=strict)
    patterns = settings.get("exclude", [])
    if isinstance(patterns, str):
        patterns = [patterns]
    if not isinstance(patterns, list) or not all(isinstance(p, str) for p in patterns):
        raise ConfigError(f"{path}: exclude must be a list of glob patterns")
    return patterns


class ConfigError(ValueError):
    """A config file exists but cannot be used as written."""


def find_config(start: Path) -> Path | None:
    """First `.sqlalign.toml`, or `pyproject.toml` with a `[tool.sqlalign]`
    table, at or above `start`'s directory. None if there is none."""
    start = start.resolve()
    directory = start if start.is_dir() else start.parent
    for folder in [directory, *directory.parents]:
        candidate = folder / FILENAME
        if candidate.is_file():
            return candidate
        pyproject = folder / PYPROJECT
        if pyproject.is_file() and _pyproject_table(pyproject) is not None:
            return pyproject
    return None


def _read_toml(path: Path) -> dict:
    """`path` parsed as TOML.

    TOML is UTF-8, but Windows editors save it with a byte-order mark, which the
    parser rejects at line 1, so the mark is dropped. A file in another encoding
    (UTF-16 is what Notepad's "Unicode" writes) is named rather than left to
    surface as a decoding traceback.
    """
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError as e:
        raise ConfigError(f"{path}: not valid UTF-8 (a UTF-16 file? save it as UTF-8)") from e
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise ConfigError(f"{path}: invalid TOML: {e}") from e


def _pyproject_table(path: Path):
    try:
        return _read_toml(path).get("tool", {}).get("sqlalign")
    except (OSError, ConfigError):
        return None


def load_settings(path: Path, *, strict: bool = True) -> tuple[dict, list[str]]:
    """Read `path` into a settings dict. Returns `(settings, warnings)`."""
    try:
        data = _read_toml(path)
    except OSError as e:
        raise ConfigError(f"{path}: {e}") from e

    if path.name == PYPROJECT:
        data = data.get("tool", {}).get("sqlalign", {})

    warnings = []
    for key in sorted(set(data) & REMOVED_SETTINGS.keys()):
        message = f"{path}: setting {key} {REMOVED_SETTINGS[key]}"
        if strict:
            raise ConfigError(message)
        warnings.append(message)
    unknown = sorted(set(data) - KNOWN_KEYS - REMOVED_SETTINGS.keys())
    if unknown:
        message = (f"{path}: unknown setting(s) {unknown}; "
                   f"valid: {sorted(KNOWN_KEYS)}")
        if strict:
            raise ConfigError(message)
        warnings.append(message)
    return {k: v for k, v in data.items() if k in KNOWN_KEYS}, warnings


_BOOL_KEYS = ("align", "format_dollar_bodies", "format_script_bodies", "protect_templating",
              "strip_trailing_whitespace", "keep_blank_lines_in_statement",
              "keep_line_breaks", "align_within_width", "leading_comma_space", "other_off_markers")
_INT_KEYS = ("select_indent", "indent_width", "river_gutter", "body_blank_lines", "body_indent",
             "blank_lines_between_statements", "align_max_gap", "max_blank_lines",
             "tsql_body_blank_lines", "blank_lines_between_clauses")


def _check_types(merged: dict) -> None:
    """Refuse a value of the wrong type, naming the key.

    A string is truthy, so `align = "no"` would otherwise turn alignment ON, and
    the file's author would find out from a diff. The enumerated keys are checked
    by `Style`; these are the ones it takes as plain bool or int.
    """
    for key in ("extra_keywords", "extra_functions"):
        if key in merged and not isinstance(merged[key], (list, tuple)):
            raise ConfigError(f"{key} must be a list of words, got {merged[key]!r}")
    for key in _BOOL_KEYS:
        if key in merged and not isinstance(merged[key], bool):
            raise ConfigError(f"{key} must be true or false, got {merged[key]!r}")
    for key in _INT_KEYS:
        value = merged.get(key)
        if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
            raise ConfigError(f"{key} must be an integer, got {value!r}")


def build_style(settings: dict, overrides: dict | None = None) -> Style:
    """Compose a Style from file settings plus command-line overrides, with the
    overrides winning. Type errors are reported against the key that caused
    them, so a bad config says which line to fix."""
    merged = {**settings, **{k: v for k, v in (overrides or {}).items() if v is not None}}

    # A preset supplies the BASE, which explicit keys then layer over: so
    # `preset = "compact"` plus `comma_position = "trailing"` means both, not one
    # or the other.
    for key in _NON_STYLE_KEYS:                # file selection, not style
        merged.pop(key, None)
    preset = merged.pop("preset", None)
    if preset is not None:
        if preset not in PRESETS:
            raise ConfigError(f"unknown preset {preset!r}; valid: {sorted(PRESETS)}")
        merged = {**PRESETS[preset], **merged}

    _check_types(merged)
    kwargs = {}
    if "width" in merged:
        if not isinstance(merged["width"], int) or isinstance(merged["width"], bool):
            raise ConfigError(f"width must be an integer, got {merged['width']!r}")
        if merged["width"] < 0:
            raise ConfigError(f"width must be 0 (off) or more, got {merged['width']!r}")
        kwargs["width"] = Width(width=merged["width"])
    if "align_targets" in merged:
        targets = merged["align_targets"]
        if isinstance(targets, str):                      # CLI passes a list already
            targets = [t.strip() for t in targets.split(",") if t.strip()]
        if not isinstance(targets, (list, tuple, frozenset, set)):
            raise ConfigError(f"align_targets must be a list, got {targets!r}")
        kwargs["align_targets"] = frozenset(targets)
    for key in _SCALAR_KEYS:
        if key in merged:
            kwargs[key] = merged[key]

    try:
        return Style(**kwargs)
    except ValueError as e:                                # Style validates values
        raise ConfigError(str(e)) from e


def resolve(path: Path, overrides: dict | None = None, *,
            explicit: Path | None = None, isolated: bool = False,
            strict: bool = True) -> tuple[Style, Path | None, list[str]]:
    """The full resolution for one input file: discover (unless `isolated` or an
    `explicit` config is given), load, merge, validate. Returns
    `(style, config_path_used, warnings)`."""
    if isolated:
        return build_style({}, overrides), None, []
    config_path = explicit if explicit is not None else find_config(path)
    if config_path is None:
        return build_style({}, overrides), None, []
    settings, warnings = load_settings(config_path, strict=strict)
    try:
        return build_style(settings, overrides), config_path, warnings
    except ConfigError as e:
        try:
            build_style(settings)
        except ConfigError:
            # The file's own mistake: say which file.
            raise ConfigError(f"{config_path}: {e}") from e
        raise


def starter(style: Style, preset: str | None = None, dialect: str | None = None) -> str:
    """A commented `.sqlalign.toml` for a project that has none.

    Every setting is emitted COMMENTED OUT, showing the value currently in
    effect. The file therefore changes nothing until something is uncommented,
    which is the property that makes it safe to write into a repository: a
    starter that pinned eighteen settings would freeze a team on today's
    defaults and call it a choice.

    A `--preset` and a `--dialect` are the exceptions and are written live, because
    choosing one is the decision the reader just made. The settings below it then show what that
    preset does, so the file doubles as the answer to "what did I just pick".

    Values come from `describe`, so what a starter shows and what
    `--show-config` reports cannot drift apart.
    """
    rendered = {}
    for line in describe(style).splitlines():
        if line.startswith("#") or " = " not in line:
            continue
        rendered[line.split(" = ", 1)[0]] = line

    out = [
        "# sqlalign configuration.",
        "#",
        "# Written by `sqlalign --init`. Every setting is commented out and shows the",
        "# value currently in effect, so this file changes nothing until you uncomment",
        "# something.",
        "#",
        "# Reference: https://sqlalign.lumaru.app/v1/settings.html",
        "",
    ]
    if dialect:
        out += [
            "# The SQL dialect to parse and print. `--dialect` on the command line wins.",
            f'dialect = "{dialect}"',
            "",
        ]
    if preset:
        out += [
            '# The base every setting below starts from. Flags and any setting you',
            '# uncomment layer on top of it.',
            f'preset = "{preset}"',
            "",
        ]
    for name, summary in SETTING_SUMMARIES.items():
        line = rendered.get(name)
        out.append(f"# {summary}")
        if line is None:
            # `blank_lines_between_statements`, `body_indent`, `max_blank_lines`,
            # `tsql_body_blank_lines` and `align_max_gap` have no
            # TOML spelling
            # when unset.
            out.append(f"# {name} =")
        else:
            out.append(f"# {line}")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def describe(style: Style) -> str:
    """The effective settings, as the TOML a user could paste into a config."""
    lines = [
        f"width = {style.width.width}",
        f'layout_style = "{style.layout_style}"',
        f"align = {str(style.align).lower()}",
        "align_targets = [" + ", ".join(f'"{t}"' for t in sorted(style.align_targets)) + "]",
        (f"align_max_gap = {style.align_max_gap}" if style.align_max_gap is not None else
         "# align_max_gap is unset: every row is padded to the widest one."),
        f"align_within_width = {str(style.align_within_width).lower()}",
        f'if_layout = "{style.if_layout}"',
        f'explain_placement = "{style.explain_placement}"',
        f'body_query_placement = "{style.body_query_placement}"',
        f'blank_after_with = "{style.blank_after_with}"',
        f'comma_position = "{style.comma_position}"',
        f"leading_comma_space = {str(style.leading_comma_space).lower()}",
        f'boolean_operator_position = "{style.boolean_operator_position}"',
        f'operator_position = "{style.operator_position}"',
        f"keep_line_breaks = {str(style.keep_line_breaks).lower()}",
        f'column_list_layout = "{style.column_list_layout}"',
        f'case_layout = "{style.case_layout}"',
        f'in_list_layout = "{style.in_list_layout}"',
        f'between_layout = "{style.between_layout}"',
        f'boolean_layout = "{style.boolean_layout}"',
        f'on_placement = "{style.on_placement}"',
        f'then_placement = "{style.then_placement}"',
        f'select_placement = "{style.select_placement}"',
        f"select_indent = {style.select_indent}",
        f"indent_width = {style.indent_width}",
        f'indent_style = "{style.indent_style}"',
        f'clause_keyword_align = "{style.clause_keyword_align}"',
        f"river_gutter = {style.river_gutter}",
        f"body_blank_lines = {style.body_blank_lines}",
        f'body_tabs = "{style.body_tabs}"',
        f"blank_lines_between_clauses = {style.blank_lines_between_clauses}",
        f'semicolon_placement = "{style.semicolon_placement}"',
        f"other_off_markers = {str(style.other_off_markers).lower()}",
        f"strip_trailing_whitespace = {str(style.strip_trailing_whitespace).lower()}",
        f'final_newline = "{style.final_newline}"',
        f"keep_blank_lines_in_statement = {str(style.keep_blank_lines_in_statement).lower()}",
        f"format_dollar_bodies = {str(style.format_dollar_bodies).lower()}",
        f"format_script_bodies = {str(style.format_script_bodies).lower()}",
        f'keyword_case = "{style.keyword_case}"',
        f'function_case = "{style.function_case}"',
        f'type_case = "{style.type_case}"',
        f'literal_case = "{style.literal_case}"',
        "extra_keywords = [" + ", ".join(f'"{w}"' for w in style.extra_keywords) + "]",
        "extra_functions = [" + ", ".join(f'"{w}"' for w in style.extra_functions) + "]",
        f'identifier_case = "{style.identifier_case}"',
        f'line_ending = "{style.line_ending}"',
        f"protect_templating = {str(style.protect_templating).lower()}",
        # An unset value has no TOML spelling, so it is emitted COMMENTED OUT
        # rather than as `= # unset`, which is not valid TOML: the output of
        # --show-config has to be loadable as a config, and a round-trip test
        # asserts exactly that.
        (f"blank_lines_between_statements = {style.blank_lines_between_statements}"
         if style.blank_lines_between_statements is not None else
         "# blank_lines_between_statements is unset: one blank line between two\n"
         "# multi-line statements, none otherwise. Set an integer to force a count."),
        (f"max_blank_lines = {style.max_blank_lines}" if style.max_blank_lines is not None else
         "# max_blank_lines is unset: a run of blank lines keeps the length it was written with."),
        (f"tsql_body_blank_lines = {style.tsql_body_blank_lines}"
         if style.tsql_body_blank_lines is not None else
         "# tsql_body_blank_lines is unset: one blank line beside a multi-line statement in a\n"
         "# T-SQL body, none between one-liners. Set an integer to force a count."),
        (f"body_indent = {style.body_indent}" if style.body_indent is not None else
         f"# body_indent is unset: {style.indent_width} (indent_width) in a body."),
    ]
    return "\n".join(lines)
