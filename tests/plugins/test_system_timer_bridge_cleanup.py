# -*- coding: utf-8 -*-
"""回归：system-timer 清桥必须先精确断开 backend→bridge 订阅连接

背景（2026-11-08 关任意 tab 必现崩溃）：_ensure_subscriptions 的清桥分支此前
只 bridge.event.disconnect() + deleteLater()，未断开 _connections 中 backend
5 个信号到桥的订阅。悬挂连接留到桥析构批次清理，触发 C 层异常
「TypeError: native Qt signal is not callable」（excepthook 拿不到 traceback，
复现链：tests/debug/repro_close_tab_full_boot.py）。

本测试锁两个行为：
1. 建桥后 backend emit 能穿透到 scheduler._on_event（订阅生效）
2. 窗口消失清桥后 emit 不再穿透 + _connections 同步清空（悬挂连接已断）

修复前本测试第 2 步红：emit 仍穿透（连接悬挂）。
"""

import importlib.util
import os
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from PyQt5.QtCore import QEventLoop, QObject, QTimer, pyqtSignal

pytest.importorskip("PyQt5.QtWidgets")

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

_ROOT = Path(__file__).resolve().parents[2]
_UI_MODULE = "ui_plugin_system_timer"


def _drain(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec_()


def _load_modules():
    """按 ui loader 同款方式加载 ui/__init__.py 与 scheduler.py（同模块名互认）"""
    p = _ROOT / "plugins" / "system-timer" / "ui" / "__init__.py"
    for name in list(sys.modules):
        if name == _UI_MODULE or name.startswith(_UI_MODULE + "."):
            del sys.modules[name]
    spec = importlib.util.spec_from_file_location(_UI_MODULE, p)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[_UI_MODULE] = mod
    spec.loader.exec_module(mod)

    sub_p = _ROOT / "plugins" / "system-timer" / "ui" / "scheduler.py"
    sub_spec = importlib.util.spec_from_file_location(_UI_MODULE + ".scheduler", sub_p)
    sub = importlib.util.module_from_spec(sub_spec)
    sys.modules[_UI_MODULE + ".scheduler"] = sub
    sub_spec.loader.exec_module(sub)
    return mod, sub


class _FakeBackend(QObject):
    """形状对齐 ChatBackend 被 timer 订阅的 5 个信号"""

    stream_finished = pyqtSignal(str)
    stream_started = pyqtSignal()
    messages_updated = pyqtSignal()
    error_occurred = pyqtSignal(str)
    session_changed = pyqtSignal(str)


class _FakeRegistry:
    def __init__(self):
        self._window_main_widgets: dict = {}


def test_bridge_cleanup_disconnects_backend_signals(qapp, monkeypatch):
    ui_mod, sub_mod = _load_modules()
    TimerScheduler = sub_mod.TimerScheduler

    calls = []
    monkeypatch.setattr(TimerScheduler, "_on_event", lambda self, *a: calls.append(a[0] if a else ""))

    s = TimerScheduler()
    backend = _FakeBackend()
    fake_widget = SimpleNamespace(backend=backend)
    reg = _FakeRegistry()
    reg._window_main_widgets = {"win_t": fake_widget}

    import app.plugins.registries.ui_plugin_registry as ui_registry_mod

    monkeypatch.setattr(
        ui_registry_mod.UIPluginRegistry,
        "get_instance",
        classmethod(lambda cls: reg),
    )

    # 1. 建桥：订阅生效，backend emit 穿透到 _on_event
    s._ensure_subscriptions()
    signals = (
        backend.stream_finished,
        backend.stream_started,
        backend.messages_updated,
        backend.error_occurred,
        backend.session_changed,
    )
    assert all(backend.receivers(sig) == 1 for sig in signals)
    backend.stream_finished.emit("r1")
    _drain(100)
    assert calls and calls[0] == "stream_finished", "订阅后 emit 应穿透到调度器"

    # 2. 窗口消失 → 清桥：订阅同步断开
    reg._window_main_widgets = {}
    s._ensure_subscriptions()
    _drain(100)

    assert all(backend.receivers(sig) == 0 for sig in signals), "窗口移除应同步断开所有信号"
    backend.stream_finished.emit("r2")
    _drain(100)
    assert len(calls) == 1, "清桥后 emit 不得再穿透（悬挂连接未断开即回归）"
    s.stop()


def test_replacing_backend_and_unloading_disconnects_queued_callbacks(qapp, monkeypatch):
    from threading import Thread

    from app.plugins.capabilities.registry import CapabilityRegistry
    from app.plugins.registries.ui_plugin_registry import UIPluginRegistry
    from app.plugins.sdk import caps_for

    old, new = _FakeBackend(), _FakeBackend()
    widget = SimpleNamespace(backend=old)
    reg = _FakeRegistry()
    reg._window_main_widgets = {"host": widget}
    monkeypatch.setattr(UIPluginRegistry, "get_instance", classmethod(lambda cls: reg))
    events = []
    api = caps_for("session.lifecycle", plugin="system-timer", surface="ui")()
    handle = api["subscribe"](lambda *args: events.append(args))
    try:
        handle["refresh"]()
        thread = Thread(target=old.stream_finished.emit, args=("late",))
        thread.start()
        thread.join()
        widget.backend = new
        handle["refresh"]()
        _drain(50)
        assert events == []
        assert old.receivers(old.stream_finished) == 0
        new.stream_finished.emit("live")
        assert [event[3]["response"] for event in events] == ["live"]
        CapabilityRegistry.get_instance().release_plugin("system-timer")
        assert new.receivers(new.stream_finished) == 0
        handle["refresh"]()
        assert new.receivers(new.stream_finished) == 0
    finally:
        handle["close"]()
