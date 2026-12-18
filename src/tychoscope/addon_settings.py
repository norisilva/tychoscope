"""Checks shared by the settings of every built-in add-on."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import PurePosixPath


class AddonSettingsError(ValueError):
    """The settings of an add-on cannot be used, and the message says where."""


def refuse_unknown(
    table: Mapping[str, object],
    known: frozenset[str],
    where: str,
    error: type[AddonSettingsError],
) -> None:
    unknown = sorted(set(table) - known)
    if unknown:
        raise error(f"{where}: unknown keys {unknown}; known keys are {sorted(known)}")


def is_list(value: object) -> bool:
    return isinstance(value, Sequence) and not isinstance(value, str)


def folders(value: object, where: str, error: type[AddonSettingsError]) -> tuple[str, ...]:
    """Folders inside the repository, relative and written with '/'."""
    if not is_list(value):
        raise error(f"{where}: must be a list of folders relative to the repository")
    for folder in value:
        if not isinstance(folder, str) or not _is_relative_folder(folder):
            raise error(f"{where}: {folder!r} must be a folder inside the repository, written with '/'")
    return tuple(value)


def _is_relative_folder(folder: str) -> bool:
    parts = PurePosixPath(folder).parts
    return bool(parts) and not folder.startswith("/") and "\\" not in folder and ":" not in folder and ".." not in parts
