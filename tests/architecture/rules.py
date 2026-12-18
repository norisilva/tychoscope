"""Architecture rules that Tychoscope applies to its own source.

These are fitness functions: they read source code with ``ast`` and
never import or run it.
"""

from __future__ import annotations

import ast
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

PACKAGE_NAME = "tychoscope"
CORE = "core"
PLATFORM_ADAPTERS = ("adapters", "platform")

# The core may use these standard modules and nothing else: an allowlist
# catches logging, sqlite3, network clients and anything new by default.
CORE_ALLOWED_MODULES = frozenset(
    {
        "__future__",
        "abc",
        "collections",
        "dataclasses",
        "datetime",
        "decimal",
        "enum",
        "functools",
        "hashlib",
        "itertools",
        "json",
        "math",
        "operator",
        "re",
        "string",
        "textwrap",
        "types",
        "typing",
        "unicodedata",
    }
)

# Builtins that touch the disk or the console, or load code at run time.
# Matched only as bare names, so ``finding.open()`` is not a violation.
CORE_FORBIDDEN_BUILTINS = frozenset({"__import__", "breakpoint", "eval", "exec", "input", "open", "print"})

# Calls that read the clock. Matched by the end of the dotted name, so
# ``datetime.datetime.now`` matches ``datetime.now``.
CORE_FORBIDDEN_CLOCK_CALLS = frozenset({"date.today", "datetime.now", "datetime.today", "datetime.utcnow"})

# Modules that exist on one operating system only.
PLATFORM_MODULES = frozenset(
    {
        "_winapi",
        "ctypes",
        "curses",
        "fcntl",
        "grp",
        "msvcrt",
        "nt",
        "posix",
        "pty",
        "pwd",
        "pywintypes",
        "resource",
        "syslog",
        "termios",
        "tty",
        "win32api",
        "win32con",
        "winreg",
        "winsound",
    }
)


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    reason: str


def core_violations(source: str, path: str) -> list[Violation]:
    """Return what makes ``source`` impure for the core.

    ``path`` is relative to the package root, in POSIX form, such as
    ``core/model.py``. It is needed to resolve relative imports.
    """
    tree = ast.parse(source, filename=path)
    module_parts = path.split("/")
    violations = [
        Violation(path, line, f"imports {target}, which the core must not use")
        for target, line in _imports(tree, module_parts)
        if not _allowed_in_core(target)
    ]
    violations += [
        Violation(path, line, f"calls {name}(), which the core must not use")
        for name, line in _called_names(tree)
        if name in CORE_FORBIDDEN_BUILTINS or _ends_with_any(name, CORE_FORBIDDEN_CLOCK_CALLS)
    ]
    return sorted(violations, key=lambda violation: violation.line)


def platform_violations(source: str, path: str) -> list[Violation]:
    """Return the imports of ``source`` that tie it to one operating system."""
    tree = ast.parse(source, filename=path)
    return [
        Violation(path, line, f"imports {target}, which only exists on some operating systems")
        for target, line in _imports(tree, path.split("/"))
        if target.split(".")[0] in PLATFORM_MODULES
    ]


def scan_core(package_root: Path) -> list[Violation]:
    """Check every module under ``package_root/core``."""
    return _scan(package_root, package_root / CORE, core_violations)


def scan_platform(package_root: Path) -> list[Violation]:
    """Check every module of the package except the platform adapters."""
    exempt = package_root.joinpath(*PLATFORM_ADAPTERS)
    return [
        violation
        for violation in _scan(package_root, package_root, platform_violations)
        if exempt not in (package_root / violation.path).parents
    ]


def _scan(
    package_root: Path,
    folder: Path,
    check: Callable[[str, str], list[Violation]],
) -> list[Violation]:
    return [
        violation
        for path in sorted(folder.rglob("*.py"))
        for violation in check(path.read_text(encoding="utf-8"), path.relative_to(package_root).as_posix())
    ]


def _imports(tree: ast.AST, module_parts: list[str]) -> Iterator[tuple[str, int]]:
    """Yield each imported module as a dotted name, relative imports resolved.

    Relative imports are resolved inside the package and returned with the
    package name in front, such as ``tychoscope.core.baseline``.
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield alias.name, node.lineno
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                yield node.module or "", node.lineno
            else:
                yield _resolve_relative(module_parts, node.level, node.module), node.lineno


def _resolve_relative(module_parts: list[str], level: int, module: str | None) -> str:
    package = module_parts[:-1]
    if level - 1 > len(package):
        return "<outside the package>"
    base = package[: len(package) - (level - 1)]
    target = base + (module.split(".") if module else [])
    return ".".join([PACKAGE_NAME, *target])


def _allowed_in_core(target: str) -> bool:
    parts = target.split(".")
    if parts[0] == PACKAGE_NAME:
        return len(parts) > 1 and parts[1] == CORE
    return parts[0] in CORE_ALLOWED_MODULES


def _called_names(tree: ast.AST) -> Iterator[tuple[str, int]]:
    """Yield the dotted name of every call made through plain names."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _dotted_name(node.func)
            if name:
                yield name, node.lineno


def _dotted_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        owner = _dotted_name(node.value)
        return f"{owner}.{node.attr}" if owner else None
    return None


def _ends_with_any(name: str, suffixes: frozenset[str]) -> bool:
    return any(name == suffix or name.endswith(f".{suffix}") for suffix in suffixes)
