# -*- coding: utf-8 -*-
"""插件 WebView 共享宿主的入口选择与池分桶（不启动真实 servo-host）。

覆盖三件事：
1. 远程页面默认挂插件共享宿主，孤立视图 / 持久存储视图不挂；
2. 池按 kind 分桶，插件视图不会串到聊天桶；
3. 插件视图的 reset 只导航 about:blank，不清骨架（插件没有骨架）。
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from unittest.mock import MagicMock

from PyQt5.QtWidgets import QApplication, QWidget

from plugins.qt_frontend.widgets import plugin_webview as pw
from plugins.qt_frontend.widgets import servo_view as sv


def _ensure_qapp():
    return QApplication.instance() or QApplication([])


class _FakeServoView(QWidget):
    """吸收 WebView._create_view 里的信号连接与属性设置。"""

    def __init__(self, parent=None, **kwargs):
        super().__init__(parent)
        self.kwargs = kwargs

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return MagicMock()


def test_remote_view_uses_plugin_owner(monkeypatch):
    _ensure_qapp()
    monkeypatch.setattr(pw, "ServoView", _FakeServoView)
    monkeypatch.setattr(sv, "plugin_servo_owner", lambda **_: "PLUGIN_OWNER")

    view = pw.WebView()._create_view(True)

    assert view.kwargs["chat_owner"] == "PLUGIN_OWNER"


def test_isolated_view_skips_shared_host(monkeypatch):
    _ensure_qapp()
    monkeypatch.setattr(pw, "ServoView", _FakeServoView)
    monkeypatch.setattr(sv, "plugin_servo_owner", lambda **_: "PLUGIN_OWNER")

    view = pw.WebView(isolated=True)._create_view(True)

    assert view.kwargs["chat_owner"] is None


def test_persistent_storage_view_skips_shared_host(monkeypatch, tmp_path):
    _ensure_qapp()
    monkeypatch.setattr(pw, "ServoView", _FakeServoView)
    monkeypatch.setattr(sv, "plugin_servo_owner", lambda **_: "PLUGIN_OWNER")

    view = pw.WebView(storage_dir=tmp_path)._create_view(True)

    assert view.kwargs["chat_owner"] is None


def test_plugin_owner_env_off(monkeypatch):
    monkeypatch.setenv("DRIFOX_SHARED_PLUGIN_SERVO", "0")
    assert sv.plugin_servo_owner() is None


class _FakePooledPluginView(QWidget):
    _view_id = 0
    _context_lost = False
    _renderer_pid = 0

    def reset_for_reuse(self):
        pass

    def page(self):
        return object()

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return MagicMock()


def test_pool_plugin_bucket_isolated_from_chat():
    from plugins.qt_frontend.widgets.webview_pool import WebViewPool

    _ensure_qapp()
    pool = WebViewPool()

    fake = _FakePooledPluginView()
    assert pool.release(fake, kind="plugin") is True
    assert pool.size(kind="plugin") == 1
    assert pool.size(kind="chat") == 0

    assert pool.acquire(kind="chat", chat_owner=None) is None
    assert pool.acquire(kind="plugin", chat_owner=None) is fake


def test_reset_for_reuse_navigates_blank():
    _ensure_qapp()
    view = pw.WebView()
    view._view = MagicMock()

    view.reset_for_reuse()

    view._view.setUrl.assert_called_once()
    assert str(view._view.setUrl.call_args.args[0].toString()) == "about:blank"
    view._view.setUserContent.assert_called_once_with([], [])


def test_two_remote_views_share_one_process():
    _ensure_qapp()
    v1 = pw.WebView()._create_view(True)
    v2 = pw.WebView()._create_view(True)

    assert v1._process is v2._process
    assert v1._process.remote is True


def test_plugin_host_separate_from_chat_host():
    _ensure_qapp()
    chat = sv.ServoView(None, transparent=True, chat_owner=sv.chat_servo_owner(None))
    plugin = sv.ServoView(None, remote=True, chat_owner=sv.plugin_servo_owner())

    assert chat._process is not plugin._process
    assert chat._process.remote is False
    assert plugin._process.remote is True
