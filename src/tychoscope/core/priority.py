"""What jumps the queue, and which inherited findings to suggest fixing."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Protocol

from .findings import Category, Severity
from .ledger import Ledger, Status, TrackedFinding

URGENT_CATEGORIES = frozenset({Category.ARCHITECTURE, Category.SECRET})
WAITING_STATUSES = frozenset({Status.OPEN, Status.REOPENED})


class Classified(Protocol):
    @property
    def category(self) -> Category: ...

    @property
    def severity(self) -> Severity: ...


def is_urgent(finding: Classified) -> bool:
    """A broken architecture contract, a secret or a high security finding."""
    return finding.category in URGENT_CATEGORIES or (
        finding.category is Category.SECURITY and finding.severity is Severity.HIGH
    )


def needs_attention(ledger: Ledger) -> tuple[TrackedFinding, ...]:
    """Urgent findings the team has not answered yet, longest waiting first.

    Inherited findings are left out: they wait for ``suggest_inherited``.
    """
    waiting = (
        tracked
        for tracked in ledger.findings
        if is_urgent(tracked) and not tracked.baseline and tracked.status in WAITING_STATUSES
    )
    return tuple(sorted(waiting, key=lambda tracked: (tracked.since, tracked.number)))


def suggest_inherited(
    ledger: Ledger,
    count: int,
    churn: Mapping[str, int] | None = None,
) -> tuple[TrackedFinding, ...]:
    """Pick inherited findings to fix: the most severe first, then those in
    the files that change the most, then the oldest id.

    The same ledger always gives the same suggestion.
    """
    churn = churn or {}
    candidates = (
        tracked for tracked in ledger.findings if tracked.baseline and tracked.status is Status.OPEN
    )
    ranked = sorted(
        candidates,
        key=lambda tracked: (-tracked.severity, -churn.get(tracked.path, 0), tracked.number),
    )
    return tuple(ranked[:count])
