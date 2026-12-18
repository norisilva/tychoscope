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

# Only these modules, relative to the package root, may start other
# processes. Each one is a place where Tychoscope reaches outside itself,
# so the list stays short and every entry is reviewed.
PROCESS_ALLOWED_PATHS = frozenset({"git.py", "adapters/platform/windows.py"})

# Modules that start processes.
PROCESS_MODULES = frozenset({"subprocess", "multiprocessing", "concurrent.futures", "pty"})

# Calls that start a process through a shell or with no argument list,
# refused everywhere. Matched by the end of the dotted name.
SHELL_CALLS = frozenset(
    {
        "os.system",
        "os.popen",
        "os.startfile",
        "os.execl",
        "os.execle",
        "os.execlp",
        "os.execlpe",
        "os.execv",
        "os.execve",
        "os.execvp",
        "os.execvpe",
        "os.spawnl",
        "os.spawnle",
        "os.spawnlp",
        "os.spawnlpe",
        "os.spawnv",
        "os.spawnve",
        "os.spawnvp",
        "os.spawnvpe",
        "os.posix_spawn",
        "os.posix_spawnp",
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


def process_violations(source: str, path: str) -> list[Violation]:
    """Return how ``source`` starts processes where it must not.

    Outside ``PROCESS_ALLOWED_PATHS`` no module may import a process
    module. Nowhere may code start a process through a shell: no
    ``os.system`` and the like, and no ``shell=`` argument other than a
    literal ``False``.
    """
    tree = ast.parse(source, filename=path)
    violations = []
    if path not in PROCESS_ALLOWED_PATHS:
        violations += [
            Violation(path, line, f"imports {target}, but only {sorted(PROCESS_ALLOWED_PATHS)} may start processes")
            for target, line in _imports(tree, path.split("/"))
            if _is_process_module(target)
        ]
    violations += [
        Violation(path, line, f"calls {name}(), which starts a process without an argument list")
        for name, line in _called_names(tree, _os_aliases(tree))
        if _ends_with_any(name, SHELL_CALLS)
    ]
    violations += [
        Violation(path, node.lineno, "passes shell=, which runs a command through a shell")
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and _uses_shell(node)
    ]
    return sorted(violations, key=lambda violation: violation.line)


def scan_core(package_root: Path) -> list[Violation]:
    """Check every module under ``package_root/core``."""
    return _scan(package_root, package_root / CORE, core_violations)


def scan_process(package_root: Path) -> list[Violation]:
    """Check every module of the package for processes and shells."""
    return _scan(package_root, package_root, process_violations)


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


def _called_names(tree: ast.AST, aliases: dict[str, str] | None = None) -> Iterator[tuple[str, int]]:
    """Yield the dotted name of every call made through plain names.

    ``aliases`` maps a name bound by ``from module import name`` to its
    full dotted name, so ``system()`` can be read as ``os.system()``.
    """
    aliases = aliases or {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = _dotted_name(node.func)
            if name:
                yield aliases.get(name, name), node.lineno


def _os_aliases(tree: ast.AST) -> dict[str, str]:
    return {
        alias.asname or alias.name: f"os.{alias.name}"
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module == "os"
        for alias in node.names
    }


def _is_process_module(target: str) -> bool:
    return any(target == module or target.startswith(f"{module}.") for module in PROCESS_MODULES)


def _uses_shell(call: ast.Call) -> bool:
    return any(
        keyword.arg == "shell" and not (isinstance(keyword.value, ast.Constant) and keyword.value.value is False)
        for keyword in call.keywords
    )


def _dotted_name(node: ast.expr) -> str | None:
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        owner = _dotted_name(node.value)
        return f"{owner}.{node.attr}" if owner else None
    return None


def _ends_with_any(name: str, suffixes: frozenset[str]) -> bool:
    return any(name == suffix or name.endswith(f".{suffix}") for suffix in suffixes)
