"""只使用 Qt 离屏实例。热更新不重建窗口，不重跑构造器，不改动用户输入。"""

import ast
import sys
from contextlib import ExitStack

import pytest
from drifox_zero.loaders.live_source import Change, ReloadTransaction
from PyQt5 import sip
from PyQt5.QtCore import QCoreApplication, QEvent
from PyQt5.QtGui import QPixmap
from PyQt5.QtWidgets import QHBoxLayout, QLabel, QLineEdit, QPushButton, QWidget

from plugins.qt_frontend import live_ui
from plugins.qt_frontend.widgets.live_row import mount_row


def _change(owner, name, before="pass", after="pass"):
    def parse(body):
        return ast.parse(f"def {name}(self):\n" + "\n".join(f"    {s}" for s in body.splitlines())).body[0]

    return Change(sys.modules[__name__], owner, name, parse(before), parse(after))


def test_reload_releases_only_hidden_mouse_grab_in_its_own_window(qtbot, qapp):
    from PyQt5.QtWidgets import QDialog

    window = QWidget()
    window.get_current_window = lambda: None
    other = QWidget()
    child = QWidget(window)
    foreign = QWidget(other)
    for root in (window, other):
        qtbot.addWidget(root)
        root.show()

    def check():
        live_ui.schedule_input_check(window, "qt_frontend")
        qtbot.waitUntil(lambda: not window._reload_input_pending)

    try:
        # 正在拖动、暂时换父后重新显示的控件都保留鼠标。
        child.grabMouse()
        check()
        assert QWidget.mouseGrabber() is child
        child.hide()
        live_ui.schedule_input_check(window, "qt_frontend")
        child.show()
        check()
        assert QWidget.mouseGrabber() is child
        child.hide()
        check()
        assert QWidget.mouseGrabber() is None

        foreign.grabMouse()
        foreign.hide()
        check()
        assert QWidget.mouseGrabber() is foreign
        foreign.releaseMouse()

        dialog = QDialog(window)
        dialog.open()
        check()
        assert qapp.activeModalWidget() is dialog
        dialog.reject()
    finally:
        if grab := QWidget.mouseGrabber():
            grab.releaseMouse()


def test_reload_recovers_only_after_two_different_content_targets_miss_clicks(qtbot, qapp):
    from PyQt5.QtCore import QObject, Qt
    from PyQt5.QtTest import QTest

    window = QWidget()
    qtbot.addWidget(window)
    window.resize(560, 320)
    window.get_current_window = lambda: None
    shell = window._shell_content = QWidget(window)
    shell.setGeometry(0, 40, 560, 280)
    toggle = QPushButton("侧栏开关", window)
    sidebar = QPushButton("会话", shell)
    sidebar.move(10, 80)
    editor = QLineEdit("保留草稿", shell)
    editor.move(210, 210)
    window.show()
    qtbot.waitUntil(editor.isVisible)
    editor.setFocus()
    editor.setSelection(1, 2)
    clicks = []
    toggle.clicked.connect(lambda: clicks.append("toggle"))
    sidebar.clicked.connect(lambda: clicks.append("sidebar"))

    class BlockContent(QObject):
        blocked = True
        hides = 0

        def eventFilter(self, obj, event):
            if obj is shell and event.type() == QEvent.Hide:
                self.hides += 1
                self.blocked = False
            return self.blocked and obj in (sidebar, editor) and event.type() == QEvent.MouseButtonPress

    def click(widget):
        point = widget.mapTo(window, widget.rect().center())
        assert window.childAt(point) is widget
        QTest.mouseClick(window.windowHandle(), Qt.LeftButton, pos=point)
        qapp.processEvents()

    blocker = BlockContent(window)
    qapp.installEventFilter(blocker)
    try:
        live_ui.schedule_input_check(window, "qt_frontend")
        qtbot.waitUntil(lambda: not window._reload_input_pending)
        click(toggle)
        click(sidebar)
        click(sidebar)
        assert clicks == ["toggle"] and blocker.hides == 0
        # 重新加载和切出窗口均清掉上轮记录，不能把两次独立的异常合并。
        live_ui.schedule_input_check(window, "qt_frontend")
        qtbot.waitUntil(lambda: not window._reload_input_pending)
        click(editor)
        assert blocker.hides == 0
        qapp.sendEvent(window.windowHandle(), QEvent(QEvent.WindowDeactivate))
        click(sidebar)
        assert blocker.hides == 0
        # 中间有成功的内容点击，之前的失配不能再累计。
        blocker.blocked = False
        click(editor)
        blocker.blocked = True
        click(sidebar)
        assert blocker.hides == 0
        editor.setSelection(1, 2)
        click(editor)
        assert blocker.hides == 1 and window.isVisible() and shell.isVisible()
        assert editor.text() == "保留草稿" and editor.selectedText() == "留草"
        assert clicks == ["toggle"]  # 不重放丢失的点击
        click(sidebar)
        click(editor)
        assert clicks == ["toggle", "sidebar"] and editor.hasFocus()
        blocker.blocked = True
        click(sidebar)
        click(editor)
        assert blocker.hides == 1
    finally:
        qapp.removeEventFilter(blocker)


def test_cached_button_repaints_on_code_change_and_restores_after_rollback(qtbot, monkeypatch):
    from PyQt5.QtGui import QColor

    from plugins.qt_frontend.widgets.stop_button import SendStopButton

    button = SendStopButton()
    qtbot.addWidget(button)
    button.set_send_enabled(True)
    button.show()

    def sample():
        frame = button.grab().toImage()
        return frame.pixelColor(frame.width() // 4, frame.height() // 2).name()

    initial = sample()
    change = _change(SendStopButton, "_get_bg_colors")
    for color, commit in (("#f26c34", False), ("#6a45de", True)):
        with ReloadTransaction() as undo:
            monkeypatch.setattr(SendStopButton, "_get_bg_colors", lambda self, c=color: (QColor(c), QColor(c)))
            live_ui.refresh([change], undo)
            assert sample() == color
            if commit:
                undo.commit()
        assert sample() == (color if commit else initial)


def test_refresh_does_not_evaluate_calls_or_write_user_text(qtbot):
    class Window(QWidget):
        pass

    host = Window()
    qtbot.addWidget(host)
    host.input = QLineEdit(host)
    host.input.insert("未提交")
    host.label = QLabel("实时消息", host)
    host.icon = QLabel(host)
    host.icon.setPixmap(QPixmap(9, 9))
    calls = []
    host.call = lambda: calls.append("called")
    after = """
self.input.setText("重新初始化")
self.input.setToolTip(f"{self.call()}")
self.label.setText("新名称")
self.icon.setText("标题")
self.input.setPlaceholderText("更新提示")
"""
    with ExitStack() as undo:
        live_ui.refresh((_change(Window, "__init__", 'self.label.setText("初始名称")', after),), undo)
        assert host.input.placeholderText() == "更新提示"
        assert not calls and host.input.text() == "未提交" and host.input.isUndoAvailable()
        assert host.label.text() == "实时消息"
        assert host.icon.pixmap() is not None
    assert host.input.placeholderText() == ""
    host.input.undo()
    assert host.input.text() == ""


def test_live_elided_label_uses_full_text_without_resetting_highlights(qtbot):
    from plugins.qt_frontend.widgets.elided_label import _ElidedLabel

    class Panel(QWidget):
        pass

    panel = Panel()
    qtbot.addWidget(panel)
    initial = "宽度有限时侧栏只显示这一长串文字中的几个字"
    panel.label = _ElidedLabel(initial, panel)
    panel.label.setFixedWidth(60)
    panel.setToolTip("原提示")
    panel.show()
    qtbot.waitUntil(lambda: panel.label.text() != initial)
    before = f'self.label = _ElidedLabel("{initial}", self)\ninstall_hover_tooltip(self, "原提示")'
    after = 'self.label = _ElidedLabel("新名字", self)\ninstall_hover_tooltip(self, "新提示")'
    change = _change(Panel, "_setup_ui", before, after)
    with ExitStack() as undo:
        live_ui.refresh((change,), undo)
        assert panel.label._full_text == "新名字" and panel.toolTip() == "新提示"
    assert panel.label._full_text == initial and panel.label.toolTip() == initial
    assert panel.toolTip() == "原提示"
    panel.label.setHighlights(["侧栏"], "#ff0011")
    with ExitStack() as undo:
        live_ui.refresh((change,), undo)
        assert panel.label._full_text == initial and panel.label._hl_queries == ["侧栏"]


def test_local_property_replay_ignores_ambiguous_names_and_dynamic_values(qtbot):
    class Window(QWidget):
        pass

    host = Window()
    qtbot.addWidget(host)
    original = host.minimumSize()
    body = """
text = "明确值"
ambiguous = "初始值"
if self.running():
    ambiguous = "运行状态"
style = self.render_now()
self.setStatusTip(text)
self.setWindowTitle(ambiguous)
self.setStyleSheet(style)
self.setMinimumSize(125, 87)
"""
    with ExitStack() as undo:
        live_ui.refresh((_change(Window, "setup_ui", after=body),), undo)
        assert host.statusTip() == "明确值" and host.windowTitle() == "" and host.styleSheet() == ""
        assert host.minimumWidth() == 125 and host.minimumHeight() == 87
    assert host.minimumSize() == original and host.statusTip() == ""


def test_only_unique_direct_children_are_updated(qtbot):
    class Window(QWidget):
        pass

    host = Window()
    qtbot.addWidget(host)
    one = QWidget(host)
    two = QWidget(host)
    nested = QWidget(two)
    for child in (one, two, nested):
        child.setObjectName("toolbar")
    change = _change(
        Window,
        "setup_ui",
        after="""
bar = QWidget(self)
bar.setObjectName("toolbar")
bar.setStatusTip("可见")
""",
    )
    with ExitStack() as undo:
        live_ui.refresh([change], undo)
        assert all(not w.statusTip() for w in (one, two, nested))
        two.setObjectName("other")
        live_ui.refresh([change], undo)
        assert one.statusTip() == "可见" and not nested.statusTip()
    assert one.statusTip() == ""


def test_deleted_layout_parent_and_failed_empty_label_refresh(qtbot):
    class Window(QWidget):
        pass

    class Caption(QLabel):
        def refresh_live(self, *, undo):
            self.setText("错误状态")
            self.setStatusTip("错误提示")
            raise RuntimeError("暂时不可用")

    host = Window()
    qtbot.addWidget(host)
    host.deleted = QWidget(host)
    sip.delete(host.deleted)
    label = Caption(host)
    with pytest.raises(RuntimeError, match="暂时不可用"), ReloadTransaction() as undo:
        live_ui.refresh([_change(Window, "__init__", after="self.deleted.layout().setSpacing(6)")], undo)
        live_ui.refresh([_change(Caption, "refresh_live")], undo)
    assert label.text() == "" and label.statusTip() == ""


def test_live_row_across_windows_preserves_existing_buttons_and_rolls_back_together(qtbot):
    calls = []

    class Toolbar:
        module_id = "test-row"

        def arrange(self, host, row):
            row.addWidget(host.model)
            row.addStretch(2)
            if host.caption:
                button = QPushButton(host.caption, row.parentWidget())
                button.setObjectName("action")
                button.clicked.connect(lambda: calls.append(host.caption))
                row.addWidget(button)
            if host.broken:
                row.setSpacing(41)
                raise ValueError("尚未完成")
            row.addWidget(host.plugins)

    def build():
        host = QWidget()
        qtbot.addWidget(host)
        host.caption = ""
        host.broken = False
        host.model = QPushButton("模型", host)
        host.plugins = QWidget(host)
        host.layout_row = QHBoxLayout(host)
        host.layout_row.setSpacing(4)
        module = Toolbar()
        host._mounted_ui_modules = {module.module_id: module}
        mount_row(host, host.layout_row, module.arrange)
        host.show()
        return host

    first, second = build(), build()
    change = _change(Toolbar, "arrange")

    def refresh():
        with ReloadTransaction() as undo:
            for host in (first, second):
                live_ui._refresh_modules(host, {Toolbar: (change,)}, undo)
            undo.commit()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    for host in (first, second):
        host.caption = "可用"
    refresh()
    buttons = [host.findChild(QPushButton, "action") for host in (first, second)]
    assert all(button.isVisible() for button in buttons)
    buttons[0].click()
    second.broken = True
    with pytest.raises(ValueError, match="尚未完成"):
        refresh()
    for host, button in zip((first, second), buttons):
        assert host.findChildren(QPushButton, "action") == [button]
        assert host.layout_row.spacing() == 4 and host.layout_row.stretch(1) == 2
        assert host.layout_row.itemAt(0).widget() is host.model
        assert host.layout_row.itemAt(3).widget() is host.plugins
        button.click()
    assert calls == ["可用"] * 3
    second.broken = False
    first.caption, second.caption = "", "改名"
    refresh()
    assert all(sip.isdeleted(btn) for btn in buttons)
    assert first.layout_row.count() == 3 and not first.findChildren(QPushButton, "action")
    assert second.findChild(QPushButton, "action").text() == "改名"


def test_live_row_rollback_does_not_remove_later_siblings(qtbot):
    class Toolbar:
        module_id = "row"

        def arrange(self, host, row):
            row.addWidget(host.model)
            if host.extra:
                row.addWidget(QPushButton("临时", host))
                row.setContentsMargins(2, 4, 6, 8)
                row.setDirection(QHBoxLayout.RightToLeft)

    host = QWidget()
    qtbot.addWidget(host)
    module = Toolbar()
    host.model = QLabel("模型", host)
    host.extra = False
    layout = QHBoxLayout(host)
    layout.setContentsMargins(1, 3, 5, 7)
    mount_row(host, layout, module.arrange)
    host._mounted_ui_modules = {"row": module}
    host.extra = True
    with ReloadTransaction() as undo:
        live_ui._refresh_modules(host, {Toolbar: (_change(Toolbar, "arrange"),)}, undo)
        assert layout.count() == 2
        # 本行已经排版完成，接下来另一个回调在同一父控件下新增了一个兄弟。
        sibling = QLabel("状态", host)
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
    assert sibling.parentWidget() is host
    assert layout.count() == 1 and layout.itemAt(0).widget() is host.model
    assert layout.getContentsMargins() == (1, 3, 5, 7)
    assert layout.direction() == QHBoxLayout.LeftToRight
    assert not host.findChildren(QPushButton)


def test_live_row_refreshes_helper_dependencies_once_and_ignores_unrelated_changes(qtbot):
    class Toolbar:
        module_id = "row"

        def arrange(self, host, row):
            self.add_caption(host, row)

        def add_caption(self, host, row):
            host.calls += 1
            row.addWidget(QLabel(self.caption(), host))

        @staticmethod
        def caption():
            return "标签"

    host = QWidget()
    qtbot.addWidget(host)
    module = Toolbar()
    host.calls = 0
    layout = QHBoxLayout(host)
    mount_row(host, layout, module.arrange)
    host._mounted_ui_modules = {"row": module}
    with ReloadTransaction() as undo:
        live_ui.refresh([_change(Toolbar, "unrelated")], undo)
        assert host.calls == 1
        live_ui.refresh([_change(Toolbar, "caption"), _change(Toolbar, "arrange")], undo)
        assert host.calls == 2
        live_ui.refresh([_change(Toolbar, "caption")], undo)
        assert host.calls == 3
        undo.commit()
    assert layout.count() == 1
    assert layout.itemAt(0).widget().text() == "标签"


def test_declared_builder_and_child_styles_restore_together_on_failed_callback(qtbot):
    class Window(QWidget):
        live_ui_builders = ("_make_navigation",)
        live_ui_styles = (("input", "_search_style"), ("external", "_unexpected"), ("frame", "_frame_style"))

        def _make_navigation(self):
            raise AssertionError("不能重建设置页")

        @staticmethod
        def _search_style():
            return "background: blue"

        def _unexpected(self):
            raise AssertionError("不能给外部控件套用样式")

        def _frame_style(self):
            assert self.input.styleSheet() == "background: blue"
            assert self.input.placeholderText() == "查找偏好"
            assert self.label.text() == "系统设置"
            raise ValueError("样式失败")

    host = Window()
    qtbot.addWidget(host)
    host.input = QLineEdit(host)
    host.frame = QWidget(host)
    host.label = QLabel("系统设置", host)
    host.input.setPlaceholderText("搜索设置")
    host.input.insert("通用")
    host.external = QWidget()
    qtbot.addWidget(host.external)

    changes = [
        _change(
            Window,
            "_make_navigation",
            'self.input.setPlaceholderText("搜索设置")',
            'self.input.setPlaceholderText("查找偏好")',
        ),
        _change(Window, "_on_click", 'self.label.setText("系统设置")', 'self.label.setText("忽略")'),
    ]
    with pytest.raises(ValueError, match="样式失败"), ReloadTransaction() as undo:
        live_ui.refresh(changes, undo)
    assert host.input.placeholderText() == "搜索设置"
    assert host.input.text() == "通用" and host.input.isUndoAvailable()
    assert not host.external.styleSheet() and not host.input.styleSheet()


def test_build_ui_replays_typed_fields_and_undo_without_retaining_defaults(qtbot):
    class Window(QWidget):
        pass

    host = Window()
    qtbot.addWidget(host)
    host.title = QLabel("旧标题", host)
    initial = 'text: str = "旧标题"\nself.title: QLabel = QLabel(text, self)'
    with ReloadTransaction() as undo:
        live_ui.refresh((_change(Window, "_build_ui", initial, initial.replace("旧", "新")),), undo)
        assert host.title.text() == "新标题"
        assert "_live_ui_defaults" not in vars(host.title)
    assert host.title.text() == "旧标题"


def test_sparse_refresh_visits_each_widget_once_across_nested_windows(qtbot):
    from PyQt5.QtCore import Qt

    hits = []

    class Target(QWidget):
        def refresh_live(self, *, undo):
            hits.append(self)

    class Derived(Target):
        pass

    root = Target()
    qtbot.addWidget(root)
    child = Derived(root)
    dialog = Derived(root, Qt.WindowType.Window)
    leaf = Derived(dialog)
    with ReloadTransaction() as undo:
        live_ui.refresh((_change(Target, "refresh_live"), _change(Derived, "paintEvent")), undo)
        undo.commit()
    assert len(hits) == 4 and set(hits) == {root, child, dialog, leaf}
