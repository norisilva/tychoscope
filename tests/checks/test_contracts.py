"""Layer contracts: each kind of rule catches a planted violation."""

from datetime import date
from types import MappingProxyType

import pytest

from tests.checks.trees import make_tree
from tychoscope.addons import AddonContext, load_check
from tychoscope.checks.contracts import ContractsCheck, ContractSettingsError, find_violations, parse_settings
from tychoscope.checks.imports import scan_imports
from tychoscope.config import GitUrl, Target
from tychoscope.core.findings import Category, Severity

TREE = {
    "lib/__init__.py": "",
    "lib/logger.py": "",
    "lib/brakes.py": "",
    "lib/assets_loader/__init__.py": "",
    "lib/assets_loader/fonts.py": "",
    "apps/__init__.py": "",
    "apps/hud/__init__.py": "",
    "apps/hud/common.py": "",
    "apps/backend/__init__.py": "",
    "apps/backend/state.py": "",
    "apps/mcp_server/__init__.py": "",
    "apps/mcp_server/tools.py": "",
}

C1 = {"id": "C1", "name": "lib does not import apps", "kind": "forbidden", "from": ["lib"], "to": ["apps"]}
C2 = {
    "id": "C2",
    "name": "apps are independent",
    "kind": "independent",
    "modules": ["apps.hud", "apps.backend", "apps.mcp_server", "apps.assist"],
    "absent_ok": ["apps.assist"],
}
C3 = {
    "id": "C3",
    "name": "lib does not use the logger",
    "kind": "forbidden",
    "from": ["lib"],
    "except_from": ["lib.logger"],
    "to": ["lib.logger"],
}
C4 = {
    "id": "C4",
    "name": "core without a screen",
    "kind": "forbidden",
    "from": ["lib", "apps.backend"],
    "except_from": ["lib.assets_loader"],
    "to": ["PySide6", "shiboken6"],
    "severity": "high",
}
C5 = {
    "id": "C5",
    "name": "assists stay apart",
    "kind": "forbidden",
    "from": ["*"],
    "except_from": ["apps.assist"],
    "to": ["apps.assist"],
    "absent_ok": ["apps.assist"],
}
ALL = {"rules": [C1, C2, C3, C4, C5]}


def violations(tmp_path, extra, settings=None):
    root = make_tree(tmp_path, {**TREE, **extra})
    rules = parse_settings(settings or ALL)
    return find_violations(scan_imports(root, **rules.scan_options), rules.rules)


def test_a_clean_tree_has_no_violation(tmp_path):
    assert violations(tmp_path, {"lib/brakes.py": "import lib.assets_loader\n"}) == []


def test_forbidden_imports_are_found(tmp_path):
    [finding] = violations(tmp_path, {"lib/brakes.py": "\nfrom apps.hud import common\n"})
    assert finding.rule == "contracts.C1"
    assert finding.category is Category.ARCHITECTURE
    assert finding.severity is Severity.MEDIUM
    assert finding.path == "lib/brakes.py"
    assert finding.line == 2
    assert finding.fingerprint == "lib/brakes.py->apps.hud.common"
    assert "lib does not import apps" in finding.message
    assert "lib.brakes" in finding.message and "apps.hud.common" in finding.message


def test_exceptions_are_honoured(tmp_path):
    extra = {"lib/logger.py": "import lib.logger\n", "lib/assets_loader/fonts.py": "import PySide6.QtGui\n"}
    assert violations(tmp_path, extra) == []


def test_the_exception_is_narrow(tmp_path):
    [finding] = violations(tmp_path, {"lib/brakes.py": "from PySide6.QtWidgets import QLabel\n"})
    assert finding.rule == "contracts.C4"
    assert finding.severity is Severity.HIGH


def test_patterns_match_whole_names_only(tmp_path):
    assert violations(tmp_path, {"lib/brakes.py": "import PySide6x\nimport appsx\n"}) == []


def test_independent_modules_cannot_import_each_other(tmp_path):
    findings = violations(tmp_path, {"apps/mcp_server/tools.py": "from apps.hud.common import get_ref_row\n"})
    assert [(f.rule, f.fingerprint) for f in findings] == [("contracts.C2", "apps/mcp_server/tools.py->apps.hud.common")]


def test_a_module_may_import_itself_and_shared_code(tmp_path):
    extra = {"apps/hud/__init__.py": "from apps.hud import common\nimport lib.brakes\n"}
    assert violations(tmp_path, extra) == []


def test_a_rule_waiting_for_a_folder_starts_alone_when_it_appears(tmp_path):
    extra = {"apps/assist/__init__.py": "", "apps/hud/common.py": "import apps.assist\n"}
    findings = violations(tmp_path, extra)
    assert sorted(f.rule for f in findings) == ["contracts.C2", "contracts.C5"]


def test_the_same_pair_is_one_finding_at_its_first_line(tmp_path):
    extra = {"lib/brakes.py": "def f():\n    import apps.hud\n\nimport apps.hud\n"}
    [finding] = violations(tmp_path, extra)
    assert finding.line == 2


def test_the_fingerprint_does_not_depend_on_the_line(tmp_path):
    [before] = violations(tmp_path / "a", {"lib/brakes.py": "import apps.hud\n"})
    [after] = violations(tmp_path / "b", {"lib/brakes.py": "x = 1\ny = 2\nimport apps.hud\n"})
    assert before.key == after.key
    assert before.line != after.line


def test_findings_come_in_a_stable_order(tmp_path):
    extra = {"lib/brakes.py": "import apps.hud\n", "lib/logger.py": "import apps.backend\n", "apps/hud/common.py": "import apps.backend\n"}
    findings = violations(tmp_path, extra)
    assert [(f.rule, f.path) for f in findings] == [
        ("contracts.C1", "lib/brakes.py"),
        ("contracts.C1", "lib/logger.py"),
        ("contracts.C2", "apps/hud/common.py"),
    ]


@pytest.mark.parametrize(
    ("settings", "where"),
    [
        ({}, "rules"),
        ({"rules": []}, "rules"),
        ({"rules": [C1], "colour": "red"}, "colour"),
        ({"rules": [{**C1, "form": ["lib"]}]}, "form"),
        ({"rules": [{**C1, "kind": "maybe"}]}, "kind"),
        ({"rules": [{key: value for key, value in C1.items() if key != "id"}]}, "id"),
        ({"rules": [{**C1, "id": "C:1"}]}, "id"),
        ({"rules": [C1, {**C3, "id": "C1"}]}, "C1"),
        ({"rules": [{**C1, "name": ""}]}, "name"),
        ({"rules": [{**C1, "to": []}]}, "to"),
        ({"rules": [{**C1, "from": "lib"}]}, "from"),
        ({"rules": [{**C1, "to": ["apps hud"]}]}, "to"),
        ({"rules": [{**C1, "severity": "huge"}]}, "severity"),
        ({"rules": [{**C2, "modules": ["apps.hud"]}]}, "modules"),
        ({"rules": [{**C2, "modules": ["apps", "apps.hud"]}]}, "overlap"),
        ({"rules": [{**C2, "from": ["lib"]}]}, "from"),
        ({"rules": [{**C1, "modules": ["lib"]}]}, "modules"),
        ({"rules": [C1], "source_roots": "src"}, "source_roots"),
        ({"rules": [C1], "source_roots": ["../outside"]}, "source_roots"),
        ({"rules": [C1], "source_roots": ["/abs"]}, "source_roots"),
        ({"rules": [C1], "exclude": [3]}, "exclude"),
    ],
)
def test_malformed_settings_are_refused(settings, where):
    with pytest.raises(ContractSettingsError, match=where):
        parse_settings(settings)


def test_settings_read_only_from_the_configuration_are_accepted():
    frozen = MappingProxyType({"rules": (MappingProxyType({**C1, "from": ("lib",), "to": ("apps",)}),)})
    assert [rule.id for rule in parse_settings(frozen).rules] == ["C1"]


@pytest.mark.parametrize(
    "rule",
    [
        {**C1, "from": ["lbi"]},
        {**C2, "absent_ok": []},
        {**C1, "to": ["apps.hdu"]},
        {**C5, "absent_ok": []},
    ],
)
def test_a_name_that_matches_no_module_is_refused_unless_allowed_to_be_absent(tmp_path, rule):
    with pytest.raises(ContractSettingsError, match="matches no module"):
        violations(tmp_path, {}, {"rules": [rule]})


def test_external_names_in_to_cannot_be_checked_and_are_accepted(tmp_path):
    rule = {**C1, "to": ["apps", "PySide2"]}
    assert violations(tmp_path, {}, {"rules": [rule]}) == []


def test_a_standard_name_in_to_is_not_taken_for_a_bare_folder_of_the_repository(tmp_path):
    rule = {**C1, "to": ["json.decoder"]}
    assert violations(tmp_path, {"json/tool.py": ""}, {"rules": [rule]}) == []


def test_an_unreadable_file_is_a_finding_so_its_violations_never_pass_for_fixed(tmp_path):
    findings = violations(tmp_path, {"lib/brakes.py": "import apps.hud\ndef (:\n"})
    [finding] = findings
    assert finding.rule == "contracts.unreadable"
    assert finding.fingerprint == "lib/brakes.py"
    assert finding.path == "lib/brakes.py"
    assert finding.severity is Severity.HIGH
    assert "could not be opened or parsed" in finding.message


def test_absent_ok_names_must_belong_to_the_rule():
    with pytest.raises(ContractSettingsError, match="absent_ok"):
        parse_settings({"rules": [{**C1, "absent_ok": ["apps.assist"]}]})


def target(settings):
    return Target(
        name="app",
        source=GitUrl("https://example.com/app.git"),
        branch="main",
        checks=("contracts",),
        channel="git",
        settings={"contracts": settings},
    )


def test_the_check_reads_its_settings_and_the_working_copy(tmp_path):
    root = make_tree(tmp_path, {**TREE, "lib/brakes.py": "import apps.hud\n"})
    context = AddonContext.for_addon(target(ALL), "contracts", root=root, head="0" * 40, today=date(2026, 12, 18))
    [finding] = ContractsCheck().run(context)
    assert finding.rule == "contracts.C1"


def test_source_roots_and_exclusions_come_from_the_settings(tmp_path):
    files = {"src/app/__init__.py": "", "src/app/core.py": "import app.ui\n", "src/app/ui.py": "", "docs/x.py": "import app.ui\n"}
    settings = {
        "source_roots": ["src"],
        "exclude": ["docs"],
        "rules": [{"id": "L1", "name": "core has no ui", "kind": "forbidden", "from": ["app.core"], "to": ["app.ui"]}],
    }
    root = make_tree(tmp_path, files)
    rules = parse_settings(settings)
    [finding] = find_violations(scan_imports(root, **rules.scan_options), rules.rules)
    assert finding.path == "src/app/core.py"


def test_the_check_is_a_built_in_add_on_registered_like_any_other():
    assert isinstance(load_check("contracts"), ContractsCheck)
