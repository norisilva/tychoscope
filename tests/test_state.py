"""What Tychoscope keeps between runs, one folder per target."""

import json
import os
import time
from datetime import date

import pytest

from tychoscope.core.findings import Category, Severity
from tychoscope.core.freshness import LastRun
from tychoscope.core.ledger import Ledger, Status, TrackedFinding
from tychoscope.state import LEDGER_NAME, LOCK_NAME, STALE_LOCK_SECONDS, STATE_NAME, StateError, StateStore, TargetBusy, TargetState

TODAY = date(2026, 12, 18)
LAST = LastRun(head="a" * 40, fingerprint="f" * 64, version="0.1.0", day=TODAY, complete=True)


def a_ledger():
    finding = TrackedFinding(
        id="TYC-0001",
        rule="bandit.B105",
        fingerprint="x",
        category=Category.SECRET,
        severity=Severity.HIGH,
        path="app.py",
        line=3,
        message="password = 'é'",
        status=Status.OPEN,
        since=TODAY,
        first_seen=TODAY,
        baseline=False,
    )
    return Ledger(findings=(finding,), next_number=2, last_run=TODAY, checked=frozenset({"bandit"}))


def test_a_target_never_run_has_an_empty_state(tmp_path):
    state = StateStore(tmp_path).load("app")
    assert state == TargetState(ledger=Ledger.empty(), last=None)


def test_what_is_saved_is_loaded_back(tmp_path):
    store = StateStore(tmp_path)
    store.save("app", TargetState(ledger=a_ledger(), last=LAST))
    assert StateStore(tmp_path).load("app") == TargetState(ledger=a_ledger(), last=LAST)


def test_each_target_has_its_own_folder(tmp_path):
    store = StateStore(tmp_path)
    store.save("app", TargetState(ledger=a_ledger(), last=LAST))
    assert (tmp_path / "app" / LEDGER_NAME).is_file()
    assert (tmp_path / "app" / STATE_NAME).is_file()
    assert store.load("other").last is None


def test_saving_again_replaces_and_leaves_no_temporary_file(tmp_path):
    store = StateStore(tmp_path)
    store.save("app", TargetState(ledger=Ledger.empty(), last=LAST))
    store.save("app", TargetState(ledger=a_ledger(), last=LAST))
    assert store.load("app").ledger == a_ledger()
    assert sorted(path.name for path in (tmp_path / "app").iterdir()) == sorted([LEDGER_NAME, STATE_NAME])


def test_the_state_file_is_versioned(tmp_path):
    StateStore(tmp_path).save("app", TargetState(ledger=Ledger.empty(), last=LAST))
    document = json.loads((tmp_path / "app" / STATE_NAME).read_text(encoding="utf-8"))
    assert document == {
        "schema": 1,
        "head": LAST.head,
        "fingerprint": LAST.fingerprint,
        "version": "0.1.0",
        "day": "2026-12-18",
        "complete": True,
    }


@pytest.mark.parametrize(
    "name, text",
    [
        (LEDGER_NAME, "not json"),
        (LEDGER_NAME, '{"schema": 99}'),
        (STATE_NAME, "[]"),
        (STATE_NAME, '{"schema": 2}'),
        (STATE_NAME, '{"schema": 1, "head": "a"}'),
        (STATE_NAME, '{"schema": 1, "head": 1, "fingerprint": "f", "version": "v", "day": "2026-12-18", "complete": true}'),
        (STATE_NAME, '{"schema": 1, "head": "a", "fingerprint": "f", "version": "v", "day": "18/12", "complete": true}'),
        (STATE_NAME, '{"schema": 1, "head": "a", "fingerprint": "f", "version": "v", "day": "2026-12-18", "complete": 1}'),
    ],
)
def test_a_damaged_file_is_refused_and_left_as_it_is(tmp_path, name, text):
    store = StateStore(tmp_path)
    store.save("app", TargetState(ledger=a_ledger(), last=LAST))
    damaged = tmp_path / "app" / name
    damaged.write_text(text, encoding="utf-8")
    with pytest.raises(StateError, match=name):
        store.load("app")
    assert damaged.read_text(encoding="utf-8") == text


def test_a_ledger_without_a_state_is_still_read(tmp_path):
    store = StateStore(tmp_path)
    store.save("app", TargetState(ledger=a_ledger(), last=LAST))
    (tmp_path / "app" / STATE_NAME).unlink()
    assert store.load("app") == TargetState(ledger=a_ledger(), last=None)


def test_the_ledger_keeps_text_as_it_is(tmp_path):
    StateStore(tmp_path).save("app", TargetState(ledger=a_ledger(), last=LAST))
    assert "password = 'é'" in (tmp_path / "app" / LEDGER_NAME).read_text(encoding="utf-8")


@pytest.mark.parametrize("name", ["", "..", "a/b", "a\\b", "App"])
def test_only_target_names_are_folders(tmp_path, name):
    with pytest.raises(StateError):
        StateStore(tmp_path).load(name)


def test_a_folder_that_cannot_be_written_gives_a_clear_error(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("", encoding="utf-8")
    with pytest.raises(StateError, match="cannot save"):
        StateStore(blocker).save("app", TargetState(ledger=Ledger.empty(), last=LAST))


# One run of a target at a time: two at once would hand out the same ids


def test_a_target_held_by_a_run_is_busy_for_another(tmp_path):
    store = StateStore(tmp_path)
    with store.lock("app"):
        with pytest.raises(TargetBusy):
            with StateStore(tmp_path).lock("app"):
                pass
        with store.lock("other"):
            pass


def test_the_lock_is_let_go_at_the_end_and_after_an_error(tmp_path):
    store = StateStore(tmp_path)
    with store.lock("app"):
        pass
    with pytest.raises(RuntimeError):
        with store.lock("app"):
            raise RuntimeError("boom")
    with store.lock("app"):
        assert (tmp_path / "app" / LOCK_NAME).is_file()
    assert not (tmp_path / "app" / LOCK_NAME).exists()


def test_a_lock_left_by_a_run_that_died_long_ago_is_taken_over(tmp_path):
    lock = tmp_path / "app" / LOCK_NAME
    lock.parent.mkdir()
    lock.write_text("dead", encoding="utf-8")
    old = time.time() - STALE_LOCK_SECONDS - 60
    os.utime(lock, (old, old))
    with StateStore(tmp_path).lock("app"):
        assert lock.read_text(encoding="utf-8") != "dead"


def test_a_recent_lock_is_respected(tmp_path):
    lock = tmp_path / "app" / LOCK_NAME
    lock.parent.mkdir()
    lock.write_text("alive", encoding="utf-8")
    with pytest.raises(TargetBusy):
        with StateStore(tmp_path).lock("app"):
            pass
    assert lock.read_text(encoding="utf-8") == "alive"


def test_the_state_is_written_before_the_ledger(tmp_path, monkeypatch):
    """If a run stops between the two, the next one sees an unfinished run."""
    store = StateStore(tmp_path)
    store.save("app", TargetState(ledger=Ledger.empty(), last=LAST))
    written = []
    original = os.replace
    monkeypatch.setattr(os, "replace", lambda source, target: (written.append(os.path.basename(target)), original(source, target)))
    store.save("app", TargetState(ledger=a_ledger(), last=LAST))
    assert written == [STATE_NAME, LEDGER_NAME]
