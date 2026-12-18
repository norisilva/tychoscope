"""The working copy: a temporary clone of a target, removed at the end.

The clone holds the configured branch only, with the history of the last
``HISTORY_DAYS`` days, enough to read the team's answers and which files
change often. A branch with no commit in that window gives its last
commit. The target itself is only read, never written.

Git runs without a shell, without prompts and with a time limit, so a
nightly run never waits for someone at the keyboard.

Known limit: the time limit stops git itself. A process git started, such
as ssh, may outlive it and keep files of the copy open; the removal then
fails with a clear message. Stopping the whole process tree belongs to the
platform adapters.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tempfile
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import BinaryIO

from .config import GitUrl, LocalFolder, Source

HISTORY_DAYS = 30
GIT_TIMEOUT_SECONDS = 900

# Settings for every git call: no transport helpers that run commands, and
# long paths on Windows.
GIT_SETTINGS = ("-c", "protocol.ext.allow=never", "-c", "core.longpaths=true")

# The environment adds these: never ask for a password at the terminal or
# in a window, and never download large files the checks do not read.
GIT_ENVIRONMENT = {
    "GIT_TERMINAL_PROMPT": "0",
    "GCM_INTERACTIVE": "never",
    "GIT_LFS_SKIP_SMUDGE": "1",
}

# ssh asks at the console, not through git, about unknown hosts and key
# passphrases. Unless the user chose an ssh command, it runs in batch mode
# and fails instead of waiting.
BATCH_SSH_COMMAND = "ssh -o BatchMode=yes"

# Removal functions that may be retried once the file is made writable.
REMOVALS = (os.unlink, os.remove, os.rmdir)


class WorkspaceError(Exception):
    """The working copy could not be made or removed; the message says why."""


@dataclass(frozen=True)
class WorkingCopy:
    root: Path
    head: str


@contextmanager
def working_copy(
    source: Source,
    branch: str,
    today: date,
    *,
    temp_root: Path | None = None,
) -> Iterator[WorkingCopy]:
    """Clone ``branch`` of ``source`` into a temporary folder for one run.

    The folder is removed when the block ends, also when it ends with an
    error, and also when the clone fails. If it cannot be removed, the
    error that ended the block is kept and carries a note; with no such
    error, a ``WorkspaceError`` says so.
    """
    git = shutil.which("git")
    if git is None:
        raise WorkspaceError("git was not found; install git and put it on the PATH")
    if isinstance(source, LocalFolder) and not source.path.is_dir():
        raise WorkspaceError(f"the source folder was not found: {source.path}")
    environment = _environment(git)
    folder = Path(tempfile.mkdtemp(prefix="tychoscope-", dir=temp_root))
    try:
        root = folder / "copy"
        since = datetime.combine(today - timedelta(days=HISTORY_DAYS), datetime.min.time(), UTC)
        _clone(git, environment, source, branch, since, root)
        head = _git(git, environment, "-C", str(root), "rev-parse", "HEAD").strip()
        yield WorkingCopy(root=root, head=head)
    except BaseException as error:
        try:
            _remove(folder)
        except WorkspaceError as cleanup:
            error.add_note(str(cleanup))
        raise
    else:
        _remove(folder)


def _clone(git: str, environment: Mapping[str, str], source: Source, branch: str, since: datetime, root: Path) -> None:
    """Clone the last commit, then deepen to ``since`` if it is in the window.

    Asking for the window at once fails on a branch with no commit in it,
    and the reason cannot be told from a network error without reading
    git's messages. Starting from the last commit needs no guessing.
    """
    try:
        _git(git, environment, *_clone_args(source, branch, root))
        last_commit = int(_git(git, environment, "-C", str(root), "log", "-1", "--format=%ct").strip())
        if last_commit >= since.timestamp():
            stamp = since.strftime("%Y-%m-%d %H:%M:%S +0000")
            _git(git, environment, "-C", str(root), "fetch", "--quiet", "--no-tags", f"--shallow-since={stamp}", "origin")
    except WorkspaceError as error:
        raise WorkspaceError(f"could not copy {source} at branch {branch}: {error}") from error


def _clone_args(source: Source, branch: str, root: Path) -> list[str]:
    # A local folder is cloned through git's transport, as a URL would be:
    # without it git hard-links files and ignores the history limit.
    local = ["--no-local"] if isinstance(source, LocalFolder) else []
    location = source.url if isinstance(source, GitUrl) else str(source.path)
    return [
        "clone",
        "--quiet",
        "--single-branch",
        "--no-tags",
        f"--branch={branch}",
        "--depth=1",
        *local,
        "--",
        location,
        str(root),
    ]


def _environment(git: str) -> dict[str, str]:
    environment = {**os.environ, **GIT_ENVIRONMENT}
    chosen = "GIT_SSH" in os.environ or "GIT_SSH_COMMAND" in os.environ
    if not chosen and not _user_setting(git, environment, "core.sshCommand"):
        environment["GIT_SSH_COMMAND"] = BATCH_SSH_COMMAND
    return environment


def _user_setting(git: str, environment: Mapping[str, str], name: str) -> str:
    """Read a setting of the user or the machine, never of a repository.

    Tychoscope may start inside some repository, whose settings must not
    change how targets are cloned.
    """
    for scope in ("--global", "--system"):
        try:
            value = _git(git, environment, "config", scope, "--get", name).strip()
        except WorkspaceError:
            continue  # git config ends with an error when the setting is absent
        if value:
            return value
    return ""


def _git(git: str, environment: Mapping[str, str], *args: str) -> str:
    """Run git and return what it printed.

    Its output goes to temporary files, not pipes: a process git started,
    such as ssh, could hold a pipe open and keep a timed-out run waiting.
    """
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
        try:
            result = subprocess.run(
                [git, *GIT_SETTINGS, *args],
                env=dict(environment),
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=errors,
                timeout=GIT_TIMEOUT_SECONDS,
                shell=False,
            )
        except subprocess.TimeoutExpired as error:
            raise WorkspaceError(f"git took more than {GIT_TIMEOUT_SECONDS} seconds and was stopped") from error
        except OSError as error:
            raise WorkspaceError(f"git could not be started: {error}") from error
        if result.returncode != 0:
            raise WorkspaceError(_read(errors).strip() or f"git ended with code {result.returncode}")
        return _read(output)


def _read(file: BinaryIO) -> str:
    file.seek(0)
    return file.read().decode("utf-8", errors="replace")


def _remove(folder: Path) -> None:
    """Remove ``folder`` and everything in it, read-only files included.

    Git marks its object files read-only, which stops a plain removal on
    Windows.
    """
    if not folder.exists():
        return
    try:
        if sys.version_info >= (3, 12):
            shutil.rmtree(folder, onexc=_make_writable_and_retry)
        else:
            shutil.rmtree(folder, onerror=_make_writable_and_retry)
    except OSError as error:
        raise WorkspaceError(f"the working copy {folder} could not be removed: {error}") from error


def _make_writable_and_retry(function: Callable[[str], object], path: str, error: object) -> None:
    """Retry a failed removal once the file is writable; re-raise the rest.

    ``error`` is the exception itself, or on Python 3.11 an ``exc_info``
    tuple.
    """
    failure = error if isinstance(error, BaseException) else error[1]
    if function not in REMOVALS:
        raise failure
    os.chmod(path, stat.S_IWRITE)
    function(path)
