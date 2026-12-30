"""窗口内遮罩、原生控件及插件 SDK 回归。"""

from importlib import import_module

import pytest
from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt, QTimer
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QDialog, QGraphicsDropShadowEffect, QPushButton, QWidget

from plugins.qt_frontend.qt import InfoBarIcon, MaskDialogBase, Theme


def test_cleaner_exec_uses_host_local_coordinates(qtbot):
    """宿主不在屏幕原点时，QDialog 自动居中不能把屏幕坐标当作遮罩局部坐标。"""
    cleaner = import_module("plugins.system-cleaner.ui.cleaner")
    host = QWidget()
    qtbot.addWidget(host)
    host.setGeometry(204, 67, 520, 450)
    host.show()
    snapshots = []

    def inspect():
        dialog = host.findChild(cleaner._StyledCleanerDialog)
        for width, height in ((520, 450), (740, 530)):
            host.resize(width, height)
            snapshots.append((host.rect(), dialog.geometry(), dialog.widget.geometry()))
        QTest.mouseClick(dialog, Qt.LeftButton, pos=QPoint(5, 5))

    QTimer.singleShot(220, inspect)
    assert not cleaner._styled_cleaner_confirm(host, "确认清理缓存", "此操作不可撤销，确认继续？")
    assert len(snapshots) == 2
    for target, mask, panel in snapshots:
        assert target == mask
        assert (panel.center() - mask.center()).manhattanLength() <= 2


@pytest.mark.parametrize("target", ["是", "否", "确定", "遮罩"])
def test_file_tree_mask_exec_with_native_sibling(qtbot, target):
    """原生工作台已隐藏时，仍须从窗口分发点击。直接点按钮会绕过 Qt 的模态拦截。"""
    cards = import_module("plugins.file-tree.ui.cards")
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(900, 600)
    background = QPushButton("背景", host)
    background.setGeometry(host.rect())
    native = QWidget(host)
    native.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
    host.show()
    native.hide()
    clicks = []
    background.clicked.connect(lambda: clicks.append("背景"))

    def interact():
        dialog = host.findChild(MaskDialogBase)
        handle = dialog.windowHandle()
        assert handle is not None
        if target == "遮罩":
            qtbot.mouseClick(handle, Qt.MouseButton.LeftButton, pos=QPoint(10, 10))
            return
        if target == "确定":
            edit = dialog._edit
            qtbot.mouseClick(handle, Qt.MouseButton.LeftButton, pos=edit.mapTo(dialog, edit.rect().center()))
            qtbot.keyClick(handle, Qt.Key.Key_X)
        button = next(b for b in dialog.findChildren(QPushButton) if b.text() == target)
        button.clicked.connect(lambda: clicks.append(target))
        qtbot.mouseClick(handle, Qt.MouseButton.LeftButton, pos=button.mapTo(dialog, button.rect().center()))

    def abort():
        clicks.append("超时")
        QDialog.done(host.findChild(MaskDialogBase), QDialog.Rejected)

    guard = QTimer(host)
    guard.setSingleShot(True)
    guard.timeout.connect(abort)
    guard.start(1200)
    QTimer.singleShot(50, interact)
    if target == "确定":
        result = cards._styled_input_dialog({}, "新建文件", parent_widget=host)
        expected = ("x", True)
    else:
        result = cards._styled_message_box({}, cards.QMessageBox.Question, "确认", "继续？", parent_widget=host)
        expected = cards.QMessageBox.Yes if target == "是" else cards.QMessageBox.No
    guard.stop()
    assert clicks == ([] if target == "遮罩" else [target])
    assert result == expected


def test_mask_exec_takes_keyboard_focus_from_background(qtbot):
    from PyQt5.QtWidgets import QLineEdit

    from plugins.qt_frontend.widgets.common_dialogs import ConfirmDialog

    host = QWidget()
    qtbot.addWidget(host)
    host.resize(900, 600)
    edit = QLineEdit(host)
    edit.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
    host.show()
    edit.setFocus()
    qtbot.waitUntil(edit.hasFocus)
    dialog = ConfirmDialog("确认", "继续？", parent=host)

    def escape():
        qtbot.keyClick(host.windowHandle(), Qt.Key.Key_X)
        qtbot.keyClick(host.windowHandle(), Qt.Key.Key_Escape)

    guard = QTimer(host)
    guard.setSingleShot(True)
    guard.timeout.connect(dialog.accept)
    guard.start(1200)
    QTimer.singleShot(50, escape)
    result = dialog.exec_()
    guard.stop()
    assert edit.text() == ""
    assert result == QDialog.Rejected


def test_standalone_mask_remains_modal(qtbot):
    dialog = MaskDialogBase()
    qtbot.addWidget(dialog)
    dialog.resize(400, 240)
    dialog.open()
    assert QApplication.activeModalWidget() is dialog
    dialog.hide()


def test_mask_shadow_drag_and_close(qtbot):
    host = QWidget()
    qtbot.addWidget(host)
    host.resize(640, 480)
    host.show()
    dlg = MaskDialogBase(host)
    dlg.widget.setFixedSize(300, 180)
    dlg.setDraggable(True)
    dlg.show()
    # 卡片淡入期间遮罩本身没有图形效果，等过渡结束后检查最终投影。
    qtbot.waitUntil(lambda: not dlg._fade.state())
    assert dlg.graphicsEffect() is None
    shadow = dlg.widget.graphicsEffect()
    assert isinstance(shadow, QGraphicsDropShadowEffect) and shadow.isEnabled()
    assert dlg.grab().toImage().pixelColor(1, 1).alpha() == 76
    QTest.mouseClick(dlg, Qt.LeftButton, pos=QPoint(5, 5))
    assert dlg._closing_result is None
    pos = dlg.widget.geometry().center()
    delta = QPoint(20, 10)
    QTest.mousePress(dlg, Qt.LeftButton, pos=pos)
    event = QMouseEvent(QEvent.MouseMove, QPointF(pos + delta), Qt.NoButton, Qt.LeftButton, Qt.NoModifier)
    QApplication.sendEvent(dlg, event)
    QTest.mouseRelease(dlg, Qt.LeftButton, pos=pos + delta)
    assert dlg.widget.geometry().center() == pos + delta
    with qtbot.waitSignal(dlg.finished) as closing:
        QTest.keyClick(dlg, Qt.Key_Escape)
    assert closing.args == [QDialog.Rejected]


def test_sdk_exposes_native_controls_and_resolvable_icons(qapp):
    from PyQt5.QtCore import QFile

    from drifox_zero import sdk

    assert sdk.MaskDialogBase is MaskDialogBase
    assert InfoBarIcon.WARNING is not InfoBarIcon.INFORMATION
    for icon in (sdk.AppIcon.MORE, sdk.AppIcon.MESSAGE, *InfoBarIcon):
        for theme in (Theme.LIGHT, Theme.DARK):
            assert QFile.exists(icon.path(theme)), icon.path(theme)


def test_settings_load_preserves_existing_theme_fields(tmp_path):
    import json

    from plugins.qt_frontend.qt.config import THEME_GROUP, QConfig

    config = QConfig()
    original = config.toDict()[THEME_GROUP]
    path = tmp_path / "theme.json"
    values = {"ThemeMode": "Dark", "ThemeColor": "#ff34567a", "FontFamilies": ["PingFang SC"]}
    try:
        path.write_text(json.dumps({THEME_GROUP: values}), encoding="utf-8")
        config.load(path)
        assert config.theme is Theme.DARK
        assert config.toDict()[THEME_GROUP] == values
    finally:
        path.write_text(json.dumps({THEME_GROUP: original}), encoding="utf-8")
        config.load(path)


def test_native_combo_and_search_preserve_data(qtbot):
    from plugins.qt_frontend.qt import ComboBox
    from plugins.qt_frontend.widgets.searchable_editable_combobox import SearchableEditableComboBox

    combo = ComboBox()
    qtbot.addWidget(combo)
    combo.addItem("本地", userData="local")
    combo.insertItem(0, "远程", userData="remote")
    combo.setCurrentIndex(0)
    assert combo.currentData() == "remote"

    search = SearchableEditableComboBox()
    qtbot.addWidget(search)
    search.addItems(["first", "second", "first"])
    assert search.completer().model().rowCount() == search.count() == 2
    search.clear()
    assert search.completer().model().rowCount() == search.count() == 0
    assert not search.text()


def test_plugin_form_and_menu(qtbot):
    from drifox_zero import sdk

    host = QWidget()
    qtbot.addWidget(host)
    host.resize(800, 600)
    host.show()
    dialog = sdk.FormDialog(host)
    field = sdk.LineEdit(dialog.widget)
    dialog.viewLayout.addWidget(field)
    dialog.yesButton.setText("提交")
    QTimer.singleShot(20, dialog.yesButton.click)
    assert dialog.exec_() == QDialog.Accepted
    QTimer.singleShot(20, dialog.cancelButton.click)
    assert dialog.exec_() == QDialog.Rejected

    menu = sdk.CheckableMenu(host)
    action = sdk.Action(sdk.AppIcon.EDIT, "编辑", menu, triggered=lambda: field.setText("编辑"))
    menu.addAction(action)
    action.trigger()
    assert field.text() == "编辑"


def test_plugin_settings_card_refresh_and_blocked_switch(qtbot):
    from drifox_zero import sdk

    card = sdk.ExpandSettingCard(sdk.AppIcon.SETTING, "设置")
    qtbot.addWidget(card)
    switch = sdk.SwitchButton("关闭", card)
    switch.setOnText("已启用")
    card.addWidget(switch)
    switch.blockSignals(True)
    switch.setChecked(True)
    switch.blockSignals(False)
    assert switch.label.text() == "已启用"
    card.viewLayout.addWidget(sdk.BodyLabel("第一行", card.view))
    card.show()
    card.setExpand(True)
    card.viewLayout.addWidget(sdk.BodyLabel("第二行", card.view))
    card._adjustViewSize()
    assert card.view.isVisible()
    assert card.height() == card.card.height() + card.viewLayout.sizeHint().height()
    card.setExpand(False)
    qtbot.waitUntil(card.view.isHidden)
    assert card.height() == card.card.height()


def test_combo_popup_uses_theme_and_keeps_keyboard_selection(qtbot, monkeypatch):
    from plugins.qt_frontend.qt import ComboBox
    from plugins.qt_frontend.utils.design_tokens import Colors

    monkeypatch.setattr(Colors, "CONTENT_BG", "#202933")
    combo = ComboBox()
    qtbot.addWidget(combo)
    combo.addItem("本地", userData="local")
    combo.addItem("不可用", userData="disabled")
    combo.addItem("在线服务", userData="remote")
    combo.setItemEnabled(1, False)
    combo.resize(220, combo.sizeHint().height())
    combo.show()
    combo.showPopup()
    view = combo.view()
    try:
        qtbot.waitUntil(view.isVisible)
        # 取未选行右侧空白处，捕捉窗口透明或系统底色盖过主题的回归。
        rect = view.visualRect(combo.model().index(2, 0))
        image = view.viewport().grab().toImage()
        scale = image.devicePixelRatio()
        pixel = image.pixelColor(int((rect.right() - 12) * scale), int(rect.center().y() * scale))
        assert pixel.alpha() == 255 and pixel.name() == Colors.CONTENT_BG
        QTest.keyClick(view, Qt.Key_Down)
        QTest.keyClick(view, Qt.Key_Return)
        assert combo.currentData() == "remote"
    finally:
        combo.hidePopup()


def test_spin_buttons_keep_native_hit_areas(qtbot):
    from plugins.qt_frontend.qt import SpinBox

    spin = SpinBox()
    qtbot.addWidget(spin)
    spin.setSingleStep(5)
    spin.resize(200, spin.sizeHint().height())
    spin.show()
    for fraction, expected in ((1, 5), (3, 0)):
        pos = QPoint(spin.width() - 15, spin.height() * fraction // 4)
        QTest.mouseClick(spin, Qt.LeftButton, pos=pos)
        assert spin.value() == expected
