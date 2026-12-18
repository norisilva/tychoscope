"""Security of the code, by bandit, read only.

Bandit parses each file and never runs it. Tychoscope hands it the file
list, so links are not followed and the same folders are skipped as in
every check.

Tychoscope watches from outside, so the target cannot switch it off:

- The target's own bandit settings, such as ``.bandit`` or
  ``[tool.bandit]``, are not read; the settings come from the target
  configuration.
- ``# nosec`` marks are ignored unless ``honor_nosec = true``. A finding
  the team will not fix is accepted through Tychoscope, with a reason and
  an end date.

No quoted text from the code reaches a finding, since bandit quotes what
it found, a hard-coded password included: a message is cut at its first
quote. When one of bandit's own tests breaks on a file, that file was not
fully checked, and a ``bandit.incomplete`` finding says so.

    [targets.app.settings.bandit]
    exclude = ["tests"]        # folders, relative to the repository
    skip = ["B101"]            # bandit test ids
    min_confidence = "medium"  # low, medium or high; low by default
    honor_nosec = false
"""

from __future__ import annotations

import hashlib
import logging
import re
import sys
from collections import Counter
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from bandit.core import config as bandit_config
from bandit.core import constants as bandit_constants
from bandit.core import manager as bandit_manager

from ..addons import AddonContext
from ..core.findings import Category, Finding, Severity
from .files import python_files
from ..addon_settings import AddonSettingsError, folders, is_list, refuse_unknown

RULE_PREFIX = "bandit."
UNREADABLE_RULE = f"{RULE_PREFIX}unreadable"
INCOMPLETE_RULE = f"{RULE_PREFIX}incomplete"
SEVERITIES = {"LOW": Severity.LOW, "MEDIUM": Severity.MEDIUM, "HIGH": Severity.HIGH}
CONFIDENCES = {"low": bandit_constants.LOW, "medium": bandit_constants.MEDIUM, "high": bandit_constants.HIGH}
SETTINGS_KEYS = frozenset({"exclude", "skip", "min_confidence", "honor_nosec"})

TEST_ID = re.compile(r"B\d{3}")
QUOTED = re.compile(r"""(?:[rbuf]{0,2})("(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')""", re.IGNORECASE)
NUMBER = re.compile(r"\b\d[\w.]*")
HIDDEN = "'***'"
BROKEN_TEST = re.compile(r"Bandit internal error running: (?P<test>\w+) on file (?P<file>.+?) at line (?P<line>\d+): ")


class BanditSettingsError(AddonSettingsError):
    """The bandit settings cannot be used, and the message says where."""


@dataclass(frozen=True)
class BanditSettings:
    exclude: tuple[str, ...] = ()
    skip: tuple[str, ...] = ()
    min_confidence: str = "low"
    honor_nosec: bool = False


class BanditCheck:
    """The built-in security check."""

    tychoscope_api = 1

    def run(self, context: AddonContext) -> list[Finding]:
        return scan(context.root, parse_settings(context.settings))


def parse_settings(settings: Mapping[str, Any]) -> BanditSettings:
    """Read the ``bandit`` table of a target configuration."""
    where = "settings.bandit"
    refuse_unknown(settings, SETTINGS_KEYS, where, BanditSettingsError)
    skip = settings.get("skip", ())
    if not is_list(skip) or not all(isinstance(test, str) and TEST_ID.fullmatch(test) for test in skip):
        raise BanditSettingsError(f"{where}.skip: must be a list of bandit test ids, such as B101")
    confidence = settings.get("min_confidence", "low")
    if confidence not in CONFIDENCES:
        raise BanditSettingsError(f"{where}.min_confidence: must be one of {sorted(CONFIDENCES)}")
    honor_nosec = settings.get("honor_nosec", False)
    if not isinstance(honor_nosec, bool):
        raise BanditSettingsError(f"{where}.honor_nosec: must be true or false")
    return BanditSettings(
        exclude=folders(settings.get("exclude", ()), f"{where}.exclude", BanditSettingsError),
        skip=tuple(skip),
        min_confidence=confidence,
        honor_nosec=honor_nosec,
    )


def scan(root: Path, settings: BanditSettings) -> list[Finding]:
    """Run bandit over the Python files of ``root`` and return its findings."""
    files = {str(file.path): file for file in python_files(root, settings.exclude)}
    manager = bandit_manager.BanditManager(
        bandit_config.BanditConfig(),  # built-in defaults: the target's own settings are never read
        "file",
        quiet=True,
        profile={"exclude": list(settings.skip)},
        ignore_nosec=not settings.honor_nosec,
    )
    manager.files_list = sorted(files)
    with _bandit_errors() as errors:
        manager.run_tests()
    issues = manager.get_issue_list(sev_level=bandit_constants.LOW, conf_level=CONFIDENCES[settings.min_confidence])
    findings = _findings(issues, files)
    findings += [_unreadable(files[name].relative) for name, _reason in manager.get_skipped() if name in files]
    findings += _incomplete(errors, files)
    return sorted(findings, key=lambda finding: (finding.path, finding.line, finding.rule, finding.fingerprint))


def _findings(issues: list[Any], files: Mapping[str, Any]) -> list[Finding]:
    """Turn bandit issues into findings whose id survives a moved line.

    The fingerprint is a digest of the flagged line, with quoted text
    blanked out, plus the order among equal lines of the same file.
    """
    seen: Counter[tuple[str, str, str]] = Counter()
    findings = []
    lines_of: dict[str, list[str]] = {}
    for issue in sorted(issues, key=lambda issue: (issue.fname, issue.lineno, issue.test_id)):
        file = files[issue.fname]
        lines = lines_of.setdefault(issue.fname, _lines(file.path))
        digest = _digest(lines[issue.lineno - 1] if 0 < issue.lineno <= len(lines) else "")
        seen[(issue.test_id, file.relative, digest)] += 1
        findings.append(
            Finding(
                rule=f"{RULE_PREFIX}{issue.test_id}",
                fingerprint=f"{file.relative}#{digest}#{seen[(issue.test_id, file.relative, digest)]}",
                category=Category.SECURITY,
                severity=SEVERITIES.get(issue.severity, Severity.LOW),
                path=file.relative,
                line=issue.lineno,
                message=_message(issue),
            )
        )
    return findings


def _lines(path: Path) -> list[str]:
    """The lines as bandit and Python count them: split on line ends only.

    ``str.splitlines`` would also split on form feeds and other separators,
    and the digest would then read the wrong line.
    """
    return [line.decode("utf-8", errors="replace") for line in path.read_bytes().splitlines()]


def _digest(line: str) -> str:
    """Digest of the line's shape, with quoted text and numbers blanked."""
    normalized = " ".join(NUMBER.sub("0", QUOTED.sub("''", line)).split())
    return hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:16]


def _message(issue: Any) -> str:
    cwe = f", CWE-{issue.cwe.id}" if issue.cwe.id else ""
    return f"{issue.test_id} {issue.test}{cwe}: {_without_quotes(issue.text)}"


def _without_quotes(text: str) -> str:
    """Cut the text at its first quote.

    Bandit puts found values between quotes without escaping them, so a
    value holding a quote would slip past any attempt to match the pair.
    """
    cut = min((index for index in (text.find("'"), text.find('"')) if index >= 0), default=-1)
    return text if cut < 0 else f"{text[:cut]}{HIDDEN}"


@contextmanager
def _bandit_errors() -> Iterator[list[str]]:
    """Keep bandit off the console and collect the errors it reports.

    While the block runs, bandit's records go to a list instead of to any
    handler of the application, since they can quote the target's code.
    The logger's own level is set too, so an application that silences
    logging does not silence the findings. Scans run one at a time: the
    logger is shared by the whole process.
    """
    logger = logging.getLogger("bandit")
    errors: list[str] = []
    handler = _Collector(errors)
    level, propagate = logger.level, logger.propagate
    logger.addHandler(handler)
    logger.setLevel(logging.ERROR)
    logger.propagate = False
    try:
        yield errors
    finally:
        logger.removeHandler(handler)
        logger.setLevel(level)
        logger.propagate = propagate


class _Collector(logging.Handler):
    def __init__(self, errors: list[str]) -> None:
        super().__init__(level=logging.ERROR)
        self._errors = errors

    def emit(self, record: logging.LogRecord) -> None:
        self._errors.append(record.getMessage())


def _incomplete(errors: list[str], files: Mapping[str, Any]) -> list[Finding]:
    """One finding per file and bandit test that broke on it."""
    broken: dict[tuple[str, str], int] = {}
    for error in errors:
        match = BROKEN_TEST.match(error)
        if match and match["file"] in files:
            broken.setdefault((files[match["file"]].relative, match["test"]), int(match["line"]))
    return [
        Finding(
            rule=INCOMPLETE_RULE,
            fingerprint=f"{path}#{test}",
            category=Category.SECURITY,
            severity=Severity.MEDIUM,
            path=path,
            line=line,
            message=f"bandit's test {test} broke on this file, so the file was not checked by that test",
        )
        for (path, test), line in broken.items()
    ]


def _unreadable(path: str) -> Finding:
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    return Finding(
        rule=UNREADABLE_RULE,
        fingerprint=path,
        category=Category.SECURITY,
        severity=Severity.HIGH,
        path=path,
        line=1,
        message=f"{path} could not be opened, parsed or scanned by bandit under Python {version}, so it was not checked",
    )
