"""The add-on contracts, and how add-ons are found.

There are two kinds of add-on:

- A **check** reads the working copy of a target and returns findings.
- A **channel** takes the report to the team and brings back the team's
  answers, received and accepted, as signals. It never brings commands.

An add-on is a class, or any callable with no arguments, registered under
an entry point in the group ``tychoscope.checks`` or ``tychoscope.channels``
of its package. The built-in add-ons are registered the same way, so a
third-party add-on is a peer, never a second-class citizen:

    [project.entry-points."tychoscope.checks"]
    my-check = "my_package.checks:MyCheck"

Each add-on states the version of this contract it was written for in a
``tychoscope_api`` class attribute.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from importlib.metadata import EntryPoint, entry_points
from pathlib import Path
from typing import Any, Protocol

from .config import Target
from .core.findings import Finding
from .core.ledger import Signals

ADDON_API = 1
CHECK_GROUP = "tychoscope.checks"
CHANNEL_GROUP = "tychoscope.channels"


class AddonError(Exception):
    """An add-on cannot be found or loaded, and the message says why."""


class PublishError(Exception):
    """A channel could not deliver the report. The run goes on without it,
    and the message is shown on the console, as plain text: it should not
    quote the target."""


@dataclass(frozen=True)
class AddonContext:
    """What an add-on receives for one run.

    ``root`` is the working copy, for reading only, at commit ``head``.
    ``today`` is the date of the run: an add-on never reads the clock, so a
    run can be repeated. ``settings`` is this add-on's table in the target
    configuration, read-only.
    """

    target: Target
    root: Path
    head: str
    today: date
    settings: Mapping[str, Any]

    @classmethod
    def for_addon(cls, target: Target, addon: str, *, root: Path, head: str, today: date) -> AddonContext:
        return cls(target=target, root=root, head=head, today=today, settings=target.settings_for(addon))


class Check(Protocol):
    tychoscope_api: int

    def run(self, context: AddonContext) -> Iterable[Finding]:
        """Return what this check observed in the working copy."""
        ...


class Channel(Protocol):
    tychoscope_api: int

    def answers(self, context: AddonContext) -> Signals:
        """Return what the team answered, received and accepted."""
        ...

    def publish(self, context: AddonContext, files: Mapping[str, str]) -> None:
        """Deliver the report files, given by name, to the team.

        Never write to the working copy: it stays read-only. A channel that
        writes to git keeps its destination in its own settings and works
        in a clone of its own. Never replace a published ledger with one
        that does not continue it (``core.ledger.continues``). Raise
        ``PublishError`` for a delivery that failed or was refused.
        """
        ...


def available_checks(found: Sequence[EntryPoint] | None = None) -> tuple[str, ...]:
    return _names(_entries(CHECK_GROUP, found))


def available_channels(found: Sequence[EntryPoint] | None = None) -> tuple[str, ...]:
    return _names(_entries(CHANNEL_GROUP, found))


def load_check(name: str, found: Sequence[EntryPoint] | None = None) -> Check:
    return _load(CHECK_GROUP, name, ("run",), found)


def load_channel(name: str, found: Sequence[EntryPoint] | None = None) -> Channel:
    return _load(CHANNEL_GROUP, name, ("answers", "publish"), found)


def _entries(group: str, found: Sequence[EntryPoint] | None) -> list[EntryPoint]:
    """Return the entry points of ``group``: given ones, or the installed ones."""
    if found is None:
        found = list(entry_points(group=group))
    return [entry for entry in found if entry.group == group]


def _names(entries: Iterable[EntryPoint]) -> tuple[str, ...]:
    return tuple(sorted({entry.name for entry in entries}))


def _load(group: str, name: str, methods: tuple[str, ...], found: Sequence[EntryPoint] | None) -> Any:
    entries = _entries(group, found)
    entry = _single(group, name, entries)
    label = f"add-on {name!r} ({entry.value})"
    try:
        factory = entry.load()
    except Exception as error:
        raise AddonError(f"{label} could not be imported: {error}") from error
    if not callable(factory):
        raise AddonError(f"{label} is not callable; register a class or a function with no arguments")
    try:
        addon = factory()
    except Exception as error:
        raise AddonError(f"{label} failed to start: {error}") from error
    _check_contract(addon, label, methods)
    return addon


def _single(group: str, name: str, entries: list[EntryPoint]) -> EntryPoint:
    matches = [entry for entry in entries if entry.name == name]
    if not matches:
        installed = ", ".join(_names(entries)) or "none"
        raise AddonError(f"no add-on named {name!r} in {group}; installed: {installed}")
    if len(matches) > 1:
        values = ", ".join(sorted(entry.value for entry in matches))
        raise AddonError(f"add-on {name!r} is registered more than once in {group}: {values}; uninstall one")
    return matches[0]


def _check_contract(addon: object, label: str, methods: tuple[str, ...]) -> None:
    version = getattr(addon, "tychoscope_api", None)
    if type(version) is not int:
        raise AddonError(f"{label} must declare tychoscope_api = {ADDON_API}")
    if version != ADDON_API:
        raise AddonError(f"{label} was written for contract version {version}; this Tychoscope speaks {ADDON_API}")
    missing = [method for method in methods if not callable(getattr(addon, method, None))]
    if missing:
        raise AddonError(f"{label} lacks the methods {missing}")
