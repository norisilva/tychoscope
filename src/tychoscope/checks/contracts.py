"""Layer contracts: rules over the import graph, written in the configuration.

Two kinds of rule:

- ``forbidden``: modules under ``from`` (minus ``except_from``) must not
  import anything under ``to``. ``from = ["*"]`` means every module of the
  repository.
- ``independent``: none of the ``modules`` may import another of them.

A name such as ``lib`` covers ``lib`` and everything under it, never
``library``. A name of the repository that matches no module, in ``from``,
``modules`` or ``to``, is a mistake and stops the check, unless it is
listed in ``absent_ok``: the rule then starts on its own the day the
module appears. A name outside the repository, such as ``PySide6`` in
``to``, cannot be checked this way: Tychoscope never installs the target,
so a typo there goes unnoticed.

A file that cannot be parsed, such as one written for a newer Python than
the one running Tychoscope, is itself a finding: its imports were not
checked, so its violations must not pass for fixed.

    [[targets.app.settings.contracts.rules]]
    id = "C1"
    name = "lib does not import apps"
    kind = "forbidden"
    from = ["lib"]
    to = ["apps"]
"""

from __future__ import annotations

import re
import sys
from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from ..addons import AddonContext
from ..core.findings import Category, Finding, Severity
from .imports import ImportGraph, scan_imports

RULE_PREFIX = "contracts."
UNREADABLE_RULE = "unreadable"
ANY_MODULE = "*"
SEVERITIES = {"low": Severity.LOW, "medium": Severity.MEDIUM, "high": Severity.HIGH}
DEFAULT_SEVERITY = "medium"

RULE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*")
MODULE_NAME = re.compile(r"[A-Za-z_][\w-]*(\.[A-Za-z_][\w-]*)*")

SETTINGS_KEYS = frozenset({"rules", "source_roots", "exclude"})
COMMON_KEYS = frozenset({"id", "name", "kind", "severity", "absent_ok"})
KIND_KEYS = {
    "forbidden": COMMON_KEYS | {"from", "except_from", "to"},
    "independent": COMMON_KEYS | {"modules"},
}


class ContractSettingsError(ValueError):
    """The contract settings cannot be used, and the message says where."""


@dataclass(frozen=True)
class Rule(ABC):
    id: str
    name: str
    severity: Severity
    absent_ok: frozenset[str]

    @property
    @abstractmethod
    def names(self) -> tuple[str, ...]:
        """Every module name the rule mentions; ``absent_ok`` must be among them."""

    @abstractmethod
    def required(self, tops: frozenset[str]) -> tuple[str, ...]:
        """The names that must match a module, given the repository's top names."""

    @abstractmethod
    def broken_by(self, importer: str, imported: str) -> bool:
        """Whether ``importer`` importing ``imported`` breaks this rule."""


@dataclass(frozen=True)
class ForbiddenRule(Rule):
    sources: tuple[str, ...]
    exceptions: tuple[str, ...]
    targets: tuple[str, ...]

    @property
    def names(self) -> tuple[str, ...]:
        return (*(name for name in self.sources if name != ANY_MODULE), *self.targets)

    def required(self, tops: frozenset[str]) -> tuple[str, ...]:
        internal_targets = (name for name in self.targets if name.split(".")[0] in tops)
        return (*(name for name in self.sources if name != ANY_MODULE), *internal_targets)

    def broken_by(self, importer: str, imported: str) -> bool:
        return (
            _under_any(importer, self.sources)
            and not _under_any(importer, self.exceptions)
            and _under_any(imported, self.targets)
        )


@dataclass(frozen=True)
class IndependenceRule(Rule):
    modules: tuple[str, ...]

    @property
    def names(self) -> tuple[str, ...]:
        return self.modules

    def required(self, tops: frozenset[str]) -> tuple[str, ...]:
        return self.modules

    def broken_by(self, importer: str, imported: str) -> bool:
        source = _owner(importer, self.modules)
        target = _owner(imported, self.modules)
        return source is not None and target is not None and source != target


@dataclass(frozen=True)
class ContractSettings:
    rules: tuple[Rule, ...]
    scan_options: Mapping[str, tuple[str, ...]] = field(default_factory=dict)


class ContractsCheck:
    """The built-in check of layer contracts."""

    tychoscope_api = 1

    def run(self, context: AddonContext) -> list[Finding]:
        settings = parse_settings(context.settings)
        graph = scan_imports(context.root, **settings.scan_options)
        return find_violations(graph, settings.rules)


def find_violations(graph: ImportGraph, rules: Iterable[Rule]) -> list[Finding]:
    """Return one finding per rule and import that breaks it, plus one per unreadable file.

    The fingerprint names the importing file, not its module, so two files
    with the same module name never merge.
    """
    rules = tuple(rules)
    for rule in rules:
        _check_required_names(rule, graph)
    findings = [
        Finding(
            rule=f"{RULE_PREFIX}{rule.id}",
            fingerprint=f"{item.path}->{item.imported}",
            category=Category.ARCHITECTURE,
            severity=rule.severity,
            path=item.path,
            line=item.line,
            message=f"{item.importer} imports {item.imported}, which breaks {rule.id}: {rule.name}",
        )
        for rule in rules
        for item in graph.imports
        if rule.broken_by(item.importer, item.imported)
    ]
    findings += [_unreadable(path) for path in graph.unreadable]
    return sorted(findings, key=lambda finding: (finding.rule, finding.path, finding.line, finding.fingerprint))


def _unreadable(path: str) -> Finding:
    version = f"{sys.version_info.major}.{sys.version_info.minor}"
    return Finding(
        rule=f"{RULE_PREFIX}{UNREADABLE_RULE}",
        fingerprint=path,
        category=Category.ARCHITECTURE,
        severity=Severity.HIGH,
        path=path,
        line=1,
        message=f"{path} could not be opened or parsed by Python {version}, so its imports were not checked against any contract",
    )


def parse_settings(settings: Mapping[str, Any]) -> ContractSettings:
    """Read the ``contracts`` table of a target configuration."""
    _refuse_unknown(settings, SETTINGS_KEYS, "settings.contracts")
    rules = settings.get("rules")
    if not _is_list(rules) or not rules:
        raise ContractSettingsError("settings.contracts.rules: needs at least one rule")
    parsed = tuple(_rule(rule, f"settings.contracts.rules[{index}]") for index, rule in enumerate(rules))
    ids = [rule.id for rule in parsed]
    repeated = sorted({rule_id for rule_id in ids if ids.count(rule_id) > 1})
    if repeated:
        raise ContractSettingsError(f"settings.contracts.rules: the ids {repeated} are used more than once")
    return ContractSettings(
        rules=parsed,
        scan_options={
            "source_roots": _folders(settings.get("source_roots", ()), "settings.contracts.source_roots"),
            "exclude": _folders(settings.get("exclude", ()), "settings.contracts.exclude"),
        },
    )


def _rule(rule: object, where: str) -> Rule:
    if not isinstance(rule, Mapping):
        raise ContractSettingsError(f"{where}: must be a table")
    kind = rule.get("kind")
    if kind not in KIND_KEYS:
        raise ContractSettingsError(f"{where}.kind: must be one of {sorted(KIND_KEYS)}")
    _refuse_unknown(rule, KIND_KEYS[kind], where)
    rule_id = rule.get("id")
    if not isinstance(rule_id, str) or not RULE_ID.fullmatch(rule_id):
        raise ContractSettingsError(f"{where}.id: required; letters, digits, '-' and '_'")
    if rule_id == UNREADABLE_RULE:
        raise ContractSettingsError(f"{where}.id: {UNREADABLE_RULE!r} is reserved for files that cannot be read")
    name = rule.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ContractSettingsError(f"{where}.name: required, and must be text")
    severity = rule.get("severity", DEFAULT_SEVERITY)
    if severity not in SEVERITIES:
        raise ContractSettingsError(f"{where}.severity: must be one of {sorted(SEVERITIES)}")
    absent_ok = frozenset(_names(rule.get("absent_ok", ()), f"{where}.absent_ok", allow_empty=True))
    common = {"id": rule_id, "name": name, "severity": SEVERITIES[severity], "absent_ok": absent_ok}
    if kind == "forbidden":
        built: Rule = ForbiddenRule(
            **common,
            sources=_names(rule.get("from"), f"{where}.from", allow_any=True),
            exceptions=_names(rule.get("except_from", ()), f"{where}.except_from", allow_empty=True),
            targets=_names(rule.get("to"), f"{where}.to"),
        )
    else:
        built = IndependenceRule(**common, modules=_independent(rule.get("modules"), f"{where}.modules"))
    stray = sorted(absent_ok - set(built.names))
    if stray:
        raise ContractSettingsError(f"{where}.absent_ok: {stray} are not named by the rule")
    return built


def _independent(value: object, where: str) -> tuple[str, ...]:
    modules = _names(value, where)
    if len(modules) < 2:
        raise ContractSettingsError(f"{where}: needs at least two modules")
    for first in modules:
        for second in modules:
            if first != second and _under(second, first):
                raise ContractSettingsError(f"{where}: {second} and {first} overlap; list modules that do not hold each other")
    return modules


def _names(value: object, where: str, *, allow_any: bool = False, allow_empty: bool = False) -> tuple[str, ...]:
    if not _is_list(value) or (not value and not allow_empty):
        raise ContractSettingsError(f"{where}: must be a list of module names")
    for name in value:
        valid = isinstance(name, str) and (MODULE_NAME.fullmatch(name) or (allow_any and name == ANY_MODULE))
        if not valid:
            raise ContractSettingsError(f"{where}: {name!r} is not a module name")
    if len(set(value)) != len(value):
        raise ContractSettingsError(f"{where}: each name may appear only once")
    return tuple(value)


def _folders(value: object, where: str) -> tuple[str, ...]:
    if not _is_list(value):
        raise ContractSettingsError(f"{where}: must be a list of folders relative to the repository")
    for folder in value:
        if not isinstance(folder, str) or not _is_relative_folder(folder):
            raise ContractSettingsError(f"{where}: {folder!r} must be a folder inside the repository, written with '/'")
    return tuple(value)


def _is_relative_folder(folder: str) -> bool:
    parts = PurePosixPath(folder).parts
    return (
        bool(parts)
        and not folder.startswith("/")
        and "\\" not in folder
        and ":" not in folder
        and ".." not in parts
    )


def _check_required_names(rule: Rule, graph: ImportGraph) -> None:
    for name in rule.required(graph.tops):
        if name not in rule.absent_ok and not any(_under(module, name) for module in graph.modules):
            raise ContractSettingsError(
                f"rule {rule.id}: {name} matches no module of the repository; "
                "fix the name, or list it in absent_ok if it does not exist yet"
            )


def _refuse_unknown(table: Mapping[str, object], known: frozenset[str], where: str) -> None:
    unknown = sorted(set(table) - known)
    if unknown:
        raise ContractSettingsError(f"{where}: unknown keys {unknown}; known keys are {sorted(known)}")


def _is_list(value: object) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, str)


def _under(module: str, name: str) -> bool:
    return module == name or module.startswith(f"{name}.")


def _under_any(module: str, names: Sequence[str]) -> bool:
    return any(name == ANY_MODULE or _under(module, name) for name in names)


def _owner(module: str, names: Sequence[str]) -> str | None:
    return next((name for name in names if _under(module, name)), None)
