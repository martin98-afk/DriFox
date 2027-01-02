"""只在所有聊天视图都归还后，才允许高频使用的共享宿主退出。"""

import sys
from types import SimpleNamespace

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QTemporaryDir
from PyQt5.QtWidgets import QWidget

from plugins.qt_frontend.widgets import webview_pool
from plugins.qt_frontend.widgets.servo_view import ServoView, _ChatServoProcess, servo_host_path


class _Viewer(QWidget):
    def __init__(self, process):
        super().__init__()
        self._process = process
        self._view_id = process.attach(self)

    def page(self):
        return self

    def reset_for_reuse(self):
        pass

    def setFramesPaused(self, value):
        self.paused = value


@pytest.fixture
def pool(qapp, monkeypatch):
    monkeypatch.setattr(webview_pool, "_ENABLED", True)
    monkeypatch.setattr(webview_pool, "_IDLE_GC_ENABLED", True)
    monkeypatch.setattr(_ChatServoProcess, "_MAX_POOLED_RETURNS", 2)
    pool = webview_pool.WebViewPool()
    yield pool
    pool.clear()


def test_only_idle_pages_of_same_process_are_retired(pool):
    process = _ChatServoProcess(QTemporaryDir())
    owner = SimpleNamespace(_chat_servo_process=process)
    first, second = _Viewer(process), _Viewer(process)
    other = _ChatServoProcess(QTemporaryDir())
    plugin = _Viewer(other)
    assert pool.release(plugin, chat_owner=SimpleNamespace(_chat_servo_process=other), kind="plugin")
    assert pool.release(first, chat_owner=owner)
    assert pool.acquire(chat_owner=owner) is first
    # 页面已经借出，调用方还没来得及换父控件，不能仅按父对象判定空闲。
    assert pool.release(second, light=True, chat_owner=owner)
    assert not process.retiring
    assert pool.release(first, chat_owner=owner)
    assert process.retiring and not other.retiring
    assert pool.size() == pool.size(light=True) == 0
    assert pool.size(kind="plugin") == 1
    assert pool.stats["evicted"] == 2
    assert pool._idle_gc_timer.isActive()


@pytest.mark.parametrize("reason", ["active", "transfer", "disabled", "remote"])
def test_renewal_respects_live_views_and_policy(pool, monkeypatch, reason):
    process = _ChatServoProcess(QTemporaryDir(), remote=reason == "remote")
    owner = SimpleNamespace(_chat_servo_process=process)
    active = _Viewer(process) if reason == "active" else None
    if reason == "disabled":
        monkeypatch.setattr(webview_pool, "_IDLE_GC_ENABLED", False)
    first, second = _Viewer(process), _Viewer(process)
    if reason == "transfer":
        first._history_transfer = True
    assert pool.release(first, chat_owner=owner)
    first.__dict__.pop("_history_transfer", None)
    assert pool.release(second, chat_owner=owner)
    assert not process.retiring
    assert pool.acquire(chat_owner=owner) is first
    first.deleteLater()
    if active is not None:
        active.deleteLater()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows 画布设备回收")
@pytest.mark.parametrize("enabled", [False, True])
def test_canvas_pool_lifetime_with_persistent_sidebar(pool, qtbot, monkeypatch, enabled):
    class Canvas(ServoView):
        _canvas_candidate = True

        def page(self):
            return self

        def reset_for_reuse(self):
            pass

    monkeypatch.setenv("DRIFOX_SERVO_SHARED_CANVAS", "1" if enabled else "0")
    owner = QWidget()
    qtbot.addWidget(owner)
    sidebar = ServoView(owner, transparent=True, chat_owner=owner)
    first, second = [Canvas(owner, transparent=True, chat_owner=owner) for _ in range(2)]
    host = first._process
    assert (host is not sidebar._process) == enabled
    assert second._process is host
    assert pool.release(first, chat_owner=owner)
    assert pool.acquire(chat_owner=owner) is first
    first.shutdownRenderer()
    assert not host.retiring
    second.shutdownRenderer()
    assert host.retiring == enabled
    assert not sidebar._process.retiring
    replacement = Canvas(owner, transparent=True, chat_owner=owner)
    assert (replacement._process is not host) == enabled


@pytest.mark.skipif(servo_host_path() is None, reason="需要离屏 Servo 宿主")
def test_new_chat_host_paints_after_idle_retirement(pool, qtbot):
    from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer

    owner = QWidget()
    qtbot.addWidget(owner)
    owner.resize(500, 300)

    def show_page():
        page = CodeWebViewer(owner, _shared_chat_owner=owner)
        page.resize(480, 260)
        owner.show()
        page.show()
        qtbot.waitUntil(lambda: page._is_js_ready and not page._image.isNull(), timeout=15000)
        return page

    page = show_page()
    original = page._process
    assert pool.release(page, chat_owner=owner)
    assert pool.acquire(chat_owner=owner) is page
    assert not original.retiring
    page.setParent(owner)
    page.setUpdatesEnabled(True)
    page.show()
    assert pool.release(page, chat_owner=owner)
    assert original.retiring and pool.acquire(chat_owner=owner) is None
    fresh = show_page()
    assert fresh._process is not original
    fresh.append_chunk("新的会话正文")
    qtbot.waitUntil(lambda: "新的会话正文" in (fresh._run_js_sync("document.body.innerText") or ""))
    qtbot.waitUntil(lambda: sip.isdeleted(original), timeout=6000)
