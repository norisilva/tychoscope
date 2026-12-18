"""The findings ledger: stable ids, the baseline and every state of the loop."""

from datetime import date

import pytest

from tychoscope.core.findings import Category, Finding, Severity
from tychoscope.core.ledger import Acceptance, AnswerProblem, IgnoredAnswer, Ledger, Signals, Status, advance

DAY_1 = date(2026, 12, 17)
DAY_2 = date(2026, 12, 18)
DAY_3 = date(2026, 12, 19)
NOTHING = Signals()


def finding(fingerprint="a.py imports b", *, rule="ARCH-C1", line=10, severity=Severity.MEDIUM,
            category=Category.ARCHITECTURE):
    return Finding(
        rule=rule,
        fingerprint=fingerprint,
        category=category,
        severity=severity,
        path="a.py",
        line=line,
        message="a imports b",
    )


def first_run(*observed):
    """A ledger after its first run, whose findings are all baseline."""
    return advance(Ledger.empty(), observed, NOTHING, DAY_1).ledger


def later_run(*observed):
    """A ledger whose first run found nothing, so later findings are new."""
    return advance(advance(Ledger.empty(), (), NOTHING, DAY_1).ledger, observed, NOTHING, DAY_2).ledger


def only(ledger):
    [tracked] = ledger.findings
    return tracked


def test_the_first_run_becomes_the_baseline():
    result = advance(Ledger.empty(), (finding("x"), finding("y")), NOTHING, DAY_1)
    assert all(tracked.baseline for tracked in result.ledger.findings)
    assert all(tracked.status is Status.OPEN for tracked in result.ledger.findings)
    assert set(result.changes.baseline) == {"TYC-0001", "TYC-0002"}
    assert result.changes.new == ()


def test_findings_after_the_first_run_are_new_and_not_baseline():
    result = advance(first_run(), (finding(),), NOTHING, DAY_2)
    tracked = only(result.ledger)
    assert not tracked.baseline
    assert result.changes.new == (tracked.id,)


def test_ids_are_sequential_and_ordered_by_key_within_a_run():
    ledger = later_run(finding("b"), finding("a"))
    assert [(t.fingerprint, t.id) for t in ledger.findings] == [("a", "TYC-0001"), ("b", "TYC-0002")]


def test_the_id_survives_a_change_of_line_and_message():
    ledger = later_run(finding(line=10))
    moved = Finding(rule="ARCH-C1", fingerprint="a.py imports b", category=Category.ARCHITECTURE,
                    severity=Severity.MEDIUM, path="a.py", line=99, message="new wording")
    tracked = only(advance(ledger, (moved,), NOTHING, DAY_3).ledger)
    assert tracked.id == "TYC-0001"
    assert (tracked.line, tracked.message) == (99, "new wording")


def test_the_same_fingerprint_under_another_rule_is_another_finding():
    ledger = later_run(finding(rule="ARCH-C1"), finding(rule="ARCH-C2"))
    assert len({t.id for t in ledger.findings}) == 2


def test_duplicate_findings_in_one_run_are_refused():
    with pytest.raises(ValueError, match="ARCH-C1"):
        advance(Ledger.empty(), (finding(), finding()), NOTHING, DAY_1)


def test_ids_are_never_reused_after_a_fix():
    ledger = later_run(finding("a"))
    ledger = advance(ledger, (), NOTHING, DAY_3).ledger
    ledger = advance(ledger, (finding("b"),), NOTHING, date(2026, 12, 20)).ledger
    assert sorted(t.id for t in ledger.findings) == ["TYC-0001", "TYC-0002"]


def test_open_becomes_received_when_its_id_is_acknowledged():
    ledger = later_run(finding())
    result = advance(ledger, (finding(),), Signals(acknowledged=dict.fromkeys(["TYC-0001"], DAY_3)), DAY_3)
    tracked = only(result.ledger)
    assert (tracked.status, tracked.since) == (Status.RECEIVED, DAY_3)
    assert result.changes.received == ("TYC-0001",)


def test_received_stays_received_when_the_acknowledgement_leaves_the_window():
    ledger = advance(later_run(finding()), (finding(),), Signals(acknowledged=dict.fromkeys(["TYC-0001"], DAY_3)), DAY_3).ledger
    tracked = only(advance(ledger, (finding(),), NOTHING, date(2026, 12, 20)).ledger)
    assert (tracked.status, tracked.since) == (Status.RECEIVED, DAY_3)


def test_a_finding_that_disappears_is_fixed():
    result = advance(later_run(finding()), (), NOTHING, DAY_3)
    tracked = only(result.ledger)
    assert (tracked.status, tracked.since) == (Status.FIXED, DAY_3)
    assert result.changes.fixed == ("TYC-0001",)


def test_a_fixed_finding_that_comes_back_is_reopened_with_its_old_id():
    ledger = advance(later_run(finding()), (), NOTHING, DAY_3).ledger
    result = advance(ledger, (finding(),), NOTHING, date(2026, 12, 20))
    tracked = only(result.ledger)
    assert (tracked.id, tracked.status) == ("TYC-0001", Status.REOPENED)
    assert result.changes.reopened == ("TYC-0001",)


def test_a_baseline_finding_that_comes_back_leaves_the_baseline():
    ledger = advance(first_run(finding()), (), NOTHING, DAY_2).ledger
    tracked = only(advance(ledger, (finding(),), NOTHING, DAY_3).ledger)
    assert tracked.status is Status.REOPENED
    assert not tracked.baseline


def test_a_valid_acceptance_wins_over_an_acknowledgement():
    signals = Signals(
        acknowledged=dict.fromkeys(["TYC-0001"], DAY_3),
        acceptances={"TYC-0001": Acceptance(until=date(2027, 3, 1), reason="false positive")},
    )
    result = advance(later_run(finding()), (finding(),), signals, DAY_3)
    tracked = only(result.ledger)
    assert tracked.status is Status.ACCEPTED
    assert tracked.acceptance == Acceptance(until=date(2027, 3, 1), reason="false positive")
    assert result.changes.accepted == ("TYC-0001",)


def test_an_acceptance_already_expired_is_ignored():
    signals = Signals(acceptances={"TYC-0001": Acceptance(until=DAY_2, reason="old")})
    tracked = only(advance(later_run(finding()), (finding(),), signals, DAY_3).ledger)
    assert tracked.status is Status.OPEN


def test_an_acceptance_is_valid_through_its_last_day():
    signals = Signals(acceptances={"TYC-0001": Acceptance(until=DAY_3, reason="until today")})
    tracked = only(advance(later_run(finding()), (finding(),), signals, DAY_3).ledger)
    assert tracked.status is Status.ACCEPTED


def test_an_accepted_finding_returns_to_open_when_the_acceptance_expires():
    accepted = Signals(acceptances={"TYC-0001": Acceptance(until=DAY_3, reason="short")})
    ledger = advance(later_run(finding()), (finding(),), accepted, DAY_3).ledger
    result = advance(ledger, (finding(),), accepted, date(2026, 12, 20))
    tracked = only(result.ledger)
    assert (tracked.status, tracked.acceptance) == (Status.OPEN, None)
    assert result.changes.acceptance_ended == ("TYC-0001",)


def test_an_accepted_finding_returns_to_open_when_the_acceptance_is_removed():
    accepted = Signals(acceptances={"TYC-0001": Acceptance(until=date(2027, 3, 1), reason="for now")})
    ledger = advance(later_run(finding()), (finding(),), accepted, DAY_3).ledger
    tracked = only(advance(ledger, (finding(),), NOTHING, date(2026, 12, 20)).ledger)
    assert tracked.status is Status.OPEN


def test_an_ended_acceptance_falls_back_to_received_when_acknowledged():
    accepted = Signals(acceptances={"TYC-0001": Acceptance(until=DAY_3, reason="short")})
    ledger = advance(later_run(finding()), (finding(),), accepted, DAY_3).ledger
    acknowledged = Signals(acknowledged=dict.fromkeys(["TYC-0001"], DAY_3))
    tracked = only(advance(ledger, (finding(),), acknowledged, date(2026, 12, 20)).ledger)
    assert tracked.status is Status.RECEIVED


def test_an_accepted_finding_that_disappears_is_fixed():
    accepted = Signals(acceptances={"TYC-0001": Acceptance(until=date(2027, 3, 1), reason="for now")})
    ledger = advance(later_run(finding()), (finding(),), accepted, DAY_3).ledger
    tracked = only(advance(ledger, (), accepted, date(2026, 12, 20)).ledger)
    assert (tracked.status, tracked.acceptance) == (Status.FIXED, None)


def test_signals_for_unknown_or_fixed_ids_change_nothing():
    ledger = advance(later_run(finding()), (), NOTHING, DAY_3).ledger
    signals = Signals(acknowledged=dict.fromkeys(["TYC-0001", "TYC-0999"], DAY_3))
    result = advance(ledger, (), signals, date(2026, 12, 20))
    assert only(result.ledger).status is Status.FIXED
    assert result.changes.received == ()


def test_since_does_not_move_while_the_status_holds():
    ledger = later_run(finding())
    tracked = only(advance(ledger, (finding(),), NOTHING, DAY_3).ledger)
    assert (tracked.status, tracked.since, tracked.first_seen) == (Status.OPEN, DAY_2, DAY_2)


def test_the_last_run_date_is_recorded():
    assert later_run().last_run == DAY_2


def test_an_acknowledgement_is_remembered_through_an_acceptance():
    ledger = later_run(finding())
    ledger = advance(ledger, (finding(),), Signals(acknowledged=dict.fromkeys(["TYC-0001"], DAY_3)), DAY_3).ledger
    accepted = Signals(acceptances={"TYC-0001": Acceptance(until=date(2026, 12, 20), reason="for now")})
    ledger = advance(ledger, (finding(),), accepted, date(2026, 12, 20)).ledger
    tracked = only(advance(ledger, (finding(),), NOTHING, date(2026, 12, 21)).ledger)
    assert tracked.status is Status.RECEIVED
    assert tracked.acknowledged_on == DAY_3


def test_an_acknowledgement_sent_with_an_acceptance_is_remembered():
    both = Signals(
        acknowledged=dict.fromkeys(["TYC-0001"], DAY_3),
        acceptances={"TYC-0001": Acceptance(until=DAY_3, reason="short")},
    )
    ledger = advance(later_run(finding()), (finding(),), both, DAY_3).ledger
    tracked = only(advance(ledger, (finding(),), NOTHING, date(2026, 12, 20)).ledger)
    assert tracked.status is Status.RECEIVED


def test_a_finding_missed_for_one_run_keeps_its_acceptance_when_it_returns():
    accepted = Signals(acceptances={"TYC-0001": Acceptance(until=date(2027, 3, 1), reason="vendor code")})
    ledger = advance(later_run(finding()), (finding(),), accepted, DAY_3).ledger
    ledger = advance(ledger, (), accepted, date(2026, 12, 20)).ledger
    result = advance(ledger, (finding(),), accepted, date(2026, 12, 21))
    tracked = only(result.ledger)
    assert tracked.status is Status.ACCEPTED
    assert result.changes.reopened == ("TYC-0001",)
    assert result.changes.accepted == ("TYC-0001",)


def test_a_reopened_finding_reads_the_acknowledgements_of_the_same_run():
    ledger = advance(later_run(finding()), (), NOTHING, DAY_3).ledger
    acknowledged = Signals(acknowledged=dict.fromkeys(["TYC-0001"], date(2026, 12, 20)))
    tracked = only(advance(ledger, (finding(),), acknowledged, date(2026, 12, 20)).ledger)
    assert tracked.status is Status.RECEIVED


def test_a_reopened_finding_forgets_the_old_acknowledgement():
    ledger = advance(later_run(finding()), (finding(),), Signals(acknowledged=dict.fromkeys(["TYC-0001"], DAY_3)), DAY_3).ledger
    ledger = advance(ledger, (), NOTHING, date(2026, 12, 20)).ledger
    tracked = only(advance(ledger, (finding(),), NOTHING, date(2026, 12, 21)).ledger)
    assert (tracked.status, tracked.acknowledged_on) == (Status.REOPENED, None)


def test_a_run_dated_before_the_last_run_is_refused():
    with pytest.raises(ValueError, match="2026-12-18"):
        advance(later_run(), (), NOTHING, DAY_1)


def test_two_runs_on_the_same_day_are_allowed():
    assert advance(later_run(), (), NOTHING, DAY_2).ledger.last_run == DAY_2


def test_a_reopened_finding_ignores_an_acknowledgement_from_before_its_fix():
    urgent = finding(category=Category.ARCHITECTURE)
    ledger = advance(later_run(urgent), (urgent,), Signals(acknowledged={"TYC-0001": DAY_3}), DAY_3).ledger
    ledger = advance(ledger, (), Signals(acknowledged={"TYC-0001": DAY_3}), date(2026, 12, 20)).ledger
    result = advance(ledger, (urgent,), Signals(acknowledged={"TYC-0001": DAY_3}), date(2026, 12, 21))
    assert only(result.ledger).status is Status.REOPENED
    assert result.changes.received == ()


def test_an_acknowledgement_on_the_day_of_the_fix_does_not_answer_the_regression():
    ledger = advance(later_run(finding()), (), NOTHING, DAY_3).ledger
    tracked = only(advance(ledger, (finding(),), Signals(acknowledged={"TYC-0001": DAY_3}), date(2026, 12, 20)).ledger)
    assert tracked.status is Status.REOPENED


def test_the_acknowledgement_keeps_the_date_the_team_wrote_it():
    tracked = only(advance(later_run(finding()), (finding(),), Signals(acknowledged={"TYC-0001": DAY_2}), DAY_3).ledger)
    assert (tracked.status, tracked.acknowledged_on, tracked.since) == (Status.RECEIVED, DAY_2, DAY_3)


def test_ignored_answers_are_carried_for_the_report_and_change_nothing():
    note = IgnoredAnswer(place="docs/a.md", line=3, finding_id="TYC-0001", problem=AnswerProblem.BAD_DATE)
    ledger = first_run(finding())
    with_note = advance(ledger, (finding(),), Signals(ignored=(note,)), DAY_2)
    without = advance(ledger, (finding(),), NOTHING, DAY_2)
    assert with_note == without
    assert Signals().ignored == ()
