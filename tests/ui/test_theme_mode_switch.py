"""通过外观模式入口切换，验证已存在的控件和滚动内容底色。"""

from importlib import import_module
from pathlib import Path

import pytest
from PyQt5.QtCore import QPoint
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import QLineEdit
from plugins.qt_frontend.qt import isDarkTheme

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry, WindowInfo, WorkbenchTabInfo
from plugins.qt_frontend.utils import theme_mode
from plugins.qt_frontend.utils.design_tokens import Colors, card_container_surface_color, make_card_content_opaque, opaque_surface_color
from plugins.qt_frontend.utils.theme_manager import theme_manager
from plugins.qt_frontend.utils.theme_refresh import ThemeRefreshCoordinator
from plugins.qt_frontend.widgets.plugin_window import PluginWindow
from tools.ui_driver import place_offscreen

pytestmark = pytest.mark.ui


@pytest.fixture(params=("native", "history"))
def startup_window(ui_app, qtbot, monkeypatch, request):
    """在同一个已有窗口验证原生列表和插件历史页，隔离共享窗口的上次选择。"""
    from PyQt5.QtCore import QCoreApplication, QEvent

    from plugins.qt_frontend.widgets.cards.global_card_controller import get_global_card_controller
    from plugins.qt_frontend.widgets.tab_panel import PANEL_MODE_LIST

    tm, chat = ui_app["tm"], ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    popup = chat._settings_popup
    if popup is not None:
        controller = get_global_card_controller()
        assert controller is not None
        controller.invalidate_settings_popup()
        QCoreApplication.sendPostedEvents(popup, QEvent.Type.DeferredDelete)

    panel = tm._tab_panel
    size, widths = tm.size(), tm._splitter.sizes()
    collapsed, mode, custom = panel._collapsed, panel.current_mode(), panel.active_titlebar_list_id
    registry = UIPluginRegistry.get_instance()
    plugin = "history-manager"
    loaded = registry.is_loaded(plugin)
    web = request.param == "history"
    try:
        with monkeypatch.context() as sidebar:
            if web:
                assert registry.ensure_plugin_loaded(plugin, Path(__file__).resolve().parents[2] / "plugins" / plugin)
                tm._update_shared_launcher()
            elif loaded:
                # 只隔离可选的 Web 页入口，保留先前已加载的服务和页面实例。
                sidebar.setattr(panel, "_ensure_history_page", lambda *, allow_create: None)
            tm.resize(1350, 800)
            panel.show_conversation_list()
            if panel._collapsed:
                panel.set_collapsed(False)
                tm._on_sidebar_toggled(False, animate=False, auto=True)
            panel.set_mode(PANEL_MODE_LIST, persist=False)
            tm._splitter.setSizes(tm._splitter_sizes_with_left(320))
            if web:
                page = panel._history_page
                assert page is not None
                qtbot.waitUntil(lambda: page._ready and page.isVisible() and page._frame_received, timeout=15000)
            yield chat, web
    finally:
        if web and not loaded:
            registry.unload_plugin(plugin)
            tm._update_shared_launcher()
        if panel._collapsed != collapsed:
            panel.set_collapsed(collapsed)
            tm._on_sidebar_toggled(collapsed, animate=False, auto=True)
        with monkeypatch.context() as restore:
            restore.setattr(panel, "_warn_tree_mode_in_dev", lambda: None)
            panel.set_mode(mode, persist=False)
        if custom is not None:
            assert panel.show_titlebar_list(custom)
        tm.resize(size)
        tm._splitter.setSizes(widths)


@pytest.mark.parametrize(
    "backdrop,remote_mode,local_probe,start_light,expected_light",
    [
        pytest.param(False, "light", False, False, True, id="plain"),
        pytest.param(True, "light", False, False, True, id="static-backdrop"),
        pytest.param(False, "auto", False, True, False, id="auto-local-dark"),
        pytest.param(True, "auto", None, False, False, id="auto-probe-unavailable"),
    ],
)
def test_startup_preferences_refresh_existing_window_without_settings(
    ui_app, startup_window, qtbot, tmp_path, monkeypatch, backdrop, remote_mode, local_probe, start_light, expected_light
):
    """启动同步时按本机模式和主题背景刷已有窗口，并落盘最终深浅。"""
    import json

    from plugins.integrations.sync.config_sync import ConfigSyncService
    from plugins.integrations.sync.provider_vault import ProviderVault
    from plugins.integrations.sync.repository import preferences

    chat, web = startup_window
    cfg = chat.cfg
    svc = ConfigSyncService.get_instance()
    monkeypatch.setattr(svc, "_drive", object())
    monkeypatch.setattr(svc, "_sync_base_dir", tmp_path)
    monkeypatch.setattr(svc, "_initial_sync_completed", False)
    monkeypatch.setattr(cfg, "file", tmp_path / "app.config")
    monkeypatch.setattr(svc, "_config_path", cfg.file)
    original_mode, original_style = theme_mode.current_mode(), cfg.ui_theme_style.value
    tm = ui_app["tm"]
    panel = tm._tab_panel
    backgrounds = theme_manager.get_theme_backgrounds
    system_probe = theme_mode.system_theme.system_prefers_light
    backdrop_colors = {False: "#36274c", True: "#d4e7f8"}

    def fixture_backgrounds(theme_id):
        result = backgrounds(theme_id)
        result.update(window=None, sidebar=None)
        if backdrop:
            result["sidebar"] = {"enabled": True, "color": backdrop_colors[theme_manager.is_light_theme(theme_id)]}
        return result

    monkeypatch.setattr(theme_manager, "get_theme_backgrounds", fixture_backgrounds)
    monkeypatch.setattr(theme_mode.system_theme, "system_prefers_light", lambda: local_probe)

    def assert_sidebar(light):
        assert panel._region_backdrop_visible() == backdrop
        surface = opaque_surface_color(Colors.CARD_BG.format(alpha=255), 150, Colors.CONTENT_BG)
        for widget in (panel._list_widget, panel._tree_widget):
            assert widget.autoFillBackground() != backdrop
            expected_palette = QColor(0, 0, 0, 0) if backdrop else surface
            assert widget.palette().color(widget.backgroundRole()) == expected_palette

        # 透明子控件的 palette 在深浅主题下可完全相同。抓整窗的合成结果，
        # 等旧主题淡出快照撤下，避免把动画中的中间帧判作旧背景。
        qtbot.waitUntil(lambda: getattr(chat, "_theme_fade_overlay", None) is None)
        viewport = panel._scroll_area.viewport()
        if web:
            assert not viewport.isVisible()
            viewport = panel._history_page
            assert viewport is not None and viewport.view.isVisible() and viewport._frame_received
        assert viewport.isVisible() and viewport.width() > 30 and viewport.height() > 30
        xs = (12, viewport.width() // 2, viewport.width() - 14)
        if web:
            # 网页底栏有归档入口，取其下方透明留白。
            y = viewport.height() - 1
        else:
            # 共享窗口可能仍有未读会话。按控件命中找空白行，避免采到头像和闪烁的未读环。
            y = next(
                (
                    row
                    for row in range(viewport.height() - 12, 0, -1)
                    if all(viewport.childAt(x, row) is panel._list_widget for x in xs)
                ),
                None,
            )
            assert y is not None, "没有可采样的原生列表背景"
        pixmap = tm.grab()
        image = pixmap.toImage()
        dpr = pixmap.devicePixelRatio()
        expected = QColor(backdrop_colors[light]) if backdrop else surface
        for dx in xs:
            point = viewport.mapTo(tm, QPoint(dx, y))
            actual = image.pixelColor(round(point.x() * dpr), round(point.y() * dpr))
            assert actual == expected, (backdrop, light, actual.getRgb(), expected.getRgb())

    try:
        # 确保测试开始时已刷新过替换后的背景，不依赖共享窗口初始主题。
        theme_mode.set_mode("dark" if start_light else "light", save=False)
        qtbot.waitUntil(lambda: type(chat)._theme_batch_timer is None)
        theme_mode.set_mode("light" if start_light else "dark", save=False)
        qtbot.waitUntil(lambda: type(chat)._theme_batch_timer is None)
        assert chat._settings_popup is None
        assert isDarkTheme() != start_light
        assert theme_manager.is_light_theme() == start_light
        assert_sidebar(start_light)
        epoch = ThemeRefreshCoordinator.get_appearance_epoch()
        local = preferences(cfg.toDict())
        result = preferences(cfg.toDict())
        result["UI"].update(ThemeMode=remote_mode, LightMode=True, ThemeStyle="lumia")
        result["QFluentWidgets"]["ThemeMode"] = "Light"
        svc._preferencesReady.emit(svc._generation, (local, ProviderVault(cfg)), result, "")
        qtbot.waitUntil(lambda: type(chat)._theme_batch_timer is None)
        assert svc._initial_sync_completed
        if expected_light:
            assert cfg.ui_theme_style.value == "lumia"
        assert theme_mode.current_mode() == remote_mode
        assert bool(cfg.ui_light_mode.value) == expected_light
        assert isDarkTheme() != expected_light
        assert theme_manager.is_light_theme() == expected_light
        assert ThemeRefreshCoordinator.get_appearance_epoch() == epoch + 1
        assert Colors.TEXT_PRIMARY == theme_manager.get_current_colors()["text_primary"]
        assert_sidebar(expected_light)
        saved = json.loads(cfg.file.read_text(encoding="utf-8"))
        assert saved["UI"]["ThemeMode"] == remote_mode
        assert saved["UI"]["LightMode"] == expected_light
        assert saved["UI"]["ThemeStyle"] == cfg.ui_theme_style.value
        assert saved["QFluentWidgets"]["ThemeMode"] == ("Light" if expected_light else "Dark")
        assert chat._settings_popup is None
    finally:
        monkeypatch.setattr(theme_manager, "get_theme_backgrounds", backgrounds)
        monkeypatch.setattr(theme_mode.system_theme, "system_prefers_light", system_probe)
        cfg.set(cfg.ui_theme_style, original_style, save=False)
        theme_mode.set_mode(original_mode, save=False)
        qtbot.waitUntil(lambda: type(chat)._theme_batch_timer is None)


def test_synced_theme_updates_open_appearance_page_once(ui_app, qtbot):
    """等待同步期间打开外观页，批量切换后不能保留旧深浅的候选主题。"""
    from plugins.integrations.sync.config_sync import ConfigSyncService
    from plugins.qt_frontend.widgets.cards.global_card_controller import get_global_card_controller

    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    cfg = chat.cfg
    original_mode, original_style = theme_mode.current_mode(), cfg.ui_theme_style.value
    created_settings = chat._settings_popup is None
    theme_mode.set_mode("dark", save=False)
    qtbot.waitUntil(lambda: type(chat)._theme_batch_timer is None)
    chat._open_settings_popup()
    card = chat._settings_popup
    try:
        card._set_active_page("appearance")
        page = card.appearanceWebSection

        def options():
            rows = (row for section in page.snapshot()["sections"] for row in section["rows"])
            return {opt["value"] for opt in next(row for row in rows if row["key"] == "theme_style")["options"]}

        assert "true-black" in options() and "lumia" not in options()
        epoch = ThemeRefreshCoordinator.get_appearance_epoch()
        ConfigSyncService._apply_preference_changes(cfg, [(cfg.ui_theme_style, "lumia"), (cfg.ui_theme_mode, "light")])
        qtbot.waitUntil(lambda: type(chat)._theme_batch_timer is None)
        assert ThemeRefreshCoordinator.get_appearance_epoch() == epoch + 1
        assert "lumia" in options() and "true-black" not in options()
        card._set_active_page("common")
        card._set_active_page("appearance")
        assert "lumia" in options()
    finally:
        card._on_close()
        if created_settings:
            get_global_card_controller().invalidate_settings_popup()
        cfg.set(cfg.ui_theme_style, original_style, save=False)
        theme_mode.set_mode(original_mode, save=False)
        qtbot.waitUntil(lambda: type(chat)._theme_batch_timer is None)


def test_open_widgets_follow_mode_in_both_directions(ui_app, qtbot, monkeypatch):
    host = ui_app["chat_window"]
    tm = ui_app["tm"]
    qtbot.waitUntil(lambda: not host._initialization_in_progress, timeout=10000)
    # 主题测试需要验证已装配的提及卡，先实际触发一次文件补全。
    host.input_area.atTriggered.emit("")
    host.input_area.atDismissed.emit()
    created_settings = host._settings_popup is None
    host._open_settings_popup()
    settings = host._settings_popup
    settings._set_active_page("common")
    # 个人信息页已使用网页主题变量，观察实际下发的主题更新。
    theme_updates = []
    forward = settings.personalInfoPage._run_js

    def track_theme(script):
        if "window.__applyTheme" in script:
            theme_updates.append(script)
        forward(script)

    monkeypatch.setattr(settings.personalInfoPage, "_run_js", track_theme)
    sidebar = tm._tab_panel
    info = WindowInfo(
        plugin_name="shortcut-manager",
        window_id="theme-test",
        widget_class=import_module("plugins.shortcut-manager.ui.cards").ShortcutManagerCard,
        context_provider=host._build_ui_context,
    )
    plugin = PluginWindow(info)
    plugin._content._search.setText("保留筛选")
    make_card_content_opaque(plugin._content, 246)
    qtbot.addWidget(plugin)
    place_offscreen(plugin)
    original_mode = theme_mode.current_mode()
    # 打开分享等工作台页会替换启动页，独立准备一个待观察的页面，避免依赖测试顺序。
    panel = tm.workbench_panel
    existing = panel.start_tab_id()
    start_id = existing or panel.open_start_tab(activate=False)
    start_page = panel._start_tabs[start_id]
    try:
        for mode in ("dark", "light", "dark"):
            epoch = ThemeRefreshCoordinator.get_appearance_epoch()
            theme_mode.set_mode(mode, save=False)
            qtbot.waitUntil(lambda: ThemeRefreshCoordinator.get_appearance_epoch() > epoch)
            assert isDarkTheme() == (mode == "dark")
            assert theme_manager.is_light_theme() == (mode == "light")
            assert theme_manager.get_current_colors()["text_primary"] in plugin._content._search.styleSheet()
            assert plugin._content._search.text() == "保留筛选"
            assert Colors.CONTENT_BG in plugin.styleSheet()
            assert plugin._content.palette().window().color() == card_container_surface_color(246)
            assert theme_updates and f"--text: {Colors.TEXT_PRIMARY}" in theme_updates[-1]
            assert panel._start_tabs[start_id] is start_page
            assert theme_manager.get_current_colors()["text_primary"] in start_page._theme_css
            assert Colors.TEXT_PRIMARY in host._file_mention_card._crumb_labels[-1].styleSheet()

            for widget, alpha in (
                (sidebar._list_widget, 150),
                (sidebar._tree_widget, 150),
                (settings._nav_scroll.widget(), 230),
                (settings._page_widgets["provider"].widget(), 230),
            ):
                expected = opaque_surface_color(Colors.CARD_BG.format(alpha=255), alpha, Colors.CONTENT_BG)
                if widget in (sidebar._list_widget, sidebar._tree_widget) and sidebar._region_backdrop_visible():
                    expected = QColor(0, 0, 0, 0)
                actual = widget.palette().color(widget.backgroundRole())
                assert actual == expected, (mode, widget.objectName(), alpha, actual.getRgb(), expected.getRgb())
    finally:
        if existing is None:
            panel._close_start_tab(start_id, user=False)
        settings._on_close()
        if created_settings:
            # 共享整窗。仅清理本例首次打开的设置卡，后续首次悬停仍能走冷启动。
            from plugins.qt_frontend.widgets.cards.global_card_controller import get_global_card_controller

            get_global_card_controller().invalidate_settings_popup()
        epoch = ThemeRefreshCoordinator.get_appearance_epoch()
        theme_mode.set_mode(original_mode, save=False)
        qtbot.waitUntil(lambda: ThemeRefreshCoordinator.get_appearance_epoch() > epoch)


def test_open_file_tree_and_workspace_update_in_place(ui_app, qtbot, monkeypatch):
    tm = ui_app["tm"]
    panel = tm.workbench_panel
    registry = UIPluginRegistry.get_instance()
    workspace = tm._workspace_page_host
    original_mode = theme_mode.current_mode()
    original_pages = registry.get_workbench_tabs()
    original_widget = tm._content_area.currentWidget()
    was_visible = tm.is_workbench_visible()
    file_tree_class = import_module("plugins.file-tree.ui.cards").FileTreeCard
    tab = WorkbenchTabInfo("file-tree", "file-tree", "文件树", file_tree_class)
    monkeypatch.setattr(registry, "get_workbench_tabs", lambda: [tab])
    monkeypatch.setattr(registry, "_workspace_pages", dict(registry._workspace_pages))

    class WorkspaceEditor(QLineEdit):
        def __init__(self, parent, context):
            super().__init__(parent)
            self.context = context

        def apply_theme(self):
            self.setStyleSheet(f"color: {self.context['colors']['text_primary']};")

    try:
        registry.register_workspace_page("test", "theme-editor", "编辑器", WorkspaceEditor)
        workspace.show_page("theme-editor")
        editor = tm._content_area.currentWidget()
        editor.setText("保留草稿")
        panel.sync_plugin_pages([tab])
        tm.set_workbench_visible(True, animate=False)
        assert panel.open_plugin_page("file-tree")
        tree = panel._plugin_widgets["file-tree"]
        qtbot.waitUntil(lambda: tree.isVisible() and editor.isVisible())
        path = str(Path(__file__).resolve())
        tree._open_preview(path)
        assert tree._open_global_preview(path)
        preview = tree._global_preview.page()
        scans = []
        monkeypatch.setattr(tree, "_async_load_tree", lambda *args: scans.append(args))
        for mode in ("light", "dark"):
            epoch = ThemeRefreshCoordinator.get_appearance_epoch()
            theme_mode.set_mode(mode, save=False)
            qtbot.waitUntil(lambda: ThemeRefreshCoordinator.get_appearance_epoch() > epoch)
            text = theme_manager.get_current_colors()["text_primary"]
            assert editor.styleSheet() == f"color: {text};"
            assert editor.text() == "保留草稿"
            assert tree._colors["is_dark"] == (mode == "dark")
            assert tree._colors["text"].name() in tree._tree_view.styleSheet()
            assert preview._text_color == tree._colors["text"]
            assert tree._colors["card_bg"].name() in tree._global_preview.widget.styleSheet()
            assert preview._is_dark == tree._preview_page._is_dark == (mode == "dark")
            assert preview.current_path() == tree._preview_page.current_path() == path
        assert not scans
    finally:
        if tree := panel._plugin_widgets.get("file-tree"):
            tree._close_global_preview()
            panel._close_plugin_tab("file-tree")
        tm._content_area.setCurrentWidget(original_widget)
        workspace._destroy_page("theme-editor")
        tm.set_workbench_visible(was_visible, animate=False)
        panel.sync_plugin_pages(original_pages)
        epoch = ThemeRefreshCoordinator.get_appearance_epoch()
        theme_mode.set_mode(original_mode, save=False)
        qtbot.waitUntil(lambda: ThemeRefreshCoordinator.get_appearance_epoch() > epoch)


def test_theme_round_trip_refreshes_panel_shown_between_changes(ui_app, qtbot):
    """快速切回原主题时，期间打开的工具面板必须跟随最终配色。"""
    chat = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not chat._initialization_in_progress, timeout=30000)
    original = theme_mode.current_mode()
    theme_mode.set_mode("dark", save=False)
    qtbot.waitUntil(lambda: type(chat)._theme_batch_timer is None)
    theme_mode.set_mode("light", save=False)
    chat._toggle_tool_control_card()
    frame = chat._tool_control_card
    try:
        # 同一轮事件中完成构建和切回，不让 30 ms 合并定时器提前运行。
        frame.refresh_style()
        light = frame._card.styleSheet()
        assert Colors.TEXT_PRIMARY in light
        theme_mode.set_mode("dark", save=False)
        qtbot.waitUntil(lambda: type(chat)._theme_batch_timer is None and frame._card.isVisible())
        assert frame._card.styleSheet() != light
        assert Colors.TEXT_PRIMARY in frame._card.styleSheet()
    finally:
        chat._toggle_tool_control_card()
        theme_mode.set_mode(original, save=False)
        qtbot.waitUntil(lambda: type(chat)._theme_batch_timer is None)
