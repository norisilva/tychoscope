"""What depends on the operating system, behind one door (D14, RNF8).

Windows gets a toast for urgent findings and a task in the Task
Scheduler. Elsewhere the alert stays off and the nightly run is set up
by hand until V2 (RF11).
"""

from __future__ import annotations

import os
import shlex
import sys
from collections.abc import Mapping, Sequence
from datetime import time
from pathlib import Path
from typing import Protocol

from ...notifier import Notifier
from . import windows
from .errors import SchedulerError
from .windows import TaskScheduler, WindowsToast

__all__ = [
    "NoNotifier",
    "Scheduler",
    "SchedulerError",
    "UnsupportedScheduler",
    "command_line",
    "scheduled_python",
    "state_folder",
    "system_notifier",
    "system_scheduler",
]


class Scheduler(Protocol):
    def install(self, name: str, command: Sequence[str], at: time) -> None: ...

    def remove(self, name: str) -> None: ...


class NoNotifier:
    """The alert of a system Tychoscope cannot alert on yet."""

    def notify(self, title: str, body: str) -> None:
        return None


class UnsupportedScheduler:
    def install(self, name: str, command: Sequence[str], at: time) -> None:
        raise SchedulerError(
            f"Tychoscope cannot schedule itself on this system yet; add a cron line instead: "
            f"{at.minute} {at.hour} * * * {shlex.join(command)}"
        )

    def remove(self, name: str) -> None:
        raise SchedulerError("Tychoscope cannot schedule itself on this system yet; remove the cron line by hand")


def system_notifier(platform: str = sys.platform) -> Notifier:
    return WindowsToast() if platform == "win32" else NoNotifier()


def system_scheduler(platform: str = sys.platform) -> Scheduler:
    return TaskScheduler() if platform == "win32" else UnsupportedScheduler()


def scheduled_python(python: Path, platform: str = sys.platform) -> Path:
    """The Python the nightly task runs: on Windows, the one that opens no
    console window, if it is there."""
    quiet = python.with_name("pythonw.exe")
    return quiet if platform == "win32" and quiet.is_file() else python


def command_line(command: Sequence[str], platform: str = sys.platform) -> str:
    """``command`` as the system's own shell would read it, to show a person."""
    return windows.command_line(command) if platform == "win32" else shlex.join(command)


def state_folder(
    platform: str = sys.platform,
    environ: Mapping[str, str] = os.environ,
    home: Path | None = None,
) -> Path:
    """Where Tychoscope keeps the ledgers and the log on this machine."""
    home = home or Path.home()
    if platform == "win32":
        local = environ.get("LOCALAPPDATA")
        return (Path(local) if local else home / "AppData" / "Local") / "Tychoscope"
    if platform == "darwin":
        return home / "Library" / "Application Support" / "Tychoscope"
    state = environ.get("XDG_STATE_HOME")
    return (Path(state) if state else home / ".local" / "state") / "tychoscope"
