"""插件市场的检查任务随注册表卸载，过期信号不能污染下一轮。"""

import sys
import threading
from importlib import import_module
from pathlib import Path

import pytest

from plugins.qt_frontend.loaders.webview_imports import ui_package
from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

NAME = "plugin-marketplace"
PATH = Path(__file__).resolve().parents[2] / "plugins" / NAME


@pytest.fixture
def registered(qapp):
    registry = UIPluginRegistry()
    assert registry.load_plugin(NAME, PATH)
    try:
        root, modules = ui_package(NAME)
        yield registry, modules[root]
    finally:
        registry.unload_plugin(NAME)


def test_deferred_controller_receives_current_registry(registered):
    registry, ui = registered
    assert ui.__name__ + ".controller" not in sys.modules
    page = registry.get_floating_cards()[NAME].widget_class()
    try:
        assert page._ctl is not None
        assert ui.controller.ui_registry is ui.ui_registry
        assert not hasattr(ui.controller.ui_registry, "_registry")
    finally:
        page.deleteLater()


def test_badges_and_reload_do_not_load_the_page(registered):
    registry, ui = registered
    previous = registry.get_floating_cards()[NAME].widget_class
    ui.sync_sidebar_badge_count(3)
    info = registry.get_floating_cards()[NAME]
    assert info.metadata["sidebar_badge"] == "3" and info.widget_class is previous
    assert ui.__name__ + ".page" not in sys.modules
    assert registry.load_plugin(NAME, PATH)
    with pytest.raises(ImportError):
        previous()
    assert ui.__name__ + ".page" not in sys.modules


def test_reload_cancels_both_timers_and_rejects_late_signals(registered, monkeypatch):
    registry, ui = registered
    old = ui._bridge
    assert old.first.isSingleShot() and old.first.interval() == 90_000
    assert old.periodic.interval() == 1_800_000
    assert old.first.isActive() and old.periodic.isActive()
    received = []
    monkeypatch.setattr(ui, "_on_auto_update_done", lambda *args: received.append(args))
    assert registry.load_plugin(NAME, PATH)
    assert not old.first.isActive() and not old.periodic.isActive()
    assert ui._bridge is None and ui.ui_registry is None
    old.finished.emit(1, 0, "旧结果", 1, 2)
    assert not received
    root, modules = ui_package(NAME)
    assert modules[root]._bridge.first.isActive()


def test_check_reads_settings_off_thread_and_publishes_once(registered, qtbot, monkeypatch):
    _, ui = registered
    manager = import_module(ui.__name__ + ".marketplace_manager")
    reads = []
    deliveries = []

    def enabled():
        reads.append(threading.current_thread())
        return False

    def check(*, execute):
        assert execute is False
        return {"pending": 2, "checked": 3}

    monkeypatch.setattr(manager, "get_auto_update_enabled", enabled)
    monkeypatch.setattr(manager, "run_auto_update_check", check)
    monkeypatch.setattr(ui, "sync_sidebar_badge_count", lambda n: deliveries.append((n, threading.current_thread())))
    ui._bridge.tick()
    ui._bridge.tick()
    qtbot.waitUntil(lambda: not ui._bridge.busy, timeout=3000)
    assert len(reads) == 1 and reads[0] is not threading.main_thread()
    assert deliveries == [(2, threading.main_thread())]
