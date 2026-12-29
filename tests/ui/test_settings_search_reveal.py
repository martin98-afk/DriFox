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
    check("自动同步", "personal", "auto_sync")
    check("清理备份文件", "security", "clean_backups")
    check("手动重启", "render", "restart_app")
    check("添加供应商", "provider", "add_provider")
    check("刷新模型缓存", "provider", "catalog_refresh")
    check("预算策略", "context", "resolver")
    check("工具结果入库", "context", "stage:ingest")
    check("发送前", "context", "stage:send")
    check("深色模式", "appearance", "theme_mode")
    check("消息通知", "common", "notify_enabled")
    check("通知声音", "common", "notify_sound")
    check("工作区路径", "common", "workspaces_dir")
    check("操作审批", "security", "approval_mode")
    check("账户登录", "personal", "cloud_sync")
    check("查看用量", "personal", "usage")
    check("回车换行", "common", "busy_enter")
    check("项目文件夹", "common", "workspaces_dir")
    check("回收站", "security", "open_snapshot_dir")
    check("自动更新", "update", "auto_check_update")
    check("网络代理", "update", "update_proxy_mode")
    check("版本号", "update", "version_info")
    check("更新日志", "update", "open_changelog")
    check("手动检查更新", "update", "check_update")


def _assert_visible_setting(card, tab, key, qtbot):
    if tab == "context":
        section = card._context_pipeline_page
    else:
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


@pytest.mark.ui
def test_search_provider_subform_reuses_draft_and_expands_add_model(ui_app, qtbot):
    from plugins.qt_frontend.widgets.cards.global_card_controller import get_global_card_controller

    win = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not win._initialization_in_progress, timeout=30000)
    controller = get_global_card_controller()
    created = controller._settings_popup is None
    try:
        controller.open_settings("provider")
        card = controller._settings_popup
        search = card._nav_search
        search.setText("基础连接 API URL")
        qtbot.keyClick(search, Qt.Key_Return)
        _assert_visible_setting(card, "provider", "pe:field:api_url", qtbot)
        form = card._active_provider_form
        search.setText("API密钥")
        qtbot.keyClick(search, Qt.Key_Return)
        _assert_visible_setting(card, "provider", "pe:field:api_key", qtbot)
        search.setText("模型地址")
        qtbot.keyClick(search, Qt.Key_Return)
        _assert_visible_setting(card, "provider", "pe:field:api_url", qtbot)
        assert card._active_provider_form is form
        search.setText("对话字体")
        qtbot.keyClick(search, Qt.Key_Return)
        assert card._current_tab == "appearance"
        assert card._active_provider_form is form
        search.setText("健康检查")
        qtbot.keyClick(search, Qt.Key_Return)
        _assert_visible_setting(card, "provider", "pe:field:health_check", qtbot)
        search.setText("添加模型")
        qtbot.keyClick(search, Qt.Key_Return)
        _assert_visible_setting(card, "provider", "pe:model:add", qtbot)
        assert card._active_provider_form is form
    finally:
        if controller._settings_popup is not None:
            controller._close_inline_provider_view()
            controller._settings_popup._on_close()
            if created:
                controller.invalidate_settings_popup()
