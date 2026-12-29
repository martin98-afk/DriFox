"""同一个输入框切换历史会话时，插件补全浮层应保留各自的编辑状态。"""

import pytest
from PyQt5 import sip
from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt, pyqtSignal
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtWidgets import QApplication, QPlainTextEdit, QWidget

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.cards.card_dock_handle import CardDockHandle
from tests.ui.test_history_first_paint import _make_messages, _reset_to_empty_session, _seed_history

pytestmark = pytest.mark.ui


class _Panel(QPlainTextEdit):
    closed = pyqtSignal()
    heightChanged = pyqtSignal()

    def show_card(self):
        # 插件首次打开从输入框取草稿，切回时调用它会覆盖未确认的编辑。
        self.setPlainText(self.context()["main_widget"].input_area.toPlainText())

    def hide_card(self):
        self.hide()
        self.closed.emit()

    def set_context_provider(self, provider):
        self.context = provider


def test_completion_follows_session_in_shared_window(ui_app, qtbot):
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    _reset_to_empty_session(window)
    a, b = (_seed_history(window, _make_messages(1, False), f"浮层-{name}") for name in "AB")
    registry = UIPluginRegistry.get_instance()
    owner, key = "test-session-panel", "test-session-panel:preview"
    registry.register_floating_card(owner, key, _Panel, container="completion", metadata={"hide_sidebar": True})

    def switch(sid):
        ui_app["tm"]._bind_session(sid)
        qtbot.waitUntil(lambda: window._displayed_session_id == sid and not window._loading_session, timeout=10000)

    try:
        switch(a)
        registry.reveal_floating_card(key, window)
        first = registry.get_floating_card_widget(key, window)
        qtbot.waitUntil(first.isVisible)
        first.setPlainText("A 的内容")

        switch(b)
        assert not first.isVisible()
        assert registry.get_floating_card_widget(key, window) is None
        registry.reveal_floating_card(key, window)
        second = registry.get_floating_card_widget(key, window)
        qtbot.waitUntil(second.isVisible)
        assert second is not first and not second.toPlainText()
        second.setPlainText("B 的内容")
        first.setPlainText("A 的后台结果")
        first.closed.emit()
        assert second.isVisible() and second.toPlainText() == "B 的内容"
        assert first.context()["session_id"] == a
        assert "main_widget" not in first.context()
        assert second.context()["session_id"] == b

        switch(a)
        assert registry.get_floating_card_widget(key, window) is first
        qtbot.waitUntil(first.isVisible)
        assert first.toPlainText() == "A 的后台结果" and not second.isVisible()
        assert first.receivers(first.heightChanged) == 1
        hidden = []
        window._card_manager.on_card_hidden(window._window_id, key, hidden.append)
        registry.toggle_floating_card(key, window)
        assert hidden == [key]
        switch(b)
        qtbot.waitUntil(second.isVisible)
        assert second.toPlainText() == "B 的内容"
        switch(a)
        assert first.isHidden() and second.isHidden()
        assert not window._card_manager.is_card_visible(key, window._window_id)
        registry.unload_plugin(owner)
        qtbot.waitUntil(lambda: sip.isdeleted(first) and sip.isdeleted(second))
        assert key not in window._completion_container._cards
    finally:
        registry.unload_plugin(owner)
        _reset_to_empty_session(window)


def test_completion_new_session_and_disposal(ui_app, qtbot):
    """新建空白会话也要隔离。销毁旧会话不能关闭前台同名面板。"""
    window = ui_app["chat_window"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    registry = UIPluginRegistry.get_instance()
    owner, key = "test-draft-panel", "test-draft-panel:preview"
    registry.register_floating_card(owner, key, _Panel, container="completion", metadata={"hide_sidebar": True})

    def show():
        registry.reveal_floating_card(key, window)
        widget = registry.get_floating_card_widget(key, window)
        qtbot.waitUntil(widget.isVisible)
        return widget

    try:
        window._create_new_session()
        a = window._current_session_id
        window.input_area.clear()
        first = show()
        first.setPlainText("第一个空白会话")
        window._create_new_session()
        b = window._current_session_id
        assert b != a and first.isHidden()
        assert window._completion_container._plugin_id is None
        second = show()
        assert second is not first and not second.toPlainText()
        registry.drop_scope_state(a)
        qtbot.waitUntil(lambda: sip.isdeleted(first))
        assert second.isVisible() and window._completion_container._plugin_id == key
        qtbot.keyClick(window.input_area, Qt.Key_Escape)
        assert second.isHidden() and window._completion_container._plugin_id is None
        assert show() is second
        registry.drop_scope_state(b)
        qtbot.waitUntil(lambda: sip.isdeleted(second))
        assert registry.get_floating_card_widget(key, window) is None
        assert window._completion_container._plugin_id is None
        assert key not in window._completion_container._cards
        assert not window._card_manager.is_card_visible(key, window._window_id)
    finally:
        registry.unload_plugin(owner)
        _reset_to_empty_session(window)


def _send_drag(grip, kind, pos):
    button = Qt.NoButton if kind == QEvent.MouseMove else Qt.LeftButton
    buttons = Qt.NoButton if kind == QEvent.MouseButtonRelease else Qt.LeftButton
    event = QMouseEvent(kind, QPointF(grip.mapFromGlobal(pos)), QPointF(pos), button, buttons, Qt.NoModifier)
    QApplication.sendEvent(grip, event)


def test_completion_drag_keeps_edits_and_session_owner(ui_app, qtbot):
    """拖到全局停靠区仍属于原会话，切换后不会被另一份同名草稿覆盖。"""
    window, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    owner, key = "test-dock-panel", "test-dock-panel:preview"
    registry = UIPluginRegistry.get_instance()
    registry.register_floating_card(owner, key, _Panel, container="completion", metadata={"hide_sidebar": True})
    a, b = (_seed_history(window, _make_messages(1, False), f"拖动-{name}") for name in "AB")

    def switch(sid):
        tm._bind_session(sid)
        qtbot.waitUntil(lambda: window._displayed_session_id == sid and not window._loading_session, timeout=10000)

    try:
        switch(a)
        registry.reveal_floating_card(key, window)
        first = registry.get_floating_card_widget(key, window)
        assert isinstance(first, _Panel)
        qtbot.waitUntil(first.isVisible)
        first.setPlainText("A 的编辑")
        grip = first.findChild(CardDockHandle)
        assert grip is not None
        qtbot.wait(300)
        viewport = first.viewport()
        assert viewport is not None
        local = QPointF(viewport.width() // 2, 8)
        move = QMouseEvent(
            QEvent.Type.MouseMove,
            local,
            Qt.MouseButton.NoButton,
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
        )
        QApplication.sendEvent(viewport, move)
        start = grip.mapToGlobal(grip.rect().center())
        assert tm.childAt(tm.mapFromGlobal(start)) is grip
        dest = tm.mapToGlobal(QPoint(45, tm.height() // 2))
        for kind, at in [
            (QEvent.Type.MouseButtonPress, start),
            (QEvent.Type.MouseMove, dest),
            (QEvent.Type.MouseButtonRelease, dest),
        ]:
            _send_drag(grip, kind, at)
        qtbot.waitUntil(lambda: tm._left_card_container.isAncestorOf(first) and first.isVisible())
        assert registry.get_floating_card_widget(key, window) is first
        assert window._completion_container._plugin_id is None
        assert first.toPlainText() == "A 的编辑"
        switch(b)
        assert first.isHidden() and registry.get_floating_card_widget(key, window) is None
        registry.reveal_floating_card(key, window)
        second = registry.get_floating_card_widget(key, window)
        assert isinstance(second, _Panel) and second is not first
        second.setPlainText("B 的编辑")
        first.closed.emit()
        assert second.isVisible() and first.context()["session_id"] == a
        switch(a)
        qtbot.waitUntil(first.isVisible)
        assert registry.get_floating_card_widget(key, window) is first
        assert first.toPlainText() == "A 的编辑" and second.isHidden()
        for direction in (Qt.Key.Key_Right, Qt.Key.Key_Down, Qt.Key.Key_Up, Qt.Key.Key_Home):
            qtbot.keyClick(grip, direction)
            qtbot.wait(300)
            registry.reveal_floating_card(key, window)
            assert first.isVisible() and first.toPlainText() == "A 的编辑"
        assert window._completion_container._plugin_id == key
        assert first.receivers(first.closed) == 1
        switch(b)
        qtbot.waitUntil(second.isVisible)
        assert second.toPlainText() == "B 的编辑"
        assert registry.move_floating_card(key, "right", window)
        assert tm.workbench_panel.isAncestorOf(second)
        registry.unload_plugin(owner)
        qtbot.waitUntil(lambda: sip.isdeleted(first) and sip.isdeleted(second))
    finally:
        registry.unload_plugin(owner)
        _reset_to_empty_session(window)
        tm.set_workbench_visible(False)
        qtbot.wait(350)  # 共享外壳需等工作台收起动画结束，再测首页输入框几何


def test_regular_plugin_drag_to_composer_and_back(ui_app, qtbot, ui_capture):
    """普通插件从工作台移到输入框上方，切回会话和再次换位都复用已打开的实例。"""
    from plugins.qt_frontend.widgets.cards.card_manager import GLOBAL_WINDOW_ID

    window, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    reg = UIPluginRegistry.get_instance()
    owner, key = "test-drag-editor", "test-drag-editor:panel"
    reg.register_floating_card(owner, key, _Panel, container="right", title="草稿编辑器")
    a, b = (_seed_history(window, _make_messages(1, False), f"普通插件-{name}") for name in "AB")

    def switch(sid):
        tm._bind_session(sid)
        qtbot.waitUntil(lambda: window._displayed_session_id == sid and not window._loading_session, timeout=10000)

    try:
        switch(a)
        reg.reveal_floating_card(key, window)
        widget = reg.get_floating_card_widget(key)
        qtbot.waitUntil(widget.isVisible)
        widget.setPlainText("保留这段尚未保存的编辑。")
        grip = widget.findChild(CardDockHandle)
        assert grip is not None
        qtbot.wait(350)
        _send_drag(grip, QEvent.MouseButtonPress, grip.mapToGlobal(grip.rect().center()))
        _send_drag(grip, QEvent.MouseMove, tm.mapToGlobal(tm.rect().center()))
        assert not grip._thumbnail.geometry().contains(
            grip._preview.mapToGlobal(grip._preview._areas["completion"].center())
        )
        ui_capture(tm, "plugin-drag-overview")
        target = tm.mapToGlobal(grip._preview._areas["completion"].center())
        _send_drag(grip, QEvent.MouseMove, target)
        assert grip._preview.target == "completion"
        ui_capture(tm, "plugin-drag-completion")
        _send_drag(grip, QEvent.MouseButtonRelease, target)
        qtbot.waitUntil(
            lambda: widget.isVisible() and widget.height() > 0 and window._completion_container.isAncestorOf(widget)
        )
        assert not tm.workbench_panel.has_card_tab(key)
        assert window._completion_container._plugin_id == key
        assert reg.get_floating_card_widget(key) is widget
        ui_capture(tm, "plugin-drag-landed")
        switch(b)
        qtbot.waitUntil(widget.isHidden)
        switch(a)
        qtbot.waitUntil(widget.isVisible)
        assert widget.toPlainText() == "保留这段尚未保存的编辑。"
        qtbot.keyClick(grip, Qt.Key_Down)
        qtbot.waitUntil(lambda: tm._bottom_card_container.isAncestorOf(widget) and widget.isVisible())
        assert window._completion_container._plugin_id is None
        assert window._card_manager.is_card_visible(key, GLOBAL_WINDOW_ID)
        assert reg.get_floating_card_widget(key) is widget
        assert widget.toPlainText() == "保留这段尚未保存的编辑。"
        assert widget.receivers(widget.closed) == widget.receivers(widget.heightChanged) == 1
        assert reg.move_floating_card(key, "completion", window)
        widget.closed.emit()
        assert not window._card_manager.is_card_visible(key, window._window_id)
        assert window._completion_container._plugin_id is None
    finally:
        reg.unload_plugin(owner)
        _reset_to_empty_session(window)
        tm.set_workbench_visible(False)
        qtbot.wait(350)


def test_unopened_session_entry_can_dock_directly_and_return(ui_app, qtbot):
    window, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    window._create_new_session()
    reg = UIPluginRegistry.get_instance()
    owner, key = "test-session-entry", "test-session-entry:panel"
    reg.register_floating_card(owner, key, _Panel, container="completion", title="草稿")

    def drop(side):
        assert reg.begin_entry_drag(tm, "card", key, tm.mapToGlobal(QPoint(50, 180)))
        preview = tm._plugin_entry_drag._preview
        if side not in preview._areas:
            _send_drag(tm, QEvent.Type.MouseButtonRelease, tm.mapToGlobal(QPoint(-10, -10)))
            pytest.fail(f"缺少 {side} 落点")
        _send_drag(tm, QEvent.Type.MouseButtonRelease, tm.mapToGlobal(preview._areas[side].center()))
        qtbot.wait(300)

    try:
        window.input_area.setPlainText("从输入框读取")
        assert reg.get_floating_card_widget(key, window) is None
        drop("right")
        card = reg.get_floating_card_widget(key, window)
        assert isinstance(card, _Panel) and tm.workbench_panel.isAncestorOf(card) and card.isVisible()
        assert card.toPlainText() == "从输入框读取"
        card.setPlainText("保留我的改动")
        drop("left")
        assert tm._left_card_container.isAncestorOf(card) and card.isVisible()
        drop("completion")
        assert window._completion_container.isAncestorOf(card) and card.isVisible()
        assert reg.get_floating_card_widget(key, window) is card
        assert card.toPlainText() == "保留我的改动"
    finally:
        reg.unload_plugin(owner)
        window.input_area.clear()  # 同一项目的空白会话会沿用本例写入的草稿。
        _reset_to_empty_session(window)


def test_local_web_panel_lays_out_at_final_height_after_docking(ui_app, qtbot):
    """窗口尺寸恢复后，百分比高度的 HTML 和底栏不能留在收起动画的 1px。"""
    from plugins.qt_frontend.widgets.plugin_webview import WebView

    window, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    window._create_new_session()
    reg = UIPluginRegistry.get_instance()
    owner, key = "test-web-dock", "test-web-dock:panel"
    reg.register_floating_card(owner, key, WebView, container="completion", title="网页草稿")
    try:
        assert reg.move_and_reveal_card(key, "right", window)
        card = reg.get_floating_card_widget(key, window)
        assert isinstance(card, WebView)
        with qtbot.waitSignal(card.loadFinished, timeout=10000):
            card.setHtml(
                "<!doctype html><style>html,body{height:100%;width:100%;margin:0;overflow:hidden}"
                "main{position:absolute;inset:0}footer{position:absolute;bottom:0}</style>"
                "<main><section><input></section><footer>保存</footer></main>"
                "<script>addEventListener('resize',()=>{document.querySelector('section').style.height="
                "Math.max(120, innerHeight - 80) + 'px'})</script>"
            )
        card.page().runJavaScript("document.querySelector('input').value = '未保存'")
        for target in ("bottom", "completion", "bottom", "completion"):
            assert reg.move_and_reveal_card(key, target, window)
            qtbot.wait(500)
            result = []
            card.page().runJavaScript(
                "[innerHeight,document.querySelector('footer').getBoundingClientRect().bottom,"
                "document.querySelector('input').value,document.documentElement.getAttribute('style')]",
                result.append,
            )
            qtbot.waitUntil(lambda: bool(result))
            height, bottom, draft, style = result[0]
            assert height > 80 and abs(height - bottom) < 2, (target, result[0])
            assert draft == "未保存" and style is None
    finally:
        reg.unload_plugin(owner)
        _reset_to_empty_session(window)


def test_entry_to_composer_without_size_hint(ui_app, qtbot):
    """首页从插件入口直接拖入没有自然高度的页面，放下前不创建，放下后抓手仍可用。"""
    window, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    window._create_new_session()
    reg = UIPluginRegistry.get_instance()
    owner, key = "test-drag-entry", "test-drag-entry:panel"
    reg.register_floating_card(owner, key, QWidget, container="left", title="工具面板")
    try:
        qtbot.wait(300)
        assert reg.begin_entry_drag(tm, "card", key, tm.mapToGlobal(QPoint(50, 180)))
        preview = tm._plugin_entry_drag._preview
        assert reg.get_floating_card_widget(key) is None
        pos = preview._areas["completion"].center()
        _send_drag(tm, QEvent.MouseButtonRelease, tm.mapToGlobal(pos))
        qtbot.waitUntil(lambda: reg.get_floating_card_widget(key) is not None)
        widget = reg.get_floating_card_widget(key)
        qtbot.wait(350)
        assert window._completion_container.isAncestorOf(widget)
        assert widget.isVisible() and widget.height() >= 80
        grip = widget.findChild(CardDockHandle)
        assert grip is not None and grip.isVisible()
        qtbot.keyClick(grip, Qt.Key_Left)
        qtbot.waitUntil(lambda: tm._left_card_container.isAncestorOf(widget) and widget.isVisible())
        assert reg.get_floating_card_widget(key) is widget
        assert reg.move_floating_card(key, "completion", window)
        qtbot.waitUntil(lambda: window._completion_container.isAncestorOf(widget) and widget.isVisible())
        qtbot.keyClick(grip, Qt.Key_Delete)
        qtbot.waitUntil(lambda: sip.isdeleted(widget))
        assert window._completion_container._plugin_id is None
    finally:
        reg.unload_plugin(owner)
        _reset_to_empty_session(window)


def test_window_can_return_from_composer_without_closing(ui_app, qtbot, ui_capture):

    window, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    reg = UIPluginRegistry.get_instance()
    owner, key = "test-drag-window", "draft-window"
    reg.register_window(owner, key, QPlainTextEdit, title="草稿编辑器")

    try:
        shell = reg.open_window(key)
        editor = shell._content
        editor.setPlainText("会议记录\n\n确认方案后整理本轮修改，保留原始草稿。")
        grip = editor.findChild(CardDockHandle)
        for target in ("completion", "window"):
            qtbot.waitUntil(grip.isVisible)
            _send_drag(grip, QEvent.MouseButtonPress, grip.mapToGlobal(grip.rect().center()))
            _send_drag(grip, QEvent.MouseMove, tm.mapToGlobal(tm.rect().center()))
            if target == "window":
                _send_drag(grip, QEvent.MouseMove, tm.mapToGlobal(grip._preview._areas["left"].center()))
                assert grip._preview.target == "left"
                assert grip._preview._areas["left"].contains(
                    grip._preview.mapFromGlobal(grip._thumbnail.geometry().center())
                )
                ui_capture(tm, "plugin-drag-sidebar")
            point = tm.mapToGlobal(grip._preview._areas[target].center())
            _send_drag(grip, QEvent.MouseMove, point)
            assert grip._preview.target == target
            if target == "window":
                local = grip._preview.mapFromGlobal(grip._thumbnail.pos())
                assert grip._preview._areas["window"].bottom() < local.y() < 80
                ui_capture(tm, "plugin-drag-window")
            _send_drag(grip, QEvent.MouseButtonRelease, point)
            if target == "completion":
                qtbot.waitUntil(lambda: window._completion_container.isAncestorOf(editor) and editor.isVisible())
                qtbot.wait(300)
                assert shell.isHidden()
        qtbot.waitUntil(lambda: shell.isVisible() and editor.window() is shell)
        assert editor.toPlainText().startswith("会议记录")
        assert window._completion_container._plugin_id is None
    finally:
        reg.unload_plugin(owner)


def test_completion_session_bound_docked_then_trash(ui_app, qtbot):
    from tests.widgets.test_floating_card_reopen_repro import _assert_deleted, _drag_grip_to, _hover, _trash_point

    window, tm = ui_app["chat_window"], ui_app["tm"]
    qtbot.waitUntil(lambda: not window._initialization_in_progress, timeout=30000)
    window._create_new_session()
    reg = UIPluginRegistry.get_instance()
    owner, key = "test-draft-trash", "test-draft-trash:panel"
    reg.register_floating_card(owner, key, _Panel, container="completion", title="草稿")
    try:
        window.input_area.setPlainText("原始输入")
        reg.toggle_floating_card(key, window)
        draft = reg.get_floating_card_widget(key, window)
        draft.setPlainText("待清除的草稿")
        assert reg.move_and_reveal_card(key, "left", window)
        qtbot.waitUntil(lambda: draft.isVisible() and draft.width() > 80)
        assert draft.toPlainText() == "待清除的草稿"
        _hover(draft, 14)
        grip = draft.findChild(CardDockHandle)
        qtbot.waitUntil(grip.isVisible)
        assert _drag_grip_to(grip, tm, _trash_point(tm)) == "destroy"
        _assert_deleted(qtbot, draft)
        assert reg.get_floating_card_widget(key, window) is None
        reg.toggle_floating_card(key, window)
        fresh = reg.get_floating_card_widget(key, window)
        assert fresh is not draft and fresh.toPlainText() == "原始输入"
    finally:
        reg.unload_plugin(owner)
        window.input_area.clear()  # 同一项目的空白会话会沿用本例写入的草稿。
        _reset_to_empty_session(window)
