"""窗口内遮罩、原生控件及插件 SDK 回归。"""

from importlib import import_module

from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt, QTimer
from PyQt5.QtGui import QMouseEvent
from PyQt5.QtTest import QTest
from PyQt5.QtWidgets import QApplication, QDialog, QGraphicsDropShadowEffect, QWidget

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
