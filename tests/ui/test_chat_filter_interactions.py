"""聊天区过滤高频绘制事件后，附件和阅读位置仍由原有控件处理。"""

import pytest
from PyQt5.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt, QUrl
from PyQt5.QtGui import QDragEnterEvent, QDropEvent, QMoveEvent
from PyQt5.QtWidgets import QWidget

pytestmark = pytest.mark.ui


def test_chat_filter_limits_attachment_drop_to_chat(ui_app, qtbot, monkeypatch, tmp_path):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    received = []
    monkeypatch.setattr(chat, "_on_files_dropped", received.append)
    path = tmp_path / "附件 01.txt"
    path.touch()
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(path)), QUrl.fromLocalFile(str(tmp_path / "missing"))])
    args = Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier
    outside = QWidget()
    qtbot.addWidget(outside)
    assert not chat.eventFilter(outside, QDropEvent(QPointF(), *args))
    assert not received
    enter = QDragEnterEvent(QPoint(), *args)
    assert chat.eventFilter(chat.chat_container, enter) and enter.isAccepted()
    drop = QDropEvent(QPointF(), *args)
    assert chat.eventFilter(chat.chat_container, drop) and drop.isAccepted()
    assert received == [[str(path)]]


def test_chat_filter_keeps_reading_anchor_until_hidden(ui_app, qtbot, monkeypatch):
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    card = QWidget()
    qtbot.addWidget(card)
    calls = []
    monkeypatch.setattr(chat, "_viewport_reading_anchor", (card, 0), raising=False)
    monkeypatch.setattr(chat, "_restore_reading_offset", lambda: calls.append("move"))
    monkeypatch.setattr(chat, "_forget_reading_offset", lambda: calls.append("hide"))
    assert not chat.eventFilter(card, QEvent(QEvent.Paint))
    assert not calls
    chat.eventFilter(card, QMoveEvent(QPoint(2, 20), QPoint(2, 10)))
    chat.eventFilter(card, QEvent(QEvent.Hide))
    assert calls == ["move", "hide"]
