"""The target configuration, read from TOML.

The file usually lives in a private repository of its own, beside the
tool and never inside a target. It is strict on purpose: an unknown key
is refused, so a typo never silently turns a setting off.

    schema = 1

    [targets.kalmetra]
    source = "https://github.com/norisilva/kalmetra.git"   # or a local folder
    branch = "main"
    checks = ["contracts", "bandit"]
    channel = "git"                                        # optional

    [targets.kalmetra.settings.contracts]                  # one table per add-on
    layers = ["core", "adapters"]

    [targets.kalmetra.report]                              # optional
    language = "pt_BR"                                     # "en" by default
    ascii_only = true                                      # no accents
    suggestions = 3                                        # inherited findings to suggest
"""

from __future__ import annotations

import hashlib
import json
import re
import tomllib
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any
from urllib.parse import urlsplit

CONFIG_SCHEMA = 1
DEFAULT_CHANNEL = "git"

NAME_PATTERN = re.compile(r"[a-z0-9][a-z0-9_-]*")
ALLOWED_SCHEMES = frozenset({"https", "ssh", "file"})
SCP_LIKE_URL = re.compile(r"[^/\\@:]+@(?P<host>[^/\\@:]+):(?!//).+")
SAFE_HOST = re.compile(r"[A-Za-z0-9][\w.-]*")
URL_WITH_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://")
UNSAFE_BRANCH = re.compile(r"^-|[\s\x00-\x1f\x7f]")

NO_SETTINGS: Mapping[str, Any] = MappingProxyType({})

TOP_LEVEL_KEYS = frozenset({"schema", "targets"})
TARGET_KEYS = frozenset({"source", "branch", "checks", "channel", "settings", "report"})
REPORT_KEYS = frozenset({"language", "ascii_only", "suggestions"})
REPORT_LANGUAGES = ("en", "pt_BR")


class ConfigError(ValueError):
    """The configuration cannot be used, and the message says where."""


class UnsupportedConfig(ConfigError):
    """The configuration was written for another version of Tychoscope."""


@dataclass(frozen=True)
class GitUrl:
    url: str

    def __str__(self) -> str:
        return self.url


@dataclass(frozen=True)
class LocalFolder:
    path: Path

    def __str__(self) -> str:
        return str(self.path)


Source = GitUrl | LocalFolder


@dataclass(frozen=True)
class ReportSettings:
    language: str = "en"
    ascii_only: bool = False
    suggestions: int = 3


@dataclass(frozen=True)
class Target:
    name: str
    source: Source
    branch: str
    checks: tuple[str, ...]
    channel: str
    settings: Mapping[str, Mapping[str, Any]]
    report: ReportSettings = ReportSettings()

    def settings_for(self, addon: str) -> Mapping[str, Any]:
        """Return the settings of one add-on, read-only; empty if none."""
        return self.settings.get(addon, NO_SETTINGS)

    def fingerprint(self) -> str:
        """A digest of every setting of the target, to tell when they change.

        Layout and comments of the file do not count; values do.
        """
        fields = {
            "name": self.name,
            "source": str(self.source),
            "branch": self.branch,
            "checks": self.checks,
            "channel": self.channel,
            "settings": self.settings,
            "report": vars(self.report),
        }
        text = json.dumps(fields, sort_keys=True, default=_plain, ensure_ascii=True)
        return hashlib.sha256(text.encode("ascii")).hexdigest()


@dataclass(frozen=True)
class Config:
    targets: tuple[Target, ...]

    def target(self, name: str) -> Target:
        for target in self.targets:
            if target.name == name:
                return target
        known = ", ".join(target.name for target in self.targets)
        raise ConfigError(f"no target named {name!r}; the configuration has: {known}")


def load_config(path: Path) -> Config:
    """Read the configuration file; relative folders are read from its folder."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as error:
        raise ConfigError(f"cannot read the configuration {path}: {error.strerror}") from error
    return parse_config(text, path.parent)


def parse_config(text: str, base_dir: Path) -> Config:
    """Parse configuration text; relative folders are read from ``base_dir``."""
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as error:
        raise ConfigError(f"the configuration is not valid TOML: {error}") from error
    _refuse_unknown_keys(data, TOP_LEVEL_KEYS, "the configuration")
    _check_schema(data.get("schema"))
    targets = data.get("targets")
    if not isinstance(targets, dict) or not targets:
        raise ConfigError("targets: the configuration needs at least one [targets.<name>] table")
    return Config(tuple(_target(name, fields, base_dir) for name, fields in targets.items()))


def _check_schema(schema: object) -> None:
    if type(schema) is not int:
        raise ConfigError(f"schema: must be the whole number {CONFIG_SCHEMA}")
    if schema != CONFIG_SCHEMA:
        raise UnsupportedConfig(f"schema: {schema} is not supported; this Tychoscope reads schema {CONFIG_SCHEMA}")


def _target(name: str, fields: object, base_dir: Path) -> Target:
    where = f"targets.{name}"
    if not NAME_PATTERN.fullmatch(name):
        raise ConfigError(f"{where}: the target name must use lowercase letters, digits, '-' and '_'")
    if not isinstance(fields, dict):
        raise ConfigError(f"{where}: must be a table")
    _refuse_unknown_keys(fields, TARGET_KEYS, where)
    checks = _names(fields.get("checks"), f"{where}.checks")
    channel = _channel(fields.get("channel", DEFAULT_CHANNEL), f"{where}.channel")
    return Target(
        name=name,
        source=parse_source(fields.get("source"), base_dir, f"{where}.source"),
        branch=parse_branch(fields.get("branch"), f"{where}.branch"),
        checks=checks,
        channel=channel,
        settings=_settings(fields.get("settings", {}), {*checks, channel}, f"{where}.settings"),
        report=_report(fields.get("report", {}), f"{where}.report"),
    )


def _report(value: object, where: str) -> ReportSettings:
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: must be a table")
    _refuse_unknown_keys(value, REPORT_KEYS, where)
    default = ReportSettings()
    language = value.get("language", default.language)
    if language not in REPORT_LANGUAGES:
        raise ConfigError(f"{where}.language: must be one of {list(REPORT_LANGUAGES)}")
    ascii_only = value.get("ascii_only", default.ascii_only)
    if type(ascii_only) is not bool:
        raise ConfigError(f"{where}.ascii_only: must be true or false")
    suggestions = value.get("suggestions", default.suggestions)
    if type(suggestions) is not int or suggestions < 0:
        raise ConfigError(f"{where}.suggestions: must be a whole number, 0 or more")
    return ReportSettings(language=language, ascii_only=ascii_only, suggestions=suggestions)


def _refuse_unknown_keys(table: Mapping[str, object], known: frozenset[str], where: str) -> None:
    unknown = sorted(set(table) - known)
    if unknown:
        raise ConfigError(f"{where}: unknown keys {unknown}; known keys are {sorted(known)}")


def _text(value: object, where: str) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{where}: required, and must be text")
    if not value:
        raise ConfigError(f"{where}: must not be empty")
    return value


def parse_source(value: object, base_dir: Path, where: str) -> Source:
    """Read a git URL or a folder, refusing what could leak a secret or run a command."""
    text = _text(value, where)
    if text.startswith("-"):
        raise ConfigError(f"{where}: must not start with '-', which git would read as an option")
    if URL_WITH_SCHEME.match(text):
        return GitUrl(_checked_url(text, where))
    scp_like = SCP_LIKE_URL.fullmatch(text)
    if scp_like:
        _check_host(scp_like["host"], where)
        return GitUrl(text)
    if "::" in text:
        raise ConfigError(f"{where}: '::' selects a git transport helper, which Tychoscope does not allow")
    return LocalFolder((base_dir / Path(text).expanduser()).resolve())


def _checked_url(url: str, where: str) -> str:
    parts = urlsplit(url)
    if parts.scheme.lower() not in ALLOWED_SCHEMES:
        allowed = ", ".join(sorted(ALLOWED_SCHEMES))
        raise ConfigError(f"{where}: the scheme {parts.scheme} is not allowed; use one of {allowed}")
    # A token works as the user name of an https URL, so any user name is
    # refused there; on ssh the user name is no secret.
    if parts.password is not None or (parts.scheme.lower() == "https" and parts.username is not None):
        raise ConfigError(
            f"{where}: a user name, token or password in the URL is not allowed; let git's credential helper keep it"
        )
    if parts.scheme.lower() != "file":
        _check_host(parts.hostname or "", where)
    return url


def _check_host(host: str, where: str) -> None:
    if not SAFE_HOST.fullmatch(host):
        raise ConfigError(f"{where}: the host must start with a letter or digit")


def parse_branch(value: object, where: str) -> str:
    branch = _text(value, where)
    if UNSAFE_BRANCH.search(branch):
        raise ConfigError(f"{where}: must not start with '-' or hold spaces or control characters")
    return branch


def _names(value: object, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ConfigError(f"{where}: required, and must be a list of add-on names")
    if not all(isinstance(name, str) and NAME_PATTERN.fullmatch(name) for name in value):
        raise ConfigError(f"{where}: names use lowercase letters, digits, '-' and '_'")
    if len(set(value)) != len(value):
        raise ConfigError(f"{where}: each name may appear only once")
    return tuple(value)


def _channel(value: object, where: str) -> str:
    channel = _text(value, where)
    if not NAME_PATTERN.fullmatch(channel):
        raise ConfigError(f"{where}: names use lowercase letters, digits, '-' and '_'")
    return channel


def _settings(value: object, used: set[str], where: str) -> Mapping[str, Mapping[str, Any]]:
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: must be a table of tables, one per add-on")
    for addon, table in value.items():
        if addon not in used:
            raise ConfigError(f"{where}.{addon}: this target does not use an add-on named {addon!r}")
        if not isinstance(table, dict):
            raise ConfigError(f"{where}.{addon}: must be a table")
    return _frozen(value)


def _plain(value: Any) -> Any:
    """What JSON cannot write by itself: read-only tables, and TOML dates."""
    if isinstance(value, Mapping):
        return dict(value)
    return value.isoformat()


def _frozen(value: Any) -> Any:
    """Return ``value`` read-only at every depth: tables and lists alike."""
    if isinstance(value, dict):
        return MappingProxyType({key: _frozen(item) for key, item in value.items()})
    if isinstance(value, list):
        return tuple(_frozen(item) for item in value)
    return value
