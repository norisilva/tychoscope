"""The git channel publishes the report where only the team can read it.

These tests build small git repositories on disk and need git installed.
"""

import json
import shutil
import tempfile
from datetime import date

import pytest

from tests.git_samples import git, new_repository, plain_git_settings, write_and_commit  # noqa: F401 (fixture)
from tychoscope.addons import AddonContext, load_channel
from tychoscope.channels import publication
from tychoscope.channels.git import GitChannel
from tychoscope.channels.publication import GitChannelSettingsError, PublishError, PublishRefused
from tychoscope.channels.visibility import Visibility
from tychoscope.config import GitUrl, LocalFolder, Target
from tychoscope.core.document import ledger_to_document
from tychoscope.core.findings import Category, Finding, Severity
from tychoscope.core.ledger import Ledger, Signals, advance

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

TODAY = date(2026, 12, 18)
HEAD = "0123456789abcdef0123456789abcdef01234567"
EMPTY_LEDGER = json.dumps(ledger_to_document(Ledger.empty())) + "\n"
FILES = {"report.md": "# Report\n", "ledger.json": EMPTY_LEDGER}


@pytest.fixture
def target_repo(tmp_path):
    repository = new_repository(tmp_path / "target")
    write_and_commit(repository, {"app.py": "x = 1\n"}, "start", TODAY)
    return repository


@pytest.fixture
def copy_root(tmp_path):
    """Stands for the working copy, which publishing must never touch."""
    root = tmp_path / "copy"
    root.mkdir()
    (root / "app.py").write_text("x = 1\n", encoding="utf-8")
    return root


@pytest.fixture(autouse=True)
def own_temp(tmp_path, monkeypatch):
    folder = tmp_path / "temp"
    folder.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(folder))
    return folder


def context(copy_root, source, settings=None, name="sample"):
    target = Target(
        name=name,
        source=source,
        branch="main",
        checks=("bandit",),
        channel="git",
        settings={"git": settings} if settings is not None else {},
    )
    return AddonContext.for_addon(target, "git", root=copy_root, head=HEAD, today=TODAY)


def publish(copy_root, source, files=FILES, settings=None, name="sample"):
    GitChannel().publish(context(copy_root, source, settings, name), files)


def show(repository, ref, path):
    return git(repository, "show", f"{ref}:{path}")


# Where it goes


def test_the_report_goes_to_an_orphan_branch_of_the_target(copy_root, target_repo):
    main_before = git(target_repo, "rev-parse", "main")
    publish(copy_root, LocalFolder(target_repo))
    assert show(target_repo, "tychoscope", "report.md") == "# Report"
    assert show(target_repo, "tychoscope", "ledger.json") == EMPTY_LEDGER.strip()
    assert git(target_repo, "rev-list", "--count", "tychoscope") == "1"  # no parent: orphan
    assert git(target_repo, "ls-tree", "--name-only", "tychoscope").split() == ["ledger.json", "report.md"]
    assert git(target_repo, "rev-parse", "main") == main_before


def test_a_later_report_adds_a_commit_and_keeps_the_history(copy_root, target_repo):
    publish(copy_root, LocalFolder(target_repo))
    publish(copy_root, LocalFolder(target_repo), files={"report.md": "# Report 2\n", "ledger.json": EMPTY_LEDGER})
    assert git(target_repo, "rev-list", "--count", "tychoscope") == "2"
    assert show(target_repo, "tychoscope", "report.md") == "# Report 2"


def test_the_same_report_again_adds_nothing(copy_root, target_repo):
    publish(copy_root, LocalFolder(target_repo))
    publish(copy_root, LocalFolder(target_repo))
    assert git(target_repo, "rev-list", "--count", "tychoscope") == "1"


def test_a_private_repository_of_reports_keeps_a_folder_per_target(copy_root, target_repo, tmp_path):
    reports = new_repository(tmp_path / "reports")
    write_and_commit(reports, {"tychoscope.toml": "schema = 1\n"}, "config", TODAY)
    settings = {"repository": str(reports)}
    publish(copy_root, LocalFolder(target_repo), settings=settings, name="first")
    publish(copy_root, LocalFolder(target_repo), settings=settings, name="second")
    assert git(reports, "ls-tree", "-r", "--name-only", "tychoscope").split() == [
        "first/ledger.json",
        "first/report.md",
        "second/ledger.json",
        "second/report.md",
    ]
    assert git(target_repo, "branch", "--list", "tychoscope") == ""  # the target is not written


def test_the_branch_can_be_named(copy_root, target_repo):
    publish(copy_root, LocalFolder(target_repo), settings={"branch": "quality-reports"})
    assert show(target_repo, "quality-reports", "report.md") == "# Report"


def test_the_commit_says_what_and_comes_from_tychoscope(copy_root, target_repo):
    publish(copy_root, LocalFolder(target_repo))
    author = git(target_repo, "log", "-1", "--format=%an <%ae>", "tychoscope")
    subject = git(target_repo, "log", "-1", "--format=%s", "tychoscope")
    assert author == "Tychoscope <tychoscope@localhost>"
    assert subject == "Tychoscope report for sample, 2026-12-18, at 0123456789ab"


def test_the_working_copy_is_not_touched(copy_root, target_repo):
    before = sorted(path.name for path in copy_root.iterdir())
    publish(copy_root, LocalFolder(target_repo))
    assert sorted(path.name for path in copy_root.iterdir()) == before


def test_nothing_is_left_in_the_temporary_folder(copy_root, target_repo, own_temp):
    publish(copy_root, LocalFolder(target_repo))
    assert list(own_temp.iterdir()) == []


# The user's own git settings do not get in the way


def test_the_users_hooks_and_signing_do_not_run(copy_root, target_repo, plain_git_settings, tmp_path):
    hooks = tmp_path / "hooks"
    hooks.mkdir()
    marker = tmp_path / "hook-ran"
    for name in ("pre-commit", "commit-msg", "post-commit", "pre-push", "post-checkout", "fsmonitor-watchman"):
        hook = hooks / name
        hook.write_text(f"#!/bin/sh\necho ran > '{marker.as_posix()}'\nexit 1\n", encoding="utf-8", newline="\n")
        hook.chmod(0o755)
    # fsmonitor is a command line: the quotes keep a path with spaces whole.
    monitor = (hooks / "fsmonitor-watchman").as_posix()
    plain_git_settings.write_text(
        f"[core]\n\thooksPath = {hooks.as_posix()}\n"
        f'\tfsmonitor = "\\"{monitor}\\""\n'
        "[commit]\n\tgpgSign = true\n[push]\n\tgpgSign = true\n[gpg]\n\tprogram = no-such-gpg\n",
        encoding="utf-8",
    )
    publish(copy_root, LocalFolder(target_repo))
    assert show(target_repo, "tychoscope", "report.md") == "# Report"
    assert not marker.exists()


# What stops a publication, without stopping anything else


def test_a_destination_that_does_not_exist_fails_with_a_clear_error(copy_root, tmp_path, own_temp):
    with pytest.raises(PublishError, match="could not publish"):
        publish(copy_root, GitUrl((tmp_path / "missing").as_uri()))
    assert list(own_temp.iterdir()) == []


@pytest.mark.parametrize("seen", [Visibility.PUBLIC, Visibility.UNKNOWN])
def test_a_destination_anyone_might_read_is_refused_before_git_runs(copy_root, target_repo, monkeypatch, seen):
    monkeypatch.setattr(publication, "visibility", lambda source: seen)
    monkeypatch.setattr(publication.Git, "find", lambda: pytest.fail("git must not run"))
    with pytest.raises(PublishRefused, match="sign"):
        publish(copy_root, LocalFolder(target_repo))
    assert git(target_repo, "branch", "--list", "tychoscope") == ""


def test_a_refusal_is_a_publish_error():
    assert issubclass(PublishRefused, PublishError)


@pytest.mark.parametrize("name", ["../escape.md", "sub/report.md", ".hidden", "", "a\\b.md"])
def test_only_plain_file_names_are_published(copy_root, target_repo, name):
    with pytest.raises(PublishError, match="file name"):
        publish(copy_root, LocalFolder(target_repo), files={name: "x"})


@pytest.mark.parametrize(
    "settings, message",
    [
        ({"colour": "blue"}, "unknown keys"),
        ({"branch": "-x"}, "branch"),
        ({"branch": "two words"}, "branch"),
        ({"branch": 3}, "branch"),
        ({"repository": "https://token@github.com/o/r.git"}, "repository"),
        ({"repository": "relative/folder"}, "absolute"),
        ({"repository": 3}, "repository"),
    ],
)
def test_settings_mistakes_are_refused(copy_root, target_repo, settings, message):
    with pytest.raises(GitChannelSettingsError, match=message):
        publish(copy_root, LocalFolder(target_repo), settings=settings)


# Found like any add-on


def test_the_git_channel_is_registered_as_an_add_on():
    channel = load_channel("git")
    assert isinstance(channel, GitChannel)


# The team's own branches are never written


def test_the_working_branch_of_the_target_is_refused(copy_root, target_repo):
    before = git(target_repo, "rev-parse", "main")
    with pytest.raises(GitChannelSettingsError, match="branch the team works on"):
        publish(copy_root, LocalFolder(target_repo), settings={"branch": "main"})
    assert git(target_repo, "rev-parse", "main") == before


def test_an_existing_branch_not_made_by_tychoscope_is_refused(copy_root, target_repo):
    git(target_repo, "branch", "team-notes", "main")
    before = git(target_repo, "rev-parse", "team-notes")
    with pytest.raises(PublishRefused, match="not made by Tychoscope"):
        publish(copy_root, LocalFolder(target_repo), settings={"branch": "team-notes"})
    assert git(target_repo, "rev-parse", "team-notes") == before


def test_settings_mistakes_are_publish_errors_too():
    assert issubclass(GitChannelSettingsError, PublishError)


# The identity is always Tychoscope's


def test_the_users_identity_in_the_environment_does_not_reach_the_commit(copy_root, target_repo, monkeypatch):
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "Real Person")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "real@corp.example")
    publish(copy_root, LocalFolder(target_repo))
    people = git(target_repo, "log", "-1", "--format=%an <%ae> / %cn <%ce>", "tychoscope")
    assert people == "Tychoscope <tychoscope@localhost> / Tychoscope <tychoscope@localhost>"


def test_the_users_identity_in_the_settings_does_not_reach_the_commit(copy_root, target_repo, plain_git_settings):
    plain_git_settings.write_text(
        "[user]\n\tname = Real Person\n\temail = real@corp.example\n"
        "[author]\n\tname = Real Person\n\temail = real@corp.example\n"
        "[committer]\n\tname = Real Person\n\temail = real@corp.example\n",
        encoding="utf-8",
    )
    publish(copy_root, LocalFolder(target_repo))
    people = git(target_repo, "log", "-1", "--format=%an <%ae> / %cn <%ce>", "tychoscope")
    assert people == "Tychoscope <tychoscope@localhost> / Tychoscope <tychoscope@localhost>"


def test_a_renamed_default_remote_does_not_break_a_later_publication(copy_root, target_repo, plain_git_settings):
    plain_git_settings.write_text("[clone]\n\tdefaultRemoteName = upstream\n", encoding="utf-8")
    publish(copy_root, LocalFolder(target_repo))
    publish(copy_root, LocalFolder(target_repo), files={"report.md": "# Report 2\n", "ledger.json": EMPTY_LEDGER})
    assert git(target_repo, "rev-list", "--count", "tychoscope") == "2"


# The published ledger is never replaced by one that would reuse its ids


def ledger_text(*fingerprints, before=None):
    observed = [
        Finding(rule="bandit.B1", fingerprint=print_, category=Category.SECURITY, severity=Severity.LOW,
                path="app.py", line=1, message="m")
        for print_ in fingerprints
    ]
    ledger = advance(before or Ledger.empty(), observed, Signals(), TODAY, checks={"bandit"}).ledger
    return ledger, json.dumps(ledger_to_document(ledger)) + "\n"


def test_a_ledger_that_continues_the_published_one_is_published(copy_root, target_repo):
    first, text = ledger_text("one")
    publish(copy_root, LocalFolder(target_repo), files={"ledger.json": text})
    _, later = ledger_text("one", "two", before=first)
    publish(copy_root, LocalFolder(target_repo), files={"ledger.json": later})
    assert show(target_repo, "tychoscope", "ledger.json") == later.strip()


def test_a_ledger_started_afresh_does_not_replace_the_published_one(copy_root, target_repo):
    _, published = ledger_text("one", "two")
    publish(copy_root, LocalFolder(target_repo), files={"report.md": "# 1\n", "ledger.json": published})
    _, fresh = ledger_text("two")
    with pytest.raises(PublishRefused, match="does not continue"):
        publish(copy_root, LocalFolder(target_repo), files={"report.md": "# 2\n", "ledger.json": fresh})
    assert show(target_repo, "tychoscope", "ledger.json") == published.strip()
    assert show(target_repo, "tychoscope", "report.md") == "# 1"


def test_a_published_ledger_that_cannot_be_read_is_not_replaced(copy_root, target_repo):
    publish(copy_root, LocalFolder(target_repo), files={"ledger.json": "not json\n"})
    with pytest.raises(PublishRefused, match="cannot be read"):
        publish(copy_root, LocalFolder(target_repo))
    assert show(target_repo, "tychoscope", "ledger.json") == "not json"


def test_each_target_is_compared_with_its_own_published_ledger(copy_root, target_repo, tmp_path):
    reports = new_repository(tmp_path / "reports")
    write_and_commit(reports, {"README.md": "r\n"}, "start", TODAY)
    settings = {"repository": str(reports)}
    _, first = ledger_text("one", "two")
    publish(copy_root, LocalFolder(target_repo), files={"ledger.json": first}, settings=settings, name="first")
    _, second = ledger_text("other")
    publish(copy_root, LocalFolder(target_repo), files={"ledger.json": second}, settings=settings, name="second")
    assert show(reports, "tychoscope", "second/ledger.json") == second.strip()
