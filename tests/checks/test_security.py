"""Security by bandit: read only, with stable ids and no secret in the text."""

import logging
import os
from datetime import date

import pytest

from tests.checks.trees import make_tree
from tychoscope.addons import AddonContext, load_check
from tychoscope.checks import security
from tychoscope.checks.security import BanditCheck, BanditSettingsError, parse_settings, scan
from tychoscope.config import GitUrl, Target
from tychoscope.core.findings import Category, Severity
from tychoscope.core.ledger import Ledger, Signals, advance
from tychoscope.core.priority import needs_attention

SHELL = "import subprocess\n\ndef run(cmd):\n    subprocess.call(cmd, shell=True)\n"


def findings(tmp_path, files, settings=None):
    return scan(make_tree(tmp_path, files), parse_settings(settings or {}))


def test_a_planted_problem_is_found(tmp_path):
    [finding] = [f for f in findings(tmp_path, {"app/run.py": SHELL}) if f.rule == "bandit.B602"]
    assert finding.category is Category.SECURITY
    assert finding.severity is Severity.HIGH
    assert finding.path == "app/run.py"
    assert finding.line == 4
    assert "B602" in finding.message
    assert "CWE-78" in finding.message


def test_a_clean_file_has_no_finding(tmp_path):
    assert findings(tmp_path, {"app/ok.py": "def add(a, b):\n    return a + b\n"}) == []


def test_the_target_code_is_never_run(tmp_path):
    marker = tmp_path / "ran"
    code = f"open({str(marker)!r}, 'w').write('x')\nimport subprocess\nsubprocess.call('x', shell=True)\n"
    findings(tmp_path / "repo", {"app/boom.py": code})
    assert not marker.exists()


def test_no_quoted_value_reaches_the_report(tmp_path):
    result = findings(tmp_path, {"app/conf.py": 'password = "hunter2"\n'})
    assert [f.rule for f in result] == ["bandit.B105"]
    [finding] = result
    assert "hunter2" not in finding.message
    assert "hunter2" not in finding.fingerprint


@pytest.mark.parametrize(
    "code",
    [
        'password = "ab\'cdSECRET1"\n',
        "password = 'ab\"cdSECRET1'\n",
        'password = """abSECRET1"""\n',
        "def f(password='abSECRET1'):\n    pass\n",
    ],
)
def test_no_part_of_a_secret_reaches_the_report(tmp_path, code):
    result = findings(tmp_path, {"app/conf.py": code})
    assert result
    for finding in result:
        assert "SECRET1" not in finding.message
        assert "SECRET1" not in finding.fingerprint


def test_the_id_comes_from_the_flagged_line_whatever_the_other_lines_hold(tmp_path):
    flagged = "import subprocess\nsubprocess.call('x', shell=True)\n"
    [plain] = [f for f in findings(tmp_path / "a", {"app/run.py": "x = 1\n" + flagged}) if f.rule == "bandit.B602"]
    [odd] = [f for f in findings(tmp_path / "b", {"app/run.py": "x = 1\f\n" + flagged}) if f.rule == "bandit.B602"]
    assert plain.key == odd.key


def test_a_check_that_breaks_inside_bandit_is_a_finding(tmp_path):
    code = "import ssl\nssl.wrap_socket(sock, ssl_version={{'a': 1}})\n"
    result = findings(tmp_path, {"app/tls.py": code})
    incomplete = [f for f in result if f.rule == "bandit.incomplete"]
    assert incomplete, [f.rule for f in result]
    assert len({f.key for f in incomplete}) == len(incomplete)
    for finding in incomplete:
        assert finding.path == "app/tls.py"
        assert finding.line == 2
        assert finding.severity is Severity.MEDIUM
        assert "not checked" in finding.message
        assert "'a'" not in finding.message


def test_bandit_says_nothing_on_the_console(tmp_path, capsys, caplog):
    findings(tmp_path, {"app/tls.py": "import ssl\nssl.wrap_socket(sock, ssl_version={{'a': 1}})\n"})
    captured = capsys.readouterr()
    assert captured.out == "" and captured.err == ""
    assert not [record for record in caplog.records if record.name.startswith("bandit")]


BROKEN = {"app/tls.py": "import ssl\nssl.wrap_socket(sock, ssl_version={{'a': 1}})\n"}


def test_broken_checks_are_found_even_when_the_application_silences_logging(tmp_path):
    root_logger = logging.getLogger()
    level = root_logger.level
    root_logger.setLevel(logging.CRITICAL)
    try:
        result = findings(tmp_path, BROKEN)
    finally:
        root_logger.setLevel(level)
    assert "bandit.incomplete" in {f.rule for f in result}


def test_the_bandit_logger_is_left_as_it_was(tmp_path, monkeypatch):
    logger = logging.getLogger("bandit")
    before = (logger.level, logger.propagate, list(logger.handlers))
    findings(tmp_path / "a", BROKEN)
    assert (logger.level, logger.propagate, list(logger.handlers)) == before

    def explode(self):
        raise RuntimeError("bandit broke")

    monkeypatch.setattr(security.bandit_manager.BanditManager, "run_tests", explode)
    with pytest.raises(RuntimeError):
        findings(tmp_path / "b", BROKEN)
    assert (logger.level, logger.propagate, list(logger.handlers)) == before


def test_the_id_does_not_depend_on_the_line(tmp_path):
    [before] = findings(tmp_path / "a", {"app/run.py": "import pickle\npickle.loads(b'')\n"}, {"skip": ["B403"]})
    [after] = findings(tmp_path / "b", {"app/run.py": "import pickle\n\n\nx = 1\npickle.loads(b'')\n"}, {"skip": ["B403"]})
    assert before.key == after.key
    assert before.line != after.line


def test_the_same_line_twice_in_a_file_gives_two_ids(tmp_path):
    code = "import pickle\npickle.loads(b'')\npickle.loads(b'')\n"
    result = findings(tmp_path, {"app/run.py": code}, {"skip": ["B403"]})
    assert len({f.key for f in result}) == 2


def test_nosec_marks_are_ignored_unless_the_target_is_trusted_to_use_them(tmp_path):
    code = "import subprocess\nsubprocess.call('x', shell=True)  # nosec\n"
    assert "bandit.B602" in {f.rule for f in findings(tmp_path / "a", {"app/run.py": code})}
    assert "bandit.B602" not in {f.rule for f in findings(tmp_path / "b", {"app/run.py": code}, {"honor_nosec": True})}


def test_the_targets_own_bandit_settings_are_ignored(tmp_path):
    files = {
        "app/run.py": SHELL,
        ".bandit": "[bandit]\nskips = B602,B404\n",
        "pyproject.toml": "[tool.bandit]\nskips = ['B602', 'B404']\n",
    }
    assert "bandit.B602" in {f.rule for f in findings(tmp_path, files)}


def test_tests_can_be_skipped_by_id(tmp_path):
    rules = {f.rule for f in findings(tmp_path, {"app/run.py": SHELL}, {"skip": ["B602", "B404"]})}
    assert rules == set()


def test_low_confidence_can_be_left_out(tmp_path):
    all_rules = {f.rule for f in findings(tmp_path / "a", {"app/conf.py": 'password = "hunter2"\n'})}
    sure_rules = {f.rule for f in findings(tmp_path / "b", {"app/conf.py": 'password = "hunter2"\n'}, {"min_confidence": "high"})}
    assert all_rules == {"bandit.B105"}
    assert sure_rules == set()


def test_tool_and_configured_folders_are_skipped(tmp_path):
    files = {".venv/x.py": SHELL, "node_modules/y.py": SHELL, "tests/t.py": SHELL, "app/ok.py": ""}
    assert findings(tmp_path, files, {"exclude": ["tests"]}) == []


@pytest.mark.skipif(os.name != "nt", reason="junctions exist only on Windows")
def test_junctions_are_not_followed(tmp_path):
    import _winapi

    outside = make_tree(tmp_path / "outside", {"evil/run.py": SHELL})
    root = make_tree(tmp_path / "repo", {"app/ok.py": ""})
    _winapi.CreateJunction(str(outside / "evil"), str(root / "linked"))
    assert scan(root, parse_settings({})) == []


def test_a_file_that_cannot_be_parsed_is_a_finding(tmp_path):
    result = findings(tmp_path, {"app/broken.py": "def (:\n", "app/run.py": SHELL})
    unreadable = [f for f in result if f.rule == "bandit.unreadable"]
    assert [(f.path, f.fingerprint, f.severity) for f in unreadable] == [("app/broken.py", "app/broken.py", Severity.HIGH)]
    assert "bandit.B602" in {f.rule for f in result}


def test_findings_come_in_a_stable_order(tmp_path):
    files = {"b/run.py": SHELL, "c/run.py": SHELL, "a/broken.py": "def (:\n"}
    result = findings(tmp_path, files)
    assert result[0].rule == "bandit.unreadable"
    assert result == sorted(result, key=lambda f: (f.path, f.line, f.rule, f.fingerprint))


@pytest.mark.parametrize(
    ("settings", "where"),
    [
        ({"colour": "red"}, "colour"),
        ({"skip": "B101"}, "skip"),
        ({"skip": ["X1"]}, "skip"),
        ({"min_confidence": "sure"}, "min_confidence"),
        ({"honor_nosec": "yes"}, "honor_nosec"),
        ({"exclude": ["../x"]}, "exclude"),
    ],
)
def test_malformed_settings_are_refused(settings, where):
    with pytest.raises(BanditSettingsError, match=where):
        parse_settings(settings)


def test_a_new_high_finding_jumps_the_queue_and_an_inherited_one_does_not(tmp_path):
    root = make_tree(tmp_path, {"app/old.py": SHELL})
    first = advance(Ledger.empty(), scan(root, parse_settings({})), Signals(), date(2026, 12, 18), checks={"bandit"})
    assert needs_attention(first.ledger) == ()

    make_tree(root, {"app/new.py": SHELL.replace("cmd", "command")})
    second = advance(first.ledger, scan(root, parse_settings({})), Signals(), date(2026, 12, 19), checks={"bandit"})
    assert [tracked.path for tracked in needs_attention(second.ledger)] == ["app/new.py"]


def target(settings):
    return Target(
        name="app",
        source=GitUrl("https://example.com/app.git"),
        branch="main",
        checks=("bandit",),
        channel="git",
        settings={"bandit": settings},
    )


def test_the_check_reads_its_settings_and_the_working_copy(tmp_path):
    root = make_tree(tmp_path, {"app/run.py": SHELL})
    context = AddonContext.for_addon(target({"skip": ["B404"]}), "bandit", root=root, head="0" * 40, today=date(2026, 12, 18))
    assert [f.rule for f in BanditCheck().run(context)] == ["bandit.B602"]


def test_the_check_is_a_built_in_add_on_registered_like_any_other():
    assert isinstance(load_check("bandit"), BanditCheck)
