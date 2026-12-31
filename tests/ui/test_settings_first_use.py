"""按需加载设置资源后，首开、重开与选模交互均须正常。"""

import pytest

pytestmark = pytest.mark.ui


def test_settings_pages_and_model_selector_on_first_use(ui_app, qtbot):
    from plugins.qt_frontend.widgets.cards.settings.llm_settings_card import LLMSettingsCard
    from plugins.qt_frontend.widgets.cards.settings.model_selector_card import ModelSelectorCardContent

    picker = ModelSelectorCardContent()
    qtbot.addWidget(picker)
    picker.resize(420, 360)
    picker.set_providers_data([("示例", ["model-a", "model-b"], True)], "示例", "model-a")
    picker.show()
    qtbot.waitUntil(lambda: picker._ready and picker._web_height > 0, timeout=10000)
    picker.refresh_style()
    with qtbot.waitSignal(picker.modelSelected) as signal:
        picker._bridge.choose(picker._revision, 1)
    assert signal.args == ["示例", "model-b"]
    picker.hide()

    card = LLMSettingsCard()
    qtbot.addWidget(card)
    card.resize(1050, 690)
    card.show()
    assert card.secretModeCard is not None
    card._set_active_page("context")
    context = card._context_pipeline_page
    qtbot.waitUntil(lambda: context.isVisible() and not context._view._image.isNull(), timeout=10000)
    card._ensure_plugins_page()
    plugins = card.pluginSettingsPage
    card._set_active_page("personal")
    card._set_active_page("context")
    card._ensure_plugins_page()
    assert context is card._context_pipeline_page
    assert plugins is not None and plugins is card.pluginSettingsPage


def test_first_hover_prepares_hidden_settings_and_model_popup(ui_app, qtbot):
    from PyQt5.QtCore import QEvent

    from plugins.qt_frontend.widgets.cards.global_card_controller import get_global_card_controller

    tm, win, app = ui_app["tm"], ui_app["chat_window"], ui_app["app"]
    qtbot.waitUntil(lambda: not win._initialization_in_progress, timeout=30000)
    gear = tm._tab_panel._personal_account_row._settings_btn
    controller = get_global_card_controller()
    # ui_app 在整组测试中共享。先前的草稿测试可能已经用过选模和供应商设置。
    old_settings = controller._settings_popup
    old_picker = win._model_selector_card
    if old_picker is not None:
        assert old_picker.isHidden()
        old_picker.content._release()
    for button in (gear, win.current_model_btn):
        app.sendEvent(button, QEvent(QEvent.Enter))
        app.sendEvent(button, QEvent(QEvent.Leave))
    qtbot.wait(120)
    assert win._model_selector_card is old_picker and controller._settings_popup is old_settings
    if old_picker is not None:
        assert old_picker.content._view is None
    app.sendEvent(gear, QEvent(QEvent.Enter))
    qtbot.waitUntil(lambda: controller._settings_popup is not None, timeout=2000)
    card = controller._settings_popup
    assert card.isHidden() and not tm._settings_fullwindow_active
    if old_settings is None:
        assert card.providerWebSection._view is None
    else:
        assert card is old_settings
    app.sendEvent(gear, QEvent(QEvent.Leave))
    app.sendEvent(win.current_model_btn, QEvent(QEvent.Enter))
    qtbot.waitUntil(lambda: win._model_selector_card is not None, timeout=2000)
    popup = win._model_selector_card
    qtbot.waitUntil(lambda: popup.content._ready, timeout=10000)
    if old_picker is not None:
        assert popup is old_picker
    assert popup.isHidden() and popup.content._sent == -1
    view = popup.content._view

    def rendered():
        current = popup.content._view
        return (
            popup._reveal_progress == 1
            and popup.content._web_height > 0
            and current is not None
            and not current._image.isNull()
        )

    win.current_model_btn.click()
    # 慢启动保护允许先展开框架；只有真实页面高度和帧到达才算可用。
    qtbot.waitUntil(rendered, timeout=10000)
    assert popup.content._view is view
    popup.dismiss()
    qtbot.waitUntil(popup.isHidden)

    # 绕过悬停的直接触发。网页已回收，下一拍才构造列表，立刻关闭时取消请求。
    popup.content._release()
    app.sendEvent(win.current_model_btn, QEvent(QEvent.Enter))
    app.sendEvent(win.current_model_btn, QEvent(QEvent.Leave))
    qtbot.wait(80)
    assert popup.content._view is None
    requests = []
    popup.content.providersRequested.connect(lambda: requests.append(1))
    win.current_model_btn.click()
    assert popup.content._catalog_timer.isActive()
    popup.dismiss()
    qtbot.waitUntil(popup.isHidden)
    assert not popup.content._catalog_timer.isActive() and not requests
    win.current_model_btn.click()
    qtbot.waitUntil(rendered, timeout=10000)
    assert requests == [1]
    popup.dismiss()
    qtbot.waitUntil(popup.isHidden)


@pytest.fixture
def restore_workbench_layout(ui_app):
    tm = ui_app["tm"]
    old_size, was_docked = tm.size(), tm.is_workbench_visible()
    try:
        yield
    finally:
        # 先还原可用宽度，避免在测试用的窄窗里重新停靠工作台，误折叠后续用例的历史侧栏。
        restore_sidebar = not was_docked and getattr(tm, "_sidebar_auto_collapsed_by_workbench", False)
        tm.resize(old_size)
        tm.set_workbench_visible(was_docked, animate=False, persist=False, auto=False)
        if restore_sidebar:
            assert not tm._tab_panel._collapsed, "关闭工作台后应恢复被自动收起的历史侧栏"


def test_settings_with_workbench_preview_dock_and_drag(ui_app, qtbot, restore_workbench_layout):
    from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
    from PyQt5.QtGui import QMouseEvent

    tm, app = ui_app["tm"], ui_app["app"]
    tm.resize(1400, 800)
    tm.set_workbench_visible(False, animate=False, persist=False, auto=False)
    tm._tab_panel._personal_account_row._settings_btn.click()
    host = tm._settings_fullwindow_host
    qtbot.waitUntil(lambda: host.isVisible() and host._progress == 1)
    card = tm._settings_fullwindow_card
    tm._wb_preview_enter()
    frame = tm._workbench_frame
    overlay = tm._wb_overlay
    qtbot.waitUntil(lambda: frame.isVisible() and overlay.width() == frame.width())
    assert host.width() == card.width() == tm.width()
    assert frame.isAncestorOf(overlay.childAt(overlay.width() - 80, 200))

    tm.toggle_workbench()
    qtbot.waitUntil(
        lambda: (
            tm.is_workbench_visible()
            and (tm._wb_anim is None or tm._wb_anim.state() == tm._wb_anim.Stopped)
            and tm._splitter_right_handle.isVisible()
            and host.width() == frame.mapTo(tm, QPoint()).x()
        )
    )
    handle = tm._splitter_right_handle
    origin = handle.rect().center()
    assert tm.childAt(handle.mapTo(tm, origin)) is handle
    initial = card.width()
    dest = handle.mapToGlobal(origin) - QPoint(60, 0)
    qtbot.mousePress(handle, Qt.LeftButton, pos=origin)
    try:
        move = QMouseEvent(
            QEvent.MouseMove,
            QPointF(handle.mapFromGlobal(dest)),
            QPointF(dest),
            Qt.NoButton,
            Qt.LeftButton,
            Qt.NoModifier,
        )
        app.sendEvent(handle, move)
        qtbot.waitUntil(lambda: card.width() < initial)
    finally:
        qtbot.mouseRelease(handle, Qt.LeftButton)
    assert card.width() == handle.mapTo(tm, QPoint()).x()
    card._nav_back_btn.click()
    qtbot.waitUntil(host.isHidden)
    assert tm.is_workbench_visible() and tm._content_area.isVisible()


@pytest.mark.parametrize("docked", [True, False])
def test_settings_reveal_paints_exposed_scroll_surfaces(ui_app, qtbot, monkeypatch, docked, restore_workbench_layout):
    """直接读取已合成的帧。控件 grab 会补画漏掉的内容，掩盖旧对话和阴影残留。"""
    from PyQt5.QtCore import QRect
    from PyQt5.QtGui import QImage
    from PyQt5.QtWidgets import QWidget

    from plugins.qt_frontend.utils.motion import Animations

    monkeypatch.setattr(Animations, "motion_enabled", lambda: True)
    tm, app = ui_app["tm"], ui_app["app"]
    qtbot.waitUntil(lambda: not ui_app["chat_window"]._initialization_in_progress, timeout=30000)
    tm.resize(1100, 800)
    tm.set_workbench_visible(docked, animate=False, persist=False, auto=False)
    host = tm._settings_fullwindow_host
    anim = host._reveal
    # 底层加一块容易识别的纯色，覆盖后的任一残留像素都能被检测到。
    marker = QWidget(tm)
    marker.setStyleSheet("background-color: #f00883")
    marker.setGeometry(tm.rect())
    marker.show()
    marker.raise_()

    def leaked_pixels(rect):
        image = tm.screen().grabWindow(tm.winId()).toImage().convertToFormat(QImage.Format_RGB32)
        scale = tm.devicePixelRatioF()
        sample = QRect(*(round(v * scale) for v in rect.getRect())).intersected(image.rect())
        assert not sample.isEmpty()
        crop = image.copy(sample)
        return crop.constBits().asstring(crop.byteCount()).count(bytes((131, 8, 240, 255)))

    def check_frame(fraction):
        anim.setCurrentTime(round(anim.duration() * fraction))
        app.processEvents()
        app.processEvents()
        rect = card.mask().boundingRect() if not card.mask().isEmpty() else card.rect()
        # 略过右上圆角及标题栏，检查导航、正文和前一帧阴影所在区域。
        assert leaked_pixels(rect.adjusted(0, 38, -30, 0)) == 0

    try:
        probe = QRect(80, 120, 80, 80)
        qtbot.waitUntil(lambda: leaked_pixels(probe) > 0)
        gear = tm._tab_panel._personal_account_row._settings_btn
        gear.click()
        qtbot.waitUntil(lambda: anim.state() == anim.Running)
        card = tm._settings_fullwindow_card
        anim.pause()
        for fraction in (0.32, 0.48, 0.75, 1.0):
            check_frame(fraction)
        card._nav_back_btn.click()
        anim.pause()
        check_frame(0.2)
        assert leaked_pixels(probe) > 0
        # 中途反向打开，再换到原生控件较多的页面，验证第二次开合。
        gear.click()
        anim.pause()
        check_frame(0.45)
        check_frame(1.0)
        card._set_active_page("appearance")
        app.processEvents()
        card._nav_back_btn.click()
        anim.setCurrentTime(anim.duration())
        qtbot.waitUntil(host.isHidden)
        gear.click()
        qtbot.waitUntil(lambda: anim.state() == anim.Running)
        anim.pause()
        assert card._current_tab == "appearance"
        check_frame(0.4)
        check_frame(1.0)
        card._set_active_page("personal")
        card._nav_back_btn.click()
        anim.setCurrentTime(anim.duration())
        qtbot.waitUntil(host.isHidden)
    finally:
        if host.isVisible():
            anim.setCurrentTime(anim.duration())
            if host.isVisible():
                tm._settings_fullwindow_card._on_close()
        marker.hide()
        marker.deleteLater()
