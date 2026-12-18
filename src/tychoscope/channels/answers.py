"""How the team's text becomes answers, whatever brought the text.

The team answers in two ways, the same for people and for agents:

- **Received:** a finding id, such as ``TYC-NNNN`` with digits, written in a file of the
  branch or in a commit message.
- **Accepted:** a line in a file of the branch, in English for every
  project::

      tychoscope: accept TYC-NNNN until YYYY-MM-DD because <reason>

An acceptance line is only an acceptance: when it ends, the finding goes
back to open unless the team named the id somewhere else too. An
acceptance in a commit message does not count, since the owner could not
remove it, and the report says so. A line that only explains the marker,
naming no real id, is left alone. A marker in other letter case is
reported, not followed.

A day after the run is not trusted: a commit dated in the future would
otherwise answer every regression to come.

Everything here is pure, and the text is data: it is matched, cleaned and
cut, never followed.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date

from ..core.ledger import Acceptance, AnswerProblem, IgnoredAnswer, Signals, format_id

REASON_LIMIT = 200
CUT_MARK = "..."

# ASCII digits only, and at most nine: other digits are not ids, and a
# number thousands of digits long would stop the conversion to int.
FINDING_ID = re.compile(r"\bTYC-([0-9]{4,9})\b")
ACCEPT_MARKER = re.compile(r"tychoscope:\s*accept\b", re.IGNORECASE)
ACCEPTANCE = re.compile(
    r"tychoscope:\s*accept\s+TYC-(?P<number>[0-9]{4,9})\s+until\s+(?P<until>\S+)"
    r"(?:\s+because\b(?P<reason>.*))?\s*$"
)
DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")

# Unicode categories that never show as text: controls, format characters
# such as the ones that reverse the direction of text, private use and
# surrogates. A reason keeps none of them.
HIDDEN_CATEGORIES = frozenset({"Cc", "Cf", "Co", "Cs"})


@dataclass(frozen=True)
class WrittenLine:
    """One line of a file of the branch.

    ``written_on`` is the day the line was last written, or ``None`` when
    that is not known, as for a line older than the history at hand. Such
    a line can still accept, but it is not taken as received: it might
    predate the fix of a regression.
    """

    path: str
    number: int
    text: str
    written_on: date | None


@dataclass(frozen=True)
class CommitMessage:
    commit: str
    text: str
    written_on: date


@dataclass(frozen=True)
class _Found:
    finding_id: str
    acceptance: Acceptance
    place: str
    line: int


def read_answers(lines: Iterable[WrittenLine], messages: Iterable[CommitMessage], today: date) -> Signals:
    acknowledged: dict[str, date] = {}
    found: list[_Found] = []
    ignored: list[IgnoredAnswer] = []
    for line in lines:
        if ACCEPT_MARKER.search(line.text):
            outcome = _read_acceptance(line)
            if isinstance(outcome, _Found):
                found.append(outcome)
            elif outcome is not None:
                ignored.append(outcome)
        else:
            _note_ids(line.text, _trusted(line.written_on, today), acknowledged)
    for message in messages:
        for number, text in enumerate(message.text.split("\n"), start=1):
            if not ACCEPT_MARKER.search(text):
                _note_ids(text, _trusted(message.written_on, today), acknowledged)
            elif (finding_id := _first_id(text)) is not None:
                ignored.append(IgnoredAnswer(message.commit, number, finding_id, AnswerProblem.IN_COMMIT_MESSAGE))
    acceptances, duplicates = _one_per_finding(found)
    return Signals(
        acknowledged=acknowledged,
        acceptances=acceptances,
        ignored=tuple(sorted(ignored + duplicates, key=lambda answer: (answer.place, answer.line, answer.finding_id))),
    )


def as_data(text: str, limit: int = REASON_LIMIT) -> str:
    """Return ``text`` fit to show: visible characters, single spaces, cut to ``limit``."""
    visible = "".join(
        " " if character.isspace() else character
        for character in text
        if character.isspace() or unicodedata.category(character) not in HIDDEN_CATEGORIES
    )
    single = " ".join(visible.split())
    if len(single) <= limit:
        return single
    return single[: limit - len(CUT_MARK)].rstrip() + CUT_MARK


def _trusted(day: date | None, today: date) -> date | None:
    return None if day is None or day > today else day


def _note_ids(text: str, written_on: date | None, acknowledged: dict[str, date]) -> None:
    if written_on is None:
        return
    for match in FINDING_ID.finditer(text):
        finding_id = format_id(int(match[1]))
        known = acknowledged.get(finding_id)
        acknowledged[finding_id] = written_on if known is None else max(known, written_on)


def _first_id(text: str) -> str | None:
    match = FINDING_ID.search(text)
    return None if match is None else format_id(int(match[1]))


def _read_acceptance(line: WrittenLine) -> _Found | IgnoredAnswer | None:
    """Read a line that holds the marker: an acceptance, the reason it is ignored, or nothing."""
    match = ACCEPTANCE.search(line.text)
    if match is None:
        finding_id = _first_id(line.text)
        if finding_id is None:
            return None
        return IgnoredAnswer(line.path, line.number, finding_id, AnswerProblem.BAD_FORMAT)
    finding_id = format_id(int(match["number"]))
    until = _day(match["until"])
    reason = as_data(match["reason"] or "")
    if until is None:
        return IgnoredAnswer(line.path, line.number, finding_id, AnswerProblem.BAD_DATE)
    if not reason:
        return IgnoredAnswer(line.path, line.number, finding_id, AnswerProblem.NO_REASON)
    return _Found(finding_id, Acceptance(until=until, reason=reason), line.path, line.number)


def _day(text: str) -> date | None:
    if not DAY.fullmatch(text):
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _one_per_finding(found: list[_Found]) -> tuple[dict[str, Acceptance], list[IgnoredAnswer]]:
    """Keep the acceptance that ends first for each finding; the others are duplicates."""
    kept: dict[str, Acceptance] = {}
    duplicates = []
    for item in sorted(found, key=lambda item: (item.acceptance.until, item.place, item.line)):
        if item.finding_id in kept:
            duplicates.append(IgnoredAnswer(item.place, item.line, item.finding_id, AnswerProblem.DUPLICATE))
        else:
            kept[item.finding_id] = item.acceptance
    return kept, duplicates
