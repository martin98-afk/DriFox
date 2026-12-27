# -*- coding: utf-8 -*-
"""UIPluginRegistry 作用域键（P4b）。

统一会话架构下 scope=session_id 是权威键，window_id 为兼容别名：
  - set_context_provider / _build_card_context / unregister_window 接受 scope=，
    同时传 window_id 与 scope 时双写后两侧都可读；
  - _build_card_context 返回的 ctx 必含 session_id（provider 未给时从宿主当前会话补）。
"""
from __future__ import annotations

import pytest

from plugins.qt_frontend.ui_plugin_registry import FloatingCardInfo, UIPluginRegistry


@pytest.fixture()
def reg():
    r = UIPluginRegistry.get_instance()
    r.reset()
    yield r
    r.reset()


def _card_info(plugin="plug-scope", card="card-scope"):
    return FloatingCardInfo(plugin_name=plugin, card_id=card, widget_class=object, container="left")


def test_card_context_tracks_tab_sync_only_during_projection(reg):
    info = _card_info()
    reg.set_context_provider(lambda: {"tab_sync_in_progress": True}, scope="s")
    assert reg._build_card_context(info, scope="s")["tab_sync_in_progress"] is False
    with reg.tab_sync_guard():
        assert reg._build_card_context(info, scope="s")["tab_sync_in_progress"] is True
    assert reg._build_card_context(info, scope="s")["tab_sync_in_progress"] is False


def test_set_context_provider_accepts_scope_alias(reg):
    reg.set_context_provider(lambda: {"project_name": "P", "session_id": "s-1"}, scope="sess-1")

    ctx = reg._build_card_context(_card_info(), scope="sess-1")

    assert ctx["project_name"] == "P" and ctx["session_id"] == "s-1"


def test_context_provider_dual_writes_window_id_and_scope(reg):
    reg.set_context_provider(lambda: {"project_name": "P"}, window_id="win-1", scope="sess-1")

    assert reg._build_card_context(_card_info(), "win-1")["project_name"] == "P"
    assert reg._build_card_context(_card_info(), scope="sess-1")["project_name"] == "P"


def test_build_card_context_fills_session_id_from_host_session_manager(reg):
    class _Sess:
        session_id = "sess-live"

    class _SM:
        def get_current_session(self):
            return _Sess()

    class _Host:
        session_manager = _SM()

    reg.set_context_provider(lambda: {"main_widget": _Host()}, "win-x")

    ctx = reg._build_card_context(_card_info(), "win-x")

    assert ctx["session_id"] == "sess-live"


def test_build_card_context_keeps_provider_session_id(reg):
    reg.set_context_provider(lambda: {"session_id": "sess-provider"}, "win-x")
    ctx = reg._build_card_context(_card_info(), "win-x")
    assert ctx["session_id"] == "sess-provider"


def test_unregister_window_accepts_scope(reg):
    reg.set_context_provider(lambda: {"project_name": "P"}, scope="sess-1")
    reg._tab_card_visibility["sess-1"] = {"c1"}
    reg._workbench_card_scopes["sess-1"] = {"w1"}
    reg._active_tab_scope = "sess-1"

    reg.unregister_window("win-ignored", scope="sess-1")

    assert "sess-1" not in reg._context_providers
    assert "sess-1" not in reg._tab_card_visibility
    assert "sess-1" not in reg._workbench_card_scopes
    assert reg._active_tab_scope is None


def test_global_scope_alias_matches_global_window_id():
    from plugins.qt_frontend.widgets.cards.card_manager import GLOBAL_SCOPE, GLOBAL_WINDOW_ID

    assert GLOBAL_SCOPE == GLOBAL_WINDOW_ID


def test_resolve_tab_scope_prefers_active_session_id(reg, monkeypatch):
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    class _View:
        _window_id = "win-legacy"

    class _TM:
        def _current_view_session_id(self):
            return "sess-live"

        def get_current_window(self):
            return _View()

    monkeypatch.setattr(TabManagerWindow, "_instance", _TM())
    reg._active_tab_scope = None

    assert reg._resolve_tab_scope() == "sess-live"


def test_resolve_tab_scope_falls_back_to_window_id(reg, monkeypatch):
    from plugins.qt_frontend.widgets.tab_manager_window import TabManagerWindow

    class _View:
        _window_id = "win-legacy"

    class _TM:
        def _current_view_session_id(self):
            return ""

        def get_current_window(self):
            return _View()

    monkeypatch.setattr(TabManagerWindow, "_instance", _TM())
    reg._active_tab_scope = None

    assert reg._resolve_tab_scope() == "win-legacy"
