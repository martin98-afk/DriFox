"""Servo 忙时只合并普通定时更新，收尾、丢回执和旧卡回调不得卡死调度。"""

import pytest
from PyQt5.QtCore import QTimer

from plugins.qt_frontend.widgets.card_viewers import CodeWebViewer


class _Page:
    def __init__(self):
        self.callbacks = []

    def runJavaScript(self, _script, callback):
        self.callbacks.append(callback)


@pytest.fixture
def stream(qapp):
    viewer = CodeWebViewer.__new__(CodeWebViewer)
    viewer._streaming = viewer._render_v2 = True
    viewer._render_timer = QTimer()
    viewer._render_timer.setSingleShot(True)
    viewer._render_timer.timeout.connect(lambda: viewer._on_render_timer())
    viewer._is_js_ready = True
    viewer.isVisible = lambda: True
    updates = []
    viewer._perform_update = lambda: updates.append(viewer._markdown_text)
    viewer._markdown_text = "第一段"
    page = _Page()
    viewer._send_stream_patch(page, "patch()")
    yield viewer, page, updates
    viewer._render_timer.stop()
    viewer._render_timer.timeout.disconnect()


def test_ack_wakes_only_latest_content(stream, qtbot):
    viewer, page, updates = stream
    viewer._on_render_timer()
    assert not updates and viewer._render_timer.isActive()
    viewer._markdown_text += "第二段"
    viewer._markdown_text += "第三段"
    page.callbacks[0](None)
    assert viewer._render_timer.interval() == 0
    qtbot.waitUntil(lambda: len(updates) == 1)
    assert updates == ["第一段第二段第三段"]
    assert not viewer._render_timer.isActive()


def test_immediate_update_and_old_reply(stream):
    viewer, page, updates = stream
    viewer._on_render_timer()
    viewer._schedule_render(immediate=True)
    assert updates == ["第一段"] and not viewer._render_timer.isActive()
    viewer._send_stream_patch(page, "next()")
    viewer._on_render_timer()
    pending = viewer._pending_stream_patch
    page.callbacks[0](None)
    assert pending is viewer._pending_stream_patch and viewer._render_timer.interval() > 0
    viewer._render_timer.stop()
    page.callbacks[1](None)
    assert not viewer._render_timer.isActive()


def test_expired_reply_and_finish_do_not_wait(stream):
    viewer, page, updates = stream
    viewer._pending_stream_patch.deadline = 0
    viewer._on_render_timer()
    viewer._send_stream_patch(page, "next()")
    viewer._streaming = False
    viewer._markdown_text += "结束"
    viewer._on_render_timer()
    assert updates == ["第一段", "第一段结束"]
