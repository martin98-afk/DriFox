# -*- coding: utf-8 -*-
"""历史 Web 页右键上下文事件：禁止 Qt 的 QContextMenuEvent 冒泡到宿主再弹一层菜单。

侧栏历史页嵌入 TabPanel：ServoView 默认 ignore contextMenuEvent，事件沿父链
传到 TabPanel.contextMenuEvent → 弹出「新建标签页/新建临时对话页」原生菜单，
与页面 JS 经 rpc_menu 弹的自定义菜单叠在一起。
"""

from __future__ import annotations

from importlib import import_module
from types import SimpleNamespace

from PyQt5.QtCore import Qt


class _FakeSignal:
    def connect(self, *_args):
        pass


class _FakeServo:
    def __init__(self):
        self.policy = None
        self.framePresented = _FakeSignal()

    def setContextMenuPolicy(self, policy):
        self.policy = policy

    def setResizeCoalescingInterval(self, _value):
        pass

    def setHoverSafePoint(self, _x, _y):
        pass


class _FakeView:
    def __init__(self, servo):
        self._view = servo
        self.loadFinished = _FakeSignal()
        self.renderProcessTerminated = _FakeSignal()

    def page(self):
        return SimpleNamespace(setWebChannel=lambda _channel: None)


def test_servo_view_blocks_context_menu_bubbling(monkeypatch):
    page_mod = import_module("plugins.history-manager.ui.webui.page")
    servo = _FakeServo()
    view = _FakeView(servo)

    class _FakeChannel:
        def __init__(self, *_args):
            pass

        def registerObject(self, *_args):
            pass

    monkeypatch.setattr(page_mod, "WebView", lambda _parent: view)
    monkeypatch.setattr(page_mod, "WebUIBridge", lambda _parent: SimpleNamespace())
    monkeypatch.setattr(page_mod, "QWebChannel", _FakeChannel)

    page = SimpleNamespace(
        _clear_recovery_placeholder=lambda: None,
        _layout=SimpleNamespace(addWidget=lambda *_args: None),
        _on_frame_presented=lambda: None,
        _on_load_finished=lambda *_args: None,
        _on_render_process_terminated=lambda *_args: None,
    )
    page_mod.WebUIPage._create_view(page)

    assert servo.policy == Qt.PreventContextMenu
