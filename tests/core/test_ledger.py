"""The findings ledger: stable ids, the baseline and every state of the loop."""

from datetime import date

import pytest

from tychoscope.core.findings import Category, Finding, Severity, check_of
from tychoscope.core.ledger import Acceptance, AnswerProblem, IgnoredAnswer, Ledger, Signals, Status, continues
from tychoscope.core.ledger import advance as ledger_advance

DAY_1 = date(2026, 12, 17)
DAY_2 = date(2026, 12, 18)
DAY_3 = date(2026, 12, 19)
NOTHING = Signals()
CHECKS = frozenset({"ARCH-C1", "ARCH-C2", "bandit", "contracts"})


def advance(ledger, observed, signals, today, **options):
    """Run the ledger with every check of these tests, unless a test says otherwise."""
    options.setdefault("checks", CHECKS)
    return ledger_advance(ledger, observed, signals, today, **options)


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


# Each check has its own baseline, and a check that fails says nothing


def test_findings_of_a_check_that_failed_are_not_fixed():
    ledger = first_run(finding("x", rule="bandit.B602"), finding("y", rule="contracts.C1"))
    result = advance(ledger, (), NOTHING, DAY_2, failed={"bandit"})
    states = {tracked.rule: tracked.status for tracked in result.ledger.findings}
    assert states == {"bandit.B602": Status.OPEN, "contracts.C1": Status.FIXED}
    assert result.changes.unchecked == ("TYC-0001",)
    assert result.changes.fixed == ("TYC-0002",)


def test_findings_of_a_check_that_failed_still_take_answers():
    ledger = first_run(finding("x", rule="bandit.B602"))
    signals = Signals(acknowledged={"TYC-0001": DAY_2})
    tracked = only(advance(ledger, (), signals, DAY_2, failed={"bandit"}).ledger)
    assert (tracked.status, tracked.acknowledged_on) == (Status.RECEIVED, DAY_2)


def test_an_acceptance_ends_on_its_date_even_while_its_check_fails():
    ledger = first_run(finding("x", rule="bandit.B602"))
    accepted = Signals(acceptances={"TYC-0001": Acceptance(until=DAY_2, reason="r")})
    ledger = advance(ledger, (finding("x", rule="bandit.B602"),), accepted, DAY_2).ledger
    result = advance(ledger, (), accepted, DAY_3, failed={"bandit"})
    assert only(result.ledger).status is Status.OPEN
    assert result.changes.acceptance_ended == ("TYC-0001",)


def test_a_fixed_finding_of_a_check_that_failed_stays_fixed_and_is_not_listed():
    ledger = advance(first_run(finding("x", rule="bandit.B602")), (), NOTHING, DAY_2).ledger
    result = advance(ledger, (), NOTHING, DAY_3, failed={"bandit"})
    assert only(result.ledger).status is Status.FIXED
    assert result.changes.unchecked == ()


def test_findings_of_a_check_no_longer_run_are_left_alone():
    ledger = first_run(finding("x", rule="bandit.B602"), finding("y", rule="contracts.C1"))
    result = advance(ledger, (), NOTHING, DAY_2, checks={"contracts"})
    states = {tracked.rule: tracked.status for tracked in result.ledger.findings}
    assert states == {"bandit.B602": Status.OPEN, "contracts.C1": Status.FIXED}
    assert result.changes.unchecked == ()


def test_a_check_that_fails_on_the_first_run_takes_its_baseline_when_it_first_works():
    ledger = advance(Ledger.empty(), (finding("y", rule="contracts.C1"),), NOTHING, DAY_1,
                     checks={"bandit", "contracts"}, failed={"bandit"}).ledger
    result = advance(ledger, (finding("x", rule="bandit.B602"), finding("y", rule="contracts.C1")), NOTHING, DAY_2,
                     checks={"bandit", "contracts"})
    late = next(tracked for tracked in result.ledger.findings if tracked.rule == "bandit.B602")
    assert late.baseline
    assert result.changes.baseline == (late.id,)
    assert result.changes.new == ()


def test_a_check_added_later_takes_its_own_baseline():
    ledger = advance(Ledger.empty(), (), NOTHING, DAY_1, checks={"contracts"}).ledger
    result = advance(ledger, (finding("x", rule="bandit.B602"),), NOTHING, DAY_2, checks={"contracts", "bandit"})
    assert only(result.ledger).baseline
    later = advance(result.ledger, (finding("x", rule="bandit.B602"), finding("z", rule="bandit.B602")), NOTHING,
                    DAY_3, checks={"contracts", "bandit"})
    assert later.changes.new == ("TYC-0002",)


def test_the_ledger_remembers_which_checks_have_run():
    ledger = advance(Ledger.empty(), (), NOTHING, DAY_1, checks={"bandit", "contracts"}, failed={"bandit"}).ledger
    assert ledger.checked == frozenset({"contracts"})


@pytest.mark.parametrize(
    "options, message",
    [
        ({"checks": {"bandit"}, "failed": {"bandit"}}, "failed"),
        ({"checks": {"contracts"}}, "not run"),
        ({"checks": "bandit"}, "names"),
        ({"checks": {"bandit"}, "failed": "bandit"}, "names"),
        ({"checks": {"contracts"}, "failed": {"bandit"}}, "not run"),
    ],
)
def test_inconsistent_checks_are_refused(options, message):
    with pytest.raises((ValueError, TypeError), match=message):
        ledger_advance(Ledger.empty(), (finding("x", rule="bandit.B602"),), NOTHING, DAY_1, **options)


def test_the_check_of_a_rule_is_the_part_before_the_first_dot():
    assert check_of("bandit.B602") == "bandit"
    assert check_of("contracts.C2.extra") == "contracts"
    assert check_of("ARCH-C1") == "ARCH-C1"


# Worse and better


def test_a_finding_whose_severity_rises_is_worse():
    ledger = later_run(finding(severity=Severity.LOW))
    result = advance(ledger, (finding(severity=Severity.HIGH),), NOTHING, DAY_3)
    assert result.changes.worse == ("TYC-0001",)
    assert result.changes.better == ()


def test_a_finding_whose_severity_falls_is_better():
    ledger = later_run(finding(severity=Severity.HIGH))
    result = advance(ledger, (finding(severity=Severity.MEDIUM),), NOTHING, DAY_3)
    assert result.changes.better == ("TYC-0001",)
    assert result.changes.worse == ()


def test_a_finding_with_the_same_severity_is_neither():
    ledger = later_run(finding())
    result = advance(ledger, (finding(line=99),), NOTHING, DAY_3)
    assert (result.changes.worse, result.changes.better) == ((), ())


def test_an_old_answer_never_counts_for_a_regression_even_runs_later():
    ledger = first_run(finding())
    early = Signals(acknowledged={"TYC-0001": DAY_1})
    ledger = advance(ledger, (), early, DAY_2).ledger  # fixed
    ledger = advance(ledger, (finding(),), early, date(2026, 12, 20)).ledger  # reopened
    tracked = only(advance(ledger, (finding(),), early, date(2026, 12, 21)).ledger)
    assert tracked.status is Status.REOPENED
    assert tracked.fixed_on == DAY_2


def test_an_answer_after_the_fix_counts_on_any_later_run():
    ledger = advance(first_run(finding()), (), NOTHING, DAY_2).ledger
    ledger = advance(ledger, (finding(),), NOTHING, date(2026, 12, 20)).ledger
    fresh = Signals(acknowledged={"TYC-0001": date(2026, 12, 21)})
    assert only(advance(ledger, (finding(),), fresh, date(2026, 12, 21)).ledger).status is Status.RECEIVED


def test_an_acceptance_ends_on_its_date_for_a_check_no_longer_run():
    ledger = first_run(finding("x", rule="bandit.B602"))
    accepted = Signals(acceptances={"TYC-0001": Acceptance(until=DAY_2, reason="r")})
    ledger = advance(ledger, (finding("x", rule="bandit.B602"),), accepted, DAY_2).ledger
    result = advance(ledger, (), accepted, DAY_3, checks={"contracts"})
    assert only(result.ledger).status is Status.OPEN
    assert result.changes.unchecked == ()


# A ledger that is published must never be replaced by one that reuses its ids


def test_a_later_run_continues_the_published_ledger():
    published = first_run(finding("one"))
    later = advance(published, [finding("one"), finding("two")], NOTHING, DAY_2).ledger
    assert continues(published, later)
    assert continues(published, published)


def test_anything_continues_a_ledger_never_published():
    assert continues(Ledger.empty(), first_run(finding("one")))


def test_a_fresh_start_does_not_continue_the_published_ledger():
    published = first_run(finding("one"), finding("two"))
    fresh = first_run(finding("two"))
    assert not continues(published, fresh)


def test_the_same_ids_for_other_findings_do_not_continue():
    published = first_run(finding("one"))
    other = first_run(finding("other"))
    assert not continues(published, other)


def test_a_ledger_that_would_give_out_a_published_id_again_does_not_continue():
    published = advance(first_run(finding("one")), [finding("one"), finding("two")], NOTHING, DAY_2).ledger
    behind = Ledger(findings=published.findings, next_number=2, last_run=DAY_2)
    assert not continues(published, behind)


def test_a_fresh_start_with_the_same_findings_in_the_same_order_does_not_continue():
    published = later_run(finding("one"), finding("two"))
    fresh = advance(Ledger.empty(), [finding("one"), finding("two")], NOTHING, DAY_2).ledger
    assert [tracked.id for tracked in fresh.findings] == [tracked.id for tracked in published.findings]
    assert not continues(published, fresh)


def test_a_ledger_dated_before_the_published_one_does_not_continue():
    published = later_run(finding("one"))
    older = Ledger(findings=published.findings, next_number=published.next_number, last_run=DAY_1)
    assert not continues(published, older)


def test_a_fresh_baseline_on_a_later_day_does_not_continue():
    published = first_run(finding("one"))
    fresh = advance(Ledger.empty(), [finding("one")], NOTHING, DAY_2).ledger
    assert not continues(published, fresh)


def test_an_inherited_finding_that_comes_back_still_continues():
    inherited = first_run(finding("one"))
    fixed = advance(inherited, [], NOTHING, DAY_2).ledger
    back = advance(fixed, [finding("one")], NOTHING, DAY_3).ledger
    assert only(back).status is Status.REOPENED and not only(back).baseline
    assert continues(fixed, back)


def test_a_new_finding_turned_inherited_on_the_same_day_does_not_continue():
    published = later_run(finding("one"))
    fresh = advance(Ledger.empty(), [finding("one")], NOTHING, DAY_2).ledger
    assert only(fresh).first_seen == only(published).first_seen
    assert not continues(published, fresh)
