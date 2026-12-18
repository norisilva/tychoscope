"""A run of a target, from the working copy to the published report.

Each check is kept apart, so one that breaks does not stop the others; a
channel that cannot read the answers stops the target with its ledger as
it was; a report that cannot be delivered stops nothing. These tests
build small git repositories on disk and need git installed.
"""

import logging
import shutil
import threading
from datetime import date, timedelta

import pytest

from tests.git_samples import git, new_repository, plain_git_settings, write_and_commit  # noqa: F401 (fixture)
from tychoscope.addon_settings import AddonSettingsError
from tychoscope.addons import AddonError
from tychoscope.channels.publication import PublishError
from tychoscope.config import LocalFolder, ReportSettings, Target
from tychoscope.core.findings import Category, Finding, Severity
from tychoscope.core.ledger import Signals, Status
from tychoscope.report import LEDGER_FILE, REPORT_FILE
from tychoscope.run import Outcome, Services, run_target, run_targets
from tychoscope.state import LEDGER_NAME, STATE_NAME, StateStore

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

TODAY = date(2026, 12, 18)
TOMORROW = TODAY + timedelta(days=1)
SECRET_REASON = "password = 'hunter2' could not be parsed"


def finding(rule, fingerprint="a", *, category=Category.ARCHITECTURE, severity=Severity.HIGH, path="app.py"):
    return Finding(
        rule=rule,
        fingerprint=fingerprint,
        category=category,
        severity=severity,
        path=path,
        line=1,
        message=f"{rule} seen",
    )


class FixedCheck:
    """Returns the findings it is given, or raises what it is given."""

    tychoscope_api = 1

    def __init__(self, findings=(), error=None):
        self.findings = list(findings)
        self.error = error

    def run(self, context):
        if self.error:
            raise self.error
        return self.findings


class RecordingChannel:
    tychoscope_api = 1

    def __init__(self, *, answers_error=None, publish_error=None):
        self.answers_error = answers_error
        self.publish_error = publish_error
        self.published = []

    def answers(self, context):
        if self.answers_error:
            raise self.answers_error
        return Signals()

    def publish(self, context, files):
        if self.publish_error:
            raise self.publish_error
        self.published.append(dict(files))


class RecordingNotifier:
    def __init__(self, error=None):
        self.alerts = []
        self.error = error

    def notify(self, title, body):
        if self.error:
            raise self.error
        self.alerts.append((title, body))


class World:
    """One target repository, its add-ons and the services of a run."""

    def __init__(self, tmp_path, name="app"):
        self.repository = new_repository(tmp_path / f"{name}-repo")
        write_and_commit(self.repository, {"app.py": "x = 1\n"}, "start", TODAY)
        self.checks = {"contracts": FixedCheck(), "bandit": FixedCheck()}
        self.channel = RecordingChannel()
        self.notifier = RecordingNotifier()
        self.state = tmp_path / "state"
        self.target = Target(
            name=name,
            source=LocalFolder(self.repository),
            branch="main",
            checks=("contracts", "bandit"),
            channel="recording",
            settings={},
        )
        self.version = "0.1.0"
        self.temp = tmp_path / "temp"
        self.temp.mkdir(exist_ok=True)

    def services(self):
        return Services(
            store=StateStore(self.state),
            notifier=self.notifier,
            log=logging.getLogger("tychoscope.tests"),
            version=self.version,
            load_check=self._check,
            load_channel=self._channel,
            temp_root=self.temp,
        )

    def _check(self, name):
        if name not in self.checks:
            raise AddonError(f"no add-on named {name!r}")
        return self.checks[name]

    def _channel(self, name):
        if name != "recording":
            raise AddonError(f"no add-on named {name!r}")
        return self.channel

    def run(self, today=TODAY, **options):
        return run_target(self.target, today, self.services(), **options)

    def ledger(self):
        return StateStore(self.state).load(self.target.name).ledger

    def last(self):
        return StateStore(self.state).load(self.target.name).last

    def report(self):
        return self.channel.published[-1][REPORT_FILE]


@pytest.fixture
def world(tmp_path):
    return World(tmp_path)


def test_a_first_run_makes_the_baseline_publishes_and_keeps_the_state(world):
    world.checks["contracts"] = FixedCheck([finding("contracts.C1")])
    outcome = world.run()
    assert outcome.outcome is Outcome.DONE
    assert outcome.published
    assert [tracked.baseline for tracked in world.ledger().findings] == [True]
    assert set(world.channel.published[0]) == {REPORT_FILE, LEDGER_FILE}
    last = world.last()
    assert last.head == git(world.repository, "rev-parse", "HEAD")
    assert (last.fingerprint, last.version, last.day, last.complete) == (
        world.target.fingerprint(), "0.1.0", TODAY, True,
    )
    assert world.notifier.alerts == []
    assert list(world.temp.iterdir()) == []


def test_a_new_urgent_finding_raises_one_alert_with_the_count(world):
    world.run()
    world.checks["contracts"] = FixedCheck([finding("contracts.C1"), finding("contracts.C2")])
    world.checks["bandit"] = FixedCheck([finding("bandit.B1", category=Category.SECURITY, severity=Severity.LOW)])
    outcome = world.run(TOMORROW)
    assert outcome.urgent == 2
    assert world.notifier.alerts == [("Tychoscope: app", "2 new findings jump the queue. See report.md.")]


def test_the_alert_speaks_the_language_of_the_target(world):
    world.target = Target(**{**vars(world.target), "report": ReportSettings(language="pt_BR")})
    world.run()
    world.checks["contracts"] = FixedCheck([finding("contracts.C1")])
    world.run(TOMORROW)
    assert world.notifier.alerts == [("Tychoscope: app", "1 achado novo passa na frente. Veja o report.md.")]


def test_a_finding_that_comes_back_alerts_again(world):
    world.run()
    world.checks["contracts"] = FixedCheck([finding("contracts.C1")])
    world.run(TOMORROW)
    world.checks["contracts"] = FixedCheck()
    world.run(TOMORROW + timedelta(days=1))
    world.checks["contracts"] = FixedCheck([finding("contracts.C1")])
    world.run(TOMORROW + timedelta(days=2))
    assert [tracked.status for tracked in world.ledger().findings] == [Status.REOPENED]
    assert len(world.notifier.alerts) == 2


def test_nothing_new_and_urgent_means_no_alert(world):
    world.run()
    world.checks["bandit"] = FixedCheck([finding("bandit.B1", category=Category.SECURITY, severity=Severity.MEDIUM)])
    world.run(TOMORROW)
    assert world.notifier.alerts == []


def test_a_check_that_breaks_does_not_stop_the_others_and_its_reason_stays_in_the_log(world, caplog):
    world.checks["bandit"] = FixedCheck([finding("bandit.B1", category=Category.SECURITY)])
    world.checks["contracts"] = FixedCheck([finding("contracts.C1")])
    world.run()
    world.checks["contracts"] = FixedCheck(error=RuntimeError(SECRET_REASON))
    with caplog.at_level(logging.ERROR):
        outcome = world.run(TOMORROW)
    assert outcome.outcome is Outcome.DONE
    assert outcome.failed_checks == ("contracts",)
    assert SECRET_REASON in caplog.text
    assert SECRET_REASON not in world.report()
    assert "contracts" in world.report()
    assert {tracked.rule: tracked.status for tracked in world.ledger().findings} == {
        "bandit.B1": Status.OPEN,
        "contracts.C1": Status.OPEN,
    }
    assert world.last().complete is False


@pytest.mark.parametrize(
    "findings",
    [
        [finding("bandit.B1")],
        [finding("contracts")],
        [finding("contractsX.C1")],
        [finding("contracts.C1"), finding("contracts.C1")],
        ["not a finding"],
    ],
    ids=["another check's rule", "no dot", "longer prefix", "twice", "not a finding"],
)
def test_a_check_that_breaks_the_contract_counts_as_failed(world, findings, caplog):
    world.checks["contracts"] = FixedCheck(findings)
    with caplog.at_level(logging.ERROR):
        outcome = world.run()
    assert outcome.failed_checks == ("contracts",)
    assert world.ledger().findings == ()
    assert "contracts" in caplog.text


def test_a_check_that_is_not_installed_counts_as_failed(world):
    del world.checks["bandit"]
    outcome = world.run()
    assert outcome.outcome is Outcome.DONE
    assert outcome.failed_checks == ("bandit",)


def test_a_channel_that_cannot_read_the_answers_stops_the_target_and_keeps_the_ledger(world, caplog):
    world.checks["contracts"] = FixedCheck([finding("contracts.C1")])
    world.run()
    before = {name: (world.state / "app" / name).read_bytes() for name in (LEDGER_NAME, STATE_NAME)}
    world.channel.answers_error = RuntimeError("cannot read")
    world.checks["contracts"] = FixedCheck()
    with caplog.at_level(logging.ERROR):
        outcome = world.run(TOMORROW)
    assert outcome.outcome is Outcome.FAILED
    assert "recording" in outcome.reason
    assert "cannot read" in caplog.text
    assert len(world.channel.published) == 1
    assert {name: (world.state / "app" / name).read_bytes() for name in before} == before


def test_a_channel_that_is_not_installed_stops_the_target(world):
    world.target = Target(**{**vars(world.target), "channel": "missing"})
    outcome = world.run()
    assert outcome.outcome is Outcome.FAILED
    assert "missing" in outcome.reason
    assert sorted(path.name for path in (world.state / "app").iterdir()) == []


@pytest.mark.parametrize("error", [PublishError("refused"), RuntimeError("broken add-on")])
def test_a_report_that_cannot_be_delivered_stops_nothing_and_is_tried_again(world, error, caplog):
    world.channel.publish_error = error
    with caplog.at_level(logging.WARNING):
        outcome = world.run()
    assert outcome.outcome is Outcome.DONE
    assert not outcome.published
    assert str(error) in caplog.text
    assert world.last().complete is False
    world.channel.publish_error = None
    assert world.run(only_if_changed=True).outcome is Outcome.DONE
    assert world.last().complete is True


def test_an_alert_that_fails_stops_nothing(world, caplog):
    world.run()
    world.notifier.error = RuntimeError("no toast")
    world.checks["contracts"] = FixedCheck([finding("contracts.C1")])
    with caplog.at_level(logging.WARNING):
        outcome = world.run(TOMORROW)
    assert outcome.outcome is Outcome.DONE
    assert "no toast" in caplog.text


def test_the_nightly_run_skips_a_target_that_has_not_changed(world):
    world.run()
    outcome = world.run(TOMORROW, only_if_changed=True)
    assert outcome.outcome is Outcome.SKIPPED
    assert len(world.channel.published) == 1
    assert world.last().day == TODAY


def test_the_nightly_run_runs_a_target_with_a_new_commit(world):
    world.run()
    write_and_commit(world.repository, {"more.py": "y = 2\n"}, "more", TOMORROW)
    outcome = world.run(TOMORROW, only_if_changed=True)
    assert outcome.outcome is Outcome.DONE
    assert outcome.reason == "new commit"
    assert world.last().head == git(world.repository, "rev-parse", "HEAD")


def test_the_nightly_run_runs_after_the_configuration_or_tychoscope_changed(world):
    world.run()
    world.version = "0.2.0"
    assert world.run(TOMORROW, only_if_changed=True).reason == "Tychoscope changed"
    world.target = Target(**{**vars(world.target), "report": ReportSettings(suggestions=5)})
    assert world.run(TOMORROW, only_if_changed=True).reason == "the configuration changed"


def test_the_nightly_run_runs_a_target_never_run(world):
    assert world.run(only_if_changed=True).reason == "first run"


def test_a_damaged_state_stops_the_target_and_is_left_as_it_is(world):
    world.run()
    ledger = world.state / "app" / LEDGER_NAME
    ledger.write_text("{", encoding="utf-8")
    outcome = world.run(TOMORROW)
    assert outcome.outcome is Outcome.FAILED
    assert LEDGER_NAME in outcome.reason
    assert ledger.read_text(encoding="utf-8") == "{"


def test_a_run_dated_before_the_last_one_is_refused(world):
    world.run(TOMORROW)
    outcome = world.run(TODAY)
    assert outcome.outcome is Outcome.FAILED
    assert world.ledger().last_run == TOMORROW


def test_the_suggestion_prefers_the_files_that_change_often(world):
    world.target = Target(**{**vars(world.target), "report": ReportSettings(suggestions=1)})
    for day in range(3):
        write_and_commit(world.repository, {"busy.py": f"x = {day}\n"}, f"busy {day}", TODAY)
    world.checks["bandit"] = FixedCheck([
        finding("bandit.B1", "quiet", category=Category.SECURITY, path="app.py"),
        finding("bandit.B1", "busy", category=Category.SECURITY, path="busy.py"),
    ])
    world.run()
    ids = {tracked.path: tracked.id for tracked in world.ledger().findings}
    suggested = world.report().split("\n## ")
    section = next(part for part in suggested if part.startswith("Suggested"))
    assert ids["busy.py"] in section
    assert ids["app.py"] not in section


def test_each_target_runs_even_when_another_fails(tmp_path):
    broken, healthy = World(tmp_path, "broken"), World(tmp_path, "healthy")
    broken.target = Target(**{**vars(broken.target), "source": LocalFolder(tmp_path / "nowhere")})
    services = healthy.services()
    outcomes = run_targets([broken.target, healthy.target], TODAY, services)
    assert [(item.target, item.outcome) for item in outcomes] == [
        ("broken", Outcome.FAILED),
        ("healthy", Outcome.DONE),
    ]


def test_an_unexpected_error_stops_only_its_target(world, monkeypatch, caplog):
    services = world.services()

    def explode(name):
        raise KeyError("surprise")

    monkeypatch.setattr(services.store, "load", explode)
    with caplog.at_level(logging.ERROR):
        [outcome] = run_targets([world.target], TODAY, services)
    assert outcome.outcome is Outcome.FAILED
    assert "log" in outcome.reason
    assert "surprise" in caplog.text


def test_a_second_run_of_the_same_target_at_once_is_skipped(world):
    started, release = threading.Event(), threading.Event()

    class SlowCheck(FixedCheck):
        def run(self, context):
            started.set()
            release.wait(timeout=60)
            return [finding("contracts.C1")]

    world.checks["contracts"] = SlowCheck()
    first = []
    worker = threading.Thread(target=lambda: first.append(world.run()))
    worker.start()
    try:
        assert started.wait(timeout=60)
        world.checks["contracts"] = FixedCheck([finding("contracts.C2")])
        second = world.run()
    finally:
        release.set()
        worker.join(timeout=120)
    assert second.outcome is Outcome.SKIPPED
    assert second.reason == "another run is in progress"
    assert first[0].outcome is Outcome.DONE
    assert [tracked.rule for tracked in world.ledger().findings] == ["contracts.C1"]
    assert len(world.channel.published) == 1


def test_the_reason_of_a_failure_is_shown_as_plain_text(world, monkeypatch):
    from tychoscope import run as run_module

    def fail(*args, **kwargs):
        raise run_module.WorkspaceError("remote: \x1b[31mred\x1b[0m\nsecond line")

    monkeypatch.setattr(run_module, "working_copy", fail)
    outcome = world.run()
    assert outcome.outcome is Outcome.FAILED
    assert "\x1b" not in outcome.reason and "\n" not in outcome.reason
    assert "red" in outcome.reason


# What the console can say about a failure, and what stays in the log


def tracebacks(caplog):
    return [record for record in caplog.records if record.exc_info]


def test_a_check_that_cannot_start_says_why_on_the_console(world, caplog):
    del world.checks["bandit"]
    with caplog.at_level(logging.ERROR):
        outcome = world.run()
    assert outcome.notes == ("bandit: no add-on named 'bandit'",)
    assert tracebacks(caplog) == []


def test_a_check_with_wrong_settings_says_why_on_the_console(world):
    world.checks["bandit"] = FixedCheck(error=AddonSettingsError("settings.bandit.skip: must be a list"))
    assert world.run().notes == ("bandit: settings.bandit.skip: must be a list",)


def test_a_check_that_breaks_keeps_its_reason_in_the_log_only(world, caplog):
    world.checks["bandit"] = FixedCheck(error=RuntimeError(SECRET_REASON))
    with caplog.at_level(logging.ERROR):
        outcome = world.run()
    assert outcome.notes == ("bandit: failed; see the log",)
    assert len(tracebacks(caplog)) == 1


def test_a_refused_report_says_why_on_the_console_without_a_traceback(world, caplog):
    world.channel.publish_error = PublishError("the destination might be public")
    with caplog.at_level(logging.ERROR):
        outcome = world.run()
    assert outcome.notes == ("not published: the destination might be public",)
    assert tracebacks(caplog) == []


def test_a_report_lost_to_an_unexpected_error_points_to_the_log(world, caplog):
    world.channel.publish_error = RuntimeError("broken add-on")
    with caplog.at_level(logging.ERROR):
        outcome = world.run()
    assert outcome.notes == ("not published: unexpected error; see the log",)
    assert len(tracebacks(caplog)) == 1


def test_a_skipped_target_is_not_logged_twice(world, caplog):
    world.run()
    with caplog.at_level(logging.INFO):
        world.run(only_if_changed=True)
    assert "skipped" not in caplog.text
