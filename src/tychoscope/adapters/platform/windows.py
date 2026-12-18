"""Windows: the toast for urgent findings and the nightly task.

Both go through programs of Windows itself, found under the system
folder and never by ``PATH``, with an argument list and no shell. The
text of a toast travels in environment variables, read by a fixed script:
nothing from a target, and not even the target name, becomes part of a
command.
"""

from __future__ import annotations

import base64
import os
import subprocess
import tempfile
from collections.abc import Callable, Sequence
from datetime import time
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from .errors import NotifyError, SchedulerError

PROCESS_TIMEOUT_SECONDS = 60
# The task is described in XML: unlike a command line given to schtasks,
# which stops at 261 characters, it has no short limit, and it can say
# what a nightly run on a personal computer needs. A night with the
# computer off runs when it is back; a laptop on battery runs too; a run
# never starts while the last one is still going.
TASK_XML = """<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo><Description>Tychoscope: the nightly run</Description></RegistrationInfo>
  <Triggers>
    <CalendarTrigger>
      <StartBoundary>2026-01-01T{at}</StartBoundary>
      <ScheduleByDay><DaysInterval>1</DaysInterval></ScheduleByDay>
    </CalendarTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author"><LogonType>InteractiveToken</LogonType><RunLevel>LeastPrivilege</RunLevel></Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <StartWhenAvailable>true</StartWhenAvailable>
    <ExecutionTimeLimit>PT4H</ExecutionTimeLimit>
    <Enabled>true</Enabled>
  </Settings>
  <Actions Context="Author">
    <Exec><Command>{command}</Command><Arguments>{arguments}</Arguments></Exec>
  </Actions>
</Task>
"""
# Windows shows a toast only for a known application; this is PowerShell's.
APP_ID = r"{1AC14E77-02E7-4E5D-B744-2EB1AE5198B7}\WindowsPowerShell\v1.0\powershell.exe"
TOAST_SCRIPT = f"""
$ErrorActionPreference = 'Stop'
$null = [Windows.UI.Notifications.ToastNotificationManager, Windows.UI.Notifications, ContentType = WindowsRuntime]
$template = [Windows.UI.Notifications.ToastNotificationManager]::GetTemplateContent(
    [Windows.UI.Notifications.ToastTemplateType]::ToastText02)
$texts = $template.GetElementsByTagName('text')
$null = $texts.Item(0).AppendChild($template.CreateTextNode($env:TYCHOSCOPE_TITLE))
$null = $texts.Item(1).AppendChild($template.CreateTextNode($env:TYCHOSCOPE_BODY))
$toast = [Windows.UI.Notifications.ToastNotification]::new($template)
[Windows.UI.Notifications.ToastNotificationManager]::CreateToastNotifier('{APP_ID}').Show($toast)
"""

Runner = Callable[..., "subprocess.CompletedProcess[bytes]"]


class WindowsToast:
    def __init__(self, runner: Runner = subprocess.run, system_root: Path | None = None) -> None:
        self._runner = runner
        self._system = _system_folder(system_root)

    def notify(self, title: str, body: str) -> None:
        powershell = self._system / "WindowsPowerShell" / "v1.0" / "powershell.exe"
        encoded = base64.b64encode(TOAST_SCRIPT.encode("utf-16-le")).decode("ascii")
        environment = {**os.environ, "TYCHOSCOPE_TITLE": title, "TYCHOSCOPE_BODY": body}
        args = [str(powershell), "-NoProfile", "-NonInteractive", "-EncodedCommand", encoded]
        failure = _run(self._runner, args, env=environment)
        if failure:
            raise NotifyError(f"the toast could not be shown: {failure}")


class TaskScheduler:
    def __init__(self, runner: Runner = subprocess.run, system_root: Path | None = None) -> None:
        self._runner = runner
        self._schtasks = _system_folder(system_root) / "schtasks.exe"

    def install(self, name: str, command: Sequence[str], at: time) -> None:
        program, *arguments = command
        definition = TASK_XML.format(
            at=at.strftime("%H:%M:00"),
            command=escape(program),
            arguments=escape(command_line(arguments)),
        )
        with tempfile.TemporaryDirectory(prefix="tychoscope-task-") as folder:
            path = Path(folder) / "task.xml"
            path.write_text(definition, encoding="utf-16")
            self._schtasks_run("/Create", "/TN", name, "/XML", str(path), "/F")

    def remove(self, name: str) -> None:
        self._schtasks_run("/Delete", "/TN", name, "/F")

    def _schtasks_run(self, *args: str) -> None:
        failure = _run(self._runner, [str(self._schtasks), *args])
        if failure:
            raise SchedulerError(f"the Task Scheduler refused: {failure}")


def command_line(command: Sequence[str]) -> str:
    """``command`` quoted the way Windows programs read their arguments."""
    return subprocess.list2cmdline(list(command))


def _system_folder(system_root: Path | None) -> Path:
    root = system_root or Path(os.environ.get("SystemRoot", r"C:\Windows"))
    return root / "System32"


def _run(runner: Runner, args: list[str], **options: Any) -> str:
    """Run a program of Windows; return why it failed, or an empty text."""
    try:
        result = runner(
            args,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=PROCESS_TIMEOUT_SECONDS,
            check=False,
            **options,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return str(error)
    if result.returncode != 0:
        output = (result.stderr or result.stdout or b"").decode("utf-8", errors="replace").strip()
        return output or f"exit code {result.returncode}"
    return ""
