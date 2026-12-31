"""冷启动等候插件上下文时，绘制和窗口退出仍可进行。"""

import threading
from functools import partial
from types import SimpleNamespace
from typing import cast
from unittest.mock import Mock

from plugins.extension_host.services import ui_startup


def test_background_context_and_icon_prewarm_only_for_current_eligible_plugins(monkeypatch):
    host = Mock()
    started = threading.Event()
    proceed = threading.Event()
    ready = threading.Event()
    icons = []
    resolved = threading.Event()

    def prepare():
        started.set()
        proceed.wait(3)

    class Plugin:
        def __init__(self, name):
            self.name = name
            self.load_blocked = name == "blocked"
            self.disabled_by_user = name == "off"

        def has_component(self, component):
            return self.name != "no-ui"

        @property
        def icon_config(self):
            icons.append((self, threading.get_ident()))
            resolved.set()

    plugins = [Plugin(name) for name in ("blocked", "disabled", "off", "no-ui", "enabled")]
    original = plugins[-1]
    manager = SimpleNamespace(get_enabled_plugins=lambda: plugins, disabled_keys=lambda: {"disabled:ui"})
    manager.iter_load_order = manager.get_enabled_plugins
    monkeypatch.setattr(ui_startup, "_manager", lambda: manager)
    monkeypatch.setattr(ui_startup, "_host_service", lambda: host)
    monkeypatch.setattr(ui_startup, "_prepare_context", prepare)
    release = ui_startup.hold(ready=ready)
    try:
        assert started.wait(2)
        assert not ready.is_set()
        plugins[-1] = Plugin("enabled")
    finally:
        proceed.set()
    assert ready.wait(2) and resolved.wait(2)
    assert len(icons) == 1 and icons[0][0] is original
    assert icons[0][1] != threading.get_ident()
    release()
    release()
    host.resume_deferred.assert_called_once()


def test_close_during_context_wait_skips_icons_and_releases_once(monkeypatch):
    host = Mock()
    ready, proceed = threading.Event(), threading.Event()
    plugin = Mock(load_blocked=False, disabled_by_user=False)
    manager = SimpleNamespace(get_enabled_plugins=lambda: [plugin], iter_load_order=lambda: [plugin], disabled_keys=set)
    monkeypatch.setattr(ui_startup, "_manager", lambda: manager)
    monkeypatch.setattr(ui_startup, "_host_service", lambda: host)
    monkeypatch.setattr(ui_startup, "_prepare_context", lambda: proceed.wait(3))
    release = ui_startup.hold(ready=ready)
    release()
    release()
    proceed.set()
    assert ready.wait(2)
    host.resume_deferred.assert_called_once()
    assert "icon_config" not in plugin._mock_children


def test_context_wait_keeps_qt_responsive_and_loads_once(qtbot):
    from PyQt5.QtCore import QTimer

    from plugins.qt_frontend.main_widget import OpenAIChatToolWindow

    ready = threading.Event()
    calls = []
    window = SimpleNamespace(
        _safe_timer_call=lambda cb: cb(),
        _load_ui_plugins_step=lambda *args: calls.append(args),
    )
    window._wait_for_plugin_context = partial(
        OpenAIChatToolWindow._wait_for_plugin_context, cast(OpenAIChatToolWindow, window)
    )
    window._wait_for_plugin_context(ready, ("plugin",), "done")
    assert not calls
    QTimer.singleShot(0, ready.set)
    qtbot.waitUntil(lambda: len(calls) == 1)
    assert calls == [(("plugin",), 0, 0, "done")]
