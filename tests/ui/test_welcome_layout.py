"""空会话欢迎插槽、项目选择器与普通会话之间的布局切换。"""

from pathlib import Path

import pytest
from PyQt5.QtCore import QEvent, QPoint, Qt
from PyQt5.QtGui import QWheelEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QLabel, QPushButton, QToolButton, QWidget

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.project_tray import _ProjectMenu


def _visible_menu(tray):
    """项目浮层是 Qt.Tool（不是 popup），activePopupWidget() 不命中，按可见子对象取。"""
    return next((m for m in tray.findChildren(_ProjectMenu) if m.isVisible()), None)


@pytest.mark.ui
def test_welcome_viewport_and_session_header(ui_app, qtbot, monkeypatch):
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    # ui_app 在整组测试中共享，短窗口的滚动范围不能带入后续的首屏用例。
    original_size = ui_app["tm"].size()
    owner = "test-welcome-layout"
    registry.register_welcome_tab(owner, "long-page", "长页", lambda ctx: "<p>插件正文</p>" * 200)
    monkeypatch.setattr(window, "_first_run_enabled", False)
    monkeypatch.setattr(window, "_update_branch", lambda **_: None)
    monkeypatch.setattr(
        window.history_manager,
        "get_projects",
        lambda: ["DriFox", "canvas_mind", *[f"项目 {i}" for i in range(20)]],
    )
    fallback_branch = False
    try:
        window._create_new_session()
        window._show_initial_welcome()
        card = window._welcome_card_cache[window._window_id]
        tray = window._project_tray
        viewport = window.chat_scroll_area.viewport()
        qtbot.waitUntil(lambda: card.isVisible() and tray.handle.isVisible())
        assert not window.title_edit.isVisible()
        branch = window._branch_widget
        fallback_branch = branch is None
        if fallback_branch:
            branch = QLabel("dev", window._project_branch_container)
            monkeypatch.setattr(window, "_branch_widget", branch)
        branch.show()
        window._place_branch_widget()
        qtbot.waitUntil(lambda: branch.isVisible() and branch.x() > tray.handle.geometry().right())
        assert branch.x() - tray.handle.geometry().right() <= 9
        front = window._input_card_wrapper.geometry()
        surface = window._composer_tray
        assert surface.x() > front.left() and surface.geometry().right() < front.right()
        assert surface.geometry().bottom() - front.top() + 1 == surface.overlap
        composer_y = window.input_area.mapTo(window, QPoint()).y()
        tabs_y = card._welcome_tab_host.mapTo(window, QPoint()).y()
        QTest.mouseClick(tray.handle, Qt.LeftButton)
        menu = _visible_menu(tray)
        # 测试主窗口物理出屏，AppKit 不给离屏 Tool 窗口 key 状态，全局 focusWidget
        # 恒为 None；这里验证浮层内部焦点控件即可（屏内实测 search 同时持有全局焦点）。
        assert menu is not None and menu.focusWidget() is menu.search
        assert window.input_area.mapTo(window, QPoint()).y() == composer_y
        assert card._welcome_tab_host.mapTo(window, QPoint()).y() == tabs_y
        assert menu.windowFlags() & Qt.NoDropShadowWindowHint
        popup_pixels = menu.grab().toImage()
        rect = popup_pixels.rect()
        assert all(
            popup_pixels.pixelColor(point).alpha() == 0
            for point in (rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight())
        )
        assert menu.geometry().top() >= ui_app["tm"].mapToGlobal(QPoint()).y() + 40
        assert menu.projects.height() % menu._row_height == 0
        assert menu.projects.verticalScrollBar().maximum() > 0
        full_height = menu.height()
        popup_bottom = menu.geometry().bottom()
        menu.search.setText("no-such-project")
        assert menu.empty.isVisible() and menu.height() < full_height
        menu.search.setText("CANVAS")
        assert menu.geometry().bottom() == popup_bottom
        assert menu.projects.currentItem().text() == "canvas_mind"
        QTest.keyClick(menu.search, Qt.Key_Return)
        qtbot.waitUntil(lambda: window._current_project == "canvas_mind" and _visible_menu(tray) is None)
        assert window.backend.current_project == "canvas_mind"
        window._show_initial_welcome()
        card = window._welcome_card_cache[window._window_id]

        card.set_welcome_mode("long-page")
        card.ensure_rendered()
        qtbot.waitUntil(lambda: card.viewer is not None and card.viewer._is_js_ready, timeout=30000)
        for height in (720, 570):
            ui_app["tm"].resize(1080, height)
            qtbot.waitUntil(lambda: card.geometry() == window.chat_layout.contentsRect())
            assert card.viewer.mapTo(window.chat_scroll_area, QPoint()).y() == 0
            session_bar = window._session_bar
            assert session_bar.isVisible() and session_bar.height() == session_bar.WELCOME_BAND
            assert not session_bar.title_row.isVisible()
            qtbot.waitUntil(lambda: card.viewer.height() >= card.height() - card._welcome_tab_host.height() - 32)
            assert card._welcome_tab_host.isVisible()
            assert (
                card._welcome_tab_host.mapTo(window, QPoint()).y() > window._bottom_input_container.geometry().bottom()
            )
            assert card.height() <= viewport.height()
            assert window.chat_scroll_area.verticalScrollBar().maximum() == 0

        view = card.viewer
        qtbot.waitUntil(lambda: view._inner_scroll_range()[1] > view.height(), timeout=10000)
        target = view
        pos = target.rect().center()
        wheel = QWheelEvent(
            pos, target.mapToGlobal(pos), QPoint(), QPoint(0, -120), Qt.NoButton, Qt.NoModifier, Qt.NoScrollPhase, False
        )
        QApplication.sendEvent(target, wheel)
        qtbot.waitUntil(lambda: view._inner_scroll_range()[0] > 0, timeout=5000)

        session = window.session_manager.get_current_session()
        session.set_messages([{"role": "user", "content": "第一条消息"}])
        window._display_current_session()
        assert window.title_edit.isVisible() and window.title_edit._menu_btn.isVisible()
        frame = ui_app["tm"]._chat_frame
        header = window._session_bar
        bar = ui_app["tm"].titleBar
        if bar._is_mac:
            assert header.isAncestorOf(window.title_edit)
            assert header.mapToGlobal(header.rect().topLeft()).x() > bar.mapToGlobal(bar.rect().topLeft()).x()
        else:
            # 实心标题条是页面布局成员：占页面顶部一行，title_edit 在它内部。
            qtbot.waitUntil(lambda: header.isVisible() and header.isAncestorOf(window.title_edit))
        assert window._project_branch_container.isVisible() and tray.isHidden()
        assert window._welcome_footer.isHidden()
        assert not card._welcome_tab_host.isVisible()
        qtbot.waitUntil(lambda: window._bottom_input_container.geometry().bottom() == window.height() - 2)
        assert branch.parentWidget() is window._project_branch_container
        # 会话页项目标识 = 文件夹 icon + 项目名（2026-12-12 起项目名常显）
        assert window._project_avatar.isVisible() and window._project_label.isVisible()

        window._create_new_session()
        qtbot.waitUntil(
            lambda: (
                tray.isVisible()
                and window._session_bar.height() == window._session_bar.WELCOME_BAND
                and not window._session_bar.title_row.isVisible()
            ),
            timeout=10000,
        )
        if bar._is_mac:
            assert window._session_bar.title_row.parentWidget() is window._session_bar
    finally:
        ui_app["tm"].resize(original_size)
        registry.unload_plugin(owner)
        if fallback_branch:
            branch.hide()
            branch.deleteLater()


@pytest.mark.ui
def test_welcome_temporary_scope_round_trip(ui_app, qtbot, ui_capture):
    window = ui_app["chat_window"]
    manager = ui_app["tm"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    window._create_new_session()
    window._show_initial_welcome()
    original_project = window._current_project
    original_tabs = list(manager._windows)
    original_draft = window.input_area.toPlainText()

    def open_menu():
        qtbot.waitUntil(window._project_tray.handle.isVisible)
        QTest.mouseClick(window._project_tray.handle, Qt.LeftButton)
        menu = _visible_menu(window._project_tray)
        assert menu is not None
        return menu

    try:
        window.input_area.setPlainText("临时态来回切换保留草稿")
        menu = open_menu()
        actions = menu.findChildren(QPushButton)
        assert [button.text() for button in actions] == ["临时会话", "新建项目"]
        assert all(
            button.y() == menu.temporary_action.y() and button.width() >= button.sizeHint().width()
            for button in actions
        )
        assert menu.temporary_action.y() > menu.projects.geometry().bottom()
        QTest.mouseClick(menu.temporary_action, Qt.LeftButton)
        qtbot.waitUntil(lambda: window._is_temp_scope)
        assert manager.get_current_window() is window
        assert window.session_manager.get_current_session().is_temp
        assert window._project_tray.handle.text() == "临时会话"
        assert window._project_branch_container.isHidden()
        ui_capture(manager, "temporary")
        menu = open_menu()
        menu.search.setText(original_project)
        QTest.keyClick(menu.search, Qt.Key_Return)
        qtbot.waitUntil(lambda: not window._is_temp_scope)
        assert manager.get_current_window() is window and manager._windows == original_tabs
        assert window._current_project == original_project
        assert not window.session_manager.get_current_session().is_temp
        assert window.input_area.toPlainText() == "临时态来回切换保留草稿"
    finally:
        window.set_temp_scope(False)
        window.input_area.setPlainText(original_draft)


@pytest.mark.ui
def test_welcome_panel_triggers_toggle(ui_app, qtbot):
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    loaded_here = []
    try:
        for name in ("history-manager", "worktree-manager"):
            if not registry.is_loaded(name):
                assert registry.load_plugin(name, Path(__file__).resolve().parents[2] / "plugins" / name)
                loaded_here.append(name)
        window._create_new_session()
        window._show_initial_welcome()
        window._install_titlebar_widgets()
        branch = window._branch_widget
        branch.show()
        # 点分支标签只弹工作树切换菜单，不直接打开工作树插件页
        QTest.mouseClick(branch, Qt.LeftButton)
        branch_menu = next(
            (m for m in branch.findChildren(QWidget) if m.objectName() == "branchMenuPopup" and m.isVisible()),
            None,
        )
        assert branch_menu is not None, "点击分支标签应弹出工作树切换菜单"
        page = registry.get_floating_card_widget("worktree-manager", main_widget=window)
        assert page is None or not page.isVisible(), "点击分支标签不得直接打开工作树插件页"
        # 点「管理工作树」才打开工作树插件页
        QTest.mouseClick(branch_menu.manage, Qt.LeftButton)
        qtbot.waitUntil(
            lambda: (
                (p := registry.get_floating_card_widget("worktree-manager", main_widget=window)) is not None
                and p.isVisible()
            )
        )
        page = registry.get_floating_card_widget("worktree-manager", main_widget=window)
        # 页面可见时再点分支标签：沿用原事件过滤器关闭页面
        QTest.mouseClick(branch, Qt.LeftButton)
        qtbot.waitUntil(lambda: not page.isVisible())
    finally:
        for name in reversed(loaded_here):
            registry.unload_plugin(name)


@pytest.mark.ui
def test_conversation_status_shares_composer_tray(ui_app, qtbot, monkeypatch):
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    window._set_welcome_layout(False)
    tray = window._composer_tray
    queue = window._queue_message_card
    undo = window._undo_delete_card
    pending = [{"id": "1", "text": "检查最新的修改并整理结果", "session_id": window._current_session_id}]
    monkeypatch.setattr(window, "_pending_message_queue", pending)
    try:
        window._refresh_queue_card()
        qtbot.waitUntil(lambda: queue.isVisible() and queue._header.isVisible())
        assert queue.parentWidget() is tray
        assert tray._members is None and tray.queue_button is None
        assert queue._hint_label.isVisible() and queue._count_label.isHidden()
        pending.extend(
            {"id": str(i), "text": f"排队消息 {i}", "session_id": window._current_session_id} for i in range(2, 9)
        )
        window._refresh_queue_card()
        qtbot.waitUntil(lambda: queue._scroll.verticalScrollBar().maximum() > 0)
        assert queue._count_label.isVisible() and queue._count_label.text() == "8 条"
        undo.set_entry("已撤销 11 条消息")
        undo.show_card()
        qtbot.waitUntil(lambda: undo.isVisible() and queue.geometry().bottom() < undo.geometry().top())
        assert undo.parentWidget() is tray
        assert undo._hint_label.isVisible() and undo.width() == tray.width()
        assert undo._restore_btn.isVisible() and undo._ttl_timer.isActive()
        assert tray.geometry().bottom() + 1 == window._input_card_wrapper.y() + tray.overlap
        window._pending_message_queue.clear()
        window._refresh_queue_card()
        qtbot.waitUntil(queue.isHidden)
        assert tray.isVisible() and undo.isVisible()
        undo.hide_card()
        qtbot.waitUntil(tray.isHidden)
    finally:
        window._pending_message_queue.clear()
        window._refresh_queue_card()
        undo.hide_card()
        window._set_welcome_layout(True)


@pytest.mark.ui
def test_project_switch_keeps_first_frame(ui_app, qtbot, monkeypatch):
    """项目菜单与侧栏都复用对话视图，切换返回当帧就要能画出首页和输入框。"""
    window = ui_app["chat_window"]
    tm = ui_app["tm"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    origin = window._current_project
    monkeypatch.setattr(window, "_first_run_enabled", False)
    monkeypatch.setattr(window.history_manager, "get_projects", lambda: ["切换甲", "切换乙", origin])
    monkeypatch.setattr(type(window), "_WELCOME_STARTUP_MERGE_S", 0)
    window._create_new_session()
    window._show_initial_welcome()
    qtbot.waitUntil(lambda: window._welcome_footer.showing_home and window.input_area.updatesEnabled())
    home = window._welcome_card_cache[window._window_id]
    created = []
    create = window.backend.create_session

    def track_create(*args, **kwargs):
        session = create(*args, **kwargs)
        created.append(session.session_id)
        return session

    def check_frame(project):
        assert window._current_project == project
        assert created == [window._current_session_id]
        assert window.input_area.updatesEnabled() and window.input_area.isVisible()
        assert window._welcome_card_cache.get(window._window_id) is home
        assert home.viewer.isVisible() and window.chat_layout.indexOf(home) >= 0
        assert home._get_welcome_window_context()["project_name"] == project
        created.clear()

    monkeypatch.setattr(window.backend, "create_session", track_create)
    # 当前项目菜单走异步创建/绑定，真实本地执行端可以同步交付回执。
    # 统计两种可达入口，而非只统计已经被替代的同步方法。
    create_async = getattr(window.backend, "create_session_async", None)
    if callable(create_async):
        def track_create_async(settled, **options):
            def capture(session, error):
                if session is not None and error is None:
                    created.append(session.session_id)
                return settled(session, error)
            return create_async(capture, **options)
        monkeypatch.setattr(window.backend, "create_session_async", track_create_async)
    try:
        tray = window._project_tray
        QTest.mouseClick(tray.handle, Qt.LeftButton)
        menu = _visible_menu(tray)
        assert menu is not None
        menu.search.setText("切换甲")
        QTest.keyClick(menu.search, Qt.Key_Return)
        check_frame("切换甲")
        tm._on_new_session_in_workspace("切换乙", "")
        check_frame("切换乙")
        window._on_new_project_created("切换丙")
        check_frame("切换丙")
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        assert window._welcome_card_cache[window._window_id] is home
    finally:
        window._on_project_selected(origin)


@pytest.mark.ui
def test_project_switch_refreshes_plugin_with_bound_session(ui_app, qtbot, monkeypatch):
    """插件正文依赖项目。切换期间不能把新项目和旧会话拼给插件。"""
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    origin = window._current_project
    registry = UIPluginRegistry.get_instance()
    owner = "test-project-switch"
    renders = []

    def render(ctx):
        renders.append((ctx["project_name"], ctx["session_id"]))
        return "<p>项目内容</p>"

    monkeypatch.setattr(window, "_first_run_enabled", False)
    registry.register_welcome_tab(owner, "project-test", "项目内容", render)
    try:
        window._create_new_session()
        window._show_initial_welcome()
        card = window._welcome_card_cache[window._window_id]
        assert window._sync_welcome_card_tabs()
        card._on_welcome_mode_tab_clicked("project-test")
        assert renders and renders[-1][0] == origin
        renders.clear()
        # 同一项目中切换实际会话不增加渲染，不创建第二个欢迎卡片。
        window._create_new_session()
        window._show_initial_welcome()
        assert window._welcome_card_cache[window._window_id] is card
        assert not renders
        window._on_project_selected("插件切换")
        qtbot.waitUntil(lambda: window._current_project == "插件切换" and bool(renders))
        assert window._welcome_card_cache[window._window_id] is card
        assert renders == [("插件切换", window._current_session_id)]
    finally:
        current = window._welcome_card_cache.get(window._window_id)
        if current is not None:
            current._on_welcome_mode_tab_clicked("sessions")
        registry.unload_plugin(owner)
        window._on_project_selected(origin)


@pytest.mark.ui
def test_project_drafts_survive_switch_and_blocked_send(ui_app, qtbot, monkeypatch, ui_capture):
    """经过真实的项目菜单和发送按钮，覆盖切换过程中按钮复位的副作用。"""
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    origin = window._current_project
    projects = ["草稿甲", "草稿乙", origin]
    monkeypatch.setattr(window, "_first_run_enabled", False)
    monkeypatch.setattr(window, "_update_branch", lambda **_: None)
    monkeypatch.setattr(window.history_manager, "get_projects", lambda: projects)
    monkeypatch.setattr(window, "_get_session_model_config", lambda *_: None)
    editor = window.input_area
    tray = window._project_tray
    attachment = str(Path(__file__).resolve())

    def choose(project):
        qtbot.waitUntil(tray.handle.isVisible)
        QTest.mouseClick(tray.handle, Qt.LeftButton)
        menu = _visible_menu(tray)
        assert menu is not None
        menu.search.setText(project)
        QTest.keyClick(menu.search, Qt.Key_Return)
        qtbot.waitUntil(lambda: window._current_project == project and _visible_menu(tray) is None)
        QApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        qtbot.waitUntil(lambda: window._window_id in window._welcome_card_cache)

    window._create_new_session()
    try:
        choose("草稿甲")
        editor.insertPlainText("第一份")
        window._add_attachment(attachment)
        choose("草稿乙")
        assert editor.toPlainText() == "" and not window._attachments
        editor.insertPlainText("第二份")
        choose("草稿甲")
        assert editor.toPlainText() == "第一份" and window._attachments == [attachment]
        ui_capture(ui_app["tm"], "draft")
        choose("草稿乙")
        assert editor.toPlainText() == "第二份" and not window._attachments
        monkeypatch.setattr(window, "_needs_first_provider", lambda: False)
        QTest.keyClick(editor, Qt.Key_Return)
        warning = window._missing_model_warning
        assert warning.isVisible() and not editor.send_btn.is_stop_mode()
        QTest.mouseClick(editor.send_btn, Qt.LeftButton)
        assert window._missing_model_warning is warning
        assert not editor.send_btn.is_stop_mode() and editor.send_btn._send_enabled
        assert editor.toPlainText() == "第二份"
        tm = ui_app["tm"]
        viewer = window._welcome_card_cache[window._window_id].viewer
        qtbot.waitUntil(lambda: warning.geometry().bottom() < viewer._title.mapTo(tm, QPoint()).y())
        if viewer._icon.isVisible() and viewer._icon.mapTo(tm, QPoint()).y() - tm.notification_area().top() > 120:
            assert warning.geometry().bottom() < viewer._icon.mapTo(tm, QPoint()).y()
        ui_capture(tm, "choose-model")
        choose_model = next(b for b in warning.findChildren(QPushButton) if b.text() == "选择模型")
        QTest.mouseClick(choose_model, Qt.LeftButton)
        qtbot.waitUntil(window._model_selector_visible)
        assert editor.toPlainText() == "第二份"
        window._model_selector_card.dismiss()
        qtbot.waitUntil(window._model_selector_card.isHidden)
    finally:
        window._on_project_selected(origin)


@pytest.mark.ui
def test_guide_reuses_welcome_with_late_registered_tab(ui_app, qtbot, monkeypatch):
    """首次使用向导不销毁已经存在的首页，退出时同步尚未回执的直接注册。"""
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    owner = "test-welcome-guide-late"
    monkeypatch.setattr(window, "_first_run_enabled", False)
    window._create_new_session()
    window._show_initial_welcome()
    card = window._welcome_card_cache[window._window_id]
    registry.register_welcome_tab(owner, owner, "向导期间新增", lambda ctx: "<p>新标签</p>")
    assert owner not in card._welcome_tab_ids
    monkeypatch.setattr(window, "_first_run_enabled", True)
    try:
        window._show_initial_welcome()
        assert window._first_run_guide.isVisible()
        window._first_run_guide.finished.emit()
        qtbot.waitUntil(lambda: not window._first_run_guide.isVisible())
        assert window._welcome_card_cache[window._window_id] is card
        assert owner in card._welcome_tab_ids
    finally:
        registry.unload_plugin(owner)


@pytest.mark.ui
def test_guide_precedes_home_and_plugin_round_trip(ui_app, qtbot, monkeypatch, ui_capture):
    from plugins.qt_frontend.widgets.message_card import _EmptyWelcomeViewer

    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    owner = "test-welcome-home"
    registry.register_welcome_tab(owner, "home-test", "助手示例", lambda ctx: "<p>助手示例</p>")
    monkeypatch.setattr(window, "_first_run_enabled", True)
    draft = window.input_area.toPlainText()
    try:
        window._create_new_session()
        window._show_initial_welcome()
        assert window._first_run_guide.isVisible()
        assert not window.chat_scroll_area.isVisible()
        window._first_run_guide.finished.emit()
        qtbot.waitUntil(lambda: not window._first_run_guide.isVisible())
        card = window._get_or_create_welcome_card()
        qtbot.waitUntil(lambda: isinstance(card.viewer, _EmptyWelcomeViewer) and card.viewer.isVisible())
        assert card._welcome_tab_host.isVisible()
        ui_capture(ui_app["tm"], "home")
        window.input_area.setPlainText("已有草稿")
        attachment = str(Path(__file__).resolve().parents[2] / "tests/fixtures/webview-h264.mp4")
        window._on_files_dropped([attachment])
        qtbot.waitUntil(window._attach_container.isVisible)
        qtbot.waitUntil(lambda: window._welcome_footer.height() == window._welcome_footer.sizeHint().height())
        composer = window._bottom_input_container
        tabs = card._welcome_tab_host
        toolbar = window._bottom_toolbar_strip

        def check_position():
            assert tabs.mapTo(window, QPoint()).y() > composer.geometry().bottom()
            assert toolbar.x() == composer.x() + window._input_card_wrapper.x()
            assert toolbar.width() == window._input_card_wrapper.width()
            assert toolbar.geometry().bottom() == composer.geometry().bottom() - 4
            assert toolbar.geometry().contains(window.input_area.send_btn.geometry().center())

        def click_tab(mode):
            qtbot.mouseClick(card._welcome_tab_buttons[card._welcome_tab_ids.index(mode)], Qt.LeftButton)

        # 左侧卡片退场时对话区宽度仍在变化，以完成后的首页为往返基准。
        left_motion = ui_app["tm"]._left_card_anim
        if left_motion is not None:
            qtbot.waitUntil(lambda: left_motion.state() == left_motion.Stopped)
        check_position()
        home = composer.geometry()
        assert abs(home.center().x() - window.rect().center().x()) <= 1
        assert home.width() <= 702
        assert not card.viewer.findChildren(QToolButton)
        home_gap = card.viewer.height() - card.viewer._title.geometry().bottom() - 1
        assert home_gap >= 24
        click_tab("home-test")
        qtbot.waitUntil(lambda: getattr(card.viewer, "_is_js_ready", False))
        qtbot.waitUntil(lambda: window._welcome_footer._outgoing is None)
        check_position()
        assert composer.y() > home.y() and composer.width() >= home.width()
        # 短插件正文贴近输入区，不再把剩余空间均分到页面上下。
        gaps = []
        card.viewer.runJavaScript(
            "document.body.clientHeight - document.getElementById('welcome-plugin-root').getBoundingClientRect().bottom",
            gaps.append,
        )
        qtbot.waitUntil(lambda: bool(gaps))
        assert 0 <= gaps[0] <= 3
        assert card.viewer.height() == card.height()
        assert window.input_area.toPlainText() == "已有草稿"
        ui_capture(ui_app["tm"], "plugin")
        click_tab("sessions")
        qtbot.waitUntil(lambda: isinstance(card.viewer, _EmptyWelcomeViewer) and card.viewer.isVisible())
        qtbot.waitUntil(lambda: composer.size() == home.size() and composer.y() == home.y())
        assert abs(composer.geometry().center().x() - window.rect().center().x()) <= 1
        check_position()
        assert window.input_area.toPlainText() == "已有草稿"
        assert window._attachments == [attachment]
        assert card.viewer.height() - card.viewer._title.geometry().bottom() - 1 == home_gap
    finally:
        registry.unload_plugin(owner)
        window._clear_attachments()
        window.input_area.setPlainText(draft)


@pytest.mark.ui
def test_welcome_motion_interruption_and_first_send(ui_app, qtbot, monkeypatch):
    """反向点击、减少动效与首次发送共用真实输入框，截断引擎调度。"""
    from plugins.qt_frontend.utils.design_tokens import Animations

    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    owner = "test-welcome-motion"
    registry.register_welcome_tab(owner, "motion-demo", "示例", lambda ctx: "<p>内容</p>")
    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    monkeypatch.setattr(window, "_first_run_enabled", False)
    monkeypatch.setattr(window, "_get_session_model_config", lambda sid: {"模型名称": "ui-test-model"})
    monkeypatch.setattr(window, "_schedule_session_send", lambda *args: None)
    try:
        window._create_new_session()
        window._show_initial_welcome()
        card = window._get_or_create_welcome_card()
        footer = window._welcome_footer
        composer = window._bottom_input_container
        qtbot.waitUntil(lambda: card.viewer is not None and footer.isVisible())
        qtbot.waitUntil(lambda: footer.height() == footer.sizeHint().height())
        home = composer.geometry()
        assert composer.layout().contentsMargins().bottom() == 4
        assert not window.chat_scroll_area.viewport().graphicsEffect().isEnabled()
        assert not window._chat_viewport._solid_fade.isVisible()
        card.set_welcome_mode("motion-demo")
        assert footer._outgoing is not None
        footer._motion.pause()
        footer._motion.setCurrentTime(footer._motion.duration() // 2)
        # 不等下一次事件循环，单帧内应同步完成横向展开和纵向位移。
        midway = composer.geometry()
        assert midway.y() > home.y()
        assert abs(midway.width() - (home.width() + footer.width()) / 2) <= 1
        card.set_welcome_mode("sessions")
        assert composer.geometry() == midway
        qtbot.waitUntil(lambda: footer._outgoing is None and composer.geometry() == home)
        assert card.layout().isEnabled() and card._viewer_container.graphicsEffect() is None

        monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
        card.set_welcome_mode("motion-demo")
        assert footer._outgoing is None
        qtbot.waitUntil(lambda: composer.y() > midway.y())
        card.set_welcome_mode("sessions")
        qtbot.waitUntil(lambda: composer.geometry() == home)
        assert footer._outgoing is None
        monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
        window._on_send_clicked("测试首条消息")
        assert footer._outgoing is not None
        qtbot.waitUntil(lambda: footer.isHidden() and composer.geometry().bottom() == window.height() - 2)
        assert composer.layout().contentsMargins().bottom() == 10
        assert window._bottom_toolbar_strip.geometry().bottom() == composer.geometry().bottom() - 10
        assert footer._outgoing is None
    finally:
        registry.unload_plugin(owner)
        if window._is_streaming:
            window._is_streaming = False
            window._toggle_send_stop(False)
        window._create_new_session()


@pytest.mark.ui
def test_home_position_before_plugins_load(ui_app, qtbot, monkeypatch):
    """欢迎卡延迟加载时，输入区在卡片出现前后保持相同位置。"""
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    monkeypatch.setattr(window, "_first_run_enabled", False)
    monkeypatch.setattr(window, "_welcome_build_hold", True)
    window._hide_welcome_cards()
    window._create_new_session()
    window._show_initial_welcome()
    footer = window._welcome_footer
    composer = window._bottom_input_container
    qtbot.waitUntil(lambda: footer.isVisible() and footer.height() == footer.sizeHint().height())
    assert footer._card is None and window._welcome_hold_pending
    before = composer.geometry()
    assert before.width() <= 702 and before.bottom() < window.height() - 70
    assert window.new_session_btn is None
    from plugins.qt_frontend.widgets.welcome_fox import WelcomeFox

    positions = []
    paint = WelcomeFox.paintEvent

    def track_first_paint(fox, event):
        viewer = fox.parentWidget()
        if viewer.window() is window.window():
            positions.append((fox.geometry().center().x(), viewer.width() // 2, fox.y()))
        paint(fox, event)

    monkeypatch.setattr(WelcomeFox, "paintEvent", track_first_paint)
    window._release_welcome_build_hold()
    qtbot.waitUntil(lambda: footer._card is not None and footer._card.isVisible())
    qtbot.waitUntil(lambda: footer.height() == footer.sizeHint().height())
    assert composer.geometry() == before
    qtbot.waitUntil(lambda: bool(positions))
    center, expected, y = positions[0]
    assert abs(center - expected) <= 1 and y > 0


@pytest.mark.ui
def test_home_completions_and_plugin_share_anchor(ui_app, qtbot, monkeypatch, tmp_path):
    """补全和插件在同一窗口中互斥，输入框不移位，卸载后不残留快捷键。"""
    from PyQt5.QtCore import pyqtSignal
    from PyQt5.QtWidgets import QPlainTextEdit

    from plugins.qt_frontend.utils.design_tokens import Animations

    class Panel(QPlainTextEdit):
        closed = pyqtSignal()

        def set_context_provider(self, provider):
            self.context = provider

    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    owner, key = "test-composer", "test-composer:preview"
    monkeypatch.setattr(window, "_first_run_enabled", False)
    monkeypatch.setattr(Animations, "motion_enabled", lambda: False)
    monkeypatch.setattr(window, "_get_current_workdir", lambda: str(tmp_path))
    for i in range(10):
        (tmp_path / f"dir{i}").mkdir()
    registry.register_floating_card(owner, key, Panel, container="completion", metadata={"hide_sidebar": True})
    area = window.input_area
    popup = window._completion_container
    composer = window._bottom_input_container
    try:
        window._create_new_session()
        window._show_initial_welcome()
        footer = window._welcome_footer
        qtbot.waitUntil(lambda: footer.showing_home and footer.height() == footer.sizeHint().height())
        home = composer.geometry()
        area.setFocus()
        QTest.keyClicks(area, "/")
        qtbot.waitUntil(lambda: popup.isVisible() and window._command_card.isVisible())
        assert popup.width() == window._input_card_wrapper.width()
        assert popup.x() == window._input_card_wrapper.mapTo(window, QPoint()).x()
        assert popup.geometry().bottom() < home.top() and popup.y() >= 0
        assert composer.geometry() == home
        tip = window._command_card._desc_tooltip_label
        assert tip is None or not tip.isVisible()

        registry.reveal_floating_card(key, window)
        panel = registry.get_floating_card_widget(key, window)
        assert panel.context()["main_widget"] is window
        assert panel.isVisible() and not window._command_card.isVisible()
        assert composer.isVisible() and composer.geometry() == home
        registry.reveal_floating_card(key, window)
        assert panel.isVisible()
        panel.setFocus()
        QTest.keyClick(panel, Qt.Key_Escape)
        qtbot.waitUntil(popup.isHidden)
        # 离屏窗口可能不活动，检查窗口内部记录的焦点目标。
        assert area.window().focusWidget() is area

        area.clear()
        QTest.keyClicks(area, "@")
        files = window._file_mention_card
        qtbot.waitUntil(lambda: any(i.get("name") == "dir0" for i in files._filtered_items))
        qtbot.waitUntil(lambda: bool(files._item_widgets) and files.isVisible())
        assert all(i["type"] != "section_title" for i in files._filtered_items)
        assert files.height() == min(8, (home.y() - 24 - 14) // 36) * 36 + 14
        assert composer.geometry() == home and popup.geometry().bottom() < home.top()
        idx = next(i for i, item in enumerate(files._filtered_items) if item.get("name") == "dir0")
        files._commit_selection(idx)
        row = files._item_widgets[idx]
        assert row._path_label.width() > 0 and "Tab" in row._hint_label.text()
        QTest.mouseClick(row, Qt.LeftButton, pos=row._hint_label.geometry().center())
        qtbot.waitUntil(lambda: files._browse_rel == "dir0")
        assert files._breadcrumb_bar.isVisible()
        registry.toggle_floating_card(key, window)
        assert panel.isVisible() and not files.isVisible()
        registry.unload_plugin(owner)
        qtbot.waitUntil(lambda: popup.isHidden())
        assert key not in popup._cards and popup._plugin_id is None
        assert footer._card._viewer_container.graphicsEffect() is None
        assert composer.geometry() == home
    finally:
        registry.unload_plugin(owner)
        area.clear()


@pytest.mark.ui
def test_first_send_goes_straight_to_provider_setup(ui_app, qtbot, monkeypatch, ui_capture):
    """未配置供应商时，不必经过空的模型列表。返回对话后仍由用户决定是否发送。"""
    window, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    monkeypatch.setattr(window, "_first_run_enabled", False)
    monkeypatch.setattr(window, "_get_session_model_config", lambda *_: None)
    window._create_new_session()
    window._show_initial_welcome()
    editor = window.input_area
    editor.setPlainText("请总结这份文件")
    attachment = str(Path(__file__).resolve())
    window._on_files_dropped([attachment])
    draft = editor.toPlainText()
    try:
        assert editor.inline_file_paths() == [attachment] and window._attach_container.isHidden()
        QTest.mouseClick(editor.send_btn, Qt.LeftButton)
        warning = window._missing_model_warning
        action = next(b for b in warning.findChildren(QPushButton) if b.text() == "添加供应商")
        ui_capture(tm, "setup-action")
        QTest.mouseClick(action, Qt.LeftButton)
        qtbot.waitUntil(lambda: tm._settings_fullwindow_active)
        card = tm._settings_fullwindow_card
        assert card._current_tab == "provider" and card._provider_view_request == "wall"
        assert not window._model_selector_visible()
        section = card.providerWebSection
        qtbot.waitUntil(lambda: section._content_height > 0 and not section._waiting_for_content, timeout=10000)
        ui_capture(tm, "setup-wall", delay=800)
        card._nav_back_btn.click()
        qtbot.waitUntil(tm._settings_fullwindow_host.isHidden)
        assert editor.toPlainText() == draft and "请总结这份文件" in draft and window._attachments == [attachment]
        assert editor.send_btn._send_enabled and not editor.send_btn.is_stop_mode()
    finally:
        window._clear_input_area()
        window._clear_attachments()
