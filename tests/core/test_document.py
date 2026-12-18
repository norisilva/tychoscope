"""The ledger as a versioned, JSON-ready document."""

from datetime import date

import pytest

from tychoscope.core.document import (
    SCHEMA,
    InvalidDocument,
    UnsupportedSchema,
    ledger_from_document,
    ledger_to_document,
)
from tychoscope.core.findings import Category, Finding, Severity
from tychoscope.core.ledger import Acceptance, Ledger, Signals, Status
from tychoscope.core.ledger import advance as ledger_advance


def advance(ledger, observed, signals, today):
    """Run the ledger with the one check of these tests."""
    return ledger_advance(ledger, observed, signals, today, checks={"R"})



def _finding(fingerprint, category=Category.SECURITY, severity=Severity.HIGH):
    return Finding(rule="R", fingerprint=fingerprint, category=category, severity=severity,
                   path="módulo/ação.py", line=3, message="importa «ação» — 日本")


def _ledger_with_every_kind_of_entry():
    ledger = advance(Ledger.empty(), (_finding("inherited", Category.ARCHITECTURE, Severity.LOW),),
                     Signals(), date(2026, 12, 1)).ledger
    everything = (
        _finding("inherited", Category.ARCHITECTURE, Severity.LOW),
        _finding("received", Category.SECRET, Severity.MEDIUM),
        _finding("accepted"),
        _finding("fixed"),
        _finding("reopened"),
    )
    ledger = advance(ledger, everything, Signals(), date(2026, 12, 2)).ledger
    ids = {t.fingerprint: t.id for t in ledger.findings}
    signals = Signals(
        acknowledged=dict.fromkeys([ids["received"]], date(2026, 12, 3)),
        acceptances={ids["accepted"]: Acceptance(until=date(2027, 1, 31), reason="código de terceiros")},
    )
    without_fixed_and_reopened = tuple(f for f in everything if f.fingerprint not in ("fixed", "reopened"))
    ledger = advance(ledger, without_fixed_and_reopened, signals, date(2026, 12, 3)).ledger
    ledger = advance(ledger, tuple(f for f in everything if f.fingerprint != "fixed"), signals,
                     date(2026, 12, 4)).ledger
    assert {t.status for t in ledger.findings} == set(Status)
    return ledger


def test_round_trip_keeps_every_state_category_severity_and_text():
    ledger = _ledger_with_every_kind_of_entry()
    assert ledger_from_document(ledger_to_document(ledger)) == ledger


def test_the_checks_that_have_run_round_trip():
    ledger = _ledger_with_every_kind_of_entry()
    assert ledger.checked == frozenset({"R"})
    assert ledger_from_document(ledger_to_document(ledger)).checked == ledger.checked


def test_the_empty_ledger_round_trips():
    assert ledger_from_document(ledger_to_document(Ledger.empty())) == Ledger.empty()


def test_the_document_carries_its_schema_and_only_json_types():
    document = ledger_to_document(_ledger_with_every_kind_of_entry())
    assert document["schema"] == SCHEMA == 1
    _assert_json_types(document)


def _assert_json_types(value):
    if isinstance(value, dict):
        for key, item in value.items():
            assert isinstance(key, str)
            _assert_json_types(item)
    elif isinstance(value, list):
        for item in value:
            _assert_json_types(item)
    else:
        assert value is None or isinstance(value, (str, int, bool))


@pytest.mark.parametrize("schema", [0, 2, None, "1", True])
def test_an_unknown_schema_is_refused(schema):
    document = ledger_to_document(Ledger.empty()) | {"schema": schema}
    with pytest.raises(UnsupportedSchema):
        ledger_from_document(document)


def test_an_unknown_schema_is_also_an_invalid_document():
    assert issubclass(UnsupportedSchema, InvalidDocument)


def _valid_document():
    return ledger_to_document(_ledger_with_every_kind_of_entry())


def test_a_next_number_that_would_reuse_an_id_is_refused():
    document = _valid_document() | {"next_number": 3}
    with pytest.raises(InvalidDocument, match="next_number"):
        ledger_from_document(document)


def test_duplicate_ids_are_refused():
    document = _valid_document()
    document["findings"][1]["id"] = document["findings"][0]["id"]
    with pytest.raises(InvalidDocument, match="id"):
        ledger_from_document(document)


def test_duplicate_findings_under_two_ids_are_refused():
    document = _valid_document()
    document["findings"][1]["fingerprint"] = document["findings"][0]["fingerprint"]
    document["findings"][1]["rule"] = document["findings"][0]["rule"]
    with pytest.raises(InvalidDocument, match="twice"):
        ledger_from_document(document)


@pytest.mark.parametrize(
    "damage",
    [
        lambda d: d["findings"][0].pop("status"),
        lambda d: d["findings"][0].update(status="closed"),
        lambda d: d["findings"][0].update(severity="critical"),
        lambda d: d["findings"][0].update(since="yesterday"),
        lambda d: d["findings"][0].update(line="3"),
        lambda d: d["findings"][0].update(baseline="yes"),
        lambda d: d.update(next_number="9"),
        lambda d: d.pop("findings"),
        lambda d: d["findings"].append("not a finding"),
        lambda d: d.pop("checked"),
        lambda d: d["findings"][0].pop("fixed_on"),
        lambda d: d["findings"][0].update(fixed_on="last week"),
        lambda d: d.update(checked="R"),
        lambda d: d.update(checked=[1]),
    ],
)
def test_a_damaged_document_is_refused_clearly(damage):
    document = _valid_document()
    damage(document)
    with pytest.raises(InvalidDocument):
        ledger_from_document(document)


def test_findings_without_a_last_run_are_refused_so_the_baseline_cannot_grow():
    document = _valid_document() | {"last_run": None}
    with pytest.raises(InvalidDocument, match="last_run"):
        ledger_from_document(document)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("id", "TYC-1"),
        ("id", "OBS-0001"),
        ("rule", "A:B"),
        ("path", "pkg\\a.py"),
        ("severity", "High"),
    ],
)
def test_a_document_obeys_the_same_rules_as_a_live_finding(field, value):
    document = _valid_document()
    document["findings"][0][field] = value
    with pytest.raises(InvalidDocument):
        ledger_from_document(document)


def test_two_spellings_of_the_same_id_number_are_refused():
    document = _valid_document()
    document["findings"][1]["id"] = "TYC-0" + document["findings"][0]["id"].removeprefix("TYC-")
    with pytest.raises(InvalidDocument, match="id"):
        ledger_from_document(document)
