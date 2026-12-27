"""后台自测的实际交互场景，复用完整窗口和 Qt 事件循环。"""

from pathlib import Path

import pytest
from PyQt5.QtCore import QTimer, Qt
from PyQt5.QtGui import QImage, QInputMethodEvent
from PyQt5.QtWidgets import QApplication

pytestmark = pytest.mark.ui


def test_settings_navigation(ui_app, qtbot, ui_capture):
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.resize(1050, 690)
    card.show()
    for query, target in (("回车", "common"), ("对话字体", "appearance")):
        card._nav_search.setText(query)
        assert not card._nav_buttons[target].isHidden(), f"搜索「{query}」没有匹配到设置页"
        qtbot.keyClick(card._nav_search, Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: card._current_tab == target)
    for query, target in (("API地址", "provider"), ("Token", "context"), ("工作目录", "common"), ("夜间", "appearance")):
        card._nav_search.setText(query)
        qtbot.keyClick(card._nav_search, Qt.Key.Key_Return)
        assert card._current_tab == target
        qtbot.keyClick(card._nav_search, Qt.Key.Key_Escape)
        assert not card._nav_search.text() and card.isVisible()
    section = card.appearanceWebSection
    assert section.height() > 1
    qtbot.waitUntil(lambda: section._content_height > 0 and not section._waiting_for_content)
    assert section.height() == section._committed_height
    ui_capture(card, "settings")


def _history_titles_visible(panel):
    """Web 首帧可能只有底部「已归档」。在列表上半部检查多行文字的明暗变化。"""
    rect = panel._history_host.geometry()
    if rect.width() < 80 or rect.height() < 100:
        return False
    rect.adjust(12, 32, -40, 0)
    rect.setHeight(min(100, rect.height()))
    image = panel.grab(rect).toImage().convertToFormat(QImage.Format_Grayscale8)
    if image.isNull():
        return False
    data = image.constBits().asstring(image.byteCount())
    lines = 0
    for start in range(0, len(data), image.bytesPerLine()):
        row = data[start : start + image.width()]
        if max(row) - min(row) > 45:
            lines += 1
    return lines >= 12 * image.devicePixelRatio()


def test_history_search(ui_app, qtbot, ui_capture):
    from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
    from tests.ui.test_history_first_paint import _seed_history

    window, tm = ui_app["chat_window"], ui_app["tm"]
    registry = UIPluginRegistry.get_instance()
    plugin = "history-manager"
    loaded = registry.is_loaded(plugin)
    sid = _seed_history(window, [{"role": "user", "content": "整理回归测试结果"}], "项目复盘")
    _seed_history(window, [{"role": "user", "content": "明天的工作安排"}], "日程")
    if loaded:
        window._notify_history_data_changed()
    assert registry.ensure_plugin_loaded(plugin, Path(__file__).resolve().parents[2] / "plugins" / plugin)
    panel = tm._tab_panel
    try:
        # 走启动时插件装载完成的入口，不靠切换侧栏模式或手动刷新页面补建首屏。
        tm._update_shared_launcher()
        page = panel._history_page
        assert page is not None, "历史插件装载完成后没有挂载侧栏"
        qtbot.waitUntil(lambda: page._ready and page.isVisible() and page._frame_received, timeout=15000)
        assert page._rows_cache is not None and sid in page._rows_cache[1]
        qtbot.waitUntil(lambda: _history_titles_visible(panel), timeout=5000)
        ui_capture(panel, "history-startup", delay=0)
        assert panel._history_search_btn.isVisible() and not panel._history_search_btn.icon().isNull()
        qtbot.mouseClick(panel._history_search_btn, Qt.MouseButton.LeftButton)
        qtbot.waitUntil(lambda: tm.focusWidget() is page.view.focusProxy())
        editor = tm.focusWidget()
        qtbot.waitUntil(lambda: editor.testAttribute(Qt.WA_InputMethodEnabled))
        qtbot.keyClick(editor, Qt.Key.Key_Escape)
        qtbot.waitUntil(lambda: not editor.testAttribute(Qt.WA_InputMethodEnabled))
        window.input_area.setFocus()
        qtbot.waitUntil(lambda: tm.focusWidget() is not page.view.focusProxy())
        picked = []

        def select_search():
            menu = QApplication.activePopupWidget()
            if menu is None:
                return
            for action in menu.actions():
                if action.text() == "搜索会话":
                    picked.append(action.text())
                    qtbot.mouseClick(menu, Qt.MouseButton.LeftButton, pos=menu.actionGeometry(action).center())
                    return
            menu.close()

        timer = QTimer()
        timer.timeout.connect(select_search)
        timer.start(60)
        try:
            qtbot.mouseClick(panel._new_more_btn, Qt.MouseButton.LeftButton)
        finally:
            timer.stop()
        assert picked, "更多菜单缺少搜索会话入口"
        qtbot.waitUntil(lambda: tm.focusWidget() is page.view.focusProxy())
        editor = tm.focusWidget()
        qtbot.waitUntil(lambda: editor.testAttribute(Qt.WA_InputMethodEnabled))
        event = QInputMethodEvent()
        event.setCommitString("复盘")
        QApplication.sendEvent(editor, event)
        qtbot.wait(350)
        ui_capture(tm, "history", delay=0)
        qtbot.keyClick(editor, Qt.Key.Key_Return)
        qtbot.waitUntil(lambda: window._current_session_id == sid, timeout=6000)
    finally:
        window._create_new_session()
        if not loaded:
            registry.unload_plugin(plugin)
            tm._update_shared_launcher()
