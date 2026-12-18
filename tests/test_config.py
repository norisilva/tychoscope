"""The target configuration: strict, versioned and explicit about mistakes."""

from pathlib import Path

import pytest

from tychoscope.config import (
    DEFAULT_CHANNEL,
    ConfigError,
    GitUrl,
    LocalFolder,
    ReportSettings,
    UnsupportedConfig,
    load_config,
    parse_config,
)

MINIMAL = """
schema = 1

[targets.kalmetra]
source = "https://github.com/norisilva/kalmetra.git"
branch = "main"
checks = ["contracts", "bandit"]
"""


def parse(text, base_dir=None):
    return parse_config(text, base_dir or Path.cwd())


def target_with(**fields):
    lines = ["schema = 1", "", "[targets.app]"]
    values = {
        "source": '"https://example.com/app.git"',
        "branch": '"main"',
        "checks": '["contracts"]',
        **fields,
    }
    lines += [f"{key} = {value}" for key, value in values.items() if value is not None]
    return "\n".join(lines)


def test_minimal_target():
    [target] = parse(MINIMAL).targets
    assert target.name == "kalmetra"
    assert target.source == GitUrl("https://github.com/norisilva/kalmetra.git")
    assert target.branch == "main"
    assert target.checks == ("contracts", "bandit")
    assert target.channel == DEFAULT_CHANNEL == "git"
    assert target.settings_for("contracts") == {}


def test_targets_keep_the_order_of_the_file_and_are_found_by_name():
    config = parse(MINIMAL + target_with().replace("schema = 1", ""))
    assert [target.name for target in config.targets] == ["kalmetra", "app"]
    assert config.target("app").branch == "main"


def test_asking_for_an_unknown_target_names_the_known_ones():
    with pytest.raises(ConfigError, match="kalmetra"):
        parse(MINIMAL).target("ultimate-apex")


@pytest.mark.parametrize(
    "url",
    [
        "https://github.com/norisilva/kalmetra.git",
        "ssh://git@github.com/norisilva/kalmetra.git",
        "git@github.com:norisilva/kalmetra.git",
        "file:///C:/repos/kalmetra",
        "file:///home/nori/repos/kalmetra",
    ],
)
def test_git_urls_are_accepted(url):
    [target] = parse(target_with(source=f'"{url}"')).targets
    assert target.source == GitUrl(url)


def test_a_relative_folder_is_read_from_the_folder_of_the_config(tmp_path):
    [target] = parse(target_with(source='"../repos/kalmetra"'), tmp_path).targets
    assert target.source == LocalFolder((tmp_path / "../repos/kalmetra").resolve())


def test_an_absolute_folder_is_kept(tmp_path):
    folder = (tmp_path / "kalmetra").resolve()
    [target] = parse(target_with(source=f"'{folder}'"), Path.cwd()).targets
    assert target.source == LocalFolder(folder)


def test_sources_show_where_they_point(tmp_path):
    assert str(GitUrl("https://example.com/app.git")) == "https://example.com/app.git"
    assert str(LocalFolder(tmp_path)) == str(tmp_path)


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        ('"https://nori:ghp_secret@github.com/norisilva/app.git"', "password"),
        ('"https://ghp_secret@github.com/norisilva/app.git"', "token"),
        ('"ssh://git:secret@github.com/norisilva/app.git"', "password"),
        ('"ssh://-oProxyCommand=calc/app.git"', "host"),
        ('"git@-oProxyCommand=calc:app.git"', "host"),
        ('"http://example.com/app.git"', "http"),
        ('"ftp://example.com/app.git"', "ftp"),
        ('"ext::sh -c touch% /tmp/pwned"', "::"),
        ('"-uhack"', "-"),
        ('""', "empty"),
        ("42", "text"),
    ],
)
def test_unsafe_or_malformed_sources_are_refused(source, reason):
    with pytest.raises(ConfigError, match="targets.app.source") as error:
        parse(target_with(source=source))
    assert reason in str(error.value)


@pytest.mark.parametrize(
    "url", ["https://nori:ghp_secret@github.com/app.git", "https://ghp_secret@github.com/app.git"]
)
def test_a_refused_url_never_echoes_its_secret(url):
    with pytest.raises(ConfigError) as error:
        parse(target_with(source=f'"{url}"'))
    assert "ghp_secret" not in str(error.value)


@pytest.mark.parametrize("branch", ['""', '"-x"', '"two words"', '"tab\\tname"', "1"])
def test_malformed_branches_are_refused(branch):
    with pytest.raises(ConfigError, match="targets.app.branch"):
        parse(target_with(branch=branch))


@pytest.mark.parametrize("branch", ["main", "dev", "release/1.2", "feature/new_tyre-model"])
def test_ordinary_branches_are_accepted(branch):
    [target] = parse(target_with(branch=f'"{branch}"')).targets
    assert target.branch == branch


@pytest.mark.parametrize("missing", ["source", "branch", "checks"])
def test_required_fields(missing):
    with pytest.raises(ConfigError, match=f"targets.app.{missing}"):
        parse(target_with(**{missing: None}))


@pytest.mark.parametrize(
    "checks",
    ["[]", '"contracts"', '["contracts", "contracts"]', '["Contracts"]', '["bad name"]', "[1]"],
)
def test_malformed_check_lists_are_refused(checks):
    with pytest.raises(ConfigError, match="targets.app.checks"):
        parse(target_with(checks=checks))


def test_another_channel_can_be_chosen():
    [target] = parse(target_with(channel='"github-issues"')).targets
    assert target.channel == "github-issues"


@pytest.mark.parametrize("channel", ['""', '"Git"', "3"])
def test_malformed_channels_are_refused(channel):
    with pytest.raises(ConfigError, match="targets.app.channel"):
        parse(target_with(channel=channel))


def test_each_add_on_gets_its_own_settings():
    text = target_with() + '\n[targets.app.settings.contracts]\nlayers = ["core", "adapters"]\n'
    [target] = parse(text).targets
    assert target.settings_for("contracts") == {"layers": ("core", "adapters")}


def test_settings_cannot_be_changed_by_an_add_on_at_any_depth():
    text = target_with() + '\n[targets.app.settings.contracts]\nlayers = ["core"]\nrules = { core = { deny = ["adapters"] } }\n'
    [target] = parse(text).targets
    settings = target.settings_for("contracts")
    with pytest.raises(TypeError):
        settings["layers"] = ()
    with pytest.raises(AttributeError):
        settings["layers"].append("ui")
    with pytest.raises(TypeError):
        settings["rules"]["core"]["deny"] = ()
    assert settings["rules"]["core"]["deny"] == ("adapters",)


def test_the_channel_can_have_settings_too():
    text = target_with() + '\n[targets.app.settings.git]\nbranch = "tychoscope"\n'
    [target] = parse(text).targets
    assert target.settings_for("git") == {"branch": "tychoscope"}


def test_settings_for_an_add_on_the_target_does_not_use_are_refused():
    text = target_with() + '\n[targets.app.settings.bandt]\nlevel = "high"\n'
    with pytest.raises(ConfigError, match="targets.app.settings.bandt"):
        parse(text)


def test_settings_must_be_tables():
    with pytest.raises(ConfigError, match="targets.app.settings.contracts"):
        parse(target_with() + '\n[targets.app.settings]\ncontracts = "strict"\n')


def test_unknown_keys_are_refused_to_catch_typos():
    with pytest.raises(ConfigError, match="brach"):
        parse(target_with(brach='"main"'))
    with pytest.raises(ConfigError, match="tagets"):
        parse(MINIMAL + "\n[tagets.other]\n")


@pytest.mark.parametrize("name", ["Ultimate-Apex", "ultimate apex", "-apex", "apex!"])
def test_malformed_target_names_are_refused(name):
    with pytest.raises(ConfigError, match="target name"):
        parse(target_with().replace("[targets.app]", f'[targets."{name}"]'))


def test_a_config_without_targets_is_refused():
    with pytest.raises(ConfigError, match="targets"):
        parse("schema = 1\n")
    with pytest.raises(ConfigError, match="targets"):
        parse("schema = 1\ntargets = 3\n")


def test_the_schema_is_required_and_exact():
    with pytest.raises(ConfigError, match="schema"):
        parse(MINIMAL.replace("schema = 1", ""))
    with pytest.raises(ConfigError, match="schema"):
        parse(MINIMAL.replace("schema = 1", 'schema = "1"'))
    with pytest.raises(ConfigError, match="schema"):
        parse(MINIMAL.replace("schema = 1", "schema = true"))


def test_a_newer_schema_is_refused_with_its_own_error():
    with pytest.raises(UnsupportedConfig, match="2"):
        parse(MINIMAL.replace("schema = 1", "schema = 2"))


def test_broken_toml_is_a_config_error():
    with pytest.raises(ConfigError, match="TOML"):
        parse("schema = = 1")


def test_load_config_reads_the_file_and_resolves_folders_beside_it(tmp_path):
    folder = tmp_path / "targets"
    folder.mkdir()
    path = folder / "tychoscope.toml"
    path.write_text(target_with(source='"../repos/app"'), encoding="utf-8")
    [target] = load_config(path).targets
    assert target.source == LocalFolder((tmp_path / "repos" / "app").resolve())


def test_load_config_reads_utf8(tmp_path):
    path = tmp_path / "tychoscope.toml"
    path.write_text("# configuração\n" + MINIMAL, encoding="utf-8")
    assert load_config(path).targets[0].name == "kalmetra"


def test_a_missing_config_file_is_a_config_error(tmp_path):
    with pytest.raises(ConfigError, match="tychoscope.toml"):
        load_config(tmp_path / "tychoscope.toml")


# How the report is written


def with_report(table):
    return parse(MINIMAL + "\n[targets.kalmetra.report]\n" + table).target("kalmetra").report


def test_the_report_is_in_english_with_accents_and_three_suggestions_by_default():
    [target] = parse(MINIMAL).targets
    assert target.report == ReportSettings(language="en", ascii_only=False, suggestions=3)


def test_the_report_can_be_in_portuguese_without_accents():
    report = with_report('language = "pt_BR"\nascii_only = true\nsuggestions = 5\n')
    assert report == ReportSettings(language="pt_BR", ascii_only=True, suggestions=5)


def test_no_suggestions_is_allowed():
    assert with_report("suggestions = 0\n").suggestions == 0


@pytest.mark.parametrize(
    "table, message",
    [
        ('language = "fr"\n', "language"),
        ("language = 1\n", "language"),
        ('ascii_only = "yes"\n', "ascii_only"),
        ("suggestions = -1\n", "suggestions"),
        ("suggestions = true\n", "suggestions"),
        ("suggestions = 1.5\n", "suggestions"),
        ("colour = true\n", "unknown keys"),
    ],
)
def test_report_mistakes_are_refused(table, message):
    with pytest.raises(ConfigError, match=message):
        with_report(table)


def test_the_report_must_be_a_table():
    with pytest.raises(ConfigError, match="report"):
        parse(target_with(report='"pt_BR"'))


# The fingerprint tells the nightly run that the rules changed (D20)


def only_target(text):
    return parse(text).targets[0]


def test_the_same_configuration_gives_the_same_fingerprint():
    assert only_target(MINIMAL).fingerprint() == only_target(MINIMAL).fingerprint()


def test_layout_and_comments_do_not_change_the_fingerprint():
    spaced = MINIMAL.replace('branch = "main"', '# the default branch\nbranch   =   "main"')
    assert only_target(spaced).fingerprint() == only_target(MINIMAL).fingerprint()


@pytest.mark.parametrize(
    "change",
    [
        {"branch": '"dev"'},
        {"checks": '["contracts", "bandit"]'},
        {"channel": '"other"'},
        {"source": '"https://example.com/other.git"'},
        {"report": '{ language = "pt_BR" }'},
        {"settings": "{ contracts = { layers = [\"core\"] } }"},
    ],
)
def test_any_setting_of_the_target_changes_the_fingerprint(change):
    assert only_target(target_with(**change)).fingerprint() != only_target(target_with()).fingerprint()


def test_a_date_in_the_settings_can_be_fingerprinted():
    target = only_target(target_with(settings="{ contracts = { since = 2026-12-18 } }"))
    assert len(target.fingerprint()) == 64
