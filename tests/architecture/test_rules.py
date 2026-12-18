"""The architecture rules catch what they must and nothing else.

A rule that never fails guards nothing, so every rule is proven here
against a planted violation before it is trusted on the real package.
"""

import pytest

from tests.architecture.rules import (
    PROCESS_ALLOWED_PATHS,
    core_violations,
    platform_violations,
    process_violations,
    scan_core,
    scan_platform,
    scan_process,
)


@pytest.mark.parametrize(
    "source",
    [
        "import os",
        "import os.path",
        "from pathlib import Path",
        "import shutil",
        "import tempfile",
        "import glob",
        "import io",
        "import socket",
        "import ssl",
        "from urllib.request import urlopen",
        "import http.client",
        "import subprocess",
        "import subprocess as sp",
        "from subprocess import run",
        "import multiprocessing",
        "import threading",
        "import asyncio",
        "import time",
        "import sched",
        "import random",
        "import secrets",
        "import sys",
        "import importlib",
        "import logging",
        "import uuid",
        "import sqlite3",
        "import requests",
    ],
)
def test_core_accepts_only_allowed_modules(source):
    assert core_violations(source, "core/model.py")


@pytest.mark.parametrize(
    "source",
    [
        "open('report.md')",
        "print('hello')",
        "input()",
        "__import__('os')",
        "from datetime import datetime\nnow = datetime.now()",
        "import datetime\nnow = datetime.datetime.now()",
        "from datetime import datetime\nnow = datetime.utcnow()",
        "from datetime import date\ntoday = date.today()",
    ],
)
def test_core_rejects_disk_clock_console_and_dynamic_import_calls(source):
    assert core_violations(source, "core/model.py")


@pytest.mark.parametrize(
    "source",
    [
        "from __future__ import annotations",
        "from dataclasses import dataclass",
        "from enum import Enum",
        "from datetime import datetime\nstamp = datetime(2026, 12, 17)",
        "import hashlib\ndigest = hashlib.sha256(b'x').hexdigest()",
        "import json\ntext = json.dumps({})",
        "import unicodedata",
        "finding.open()",
        "report.print_summary()",
        "from . import baseline",
        "from .baseline import Baseline",
        "from tychoscope.core.baseline import Baseline",
    ],
)
def test_core_accepts_pure_code(source):
    assert core_violations(source, "core/model.py") == []


@pytest.mark.parametrize(
    "source",
    [
        "from .. import adapters",
        "from ..adapters import fs",
        "from ..report.markdown import render",
        "from tychoscope.adapters import fs",
        "import tychoscope.cli",
    ],
)
def test_core_cannot_reach_the_rest_of_the_package(source):
    assert core_violations(source, "core/model.py")


def test_relative_import_inside_a_core_subpackage_stays_in_core():
    assert core_violations("from ..findings import Finding", "core/loop/states.py") == []
    assert core_violations("from ...adapters import fs", "core/loop/states.py")


def test_violation_points_to_file_and_line():
    [violation] = core_violations("x = 1\nimport subprocess\n", "core/model.py")
    assert violation.path == "core/model.py"
    assert violation.line == 2
    assert "subprocess" in violation.reason


@pytest.mark.parametrize(
    "source",
    [
        "import winreg",
        "import msvcrt",
        "import _winapi",
        "import winsound",
        "import nt",
        "import win32api",
        "import pywintypes",
        "import ctypes",
        "from ctypes import windll",
        "import posix",
        "import fcntl",
        "import termios",
        "import pty",
        "import tty",
        "import resource",
        "import curses",
        "import syslog",
    ],
)
def test_platform_modules_are_flagged(source):
    assert platform_violations(source, "checks/contracts.py")


def test_portable_code_is_not_flagged_as_platform():
    assert platform_violations("import sys\nimport pathlib", "checks/contracts.py") == []


def _write(root, relative, text):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_scan_core_reads_only_the_core_and_reports_posix_paths(tmp_path):
    _write(tmp_path, "core/loop/states.py", "import os\n")
    _write(tmp_path, "adapters/fs.py", "import os\n")
    [violation] = scan_core(tmp_path)
    assert violation.path == "core/loop/states.py"


def test_scan_platform_exempts_only_the_platform_adapters(tmp_path):
    _write(tmp_path, "adapters/platform/windows.py", "import winreg\n")
    _write(tmp_path, "adapters/fs.py", "import winreg\n")
    [violation] = scan_platform(tmp_path)
    assert violation.path == "adapters/fs.py"


@pytest.mark.parametrize(
    "source",
    [
        "import subprocess",
        "import subprocess as sp",
        "from subprocess import run",
        "import multiprocessing",
        "from concurrent.futures import ProcessPoolExecutor",
        "import pty",
    ],
)
def test_starting_processes_is_flagged_outside_the_allowed_modules(source):
    assert process_violations(source, "checks/contracts.py")


def test_the_allowed_modules_may_use_subprocess():
    allowed = min(PROCESS_ALLOWED_PATHS)
    assert process_violations("import subprocess\nsubprocess.run(['git'])", allowed) == []


@pytest.mark.parametrize(
    "source",
    [
        "import os\nos.system('git status')",
        "import os\nos.popen('git status')",
        "import os\nos.execv('/bin/git', ['git'])",
        "import os\nos.spawnl(0, 'git')",
        "import os\nos.startfile('report.md')",
        "from os import system\nsystem('git status')",
    ],
)
def test_shell_and_raw_process_calls_are_flagged_everywhere(source):
    allowed = min(PROCESS_ALLOWED_PATHS)
    assert process_violations(source, allowed)


@pytest.mark.parametrize("value", ["True", "1", "use_shell", "not False"])
def test_shell_argument_is_flagged_unless_literally_false(value):
    allowed = min(PROCESS_ALLOWED_PATHS)
    source = f"import subprocess\nsubprocess.run(['git'], shell={value})"
    assert process_violations(source, allowed)


def test_shell_false_is_accepted():
    allowed = min(PROCESS_ALLOWED_PATHS)
    source = "import subprocess\nsubprocess.run(['git'], shell=False)"
    assert process_violations(source, allowed) == []


def test_ordinary_calls_named_like_process_calls_are_not_flagged():
    source = "report.system('x')\nsettings.startfile = 1\nrun(['a'])"
    assert process_violations(source, "checks/contracts.py") == []


def test_scan_process_reads_the_whole_package(tmp_path):
    allowed = min(PROCESS_ALLOWED_PATHS)
    _write(tmp_path, allowed, "import subprocess\n")
    _write(tmp_path, "checks/contracts.py", "import subprocess\n")
    _write(tmp_path, "core/model.py", "import os\nos.system('x')\n")
    violations = scan_process(tmp_path)
    assert [v.path for v in violations] == ["checks/contracts.py", "core/model.py"]
