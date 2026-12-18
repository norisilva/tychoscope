"""What jumps the queue, what waits longest, and which inherited findings to suggest."""

from dataclasses import replace
from datetime import date

import pytest

from tychoscope.core.findings import Category, Finding, Severity
from tychoscope.core.ledger import Acceptance, Ledger, Signals, Status
from tychoscope.core.ledger import advance as ledger_advance
from tychoscope.core.priority import is_urgent, needs_attention, suggest_inherited


def advance(ledger, observed, signals, today):
    """Run the ledger with the one check of these tests."""
    return ledger_advance(ledger, observed, signals, today, checks={"R"})


NOTHING = Signals()


def finding(fingerprint, *, category=Category.SECURITY, severity=Severity.MEDIUM, path="a.py"):
    return Finding(rule="R", fingerprint=fingerprint, category=category, severity=severity,
                   path=path, line=1, message=fingerprint)


@pytest.mark.parametrize(
    ("category", "severity", "urgent"),
    [
        (Category.ARCHITECTURE, Severity.LOW, True),
        (Category.SECRET, Severity.LOW, True),
        (Category.SECURITY, Severity.HIGH, True),
        (Category.SECURITY, Severity.MEDIUM, False),
        (Category.SECURITY, Severity.LOW, False),
    ],
)
def test_what_jumps_the_queue(category, severity, urgent):
    assert is_urgent(finding("x", category=category, severity=severity)) is urgent


def test_needs_attention_lists_urgent_unconfirmed_findings_longest_waiting_first():
    ledger = advance(Ledger.empty(), (), NOTHING, date(2026, 12, 1)).ledger
    ledger = advance(ledger, (finding("old", category=Category.SECRET),), NOTHING, date(2026, 12, 2)).ledger
    observed = (
        finding("old", category=Category.SECRET),
        finding("young", category=Category.ARCHITECTURE),
        finding("mild"),
    )
    ledger = advance(ledger, observed, NOTHING, date(2026, 12, 5)).ledger
    assert [t.fingerprint for t in needs_attention(ledger)] == ["old", "young"]


def test_needs_attention_leaves_out_received_accepted_fixed_and_baseline():
    urgent = Category.ARCHITECTURE
    names = ("inherited", "acknowledged", "accepted", "fixed")
    ledger = advance(Ledger.empty(), (finding("inherited", category=urgent),), NOTHING, date(2026, 12, 1)).ledger
    ledger = advance(ledger, tuple(finding(n, category=urgent) for n in names), NOTHING, date(2026, 12, 2)).ledger
    ids = {t.fingerprint: t.id for t in ledger.findings}
    signals = Signals(
        acknowledged=dict.fromkeys([ids["acknowledged"]], date(2026, 12, 2)),
        acceptances={ids["accepted"]: Acceptance(until=date(2027, 1, 1), reason="known")},
    )
    still_there = tuple(finding(n, category=urgent) for n in names if n != "fixed")
    ledger = advance(ledger, still_there, signals, date(2026, 12, 3)).ledger
    assert {t.fingerprint: t.status for t in ledger.findings} == {
        "inherited": Status.OPEN,
        "acknowledged": Status.RECEIVED,
        "accepted": Status.ACCEPTED,
        "fixed": Status.FIXED,
    }
    assert needs_attention(ledger) == ()


def test_needs_attention_includes_reopened_findings():
    urgent = finding("back", category=Category.ARCHITECTURE)
    ledger = advance(Ledger.empty(), (), NOTHING, date(2026, 12, 1)).ledger
    ledger = advance(ledger, (urgent,), NOTHING, date(2026, 12, 2)).ledger
    ledger = advance(ledger, (), NOTHING, date(2026, 12, 3)).ledger
    ledger = advance(ledger, (urgent,), NOTHING, date(2026, 12, 4)).ledger
    [tracked] = needs_attention(ledger)
    assert tracked.status is Status.REOPENED


def _baseline(*observed):
    return advance(Ledger.empty(), observed, NOTHING, date(2026, 12, 1)).ledger


def test_suggest_inherited_prefers_severity_then_churn_then_id():
    ledger = _baseline(
        finding("low", severity=Severity.LOW, path="busy.py"),
        finding("high", severity=Severity.HIGH, path="quiet.py"),
        finding("medium-quiet", path="quiet.py"),
        finding("medium-busy", path="busy.py"),
    )
    suggested = suggest_inherited(ledger, count=3, churn={"busy.py": 40, "quiet.py": 1})
    assert [t.fingerprint for t in suggested] == ["high", "medium-busy", "medium-quiet"]


def test_suggest_inherited_only_offers_open_baseline_findings():
    ledger = _baseline(finding("taken"), finding("free"))
    taken_id = next(t.id for t in ledger.findings if t.fingerprint == "taken")
    ledger = advance(ledger, (finding("taken"), finding("free"), finding("brand-new")),
                     Signals(acknowledged=dict.fromkeys([taken_id], date(2026, 12, 2))), date(2026, 12, 2)).ledger
    assert [t.fingerprint for t in suggest_inherited(ledger, count=5)] == ["free"]


def test_suggest_inherited_does_not_depend_on_the_order_of_the_ledger():
    ledger = _baseline(*(finding(f"f{n}") for n in range(10)))
    reordered = replace(ledger, findings=tuple(reversed(ledger.findings)))
    assert suggest_inherited(reordered, count=3) == suggest_inherited(ledger, count=3)
    assert [t.id for t in suggest_inherited(ledger, count=3)] == ["TYC-0001", "TYC-0002", "TYC-0003"]


def test_suggest_inherited_with_zero_count_suggests_nothing():
    assert suggest_inherited(_baseline(finding("x")), count=0) == ()
