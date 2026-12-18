"""Git, run the one way Tychoscope allows.

Git runs without a shell, without prompts and with a time limit, so a
nightly run never waits for someone at the keyboard. This is the only
module that starts other processes.

Known limit: the time limit stops git itself. A process git started, such
as ssh, may outlive it and keep files open. Stopping the whole process
tree belongs to the platform adapters.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import BinaryIO

GIT_TIMEOUT_SECONDS = 900

# Settings for every git call: no transport helpers that run commands, and
# long paths on Windows.
GIT_SETTINGS = ("-c", "protocol.ext.allow=never", "-c", "core.longpaths=true")

# The environment adds these: never ask for a password at the terminal or
# in a window, and never download large files the checks do not read.
GIT_ENVIRONMENT = {
    "GIT_TERMINAL_PROMPT": "0",
    "GCM_INTERACTIVE": "never",
    "GIT_LFS_SKIP_SMUDGE": "1",
}

# ssh asks at the console, not through git, about unknown hosts and key
# passphrases. Unless the user chose an ssh command, it runs in batch mode
# and fails instead of waiting.
BATCH_SSH_COMMAND = "ssh -o BatchMode=yes"

# Variables that carry settings into git besides the settings files.
SETTING_VARIABLES = ("GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT")
SETTING_VARIABLE_PREFIXES = ("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_")


class GitError(Exception):
    """Git could not be found, started or finished well; the message says why."""


@dataclass(frozen=True)
class Git:
    executable: str
    environment: Mapping[str, str]

    @classmethod
    def find(cls) -> Git:
        """Find git on the PATH and prepare the environment it runs in.

        Variables that tie git to one repository, such as ``GIT_DIR`` set by
        a hook Tychoscope was started from, are left out, as git itself
        does on entering another repository. Otherwise every command would
        act on the caller's repository instead of the target.
        """
        executable = shutil.which("git")
        if executable is None:
            raise GitError("git was not found; install git and put it on the PATH")
        inherited = cls(executable, {**os.environ, **GIT_ENVIRONMENT})
        local = set(inherited.run("rev-parse", "--local-env-vars").split())
        return cls(executable, {name: value for name, value in inherited.environment.items() if name not in local})

    def for_remote(self) -> Git:
        """The same git, made to fail rather than wait when ssh would ask something."""
        chosen = "GIT_SSH" in self.environment or "GIT_SSH_COMMAND" in self.environment
        if chosen or self.user_setting("core.sshCommand"):
            return self
        return Git(self.executable, {**self.environment, "GIT_SSH_COMMAND": BATCH_SSH_COMMAND})

    def with_environment(self, variables: Mapping[str, str]) -> Git:
        """The same git, with these variables added to its environment."""
        return Git(self.executable, {**self.environment, **variables})

    def without_user_settings(self) -> Git:
        """The same git, blind to the settings of the user and the machine.

        For commands that only read a local repository, where a setting such
        as colours or a list of commits for blame to skip would change or
        break what is read. Never for commands that reach a remote: those
        need the user's credentials and proxies.
        """
        environment = {
            name: value
            for name, value in self.environment.items()
            if name not in SETTING_VARIABLES and not name.startswith(SETTING_VARIABLE_PREFIXES)
        }
        return Git(self.executable, {**environment, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"})

    def run(self, *args: str, accept: Collection[int] = (0,)) -> str:
        """Run git and return what it printed.

        An exit code outside ``accept`` is an error. Output goes to
        temporary files, not pipes: a process git started, such as ssh,
        could hold a pipe open and keep a timed-out run waiting.
        """
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            try:
                result = subprocess.run(
                    [self.executable, *GIT_SETTINGS, *args],
                    env=dict(self.environment),
                    stdin=subprocess.DEVNULL,
                    stdout=output,
                    stderr=errors,
                    timeout=GIT_TIMEOUT_SECONDS,
                    shell=False,
                )
            except subprocess.TimeoutExpired as error:
                raise GitError(f"git took more than {GIT_TIMEOUT_SECONDS} seconds and was stopped") from error
            except OSError as error:
                raise GitError(f"git could not be started: {error}") from error
            if result.returncode not in accept:
                raise GitError(_read(errors).strip() or f"git ended with code {result.returncode}")
            return _read(output)

    def user_setting(self, name: str) -> str:
        """Read a setting of the user or the machine, never of a repository.

        Tychoscope may start inside some repository, whose settings must not
        change how targets are read.
        """
        for scope in ("--global", "--system"):
            try:
                value = self.run("config", scope, "--get", name).strip()
            except GitError:
                continue  # git config ends with an error when the setting is absent
            if value:
                return value
        return ""


def _read(file: BinaryIO) -> str:
    file.seek(0)
    return file.read().decode("utf-8", errors="replace")
