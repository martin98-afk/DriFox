"""通过设置搜索和 Servo 开关联动更新配置，不触发联网检查。"""

import pytest
from PyQt5.QtCore import Qt


@pytest.mark.ui
def test_update_switches_from_settings_search(ui_app, qtbot):
    from plugins.qt_frontend.dependencies import desktop_updates
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.resize(1020, 600)
    card.show()
    card._nav_search.setText("自动更新")
    qtbot.keyClick(card._nav_search, Qt.Key_Return)
    assert card._current_tab == "update"
    section = card.updateWebSection
    qtbot.waitUntil(lambda: section._committed_height > 0 and not section._search_target, timeout=10000)
    before = desktop_updates.preferences()
    try:
        for key in ("auto_check_update", "allow_beta_update"):
            section._view.runJavaScript(
                f"""document.querySelector('[data-setting="{key}"] .switch').click()"""
            )
            qtbot.waitUntil(lambda key=key: desktop_updates.preferences()[key] is not before[key])
    finally:
        for key in ("auto_check_update", "allow_beta_update"):
            desktop_updates.set_update_option(key, before[key])
