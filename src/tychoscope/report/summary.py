"""What one run hands to the report."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from ..core.ledger import Ledger, RunResult, Signals, TrackedFinding


@dataclass(frozen=True)
class RunSummary:
    """One run of one target, as the report tells it.

    ``previous`` is the ledger before the run, for the scoreboard.
    ``failed_checks`` names the checks that failed. Why they failed stays
    in the log of the run: an error may quote the code, secrets included.
    ``suggestions`` are the inherited findings to suggest this time.
    """

    target: str
    day: date
    head: str
    previous: Ledger
    result: RunResult
    signals: Signals
    failed_checks: tuple[str, ...]
    suggestions: tuple[TrackedFinding, ...]
