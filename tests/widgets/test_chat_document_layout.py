"""限制重复排版和每拍恢复量，避免依赖测试机器的帧率。"""

import inspect
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import QTimer, Qt
from PyQt5.QtGui import QFont, QTextCursor, QTextDocument

from plugins.qt_frontend import main_widget
from plugins.qt_frontend.widgets.bottom_input_area import FileMentionObject, SendableTextEdit
from plugins.qt_frontend.widgets.card_viewers import PlainTextViewer
from plugins.qt_frontend.widgets.long_message import LONG_MESSAGE_CHARS, LongMessageEdit
from plugins.qt_frontend.widgets.message_card import MessageCard
from tests.widgets.test_restore_batch_adaptive import _FakeTimer, _make_window, _StubCard


def test_inline_replacement_is_one_edit_and_one_measurement(qapp, qtbot, monkeypatch):
    viewer = PlainTextViewer(initial_cap=600)
    qtbot.addWidget(viewer)
    viewer.show()
    qapp.processEvents()
    assert viewer.text_edit is not None
    doc = viewer.text_edit.document()
    assert doc is not None
    changes = []
    doc.contentsChanged.connect(lambda: changes.append(doc.toRawText()))
    measure = Mock(wraps=viewer._measure_document)
    monkeypatch.setattr(viewer, "_measure_document", measure)
    for i in range(2):
        paths = [f"dir{i}/文档{n}.txt" for n in range(4)]
        parts = [piece for p in paths for piece in (("核对🦊 ", None), (p.split("/")[-1], p))]
        text = "".join(name for name, _ in parts)
        viewer.set_text(text, segments=parts)
        viewer.finish_streaming()
        viewer._do_resize_update()
        assert len(changes) == i + 1 and changes[-1] == "核对🦊 \ufffc" * 4
        assert measure.call_count == i + 1
        cursor = QTextCursor(doc)
        cursor.select(QTextCursor.SelectionType.Document)
        assert viewer._expand_selected_mentions(cursor.selectedText(), cursor) == text
        assert FileMentionObject.target_at(doc, doc.characterCount() - 2) == paths[-1]
    viewer.set_width_cap(150)
    assert measure.call_count == 3 and viewer.width() <= 150


def test_long_user_bubble_with_separate_attachment_uses_viewport(qtbot):
    viewer = PlainTextViewer(initial_cap=520)
    qtbot.addWidget(viewer)
    text = "标题🦊" + "a" * LONG_MESSAGE_CHARS
    viewer.set_text(text, segments=[(text, None)])
    assert isinstance(viewer.text_edit, LongMessageEdit)
    viewer.text_edit.selectAll()
    assert viewer.text_edit.selected_source() == text
    viewer.set_text("查看 data.md", segments=[("查看 ", None), ("data.md", "src/data.md")])
    assert not isinstance(viewer.text_edit, LongMessageEdit)
    doc = viewer.text_edit.document()
    assert doc is not None and doc.toRawText() == "查看 \ufffc"


def test_file_pill_reuses_effective_width_only(qapp):
    pill = FileMentionObject(max_text_width=300)
    doc = QTextDocument()
    font = QFont(doc.defaultFont())
    font.setPixelSize(14)
    name = "很长的文件名称" * 12 + ".md"
    doc.setTextWidth(600)
    wide = pill._measure(doc, font, name)
    doc.setTextWidth(550)
    assert pill._measure(doc, font, name) is wide
    doc.setTextWidth(130)
    narrow = pill._measure(doc, font, name)
    assert narrow[0].width() < wide[0].width() and narrow[1] != wide[1]
    larger = QFont(font)
    larger.setPixelSize(24)
    assert pill._measure(doc, larger, name)[0].height() > narrow[0].height()


@pytest.mark.parametrize("separator", ["\xa0", "\u2028", "a" * 9500])
def test_log_recovery_does_not_reuse_normalized_text(qapp, qtbot, separator):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(640, 50)
    edit.show()
    qapp.processEvents()
    text = "日志" + separator + "起点\n" + ("🦊 日志 0123456789\n" * 4500) + "终点"
    normalized = text.replace("\xa0", " ").replace("\u2028", "\n")
    edit.load_history([text, normalized + "，已检查"])
    doc = edit.document()
    viewport = edit.viewport()
    assert doc is not None and viewport is not None
    for expected in [text, normalized + "，已检查"]:
        qtbot.keyClick(edit, Qt.Key.Key_Up)
        assert not doc.begin().isVisible() and doc.lastBlock().isVisible()
        assert doc.toRawText().replace("\u2029", "\n") == expected
        assert edit.textCursor().atEnd() and edit.cursorRect().intersects(viewport.rect())
        assert not doc.isModified() and not doc.isUndoAvailable()
    qtbot.waitUntil(lambda: doc.begin().isVisible(), timeout=5000)
    assert edit.toPlainText() == normalized + "，已检查"


def test_resize_stops_after_expensive_card_and_resumes_once(qapp, monkeypatch):
    cards = [_StubCard(i * 100) for i in range(6)]
    for card in cards:
        card.role = "user"
        card.sync_width = Mock()
    cards[1]._resize_preview_mode = False
    win = _make_window(cards)
    win._ensure_height_batch = lambda: None
    monkeypatch.setattr(main_widget.ResizeOrchestrator.get_instance(), "is_current", lambda _: True)
    layout_module = inspect.getmodule(main_widget._chat_message_cards)
    assert layout_module is not None
    monkeypatch.setattr(layout_module, "MessageCard", _StubCard)
    monkeypatch.setattr(main_widget, "QElapsedTimer", lambda: _FakeTimer(12))
    queue = []
    monkeypatch.setattr(QTimer, "singleShot", staticmethod(lambda ms, fn: queue.append(fn)))
    win._sync_all_cards_width()
    assert win._sync_width_idx == 1
    for _ in range(20):
        if not queue:
            break
        before = sum(c.sync_width.call_count + len(c.preview_calls) for c in cards)
        queue.pop(0)()
        # 最后一张宽度同步用完时间后，首张占位卡也要让到下次回调。
        assert sum(c.sync_width.call_count + len(c.preview_calls) for c in cards) - before <= 1
    assert not queue
    assert all(c.sync_width.call_count == 1 for c in cards)
    assert [c.preview_calls for c in cards] == [[False], [], [False], [False], [False], [False]]
    assert isinstance(win._end_resize_cycle, Mock)
    win._end_resize_cycle.assert_called_once()


def test_reentering_viewport_preserves_user_width_constraints(qapp, qtbot, monkeypatch):
    monkeypatch.setattr(MessageCard, "_identity_enabled", lambda _: True)
    card = MessageCard("user", animate_entry=False)
    qtbot.addWidget(card)
    card.update_content("短问题")
    card.finish_streaming()
    card.show()
    qapp.processEvents()
    card.sync_width(force=True, target_width=720)
    qapp.processEvents()
    card.sync_width(force=True, target_width=720)
    header = card._identity_header
    assert header is not None
    original = header.width()
    setters = []
    for widget in (card, header):
        for method in ("setMinimumWidth", "setMaximumWidth", "setFixedWidth"):
            setter = Mock(wraps=getattr(widget, method))
            setters.append(setter)
            monkeypatch.setattr(widget, method, setter)
    card.sync_width(force=True, target_width=720)
    for setter in setters:
        setter.assert_not_called()
    header._name_label.setText("很长的用户名称" * 6)
    qapp.processEvents()
    card.sync_width(force=True, target_width=720)
    assert header.width() > original and header.width() >= header.sizeHint().width()
    header._name_label.setText("用户")
    qapp.processEvents()
    card.sync_width(force=True, target_width=720)
    assert header.width() <= original
    assert card.minimumWidth() >= card._footer_wrap.minimumWidth()
