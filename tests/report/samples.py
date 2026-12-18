"""Two synthetic runs, the second with every kind of change, for the report tests."""

from datetime import date

from tychoscope.core.findings import Category, Finding, Severity
from tychoscope.core.ledger import Acceptance, AnswerProblem, IgnoredAnswer, Ledger, Signals, advance
from tychoscope.core.priority import suggest_inherited
from tychoscope.report import RunSummary

FIRST_DAY = date(2026, 12, 1)
SECOND_DAY = date(2026, 12, 18)
HEAD = "0123456789abcdef0123456789abcdef01234567"
CHECKS = frozenset({"bandit", "contracts"})


def finding(fingerprint, *, rule="bandit.B602", category=Category.SECURITY, severity=Severity.MEDIUM,
            path="app/run.py", line=4, message="B602 subprocess call with shell=True"):
    return Finding(
        rule=rule,
        fingerprint=fingerprint,
        category=category,
        severity=severity,
        path=path,
        line=line,
        message=message,
    )


INHERITED_HIGH = finding("inherited-high", severity=Severity.HIGH, path="lib/old.py", line=10)
INHERITED_LOW = finding("inherited-low", severity=Severity.LOW, path="lib/older.py", line=3)
GOES_AWAY = finding("goes-away", path="app/gone.py")
GETS_WORSE = finding("gets-worse", severity=Severity.LOW, path="app/worse.py")
GETS_BETTER = finding("gets-better", severity=Severity.HIGH, path="app/better.py")
UNCHECKED = finding("unchecked", rule="contracts.C1", category=Category.ARCHITECTURE, path="lib/a.py",
                    message="lib.a imports apps.web, which the rule C1 forbids")


def first_run():
    """TYC-0001 to TYC-0006 become the baseline."""
    observed = (INHERITED_HIGH, INHERITED_LOW, GOES_AWAY, GETS_WORSE, GETS_BETTER, UNCHECKED)
    return advance(Ledger.empty(), observed, Signals(), FIRST_DAY, checks=CHECKS)


def second_run_summary(target="sample"):
    previous = first_run().ledger
    ids = {tracked.fingerprint: tracked.id for tracked in previous.findings}
    observed = (
        INHERITED_HIGH,
        INHERITED_LOW,
        finding("gets-worse", severity=Severity.HIGH, path="app/worse.py"),
        finding("gets-better", severity=Severity.LOW, path="app/better.py"),
        finding("new-urgent", severity=Severity.HIGH, path="app/new.py", line=7,
                message="B602 call with `shell=True` | <script>alert(1)</script> [link](http://x) # title"),
        finding("new-plain", severity=Severity.LOW, path="app/plain.py", line=2, message="B404 import subprocess"),
    )
    signals = Signals(
        acknowledged={ids["inherited-low"]: date(2026, 12, 10)},
        acceptances={ids["gets-better"]: Acceptance(until=date(2027, 1, 31), reason="internal tool only")},
        ignored=(
            IgnoredAnswer(place="docs/decisions.md", line=3, finding_id="TYC-0002", problem=AnswerProblem.BAD_DATE),
        ),
    )
    result = advance(previous, observed, signals, SECOND_DAY, checks=CHECKS, failed={"contracts"})
    return RunSummary(
        target=target,
        day=SECOND_DAY,
        head=HEAD,
        previous=previous,
        result=result,
        signals=signals,
        failed_checks=("contracts",),
        suggestions=suggest_inherited(result.ledger, 3),
    )
