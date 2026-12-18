"""Findings and acceptances refuse values that would break identity or the loop."""

from datetime import date

import pytest

from tychoscope.core.findings import Category, Finding, Severity
from tychoscope.core.ledger import Acceptance


def make(*, rule="ARCH-C1", path="pkg/a.py"):
    return Finding(rule=rule, fingerprint="f", category=Category.ARCHITECTURE,
                   severity=Severity.LOW, path=path, line=1, message="m")


def test_a_valid_finding_is_built():
    assert make().key == "ARCH-C1:f"


def test_a_path_with_backslashes_is_refused_so_ids_match_on_every_system():
    with pytest.raises(ValueError, match="POSIX"):
        make(path="pkg\\a.py")


@pytest.mark.parametrize("rule", ["", "A:B"])
def test_a_rule_that_could_collide_in_the_key_is_refused(rule):
    with pytest.raises(ValueError, match="rule"):
        make(rule=rule)


@pytest.mark.parametrize("reason", ["", "   "])
def test_an_acceptance_needs_a_reason(reason):
    with pytest.raises(ValueError, match="reason"):
        Acceptance(until=date(2027, 1, 1), reason=reason)
