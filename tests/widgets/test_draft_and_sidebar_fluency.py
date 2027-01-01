"""草稿回填、原生侧栏增删和表单动效的交互回归。"""

import pytest
from PyQt5.QtCore import QEvent, QSignalBlocker, Qt
from PyQt5.QtGui import QIcon, QInputMethodEvent, QPainter, QPixmap, QTextCursor
from PyQt5.QtWidgets import QHBoxLayout, QWidget

from plugins.qt_frontend.qt.controls import CheckBox, RadioButton, SwitchButton
from plugins.qt_frontend.utils.design_tokens import Animations
from plugins.qt_frontend.widgets.bottom_input_area import SendableTextEdit
from plugins.qt_frontend.widgets.tab_panel import TabItem, TabPanel, _streaming_frame, _TabProjectIcon


@pytest.mark.parametrize("undo_enabled", [True, False])
def test_restore_one_complete_draft(qtbot, undo_enabled):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.resize(630, 50)
    edit.show()
    doc = edit.document()
    assert doc is not None
    doc.setUndoRedoEnabled(undo_enabled)
    edit.insertPlainText("旧草稿")
    edit.selectAll()
    drafts = []
    edit.draftTextChanged.connect(drafts.append)
    raw = ("🦊 中文 English\u2028记录\xa0" * 4 + "\r\n") * 640 + "看 [[fox.py]]"
    expected = raw.replace("\r\n", "\n").replace("\u2028", "\n").replace("\xa0", " ")
    edit.setPlainText(raw)
    assert edit.document() is doc and edit.textCursor().atStart()
    assert drafts == [expected] and edit.toPlainText() == expected
    assert doc.isUndoRedoEnabled() == undo_enabled
    assert not doc.isModified() and not doc.isUndoAvailable() and not doc.isRedoAvailable()
    edit.moveCursor(QTextCursor.End)
    edit.insertPlainText("！")
    assert edit.toPlainText() == expected + "！"
    if undo_enabled:
        edit.undo()
        assert edit.toPlainText() == expected and not doc.isUndoAvailable()
    edit.convert_placeholders_to_mentions(["fox.py"])
    assert doc.toRawText().count("\ufffc") == 1
    assert "[[fox.py]]" in edit.toPlainText()


def test_input_method_after_long_restore(qtbot):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    edit.show()
    text = "记事 🦊 和英文 abc\n" * 2800
    edit.setPlainText(text)
    edit.moveCursor(QTextCursor.End)
    edit.inputMethodEvent(QInputMethodEvent("zhong", []))
    assert edit._ime_composing and edit.toPlainText() == text
    event = QInputMethodEvent()
    event.setCommitString("中")
    edit.inputMethodEvent(event)
    assert not edit._ime_composing and edit.toPlainText() == text + "中"
    edit.undo()
    assert edit.toPlainText() == text


def test_restore_preserves_blocked_signals_and_history(qtbot):
    edit = SendableTextEdit()
    qtbot.addWidget(edit)
    text = "ab🐾cde\n" * 6000
    drafts = []
    edit.draftTextChanged.connect(drafts.append)
    with QSignalBlocker(edit):
        edit.setPlainText(text)
        assert edit.signalsBlocked()
    assert not drafts and edit.toPlainText() == text
    edit._history_index = 0
    edit._history_list = [{"text": text + "末尾", "attachments": []}]
    edit._set_history_text()
    assert edit._history_index == 0 and edit.textCursor().atEnd()
    assert drafts == [text + "末尾"]


def test_replace_equal_count_and_keep_focus(qapp, qtbot):
    panel = TabPanel()
    qtbot.addWidget(panel)
    panel.set_mode("list", persist=False)
    panel.resize(270, 640)
    panel.add_tab("保留")
    panel.add_tab("移走")
    panel.show()
    first, removed = panel._items
    assert isinstance(first, TabItem) and isinstance(removed, TabItem)
    first.setFocus(Qt.FocusReason.TabFocusReason)
    qapp.processEvents()
    panel.begin_batch_remove()
    panel.remove_tab(1)
    panel.add_tab("新对话")
    panel.end_batch_remove()
    layout = panel._list_layout
    stretch = layout.itemAt(2)
    assert layout.count() == 3 and stretch is not None and stretch.spacerItem() is not None
    assert layout.indexOf(first) == 0 and first.hasFocus()
    target = panel._items[1]
    assert isinstance(target, TabItem) and removed.isHidden() and layout.indexOf(target) == 1
    selected = []
    panel.tabSelected.connect(selected.append)
    qtbot.keyClick(first, Qt.Key.Key_Down)
    assert target.hasFocus() and target.accessibleName() == "新对话" and not selected
    qtbot.keyClick(target, Qt.Key.Key_Return)
    assert selected == [1]


@pytest.mark.parametrize("as_icon", [True, False])
def test_icon_uses_full_retina_source_and_ring(qtbot, as_icon):
    icon = _TabProjectIcon(size=26)
    qtbot.addWidget(icon)
    icon.set_block_inset(3)
    pixmap = QPixmap(40, 40)
    pixmap.setDevicePixelRatio(2.0)
    pixmap.fill(Qt.GlobalColor.green)
    painter = QPainter(pixmap)
    painter.fillRect(10, 0, 10, 20, Qt.GlobalColor.red)
    painter.end()
    icon.set_fallback_pixmap(QIcon(pixmap) if as_icon else pixmap)
    base = icon.grab().toImage()
    assert base.pixelColor(base.width() // 4, base.height() // 2).green() > 200
    assert base.pixelColor(base.width() * 3 // 4, base.height() // 2).red() > 200
    icon.set_status_ring("streaming", 32.0)
    assert base != icon.grab().toImage()
    icon.set_status_ring("")
    assert base == icon.grab().toImage()


def test_compact_row_allows_enlarged_avatar(qtbot, monkeypatch):
    from plugins.qt_frontend.widgets import tab_panel

    row = TabItem("对话", project_initials="对", project_color="#3366ff")
    qtbot.addWidget(row)
    monkeypatch.setattr(tab_panel, "scale_icon_size", lambda size: size + 8)
    row.set_compact(True)
    row.refresh_style()
    row.show()
    layout = row.layout()
    assert layout is not None
    margins = layout.contentsMargins()
    assert row.height() >= row._icon_widget.height() + margins.top() + margins.bottom()
    assert row._icon_widget.geometry().center().y() == pytest.approx(row.rect().center().y(), abs=1)


def test_tab_retains_custom_icon_between_modes(qtbot):
    pixmap = QPixmap(24, 24)
    pixmap.fill(Qt.GlobalColor.blue)
    row = TabItem("对话", QIcon(pixmap))
    qtbot.addWidget(row)
    row.show()
    assert row._icon_widget.isVisible()
    row.set_tree_row(True)
    assert not row._icon_widget.isVisible()
    row.set_tree_row(False)
    row.set_compact(True)
    row.set_compact(False)
    assert row._icon_widget.isVisible() and isinstance(row._icon_widget._fallback_pixmap, QIcon)
    row.set_icon(None)
    assert not row._icon_widget.isVisible()
    row.set_compact(True)
    # 占位标题用历史图标，命名后再切换到标题首字。
    assert row._icon_widget._initials == "" and row._icon_widget._fallback_pixmap is not None
    row.set_title("对话归档")
    assert row._icon_widget._initials == "对"
    assert row._icon_widget._fallback_pixmap is None
    row.set_title("对话 01-01 09:00")
    assert row._icon_widget._initials == "" and row._icon_widget._fallback_pixmap is not None


def test_rings_share_only_matching_frames(qtbot):
    _streaming_frame.cache_clear()
    host = QWidget()
    qtbot.addWidget(host)
    row = QHBoxLayout(host)
    for i in range(5):
        icon = _TabProjectIcon(host, 26)
        icon.set_project(str(i), "#124acc")
        icon.set_status_ring("streaming", 32)
        row.addWidget(icon)
    host.grab()
    info = _streaming_frame.cache_info()
    assert info.misses == 1 and info.hits >= 4
    light = _streaming_frame(26, 26, 1, 32, False)
    assert light.toImage() != _streaming_frame(26, 26, 1, 32, True).toImage()
    assert light.toImage() != _streaming_frame(26, 26, 1, 64, False).toImage()
    assert _streaming_frame(26, 26, 2, 32, False).width() == 52
    for phase in range(25):
        _streaming_frame(26, 26, 1, phase, False)
    assert _streaming_frame.cache_info().currsize <= 8


@pytest.mark.parametrize("kind", [SwitchButton, RadioButton, CheckBox])
def test_hover_reverses_without_shifting_label(qapp, qtbot, monkeypatch, kind):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    button = kind("自动刷新")
    qtbot.addWidget(button)
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    button.show()
    size = button.sizeHint()
    before = button.grab().toImage()
    qapp.sendEvent(button, QEvent(QEvent.Type.Enter))
    motion = button._hover_motion if kind is SwitchButton else button._selection.hover
    motion.setCurrentTime(40)
    mid = motion.progress
    assert 0 < mid < 1 and button.grab().toImage() != before
    qapp.sendEvent(button, QEvent(QEvent.Type.Leave))
    assert motion.startValue() == mid and motion.duration() < Animations.HOVER_MS
    assert button.sizeHint() == size and not button.isChecked()
    button.hide()
    assert not motion.state() and motion.progress == 0
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    button.show()
    qapp.sendEvent(button, QEvent(QEvent.Type.Enter))
    assert motion.progress == 1 and not motion.state()
    button.setEnabled(False)
    assert motion.progress == 0


def test_switch_reserves_both_labels_and_reverses(qtbot, monkeypatch):
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    control = SwitchButton("关")
    qtbot.addWidget(control)
    control.setOnText("自动同步已开启")
    control.show()
    hint = control.sizeHint()
    control.click()
    assert control.sizeHint() == hint and control.width() >= control.label.geometry().right()
    slide = control._slide
    assert slide is not None
    slide.setCurrentTime(24)
    mid = control._position
    control.click()
    assert control.sizeHint() == hint and slide.startValue() == mid
    assert slide.duration() < Animations.HOVER_MS and not control.isChecked()
