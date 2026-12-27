"""工具更新提醒不应打断正在输入的草稿或堆叠多份。"""

from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import QApplication, QPushButton


@pytest.mark.ui
def test_tool_notice_keeps_focus_and_can_be_muted(ui_app, qtbot, monkeypatch, ui_capture):
    from plugins.qt_frontend import main_widget
    from plugins.qt_frontend.qt.info_bar import InfoBar

    tm, chat = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    option = SimpleNamespace(value=True)
    save = Mock(side_effect=lambda item, value, save: setattr(item, "value", value))
    config = SimpleNamespace(tool_reload_risk_notice=option, set=save)
    size = tm.size()

    def notify():
        with monkeypatch.context() as patch:
            patch.setattr(main_widget, "base_settings", lambda: config)
            chat._on_tool_reload_notice()

    def notices():
        return [bar for bar in tm.findChildren(InfoBar) if bar.property("toolReloadNotice") and bar.isVisible()]

    try:
        # 同一进程前一项测试关闭独立控件后，离屏 Qt 可能没有活动窗口。
        QApplication.setActiveWindow(tm)
        chat.input_area.setFocus()
        qtbot.waitUntil(chat.input_area.hasFocus)
        notify()
        notify()
        assert len(notices()) == 1
        bar = notices()[0]
        assert chat.input_area.hasFocus()
        assert not bar.titleLabel.wordWrap()
        ui_capture(tm, "tool-notice")
        tm.resize(600, 580)
        qtbot.waitUntil(lambda: tm.rect().contains(bar.geometry()))
        qtbot.waitUntil(lambda: bar.y() > tm.titleBar.geometry().bottom())
        assert bar.height() < 110
        ui_capture(tm, "tool-notice-small")
        qtbot.mouseClick(bar.closeButton, Qt.LeftButton)
        assert not notices()
        save.assert_not_called()
        notify()
        mute = next(b for b in notices()[0].findChildren(QPushButton) if b.text() == "不再提醒")
        qtbot.mouseClick(mute, Qt.LeftButton)
        save.assert_called_once_with(option, False, save=True)
        notify()
        assert not notices()
    finally:
        tm.resize(size)
        for bar in notices():
            bar.close()
