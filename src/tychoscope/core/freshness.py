"""Whether the nightly run has a reason to look at a target again (D20).

A target runs when it has a new commit on its branch, and also without
one when what the run would say can still change: the configuration or
Tychoscope itself changed, the last run did not finish everything, an
acceptance has ended, or a week passed since the last run.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from enum import Enum

from .ledger import Ledger, Status

FULL_RUN_DAYS = 7


@dataclass(frozen=True)
class LastRun:
    """What the last run of a target saw.

    ``complete`` is false when a check failed or the report was not
    delivered, so the next night tries again.
    """

    head: str
    fingerprint: str
    version: str
    day: date
    complete: bool


class Reason(Enum):
    FIRST_RUN = "first run"
    INCOMPLETE = "the last run did not finish everything"
    NEW_COMMIT = "new commit"
    HEAD_UNKNOWN = "the last commit could not be told"
    CONFIG_CHANGED = "the configuration changed"
    VERSION_CHANGED = "Tychoscope changed"
    ACCEPTANCE_ENDS = "an acceptance ended"
    WEEKLY = "a week since the last run"


def reason_to_run(
    last: LastRun | None,
    ledger: Ledger,
    *,
    head: str | None,
    fingerprint: str,
    version: str,
    today: date,
) -> Reason | None:
    """Return why the target should run today, or ``None`` to skip it.

    ``head`` is the last commit of the branch now, or ``None`` if it could
    not be told.
    """
    if last is None:
        return Reason.FIRST_RUN
    checks = (
        (not last.complete, Reason.INCOMPLETE),
        (head is None, Reason.HEAD_UNKNOWN),
        (head != last.head, Reason.NEW_COMMIT),
        (fingerprint != last.fingerprint, Reason.CONFIG_CHANGED),
        (version != last.version, Reason.VERSION_CHANGED),
        (_an_acceptance_ended(ledger, today), Reason.ACCEPTANCE_ENDS),
        (today - last.day >= timedelta(days=FULL_RUN_DAYS), Reason.WEEKLY),
    )
    return next((reason for applies, reason in checks if applies), None)


def _an_acceptance_ended(ledger: Ledger, today: date) -> bool:
    return any(
        tracked.status is Status.ACCEPTED and tracked.acceptance is not None and not tracked.acceptance.is_valid_on(today)
        for tracked in ledger.findings
    )
