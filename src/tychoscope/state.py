"""What Tychoscope keeps between runs: one folder per target.

Each folder holds the ledger the next run starts from, ``ledger.json``,
and what the last run saw, ``state.json``. Both files are written whole
and then moved into place, so a run that stops halfway leaves the old
files; ``state.json`` goes first, so a stop between the two looks like an
unfinished run, which the next night runs again. A damaged file is
refused and left as it is, for a person to look at: it is never
overwritten by a fresh start.

A run holds its target with a lock file: two runs at once would start
from the same ledger and hand out the same ids. A lock older than any run
can last was left by a run that died, and is taken over.
"""

from __future__ import annotations

import json
import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

from .config import NAME_PATTERN
from .core.document import InvalidDocument, ledger_from_document, ledger_to_document
from .core.freshness import LastRun
from .core.ledger import Ledger

LEDGER_NAME = "ledger.json"
STATE_NAME = "state.json"
STATE_SCHEMA = 1
LOCK_NAME = "run.lock"
# Longer than the nightly task may run, which stops it after four hours.
STALE_LOCK_SECONDS = 5 * 60 * 60
TEXT_FIELDS = ("head", "fingerprint", "version")


class StateError(Exception):
    """The kept state cannot be read or written; the message says which file."""


class TargetBusy(StateError):
    """Another run holds the target."""


@dataclass(frozen=True)
class TargetState:
    ledger: Ledger
    last: LastRun | None


class StateStore:
    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def load(self, target: str) -> TargetState:
        folder = self._folder(target)
        ledger_document = _read(folder / LEDGER_NAME)
        state_document = _read(folder / STATE_NAME)
        ledger = Ledger.empty() if ledger_document is None else _ledger(ledger_document, folder / LEDGER_NAME)
        last = None if state_document is None else _last_run(state_document, folder / STATE_NAME)
        return TargetState(ledger=ledger, last=last)

    def save(self, target: str, state: TargetState) -> None:
        folder = self._folder(target)
        if state.last is not None:
            _write(folder / STATE_NAME, _last_run_document(state.last))
        _write(folder / LEDGER_NAME, ledger_to_document(state.ledger))

    @contextmanager
    def lock(self, target: str) -> Iterator[None]:
        """Hold ``target`` for one run; ``TargetBusy`` if a run holds it."""
        path = self._folder(target) / LOCK_NAME
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            _take_over_if_stale(path)
            handle = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as error:
            raise TargetBusy(f"another run holds {target}; if none is running, remove {path}") from error
        except OSError as error:
            raise StateError(f"cannot lock {path}: {error.strerror or error}") from error
        with os.fdopen(handle, "w", encoding="utf-8") as file:
            file.write(f"process {os.getpid()}\n")
        try:
            yield
        finally:
            path.unlink(missing_ok=True)

    def _folder(self, target: str) -> Path:
        if not NAME_PATTERN.fullmatch(target):
            raise StateError(f"{target!r} is not a target name")
        return self.folder / target


def _take_over_if_stale(path: Path) -> None:
    """Move a lock left by a dead run aside, so a new one can be made.

    Known limit: two runs that start within the same instant, both finding
    the same lock stale, may both go ahead. It needs a run that died more
    than five hours before, so it is left as it is.
    """
    try:
        age = time.time() - path.stat().st_mtime
    except FileNotFoundError:
        return
    if age > STALE_LOCK_SECONDS:
        try:
            path.replace(path.with_name(f"{path.name}.stale-{os.getpid()}"))
        except FileNotFoundError:
            return
        path.with_name(f"{path.name}.stale-{os.getpid()}").unlink(missing_ok=True)


def _read(path: Path) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as error:
        raise StateError(f"cannot read {path}: {error.strerror}") from error
    try:
        return json.loads(text)
    except ValueError as error:
        raise StateError(f"{path} is not valid JSON: {error}") from error


def _write(path: Path, document: dict[str, Any]) -> None:
    text = json.dumps(document, indent=2, ensure_ascii=False) + "\n"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handle, temporary = tempfile.mkstemp(prefix=path.name, suffix=".tmp", dir=path.parent)
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as file:
                file.write(text)
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise
    except OSError as error:
        raise StateError(f"cannot save {path}: {error.strerror or error}") from error


def _ledger(document: Any, path: Path) -> Ledger:
    try:
        return ledger_from_document(document)
    except InvalidDocument as error:
        raise StateError(f"{path}: {error}") from error


def _last_run_document(last: LastRun) -> dict[str, Any]:
    return {
        "schema": STATE_SCHEMA,
        "head": last.head,
        "fingerprint": last.fingerprint,
        "version": last.version,
        "day": last.day.isoformat(),
        "complete": last.complete,
    }


def _last_run(document: Any, path: Path) -> LastRun:
    if not isinstance(document, dict) or document.get("schema") != STATE_SCHEMA:
        raise StateError(f"{path}: schema {STATE_SCHEMA} expected")
    try:
        texts = {name: document[name] for name in TEXT_FIELDS}
        day, complete = date.fromisoformat(document["day"]), document["complete"]
    except (KeyError, TypeError, ValueError) as error:
        raise StateError(f"{path} is damaged: {error!r}") from error
    if not all(isinstance(value, str) for value in texts.values()) or type(complete) is not bool:
        raise StateError(f"{path} is damaged: wrong types")
    return LastRun(day=day, complete=complete, **texts)
