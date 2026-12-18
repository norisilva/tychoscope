"""Publishing the report with git, where only the team can read it.

By default the files go to an orphan branch, ``tychoscope``, of the target
itself. The settings of the channel can name another branch, or another
repository, such as the private repository of targets; there each target
gets a folder of its own:

    [targets.my-app.settings.git]
    repository = "https://github.com/me/tychoscope-targets.git"
    branch = "tychoscope"

Before anything is written, the destination must be shown to need signing
in (RNF6). Publishing works in a clone of its own, never in the working
copy, with git's hooks and signing turned off, so nothing waits for a
person or runs the user's scripts. Commits come from "Tychoscope", never
from the user's address, set in the environment, where it wins over any
setting. The team's working branch is never written: the target's own
branch is refused, and so is any existing branch whose last commit was
not made by Tychoscope.

Two machines publishing to one repository at once may race: the second
push is then refused, never forced, and that report waits for the next
run.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from ..addon_settings import AddonSettingsError, refuse_unknown
from ..addons import AddonContext, PublishError
from ..config import ConfigError, LocalFolder, Source, parse_branch, parse_source
from ..core.document import InvalidDocument, ledger_from_document
from ..core.ledger import continues
from ..git import Git, GitError
from ..report import LEDGER_FILE
from ..workspace import WorkspaceError, source_location, temporary_folder
from .visibility import Visibility, visibility

DEFAULT_BRANCH = "tychoscope"
SETTINGS_KEYS = frozenset({"repository", "branch"})
FILE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
COMMIT_LENGTH = 12
EMAIL = "tychoscope@localhost"
IDENTITY = {
    "GIT_AUTHOR_NAME": "Tychoscope",
    "GIT_AUTHOR_EMAIL": EMAIL,
    "GIT_COMMITTER_NAME": "Tychoscope",
    "GIT_COMMITTER_EMAIL": EMAIL,
}


class GitChannelSettingsError(AddonSettingsError, PublishError):
    """The settings of the git channel cannot be used, so nothing is published."""


class PublishRefused(PublishError):
    """The destination might be readable without signing in."""


@dataclass(frozen=True)
class Destination:
    source: Source
    branch: str
    folder: str  # empty when the report goes to the target itself


def publish(context: AddonContext, files: Mapping[str, str]) -> None:
    destination = read_destination(context)
    _check_names(files)
    seen = visibility(destination.source)
    if seen is not Visibility.PRIVATE:
        reason = "opens without signing in" if seen is Visibility.PUBLIC else "could not be shown to need signing in"
        raise PublishRefused(
            f"{destination.source} {reason}; a security report is published only where reading needs "
            "signing in. Use a private repository, such as the private repository of targets."
        )
    try:
        git = Git.find().for_remote().with_environment(IDENTITY)
        with temporary_folder() as folder:
            _commit_and_push(git, destination, folder, context, files)
    except (GitError, WorkspaceError) as error:
        where = f"{destination.source}, branch {destination.branch}"
        raise PublishError(f"could not publish to {where}: {error}") from error


def read_destination(context: AddonContext) -> Destination:
    settings, where = context.settings, "settings.git"
    refuse_unknown(settings, SETTINGS_KEYS, where, GitChannelSettingsError)
    try:
        branch = parse_branch(settings.get("branch", DEFAULT_BRANCH), f"{where}.branch")
        if "repository" not in settings:
            if branch == context.target.branch:
                raise GitChannelSettingsError(
                    f"{where}.branch: {branch} is the branch the team works on; the report needs a branch of its own"
                )
            return Destination(context.target.source, branch, "")
        repository = settings["repository"]
        source = parse_source(repository, Path.cwd(), f"{where}.repository")
    except ConfigError as error:
        raise GitChannelSettingsError(str(error)) from error
    if isinstance(source, LocalFolder) and not Path(repository).expanduser().is_absolute():
        raise GitChannelSettingsError(f"{where}.repository: use a URL or an absolute folder")
    return Destination(source, branch, context.target.name)


def _check_names(files: Mapping[str, str]) -> None:
    for name in files:
        if not FILE_NAME.fullmatch(name):
            raise PublishError(f"{name!r} is not a plain file name; reports are files without folders")


def _commit_and_push(
    git: Git,
    destination: Destination,
    folder: Path,
    context: AddonContext,
    files: Mapping[str, str],
) -> None:
    hooks = folder / "no-hooks"
    hooks.mkdir()
    repo = folder / "publish"
    settings = (
        "-c", f"core.hooksPath={hooks}",
        "-c", "commit.gpgSign=false",
        "-c", "push.gpgSign=false",
        "-c", "core.fsmonitor=false",
    )

    def run(*args: str) -> str:
        return git.run(*settings, *args)

    location, branch = source_location(destination.source), destination.branch
    if run("ls-remote", "--heads", location, f"refs/heads/{branch}").strip():
        local = ["--no-local"] if isinstance(destination.source, LocalFolder) else []
        run("clone", "--quiet", "--depth=1", "--single-branch", "--no-tags", "--origin=origin",
            f"--branch={branch}", *local, "--", location, str(repo))
        # Guards against a mistake, not against a person: anyone can write this address.
        if run("-C", str(repo), "log", "-1", "--format=%ae").strip() != EMAIL:
            raise PublishRefused(f"the branch {branch} exists and was not made by Tychoscope; choose another branch")
    else:
        run("init", "--quiet", f"--initial-branch={branch}", str(repo))
        run("-C", str(repo), "remote", "add", "origin", location)
    base = repo / destination.folder if destination.folder else repo
    _check_continuity(base / LEDGER_FILE, files)
    base.mkdir(parents=True, exist_ok=True)
    for name, text in files.items():
        (base / name).write_bytes(text.encode("utf-8"))
    paths = [f"{destination.folder}/{name}" if destination.folder else name for name in sorted(files)]
    run("-C", str(repo), "add", "--", *paths)
    if not run("-C", str(repo), "status", "--porcelain", "--", *paths).strip():
        return
    day, commit = context.today.isoformat(), context.head[:COMMIT_LENGTH]
    message = f"Tychoscope report for {context.target.name}, {day}, at {commit}"
    run("-C", str(repo), "commit", "--quiet", "-m", message)
    run("-C", str(repo), "push", "--quiet", "origin", f"HEAD:refs/heads/{branch}")


def _check_continuity(published: Path, files: Mapping[str, str]) -> None:
    """Refuse a ledger that would reuse the ids of the published one.

    That happens when the state kept on the machine was lost and a run
    started afresh: the team's answers would then point at other findings.
    """
    if LEDGER_FILE not in files or not published.is_file():
        return
    try:
        before = ledger_from_document(json.loads(published.read_text(encoding="utf-8")))
    except (ValueError, InvalidDocument) as error:
        raise PublishRefused(f"the published {LEDGER_FILE} cannot be read, so it is not replaced: {error}") from error
    if not continues(before, ledger_from_document(json.loads(files[LEDGER_FILE]))):
        raise PublishRefused(
            f"this {LEDGER_FILE} does not continue the published one, so ids or history would be lost; the ledger kept on "
            f"this machine was probably lost: put the published {LEDGER_FILE} back in the state folder"
        )
