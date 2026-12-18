"""Tychoscope keeps the architecture it asks of others.

- The core is pure: no disk, network, clock, process or console, and no
  reach into the rest of the package.
- Code that only works on one operating system lives in
  ``tychoscope/adapters/platform`` and nowhere else.
- Other processes are started only by the few modules allowed to, and
  never through a shell.
"""

from pathlib import Path

from tests.architecture.rules import PROCESS_ALLOWED_PATHS, scan_core, scan_platform, scan_process

PACKAGE = Path(__file__).resolve().parents[2] / "src" / "tychoscope"


def _describe(violations) -> str:
    return "\n".join(f"{v.path}:{v.line} {v.reason}" for v in violations)


def test_the_checks_have_something_to_read():
    assert list((PACKAGE / "core").rglob("*.py")), "no Python files in the core"
    assert list(PACKAGE.rglob("*.py")), "no Python files in the package"


def test_core_is_pure():
    violations = scan_core(PACKAGE)
    assert not violations, _describe(violations)


def test_platform_specific_code_lives_only_in_platform_adapters():
    violations = scan_platform(PACKAGE)
    assert not violations, _describe(violations)


def test_processes_start_only_where_allowed_and_never_through_a_shell():
    violations = scan_process(PACKAGE)
    assert not violations, _describe(violations)


def test_every_module_allowed_to_start_processes_exists():
    missing = [path for path in PROCESS_ALLOWED_PATHS if not (PACKAGE / path).is_file()]
    assert not missing, f"allowed but missing, remove from the list: {missing}"
