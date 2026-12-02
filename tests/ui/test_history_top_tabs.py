import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QPushButton

from app.widgets.common_dialogs import ConfirmDialog


@pytest.mark.ui
def test_history_top_tabs(ui_app, ui_session, qtbot):
    from qframelesswindow.utils.mac_utils import getNSWindow
    from app.widgets.cards.global_card_controller import get_global_card_controller

    host = ui_app["tm"]
    edge = ui_session._question_edge
    print("AVAILABLE", list(host.titleBar._tabs), "rows", len(edge.rows))
    get_global_card_controller().open_settings()
    stack = host._content_stack
    qtbot.waitUntil(lambda: stack.currentIndex() == 1 and not stack.slide_in_progress())
    for tab, index in (("chat", 0), ("settings", 1), ("chat", 0)):
        button = host.titleBar._tabs[tab]
        QTest.mouseClick(button, Qt.LeftButton)
        qtbot.waitUntil(lambda: stack.currentIndex() == index and not stack.slide_in_progress())
        print("SWITCH", tab,edge.isVisible(),edge.surface.isVisible(),edge.preview.isVisible(),getNSWindow(edge.preview.winId()).isVisible())
    edge.expand(keyboard=True)
    edge.anim.setCurrentTime(edge.anim.duration())
    dialog = ConfirmDialog("操作","确认当前操作",parent=host)
    button = next(b for b in dialog.findChildren(QPushButton) if b.text()=="确认")
    dialog.show()
    print("AFTERSHOW", edge.surface.isVisible(),edge.preview.isVisible(), dialog.window() is host)
    qtbot.wait(400)
    point=button.mapToGlobal(button.rect().center())
    print("TARGET",ui_app["app"].widgetAt(point),button,edge.surface.isVisible(),edge.preview.isVisible(),host.windowHandle().mapFromGlobal(point))
    with qtbot.waitSignal(dialog.confirmed):
        QTest.mouseClick(host.windowHandle(),Qt.LeftButton,pos=host.windowHandle().mapFromGlobal(point))
    qtbot.waitUntil(dialog.isHidden)
