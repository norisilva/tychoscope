"""The nightly run skips a target that has not changed (D20)."""

from dataclasses import replace
from datetime import date, timedelta

import pytest

from tychoscope.core.findings import Category, Severity
from tychoscope.core.freshness import FULL_RUN_DAYS, LastRun, Reason, reason_to_run
from tychoscope.core.ledger import Acceptance, Ledger, Status, TrackedFinding

TODAY = date(2026, 12, 18)
HEAD = "a" * 40
LAST = LastRun(head=HEAD, fingerprint="config-1", version="0.1.0", day=TODAY - timedelta(days=1), complete=True)


def ask(last=LAST, ledger=None, *, head=HEAD, fingerprint="config-1", version="0.1.0", today=TODAY):
    return reason_to_run(
        last,
        ledger or Ledger.empty(),
        head=head,
        fingerprint=fingerprint,
        version=version,
        today=today,
    )


def accepted_until(until, status=Status.ACCEPTED):
    return TrackedFinding(
        id="TYC-0001",
        rule="bandit.B105",
        fingerprint="f",
        category=Category.SECURITY,
        severity=Severity.LOW,
        path="app.py",
        line=1,
        message="m",
        status=status,
        since=TODAY - timedelta(days=10),
        first_seen=TODAY - timedelta(days=10),
        baseline=False,
        acceptance=Acceptance(until=until, reason="later"),
    )


def ledger_with(*findings):
    return Ledger(findings=findings, next_number=len(findings) + 1, last_run=LAST.day)


def test_nothing_changed_means_no_run():
    assert ask() is None


def test_a_target_never_run_runs():
    assert ask(last=None) is Reason.FIRST_RUN


def test_a_new_commit_runs():
    assert ask(head="b" * 40) is Reason.NEW_COMMIT


def test_a_commit_that_cannot_be_told_runs():
    assert ask(head=None) is Reason.HEAD_UNKNOWN


def test_a_changed_configuration_runs():
    assert ask(fingerprint="config-2") is Reason.CONFIG_CHANGED


def test_another_version_of_tychoscope_runs():
    assert ask(version="0.2.0") is Reason.VERSION_CHANGED


def test_a_run_that_did_not_finish_everything_runs_again():
    assert ask(last=replace(LAST, complete=False)) is Reason.INCOMPLETE


def test_an_acceptance_that_ends_runs():
    ledger = ledger_with(accepted_until(TODAY - timedelta(days=1)))
    assert ask(ledger=ledger) is Reason.ACCEPTANCE_ENDS


def test_an_acceptance_still_valid_today_does_not_run():
    ledger = ledger_with(accepted_until(TODAY))
    assert ask(ledger=ledger) is None


def test_an_ended_acceptance_already_applied_does_not_run_again():
    ledger = ledger_with(accepted_until(TODAY - timedelta(days=5), status=Status.OPEN))
    assert ask(ledger=ledger) is None


@pytest.mark.parametrize("days, reason", [(FULL_RUN_DAYS - 1, None), (FULL_RUN_DAYS, Reason.WEEKLY)])
def test_a_week_without_a_run_runs(days, reason):
    assert ask(last=replace(LAST, day=TODAY - timedelta(days=days))) is reason


def test_the_first_reason_found_is_given():
    last = replace(LAST, complete=False, day=TODAY - timedelta(days=30))
    assert ask(last=last, head="b" * 40, fingerprint="other") is Reason.INCOMPLETE
