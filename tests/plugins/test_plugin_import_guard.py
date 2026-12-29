# -*- coding: utf-8 -*-
"""插件 import 守卫：白名单判定 / 聚合报告 / --strict 退出码。"""

from pathlib import Path


def test_allowed_and_denied():
    from tools.plugin_import_guard import classify

    assert classify("drifox_zero.sdk") is True
    assert classify("drifox_zero.contracts.capabilities") is True
    assert classify("plugins.qt_frontend.ui_plugin_registry") is False
    assert classify("plugins.extension_host.managers.plugin_config_store") is False
    assert classify("plugins.qt_frontend.utils.design_tokens") is False
    assert classify("plugins.qt_frontend.main_widget") is False
    assert classify("plugins.conversation_engine.core.conversation.backend") is False
    assert classify("os.path") is True  # 非 app.* 不属本守卫范围


def test_scan_reports_and_aggregates(tmp_path):
    from tools.plugin_import_guard import scan

    plug = tmp_path / "plugins" / "demo"
    (plug / "ui").mkdir(parents=True)
    (plug / "ui" / "__init__.py").write_text(
        "from plugins.qt_frontend.utils.design_tokens import Colors\n"
        "from drifox_zero.sdk import ToolResult\n"
        "import plugins.qt_frontend.main_widget\n",
        encoding="utf-8",
    )
    report = scan(tmp_path)
    assert report.violations["plugins.qt_frontend.utils.design_tokens"] == 1
    assert report.violations["plugins.qt_frontend.main_widget"] == 1
    assert "drifox_zero.sdk" not in report.violations
    assert "demo" in report.by_plugin


def test_submodule_counts_once_per_statement(tmp_path):
    """`from plugins.foundation.utils.utils import get_icon, get_app_data_dir` 只算 1 次（模块级去重）。"""
    from tools.plugin_import_guard import scan

    plug = tmp_path / "plugins" / "demo"
    plug.mkdir(parents=True)
    (plug / "x.py").write_text(
        "from plugins.foundation.utils.utils import get_icon, get_app_data_dir\n", encoding="utf-8"
    )
    report = scan(tmp_path)
    assert report.violations["plugins.foundation.utils.utils"] == 1


def test_skip_dirs(tmp_path):
    """deps / skills / examples / __pycache__ 不扫（第三方与示例代码不算违规）。"""
    from tools.plugin_import_guard import scan

    for d in ("deps", "skills", "examples"):
        p = tmp_path / "plugins" / "demo" / d
        p.mkdir(parents=True)
        (p / "m.py").write_text("import plugins.qt_frontend.main_widget\n", encoding="utf-8")
    report = scan(tmp_path)
    assert report.violations == {}


def test_syntax_error_skipped(tmp_path):
    from tools.plugin_import_guard import scan

    plug = tmp_path / "plugins" / "demo"
    plug.mkdir(parents=True)
    (plug / "bad.py").write_text("def (: pass\n", encoding="utf-8")
    report = scan(tmp_path)
    assert report.violations == {}


def test_main_exit_code(tmp_path, capsys):
    from tools import plugin_import_guard as guard

    plug = tmp_path / "plugins" / "demo"
    plug.mkdir(parents=True)
    (plug / "x.py").write_text("import plugins.qt_frontend.main_widget\n", encoding="utf-8")
    assert guard.main(["--root", str(tmp_path)]) == 0
    assert guard.main(["--root", str(tmp_path), "--strict"]) == 1


def test_main_clean_repo(tmp_path, capsys):
    from tools import plugin_import_guard as guard

    (tmp_path / "plugins").mkdir()
    assert guard.main(["--root", str(tmp_path), "--strict"]) == 0
    out = capsys.readouterr().out
    assert "越界 0 处" in out


def test_engine_stdlib_only_and_late_imports(tmp_path):
    from tools.eol_guard import write_text_keep_eol
    from tools.plugin_import_guard import main, scan

    engine = tmp_path / "drifox-zero/drifox_zero"
    engine.mkdir(parents=True)
    write_text_keep_eol(
        engine / "host.py", "import pathlib, loguru\nfrom plugins.ui import show\nfrom .context import Context\n"
    )
    folder = tmp_path / "plugins" / "demo" / "ui"
    folder.mkdir(parents=True)
    write_text_keep_eol(
        folder / "page.py",
        (
            "from importlib import import_module as resolve\n"
            "import sys\n"
            "other = 'plugins.storage'\n"
            "resolve(other + '.db')\n"
            "__import__('app.old')\n"
            "sys.modules.get('plugins.other.impl')\n"
            "from ...other import private\n"
            "from .. import local\n"
            "from drifox_zero.sdk import use\n"
        ),
    )
    assert scan(tmp_path).violations == {
        "loguru": 1,
        "plugins.ui": 1,
        "plugins.storage.db": 1,
        "app.old": 1,
        "plugins.other.impl": 1,
        "...other": 1,
    }
    assert main(["--strict", "--root", str(tmp_path)]) == 1


def test_services_must_be_declared_even_when_lookup_is_aliased(tmp_path):
    from tools.eol_guard import write_text_keep_eol
    from tools.plugin_import_guard import scan

    root = tmp_path / "plugins" / "demo"
    (root / ".drifox-plugin").mkdir(parents=True)
    write_text_keep_eol(root / ".drifox-plugin/plugin.json", '{"capabilities":["service.foo:one"]}')
    write_text_keep_eol(
        root / "dependencies.py",
        "from drifox_zero.application import link, service as _service\n"
        "from drifox_zero.sdk import use\n"
        'key = "service.foo:" + "two"\n'
        'one = link("service.foo:one")\n'
        "two = _service(key)\n"
        "from drifox_zero.sdk import use as bind\n"
        'bind("service.foo:one", "service.foo:eight")\n'
        'sdk.use("service.foo:one", "service.foo:nine")\n'
        'three = use("service.foo:three")\n'
        'from drifox_zero.sdk import caps_for as get\n'
        'get("service.foo:four", surface="ui")\n'
        'registry.get_service("service.foo:five")\n'
        'registry.publish_service("service.demo:six", pool, obj)\n'
        'pool.provide("service.demo:seven", callback)\n',
    )
    assert scan(tmp_path).violations == {
        "service.foo:two": 1,
        "service.foo:three": 1,
        "service.foo:four": 1,
        "service.foo:five": 1,
        "service.demo:six": 1,
        "service.demo:seven": 1,
        "service.foo:eight": 1,
        "service.foo:nine": 1,
    }
