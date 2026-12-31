from itertools import combinations
from unittest.mock import Mock

import pytest

from PyQt5.QtCore import QEvent, QPoint, QPointF, Qt
from PyQt5.QtGui import QMouseEvent, QPixmap, QRegion
from PyQt5.QtWidgets import QApplication, QWidget

from plugins.qt_frontend.ui_plugin_registry import UIPluginRegistry
from plugins.qt_frontend.widgets.cards import card_dock_handle as dock
from plugins.qt_frontend.widgets.tab_panel import UIPluginRow


def test_entry_drop_creates_plugin_only_at_the_destination(qtbot, monkeypatch):
    host = QWidget()
    host.resize(900, 600)
    host.show()
    qtbot.addWidget(host)
    registry = UIPluginRegistry()
    registry.register_floating_card("example", "example", QWidget, container="left", title="示例插件")
    reveal = Mock()
    edit = Mock()
    monkeypatch.setattr(registry, "reveal_floating_card", reveal)
    monkeypatch.setattr(dock, "write_plugin_edit_draft", edit)
    start = host.mapToGlobal(QPoint(45, 70))

    def release(point):
        event = QMouseEvent(
            QEvent.MouseButtonRelease,
            QPointF(point),
            QPointF(host.mapToGlobal(point)),
            Qt.LeftButton,
            Qt.NoButton,
            Qt.NoModifier,
        )
        QApplication.sendEvent(host, event)

    assert registry.begin_entry_drag(host, "card", "example", start)
    assert registry.get_floating_card_widget("example") is None
    release(QPoint(host.width() // 2, host.height() - 24))
    qtbot.waitUntil(lambda: edit.called)
    assert edit.call_args.args[1] == "example"
    reveal.assert_not_called()
    assert registry.get_floating_cards()["example"].container == "left"

    assert registry.begin_entry_drag(host, "card", "example", start)
    release(QPoint(host.width() - 24, 200))
    qtbot.waitUntil(lambda: reveal.called)
    assert registry.get_floating_cards()["example"].container == "right"

    detach = Mock(return_value=True)
    monkeypatch.setattr(registry, "_detach_floating_card", detach)
    assert registry.begin_entry_drag(host, "card", "example", start)
    outside = host.mapFromGlobal(host.frameGeometry().topLeft() - QPoint(30, 0))
    drag = getattr(host, "_plugin_entry_drag")
    drag._follow(host.mapToGlobal(outside))
    assert drag._preview.target == "window"
    detach.assert_not_called()
    release(outside)
    qtbot.waitUntil(lambda: detach.called)
    detach.assert_called_once_with("example", None, position=host.mapToGlobal(outside))


def test_sidebar_short_click_and_hold_are_exclusive(qtbot, monkeypatch):
    monkeypatch.setattr(dock, "PLUGIN_HOLD_MS", 30)
    row = UIPluginRow("示例插件", card_id="example", plugin_name="example")
    qtbot.addWidget(row)
    row.show()
    hit = Mock(return_value=True)
    clicked = Mock()
    row.enable_entry_drag(hit)
    row.clicked.connect(clicked)
    qtbot.mouseClick(row, Qt.LeftButton)
    clicked.assert_called_once()
    hit.assert_not_called()
    qtbot.mousePress(row, Qt.LeftButton)
    qtbot.waitUntil(lambda: hit.called)
    qtbot.mouseRelease(row, Qt.LeftButton)
    hit.assert_called_once()
    clicked.assert_called_once()


@pytest.mark.parametrize("size", [(480, 360), (900, 600), (1100, 800)])
@pytest.mark.parametrize("home", ["", "completion", "window"])
def test_dock_targets_match_the_diagram(qtbot, size, home):
    host = QWidget()
    host.resize(*size)
    qtbot.addWidget(host)
    preview = dock._DockPreview(host, home, allow_modify=True)
    areas = preview._areas
    assert {"destroy", "bottom", "modify", "full", "left", "right", "completion"} <= areas.keys()
    side = areas["left"].width()
    assert side == areas["right"].width() and side >= host.width() // 4
    if host.width() >= 600:
        assert side == host.width() * 27 // 100
    assert ("window" in areas) == (home == "window")
    if home == "window":
        close, window = areas["destroy"], areas["window"]
        assert close.center().x() == host.rect().center().x()
        assert window.top() == close.top() and window.right() < areas["right"].left()
        assert window.left() > close.right() + 6 and window.width() <= 112
        assert preview.point_at(host.mapToGlobal(close.center() + QPoint(close.width() // 2 + 4, 0))) == ""
    for name, rect in areas.items():
        assert host.rect().contains(rect)
        assert preview.point_at(host.mapToGlobal(rect.center())) == name
    for first, second in combinations(areas.values(), 2):
        assert not first.intersects(second)
    assert areas["full"].bottom() < areas["completion"].top() < areas["bottom"].top()
    assert preview.point_at(host.mapToGlobal(host.rect().center())) == "full"
    assert preview.point_at(host.mapToGlobal(areas["modify"].topLeft() - QPoint(2, 0))) == ""

    thumb = dock._DragCard(host, None, "示例插件")
    for name in ("completion", "bottom"):
        point = areas[name].center()
        thumb.follow(host.mapToGlobal(point), name)
        local = host.mapFromGlobal(thumb.pos())
        assert local.y() + thumb._body_height <= point.y()


def test_drag_thumbnail_keeps_content_translucent(qtbot, monkeypatch):
    monkeypatch.setattr(dock.Animations, "motion_enabled", lambda: False)
    host = QWidget()
    host.resize(900, 600)
    qtbot.addWidget(host)
    card = QWidget(host)
    card.resize(600, 400)
    preview = dock._DockPreview(host, "window", allow_modify=True)
    thumb = dock._DragCard(host, card, "示例插件")
    point = host.mapToGlobal(host.rect().center())
    thumb.follow(point, preview.point_at(point), preview.label_region)
    assert not thumb.geometry().contains(preview.mapToGlobal(preview._areas["completion"].center()))
    picture = QPixmap(thumb.size())
    picture.fill(Qt.transparent)
    thumb.render(picture, QPoint(), QRegion(), QWidget.DrawChildren)
    image = picture.toImage()
    assert 105 <= image.pixelColor(30, 60).alpha() <= 135
    assert 180 <= image.pixelColor(50, 16).alpha() < 230


def test_modify_zone_does_not_replace_bottom_dock(qtbot):
    host = QWidget()
    host.resize(900, 600)
    qtbot.addWidget(host)
    preview = dock._DockPreview(host, allow_modify=True)
    bottom, modify = (preview._areas[name] for name in ("bottom", "modify"))
    assert not bottom.intersects(modify)
    center = host.width() // 2
    for y in range(host.height() * 2 // 3, host.height()):
        expected = "modify" if y >= modify.top() else "bottom"
        assert preview.point_at(host.mapToGlobal(QPoint(center, y))) == expected

    plain = dock._DockPreview(host)
    assert "modify" not in plain._areas and "completion" in plain._areas
    edit_only = dock._DockPreview(host, allow_move=False, allow_modify=True)
    assert set(edit_only._areas) == {"modify"}


def test_drag_card_detaches_to_top_level_translucent_window(qtbot, monkeypatch):
    monkeypatch.setattr(dock.Animations, "motion_enabled", lambda: False)
    host = QWidget()
    host.move(40, 40)
    host.resize(480, 360)
    host.show()
    qtbot.addWidget(host)
    preview = dock._DockPreview(host, "", allow_modify=True, allow_detach=True)
    thumb = dock._DragCard(host, None, "示例插件")
    assert thumb.isWindow()
    assert thumb.windowFlags() & Qt.WindowTransparentForInput
    assert thumb.windowFlags() & Qt.WindowDoesNotAcceptFocus
    assert thumb.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
    assert thumb.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    assert thumb.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    outside = host.frameGeometry().topLeft() + QPoint(host.width() + 80, 100)
    thumb.follow(outside, preview.point_at(outside), preview.label_region, detached=preview.outside)
    assert preview.outside and preview.target == "window"
    assert thumb._detached and thumb._target == "window"
    assert thumb.pos() == outside + QPoint(18, 22)
    assert not host.frameGeometry().contains(thumb.geometry().center())
    assert preview._mask_alpha == 0.0 and preview.isHidden()

    inside = host.mapToGlobal(host.rect().center())
    thumb.follow(inside, preview.point_at(inside), preview.label_region, detached=preview.outside)
    assert not preview.outside and preview.target == "full"
    assert not thumb._detached and thumb._target == "full"
    assert preview._mask_alpha == 1.0 and preview.isVisible()
    assert host.frameGeometry().contains(thumb.geometry().center())

    monkeypatch.setattr(dock.Animations, "motion_enabled", lambda: True)
    thumb.follow(outside, preview.point_at(outside), preview.label_region, detached=preview.outside)
    qtbot.waitUntil(lambda: preview._mask_alpha == 0.0 and preview.isHidden())
    thumb.follow(inside, preview.point_at(inside), preview.label_region, detached=preview.outside)
    qtbot.waitUntil(lambda: preview._mask_alpha == 1.0 and preview.isVisible())
