"""The git channel, the one that comes with Tychoscope.

Answers side: the team answers in its own branch, which the working copy
holds. The channel reads the lines of tracked text files that name a
finding id, dated by the commit that last wrote each line, and the commit
messages of the history at hand. ``answers`` turns them into signals.

Lines that the copy cannot date can still accept but are not taken as
received. That covers lines older than the history of the copy, lines of
a file blame cannot read, and, rarely, lines from the first commit of a
repository whose whole history fits in the copy.

Publishing side: see ``publication``.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from datetime import date, datetime, timedelta, timezone

from ..addons import AddonContext
from ..core.ledger import Signals
from ..git import Git, GitError
from .answers import CommitMessage, WrittenLine, read_answers
from .publication import publish

# What git grep looks for; the answers module decides what counts.
ID_SEARCH = "TYC-[0-9]{4}"

BLAME_HEADER = re.compile(r"[0-9a-f]{40,64} \d+ (?P<line>\d+)")
TIME_ZONE = re.compile(r"(?P<sign>[+-])(?P<hours>\d{2})(?P<minutes>\d{2})")


class GitChannel:
    tychoscope_api = 1

    def answers(self, context: AddonContext) -> Signals:
        # Only local reads: the user's settings, such as colours or commits
        # for blame to skip, must not change or break them.
        git = Git.find().without_user_settings()
        root = str(context.root)
        return read_answers(_lines_with_ids(git, root), _commit_messages(git, root), context.today)

    def publish(self, context: AddonContext, files: Mapping[str, str]) -> None:
        """Publish the files where only the team can read them; see ``publication``."""
        publish(context, files)


def _commit_messages(git: Git, root: str) -> list[CommitMessage]:
    output = git.run(
        "-C", root, "log", "-z", "--encoding=UTF-8", "--format=%H%n%cs%n%B"
    )
    messages = []
    for record in output.split("\0"):
        commit, _, rest = record.strip("\n").partition("\n")
        day, _, text = rest.partition("\n")
        if commit:
            messages.append(CommitMessage(commit=commit, text=text, written_on=date.fromisoformat(day)))
    return messages


def _lines_with_ids(git: Git, root: str) -> list[WrittenLine]:
    output = git.run(
        "-C", root, "grep", "-I", "-n", "-z", "-E", "-e", ID_SEARCH,
        accept=(0, 1),  # 1: nothing found
    )
    matches = list(_grep_matches(output))
    dates = {path: _line_dates(git, root, path) for path in sorted({path for path, _, _ in matches})}
    return [
        WrittenLine(path=path, number=number, text=text, written_on=dates[path].get(number))
        for path, number, text in matches
    ]


def _grep_matches(output: str) -> Iterator[tuple[str, int, str]]:
    """Read ``path NUL line NUL text`` records, one per line of output.

    The path is read up to its NUL, so a newline in a file name cannot
    split a record.
    """
    position = 0
    while position < len(output):
        path_end = output.index("\0", position)
        number_end = output.index("\0", path_end + 1)
        line_end = output.find("\n", number_end + 1)
        if line_end == -1:
            line_end = len(output)
        yield output[position:path_end], int(output[path_end + 1 : number_end]), output[number_end + 1 : line_end]
        position = line_end + 1


def _line_dates(git: Git, root: str, path: str) -> dict[int, date]:
    """Map each line of ``path`` to the day it was last written.

    A line blamed on a boundary commit was written there or earlier, out
    of the history at hand, so its day is unknown and it is left out. A
    file blame cannot read, such as one whose name is not valid UTF-8,
    loses its days and nothing else.
    """
    try:
        output = git.run("-C", root, "blame", "--line-porcelain", "--encoding=UTF-8", "--", path)
    except GitError:
        return {}
    dates: dict[int, date] = {}
    line, fields = 0, {}
    for text in output.split("\n"):
        header = BLAME_HEADER.match(text)
        if header:
            line, fields = int(header["line"]), {}
        elif text.startswith("\t"):
            if "boundary" not in fields:
                dates[line] = _day(int(fields["committer-time"]), fields["committer-tz"])
        else:
            key, _, value = text.partition(" ")
            fields[key] = value
    return dates


def _day(seconds: int, zone: str) -> date:
    offset = TIME_ZONE.fullmatch(zone)
    if offset is None:
        return datetime.fromtimestamp(seconds, timezone.utc).date()
    delta = timedelta(hours=int(offset["hours"]), minutes=int(offset["minutes"]))
    return datetime.fromtimestamp(seconds, timezone(-delta if offset["sign"] == "-" else delta)).date()
