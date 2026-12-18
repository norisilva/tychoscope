"""What depends on the operating system: the alert, the nightly task and
where the state is kept. Only counts and target names reach the system."""

import base64
import subprocess
import xml.etree.ElementTree as ElementTree
from datetime import time
from pathlib import Path

import pytest

from tychoscope.adapters import platform
from tychoscope.adapters.platform import NoNotifier, SchedulerError, UnsupportedScheduler, state_folder
from tychoscope.adapters.platform.errors import NotifyError
from tychoscope.adapters.platform.windows import TaskScheduler, WindowsToast

ROOT = Path("C:/Windows")


class Recorder:
    """Stands for ``subprocess.run`` and remembers each call."""

    def __init__(self, returncode=0, stderr=b""):
        self.calls = []
        self.result = (returncode, stderr)

    def __call__(self, args, **options):
        self.calls.append((args, options))
        if "/XML" in args:
            self.task = Path(args[args.index("/XML") + 1]).read_text(encoding="utf-16")
        returncode, stderr = self.result
        return subprocess.CompletedProcess(args, returncode, stdout=b"", stderr=stderr)


def decoded_script(args):
    return base64.b64decode(args[args.index("-EncodedCommand") + 1]).decode("utf-16-le")


def test_the_toast_text_travels_in_the_environment_and_never_in_the_command():
    runner = Recorder()
    WindowsToast(runner=runner, system_root=ROOT).notify("Tychoscope: app", "2 findings jump the queue")
    [(args, options)] = runner.calls
    assert args[0] == str(ROOT / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe")
    assert "-NoProfile" in args and "-NonInteractive" in args
    assert not any("Tychoscope: app" in arg or "jump the queue" in arg for arg in args)
    assert "Tychoscope: app" not in decoded_script(args)
    assert options["env"]["TYCHOSCOPE_TITLE"] == "Tychoscope: app"
    assert options["env"]["TYCHOSCOPE_BODY"] == "2 findings jump the queue"
    assert options.get("shell", False) is False
    assert options["stdin"] is subprocess.DEVNULL
    assert options["timeout"] > 0


def test_the_toast_script_reads_its_text_from_the_environment():
    runner = Recorder()
    WindowsToast(runner=runner, system_root=ROOT).notify("t", "b")
    script = decoded_script(runner.calls[0][0])
    assert "$env:TYCHOSCOPE_TITLE" in script and "$env:TYCHOSCOPE_BODY" in script
    assert "CreateTextNode" in script


def test_a_toast_that_fails_says_why():
    runner = Recorder(returncode=1, stderr=b"no toast here")
    with pytest.raises(NotifyError, match="no toast here"):
        WindowsToast(runner=runner, system_root=ROOT).notify("t", "b")


TASK = "{http://schemas.microsoft.com/windows/2004/02/mit/task}"


def installed(command, at=time(2, 30)):
    runner = Recorder()
    TaskScheduler(runner=runner, system_root=ROOT).install("Tychoscope", command, at)
    return runner, ElementTree.fromstring(runner.task.encode("utf-16"))


def field(task, path):
    return task.find("/".join(TASK + part for part in path.split("/"))).text


def test_the_nightly_task_is_described_in_xml_and_given_to_the_task_scheduler():
    runner, _ = installed(["python.exe", "-m", "tychoscope"])
    [(args, options)] = runner.calls
    assert args[0] == str(ROOT / "System32" / "schtasks.exe")
    assert args[1:4] == ["/Create", "/TN", "Tychoscope"]
    assert args[4] == "/XML" and args[6:] == ["/F"]
    assert options.get("shell", False) is False
    assert not Path(args[5]).exists()


def test_the_nightly_task_runs_the_given_command_every_day_at_the_given_time():
    command = ["C:/Program Files/py/pythonw.exe", "-m", "tychoscope", "run", "--config", "C:/a & b/<x>.toml"]
    _, task = installed(command)
    assert field(task, "Actions/Exec/Command") == "C:/Program Files/py/pythonw.exe"
    assert field(task, "Actions/Exec/Arguments") == '-m tychoscope run --config "C:/a & b/<x>.toml"'
    assert field(task, "Triggers/CalendarTrigger/StartBoundary").endswith("T02:30:00")
    assert field(task, "Triggers/CalendarTrigger/ScheduleByDay/DaysInterval") == "1"


def test_a_long_command_fits():
    long_path = "C:/" + "very long folder name/" * 20 + "targets.toml"
    _, task = installed(["python.exe", "--config", long_path])
    assert long_path in field(task, "Actions/Exec/Arguments")


def test_a_missed_night_runs_later_on_battery_too_and_never_twice_at_once():
    _, task = installed(["python.exe"])
    assert field(task, "Settings/StartWhenAvailable") == "true"
    assert field(task, "Settings/DisallowStartIfOnBatteries") == "false"
    assert field(task, "Settings/StopIfGoingOnBatteries") == "false"
    assert field(task, "Settings/MultipleInstancesPolicy") == "IgnoreNew"
    assert field(task, "Principals/Principal/RunLevel") == "LeastPrivilege"


def test_the_nightly_task_can_be_removed():
    runner = Recorder()
    TaskScheduler(runner=runner, system_root=ROOT).remove("Tychoscope")
    assert runner.calls[0][0][1:] == ["/Delete", "/TN", "Tychoscope", "/F"]


def test_a_task_scheduler_error_says_why():
    runner = Recorder(returncode=1, stderr=b"access denied")
    with pytest.raises(SchedulerError, match="access denied"):
        TaskScheduler(runner=runner, system_root=ROOT).remove("Tychoscope")


def test_windows_gets_the_toast_and_the_task_scheduler():
    assert isinstance(platform.system_notifier("win32"), WindowsToast)
    assert isinstance(platform.system_scheduler("win32"), TaskScheduler)


@pytest.mark.parametrize("system", ["linux", "darwin"])
def test_elsewhere_the_alert_is_off_and_scheduling_says_how_to_do_it(system):
    assert isinstance(platform.system_notifier(system), NoNotifier)
    platform.system_notifier(system).notify("t", "b")
    scheduler = platform.system_scheduler(system)
    assert isinstance(scheduler, UnsupportedScheduler)
    with pytest.raises(SchedulerError, match="cron"):
        scheduler.install("Tychoscope", ["tychoscope", "run"], time(2))


def test_the_state_lives_in_the_local_application_data_on_windows(tmp_path):
    folder = state_folder("win32", {"LOCALAPPDATA": str(tmp_path / "local")}, tmp_path / "home")
    assert folder == tmp_path / "local" / "Tychoscope"


def test_the_state_follows_xdg_on_linux(tmp_path):
    assert state_folder("linux", {"XDG_STATE_HOME": str(tmp_path / "s")}, tmp_path) == tmp_path / "s" / "tychoscope"
    assert state_folder("linux", {}, tmp_path) == tmp_path / ".local" / "state" / "tychoscope"


def test_the_state_lives_in_application_support_on_mac(tmp_path):
    assert state_folder("darwin", {}, tmp_path) == tmp_path / "Library" / "Application Support" / "Tychoscope"


def test_windows_without_local_application_data_falls_back_to_the_home(tmp_path):
    assert state_folder("win32", {}, tmp_path) == tmp_path / "AppData" / "Local" / "Tychoscope"


def test_the_nightly_task_runs_the_python_without_a_console_on_windows(tmp_path):
    python = tmp_path / "python.exe"
    assert platform.scheduled_python(python, "win32") == python
    (tmp_path / "pythonw.exe").write_bytes(b"")
    assert platform.scheduled_python(python, "win32") == tmp_path / "pythonw.exe"
    assert platform.scheduled_python(python, "linux") == python


def test_a_command_is_shown_quoted_the_way_the_system_reads_it():
    command = ["C:/Program Files/py.exe", "-m", "tychoscope"]
    assert platform.command_line(command, "win32") == '"C:/Program Files/py.exe" -m tychoscope'
    assert platform.command_line(command, "linux") == "'C:/Program Files/py.exe' -m tychoscope"


def test_the_cron_line_keeps_paths_with_spaces_whole():
    with pytest.raises(SchedulerError, match="'/my files/targets.toml'"):
        UnsupportedScheduler().install("Tychoscope", ["tychoscope", "--config", "/my files/targets.toml"], time(2))
