"""`neq_style`, `table_alias_style` and `decimal_style` are gone in 1.8 (#333).

sqlalign is a formatter: it changes layout, spacing and letter case and never which
words or punctuation are written, so a setting that picks `<>` or `!=`, an `AS` before a
table alias, or `NUMERIC` or `DECIMAL` has no place in it. A config key or a flag that
still names one fails with a message naming the sqlfluff rule that owns the choice
(a warning under `--no-strict-config`), and no preset, starter config or `--show-config`
mentions one.
"""
import pytest

from sqlalign import configfile
from sqlalign.cli import main
from sqlalign.style import PRESETS, REMOVED_SETTINGS, SETTING_SUMMARIES, Style

RULES = {"neq_style": "CV01", "table_alias_style": "AL01", "decimal_style": "no rule"}
VALUES = {"neq_style": "<>", "table_alias_style": "as", "decimal_style": "DECIMAL"}


def test_the_three_are_the_removed_settings():
    assert set(REMOVED_SETTINGS) == set(RULES)
    for name, rule in RULES.items():
        assert rule in REMOVED_SETTINGS[name]
        assert "never which words or punctuation are written" in REMOVED_SETTINGS[name]


@pytest.mark.parametrize("name", RULES)
def test_a_style_cannot_be_given_one(name):
    with pytest.raises(TypeError):
        Style(**{name: VALUES[name]})
    assert not hasattr(Style(), name)


@pytest.mark.parametrize("name", RULES)
def test_no_preset_sets_one(name):
    assert all(name not in settings for settings in PRESETS.values())
    assert name not in SETTING_SUMMARIES


@pytest.mark.parametrize("name", RULES)
def test_the_starter_config_and_show_config_do_not_mention_one(name, tmp_path, capsys):
    assert name not in configfile.starter(Style())
    assert name not in configfile.describe(Style())
    assert main(["--show-config", "--isolated"]) == 0
    assert name not in capsys.readouterr().out


def test_the_gitlab_preset_leaves_the_table_alias_as_to_the_author():
    assert PRESETS["gitlab"] == {
        "comma_position": "trailing", "on_placement": "own_line",
        "select_placement": "own_line", "align_targets": frozenset({"column_aliases"})}


@pytest.mark.parametrize("name", RULES)
def test_a_config_key_fails_naming_the_rule(name, tmp_path, capsys):
    (tmp_path / ".sqlalign.toml").write_text(f'{name} = "{VALUES[name]}"\n')
    sql = tmp_path / "q.sql"
    sql.write_text("select a from t where b <> 1;\n")
    assert main([str(sql)]) == 2
    err = capsys.readouterr().err
    assert f"setting {name} was removed in 1.8" in err and RULES[name] in err
    assert sql.read_text() == "select a from t where b <> 1;\n"


@pytest.mark.parametrize("name", RULES)
def test_a_config_key_is_a_warning_under_no_strict_config(name, tmp_path, capsys):
    (tmp_path / ".sqlalign.toml").write_text(f'{name} = "{VALUES[name]}"\n')
    sql = tmp_path / "q.sql"
    sql.write_text("select a from t where b != 1;\n")
    assert main(["--no-strict-config", str(sql)]) == 0
    assert f"setting {name} was removed in 1.8" in capsys.readouterr().err
    assert sql.read_text() == "SELECT a\nFROM t\nWHERE b != 1;\n"


@pytest.mark.parametrize("name", RULES)
def test_a_flag_fails_naming_the_rule(name, tmp_path, capsys):
    flag = "--" + name.replace("_", "-")
    sql = tmp_path / "q.sql"
    sql.write_text("select a from t where b <> 1;\n")
    for argv in ([flag, VALUES[name], str(sql)], [f"{flag}={VALUES[name]}", str(sql)]):
        with pytest.raises(SystemExit) as stopped:
            main(argv)
        assert stopped.value.code == 2
        err = capsys.readouterr().err
        assert f"{flag} was removed in 1.8" in err and RULES[name] in err
    assert sql.read_text() == "select a from t where b <> 1;\n"


@pytest.mark.parametrize("name", RULES)
def test_a_flag_is_a_warning_under_no_strict_config(name, tmp_path, capsys):
    flag = "--" + name.replace("_", "-")
    sql = tmp_path / "q.sql"
    sql.write_text("select a from t where b != 1;\n")
    assert main(["--no-strict-config", flag, VALUES[name], str(sql)]) == 0
    assert f"{flag} was removed in 1.8" in capsys.readouterr().err
    assert sql.read_text() == "SELECT a\nFROM t\nWHERE b != 1;\n"


def test_the_flags_are_not_in_the_help(capsys):
    with pytest.raises(SystemExit):
        main(["--help"])
    out = capsys.readouterr().out
    assert "--neq-style" not in out and "--table-alias-style" not in out
    assert "--decimal-style" not in out
