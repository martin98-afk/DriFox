"""通过设置窗口的搜索框选择候选，不在浏览时触发页面跳转。"""

import pytest
from PyQt5.QtCore import Qt


@pytest.mark.ui
def test_settings_search_keyboard(ui_app, qtbot, ui_capture):
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.resize(1050, 690)
    card.show()
    search = card._nav_search
    search.setFocus()
    qtbot.waitUntil(search.hasFocus)
    previous = card._current_tab
    search.setText("模型")
    provider = card._nav_buttons["provider"]
    context = card._nav_buttons["context"]
    assert provider.search_target and not context.search_target
    qtbot.keyClick(search, Qt.Key_Down)
    assert context.search_target and not provider.search_target
    assert card._current_tab == previous
    ui_capture(card, "settings-match")
    qtbot.keyClick(search, Qt.Key_Up)
    assert provider.search_target
    clicks = []
    provider.clicked.connect(lambda: clicks.append(1))
    qtbot.keyClick(search, Qt.Key_Return)
    assert card._current_tab == "provider" and clicks == [1]

    search.setText("不存在的设置")
    qtbot.keyClick(search, Qt.Key_Down)
    qtbot.keyClick(search, Qt.Key_Return)
    assert card._nav_empty.isVisible() and clicks == [1]
    qtbot.keyClick(search, Qt.Key_Escape)
    assert not search.text() and provider.isVisible() and context.isVisible()
    assert not any(button.search_target for button in card._nav_buttons.values())
    search.setText("密钥")
    assert provider.search_target
    qtbot.keyClick(search, Qt.Key_Up)
    assert card._nav_buttons["personal"].search_target
    search.setText("API Key")
    qtbot.keyClick(search, Qt.Key_Return)
    assert clicks == [1, 1]


@pytest.mark.ui
def test_setting_page_keys_and_expired_notices(ui_app, qtbot, ui_capture):
    from PyQt5 import sip

    from plugins.qt_frontend.qt.info_bar import InfoBar
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.resize(1050, 620)
    card.show()
    search = card._nav_search
    search.setFocus()
    search.setText("模型")
    qtbot.waitUntil(lambda: card._search_results is not None and card._search_results.isVisible())
    view = card._search_results
    assert view is not None
    viewport = view.viewport()
    assert viewport is not None
    original = card._current_tab
    qtbot.keyClick(search, Qt.Key.Key_PageDown)
    assert view.currentIndex().row() > 1 and card._current_tab == original
    assert viewport.rect().contains(view.visualRect(view.currentIndex()))
    qtbot.keyClick(search, Qt.Key.Key_PageUp)
    assert view.currentIndex().row() == 0
    unrelated = InfoBar.info("正在同步", "测试", parent=card, duration=-1)
    card._unavailable_setting(view.current_item())
    notice = card._search_notice
    assert notice.isVisible()
    search.setText("外观")
    assert sip.isdeleted(notice) or not notice.isVisible()
    qtbot.keyClick(search, Qt.Key.Key_Return)
    assert card._current_tab == "appearance" and unrelated.isVisible()
    unrelated.close()
