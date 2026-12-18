"""The import graph: read with ast, never imported or run."""

import os

import pytest

from tests.checks.trees import make_tree
from tychoscope.checks import imports
from tychoscope.checks.imports import Import, scan_imports


def pairs(graph):
    return sorted((item.importer, item.imported) for item in graph.imports)


APP = {
    "lib/__init__.py": "",
    "lib/logger.py": "",
    "lib/ipc/__init__.py": "",
    "lib/ipc/client.py": "",
    "apps/__init__.py": "",
    "apps/hud/__init__.py": "",
    "apps/hud/common/__init__.py": "def get_ref_row(): pass\n",
    "apps/hud/common/rows.py": "",
}


def test_modules_are_named_from_the_root(tmp_path):
    graph = scan_imports(make_tree(tmp_path, APP))
    assert "lib.ipc.client" in graph.modules
    assert "apps.hud.common" in graph.modules
    assert "apps.hud.common.rows" in graph.modules
    assert "lib" in graph.modules


def test_absolute_imports_of_the_repository(tmp_path):
    files = {**APP, "lib/ipc/server.py": "import lib.logger\nfrom lib.ipc import client\nfrom apps.hud.common import get_ref_row\n"}
    graph = scan_imports(make_tree(tmp_path, files))
    assert pairs(graph) == [
        ("lib.ipc.server", "apps.hud.common"),
        ("lib.ipc.server", "lib.ipc.client"),
        ("lib.ipc.server", "lib.logger"),
    ]


def test_external_imports_keep_the_module_written(tmp_path):
    files = {**APP, "lib/ui.py": "import PySide6.QtWidgets\nfrom shiboken6 import isValid\nfrom PySide6.QtCore import Qt, QTimer\n"}
    graph = scan_imports(make_tree(tmp_path, files))
    assert pairs(graph) == [
        ("lib.ui", "PySide6.QtCore"),
        ("lib.ui", "PySide6.QtWidgets"),
        ("lib.ui", "shiboken6"),
    ]


def test_relative_imports_are_resolved(tmp_path):
    files = {
        **APP,
        "lib/ipc/server.py": "from . import client\nfrom .client import connect\nfrom .. import logger\nfrom ..logger import log\n",
        "apps/hud/common/view.py": "from .rows import Row\n",
    }
    graph = scan_imports(make_tree(tmp_path, files))
    assert pairs(graph) == [
        ("apps.hud.common.view", "apps.hud.common.rows"),
        ("lib.ipc.server", "lib.ipc.client"),
        ("lib.ipc.server", "lib.logger"),
    ]


def test_relative_imports_in_a_package_init_start_from_the_package(tmp_path):
    files = {**APP, "lib/ipc/__init__.py": "from .client import connect\n"}
    graph = scan_imports(make_tree(tmp_path, files))
    assert pairs(graph) == [("lib.ipc", "lib.ipc.client")]


def test_a_relative_import_beyond_the_root_is_ignored(tmp_path):
    graph = scan_imports(make_tree(tmp_path, {"tool.py": "from .. import secret\n"}))
    assert pairs(graph) == []


def test_imports_inside_functions_and_type_checking_blocks_count(tmp_path):
    files = {
        **APP,
        "lib/lazy.py": "from typing import TYPE_CHECKING\nif TYPE_CHECKING:\n    import apps.hud\ndef f():\n    import lib.logger\n",
    }
    graph = scan_imports(make_tree(tmp_path, files))
    assert ("lib.lazy", "apps.hud") in pairs(graph)
    assert ("lib.lazy", "lib.logger") in pairs(graph)


def test_aliases_and_star_imports(tmp_path):
    files = {**APP, "lib/view.py": "import apps.hud.common.rows as rows\nfrom apps.hud.common import *\n"}
    graph = scan_imports(make_tree(tmp_path, files))
    assert pairs(graph) == [("lib.view", "apps.hud.common"), ("lib.view", "apps.hud.common.rows")]


def test_a_submodule_named_from_its_package_init(tmp_path):
    files = {**APP, "apps/hud/common/__init__.py": "from . import rows\n"}
    graph = scan_imports(make_tree(tmp_path, files))
    assert pairs(graph) == [("apps.hud.common", "apps.hud.common.rows")]


def test_a_folder_without_init_is_a_module_too(tmp_path):
    files = {"tools/report.py": "import tools.render\n", "tools/render.py": ""}
    graph = scan_imports(make_tree(tmp_path, files))
    assert pairs(graph) == [("tools.report", "tools.render")]


def test_a_folder_without_init_does_not_hide_the_standard_library(tmp_path):
    files = {"logging/helper.py": "", "app.py": "import logging.handlers\nimport logging.helper\n"}
    graph = scan_imports(make_tree(tmp_path, files))
    assert pairs(graph) == [("app", "logging.handlers"), ("app", "logging.helper")]
    assert all(item.imported != "logging" for item in graph.imports)


def test_a_package_deep_in_a_bare_folder_does_not_hide_the_standard_library(tmp_path):
    files = {"logging/sub/__init__.py": "", "app.py": "import logging\nimport logging.handlers\n"}
    graph = scan_imports(make_tree(tmp_path, files))
    assert pairs(graph) == [("app", "logging"), ("app", "logging.handlers")]
    assert "logging" not in graph.tops


def test_the_top_names_of_the_repository_are_known(tmp_path):
    files = {**APP, "logging/helper.py": "", "tools/report.py": ""}
    graph = scan_imports(make_tree(tmp_path, files))
    assert graph.tops == frozenset({"lib", "apps", "tools"})


def test_a_regular_package_named_like_the_standard_library_wins_as_in_python(tmp_path):
    files = {"logging/__init__.py": "", "app.py": "import logging\n"}
    graph = scan_imports(make_tree(tmp_path, files))
    assert "logging" in graph.modules
    assert pairs(graph) == [("app", "logging")]


def test_the_first_line_is_the_first_in_the_file(tmp_path):
    files = {**APP, "lib/lazy.py": "def f():\n    import lib.logger\nimport lib.logger\n"}
    [found] = scan_imports(make_tree(tmp_path, files)).imports
    assert found.line == 2


def test_two_files_with_the_same_module_name_both_count(tmp_path):
    files = {
        "one/src/app/__init__.py": "",
        "one/src/app/core.py": "import app.ui\n",
        "one/src/app/ui.py": "",
        "two/src/app/__init__.py": "",
        "two/src/app/core.py": "import app.ui\n",
    }
    graph = scan_imports(make_tree(tmp_path, files), source_roots=("one/src", "two/src"))
    assert [item.path for item in graph.imports] == ["one/src/app/core.py", "two/src/app/core.py"]


def test_a_file_whose_details_cannot_be_read_is_skipped(tmp_path, monkeypatch):
    root = make_tree(tmp_path, {**APP, "lib/locked.py": "import apps.hud\n", "lib/open.py": "import lib.logger\n"})
    real_lstat = imports.os.lstat

    def lstat(path, *args, **kwargs):
        if str(path).endswith("locked.py"):
            raise PermissionError("denied")
        return real_lstat(path, *args, **kwargs)

    monkeypatch.setattr(imports.os, "lstat", lstat)
    assert pairs(scan_imports(root)) == [("lib.open", "lib.logger")]


def test_each_import_knows_its_file_and_line(tmp_path):
    graph = scan_imports(make_tree(tmp_path, {**APP, "lib/ipc/server.py": "\n\nimport lib.logger\n"}))
    [found] = graph.imports
    assert found == Import(importer="lib.ipc.server", imported="lib.logger", path="lib/ipc/server.py", line=3)


def test_source_roots_name_modules_from_inside_them(tmp_path):
    files = {
        "core/src/kalmetra/__init__.py": "",
        "core/src/kalmetra/filter.py": "from kalmetra import model\n",
        "core/src/kalmetra/model.py": "",
        "scripts/run.py": "import kalmetra.filter\n",
    }
    graph = scan_imports(make_tree(tmp_path, files), source_roots=("core/src",))
    assert "kalmetra.filter" in graph.modules
    assert pairs(graph) == [("kalmetra.filter", "kalmetra.model"), ("scripts.run", "kalmetra.filter")]


def test_tool_folders_and_configured_folders_are_skipped(tmp_path):
    files = {
        **APP,
        ".venv/lib/site.py": "import apps.hud\n",
        "node_modules/x/y.py": "import apps.hud\n",
        "lib/__pycache__/z.py": "import apps.hud\n",
        "docs/examples/demo.py": "import apps.hud\n",
        "docsextra/demo.py": "import apps.hud\n",
    }
    graph = scan_imports(make_tree(tmp_path, files), exclude=("docs",))
    assert pairs(graph) == [("docsextra.demo", "apps.hud")]


def test_files_that_cannot_be_parsed_are_skipped_and_listed(tmp_path):
    files = {**APP, "lib/broken.py": "def (:\n", "lib/nul.py": b"x = 1\x00\n", "lib/ok.py": "import lib.logger\n"}
    graph = scan_imports(make_tree(tmp_path, files))
    assert pairs(graph) == [("lib.ok", "lib.logger")]
    assert graph.unreadable == ("lib/broken.py", "lib/nul.py")


def test_a_declared_encoding_is_honoured(tmp_path):
    files = {**APP, "lib/latin.py": "# -*- coding: latin-1 -*-\nname = 'ação'\nimport lib.logger\n".encode("latin-1")}
    graph = scan_imports(make_tree(tmp_path, files))
    assert pairs(graph) == [("lib.latin", "lib.logger")]


def test_links_are_not_followed(tmp_path):
    outside = make_tree(tmp_path / "outside", {"evil/mod.py": "import apps.hud\n"})
    root = make_tree(tmp_path / "repo", APP)
    try:
        os.symlink(outside / "evil", root / "linked", target_is_directory=True)
        os.symlink(outside / "evil" / "mod.py", root / "lib" / "linked.py")
    except OSError:
        pytest.skip("this machine does not allow symbolic links")
    graph = scan_imports(root)
    assert pairs(graph) == []
    assert not any(module.startswith("linked") for module in graph.modules)


@pytest.mark.skipif(os.name != "nt", reason="junctions exist only on Windows")
def test_windows_junctions_are_not_followed(tmp_path):
    import _winapi

    outside = make_tree(tmp_path / "outside", {"evil/mod.py": "import apps.hud\n"})
    root = make_tree(tmp_path / "repo", APP)
    _winapi.CreateJunction(str(outside / "evil"), str(root / "linked"))
    assert (root / "linked" / "mod.py").is_file()
    graph = scan_imports(root)
    assert pairs(graph) == []
    assert not any(module.startswith("linked") for module in graph.modules)
