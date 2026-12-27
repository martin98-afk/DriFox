# -*- coding: utf-8 -*-
"""能力池宿主代理 UIHost（P4b）：进程唯一、动态转发当前活跃对话窗口、池进程一份。"""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from plugins.qt_frontend import ui_host


@pytest.fixture(autouse=True)
def _reset_pool():
    ui_host.reset_ui_pool()
    yield
    ui_host.reset_ui_pool()


def test_ui_host_forwards_attrs_to_active_window(monkeypatch):
    marker = object()
    win = SimpleNamespace(_window_id="win-9", _current_project="P1", marker=marker)
    monkeypatch.setattr("plugins.extension_host.capabilities.resolve.active_main_widget", lambda: win)

    host = ui_host.get_ui_host()

    assert host._window_id == "win-9"
    assert host._current_project == "P1"
    assert host.marker is marker
    assert bool(host) is True


def test_ui_host_follows_window_switch(monkeypatch):
    a = SimpleNamespace(_window_id="win-a")
    b = SimpleNamespace(_window_id="win-b")
    holder = {"win": a}
    monkeypatch.setattr("plugins.extension_host.capabilities.resolve.active_main_widget", lambda: holder["win"])

    host = ui_host.get_ui_host()
    assert host._window_id == "win-a"
    holder["win"] = b
    assert host._window_id == "win-b"


def test_ui_host_missing_attr_raises(monkeypatch):
    monkeypatch.setattr("plugins.extension_host.capabilities.resolve.active_main_widget", lambda: None)

    with pytest.raises(AttributeError):
        ui_host.get_ui_host()._window_id


def test_ui_host_accepts_instance_state_writes(monkeypatch):
    """state.kv 会写 host._cap_kv：必须落在 UIHost 自身（进程级能力状态）。"""
    monkeypatch.setattr("plugins.extension_host.capabilities.resolve.active_main_widget", lambda: None)
    host = ui_host.get_ui_host()
    try:
        host._cap_kv = {"k": 1}
        assert host._cap_kv == {"k": 1}
    finally:
        del host._cap_kv


def test_get_ui_pool_is_process_wide_and_uses_ui_host():
    pool = ui_host.get_ui_pool()
    assert pool is not None
    assert pool._host is ui_host.get_ui_host()
    assert ui_host.get_ui_pool() is pool
    assert ui_host.get_ui_host() is ui_host.get_ui_host()


def test_build_ui_capabilities_shares_process_pool_across_windows():
    import plugins.qt_frontend.main_widget as mw

    class _WinA:
        _build_ui_capabilities = mw.OpenAIChatToolWindow._build_ui_capabilities

    class _WinB:
        _build_ui_capabilities = mw.OpenAIChatToolWindow._build_ui_capabilities

    a = _WinA()._build_ui_capabilities()
    b = _WinB()._build_ui_capabilities()
    if type(a).__name__ == "CapabilityPool" and not a._providers:
        return  # 注册失败兜底空池（不要求同一性）
    assert a is b
