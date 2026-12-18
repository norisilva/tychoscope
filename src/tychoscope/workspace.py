"""The working copy: a temporary clone of a target, removed at the end.

The clone holds the configured branch only, with the history of the last
``HISTORY_DAYS`` days and the commit right before them, so every commit of
the window has its parent and what it changed can be told. That is enough
to read the team's answers and which files change often. A branch with no
commit in that window gives its last commit. The target itself is only
read, never written.

Known limit: a process git started, such as ssh, may outlive a timed-out
git and keep files of the copy open; the removal then fails with a clear
message.
"""

from __future__ import annotations

import os
import shutil
import stat
import sys
import tempfile
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

from .config import GitUrl, LocalFolder, Source
from .git import Git, GitError

HISTORY_DAYS = 30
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
    if isinstance(source, LocalFolder) and not source.path.is_dir():
        raise WorkspaceError(f"the source folder was not found: {source.path}")
    try:
        git = Git.find().for_remote()
    except GitError as error:
        raise WorkspaceError(str(error)) from error
    with temporary_folder(temp_root) as folder:
        root = folder / "copy"
        head = _clone(git, source, branch, _window_start(today), root)
        yield WorkingCopy(root=root, head=head)


@contextmanager
def temporary_folder(temp_root: Path | None = None) -> Iterator[Path]:
    """A new empty folder, removed when the block ends, also with an error.

    If it cannot be removed, the error that ended the block is kept and
    carries a note; with no such error, a ``WorkspaceError`` says so.
    """
    folder = Path(tempfile.mkdtemp(prefix="tychoscope-", dir=temp_root))
    try:
        yield folder
    except BaseException as error:
        try:
            _remove(folder)
        except WorkspaceError as cleanup:
            error.add_note(str(cleanup))
        raise
    else:
        _remove(folder)


def remote_head(source: Source, branch: str) -> str | None:
    """The last commit of ``branch`` at ``source``, asked without cloning.

    ``None`` if the branch does not exist.
    """
    try:
        git = Git.find().for_remote()
        output = git.run("ls-remote", "--heads", source_location(source), f"refs/heads/{branch}")
    except GitError as error:
        raise WorkspaceError(f"could not ask {source} for the branch {branch}: {error}") from error
    for line in output.splitlines():
        commit, _, ref = line.partition("\t")
        if ref == f"refs/heads/{branch}":
            return commit
    return None


def file_churn(root: Path, today: date) -> dict[str, int]:
    """How many commits of the window changed each file of the working copy.

    The commit right before the window is left out: in the copy it has no
    parent, so it would seem to change every file.
    """
    since = _window_start(today).strftime("%Y-%m-%d %H:%M:%S +0000")
    try:
        git = Git.find().without_user_settings()
        output = git.run("-C", str(root), "log", "-z", "--format=", "--name-only", f"--since={since}")
    except GitError as error:
        raise WorkspaceError(f"could not read which files change often: {error}") from error
    names = (name.strip("\n") for name in output.split("\0"))
    return dict(Counter(name for name in names if name))


def source_location(source: Source) -> str:
    """The source as git takes it: a URL, or the path of a folder."""
    return source.url if isinstance(source, GitUrl) else str(source.path)


def _window_start(today: date) -> datetime:
    return datetime.combine(today - timedelta(days=HISTORY_DAYS), datetime.min.time(), UTC)


def _clone(git: Git, source: Source, branch: str, since: datetime, root: Path) -> str:
    """Clone the last commit, then deepen to ``since`` if it is in the window.

    Asking for the window at once fails on a branch with no commit in it,
    and the reason cannot be told from a network error without reading
    git's messages. Starting from the last commit needs no guessing.

    Returns the commit the copy is at.
    """
    try:
        git.run(*_clone_args(source, branch, root))
        last_commit = int(git.run("-C", str(root), "log", "-1", "--format=%ct").strip())
        if last_commit >= since.timestamp():
            stamp = since.strftime("%Y-%m-%d %H:%M:%S +0000")
            fetch = ("-C", str(root), "fetch", "--quiet", "--no-tags")
            git.run(*fetch, f"--shallow-since={stamp}", "origin")
            git.run(*fetch, "--deepen=1", "origin")
        return git.run("-C", str(root), "rev-parse", "HEAD").strip()
    except GitError as error:
        raise WorkspaceError(f"could not copy {source} at branch {branch}: {error}") from error


def _clone_args(source: Source, branch: str, root: Path) -> list[str]:
    # A local folder is cloned through git's transport, as a URL would be:
    # without it git hard-links files and ignores the history limit.
    local = ["--no-local"] if isinstance(source, LocalFolder) else []
    location = source_location(source)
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
