"""Window contracts at the desktop and WebChannel entry points."""

import json
from pathlib import Path
import runpy

import pytest
from PyQt5.QtCore import pyqtSignal
from PyQt5.QtWidgets import QWidget

from drifox_zero.capabilities.registry import CapabilityRegistry
from plugins.qt_frontend.capabilities import ui_core
from plugins.qt_frontend.capabilities.frontend_binding import _Connection


class Tabs(QWidget):
    activeTabChanged = pyqtSignal(int)

    def get_current_window(self):
        return next(iter(self._windows), None)

    def open_workbench_tab(self, key):
        return key == "docs"

    def refresh_workbench(self):
        self.refreshed = True


@pytest.fixture
def desktop(qapp, monkeypatch):
    tabs = Tabs()
    selected, owner = QWidget(tabs), QWidget(tabs)
    selected._window_id = "z"
    owner._window_id = "a"
    owner.backend = QWidget(owner)
    owner._current_session_id = "s"
    owner._current_project = "p"
    owner._current_workdir = {"p": "/tmp/p"}
    tabs._windows = [selected, owner]
    monkeypatch.setattr(ui_core, "_resolve_tab_window", lambda: tabs)
    registry = CapabilityRegistry()
    caps = {"window." + name for name in ("active", "current", "list", "events", "focus_main", "workbench")}
    for cap in caps:
        registry.register(cap, getattr(ui_core, "_" + cap.replace(".", "_")))
    pool = registry.build_pool(surface="ui", plugin="demo", host=owner, declared=caps)
    link = _Connection(pool, None, False, features=caps)
    yield tabs, link, registry
    link.retire()
    registry.clear()
    tabs.close()
    tabs.deleteLater()


def test_web_window_views(desktop):
    tabs, link, _ = desktop
    root = Path(__file__).resolve().parents[2]
    bridge = runpy.run_path(
        str(root / "plugins/system-skills/skills/ui-plugin-creator/assets/web_frontend/__init__.py")
    )["Bridge"](tabs, link, None)

    def call(action, **params):
        return json.loads(bridge.call(json.dumps(dict(action=action, params=params))))

    assert call("window.active") == {"result": {"window_id": "z"}}
    assert call("window.current") == {"result": dict(window_id="a", session_id="s", project="p", workdir="/tmp/p")}
    assert call("window.list") == {"result": ["a", "z"]}
    assert call("window.focus_main") == {"result": True}
    assert call("window.workbench.open", key="docs") == {"result": True}
    assert call("window.workbench.open", key="unknown") == {"result": False}
    assert call("window.workbench.refresh") == {"result": True}
    assert tabs.refreshed
    assert call("window.workbench.collapse_if_auto") == {"result": False}
    assert call("window.events") == {"result": {"revision": 0, "index": None}}
    tabs.activeTabChanged.emit(2)
    assert call("window.events") == {"result": {"revision": 1, "index": 2}}
    assert "error" in call("window.events", callback="unsafe")
    assert "error" in call("window.workbench.refresh", receipt=False)
    for action in ("window.host", "window.workbench.page", "window.workbench.open_tab"):
        assert "error" in call(action)
    assert "error" in call("window.current", view=False)
    assert "error" in call("window.workbench.update_tab", tab_id="x", title="X", icon="bad")
    tabs._windows.clear()
    assert call("window.active") == {"result": None}
    assert call("window.list") == {"result": []}


def test_window_scope_and_retirement(desktop):
    tabs, link, registry = desktop
    events = _Connection(link._ready, None, False, features=["window.events"])
    for action in link.desktop("describe")["actions"]:
        if action.startswith("window.") and action != "window.events":
            with pytest.raises(PermissionError):
                events.desktop(action)
    assert events.desktop("window.events") == {"revision": 0, "index": None}
    tabs.activeTabChanged.emit(3)
    tabs.activeTabChanged.emit(0)
    assert events.desktop("window.events") == {"revision": 2, "index": 0}
    assert link.desktop("window.events") == {"revision": 0, "index": None}
    assert tabs.receivers(tabs.activeTabChanged) == 2
    events.retire()
    assert tabs.receivers(tabs.activeTabChanged) == 1
    registry.unregister("window.events")
    assert tabs.receivers(tabs.activeTabChanged) == 0
    with pytest.raises(PermissionError):
        link.desktop("window.events")


def test_workbench_scope(desktop, monkeypatch):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    _, link, _ = desktop
    calls = []
    registry = UIPluginRegistry.get_instance()
    monkeypatch.setattr(
        registry,
        "update_workbench_plugin_tab",
        lambda plugin, tab_id, **kwargs: calls.append((plugin, tab_id, kwargs)) or True,
    )
    monkeypatch.setattr(
        registry, "close_workbench_plugin_tab", lambda plugin, tab_id: calls.append((plugin, tab_id)) or True
    )
    assert link.desktop("window.workbench.update_tab", tab_id="t", title="Title")
    assert link.desktop("window.workbench.close_tab", tab_id="t")
    with pytest.raises(ValueError):
        link.desktop("window.workbench.close_tab", tab_id="t", plugin="other")
    with pytest.raises(ValueError):
        link.desktop("window.workbench.open", key={"id": "docs"})
    assert calls == [("demo", "t", {"title": "Title", "icon": None}), ("demo", "t")]


def test_studio_delivery_checks_owner(desktop):
    from concurrent.futures import Future
    from importlib import import_module
    from types import SimpleNamespace

    _, link, _ = desktop
    studio = import_module("plugins.desktop-studio.ui").Studio
    scene = SimpleNamespace(inspect=lambda query, offset: {"query": query})
    sender = SimpleNamespace(pool=link._ready, ensure=lambda: scene)
    for window, session in (("z", "s"), ("a", "other"), ("a", "s")):
        result = Future()
        studio.deliver(sender, (result, window, session, "inspect", {"query": "hello"}))
        if (window, session) == ("a", "s"):
            assert result.result() == {"query": "hello"}
        else:
            with pytest.raises(PermissionError):
                result.result()
