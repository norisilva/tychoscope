"""The import graph of a repository, read with ``ast``.

Files are parsed, never imported or run. A module is named by its path:
from the repository root, or from the deepest configured source root that
holds it, such as ``src`` in a src layout. An import of a module of the
repository is resolved to that module; any other import keeps the name
written in the code, such as ``PySide6.QtWidgets``.

As in Python, a folder without ``__init__.py`` never hides a module of the
standard library: ``import logging`` stays the standard ``logging`` even
when the repository has a ``logging/`` folder of scripts.
"""

from __future__ import annotations

import ast
import os
import stat
import sys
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
class Import:
    importer: str
    imported: str
    path: str
    line: int


@dataclass(frozen=True)
class ImportGraph:
    modules: frozenset[str]
    imports: tuple[Import, ...]
    unreadable: tuple[str, ...]
    tops: frozenset[str] = frozenset()
    """Top names that refer to the repository; a standard module that a
    bare folder only seems to hold is not one of them."""


@dataclass(frozen=True)
class _Names:
    """The modules of the repository, and the top names that are real modules.

    A top name is real when it is a module file or a package with
    ``__init__.py``; a bare folder is only a namespace.
    """

    modules: frozenset[str]
    regular_tops: frozenset[str]


@dataclass(frozen=True)
class _SourceFile:
    path: Path
    relative: str
    module: str
    is_package: bool


def scan_imports(root: Path, *, source_roots: Sequence[str] = (), exclude: Sequence[str] = ()) -> ImportGraph:
    """Read every Python file under ``root`` and return its import graph.

    ``source_roots`` and ``exclude`` are POSIX folders relative to ``root``.
    Links are not followed. Each pair of modules appears once, at its first
    line. Files that cannot be parsed are listed in ``unreadable``.
    """
    files = list(_source_files(root, source_roots, exclude))
    names = _Names(
        modules=frozenset(module for module in _with_parents(file.module for file in files) if module),
        regular_tops=frozenset(file.module for file in files if file.module and "." not in file.module),
    )
    imports: dict[tuple[str, str], Import] = {}
    unreadable = []
    for file in files:
        tree = _parse(file.path)
        if tree is None:
            unreadable.append(file.relative)
            continue
        for imported, line in _imports_of(tree, file, names):
            if imported != file.module:
                imports.setdefault((file.relative, imported), Import(file.module, imported, file.relative, line))
    ordered = sorted(imports.values(), key=lambda item: (item.path, item.line, item.imported))
    return ImportGraph(
        modules=names.modules,
        imports=tuple(ordered),
        unreadable=tuple(sorted(unreadable)),
        tops=frozenset(module for module in names.modules if "." not in module and not _is_shadowed(module, names)),
    )


def _source_files(root: Path, source_roots: Sequence[str], exclude: Sequence[str]) -> Iterator[_SourceFile]:
    deepest_first = sorted((PurePosixPath(folder).parts for folder in source_roots), key=len, reverse=True)
    skipped = [PurePosixPath(folder).parts for folder in exclude]
    for folder, subfolders, names in os.walk(root, followlinks=False):
        here = Path(folder)
        relative_parts = here.relative_to(root).parts
        subfolders[:] = sorted(
            name
            for name in subfolders
            if name not in SKIPPED_FOLDERS
            and not _is_link(here / name)
            and (*relative_parts, name) not in skipped
        )
        for name in sorted(names):
            path = here / name
            if name.endswith(".py") and not _is_link(path):
                parts = (*relative_parts, name)
                yield _describe(path, parts, deepest_first)


def _is_link(path: Path) -> bool:
    """A symbolic link, or on Windows a junction: neither is followed.

    The junction is read from the reparse tag, which every supported Python
    has; ``os.path.isjunction`` only arrived in 3.12.
    """
    try:
        if path.is_symlink():
            return True
        reparse_tag = getattr(os.lstat(path), "st_reparse_tag", 0)  # 0 outside Windows
    except OSError:
        return True  # what cannot be inspected is not followed
    return reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT


def _describe(path: Path, parts: tuple[str, ...], source_roots: list[tuple[str, ...]]) -> _SourceFile:
    inside = parts
    for source_root in source_roots:
        if parts[: len(source_root)] == source_root:
            inside = parts[len(source_root) :]
            break
    is_package = inside[-1] == "__init__.py"
    names = list(inside[:-1]) if is_package else [*inside[:-1], inside[-1].removesuffix(".py")]
    return _SourceFile(path=path, relative="/".join(parts), module=".".join(names), is_package=is_package)


def _with_parents(modules: Iterator[str]) -> Iterator[str]:
    for module in modules:
        parts = module.split(".")
        for end in range(1, len(parts) + 1):
            yield ".".join(parts[:end])


def _parse(path: Path) -> ast.AST | None:
    try:
        return ast.parse(path.read_bytes(), filename=str(path))
    except (SyntaxError, ValueError, RecursionError, OSError):
        return None


def _imports_of(tree: ast.AST, file: _SourceFile, names: _Names) -> Iterator[tuple[str, int]]:
    """Yield each import in the order of the file, so the first line comes first."""
    nodes = sorted(
        (node for node in ast.walk(tree) if isinstance(node, (ast.Import, ast.ImportFrom))),
        key=lambda node: (node.lineno, node.col_offset),
    )
    for node in nodes:
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield _resolve(alias.name, names), node.lineno
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                base = node.module or ""
            else:
                base = _relative_base(file, node.level, node.module)
            if base is None:
                continue
            for alias in node.names:
                yield _from_import(base, alias.name, names), node.lineno


def _relative_base(file: _SourceFile, level: int, module: str | None) -> str | None:
    package = file.module.split(".") if file.is_package else file.module.split(".")[:-1]
    if file.module == "" or level - 1 > len(package) or (level - 1 == len(package) and not module):
        return None
    base = package[: len(package) - (level - 1)]
    return ".".join([*base, *(module.split(".") if module else [])])


def _from_import(base: str, name: str, names: _Names) -> str:
    """``from base import name``: the submodule if name is one, else base."""
    candidate = f"{base}.{name}" if base else name
    if name != "*" and candidate in names.modules and _resolve(candidate, names) == candidate:
        return candidate
    return _resolve(base, names)


def _is_shadowed(top: str, names: _Names) -> bool:
    """Whether ``top`` is a standard module that a bare folder only seems to hold."""
    return top in sys.stdlib_module_names and top not in names.regular_tops


def _resolve(name: str, names: _Names) -> str:
    """Return the longest module of the repository ``name`` refers to.

    A name outside the repository, or a standard module that a bare folder
    of the repository only seems to hold, is returned as written.
    """
    parts = name.split(".")
    if _is_shadowed(parts[0], names):
        return name
    for end in range(len(parts), 0, -1):
        candidate = ".".join(parts[:end])
        if candidate in names.modules:
            return candidate
    return name
