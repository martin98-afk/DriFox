# -*- coding: utf-8 -*-
"""UI 补充能力：window.current（语义快照）/ window.workbench / ui.events /
command.* / plugin.control。"""
from types import SimpleNamespace

import pytest


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    from drifox_zero.capabilities import bootstrap
    from drifox_zero.capabilities.registry import CapabilityRegistry

    CapabilityRegistry.reset_instance()
    bootstrap.reset_bootstrap()
    yield
    CapabilityRegistry.reset_instance()
    bootstrap.reset_bootstrap()


def _pool(declared, monkeypatch, tm=None, host=None):
    from drifox_zero.capabilities.bootstrap import ensure_registered
    from drifox_zero.capabilities.registry import CapabilityRegistry
    import plugins.qt_frontend.capabilities.ui_core as ui_core

    ensure_registered("ui")
    if tm is not None:
        monkeypatch.setattr(ui_core, "_resolve_tab_window", lambda: tm)
    if host is None:
        host = SimpleNamespace(_window_id="w1", window=lambda: "W", backend=None)
    return CapabilityRegistry.get_instance().build_pool(
        surface="ui", host=host, plugin="demo", declared=declared
    )


# ──────────────── window.current（语义快照，不给裸窗口） ────────────────


class _Tm:
    def __init__(self, win=None):
        self._win = win
        self.activeTabChanged = _Sig()
        self.refreshed = 0
        self.opened = []

    def get_current_window(self):
        return self._win


class _Sig:
    def __init__(self):
        self.slots = []

    def connect(self, s):
        self.slots.append(s)

    def disconnect(self, s):
        if s not in self.slots:
            raise TypeError("未连接")
        self.slots.remove(s)

    def emit(self, *a):
        for s in list(self.slots):
            s(*a)


def test_window_current_returns_semantic_snapshot(monkeypatch):
    """关键：不给裸窗口对象，只给语义字段（否则插件仍会摸 _current_*）。"""
    win = SimpleNamespace(
        backend="BE",
        _current_session_id="s1",
        _current_project="proj",
        _current_workdir={"proj": "/tmp/x"},
    )
    pool = _pool({"window.current"}, monkeypatch, tm=_Tm(win))
    snap = pool["window.current"]()
    assert snap == {
        "window_id": "",
        "backend": "BE",
        "session_id": "s1",
        "project": "proj",
        "workdir": "/tmp/x",
    }
    # 不得暴露窗口对象本身
    assert not any(v is win for v in snap.values())


def test_window_current_none_when_no_window(monkeypatch):
    pool = _pool({"window.current"}, monkeypatch, tm=_Tm(None))
    assert pool["window.current"]() is None


def test_window_current_workdir_falls_back_to_resolver(monkeypatch):
    """_current_workdir 无该项目时回落 _resolve_project_workdir()。"""
    win = SimpleNamespace(
        backend=None,
        _current_session_id="",
        _current_project="p",
        _current_workdir={},
        _resolve_project_workdir=lambda: "/tmp/y",
    )
    pool = _pool({"window.current"}, monkeypatch, tm=_Tm(win))
    assert pool["window.current"]()["workdir"] == "/tmp/y"


# ──────────────── window.workbench ────────────────


def test_window_workbench_open_and_refresh(monkeypatch):
    tm = _Tm()
    tm.open_workbench_tab = lambda key: tm.opened.append(key)
    tm.refresh_workbench = lambda: setattr(tm, "refreshed", tm.refreshed + 1)
    pool = _pool({"window.workbench"}, monkeypatch, tm=tm)
    api = pool["window.workbench"]
    api["open"]("docs")
    api["refresh"]()
    assert tm.opened == ["docs"]
    assert tm.refreshed == 1


def test_window_workbench_without_tm_is_noop(monkeypatch):
    pool = _pool({"window.workbench"}, monkeypatch, tm=None)
    api = pool["window.workbench"]
    api["open"]("docs")  # 不应抛异常
    api["refresh"]()
    assert api["page"]("docs") is None


def test_window_workbench_page_returns_plugin_page(monkeypatch):
    """page(key)：插件取自己的页面实例做原位操作（file-tree 预览定位用）。"""
    page = object()
    tm = _Tm()
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    monkeypatch.setattr(UIPluginRegistry, "open_workbench_page", lambda self, key: page if key == "file-tree" else None)
    pool = _pool({"window.workbench"}, monkeypatch, tm=tm)
    api = pool["window.workbench"]
    assert api["page"]("file-tree") is page
    assert api["page"]("other") is None


def test_window_workbench_open_close_update_tab(monkeypatch):
    """open_tab / close_tab / update_tab 透传到注册表并带上当前插件名。"""
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry

    calls = []
    inst = UIPluginRegistry.get_instance()
    monkeypatch.setattr(
        inst,
        "open_workbench_plugin_tab",
        lambda plugin, tab_id, title, widget=None, *, activate=True, on_close=None, opener_tab_id="": calls.append(
            ("open", plugin, tab_id, title, widget, activate, opener_tab_id)
        )
        or True,
    )
    monkeypatch.setattr(
        inst,
        "close_workbench_plugin_tab",
        lambda plugin, tab_id: calls.append(("close", plugin, tab_id)) or True,
    )
    monkeypatch.setattr(
        inst,
        "update_workbench_plugin_tab",
        lambda plugin, tab_id, *, title=None, icon=None: calls.append(("update", plugin, tab_id, title, icon)) or True,
    )
    pool = _pool({"window.workbench"}, monkeypatch, tm=_Tm())
    api = pool["window.workbench"]
    widget = object()
    assert api["open_tab"]("t1", "标题", widget, activate=False, opener_tab_id="origin") is True
    assert api["close_tab"]("t1") is True
    assert api["update_tab"]("t1", title="新标题") is True
    assert calls == [
        ("open", "demo", "t1", "标题", widget, False, "origin"),
        ("close", "demo", "t1"),
        ("update", "demo", "t1", "新标题", None),
    ]


# ──────────────── ui.events ────────────────


def test_ui_events_subscribe_and_release(monkeypatch):
    from drifox_zero.capabilities.registry import CapabilityRegistry

    got = []
    pool = _pool({"ui.events"}, monkeypatch)
    pull = pool["ui.events"]()
    pull["subscribe"]("theme_changed", lambda p: got.append(p))
    try:
        from plugins.foundation.infra.ui_event_bus import UIEventBus

        UIEventBus.get_instance().publish("theme_changed", theme_id="t1")
        assert got == [{"theme_id": "t1"}]
        CapabilityRegistry.get_instance().release_plugin("demo")
        UIEventBus.get_instance().publish("theme_changed", theme_id="t2")
        assert got == [{"theme_id": "t1"}]  # 已退订
    finally:
        CapabilityRegistry.get_instance().release_plugin("demo")


def test_ui_events_publish(monkeypatch):
    got = []
    pool = _pool({"ui.events"}, monkeypatch)
    pull = pool["ui.events"]()
    try:
        from plugins.foundation.infra.ui_event_bus import UIEventBus

        UIEventBus.get_instance().subscribe("cap_probe", lambda p: got.append(p), plugin_name="demo")
        pull["publish"]("cap_probe", k=1)
        assert got == [{"k": 1}]
    finally:
        CapabilityRegistry_cleanup()


def test_session_history_exposes_bounded_message_window(monkeypatch):
    import plugins.qt_frontend.capabilities.history_core as history_core

    expected = {"messages": [{"message_index": 12}], "has_more_before": True}
    monkeypatch.setattr(history_core, "_history", lambda: SimpleNamespace(
        get_session_message_window=lambda sid, **kwargs: (sid, kwargs, expected)
    ))

    api = history_core._session_history(None)
    result = api["message_window"](
        "session-x", before_index=20, limit=8, content_limit=500, message_around_id="12:abc123"
    )

    assert result == (
        "session-x",
        {"before_index": 20, "limit": 8, "content_limit": 500, "message_around_id": "12:abc123"},
        expected,
    )


def test_session_history_exposes_content_search(monkeypatch):
    import plugins.qt_frontend.capabilities.history_core as history_core

    expected = [{"session_id": "session-x", "message_id": "3:abc"}]
    monkeypatch.setattr(
        history_core,
        "_history",
        lambda: SimpleNamespace(search_session_content=lambda query, **kwargs: (query, kwargs, expected)),
    )

    api = history_core._session_history(None)
    result = api["search_content"]("distinct phrase", session_ids=["session-x"], limit=12)

    assert result == (
        "distinct phrase",
        {"session_ids": ["session-x"], "limit": 12, "is_cancelled": None},
        expected,
    )


def CapabilityRegistry_cleanup():
    from plugins.foundation.infra.ui_event_bus import UIEventBus

    UIEventBus.get_instance().unsubscribe_plugin("demo")


# ──────────────── command.* ────────────────


def test_command_read(monkeypatch):
    pool = _pool({"command.read"}, monkeypatch)
    api = pool["command.read"]()
    names = api["all"]()
    assert isinstance(names, (list, dict, set))


def test_command_reload(monkeypatch):
    pool = _pool({"command.reload"}, monkeypatch)
    api = pool["command.reload"]()
    api["reload"]()  # 不应抛异常


# ──────────────── plugin.control ────────────────


def test_plugin_control_watcher_and_reload(monkeypatch):
    pool = _pool({"plugin.control"}, monkeypatch)
    api = pool["plugin.control"]()
    assert set(api) == {
        "suppress_watcher",
        "resume_watcher",
        "reload",
        "unload_ui",
        "reload_ui",
        "stop_gateways",
        "dependencies",
        "runtime",
    }
    assert api["runtime"]("missing-plugin")["scopes"] == []
    graph = api["dependencies"]()
    assert graph["bindings"] == []
    assert {"id": "session.background", "plugin": "session_service", "surface": "ui"} in graph["services"]
    assert {"id": "input.read", "plugin": "qt_frontend", "surface": "ui"} in graph["services"]
    api["suppress_watcher"]()
    api["resume_watcher"]()
    api["reload"]("some-plugin")


def test_window_active_returns_window_object(monkeypatch):
    """window.active 必须返回窗口对象本身（调用点要调它的方法）。

    回归：history-manager 的 _active_window() 有 9 个调用点做
    win._on_history_session_selected(...) 之类，改成语义快照会直接
    AttributeError: 'dict' object has no attribute ...
    """
    win = SimpleNamespace(_window_id="w1")
    pool = _pool({"window.active"}, monkeypatch, tm=_Tm(win))
    assert pool["window.active"]() is win
