"""The command line: a run by hand, the nightly run and its task.

The end-to-end tests use the built-in add-ons on small git repositories
built on disk, and need git installed.
"""

import shutil
import subprocess
import sys
from datetime import date, time, timedelta
from pathlib import Path

import pytest

from tests.git_samples import git, new_repository, plain_git_settings, write_and_commit  # noqa: F401 (fixture)
from tychoscope import __version__
from tychoscope.adapters.platform import SchedulerError
from tychoscope.cli import LOG_NAME, TASK_NAME, Machine, main

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

TODAY = date(2026, 12, 18)
SHELL = "import subprocess\n\ndef run(cmd):\n    subprocess.call(cmd, shell=True)\n"


class RecordingNotifier:
    def __init__(self):
        self.alerts = []

    def notify(self, title, body):
        self.alerts.append((title, body))


class RecordingScheduler:
    def __init__(self, error=None):
        self.installed = []
        self.removed = []
        self.error = error

    def install(self, name, command, at):
        if self.error:
            raise self.error
        self.installed.append((name, list(command), at))

    def remove(self, name):
        self.removed.append(name)


class Fake:
    """The machine as the command sees it, with the day under the test's control."""

    def __init__(self, tmp_path):
        self.notifier = RecordingNotifier()
        self.scheduler = RecordingScheduler()
        self.state = tmp_path / "default-state"
        self.day = TODAY
        self.python = tmp_path / "py" / "python.exe"

    def machine(self):
        return Machine(
            notifier=lambda: self.notifier,
            scheduler=lambda: self.scheduler,
            state_folder=lambda: self.state,
            today=lambda: self.day,
            python=self.python,
        )


@pytest.fixture
def fake(tmp_path):
    return Fake(tmp_path)


@pytest.fixture
def setup(tmp_path):
    """A target, a private destination for its report and a configuration."""
    target = new_repository(tmp_path / "target")
    write_and_commit(target, {"app.py": "x = 1\n"}, "start", TODAY)
    reports = new_repository(tmp_path / "reports")
    write_and_commit(reports, {"README.md": "reports\n"}, "start", TODAY)
    config = tmp_path / "config" / "targets.toml"
    config.parent.mkdir()
    config.write_text(
        "schema = 1\n\n"
        "[targets.app]\n"
        f"source = {target.as_posix()!r}\n"
        'branch = "main"\n'
        'checks = ["bandit"]\n\n'
        "[targets.app.settings.git]\n"
        f"repository = {reports.as_posix()!r}\n",
        encoding="utf-8",
    )
    return target, reports, config


def run(fake, *args):
    return main(list(args), machine=fake.machine())


def test_a_run_by_hand_publishes_the_report_and_keeps_the_state(setup, fake, capsys, tmp_path):
    target, reports, config = setup
    assert run(fake, "run", "--config", str(config)) == 0
    assert capsys.readouterr().out.strip() == "app: done (asked for), 0 new, 0 fixed, 0 urgent, published"
    assert "# " in git(reports, "show", "tychoscope:app/report.md")
    assert (fake.state / "app" / "ledger.json").is_file()
    assert "app: done (asked for)" in (fake.state / LOG_NAME).read_text(encoding="utf-8")


def test_the_nightly_run_skips_what_did_not_change_and_alerts_on_what_jumps_the_queue(setup, fake, capsys):
    target, reports, config = setup
    run(fake, "run", "--config", str(config))
    fake.day = TODAY + timedelta(days=1)
    assert run(fake, "run", "--config", str(config), "--if-changed") == 0
    assert capsys.readouterr().out.splitlines()[-1] == "app: skipped, nothing changed"
    write_and_commit(target, {"shell.py": SHELL}, "add a shell call", fake.day)
    assert run(fake, "run", "--config", str(config), "--if-changed") == 0
    assert capsys.readouterr().out.strip() == "app: done (new commit), 2 new, 0 fixed, 1 urgent, published"
    assert fake.notifier.alerts == [("Tychoscope: app", "1 new finding jumps the queue. See report.md.")]


def test_a_state_folder_can_be_given(setup, fake, tmp_path):
    _, _, config = setup
    run(fake, "run", "--config", str(config), "--state-dir", str(tmp_path / "mine"))
    assert (tmp_path / "mine" / "app" / "state.json").is_file()
    assert not fake.state.exists()


def test_a_failed_target_gives_exit_code_1(setup, fake, capsys):
    target, _, config = setup
    text = config.read_text(encoding="utf-8").replace('branch = "main"', 'branch = "nope"')
    config.write_text(text, encoding="utf-8")
    assert run(fake, "run", "--config", str(config)) == 1
    assert capsys.readouterr().out.startswith("app: failed, ")


def test_only_the_named_targets_run(setup, fake, capsys):
    _, _, config = setup
    assert run(fake, "run", "--config", str(config), "--target", "app") == 0
    assert run(fake, "run", "--config", str(config), "--target", "other") == 2
    assert "no target named 'other'" in capsys.readouterr().err


@pytest.mark.parametrize("text", ["not toml", "schema = 1\n"])
def test_a_bad_configuration_gives_exit_code_2_and_says_why(fake, tmp_path, capsys, text):
    config = tmp_path / "targets.toml"
    config.write_text(text, encoding="utf-8")
    assert run(fake, "run", "--config", str(config)) == 2
    assert "configuration" in capsys.readouterr().err


def test_a_missing_configuration_gives_exit_code_2(fake, tmp_path, capsys):
    assert run(fake, "run", "--config", str(tmp_path / "none.toml")) == 2
    assert "cannot read" in capsys.readouterr().err


def test_the_nightly_task_runs_this_python_on_the_same_configuration(setup, fake, tmp_path):
    _, _, config = setup
    assert run(fake, "schedule", "--config", str(config), "--at", "02:30") == 0
    [(name, command, at)] = fake.scheduler.installed
    assert (name, at) == (TASK_NAME, time(2, 30))
    assert command == [str(fake.python), "-m", "tychoscope", "run", "--config", str(config.resolve()), "--if-changed"]


@pytest.mark.skipif(sys.platform != "win32", reason="pythonw exists only on Windows")
def test_the_nightly_task_runs_without_a_console_window_when_it_can(setup, fake):
    _, _, config = setup
    fake.python.parent.mkdir()
    (fake.python.parent / "pythonw.exe").write_bytes(b"")
    run(fake, "schedule", "--config", str(config))
    command = fake.scheduler.installed[0][1]
    assert command[0] == str(fake.python.parent / "pythonw.exe")


def test_the_nightly_task_keeps_a_given_state_folder(setup, fake, tmp_path):
    _, _, config = setup
    run(fake, "schedule", "--config", str(config), "--state-dir", "relative-state")
    command = fake.scheduler.installed[0][1]
    assert command[-2:] == ["--state-dir", str(Path("relative-state").resolve())]


def test_the_nightly_task_is_not_set_up_on_a_bad_configuration(fake, tmp_path, capsys):
    config = tmp_path / "targets.toml"
    config.write_text("schema = 1\n", encoding="utf-8")
    assert run(fake, "schedule", "--config", str(config)) == 2
    assert fake.scheduler.installed == []


@pytest.mark.parametrize("at", ["25:00", "2am", "02:30:10"])
def test_a_bad_time_is_refused(setup, fake, at, capsys):
    _, _, config = setup
    with pytest.raises(SystemExit) as stop:
        run(fake, "schedule", "--config", str(config), "--at", at)
    assert stop.value.code == 2


def test_a_scheduler_error_gives_exit_code_1(setup, fake, capsys):
    _, _, config = setup
    fake.scheduler.error = SchedulerError("access denied")
    assert run(fake, "schedule", "--config", str(config)) == 1
    assert "access denied" in capsys.readouterr().err


def test_the_nightly_task_can_be_removed(fake):
    assert run(fake, "unschedule") == 0
    assert fake.scheduler.removed == [TASK_NAME]


def test_the_command_can_be_started_as_a_module():
    result = subprocess.run(
        [sys.executable, "-m", "tychoscope", "--version"], capture_output=True, text=True, check=True,
    )
    assert result.stdout.strip() == f"tychoscope {__version__}"


def test_a_check_or_channel_that_is_not_installed_is_a_configuration_mistake(setup, fake, capsys):
    _, _, config = setup
    text = config.read_text(encoding="utf-8")
    config.write_text(text.replace('checks = ["bandit"]', 'checks = ["bandit", "nosuchcheck"]'), encoding="utf-8")
    assert run(fake, "run", "--config", str(config)) == 2
    assert "nosuchcheck" in capsys.readouterr().err
    assert not fake.state.exists()
    assert run(fake, "schedule", "--config", str(config)) == 2
    assert fake.scheduler.installed == []


def test_a_failed_check_gives_exit_code_1_and_says_why(setup, fake, capsys):
    _, _, config = setup
    text = config.read_text(encoding="utf-8")
    config.write_text(text + '\n[targets.app.settings.bandit]\nskip = "B101"\n', encoding="utf-8")
    assert run(fake, "run", "--config", str(config)) == 1
    out = capsys.readouterr().out
    assert "failed checks: bandit" in out
    assert "  bandit: settings.bandit.skip" in out


def test_a_report_not_delivered_gives_exit_code_1_and_says_why(setup, fake, capsys):
    _, _, config = setup
    text = config.read_text(encoding="utf-8")
    config.write_text(text + 'branch = "main"\n', encoding="utf-8")
    capsys.readouterr()
    assert run(fake, "run", "--config", str(config)) == 1
    captured = capsys.readouterr()
    assert "NOT published" in captured.out
    assert "  not published: " in captured.out
    assert "Traceback" not in captured.err


def test_a_channel_that_is_not_installed_is_a_configuration_mistake(setup, fake, capsys):
    _, _, config = setup
    text = config.read_text(encoding="utf-8").replace('checks = ["bandit"]', 'checks = ["bandit"]\nchannel = "nosuchchannel"')
    config.write_text(text.replace("settings.git", "settings.nosuchchannel"), encoding="utf-8")
    assert run(fake, "run", "--config", str(config)) == 2
    assert "nosuchchannel" in capsys.readouterr().err
