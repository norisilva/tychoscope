"""Add-ons are found through entry points, built-in or not, and checked on load."""

from datetime import date
from importlib.metadata import EntryPoint
from pathlib import Path

import pytest

from tests import addon_samples
from tychoscope import addons
from tychoscope.addons import (
    CHANNEL_GROUP,
    CHECK_GROUP,
    AddonContext,
    AddonError,
    available_channels,
    available_checks,
    load_channel,
    load_check,
)
from tychoscope.config import GitUrl, Target

SAMPLES = "tests.addon_samples"


def check(name, attribute):
    return EntryPoint(name=name, value=f"{SAMPLES}:{attribute}", group=CHECK_GROUP)


def channel(name, attribute):
    return EntryPoint(name=name, value=f"{SAMPLES}:{attribute}", group=CHANNEL_GROUP)


def target():
    return Target(
        name="app",
        source=GitUrl("https://example.com/app.git"),
        branch="main",
        checks=("sample",),
        channel="git",
        settings={"sample": {"level": "high"}},
    )


TODAY = date(2026, 12, 17)


def context_for(addon):
    return AddonContext.for_addon(target(), addon, root=Path("copy"), head="0" * 40, today=TODAY)


def test_a_check_is_loaded_by_name_and_runs():
    loaded = load_check("sample", [check("sample", "SampleCheck")])
    [finding] = loaded.run(context_for("sample"))
    assert finding.message == "seen in app"


def test_a_channel_is_loaded_by_name():
    loaded = load_channel("git", [channel("git", "SampleChannel")])
    assert isinstance(loaded, addon_samples.SampleChannel)


def test_each_load_builds_a_fresh_add_on():
    entry_points = [channel("git", "SampleChannel")]
    assert load_channel("git", entry_points) is not load_channel("git", entry_points)


def test_the_context_carries_the_copy_the_day_and_only_its_own_settings():
    context = context_for("sample")
    assert context.settings == {"level": "high"}
    assert context.root == Path("copy")
    assert context.head == "0" * 40
    assert context.today == TODAY
    assert context_for("git").settings == {}


def test_groups_do_not_mix():
    entry_points = [channel("git", "SampleChannel"), check("sample", "SampleCheck")]
    assert available_checks(entry_points) == ("sample",)
    assert available_channels(entry_points) == ("git",)
    with pytest.raises(AddonError):
        load_check("git", entry_points)


def test_names_are_listed_in_order():
    entry_points = [check("contracts", "SampleCheck"), check("bandit", "SampleCheck")]
    assert available_checks(entry_points) == ("bandit", "contracts")


def test_an_unknown_name_lists_what_is_installed():
    with pytest.raises(AddonError, match="bandit") as error:
        load_check("contracts", [check("bandit", "SampleCheck")])
    assert "contracts" in str(error.value)


def test_a_name_registered_twice_is_refused_so_no_add_on_hides_another():
    entry_points = [
        channel("git", "SampleChannel"),
        EntryPoint(name="git", value="someone.else:Channel", group=CHANNEL_GROUP),
    ]
    with pytest.raises(AddonError, match="more than once") as error:
        load_channel("git", entry_points)
    assert "someone.else:Channel" in str(error.value)


def test_a_duplicate_elsewhere_does_not_block_other_names():
    entry_points = [
        check("bandit", "SampleCheck"),
        check("bandit", "NewerCheck"),
        check("contracts", "SampleCheck"),
    ]
    assert isinstance(load_check("contracts", entry_points), addon_samples.SampleCheck)


@pytest.mark.parametrize(
    ("value", "reason"),
    [
        ("tests.no_such_module:Check", "could not be imported"),
        (f"{SAMPLES}:NoSuchAttribute", "could not be imported"),
        (f"{SAMPLES}:NOT_CALLABLE", "not callable"),
        (f"{SAMPLES}:failing_factory", "failed to start"),
        (f"{SAMPLES}:NewerCheck", "contract version 2"),
        (f"{SAMPLES}:CheckWithoutVersion", "tychoscope_api"),
        (f"{SAMPLES}:CheckWithTextVersion", "tychoscope_api"),
        (f"{SAMPLES}:SampleChannel", "run"),
    ],
)
def test_broken_checks_are_refused_with_a_reason(value, reason):
    entry_points = [EntryPoint(name="broken", value=value, group=CHECK_GROUP)]
    with pytest.raises(AddonError, match="broken") as error:
        load_check("broken", entry_points)
    assert reason in str(error.value)


def test_a_channel_must_answer_and_publish():
    with pytest.raises(AddonError, match="publish"):
        load_channel("half", [channel("half", "ChannelThatCannotPublish")])


def test_the_cause_of_a_failed_start_is_kept():
    with pytest.raises(AddonError) as error:
        load_check("broken", [check("broken", "failing_factory")])
    assert isinstance(error.value.__cause__, RuntimeError)


def test_installed_add_ons_are_read_from_the_package_metadata(monkeypatch):
    asked = []

    def fake_entry_points(*, group):
        asked.append(group)
        return [check("sample", "SampleCheck")]

    monkeypatch.setattr(addons, "entry_points", fake_entry_points)
    assert available_checks() == ("sample",)
    assert isinstance(load_check("sample"), addon_samples.SampleCheck)
    assert asked == [CHECK_GROUP, CHECK_GROUP]
