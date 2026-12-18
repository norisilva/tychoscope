"""Small git repositories for the tests, built on disk with git itself."""

import os
import subprocess

import pytest


def git(folder, *args, when=None):
    env = dict(os.environ)
    if when is not None:
        stamp = f"{when.isoformat()}T12:00:00+0000"
        env.update(GIT_AUTHOR_DATE=stamp, GIT_COMMITTER_DATE=stamp)
    settings = ["-c", "user.name=Test", "-c", "user.email=test@example.invalid", "-c", "commit.gpgsign=false"]
    result = subprocess.run(
        ["git", *settings, "-C", str(folder), *args],
        env=env,
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


def commit(folder, name, when):
    write_and_commit(folder, {name: f"# {name}\n"}, f"add {name}", when)


def write_and_commit(folder, files, message, when):
    """Write ``files``, given as path to text or to ``None`` for removal, and commit them."""
    for name, text in files.items():
        path = folder / name
        if text is None:
            git(folder, "rm", "-q", "--", name)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(text, bytes):
            path.write_bytes(text)
        else:
            path.write_text(text, encoding="utf-8", newline="\n")
        git(folder, "add", "--", name)
    git(folder, "commit", "-q", "--allow-empty", "-m", message, when=when)


def new_repository(folder):
    folder.mkdir()
    git(folder, "init", "-q", "-b", "main")
    return folder


@pytest.fixture(autouse=True)
def plain_git_settings(tmp_path_factory, monkeypatch):
    """Keep the machine's own git settings out of the tests.

    Returns the file that stands for the user's settings, so a test can
    write settings into it.
    """
    empty = tmp_path_factory.mktemp("gitconfig") / "empty"
    empty.write_text("", encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(empty))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.delenv("GIT_SSH", raising=False)
    monkeypatch.delenv("GIT_SSH_COMMAND", raising=False)
    return empty
