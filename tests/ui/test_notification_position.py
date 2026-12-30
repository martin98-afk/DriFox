"""主窗口通知要跟随实际阅读区，不能遮住多行草稿、窗口标题或输入条。"""

import pytest
from PyQt5.QtCore import QPoint

from plugins.qt_frontend.qt.info_bar import InfoBar
from plugins.qt_frontend.utils import theme_mode
from plugins.qt_frontend.utils.design_tokens import Colors


@pytest.mark.ui
def test_notice_tracks_composer_and_theme(ui_session, ui_app, qtbot, ui_capture):
    chat, window = ui_session, ui_app["tm"]
    original = window.size()
    prior = theme_mode.current_mode()
    draft = chat.input_area.toPlainText()
    window.resize(850, 620)
    theme_mode.set_mode("light", save=False)
    bar = InfoBar.info("正在导入项目文件", "可以继续输入，完成后会在这里提示。", parent=window, duration=30000)

    def above_input():
        top = chat._bottom_input_container.mapTo(window, QPoint()).y()
        return bar.geometry().bottom() < top and bar.y() > chat._session_bar.mapTo(window, QPoint()).y()

    try:
        qtbot.wait(240)
        ui_capture(window, "notice-light", delay=0)
        assert above_input()
        before = bar.y()
        chat.input_area.setPlainText("请核对文件清单。\n" * 4)
        qtbot.waitUntil(lambda: above_input() and bar.y() < before)
        light = bar.styleSheet()
        theme_mode.set_mode("dark", save=False)
        qtbot.waitUntil(lambda: light != bar.styleSheet() and Colors.TEXT_PRIMARY in bar.styleSheet())
        assert bar.isVisible() and above_input()
        ui_capture(window, "notice-dark")
    finally:
        bar.close()
        chat.input_area.setPlainText(draft)
        theme_mode.set_mode(prior, save=False)
        window.resize(original)
