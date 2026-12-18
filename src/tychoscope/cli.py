"""The command line.

    tychoscope run --config targets.toml [--target NAME ...] [--if-changed] [--state-dir DIR]
    tychoscope schedule --config targets.toml [--at 02:00] [--state-dir DIR]
    tychoscope unschedule

``run`` runs every target of the configuration, or the named ones; with
``--if-changed`` it skips a target with nothing new (D20). ``schedule``
sets up a nightly ``run --if-changed`` with the same configuration.

Exit codes: 0 when every target ran completely or was skipped; 1 when a
target, a check or the delivery of a report failed, or the task could not
be set up; 2 for a mistake in the configuration or the command, such as
an add-on that is not installed.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, time
from logging.handlers import RotatingFileHandler
from pathlib import Path

from . import __version__
from .adapters.platform import (
    Scheduler,
    SchedulerError,
    command_line,
    scheduled_python,
    state_folder,
    system_notifier,
    system_scheduler,
)
from .addons import available_channels, available_checks
from .config import Config, ConfigError, load_config
from .notifier import Notifier
from .run import Services, describe, run_targets
from .state import StateStore

TASK_NAME = "Tychoscope"
DEFAULT_TIME = time(2, 0)
LOG_NAME = "tychoscope.log"
LOG_BYTES = 1_000_000
LOG_FILES = 3


@dataclass(frozen=True)
class Machine:
    """What the command takes from the machine it runs on."""

    notifier: Callable[[], Notifier] = system_notifier
    scheduler: Callable[[], Scheduler] = system_scheduler
    state_folder: Callable[[], Path] = state_folder
    today: Callable[[], date] = date.today
    python: Path = field(default_factory=lambda: Path(sys.executable))


def main(argv: Sequence[str] | None = None, *, machine: Machine | None = None) -> int:
    machine = machine or Machine()
    arguments = _parser().parse_args(argv)
    try:
        return arguments.command(arguments, machine)
    except ConfigError as error:
        _complain(f"tychoscope: {error}")
        return 2


def _run(arguments: argparse.Namespace, machine: Machine) -> int:
    config = _usable_config(arguments.config)
    targets = [config.target(name) for name in arguments.target] if arguments.target else list(config.targets)
    folder = arguments.state_dir or machine.state_folder()
    with _log_to(folder) as log:
        services = Services(store=StateStore(folder), notifier=machine.notifier(), log=log, version=__version__)
        outcomes = run_targets(targets, machine.today(), services, only_if_changed=arguments.if_changed)
        for line in describe(outcomes):
            log.info("%s", line)
            _say(line)
    return 0 if all(item.complete for item in outcomes) else 1


def _schedule(arguments: argparse.Namespace, machine: Machine) -> int:
    config_path = arguments.config.resolve()
    _usable_config(config_path)
    command = [str(scheduled_python(machine.python)), "-m", "tychoscope", "run", "--config", str(config_path)]
    command.append("--if-changed")
    if arguments.state_dir:
        command += ["--state-dir", str(arguments.state_dir.resolve())]
    try:
        machine.scheduler().install(TASK_NAME, command, arguments.at)
    except SchedulerError as error:
        _complain(f"tychoscope: {error}")
        return 1
    _say(f"The task {TASK_NAME} runs every day at {arguments.at:%H:%M}: {command_line(command)}")
    return 0


def _unschedule(arguments: argparse.Namespace, machine: Machine) -> int:
    try:
        machine.scheduler().remove(TASK_NAME)
    except SchedulerError as error:
        _complain(f"tychoscope: {error}")
        return 1
    _say(f"The task {TASK_NAME} was removed.")
    return 0


def _usable_config(path: Path) -> Config:
    """Read the configuration and refuse add-ons that are not installed:
    a typo in a name is a mistake to fix, not a check that failed."""
    config = load_config(path)
    checks, channels = set(available_checks()), set(available_channels())
    for target in config.targets:
        missing = [name for name in target.checks if name not in checks]
        missing += [target.channel] if target.channel not in channels else []
        if missing:
            raise ConfigError(
                f"targets.{target.name}: no add-on installed named {', '.join(missing)}, so no target runs; "
                f"installed checks: {', '.join(sorted(checks))}; channels: {', '.join(sorted(channels))}"
            )
    return config


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tychoscope", description="Architecture and security observation.")
    parser.add_argument("--version", action="version", version=f"tychoscope {__version__}")
    commands = parser.add_subparsers(required=True, metavar="command")

    run = commands.add_parser("run", help="run the targets now")
    _config_options(run)
    run.add_argument("--target", action="append", metavar="NAME", help="run only this target; may repeat")
    run.add_argument("--if-changed", action="store_true", help="skip a target with nothing new")
    run.set_defaults(command=_run)

    schedule = commands.add_parser("schedule", help="run every night, with --if-changed")
    _config_options(schedule)
    schedule.add_argument("--at", type=_time, default=DEFAULT_TIME, metavar="HH:MM", help="default 02:00")
    schedule.set_defaults(command=_schedule)

    unschedule = commands.add_parser("unschedule", help="stop the nightly run")
    unschedule.set_defaults(command=_unschedule)
    return parser


def _config_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, required=True, help="the TOML file of the targets")
    parser.add_argument("--state-dir", type=Path, help="where ledgers and the log are kept")


def _time(text: str) -> time:
    try:
        hours, minutes = text.split(":")
        if len(hours) != 2 or len(minutes) != 2:
            raise ValueError(text)
        return time(int(hours), int(minutes))
    except ValueError as error:
        raise argparse.ArgumentTypeError(f"{text!r} is not a time like 02:00") from error


@contextmanager
def _log_to(folder: Path) -> Iterator[logging.Logger]:
    """Log the details to a file in ``folder``; warnings also to the console."""
    folder.mkdir(parents=True, exist_ok=True)
    log = logging.getLogger("tychoscope.run")
    log.setLevel(logging.INFO)
    log.propagate = False
    file = RotatingFileHandler(folder / LOG_NAME, maxBytes=LOG_BYTES, backupCount=LOG_FILES, encoding="utf-8")
    file.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    handlers: list[logging.Handler] = [file]
    if sys.stderr is not None:
        console = logging.StreamHandler(sys.stderr)
        console.setLevel(logging.WARNING)
        console.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
        handlers.append(console)
    for handler in handlers:
        log.addHandler(handler)
    try:
        yield log
    finally:
        for handler in handlers:
            log.removeHandler(handler)
            handler.close()


def _say(line: str) -> None:
    # pythonw, which the nightly task uses, has no console at all.
    if sys.stdout is not None:
        print(line)


def _complain(line: str) -> None:
    if sys.stderr is not None:
        print(line, file=sys.stderr)
