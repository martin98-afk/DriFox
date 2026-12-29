"""设置搜索通过实际输入、键盘和侧栏点击，验证目标行在可见区域。"""

import pytest
from PyQt5.QtCore import QPoint, Qt


@pytest.mark.ui
def test_search_reveals_setting_in_short_window(ui_app, qtbot, ui_capture):
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard

    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.resize(1020, 600)
    card.show()
    search = card._nav_search
    search.setFocus()

    def check(query, tab, key, *, click=False):
        search.setText(query)
        if click:
            qtbot.mouseClick(card._nav_buttons[tab], Qt.LeftButton)
        else:
            qtbot.keyClick(search, Qt.Key_Return)
        assert card._current_tab == tab
        _assert_visible_setting(card, tab, key, qtbot)
        ui_capture(card, f"setting-{key}", delay=0)

    check("自动归档", "common", "session_auto_archive_days")
    check("回车", "common", "busy_enter", click=True)
    check("对话字体", "appearance", "llm_font")
    check("文件黑名单", "security", "path_blacklist")
    check("网络域名黑名单", "security", "blacklist_domains", click=True)
    check("提示音", "common", "notify_sound")
    check("加密方式", "personal", "secret_mode")
    check("账户云同步", "personal", "cloud_sync")


def _assert_visible_setting(card, tab, key, qtbot):
    section = card.personalInfoPage if tab == "personal" else getattr(card, f"{tab}WebSection")
    viewport = card._page_widgets[tab].viewport()
    qtbot.waitUntil(lambda: section._committed_height > 0 and not section._search_target, timeout=10000)
    # 读取 Servo 实际布局，与外层 Qt 视口比对，避免只检查当前页或滚动条非零。
    result = []
    section._view.runJavaScript(
        """(() => {
            const row = document.querySelector('.search-target');
            if (!row) return null;
            const r = row.getBoundingClientRect();
            return [row.dataset.setting, r.top / innerHeight, r.bottom / innerHeight];
        })()""",
        result.append,
    )
    qtbot.waitUntil(lambda: bool(result))
    assert result[0] and result[0][0] == key
    y = section.mapTo(viewport, QPoint()).y()
    top, bottom = (y + value * section.height() for value in result[0][1:])
    assert -1 <= top < bottom <= viewport.height() + 1


@pytest.mark.ui
def test_guide_opens_personal_settings_at_target(ui_app, qtbot):
    from plugins.qt_frontend.widgets.cards.global_card_controller import get_global_card_controller

    tm, win = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not win._initialization_in_progress, timeout=30000)
    controller = get_global_card_controller()
    original_size = tm.size()
    created = controller._settings_popup is None
    try:
        tm.resize(955, 565)
        controller.open_secret_settings()
        card = controller._settings_popup
        _assert_visible_setting(card, "personal", "secret_mode", qtbot)
        controller.open_personal_settings()
        _assert_visible_setting(card, "personal", "cloud_sync", qtbot)
    finally:
        if controller._settings_popup is not None:
            controller._settings_popup._on_close()
            if created:
                controller.invalidate_settings_popup()
        tm.resize(original_size)
