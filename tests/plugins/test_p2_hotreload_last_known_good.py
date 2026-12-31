# -*- coding: utf-8 -*-
"""P2-2：热重载 last-known-good（T8.1 行 17 口径）。

四用例：坏版本重载失败旧版仍可用 / 修好自动恢复新版 / 静默写入 30s 内签名轮询兜底
恢复 / 新版成功前旧 registry 项不清空。
mtime 轮询用注入时钟/直接改 mtime，不真等 30s。
"""
import os
from pathlib import Path

import pytest
from loguru import logger

from plugins.tool_backend.loaders.plugin_tool_loader import PluginToolWatcher
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.tool_backend.toolkit.registry import ToolRegistry

GOOD_V1 = (
    "def register(registry):\n"
    "    registry.register('lg_tool',\n"
    "        {'description': 't', 'parameters': {'type': 'object', 'properties': {}}},\n"
    "        impl=lambda: 'v1', danger='safe')\n"
)
GOOD_V2 = GOOD_V1.replace("'v1'", "'v2'")
BAD = "raise RuntimeError('broken reload')\n" + GOOD_V1



@pytest.fixture()
def env(tmp_path, monkeypatch):
    """临时插件 + watcher + Settings 启用（finally 还原）。"""
    from plugins.foundation.utils.config import Settings

    tools = tmp_path / "lg-plug" / "tools"
    tools.mkdir(parents=True)
    (tools / "t.py").write_text(GOOD_V1, encoding="utf-8")
    cfg = Settings.get_instance()
    saved = list(cfg.enabled_plugins.value or [])
    cfg.enabled_plugins.value = saved + ["lg-plug"]
    reg = ToolRegistry.get_instance()
    watcher = PluginToolWatcher(registry=reg, roots=[tmp_path])
    yield tmp_path, watcher, reg
    cfg.enabled_plugins.value = saved
    reg.unregister("lg_tool")


def test_bad_reload_keeps_old_usable(env):
    """坏版本重载失败：旧版仍可用（impl 仍为 v1）。"""
    tmp_path, watcher, reg = env
    watcher.reload_plugin("lg-plug")
    assert reg.get("lg_tool").impl() == "v1"
    # 磁盘换成坏版本（import 即炸）
    (tmp_path / "lg-plug" / "tools" / "t.py").write_text(BAD, encoding="utf-8")
    watcher.reload_plugin("lg-plug")  # 不应抛
    assert reg.get("lg_tool") is not None
    assert reg.get("lg_tool").impl() == "v1"  # last-known-good


def test_registry_item_not_cleared_before_new_success(env):
    """新版成功前：旧 registry 项不清空（对象保留，非占位）。"""
    tmp_path, watcher, reg = env
    watcher.reload_plugin("lg-plug")
    old_entry = reg.get("lg_tool")
    (tmp_path / "lg-plug" / "tools" / "t.py").write_text(BAD, encoding="utf-8")
    watcher.reload_plugin("lg-plug")
    assert reg.get("lg_tool") is old_entry


def test_fixed_version_auto_recovers(env):
    """修好后重载自动恢复新版（impl v2）。"""
    tmp_path, watcher, reg = env
    watcher.reload_plugin("lg-plug")
    (tmp_path / "lg-plug" / "tools" / "t.py").write_text(BAD, encoding="utf-8")
    watcher.reload_plugin("lg-plug")
    assert reg.get("lg_tool").impl() == "v1"
    (tmp_path / "lg-plug" / "tools" / "t.py").write_text(GOOD_V2, encoding="utf-8")
    watcher.reload_plugin("lg-plug")
    assert reg.get("lg_tool").impl() == "v2"


def test_silent_write_signature_poll(tmp_path, monkeypatch, log_capture):
    """静默写入（错过 watchfiles）→ 30s 周期签名比对兜底触发重载。"""
    plug = tmp_path / "sig-plug"
    ui = plug / "ui"
    ui.mkdir(parents=True)
    (ui / "__init__.py").write_text("MARK = 1\n", encoding="utf-8")

    reg_ui = UIPluginRegistry.__new__(UIPluginRegistry)
    reg_ui._ui_signatures = {"sig-plug": reg_ui._compute_ui_signature(plug)}
    reg_ui._plugin_paths = {"sig-plug": str(plug)}
    reloaded_calls = []
    monkeypatch.setattr(reg_ui, "reload_plugin", lambda name, path: reloaded_calls.append(name) or True)

    # 静默写入：新文件 + 直接改 mtime（不真等）
    (ui / "extra.py").write_text("MARK = 2\n", encoding="utf-8")
    future = reg_ui._compute_ui_signature(plug) + 100
    os.utime(ui / "extra.py", (future, future))

    assert reg_ui.poll_silent_ui_changes() == ["sig-plug"]
    assert reloaded_calls == ["sig-plug"]
    # 无变化再轮询：不重复触发
    assert reg_ui.poll_silent_ui_changes() == []


@pytest.mark.parametrize("bad", ["def register(:", GOOD_V2 + "    raise RuntimeError('no')\n", GOOD_V2.replace("'safe'", "'bad'")])
def test_tool_reload_transaction(env, bad):
    import sys
    from tools.eol_guard import write_text_keep_eol

    root, watcher, reg = env
    watcher.reload_plugin("lg-plug")
    old = reg.get("lg_tool")
    module = sys.modules[old.impl.__module__]
    calls = []
    old.metadata["on_plugin_unload"] = lambda: calls.append(1)
    version = reg.version
    write_text_keep_eol(root / "lg-plug/tools/t.py", bad)
    assert watcher.reload_plugin("lg-plug") is False
    assert reg.get("lg_tool") is old and sys.modules[old.impl.__module__] is module
    assert reg.version == version and not calls
    watcher.unload_plugin("lg-plug")
    assert calls == [1]


def test_reload_and_dispose_once(env, monkeypatch):
    import sys
    from types import ModuleType
    from plugins.tool_backend.loaders import plugin_tool_loader as loader
    from tools.eol_guard import write_text_keep_eol

    root, watcher, reg = env
    watcher.reload_plugin("lg-plug")
    calls = []
    old = reg.get("lg_tool")
    old.metadata["on_plugin_unload"] = lambda: calls.append("old")
    other = ModuleType("_plugin_tool_lg-plug_more_example")
    other.__drifox_tool_owner__ = "lg-plug_more"
    monkeypatch.setitem(sys.modules, other.__name__, other)
    monkeypatch.setattr("plugins.extension_host.loaders._roots._ordered_plugin_dirs", lambda *_: pytest.fail("不应遍历其他插件"))
    write_text_keep_eol(root / "lg-plug/tools/t.py", GOOD_V2)
    watcher.reload_plugin("lg-plug")
    assert calls == ["old"] and reg.get("lg_tool").impl() == "v2"
    def close():
        calls.append("new")

    reg.get("lg_tool").metadata["on_plugin_unload"] = close
    reg.register("lg_extra", {}, danger="safe", source="plugin:lg-plug", metadata={"on_plugin_unload": close})
    watcher.unload_plugin("lg-plug")
    watcher.unload_plugin("lg-plug")
    assert calls == ["old", "new"] and reg.get("lg_extra") is None
    assert sys.modules[other.__name__] is other
    assert old.impl.__module__ not in sys.modules


def test_rescan_disposes_detached_resources(env, monkeypatch):
    from plugins.tool_backend.loaders import plugin_tool_loader as loader

    root, watcher, reg = env
    monkeypatch.setattr("plugins.extension_host.loaders._roots._is_selected_plugin_dir", lambda path: path.name == "lg-plug")
    watcher.scan_now()
    calls = []
    reg.get("lg_tool").metadata["on_plugin_unload"] = lambda: calls.append(1)
    watcher.scan_now()
    assert calls == [1]
    watcher.unload_plugin("lg-plug")


def test_shared_resource_and_filter_rollback(env):
    from tools.eol_guard import write_text_keep_eol

    root, watcher, reg = env
    path = root / "lg-plug/tools/t.py"
    code = GOOD_V1 + (
        "    from plugins.tool_backend.toolkit.registry import ToolRegistry\n"
        "    ToolRegistry.get_instance().register_schema_filter('lg-plug', lambda schemas, ctx: ['v1'])\n"
    )
    write_text_keep_eol(path, code)
    watcher.reload_plugin("lg-plug")
    first = reg._schema_filters["lg-plug"]
    write_text_keep_eol(path, code.replace("v1", "v2") + "    raise ValueError('fail')\n")
    watcher.reload_plugin("lg-plug")
    assert reg._schema_filters["lg-plug"] is first
    watcher.unload_plugin("lg-plug")
    assert "lg-plug" not in reg._schema_filters


def test_shared_cleanup_and_exception_isolation():
    from types import SimpleNamespace
    from plugins.tool_backend.loaders.plugin_tool_loader import _dispose

    calls = []

    class Manager:
        def close(self):
            calls.append("close")

    def fail():
        raise RuntimeError("单个回调报错不阻塞其余资源")

    def entry(fn):
        return SimpleNamespace(name="demo", metadata={"on_plugin_unload": fn})

    manager = Manager()
    _dispose([entry(manager.close)], [entry(manager.close)])
    assert not calls
    _dispose([entry(fail), entry(manager.close), entry(manager.close)])
    assert calls == ["close"]


def test_failed_reload_does_not_broadcast_success(env, monkeypatch):
    from types import SimpleNamespace
    from plugins.extension_host.builtin_reloaders import _reload_tools
    from plugins.tool_backend.loaders import plugin_tool_loader
    from tools.eol_guard import write_text_keep_eol

    root, watcher, reg = env
    monkeypatch.setattr(plugin_tool_loader, "ensure_plugin_tool_watcher", lambda: watcher)
    calls = []
    watcher.on_tools_reloaded(lambda: calls.append(reg.get("lg_tool").impl()))
    ctx = SimpleNamespace(plugin_name="lg-plug", plugin=object())
    assert _reload_tools(ctx) is True
    write_text_keep_eol(root / "lg-plug/tools/t.py", BAD)
    assert _reload_tools(ctx) is False
    assert calls == ["v1"]
    watcher.unload_plugin("lg-plug")


@pytest.mark.parametrize("failure", ["raise SystemExit(2)", "    raise SystemExit(2)", "    yield 1"])
def test_failed_exit_or_deferred_registration_preserves_tool(env, failure):
    from tools.eol_guard import write_text_keep_eol

    tmp_path, watcher, reg = env
    try:
        watcher.reload_plugin("lg-plug")
        old = reg.get("lg_tool")
        assert old.impl() == "v1"
        path = tmp_path / "lg-plug/tools/t.py"
        write_text_keep_eol(path, GOOD_V2 + failure + "\n")
        assert not watcher.reload_plugin("lg-plug")
        assert reg.get("lg_tool") is old
        write_text_keep_eol(path, GOOD_V2)
        watcher.reload_plugin("lg-plug")
        assert reg.get("lg_tool").impl() == "v2"
    finally:
        watcher.unload_plugin("lg-plug")
