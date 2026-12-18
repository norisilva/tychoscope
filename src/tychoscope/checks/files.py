"""The Python files of a working copy, as every check reads them.

Links are never followed, nor Windows junctions, so a check never reads
outside the copy. Folders of tools and environments are skipped, and so
are the folders a target's settings exclude.
"""

from __future__ import annotations

import os
import stat
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

# Folders of tools and environments, never part of the code under watch.
SKIPPED_FOLDERS = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        ".venv",
        "venv",
        ".tox",
        ".nox",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "__pycache__",
        "node_modules",
        "site-packages",
    }
)


@dataclass(frozen=True)
class PythonFile:
    path: Path
    parts: tuple[str, ...]

    @property
    def relative(self) -> str:
        """The path from the root of the copy, in POSIX form."""
        return "/".join(self.parts)


def python_files(root: Path, exclude: Sequence[str] = ()) -> Iterator[PythonFile]:
    """Yield the Python files under ``root`` in a stable order.

    ``exclude`` holds POSIX folders relative to ``root``.
    """
    skipped = [PurePosixPath(folder).parts for folder in exclude]
    for folder, subfolders, names in os.walk(root, followlinks=False):
        here = Path(folder)
        relative_parts = here.relative_to(root).parts
        subfolders[:] = sorted(
            name
            for name in subfolders
            if name not in SKIPPED_FOLDERS and not is_link(here / name) and (*relative_parts, name) not in skipped
        )
        for name in sorted(names):
            path = here / name
            if name.endswith(".py") and not is_link(path):
                yield PythonFile(path=path, parts=(*relative_parts, name))


def is_link(path: Path) -> bool:
    """A symbolic link, or on Windows a junction: neither is followed.

    The junction is read from the reparse tag, which every supported Python
    has; ``os.path.isjunction`` only arrived in 3.12. What cannot be
    inspected is treated as a link and not followed.
    """
    try:
        if path.is_symlink():
            return True
        reparse_tag = getattr(os.lstat(path), "st_reparse_tag", 0)  # 0 outside Windows
    except OSError:
        return True
    return reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
