"""The git channel reads the team's answers from the branch of the target.

These tests build small git repositories on disk and need git installed.
"""

import shutil
from datetime import date, timedelta

import pytest

from tests.git_samples import git, new_repository, plain_git_settings, write_and_commit  # noqa: F401 (fixture)
from tychoscope import git as git_tool
from tychoscope.addons import ADDON_API, AddonContext
from tychoscope.channels.git import GitChannel
from tychoscope.checks.security import BanditCheck
from tychoscope.config import LocalFolder, Target
from tychoscope.core.ledger import Acceptance, AnswerProblem, IgnoredAnswer, Ledger, Signals, Status, advance
from tychoscope.workspace import working_copy

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

START = date(2026, 12, 1)
TODAY = date(2026, 12, 18)
ACCEPT = "tychoscope: accept TYC-0042 until 2027-03-01 because the vendor fix ships in March"


def target(repository, checks=()):
    return Target(
        name="sample",
        source=LocalFolder(repository),
        branch="main",
        checks=tuple(checks),
        channel="git",
        settings={},
    )


def context(root, today=TODAY, addon="git", checks=()):
    return AddonContext.for_addon(target(root, checks), addon, root=root, head="0" * 40, today=today)


def answers(root, today=TODAY):
    return GitChannel().answers(context(root, today))


@pytest.fixture
def repository(tmp_path):
    repository = new_repository(tmp_path / "target")
    write_and_commit(repository, {"README.md": "# sample\n"}, "start", START)
    return repository


def test_the_channel_speaks_the_current_contract():
    assert GitChannel.tychoscope_api == ADDON_API


def test_a_branch_with_no_answers_gives_none(repository):
    assert answers(repository) == Signals()


def test_an_id_in_a_commit_message_is_received_on_the_commit_date(repository):
    write_and_commit(repository, {"app.py": "x = 1\n"}, "Guard the call\n\nRefs TYC-0042", date(2026, 12, 10))
    assert answers(repository).acknowledged == {"TYC-0042": date(2026, 12, 10)}


def test_an_id_in_a_file_is_dated_by_the_commit_that_wrote_its_line(repository):
    write_and_commit(repository, {"docs/story.md": "# Story\n\n- TYC-0042 guard the call\n"}, "plan", date(2026, 12, 5))
    write_and_commit(
        repository,
        {"docs/story.md": "# Story\n\n- TYC-0042 guard the call\n- unrelated note\n"},
        "note",
        date(2026, 12, 12),
    )
    assert answers(repository).acknowledged == {"TYC-0042": date(2026, 12, 5)}


def test_an_acceptance_line_in_a_file_accepts(repository):
    write_and_commit(repository, {"docs/decisions.md": f"{ACCEPT}\n"}, "decide", date(2026, 12, 5))
    signals = answers(repository)
    assert signals.acceptances == {
        "TYC-0042": Acceptance(until=date(2027, 3, 1), reason="the vendor fix ships in March")
    }
    assert signals.acknowledged == {}


def test_an_acceptance_in_a_commit_message_is_ignored_and_said(repository):
    write_and_commit(repository, {}, f"Accept it\n\n{ACCEPT}", date(2026, 12, 5))
    head = git(repository, "rev-parse", "HEAD")
    signals = answers(repository)
    assert signals.acceptances == {}
    assert signals.ignored == (
        IgnoredAnswer(place=head, line=3, finding_id="TYC-0042", problem=AnswerProblem.IN_COMMIT_MESSAGE),
    )


def test_a_bad_acceptance_names_its_file_and_line(repository):
    text = "# Decisions\n\ntychoscope: accept TYC-0042 until someday because x\n"
    write_and_commit(repository, {"docs/história 1.md": text}, "decide", date(2026, 12, 5))
    assert answers(repository).ignored == (
        IgnoredAnswer(place="docs/história 1.md", line=3, finding_id="TYC-0042", problem=AnswerProblem.BAD_DATE),
    )


def test_binary_files_are_not_read(repository):
    write_and_commit(repository, {"image.bin": b"\x00\x01TYC-0042\x00"}, "add image", date(2026, 12, 5))
    assert answers(repository).acknowledged == {}


def test_windows_line_endings_do_not_reach_the_reason(repository):
    path = repository / "decisions.md"
    path.write_bytes(f"{ACCEPT}\r\n".encode())
    git(repository, "add", "decisions.md")
    git(repository, "commit", "-q", "-m", "decide", when=date(2026, 12, 5))
    assert answers(repository).acceptances["TYC-0042"].reason == "the vendor fix ships in March"


def test_the_users_git_settings_do_not_bend_the_reading(repository, plain_git_settings):
    plain_git_settings.write_text(
        "[grep]\n\tcolumn = true\n\tpatternType = perl\n\tlineNumber = false\n\tfullName = true\n"
        "[color]\n\tui = always\n"
        "[log]\n\tshowSignature = true\n\tdate = relative\n"
        "[blame]\n\tignoreRevsFile = missing-file\n\tshowRoot = true\n\tdate = relative\n"
        "[core]\n\tquotePath = true\n"
        "[i18n]\n\tlogOutputEncoding = ISO-8859-1\n",
        encoding="utf-8",
    )
    write_and_commit(repository, {"docs/ação.md": "TYC-0007 próximo passo\n"}, "Plano TYC-0008 ação", date(2026, 12, 6))
    write_and_commit(repository, {"docs/b.md": f"{ACCEPT}\n"}, "decide", date(2026, 12, 7))
    signals = answers(repository)
    assert signals.acknowledged == {"TYC-0007": date(2026, 12, 6), "TYC-0008": date(2026, 12, 6)}
    assert set(signals.acceptances) == {"TYC-0042"}


def test_reading_the_answers_leaves_the_copy_as_it_was(repository):
    write_and_commit(repository, {"docs/story.md": "TYC-0042\n"}, "plan TYC-0042", date(2026, 12, 5))
    before = (git(repository, "status", "--porcelain", "--ignored"), git(repository, "rev-parse", "HEAD"))
    answers(repository)
    assert (git(repository, "status", "--porcelain", "--ignored"), git(repository, "rev-parse", "HEAD")) == before


def test_a_file_blame_cannot_read_loses_only_its_dates(repository, monkeypatch):
    write_and_commit(repository, {"a.md": "TYC-0001\n", "b.md": "TYC-0002\n"}, "plan", date(2026, 12, 6))
    real_run = git_tool.Git.run

    def failing_blame(self, *args, **options):
        if "blame" in args and args[-1] == "a.md":
            raise git_tool.GitError("cannot read a.md")
        return real_run(self, *args, **options)

    monkeypatch.setattr(git_tool.Git, "run", failing_blame)
    assert answers(repository).acknowledged == {"TYC-0002": date(2026, 12, 6)}


def test_git_location_variables_of_the_caller_are_ignored(tmp_path, repository, monkeypatch):
    # Run from a git hook, Tychoscope inherits GIT_DIR, which would point
    # every command at the caller's repository.
    # The caller has a remote and history older than the window, so a
    # fetch that reached it would succeed and cut its history.
    upstream = new_repository(tmp_path / "upstream")
    write_and_commit(upstream, {"old.md": "x\n"}, "old", TODAY - timedelta(days=90))
    write_and_commit(upstream, {"notes.md": "TYC-0999\n"}, "caller TYC-0998", date(2026, 12, 3))
    write_and_commit(upstream, {"more.md": "x\n"}, "more", date(2026, 12, 4))
    caller = tmp_path / "caller"
    git(tmp_path, "clone", "-q", "--", str(upstream), str(caller))
    caller_state = (git(caller, "rev-parse", "HEAD"), git(caller, "rev-list", "--count", "HEAD"))
    write_and_commit(repository, {"docs/story.md": "TYC-0001\n"}, "plan", date(2026, 12, 6))
    monkeypatch.setenv("GIT_DIR", str(caller / ".git"))  # what a hook leaves behind
    with working_copy(LocalFolder(repository), "main", TODAY, temp_root=tmp_path) as copy:
        signals = answers(copy.root)
        head = copy.head
    monkeypatch.delenv("GIT_DIR")
    assert head == git(repository, "rev-parse", "HEAD")
    assert signals.acknowledged == {"TYC-0001": date(2026, 12, 6)}
    assert (git(caller, "rev-parse", "HEAD"), git(caller, "rev-list", "--count", "HEAD")) == caller_state


# Inside the working copy, which holds only the last days of history


def test_a_commit_dated_after_the_run_does_not_answer(repository):
    write_and_commit(repository, {"docs/story.md": "TYC-0001\n"}, "plan TYC-0002", date(2027, 6, 1))
    assert answers(repository, today=TODAY).acknowledged == {}


def test_only_lines_written_in_the_window_are_dated_in_a_working_copy(tmp_path, repository):
    # A line older than the window has no known date: it must not answer a
    # regression whose fix may be younger than the line.
    write_and_commit(repository, {"docs/old.md": "TYC-0001\n"}, "old plan", TODAY - timedelta(days=60))
    write_and_commit(repository, {"docs/quiet.md": "x\n"}, "quiet", TODAY - timedelta(days=45))
    # The first commit of the window, after a quiet month, is still read.
    write_and_commit(repository, {"docs/new.md": "TYC-0002\n"}, "new plan", TODAY - timedelta(days=20))
    with working_copy(LocalFolder(repository), "main", TODAY, temp_root=tmp_path) as copy:
        signals = answers(copy.root)
    assert signals.acknowledged == {"TYC-0002": TODAY - timedelta(days=20)}


def test_acceptances_older_than_the_window_still_count(tmp_path, repository):
    write_and_commit(repository, {"docs/decisions.md": f"{ACCEPT}\n"}, "decide", TODAY - timedelta(days=90))
    write_and_commit(repository, {"app.py": "x = 1\n"}, "work", TODAY - timedelta(days=2))
    with working_copy(LocalFolder(repository), "main", TODAY, temp_root=tmp_path) as copy:
        assert set(answers(copy.root).acceptances) == {"TYC-0042"}


# The whole loop, as the POC promises it


SHELL_CALL = "import subprocess\n\n\ndef run(cmd):\n    subprocess.call(cmd, shell=True)\n"
SAFE_CALL = "import subprocess\n\n\ndef run(cmd):\n    subprocess.call(cmd)\n"


def test_a_synthetic_sequence_goes_through_every_state(tmp_path, repository):
    """The team answers only through its branch, and the code closes the loop."""
    work = tmp_path / "work"
    work.mkdir()
    ledger = Ledger.empty()

    def run_on(day):
        nonlocal ledger
        with working_copy(LocalFolder(repository), "main", day, temp_root=work) as copy:
            check_context = context(copy.root, day, addon="bandit", checks=("bandit",))
            observed = [f for f in BanditCheck().run(check_context) if f.rule == "bandit.B602"]
            signals = GitChannel().answers(context(copy.root, day))
        ledger = advance(ledger, observed, signals, day, checks={"bandit"}).ledger
        [tracked] = ledger.findings
        return tracked

    write_and_commit(repository, {"app/run.py": SHELL_CALL}, "add the runner", date(2026, 12, 2))
    first = run_on(date(2026, 12, 2))
    assert (first.id, first.status, first.baseline) == ("TYC-0001", Status.OPEN, True)

    acceptance = "tychoscope: accept TYC-0001 until 2026-12-05 because the caller is internal\n"
    write_and_commit(repository, {"docs/decisions.md": acceptance}, "decide", date(2026, 12, 3))
    assert run_on(date(2026, 12, 3)).status is Status.ACCEPTED

    assert run_on(date(2026, 12, 6)).status is Status.OPEN  # the acceptance ended

    write_and_commit(repository, {"docs/story.md": "- TYC-0001 drop the shell\n"}, "plan", date(2026, 12, 7))
    received = run_on(date(2026, 12, 7))
    assert (received.status, received.acknowledged_on) == (Status.RECEIVED, date(2026, 12, 7))

    write_and_commit(repository, {"app/run.py": SAFE_CALL}, "Drop the shell, TYC-0001", date(2026, 12, 8))
    assert run_on(date(2026, 12, 8)).status is Status.FIXED

    write_and_commit(repository, {"app/run.py": SHELL_CALL}, "Revert the runner", date(2026, 12, 9))
    reopened = run_on(date(2026, 12, 9))
    # The story and the fix commit still name the id, but both predate the
    # fix being confirmed: a regression needs a fresh answer.
    assert (reopened.id, reopened.status) == ("TYC-0001", Status.REOPENED)

    # One more run with no new answer: the old ones still do not count.
    write_and_commit(repository, {"README.md": "# sample, again\n"}, "unrelated", date(2026, 12, 10))
    assert run_on(date(2026, 12, 10)).status is Status.REOPENED

    write_and_commit(repository, {}, "TYC-0001 is back, looking again", date(2026, 12, 11))
    assert run_on(date(2026, 12, 11)).status is Status.RECEIVED


def test_the_machines_git_settings_do_not_bend_the_reading(repository, monkeypatch, tmp_path):
    machine = tmp_path / "machine-gitconfig"
    machine.write_text("[blame]\n\tignoreRevsFile = missing-file\n", encoding="utf-8")
    monkeypatch.delenv("GIT_CONFIG_NOSYSTEM")
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(machine))
    write_and_commit(repository, {"docs/story.md": "TYC-0007\n"}, "plan", date(2026, 12, 6))
    assert answers(repository).acknowledged == {"TYC-0007": date(2026, 12, 6)}


def test_settings_passed_through_the_environment_do_not_bend_the_reading(repository, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "blame.ignoreRevsFile")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "missing-file")
    monkeypatch.setenv("GIT_CONFIG_PARAMETERS", "'color.ui'='always'")
    write_and_commit(repository, {"docs/story.md": "TYC-0007\n"}, "plan", date(2026, 12, 6))
    assert answers(repository).acknowledged == {"TYC-0007": date(2026, 12, 6)}
