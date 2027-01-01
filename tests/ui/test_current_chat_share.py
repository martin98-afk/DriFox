"""从当前会话菜单进入分享，不打开系统窗口或向外发送对话。"""

from unittest.mock import Mock

import pytest
from PyQt5.QtCore import QTimer, Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QMenu


@pytest.mark.ui
def test_current_chat_share(ui_session, ui_app, qtbot, monkeypatch, ui_capture):
    win = ui_session
    host = ui_app["tm"]
    host.resize(1200, 780)
    session = win.session_manager.get_current_session()
    session.name = "打造更好用的会话分享体验"
    questions = [
        ("怎么把一段对话分享给朋友？", "可以生成一条临时链接，也可以直接复制文本。"),
        ("可以只分享其中几轮吗？", "点选需要保留的问答，或直接选最后一轮。"),
        ("链接会保留多久？", "发布后 30 分钟内，持有链接的人可以查看。"),
        ("如何保留本地版本？", "点击导出，选择 Markdown 或 HTML 就能保存。"),
        ("完整备份还包含什么？", "JSON 备份包含整个会话和内部上下文。"),
    ]
    session.set_messages(
        [
            {"role": role, "content": text, "timestamp": f"2027-01-01 10:2{i}:00"}
            for i, pair in enumerate(questions)
            for role, text in zip(("user", "assistant"), pair)
        ]
    )

    def choose_share():
        menu = QApplication.activePopupWidget()
        assert isinstance(menu, QMenu)
        item = next(a for a in menu.actions() if a.text() == "分享对话")
        QTest.mouseClick(menu, Qt.LeftButton, pos=menu.actionGeometry(item).center())

    QTimer.singleShot(0, choose_share)
    win.title_edit._menu_btn.click()
    dialog = win._share_card_content
    qtbot.waitUntil(lambda: dialog.isVisible() and dialog._opacity == 1)
    assert dialog.window() is host and dialog.geometry() == host.rect()
    assert dialog._selected() == list(range(5))
    ui_capture(dialog.widget, "share-open")
    qtbot.mouseClick(dialog._last, Qt.LeftButton)
    assert dialog._selected() == [4]
    qtbot.mouseClick(
        dialog._list.viewport(), Qt.LeftButton, pos=dialog._list.visualRect(dialog._model.index(2)).center()
    )
    assert dialog._selected() == [2, 4]
    ui_capture(dialog.widget, "share-selected")
    qtbot.mouseClick(dialog._preview_toggle, Qt.LeftButton)
    ui_capture(dialog.widget, "share-preview")
    preview = dialog._preview_content.toPlainText()
    assert questions[-1][0] in preview and questions[0][0] not in preview
    clipboard = Mock()
    monkeypatch.setattr(QApplication, "clipboard", lambda: clipboard)
    qtbot.mouseClick(dialog._copy_btn, Qt.LeftButton)
    copied = clipboard.setText.call_args.args[0]
    assert questions[-1][0] in copied and questions[0][0] not in copied
    qtbot.mouseClick(dialog._preview_toggle, Qt.LeftButton)
    qtbot.keyClick(dialog, Qt.Key_Escape)
    qtbot.waitUntil(lambda: not dialog.isVisible())
    assert not dialog._model.turns and dialog._record_provider is None
    win._on_share_clicked()
    assert win._share_card_content is dialog and dialog._selected() == list(range(5))
    qtbot.mouseClick(dialog._close, Qt.LeftButton)
    qtbot.waitUntil(lambda: not dialog.isVisible())
