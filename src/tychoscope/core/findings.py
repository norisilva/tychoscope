"""What a check observes in one run."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum, IntEnum


class Category(Enum):
    ARCHITECTURE = "architecture"
    SECURITY = "security"
    SECRET = "secret"


class Severity(IntEnum):
    LOW = 1
    MEDIUM = 2
    HIGH = 3


@dataclass(frozen=True)
class Finding:
    """One problem seen by a check in one run.

    ``rule`` and ``fingerprint`` identify the problem across runs, so the
    fingerprint must not contain anything that moves when unrelated code
    changes, such as the line number. ``path``, ``line`` and ``message``
    only describe where and how it was seen this time.
    """

    rule: str
    fingerprint: str
    category: Category
    severity: Severity
    path: str
    line: int
    message: str

    def __post_init__(self) -> None:
        check_identity(self.rule, self.path)

    @property
    def key(self) -> str:
        return f"{self.rule}:{self.fingerprint}"


def check_of(rule: str) -> str:
    """The check a rule belongs to: the part of the rule before the first dot.

    Every check names its rules ``<check>.<rule>``, so a run can tell which
    findings a failed check would have reported.
    """
    return rule.partition(".")[0]


def check_identity(rule: str, path: str) -> None:
    """Refuse values that would make two findings share a key, or one
    finding get two keys on different operating systems."""
    if not rule or ":" in rule:
        raise ValueError(f"a rule must be non-empty and free of ':' to keep keys unique: {rule!r}")
    if "\\" in path:
        raise ValueError(f"paths must be POSIX-style so ids match on every system: {path!r}")
