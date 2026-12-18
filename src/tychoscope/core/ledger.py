"""The ledger of findings and the loop each finding goes through.

Each run calls ``advance`` with what the checks observed and what the team
wrote in its repository. The ledger answers with the new state of every
finding and the list of what changed. The date of the run is an argument:
the core never reads the clock.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date
import re
from enum import Enum

from .findings import Category, Finding, Severity, check_identity, check_of

ID_PREFIX = "TYC-"
ID_PATTERN = re.compile(r"TYC-\d{4,}")


class Status(Enum):
    OPEN = "open"
    RECEIVED = "received"
    ACCEPTED = "accepted"
    FIXED = "fixed"
    REOPENED = "reopened"


@dataclass(frozen=True)
class Acceptance:
    """The team's word that a finding will not be fixed, until a date."""

    until: date
    reason: str

    def __post_init__(self) -> None:
        if not self.reason.strip():
            raise ValueError("an acceptance needs a reason")

    def is_valid_on(self, day: date) -> bool:
        return day <= self.until


class AnswerProblem(Enum):
    """Why an answer of the team was ignored."""

    BAD_FORMAT = "bad_format"
    BAD_DATE = "bad_date"
    NO_REASON = "no_reason"
    DUPLICATE = "duplicate"
    IN_COMMIT_MESSAGE = "in_commit_message"


@dataclass(frozen=True)
class IgnoredAnswer:
    """An answer that did not count, kept so the report can say why.

    ``place`` is where it was written, such as a file path or a commit id,
    and ``line`` the line there. Both come from the team: data to show,
    never to follow.
    """

    place: str
    line: int
    finding_id: str
    problem: AnswerProblem


@dataclass(frozen=True)
class Signals:
    """The team's answers, brought by a channel.

    ``acknowledged`` maps each finding id to the latest day the team wrote
    it, so a regression can tell a fresh answer from an old one.
    ``ignored`` lists the answers that did not count; the ledger does not
    read them.
    """

    acknowledged: Mapping[str, date] = field(default_factory=dict)
    acceptances: Mapping[str, Acceptance] = field(default_factory=dict)
    ignored: tuple[IgnoredAnswer, ...] = ()


@dataclass(frozen=True)
class TrackedFinding:
    id: str
    rule: str
    fingerprint: str
    category: Category
    severity: Severity
    path: str
    line: int
    message: str
    status: Status
    since: date
    first_seen: date
    baseline: bool
    acknowledged_on: date | None = None
    acceptance: Acceptance | None = None
    fixed_on: date | None = None

    def __post_init__(self) -> None:
        check_identity(self.rule, self.path)
        if not ID_PATTERN.fullmatch(self.id):
            raise ValueError(f"finding ids look like TYC-0001: {self.id!r}")

    @property
    def key(self) -> str:
        return f"{self.rule}:{self.fingerprint}"

    @property
    def number(self) -> int:
        return int(self.id.removeprefix(ID_PREFIX))


@dataclass(frozen=True)
class Ledger:
    """Every finding ever seen, and the checks that have finished a run.

    A check's first finished run is its baseline, whenever it happens.
    """

    findings: tuple[TrackedFinding, ...]
    next_number: int
    last_run: date | None
    checked: frozenset[str] = frozenset()

    @classmethod
    def empty(cls) -> Ledger:
        return cls(findings=(), next_number=1, last_run=None)


@dataclass(frozen=True)
class RunChanges:
    baseline: tuple[str, ...] = ()
    new: tuple[str, ...] = ()
    received: tuple[str, ...] = ()
    accepted: tuple[str, ...] = ()
    acceptance_ended: tuple[str, ...] = ()
    fixed: tuple[str, ...] = ()
    reopened: tuple[str, ...] = ()
    worse: tuple[str, ...] = ()
    better: tuple[str, ...] = ()
    unchecked: tuple[str, ...] = ()


@dataclass(frozen=True)
class RunResult:
    ledger: Ledger
    changes: RunChanges


def advance(
    ledger: Ledger,
    observed: Iterable[Finding],
    signals: Signals,
    today: date,
    *,
    checks: Collection[str],
    failed: Collection[str] = (),
) -> RunResult:
    """Apply one run to the ledger.

    ``checks`` names the checks of this run, and ``failed`` those of them
    that did not finish. On a check's first finished run, every finding of
    it becomes baseline. Afterwards a finding never seen before is new, one
    that disappears is fixed, and one that comes back after a fix is
    reopened, with its old id. Ids are never reused. A finding whose
    severity rises is worse; one whose severity falls is better.

    The findings of a failed check are not fixed, since their absence
    proves nothing, and are listed as unchecked. The findings of a check no
    longer run are not judged either. The team's answers and the end of
    acceptances still apply to both.

    A run dated before the last one is refused: with machines whose clocks
    disagree, it would move dates backwards and revive ended acceptances.
    """
    if ledger.last_run is not None and today < ledger.last_run:
        raise ValueError(f"a run on {today} cannot follow the run on {ledger.last_run}")
    ran, broken = _check_names(checks), _check_names(failed)
    seen = _index(observed)
    _check_consistency(ran, broken, seen.values())
    changes: dict[str, list[str]] = {name: [] for name in RunChanges.__dataclass_fields__}

    updated = []
    for tracked in ledger.findings:
        check = check_of(tracked.rule)
        finding = seen.get(tracked.key)
        if check not in ran:
            updated.append(_answers_only(tracked, signals, today, changes))
        elif check in broken:
            updated.append(_on_unchecked(tracked, signals, today, changes))
        elif finding is None:
            updated.append(_on_missing(tracked, today, changes))
        else:
            updated.append(_on_seen(tracked, finding, signals, today, changes))

    known = {tracked.key for tracked in ledger.findings}
    next_number = ledger.next_number
    for key in sorted(seen.keys() - known):
        baseline = check_of(seen[key].rule) not in ledger.checked
        tracked = _track(seen[key], format_id(next_number), today, baseline=baseline)
        updated.append(tracked)
        changes["baseline" if baseline else "new"].append(tracked.id)
        next_number += 1

    return RunResult(
        ledger=Ledger(
            findings=tuple(updated),
            next_number=next_number,
            last_run=today,
            checked=ledger.checked | (ran - broken),
        ),
        changes=RunChanges(**{name: tuple(ids) for name, ids in changes.items()}),
    )


def _check_names(names: Collection[str]) -> frozenset[str]:
    if isinstance(names, str):
        raise TypeError(f"checks and failed take collections of check names, not one string: {names!r}")
    return frozenset(names)


def _check_consistency(ran: frozenset[str], broken: frozenset[str], observed: Iterable[Finding]) -> None:
    if broken - ran:
        raise ValueError(f"checks that failed but were not run: {sorted(broken - ran)}")
    for finding in observed:
        check = check_of(finding.rule)
        if check not in ran:
            raise ValueError(f"a finding was reported by a check that was not run: {finding.key}")
        if check in broken:
            raise ValueError(f"a finding was reported by a check that failed: {finding.key}")


def _index(observed: Iterable[Finding]) -> dict[str, Finding]:
    index: dict[str, Finding] = {}
    for finding in observed:
        if finding.key in index:
            raise ValueError(f"the same finding was reported twice in one run: {finding.key}")
        index[finding.key] = finding
    return index


def continues(published: Ledger, ledger: Ledger) -> bool:
    """Whether ``ledger`` carries on from ``published``.

    It does when it is not older, every published id still names the same
    finding, first seen on the same day, and no published id can be given
    out again. An inherited finding stops being inherited when it comes
    back after a fix; the other way round never happens.

    A ledger started afresh, for example after the kept state was lost,
    does not continue: replacing the published one with it would lose the
    history, or point the team's answers at other findings.
    """
    if published.last_run is not None and (ledger.last_run is None or ledger.last_run < published.last_run):
        return False
    now = {tracked.id: tracked for tracked in ledger.findings}
    return ledger.next_number >= published.next_number and all(
        _same_finding(before, now.get(before.id)) for before in published.findings
    )


def _same_finding(before: TrackedFinding, after: TrackedFinding | None) -> bool:
    return (
        after is not None
        and (after.key, after.first_seen) == (before.key, before.first_seen)
        and not (after.baseline and not before.baseline)
    )


def format_id(number: int) -> str:
    return f"{ID_PREFIX}{number:04d}"


def _track(finding: Finding, finding_id: str, today: date, *, baseline: bool) -> TrackedFinding:
    return TrackedFinding(
        id=finding_id,
        rule=finding.rule,
        fingerprint=finding.fingerprint,
        category=finding.category,
        severity=finding.severity,
        path=finding.path,
        line=finding.line,
        message=finding.message,
        status=Status.OPEN,
        since=today,
        first_seen=today,
        baseline=baseline,
    )


def _move(tracked: TrackedFinding, status: Status, today: date, **other: object) -> TrackedFinding:
    return replace(tracked, status=status, since=today, **other)


def _on_missing(tracked: TrackedFinding, today: date, changes: dict[str, list[str]]) -> TrackedFinding:
    if tracked.status is Status.FIXED:
        return tracked
    changes["fixed"].append(tracked.id)
    return _move(tracked, Status.FIXED, today, acceptance=None, fixed_on=today)


def _on_unchecked(
    tracked: TrackedFinding,
    signals: Signals,
    today: date,
    changes: dict[str, list[str]],
) -> TrackedFinding:
    """List a finding whose check failed, and apply the answers to it."""
    if tracked.status is not Status.FIXED:
        changes["unchecked"].append(tracked.id)
    return _answers_only(tracked, signals, today, changes)


def _answers_only(
    tracked: TrackedFinding,
    signals: Signals,
    today: date,
    changes: dict[str, list[str]],
) -> TrackedFinding:
    """Apply the team's answers and the end of acceptances, without judging the code."""
    if tracked.status is Status.FIXED:
        return tracked
    tracked = _remember_acknowledgement(tracked, signals)
    return _apply_answers(tracked, signals.acceptances.get(tracked.id), today, changes)


def _on_seen(
    tracked: TrackedFinding,
    finding: Finding,
    signals: Signals,
    today: date,
    changes: dict[str, list[str]],
) -> TrackedFinding:
    if finding.severity > tracked.severity:
        changes["worse"].append(tracked.id)
    elif finding.severity < tracked.severity:
        changes["better"].append(tracked.id)
    tracked = replace(
        tracked,
        severity=finding.severity,
        path=finding.path,
        line=finding.line,
        message=finding.message,
    )
    if tracked.status is Status.FIXED:
        changes["reopened"].append(tracked.id)
        # A regression needs a fresh answer: only one written after the fix counts.
        tracked = _move(tracked, Status.REOPENED, today, baseline=False, acknowledged_on=None)
    tracked = _remember_acknowledgement(tracked, signals)
    return _apply_answers(tracked, signals.acceptances.get(tracked.id), today, changes)


def _remember_acknowledgement(tracked: TrackedFinding, signals: Signals) -> TrackedFinding:
    """Keep the first answer naming the finding; after a fix, only one written later."""
    written_on = signals.acknowledged.get(tracked.id)
    fixed_on = tracked.fixed_on
    if written_on is not None and tracked.acknowledged_on is None and (fixed_on is None or written_on > fixed_on):
        return replace(tracked, acknowledged_on=written_on)
    return tracked


def _apply_answers(
    tracked: TrackedFinding,
    acceptance: Acceptance | None,
    today: date,
    changes: dict[str, list[str]],
) -> TrackedFinding:
    """Move a finding that is still there according to the team's answers.

    A valid acceptance wins. Without one, an acknowledgement remembered from
    any earlier run is enough to count as received.
    """
    if acceptance is not None and acceptance.is_valid_on(today):
        if tracked.status is Status.ACCEPTED:
            return replace(tracked, acceptance=acceptance)
        changes["accepted"].append(tracked.id)
        return _move(tracked, Status.ACCEPTED, today, acceptance=acceptance)
    acknowledged = tracked.acknowledged_on is not None
    if tracked.status is Status.ACCEPTED:
        changes["acceptance_ended"].append(tracked.id)
        status = Status.RECEIVED if acknowledged else Status.OPEN
        return _move(tracked, status, today, acceptance=None)
    if acknowledged and tracked.status in (Status.OPEN, Status.REOPENED):
        changes["received"].append(tracked.id)
        return _move(tracked, Status.RECEIVED, today)
    return tracked
