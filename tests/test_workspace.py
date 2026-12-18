"""The working copy: a temporary clone with recent history, always removed.

These tests build small git repositories on disk and need git installed.
"""

import os
import shutil
import subprocess
from datetime import date, timedelta

import pytest

from tests.git_samples import commit, git, new_repository, plain_git_settings, write_and_commit  # noqa: F401 (fixture)
from tychoscope import git as git_tool
from tychoscope import workspace
from tychoscope.config import GitUrl, LocalFolder
from tychoscope.workspace import HISTORY_DAYS, WorkspaceError, working_copy

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")

TODAY = date(2026, 12, 17)
OLD = date(2026, 10, 1)
RECENT = date(2026, 12, 10)
RECENT_ON_DEV = date(2026, 12, 12)


@pytest.fixture
def origin(tmp_path):
    repository = new_repository(tmp_path / "origin")
    commit(repository, "old.py", OLD)
    commit(repository, "recent.py", RECENT)
    git(repository, "switch", "-q", "-c", "dev")
    commit(repository, "dev_only.py", RECENT_ON_DEV)
    git(repository, "switch", "-q", "main")
    return repository


@pytest.fixture
def work(tmp_path):
    folder = tmp_path / "work"
    folder.mkdir()
    return folder


def subjects(root):
    return git(root, "log", "--format=%s").splitlines()


def test_the_window_holds_the_last_thirty_days(tmp_path, work):
    assert HISTORY_DAYS == 30
    repository = new_repository(tmp_path / "edges")
    commit(repository, "long_ago.py", TODAY - timedelta(days=40))
    commit(repository, "outside.py", TODAY - timedelta(days=31))
    commit(repository, "inside.py", TODAY - timedelta(days=29))
    commit(repository, "latest.py", TODAY - timedelta(days=2))
    with working_copy(LocalFolder(repository), "main", TODAY, temp_root=work) as copy:
        # The commit right before the window comes too, so the first commit
        # of the window has a parent and its changes can be told apart.
        assert subjects(copy.root) == ["add latest.py", "add inside.py", "add outside.py"]


@pytest.mark.parametrize("kind", ["url", "folder"])
def test_the_copy_has_the_branch_and_only_recent_history(origin, work, kind):
    source = GitUrl(origin.as_uri()) if kind == "url" else LocalFolder(origin)
    with working_copy(source, "main", TODAY, temp_root=work) as copy:
        assert sorted(path.name for path in copy.root.glob("*.py")) == ["old.py", "recent.py"]
        assert copy.head == git(origin, "rev-parse", "main")
        assert subjects(copy.root) == ["add recent.py", "add old.py"]


def test_the_configured_branch_is_used(origin, work):
    with working_copy(LocalFolder(origin), "dev", TODAY, temp_root=work) as copy:
        assert (copy.root / "dev_only.py").is_file()
        assert copy.head == git(origin, "rev-parse", "dev")


def test_a_quiet_branch_still_gives_its_last_commit(tmp_path, work):
    repository = new_repository(tmp_path / "quiet")
    commit(repository, "first.py", date(2026, 1, 5))
    commit(repository, "second.py", date(2026, 2, 5))
    with working_copy(LocalFolder(repository), "main", TODAY, temp_root=work) as copy:
        assert subjects(copy.root) == ["add second.py"]
        assert (copy.root / "first.py").is_file()


def test_the_target_is_left_untouched(origin, work):
    before = (git(origin, "for-each-ref"), git(origin, "status", "--porcelain"), git(origin, "rev-parse", "HEAD"))
    with working_copy(LocalFolder(origin), "dev", TODAY, temp_root=work):
        pass
    after = (git(origin, "for-each-ref"), git(origin, "status", "--porcelain"), git(origin, "rev-parse", "HEAD"))
    assert after == before


def test_the_copy_is_removed_at_the_end(origin, work):
    with working_copy(LocalFolder(origin), "main", TODAY, temp_root=work) as copy:
        assert copy.root.is_dir()
    assert not copy.root.exists()
    assert list(work.iterdir()) == []


def test_the_copy_is_removed_when_the_run_fails(origin, work):
    with pytest.raises(RuntimeError, match="check crashed"):
        with working_copy(LocalFolder(origin), "main", TODAY, temp_root=work):
            raise RuntimeError("check crashed")
    assert list(work.iterdir()) == []


def test_a_missing_branch_is_reported_and_leaves_nothing(origin, work):
    with pytest.raises(WorkspaceError, match="no-such-branch"):
        with working_copy(LocalFolder(origin), "no-such-branch", TODAY, temp_root=work):
            pytest.fail("the block must not run without a copy")
    assert list(work.iterdir()) == []


def test_a_missing_folder_is_reported(tmp_path, work):
    with pytest.raises(WorkspaceError, match="not found"):
        with working_copy(LocalFolder(tmp_path / "nowhere"), "main", TODAY, temp_root=work):
            pytest.fail("the block must not run without a copy")
    assert list(work.iterdir()) == []


def test_a_folder_that_is_not_a_repository_is_reported(tmp_path, work):
    plain = tmp_path / "plain"
    plain.mkdir()
    with pytest.raises(WorkspaceError, match="could not copy"):
        with working_copy(LocalFolder(plain), "main", TODAY, temp_root=work):
            pytest.fail("the block must not run without a copy")
    assert list(work.iterdir()) == []


def test_missing_git_is_reported(origin, work, monkeypatch):
    monkeypatch.setattr(git_tool.shutil, "which", lambda name: None)
    with pytest.raises(WorkspaceError, match="git was not found"):
        with working_copy(LocalFolder(origin), "main", TODAY, temp_root=work):
            pytest.fail("the block must not run without a copy")


def spy_on_git(monkeypatch):
    calls = []
    real_run = subprocess.run

    def spy(args, **options):
        calls.append((args, options))
        return real_run(args, **options)

    monkeypatch.setattr(subprocess, "run", spy)
    return calls


def clone_call(calls):
    [call] = [call for call in calls if "clone" in call[0]]
    return call


def test_git_runs_without_prompts_or_downloads_it_does_not_need(monkeypatch, origin, work):
    calls = spy_on_git(monkeypatch)
    with working_copy(GitUrl(origin.as_uri()), "main", TODAY, temp_root=work):
        pass
    clone_args, options = clone_call(calls)
    assert options["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert options["env"]["GCM_INTERACTIVE"] == "never"
    assert options["env"]["GIT_LFS_SKIP_SMUDGE"] == "1"
    assert "BatchMode=yes" in options["env"]["GIT_SSH_COMMAND"]
    assert options["stdin"] == subprocess.DEVNULL
    assert options["timeout"] > 0
    assert "protocol.ext.allow=never" in clone_args
    assert clone_args[-3] == "--"
    for _, call_options in calls:
        assert call_options.get("shell") in (None, False)
        # Output goes to files, not pipes: a pipe held open by a process git
        # started would keep a timed-out run waiting.
        assert call_options["stdout"] is not subprocess.PIPE
        assert call_options["stderr"] is not subprocess.PIPE


def test_the_users_own_ssh_command_is_kept(monkeypatch, origin, work):
    monkeypatch.setenv("GIT_SSH_COMMAND", "ssh -i my_key")
    calls = spy_on_git(monkeypatch)
    with working_copy(GitUrl(origin.as_uri()), "main", TODAY, temp_root=work):
        pass
    assert clone_call(calls)[1]["env"]["GIT_SSH_COMMAND"] == "ssh -i my_key"


def test_an_ssh_command_in_the_git_settings_is_kept(monkeypatch, origin, work, plain_git_settings):
    plain_git_settings.write_text("[core]\n\tsshCommand = ssh -i my_key\n", encoding="utf-8")
    calls = spy_on_git(monkeypatch)
    with working_copy(GitUrl(origin.as_uri()), "main", TODAY, temp_root=work):
        pass
    assert "GIT_SSH_COMMAND" not in clone_call(calls)[1]["env"]


def test_a_git_that_takes_too_long_is_reported(monkeypatch, origin, work):
    def too_slow(args, **options):
        raise subprocess.TimeoutExpired(args, options["timeout"])

    monkeypatch.setattr(subprocess, "run", too_slow)
    with pytest.raises(WorkspaceError, match="seconds"):
        with working_copy(LocalFolder(origin), "main", TODAY, temp_root=work):
            pytest.fail("the block must not run without a copy")
    assert list(work.iterdir()) == []


def test_the_ssh_setting_of_the_folder_tychoscope_starts_in_is_ignored(monkeypatch, origin, work):
    git(origin, "config", "core.sshCommand", "ssh -i repo_key")
    monkeypatch.chdir(origin)
    calls = spy_on_git(monkeypatch)
    with working_copy(GitUrl(origin.as_uri()), "main", TODAY, temp_root=work):
        pass
    assert "BatchMode=yes" in clone_call(calls)[1]["env"]["GIT_SSH_COMMAND"]


def test_a_failed_clone_is_not_tried_twice(monkeypatch, origin, work):
    calls = spy_on_git(monkeypatch)
    with pytest.raises(WorkspaceError):
        with working_copy(LocalFolder(origin), "no-such-branch", TODAY, temp_root=work):
            pass
    assert len([call for call in calls if "clone" in call[0]]) == 1


def test_a_copy_that_cannot_be_removed_does_not_hide_the_real_error(monkeypatch, origin, work):
    def refuse(path, **options):
        raise PermissionError("file in use")

    monkeypatch.setattr(workspace.shutil, "rmtree", refuse)
    with pytest.raises(RuntimeError, match="check crashed") as error:
        with working_copy(LocalFolder(origin), "main", TODAY, temp_root=work):
            raise RuntimeError("check crashed")
    assert any("could not be removed" in note for note in error.value.__notes__)


def test_a_copy_that_cannot_be_removed_is_reported(monkeypatch, origin, work):
    def refuse(path, **options):
        raise PermissionError("file in use")

    monkeypatch.setattr(workspace.shutil, "rmtree", refuse)
    with pytest.raises(WorkspaceError, match="could not be removed"):
        with working_copy(LocalFolder(origin), "main", TODAY, temp_root=work):
            pass


def test_read_only_files_are_removed(work):
    folder = work / "copy"
    folder.mkdir()
    locked = folder / "object"
    locked.write_text("data", encoding="utf-8")
    locked.chmod(0o444)
    workspace._remove(folder)
    assert not folder.exists()


def test_only_removals_are_retried():
    with pytest.raises(OSError, match="not a removal"):
        workspace._make_writable_and_retry(os.open, ".", OSError("not a removal"))


def test_a_temporary_folder_is_removed_at_the_end_and_after_an_error(work):
    with workspace.temporary_folder(work) as folder:
        (folder / "file").write_text("x", encoding="utf-8")
    with pytest.raises(RuntimeError):
        with workspace.temporary_folder(work) as folder:
            raise RuntimeError("stop")
    assert list(work.iterdir()) == []


# What the nightly run asks before cloning, and what the suggestion reads


def test_the_last_commit_of_a_branch_is_told_without_cloning(origin):
    assert workspace.remote_head(LocalFolder(origin), "main") == git(origin, "rev-parse", "main")
    assert workspace.remote_head(LocalFolder(origin), "dev") == git(origin, "rev-parse", "dev")


def test_a_branch_that_does_not_exist_has_no_last_commit(origin):
    assert workspace.remote_head(LocalFolder(origin), "nope") is None


def test_a_source_that_cannot_be_asked_gives_a_clear_error(tmp_path):
    with pytest.raises(WorkspaceError, match="could not ask"):
        workspace.remote_head(GitUrl((tmp_path / "missing").as_uri()), "main")


def test_churn_counts_the_commits_of_the_window_that_changed_each_file(tmp_path, work):
    origin = new_repository(tmp_path / "busy")
    write_and_commit(origin, {"old.py": "1\n", "both.py": "1\n"}, "before the window", OLD)
    write_and_commit(origin, {"both.py": "2\n", "é.py": "1\n"}, "first", RECENT)
    write_and_commit(origin, {"both.py": "3\n"}, "second", RECENT)
    with working_copy(LocalFolder(origin), "main", TODAY, temp_root=work) as copy:
        assert workspace.file_churn(copy.root, TODAY) == {"both.py": 2, "é.py": 1}


def test_a_branch_quiet_for_the_whole_window_has_no_churn(origin, work):
    with working_copy(LocalFolder(origin), "main", date(2027, 6, 1), temp_root=work) as copy:
        assert workspace.file_churn(copy.root, date(2027, 6, 1)) == {}
