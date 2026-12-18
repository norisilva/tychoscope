"""The ledger as a versioned document made only of JSON types.

Writing the document to disk is not the core's job: this module only
converts. A change that breaks the format bumps ``SCHEMA`` and brings a
migration from the previous one.
"""

from __future__ import annotations

from datetime import date
from typing import Any

from .findings import Category, Severity
from .ledger import Acceptance, Ledger, Status, TrackedFinding

SCHEMA = 1
SEVERITIES = {severity.name.lower(): severity for severity in Severity}


class InvalidDocument(ValueError):
    """The document is damaged or inconsistent and cannot be trusted."""


class UnsupportedSchema(InvalidDocument):
    """The document was written in a format this version cannot read."""


def ledger_to_document(ledger: Ledger) -> dict[str, Any]:
    return {
        "schema": SCHEMA,
        "last_run": _date_to_text(ledger.last_run),
        "next_number": ledger.next_number,
        "checked": sorted(ledger.checked),
        "findings": [_finding_to_document(tracked) for tracked in ledger.findings],
    }


def ledger_from_document(document: dict[str, Any]) -> Ledger:
    """Read a ledger, refusing anything that could corrupt the loop.

    Besides the schema and the types, the ids are checked: a document whose
    ``next_number`` would give out an id again is refused, which protects
    ledgers merged from several machines.
    """
    schema = document.get("schema") if isinstance(document, dict) else None
    if type(schema) is not int or schema != SCHEMA:
        raise UnsupportedSchema(f"ledger schema {schema!r} is not supported; expected {SCHEMA}")
    try:
        ledger = Ledger(
            findings=tuple(_finding_from_document(item) for item in _expect(document["findings"], list, "findings")),
            next_number=_expect(document["next_number"], int, "next_number"),
            last_run=_date_from_text(document["last_run"]),
            checked=frozenset(_names(document["checked"])),
        )
        _check_ids(ledger)
    except InvalidDocument:
        raise
    except (KeyError, TypeError, ValueError, AttributeError) as error:
        raise InvalidDocument(f"the ledger document is damaged: {error!r}") from error
    return ledger


def _check_ids(ledger: Ledger) -> None:
    if ledger.findings and ledger.last_run is None:
        raise InvalidDocument("a ledger with findings must have a last_run, or the next run would grow the baseline")
    numbers = [tracked.number for tracked in ledger.findings]
    if len(set(numbers)) != len(numbers):
        raise InvalidDocument("the same id number appears twice in the ledger")
    keys = [tracked.key for tracked in ledger.findings]
    if len(set(keys)) != len(keys):
        raise InvalidDocument("the same finding appears twice under different ids")
    highest = max((tracked.number for tracked in ledger.findings), default=0)
    if ledger.next_number <= highest:
        raise InvalidDocument(
            f"next_number {ledger.next_number} would reuse an id: the highest id in use is {highest}"
        )


def _names(value: Any) -> list[str]:
    names = _expect(value, list, "checked")
    if not all(type(name) is str for name in names):
        raise InvalidDocument("checked must list check names as text")
    return names


def _expect(value: Any, kind: type, name: str) -> Any:
    if type(value) is not kind:
        raise InvalidDocument(f"{name} must be {kind.__name__}, not {type(value).__name__}")
    return value


def _finding_to_document(tracked: TrackedFinding) -> dict[str, Any]:
    acceptance = tracked.acceptance
    return {
        "id": tracked.id,
        "rule": tracked.rule,
        "fingerprint": tracked.fingerprint,
        "category": tracked.category.value,
        "severity": tracked.severity.name.lower(),
        "path": tracked.path,
        "line": tracked.line,
        "message": tracked.message,
        "status": tracked.status.value,
        "since": tracked.since.isoformat(),
        "first_seen": tracked.first_seen.isoformat(),
        "baseline": tracked.baseline,
        "acknowledged_on": _date_to_text(tracked.acknowledged_on),
        "fixed_on": _date_to_text(tracked.fixed_on),
        "acceptance": None
        if acceptance is None
        else {"until": acceptance.until.isoformat(), "reason": acceptance.reason},
    }


def _finding_from_document(item: dict[str, Any]) -> TrackedFinding:
    _expect(item, dict, "finding")
    acceptance = item["acceptance"]
    return TrackedFinding(
        id=_expect(item["id"], str, "id"),
        rule=_expect(item["rule"], str, "rule"),
        fingerprint=_expect(item["fingerprint"], str, "fingerprint"),
        category=Category(item["category"]),
        severity=SEVERITIES[item["severity"]],
        path=_expect(item["path"], str, "path"),
        line=_expect(item["line"], int, "line"),
        message=_expect(item["message"], str, "message"),
        status=Status(item["status"]),
        since=date.fromisoformat(item["since"]),
        first_seen=date.fromisoformat(item["first_seen"]),
        baseline=_expect(item["baseline"], bool, "baseline"),
        acknowledged_on=_date_from_text(item["acknowledged_on"]),
        fixed_on=_date_from_text(item["fixed_on"]),
        acceptance=None
        if acceptance is None
        else Acceptance(until=date.fromisoformat(acceptance["until"]), reason=acceptance["reason"]),
    )


def _date_to_text(day: date | None) -> str | None:
    return None if day is None else day.isoformat()


def _date_from_text(text: str | None) -> date | None:
    return None if text is None else date.fromisoformat(text)
