"""主窗口顶部切页和遮罩弹窗的原生历史预览回归。"""

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QPushButton

from plugins.qt_frontend.widgets.cards.global_card_controller import get_global_card_controller
from plugins.qt_frontend.widgets.common_dialogs import ConfirmDialog


@pytest.mark.ui
def test_top_tabs_and_mask_dialog_release_history_preview(ui_app, ui_session, qtbot):
    app, host = ui_app["app"], ui_app["tm"]
    if app.platformName() != "cocoa":
        pytest.skip("检查 AppKit 子窗口的实际可见状态")
    from qframelesswindow.utils.mac_utils import getNSWindow

    edge = ui_session._question_edge
    stack = host._content_stack
    get_global_card_controller().open_settings()
    qtbot.waitUntil(lambda: stack.currentIndex() == 1 and not stack.slide_in_progress())
    preview = getNSWindow(edge.preview.winId())
    rail = getNSWindow(edge.surface.winId())
    for tab, index in (("chat", 0), ("settings", 1), ("chat", 0)):
        if tab == "settings":
            edge.expand(keyboard=True)
            edge.anim.setCurrentTime(edge.anim.duration())
            assert preview.isVisible()
        QTest.mouseClick(host.titleBar._tabs[tab], Qt.LeftButton)
        assert not preview.isVisible()
        qtbot.waitUntil(lambda: stack.currentIndex() == index and not stack.slide_in_progress())
        assert not preview.isVisible()
        assert bool(rail.isVisible()) == (tab == "chat")

    edge.expand(keyboard=True)
    edge.anim.setCurrentTime(edge.anim.duration())
    assert preview.isVisible()
    dialog = ConfirmDialog("确认", "是否继续？", parent=host)
    dialog.show()
    try:
        assert not preview.isVisible() and not rail.isVisible()
        button = next(b for b in dialog.findChildren(QPushButton) if b.text() == "确认")
        point = button.mapToGlobal(button.rect().center())
        target = dialog.window().windowHandle()
        with qtbot.waitSignal(dialog.confirmed):
            QTest.mouseClick(target, Qt.LeftButton, pos=target.mapFromGlobal(point))
        qtbot.waitUntil(dialog.isHidden)
        qtbot.waitUntil(lambda: bool(rail.isVisible()))
        assert not preview.isVisible()
    finally:
        dialog.hide()
        dialog.deleteLater()
